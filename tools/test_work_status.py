import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

import progress
import work_status as ws

T0 = ws.epoch("2026-12-28T20:00:00Z")


def stamp(t):
    return ws.dt.datetime.fromtimestamp(t, ws.dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def release(ident="R2", state="active", **kw):
    return {"id": ident, "tip": "a" * 40, "state": state, "members": {"b": "s"}, "built_at": stamp(T0),
            "checks": {}, **kw}


def done(ident, seconds):
    return release(ident, "deployed", deployed_at=stamp(T0 + seconds))


def proc(pid, cmd, ppid=1, created=T0):
    return {"pid": pid, "ppid": ppid, "cmd": cmd, "created": created}


RUN = proc(10, "python tools/release.py run b")
TESTS = proc(20, r'python "X:\r\tools\run_tests.py" --workers 6')


class Repo:
    def __init__(self, tmp):
        self.main = tmp / "main"
        self.common = self.main / ".git"
        (self.common / "run-tests-locks").mkdir(parents=True)
        self.procs = []
        self.state(release())

    def state(self, current, history=(), entries=None):
        self.write(self.common / "release-queue.json", json.dumps(
            {"release": current, "history": list(history), "entries": entries or {"b": {"summary": "A fix",
                                                                                      "state": "ready"}}}))

    def write(self, path, text, mtime=None):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        if mtime:
            os.utime(path, (mtime, mtime))

    def run_folder(self, tree, pid, done_at):
        folder = self.main.parent / tree / "local_data" / f"run_tests_{pid}_{int(T0)}"
        folder.mkdir(parents=True, exist_ok=True)
        for n, at in enumerate(done_at):
            self.write(folder / f"{n}.xml", "", at)

    def lane(self, name, pid):
        self.write(self.common / "run-tests-locks" / f"{name}.lock", json.dumps({"pid": pid}) + "\n")

    def look(self, now):
        return ws.collect(self.main, self.common, now, lambda: self.procs)


@pytest.fixture
def repo(tmp_path):
    return Repo(tmp_path)


def watch(repo, now, ack=None, every=900):
    clock = iter(range(int(now), int(now) + 100000, 15))
    return ws.watch(repo.main / "feed.json", repo.look, every, 15, ack, lambda: next(clock), lambda s: None)


def ack_of(text):
    return text.split()[1]


def test_verdicts(repo):
    state = lambda now=T0 + 60: ws.judge(repo.look(now))["state"]
    assert state() == "Nothing is running"
    repo.procs = [RUN]
    assert state() == "On track"
    repo.state(release(), [done("R1", 600)])
    assert state(T0 + 800) == "Running longer than usual"
    assert state(T0 + 1300) == "STUCK?"
    for verdict, want in (("failed", "FAILED"), ("unchecked", "COULD NOT CHECK")):
        repo.state(release(checks={"tests": {"verdict": verdict, "tip": "a" * 40}}))
        assert state() == want
    repo.state(release(state="invalid"))
    assert state() == "FAILED"
    repo.state(release(approval={"tip": "a" * 40, "at": stamp(T0)}))
    repo.procs = []
    assert state() == ws.READY
    assert "nothing needed from you" in ws.render(repo.look(T0 + 60))
    assert "waited 16 min for the go-ahead" in ws.render(repo.look(T0 + 960))
    repo.procs = [proc(11, "python tools/release.py run --continue abc")]
    assert state() == "Shipping release R2 to prod"
    repo.procs = None
    assert state() == "COULD NOT CHECK"


def test_stopped_needs_two_looks(repo):
    first, second = repo.look(T0 + 60), repo.look(T0 + 75)
    ws.confirm(None, first)
    assert ws.judge(first)["state"] != "FAILED"
    ws.confirm(first, second)
    assert ws.judge(second)["problems"][0][2] == "Release R2 stopped before finishing."
    out = watch(repo, T0 + 60)
    assert "Work ended unexpectedly: Release R2 stopped" in out


def test_quiet_test_run_and_waiting_run(repo):
    repo.procs = [RUN, TESTS, proc(30, "python tools/run_tests.py")]
    repo.lane("main", 20)
    repo.run_folder("main-release", 20, [T0 + 10])
    s = repo.look(T0 + 100)
    assert [t["pid"] for t in ws.waiting_runs(s)] == [30] and ws.judge(s)["state"] == "On track"
    s = repo.look(T0 + 10 + ws.QUIET_TESTS_S)
    assert [p[1] for p in ws.judge(s)["problems"]] == ["tests:20"]
    s = repo.look(T0 + ws.LONG_WAIT_S + 60)
    assert any(p[0] == "LONG WAIT" and "behind a test run for main-release" in p[2] for p in ws.judge(s)["problems"])
    assert "limited detail (its output is not saved)" in ws.render(repo.look(T0 + 100))


def test_progress_totals_leftovers_and_launcher_pairs(repo):
    log = repo.main / "tests.log"
    repo.write(log, "Preflight: 128 unit(s), longest 46s, total 9s on 6 worker(s): estimated wall 293s of\n")
    repo.state(release(checks={"tests": {"verdict": "running", "pid": 19, "log": str(log), "tip": "a" * 40}}))
    repo.procs = [RUN, {**TESTS, "pid": 19}, {**TESTS, "ppid": 19}, proc(40, "python -m pytest x"),
                  proc(41, "python tools/run_tests.py", ppid=40), proc(42, "python -c \"print('ship.py x')\"")]
    repo.run_folder("main-release", 20, [T0 + 5, T0 + 6])
    repo.run_folder("main-dead", 999, [T0 + 5])
    s = repo.look(T0 + 60)
    (t,) = s["tests"]
    assert (t["pid"], t["done"], t["total"], t["release"]) == (20, 2, 128, True)
    assert "2 of 128 test groups" in ws.render(s)
    repo.write(log, "")
    assert "2 test groups finished, total not recorded" in ws.render(repo.look(T0 + 60))


def test_deploy_medians_and_stuck_step(repo):
    repo.write(repo.common / "slay-my-stats-deploy.lock", json.dumps(
        {"what": "gamma deploy", "commit": "a" * 40, "since": T0, "pid": 50}))
    logs = repo.main / "local_data"
    repo.write(logs / "deploy-logs" / "gamma-aaaaaaa-1.log", "::step site_build start\n", T0 + 1)
    rows = [{"stage": "gamma", "failed_step": None, "total_s": n * 10,
             "steps": [{"step": "site build", "status": "ok", "seconds": n}]} for n in (1, 2, 3)]
    rows.append({"stage": "gamma", "failed_step": "x", "total_s": 999, "steps": []})
    repo.write(logs / "deploy-timings.jsonl", "".join(json.dumps(r) + "\n" for r in rows))
    repo.procs = [proc(50, "python tools/deploy.py gamma")]
    first = repo.look(T0 + 5)
    seen = ws.mark_steps(first, {})
    assert (first["deploy"]["normal_s"], first["deploy"]["steps"][0]["normal_s"]) == (20, 2)
    later = repo.look(T0 + 300)
    ws.mark_steps(later, seen)
    assert ws.judge(later)["state"] == "STUCK?"
    repo.write(logs / "deploy-logs" / "gamma-aaaaaaa-1.log", "Deploy failed: x\n", T0 + 1)
    assert ws.judge(repo.look(T0 + 5))["state"] == "FAILED"
    repo.procs = []
    assert repo.look(T0 + 5)["deploy"] is None


def test_release_median_and_nothing_running(repo):
    history = [done(f"H{n}", n * 60) for n in range(1, 13)]
    repo.state(history[-1], history, {"q": {"summary": "Next thing", "state": "ready", "ready_at": stamp(T0)}})
    s = repo.look(T0 + 900)
    assert (s["normal_s"], s["normal_count"]) == (450, 10)
    text = ws.render(s)
    assert "Nothing is running" in text and "went live on prod" in text and "Next thing, queued for 15 min" in text


def test_events_between_watches_use_recorded_times(repo):
    repo.procs = [RUN]
    first = watch(repo, T0 + 30)
    assert "Work started." in first and "Next update by" in first
    repo.state(release(state="deployed", gamma_deployed_at=stamp(T0 + 120), deployed_at=stamp(T0 + 360),
                       checks={"tests": {"verdict": "passed", "at": stamp(T0 + 240), "tip": "a" * 40}}))
    repo.procs = []
    out = watch(repo, T0 + 600, ack_of(first))
    since = out.partition("Since the last update:")[2]
    assert "went live on prod" in out.split("\n")[1] and "gamma" not in out.split("\n")[1]
    assert since.index("gamma") < since.index("passed its tests") and ws.clock(T0 + 120) in since
    assert "Next update when something starts." in out


def test_unacknowledged_message_is_merged_not_blocking(repo):
    repo.procs = [RUN]
    first = watch(repo, T0 + 30)
    repo.state(release(gamma_deployed_at=stamp(T0 + 40)))
    second = watch(repo, T0 + 60)
    assert ack_of(second) != ack_of(first) and "live on gamma" in second.partition("Since the last update:")[2]
    assert second.split("\n")[1] == "Work started."  # a step on its own makes no post
    third = watch(repo, T0 + 2000, ack_of(second))
    assert "Still running." in third
    fourth = watch(repo, T0 + 2100)  # heartbeat not acknowledged: replaced, not repeated
    assert fourth.count("Still running.") == 1


def test_superseded_test_run_is_not_a_failure(repo):
    repo.state(release("R2", checks={"tests": {"verdict": "running", "pid": 20, "tip": "a" * 40}}))
    repo.procs = [RUN, TESTS]
    first = watch(repo, T0 + 30)
    repo.state(release("R3"), [release("R2", "invalid")])
    repo.procs = [RUN]
    out = watch(repo, T0 + 60, ack_of(first), every=1)
    assert "ended, replaced by release R3" in out and "Failed" not in out


def test_truncated_queue_is_retried_and_broken_reader_reports(repo, monkeypatch):
    path = repo.common / "release-queue.json"
    good = path.read_text(encoding="utf-8")
    path.write_text(good[:20], encoding="utf-8")
    assert ws.read_json(path, lambda s: path.write_text(good, encoding="utf-8"))["release"]["id"] == "R2"
    path.write_text(good[:20], encoding="utf-8")
    monkeypatch.setattr(ws.time, "sleep", lambda s: None)
    out = watch(repo, T0)
    first_line = out.split("\n")[1]
    assert "status reader is broken" in first_line and "Error" not in first_line and "Detail: " in out
    assert "The release records could not be read." in out


def test_short_number_and_cut():
    assert ws.num("20261228-23") == "23"
    assert ws.cut("word, " * 40).endswith("word...")
    assert ws.cut("A sentence that is long enough to stand on its own here. " + "more " * 30).endswith("own here.")


def test_undo_test_redeploy_and_prod_say_what_is_running(repo):
    repo.state(release(gamma_deployed_at=stamp(T0), approval={"tip": "a" * 40, "at": stamp(T0)}))
    repo.procs = [RUN]
    first = watch(repo, T0 + 30, every=1)
    assert "ready for prod" in first
    repo.procs = [proc(60, "python tools/ship.py gamma --redeploy bbbbbbb --rollback")]
    undo = watch(repo, T0 + 60, ack_of(first), every=1)
    assert "Undo test started at" in undo and "Running the undo test" in undo and "go-ahead" not in undo
    repo.write(repo.main / "local_data" / "deploy-timings.jsonl",
               json.dumps({"ts": stamp(T0 + 80), "stage": "gamma", "failed_step": None}) + "\n")
    repo.procs = [proc(61, "python tools/deploy.py --stage gamma --ref " + "a" * 40)]
    back = watch(repo, T0 + 90, ack_of(undo), every=1)
    assert "Undo test finished at" in back and "Started putting release R2 back on the test site" in back
    repo.procs = []
    after = watch(repo, T0 + 120, ack_of(back), every=1)
    assert "Release R2 was back on the test site at" in after and "went live on gamma (the test site) at" in after
    repo.procs = [proc(62, "python tools/ship.py prod --confirm-prod aaaaaaa")]
    assert ws.judge(repo.look(T0 + 150))["state"] == "Shipping release R2 to prod"


def test_state_file_of_an_older_shape_is_carried_over(repo):
    old = {"seen_steps": {}, "last_post_at": T0 + 30, "pending": {"id": "old1", "events": ["Work started."], "at": T0},
           "last": {"now": T0 + 30, "processes_read": True, "stopped_confirmed": False, "recent": [],
                    "procs": [{"kind": "ship", "sub": "gamma", "pid": 1, "created": T0, "continue": False}],
                    "release": {"id": "R2", "tip": "a" * 40, "state": "active", "reason": "", "built": T0,
                                "gamma": None, "prod": None, "checks": {}, "approval": False,
                                "approval_at": None, "summaries": ["A fix"]},
                    "tests": [], "deploy": None, "queue": [], "normal_s": None, "normal_count": 0}}
    repo.state(release(gamma_deployed_at=stamp(T0 + 90)))
    repo.procs = [RUN]
    for schema in (None, ws.SCHEMA):  # no schema number, and a matching one over a look that cannot be compared
        repo.write(repo.main / "feed.json", json.dumps({**old, "schema": schema}))
        out = watch(repo, T0 + 120, every=1)
        assert "Work started." in out and "went live on gamma" in out and "broken" not in out
    assert json.loads((repo.main / "feed.json").read_text())["schema"] == ws.SCHEMA


def test_long_wait_for_the_go_ahead_is_pushed_once(repo):
    repo.state(release(approval={"tip": "a" * 40, "at": stamp(T0)}))
    repo.procs = [RUN]
    first = watch(repo, T0 + 30)
    repo.procs = []
    late = watch(repo, T0 + 60, ack_of(first), every=3600)
    assert "has waited 15 min for the go-ahead" in late
    assert not ws.events(repo.look(T0 + 1500), repo.look(T0 + 2000))[0]


def test_deployed_release_is_live_and_keeps_its_summary(repo):
    shipped = release(state="deployed", deployed_at=stamp(T0 + 100), entries={"b": {"summary": "A fix"}})
    repo.state(shipped, entries={"other": {"summary": "x", "state": "dropped"}})
    repo.procs = [proc(70, "python tools/release.py run --continue aaaaaaa")]
    text = ws.render(repo.look(T0 + 120))
    assert "Release R2 is live on prod**" in text and "Shipping" not in text
    assert "The last checks on prod are still running. A fix" in text
    repo.state({**shipped, "checks": {"prod": {"verdict": "passed", "tip": "a" * 40}}})
    assert "still running" not in ws.render(repo.look(T0 + 130))


def test_runner_tests_are_not_work(repo):
    launcher = {**TESTS, "pid": 19}
    repo.procs = [launcher, {**TESTS, "ppid": 19},
                  proc(30, "python tools/run_tests.py --root X:/fake_a"), proc(31, "python tools/run_tests.py --lock-dir=X:/l"),
                  proc(32, "python tools/run_tests.py a.py", ppid=20), proc(33, "python -m pytest x", ppid=20),
                  proc(34, "python tools/run_tests.py b.py", ppid=33)]
    assert [p["pid"] for p in repo.look(T0 + 100)["procs"]] == [20]


def test_runs_outside_a_release(repo):
    repo.state(release(state="deployed", deployed_at=stamp(T0)))
    repo.procs = [proc(20, "python tools/run_tests.py", created=T0 + 100)]
    repo.write(repo.common / "run-tests-locks" / "main.lock", json.dumps({"pid": 20, "files": 130}) + "\n")
    repo.run_folder("wt-a", 20, [T0 + 110] * 3)
    (repo.main.parent / "wt-a" / "local_data" / f"run_tests_20_{int(T0)}").rename(
        repo.main.parent / "wt-a" / "local_data" / f"run_tests_20_{int(T0 + 100)}")
    one = ws.render(repo.look(T0 + 130))
    assert "A test run is going: 3 groups done**" in one and "130 test files in all" in one
    assert "No release is in progress" not in one and "run tests" not in one
    first = watch(repo, T0 + 130)  # quiet until the run is 60 seconds old
    assert "Work started." in first and ws.clock(T0 + 160) in first
    repo.procs.append(proc(21, "python tools/run_tests.py x.py", created=T0 + 200))
    second = watch(repo, T0 + 300, ack_of(first), every=1)
    assert "Work started." not in second and "Another test run is waiting." in second
    repo.procs = []
    last = watch(repo, T0 + 400, ack_of(second))
    assert "The test runs finished after 5 min; the result is not recorded." in last
    assert "The running work has finished." not in last


def test_a_run_shorter_than_a_minute_is_never_mentioned(repo):
    repo.state(release(state="deployed", deployed_at=stamp(T0)))
    looks = iter([[proc(20, "python tools/run_tests.py", created=T0 + 100)], [], [RUN]])
    memory_path = repo.main / "feed.json"
    def look(now):
        repo.procs = next(looks)
        return repo.look(now)
    clock = iter([T0 + 110, T0 + 140, T0 + 200])
    out = ws.watch(memory_path, look, 900, 15, None, lambda: next(clock), lambda s: None)
    assert "test run" not in out.lower().split("\n")[1] and "finished after" not in out


@pytest.fixture
def records(repo, monkeypatch):
    monkeypatch.setenv("SMS_PROGRESS_DIR", str(repo.main / "progress"))
    repo.state(release(state="deployed", deployed_at=stamp(T0)))
    return repo


def test_recorded_run_posts_first_failure_and_result(records):
    job = progress.start("tests", "wt-a", worktree=str(records.main))
    job.state["branch"] = "b"
    job.state["started"] -= 120  # old enough to be mentioned
    job.plan(128, 600)
    job.count(34)
    now = ws.time.time() + 120
    first = watch(records, now)
    assert "34 of 128 groups done" in first and "A test run for b (A fix)" in first
    job.count(1, ["t_one", "t_two"])
    second = watch(records, now + 30, ack_of(first))
    assert "has its first new failure: t_one. It keeps going." in second.split("\n")[1]
    assert "2 new failures so far (first: t_one)" in second
    job.waiting("the release run")
    job.resumed()
    job.end("not green")
    third = watch(records, now + 90, ack_of(second))
    assert "finished not green" in third and "started waiting on the release run" in third
    assert "carried on" in third and "result is not recorded" not in third


def test_recorded_run_stuck_replaced_and_unreadable(records):
    job = progress.start("tests", "wt-a", worktree=str(records.main))
    now = ws.time.time()
    assert ws.judge(records.look(now + 500))["state"] != "STUCK?"
    assert ws.judge(records.look(now + 700))["state"] == "STUCK?"
    job.end("replaced", "a newer release")
    (records.main / "progress" / "tests-1-1.json").write_text("{", encoding="utf-8")
    s = records.look(now + 60)
    assert ws.result_line(s["jobs"][0])[0].endswith("was ended on purpose: a newer release.")
    assert "could not be read: tests-1-1.json" in ws.render(s)


def test_usual_time_from_history(records):
    rows = [{"kind": "tests", "total": t, "seconds": sec, "waited_s": 10} for t, sec in ((100, 110), (110, 310), (500, 9))]
    assert ws.history_median(rows, "tests", 100) == 200


CHILD = """import sys, time
sys.path.insert(0, sys.argv[1])
import progress
job = progress.start("tests", "wt-k", worktree=sys.argv[2])
job.plan(5, None)
print("ready", flush=True)
time.sleep(60)
"""


def killed_child(repo):
    child = subprocess.Popen([sys.executable, "-c", CHILD, str(Path(ws.__file__).parent), str(repo.main)],
                             stdout=subprocess.PIPE, text=True)
    assert child.stdout.readline().strip() == "ready"
    child.terminate()
    child.wait(10)


def test_killed_run_needs_two_looks(records):
    killed_child(records)
    now = ws.time.time()
    first, second = records.look(now), records.look(now + 15)
    ws.confirm(None, first)
    assert "stopped without finishing" not in ws.render(first)
    ws.confirm(first, second)
    assert "stopped without finishing (closed or crashed) at about" in ws.render(second)


def test_watch_command_end_to_end(records):
    killed_child(records)
    out = subprocess.run([sys.executable, "-B", ws.__file__, "--repo", str(records.main), "--watch", "--every", "0.01",
                          "--poll", "0.2", "--state", str(records.main / "e2e.json")],
                         capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert out.returncode == 0 and out.stdout.startswith("UPDATE ")


def test_ready_is_not_the_finished_release(repo):
    shipped = release(state="deployed", deployed_at=stamp(T0))
    cmd = 'python tools/release.py ready b --summary "A fix for phones. More detail"'
    for state, ready_at, want in (("ready", T0 + 90, "Queued: A fix"), ("held", T0 + 90, "did not pass, or were stopped: A fix")):
        (repo.main / "feed.json").unlink(missing_ok=True)
        repo.state(shipped, entries={})
        repo.procs = [proc(80, cmd, created=T0 + 60)]
        first = watch(repo, T0 + 100)
        assert "Checking a change before it joins the release queue**" in first and "not being run" not in first
        assert "A fix for phones. More detail. Running for 40 sec." in first and "Last release:** Release R2" in first
        repo.state(shipped, entries={"b": {"state": state, "ready_at": stamp(ready_at), "summary": "A fix"}})
        repo.procs = []
        out = watch(repo, T0 + 130, ack_of(first))
        assert want in out and "running work has finished" not in out


def test_other_release_commands_are_named(repo):
    repo.state(release(state="deployed", deployed_at=stamp(T0)))
    for sub, want in (("merge", "Merging the next release"), ("undo b", "Merging the next release"),
                      ("waive aws", "Running release.py waive")):
        repo.procs = [proc(81, f"python tools/release.py {sub}")]
        text = ws.render(repo.look(T0 + 60))
        assert f"{want}**" in text and "Release R2 is" not in text


def test_second_watcher_is_refused(tmp_path):
    first = ws.lock_watch(tmp_path / "f.json")
    assert first is not None and ws.lock_watch(tmp_path / "f.json") is None
    os.close(first)
