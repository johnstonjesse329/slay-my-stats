"""
The morning digest's Health section: plain one-liners about things that can go wrong without
anything failing loudly. Owner-only; nothing here names a player (no Steam IDs, no names).

Each check is its own small function and returns rows, {"label", "text", "flag"}; `flag` rows
say "check this" and put "health: check this" in the email's subject. run_check keeps the
checks independent: one that itself fails becomes a "<check> could not run: <ExceptionName>"
row and never stops the email or the others.

The checks:
  quiet_failures    upload code that catches an error and only logs it (a log line with a key
                    ending "_failed", or a "warning" key), counted over the last day in the
                    Lambda log groups.
  upload_stall_rows pages of the upload page that stopped by themselves (counted from the
                    {"upload_stall": reason} lines of /auth/upload-report); never flagged.
  s3_requests       yesterday's S3 requests to the data bucket from the S3 server access logs,
                    next to the days kept before (analytics/health/s3-<day>.json.gz).
  budget_rows       actual and forecast monthly spend against the upload kill switch.
  mod_log_rows      how many mod runs' own logs were cut off or reported trouble, per mod
                    version (counted as each upload is merged: handler.Spool.health).
  rebuild_rows      the last profile rebuild (handler.rebuild_handler keeps its record).
  digest_missed     the digest keeps the time of each run; the next one notices a missed day.
  freshness_rows    a job that writes a timestamped file the digest can see (the pick model).

No new alarms: this is read in the digest, not reacted to.
"""
import collections
import gzip
import json
import math
import random
import re
import statistics
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from datetime import datetime, timedelta, timezone

DAY_S = 24 * 3600
HEALTH_PREFIX = "analytics/health/"
S3_KEY = HEALTH_PREFIX + "s3-{day}.json.gz"
REBUILD_KEY = HEALTH_PREFIX + "rebuild-latest.json.gz"
DIGEST_KEY = HEALTH_PREFIX + "digest-last.json.gz"
PICKS_KEY = "mod/v1/picks.json.gz"

CHECK = "check this"
LOG_PAGES_PER_GROUP = 30       # filter_log_events pages (up to 10,000 events each) read per log group
LOG_BUDGET_S = 25              # the whole log scan stops here
S3_BUDGET_S = 40               # the S3 log files are read for this long at most
S3_MAX_FILES = 1500
S3_ESTIMATE_VERSION = 2        # records of the stratified, byte-scaled estimate; older ones are not comparable
BUDGET_TRIES = 3
BUDGET_ACTUAL_FLAG = Decimal("0.70")      # flag actual spend at this share of the budget's limit
S3_THREADS = 16
S3_SPIKE = 3                   # a day with more than this many times the usual requests
S3_SPIKE_MIN_DAYS = 3          # needs this many earlier days to know what usual is
S3_NOT_FOUND_SHARE = 0.20      # not found on more than this share of requests ...
S3_NOT_FOUND_MIN = 500         # ... when there are more than this many requests
MOD_MIN_RUNS = 5               # a mod version needs this many runs before its share is judged
MOD_BAD_SHARE = 0.10
DIGEST_MISSED_AFTER_S = 30 * 3600
PICKS_STALE_AFTER_S = 36 * 3600


def row(label: str, text: str, flag: bool = False) -> dict:
    return {"label": label, "text": text, "flag": bool(flag)}


def _pack(obj) -> bytes:
    return gzip.compress(json.dumps(obj, separators=(",", ":")).encode(), mtime=0)


def _unpack(raw: bytes):
    return json.loads(gzip.decompress(raw))


def _n(v) -> str:
    return f"{v:,}"


class CountingStore:
    """A store (S3Store or a test's) that counts the S3 requests made through it: one per get,
    put, delete, etag (a HEAD) and listing call. A listing that runs to several pages of 1,000
    keys counts once, so the number is a floor. Safe to share between threads."""
    def __init__(self, store):
        self._store, self.requests, self._lock = store, 0, threading.Lock()

    def _count(self):
        with self._lock:
            self.requests += 1

    def __getattr__(self, name):
        target = getattr(self._store, name)
        if name not in ("get", "put", "delete", "etag", "list", "list_modified", "list_sizes"):
            return target

        def counted(*a, **k):
            self._count()
            return target(*a, **k)
        return counted


def requests_row(*counters) -> dict:
    """One line: how many S3 requests the health checks made, from their CountingStores."""
    return row("Health checks", f"used {_n(sum(c.requests for c in counters))} S3 requests")


def run_check(label: str, fn) -> list[dict]:
    """The rows of one check; if the check itself fails, one flagged row says so."""
    try:
        return fn()
    except Exception as e:  # noqa: BLE001
        return [row(label, f"could not run: {type(e).__name__}", True)]


def _line(r: dict) -> str:
    """One row as a plain-text line."""
    sep = " " if r["text"].startswith("could not run") else ": "
    return f"{r['label']}{sep}{r['text']}"


def summary(rows: list[dict]) -> dict:
    """What the email carries: the rows, and how many are flagged."""
    return {"rows": rows, "flagged": sum(r["flag"] for r in rows)}


def text_section(health: dict) -> tuple[str, str]:
    """(heading, body) of the plain-text part."""
    flagged = health["flagged"]
    lines = ["All clear." if not flagged else f"{flagged} to check."]
    lines += [f"- {_line(r)}" + (f"  <- {CHECK}" if r["flag"] and CHECK not in r["text"] else "") for r in health["rows"]]
    return "Health", "\n".join(lines)


# ---------------------------------------------------------------------------
# 1. Quiet failures: errors the upload code catches and only logs
# ---------------------------------------------------------------------------

_KEY_OK = re.compile(r"[A-Za-z0-9_]{1,48}")


def failure_keys(message: str) -> list[str]:
    """The keys of one log line that name a quiet failure: a JSON object line's keys that end
    "_failed", or "warning". Anything else (plain text, other keys) is no failure."""
    message = message.strip()
    if not message.startswith("{"):
        return []
    try:
        obj = json.loads(message)
    except ValueError:
        return []
    if not isinstance(obj, dict):
        return []
    return [k for k in obj if isinstance(k, str) and _KEY_OK.fullmatch(k) and (k.endswith("_failed") or k == "warning")]


def parse_groups(spec: str) -> list[tuple[str, str]]:
    """"Ingest=/aws/lambda/a,Process=/aws/lambda/b" as [(label, log group name)]."""
    out = []
    for part in (spec or "").split(","):
        label, _, name = part.partition("=")
        if label.strip() and name.strip():
            out.append((label.strip(), name.strip()))
    return out


def quiet_failures(client, groups: list[tuple[str, str]], now: float, pages: int = LOG_PAGES_PER_GROUP,
                   budget_s: float = LOG_BUDGET_S, clock=time.monotonic) -> list[dict]:
    """Counts of quiet failures over the last 24 hours in the Lambda log groups, as
    "name x count (where)". `client` is a CloudWatch Logs client. A group that can't be read, or a
    scan that ran out of pages or time, is said so: a count that might be short is never shown
    as the whole truth."""
    start, end = int((now - DAY_S) * 1000), int(now * 1000)
    counts = collections.Counter()
    where = collections.defaultdict(set)
    problems = []
    deadline = clock() + budget_s
    for label, group in groups:
        token, read, stopped = None, 0, False
        try:
            while True:
                if read >= pages or clock() > deadline:
                    stopped = True
                    break
                args = {"logGroupName": group, "startTime": start, "endTime": end, "limit": 10000}
                if token:
                    args["nextToken"] = token
                page = client.filter_log_events(**args)
                read += 1
                for event in page.get("events", []):
                    for key in failure_keys(event.get("message", "")):
                        counts[key] += 1
                        where[key].add(label)
                token = page.get("nextToken")
                if not token:
                    break
        except Exception as e:  # noqa: BLE001
            problems.append(f"{label} logs could not be read ({type(e).__name__})")
            continue
        if stopped:
            problems.append(f"{label} logs only partly read (stopped early)")
    rows = []
    if counts:
        text = ", ".join(f"{k} x{_n(n)} ({'/'.join(sorted(where[k]))})"
                         for k, n in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0])))
        rows.append(row("Failed quietly", f"{CHECK} - {text}", True))
    elif not problems:
        rows.append(row("Failed quietly", "none in the last 24 hours"))
    for p in problems:
        rows.append(row("Failed quietly", f"{CHECK} - {p}", True))
    return rows


STALL_PATTERN = "{ $.upload_stall = * }"
STALL_GROUP = "Ingest"
STALL_LABEL = "Upload stalls"


def upload_stall_rows(client, groups: list[tuple[str, str]], now: float, pages: int = LOG_PAGES_PER_GROUP,
                      budget_s: float = LOG_BUDGET_S, clock=time.monotonic) -> list[dict]:
    """One row counting the upload page's self-reported stops over the last 24 hours, by reason,
    read from the group labelled "Ingest". Counts are advisory, so the row is never flagged: a
    read that fails says so in the row, and one that stopped early says "partly read"."""
    try:
        group = next((name for label, name in groups if label == STALL_GROUP), None)
        if group is None:
            return []
        start, end = int((now - DAY_S) * 1000), int(now * 1000)
        counts = collections.Counter()
        deadline = clock() + budget_s
        token, read, stopped = None, 0, False
        while True:
            if read >= pages or clock() > deadline:
                stopped = True
                break
            args = {"logGroupName": group, "startTime": start, "endTime": end, "limit": 10000,
                    "filterPattern": STALL_PATTERN}
            if token:
                args["nextToken"] = token
            page = client.filter_log_events(**args)
            read += 1
            for event in page.get("events", []):
                try:
                    obj = json.loads(event.get("message", ""))
                except ValueError:
                    continue
                reason = obj.get("upload_stall") if isinstance(obj, dict) else None
                if isinstance(reason, str) and _KEY_OK.fullmatch(reason):
                    counts[reason] += 1
            token = page.get("nextToken")
            if not token:
                break
        total = sum(counts.values())
        if total:
            text = f"{_n(total)} (" + ", ".join(f"{k} x{_n(n)}" for k, n in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))) + ")"
        else:
            text = "none in the last 24 hours"
        if stopped:
            text += " - partly read"
        return [row(STALL_LABEL, text)]
    except Exception as e:  # noqa: BLE001
        return [row(STALL_LABEL, f"could not be read ({type(e).__name__})")]


# ---------------------------------------------------------------------------
# 2. S3 requests: the data bucket's server access logs
# ---------------------------------------------------------------------------

_TOKEN = re.compile(r'\[[^\]]*\]|"(?:[^"\\]|\\.)*"|\S+')


def parse_s3_line(line: str) -> dict | None:
    """One S3 server access log line: owner, bucket, [time], ip, requester, request id,
    operation, key, "request uri", status, error code ... (space separated; [time] and
    "request uri" and the later quoted fields hold spaces). Returns the fields used, or None
    for a line that doesn't have them. No address or requester is kept."""
    fields = _TOKEN.findall(line)
    if len(fields) < 11:
        return None
    try:
        when = datetime.strptime(fields[2].strip("[]"), "%d/%b/%Y:%H:%M:%S %z").astimezone(timezone.utc)
    except ValueError:
        return None
    return {"date": when.strftime("%Y-%m-%d"), "op": fields[6], "status": fields[9], "error": fields[10]}


def count_s3(lines, day: str) -> dict:
    """{"total", "notFound", "ops": {operation: n}} over the requests dated `day` (UTC)."""
    total, missing, ops = 0, 0, collections.Counter()
    for line in lines:
        r = parse_s3_line(line)
        if not r or r["date"] != day:
            continue
        total += 1
        ops[r["op"]] += 1
        if r["status"] == "404" or r["error"] == "NoSuchKey":
            missing += 1
    return {"total": total, "notFound": missing, "ops": dict(ops)}


def _merge_counts(into: dict, part: dict) -> None:
    into["total"] += part["total"]
    into["notFound"] += part["notFound"]
    for op, n in part["ops"].items():
        into["ops"][op] = into["ops"].get(op, 0) + n


def _next_day(day: str) -> str:
    return (datetime.strptime(day, "%Y-%m-%d") + timedelta(days=1)).strftime("%Y-%m-%d")


def _list_sizes(logs, prefix: str) -> list[tuple[str, int]]:
    """[(key, bytes)] under the prefix. A store that cannot list sizes counts each file as one."""
    if hasattr(logs, "list_sizes"):
        return list(logs.list_sizes(prefix))
    return [(k, 1) for k in logs.list(prefix)]


def read_s3_day(logs, prefix: str, day: str, budget_s: float = S3_BUDGET_S, max_files: int = S3_MAX_FILES,
                threads: int = S3_THREADS, clock=time.monotonic) -> dict:
    """The day's request counts from the log files under `prefix` (S3 names each file
    <prefix>YYYY-MM-DD-HH-MM-SS-<id>, by delivery time, so the first hours of the next day are
    read too and each request is counted by its own time). `logs` is a store over the log
    bucket. When the day has more files than `max_files`, or time runs out, it is a stratified
    sample: the same share of files is planned for every hour, drawn at random (repeatable for
    a day) and read round-robin across the hours, so an early stop leaves every hour thinly
    sampled rather than the late hours unread. Each hour's counts are scaled by that hour's
    listed bytes over the bytes read, then summed. Returns the counts plus "files" (read),
    "found" (listed), "estimated" (some left unread), "hours" (with files) and "thin" (hours
    sampled under half of plan) and "unread" (hours with none read)."""
    listed = _list_sizes(logs, prefix + day) + _list_sizes(logs, prefix + _next_day(day) + "-00") \
        + _list_sizes(logs, prefix + _next_day(day) + "-01")
    found = len(listed)
    by_hour: dict[str, list[tuple[str, int]]] = {}
    for key, size in sorted(listed):
        by_hour.setdefault(key[len(prefix):len(prefix) + 13], []).append((key, size))
    share = min(1.0, max_files / found) if found else 0
    rng = random.Random(day)
    planned, queues = {}, {}
    for hour, files in by_hour.items():
        n = max(1, math.ceil(share * len(files)))
        planned[hour] = n
        picked = list(files)
        rng.shuffle(picked)
        queues[hour] = picked[:n]
    order = []  # round-robin across the hours
    for i in range(max(planned.values(), default=0)):
        for hour in sorted(queues):
            if i < len(queues[hour]):
                order.append((hour, *queues[hour][i]))
    parts = {hour: {"total": 0, "notFound": 0, "ops": {}} for hour in by_hour}
    read_n = dict.fromkeys(by_hour, 0)
    read_bytes = dict.fromkeys(by_hour, 0)
    deadline = clock() + budget_s

    def one(item):
        got = logs.get(item[1])
        return count_s3(got[0].decode("utf-8", "replace").splitlines(), day) if got else None

    step = max(1, threads) * 2
    with ThreadPoolExecutor(max_workers=max(1, threads)) as pool:
        for i in range(0, len(order), step):
            if clock() > deadline:
                break
            chunk = order[i:i + step]
            for item, part in zip(chunk, pool.map(one, chunk)):
                if part is not None:
                    _merge_counts(parts[item[0]], part)
                    read_n[item[0]] += 1
                    read_bytes[item[0]] += item[2]
    total = {"total": 0, "notFound": 0, "ops": {}}
    for hour, part in parts.items():
        if not read_n[hour]:
            continue
        hour_bytes = sum(size for _, size in by_hour[hour])
        factor = hour_bytes / read_bytes[hour] if read_bytes[hour] and hour_bytes else len(by_hour[hour]) / read_n[hour]
        _merge_counts(total, {"total": part["total"] * factor, "notFound": part["notFound"] * factor,
                              "ops": {op: n * factor for op, n in part["ops"].items()}})
    total = {"total": round(total["total"]), "notFound": round(total["notFound"]),
             "ops": {op: round(n) for op, n in total["ops"].items()}}
    files = sum(read_n.values())
    return {**total, "files": files, "found": found, "estimated": files < found,
            "hours": len(by_hour), "unread": sum(1 for h in by_hour if not read_n[h]),
            "thin": sum(1 for h in by_hour if read_n[h] * 2 < planned[h])}


def budget_rows(account: str, name: str, client=None, tries: int = BUDGET_TRIES, sleep=time.sleep) -> list[dict]:
    """The kill-switch budget's actual and forecast spend against its limit (budgets:DescribeBudget,
    us-east-1). Run first in the Health section, with a few quick tries, so a slow S3 scan can
    never starve it. Flags at BUDGET_ACTUAL_FLAG of the limit actual or the forecast at the limit,
    and flags a call that fails, a missing actual or an unusable limit."""
    label = "Kill-switch budget"
    if not account:
        return [row(label, f"{CHECK} - could not read the budget (account id unknown)", True)]
    last = None
    for attempt in range(max(1, tries)):
        try:
            if client is None:
                import boto3
                from botocore.config import Config
                client = boto3.client("budgets", region_name="us-east-1",
                                      config=Config(connect_timeout=2, read_timeout=4, retries={"max_attempts": 1}))
            budget = client.describe_budget(AccountId=account, BudgetName=name)["Budget"]
            break
        except Exception as e:  # noqa: BLE001
            last = e
            if attempt + 1 < tries:
                sleep(1 + attempt)
    else:
        return [row(label, f"{CHECK} - could not read the budget ({type(last).__name__})", True)]
    try:
        limit = Decimal(str(budget["BudgetLimit"]["Amount"]))
    except (KeyError, TypeError, ArithmeticError):
        limit = Decimal(0)
    if not limit.is_finite() or limit <= 0:
        return [row(label, f"{CHECK} - the budget's limit is missing or not above zero", True)]
    spend = budget.get("CalculatedSpend") or {}

    def amount(field):
        try:
            value = Decimal(str((spend.get(field) or {})["Amount"]))
            return value if value.is_finite() and value >= 0 else None
        except (KeyError, TypeError, ArithmeticError):
            return None
    actual, forecast = amount("ActualSpend"), amount("ForecastedSpend")
    if actual is None:
        return [row(label, f"{CHECK} - the budget has no actual spend figure", True)]
    text = f"${actual:.2f} of ${limit:.2f} ({actual / limit:.0%})"
    text += f", forecast ${forecast:.2f}" if forecast is not None else ", no forecast"
    flag = actual >= limit * BUDGET_ACTUAL_FLAG or (forecast is not None and forecast >= limit)
    if flag:
        text = (f"{CHECK} - {text}. Past the limit, uploads, mod uploads and run processing stop on prod "
                "until the functions' concurrency is restored (undo steps: docs/architecture.md)")
    return [row(label, text, flag)]


def _day_name(day: str) -> str:
    return datetime.strptime(day, "%Y-%m-%d").strftime("%a %d %b")


def s3_requests(store, logs, prefix: str, day: str, put, back: int = 6, **limits) -> list[dict]:
    """Yesterday's S3 requests to the data bucket: total, "not found", the top three
    operations, kept as analytics/health/s3-<day>.json.gz and shown next to up to six earlier
    days that were kept. Flagged when the total is over 3x the median of the earlier days
    (at least 3 of them, only those kept as the current estimate), "not found" is over 20% of more
    than 500 requests, or the sample covered the day poorly (an hour unread or under half its plan).
    A sample on its own is never flagged. Counts are scaled estimates (see read_s3_day). `put(store,
    key, bytes)` writes a key whether or not it exists."""
    counted = read_s3_day(logs, prefix, day, **limits)
    if not counted["found"]:
        return [row("S3 requests", f"{CHECK} - no S3 request logs found for {day}", True)]
    if not counted["total"]:
        return [row("S3 requests", f"{CHECK} - no requests dated {day} in "
                    f"{_n(counted['files'])} of {_n(counted['found'])} log files read", True)]
    record = {"day": day, "total": counted["total"], "notFound": counted["notFound"],
              "ops": dict(sorted(counted["ops"].items(), key=lambda kv: (-kv[1], kv[0]))[:10]),
              "estimated": counted["estimated"], "estimate": S3_ESTIMATE_VERSION}
    put(store, S3_KEY.format(day=day), _pack(record))
    earlier = []
    start = datetime.strptime(day, "%Y-%m-%d").replace(tzinfo=timezone.utc).timestamp()
    for n in range(1, back + 1):
        d = datetime.fromtimestamp(start - n * DAY_S, timezone.utc).strftime("%Y-%m-%d")
        got = store.get(S3_KEY.format(day=d))
        if got:
            earlier.append(_unpack(got[0]))
    top = sorted(counted["ops"].items(), key=lambda kv: (-kv[1], kv[0]))[:3]
    text = f"{_n(counted['total'])} on {day}"
    if counted["estimated"]:
        text = f"about {text} (sampled {_n(counted['files'])} of {_n(counted['found'])} log files)"
    text += f", {_n(counted['notFound'])} not found"
    if top:
        text += ", mostly " + ", ".join(f"{op} {_n(n)}" for op, n in top)
    reasons = []
    usual = [d["total"] for d in earlier if d.get("estimate") == S3_ESTIMATE_VERSION]  # older records were unscaled partial counts
    if len(usual) >= S3_SPIKE_MIN_DAYS:
        median = statistics.median(usual)
        if median > 0 and counted["total"] > S3_SPIKE * median:
            reasons.append(f"{counted['total'] / median:.1f}x the usual {_n(round(median))}")
    if counted["unread"] or counted["thin"]:
        reasons.append(f"poor coverage: {counted['unread']} of {counted['hours']} hours unread, "
                       f"{counted['thin']} under half sampled (ran out of time)")
    if counted["total"] > S3_NOT_FOUND_MIN and counted["notFound"] > S3_NOT_FOUND_SHARE * counted["total"]:
        reasons.append(f"{counted['notFound'] * 100 // counted['total']}% not found")
    rows = [row("S3 requests", (f"{CHECK} - " if reasons else "") + text + (f" ({'; '.join(reasons)})" if reasons else ""),
                bool(reasons))]
    if earlier:
        rows.append(row("S3 requests before",
                        " · ".join(f"{_day_name(d['day'])} {'about ' if d.get('estimated') else ''}{_n(d['total'])}" for d in earlier)))
    return rows


# ---------------------------------------------------------------------------
# 3. Mod log health: each mod version's own account of its event log
# ---------------------------------------------------------------------------

LOG_FIELDS = ("runs", "logHealth", "hookFailures", "recorderFatal", "truncated", "cut")


def run_flags(parsed: dict) -> dict:
    """One mod run's contribution to the tally: 1 or 0 per field, from the parsed run."""
    lh = parsed.get("logHealth") if isinstance(parsed.get("logHealth"), dict) else None
    return {"runs": 1, "logHealth": int(bool(lh)),
            "hookFailures": int(bool(lh and lh.get("hookFailures"))),
            "recorderFatal": int(bool(lh and lh.get("recorderFatal"))),
            "truncated": int(bool(lh and lh.get("truncated") is True)),
            "cut": int(bool(parsed.get("logCut")))}


def tally_versions(per_run) -> dict:
    """{version: {field: count}} from (version, flags) pairs."""
    out = {}
    for version, flags in per_run:
        into = out.setdefault(version, dict.fromkeys(LOG_FIELDS, 0))
        for k in LOG_FIELDS:
            into[k] += flags.get(k, 0)
    return out


def merge_log_health(into: dict, result_part) -> None:
    """Add one upload result's "logHealth" ({version: {field: n}}) to `into`; a result without
    it (an older one) or with something malformed adds nothing."""
    if not isinstance(result_part, dict):
        return
    for version, counts in result_part.items():
        if not isinstance(version, str) or not isinstance(counts, dict):
            continue
        row_ = into.setdefault(version, dict.fromkeys(LOG_FIELDS, 0))
        for k in LOG_FIELDS:
            n = counts.get(k)
            if isinstance(n, int) and not isinstance(n, bool):
                row_[k] += n


def _version_order(version: str):
    return tuple(-int(x) for x in re.findall(r"\d+", version)[:4]) or (0,), version


def mod_log_rows(log_health: dict | None) -> list[dict]:
    """Per mod version: runs, how many had a cut-off log, hook failures and a stopped recorder.
    Flagged when over 10% of a version's runs (5 or more) were cut off or had the recorder stop."""
    if not log_health:
        return [row("Mod logs", "no mod runs yesterday")]
    rows = []
    for version in sorted(log_health, key=_version_order):
        c = log_health[version]
        runs = c.get("runs", 0)
        bad = []
        if runs >= MOD_MIN_RUNS:
            if c.get("cut", 0) > MOD_BAD_SHARE * runs:
                bad.append(f"{c['cut'] * 100 // runs}% of logs cut off")
            if c.get("recorderFatal", 0) > MOD_BAD_SHARE * runs:
                bad.append(f"{c['recorderFatal'] * 100 // runs}% had the recorder stop")
        text = (f"{_n(runs)} run(s), {_n(c.get('cut', 0))} log cut off, "
                f"{_n(c.get('hookFailures', 0))} with hook failures, {_n(c.get('recorderFatal', 0))} recorder stopped")
        rows.append(row(f"Mod {version} logs", (f"{CHECK} - " if bad else "") + text + (f" ({'; '.join(bad)})" if bad else ""),
                        bool(bad)))
    return rows


# ---------------------------------------------------------------------------
# 4. Profile rebuilds
# ---------------------------------------------------------------------------

def rebuild_record(summary_: dict, started: float, dry_run: bool) -> dict:
    """The compact record of a rebuild, from rebuild_handler's summary: when it started, how many
    players the first pass rebuilt, how many failed across the passes and by which error code,
    seconds taken, whether the stats were recounted."""
    passes = summary_.get("passes") or []
    codes = collections.Counter()
    failed = 0
    for p in passes:
        failed += len(p.get("failed", []))
        codes.update(p.get("errors") or {})
    rec = {"at": int(started), "dryRun": bool(dry_run), "players": passes[0].get("rebuilt", 0) if passes else 0,
           "failed": failed, "codes": dict(codes), "seconds": summary_.get("elapsedSeconds"),
           "stats": "stats" in summary_}
    if summary_.get("statsError"):
        rec["statsError"] = str(summary_["statsError"])[:60]
    return rec


def rebuild_rows(record: dict | None) -> list[dict]:
    if not record:
        return [row("Last profile rebuild", "no rebuild recorded yet")]
    when = datetime.fromtimestamp(record["at"], timezone.utc).strftime("%d %b %Y %H:%M UTC")
    text = f"{when}{' (dry run)' if record.get('dryRun') else ''}, {_n(record.get('players', 0))} players"
    failed = record.get("failed", 0)
    codes = ", ".join(f"{c} x{n}" for c, n in sorted((record.get("codes") or {}).items(), key=lambda kv: (-kv[1], kv[0])))
    text += f", {_n(failed)} failed" + (f" ({codes})" if codes else "")
    if record.get("seconds") is not None:
        text += f", took {record['seconds']:g}s"
    if record.get("stats") is False and not record.get("dryRun"):
        text += ", site stats not recounted"
    bad = bool(failed or record.get("statsError"))
    if record.get("statsError"):
        text += f", stats recount failed ({record['statsError']})"
    return [row("Last profile rebuild", (f"{CHECK} - " if bad else "") + text, bad)]


# ---------------------------------------------------------------------------
# 5. Scheduled jobs
# ---------------------------------------------------------------------------

def digest_missed(record: dict | None, now: float) -> list[dict]:
    """A flagged row when the digest's own record is older than 30 hours; nothing otherwise
    (and nothing the first time, with no record)."""
    if record and now - record.get("at", now) > DIGEST_MISSED_AFTER_S:
        when = datetime.fromtimestamp(record["at"], timezone.utc).strftime("%d %b %H:%M UTC")
        return [row("Daily digest", f"{CHECK} - yesterday's digest did not run (the last one was {when})", True)]
    return []


def freshness_rows(modified: float | None, now: float) -> list[dict]:
    """The pick model file the daily job replaces: its age, flagged when it was not replaced in 36 hours."""
    if modified is None:
        return [row("Pick model file", f"{CHECK} - not found", True)]
    hours = max(0, round((now - modified) / 3600))
    if now - modified > PICKS_STALE_AFTER_S:
        return [row("Pick model file", f"{CHECK} - last updated {hours} h ago, the daily refresh did not write it", True)]
    return [row("Pick model file", f"updated {hours} h ago")]
