#!/usr/bin/env python
"""Run tools/ship.py and stream its progress; end exactly when the deploy ends.

Why: watching a deploy with `tail -f LOG | grep ...` never exits, so the watchers
outlive the deploy. This is the one command to run (and watch) instead:

    python tools/ship_live.py gamma
    python tools/ship_live.py prod --confirm-prod <sha7>
    python tools/ship_live.py gamma --redeploy <sha>
    python tools/ship_live.py --attach local_data/deploy-logs/ship-live-gamma-<time>.log

Everything after the script name goes straight to tools/ship.py (same interpreter,
same environment). ship.py runs detached in its own process group, so killing this
watcher does not kill the deploy. Its full output goes to
local_data/deploy-logs/ship-live-<stage>-<time>.log of the main checkout, like ship.py's (pid in <log>.pid while it runs);
only the lines worth acting on are printed here. A "[y/N]" prompt with no newline is
reported as STUCK at once. The exit code is ship.py's. After the watcher itself was
killed, `--attach <log>` follows the log until that pid ends. It exits 0 only when the log shows the ship
finished: the deploy run itself is detached and can outlive that pid.

Hidden options for tests: --ship-script <path>, --log-dir <dir> (before ship args).
"""
import ctypes
import os
import re
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
PREFIXES = ("ship:", "Infra:", "Deployed ", "Deploy failed", "Tests:", "Runs:")
CONTAINS = ("FAIL", "Traceback", "error:", "[-] AWS::", "[y/N]")
BAD_END = re.compile(r"refused|did not land|exit\s+[1-9]\d*|exit code\s+[1-9]\d*|exit=[1-9]", re.I)


def interesting(line):
    return line.startswith(PREFIXES) or any(c in line for c in CONTAINS)


def say(text):
    print(text, flush=True)


def pid_alive(pid):
    if os.name == "nt":
        k32 = ctypes.windll.kernel32
        h = k32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            return False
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


def stage_of(args):
    for a in args:
        if not a.startswith("-"):
            return re.sub(r"[^A-Za-z0-9_-]", "", a) or "run"
    return "run"


def run(args, ship_script, log_dir):
    log_dir.mkdir(parents=True, exist_ok=True)
    log = log_dir / f"ship-live-{stage_of(args)}-{datetime.now():%Y%m%d-%H%M%S}.log"
    kw = {}
    if os.name == "nt":
        kw["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
    else:
        kw["start_new_session"] = True
    proc = subprocess.Popen([sys.executable, "-u", str(ship_script), *args], cwd=str(ROOT),
                            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, **kw)
    pidfile = Path(str(log) + ".pid")
    pidfile.write_text(str(proc.pid))
    say(f"ship_live: log {log} pid {proc.pid}")
    fd = proc.stdout.fileno()
    buf = ""
    warned = ""
    with open(log, "wb") as lf:
        while True:
            chunk = os.read(fd, 4096)
            if not chunk:
                break
            lf.write(chunk)
            lf.flush()
            buf += chunk.decode("utf-8", "replace").replace("\r\n", "\n").replace("\r", "\n")
            *lines, buf = buf.split("\n")
            for line in lines:
                if interesting(line):
                    say(line)
            if "[y/N]" in buf and buf != warned:
                warned = buf
                say(f"ship_live: STUCK on a y/N prompt: {buf.strip()}")
        if buf and interesting(buf) and buf != warned:
            say(buf)
    code = proc.wait()
    try:
        pidfile.unlink()
    except OSError:
        pass
    say(f"ship_live: done, ship.py exit {code}")
    return code


def last_ship_line(text):
    last = ""
    for line in text.splitlines():
        if line.startswith("ship:"):
            last = line
    return last


def verdict(text):
    """0 only when the log shows a finished, successful ship."""
    last = last_ship_line(text)
    if BAD_END.search(last) or "ship: INTENT CHECK FAILED" in text:
        return 1
    checking = "ship: verifying that " in text and "ship: intent check finished" not in text
    if checking or not re.search(r"^Deployed [0-9a-f]{7,40}\.\s*$", text, re.M):
        say("ship_live: the log does not show that the ship finished. It may still be running: "
            "run the ship command again to follow it.")
        return 1
    return 0


def attach(log):
    log = Path(log)
    pidfile = Path(str(log) + ".pid")
    pid = None
    if pidfile.exists():
        try:
            pid = int(pidfile.read_text().strip())
        except ValueError:
            pid = None
    if pid is None or not pid_alive(pid):
        text = log.read_text(errors="replace") if log.exists() else ""
        last = last_ship_line(text)
        if last:
            say(last)
        say("ship_live: not running")
        return verdict(text)
    say(f"ship_live: attached to {log} pid {pid}")
    pos = 0
    pending = ""
    while True:
        alive = pid_alive(pid)
        if log.exists():
            with open(log, "rb") as f:
                f.seek(pos)
                data = f.read()
                pos += len(data)
            pending += data.decode("utf-8", "replace").replace("\r\n", "\n").replace("\r", "\n")
            *lines, pending = pending.split("\n")
            for line in lines:
                if interesting(line):
                    say(line)
            if "[y/N]" in pending:
                say(f"ship_live: STUCK on a y/N prompt: {pending.strip()}")
                pending = ""
        if not alive:
            break
        time.sleep(1)
    text = log.read_text(errors="replace") if log.exists() else ""
    say("ship_live: done, ship.py ended")
    return verdict(text)


def main(argv):
    ship_script = HERE / "ship.py"
    log_dir = None
    args = list(argv)
    while args and args[0] in ("--ship-script", "--log-dir", "--attach"):
        opt, val = args[0], args[1] if len(args) > 1 else ""
        if opt == "--attach":
            return attach(val)
        if opt == "--ship-script":
            ship_script = Path(val)
        else:
            log_dir = Path(val)
        args = args[2:]
    if log_dir is None:
        # same folder ship.py logs to: the main checkout's, which survives worktree removal
        sys.path.insert(0, str(HERE))
        from ship import Git
        log_dir = Git(ROOT).main_checkout() / "local_data" / "deploy-logs"
    return run(args, ship_script, log_dir)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
