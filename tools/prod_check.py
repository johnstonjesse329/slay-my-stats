"""One command that checks prod's health with a fixed list of numbered checks.

    python tools/prod_check.py [--since 24h|90m|2d|<ISO time>] [--json]

Read-only: AWS reads through the aws CLI (profile AWS_PROFILE, default sms-claude; region us-west-2, and
us-east-1 for the two CloudFront edge alarms), plain GETs of the public site, git fetches, and the local
Task Scheduler. Nothing is written and no secret is read or printed.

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
ERROR_PATTERN = '?Traceback ?"Task timed out" ?"Runtime." ?"Out of memory"'
INVARIANT_PATTERN = '"run.help invariant"'
STALL_PATTERN = "{ $.upload_stall = * }"
REQUEST_PATTERN = "{ $.status = * }"
MAX_EVENTS = 20000
STACK_FILE = ROOT / "infra" / "slay_my_stats" / "slay_my_stats_stack.py"
EDGE_FILE = ROOT / "infra" / "slay_my_stats" / "edge_alarms_stack.py"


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
    if isinstance(value, (int, float)):
        return dt.datetime.fromtimestamp(value, dt.timezone.utc)
    return dt.datetime.fromisoformat(str(value).replace("Z", "+00:00")).astimezone(dt.timezone.utc)


# ---------------------------------------------------------------------------
# What the checks read. Tests swap these for fakes; nothing else touches the outside world.

def aws_cli(region: str, *args: str):
    """One read-only aws CLI call, its JSON parsed. The profile comes from AWS_PROFILE (default sms-claude)."""
    env = {**os.environ, "AWS_PROFILE": os.environ.get("AWS_PROFILE", "sms-claude"), "AWS_PAGER": ""}
    r = subprocess.run(["aws", *args, "--region", region, "--output", "json"], capture_output=True, text=True,
                       encoding="utf-8", errors="replace", env=env, timeout=300, stdin=subprocess.DEVNULL)
    if r.returncode:
        err = [ln for ln in (r.stderr or "").splitlines() if ln.strip()]
        raise RuntimeError(f"aws {' '.join(args[:2])} failed: {(err[-1] if err else 'exit ' + str(r.returncode))[:200]}")
    return json.loads(r.stdout) if r.stdout.strip() else {}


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
    aws: Callable = aws_cli
    http_get: Callable = http_get
    site_problems: Callable = site_problems
    gate_problems: Callable = gate_problems
    git_tip: Callable = git_tip
    served_stamp: Callable = served_stamp
    task_info: Callable = task_info
    cache: dict = field(default_factory=dict)

    def once(self, key, fn):
        if key not in self.cache:
            self.cache[key] = fn()
        return self.cache[key]

    # shared reads -----------------------------------------------------------
    def window_s(self) -> int:
        return max(60, int((self.now - self.since).total_seconds()) // 60 * 60)

    def alarm_regions(self):
        edge = module_constants(EDGE_FILE, "EDGE_ALARM_PREFIX", "EDGE_ALARMS")
        names = [edge["EDGE_ALARM_PREFIX"] + n for n in edge["EDGE_ALARMS"]]
        return [(REGION, []), (EDGE_REGION, names)]

    def alarms(self) -> list[dict]:
        def read():
            out = []
            for region, names in self.alarm_regions():
                args = ["cloudwatch", "describe-alarms"] + (["--alarm-names", *names] if names else [])
                for a in self.aws(region, *args).get("MetricAlarms", []):
                    out.append({**a, "_region": region})
                if names:
                    found = {a["AlarmName"] for a in out if a["_region"] == region}
                    for n in names:
                        if n not in found:
                            out.append({"AlarmName": n, "StateValue": "MISSING", "_region": region})
            return out
        return self.once("alarms", read)

    def log_groups(self) -> list[str]:
        return self.once("groups", lambda: sorted(
            g["logGroupName"] for g in self.aws(REGION, "logs", "describe-log-groups").get("logGroups", [])))

    def filter_events(self, group: str, pattern: str) -> list[dict]:
        out = self.aws(REGION, "logs", "filter-log-events", "--log-group-name", group, "--start-time",
                       str(ms(self.since)), "--end-time", str(ms(self.now)), "--filter-pattern", pattern,
                       "--max-items", str(MAX_EVENTS))
        return out.get("events", [])

    def metric_sum(self, region: str, namespace: str, metric: str, dimension: tuple[str, str] | None) -> float:
        """Sum over the window; dimension None is the account-wide metric (what the LambdaErrors alarm watches)."""
        dims = ["--dimensions", f"Name={dimension[0]},Value={dimension[1]}"] if dimension else []
        out = self.aws(region, "cloudwatch", "get-metric-statistics", "--namespace", namespace, "--metric-name",
                       metric, *dims, "--start-time",
                       iso(self.since), "--end-time", iso(self.now), "--period", str(self.window_s()),
                       "--statistics", "Sum")
        return sum(d.get("Sum", 0) for d in out.get("Datapoints", []))

    def history(self) -> list[dict]:
        def read():
            items = []
            for region, _ in self.alarm_regions():
                for kind in ("StateUpdate", "Action"):
                    out = self.aws(region, "cloudwatch", "describe-alarm-history", "--history-item-type", kind,
                                   "--start-date", iso(self.since), "--end-date", iso(self.now))
                    items += [{**i, "_region": region} for i in out.get("AlarmHistoryItems", [])]
            return items
        return self.once("history", read)


# ---------------------------------------------------------------------------
# The checks. Each returns (status, one evidence line).

def check_versions(ctx: Ctx):
    main, gamma = ctx.git_tip("main"), ctx.git_tip("gamma")
    notes, bad = [], []
    for stage, tip, branch in (("prod", main, "origin/main"), ("gamma", gamma, "origin/gamma")):
        try:
            served = ctx.served_stamp(stage)["commit"]
        except Exception as e:  # noqa: BLE001 - gamma sits behind a sign-in gate; say why it could not be read
            notes.append(f"{stage} deployed UNREADABLE ({str(e)[:80]})")
            if stage == "prod":
                bad.append("prod deployed version unreadable")
            continue
        if served == tip:
            notes.append(f"{stage} {served[:7]} == {branch}")
        else:
            bad.append(f"{stage} serves {served[:7]} but {branch} is {tip[:7]}")
            notes.append(f"{stage} {served[:7]} != {branch} {tip[:7]}")
    if bad:
        return FAIL, "; ".join(bad)
    if any("UNREADABLE" in n for n in notes):
        return SKIP, "; ".join(notes) + " (gamma's build.json needs the gamma session cookie from the main checkout)"
    return PASS, "; ".join(notes)


def check_site(ctx: Ctx):
    problems = []
    for path in ("/", "/u/smoke"):
        problems += [f"{path}: {p}" for p in ctx.site_problems(SITE, path)]
    problems += ctx.site_problems(SITE, None)
    try:
        gate = ctx.gate_problems(GAMMA_HOST)
        gamma = "gamma sign-in gate holds" if not gate else f"gamma note: {gate[0][:80]}"
    except Exception as e:  # noqa: BLE001
        gamma = f"gamma note: unreachable ({str(e)[:60]})"
    if problems:
        return FAIL, f"{len(problems)} problem(s): {problems[0][:160]}"
    return PASS, f"home, /u/ page and catalog.json answer 200 on slay-my-stats.com; {gamma}"


def check_alarms_now(ctx: Ctx):
    alarms = ctx.alarms()
    bad = [f"{a['AlarmName']}={a['StateValue']}" for a in alarms if a["StateValue"] != "OK"]
    if bad:
        return FAIL, f"{len(bad)} of {len(alarms)} alarms not OK: " + ", ".join(bad)
    return PASS, f"all {len(alarms)} alarms OK (us-west-2 + {len([a for a in alarms if a['_region'] == EDGE_REGION])} edge in us-east-1)"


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
        return FAIL, f"{len(to_alarm)} ALARM transition(s), {len(sent)} sns action(s) ok, {len(failed)} failed: " + " | ".join(bits[:5])
    return PASS, f"no ALARM transitions and no failed actions since {iso(ctx.since)} ({len(ctx.history())} history items read)"


def alert_topics(ctx: Ctx) -> list[tuple[str, str]]:
    out = ctx.aws(REGION, "sns", "list-topics").get("Topics", [])
    names = [t["TopicArn"].rsplit(":", 1)[-1] for t in out]
    return [(REGION, n) for n in names if n.startswith(PROD_PREFIX + "AlertTopic")]


def check_sns(ctx: Ctx):
    topics = alert_topics(ctx)
    if not topics:
        return FAIL, "prod AlertTopic not found in the topic list"
    published = failed_n = 0
    for region, name in topics:
        published += ctx.metric_sum(region, "AWS/SNS", "NumberOfMessagesPublished", ("TopicName", name))
        failed_n += ctx.metric_sum(region, "AWS/SNS", "NumberOfNotificationsFailed", ("TopicName", name))
    to_alarm, sent, _ = history_findings(ctx)
    west_alarms = [r for r in to_alarm if ctx_region(ctx, r[0]) == REGION and stage_of(r[0]) == "prod"]
    west_sent = [r for r in sent if ctx_region(ctx, r[0]) == REGION and stage_of(r[0]) == "prod"]
    line = f"published {int(published)}, failed {int(failed_n)}; prod alarm history: {len(west_alarms)} ALARM, {len(west_sent)} sns sends"
    if failed_n:
        return FAIL, line
    if published and not west_alarms and not west_sent:
        return FAIL, line + " (messages published with no matching alarm history)"
    if (west_alarms or west_sent) and not published:
        return FAIL, line + " (alarm history shows sends but the topic published none)"
    return PASS, line


def ctx_region(ctx: Ctx, alarm_name: str) -> str:
    for a in ctx.alarms():
        if a["AlarmName"] == alarm_name:
            return a["_region"]
    return REGION


def lambda_names(ctx: Ctx) -> list[str]:
    return ctx.once("fns", lambda: sorted(
        f["FunctionName"] for f in ctx.aws(REGION, "lambda", "list-functions").get("Functions", [])))


def check_lambda(ctx: Ctx):
    prod = 0
    gamma_errors = 0
    problems = []
    account = int(ctx.metric_sum(REGION, "AWS/Lambda", "Errors", None))
    for fn in lambda_names(ctx):
        stage = stage_of(fn)
        if stage == "other":
            continue
        errs = ctx.metric_sum(REGION, "AWS/Lambda", "Errors", ("FunctionName", fn))
        thr = ctx.metric_sum(REGION, "AWS/Lambda", "Throttles", ("FunctionName", fn))
        if stage == "prod":
            prod += 1
            if errs or thr:
                problems.append(f"{fn.removeprefix(PROD_PREFIX)[:40]} errors={int(errs)} throttles={int(thr)}")
        else:
            gamma_errors += int(errs + thr)
    if not prod:
        return FAIL, "no prod Lambda functions found"
    if problems:
        return FAIL, f"{len(problems)} of {prod} prod functions: " + "; ".join(problems[:5]) + f"; gamma errors: {gamma_errors}; account-wide errors: {account}"
    return PASS, (f"0 errors and 0 throttles across {prod} prod functions; gamma errors: {gamma_errors}; "
                  f"account-wide errors: {account} (what the LambdaErrors alarm counts, gamma included)")


def check_log_scan(ctx: Ctx):
    prod_counts, gamma_counts, invariants = {}, 0, 0
    scanned = 0
    for g in ctx.log_groups():
        stage = stage_of(g)
        if stage == "other":
            continue
        scanned += 1
        n = len(ctx.filter_events(g, ERROR_PATTERN))
        if stage == "prod":
            if n:
                prod_counts[g] = n
            if "ProcessLogGroup" in g:
                invariants += len(ctx.filter_events(g, INVARIANT_PATTERN))
        else:
            gamma_counts += n
    info = f"INFO run.help invariant lines (prod Process): {invariants}; gamma matches: {gamma_counts}"
    if not scanned:
        return FAIL, "no log groups found"
    if prod_counts:
        top = ", ".join(f"{g.split('-')[1][:28]}={n}" for g, n in prod_counts.items())
        return FAIL, f"{sum(prod_counts.values())} failure line(s) in prod groups: {top}; {info}"
    return PASS, f"no Traceback/timeout/Runtime./out-of-memory lines in {scanned} groups; {info}"


def prod_group(ctx: Ctx, part: str) -> str | None:
    return next((g for g in ctx.log_groups() if stage_of(g) == "prod" and part in g), None)


def check_stalls(ctx: Ctx):
    group = prod_group(ctx, "IngestLogGroup")
    if not group:
        return FAIL, "prod IngestLogGroup not found"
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
    parts, bad = [], []
    for via, group_part in (("mod", "ModIngestLogGroup"), ("site", "IngestLogGroup")):
        group = prod_group(ctx, group_part)
        if not group:
            return FAIL, f"prod {group_part} not found"
        tally, refusal_times = collections.Counter(), []
        for e in ctx.filter_events(group, REQUEST_PATTERN):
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
        if tally["failed"]:
            bad.append(f"{via}: {tally['failed']} server-side (5xx) answers")
    return (FAIL if bad else PASS), "; ".join(parts + bad)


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
        return FAIL, ev + " (build_watch exits 0 or 2 when its checks ran)"
    if age > WATCH_MAX_AGE_S:
        return FAIL, ev + " (older than 2h)"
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


def run_checks(ctx: Ctx, checks=None, expected: int = EXPECTED_CHECKS) -> dict:
    checks = CHECKS if checks is None else checks
    results = []
    for number, name, fn in checks:
        try:
            status, evidence = fn(ctx)
            if status not in (PASS, FAIL, SKIP):
                status, evidence = FAIL, f"check returned status {status!r}"
        except Exception as e:  # noqa: BLE001 - one check's crash is that check's FAIL, never the run's end
            status, evidence = FAIL, f"check raised {type(e).__name__}: {str(e)[:200]}"
        results.append({"n": number, "name": name, "status": status, "evidence": evidence})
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


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--since", default="24h", help="Nh, Nm, Nd or an ISO time (default 24h)")
    ap.add_argument("--json", action="store_true", help="machine-readable output")
    args = ap.parse_args(argv)
    now = dt.datetime.now(dt.timezone.utc)
    report = run_checks(Ctx(since=parse_since(args.since, now), now=now))
    print(json.dumps(report, indent=2) if args.json else render(report))
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
