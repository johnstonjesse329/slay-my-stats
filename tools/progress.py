"""What long tools are doing right now, on disk, for a reader on the same PC. Stdlib only.

Folder: <git common dir>/progress/ (shared by every worktree), or SMS_PROGRESS_DIR. Per job:

- <kind>-<pid>-<start epoch>.json: the snapshot, replaced whole on each change. Times are epoch seconds (UTC).
  last_progress_at moves only on real progress (count, step, plan, resume), never on a timer. A job with no
  "ended" whose pid is gone, or started at another time than proc_start, died without saying so.
- the same name .jsonl: the journal, one line per event.

history.jsonl gets one row per finished job, for working out normal durations.

Recording never raises and never changes what the tool does: the first failure prints one warning to stderr.
"""
from __future__ import annotations

import functools
import json
import os
import re
import subprocess
import sys
import threading
import time
from pathlib import Path

import run_lock

SCHEMA = 1
REPO = Path(__file__).resolve().parents[1]
DIR_VAR = "SMS_PROGRESS_DIR"
PARENT_VAR = "SMS_PROGRESS_PARENT"  # the release id a test run belongs to
KEEP_S = 7 * 86400
RETRY_S = 0.2  # how long a replace is retried while a reader holds the file open
END_RETRY_S = 2.0
NAMES = 5
HISTORY_ROWS = 500
COUNT_RETRY_S = 0.02  # the next save carries the same data
OURS = re.compile(r"(tests|release|ready)-\d+-\w+\.json(\..+\.tmp)?")  # what this module writes; sweep touches nothing else


def pid_alive(pid: int) -> bool:
    if os.name == "nt":
        import ctypes
        k32 = ctypes.windll.kernel32
        h = k32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            return k32.GetLastError() == 5  # access denied: it exists
        code = ctypes.c_ulong()
        ok = k32.GetExitCodeProcess(h, ctypes.byref(code))
        k32.CloseHandle(h)
        return bool(ok) and code.value == 259  # STILL_ACTIVE
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def proc_start(pid: int) -> str | None:
    """When process `pid` started, as an opaque string; None when it is not running. A pid alone can be reused."""
    if not pid_alive(pid):
        return None
    if os.name == "nt":
        import ctypes
        from ctypes import wintypes
        k32 = ctypes.WinDLL("kernel32")
        k32.OpenProcess.restype = wintypes.HANDLE
        k32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
        k32.GetProcessTimes.argtypes = (wintypes.HANDLE, *[ctypes.POINTER(wintypes.FILETIME)] * 4)
        k32.CloseHandle.argtypes = (wintypes.HANDLE,)
        h = k32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            return None
        t = [wintypes.FILETIME() for _ in range(4)]
        ok = k32.GetProcessTimes(h, *map(ctypes.byref, t))
        k32.CloseHandle(h)
        return f"{t[0].dwHighDateTime}.{t[0].dwLowDateTime}" if ok else None
    try:
        fields = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()
        return None if fields[0] == "Z" else fields[19]   # a zombie has ended
    except OSError:
        p = subprocess.run(["ps", "-o", "lstart=", "-p", str(pid)], capture_output=True, text=True)
        return p.stdout.strip() or None


def folder_for(worktree=None) -> Path:
    override = os.environ.get(DIR_VAR)
    if override:
        return Path(override)
    return run_lock.lock_dir(Path(worktree or REPO), say=lambda text: None).with_name("progress")


def branch_of(worktree) -> str:
    """The checked out branch, read from .git itself (no git process); "" when detached or unreadable."""
    try:
        dot = Path(worktree) / ".git"
        if dot.is_file():
            dot = Path(worktree) / dot.read_text(encoding="utf-8").partition("gitdir:")[2].strip()
        head = (dot / "HEAD").read_text(encoding="utf-8").strip()
        return head.partition("ref: refs/heads/")[2]
    except OSError:
        return ""


def _replace(path: Path, data: dict, budget: float) -> None:
    tmp = path.with_name(f"{path.name}.{os.getpid()}-{threading.get_ident()}.tmp")
    try:
        tmp.write_text(json.dumps(data), encoding="utf-8")
        end, pause = time.monotonic() + budget, 0.01
        while True:
            try:
                os.replace(tmp, path)
                return
            except PermissionError:
                if time.monotonic() + pause > end:
                    raise
                time.sleep(pause)
                pause = min(pause * 2, 0.1)
    finally:
        if tmp.exists():
            tmp.unlink()


def _append(path: Path, row: dict) -> None:
    with open(path, "a", encoding="utf-8") as f:
        f.write(json.dumps(row) + "\n")


def _recorded(method):
    """Locked, skipped for a job that records nothing, and never raising."""
    @functools.wraps(method)
    def run(self, *args, **kwargs):
        if self.path is None or self.state["ended"] is not None:
            return
        try:
            with self.lock:
                if self.state["ended"] is None:
                    method(self, *args, **kwargs)
        except Exception as e:  # noqa: BLE001 -- recording must not change what the tool does
            self.warn(e)
    return run


class Job:
    """One job's record. With no path (OFF, or recording is impossible) every call does nothing."""

    def __init__(self, path: Path | None = None, state: dict | None = None):
        self.path, self.state = path, state or {}
        self.lock = threading.RLock()
        self.seq = 0
        self.warned = False

    def warn(self, e: BaseException) -> None:
        if not self.warned:
            self.warned = True
            try:
                print(f"WARNING: progress was not recorded ({type(e).__name__}: {e}).", file=sys.stderr, flush=True)
            except Exception:  # noqa: BLE001
                pass

    def save(self, budget: float = RETRY_S) -> None:
        try:
            _replace(self.path, self.state, budget)
        except Exception as e:  # noqa: BLE001
            self.warn(e)

    def journal(self, event: str, **fields) -> None:
        if not self.seq and self.path.with_suffix(".jsonl").is_file():
            self.seq = len(self.path.with_suffix(".jsonl").read_bytes().splitlines())
        self.seq += 1
        try:
            _append(self.path.with_suffix(".jsonl"), {"n": self.seq, "at": time.time(), "event": event, **fields})
        except Exception as e:  # noqa: BLE001
            self.warn(e)

    def _close_step(self, now: float) -> None:
        s = self.state
        if s["step"]:
            took = now - s["step_started"] - self._waited_in_step(now)
            s["steps"][s["step"]] = round(s["steps"].get(s["step"], 0) + took, 3)

    def _waited_in_step(self, now: float) -> float:
        """How much of the wait going on now falls in the current step: a step's time is working time."""
        s = self.state
        return 0 if s["waiting_since"] is None else now - max(s["waiting_since"], s["step_started"])

    def _close_wait(self, now: float) -> None:
        s = self.state
        if s["waiting_since"] is not None:
            if s["step"]:
                s["steps"][s["step"]] = round(s["steps"].get(s["step"], 0) - self._waited_in_step(now), 3)
            s["waited_s"] = round(s["waited_s"] + now - s["waiting_since"], 3)
            s["waiting_on"] = s["waiting_since"] = None

    @_recorded
    def rename(self, name: str) -> None:
        if name != self.state["name"]:
            self.state["name"] = name
            self.save()

    @_recorded
    def step(self, name: str, n: int | None = None, of: int | None = None) -> None:
        now, s = time.time(), self.state
        new = name != s["step"]
        if new:
            self._close_step(now)
            s.update(step=name, step_started=now)
        s.update(step_n=n, step_of=of, last_progress_at=now)
        self.save()
        if new:
            self.journal("step", step=name)

    @_recorded
    def plan(self, total: int, expected_s: float | None) -> None:
        self.state.update(total=total, expected_s=expected_s, last_progress_at=time.time())
        self.save()

    @_recorded
    def count(self, done: int = 1, failed=()) -> None:
        """Add `done` finished units and the names of what newly failed in them."""
        s, names = self.state, list(failed)
        first = bool(names) and not s["failed"]
        s["done"] += done
        s["failed"] += len(names)
        s["failures"] = (s["failures"] + names)[:NAMES]
        s["last_progress_at"] = time.time()
        self.save(COUNT_RETRY_S)
        if first:
            self.journal("first failure", name=names[0])

    @_recorded
    def waiting(self, on: str) -> None:
        s = self.state
        new = s["waiting_since"] is None
        s["waiting_on"] = on
        if new:
            s["waiting_since"] = time.time()
        self.save()
        if new:
            self.journal("waiting", on=on)

    @_recorded
    def resumed(self) -> None:
        if self.state["waiting_since"] is None:
            return
        now = time.time()
        self._close_wait(now)
        self.state["last_progress_at"] = now
        self.save()
        self.journal("resumed")

    @_recorded
    def end(self, verdict: str, detail: str = "") -> None:
        now, s = time.time(), self.state
        self._close_wait(now)
        self._close_step(now)
        s.update(ended=now, verdict=verdict, detail=detail)
        self.save(END_RETRY_S)
        self.journal("ended", verdict=verdict, detail=detail)
        _append(self.path.parent / "history.jsonl",
                {"kind": s["kind"], "name": s["name"], "seconds": round(now - s["started"], 3),
                 "waited_s": s["waited_s"], "total": s["total"], "expected_s": s["expected_s"], "verdict": verdict, "steps": s["steps"], "at": now})


OFF = Job()


def _read(path: Path) -> dict | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def sweep(folder: Path, now: float | None = None) -> None:
    """Remove the files of jobs that ended or died more than KEEP_S ago."""
    old = (now or time.time()) - KEEP_S
    trim_history(folder)
    for path in folder.glob("*"):
        try:
            if not OURS.fullmatch(path.name) or path.stat().st_mtime >= old:
                continue
            s = _read(path) if path.suffix == ".json" else None
            if s is not None and "schema" not in s:
                continue
            if s and s.get("ended") is None and s.get("proc_start") and proc_start(s["pid"]) == s["proc_start"]:
                continue  # still running, however long it has said nothing
            path.unlink()
            if path.suffix == ".json":
                path.with_suffix(".jsonl").unlink(missing_ok=True)
        except (OSError, KeyError, TypeError):
            pass


def trim_history(folder: Path) -> None:
    """Keep history.jsonl to its newest HISTORY_ROWS rows."""
    path = folder / "history.jsonl"
    try:
        rows = path.read_text(encoding="utf-8").splitlines()
        if len(rows) > HISTORY_ROWS:
            tmp = path.with_name(f"history.jsonl.{os.getpid()}.tmp")
            tmp.write_text("\n".join(rows[-HISTORY_ROWS:]) + "\n", encoding="utf-8")
            os.replace(tmp, path)
    except OSError:
        pass


def start(kind: str, name: str, expected_s: float | None = None, total: int | None = None, parent: str | None = None,
          **facts) -> Job:
    """A new job's record. `facts` go in the snapshot; `worktree` also says which repo's folder to use."""
    try:
        now, pid = time.time(), os.getpid()
        worktree = str(facts.get("worktree") or REPO)
        folder = folder_for(worktree)
        folder.mkdir(parents=True, exist_ok=True)
        sweep(folder)
        state = {"branch": branch_of(worktree), **facts, "worktree": worktree, "schema": SCHEMA, "kind": kind,
                 "name": name, "pid": pid, "ppid": os.getppid(), "proc_start": proc_start(pid), "parent": parent,
                 "started": now, "last_progress_at": now, "step": None, "step_started": None, "step_n": None,
                 "step_of": None, "steps": {}, "done": 0, "total": total, "failed": 0, "failures": [],
                 "waiting_on": None, "waiting_since": None, "waited_s": 0.0, "expected_s": expected_s,
                 "ended": None, "verdict": None, "detail": ""}
        job = Job(folder / f"{kind}-{pid}-{int(now)}.json", state)
        job.save()
        job.journal("started", kind=kind, name=name)
        return job
    except Exception as e:  # noqa: BLE001
        OFF.warned = False
        OFF.warn(e)
        return Job()


def close_for(pid: int, detail: str, worktree=None) -> None:
    """End, as "replaced", the record of a job the caller has just killed. `pid` is the process it started: on
    Windows a venv's python.exe starts the real interpreter as a child, so the record's parent pid counts too."""
    try:
        found = [(s["started"], path, s) for path in folder_for(worktree).glob("*-*-*.json")
                 if (s := _read(path)) and s.get("ended") is None and pid in (s.get("pid"), s.get("ppid"))]
        if found:
            _, path, state = max(found, key=lambda f: f[0])
            Job(path, state).end("replaced", detail)
    except Exception as e:  # noqa: BLE001
        Job().warn(e)
