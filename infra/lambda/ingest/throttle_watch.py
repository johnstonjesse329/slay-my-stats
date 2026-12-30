"""
ThrottleWatch (prod only, every 5 minutes): did Lambda turn away a call to any prod function?

Lambda's Throttles metric has no stage dimension and a throttled call leaves no log, so this
asks CloudWatch for each prod function's own Throttles and prints one JSON line,
{"prod_throttles": n, "functions": {name: n}}. A metric filter on this function's log group
makes slay-my-stats/ProdThrottles of the count, which the LambdaThrottles alarm watches. A
clean run prints 0, and the alarm counts missing data as breaching, so it also fires when this
function stops running, is throttled itself or keeps failing.

FUNCTION_NAMES is filled in by the stack: every Lambda function of the prod stack but this one.
A watermark in Parameter Store says up to where the minutes were examined. Each run reads
[watermark, now - 3 minutes), so a minute is counted once, a missed or failed run is made up by
the next one (24 hours at most), and the watermark moves only when every query succeeded.

{"self_test": true} prints a count of 1 without reading anything, to check the alarm's email.
"""
import json
import os
from datetime import datetime, timezone

COUNT_KEY = "prod_throttles"
LAG_S = 3 * 60          # CloudWatch may still be adding to a younger minute
FIRST_S = 10 * 60       # how far back the first run looks
MAX_BACK_S = 24 * 3600  # and the furthest a later one does: 1,440 one-minute datapoints


def _clients():
    import boto3  # only on Lambda
    from botocore.config import Config
    config = Config(connect_timeout=2, read_timeout=4, retries={"max_attempts": 2})
    return boto3.client("cloudwatch", config=config), boto3.client("ssm", config=config)


def _report(found: dict, **extra) -> None:
    print(json.dumps({COUNT_KEY: sum(found.values()), "functions": found, **extra}))


def watch(names, parameter: str, cloudwatch, ssm, now: float) -> dict:
    """Examine the minutes not yet examined, print the count and move the watermark. A function
    whose query fails doesn't stop the others: what was found is printed (nothing if that is
    nothing, so a lasting failure goes silent), then it raises without moving the watermark."""
    end = int(now - LAG_S) // 60 * 60
    try:
        start = int(ssm.get_parameter(Name=parameter)["Parameter"]["Value"])
    except ssm.exceptions.ParameterNotFound:
        start = end - FIRST_S
    start = max(start, end - MAX_BACK_S)
    if start >= end:  # run again within the same minute: nothing new to read
        _report({})
        return {}
    found, failed = {}, []
    for name in names:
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
        total = int(sum(p["Sum"] for p in points))
        if total:
            found[name] = total
    if found or not failed:
        _report(found)
    if failed:
        raise RuntimeError("could not read Throttles for " + ", ".join(failed))
    ssm.put_parameter(Name=parameter, Value=str(end), Type="String", Overwrite=True)
    return found


def lambda_handler(event, context):
    if (event or {}).get("self_test"):
        _report({"self_test": 1}, self_test=True)
        return {"self_test": 1}
    names = [n for n in os.environ["FUNCTION_NAMES"].split(",") if n]
    cloudwatch, ssm = _clients()
    return watch(names, os.environ["WATERMARK_PARAM_NAME"], cloudwatch, ssm,
                 datetime.now(timezone.utc).timestamp())
