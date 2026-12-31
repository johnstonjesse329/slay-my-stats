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


# --- pausing for a release ------------------------------------------------------------------------

class Clock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t

    def advance(self, seconds):
        self.t += seconds


class Release:
    """A stand-in release run: release.lock while it queues, main once it is free."""

    def __init__(self, folder):
        self.queue, self.main = (run_lock._Lock(folder / f"{n}.lock") for n in ("release", "main"))

    def arrive(self):
        assert self.queue.try_take()
        self.queue.write({"release": True, "pid": os.getpid() + 1, "folder": "rel"})

    def start(self):
        assert self.main.try_take(), "the paused run did not let main go"
        self.queue.drop()

    def end(self):
        self.queue.drop()
        self.main.drop()


class Rig:
    """A Turn on real lock files with a stand-in clock; `script` runs one action per poll while it is paused."""

    def __init__(self, folder, budget=2700.0, states=None, script=()):
        rt._STOP.clear()
        self.folder, self.clock, self.said, self.script = folder, Clock(), [], list(script)
        self.states = list(states or [{"HEAD": "a"}])
        self.held = [get(folder)]
        self.release = Release(folder)
        self.turn = rt.Turn(self.held, folder, INFO, budget, state=self.state, clock=self.clock,
                            wait=self.clock.advance, sleep=self.sleep, alive=lambda pid: True, say=self.said.append)
        self.turn.deadline_at = 900.0

    def state(self):
        return self.states.pop(0) if len(self.states) > 1 else self.states[0]

    def sleep(self, seconds):
        self.clock.advance(seconds)
        if self.script:
            self.script.pop(0)()

    def go(self):
        with self.turn.step() as go:
            return go

    def main_is_free(self):
        lock = run_lock._Lock(self.folder / "main.lock")
        free = lock.try_take()
        lock.drop()
        return free

    def close(self):
        self.release.end()
        for lease in self.held:
            lease.release()


@pytest.fixture()
def rig(tmp_path):
    made = []

    def make(**kw):
        made.append(Rig(tmp_path, **kw))
        return made[-1]

    yield make
    for r in made:
        r.close()
    rt._STOP.clear()


def test_a_run_hands_main_to_the_release_and_takes_it_back(rig):
    r = rig()
    order = []
    r.script = [lambda: (order.append("release has main"), r.release.start()),
                lambda: (order.append("release done"), r.release.end())]
    old = r.held[0]
    r.release.arrive()
    assert r.go() and order == ["release has main", "release done"]
    assert r.held[0] is not old and r.held[0].lane == "main" and not r.main_is_free()
    assert r.said[0] == "Paused for the release run in rel" and r.said[-1].startswith("Resumed after ")
    assert r.turn.paused > 0 and r.turn.deadline_at == 900.0 + r.turn.paused and not r.turn.why


def test_a_crashed_release_frees_the_paused_run(rig):
    r = rig()
    r.script = [r.release.start, r.release.end]   # dropping both locks is what the OS does for a dead process
    r.release.arrive()
    assert r.go() and r.held[0].lane == "main"


@pytest.mark.parametrize("states, why", [([{"HEAD": "a"}, {"HEAD": "a", "x.py": 1, "z.py": 1}], "(x.py differs)"),
                                         ([{"HEAD": "a"}, None], "could not be read")])
def test_a_changed_or_unreadable_worktree_runs_nothing_more(rig, states, why):
    r = rig(states=states)
    r.script = [r.release.start, r.release.end]
    r.release.arrive()
    assert not r.go() and not r.go()
    assert r.said[-1].startswith("STOPPED: the worktree ") and why in r.said[-1] and r.main_is_free()


def test_an_unreadable_state_at_the_start_never_pauses(rig):
    r = rig(states=[None])
    r.release.arrive()
    assert r.go() and r.said == [] and r.turn.paused == 0


@pytest.mark.parametrize("budget", [1599.0, -5.0])
def test_too_little_waiting_time_left_keeps_main(rig, budget):
    r = rig(budget=budget)
    r.release.arrive()
    assert r.go() and r.said == [] and not r.main_is_free()


def test_running_out_of_waiting_time_stops_the_run(rig):
    r = rig(budget=1700.0)
    r.script = [r.release.start, lambda: r.clock.advance(1800)]
    r.release.arrive()
    assert not r.go() and r.turn.why
    assert "STOPPED: made way for a release and ran out of waiting time" in r.said


def test_ctrl_c_while_paused_ends_at_once_and_holds_nothing(rig):
    r = rig()
    r.script = [rt._STOP.set]
    r.release.arrive()
    assert not r.go() and r.turn.running == 0 and not r.turn.handing
    r.release.end()
    assert r.main_is_free()
    lock = run_lock._Lock(r.folder / "resume.lock")
    assert lock.try_take()
    lock.drop()


def test_an_interrupt_in_the_pause_wakes_everyone(rig):
    r = rig()

    def interrupt():
        raise KeyboardInterrupt

    r.script = [interrupt]
    r.release.arrive()
    with pytest.raises(KeyboardInterrupt):
        r.go()
    assert not r.turn.handing and r.turn.running == 0 and not r.go()


def test_a_lockless_lease_is_not_accepted_after_a_pause(rig, monkeypatch):
    r = rig()
    monkeypatch.setattr(rt.run_lock, "acquire", lambda *a, **k: run_lock.Lease())
    r.release.arrive()
    assert not r.go() and "could not be taken again" in r.said[-1]


def test_a_second_paused_run_keeps_going_instead_of_deadlocking(rig):
    r = rig()
    other = run_lock._Lock(r.folder / "resume.lock")
    assert other.try_take()
    r.release.arrive()
    assert r.go() and r.said == [] and not r.main_is_free() and r.clock.t < 5   # started at once, no spinning
    other.drop()


def test_nothing_overtakes_a_paused_run_but_a_release(tmp_path):
    paused = run_lock._Lock(tmp_path / "resume.lock")
    assert paused.try_take()
    get(tmp_path, release=True).release()
    said = []
    lease = get(tmp_path, say=said.append, sleep=lambda s: paused.drop())
    assert lease.lane == "main" and said[0].startswith("Waiting for ")
    lease.release()


def test_a_momentary_or_leftover_release_holder_does_not_pause(rig):
    r = rig()
    r.release.arrive()
    r.release.queue.drop()          # the file still says "release": true
    assert r.go() and r.said == []
    r.release.arrive()
    r.turn._wait = lambda s: (r.clock.advance(s), r.release.queue.drop())   # busy for one look only
    r.clock.advance(5)
    assert r.go() and r.said == []


def test_a_stopped_turn_gives_not_run_never_green(tmp_path):
    rt._STOP.clear()
    turn = rt.Turn([])
    turn.why = "stopped"
    out = rt.run_file(tmp_path / "test_x.py", tmp_path, tmp_path, 0, 10, 0.0, turn=turn)
    assert out["status"] == "NOT RUN" and out["status"] not in rt.GOOD_STATUS


def test_the_state_sees_ignored_data_and_skips_output(tmp_path):
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True, capture_output=True, env=outer_env())
    (tmp_path / ".gitignore").write_text("*.json\ngame_builds/\ntools/power_curve/gamma_raw/\nlocal_data/\n")
    subprocess.run(["git", "-C", str(tmp_path), "-c", "user.name=t", "-c", "user.email=t@t", "-c",
                    "commit.gpgsign=false", "commit", "-qm", "x", "--allow-empty"], check=True, capture_output=True,
                   env=outer_env())
    before = rt.tree_state(tmp_path, 30)
    assert before["card_data.json"] == ("", None, None)   # missing is a state, not unreadable
    for name in ("output/shot.png", "local_data/scratch.txt"):
        (tmp_path / name).parent.mkdir(exist_ok=True)
        (tmp_path / name).write_text("x")
    assert rt.tree_state(tmp_path, 30) == before
    for name in ("card_data.json", "deck_strength.json", "measured_runs.json", "game_builds/v1.json",
                 "tools/power_curve/gamma_raw/1/r.gz", "local_data/users/u.gz"):
        seen = rt.tree_state(tmp_path, 30)
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text("new")
        assert rt.state_difference(seen, rt.tree_state(tmp_path, 30)) == name


def test_a_run_that_slept_past_its_budget_does_not_resume(rig):
    r = rig(budget=1700.0)
    r.script = [r.release.start, lambda: (r.release.end(), r.clock.advance(1800))]
    r.release.arrive()
    assert not r.go() and "ran out of waiting time" in r.said[-1] and r.main_is_free()


@pytest.mark.parametrize("broken", ["try_take", "write"])
def test_an_unusable_resume_lock_does_not_end_the_run(rig, monkeypatch, broken):
    r = rig()
    real = getattr(run_lock._Lock, broken)

    def fail(self, *a):
        if self.path.name == "resume.lock":
            raise PermissionError("no")
        return real(self, *a)

    monkeypatch.setattr(run_lock._Lock, broken, fail)
    r.release.arrive()
    assert r.go() and r.said == [] and not r.turn.why and not r.main_is_free() and r.clock.t < 5


def test_the_look_for_a_release_marks_a_leftover_as_a_probe(rig):
    r = rig()
    r.release.arrive()
    r.release.queue.drop()
    assert r.go() and r.release.queue.holder().get("probe") is True and "release" not in str(
        r.release.queue.holder().get("folder"))


def test_a_job_beside_a_release_gets_one_worker_and_a_dead_release_leaves_no_mark(tmp_path, monkeypatch):
    monkeypatch.delenv(run_lock.RELEASE_VAR, raising=False)
    (tmp_path / ".git").mkdir()
    ask = lambda: run_lock.workers_beside_release(tmp_path, 6, say=lambda text: None)  # noqa: E731
    assert ask() == 6
    with run_lock.releasing(tmp_path):
        assert ask() == 6, "the release's own children keep their workers"
        monkeypatch.delenv(run_lock.RELEASE_VAR)
        assert ask() == 1
        monkeypatch.setenv(run_lock.RELEASE_VAR, "1")
    monkeypatch.delenv(run_lock.RELEASE_VAR, raising=False)
    assert ask() == 6
    with run_lock.releasing(tmp_path):
        with run_lock.releasing(tmp_path):
            pass
        monkeypatch.delenv(run_lock.RELEASE_VAR)
        assert ask() == 1, "a nested mark must not end the outer one"
        monkeypatch.setenv(run_lock.RELEASE_VAR, "1")
    holder = subprocess.Popen([sys.executable, "-c", "import sys, time; sys.path.insert(0, sys.argv[1]); import run_lock\n"
                               "with run_lock.releasing(sys.argv[2]):\n    print('held', flush=True); time.sleep(60)",
                               str(TOOLS), str(tmp_path)], stdout=subprocess.PIPE, text=True)
    try:
        assert holder.stdout.readline().strip() == "held" and ask() == 1
    finally:
        holder.kill()
        holder.wait()
    for _ in range(100):  # Windows frees a killed process's lock a moment later
        if ask() == 6:
            break
        time.sleep(0.05)
    assert ask() == 6
