"""What the release and the test runs are doing right now, from recorded facts only, for reading on a phone.

    python tools/work_status.py                    one look, short markdown
    python tools/work_status.py --json             the snapshot behind it
    python tools/work_status.py --watch            block until there is something to report, print it, exit
        [--every MIN] [--poll S] [--state FILE] [--ack ID]

Read-only towards the release: it takes none of its locks and writes only the watch's own state file.
Three layers: collect() reads, judge()/events() decide, render() words. Time is passed in.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import statistics
import subprocess
import sys
import time
import uuid
from pathlib import Path

import progress
import run_lock

QUIET_TESTS_S = 300            # a running test run with no finished group for this long looks stuck
QUIET_RECORD_S = 600           # the same for a recorded run (its record holds no per-file cap)
GONE_SHOWN_S = 3600            # how long a run that died without saying so stays in the status
LONG_WAIT_S = 45 * 60          # a run waiting its turn for longer than this is flagged
STEP_FACTOR, STEP_EXTRA_S = 3, 120  # a deploy step over max(factor x normal, normal + extra) looks stuck
LONG_FACTOR, STUCK_FACTOR = 1.3, 2.0   # a release against its normal duration
RELEASE_SAMPLE, DEPLOY_SAMPLE = 10, 20
HISTORY_KEPT = 10              # past releases kept in a snapshot, to report what happened between two looks
TIMINGS_TAIL = 400_000
READ_TRIES = 5
BROKEN_AFTER = 3
CONFIRM_S = 10                 # one look: the pause before a second look agrees that a release stopped
SUMMARY_CUT = 100
BRIEF_RUN_S = 60               # a test run outside a release is not mentioned before it is this old
SCHEMA = 5                     # of the snapshot saved in the watch state; raise it when its shape changes
LONG_GO_AHEAD_S = 15 * 60      # ready for prod for longer than this is said to be unusual
READY = "READY FOR PROD, waiting for the go-ahead"
HEARTBEAT = "Still running."
STILL_WAITING = "Still waiting for the go-ahead."
STARTED = "Work started."

SCRIPT_RE = re.compile(r'(?:^|[\\/\s"])(release|run_tests|ship|deploy|upload_check|export_check|intent_check|'
                       r'prod_check)\.py"?(?=\s|$)(.*)', re.S)
PS = ("Get-CimInstance Win32_Process -Filter \"Name like 'python%'\" | ForEach-Object { [pscustomobject]@{"
      "pid=$_.ProcessId; ppid=$_.ParentProcessId; cmd=$_.CommandLine; "
      "created=[DateTimeOffset]::new($_.CreationDate).ToUnixTimeSeconds()} } | ConvertTo-Json -Compress")


# ---- collection ----

def read_json(path: Path, sleep=time.sleep):
    """A JSON file that may be replaced while it is read: retry briefly. None when it does not exist."""
    for attempt in range(READ_TRIES):
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return None
        except (PermissionError, ValueError):
            if attempt == READ_TRIES - 1:
                raise
            sleep(0.2)


def read_text(path) -> str:
    try:
        return Path(path).read_text(encoding="utf-8", errors="replace")
    except (OSError, TypeError):
        return ""


def epoch(stamp) -> float | None:
    try:
        return dt.datetime.fromisoformat(stamp.replace("Z", "+00:00")).timestamp()
    except (AttributeError, ValueError):
        return None


def list_processes() -> list[dict] | None:
    try:
        p = subprocess.run(["powershell", "-NoProfile", "-Command", PS], capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=60)
        rows = json.loads(p.stdout or "[]") if p.returncode == 0 else None
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return None
    return [rows] if isinstance(rows, dict) else rows


def relevant(rows: list[dict]) -> list[dict]:
    """The release, test and deploy processes: a venv launcher and its child count once (the inner one, with both
    pids), and anything a pytest process started is a test of these tools, not work."""
    by_pid = {r["pid"]: r for r in rows}

    def started_by_a_test(r):
        """A pytest process above it, or (for a test runner) another test runner: the launcher of the same
        command line is not another one."""
        cmd, seen = r.get("cmd") or "", set()
        runner = "run_tests.py" in cmd
        while r and r["pid"] not in seen:
            seen.add(r["pid"])
            above = r.get("cmd") or ""
            if re.search(r"\s-m\s+pytest\b", above):
                return True
            if runner and "run_tests.py" in above and above != cmd:
                return True
            r = by_pid.get(r.get("ppid"))
        return False

    found = {}
    for r in rows:
        cmd = r.get("cmd") or ""
        m = SCRIPT_RE.search(cmd)
        if not m or re.search(r"\s-[cm]\s", cmd[:m.start() + 1]) or started_by_a_test(r) or r["pid"] == os.getpid():
            continue
        if m[1] == "run_tests" and re.search(r"\s--(root|lock-dir)[ =]", m[2]):
            continue  # a test of the runner
        kind, rest = m[1], m[2].split()
        sub = rest[0] if rest else ""
        if kind == "release" and not re.fullmatch(r"[a-z][a-z-]*", sub):
            continue
        found[r["pid"]] = {"kind": kind, "sub": sub, "pid": r["pid"], "ppid": r.get("ppid"), "cmd": cmd,
                           "pids": [r["pid"]], "created": r.get("created")}
    for p in list(found.values()):
        outer = found.get(p["ppid"])
        if outer and outer["cmd"] == p["cmd"]:
            p["pids"] += outer["pids"]
            p["created"] = min(p["created"], outer["created"])
            found.pop(outer["pid"])
    return list(found.values())


def run_folder(main: Path, proc: dict) -> Path | None:
    pattern = f"local_data/run_tests_{proc['pid']}_*"
    hits = [f for root in (main.parent, main / ".claude" / "worktrees") for f in root.glob("*/" + pattern)]
    # an older folder with the same pid is a dead run's leftover
    hits = [f for f in hits if f.name.rsplit("_", 1)[1].isdigit()
            and int(f.name.rsplit("_", 1)[1]) >= proc["created"] - 5]
    return max(hits, key=lambda f: int(f.name.rsplit("_", 1)[1]), default=None)


def test_runs(main: Path, common: Path, procs: list, release: dict | None) -> list[dict]:
    holders = {}
    for lane in ("main", "small"):
        try:
            with open(common / "run-tests-locks" / f"{lane}.lock", "rb") as f:
                info = json.loads(f.readline(4096))
                holders[info["pid"]] = (lane, info.get("files"))
        except (OSError, ValueError, KeyError, TypeError):
            pass
    check = ((release or {}).get("checks") or {}).get("tests") or {}
    runs = []
    for p in procs:
        if p["kind"] != "run_tests":
            continue
        folder = run_folder(main, p)
        script = re.search(r'([A-Za-z]:[^"]*?)[\\/]tools[\\/]run_tests\.py', p["cmd"])
        tree = folder.parent.parent if folder else Path(script[1]) if script else None
        run = {"pid": p["pid"], "created": p["created"], "lane": holders.get(p["pid"], (None, None))[0],
               "files": holders.get(p["pid"], (None, None))[1],
               "release": check.get("pid") in p["pids"], "folder": tree.name if tree else None,
               "branch": progress.branch_of(tree) or None if tree else None, "started": None, "done": None, "last": None,
               "total": None, "estimate_s": None}
        if folder:
            times = []
            for x in folder.glob("*.xml"):
                if x.stem.isdigit():
                    try:
                        times.append(x.stat().st_mtime)
                    except OSError:
                        pass
            run.update(started=int(folder.name.rsplit("_", 1)[1]), done=len(times), last=max(times, default=None))
        if run["release"]:
            m = re.search(r"Preflight: (\d+) unit\(s\).*?estimated wall (\d+)s", read_text(check.get("log")))
            if m:
                run.update(total=int(m[1]), estimate_s=int(m[2]))
        runs.append(run)
    return runs


def timing_rows(path: Path) -> list[dict]:
    """The rows at the tail of the deploy timings file."""
    try:
        with open(path, "rb") as f:
            size = f.seek(0, 2)
            f.seek(max(0, size - TIMINGS_TAIL))
            lines = f.read().decode("utf-8", "replace").splitlines()[1 if size > TIMINGS_TAIL else 0:]
    except OSError:
        lines = []
    rows = []
    for line in lines:
        try:
            rows.append(json.loads(line))
        except ValueError:
            continue
    return rows


def timing_normals(path: Path, stage: str) -> dict:
    """Median total and per-step seconds of the last good deploys of `stage`."""
    rows = [r for r in timing_rows(path) if r.get("stage") == stage and r.get("failed_step") is None]
    rows = rows[-DEPLOY_SAMPLE:]
    steps = {}
    for row in rows:
        for s in row.get("steps", []):
            if s.get("status") != "skipped":
                steps.setdefault(s["step"].replace(" ", "_"), []).append(s["seconds"])
    totals = [r["total_s"] for r in rows if r.get("total_s") is not None]
    return {"total": statistics.median(totals) if totals else None, "count": len(rows),
            "steps": {k: statistics.median(v) for k, v in steps.items()}}


def deploy_of(main: Path, common: Path, procs: list) -> dict | None:
    lock = read_json(common / "slay-my-stats-deploy.lock")
    if not lock or not any(lock.get("pid") in p["pids"] for p in procs):
        return None  # no deploy, or a lock its process left behind
    stage, sha7 = str(lock.get("what", "")).split(" ")[0], str(lock.get("commit") or "")[:7]
    since = lock.get("since")
    logs = main / "local_data" / "deploy-logs"
    hits = [f for f in logs.glob(f"{stage}-{sha7}-*.log") if f.stat().st_mtime >= (since or 0)]
    text = read_text(max(hits, key=lambda f: f.name)) if hits else ""
    open_steps, failed = [], []
    for line in text.splitlines():
        m = re.match(r"::step (\S+) (start|end)(?: (\S+))?\s*$", line)
        if not m:
            continue
        if m[2] == "start":
            open_steps.append(m[1])
        else:
            open_steps = [s for s in open_steps if s != m[1]]
            if m[3] == "failed":
                failed.append(m[1])
    alert = logs / "ALERT"
    fresh_alert = alert.is_file() and alert.stat().st_mtime >= (since or 0)
    normals = timing_normals(main / "local_data" / "deploy-timings.jsonl", stage)
    stalled = re.findall(r"^STALLED: step '([^']+)'", text, re.M)
    return {"stage": stage, "sha7": sha7, "since": since, "normal_s": normals["total"],
            "steps": [{"name": s, "normal_s": normals["steps"].get(s), "seen_s": None} for s in open_steps],
            "failed": bool(re.search(r"^(\[\w+\] )?Deploy failed", text, re.M)) or bool(failed),
            "stalled": stalled[-1] if stalled else ("a step" if fresh_alert else None)}


def release_records(state: dict) -> dict:
    entries = state.get("entries") or {}
    history = state.get("history") or []

    def brief(c):
        if not c:
            return None
        tip = c.get("tip")
        checks = {n: {"verdict": r.get("verdict"), "at": epoch(r.get("at"))}
                  for n, r in (c.get("checks") or {}).items() if r.get("tip", tip) == tip
                  and (c.get("waivers") or {}).get(n, {}).get("tip") != tip}
        for stage, r in ((c.get("intent") or {}).get("results") or {}).items():
            if r.get("tip") == tip and not r.get("ok"):
                checks[f"{stage} page"] = {"verdict": "unchecked" if r.get("inconclusive") else "failed",
                                           "at": epoch(r.get("at"))}
        approval = c.get("approval") or {}
        approved = bool(tip) and approval.get("tip") == tip
        return {"id": c.get("id"), "tip": tip, "state": c.get("state"), "reason": c.get("invalid_reason") or "",
                "built": epoch(c.get("built_at")), "gamma": epoch(c.get("gamma_deployed_at")),
                "prod": epoch(c.get("deployed_at")), "checks": checks, "approval": approved,
                "approval_at": epoch(approval.get("at")) if approved else None,
                "summaries": [((c.get("entries") or {}).get(b) or {}).get("summary")
                              or (entries.get(b) or {}).get("summary") or b for b in c.get("members") or {}]}

    current = state.get("release")
    durations = [epoch(c.get("deployed_at")) - epoch(c.get("built_at")) for c in history
                 if c.get("state") == "deployed" and epoch(c.get("deployed_at")) and epoch(c.get("built_at"))]
    durations = durations[-RELEASE_SAMPLE:]
    members = (current or {}).get("members") or {} if (current or {}).get("state") == "active" else {}
    queued = sorted(((b, e) for b, e in entries.items() if e.get("state") == "ready" and b not in members),
                    key=lambda x: x[1].get("ready_at") or "")
    return {"release": brief(current), "recent": [brief(c) for c in history[-HISTORY_KEPT:]],
            "normal_s": statistics.median(durations) if durations else None,
            "normal_count": len(durations),
            "queue": [{"summary": e.get("summary") or b, "ready": epoch(e.get("ready_at"))} for b, e in queued]}


def ready_args(cmd: str) -> dict:
    """The branch and summary `release.py ready` was given."""
    branch = re.search(r'release\.py"?\s+ready\s+([^\s-]\S*)', cmd)
    summary = re.search(r'--summary[ =](?:"((?:[^"\\]|\\.)*)"|(\S+))', cmd)
    return {"branch": branch[1] if branch else None,
            "summary": (summary[1] or summary[2]).replace('\\"', '"') if summary else None}


def collect(main: Path, common: Path, now: float, processes=list_processes) -> dict:
    # processes before records: a release.py that has just exited had already written what it did
    rows = processes()
    procs = relevant(rows or [])
    unreadable = []

    def part(name, read, default):
        """One part that cannot be read does not take the others with it."""
        try:
            return read()
        except Exception as e:  # noqa: BLE001
            unreadable.append(f"{name}: {type(e).__name__}: {e}")
            return default

    state = part("release records", lambda: read_json(common / "release-queue.json"), None) or {}
    records = part("release records", lambda: release_records(state), {
        "release": None, "recent": [], "normal_s": None, "normal_count": 0, "queue": []})
    snapshot = {
        "now": now, "processes_read": rows is not None, "stopped_confirmed": False,
        "procs": [{k: p[k] for k in ("kind", "sub", "pid", "created")} |
                  {"continue": p["kind"] == "release" and "--continue" in p["cmd"],
                   "rollback": "--rollback" in p["cmd"], "redeploy": "--redeploy" in p["cmd"], **ready_args(p["cmd"]),
                   "ref": next(iter(re.findall(r"--(?:ref|redeploy)[ =]([0-9a-f]{7,40})", p["cmd"])), None)}
                  for p in procs],
        "deployed": part("deploy timings", lambda: [
            {"at": epoch(x.get("ts")), "stage": x.get("stage"), "failed_step": x.get("failed_step")}
            for x in timing_rows(main / "local_data" / "deploy-timings.jsonl")[-5:]], []),
        "tests": part("test runs", lambda: test_runs(main, common, procs, state.get("release")), []),
        "deploy": part("deploy", lambda: deploy_of(main, common, procs), None),
        **records, "unreadable": unreadable, "gone_confirmed": [],
        "entries": part("release records", lambda: {b: {"state": e.get("state"), "ready": epoch(e.get("ready_at"))}
                                                    for b, e in (state.get("entries") or {}).items()}, {}),
    }
    snapshot["jobs"], snapshot["bad_records"] = part(
        "progress records", lambda: read_records(progress.folder_for(main), now), ([], []))
    part("progress records", lambda: add_records(snapshot, state.get("entries") or {}), None)
    return snapshot


# ---- progress records (tools/progress.py) ----

def journal_of(path: Path) -> list[dict]:
    rows = []
    for line in read_text(path).splitlines():
        try:
            rows.append(json.loads(line))
        except ValueError:
            pass  # a line still being written is there on the next look
    return rows


def history_median(history: list, kind: str, total: int | None) -> float | None:
    """Median working time of the last 10 finished jobs of this kind with a total within 25%."""
    if not total:
        return None
    times = [r["seconds"] - (r.get("waited_s") or 0) for r in history
             if r.get("kind") == kind and r.get("total") and abs(r["total"] - total) <= total * 0.25]
    return statistics.median(times[-10:]) if times else None


def read_records(folder: Path, now: float) -> tuple[list[dict], list[str]]:
    """Every job still open, or ended in the last day, and the names of records that could not be read."""
    history = journal_of(folder / "history.jsonl")
    jobs, bad = [], []
    for path in folder.glob("*-*-*.json"):
        try:
            state = read_json(path)
            ended = state["ended"]
            if ended is not None and now - ended > 86400:
                continue
            step = state["step"]
            usual = [r["steps"][step] for r in history if r.get("kind") == state["kind"] and step in r.get("steps", {})]
            jobs.append({**{k: state[k] for k in (
                "kind", "name", "branch", "pid", "ppid", "parent", "started", "last_progress_at", "step",
                "step_started", "done", "total", "failed", "failures", "waiting_on", "waiting_since", "waited_s",
                "ended", "verdict", "detail")},
                "key": path.stem, "gone": ended is None and progress.proc_start(state["pid"]) != state["proc_start"],
                "usual_s": state["expected_s"] or history_median(history, state["kind"], state["total"]),
                "step_usual_s": statistics.median(usual[-10:]) if usual else None,
                "events": journal_of(path.with_suffix(".jsonl"))})
        except (OSError, ValueError, KeyError, TypeError):
            bad.append(path.name)
    return jobs, bad


def add_records(s: dict, entries: dict) -> None:
    """A run with a record is read from it; what the process list said about that run is dropped."""
    r = s["release"]
    live = [j for j in s["jobs"] if j["ended"] is None and not j["gone"]]
    for j in s["jobs"]:
        pids = {j["pid"], j["ppid"]}
        seen = [t for t in s["tests"] if t["pid"] in pids] if j["kind"] == "tests" else []
        s["tests"] = [t for t in s["tests"] if t not in seen]
        if j not in live:
            continue
        if not any(p["pid"] in pids for p in s["procs"]):
            s["procs"].append({"kind": "run_tests" if j["kind"] == "tests" else "release", "sub": "run",
                               "pid": j["pid"], "created": j["started"], "continue": False, "rollback": False,
                               "redeploy": False, "ref": None})
        if j["kind"] == "tests":
            s["tests"].append({
                "pid": j["pid"], "created": j["started"], "lane": seen[0]["lane"] if seen else None,
                "files": seen[0]["files"] if seen else None,
                "release": bool(r) and j["parent"] == r["id"], "folder": j["name"], "branch": j["branch"],
                "started": j["started"], "done": j["done"], "total": j["total"], "last": j["last_progress_at"],
                "estimate_s": j["usual_s"], "record": j,
                "summary": (entries.get(j["branch"]) or {}).get("summary")})


def job_name(j: dict) -> str:
    if j["kind"] != "tests":
        return f"The release run {num(j['name'])}"
    if j["parent"]:
        return f"The test run for release {num(j['parent'])}"
    return f"The test run for {j['branch'] or j['name']}"


def result_line(j: dict) -> tuple[str, bool] | None:
    """How a recorded job ended, and whether that is news enough for a post."""
    name, verdict, detail = job_name(j), j["verdict"], cut(j["detail"] or "")
    took = span(j["ended"] - j["started"] - j["waited_s"])
    if verdict == "replaced":
        return f"{name} was ended on purpose: {detail or 'reason not recorded'}.", False
    if verdict == "interrupted":
        return f"{name} was stopped by hand.", True
    if j["kind"] != "tests":  # the queue file says what is live; only trouble is told from the record
        return (f"{name} ended {verdict}: {detail}.", True) if verdict in ("failed", "unchecked") else None
    if verdict == "green":
        return f"{name} finished green after {took}.", not j["parent"]
    if verdict == "not green":
        first = f" (first: {j['failures'][0]})" if j["failures"] else ""
        return f"{name} finished not green after {took}: {j['failed']} new failures{first}.", True
    return f"{name} stopped: {detail or 'reason not recorded'}.", True


def record_events(memory: dict, cur: dict) -> tuple[list, list]:
    """Every journal line not reported yet. The state file keeps the last line number seen per job."""
    posts, notes = [], []
    seen, last_look = memory.get("seen_n") or {}, memory.get("last_look", cur["now"])
    for j in cur["jobs"]:
        if not j["parent"] and j["kind"] == "tests" and (j["ended"] or cur["now"]) - j["started"] < BRIEF_RUN_S:
            continue
        for e in j["events"]:
            if e["n"] <= seen.get(j["key"], 0) or (j["key"] not in seen and j["ended"] and e["at"] <= last_look):
                continue
            if e["event"] == "first failure":
                posts.append(f"{job_name(j)} has its first new failure: {e['name']}."
                             + (" It keeps going." if j["ended"] is None else ""))
            elif e["event"] == "ended" and (line := result_line(j)):
                posts.append(line[0]) if line[1] else notes.append((e["at"], line[0]))
            elif e["event"] in ("waiting", "resumed"):
                what = f"started waiting on {e['on']}" if e["event"] == "waiting" else "carried on"
                notes.append((e["at"], f"{job_name(j)} {what} {when(e['at'], cur['now'])}."))
            elif e["event"] == "step" and j["kind"] != "tests":
                notes.append((e["at"], f"{job_name(j)} began {e['step']} {when(e['at'], cur['now'])}."))
        if j["events"]:
            seen[j["key"]] = j["events"][-1]["n"]
    memory["seen_n"] = {j["key"]: seen[j["key"]] for j in cur["jobs"] if j["key"] in seen}
    memory["last_look"] = cur["now"]
    return posts, notes


# ---- judgement ----

def is_running(s: dict) -> bool:
    return bool(s["procs"])


def release_procs(s: dict) -> list[dict]:
    return [p for p in s["procs"] if p["kind"] == "release" and p["sub"] in ("run", "merge", "undo")]


def deploying(s: dict) -> list[dict]:
    return [p for p in s["procs"] if p["kind"] in ("ship", "deploy")]


def release_open(s: dict) -> bool:
    """Whether the release record is what is going on: it is active, or its last prod checks still run."""
    r = s["release"]
    return bool(r) and (r["state"] == "active" or (r["state"] == "deployed" and any(
        p["kind"] == "prod_check" or (p["kind"] == "ship" and p["sub"] == "prod") or p["continue"] for p in s["procs"])))


def side_job(s: dict) -> str | None:
    """A release.py command running while no release is: what it is doing."""
    if release_open(s):
        return None
    subs = [p["sub"] for p in s["procs"] if p["kind"] == "release"]
    if "ready" in subs:
        return "Checking a change before it joins the release queue"
    if "merge" in subs or "undo" in subs:
        return "run" not in subs and "Merging the next release" or None
    other = next((x for x in subs if x != "run"), None)
    return f"Running release.py {other}" if other else None


def activity(s: dict) -> str | None:
    """What a live deploy is doing to the open release: "undo" (the test site goes back a version), "back" (the
    release returns to the test site) or "prod". None for its first trip to the test site."""
    r, live = s["release"], deploying(s)
    if not release_open(s):
        return None
    if any(p["continue"] for p in release_procs(s)) or any(p["kind"] == "ship" and p["sub"] == "prod" for p in live):
        return "prod"
    if r["state"] != "active":
        return None
    if any(p["rollback"] for p in live):
        return "undo"
    ref = next((p["ref"] for p in live if p["ref"]), None)
    if not ref or not (r["gamma"] or any(p["redeploy"] for p in live)):
        return None
    return "back" if r["tip"].startswith(ref) or ref.startswith(r["tip"]) else "undo"


def headline(s: dict) -> str | None:
    n = num(s["release"]["id"]) if s["release"] else ""
    if activity(s) == "prod" and s["release"]["prod"]:
        return f"Release {n} is live on prod"
    return {"undo": f"Running the undo test: putting the test site back to the version before release {n}",
            "back": f"Putting release {n} back on the test site",
            "prod": f"Shipping release {n} to prod"}.get(activity(s))


def only_tests(s: dict) -> bool:
    """Test runs and nothing else, outside any open release."""
    r = s["release"]
    return is_running(s) and all(p["kind"] == "run_tests" for p in s["procs"]) and not (r and r["state"] == "active")


def tests_headline(s: dict) -> str:
    waiting = waiting_runs(s)
    done = [t["done"] for t in s["tests"] if t not in waiting and t["done"] is not None]
    return f"A test run is going: {sum(done)} groups done" if done else "A test run is going"


def stopped_candidate(s: dict) -> str | None:
    """The release that, on this look alone, is open with nothing running it and no approval to wait for."""
    r = s["release"]
    if r and r["state"] == "active" and s["processes_read"] and not release_procs(s) and not deploying(s) \
            and not r["approval"]:
        return r["id"]
    return None


def gone_jobs(s: dict) -> list[str]:
    """Test runs that, on this look alone, died without saying so, and no newer one of the branch since."""
    return [j["key"] for j in s["jobs"] if j["gone"] and j["kind"] == "tests"
            and s["now"] - j["last_progress_at"] < GONE_SHOWN_S
            and not any(o["branch"] == j["branch"] and o["started"] > j["started"] for o in s["jobs"])]


def confirm(prev: dict | None, cur: dict) -> None:
    """"Stopped" needs two looks in a row to agree."""
    cur["gone_confirmed"] = [k for k in gone_jobs(cur) if prev and k in gone_jobs(prev)]
    cur["stopped_confirmed"] = bool(prev) and stopped_candidate(cur) is not None \
        and stopped_candidate(prev) == stopped_candidate(cur)


def waiting_runs(s: dict) -> list[dict]:
    """Runs that hold neither lane, show no fresh progress and have another run holding the main one."""
    now = s["now"]
    holder = next((t for t in s["tests"] if t["lane"] == "main"), None)
    return [t for t in s["tests"] if (t["record"]["waiting_since"] is not None if "record" in t else
            holder and not t["lane"] and (t["started"] is None or now - (t["last"] or t["started"]) > 60))]


def waited(s: dict, t: dict) -> float:
    return s["now"] - (t["record"]["waiting_since"] if "record" in t else t["last"] or t["created"])


def wait_line(s: dict, t: dict) -> str:
    if "record" in t:
        j = t["record"]
        return (f"{run_name(s, t)} is waiting on {j['waiting_on']} since {clock(j['waiting_since'])} "
                f"({span(waited(s, t))}).")
    holder = run_name(s, next(x for x in s["tests"] if x["lane"] == "main"))
    return (f"{run_name(s, t)} has waited {span(waited(s, t))} behind "
            f"{holder[0].lower() + holder[1:]}.")


def worked(s: dict, j: dict) -> float:
    """Seconds since the start, without the waiting."""
    now = s["now"]
    return now - j["started"] - j["waited_s"] - (now - j["waiting_since"] if j["waiting_since"] else 0)


def judge(s: dict) -> dict:
    now, r = s["now"], s["release"]
    problems = []  # (kind, key, sentence)
    approval = long = False
    release_runs = release_procs(s)
    if s["unreadable"]:
        names = ", ".join(dict.fromkeys(x.split(":")[0] for x in s["unreadable"]))
        problems.append(("COULD NOT CHECK", "unreadable", f"Could not be read: {names}."))
    if not s["processes_read"]:
        problems.append(("COULD NOT CHECK", "processes", "The list of running programs could not be read."))
    if r:
        if r["state"] in ("active", "deployed"):
            for name, c in r["checks"].items():
                if c["verdict"] == "failed":
                    problems.append(("FAILED", f"{r['id']}:{name}", f"The {name} check failed."))
                elif c["verdict"] == "unchecked":
                    problems.append(("COULD NOT CHECK", f"{r['id']}:{name}", f"The {name} check could not reach "
                                     "a result."))
        if r["state"] == "invalid" and release_runs:
            problems.append(("FAILED", f"{r['id']}:invalid", "The release was set aside while it was still running."))
        if r["state"] == "active":
            approval = r["approval"] and not deploying(s) and not any(p["continue"] for p in release_runs)
            if s["stopped_confirmed"]:
                problems.append(("FAILED", f"{r['id']}:stopped", f"Release {num(r['id'])} stopped before finishing."))
            elif not approval and release_runs and r["built"] and s["normal_s"]:
                ratio = (now - r["built"]) / s["normal_s"]
                long = ratio >= LONG_FACTOR
                if ratio > STUCK_FACTOR:
                    problems.append(("STUCK?", f"{r['id']}:slow", "The release has taken more than twice its usual "
                                     "time."))
    waiting = waiting_runs(s)
    for t in s["tests"]:
        since = t["last"] or t["started"]
        if t in waiting:
            if waited(s, t) > LONG_WAIT_S:
                problems.append(("LONG WAIT", f"wait:{t['pid']}", wait_line(s, t)))
        elif since and now - since >= (QUIET_RECORD_S if "record" in t else QUIET_TESTS_S):
            problems.append(("STUCK?", f"tests:{t['pid']}", f"{run_name(s, t)} has finished no test group for "
                             f"{span(now - since)}."))
    for t in s["tests"]:
        j = t.get("record")
        if j and t not in waiting and j["usual_s"] and worked(s, j) > STUCK_FACTOR * j["usual_s"]:
            problems.append(("STUCK?", f"long:{j['key']}", f"{run_name(s, t)} has taken more than twice its "
                             "usual time."))
    for j in s["jobs"]:
        if j["key"] in s["gone_confirmed"]:
            problems.append(("FAILED", f"gone:{j['key']}", f"{job_name(j)} stopped without finishing (closed or "
                             f"crashed) at about {clock(j['last_progress_at'])}."))
    for name in s["bad_records"]:
        problems.append(("COULD NOT CHECK", f"record:{name}", f"A progress record could not be read: {name}."))
    d = s["deploy"]
    if d:
        key = f"{d['stage']}:{d['sha7']}:{d['since']}"
        if d["failed"]:
            problems.append(("FAILED", key + ":failed", f"The {d['stage']} deploy failed."))
        if d["stalled"]:
            problems.append(("STUCK?", key + ":stalled", f"The {d['stage']} deploy raised a stall alert on "
                             f"{d['stalled'].replace('_', ' ')}."))
        for step in d["steps"]:
            n, seen = step["normal_s"], step["seen_s"]
            if n is not None and seen is not None and seen > max(STEP_FACTOR * n, n + STEP_EXTRA_S):
                problems.append(("STUCK?", f"{key}:{step['name']}", f"Deploy step {step['name'].replace('_', ' ')} "
                                 f"has run at least {span(seen)}; it usually takes {span(n)}."))
    kinds = [p[0] for p in problems]
    worst = next((k for k in ("FAILED", "COULD NOT CHECK", "STUCK?", "LONG WAIT") if k in kinds), None)
    state = worst or (READY if approval else
                      "Nothing is running" if not is_running(s) else
                      "Running longer than usual" if long else "On track")
    if not worst:
        state = headline(s) or state
    if state == "On track" and side_job(s):
        state = side_job(s)
    if state == "On track" and only_tests(s):
        state = tests_headline(s)
    return {"state": state, "problems": problems, "approval": approval, "long": long}


def mark_steps(s: dict, seen: dict) -> dict:
    """The deploy log has no step times, so a step's age is how long the watch has seen it open (a lower bound).
    Returns the new first-seen map."""
    d, out = s["deploy"], {}
    for step in d["steps"] if d else []:
        key = f"{d['stage']}:{d['since']}:{step['name']}"
        out[key] = seen.get(key, s["now"])
        step["seen_s"] = s["now"] - out[key]
    return out


def recorded_events(prev: dict, cur: dict) -> list[tuple[float, str, bool]]:
    """What the release records say happened since the last look, each with its own time and whether it is news
    enough for a post of its own, so a whole release between two looks still reads step by step."""
    since, now, current = prev["now"], cur["now"], cur["release"]
    known = {c["id"]: c for c in prev["recent"] + [prev["release"]] if c}
    out = []
    for c in cur["recent"] + [current]:
        if not c:
            continue
        old = known.get(c["id"])

        def new(value, before):
            # seen before: only what was missing then; not seen before: only what is dated after the last look
            return value is not None and (before is None if old else value > since)

        o = old or {"checks": {}}
        if new(c["gamma"], o.get("gamma")):
            out.append((c["gamma"], f"Release {num(c['id'])} went live on gamma (the test site) {when(c['gamma'], now)}.", False))
        for name, check in c["checks"].items():
            was = o["checks"].get(name, {}).get("verdict")
            at, verdict = check["at"], check["verdict"]
            if at is None or verdict == was or not (old or at > since):
                continue
            if name == "tests" and verdict == "passed":
                out.append((at, f"Release {num(c['id'])} passed its tests {when(at, now)}.", False))
            elif verdict == "failed" and not (current and c["id"] == current["id"]):
                out.append((at, f"Failed: the {name} check of release {num(c['id'])} {when(at, now)}.", True))
        if new(c["prod"], o.get("prod")):
            out.append((c["prod"], f"Release {num(c['id'])} went live on prod {when(c['prod'], now)}.", True))
    return sorted(out)


def go_ahead_overdue(s: dict) -> str | None:
    """The release that has been ready for prod for longer than usual on this look."""
    r = s["release"]
    late = r and r["approval_at"] and s["now"] - r["approval_at"] > LONG_GO_AHEAD_S and judge(s)["approval"]
    return r["id"] if late else None


def ready_note(r: dict, now: float) -> tuple[float, str]:
    return r["approval_at"] or now, (f"Release {num(r['id'])} was ready for prod, waiting for the go-ahead "
                                     f"{when(r['approval_at'], now)}.")


def events(prev: dict | None, cur: dict) -> tuple[list[str], list[tuple[float, str]]]:
    """What happened between two snapshots: (news that makes a post, steps that wait for the next post)."""
    posts, notes = [], []
    j, r, now = judge(cur), cur["release"], cur["now"]
    pj = judge(prev) if prev else None
    doing, did = activity(cur), activity(prev) if prev else None
    if is_running(cur):
        posts.append(STARTED)  # the watch says it once per release or test run
    if prev:
        for at, text, news in recorded_events(prev, cur):
            posts.append(text) if news else notes.append((at, text))
        before = prev["release"]
        pids = {t["pid"] for t in cur["tests"]}
        if before and r and (before["id"], before["tip"]) != (r["id"], r["tip"]) \
                and before["state"] == "active" and any(t["release"] and t["pid"] not in pids for t in prev["tests"]):
            by = f"release {num(r['id'])}" if r["id"] != before["id"] else f"a newer build of release {num(r['id'])}"
            notes.append((now, f"The test run for release {num(before['id'])} ended, replaced by {by}, "
                               f"seen {when(now, now)}."))
    if did in ("undo", "back") and doing != did:
        n = num(prev["release"]["id"])
        name = "undo test" if did == "undo" else f"redeploy of release {n}"
        row = next((x for x in reversed(cur["deployed"]) if x["stage"] == "gamma" and x["at"]
                    and x["at"] >= prev["now"] - 60), None)
        if not row:
            notes.append((now, f"The {name} ended {when(now, now)}; its result is not recorded."))
        elif row["failed_step"]:
            posts.append(f"Failed: the {name}, at step {row['failed_step']}.")
        else:
            done = "Undo test finished" if did == "undo" else f"Release {n} was back on the test site"
            notes.append((row["at"], f"{done} {when(row['at'], now)}."))
    if doing and doing != did:
        at = min((p["created"] for p in deploying(cur) + release_procs(cur)), default=now)
        said = {"undo": "Undo test started", "back": f"Started putting release {num(r['id'])} back on the test site",
                "prod": f"Started shipping release {num(r['id'])} to prod"}[doing]
        notes.append((at, f"{said} {when(at, now)}."))
    old = {p[1]: p for p in pj["problems"]} if pj else {}
    for kind, key, text in j["problems"]:
        if key not in old:
            lead = "Work ended unexpectedly" if key.endswith(":stopped") else \
                {"FAILED": "Failed", "COULD NOT CHECK": "Could not check", "STUCK?": "Looks stuck",
                 "LONG WAIT": "Long wait"}[kind]
            posts.append(text if key.startswith("gone:") else f"{lead}: {text}")
    new_keys = {p[1] for p in j["problems"]}
    posts += [f"No longer stuck: {text}" for kind, key, text in old.values() if kind == "STUCK?" and key not in new_keys]
    if j["approval"] and not (pj and pj["approval"]):
        notes.append(ready_note(r, now))
    late = go_ahead_overdue(cur)
    if late and not (prev and go_ahead_overdue(prev) == late):
        posts.append(f"Release {num(late)} has waited {span(now - r['approval_at'])} for the go-ahead, "
                     "longer than usual.")
    for p in prev["procs"] if prev else []:
        if p["sub"] == "ready" and p["kind"] == "release" and p["pid"] not in {x["pid"] for x in cur["procs"]}:
            entry = cur["entries"].get(p["branch"]) or {}
            # an entry queued before this command started is an earlier one: this command did not queue it
            queued = entry.get("state") == "ready" and (entry.get("ready") or 0) >= p["created"] - 1
            what = cut(p["summary"] or p["branch"] or "summary not recorded")
            posts.append(f"Queued: {what}" if queued else
                         f"The checks before queueing did not pass, or were stopped: {what}")
    # an open release between two of its steps has not finished
    if prev and is_running(prev) and not is_running(cur) and not (r and r["state"] == "active") \
            and not any(p != STARTED for p in posts):
        posts.append("The running work has finished.")
    return posts, sorted(notes)


# ---- wording ----

def clock(t: float) -> str:
    d = dt.datetime.fromtimestamp(t)
    return f"{d.hour % 12 or 12}:{d.minute:02d} {'PM' if d.hour >= 12 else 'AM'}"


def when(t: float | None, now: float) -> str:
    if t is None:
        return "at a time not recorded"
    d = dt.datetime.fromtimestamp(t)
    day = "" if d.date() == dt.datetime.fromtimestamp(now).date() else f" on {d:%b} {d.day}"
    return f"at {clock(t)}{day}"


def span(seconds: float) -> str:
    s = max(0, int(round(seconds)))
    if s < 90:
        return f"{s} sec"
    m = round(s / 60)
    return f"{m} min" if m < 90 else f"{m // 60} h {m % 60} min"


def cut(text: str) -> str:
    text = " ".join(text.split()).replace("\u2014", ",").replace("\u2192", "to")
    if len(text) <= SUMMARY_CUT:
        return text
    head = text[:SUMMARY_CUT + 1]
    end = max((m.end() for m in re.finditer(r"[.!?](?= )", head)), default=0)
    if end >= SUMMARY_CUT // 2:
        return head[:end]
    return head.rsplit(" ", 1)[0].rstrip(" ,;:.(") + "..."


def num(ident) -> str:
    """20261228-23 reads as 23."""
    return str(ident).rsplit("-", 1)[-1]


def run_name(s: dict, t: dict) -> str:
    if t["release"] and s["release"]:
        return f"The test run for release {num(s['release']['id'])}"
    where = t["branch"] or t["folder"]
    return f"A test run for {where}" if where else "A test run (folder not recorded)"


def ended(c: dict, now: float) -> str:
    if c["state"] == "deployed":
        return f"Release {num(c['id'])} went live on prod {when(c['prod'], now)}."
    reason = re.sub(r"\s*\b[0-9a-f]{7,40}\b", "", c["reason"])
    return f"Release {num(c['id'])} was set aside: {cut(reason) or 'reason not recorded'}."


def render(s: dict) -> str:
    now, r, d, j = s["now"], s["release"], s["deploy"], judge(s)
    lines = [f"**{clock(now)}: {j['state']}**", ""]
    add = lambda label, text: lines.append(f"- **{label}:** {text}")
    active = release_open(s)
    waiting = waiting_runs(s)
    running = [t for t in s["tests"] if t not in waiting]
    on = []
    what = headline(s)
    if active:
        doing = (["running its tests"] if any(t["release"] for t in running) else []) + \
                ([f"deploying to {d['stage']}"] if d and not what else []) + \
                [f"running the {p['kind'].split('_')[0]} check" for p in s["procs"] if p["kind"].endswith("_check")]
        state = "ready for prod" if j["approval"] else " and ".join(dict.fromkeys(doing)) or (
            "between steps" if release_procs(s) else "not being run by any program right now")
        if r["prod"] and r["checks"].get("prod", {}).get("verdict") in (None, "running"):
            what = "The last checks on prod are still running"
        add("Now", (f"{what}." if what else f"Release {num(r['id'])} is {state}.") + f" {cut('; '.join(r['summaries']))}")
        if r["gamma"]:
            on.append(f"It went live on gamma (the test site) at {clock(r['gamma'])}.")
        if r["checks"].get("tests", {}).get("verdict") == "passed":
            on.append("Tests passed.")
    elif any(x.startswith("release records") for x in s["unreadable"]):
        add("Now", "The release records could not be read.")
    elif only_tests(s):
        pass  # the headline says it
    elif side_job(s):
        p = min((x for x in s["procs"] if x["kind"] == "release"), key=lambda x: x["sub"] != "ready")
        said = cut(p["summary"]) if p.get("summary") else side_job(s)
        add("Now", f"{said.rstrip('.')}. Running for {span(now - p['created'])}.")
    elif is_running(s):
        names = sorted({"release tool" if p["kind"] == "release" else p["kind"].replace("_", " ") for p in s["procs"]})
        add("Now", f"No release is in progress. Running: {', '.join(names)}.")
    else:
        add("Now", "Nothing is running.")
    lines_done = []
    for rec in (x for x in s["jobs"] if x["kind"] == "release" and x["ended"] is None and not x["gone"]):
        if rec["step"]:
            usual = f", usually {span(rec['step_usual_s'])}" if rec["step_usual_s"] else ", usual time not recorded"
            on = f" It is waiting on {rec['waiting_on']}." if rec["waiting_on"] else ""
            lines_done.append(f"Current step: {rec['step']}, {span(now - rec['step_started'])} so far{usual}.{on}")
    for t in running:
        if t["done"] is None:
            count = "test group count not recorded"
        elif t["total"]:
            count = f"{min(t['done'], t['total'])} of {t['total']} test groups finished (the run estimated " \
                    f"{span(t['estimate_s'])} of testing)"
        else:
            count = f"{t['done']} test groups finished, total not recorded"
        limited = "" if t["release"] or "record" in t else ", limited detail (its output is not saved)"
        files = f", {t['files']} test files in all" if t["files"] else ""
        rec = t.get("record")
        if rec:
            count = f"{rec['done']} of {rec['total']} groups done" if rec["total"] else "group count not planned yet"
            if rec["failed"]:
                count += f", {rec['failed']} new failures so far (first: {rec['failures'][0]})"
            count += f", {span(worked(s, rec))} so far" + (f", usually {span(rec['usual_s'])}" if rec["usual_s"]
                                                         else ", usual time not recorded")
        about = f" ({cut(t['summary']).rstrip('.')})" if t.get("summary") else ""
        lines_done.append(f"{run_name(s, t)}{about}: {count}{files}{limited}.")
    if d:
        steps = ", ".join(x["name"].replace("_", " ") + (f" (usually {span(x['normal_s'])})"
                          if x["normal_s"] is not None else "") for x in d["steps"])
        total = f", usually {span(d['normal_s'])} in all" if d["normal_s"] is not None else ""
        running_for = span(now - d["since"]) if d["since"] else "a time not recorded"
        lines_done.append(f"The {d['stage']} deploy has run {running_for}{total}. "
                        + (f"Current step: {steps}." if steps else "Current step not recorded."))
    if lines_done or on:
        more = f" {len(lines_done) - 3} more." if len(lines_done) > 3 else ""
        add("Progress", " ".join(on + lines_done[:3]) + more)
    if active and r["built"]:
        usual = (f"a release usually takes {span(s['normal_s'])} (median of the last {s['normal_count']})"
                 if s["normal_s"] else "the usual time is not recorded")
        add("Time so far", f"{span((r['prod'] or now) - r['built'])}; {usual}.")
    if is_running(s):
        held = [wait_line(s, t) for t in waiting]
        add("Waiting", " ".join(held[:2]) + (f" {len(held) - 2} more are waiting." if len(held) > 2 else "")
            if held else "No test run is waiting.")
    if j["problems"]:
        add("Looks", " ".join(p[2] for p in j["problems"][:3]))
    elif j["approval"]:
        waited = now - r["approval_at"] if r["approval_at"] else 0
        add("Looks", f"It has waited {span(waited)} for the go-ahead, longer than usual." if waited > LONG_GO_AHEAD_S
            else "Normal. The release session gives the go-ahead, nothing needed from you.")
    elif is_running(s):
        add("Looks", "Taking longer than usual." if j["long"] else "No problem recorded.")
    if any(x.startswith("release records") for x in s["unreadable"]):
        add("Looks", j["problems"][0][2])
        return "\n".join(lines)
    if not active:
        last = r if r and r["state"] != "active" else next((c for c in reversed(s["recent"]) if c), None)
        add("Last release", ended(last, now) if last else "Not recorded.")
    if s["queue"]:
        first = s["queue"][0]
        since = f", queued for {span(now - first['ready'])}" if first["ready"] else ""
        more = f" {len(s['queue']) - 1} more behind it." if len(s["queue"]) > 1 else ""
        add("Next in queue", f"{cut(first['summary']).rstrip('.')}{since}.{more}")
    else:
        add("Next in queue", "Nothing.")
    return "\n".join(lines)


# ---- watch ----

def save(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data), encoding="utf-8")
    os.replace(tmp, path)


def lock_watch(state: Path):
    """An OS lock beside the state file, let go when the process ends. None when another watch holds it."""
    state.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(str(state) + ".lock", os.O_RDWR | os.O_CREAT)
    try:
        if os.name == "nt":
            import msvcrt
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        os.close(fd)
        return None
    return fd


def post(state: Path, memory: dict, found: list, status: str, now: float, every_s: float, running: bool) -> str:
    notes = sorted(memory.get("notes", []))
    ident = uuid.uuid4().hex[:8]
    tail = (f"Next update by {clock(now + every_s)} at the latest, sooner if something changes." if running
            else "Next update when something starts.")
    if notes:
        since = "- **Since the last update:** " + " ".join(text for _, text in notes)
        status = f"{status}\n{since}" if status else since
    text = f"UPDATE {ident}\n" + "\n".join(found) + (f"\n\n{status}" if status else "") + f"\n\n{tail}"
    memory.update(pending={"id": ident, "events": found, "notes": notes, "at": now}, last_post_at=now, notes=[])
    save(state, memory)
    return text


def work_keys(s: dict) -> list[str]:
    """What "work started" is said once for: the open release, else each test run or program."""
    r = s["release"]
    if r and r["state"] == "active":
        return [r["id"]]
    return [f"tests:{t['pid']}" for t in s["tests"]] or [f"{p['kind']}:{p['pid']}" for p in s["procs"]]


def settle(cur: dict) -> None:
    """Leave out test runs outside a release that are too young to mention: most end at once."""
    young = {t["pid"] for t in cur["tests"] if not t["release"] and cur["now"] - t["created"] < BRIEF_RUN_S}
    cur["tests"] = [t for t in cur["tests"] if t["pid"] not in young]
    cur["procs"] = [p for p in cur["procs"] if p["pid"] not in young]


def follow_test_runs(memory: dict, cur: dict, found: list, notes: list) -> None:
    """Test runs outside a release: one "started" for the lot, later ones listed, one line when all are done."""
    runs = [t for t in cur["tests"] if not t["release"]]
    seen = memory.get("test_runs")
    if not runs:
        if seen:
            memory["test_runs"] = None
            if "The running work has finished." in found:
                found.remove("The running work has finished.")
            name = "test runs" if len(seen["pids"]) > 1 else "test run"
            if not seen.get("recorded"):  # a record tells its own result
                found.append(f"The {name} finished after {span(cur['now'] - seen['since'])}; the result is not recorded.")
        return
    new = [t for t in runs if not seen or t["pid"] not in seen["pids"]]
    busy = seen or len(cur["procs"]) > len(cur["tests"]) or any(t["release"] for t in cur["tests"])
    if busy:
        waiting = waiting_runs(cur)
        notes += [(cur["now"], f"Another test run is {'waiting' if t in waiting else 'running'}.") for t in new]
        if only_tests(cur) and STARTED in found:
            found.remove(STARTED)
    memory["test_runs"] = {"recorded": all("record" in t for t in runs), "since": min([t["created"] for t in runs] + ([seen["since"]] if seen else [])),
                           "pids": sorted({t["pid"] for t in runs} | set(seen["pids"] if seen else []))}


def compare(memory: dict, cur: dict) -> tuple[list, list]:
    """The events since the saved look. A saved look of another shape is dropped, and what the release records date
    after the last message is reported in its place."""
    last = memory.get("last")
    if not memory.pop("stale", False):
        try:
            confirm(last, cur)
            return events(last, cur)
        except (KeyError, TypeError, AttributeError, IndexError):
            pass
    cur["stopped_confirmed"] = False
    since = memory.get("last_post_at")
    if since is None:
        return events(None, cur)
    posts, notes = [], []
    for at, text, news in recorded_events({"now": since, "recent": [], "release": None}, cur):
        posts.append(text) if news else notes.append((at, text))
    j, r = judge(cur), cur["release"]
    if j["approval"] and r["approval_at"] and r["approval_at"] > since:
        notes.append(ready_note(r, cur["now"]))
    memory["started"] = memory.get("started", []) + work_keys(cur)  # it was running before; nothing has started
    return posts + [f"Failed: {text}" for kind, _, text in j["problems"] if kind == "FAILED"], notes


def watch(state: Path, look, every_s: float, poll_s: float, ack: str | None, clock_=time.time,
          sleep=time.sleep) -> str:
    """Block until there is something to report and return it. An unacknowledged report is not waited on: a fresh
    look is taken and one new message carries the old events with any new ones."""
    try:
        memory = json.loads(state.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        memory = {}
    pending = memory.get("pending")
    if memory.get("schema") != SCHEMA:
        memory["stale"] = True
    memory["schema"] = SCHEMA
    unsent = None  # events of a message nobody acknowledged
    if pending and pending["id"] != ack:
        unsent = [e for e in pending.get("events", []) if e not in (HEARTBEAT, STILL_WAITING)]
        memory["notes"] = pending.get("notes", []) + memory.get("notes", [])
        memory["pending"] = None
    elif pending:
        memory["pending"] = None
        save(state, memory)
    failures = 0
    while True:
        now = clock_()
        cur = None
        try:
            cur = look(now)
            settle(cur)
            memory["seen_steps"] = mark_steps(cur, memory.get("seen_steps") or {})
            if cur["unreadable"]:
                raise RuntimeError("; ".join(cur["unreadable"]))
            found, notes = compare(memory, cur)
            started = memory.get("started", [])
            keys = [k for k in work_keys(cur) if k not in started]
            if STARTED in found and not keys:
                found.remove(STARTED)
            if is_running(cur):
                memory["started"] = (started + keys)[-200:]
            follow_test_runs(memory, cur, found, notes)
            told, listed = record_events(memory, cur)
            if told or any("record" in t for t in cur["tests"]):
                found = [x for x in found if x != "The running work has finished."]
            found += told
            notes += listed
            memory["notes"] = memory.get("notes", []) + [list(n) for n in notes]
            waiting = judge(cur)["approval"]
            beat = HEARTBEAT if is_running(cur) else STILL_WAITING
            if unsent is not None:
                found = list(dict.fromkeys(unsent + found)) or \
                    [beat if is_running(cur) or waiting else "The running work has finished."]
            elif not found and now - memory.get("last_post_at", 0) >= every_s \
                    and (is_running(cur) or (waiting and "last_post_at" in memory)):
                found = [beat]
            memory["last"] = cur
            if found:
                return post(state, memory, found, render(cur), now, every_s, is_running(cur) or waiting)
            save(state, memory)
            failures = 0
        except Exception as e:  # noqa: BLE001 -- a watch must not die silently
            failures += 1
            if failures >= BROKEN_AFTER:
                broken = [f"The status reader is broken: it failed {failures} times in a row.",
                          f"Detail: {type(e).__name__}: {cut(str(e))}"]
                try:
                    status = render(cur) if cur else ""
                except Exception:  # noqa: BLE001 -- the report goes out without the status
                    status = ""
                return post(state, memory, (unsent or []) + broken, status, now, every_s, True)
        sleep(poll_s)


def locate(repo: str | None) -> tuple[Path, Path]:
    """(main checkout, git common dir), from --repo or the folder this script is in. No git process."""
    start = Path(repo).resolve() if repo else Path(__file__).resolve().parents[1]
    common = run_lock.lock_dir(start, say=lambda text: None).parent
    if not common.is_dir():
        raise SystemExit(f"not a git checkout: {start}")
    return common.parent, common


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="What the release and test runs are doing right now.")
    ap.add_argument("--repo")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--watch", action="store_true")
    ap.add_argument("--every", type=float, default=15, help="minutes between updates while work runs")
    ap.add_argument("--poll", type=float, default=15, help="seconds between looks")
    ap.add_argument("--state")
    ap.add_argument("--ack")
    a = ap.parse_args(argv)
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    root, common = locate(a.repo)
    look = lambda now: collect(root, common, now)
    if a.watch:
        state = Path(a.state) if a.state else root / "local_data" / "progress" / "feed.json"
        lock = lock_watch(state)
        if lock is None:
            print("Another watch is already using this state file.", file=sys.stderr)
            return 3
        try:
            print(watch(state, look, a.every * 60, a.poll, a.ack))
        finally:
            os.close(lock)
        return 0
    now = time.time()
    try:
        snapshot = look(now)
        if stopped_candidate(snapshot) or gone_jobs(snapshot):
            time.sleep(CONFIRM_S)
            first, snapshot = snapshot, look(time.time())
            confirm(first, snapshot)
    except Exception as e:  # noqa: BLE001 -- say that it could not be read, not a traceback on a phone
        print(f"**{clock(now)}: COULD NOT CHECK**\n\nThe release records could not be read: "
              f"{type(e).__name__}: {cut(str(e))}")
        return 0
    print(json.dumps(snapshot, indent=1) if a.json else render(snapshot))
    return 0


if __name__ == "__main__":
    sys.exit(main())
