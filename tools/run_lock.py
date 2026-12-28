"""Turns for tools/run_tests.py across worktrees, so two full runs do not share the CPU. Stdlib only.

OS file locks, so a run that crashes or is killed lets go by itself; nothing has to be broken by hand. Three lock
files in one folder every worktree sees (the repo's common git dir):

- main: one run at a time.
- release: held by a release run while it queues; other runs leave main alone while it is held. A run that has
  already started is not stopped.
- small: one short run that goes beside a busy main lane (the caller caps its workers).

The OS lock covers one byte far past the content, so the holder's details stay readable while it is locked.
"""
from __future__ import annotations

import errno
import json
import os
import subprocess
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


def lock_dir(repo: Path) -> Path:
    """The folder all worktrees of `repo` share; the system temp folder outside a git repo."""
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith("GIT_")}
    try:
        r = subprocess.run(["git", "rev-parse", "--path-format=absolute", "--git-common-dir"], cwd=repo, env=env,
                           capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=30)
        if r.returncode == 0 and r.stdout.strip():
            return Path(r.stdout.strip()) / "run-tests-locks"
    except (OSError, subprocess.SubprocessError):
        pass
    return Path(tempfile.gettempdir()) / "smst-run-tests-locks"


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

    def __init__(self, lane: str | None = None, lock: _Lock | None = None, waited: float = 0.0):
        self.lane, self._lock, self.waited = lane, lock, waited

    def release(self) -> None:
        if self._lock is not None:
            self._lock.drop()


def _waiting_line(holder: dict, waited: float) -> str:
    return (f"Waiting for the test run in {holder.get('folder', 'another folder')} "
            f"(started {holder.get('started', '?')}, {holder.get('files', '?')} files) to finish; "
            f"waited {waited:.0f}s. This does not count toward the deadline.")


def acquire(folder: Path, info: dict, small: bool = False, release: bool = False, say=None,
            sleep=time.sleep, clock=time.monotonic) -> Lease:
    """Wait for a turn. `small` may use the second lane; `release` goes ahead of other waiting runs.
    A lock that cannot be used at all (folder not writable) warns and lets the run go without one."""
    say = say or (lambda text: print(text, flush=True))
    info = {"pid": os.getpid(), "release": release, **info}
    main, queue, second = (_Lock(Path(folder) / f"{n}.lock") for n in ("main", "release", "small"))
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
                if take(main):
                    got = Lease("main", main)
            else:
                if queue.try_take():  # only a probe: no release run is waiting
                    queue.drop()
                    if take(main):
                        got = Lease("main", main)
                else:
                    blocker = queue
                if got is None and small and take(second):
                    got = Lease("small", second)
            waited = clock() - began
            if got is not None:
                got.waited = waited if said is not None else 0.0
                if said is not None:
                    say(f"Waited {waited:.0f}s for other test runs.")
                return got
            if said is None or clock() - said >= REPORT_S:
                said = clock()
                say(_waiting_line(blocker.holder(), waited))
            sleep(POLL_S)
    except OSError as e:
        say(f"WARNING: the test run lock in {folder} cannot be used ({e}); running without it.")
        return Lease()
    finally:
        queue.drop()
        if got is None:  # an error or Ctrl-C: hold nothing
            main.drop()
            second.drop()
