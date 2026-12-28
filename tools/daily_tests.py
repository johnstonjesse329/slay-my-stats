"""Once a day, run every test on the latest origin/main. Silent unless something fails.

    python tools/daily_tests.py [--no-popup]

Runs in its own worktree, smst-daily-tests, because it moves HEAD: it refuses the repo folder, any other folder, a
worktree with uncommitted tracked changes and a checked-out branch. It fetches, checks out origin/main detached,
brings in the ignored data (copies only, never writing into the repo folder), then runs
tools/run_tests.py --all --workers 6 as a normal run: a release already waiting for its turn goes first, and a daily
run that has started pauses for one (see run_tests.py). A daily run that gives up after a pause "did not finish".
tools/install_daily_tests.ps1 registers the task.

Results go to the repo folder's local_data/daily_tests/: a log per run (the last 14) and last.json, which says
"running", with the previous result, until the run ends. warning_line() reads it for release.py run. daily.lock there
keeps a second run out.
"""
from __future__ import annotations

import argparse
import datetime as dt
import filecmp
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(Path(__file__).resolve().parent))

WORKTREE_NAME = "smst-daily-tests"
KEEP_LOGS = 14
WORKERS = 6
GIT_TIMEOUT_S = 300
SETUP_TIMEOUT_S = 300
MAX_WAIT_S = 3600                       # for the turn; then run_tests gives up with exit 2 and says so
RUN_TIMEOUT_S = MAX_WAIT_S + 900 + 600  # the wait, run_tests' own 900 s deadline, and start-up/clean-up
TASK_LIMIT_S = 7200                     # the scheduled task's execution limit
STALE_AFTER = dt.timedelta(days=2)
POPUP_NAMES = 8
WARNING_NAMES = 5
RAW_DIRS = ("tools/power_curve/telemetry_raw", "tools/power_curve/gamma_raw")  # synced event logs some tests read
RAW_LIMIT = 300 * 1024 * 1024
RESULT_KEYS = ("verdict", "failures", "commit", "log", "finished")
INSTALL_HINT = "install it with tools/install_daily_tests.ps1"


class Failure(Exception):
    def __init__(self, verdict: str, reason: str, failures: list | None = None):
        super().__init__(reason)
        self.verdict, self.reason, self.failures = verdict, reason, failures or []


def now() -> dt.datetime:
    return dt.datetime.now().astimezone()


def results_dir(main: Path) -> Path:
    return main / "local_data" / "daily_tests"


def write_json(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def names_text(names: list, limit: int) -> str:
    return ", ".join(names[:limit]) + (f" and {len(names) - limit} more" if len(names) > limit else "")


def run_program(cmd: list, cwd: Path, log, timeout: float) -> int | None:
    """Run with output into `log`; None after `timeout` seconds, with the whole process tree ended."""
    flags = 0x08000000 if os.name == "nt" else 0  # CREATE_NO_WINDOW
    log.flush()
    proc = subprocess.Popen(cmd, cwd=cwd, stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
                            creationflags=flags)
    try:
        return proc.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        if os.name == "nt":
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)], capture_output=True, creationflags=flags)
        proc.kill()
        proc.wait()
        return None


def python_exe() -> str:
    exe = Path(sys.executable)
    console = exe.with_name("python.exe")
    return str(console if exe.name.lower() == "pythonw.exe" and console.exists() else exe)


def git(root: Path, *args: str) -> subprocess.CompletedProcess:
    env = {k: v for k, v in os.environ.items() if k not in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE")}
    env["GIT_TERMINAL_PROMPT"] = "0"  # a credential prompt nobody sees would hang
    return subprocess.run(["git", *args], cwd=root, env=env, capture_output=True, text=True, errors="replace",
                          stdin=subprocess.DEVNULL, timeout=GIT_TIMEOUT_S,
                          creationflags=0x08000000 if os.name == "nt" else 0)


def git_ok(root: Path, *args: str) -> str:
    r = git(root, *args)
    if r.returncode:
        raise Failure("error", f"git {args[0]} failed: {r.stderr.strip()[-300:]}")
    return r.stdout.strip()


def wrong_place(root: Path, main: Path) -> str:
    """Why this folder must never have its HEAD moved by this tool, or ""."""
    if root.resolve() == main.resolve():
        return f"{root} is the repo folder"
    if root.name != WORKTREE_NAME:
        return f"{root} is not the {WORKTREE_NAME} worktree"
    return ""


def checkout_main(root: Path) -> str:
    if git_ok(root, "status", "--porcelain", "--untracked-files=no"):
        raise Failure("error", f"{root} has uncommitted tracked changes")
    if git(root, "symbolic-ref", "-q", "HEAD").returncode == 0:
        raise Failure("error", f"{root} has a branch checked out")
    git_ok(root, "fetch", "origin", "main")
    git_ok(root, "checkout", "--detach", "origin/main")
    return git_ok(root, "rev-parse", "HEAD")


def refresh_data(root: Path, main: Path) -> None:
    """Bring existing data copies up to date (worktree_setup only adds missing ones). Each file is written beside its
    target and renamed over it, so a link into the repo folder is replaced, never written through. Art folders are
    junctions to the repo folder's and are left alone."""
    import worktree_setup
    builds = root / "game_builds"
    if os.path.lexists(builds) and worktree_setup._is_link(builds):
        raise Failure("error", f"{builds} is a link; it has to be a plain folder")
    names = [*worktree_setup.REQUIRED, *worktree_setup.COPY_ONLY, "measured_runs.json"]
    snapshots = {p.name for p in (main / "game_builds").glob("*.json")}
    raw = [p for d in RAW_DIRS for p in sorted((main / d).rglob("*")) if p.is_file()]
    if sum(p.stat().st_size for p in raw) > RAW_LIMIT:
        raise Failure("error", f"the synced event logs are over {RAW_LIMIT >> 20} MB; not copying them")
    raw_names = [p.relative_to(main).as_posix() for p in raw]
    for name in names + [f"game_builds/{n}" for n in sorted(snapshots)] + raw_names:
        src, dst = main / name, root / name
        if not src.is_file():
            continue
        if dst.is_file() and (os.path.samefile(src, dst) or filecmp.cmp(src, dst, shallow=False)):
            continue
        for parent in Path(name).parents:
            if os.path.lexists(root / parent) and parent.name and worktree_setup._is_link(root / parent):
                raise Failure("error", f"{root / parent} is a link; it has to be a plain folder")
        dst.parent.mkdir(parents=True, exist_ok=True)
        tmp = dst.with_name(dst.name + ".daily-tmp")
        shutil.copy2(src, tmp)
        os.replace(tmp, dst)
    if snapshots:
        for old in builds.glob("*.json"):
            if old.name not in snapshots:
                old.unlink()


def failing_names(output: str) -> list[str]:
    names = re.findall(r"^NEW FAILURE (.+?): ", output, re.M)
    names += [f"{f} ({s})" for s, f in re.findall(r"^!! ([A-Z][A-Z ]+): (\S+)\s*$", output, re.M)]
    return list(dict.fromkeys(names))


def judge(rc: int | None, output: str) -> None:
    """Raise Failure unless the run ended green with every test file run."""
    names = failing_names(output)
    lines = [x for x in output.splitlines() if x.strip()]
    if rc is None:
        raise Failure("timeout", f"the test run was ended after {RUN_TIMEOUT_S} s", names)
    stopped = next((x for x in lines if x.startswith("STOPPED: ")), "")
    if stopped and all(n.endswith("(NOT RUN)") for n in names):  # a real failure before the stop is still reported
        raise Failure("did not finish", stopped[:300])
    if "RESULT: not green" in lines[-1:]:
        raise Failure("failed", "tests failed", names)
    if rc != 0 or "RESULT: green" not in lines[-1:]:
        why = next((x for x in reversed(lines) if x.startswith("ERROR:")), f"exit code {rc}, no result line")
        raise Failure("no verdict", why[:300], names)
    nodata = next((x for x in lines if x.startswith("NO DATA:")), "")
    if nodata:
        raise Failure("failed", nodata[:300], names)


def counts(output: str) -> dict:
    """collected, passed and skipped from run_tests' TOTAL line."""
    total = next((x for x in output.splitlines() if x.startswith("TOTAL ")), "")
    found = dict(re.findall(r"(\w+)=(\d+)\b", total))
    return {k: int(found[k]) for k in ("collected", "passed", "skipped") if k in found}


def previous_result(path: Path) -> dict | None:
    """What last.json said before this run. A "running" record is a run that died (the caller holds the lock)."""
    try:
        d = json.loads(path.read_text(encoding="utf-8"))
        if d["status"] == "running":
            d = {**d, "verdict": "did not finish", "finished": d["started"]}
        return {k: d[k] for k in RESULT_KEYS if k in d}
    except (OSError, ValueError, KeyError, TypeError):
        return None


def default_popup(title: str, text: str) -> None:
    try:
        import build_watch
        build_watch.show_popup(title, text)
    except Exception:  # noqa: BLE001 - nothing else would be seen under pythonw
        import ctypes
        ctypes.windll.user32.MessageBoxW(None, text, title, 0x40030)


def alert(folder: Path | None, popup, commit: str, f: Failure, log: str) -> None:
    """One popup per distinct failure and commit."""
    key = [commit, f.verdict, sorted(f.failures) or re.sub(r"\d+", "N", f.reason)]
    seen = folder / "shown.json" if folder else None
    try:
        if seen and json.loads(seen.read_text(encoding="utf-8"))["key"] == key:
            return
    except (OSError, ValueError, KeyError):
        pass
    body = [f"Daily tests: {f.verdict}", f.reason]
    if f.failures:
        body.append(names_text(f.failures, POPUP_NAMES))
    body += [f"Commit: {commit[:7] or 'unknown'}", f"Log: {log or 'none'}"]
    popup("Slay My Stats daily tests", "\n".join(body))
    if seen:
        write_json(seen, {"key": key})


def prune(folder: Path) -> None:
    for old in sorted(folder.glob("*.log"))[:-KEEP_LOGS]:
        old.unlink(missing_ok=True)


def main(argv: list | None = None, root: Path = ROOT, runner=run_program, popup=default_popup) -> int:
    ap = argparse.ArgumentParser(description="Run every test on the latest origin/main")
    ap.add_argument("--no-popup", action="store_true")
    a = ap.parse_args(argv)
    if a.no_popup:
        popup = lambda title, text: print(text)  # noqa: E731
    folder, commit, log_path, state, total, lock = None, "", None, {}, {}, None
    try:
        import run_lock
        import worktree_setup
        home = worktree_setup.main_checkout(root)
        if why := wrong_place(root, home):
            # last.json is left alone: it is the real job's record
            alert(None, popup, "", Failure("error", f"did not run: {why}"), "")
            return 1
        results_dir(home).mkdir(parents=True, exist_ok=True)
        lock = run_lock._Lock(results_dir(home) / "daily.lock")
        if not lock.try_take():
            print("A daily test run is already running; nothing done.")
            return 1
        folder = results_dir(home)
        log_path = folder / f"{now():%Y%m%d-%H%M%S}.log"
        state = {"status": "running", "started": now().isoformat(), "commit": "", "log": str(log_path)}
        if previous := previous_result(folder / "last.json"):
            state["previous"] = previous
        write_json(folder / "last.json", state)
        with open(log_path, "w", encoding="utf-8") as log:
            commit = checkout_main(root)
            state["commit"] = commit
            write_json(folder / "last.json", state)
            rc = runner([python_exe(), str(root / "tools" / "worktree_setup.py")], root, log, SETUP_TIMEOUT_S)
            if rc != 0:
                raise Failure("error", f"worktree_setup.py {'timed out' if rc is None else f'exited {rc}'}")
            refresh_data(root, home)
            log.write("--- tests\n")
            log.flush()
            start = log.tell()
            rc = runner([python_exe(), str(root / "tools" / "run_tests.py"), "--all", "--workers", str(WORKERS),
                         "--max-wait", str(MAX_WAIT_S)], root, log, RUN_TIMEOUT_S)
        with open(log_path, encoding="utf-8", errors="replace") as f:
            f.seek(start)
            output = f.read()
        total = counts(output)
        judge(rc, output)
        result = None
    except BaseException as e:  # noqa: BLE001 - anything unseen would be silent under pythonw
        result = e if isinstance(e, Failure) else Failure("error", f"{type(e).__name__}: {str(e)[:300]}")
    try:
        if folder:
            if result and log_path:
                with open(log_path, "a", encoding="utf-8") as log:
                    log.write(f"--- daily_tests: {result.reason}\n")
            if log_path:
                with open(log_path, "a", encoding="utf-8") as log:
                    log.write(f"--- daily_tests: {result.verdict if result else 'passed'} "
                              + " ".join(f"{k}={v}" for k, v in total.items()) + "\n")
            state.pop("previous", None)
            write_json(folder / "last.json",
                       {**state, "status": "finished", "finished": now().isoformat(), "commit": commit,
                        "verdict": result.verdict if result else "passed",
                        "failures": result.failures if result else [], **total})
            prune(folder)
            if not result:
                (folder / "shown.json").unlink(missing_ok=True)
    except OSError as e:
        result = result or Failure("error", f"the result could not be saved: {e}")
        folder = None
    if lock:
        lock.drop()
    if result:
        alert(folder, popup, commit, result, str(log_path or ""))
        return 1
    return 0


def warning_line(folder: Path, at: dt.datetime | None = None) -> str:
    """One line about the daily run that needs attention, or "". Never raises."""
    try:
        at = at or now()
        path = Path(folder) / "last.json"
        if not path.is_file():
            return f"no daily test result yet; {INSTALL_HINT}."
        d = json.loads(path.read_text(encoding="utf-8"))
        def where(r):
            return f"commit {str(r.get('commit', ''))[:7] or 'unknown'}, log {r.get('log', 'none')}"

        if d["status"] == "running":
            if at - dt.datetime.fromisoformat(d["started"]) > dt.timedelta(seconds=TASK_LIMIT_S):
                return f"the daily test run started {d['started'][:16]} did not finish ({where(d)})."
            d = d.get("previous")
            if not d:
                return ""
        verdict = d.get("verdict")
        if verdict != "passed":
            names = names_text(d.get("failures") or [], WARNING_NAMES)
            return (f"the last daily test run did not pass: {verdict or 'no verdict'}"
                    + (f": {names}" if names else "") + f" ({where(d)}).")
        if at - dt.datetime.fromisoformat(d["finished"]) > STALE_AFTER:
            return f"the last finished daily test run is from {d['finished'][:16]}, over 2 days old ({where(d)})."
        return ""
    except Exception as e:  # noqa: BLE001 - a warning must never break its caller
        return f"the daily test result could not be read ({type(e).__name__})."


if __name__ == "__main__":
    sys.exit(main())
