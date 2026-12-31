"""
The morning digest's Health section: plain one-liners about things that can go wrong without
anything failing loudly. Owner-only; nothing here names a player (no Steam IDs, no names).

Each check is its own small function and returns rows, {"label", "text", "flag", "warn"}; `flag` rows
say "check this" and put "health: check this" in the email's subject. `warn` rows (every flagged
one, and some that only need a look) are drawn in the email's warning colour. run_check keeps the
checks independent: one that itself fails becomes a "<check> could not run: <ExceptionName>"
row and never stops the email or the others.

The checks:
  quiet_failures    upload code that catches an error and only logs it (a log line with a key
                    ending "_failed", or a "warning" key), counted over the last day in the
                    Lambda log groups. The nightly benchmark job's time and memory warnings come
                    from the same scan and get their own "Nightly stats job" rows instead.
  upload_stall_rows pages of the upload page that stopped by themselves (counted from the
                    {"upload_stall": reason} lines of /auth/upload-report); never flagged.
  budget_rows       actual and forecast monthly spend against the upload kill switch; it is the
                    burst alarm (the digest no longer scans the S3 access logs).
  mod_log_rows      how many mod runs' own logs were cut off or reported trouble, per mod
                    version (counted as each upload is merged: handler.Spool.health).
  rebuild_rows      the last profile rebuild (handler.rebuild_handler keeps its record).
  digest_missed     the digest keeps the time of each run; the next one notices a missed day.
  freshness_rows    a job that writes a timestamped file the digest can see (the pick model).
  gamma_rows        the test site's throttled calls and function errors; flagged only if
                    the read fails.
The digest adds one row of its own: spirenet.py (is the mod's shipped spirenet version behind).

No new alarms: this is read in the digest, not reacted to.
"""
import collections
import gzip
import json
import re
import threading
import time
from decimal import Decimal
from datetime import datetime, timezone

DAY_S = 24 * 3600
HEALTH_PREFIX = "analytics/health/"
REBUILD_KEY = HEALTH_PREFIX + "rebuild-latest.json.gz"
DIGEST_KEY = HEALTH_PREFIX + "digest-last.json.gz"
PICKS_KEY = "mod/v1/picks.json.gz"

CHECK = "check this"
LOG_PAGES_PER_GROUP = 30       # filter_log_events pages (up to 10,000 events each) read per log group
LOG_BUDGET_S = 25              # the whole log scan stops here
BUDGET_TRIES = 3
BUDGET_ACTUAL_FLAG = Decimal("0.70")      # flag actual spend at this share of the budget's limit
BUDGET_FORECAST_FLAG = Decimal("0.80")    # flag the month's forecast at this share of it
MOD_MIN_RUNS = 5               # a mod version needs this many runs before its share is judged
MOD_BAD_SHARE = 0.10
DIGEST_MISSED_AFTER_S = 30 * 3600
PICKS_STALE_AFTER_S = 36 * 3600


def row(label: str, text: str, flag: bool = False, warn: bool = False) -> dict:
    return {"label": label, "text": text, "flag": bool(flag), "warn": bool(flag or warn)}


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
        if name not in ("get", "put", "delete", "etag", "list", "list_modified"):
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


def shown_rows(health: dict) -> list[dict]:
    """The rows the email carries: the ones needing attention. Healthy ones are left out."""
    return [r for r in health["rows"] if r["flag"] or r.get("warn")]


def heading_line(health: dict) -> str:
    """"All clear" only when the section has no rows to show."""
    if health["flagged"]:
        return f"{health['flagged']} to check"
    return "Nothing urgent" if shown_rows(health) else "All clear"


def text_section(health: dict) -> tuple[str, str]:
    """(heading, body) of the plain-text part."""
    lines = [heading_line(health) + "."]
    lines += [f"- {_line(r)}" + (f"  <- {CHECK}" if r["flag"] and CHECK not in r["text"] else "") for r in shown_rows(health)]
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


# benchmark.py's early warnings, shown as their own plain rows rather than as key names.
NIGHTLY_TIME_KEY = "benchmark_time_high_failed"
NIGHTLY_MEMORY_KEY = "benchmark_memory_high_failed"
NIGHTLY_LABEL = "Nightly stats job"
NIGHTLY_MAX_RESUMES = 8       # benchmark.MAX_RESUMES; a test keeps them equal (the log line has no limit)
NIGHTLY_STALE = "If it runs out, home page and Hall of Fame numbers go stale."


def _amount(v) -> bool:
    """A logged figure that can be shown: a positive number of a believable size."""
    return isinstance(v, (int, float)) and not isinstance(v, bool) and 0 < v < 1e9


def nightly_rows(warnings: list[dict]) -> list[dict]:
    """One flagged row per kind of nightly job warning among the parsed log lines, with the largest
    value logged. A line with a missing or unusable figure gives the row without numbers."""
    publish = [w for w in warnings if w.get(NIGHTLY_TIME_KEY) == "publish"]
    resumes = [w for w in warnings if w.get(NIGHTLY_TIME_KEY) == "resumes"]
    other = [w for w in warnings if NIGHTLY_TIME_KEY in w and w not in publish and w not in resumes]
    memory = [w for w in warnings if NIGHTLY_MEMORY_KEY in w]
    texts = []
    if publish:
        timed = [(w["publish_s"], w["reserve_s"]) for w in publish
                 if _amount(w.get("publish_s")) and _amount(w.get("reserve_s"))]
        if timed:
            took, has = max(timed)
            texts.append(f"its last step took {took / 60:.1f} of the {has / 60:.1f} minutes it has")
        else:
            texts.append("its last step is close to running out of time")
    if resumes:
        counts = [w["resume"] for w in resumes if _amount(w.get("resume")) and isinstance(w["resume"], int)]
        if counts:
            texts.append(f"it had to restart itself {max(counts)} of the {NIGHTLY_MAX_RESUMES} times it can")
        else:
            texts.append("it is close to the most times it can restart itself")
    if other:
        texts.append("it is close to running out of time")
    if memory:
        used = [(w["peak_mb"], w["limit_mb"]) for w in memory
                if _amount(w.get("peak_mb")) and _amount(w.get("limit_mb"))]
        if used:
            peak, limit = max(used)
            texts.append(f"it used {_n(round(peak))} of its {_n(round(limit))} MB of memory")
        else:
            texts.append("it is close to running out of memory")
    return [row(NIGHTLY_LABEL, f"{CHECK} - {t}. {NIGHTLY_STALE}", True) for t in texts]


def quiet_failures(client, groups: list[tuple[str, str]], now: float, pages: int = LOG_PAGES_PER_GROUP,
                   budget_s: float = LOG_BUDGET_S, clock=time.monotonic) -> list[dict]:
    """Counts of quiet failures over the last 24 hours in the Lambda log groups, as
    "name x count (where)", then the nightly job's own rows (nightly_rows), whose two keys are
    not counted. `client` is a CloudWatch Logs client. A group that can't be read, or a
    scan that ran out of pages or time, is said so: a count that might be short is never shown
    as the whole truth."""
    start, end = int((now - DAY_S) * 1000), int(now * 1000)
    counts = collections.Counter()
    where = collections.defaultdict(set)
    problems = []
    nightly = []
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
                    keys = failure_keys(event.get("message", ""))
                    if NIGHTLY_TIME_KEY in keys or NIGHTLY_MEMORY_KEY in keys:
                        nightly.append(json.loads(event["message"].strip()))
                    for key in keys:
                        if key in (NIGHTLY_TIME_KEY, NIGHTLY_MEMORY_KEY):
                            continue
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
    return rows + nightly_rows(nightly)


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
        return [row(STALL_LABEL, text, warn=stopped or bool(total))]
    except Exception as e:  # noqa: BLE001
        return [row(STALL_LABEL, f"could not be read ({type(e).__name__})", warn=True)]


# ---------------------------------------------------------------------------
# 2. Kill-switch budget: the burst alarm
# ---------------------------------------------------------------------------


def budget_rows(account: str, name: str, client=None, tries: int = BUDGET_TRIES, sleep=time.sleep) -> list[dict]:
    """The kill-switch budget's actual and forecast spend against its limit (budgets:DescribeBudget,
    us-east-1). Run first in the Health section, with a few quick tries, so the slower log checks
    can never starve it. Flags at BUDGET_ACTUAL_FLAG of the limit actual or BUDGET_FORECAST_FLAG of it forecast,
    and flags a call that fails, a missing actual or an unusable limit. A forecast below the actual
    spend is left out: AWS's forecast can lag behind it. An unflagged row says the figures lag."""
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
    if forecast is not None and forecast >= actual:
        text += f", forecast ${forecast:.2f}"
    flag = actual >= limit * BUDGET_ACTUAL_FLAG or (forecast is not None and forecast >= limit * BUDGET_FORECAST_FLAG)
    if flag:
        text = f"{CHECK} - {text}. At ${limit:.2f} uploads stop on prod. Undo steps: docs/architecture.md."
    else:
        text += (", no forecast yet" if forecast is None else "") + " (figures lag by up to a day)"
    return [row(label, text, flag)]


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
                        bool(bad), warn=any(c.get(k, 0) for k in ("cut", "hookFailures", "recorderFatal"))))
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
# 5. The test site's Lambda metrics
# ---------------------------------------------------------------------------

GAMMA_THROTTLES_WARN = 10   # a few throttled calls on the test site are routine
METRICS_BUDGET_S = 25  # the gamma reads stop here


def _day_sum(client, metric: str, name: str, now: float) -> int:
    """One function's Sum of an AWS/Lambda metric over the last day."""
    points = client.get_metric_statistics(
        Namespace="AWS/Lambda", MetricName=metric, Dimensions=[{"Name": "FunctionName", "Value": name}],
        StartTime=datetime.fromtimestamp(now - DAY_S, timezone.utc),
        EndTime=datetime.fromtimestamp(now, timezone.utc), Period=DAY_S, Statistics=["Sum"])["Datapoints"]
    return int(sum(p["Sum"] for p in points))


def gamma_rows(client, prefix: str, now: float, budget_s: float = METRICS_BUDGET_S,
               clock=time.monotonic) -> list[dict]:
    """One line: the test site's throttled calls and function errors over the last day, summed over
    the functions whose names start with `prefix`. The counts are never flagged and nothing emails
    about them; a read that fails or runs past `budget_s` raises, which run_check flags."""
    deadline = clock() + budget_s
    totals = {}
    for metric in ("Throttles", "Errors"):
        names, token = set(), None
        while True:
            if clock() > deadline:
                raise TimeoutError("gamma metrics took too long")
            args = {"Namespace": "AWS/Lambda", "MetricName": metric}
            if token:
                args["NextToken"] = token
            page = client.list_metrics(**args)
            for m in page.get("Metrics", []):
                dims = m.get("Dimensions", [])
                # FunctionName alone: the per-version and per-alias series repeat the same calls
                if len(dims) == 1 and dims[0]["Name"] == "FunctionName" and dims[0]["Value"].startswith(prefix):
                    names.add(dims[0]["Value"])
            token = page.get("NextToken")
            if not token:
                break
        totals[metric] = 0
        for name in sorted(names):
            if clock() > deadline:
                raise TimeoutError("gamma metrics took too long")
            totals[metric] += _day_sum(client, metric, name, now)
    return [row("Test site (gamma)", f"{_n(totals['Throttles'])} throttled calls, "
                                     f"{_n(totals['Errors'])} function errors in the last 24 hours", warn=totals["Errors"] > 0 or totals["Throttles"] >= GAMMA_THROTTLES_WARN)]


# ---------------------------------------------------------------------------
# 6. Scheduled jobs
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
