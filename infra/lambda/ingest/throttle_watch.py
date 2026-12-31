"""
ThrottleWatch (prod only, every 5 minutes): did Lambda turn away a call to any prod function?

Lambda's Throttles metric has no stage dimension and a throttled call leaves no log, so this
asks CloudWatch for each prod function's own Throttles and prints one JSON line,
{"prod_throttles": n, "functions": {name: n}}. A metric filter on this function's log group
makes slay-my-stats/ProdThrottles of the count, which the LambdaThrottles alarm watches. A
clean run prints 0, and the alarm counts missing data as breaching, so it also fires when this
function stops running, is throttled itself or keeps failing.

FUNCTION_NAMES is filled in by the stack: every Lambda function of the prod stack but this one.
Parameter Store holds where the minutes were examined up to and what was already counted:
{"end": epoch, "seen": {hash of the function's name: {minute: count}}}. CloudWatch can add to a
minute after it was first read, so each run reads again from 10 minutes before "end" (24 hours
back at most) up to a minute ago and counts only the increase over "seen". "end" moves only when
every query succeeded. A failed query is retried by the next run, and raises once "end" is more
than 10 minutes old.

{"self_test": true} prints a count of 1 without reading anything, to check the alarm's email.
"""
import hashlib
import json
import os
from datetime import datetime, timezone

COUNT_KEY = "prod_throttles"
LAG_S = 60              # the minute still being written is left to the next run
LOOKBACK_S = 10 * 60    # read again this far behind "end": late datapoints (and the first run)
MAX_BACK_S = 24 * 3600  # the furthest a run reads: 1,440 one-minute datapoints
STALE_S = 10 * 60       # a failed query raises once "end" is older than this
MAX_STATE = 4096        # what a standard SSM parameter holds


def _clients():
    import boto3  # only on Lambda
    from botocore.config import Config
    config = Config(connect_timeout=2, read_timeout=4, retries={"max_attempts": 2})
    return boto3.client("cloudwatch", config=config), boto3.client("ssm", config=config)


def _report(found: dict, **extra) -> None:
    print(json.dumps({COUNT_KEY: sum(found.values()), "functions": found, **extra}))


def _key(name: str) -> str:
    return hashlib.sha1(name.encode()).hexdigest()[:8]


def _load(parameter: str, ssm):
    """(end, {key: {minute: count}}), or (None, {}) when there is no readable state."""
    try:
        value = ssm.get_parameter(Name=parameter)["Parameter"]["Value"]
    except ssm.exceptions.ParameterNotFound:
        return None, {}
    try:
        state = json.loads(value)
        seen = {key: {int(m): int(n) for m, n in minutes.items()} for key, minutes in state["seen"].items()}
        return int(state["end"]), seen
    except (ValueError, TypeError, KeyError, AttributeError):
        return None, {}


def _dump(end: int, seen: dict) -> str:
    """The state as JSON, the oldest minutes dropped until it fits."""
    while True:
        value = json.dumps({"end": end, "seen": {k: v for k, v in seen.items() if v}}, separators=(",", ":"))
        if len(value) <= MAX_STATE:
            return value
        oldest = min(m for minutes in seen.values() for m in minutes)
        for minutes in seen.values():
            minutes.pop(oldest, None)


def watch(names, parameter: str, cloudwatch, ssm, now: float) -> dict:
    """Count what is new, print it and save the state. A positive count is printed before the
    save, the zero line only after it, so a state that can't be written goes silent. A function
    whose query fails doesn't stop the others, keeps its "seen" and holds "end" back."""
    end = int(now - LAG_S) // 60 * 60
    previous, old = _load(parameter, ssm)
    if previous is None:
        previous = end
    start = max(previous - LOOKBACK_S, end - MAX_BACK_S)
    found, seen, failed = {}, {}, []
    for name in names:
        key = _key(name)
        counted = old.get(key, {})
        seen[key] = dict(counted)
        try:
            points = cloudwatch.get_metric_statistics(
                Namespace="AWS/Lambda", MetricName="Throttles",
                Dimensions=[{"Name": "FunctionName", "Value": name}],
                StartTime=datetime.fromtimestamp(start, timezone.utc),
                EndTime=datetime.fromtimestamp(end, timezone.utc),
                Period=60, Statistics=["Sum"])["Datapoints"]
        except Exception as e:  # noqa: BLE001
            failed.append(f"{name} ({type(e).__name__})")
            continue
        new = 0
        for p in points:
            minute, count = int(p["Timestamp"].timestamp()), int(p["Sum"])
            before = counted.get(minute, 0)
            if count > before:
                new += count - before
                seen[key][minute] = count
        if new:
            found[name] = new
    stored = previous if failed else end
    seen = {key: {m: n for m, n in minutes.items() if m >= stored - LOOKBACK_S}
            for key, minutes in seen.items()}
    if found:
        _report(found)
    ssm.put_parameter(Name=parameter, Value=_dump(stored, seen), Type="String", Overwrite=True)
    if not failed:
        if not found:
            _report(found)
    elif now - previous > STALE_S:
        raise RuntimeError("could not read Throttles for " + ", ".join(failed))
    else:
        print(json.dumps({"throttle_watch_retry": failed}))
    return found


def lambda_handler(event, context):
    if (event or {}).get("self_test"):
        _report({"self_test": 1}, self_test=True)
        return {"self_test": 1}
    names = [n for n in os.environ["FUNCTION_NAMES"].split(",") if n]
    cloudwatch, ssm = _clients()
    return watch(names, os.environ["WATERMARK_PARAM_NAME"], cloudwatch, ssm,
                 datetime.now(timezone.utc).timestamp())
