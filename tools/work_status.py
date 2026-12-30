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
END_LINE_S = 60                # how long an ended record's journal is waited for
SCHEMA = 9                     # of the snapshot saved in the watch state; raise it when its shape changes
STALL_KEPT_S = 3600              # a stall's log that nothing has written to for this long is not read again
LONG_GO_AHEAD_S = 15 * 60      # ready for prod for longer than this is said to be unusual
READY = "READY FOR PROD, waiting for the go-ahead"
HEARTBEAT = "Still running."
STILL_WAITING = "Still waiting for the go-ahead."
STARTED = "Work started."
REPRINT_S = 300                # an unacknowledged post with nothing new is printed again at most this often
STOPPED_S = 180                # an open release with no program for this long has stopped
OVER_S = 180                   # "twice its estimate" also needs this much over it
STEP_QUIET_S = 600             # a recorded release step with no progress for this long (or 3x usual) looks stuck
HISTORY_TAIL = 200_000
RELEASE_ID = re.compile(r"\d{8}-(\d+)")
STEP_WORDS = {"merge": "merging", "intent local": "checking the change", "tests start": "full test run",
              "tests": "full test run", "gamma": "test site", "intent gamma": "checking the test site",
              "upload": "upload check", "published": "checking the numbers", "aws diff": "comparing AWS", "approval": "getting prod ready",
              "prod before": "getting prod ready", "prod": "prod", "intent prod": "checking prod",
              "prod check": "checking prod"}

SCRIPT_RE = re.compile(r'(?:^|[\\/\s"])(release|run_tests|ship|deploy|upload_check|export_check|intent_check|'
                       r'prod_check)\.py"?(?=\s|$)(.*)', re.S)
# release.py commands that only read, or only change the queue file: over at once, so not work
INSTANT = {"status", "drop", "hold", "waive", "check-ship", "mark-shipped", "waiting"}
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
        flags = re.sub(r'"(?:[^"\\]|\\.)*"', "", m[2]).split()  # a summary may name a flag
        if "--help" in flags or "-h" in flags:
            continue
        if kind == "release" and (not re.fullmatch(r"[a-z][a-z-]*", sub) or sub in INSTANT
                                  or (sub == "run" and "--dry-run" in flags)):
            continue
        sub = "ready" if kind == "release" and sub == "requeue" else sub  # the same checks as ready
        found[r["pid"]] = {"kind": kind, "sub": sub, "pid": r["pid"], "ppid": r.get("ppid"), "cmd": cmd,
                           "pids": [r["pid"]], "created": r.get("created"), "owner": None, "args": rest}
        above, walked = by_pid.get(r.get("ppid")), set()
        starter = r'release\.py"?\s+(ready|requeue|run)\b' if kind == "run_tests" else r'release\.py"?\s+(ready|requeue)\b'
        while kind != "release" and above and above["pid"] not in walked:
            walked.add(above["pid"])
            if re.search(starter, above.get("cmd") or ""):
                found[r["pid"]]["owner"] = above["pid"]
                break
            above = by_pid.get(above.get("ppid"))
    for p in list(found.values()):
        outer = found.get(p["ppid"])
        # a launcher and its child: the interpreter path may differ, what they were asked to do does not
        if outer and (outer["kind"], outer["args"]) == (p["kind"], p["args"]):
            p["pids"] += outer["pids"]
            p["created"] = min(p["created"], outer["created"])
            found.pop(outer["pid"])
    # a process in between that is gone or not listed: the export's folder still names the ready it belongs to
    readies = {pid: p["pid"] for p in found.values() if p["sub"] == "ready" and p["kind"] == "release"
               for pid in p["pids"]}
    for p in found.values():
        folder = re.search(r"ready-builds[\\/][0-9a-f]{7,40}-(\d+)", p["cmd"])
        if folder and not p["owner"] and p["kind"] != "release":
            p["owner"] = readies.get(int(folder[1]))
    return list(found.values())


def run_folder(main: Path, proc: dict) -> Path | None:
    pattern = f"local_data/run_tests_{proc['pid']}_*"
    hits = [f for root in (main.parent, main / ".claude" / "worktrees") for f in root.glob("*/" + pattern)]
    # an older folder with the same pid is a dead run's leftover
    hits = [f for f in hits if f.name.rsplit("_", 1)[1].isdigit()
            and int(f.name.rsplit("_", 1)[1]) >= proc["created"] - 5]
    return max(hits, key=lambda f: int(f.name.rsplit("_", 1)[1]), default=None)


def test_runs(main: Path, common: Path, procs: list, release: dict | None, recorded: set) -> list[dict]:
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
        folder = None if recorded & set(p["pids"]) else run_folder(main, p)  # a record says it better
        script = re.search(r'([A-Za-z]:[^"]*?)[\\/]tools[\\/]run_tests\.py', p["cmd"])
        tree = folder.parent.parent if folder else Path(script[1]) if script else None
        run = {"pid": p["pid"], "created": p["created"], "owner": p.get("owner"), "lane": holders.get(p["pid"], (None, None))[0],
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


_TIMINGS: dict = {}


def timing_rows(path: Path) -> list[dict]:
    """The rows at the tail of the deploy timings file, parsed once until it changes."""
    try:
        stat = path.stat()
    except OSError:
        return []
    key = (str(path), stat.st_mtime_ns, stat.st_size)
    if _TIMINGS.get("key") != key:
        _TIMINGS.update(key=key, rows=tail_rows(path, TIMINGS_TAIL))
    return _TIMINGS["rows"]


def tail_rows(path: Path, size: int = HISTORY_TAIL) -> list[dict]:
    """The JSON lines in the last `size` bytes of a file."""
    try:
        with open(path, "rb") as f:
            end = f.seek(0, 2)
            f.seek(max(0, end - size))
            lines = f.read().decode("utf-8", "replace").splitlines()[1 if end > size else 0:]
    except OSError:
        return []
    rows = []
    for line in lines:
        try:
            rows.append(json.loads(line))
        except ValueError:
            continue
    return [r for r in rows if isinstance(r, dict)]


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


def log_steps(text: str) -> tuple[list, dict, dict, list]:
    """A deploy log's open steps, how each step's ends went, its STALLED lines per step, and the steps still open
    after theirs."""
    open_steps, ends, stalls, stalled = [], {}, {}, []
    for line in text.splitlines():
        if m := re.match(r"::step (\S+) (start|end)(?: (\S+))?\s*$", line):
            open_steps = [s for s in open_steps if s != m[1]]
            stalled = [s for s in stalled if s != m[1]]
            if m[2] == "start":
                open_steps.append(m[1])
            else:
                ends.setdefault(m[1], []).append(m[3])
        elif m := re.match(r"STALLED: step '([^']+)'", line):
            stalls[m[1]] = stalls.get(m[1], 0) + 1
            stalled = [s for s in stalled if s != m[1]] + [m[1]]
    return open_steps, ends, stalls, stalled


def deploy_of(main: Path, common: Path, procs: list) -> dict | None:
    lock = read_json(common / "slay-my-stats-deploy.lock")
    if not lock or not any(lock.get("pid") in p["pids"] for p in procs):
        return None  # no deploy, or a lock its process left behind
    stage, sha7 = str(lock.get("what", "")).split(" ")[0], str(lock.get("commit") or "")[:7]
    since = lock.get("since")
    logs = main / "local_data" / "deploy-logs"
    # ship.py, which writes the log, outlives each deploy.py: a log written since it started is this deploy's
    began = min([p["created"] for p in procs if p["kind"] in ("ship", "deploy")] + [since or 0])
    hits = [f for f in logs.glob(f"{stage}-{sha7}-*.log") if f.stat().st_mtime >= began]
    log = max(hits, key=lambda f: f.name) if hits else None
    text = read_text(log) if log else ""
    open_steps, ends, stalls, stalled = log_steps(text)
    alert = logs / "ALERT"
    # the ALERT file speaks only for the log it names, and for a step that log says nothing more about
    said = re.search(r" step=(\S+) .*log=(.+)$", read_text(alert).strip()) if log and alert.is_file() else None
    if said and re.split(r"[\\/]", said[2])[-1] == log.name and said[1] not in stalls and said[1] not in ends:
        stalled.append(said[1])
    named = re.search(r"-(\d{8}-\d{6})\.log$", log.name) if log else None
    if named:  # the lock is taken anew by each deploy.py process that carries on with this log
        since = time.mktime(time.strptime(named[1], "%Y%m%d-%H%M%S"))
    normals = timing_normals(main / "local_data" / "deploy-timings.jsonl", stage)

    def number(step):  # which stall of this step it is, or would be
        return stalls.get(step, 0) + (step not in stalled) or 1

    return {"stage": stage, "sha7": sha7, "since": since, "normal_s": normals["total"],
            "log": str(log) if log else None, "ends": {k: len(v) for k, v in ends.items()},
            "steps": [{"name": s, "normal_s": normals["steps"].get(s), "seen_s": None, "stall": number(s)}
                      for s in open_steps],
            "failed": bool(re.search(r"^(\[\w+\] )?Deploy failed", text, re.M))
            or any("failed" in v for v in ends.values()),
            "stalled": [[s, number(s)] for s in stalled]}


def release_records(state: dict, jobs_done: list) -> dict:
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
                failures = r.get("failures") or []
                first = re.sub(r"https?://\S+\s*", "", str(failures[0])) if failures else ""
                checks[f"{stage} page"] = {"verdict": "unchecked" if r.get("inconclusive") else "failed",
                                           "at": epoch(r.get("at")), "count": len(failures), "of": r.get("checks"),
                                           "first": cut(first, 160)}
        approval = c.get("approval") or {}
        approved = bool(tip) and approval.get("tip") == tip
        note = c.get("waiting_for") or {}
        # a new release, a new tip or going to prod makes the note stale by itself
        stands = c.get("state") == "active" and note.get("tip") == tip != c.get("approved") \
            and not c.get("deployed_at")
        return {"waiting": note.get("text") if stands else None, "waiting_at": epoch(note.get("at")),
                "id": c.get("id"), "tip": tip, "state": c.get("state"), "reason": c.get("invalid_reason") or "",
                "built": epoch(c.get("built_at")), "gamma": epoch(c.get("gamma_deployed_at")),
                "prod": epoch(c.get("deployed_at")), "checks": checks, "approval": approved,
                "approval_at": epoch(approval.get("at")) if approved else None,
                "summaries": [((c.get("entries") or {}).get(b) or {}).get("summary")
                              or (entries.get(b) or {}).get("summary") or b for b in c.get("members") or {}]}

    current = state.get("release")

    def took(c):
        built, prod = epoch(c.get("built_at")), epoch(c.get("deployed_at"))
        approved = epoch((c.get("approval") or {}).get("at"))
        if not (built and prod):
            return None
        if not approved:
            return prod - built
        # up to ready, plus the run to prod's own time: the wait for the go-ahead is not release time
        return approved - built + next((r["seconds"] for r in reversed(jobs_done) if r.get("kind") == "release"
                                        and r.get("name") == c.get("id") and r["at"] - r["seconds"] >= approved - 1), 0)

    durations = [d for c in history if c.get("state") == "deployed" and (d := took(c))]
    durations = durations[-RELEASE_SAMPLE:]
    members = (current or {}).get("members") or {} if (current or {}).get("state") == "active" else {}
    queued = sorted(((b, e) for b, e in entries.items() if e.get("state") == "ready" and b not in members),
                    key=lambda x: x[1].get("ready_at") or "")
    return {"release": brief(current), "recent": [brief(c) for c in history[-HISTORY_KEPT:]],
            "normal_s": statistics.median(durations) if durations else None,
            "normal_count": len(durations),
            "queue": [{"summary": e.get("summary") or b, "ready": epoch(e.get("ready_at"))} for b, e in queued]}


def run_branches(cmd: str) -> list[str]:
    """The branches `release.py run` was given."""
    m = re.search(r'release\.py"?\s+run((?:\s+(?!-)\S+)*)', cmd)
    return m[1].split() if m else []


def ready_args(cmd: str) -> dict:
    """The branch and summary `release.py ready` was given."""
    branch = re.search(r'release\.py"?\s+(?:ready|requeue)\s+([^\s-]\S*)', cmd)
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
    folder = part("progress records", lambda: progress.folder_for(main), main / "progress")
    jobs, bad = part("progress records", lambda: read_records(folder, now), ([], []))
    recorded = {pid for j in jobs if j["kind"] == "tests" for pid in (j["pid"], j["ppid"])}
    records = part("release records", lambda: release_records(state, tail_rows(folder / "history.jsonl")), {
        "release": None, "recent": [], "normal_s": None, "normal_count": 0, "queue": []})
    snapshot = {
        "now": now, "processes_read": rows is not None, "stopped_confirmed": False,
        "procs": [{k: p[k] for k in ("kind", "sub", "pid", "created", "owner")} |
                  {"continue": p["kind"] == "release" and "--continue" in p["cmd"],
                   "branches": run_branches(p["cmd"]), "rollback": "--rollback" in p["cmd"], "redeploy": "--redeploy" in p["cmd"], **ready_args(p["cmd"]),
                   "ref": next(iter(re.findall(r"--(?:ref|redeploy)[ =]([0-9a-f]{7,40})", p["cmd"])), None)}
                  for p in procs],
        "deployed": part("deploy timings", lambda: [
            {"at": epoch(x.get("ts")), "stage": x.get("stage"), "failed_step": x.get("failed_step"),
             "commit": x.get("commit")}
            for x in timing_rows(main / "local_data" / "deploy-timings.jsonl")[-5:]], []),
        "tests": part("test runs", lambda: test_runs(main, common, procs, state.get("release"), recorded), []),
        "deploy": part("deploy", lambda: deploy_of(main, common, procs), None),
        **records, "unreadable": unreadable, "gone_confirmed": [], "gone_since": {}, "idle_since": None,
        "continue_died": None,
        "entries": part("release records", lambda: {b: {"state": e.get("state"), "ready": epoch(e.get("ready_at")), "summary": e.get("summary")}
                                                    for b, e in (state.get("entries") or {}).items()}, {}),
    }
    snapshot["jobs"], snapshot["bad_records"] = jobs, bad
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


_ENDED: dict = {}  # a finished job's file does not change: read it once per process


def split_run(row: dict) -> tuple[float, float]:
    """(preflight, testing) seconds a past test run worked. Its row has one total for all waiting: what was not
    spent before the first step was a pause inside one, taken to be preflight when that step is long enough."""
    steps = row.get("steps") or {}
    preflight, waited = steps.get("preflight", 0), row.get("waited_s") or 0
    paused = max(0, waited - max(0, row["seconds"] - sum(steps.values())))
    if paused <= preflight:
        preflight -= paused
    return preflight, row["seconds"] - waited - preflight


def test_usual(history: list, expected_s: float) -> float | None:
    """A test run's usual working time. Its own estimate is an ideal for the testing alone, so it is scaled by how
    long the testing of the last 10 green runs of a like size really took, and their usual preflight is added."""
    rows = [(r["expected_s"], *split_run(r)) for r in history
            if r.get("kind") == "tests" and r.get("verdict") == "green" and r.get("expected_s")
            and expected_s / 3 <= r["expected_s"] <= expected_s * 3]
    rows = [x for x in rows if x[2] > 0][-10:]
    if len(rows) < 3:
        return None
    return (statistics.median(pre for _, pre, _ in rows)
            + expected_s * statistics.median(tests / est for est, _, tests in rows))


def usual_time(history: list, state: dict) -> float | None:
    if state["kind"] == "tests":
        return test_usual(history, state["expected_s"]) if state["expected_s"] else None
    return state["expected_s"] or history_median(history, state["kind"], state["total"])


def read_records(folder: Path, now: float) -> tuple[list[dict], list[str]]:
    """Every job still open, or ended in the last day, and the names of records that could not be read."""
    history = tail_rows(folder / "history.jsonl")
    jobs, bad = [], []
    for path in folder.glob("*-*-*.json"):
        try:
            mtime = path.stat().st_mtime
            kept = _ENDED.get(str(path))
            if kept and kept["mtime"] == mtime:
                if now - kept["ended"] <= 86400:
                    jobs.append(dict(kept))
                continue
            state = read_json(path)
            ended = state["ended"]
            if ended is not None and now - ended > 86400:
                continue
            step = state["step"]
            usual = [r["steps"][step] for r in history if r.get("kind") == state["kind"] and step in r.get("steps", {})]
            job = {**{k: state[k] for k in (
                "kind", "name", "branch", "pid", "ppid", "parent", "started", "last_progress_at", "step",
                "step_started", "steps", "done", "total", "failed", "failures", "waiting_on", "waiting_since",
                "waited_s", "expected_s", "ended", "verdict", "detail")},
                "key": path.stem, "mtime": mtime, "owned": False, "summary": state.get("summary"),
                "gone": ended is None and progress.proc_start(state["pid"]) != state["proc_start"],
                "usual_s": usual_time(history, state),
                "step_usual_s": statistics.median(usual[-10:]) if usual else None,
                "events": journal_of(path.with_suffix(".jsonl"))}
            if ended is not None:
                # the snapshot is saved before the journal line: keep reading until the line is there
                told = any(e["event"] == "ended" for e in job["events"])
                if not told and now - ended >= END_LINE_S:  # it is not coming: the snapshot tells the end
                    n = job["events"][-1]["n"] if job["events"] else 0
                    job["events"].append({"n": n + 1, "at": ended, "event": "ended"})
                    told = True
                if told:
                    _ENDED[str(path)] = job
            jobs.append(dict(job))
        except (OSError, ValueError, KeyError, TypeError):
            bad.append(path.name)
    return jobs, bad


def add_records(s: dict, entries: dict) -> None:
    """A run with a record is read from it; what the process list said about that run is dropped."""
    r = s["release"]
    live = [j for j in s["jobs"] if j["ended"] is None and not j["gone"]]
    for j in s["jobs"]:
        pids = {j["pid"], j["ppid"]}
        if j["kind"] == "ready":  # a requeue is given no summary: the queue has it
            j["summary"] = j.get("summary") or (entries.get(j["branch"]) or {}).get("summary")
        seen = [t for t in s["tests"] if t["pid"] in pids] if j["kind"] == "tests" else []
        s["tests"] = [t for t in s["tests"] if t not in seen]
        j["owned"] = any(t["owner"] for t in seen)
        if j not in live:
            continue
        mine = [p for p in s["procs"] if p["pid"] in pids]
        if not mine:
            mine = [{"kind": "run_tests" if j["kind"] == "tests" else "release",
                     "sub": "ready" if j["kind"] == "ready" else "run",
                     "pid": j["pid"], "created": j["started"], "owner": None, "branches": [], "continue": False,
                     "rollback": False, "redeploy": False, "ref": None, "branch": None, "summary": None}]
            s["procs"] += mine
        if j["kind"] == "ready":  # the process and its record are one piece of work
            for p in mine:
                p.update(branch=p.get("branch") or j["branch"], summary=p.get("summary") or j["summary"],
                         step=j["step"], step_started=j["step_started"])
        if j["kind"] == "tests":
            s["tests"].append({
                "pid": j["pid"], "created": j["started"], "lane": seen[0]["lane"] if seen else None,
                "files": seen[0]["files"] if seen else None, "owner": seen[0]["owner"] if seen else None,
                "release": bool(r) and j["parent"] == r["id"], "folder": j["name"], "branch": j["branch"],
                "started": j["started"], "done": j["done"], "total": j["total"], "last": j["last_progress_at"],
                "estimate_s": j["usual_s"], "record": j,
                "summary": (entries.get(j["branch"]) or {}).get("summary")})


def count_of(n, noun: str, many: str | None = None) -> str:
    """"1 group", "2 groups"."""
    return f"{n} {noun if n == 1 else many or noun + 's'}"


def ready_what(j: dict) -> str:
    return cut(j.get("summary") or j["branch"] or j["name"])


def job_name(j: dict) -> str:
    if j["kind"] == "ready":
        return f"The check before queueing {ready_what(j).rstrip('.')}"
    if j["kind"] != "tests":  # named after its branches until the merge gives it an id
        return f"The release run {'' if RELEASE_ID.fullmatch(j['name']) else 'for '}{num(j['name'])}"
    if j["parent"]:
        return f"The test run for release {num(j['parent'])}"
    return f"The test run for {j['branch'] or j['name']}"


def result_line(j: dict) -> tuple[str, bool] | None:
    """How a recorded job ended, and whether that is news enough for a post."""
    name, verdict, detail = job_name(j), j["verdict"], cut(j["detail"] or "")
    took = span(j["ended"] - j["started"] - j["waited_s"])
    if j["kind"] == "ready":
        if verdict == "green":
            return f"Queued: {ready_what(j)}", True
        why = {"interrupted": "it was stopped by hand", "stopped": f"it stopped on an error ({detail})"}.get(
            verdict, detail.rstrip(". ") or "reason not recorded")
        return f"{ready_what(j).rstrip('.')} did not get into the release queue: {why}.", True
    if verdict == "replaced":
        return f"{name} was ended on purpose: {detail or 'reason not recorded'}.", False
    if verdict == "interrupted":
        return f"{name} was stopped by hand.", True
    if j["kind"] != "tests":  # the queue file says what is live; only trouble is told from the record
        return (f"{name} ended {verdict}: {detail}.", True) if verdict in ("failed", "unchecked") else None
    if verdict == "green":
        return f"{name} finished green after {took}.", not j["parent"]
    if verdict == "not green":
        if not j["failed"]:
            return f"{name} finished not green after {took}: {detail or 'reason not recorded'}.", True
        first = f" (first: {j['failures'][0]})" if j["failures"] else ""
        return f"{name} finished not green after {took}: {count_of(j['failed'], 'new failure')}{first}.", True
    return f"{name} stopped: {detail or 'reason not recorded'}.", True


def replaced_line(c: dict) -> str:
    return f"Release {num(c['id'])} was replaced: its branch was updated."


def told_by_page_check(s: dict, j: dict) -> bool:
    """A release run that ended over a failed page check: the check's own post is the story."""
    r = s["release"]
    return j["kind"] == "release" and bool(r) and j["name"] == r["id"] and failed_page(r)


def record_events(memory: dict, cur: dict) -> tuple[list, list]:
    """Every journal line not reported yet. The state file keeps the last line number seen per job."""
    posts, notes = [], []
    seen, last_look = memory.get("seen_n") or {}, memory.get("last_look", cur["now"])
    for j in cur["jobs"]:
        owned = j["owned"] or j["key"] in memory.get("owned", [])
        if not owned and not j["parent"] and j["kind"] == "tests" \
                and (j["ended"] or cur["now"]) - j["started"] < BRIEF_RUN_S:
            continue
        for e in j["events"]:
            if e["n"] <= seen.get(j["key"], 0) or (j["key"] not in seen and j["ended"] and e["at"] <= last_look):
                continue
            # the command that started an owned run reports its start and finish, not what failed in it
            if owned and not (e["event"] == "first failure"
                              or (e["event"] == "ended" and j["verdict"] not in ("green", "replaced"))):
                continue
            old = next((c for c in cur["recent"] + [cur["release"]] if c and c["id"] == j["name"] and replaced(c)), None)
            if e["event"] == "ended" and j["kind"] == "release" and j["verdict"] == "failed" and old:
                notes.append((e["at"], replaced_line(old)))
            elif e["event"] == "first failure":
                posts.append(f"{job_name(j)} has its first new failure: {e['name']}."
                             + (" It keeps going." if j["ended"] is None else ""))
            elif e["event"] == "ended" and not told_by_page_check(cur, j) and (line := result_line(j)):
                posts.append(line[0]) if line[1] else notes.append((e["at"], line[0]))
            elif e["event"] in ("waiting", "resumed"):
                what = "started waiting on " + re.sub(r" \(pid \d+\)", "", e["on"]) if e["event"] == "waiting" else "carried on"
                notes.append((e["at"], f"{job_name(j)} {what} {when(e['at'], cur['now'])}."))
            elif e["event"] == "step" and j["kind"] == "release":
                notes.append((e["at"], f"{job_name(j)} began: {STEP_WORDS.get(e['step'], e['step'])} {when(e['at'], cur['now'])}."))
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
    return [p for p in s["procs"] if p["kind"] in ("ship", "deploy") and not p.get("owner")]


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
    return f"A test run is going: {count_of(sum(done), 'group')} done" if done else "A test run is going"


def stopped_candidate(s: dict) -> str | None:
    """The release that, on this look alone, is open with nothing running it and no approval to wait for."""
    r = s["release"]
    if r and r["state"] == "active" and s["processes_read"] and not release_procs(s) and not deploying(s) \
            and not r["approval"]:
        return r["id"]
    return None


def retried(s: dict, j: dict) -> bool:
    """A newer check before queueing the same branch took its place, or a newer test run of the same release,
    or of the same branch outside one."""
    if j["kind"] == "ready":
        return any(x["kind"] == "ready" and x["started"] > j["started"] and x["branch"] == j["branch"]
                   for x in s["jobs"])
    same = "parent" if j["parent"] else "branch" if j["branch"] else "name"
    return any(x["kind"] == "tests" and x["started"] > j["started"] and x["parent"] == j["parent"]
               and x[same] == j[same] for x in s["jobs"])


def queued_gone(s: dict) -> list[str]:
    """Checks before queueing that died after they had put their branch in the queue: they did their work."""
    out = []
    for j in s["jobs"]:
        entry = s["entries"].get(j["branch"]) or {}
        # ready_at is in whole seconds
        if j["gone"] and j["kind"] == "ready" and entry.get("state") == "ready" \
                and (entry.get("ready") or 0) >= j["started"] - 1 and not retried(s, j):  # else the newer one queued it
            out.append(j["key"])
    return out


def gone_jobs(s: dict) -> list[str]:
    """Test runs and checks before queueing that, on this look alone, died without saying so and are recent: by the record file, or by when
    the watch first noticed."""
    queued = queued_gone(s)
    return [j["key"] for j in s["jobs"] if j["gone"] and j["kind"] in ("ready", "tests") and not retried(s, j)
            and j["key"] not in queued
            and s["now"] - max(j["mtime"], s["gone_since"].get(j["key"], 0)) < GONE_SHOWN_S]


def record_says_stopped(s: dict) -> bool:
    r = s["release"]
    mine = [j for j in s["jobs"] if j["kind"] == "release" and j["started"] >= (r["built"] or 0) - 3600
            and j["name"] == r["id"]]
    last = max(mine, key=lambda j: j["started"], default=None)
    return bool(last) and (last["gone"] or last["verdict"] in ("failed", "interrupted"))


def confirm(prev: dict | None, cur: dict) -> None:
    """What needs more than one look: a release that stopped, a run that died, a run to prod that vanished."""
    if prev and not cur["processes_read"]:  # nothing is known to have stopped: what ran before still counts
        recorded = {pid for j in cur["jobs"] for pid in (j["pid"], j["ppid"])}
        for part in ("procs", "tests"):
            have = recorded | {x["pid"] for x in cur[part]}
            cur[part] = cur[part] + [x for x in prev[part] if x["pid"] not in have]
    cur["gone_confirmed"] = [k for k in gone_jobs(cur) if prev and k in gone_jobs(prev)]
    # two looks, so a check that ended while it was being read is told by its own record
    cur["queued_confirmed"] = [k for k in queued_gone(cur) if prev and k in queued_gone(prev)]
    mine = stopped_candidate(cur)
    same = bool(prev) and mine is not None and stopped_candidate(prev) == mine
    if mine:
        cur["idle_since"] = prev["idle_since"] if same and prev["idle_since"] else cur["now"]
    cur["stopped_confirmed"] = same and (cur["now"] - cur["idle_since"] >= STOPPED_S or record_says_stopped(cur))
    r = cur["release"]
    if prev and r and r["approval"] and not any(p["continue"] for p in cur["procs"]):
        going = [(p["created"], p["pid"]) for p in prev["procs"] if p["continue"]]
        if going or prev["continue_died"] == r["id"]:
            cur["continue_died"] = r["id"]
            cur["continue_run"] = max(going) if going else prev.get("continue_run")


def go_ahead_trouble(s: dict) -> tuple | None:
    """The approval stays on a release whose run to prod failed or vanished; say that instead of "ready"."""
    r = s["release"]
    if not (r and r["state"] == "active" and r["approval"] and not r["prod"]) \
            or any(p["continue"] for p in s["procs"]):
        return None
    runs = [j for j in s["jobs"] if j["kind"] == "release" and j["name"] == r["id"]
            and j["started"] >= (r["approval_at"] or 0)]
    last = max(runs, key=lambda j: j["started"], default=None)
    unknown = "It is not recorded whether prod changed."
    died = s["continue_died"] == r["id"]
    if died and last and s.get("continue_run"):  # a later run's record overrides the one that vanished
        since, pid = s["continue_run"]
        died = not (last["started"] > since and pid not in (last["pid"], last["ppid"]))
    why = cut(last["detail"] or "reason not recorded").rstrip(".") if last else ""
    if last and last["verdict"] == "failed":
        return "FAILED", f"{r['id']}:golive", f"Failed while going to prod: {why}. {unknown}"
    if last and last["verdict"] == "unchecked":
        return "COULD NOT CHECK", f"{r['id']}:golive", f"Could not check while going to prod: {why}. {unknown}"
    if last and last["verdict"] == "interrupted":
        return "FAILED", f"{r['id']}:golive", f"The run to prod was stopped by hand. {unknown}"
    if (last and last["gone"]) or died:
        return "FAILED", f"{r['id']}:stopped", f"The run to prod stopped before finishing. {unknown}"
    return None


def release_seconds(s: dict) -> float:
    """Release time so far, without the wait for the go-ahead."""
    r, now = s["release"], s["now"]
    if not r["approval_at"]:
        return (r["prod"] or now) - r["built"]
    going = [p["created"] for p in s["procs"] if p["continue"]]
    return r["approval_at"] - r["built"] + ((r["prod"] or now) - min(going) if going else 0)


def release_job(s: dict) -> dict | None:
    live = [j for j in s["jobs"] if j["kind"] == "release" and j["ended"] is None and not j["gone"]]
    return max(live, key=lambda j: j["started"], default=None)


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


def replaced(c: dict) -> bool:
    return c["state"] == "invalid" and " moved to " in c["reason"]


def failed_page(r: dict) -> bool:
    return any(n.endswith(" page") and c["verdict"] == "failed" for n, c in r["checks"].items())


def starting(s: dict) -> str | None:
    """A release run that is the news: not yet in the record, or just given its number."""
    r = s["release"]
    runs = [p for p in s["procs"] if p["kind"] == "release" and p["sub"] == "run" and not p["continue"]]
    if not runs:
        return None
    if r and r["state"] == "active":
        new = not r["gamma"] and not r["checks"] and not r["approval"]
        after = s["recent"] and replaced(s["recent"][-1])  # it follows one that was replaced
        return f"Release {num(r['id'])} has started" if new and after and not release_job(s) else None
    if release_open(s):
        return None
    names = [b for p in runs for b in p["branches"]]
    said = "; ".join((s["entries"].get(b) or {}).get("summary") or b for b in names)
    return f"Starting a release: {cut(said)}" if said else "Starting a release"


def judge(s: dict) -> dict:
    now, r = s["now"], s["release"]
    problems = []  # (kind, key, sentence)
    approval = long = False
    release_runs = release_procs(s)
    side = set()  # trouble of a test run that is not the release's
    if s["unreadable"]:
        names = ", ".join(dict.fromkeys(x.split(":")[0] for x in s["unreadable"]))
        problems.append(("COULD NOT CHECK", "unreadable", f"Could not be read: {names}."))
    if not s["processes_read"]:
        problems.append(("COULD NOT CHECK", "processes", "The list of running programs could not be read."))
    if r:
        if r["state"] in ("active", "deployed"):
            for name, c in r["checks"].items():
                if c["verdict"] == "failed":
                    what = f"The {name} check failed."
                    if c.get("count"):
                        what = f"{c['count']} of {count_of(c['of'], 'page check')} failed on {name.split()[0]}: {c['first']}"
                    problems.append(("FAILED", f"{r['id']}:{name}", what))
                elif c["verdict"] == "unchecked":
                    problems.append(("COULD NOT CHECK", f"{r['id']}:{name}", f"The {name} check could not reach "
                                     "a result."))
        if r["state"] == "invalid" and release_runs and not replaced(r):
            problems.append(("FAILED", f"{r['id']}:invalid", "The release was set aside while it was still running."))
        if r["state"] == "active":
            approval = r["approval"] and not deploying(s) and not any(p["continue"] for p in release_runs)
            trouble = go_ahead_trouble(s)
            if trouble:
                approval = False
                problems.append(trouble)
            elif s["stopped_confirmed"]:
                why = "because of the failed page check" if failed_page(r) else "before finishing"
                problems.append(("FAILED", f"{r['id']}:stopped", f"Release {num(r['id'])} stopped {why}."))
            elif not approval and release_runs and r["built"] and s["normal_s"]:
                ratio = release_seconds(s) / s["normal_s"]
                long = ratio >= LONG_FACTOR
                if ratio > STUCK_FACTOR:
                    problems.append(("STUCK?", f"{r['id']}:slow", "The release has taken more than twice its usual "
                                     "time."))
    rec = release_job(s)
    if rec and rec["step"] and release_runs and not rec["waiting_since"]:
        quiet = now - rec["last_progress_at"]
        if quiet > max(STEP_FACTOR * (rec["step_usual_s"] or 0), STEP_QUIET_S):
            problems.append(("STUCK?", f"step:{rec['key']}:{rec['step']}", "No progress recorded for "
                             f"{span(quiet)} in the step: {STEP_WORDS.get(rec['step'], rec['step'])}."))
    mine = len(problems)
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
        if j and t not in waiting and j["usual_s"]:
            busy = worked(s, j)  # preflight included, as in the past runs the usual time comes from
            if busy > STUCK_FACTOR * j["usual_s"] and busy - j["usual_s"] >= OVER_S:
                problems.append(("STUCK?", f"long:{j['key']}", f"{run_name(s, t)} has taken more than twice its "
                                 "usual time."))
    ours = {f"{kind}:{t['pid']}" for t in s["tests"] if t["release"] or t["owner"] for kind in ("tests", "wait")}
    ours |= {f"long:{t['record']['key']}" for t in s["tests"] if (t["release"] or t["owner"]) and "record" in t}
    side |= {p[1] for p in problems[mine:]} - ours
    for j in s["jobs"]:
        if j["key"] in s["gone_confirmed"]:
            how = "before" if j["kind"] == "ready" else "without"
            problems.append(("FAILED", f"gone:{j['key']}", f"{job_name(j)} stopped {how} finishing (closed or "
                             f"crashed); its last recorded progress was at {clock(j['last_progress_at'])}."))
            if not (r and j["parent"] == r["id"]) and not j["owned"]:
                side.add(f"gone:{j['key']}")
    for name in s["bad_records"]:
        problems.append(("COULD NOT CHECK", f"record:{name}", f"A progress record could not be read: {name}."))
    d = s["deploy"]
    if d:
        key = f"{d['stage']}:{d['sha7']}:{d['since']}"
        if d["failed"]:
            problems.append(("FAILED", key + ":failed", f"The {d['stage']} deploy failed."))
        for name, n in d["stalled"]:
            problems.append(("STUCK?", f"{key}:stalled:{name}:{n}", f"The {d['stage']} deploy raised a stall alert "
                             f"on {name.replace('_', ' ')}."))
        for step in d["steps"]:
            n, seen = step["normal_s"], step["seen_s"]
            stall = f"{key}:stalled:{step['name']}:{step['stall']}"  # one stall, however it was noticed
            if n is not None and seen is not None and seen > max(STEP_FACTOR * n, n + STEP_EXTRA_S) \
                    and stall not in (p[1] for p in problems):
                problems.append(("STUCK?", stall, f"Deploy step {step['name'].replace('_', ' ')} "
                                 f"has run at least {span(seen)}; it usually takes {span(n)}."))
    kinds = [p[0] for p in problems if p[1] not in side]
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
    if not worst and starting(s):
        state = starting(s)
    if not worst and stopped_candidate(s):
        state = (f"Release {num(r['id'])} is merged, the next step has not started"
                 if not r["gamma"] and not r["checks"] else f"Release {num(r['id'])} has no program running it right now")
    if not worst and side and not release_open(s) and not side_job(s):
        first = next(p[0] for p in problems if p[1] in side)
        state = {"FAILED": "A test run stopped without finishing", "LONG WAIT": "A test run has been waiting a long time",
                 "STUCK?": "A test run looks stuck"}.get(first, state)
        if first == "FAILED" and any(j["kind"] == "ready" and f"gone:{j['key']}" in side for j in s["jobs"]):
            state = "A check before queueing stopped before finishing"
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


def noted(s: dict | None) -> tuple | None:
    """(id, tip, text) of what a release that is ready for prod was recorded as waiting for."""
    r = (s or {}).get("release")
    return (r["id"], r["tip"], r["waiting"]) if r and r.get("waiting") and judge(s)["approval"] else None


def waiting_line(s: dict) -> str:
    return f"Waiting for: {cut(noted(s)[2])}"


def mark_announced(prev: dict | None, cur: dict) -> bool:
    """Whether the note is to be told now. What was told stays in the snapshot, so a deploy that comes and goes
    while it stands does not tell it again; a cleared note is forgotten."""
    said, note, r = (prev or {}).get("announced"), noted(cur), cur["release"]
    cur["announced"] = list(note) if note else said if r and r.get("waiting") else None
    return bool(note) and list(note) != said


def go_ahead_overdue(s: dict) -> str | None:
    """The release that has been ready for prod for longer than usual on this look."""
    r = s["release"]
    late = r and not noted(s) and r["approval_at"] and s["now"] - r["approval_at"] > LONG_GO_AHEAD_S and judge(s)["approval"]
    return r["id"] if late else None


def ready_note(r: dict, now: float) -> tuple[float, str]:
    return r["approval_at"] or now, (f"Release {num(r['id'])} was ready for prod, waiting for the go-ahead "
                                     f"{when(r['approval_at'], now)}.")


def progressed(prev: dict, cur: dict, key: str) -> bool:
    """The test run behind a "looks stuck" is still there, not waiting, and finished something since."""
    paused = {t["pid"] for t in waiting_runs(cur)}
    for t in cur["tests"]:
        if key in (f"tests:{t['pid']}", f"long:{t.get('record', {}).get('key')}") and t["pid"] not in paused:
            before = next((x for x in prev["tests"] if x["pid"] == t["pid"]), None)
            return bool(before) and (t["last"] or 0) > (before["last"] or 0)
    return False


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
    if prev:
        seen = {c["id"]: c for c in prev["recent"] + [prev["release"]] if c}
        for c in cur["recent"] + [r]:
            if c and replaced(c) and c["id"] in seen and not replaced(seen[c["id"]]):
                notes.append((now, replaced_line(c)))
    if did in ("undo", "back") and doing != did:
        n = num(prev["release"]["id"])
        name = "undo test" if did == "undo" else f"redeploy of release {n}"
        sha = (prev["deploy"] or {}).get("sha7") or next((p["ref"] for p in deploying(prev) if p["ref"]), "")
        began = (prev["deploy"] or {}).get("since") or min((p["created"] for p in deploying(prev)), default=prev["now"])
        row = next((x for x in reversed(cur["deployed"]) if x["stage"] == "gamma" and x["at"]
                    and x["at"] >= began - 1 and sha and str(x["commit"]).startswith(sha[:7])), None)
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
        if key not in old and key not in cur.get("told_stalls", []):
            lead = "Work ended unexpectedly" if key.endswith(":stopped") else \
                {"FAILED": "Failed", "COULD NOT CHECK": "Could not check", "STUCK?": "Looks stuck",
                 "LONG WAIT": "Long wait"}[kind]
            own = key.startswith("gone:") or text.startswith(lead) or " because of the failed page check" in text
            posts.append(text if own else f"{lead}: {text}")
    new_keys = {p[1] for p in j["problems"]}
    posts += [f"No longer stuck: {text}" for kind, key, text in old.values()
              if kind == "STUCK?" and key not in new_keys and progressed(prev, cur, key)]
    if j["approval"] and not (pj and pj["approval"]):
        notes.append(ready_note(r, now))
    if mark_announced(prev, cur):
        posts.append(waiting_line(cur))
    late = go_ahead_overdue(cur)
    if late and not (prev and go_ahead_overdue(prev) == late):
        posts.append(f"Release {num(late)} has waited {span(now - r['approval_at'])} for the go-ahead, "
                     "longer than usual.")
    for job in cur["jobs"]:
        if prev and job["key"] in cur["queued_confirmed"] and job["key"] not in prev.get("queued_confirmed", []):
            posts.append(f"Queued: {ready_what(job)}")
    recorded_left = False
    for p in prev["procs"] if prev else []:
        if p["sub"] == "ready" and p["kind"] == "release" and p["pid"] not in {x["pid"] for x in cur["procs"]}:
            if any(x["kind"] == "ready" and p["pid"] in (x["pid"], x["ppid"]) and x["started"] >= p["created"] - 60
                   for x in cur["jobs"]):
                recorded_left = True  # its record says how it ended
                continue
            entry = cur["entries"].get(p["branch"]) or {}
            # an entry queued before this command started is an earlier one: this command did not queue it
            queued = entry.get("state") == "ready" and (entry.get("ready") or 0) >= p["created"] - 1
            what = cut(p["summary"] or p["branch"] or "summary not recorded")
            posts.append(f"Queued: {what}" if queued else
                         f"The checks before queueing did not pass, or were stopped: {what}")
    # an open release between two of its steps has not finished
    if prev and is_running(prev) and not is_running(cur) and not (r and r["state"] == "active") \
            and not recorded_left and not any(p != STARTED for p in posts):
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


def cut(text: str, limit: int = SUMMARY_CUT) -> str:
    text = " ".join(text.split()).replace("\u2014", ",").replace("\u2192", "to")
    if len(text) <= limit:
        return text
    head = text[:limit + 1]
    end = max((m.end() for m in re.finditer(r"[.!?](?= )", head)), default=0)
    if end >= limit // 2:
        return head[:end]
    return head.rsplit(" ", 1)[0].rstrip(" ,;:.(") + "..."


def num(ident) -> str:
    """20261228-23 reads as 23; anything else (a run still named after its branches) is left as it is."""
    m = RELEASE_ID.fullmatch(str(ident))
    return m[1] if m else str(ident)


def run_name(s: dict, t: dict) -> str:
    if t["release"] and s["release"]:
        return f"The test run for release {num(s['release']['id'])}"
    if t["owner"]:
        return "The test run inside it"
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
    rec = release_job(s)
    step = (STEP_WORDS.get(rec["step"], rec["step"]) if rec["step"] else "just started") if rec else None
    waiting = waiting_runs(s)
    running = [t for t in s["tests"] if t not in waiting]
    on = []
    what = headline(s)
    ready = sorted((p for p in s["procs"] if p["kind"] == "release" and p["sub"] == "ready"),
                   key=lambda p: p["created"])

    def step_of(p):
        if not p.get("step"):
            return ""
        if p.get("step_started") is None:
            return f" Step: {p['step']}."
        return f" Step: {p['step']}, {span(now - p['step_started'])} so far."

    def list_ready():
        for p in ready[:3]:
            said = cut(p["summary"] or p["branch"] or "summary not recorded").rstrip(".")
            add("Now", f"Checking before queueing: {said}. Running for {span(now - p['created'])}.{step_of(p)}")
        if len(ready) > 3:
            add("Now", f"{count_of(len(ready) - 3, 'more check is', 'more checks are')} running.")

    labelled = len(ready) > 1 or bool(ready and (active or release_procs(s)))  # else the one Now line is its
    if active:
        doing = (["running its tests"] if any(t["release"] for t in running) else []) + \
                ([f"deploying to {d['stage']}"] if d and not what else []) + \
                [f"running the {p['kind'].split('_')[0]} check" for p in s["procs"]
                 if p["kind"].endswith("_check") and not p.get("owner")]
        idle = "just started" if not r["gamma"] and not r["checks"] else "between steps"
        state = "ready for prod" if j["approval"] else " and ".join(dict.fromkeys(doing)) or (
            f"at the step: {step}" if step and step != "just started" else step or (
                idle if release_procs(s) else "not being run by any program right now"))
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
    elif rec and release_procs(s):
        add("Now", f"A new release: {step}.")
    elif side_job(s) and labelled:
        pass  # listed below
    elif side_job(s):
        p = min((x for x in s["procs"] if x["kind"] == "release"), key=lambda x: x["sub"] != "ready")
        said = cut(p["summary"]) if p.get("summary") else side_job(s)
        add("Now", f"{said.rstrip('.')}. Running for {span(now - p['created'])}.{step_of(p)}")
    elif is_running(s):
        names = sorted({"release tool" if p["kind"] == "release" else p["kind"].replace("_", " ") for p in s["procs"]})
        add("Now", f"No release is in progress. Running: {', '.join(names)}.")
    else:
        add("Now", "Nothing is running.")
    if labelled:
        list_ready()
    lines_done = []
    if rec:
        usual = f", usually {span(rec['step_usual_s'])}" if rec["step_usual_s"] else ", usual time not recorded"
        holding = f" It is waiting on {rec['waiting_on']}." if rec["waiting_on"] else ""
        lines_done.append(f"Current step: {step}, {span(now - rec['step_started'])} so far{usual}.{holding}"
                          if rec["step"] else "Current step: just started.")
    for t in running:
        rec_t = t.get("record")
        files = f", {count_of(t['files'], 'test file')} in all" if t["files"] else ""
        limited = "" if t["release"] or rec_t else ", limited detail (its output is not saved)"
        if rec_t:
            count = f"{rec_t['done']} of {count_of(rec_t['total'], 'group')} done" if rec_t["total"] else "group count not planned yet"
            if rec_t["failed"]:
                count += f", {count_of(rec_t['failed'], 'new failure')} so far (first: {rec_t['failures'][0]})"
            count += f", {span(worked(s, rec_t))} so far" + (f", usually {span(rec_t['usual_s'])}" if rec_t["usual_s"]
                                                           else ", usual time not recorded")
        elif t["done"] is None:
            count = "test group count not recorded"
        elif t["total"]:
            estimate = f" (the run estimated {span(t['estimate_s'])} of testing)" if t["estimate_s"] else ""
            count = f"{min(t['done'], t['total'])} of {count_of(t['total'], 'test group')} finished{estimate}"
        else:
            count = f"{count_of(t['done'], 'test group')} finished, total not recorded"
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
        add("Time so far", f"{span(release_seconds(s))}; {usual}.")
    if is_running(s):
        held = [wait_line(s, t) for t in waiting]
        add("Waiting", " ".join(held[:2]) + (f" {count_of(len(held) - 2, 'more is', 'more are')} waiting." if len(held) > 2 else "")
            if held else "No test run is waiting.")
    failed = sum(t["record"]["failed"] for t in s["tests"] if "record" in t)
    new_failures = [f"{count_of(failed, 'new test failure')} so far."] if failed else []
    if j["problems"]:
        add("Looks", " ".join(p[2] for p in j["problems"][:3]))
    elif j["approval"] and noted(s):
        since = when(r["waiting_at"], now).removeprefix("at ")
        add("Looks", " ".join([f"{waiting_line(s)} (since {since})"] + new_failures))
    elif j["approval"]:
        waited = now - r["approval_at"] if r["approval_at"] else 0
        add("Looks", f"It has waited {span(waited)} for the go-ahead, longer than usual." if waited > LONG_GO_AHEAD_S
            else "Normal. The release session gives the go-ahead. It has not recorded what it is waiting for.")
    elif is_running(s):
        said = ["Taking longer than usual."] if j["long"] else []
        add("Looks", " ".join(said + new_failures) or "No problem recorded.")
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


def post(state: Path, memory: dict, found: list, status: str, now: float, every_s: float, running: bool,
         keep: bool = True, tail: str | None = None) -> str:
    """Build the message, then save it. The caller takes `memory` as its own only when this returns."""
    notes = sorted([list(n) for n in (memory.get("pending") or {}).get("notes", [])] + memory.get("notes", []))
    ident = uuid.uuid4().hex[:8]
    tail = tail or (f"Next update by {clock(now + every_s)} at the latest, sooner if something changes." if running
            else "Next update when something starts.")
    if notes:
        since = "- **Since the last update:** " + " ".join(dict.fromkeys(text for _, text in notes))
        status = f"{status}\n{since}" if status else since
    text = f"UPDATE {ident}\n" + "\n".join(found) + (f"\n\n{status}" if status else "") + f"\n\n{tail}"
    memory.update(pending={"id": ident, "events": found, "notes": notes, "at": now}, last_post_at=now, notes=[])
    try:
        save(state, memory)
    except OSError:
        if keep:
            raise
    return text


def status_of(cur: dict | None) -> str:
    try:
        return render(cur) if cur else ""
    except Exception:  # noqa: BLE001 -- the news goes out without the status
        return "Note: the full status could not be written."


def work_keys(s: dict) -> list[str]:
    """What "work started" is said once for: the open release, else each test run or program."""
    r = s.get("release")
    # its last prod checks are the same work, whatever new process or step they run in
    if r and (r.get("state") == "active" or release_open(s)):
        return [r["id"]]
    return [f"tests:{t['pid']}:{int(t['created'])}" for t in s.get("tests", []) if not t.get("owner")] or [
        f"{p['kind']}:{p['pid']}:{int(p['created'])}" for p in s.get("procs", []) if not p.get("owner")]


def current_keys(s: dict) -> list[str]:
    """work_keys, and each check before queueing: one starts beside a release or a test run, which have the keys."""
    ready = [f"release:{p['pid']}:{int(p['created'])}" for p in s.get("procs", [])
             if p["kind"] == "release" and p.get("sub") == "ready"]
    return list(dict.fromkeys(work_keys(s) + ready))


def known(key: str, started: list) -> bool:
    """A release.py command's process and its record give start times some seconds apart: the same work."""
    if key in started:
        return True
    name, _, at = key.rpartition(":")
    return name.startswith("release:") and any(
        k.rpartition(":")[0] == name and abs(int(k.rpartition(":")[2]) - int(at)) <= 60 for k in started)


def start_line(s: dict, new: list, going: list) -> str | None:
    """"Work started.", or the names of what joined announced work. None when only test runs joined: they are
    told by follow_test_runs."""
    if not going:
        return STARTED
    by_key = {f"{p['kind']}:{p['pid']}:{int(p['created'])}": p for p in s["procs"]}
    said = []
    for key in new:
        p = by_key.get(key)
        if key.startswith(("tests:", "run_tests:")):
            continue
        if p is None:  # an open release's key is its id
            said.append(f"release {num(key)}")
        elif p["kind"] != "release":
            said.append(p["kind"].replace("_", " "))
        elif p["sub"] == "ready":
            what = cut(p["summary"] or p["branch"] or "a change").rstrip(".")
            said.append(f"checking {what} before it joins the release queue")
        else:
            what = (p["sub"] == "run" and starting(s)) or side_job({**s, "procs": [p]}) or "a release run"
            said.append(what[0].lower() + what[1:])
    return f"Also started: {'; '.join(dict.fromkeys(said))}." if said else None


def settle(cur: dict) -> None:
    """Leave out test runs outside a release that are too young to mention: most end at once."""
    young = {t["pid"] for t in cur["tests"] if not t["release"] and cur["now"] - t["created"] < BRIEF_RUN_S}
    cur["tests"] = [t for t in cur["tests"] if t["pid"] not in young]
    cur["procs"] = [p for p in cur["procs"] if p["pid"] not in young]


def follow_test_runs(memory: dict, cur: dict, found: list, notes: list) -> None:
    """Test runs outside a release: one "started" for the lot, later ones listed, one line when all are done."""
    runs = [t for t in cur["tests"] if not t["release"] and not t["owner"]]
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
        # a recorded run that waits is named by its own record ("... started waiting on ...")
        notes += [(cur["now"], f"Another test run is {'waiting' if t in waiting else 'running'}.") for t in new
                  if not ("record" in t and t in waiting)]
        if only_tests(cur) and STARTED in found:
            found.remove(STARTED)
    memory["test_runs"] = {"recorded": all("record" in t for t in runs), "since": min([t["created"] for t in runs] + ([seen["since"]] if seen else [])),
                           "pids": sorted({t["pid"] for t in runs} | set(seen["pids"] if seen else []))}


def tells_deploy_failure(post: str) -> bool:
    """A post of this look that already says a deploy failed."""
    return post.startswith(("Failed: the undo test", "Failed: the redeploy", "Failed while going to prod")) or (
        post.startswith("The release run ") and (" ended failed" in post or " was stopped by hand" in post))


def follow_stalls(memory: dict, cur: dict, found: list) -> list[str]:
    """Remembers the stalls that were told, so none is told twice, and says once that a slow step finished, or
    that it failed when no other post does. The log is read here because the deploy may be over by the next look."""
    stalls, d = memory.setdefault("stalls", {}), cur["deploy"]
    for _, key, _ in judge(cur)["problems"] if d else []:
        if ":stalled:" in key and key not in stalls:
            step = key.rsplit(":", 2)[1]
            stalls[key] = {"log": d["log"], "step": step, "ends": d["ends"].get(step, 0), "done": False}
    said = []
    for stall in stalls.values():
        if stall["done"] or not stall["log"]:
            continue
        log, live = Path(stall["log"]), bool(d) and d["log"] == stall["log"]
        if not live and (not log.is_file() or cur["now"] - log.stat().st_mtime > STALL_KEPT_S):
            stall["done"] = True  # nothing more is coming: stop reading it
            continue
        ends = log_steps(read_text(log) if log.is_file() else "")[1]
        after = ends.get(stall["step"], [])[stall["ends"]:]
        if live and d["failed"]:
            stall["done"] = True  # the live deploy's failure is told as one
        elif after and after[0] != "failed":
            stall["done"] = True
            said.append(f"The slow step finished: {stall['step'].replace('_', ' ')}.")
        elif after and not (release_job(cur) and release_procs(cur)):  # a running release tells its own end
            stall["done"] = True
            if not any(map(tells_deploy_failure, found)):
                said.append(f"Failed: The {log.name.split('-')[0]} deploy failed.")
    memory["stalls"] = dict(list(stalls.items())[-50:])
    return said


def compare(memory: dict, cur: dict) -> tuple[list, list]:
    """The events since the saved look. A saved look of another shape is dropped, and what the release records date
    after the last message is reported in its place."""
    last = memory.get("last")
    if not memory.pop("stale", False):
        try:
            confirm(last, cur)
            return events(last, cur)
        except (KeyError, TypeError, AttributeError, IndexError, ValueError):
            pass
    confirm(None, cur)
    since = memory.get("last_post_at")
    if since is None:
        return events(None, cur)
    posts, notes = [], []
    for at, text, news in recorded_events({"now": since, "recent": [], "release": None}, cur):
        posts.append(text) if news else notes.append((at, text))
    j, r = judge(cur), cur["release"]
    if j["approval"] and r["approval_at"] and r["approval_at"] > since:
        notes.append(ready_note(r, cur["now"]))
    try:  # work the old state already had has not started now
        before = set(current_keys(last or {}))
    except (KeyError, TypeError, AttributeError):
        before = set()
    memory["started"] = memory.get("started", []) + [k for k in current_keys(cur) if k in before]
    posts += [STARTED] if is_running(cur) else []
    if mark_announced(last if isinstance(last, dict) else None, cur):
        posts.append(waiting_line(cur))
    return posts + [f"Failed: {text}" for kind, _, text in j["problems"] if kind == "FAILED"], notes


def watch(state: Path, look, every_s: float, poll_s: float, ack: str | None, clock_=time.time,
          sleep=time.sleep) -> str:
    """Block until there is something to report and return it. A report nobody acknowledged is carried into the
    next one, and printed again alone at most every REPRINT_S."""
    try:
        memory = json.loads(state.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        memory = {}
    if memory.get("schema") != SCHEMA:
        memory["stale"] = True
    memory["schema"] = SCHEMA
    pending = memory.get("pending")
    if pending and pending["id"] == ack:
        memory["pending"] = pending = None
        try:
            save(state, memory)
        except OSError:
            pass  # it is saved with the next report
    unsent = [e for e in pending.get("events", []) if e not in (HEARTBEAT, STILL_WAITING)] if pending else None
    failures = 0
    while True:
        now = clock_()
        cur = None
        running = False
        try:
            work = json.loads(json.dumps(memory))  # taken over only once the report is built and saved
            cur = look(now)
            settle(cur)
            running = is_running(cur)
            work["seen_steps"] = mark_steps(cur, work.get("seen_steps") or {})
            noticed = work.get("gone") or {}
            cur["gone_since"] = work["gone"] = {j["key"]: noticed.get(j["key"], now) for j in cur["jobs"] if j["gone"]}
            work["owned"] = sorted({j["key"] for j in cur["jobs"] if j["owned"]} |
                                   {k for k in work.get("owned", []) if any(j["key"] == k for j in cur["jobs"])})
            if cur["unreadable"]:
                raise RuntimeError("; ".join(cur["unreadable"]))
            cur["told_stalls"] = list(work.get("stalls", {}))
            # a carried "Waiting for" that no longer holds is dropped, and counts as not told
            carried = unsent
            if unsent:
                line = waiting_line(cur) if noted(cur) else None
                carried = [e for e in unsent if e == line or not e.startswith("Waiting for: ")]
                if carried != unsent:
                    (work.get("last") or {}).pop("announced", None)
                    carried = carried or None
            found, notes = compare(work, cur)
            running = is_running(cur)  # an unreadable process list keeps what ran before
            started = work.get("started", [])
            on = current_keys(cur)
            keys = [k for k in on if not known(k, started)]
            if STARTED in found:
                line = start_line(cur, keys, [k for k in on if known(k, started)]) if keys else None
                at = found.index(STARTED)
                found[at:at + 1] = [line] if line else []
            if running:
                work["started"] = (started + keys)[-200:]
            follow_test_runs(work, cur, found, notes)
            told, listed = record_events(work, cur)
            if told or any("record" in t for t in cur["tests"]):
                found = [x for x in found if x != "The running work has finished."]
            found += told
            found += follow_stalls(work, cur, found)
            notes += listed
            work["notes"] = work.get("notes", []) + [list(n) for n in notes]
            waiting = judge(cur)["approval"]
            beat = HEARTBEAT if running else STILL_WAITING
            explained = waiting and noted(cur)  # a recorded wait is not repeated
            if carried is not None:
                due = bool(found) or now - pending["at"] >= REPRINT_S
                found = list(dict.fromkeys(carried + found)) or \
                    [beat if running or waiting else "The running work has finished."]
                if explained and not running and found == [STILL_WAITING]:
                    due = False
            else:
                if not found and now - work.get("last_post_at", 0) >= every_s \
                        and (running or (waiting and not explained and "last_post_at" in work)):
                    found = [beat]
                due = bool(found)
            work["last"] = {**cur, "jobs": [{**j, "events": []} for j in cur["jobs"]]}
            if due:
                return post(state, work, found, status_of(cur), now, every_s, running or waiting,
                            tail="Next update when this release moves on." if explained and not running else None)
            save(state, work)
            memory = work
            failures = 0
        except Exception as e:  # noqa: BLE001 -- a watch must not die silently
            failures += 1
            if failures >= BROKEN_AFTER:
                broken = [f"The status reader is broken: it failed {failures} times in a row.",
                          f"Detail: {type(e).__name__}: {cut(str(e))}"]
                return post(state, memory, (unsent or []) + broken, status_of(cur), now, every_s, True, keep=False)
        sleep(poll_s if running or failures else 2 * poll_s)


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
