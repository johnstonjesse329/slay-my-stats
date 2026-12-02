"""Which Lambda failed, and why: the first thing to run when the LambdaErrors alarm fires.

    $env:AWS_PROFILE = 'sms-claude'
    infra\\.venv\\Scripts\\python.exe tools/lambda_errors.py --at 2026-12-02T10:30:00Z

Lists the stack's functions, reads Errors and Throttles for all of them in one metrics call,
then pulls the first error per request ID from the failing functions' logs (all functions if
the metrics show nothing). Read-only; prints names, log groups, timeout and memory, no config.
"""
import argparse
import os
import re
import sys
from datetime import datetime, timedelta, timezone

PREFIXES = {"prod": "SlayMyStatsStack-", "gamma": "SlayMyStatsGammaStack-"}
PATTERN = '?"[ERROR]" ?Traceback ?"Task timed out" ?"Runtime exited" ?"Status: error"'
TB_TAIL = 6


def stage_of(name):
    for stage, prefix in PREFIXES.items():
        if name.startswith(prefix):
            return stage
    return None


def short_name(name):
    """SlayMyStatsStack-BenchmarkFunctionAB12CD34-XYZ -> BenchmarkFunction."""
    rest = name.split("-", 1)[1] if "-" in name else name
    parts = rest.rsplit("-", 1)
    if len(parts) == 2 and re.fullmatch(r"[A-Za-z0-9]{8,}", parts[1]):
        rest = parts[0]
    return re.sub(r"[0-9A-F]{8}$", "", rest) or name


def log_group(fn):
    """A function description's log group: LoggingConfig.LogGroup if set, else the default."""
    return (fn.get("LoggingConfig") or {}).get("LogGroup") or "/aws/lambda/" + fn["FunctionName"]


def clean_lines(message):
    """Non-empty lines with non-breaking spaces (the runtime indents with them) made plain."""
    return [l.replace(" ", " ").replace("[ERROR] ", "", 1).rstrip() for l in message.strip().splitlines() if l.strip()]


def trim_traceback(message, tail=TB_TAIL):
    """The exception line plus the last few traceback lines, for one error event."""
    lines = clean_lines(message)
    if not lines:
        return ""
    exc = None
    for l in reversed(lines):
        if re.match(r"^[\w.]+(Error|Exception|Exit|Interrupt)\b.*:|^[\w.]+(Error|Exception)$", l) or "Task timed out" in l:
            exc = l
            break
    if exc is None:
        exc = lines[0]
    rest = [l for l in lines if l != exc]
    keep = rest[-tail:] if "Traceback" in message else rest[:tail]
    return "\n".join(keep + [exc]) if "Traceback" in message else "\n".join([exc] + keep)


def exception_line(message):
    """One line for the summary: 'KeyError: 'model_id' at fight_demand.py:176'."""
    lines = [l.strip() for l in clean_lines(message)]
    where = None
    for l in lines:
        m = re.match(r'File "(?:.*[\\/])?([^"\\/]+)", line (\d+)', l)
        if m:
            where = "%s:%s" % (m.group(1), m.group(2))
    for l in reversed(lines):
        if re.match(r"^[\w.]+(Error|Exception)\b", l) or "Task timed out" in l:
            return l + (" at " + where if where and "timed out" not in l else "")
    return lines[0] if lines else ""


def request_id(message):
    m = re.search(r"RequestId:? ?([0-9a-f-]{36})", message) or re.search(r"\b([0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12})\b", message)
    return m.group(1) if m else None


def fmt_span(times):
    ts = sorted(times)
    a, b = ts[0].strftime("%H:%M"), ts[-1].strftime("%H:%M")
    return a if a == b else "%s-%s" % (a, b)


def summary_line(stage, name, errors, throttles, times, reason):
    bits = []
    if errors:
        bits.append("%d error%s" % (errors, "" if errors == 1 else "s"))
    if throttles:
        bits.append("%d throttle%s" % (throttles, "" if throttles == 1 else "s"))
    head = "%s %s: %s" % (stage, name, ", ".join(bits) or "no metric errors")
    if times:
        head += " " + fmt_span(times) + " UTC"
    return head + (", " + reason if reason else "")


def first_per_request(events):
    """First error event for each distinct request ID (events without one are kept apart)."""
    seen, out = set(), []
    for e in sorted(events, key=lambda e: e["timestamp"]):
        rid = request_id(e["message"]) or "?" + str(e.get("eventId", e["timestamp"]))
        if rid in seen:
            continue
        seen.add(rid)
        out.append((rid, e))
    return out


def parse_report(message):
    d = re.search(r"Duration: ([\d.]+) ms", message)
    m = re.search(r"Max Memory Used: (\d+) MB", message)
    s = re.search(r"Memory Size: (\d+) MB", message)
    return "duration %s ms, memory %s/%s MB" % (d.group(1) if d else "?", m.group(1) if m else "?", s.group(1) if s else "?")


def denied(action, exc):
    code = getattr(exc, "response", {}).get("Error", {}).get("Code", "")
    if code in ("AccessDenied", "AccessDeniedException", "UnauthorizedOperation"):
        print("DENIED: %s (%s)" % (action, code))
        return True
    print("ERROR: %s failed (%s)" % (action, code or type(exc).__name__))
    return True


def list_functions(lam, stage):
    fns = []
    for page in lam.get_paginator("list_functions").paginate():
        for f in page["Functions"]:
            s = stage_of(f["FunctionName"])
            if s and stage in ("all", s):
                fns.append(f)
    return fns


def metric_counts(cw, fns, start, end):
    """{(function, 'Errors'|'Throttles'): [(time, value)]} nonzero points only."""
    queries = []
    for i, f in enumerate(fns):
        for j, metric in enumerate(("Errors", "Throttles")):
            queries.append({
                "Id": "m%d_%d" % (i, j), "Label": "%s|%s" % (f["FunctionName"], metric),
                "MetricStat": {"Metric": {"Namespace": "AWS/Lambda", "MetricName": metric,
                                          "Dimensions": [{"Name": "FunctionName", "Value": f["FunctionName"]}]},
                               "Period": 300, "Stat": "Sum"}})
    out = {}
    for k in range(0, len(queries), 500):
        token = None
        while True:
            kw = dict(MetricDataQueries=queries[k:k + 500], StartTime=start, EndTime=end)
            if token:
                kw["NextToken"] = token
            r = cw.get_metric_data(**kw)
            for res in r["MetricDataResults"]:
                name, metric = res["Label"].split("|")
                for t, v in zip(res["Timestamps"], res["Values"]):
                    if v:
                        out.setdefault((name, metric), []).append((t.astimezone(timezone.utc), v))
            token = r.get("NextToken")
            if not token:
                break
    return out


def filter_events(logs, group, start, end, pattern=PATTERN):
    events, token = [], None
    while True:
        kw = dict(logGroupName=group, startTime=int(start.timestamp() * 1000), endTime=int(end.timestamp() * 1000),
                  filterPattern=pattern)
        if token:
            kw["nextToken"] = token
        r = logs.filter_log_events(**kw)
        events += r.get("events", [])
        token = r.get("nextToken")
        if not token or len(events) > 500:
            return events


def reports(logs, group, start, end):
    """REPORT events in the window, oldest first (one call per failing function)."""
    try:
        return sorted(filter_events(logs, group, start, end, '"REPORT RequestId"'), key=lambda e: e["timestamp"])
    except Exception as e:  # noqa: BLE001
        denied("logs:FilterLogEvents (REPORT) on " + group, e)
        return []


def report_for(reps, err):
    """The REPORT closing the invocation an error belongs to: by request ID when the error
    carries one, else the first REPORT in the same log stream at or after the error."""
    rid = request_id(err["message"])
    for r in reps:
        if rid and rid in r["message"]:
            return parse_report(r["message"])
        if not rid and r.get("logStreamName") == err.get("logStreamName") and r["timestamp"] >= err["timestamp"]:
            return parse_report(r["message"])
    return None


def parse_args(argv):
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("--at", help="ISO UTC time of the alarm (default: now)")
    p.add_argument("--window", type=int, default=30, help="minutes, centred on --at (default 30)")
    p.add_argument("--profile", default=os.environ.get("AWS_PROFILE"))
    p.add_argument("--region", default="us-west-2")
    p.add_argument("--stage", choices=["prod", "gamma", "all"], default="all")
    return p.parse_args(argv)


def main(argv=None):
    a = parse_args(argv)
    import boto3
    at = datetime.fromisoformat(a.at.replace("Z", "+00:00")) if a.at else datetime.now(timezone.utc)
    if at.tzinfo is None:
        at = at.replace(tzinfo=timezone.utc)
    half = timedelta(minutes=a.window / 2)
    start, end = at - half, at + half
    sess = boto3.Session(profile_name=a.profile, region_name=a.region)
    lam, cw, logs = sess.client("lambda"), sess.client("cloudwatch"), sess.client("logs")
    print("Window %s to %s UTC, stage %s" % (start.strftime("%Y-%m-%d %H:%M"), end.strftime("%H:%M"), a.stage))

    try:
        fns = list_functions(lam, a.stage)
    except Exception as e:  # noqa: BLE001
        denied("lambda:ListFunctions", e)
        return 1
    by_name = {f["FunctionName"]: f for f in fns}
    if not fns:
        print("No functions matched.")
        return 1

    counts = {}
    try:
        counts = metric_counts(cw, fns, start, end)
    except Exception as e:  # noqa: BLE001
        denied("cloudwatch:GetMetricData", e)
    failing = sorted({n for n, _ in counts})

    findings = []
    targets = failing or sorted(by_name)
    if not failing:
        print("Per-function metrics show no Errors or Throttles; checking every function's logs.")
    for name in targets:
        f = by_name[name]
        stage = stage_of(name)
        group = log_group(f)
        try:
            events = filter_events(logs, group, start, end)
        except Exception as e:  # noqa: BLE001
            denied("logs:FilterLogEvents on " + group, e)
            events = []
        errs = counts.get((name, "Errors"), [])
        thr = counts.get((name, "Throttles"), [])
        first = first_per_request(events)
        reason = exception_line(first[0][1]["message"]) if first else ""
        times = [t for t, _ in errs + thr] or [datetime.fromtimestamp(e["timestamp"] / 1000, timezone.utc) for _, e in first]
        if errs or thr or first:
            findings.append((summary_line(stage, short_name(name), int(sum(v for _, v in errs)),
                                          int(sum(v for _, v in thr)), times, reason), name, f, group, first))
    if not findings:
        print("Nothing found in the window.")
        return 0
    print()
    for line, *_ in findings:
        print(line)
    for line, name, f, group, first in findings:
        print("\n== %s (%s)\n   log group %s, timeout %ss, memory %s MB" % (
            short_name(name), stage_of(name), group, f.get("Timeout", "?"), f.get("MemorySize", "?")))
        reps = reports(logs, group, start, end) if first else []
        for rid, e in first[:5]:
            ts = datetime.fromtimestamp(e["timestamp"] / 1000, timezone.utc).strftime("%H:%M:%S")
            print("  [%s UTC] request %s" % (ts, rid if not rid.startswith("?") else "(none)"))
            print("    " + trim_traceback(e["message"]).replace("\n", "\n    "))
            rep = report_for(reps, e)
            if rep:
                print("    REPORT: " + rep)
        if len(first) > 5:
            print("  ... %d more requests" % (len(first) - 5))
    return 0


if __name__ == "__main__":
    sys.exit(main())
