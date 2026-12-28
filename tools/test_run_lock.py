"""Tests for tools/run_lock.py and the turns tools/run_tests.py takes. Every test has its own lock folder; a waiting
run is driven through its sleep hook or its output, not by timing."""
import importlib.util
import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

TOOLS = Path(__file__).resolve().parent
sys.path.insert(0, str(TOOLS))
import run_lock  # noqa: E402

_spec = importlib.util.spec_from_file_location("run_tests_for_lock", TOOLS / "run_tests.py")
rt = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(rt)

INFO = {"folder": "smst-wt-other", "files": 117}


def quiet(_text):
    pass


def no_wait(_s):
    pytest.fail("this run should not have had to wait")


def get(folder, **kw):
    kw.setdefault("say", quiet)
    kw.setdefault("sleep", no_wait)
    return run_lock.acquire(folder, INFO, **kw)


def test_a_second_run_waits_then_proceeds_and_names_the_holder(tmp_path):
    first = get(tmp_path)
    said = []
    second = get(tmp_path, say=said.append, sleep=lambda s: first.release())
    assert second.lane == "main"
    assert said[0].startswith("Waiting for the test run in smst-wt-other (started ")
    assert "117 files) to finish; waited 0s. This does not count toward the deadline." in said[0]
    assert said[1].startswith("Waited ")
    second.release()


def test_a_release_run_goes_before_an_earlier_waiting_run(tmp_path):
    running = get(tmp_path)
    queued, go = threading.Event(), threading.Event()
    order, sleeps = [], []

    def release_sleep(_s):
        queued.set()
        assert go.wait(30)

    def release_run():
        lease = get(tmp_path, release=True, sleep=release_sleep)
        order.append("release")
        lease.release()

    thread = threading.Thread(target=release_run, daemon=True)

    def normal_sleep(_s):
        sleeps.append(1)
        if len(sleeps) == 1:     # the normal run is already waiting when the release run arrives
            thread.start()
            assert queued.wait(30)
            running.release()    # the main lane is free, but a release run is queued
        else:
            go.set()
            thread.join(30)

    normal = get(tmp_path, sleep=normal_sleep)
    order.append("normal")
    normal.release()
    assert order == ["release", "normal"] and len(sleeps) == 2


def test_killing_the_holder_frees_the_lock(tmp_path):
    code = ("import sys\nsys.path.insert(0, sys.argv[1])\nimport run_lock\n"
            "run_lock.acquire(sys.argv[2], {'folder': 'x', 'files': 1})\nprint('held', flush=True)\n"
            "sys.stdin.read()\n")
    proc = subprocess.Popen([sys.executable, "-c", code, str(TOOLS), str(tmp_path)], stdin=subprocess.PIPE,
                            stdout=subprocess.PIPE, text=True)
    try:
        assert proc.stdout.readline().strip() == "held"
        other = run_lock._Lock(tmp_path / "main.lock")
        assert not other.try_take() and other.holder()["pid"]
    finally:
        proc.kill()
        proc.communicate()
    tries = []

    def brief(_s):  # Windows may take a moment to drop a dead process's lock
        tries.append(1)
        assert len(tries) < 200
        time.sleep(0.05)

    get(tmp_path, sleep=brief).release()


@pytest.mark.skipif(os.name != "nt", reason="job objects are Windows only")
def test_killing_the_holder_kills_its_children(tmp_path):
    code = ("import subprocess, sys\nsys.path.insert(0, sys.argv[1])\nimport run_lock\n"
            "run_lock.acquire(sys.argv[2], {'folder': 'x', 'files': 1})\nrun_lock.kill_children_on_exit()\n"
            "p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(120)'], "
            "stdout=subprocess.DEVNULL)\nprint(p.pid, flush=True)\nsys.stdin.read()\n")
    proc = subprocess.Popen([sys.executable, "-c", code, str(TOOLS), str(tmp_path)], stdin=subprocess.PIPE,
                            stdout=subprocess.PIPE, text=True)
    try:
        pid = int(proc.stdout.readline())
        assert rt.pid_alive(pid)
    finally:
        proc.kill()
        proc.communicate()
    end = time.monotonic() + 30
    while rt.pid_alive(pid) and time.monotonic() < end:
        time.sleep(0.05)
    assert not rt.pid_alive(pid)


def test_a_small_run_does_not_wait_for_a_busy_main_lane(tmp_path):
    main = get(tmp_path)
    small = get(tmp_path, small=True)
    assert small.lane == "small"
    another = get(tmp_path, small=True, sleep=lambda s: small.release())  # one small run at a time
    assert another.lane == "small"
    another.release()
    main.release()


def test_an_unusable_lock_folder_only_warns(tmp_path):
    (tmp_path / "file").write_text("x")
    said = []
    lease = get(tmp_path / "file", say=said.append)
    assert lease.lane is None and "WARNING" in said[0]


# --- the runner ---------------------------------------------------------------------------------

def make_tree(root, seconds=None):
    # a repo of its own, so the runner's git checks do not walk up into this one
    subprocess.run(["git", "init", "-q", str(root)], capture_output=True, check=True, env=outer_env())
    tests = root / "infra" / "tests"
    tests.mkdir(parents=True)
    (root / "tools").mkdir()
    (tests / "test_a.py").write_text("def test_ok():\n    pass\n")
    timings = root / "timings.json"
    timings.write_text(json.dumps({} if seconds is None else {"infra/tests/test_a.py": seconds}))
    return ["--root", str(root), "--no-baseline", "--timings", str(timings), "--lock-dir", str(root / "locks")]


def outer_env(**extra):
    """As a run started by hand: nothing an outer runner or git set."""
    drop = (run_lock.HELD_VAR, "RUN_TESTS_CHILD", "GIT_CEILING_DIRECTORIES", "PYTHONPYCACHEPREFIX")
    env = {k: v for k, v in os.environ.items() if k not in drop and not k.startswith("PYTEST_")}
    env.update(extra)
    return env


def runner(args, **env):
    return subprocess.Popen([sys.executable, str(TOOLS / "run_tests.py"), *args], stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, text=True, env=outer_env(**env))


def test_the_runner_waits_and_names_the_holder(tmp_path):
    args = make_tree(tmp_path)  # no timing: not small
    held = get(tmp_path / "locks")
    proc = runner(args)
    seen = ""
    try:
        for line in proc.stdout:
            seen += line
            if "Waiting for the test run in smst-wt-other" in line:
                break
        assert "Waiting for" in seen and "TOTAL" not in seen, seen
    finally:
        held.release()
        out = seen + proc.communicate(timeout=60)[0]
    assert proc.returncode == 0, out
    assert "Waited " in out and "collected=1 passed=1" in out


def test_a_small_run_is_limited_to_two_workers_and_does_not_wait(tmp_path):
    args = make_tree(tmp_path, seconds=10)
    held = get(tmp_path / "locks")
    try:
        out = runner([*args, "--workers", "8"]).communicate(timeout=60)[0]
    finally:
        held.release()
    assert "on 2 worker(s)" in out and "Waiting for" not in out and "collected=1 passed=1" in out, out


def test_a_nested_run_does_not_wait(tmp_path):
    args = make_tree(tmp_path)
    held = get(tmp_path / "locks")
    try:
        out = runner(args, **{run_lock.HELD_VAR: "1"}).communicate(timeout=60)[0]
    finally:
        held.release()
    assert "Waiting for" not in out and "collected=1 passed=1" in out, out
    (tmp_path / "t").mkdir()
    assert rt.child_env(tmp_path / "t", 1)[run_lock.HELD_VAR] == "1"


def test_waiting_time_is_not_counted_in_the_deadline(tmp_path, monkeypatch, capsys):
    """The clock jumps 1000 s while the run waits; a deadline started before the wait would leave nothing to run."""
    class Later:
        def __getattr__(self, name):
            return getattr(time, name)

        def monotonic(self):
            return time.monotonic() + 1000

    def waited_long(*a, **k):
        monkeypatch.setattr(rt, "time", Later())
        return run_lock.Lease()

    args = make_tree(tmp_path)
    monkeypatch.delenv(run_lock.HELD_VAR, raising=False)
    monkeypatch.setattr(rt.run_lock, "acquire", waited_long)
    assert rt.main(args) == 0
    out = capsys.readouterr().out
    assert "collected=1 passed=1" in out and "NOT RUN" not in out
