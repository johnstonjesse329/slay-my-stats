"""One command that checks prod's health with a fixed list of numbered checks.

    infra\\.venv\\Scripts\\python.exe tools/prod_check.py [--since 24h|90m|2d|<ISO time>] [--json]
    infra\\.venv\\Scripts\\python.exe tools/prod_check.py --against <before.json> [--json]

--against takes an earlier run's --json output (say, from before a release) and reports only what changed; the
window starts at that report's "now". A "state" check's failing item is NEW when it was not failing before; an
"event" check's is NEW whenever it happens in the new window (an item it marks as state, like a missing
alert topic, counts as a state check's). A check that SKIPs or crashes in the new run,
or an unusable before report, is COULD NOT CHECK. Exit 0 nothing new, 1 something NEW, 2 COULD NOT
CHECK and nothing NEW. compare(before, after) does the same in-process.

Read-only: AWS reads through boto3, so it runs on the infra venv's python (profile AWS_PROFILE, default
sms-claude; region us-west-2, and us-east-1 for the two CloudFront edge alarms), plain GETs of the public site,
git fetches, and the local Task Scheduler. Checks run side by side, as do their log reads (at most LOG_REQUESTS
requests at once and LOG_RATE a second, retries included). Every list is read to its last page, and a read that
fails or is incomplete fails its check as crashed. Nothing is written. Check 1 reads gamma's session key to
mint a cookie for the gate probe; it is never printed.

Why it exists: ad-hoc checks missed the CloudWatch alarm history and the SNS sends, so a LambdaErrors alarm
fired and was only found later. The list below is fixed and numbered (CHECKS); every run prints one
PASS / FAIL / SKIP line with one line of evidence per check, then a summary that says how many checks ran
against how many are expected. A check that raises counts as a FAIL for that check, and a check missing from
the run fails the whole run. Exit code 0 only when nothing FAILed.

Prod and gamma tell apart by name: prod's resources start "SlayMyStatsStack-", gamma's "SlayMyStatsGammaStack-".
Gamma problems are reported as notes, never failures; prod's fail the run.

Checks: 1 versions, 2 site, 3 alarms now, 4 alarm history, 5 SNS, 6 Lambda errors/throttles, 7 log error scan,
8 upload stalls, 9 mod and site upload counts, 10 hourly build watch (Task Scheduler "SlayMyStats build watch").
"""
from __future__ import annotations

import argparse
import ast
import collections
import datetime as dt
import json
import math
import os
import re
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(HERE))

PASS, FAIL, SKIP = "PASS", "FAIL", "SKIP"
REGION, EDGE_REGION = "us-west-2", "us-east-1"
PROD_PREFIX, GAMMA_PREFIX = "SlayMyStatsStack-", "SlayMyStatsGammaStack-"
SITE = "https://slay-my-stats.com"
GAMMA_HOST = "gamma.slay-my-stats.com"
TASK_NAME = "SlayMyStats build watch"
WATCH_MAX_AGE_S = 2 * 3600
# What a failed prod invocation leaves in its log. The stack's ProdLambdaErrors metric filter
# (PROD_LAMBDA_ERROR_TERMS in infra/slay_my_stats/slay_my_stats_stack.py) counts exactly these terms, so this
# list and the stack's must match; tools/test_prod_check.py fails when they differ. The routine
# "run.help invariant broken" ERROR lines carry none of them and are counted apart (INVARIANT_PATTERN).
FAILURE_TERMS = ("Traceback (most recent call last)", "Status: error", "Status: timeout",
                 "Task timed out", "Runtime.", "Runtime exited")
ERROR_PATTERN = " ".join(f'?"{t}"' for t in FAILURE_TERMS)
PROD_ERRORS_METRIC = "ProdLambdaErrors"
METRIC_NAMESPACE = "slay-my-stats"
INVARIANT_PATTERN = '"run.help invariant"'
STALL_PATTERN = "{ $.upload_stall = * }"
REQUEST_PATTERN = "{ $.status = * }"
MAX_EVENTS = 20000   # more events than this in one group fails the check; nothing is cut off silently
LOG_REQUESTS = 6     # filter_log_events requests in flight at once
# filter_log_events requests sent a second. The quota is 10 a second per account and region (service-quotas, service
# "logs", not adjustable), shared with every other reader, so one run takes half of it.
LOG_RATE = 5
MAX_ATTEMPTS = 12    # tries per request before a throttle fails the check
METRIC_BATCH = 500   # the most queries one get_metric_data call takes
AWS_CLIENTS = (("cloudwatch", REGION), ("cloudwatch", EDGE_REGION), ("logs", REGION), ("lambda", REGION),
               ("sns", REGION))
STACK_FILE = ROOT / "infra" / "slay_my_stats" / "slay_my_stats_stack.py"
EDGE_FILE = ROOT / "infra" / "slay_my_stats" / "edge_alarms_stack.py"


LOG_RETENTION_HELPER = re.compile(r"^/aws/lambda/SlayMyStatsStack-LogRetention[0-9a-f]+-[A-Za-z0-9]+$")


def stage_of(name: str) -> str:
    """Gamma's prefix first: "SlayMyStatsStack-" is not a prefix of "SlayMyStatsGammaStack-"."""
    n = name.lstrip("/").removeprefix("aws/lambda/")
    if n.startswith(GAMMA_PREFIX):
        return "gamma"
    if n.startswith(PROD_PREFIX):
        return "prod"
    return "other"


def module_constants(path: Path, *names: str) -> dict:
    """Constants read from a stack file's source (no CDK import), so the names follow the code."""
    out = {}
    for node in ast.parse(path.read_text(encoding="utf-8")).body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name) \
                and node.targets[0].id in names:
            try:
                out[node.targets[0].id] = ast.literal_eval(node.value)
            except ValueError:
                pass
    missing = [n for n in names if n not in out]
    if missing:
        raise RuntimeError(f"{path.name}: could not read {', '.join(missing)}")
    return out


def stack_alarm_thresholds() -> dict:
    """ModRefusals / SiteUploadRefusals thresholds as (count, minutes), read from the stack source."""
    src = STACK_FILE.read_text(encoding="utf-8")
    out = {}
    for name, key in (("MOD_REFUSALS_ALARM", "mod"), ("SITE_UPLOAD_REFUSALS_ALARM", "site")):
        m = re.search(rf"^{name}\s*=\s*\((\d+),\s*Duration\.(minutes|hours)\((\d+)\)\)", src, re.M)
        if not m:
            raise RuntimeError(f"stack: could not read {name}")
        out[key] = (int(m.group(1)), int(m.group(3)) * (60 if m.group(2) == "hours" else 1))
    return out


def expected_alarms() -> dict:
    """The prod alarm inventory read from the stack source: {"west": [names], "edge": [full names]}.
    A west alarm's real name is SlayMyStatsStack-<name>Alarm<8 hex>-<suffix>."""
    src = STACK_FILE.read_text(encoding="utf-8")
    names = set(re.findall(r'^\s+"(Mod\w+)": \(', src, re.M))                      # mod_alarms keys
    names |= set(re.findall(r'^\s+self, "(\w+)Alarm",', src, re.M))                  # SiteUploadRefusals
    block = re.search(r"# \(name, metric, threshold, what\)\n\s+alarms = \((.*?)\n\s+\)\n\s+for name,", src, re.S)
    if not block:
        raise RuntimeError("stack: could not find the alarms list")
    names |= set(re.findall(r'^\s+\("(\w+)",', block.group(1), re.M))
    # Mod alarms are created in a loop: keep only ModRequests / ModRefusals (the dict keys), not other "Mod..." text.
    names = {n for n in names if not n.startswith("Mod") or n in ("ModRequests", "ModRefusals")}
    edge = module_constants(EDGE_FILE, "EDGE_ALARM_PREFIX", "EDGE_ALARMS")
    return {"west": sorted(names), "edge": [edge["EDGE_ALARM_PREFIX"] + n for n in edge["EDGE_ALARMS"]]}


def west_alarm_regex(name: str) -> re.Pattern:
    return re.compile(rf"^{re.escape(PROD_PREFIX)}{re.escape(name)}Alarm[0-9A-F]{{8}}-[A-Za-z0-9]+$")


def metric_period(since: dt.datetime, now: dt.datetime, today: dt.datetime | None = None) -> int:
    """A get-metric-statistics period valid for the window: a multiple of 60, at most 1440 datapoints, and a
    multiple of 3600 once the start is more than 15 days old (CloudWatch keeps finer data only that long).
    `now` ends the window; `today` is the real current time the start's age is counted from (default `now`)."""
    window = max(60, int((now - since).total_seconds()))
    period = max(300, math.ceil(window / 1440 / 60) * 60)
    if ((today or now) - since).days >= 15:
        period = math.ceil(period / 3600) * 3600
    return period


def parse_since(text: str, now: dt.datetime) -> dt.datetime:
    m = re.fullmatch(r"(\d+)([mhd])", text.strip())
    if m:
        unit = {"m": "minutes", "h": "hours", "d": "days"}[m.group(2)]
        return now - dt.timedelta(**{unit: int(m.group(1))})
    t = dt.datetime.fromisoformat(text.strip().replace("Z", "+00:00"))
    return t if t.tzinfo else t.replace(tzinfo=dt.timezone.utc)


def iso(t: dt.datetime) -> str:
    return t.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def ms(t: dt.datetime) -> int:
    return int(t.timestamp() * 1000)


def parse_ts(value) -> dt.datetime:
    if isinstance(value, dt.datetime):
        return value.astimezone(dt.timezone.utc)
    if isinstance(value, (int, float)):
        return dt.datetime.fromtimestamp(value, dt.timezone.utc)
    return dt.datetime.fromisoformat(str(value).replace("Z", "+00:00")).astimezone(dt.timezone.utc)


def side_by_side(fn, items) -> list:
    """[fn(item)] run on threads, results in item order; the first failing item (in that order) raises."""
    items = list(items)
    if not items:
        return []
    with ThreadPoolExecutor(len(items)) as pool:
        return list(pool.map(fn, items))


# ---------------------------------------------------------------------------
# What the checks read. Tests swap these for fakes; nothing else touches the outside world.

_CLIENTS: dict = {}


class RateLimiter:
    """Spaces the returns of wait() at least 1/rate seconds apart, across threads. No bursts: a slot is taken at
    the time a caller actually goes, so callers that overslept cannot fire together."""

    def __init__(self, rate: float, clock: Callable = time.monotonic, sleep: Callable = time.sleep):
        self.gap, self.clock, self.sleep = 1 / rate, clock, sleep
        self.next, self.lock = 0.0, threading.Lock()

    def wait(self) -> None:
        while True:
            with self.lock:
                now = self.clock()
                if now >= self.next:
                    self.next = now + self.gap
                    return
                pause = self.next - now
            self.sleep(pause)


LOG_LIMITER = RateLimiter(LOG_RATE)


def before_log_send(**_) -> None:
    """botocore calls this before every attempt, retries too. It returns None so the request is still sent."""
    LOG_LIMITER.wait()


def connect() -> None:
    """One boto3 client per service and region, made before any thread starts (a session is not thread-safe,
    its clients are). Credentials are found in the CLI's order: keys in the environment win, else the profile
    AWS_PROFILE (default sms-claude)."""
    import boto3
    from botocore.config import Config
    import ship
    # Not Session(profile_name=...): naming the profile there makes boto3 ignore keys in the environment.
    ship.default_aws_profile(os.environ)
    session = boto3.Session()
    # "adaptive" also slows a client down once AWS throttles it, say when another run shares the quota.
    config = Config(retries={"mode": "adaptive", "total_max_attempts": MAX_ATTEMPTS}, connect_timeout=10, read_timeout=20,
                    max_pool_connections=20)
    for service, region in AWS_CLIENTS:
        _CLIENTS[service, region] = session.client(service, region_name=region, config=config)
    _CLIENTS["logs", REGION].meta.events.register("before-send.cloudwatch-logs.FilterLogEvents", before_log_send)


def aws_call(region: str, service: str, operation: str, **params) -> dict:
    """One read-only AWS request: one page of a list. Throttling (after the retries), denial and timeouts raise."""
    return getattr(_CLIENTS[service, region], operation)(**params)


def http_get(url: str):
    import smoke_site
    return smoke_site.get(url)


def site_problems(base: str, path: str | None) -> list[str]:
    import smoke_site
    if path is None:
        return smoke_site.check_data(base, None)
    return smoke_site.check_page(base, path)


def gate_problems(host: str) -> list[str]:
    import smoke_site
    return smoke_site.check_gamma_gate(host)


def git_tip(branch: str) -> str:
    import whats_at
    return whats_at.fetch_branch(branch)


def served_stamp(stage: str) -> dict:
    import whats_at
    return whats_at.read_stamp(stage)


def task_info() -> dict:
    """LastRunTime (UTC ISO) and LastTaskResult of the build watch's scheduled task, from PowerShell."""
    script = (f"$t = Get-ScheduledTask -TaskName '{TASK_NAME}' -ErrorAction Stop; "
              "$i = $t | Get-ScheduledTaskInfo; "
              "@{state=[string]$t.State; last=$i.LastRunTime.ToUniversalTime().ToString('o'); "
              "result=[int]$i.LastTaskResult} | ConvertTo-Json -Compress")
    r = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", script], capture_output=True,
                       text=True, timeout=60, stdin=subprocess.DEVNULL)
    if r.returncode:
        msg = (r.stderr or "").strip().splitlines()
        raise LookupError(msg[0][:160] if msg else "task not found")
    return json.loads(r.stdout)


@dataclass
class Ctx:
    since: dt.datetime
    now: dt.datetime
    aws: Callable = aws_call
    http_get: Callable = http_get
    site_problems: Callable = site_problems
    gate_problems: Callable = gate_problems
    git_tip: Callable = git_tip
    served_stamp: Callable = served_stamp
    task_info: Callable = task_info
    cache: dict = field(default_factory=dict)
    notes: set = field(default_factory=set)
    today: dt.datetime | None = None   # the real current time, when `now` (the window's end) is in the past
    log_slots: threading.Semaphore = field(default_factory=lambda: threading.Semaphore(LOG_REQUESTS))
    locks: dict = field(default_factory=dict)

    def __post_init__(self):
        self.today = self.today or self.now

    def once(self, key, fn):
        """fn()'s value, fetched once however many threads ask; a failed fetch is not cached."""
        with self.locks.setdefault(key, threading.Lock()):   # setdefault is atomic
            if key not in self.cache:
                self.cache[key] = fn()
            return self.cache[key]

    def pages(self, region: str, service: str, operation: str, key: str, token: str = "NextToken", next_token: str = "",
              **params):
        """Every page of a list call. `token` is the request's page parameter, `next_token` the response's when it
        is named differently. An empty page can still carry a token. AWS sends the list's `key` even when it is
        empty, so an answer without it is not one (say, an HTTP 200 HTML page) and raises."""
        seen = set()
        while True:
            page = self.aws(region, service, operation, **params)
            if key not in page:
                raise RuntimeError(f"{service} {operation} answered without {key}")
            yield page
            more = page.get(next_token or token)
            if not more:
                return
            if more in seen:
                raise RuntimeError(f"{service} {operation} repeated a page token")
            seen.add(more)
            params[token] = more

    def listed(self, region: str, service: str, operation: str, key: str, **kw) -> list:
        return [item for page in self.pages(region, service, operation, key, **kw) for item in page[key]]

    # shared reads -----------------------------------------------------------
    def alarms(self) -> list[dict]:
        """One entry per expected prod alarm: the real alarm (plus _region) or a MISSING stand-in."""
        def read():
            inv = expected_alarms()
            west, edge_alarms = side_by_side(
                lambda a: self.listed(a[0], "cloudwatch", "describe_alarms", "MetricAlarms", **a[1]),
                [(REGION, {}), (EDGE_REGION, {"AlarmNames": inv["edge"]})])
            out = []
            for name in inv["west"]:
                hits = [a for a in west if west_alarm_regex(name).match(a["AlarmName"])]
                out.append({**hits[0], "_region": REGION, "_expected": name} if len(hits) == 1 else
                           {"AlarmName": name, "StateValue": "MISSING" if not hits else f"DUPLICATE x{len(hits)}",
                            "_region": REGION, "_expected": name})
            edge = {a["AlarmName"]: a for a in edge_alarms}
            for name in inv["edge"]:
                out.append({**edge[name], "_region": EDGE_REGION, "_expected": name} if name in edge else
                           {"AlarmName": name, "StateValue": "MISSING", "_region": EDGE_REGION, "_expected": name})
            return out
        return self.once("alarms", read)

    def log_group_records(self) -> list[dict]:
        return self.once("group_records", lambda: self.listed(REGION, "logs", "describe_log_groups", "logGroups",
                                                              token="nextToken"))

    def log_groups(self) -> list[str]:
        return self.once("groups", lambda: sorted(g["logGroupName"] for g in self.log_group_records()))

    def retention_days(self, group: str):
        """The group's retentionInDays, or None when it never expires (the field is absent)."""
        for g in self.log_group_records():
            if g["logGroupName"] == group:
                return g.get("retentionInDays")
        return None

    def prod_group(self, part: str) -> str:
        """The one prod log group whose name is SlayMyStatsStack-<part><8 hex>-<suffix>; zero or several is an error."""
        rx = re.compile(rf"^{re.escape(PROD_PREFIX)}{re.escape(part)}[0-9A-F]{{8}}-[A-Za-z0-9]+$")
        hits = [g for g in self.log_groups() if rx.match(g)]
        if len(hits) != 1:
            raise RuntimeError(f"expected exactly one prod {part}, found {len(hits)}")
        return hits[0]

    def filter_events(self, group: str, pattern: str) -> list[dict]:
        """Every matching event in the window. Hitting MAX_EVENTS is a failure.
        CloudWatch silently returns nothing for expired events, so a prod group whose retention is shorter than
        the window cannot be judged: that raises (the check FAILs) instead of reporting a quiet log."""
        days = self.retention_days(group)
        start = self.since
        if days and stage_of(group) == "prod" and self.since < self.today - dt.timedelta(days=days):
            if LOG_RETENTION_HELPER.match(group):
                # The CDK helper only runs during deploys and keeps one day: scan what it still holds.
                start = min(self.now, self.today - dt.timedelta(days=days))
                self.notes.add(f"LogRetention helper scanned for its last {days} day{'s' if days != 1 else ''} only")
            else:
                    raise RuntimeError(f"window starts {iso(self.since)}, before {group} retention of {days} days; "
                                   f"events older than that are gone, so the log cannot be judged")
        # One chain of pages per group: splitting the window into slices only adds requests against LOG_RATE.
        events, pages = [], self.pages(REGION, "logs", "filter_log_events", "events", token="nextToken", logGroupName=group,
                                       startTime=ms(start), endTime=ms(self.now), filterPattern=pattern)
        while True:
            with self.log_slots:
                page = next(pages, None)
            if page is None:
                break
            events += page["events"]
            if len(events) >= MAX_EVENTS:
                raise RuntimeError(f"truncated at {len(events)} events in {group}")
        if len({e["eventId"] for e in events}) != len(events):
            raise RuntimeError(f"the same event was read twice from {group}")
        return events

    def metrics(self, region: str, queries: list) -> list[tuple[float, int]]:
        """(sum, datapoint count) over the window for each (namespace, metric, dimension or None). A count of 0
        means CloudWatch returned nothing, which callers must say out loud rather than treat as a quiet zero where
        datapoints are expected. An answer that is missing, partial or carries a message raises."""
        period = metric_period(self.since, self.now, self.today)
        out = []
        for first in range(0, len(queries), METRIC_BATCH):
            batch = [{"Id": f"m{i}", "MetricStat": {
                "Metric": {"Namespace": namespace, "MetricName": metric,
                           "Dimensions": [{"Name": dim[0], "Value": dim[1]}] if dim else []},
                "Period": period, "Stat": "Sum"}}
                for i, (namespace, metric, dim) in enumerate(queries[first:first + METRIC_BATCH])]
            values, status = collections.defaultdict(list), {}
            for page in self.pages(region, "cloudwatch", "get_metric_data", "MetricDataResults", MetricDataQueries=batch,
                                   StartTime=self.since.replace(microsecond=0),
                                   EndTime=self.now.replace(microsecond=0)):
                results = page["MetricDataResults"]
                messages = page.get("Messages", []) + [m for r in results for m in r.get("Messages", [])]
                if messages:
                    raise RuntimeError(f"get_metric_data: {str(messages[0])[:160]}")
                for r in results:
                    values[r["Id"]] += r.get("Values", [])
                    status[r["Id"]] = r.get("StatusCode")   # the last page's status is the final one
            for q in batch:
                name = f"{q['MetricStat']['Metric']['MetricName']} ({q['Id']})"
                if q["Id"] not in status:
                    raise RuntimeError(f"get_metric_data returned no answer for {name}")
                if status[q["Id"]] != "Complete":
                    raise RuntimeError(f"get_metric_data answer for {name} is {status[q['Id']]}, not Complete")
                out.append((sum(values[q["Id"]]), len(values[q["Id"]])))
        return out

    def history(self) -> list[dict]:
        """StateUpdate and Action items for the expected prod alarms only, in both regions."""
        def read():
            mine = {(a["_region"], a["AlarmName"]) for a in self.alarms() if a["StateValue"] != "MISSING" and not a["StateValue"].startswith("DUPLICATE")}
            def one(query):
                region, kind = query
                items = self.listed(region, "cloudwatch", "describe_alarm_history", "AlarmHistoryItems",
                                    HistoryItemType=kind, StartDate=self.since.replace(microsecond=0),
                                    EndDate=self.now.replace(microsecond=0))
                return [{**i, "_region": region} for i in items if (region, i["AlarmName"]) in mine]
            queries = [(region, kind) for region in (REGION, EDGE_REGION) for kind in ("StateUpdate", "Action")]
            return [item for items in side_by_side(one, queries) for item in items]
        return self.once("history", read)


# ---------------------------------------------------------------------------
# The checks. Each returns (status, one evidence line[, failing items: stable keys, no counts or times]).

class State(str):
    """A failing item of an "event" check that says how things are now, not that something happened."""


def check_versions(ctx: Ctx):
    """Prod must serve origin/main's tip. Gamma drifting from origin/gamma is a note, not a prod failure."""
    main, gamma = ctx.git_tip("main"), ctx.git_tip("gamma")
    notes, prod_bad, drift, unreadable = [], [], [], []
    for stage, tip, branch in (("prod", main, "origin/main"), ("gamma", gamma, "origin/gamma")):
        try:
            served = ctx.served_stamp(stage)["commit"]
        except Exception as e:  # noqa: BLE001 - gamma sits behind a sign-in gate; say why it could not be read
            notes.append(f"{stage} deployed UNREADABLE ({str(e)[:80]})")
            (prod_bad if stage == "prod" else unreadable).append(stage)
            continue
        if served == tip:
            notes.append(f"{stage} {served[:7]} == {branch}")
        else:
            notes.append(f"{stage} serves {served[:7]} but {branch} is {tip[:7]}")
            (prod_bad if stage == "prod" else drift).append(notes[-1])
    if prod_bad:
        return FAIL, "; ".join(notes), ["prod"]
    if unreadable:
        return SKIP, "; ".join(notes) + " (gamma's build.json needs the gamma session cookie from the main checkout)"
    if drift:
        return PASS, "; ".join(notes) + " (gamma drift: not a prod failure)"
    return PASS, "; ".join(notes)


def check_site(ctx: Ctx):
    problems, bad_paths = [], []
    for path in ("/", "/u/smoke"):
        found = ctx.site_problems(SITE, path)
        problems += [f"{path}: {p}" for p in found]
        bad_paths += [path] if found else []
    data = ctx.site_problems(SITE, None)
    problems += data
    bad_paths += ["catalog"] if data else []
    try:
        gate = ctx.gate_problems(GAMMA_HOST)
        gamma = "gamma sign-in gate holds" if not gate else f"gamma note: {gate[0][:80]}"
    except Exception as e:  # noqa: BLE001
        gamma = f"gamma note: unreachable ({str(e)[:60]})"
    if problems:
        return FAIL, f"{len(problems)} problem(s): {problems[0][:160]}", bad_paths
    return PASS, f"home, /u/ page and catalog.json answer 200 on slay-my-stats.com; {gamma}"


def check_alarms_now(ctx: Ctx):
    """Every alarm in the stack's inventory (8 west + 2 edge) exists, has actions enabled and is OK."""
    alarms = ctx.alarms()
    bad, keys = [], []
    for a in alarms:
        if a["StateValue"] in ("MISSING",) or a["StateValue"].startswith("DUPLICATE"):
            bad.append(f"{a['_expected']}={a['StateValue']}")
            keys.append(a["_expected"])
        else:
            if a["StateValue"] != "OK":
                bad.append(f"{a['AlarmName']}={a['StateValue']}")
                keys.append(a["_expected"])
            if a.get("ActionsEnabled") is False:
                bad.append(f"{a['AlarmName']} actions DISABLED")
                keys.append(f"{a['_expected']} actions disabled")
    if bad:
        return FAIL, f"{len(bad)} problem(s) in {len(alarms)} expected alarms: " + ", ".join(bad), keys
    return PASS, f"all {len(alarms)} expected alarms present, actions enabled, OK ({len(alarms) - 2} us-west-2 + 2 edge in us-east-1)"


def _to_alarm(item: dict) -> bool:
    try:
        return json.loads(item.get("HistoryData") or "{}")["newState"]["stateValue"] == "ALARM"
    except (ValueError, KeyError, TypeError):
        return bool(re.search(r"to ALARM\b", item.get("HistorySummary", "")))


def history_findings(ctx: Ctx):
    """(ALARM transitions, successful SNS actions, failed actions), each as (alarm, time, summary)."""
    to_alarm, sent, failed = [], [], []
    for i in ctx.history():
        row = (i["AlarmName"], parse_ts(i["Timestamp"]).strftime("%Y-%m-%d %H:%M:%SZ"), i.get("HistorySummary", ""))
        summary = row[2]
        if i.get("HistoryItemType") == "StateUpdate" and _to_alarm(i):
            to_alarm.append(row)
        elif i.get("HistoryItemType") == "Action":
            if summary.startswith("Failed to execute action"):
                failed.append(row)
            elif summary.startswith("Successfully executed action") and ":sns:" in summary:
                sent.append(row)
    return to_alarm, sent, failed


def check_alarm_history(ctx: Ctx):
    to_alarm, sent, failed = history_findings(ctx)
    if to_alarm or failed:
        bits = [f"{n} {t} {s[:70]}" for n, t, s in to_alarm + failed]
        names = {a["AlarmName"]: a["_expected"] for a in ctx.alarms()}
        keys = [names.get(n, n) for n, _, _ in to_alarm] + [f"{names.get(n, n)} action failed" for n, _, _ in failed]
        return (FAIL, f"{len(to_alarm)} ALARM transition(s), {len(sent)} sns action(s) ok, {len(failed)} failed: "
                + " | ".join(bits[:5]), keys)
    return PASS, f"no ALARM transitions and no failed actions since {iso(ctx.since)} ({len(ctx.history())} history items read)"


def alert_topics(ctx: Ctx) -> list[tuple[str, str]]:
    out = ctx.listed(REGION, "sns", "list_topics", "Topics")
    names = [t["TopicArn"].rsplit(":", 1)[-1] for t in out]
    rx = re.compile(rf"^{re.escape(PROD_PREFIX)}AlertTopic[0-9A-F]{{8}}-[A-Za-z0-9]+$")
    return [(REGION, n) for n in names if rx.match(n)]


def check_sns(ctx: Ctx):
    topics = alert_topics(ctx)
    if len(topics) != 1:
        return FAIL, f"expected exactly one prod AlertTopic, found {len(topics)}", [State("AlertTopic missing or duplicated")]
    region, name = topics[0]
    (published, p_points), (failed_n, f_points) = ctx.metrics(
        region, [("AWS/SNS", m, ("TopicName", name))
                 for m in ("NumberOfMessagesPublished", "NumberOfNotificationsFailed")])
    to_alarm, sent, _ = history_findings(ctx)
    line = (f"published {int(published)}{'' if p_points else ' (no datapoints)'}, failed {int(failed_n)}"
            f"{'' if f_points else ' (no datapoints)'}; expected-alarm history: {len(to_alarm)} ALARM, {len(sent)} sns sends")
    if failed_n:
        return FAIL, line, ["notifications failed"]
    if published and not to_alarm and not sent:
        return FAIL, line + " (messages published with no matching alarm history)", ["published without alarm history"]
    if (to_alarm or sent) and not published:
        return FAIL, line + " (alarm history shows sends but the topic published none)", ["sends not published"]
    return PASS, line


def lambda_names(ctx: Ctx) -> list[str]:
    return ctx.once("fns", lambda: sorted(f["FunctionName"] for f in ctx.listed(
        REGION, "lambda", "list_functions", "Functions", token="Marker", next_token="NextMarker")))


def check_lambda(ctx: Ctx):
    """Errors/Throttles per prod function. A response with no datapoints is how CloudWatch says zero for
    these two metrics, and the evidence says so. Gamma's are a note. ProdLambdaErrors is the metric behind
    the (prod-scoped) LambdaErrors alarm."""
    prod = silent = 0
    gamma_errors = 0
    problems, keys = [], []
    fns = [fn for fn in lambda_names(ctx) if stage_of(fn) != "other"]
    queries = [("AWS/Lambda", what, ("FunctionName", fn)) for fn in fns for what in ("Errors", "Throttles")]
    queries.append((METRIC_NAMESPACE, PROD_ERRORS_METRIC, None))
    answers = ctx.metrics(REGION, queries)
    for i, fn in enumerate(fns):
        stage = stage_of(fn)
        (errs, e_pts), (thr, t_pts) = answers[2 * i], answers[2 * i + 1]
        if stage == "prod":
            prod += 1
            silent += (not e_pts) + (not t_pts)
            if errs or thr:
                problems.append(f"{fn.removeprefix(PROD_PREFIX)[:40]} errors={int(errs)} throttles={int(thr)}")
                keys += [f"{fn.removeprefix(PROD_PREFIX)} {what}" for what, n in (("errors", errs), ("throttles", thr)) if n]
        else:
            gamma_errors += int(errs + thr)
    metric, m_pts = answers[-1]
    metric_text = f"{PROD_ERRORS_METRIC} {int(metric)}" + ("" if m_pts else " (no datapoints: none logged, or the metric is not deployed yet)")
    note = f"gamma errors: {gamma_errors}; {metric_text}"
    if not prod:
        return FAIL, "no prod Lambda functions found", [State("no prod functions")]
    if problems or metric:
        keys += [PROD_ERRORS_METRIC] if metric else []
        return FAIL, f"{len(problems)} of {prod} prod functions: " + "; ".join(problems[:5]) + f"; {note}", keys
    return PASS, (f"0 errors and 0 throttles across {prod} prod functions (no datapoints = zero for these metrics: "
                  f"{silent} empty answers); {note}")


def check_log_scan(ctx: Ctx):
    prod_counts, gamma_counts = {}, 0
    groups = [g for g in ctx.log_groups() if stage_of(g) != "other"]
    scanned = len(groups)
    for g, n in zip(groups, side_by_side(lambda g: len(ctx.filter_events(g, ERROR_PATTERN)), groups)):
        if stage_of(g) == "prod":
            if n:
                prod_counts[g] = n
        else:
            gamma_counts += n
    invariants = len(ctx.filter_events(ctx.prod_group("ProcessLogGroup"), INVARIANT_PATTERN))
    info = f"INFO run.help invariant lines (prod Process): {invariants}; gamma matches: {gamma_counts}"
    if not scanned:
        return FAIL, "no log groups found", [State("no log groups")]
    if prod_counts:
        top = ", ".join(f"{g.split('-')[1][:28]}={n}" for g, n in prod_counts.items())
        keys = [re.sub(r"[0-9A-F]{8}$", "", g.split("-")[1]) for g in prod_counts]
        return FAIL, f"{sum(prod_counts.values())} failure line(s) in prod groups: {top}; {info}", keys
    note = "".join(f"; {n}" for n in sorted(ctx.notes))
    return PASS, f"none of {len(FAILURE_TERMS)} failure terms in {scanned} groups; {info}{note}"


def check_stalls(ctx: Ctx):
    group = ctx.prod_group("IngestLogGroup")
    reasons = collections.Counter()
    for e in ctx.filter_events(group, STALL_PATTERN):
        try:
            reasons[str(json.loads(e["message"]).get("upload_stall"))] += 1
        except (ValueError, AttributeError, KeyError):
            continue
    total = sum(reasons.values())
    detail = ", ".join(f"{k} x{n}" for k, n in reasons.most_common(5)) or "none"
    # The ingest code treats stall counts as advisory (health.upload_stall_rows never flags them): INFO only.
    return PASS, f"INFO {total} upload_stall report(s) ({detail}); advisory, the code never flags them"


def classify(line: dict, via: str):
    s, code = line.get("status"), line.get("code")
    if not isinstance(s, int):
        return None
    if s < 400:
        return "accepted"
    if s >= 500:
        return "failed"
    if via == "mod" and s == 429 and code == "cooldown":
        return "cooldown"
    if code in ("cooldown", "conflict") and via == "site":
        return "cooldown"
    return "refused"


def counts_alarm_refusal(line: dict, via: str) -> bool:
    """The stack's own metric filters: what ModRefusals / SiteUploadRefusals count."""
    s, code = line.get("status"), line.get("code")
    if not isinstance(s, int):
        return False
    if via == "mod":
        return s in (401, 403) or s >= 500 or (s == 429 and code != "cooldown")
    return s >= 400 and code not in ("cooldown", "conflict")


def worst_window(times_ms: list[int], minutes: int) -> int:
    ts = sorted(times_ms)
    width, best, lo = minutes * 60000, 0, 0
    for hi, t in enumerate(ts):
        while t - ts[lo] >= width:
            lo += 1
        best = max(best, hi - lo + 1)
    return best


def check_uploads(ctx: Ctx):
    thresholds = stack_alarm_thresholds()
    parts, bad, keys = [], [], []
    vias = (("mod", "ModIngestLogGroup"), ("site", "IngestLogGroup"))
    logs = side_by_side(lambda v: ctx.filter_events(ctx.prod_group(v[1]), REQUEST_PATTERN), vias)
    for (via, _), events in zip(vias, logs):
        tally, refusal_times = collections.Counter(), []
        for e in events:
            try:
                line = json.loads(e["message"])
            except ValueError:
                continue
            if not isinstance(line, dict) or line.get("via") != via:
                continue
            kind = classify(line, via)
            if kind:
                tally[kind] += 1
            if counts_alarm_refusal(line, via):
                refusal_times.append(e["timestamp"])
        limit, minutes = thresholds[via]
        worst = worst_window(refusal_times, minutes)
        parts.append(f"{via}: {tally['accepted']} accepted, {tally['refused']} refused, {tally['failed']} failed"
                     f" ({tally['cooldown']} cooldown/conflict), worst {worst} per {minutes}m")
        if worst >= limit:
            bad.append(f"{via} refusals hit the alarm threshold ({worst} >= {limit} per {minutes}m)")
            keys.append(f"{via} refusals")
        if tally["failed"]:
            bad.append(f"{via}: {tally['failed']} server-side (5xx) answers")
            keys.append(f"{via} server errors")
    return (FAIL if bad else PASS), "; ".join(parts + bad), keys


def check_build_watch(ctx: Ctx):
    try:
        info = ctx.task_info()
    except LookupError as e:
        return SKIP, f"build watch task '{TASK_NAME}' not found on this machine ({e})"
    last = parse_ts(info["last"])
    age = (ctx.now - last).total_seconds()
    result = info["result"]
    ev = f"last run {last.strftime('%Y-%m-%d %H:%M:%SZ')} ({int(age // 60)} min ago), task result {result}"
    if result not in (0, 2):  # build_watch.py: 0 nothing to do, 2 action needed, 1 a check failed
        return FAIL, ev + " (build_watch exits 0 or 2 when its checks ran)", ["task result"]
    if age > WATCH_MAX_AGE_S:
        return FAIL, ev + " (older than 2h)", ["stale"]
    return PASS, ev + (" (exit 2: a game build needs action, see local_data/build_watch/alerts.log)" if result == 2 else "")


CHECKS = [
    (1, "versions", check_versions),
    (2, "site", check_site),
    (3, "alarms now", check_alarms_now),
    (4, "alarm history", check_alarm_history),
    (5, "SNS", check_sns),
    (6, "Lambda errors and throttles", check_lambda),
    (7, "log error scan", check_log_scan),
    (8, "upload stalls", check_stalls),
    (9, "mod and site uploads", check_uploads),
    (10, "hourly build watch", check_build_watch),
]
EXPECTED_CHECKS = 10
# "state": how things are now. "event": what happened inside the window.
STATE_CHECKS = {"versions", "site", "alarms now", "hourly build watch"}


def run_checks(ctx: Ctx, checks=None, expected: int = EXPECTED_CHECKS) -> dict:
    checks = CHECKS if checks is None else checks
    def one(check):
        number, name, fn = check
        items, crashed = [], False
        try:
            status, evidence, *extra = fn(ctx)
            if status not in (PASS, FAIL, SKIP):
                status, evidence, crashed = FAIL, f"check returned status {status!r}", True
            elif status == FAIL:
                items = sorted(set(extra[0])) if extra else []
        except Exception as e:  # noqa: BLE001 - one check's crash is that check's FAIL, never the run's end
            status, evidence, crashed = FAIL, f"check raised {type(e).__name__}: {str(e)[:200]}", True
        return {"n": number, "name": name, "status": status, "evidence": evidence,
                "kind": "state" if name in STATE_CHECKS else "event",
                "items": (items or [name]) if status == FAIL else [], "crashed": crashed,
                "state_items": [i for i in items if isinstance(i, State)]}
    results = side_by_side(one, checks)
    counts = collections.Counter(r["status"] for r in results)
    ok = counts[FAIL] == 0
    dropped = len(results) != expected or [r["n"] for r in results] != list(range(1, expected + 1))
    if dropped:
        ok = False
    return {"since": iso(ctx.since), "now": iso(ctx.now), "ran": len(results), "expected": expected,
            "dropped": dropped, "counts": dict(counts), "ok": ok, "checks": results}


def render(report: dict) -> str:
    lines = [f"prod check, since {report['since']} (now {report['now']})"]
    for r in report["checks"]:
        lines.append(f"{r['n']:>2}. {r['status']:<4} {r['name']}: {r['evidence']}")
    c = report["counts"]
    lines.append(f"ran {report['ran']} of {report['expected']} checks: {c.get(PASS, 0)} PASS, {c.get(FAIL, 0)} FAIL, "
                 f"{c.get(SKIP, 0)} SKIP")
    if report["dropped"]:
        lines.append("FAIL: the check list is not the fixed ten; a check was dropped or renumbered")
    lines.append("RESULT: " + ("OK" if report["ok"] else "NOT OK"))
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Comparing with an earlier run.

def load_report(path) -> dict | None:
    """An earlier --json report, or None when it is missing or unreadable."""
    try:
        raw = Path(path).read_bytes()
        # Windows PowerShell's ">" writes UTF-16.
        return json.loads(raw.decode("utf-16" if raw[:2] in (b"\xff\xfe", b"\xfe\xff") else "utf-8-sig"))
    except (OSError, ValueError):
        return None


def _usable(report) -> bool:
    try:
        parse_ts(report["now"])
        return report["dropped"] is False and bool(report["checks"]) and all(
            {"name", "status", "items", "crashed"} <= set(r) for r in report["checks"])
    except (KeyError, TypeError, ValueError):
        return False


def compare(before: dict | None, after: dict) -> dict:
    """{"new": [...], "unchecked": [...], "still": [...], "new_state": [...]} between two run_checks reports;
    "new_state" is the part of "new" that is state (a state check's item, or one an event check marked State)."""
    out = {"new": [], "unchecked": [], "still": [], "new_state": []}
    if not _usable(before):
        out["unchecked"].append("whole comparison: the before report is missing, unreadable or had dropped checks")
        return out
    if after["dropped"]:
        out["unchecked"].append("check list: this run dropped or renumbered a check")
    old = {r["name"]: r for r in before["checks"]}
    now = {r["name"]: r for r in after["checks"]}
    for name, was in old.items():
        if name not in now:
            out["unchecked"].append(f"{name}: did not run this time")
    for name, r in now.items():
        was = old.get(name)
        had_verdict = bool(was) and was["status"] != SKIP and not was["crashed"]
        if r["status"] == SKIP or r["crashed"]:
            line = f"{name}: {r['evidence']}"
            out["unchecked"].append(line if had_verdict else f"{line} (not checked before either)")
            continue
        failed_before = set(was["items"]) if had_verdict else set()
        for item in r["items"]:
            line = name if item == name else f"{name}: {item}"
            state = r["kind"] == "state" or item in r.get("state_items", ())
            if item not in failed_before:
                out["new"].append(line)
                if state:
                    out["new_state"].append(line)
            elif not state:
                out["new"].append(f"{line} (also failed before)")
            else:
                out["still"].append(f"{line}: still failing (was failing before)")
    return out


def render_comparison(result: dict) -> str:
    lines = [f"NEW: {x}" for x in result["new"]]
    lines += [f"COULD NOT CHECK: {x}" for x in result["unchecked"]]
    lines += result["still"]
    lines.append(f"against the earlier run: {len(result['new'])} new, {len(result['unchecked'])} could not check")
    return "\n".join(lines)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    window = ap.add_mutually_exclusive_group()
    window.add_argument("--since", default="24h", help="Nh, Nm, Nd or an ISO time (default 24h)")
    window.add_argument("--against", metavar="BEFORE_JSON", help="report only what is new since that --json report")
    ap.add_argument("--json", action="store_true", help="machine-readable output")
    # Ends the window at a past time, to compare two readers on the same window. Retention and metric resolution
    # are still judged from today.
    ap.add_argument("--until", metavar="ISO", help=argparse.SUPPRESS)
    args = ap.parse_args(argv)
    today = dt.datetime.now(dt.timezone.utc)
    now = parse_ts(args.until) if args.until else today
    before = load_report(args.against) if args.against else None
    since = parse_ts(before["now"]) if _usable(before) else parse_since(args.since, now)
    try:
        connect()
    except ImportError:
        print("prod_check needs boto3: run it with infra\\.venv\\Scripts\\python.exe", file=sys.stderr)
        return 2
    except Exception as e:  # noqa: BLE001 - no clients, no verdict
        print(f"prod_check could not connect to AWS: {type(e).__name__}: {' '.join(str(e).split())[:200]}",
              file=sys.stderr)
        return 2
    report = run_checks(Ctx(since=since, now=now, today=today))
    if not args.against:
        print(json.dumps(report, indent=2) if args.json else render(report))
        return 0 if report["ok"] else 1
    result = compare(before, report)
    if args.json:
        print(json.dumps({**report, "comparison": result}, indent=2))
    else:
        print(render(report) + "\n" + render_comparison(result))
    return 1 if result["new"] else 2 if result["unchecked"] else 0


if __name__ == "__main__":
    sys.exit(main())
