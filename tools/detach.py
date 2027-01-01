"""Run a long command so that killing whoever called it does not stop it (`golive.py`).

The caller starts a launcher, which starts a supervisor and exits. That breaks the parent chain, which is what a
tool timeout walks to kill a command's process tree. The supervisor runs the command with its output in a log; the
caller only prints that log as it grows and returns the command's exit code. State (pid, start time, log, exit
code, commits) is in <main checkout>/local_data/detached/, so a second call for the same work attaches to the run
that is going, or gets the result of one whose caller never saw it, instead of starting another. A ship-* run is
only shared with a call from the same folder at the same HEAD.

On Windows the supervisor also asks to break away from the caller's job object. A job may refuse that: then a
WARNING says so, and the run still survives a killed process tree, but not the job itself being ended.

Ctrl+C is passed on to the command through a stop file (it has a console of its own); a second Ctrl+C only stops
following it. Everything the command starts inherits SMS_DETACHED, so nothing detaches twice.
"""
import codecs
import contextlib
import datetime
import json
import os
import signal
import subprocess
import sys
import time
import uuid
from pathlib import Path

if os.name == "nt":
    import msvcrt
else:
    import fcntl

MARK = "SMS_DETACHED"
LOCK_OFFSET = 1 << 20   # the byte the OS lock covers; the file stays empty
NO_WINDOW, BREAKAWAY = 0x08000000, 0x01000000
ACCESS_DENIED = 5
POLL_S = 0.3
REFUSED_WARNING = ("WARNING: the calling shell's job object refused CREATE_BREAKAWAY_FROM_JOB. The run is detached from "
                   "the caller's process tree, so a tool timeout does not stop it, but it would end if that job itself "
                   "were ended (for example by quitting the whole app).")


def inside() -> bool:
    return bool(os.environ.get(MARK))


def _read(path: Path) -> dict | None:
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return doc if isinstance(doc, dict) else None


def _write(path: Path, doc: dict) -> None:
    tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(doc), encoding="utf-8")
    for attempt in range(20):
        try:
            os.replace(tmp, path)
            return
        except PermissionError:   # Windows: someone is reading it
            if attempt == 19:
                raise
            time.sleep(0.05)


def now() -> str:
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _git(repo, *args) -> str:
    p = subprocess.run(["git", *args], cwd=repo, stdin=subprocess.DEVNULL, capture_output=True, text=True,
                       encoding="utf-8", errors="replace", env={**os.environ, "GIT_TERMINAL_PROMPT": "0"})
    if p.returncode:
        raise OSError(f"git {' '.join(args)} failed: {(p.stderr or p.stdout).strip()[:300]}")
    return p.stdout.strip()


def common_dir(repo) -> Path:
    d = Path(_git(repo, "rev-parse", "--git-common-dir"))
    return d if d.is_absolute() else (Path(repo) / d).resolve()


def commits(repo) -> dict:
    """What the work was about: this checkout's HEAD."""
    try:
        return {"head": _git(repo, "rev-parse", "--verify", "HEAD^{commit}")}
    except OSError:
        return {}


@contextlib.contextmanager
def _lock(path: Path, wait: float = 90):
    """An OS lock on a sibling file; OSError when it stays taken for `wait` seconds."""
    fd = os.open(path, os.O_RDWR | os.O_CREAT)
    try:
        deadline = time.monotonic() + wait
        while True:
            try:
                if os.name == "nt":
                    os.lseek(fd, LOCK_OFFSET, 0)
                    msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
                else:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError:
                if time.monotonic() >= deadline:
                    raise OSError(f"{path} is still locked after {wait:g} s")
                time.sleep(POLL_S)
        yield   # closing the file releases the lock
    finally:
        os.close(fd)


def _files(state: dict) -> tuple[Path, Path, Path, Path]:
    log = Path(state["log"])
    return log, log.with_suffix(".result.json"), log.with_suffix(".stop"), log.with_suffix(".child.json")


def _running(state: dict) -> bool:
    from progress import proc_start
    child = _read(_files(state)[3]) or {}
    return any(p and p.get("started") and proc_start(p["pid"]) == p["started"] for p in (state.get("process"), child))


def _folder(path) -> str:
    return os.path.normcase(os.path.realpath(path))


def interrupt(p: subprocess.Popen, log, send=None) -> None:
    """Pass Ctrl+C on to the command. If Windows will not send it, say so in the log and end the process tree."""
    if os.name != "nt":
        os.killpg(0, signal.SIGINT)
        return
    import ctypes
    send = send or (lambda: ctypes.windll.kernel32.GenerateConsoleCtrlEvent(0, 0))
    if not send():
        log.write(b"detach: WARNING: Ctrl+C COULD NOT BE SENT to the run. Ending its process tree instead; "
                  b"it did not get to clean up.\n")
        log.flush()
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(p.pid)], stdin=subprocess.DEVNULL, capture_output=True,
                       creationflags=NO_WINDOW, check=False)


def follow(state: dict, out) -> int:
    """Print the run's log as it grows and return its exit code."""
    log, result, stop, _ = _files(state)
    decoder = codecs.getincrementaldecoder("utf-8")("replace")
    at, interrupted = 0, False
    while True:
        try:
            done = _read(result)
            gone = done is None and not _running(state)
            if gone:
                done = _read(result)   # it may have finished between the two looks
            try:
                with open(log, "rb") as f:
                    f.seek(at)
                    data = f.read()
            except OSError:
                data = b""
            at += len(data)
            text = decoder.decode(data).replace("\r\n", "\n")
            enc = getattr(out, "encoding", None) or "utf-8"
            text = text.encode(enc, "replace").decode(enc, "replace")   # a narrow console must not lose lines
            if text:
                try:
                    out.write(text)
                    out.flush()
                except (UnicodeError, ValueError, OSError):
                    pass   # a closed console must not end the following, let alone the run
            if done is not None or gone:
                break
            time.sleep(POLL_S)
        except KeyboardInterrupt:
            if interrupted:
                print(f"detach: no longer following; the run may still be going. Log: {log}", file=out)
                raise
            interrupted = True
            stop.write_text("stop", encoding="utf-8")
            print("detach: Ctrl+C passed on to the run; waiting for it to stop (Ctrl+C again only stops waiting).",
                  file=out)
    if done is None:
        print(f"detach: the run ended without recording a result (was it killed?). Log: {log}", file=out)
        return 1
    _write(result, {**done, "delivered": True})
    if interrupted:
        raise KeyboardInterrupt
    return done["rc"]


def _spawn(state_path: Path, cwd: str) -> dict:
    """Start the launcher and take from it the supervisor it started. OSError when there is none."""
    p = subprocess.run([sys.executable, str(Path(__file__).resolve()), "launch", str(state_path)], cwd=cwd,
                       stdin=subprocess.DEVNULL, capture_output=True, text=True, encoding="utf-8", errors="replace",
                       timeout=60)
    try:
        return json.loads(p.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError):
        raise OSError(f"the launcher exited {p.returncode}: {(p.stderr or p.stdout).strip()[-500:]}")


def run(repo, key: str, cmd: list, argv: list, *, cwd=None, about: str = "head", bare: bool = False, out=None) -> int:
    """Run `cmd` detached and follow it. `key` is the kind of work; only one run of a key goes at a time. A call with
    the same `argv` (or a `bare` one, meaning "carry on") attaches to it. `about` names the commit in commits() that a
    finished result is about: once it has changed, the result
    is old and a new run starts. A ship-* run also has to come from the same folder and HEAD."""
    out = sys.stdout if out is None else out
    cwd = str(cwd or os.getcwd())
    folder = common_dir(repo).parent / "local_data" / "detached"
    folder.mkdir(parents=True, exist_ok=True)
    state_path = folder / f"{key}.json"
    with _lock(folder / f"{key}.lock"):
        state = _read(state_path)
        head = commits(cwd)
        same = bool(state) and (bare or state["argv"] == argv)
        if same and key.startswith("ship-"):
            same = _folder(state["cwd"]) == _folder(cwd) and state.get("head") == head.get("head")
        if state and _running(state):
            # "process" is missing when the first caller died while starting it
            pid = (state.get("process") or _read(_files(state)[3]) or {}).get("pid")
            if not same:
                print(f"detach: refused. Another run is going ({key} {' '.join(state['argv'])}, pid "
                      f"{pid}, started {state['at']}). Log: {state['log']}", file=out)
                return 1
            print(f"detach: attaching to the run started {state['at']} (pid {pid}). "
                  f"Log: {state['log']}", file=out)
        else:
            old = _read(_files(state)[1]) if state else None
            if same and old and not old.get("delivered") and all(
                    old["commits"].get(k) == head.get(k) for k in (about,)):
                print(f"detach: this is the result of the run that finished {old['at']}, whose caller was gone. "
                      "Run the command again to start a new one.", file=out)
            else:
                if state and old is None:
                    print(f"detach: the earlier run ended without recording a result. Log: {state['log']}", file=out)
                # unique per run: two runs in one second from one process shared a log and a result file
                stamp = f"{time.strftime('%Y%m%d-%H%M%S')}-{os.getpid()}-{uuid.uuid4().hex[:8]}"
                state = {"argv": argv, "cmd": cmd, "cwd": cwd, "head": head.get("head"), "at": now(),
                         "log": str(folder / f"{key}-{stamp}.log")}
                _write(state_path, state)
                try:
                    started = _spawn(state_path, cwd)
                except (OSError, subprocess.TimeoutExpired) as e:
                    state_path.unlink(missing_ok=True)
                    print(f"detach: could not start the run detached, so nothing was started: {e}", file=out)
                    return 1
                state["process"] = {"pid": started["pid"], "started": started["started"]}
                state["breakaway"] = started["breakaway"]
                _write(state_path, state)
                print(f"detach: running apart from this shell (pid {started['pid']}); log: {state['log']}. If this "
                      "command is killed, run it again to follow it.", file=out)
        if state.get("breakaway") == "refused":
            print(REFUSED_WARNING, file=out)
    out.flush()
    return follow(state, out)


# ---- the two processes between the caller and the command ----

def launch(state_path: str) -> int:
    """Start the supervisor, say which process it is, and exit, so nothing links it to the caller."""
    from progress import proc_start
    cmd = [sys.executable, str(Path(__file__).resolve()), "supervise", state_path]
    null = {"stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL}
    breakaway = "ok"
    if os.name != "nt":
        p = subprocess.Popen(cmd, start_new_session=True, **null)
    else:
        try:
            p = subprocess.Popen(cmd, creationflags=NO_WINDOW | BREAKAWAY, **null)
        except OSError as e:
            if getattr(e, "winerror", None) != ACCESS_DENIED:
                raise
            breakaway = "refused"
            p = subprocess.Popen(cmd, creationflags=NO_WINDOW, **null)
    started = {"pid": p.pid, "started": proc_start(p.pid), "breakaway": breakaway}
    state = _read(Path(state_path))
    if state:   # recorded before this exits: the caller may be gone, and a second call must see the supervisor
        _write(Path(state_path), {**state, "process": {"pid": p.pid, "started": started["started"]},
                                  "breakaway": breakaway})
    print(json.dumps(started), flush=True)
    os._exit(0)   # not waiting for the supervisor


def supervise(state_path: str) -> int:
    """Run the command with its output in the log, pass on a stop request, record the exit code."""
    from progress import proc_start
    for _ in range(40):
        state = _read(Path(state_path))
        if state:
            break
        time.sleep(0.05)   # Windows: the launcher may be replacing the file
    log, result, stop, child = _files(state)
    env = {**os.environ, MARK: "1", "PYTHONUNBUFFERED": "1", "PYTHONIOENCODING": "utf-8",
           "GIT_TERMINAL_PROMPT": "0"}   # a prompt in a hidden console would wait for ever
    if os.name == "nt":
        import ctypes
        ctypes.windll.kernel32.SetConsoleCtrlHandler(None, False)   # inherited "ignore Ctrl+C" would swallow a stop
    with open(log, "ab") as f:
        try:
            p = subprocess.Popen(state["cmd"], cwd=state["cwd"], env=env, stdin=subprocess.DEVNULL, stdout=f,
                                 stderr=subprocess.STDOUT)
        except OSError as e:
            f.write(f"detach: could not start {state['cmd'][0]}: {e}\n".encode("utf-8"))
            rc = 127
        else:
            _write(child, {"pid": p.pid, "started": proc_start(p.pid)})
            signal.signal(signal.SIGINT, signal.SIG_IGN)   # the stop below reaches everything on this console
            while p.poll() is None:
                if stop.exists():
                    stop.unlink(missing_ok=True)
                    interrupt(p, f)
                time.sleep(POLL_S)
            rc = p.returncode
    _write(result, {"rc": rc, "at": now(), "commits": commits(state["cwd"]), "delivered": False})
    return 0


if __name__ == "__main__":
    sys.exit({"launch": launch, "supervise": supervise}[sys.argv[1]](sys.argv[2]))
