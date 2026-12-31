"""Turns for tools/run_tests.py across worktrees, so two full runs do not share the CPU. Stdlib only.

OS file locks, so a run that crashes or is killed lets go by itself; nothing has to be broken by hand. Four lock
files in one folder every worktree sees (the repo's common git dir):

- main: one run at a time.
- release: held by a release run while it queues; other runs leave main alone while it is held. A run that has
  already started is not stopped here (tools/run_tests.py pauses itself for it).
- resume: held by a run that paused for a release, from before it lets main go until it has it back; other runs
  (never a release) leave main alone meanwhile, so none overtakes it.
- small: one short run that goes beside a busy main lane (the caller caps its workers).

The OS lock covers one byte far past the content, so the holder's details stay readable while it is locked.
"""
from __future__ import annotations

import contextlib
import errno
import json
import os
import tempfile
import time
from pathlib import Path

if os.name == "nt":
    import msvcrt
else:
    import fcntl

LOCK_OFFSET = 1 << 20
POLL_S = 1.0
REPORT_S = 30.0
HELD_VAR = "RUN_TESTS_LOCK_HELD"  # set for a run's children: a runner started by a test must not wait for its parent
BUSY = {errno.EACCES, errno.EAGAIN, errno.EWOULDBLOCK, errno.EDEADLK, getattr(errno, "EDEADLOCK", errno.EDEADLK)}


RELEASE_VAR = "SMST_IN_RELEASE"  # set for a release's own children, which keep their workers


@contextlib.contextmanager
def releasing(repo: Path):
    """Mark, for every worktree, that a release is checking on this PC: one locked file per process, so two markers
    never hide each other. An OS lock, so the mark of a release that crashed or was killed counts for nothing.
    Never stops the release: a mark that cannot be made is skipped."""
    if os.environ.get(RELEASE_VAR):  # already inside a release, which holds its own mark
        yield
        return
    folder = lock_dir(repo, say=lambda text: None)
    lock = _Lock(folder / f"releasing-{os.getpid()}.lock")
    try:
        folder.mkdir(parents=True, exist_ok=True)
        lock.try_take()
    except OSError:
        pass
    os.environ[RELEASE_VAR] = "1"
    try:
        yield
    finally:
        os.environ.pop(RELEASE_VAR, None)
        if lock.fd is not None:
            lock.drop()
            with contextlib.suppress(OSError):
                lock.path.unlink()


def workers_beside_release(repo: Path, wanted: int, say=print) -> int:
    """`wanted`, or 1 when a release is checking on this PC and this job is not part of it."""
    if wanted <= 1 or os.environ.get(RELEASE_VAR):
        return wanted
    for path in lock_dir(repo, say=lambda text: None).glob("releasing-*.lock"):
        lock = _Lock(path)
        try:
            if lock.try_take():  # left over from a release that was killed
                lock.drop()
                path.unlink()
                continue
        except OSError:
            continue
        say(f"A release is checking on this PC: using 1 worker instead of {wanted}.")
        return 1
    return wanted


def lock_dir(repo: Path, say=print) -> Path:
    """The folder all worktrees of `repo` share, read from .git itself (no git process to time out under load, which
    would send two runs to different folders). The system temp folder only when no folder up from `repo` has .git."""
    repo = Path(repo).resolve()
    for folder in (repo, *repo.parents):
        dot = folder / ".git"
        if dot.is_dir():
            return dot / "run-tests-locks"
        if dot.is_file():  # a linked worktree: "gitdir: <path>", whose commondir file names the shared folder
            gitdir = (folder / dot.read_text(encoding="utf-8").partition("gitdir:")[2].strip()).resolve()
            common = gitdir / "commondir"
            if common.is_file():
                gitdir = (gitdir / common.read_text(encoding="utf-8").strip()).resolve()
            return gitdir / "run-tests-locks"
    fallback = Path(tempfile.gettempdir()) / "smst-run-tests-locks"
    say(f"No .git found from {repo}; the test run lock is in {fallback}.")
    return fallback


_JOB = None  # the job handle; never closed by us, so it closes when this process ends however it ends


def kill_children_on_exit(say=print) -> None:
    """Windows: put this process in a job that kills everything in it when the process ends, so a killed runner
    does not free its lock and leave its test processes running. Command-line runs only: never a test's process."""
    global _JOB
    if os.name != "nt" or _JOB is not None:
        return
    import ctypes
    from ctypes import wintypes

    class Basic(ctypes.Structure):
        _fields_ = [("PerProcessUserTimeLimit", ctypes.c_int64), ("PerJobUserTimeLimit", ctypes.c_int64),
                    ("LimitFlags", wintypes.DWORD), ("MinimumWorkingSetSize", ctypes.c_size_t),
                    ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", wintypes.DWORD),
                    ("Affinity", ctypes.c_size_t), ("PriorityClass", wintypes.DWORD),
                    ("SchedulingClass", wintypes.DWORD)]

    class Extended(ctypes.Structure):
        _fields_ = [("BasicLimitInformation", Basic), ("IoInfo", ctypes.c_uint64 * 6),
                    ("ProcessMemoryLimit", ctypes.c_size_t), ("JobMemoryLimit", ctypes.c_size_t),
                    ("PeakProcessMemoryUsed", ctypes.c_size_t), ("PeakJobMemoryUsed", ctypes.c_size_t)]

    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CreateJobObjectW.restype = wintypes.HANDLE
    k32.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
    k32.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
    k32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    k32.GetCurrentProcess.restype = wintypes.HANDLE
    k32.CloseHandle.argtypes = [wintypes.HANDLE]
    job = k32.CreateJobObjectW(None, None)
    limits = Extended()
    limits.BasicLimitInformation.LimitFlags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    if (job and k32.SetInformationJobObject(job, 9, ctypes.byref(limits), ctypes.sizeof(limits))
            and k32.AssignProcessToJobObject(job, k32.GetCurrentProcess())):
        _JOB = job
        return
    say(f"WARNING: no job object (Windows error {ctypes.get_last_error()}); if this run is killed, "
        "its test processes keep running.")
    if job:
        k32.CloseHandle(job)


class _Lock:
    def __init__(self, path: Path):
        self.path, self.fd = path, None

    def try_take(self) -> bool:
        """True when taken; False when another handle holds it; OSError for anything else."""
        fd = os.open(str(self.path), os.O_RDWR | os.O_CREAT, 0o644)
        try:
            if os.name == "nt":
                os.lseek(fd, LOCK_OFFSET, 0)
                msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
            else:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as e:
            os.close(fd)
            if e.errno in BUSY:
                return False
            raise
        self.fd = fd
        return True

    def write(self, info: dict) -> None:
        """One JSON line at the start; the rest of an older, longer line is ignored by holder()."""
        os.lseek(self.fd, 0, 0)
        os.write(self.fd, (json.dumps(info) + "\n").encode("utf-8"))

    def holder(self) -> dict:
        try:
            with open(self.path, "rb") as f:
                return json.loads(f.readline(4096).decode("utf-8"))
        except (OSError, ValueError):
            return {}

    def drop(self) -> None:
        if self.fd is None:
            return
        fd, self.fd = self.fd, None
        try:
            if os.name == "nt":
                os.lseek(fd, LOCK_OFFSET, 0)
                msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)


class Lease:
    """What a run holds: lane "main", "small" or None (no lock), and how long it waited for it."""

    def __init__(self, lane: str | None = None, *locks: _Lock, waited: float = 0.0):
        self.lane, self._locks, self.waited = lane, locks, waited

    def release(self) -> None:
        for lock in self._locks:
            lock.drop()


class GaveUp(Exception):
    """--max-wait ran out. The message names what the run was still waiting for."""


def _blocking(blocker: _Lock, queue: _Lock, main: _Lock) -> tuple[str, str]:
    """(what is in the way, the verb for it). Never names a holder that has gone."""
    if blocker is queue:
        h = queue.holder()
        if h.get("release") and h.get("folder"):
            return (f"the release run in {h['folder']}, which is next in line (queued {h.get('started', '?')}, "
                    f"{h.get('files', '?')} files),", "start and finish")
        blocker = main  # only another run's momentary look at the release lock
    h = {}
    if blocker.fd is None:
        if blocker.try_take():  # free: what the file says is left over from an earlier run
            blocker.drop()
        else:
            h = blocker.holder()
    if not h.get("folder"):
        return "another test run", "finish"
    return (f"the test run in {h['folder']} (started {h.get('started', '?')}, {h.get('files', '?')} files)", "finish")


def _waiting_line(what: str, verb: str, waited: float) -> str:
    return (f"Waiting for {what} to {verb}; waited {waited:.0f}s. This does not count toward the deadline. "
            "If your caller has a time limit, run this in the background. "
            "A full run can outlast ten minutes.")


def acquire(folder: Path, info: dict, small: bool = False, release: bool = False, alone: bool = False,
            max_wait: float | None = None, on_wait=None, say=None, sleep=time.sleep, clock=time.monotonic,
            resume: _Lock | None = None) -> Lease:
    """Wait for a turn. `small` may use the second lane; `release` goes ahead of other waiting runs; `alone` takes
    both lanes. `resume` is the caller's own held resume.lock (a paused run coming back). `on_wait` is called once if there is any wait. GaveUp after `max_wait` seconds.
    A lock that cannot be used at all (folder not writable) warns and lets the run go without one."""
    say = say or (lambda text: print(text, flush=True))
    info = {"pid": os.getpid(), "release": release, **info}
    main, queue, second = (_Lock(Path(folder) / f"{n}.lock") for n in ("main", "release", "small"))
    ahead = _Lock(Path(folder) / "resume.lock")
    began = clock()
    said = None
    got = None

    def take(lock: _Lock) -> bool:
        if not lock.try_take():
            return False
        lock.write({**info, "started": time.strftime("%H:%M")})
        return True

    try:
        Path(folder).mkdir(parents=True, exist_ok=True)
        while True:
            blocker = main
            if release:
                if queue.fd is None:
                    take(queue)
                if main.fd is None:
                    take(main)
            elif main.fd is None:
                if queue.try_take():  # no release run is waiting; hold it so none slips in before main is taken
                    try:
                        queue.write({"probe": True})  # so no one reads an old release run out of this file
                        if resume is not None:
                            take(main)
                        elif ahead.try_take():  # no paused run; held so none starts pausing before main is taken
                            take(main)
                            ahead.drop()
                        else:
                            blocker = ahead
                    finally:
                        ahead.drop()
                        queue.drop()
                else:
                    blocker = queue
            if main.fd is not None:
                if not alone:
                    got = Lease("main", main)
                elif take(second):
                    got = Lease("main", main, second)
                else:
                    blocker = second
            elif small and take(second):
                got = Lease("small", second)
            waited = clock() - began
            if got is not None and resume is not None and max_wait is not None and waited > max_wait:
                got = None  # a paused run came back over its budget (the PC slept): the finally lets go
                raise GaveUp(f"did not run on, {waited:.0f}s is over the {max_wait:.0f}s left")
            if got is not None:
                got.waited = waited if said is not None else 0.0
                if said is not None:
                    say(f"Waited {waited:.0f}s for other test runs.")
                return got
            if max_wait is not None and waited >= max_wait:
                what = _blocking(blocker, queue, main)[0].rstrip(",")
                raise GaveUp(f"did not run, still waiting for {what} after {waited:.0f}s")
            if said is None and on_wait:
                on_wait()
            if said is None or clock() - said >= REPORT_S:
                said = clock()
                say(_waiting_line(*_blocking(blocker, queue, main), waited))
            sleep(POLL_S if max_wait is None else min(POLL_S, max_wait - waited))
    except OSError as e:
        say(f"WARNING: the test run lock in {folder} cannot be used ({e}); running without it.")
        return Lease()
    finally:
        queue.drop()
        if got is None:  # an error, giving up or Ctrl-C: hold nothing
            main.drop()
            second.drop()
