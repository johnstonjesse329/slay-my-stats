import json
import os
import re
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
    assert state() == "Release R2 is merged, the next step has not started"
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
    assert "has not recorded what it is waiting for" in ws.render(repo.look(T0 + 60))
    assert "waited 16 min for the go-ahead" in ws.render(repo.look(T0 + 960))
    repo.procs = [proc(11, "python tools/release.py run --continue abc")]
    assert state() == "Shipping release R2 to prod"
    repo.procs = None
    assert state() == "COULD NOT CHECK"


def test_stopped_needs_two_looks(repo):
    first, second = repo.look(T0 + 60), repo.look(T0 + 300)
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
               "".join(json.dumps({"ts": stamp(T0 + at), "stage": "gamma", "failed_step": None, "commit": c * 40}) + "\n"
                          for at, c in ((80, "b"), (100, "a"))))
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


def ready_release(note=None, note_tip="a" * 40, **kw):
    waiting = {"waiting_for": {"text": note, "at": stamp(T0), "tip": note_tip}} if note else {}
    return release(approval={"tip": "a" * 40, "at": stamp(T0)}, **waiting, **kw)


def test_the_status_says_what_a_ready_release_waits_for(repo):
    repo.state(ready_release())
    assert ("Normal. The release session gives the go-ahead. It has not recorded what it is waiting for."
            in ws.render(repo.look(T0 + 30)))
    repo.state(ready_release("the game to close"))
    text = ws.render(repo.look(T0 + 5000))
    assert f"**Looks:** Waiting for: the game to close (since {ws.clock(T0)})" in text
    assert "longer than usual" not in text
    for stale in (ready_release("x", note_tip="b" * 40), ready_release("x", approved="a" * 40)):
        repo.state(stale)
        assert "Waiting for:" not in ws.render(repo.look(T0 + 30))


def test_a_recorded_wait_is_posted_once_and_not_repeated(repo):
    repo.state(ready_release())
    repo.procs = [RUN]
    first = watch(repo, T0 + 30, every=60)
    repo.procs = []
    repo.state(ready_release("the game to close"))
    said = watch(repo, T0 + 60, ack_of(first), every=60)
    assert "\nWaiting for: the game to close\n" in said
    assert said.endswith("Next update when this release moves on.") and "Next update by" not in said
    # no repeat, no "Still waiting", no "longer than usual"
    assert posts_nothing(repo, T0 + 2000, ack_of(said))
    repo.state(ready_release("the maintainer"))
    assert "\nWaiting for: the maintainer\n" in watch(repo, T0 + 3000, every=60)


def test_a_note_is_told_only_while_ready_and_only_once(repo):
    going = proc(11, "python tools/release.py run --continue abc")
    repo.state(ready_release("the game to close"))
    before = repo.look(T0)
    repo.procs = [going]
    shipping = repo.look(T0 + 10)
    assert not any("Waiting for" in p for p in ws.events(None, shipping)[0]) and "Waiting for" not in ws.render(shipping)
    repo.procs = []
    ready = repo.look(T0 + 20)  # set before the release was ready: told when it is
    assert "Waiting for: the game to close" in ws.events(shipping, ready)[0]
    for now, procs in ((T0 + 30, [going]), (T0 + 40, [])):  # ready, not ready, ready again
        repo.procs = procs
        later = repo.look(now)
        assert not any("Waiting for" in p for p in ws.events(ready, later)[0])
        ready = later
    assert before["release"]["waiting"]


def test_a_note_comes_with_the_running_tests_new_failures(records):
    records.state(ready_release("the game to close"))
    job = job_of(records, "tests", "wt-a", age=70)
    job.count(1, ["t1"])
    assert "Waiting for: the game to close (since " in (text := ws.render(records.look(ws.time.time())))
    assert "1 new test failure so far." in text.split("**Looks:**")[1].split("\n")[0]


def test_a_state_of_an_older_shape_still_tells_the_standing_note(repo):
    repo.state(ready_release("the game to close"))
    repo.write(repo.main / "feed.json", json.dumps({"schema": 1, "last_post_at": T0 + 10}))
    assert "\nWaiting for: the game to close\n" in watch(repo, T0 + 100)


@pytest.mark.parametrize("now_is", [ready_release(), ready_release("the game to close", note_tip="b" * 40),
                                    ready_release("the game to close", approved="a" * 40)])
def test_an_unacknowledged_wait_that_no_longer_holds_is_not_carried(repo, now_is):
    repo.state(ready_release("the game to close"))
    assert "Waiting for: the game to close" in watch(repo, T0 + 30)  # not acknowledged
    repo.state(now_is)
    assert posts_nothing(repo, T0 + 400)  # past the reprint time, and it was all there was to send
    repo.procs = [proc(11, "python tools/release.py run --continue abc")]
    said = watch(repo, T0 + 600)
    assert "Started shipping release R2" in said or "Shipping release R2 to prod" in said
    assert "Waiting for" not in said


@pytest.mark.parametrize("told", [True, False])
def test_a_state_of_an_older_shape_tells_only_an_untold_note(repo, told):
    repo.state(ready_release("the game to close"))
    last = {"announced": ["R2", "a" * 40, "the game to close"]} if told else {}
    repo.write(repo.main / "feed.json", json.dumps({"schema": 1, "last_post_at": T0 + 10, "last": last}))
    if told:
        assert posts_nothing(repo, T0 + 100)
    else:
        assert "\nWaiting for: the game to close\n" in watch(repo, T0 + 100)


def test_clearing_the_wait_brings_back_the_usual_posts(repo):
    repo.state(ready_release("the game to close"))
    before = repo.look(T0 + 2000)
    repo.state(ready_release())
    posts = ws.events(before, repo.look(T0 + 2010))[0]
    assert any("longer than usual" in p for p in posts) and not any("Waiting for" in p for p in posts)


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
    assert "3 test groups finished, total not recorded" in one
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


def test_one_is_singular(records):
    assert [ws.count_of(n, "group") for n in (0, 1, 2)] == ["0 groups", "1 group", "2 groups"]
    job = progress.start("tests", "wt-a", worktree=str(records.main))
    job.state["started"] -= 120
    job.plan(1, 600)
    job.count(1, ["t_one"])
    out = ws.render(records.look(ws.time.time()))
    assert "1 of 1 group done, 1 new failure so far" in out
    job.end("not green")
    line = ws.result_line(records.look(ws.time.time())["jobs"][0])[0]
    assert "1 new failure (first: t_one)" in line


def test_a_recorded_run_that_waits_is_told_once_without_its_pid(records):
    records.procs = [RUN]
    job = progress.start("tests", "wt-a", worktree=str(records.main))
    job.state["started"] -= 120
    job.waiting("wt-b (pid 4321)")
    out = watch(records, ws.time.time() + 1)
    since = out.partition("Since the last update:")[2].split("\n")[0]
    assert "The test run for wt-a started waiting on wt-b at " in since
    assert "Another test run is waiting" not in out and "pid" not in since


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
    assert ws.judge(records.look(now + 700))["state"] == "A test run looks stuck"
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
    at = ws.clock(second["jobs"][0]["last_progress_at"])
    want = f"stopped without finishing (closed or crashed); its last recorded progress was at {at}."
    assert want in ws.render(second) and "at about" not in ws.render(second)
    assert any(want in p for p in ws.events(first, second)[0])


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
                      ("export-check", "Running release.py export-check")):
        repo.procs = [proc(81, f"python tools/release.py {sub}")]
        text = ws.render(repo.look(T0 + 60))
        assert f"{want}**" in text and "Release R2 is" not in text


def test_second_watcher_is_refused(tmp_path):
    first = ws.lock_watch(tmp_path / "f.json")
    assert first is not None and ws.lock_watch(tmp_path / "f.json") is None
    os.close(first)


# ---- review round ----

STEPS = {"merge": "merging", "intent local": "checking the change", "tests start": "full test run",
         "tests": "full test run", "gamma": "test site", "intent gamma": "checking the test site",
         "upload": "upload check", "aws diff": "comparing AWS", "approval": "getting prod ready",
         "prod before": "getting prod ready", "prod": "prod", "prod check": "checking prod"}


def job_of(repo, kind, name, age=0, **state):
    job = progress.start(kind, name, worktree=str(repo.main))
    job.state["started"] -= age
    job.state.update(state)
    job.save()
    return job


@pytest.mark.parametrize("step", [*STEPS, None])
def test_live_release_record_renders_every_step(records, step):
    records.state(release(gamma_deployed_at=stamp(T0)))
    job = job_of(records, "release", "R2")
    records.procs = [RUN]
    if step:
        job.step(step)
    text = ws.render(records.look(ws.time.time()))
    assert (STEPS[step] if step else "just started") in text and "between steps" not in text


def test_record_without_an_estimate_renders(records):
    job = job_of(records, "tests", "wt-a", age=120)
    job.plan(128, None)
    assert "0 of 128 groups done" in ws.render(records.look(ws.time.time()))


def test_render_that_raises_still_sends_the_news_and_save_failure_loses_nothing(repo, monkeypatch):
    repo.procs = [RUN]
    real, calls = ws.render, []
    monkeypatch.setattr(ws, "render", lambda s: calls.append(1) or (1 / 0 if len(calls) == 1 else real(s)))
    out = watch(repo, T0 + 30)
    assert "Work started." in out and "the full status could not be written" in out
    (repo.main / "feed.json").unlink()
    real_save, saves = ws.save, []
    def save(path, data):
        saves.append(1)
        if len(saves) == 1:
            raise OSError("disk")
        real_save(path, data)
    monkeypatch.setattr(ws, "save", save)
    assert "Work started." in watch(repo, T0 + 60)


@pytest.mark.parametrize("verdict,word", [("failed", "Failed"), ("unchecked", "Could not check"),
                                          ("interrupted", "stopped"), (None, "stopped before finishing")])
def test_a_continue_run_that_did_not_finish(records, verdict, word):
    now = ws.time.time()
    records.state(release(built_at=stamp(now - 900), approval={"tip": "a" * 40, "at": stamp(now - 600)}))
    job = job_of(records, "release", "R2")
    if verdict:
        job.end(verdict, "the upload")
    else:
        job.state["proc_start"] = "gone"
        job.save()
    s = records.look(now + 5)
    text = ws.render(s)
    assert ws.READY not in text and "release session gives" not in text and word in text
    assert "It is not recorded whether prod changed." in text


def test_waiting_for_the_go_ahead_is_not_release_time(repo):
    history = [release(f"H{n}", "deployed", deployed_at=stamp(T0 + 40000),
                       approval={"tip": "a" * 40, "at": stamp(T0 + 600)}) for n in range(3)]
    repo.state(release(approval={"tip": "a" * 40, "at": stamp(T0 + 600)}), history)
    repo.procs = [proc(11, "python tools/release.py run --continue abc", created=T0 + 40000)]
    s = repo.look(T0 + 40040)
    assert s["normal_s"] == 600 and ws.judge(s)["state"] == "Shipping release R2 to prod"
    assert "11 min; a release usually takes 10 min" in ws.render(s)


def past_runs(repo, *seconds, expected=100, preflight=30, verdict="green"):
    """History rows of test runs that planned `expected` and tested for each of `seconds` after a preflight."""
    folder = progress.folder_for(repo.main)
    folder.mkdir(parents=True, exist_ok=True)
    with open(folder / "history.jsonl", "a", encoding="utf-8") as f:
        for sec in seconds:
            f.write(json.dumps({"kind": "tests", "name": "wt", "seconds": sec + preflight, "waited_s": 0, "total": 5,
                                "expected_s": expected, "verdict": verdict,
                                "steps": {"preflight": preflight, "tests": sec}, "at": T0}) + "\n")


@pytest.mark.parametrize("runs,usual", [((), None), ((200, 300), None), ((100, 200, 300), 150),
                                        ((900,) * 3 + (200,) * 10, 150)])
def test_the_usual_time_of_a_test_run_is_calibrated(records, runs, usual):
    past_runs(records, *runs)
    past_runs(records, 9000, 9000, 9000, verdict="not green")
    past_runs(records, 9000, 9000, 9000, expected=19)  # over three times smaller, or larger, than this run
    past_runs(records, 9000, 9000, 9000, expected=181)
    job = job_of(records, "tests", "wt-a", age=70)
    job.plan(5, 60)
    s = records.look(ws.time.time())
    assert s["jobs"][0]["usual_s"] == s["tests"][0]["estimate_s"] == usual
    assert ("usually 2 min" if usual else "usual time not recorded") in ws.render(s)


@pytest.mark.parametrize("before,in_preflight,in_tests", [(500, 0, 0), (500, 400, 0), (0, 0, 400), (500, 0, 400)])
def test_no_wait_counts_in_a_past_test_runs_time(before, in_preflight, in_tests):
    row = {"seconds": before + 30 + in_preflight + 100 + in_tests, "waited_s": before + in_preflight + in_tests,
           "steps": {"preflight": 30 + in_preflight, "tests": 100 + in_tests}}
    assert ws.split_run(row) == (30, 100)


def test_a_past_run_with_no_testing_time_is_skipped():
    rows = [{"kind": "tests", "verdict": "green", "expected_s": 60, "seconds": sec, "waited_s": 0,
             "steps": {"preflight": 30}} for sec in (90, 90, 90, 30)]
    assert ws.test_usual(rows, 60) == 90


def test_a_test_run_without_an_estimate_has_no_usual_time(records):
    past_runs(records, 100, 100, 100)
    job_of(records, "tests", "wt-a", age=70).plan(5, None)
    assert records.look(ws.time.time())["jobs"][0]["usual_s"] is None


def test_new_test_failures_are_not_no_problem(records):
    job = job_of(records, "tests", "wt-a", age=70)
    job.plan(5, None)
    assert "No problem recorded." in ws.render(records.look(ws.time.time()))
    job.count(1, [f"t{n}" for n in range(11)])
    text = ws.render(records.look(ws.time.time()))
    assert "**Looks:** 11 new test failures so far." in text and "No problem recorded" not in text


def test_twice_the_estimate_needs_three_minutes_over_and_an_estimate(records):
    past_runs(records, 60, 60, 60, expected=30, preflight=0)  # the usual time is twice the estimate
    job = job_of(records, "tests", "wt-a", expected_s=30)
    now = job.state["started"]
    for later, expected, stuck in ((100, 30, False), (245, 30, True), (500, None, False)):
        job.state.update(expected_s=expected, last_progress_at=now + later)
        job.save()
        said = [p[2] for p in ws.judge(records.look(now + later))["problems"] if p[1].startswith("long:")]
        assert bool(said) is stuck and all(x.endswith("more than twice its usual time.") for x in said)


def test_older_state_neither_swallows_nor_repeats_work_started(repo):
    old = {"last_post_at": T0, "schema": 1, "started": ["tests:20"], "last": {
        "release": None, "tests": [{"pid": 20, "created": T0}], "procs": [{"pid": 20, "created": T0, "kind": "run_tests"}]}}
    repo.state(release(state="deployed", deployed_at=stamp(T0 - 60)))
    for created, started in ((T0, False), (T0 + 30, True)):
        repo.write(repo.main / "feed.json", json.dumps(old))
        repo.procs = [{**TESTS, "created": created}]
        out = watch(repo, T0 + 100, every=60)
        assert ("Work started." in out) is started


def test_a_run_that_died_long_ago_is_still_reported_once(records):
    job = job_of(records, "tests", "wt-a", age=20000, proc_start="gone", last_progress_at=T0, waiting_since=T0)
    os.utime(job.path, (T0, T0))
    out = watch(records, ws.time.time())
    assert "stopped without finishing" in out


def test_branch_run_trouble_is_not_the_release_headline(records):
    records.state(release())
    records.procs = [RUN]
    job_of(records, "tests", "wt-a", age=2000, branch="other", proc_start="gone")
    first, second = records.look(ws.time.time()), records.look(ws.time.time() + 1)
    ws.confirm(first, second)
    j = ws.judge(second)
    assert j["state"] != "FAILED" and "The test run for other stopped" in ws.render(second)
    records.state(release(state="deployed", deployed_at=stamp(T0)))
    records.procs = []
    s = records.look(ws.time.time())
    ws.confirm(s, s)
    assert ws.judge(s)["state"] == "A test run stopped without finishing"


def test_merged_release_gets_three_minutes_before_it_counts_as_stopped(repo):
    s = repo.look(T0 + 60)
    ws.confirm(None, s)
    assert ws.judge(s)["state"] == "Release R2 is merged, the next step has not started"
    later = repo.look(T0 + 100)
    ws.confirm(s, later)
    assert not ws.judge(later)["problems"]
    much = repo.look(T0 + 250)
    ws.confirm(later, much)
    assert "stopped before finishing" in ws.render(much)


def test_no_longer_stuck_only_after_progress(repo):
    repo.procs = [TESTS]
    repo.state(release(state="deployed"))
    repo.run_folder("wt-a", 20, [T0 + 10])
    stuck = repo.look(T0 + 400)
    repo.procs = []
    assert not any("No longer stuck" in p for p in ws.events(stuck, repo.look(T0 + 420))[0])
    repo.procs = [TESTS]
    repo.run_folder("wt-a", 20, [T0 + 10, T0 + 410])
    assert any("No longer stuck" in p for p in ws.events(stuck, repo.look(T0 + 420))[0])


def test_not_green_without_new_failures_gives_the_reason(records):
    job = job_of(records, "tests", "wt-a", age=120)
    job.end("not green", "2 files timed out")
    line = ws.result_line(records.look(ws.time.time())["jobs"][0])[0]
    assert "2 files timed out" in line and "0 new" not in line


def test_numbers_only_from_release_ids():
    assert ws.num("20261228-23") == "23" and ws.num("claude/fix-99") == "claude/fix-99"
    assert ws.job_name({"kind": "release", "name": "fix-99"}) == "The release run for fix-99"


def test_deploy_result_is_the_row_of_that_commit(repo):
    repo.state(release(gamma_deployed_at=stamp(T0)))
    repo.procs = [proc(62, "python tools/ship.py gamma --redeploy bbbbbbb --rollback", created=T0 + 10)]
    before = repo.look(T0 + 20)
    rows = [{"ts": stamp(T0 + 40), "stage": "gamma", "commit": "b" * 40, "failed_step": "cdk deploy"},
            {"ts": stamp(T0 + 50), "stage": "gamma", "commit": "c" * 40, "failed_step": None}]
    repo.write(repo.main / "local_data" / "deploy-timings.jsonl", "".join(json.dumps(r) + "\n" for r in rows))
    repo.procs = []
    assert "Failed: the undo test, at step cdk deploy." in ws.events(before, repo.look(T0 + 60))[0]


def test_release_step_without_progress_looks_stuck_without_history(records):
    records.state(release())
    records.procs = [RUN]
    job = job_of(records, "release", "R2")
    job.step("gamma")
    now = ws.time.time()
    assert ws.judge(records.look(now + 500))["state"] != "STUCK?"
    assert ws.judge(records.look(now + 700))["state"] == "STUCK?"


def test_a_test_run_inside_ready_belongs_to_it(repo):
    repo.state(release(state="deployed", deployed_at=stamp(T0)))
    repo.procs = [proc(80, "python tools/release.py ready b --summary x"),
                  proc(81, "python tools/run_tests.py", ppid=80)]
    out = watch(repo, T0 + 100)
    assert "The test run inside it" in out
    repo.procs = repo.procs[:1]
    after = watch(repo, T0 + 200, ack_of(out), every=1)
    assert "finished after" not in after


def test_unacknowledged_post_is_reprinted_at_most_every_five_minutes(repo):
    repo.procs = [RUN]
    first = watch(repo, T0 + 30)
    seen = []
    clock = iter(range(int(T0 + 45), int(T0 + 9000), 15))
    def tick():
        seen.append(next(clock))
        return seen[-1]
    out = ws.watch(repo.main / "feed.json", repo.look, 900, 15, None, tick, lambda s: None)
    assert "Work started." in out and seen[-1] >= T0 + 30 + 300 and ack_of(out) != ack_of(first)


def test_saved_state_holds_no_journal_and_history_is_read_from_its_tail(records):
    job_of(records, "tests", "wt-a", age=120)
    watch(records, ws.time.time())
    saved = json.loads((records.main / "feed.json").read_text(encoding="utf-8"))
    assert saved["last"]["jobs"] and not any(j.get("events") for j in saved["last"]["jobs"])
    history = records.main / "progress" / "history.jsonl"
    history.write_text("x\n" * 200000 + json.dumps({"kind": "tests"}) + "\n", encoding="utf-8")
    assert len(ws.tail_rows(history)) == 1


def test_a_replaced_release_is_not_a_failure_and_the_new_run_is_the_headline(repo):
    old = release("20261228-24", "invalid", invalid_reason="claude/x moved to d4b4426 after the release was built")
    entries = {"claude/x": {"summary": "Boss deaths count Act 3 only", "state": "ready"}}
    repo.state(release("20261228-24"), entries=entries)
    repo.procs = [RUN]
    first = watch(repo, T0 + 30)
    repo.state(old, entries=entries)
    repo.procs = [proc(12, "python tools/release.py run claude/x", created=T0 + 40)]
    s = repo.look(T0 + 50)
    assert ws.judge(s)["state"] == "Starting a release: Boss deaths count Act 3 only" and not ws.judge(s)["problems"]
    out = watch(repo, T0 + 60, ack_of(first), every=1)
    assert "Release 24 was replaced: its branch was updated" in out and "FAILED" not in out
    repo.state(release("20261228-25"), [old], entries)
    assert ws.judge(repo.look(T0 + 70))["state"] == "Release 25 has started"
    repo.state(old, entries=entries)
    repo.procs = []
    assert ws.judge(repo.look(T0 + 80))["state"] == "Nothing is running"


def test_a_failed_page_check_is_named_and_the_stop_is_the_same_story(repo):
    failures = ["claude-x: Card hover lists every card: https://gamma.example.com/u/a#detail/1: .stat min 1, got 0" + "y" * 200]
    broken = release(gamma_deployed_at=stamp(T0), intent={"results": {"gamma": {
        "tip": "a" * 40, "ok": False, "checks": 6, "failures": failures, "at": stamp(T0 + 5)}}})
    repo.state(broken)
    repo.procs = [RUN]
    first = watch(repo, T0 + 30)
    assert "1 of 6 page checks failed" in first and "Card hover lists every card: .stat min 1" in first
    assert "https://" not in first and "y" * 170 not in first
    repo.procs = []
    out = watch(repo, T0 + 60, ack_of(first), every=1)
    assert "Release R2 stopped because of the failed page check" in out
    assert "Work ended unexpectedly" not in out


def test_a_later_release_run_overrides_a_continue_that_vanished(records):
    now = ws.time.time()
    records.state(release(built_at=stamp(now - 900), approval={"tip": "a" * 40, "at": stamp(now - 600)}))
    records.procs = [proc(11, "python tools/release.py run --continue abc", created=now - 100)]
    first = records.look(now - 50)
    records.procs = []
    second = records.look(now - 40)
    ws.confirm(first, second)
    assert ws.judge(second)["state"] == "FAILED"
    job_of(records, "release", "R2").end("waiting for go-ahead")
    third = records.look(ws.time.time())
    ws.confirm(second, third)
    assert ws.judge(third)["state"] == ws.READY


@pytest.mark.parametrize("command,parent", [("run b", "R2"), ("ready b --summary x", None)])
def test_an_owned_suite_still_posts_its_failures(records, command, parent):
    records.state(release(gamma_deployed_at=stamp(T0)))
    job = progress.start("tests", "wt-a", parent=parent, worktree=str(records.main))
    records.procs = [proc(80, f"python tools/release.py {command}"),
                     proc(job.state["ppid"], "python tools/run_tests.py", ppid=80)]  # not this pid: it is skipped
    now = ws.time.time()
    assert records.look(now)["jobs"][0]["owned"]
    first = watch(records, now)
    assert "first new failure" not in first
    job.count(1, ["t_one"])
    second = watch(records, now + 30, ack_of(first))
    assert "has its first new failure: t_one." in second
    job.end("not green")
    records.procs = records.procs[:1]
    third = watch(records, now + 60, ack_of(second), every=1)
    assert "finished not green" in third


@pytest.mark.parametrize("parent", ["R2", None])
def test_a_dead_suite_with_a_newer_one_is_not_the_headline(records, parent):
    records.state(release())
    records.procs = [RUN]
    old = job_of(records, "tests", "wt-a", age=300, parent=parent, branch="b", proc_start="gone")
    for suffix in (".json", ".jsonl"):  # both are this process: free the name for the newer one
        old.path.with_suffix(suffix).rename(old.path.with_name("tests-1-1" + suffix))
    newer = job_of(records, "tests", "wt-b", parent=parent, branch="b")
    assert newer.path.is_file()
    now = ws.time.time()
    first, second = records.look(now), records.look(now + 15)
    ws.confirm(first, second)
    assert ws.judge(second)["state"] != "FAILED" and not second["gone_confirmed"]


def test_an_unread_process_list_stops_nothing(repo):
    repo.state(release(gamma_deployed_at=stamp(T0), approval={"tip": "a" * 40, "at": stamp(T0)}))
    repo.procs = [proc(11, "python tools/release.py run --continue abc")]
    first = watch(repo, T0 + 30)
    repo.procs = None
    unread = watch(repo, T0 + 60, ack_of(first), every=1)
    assert "stopped before finishing" not in unread and "has finished" not in unread
    assert "when something starts" not in unread
    before, after = repo.look(T0 + 70), None
    repo.procs = [proc(11, "python tools/release.py run --continue abc")]
    live = repo.look(T0 + 65)
    ws.confirm(live, before)
    repo.procs = []
    after = repo.look(T0 + 80)
    assert before["continue_died"] is None
    ws.confirm(before, after)
    assert after["continue_died"] == "R2"  # seen gone once the list reads again


@pytest.mark.parametrize("where", ["current", "history"])
def test_a_replaced_release_record_is_not_posted_as_failed(records, where):
    old = release("R2", "invalid", invalid_reason="b moved to d4b4426 after the release was built")
    records.state(release("R2"))
    records.procs = [RUN]
    job = job_of(records, "release", "R2")
    now = ws.time.time()
    first = watch(records, now)
    records.state(old) if where == "current" else records.state(release("R3"), [old])
    job.end("failed", "the release is invalid")
    records.procs = []
    out = watch(records, now + 30, ack_of(first), every=1)
    assert "ended failed" not in out and "Release R2 was replaced: its branch was updated." in out


def test_an_end_is_not_lost_between_the_snapshot_and_its_journal_line(records):
    job = job_of(records, "tests", "wt-a", age=120)
    journal = job.path.with_suffix(".jsonl")
    open_lines = journal.read_text(encoding="utf-8")
    job.end("not green", "2 files timed out")
    full = journal.read_text(encoding="utf-8")
    journal.write_text(open_lines, encoding="utf-8")
    now = job.state["ended"]
    assert records.look(now + 1)["jobs"][0]["events"][-1]["event"] == "started"
    journal.write_text(full, encoding="utf-8")
    assert records.look(now + 2)["jobs"][0]["events"][-1]["event"] == "ended"
    ws._ENDED.clear()
    journal.write_text(open_lines, encoding="utf-8")
    late = records.look(now + 61)
    memory = {"seen_n": {job.path.stem: 1}, "last_look": now + 1}
    assert "finished not green" in ws.record_events(memory, late)[0][0]


def test_a_restarted_watch_does_not_announce_the_same_release_again(records):
    now = ws.time.time()
    records.state(release(state="deployed", deployed_at=stamp(now - 60)))
    going = proc(11, "python tools/release.py run --continue abc", created=now - 100)
    records.procs = [going, proc(12, "python tools/ship.py prod --confirm-prod abc", ppid=11, created=now - 90)]
    first = watch(records, now)
    assert "Work started." in first
    job = job_of(records, "release", "R2")
    job.step("prod check")
    job.state["last_progress_at"] = now + 5000  # not a step that looks stuck, which would be news
    job.save()
    records.procs = [going, proc(13, "python tools/prod_check.py", ppid=11, created=now + 10)]
    seen = []
    clock = iter(range(int(now + 15), int(now + 5000), 15))
    def tick():
        seen.append(next(clock))
        return seen[-1]
    second = ws.watch(records.main / "feed.json", records.look, 900, 15, ack_of(first), tick, lambda s: None)
    assert "Work started." not in second and "Still running." in second
    assert seen[-1] >= int(now) + 900


def test_a_different_job_after_idle_says_it_started(repo):
    repo.state(release(state="deployed", deployed_at=stamp(T0)))
    repo.procs = [proc(11, "python tools/release.py run --continue abc")]
    first = watch(repo, T0 + 30)
    repo.procs = []
    idle = watch(repo, T0 + 100, ack_of(first))
    assert "The running work has finished." in idle
    repo.procs = [proc(20, "python tools/run_tests.py", created=T0 + 200)]
    again = watch(repo, T0 + 300, ack_of(idle))
    assert "Work started." in again


READY_A = 'python tools/release.py ready a --summary "First fix"'
READY_B = 'python tools/release.py ready c --summary "Second fix."'


def test_a_second_ready_is_named_and_both_are_listed(repo):
    repo.state(release(state="deployed", deployed_at=stamp(T0)))
    repo.procs = [proc(80, READY_A, created=T0 + 60)]
    first = watch(repo, T0 + 100)
    assert first.split("\n")[1] == "Work started."
    repo.procs.append(proc(90, READY_B, created=T0 + 160))
    second = watch(repo, T0 + 200, ack_of(first))
    assert second.split("\n")[1] == "Also started: checking Second fix before it joins the release queue."
    assert "Now:** Checking before queueing: First fix. Running for 2 min." in second
    assert "Now:** Checking before queueing: Second fix. Running for 40 sec." in second
    third = watch(repo, T0 + 230, ack_of(second), every=60)  # a restart
    assert "started" not in third and "Still running." in third


def test_a_test_run_after_a_ready_is_told_once(repo):
    repo.state(release(state="deployed", deployed_at=stamp(T0)))
    repo.procs = [proc(80, READY_A)]
    first = watch(repo, T0 + 30)
    repo.procs.append(proc(20, "python tools/run_tests.py", created=T0 + 40))
    second = watch(repo, T0 + 200, ack_of(first), every=1)
    assert "Work started." not in second and "Also started" not in second
    assert second.count("Another test run is running.") == 1
    repo.procs.append(proc(90, READY_B, created=T0 + 210))  # the test run holds the work keys
    third = watch(repo, T0 + 300, ack_of(second))
    assert third.split("\n")[1] == "Also started: checking Second fix before it joins the release queue."
    repo.procs.pop(1)
    fourth = watch(repo, T0 + 400, ack_of(third))
    assert "Work started." not in fourth and "Also started" not in fourth


def test_a_ready_beside_an_open_release_is_named(repo):
    repo.procs = [RUN]
    first = watch(repo, T0 + 30)
    repo.procs = [RUN, proc(80, READY_A, created=T0 + 40), proc(90, READY_B, created=T0 + 40)]
    second = watch(repo, T0 + 60, ack_of(first))
    assert "Also started: checking First fix before" in second and "; checking Second fix before" in second
    assert second.count("Now:** Checking before queueing") == 2 and "Release R2 is" in second


def export_child(pid, ready, ppid):
    tree = rf"X:\r\local_data\ready-builds\abc1234-{ready}"
    return proc(pid, rf"python X:\w\tools\export_check.py --child {tree} X:\r base sha {tree}-tree",
                ppid=ppid, created=T0 + 90)


@pytest.mark.parametrize("between", [False, True])  # the export check's parent is the ready, or is not listed
def test_a_ready_owns_what_it_starts(repo, between):
    repo.state(release(state="deployed", deployed_at=stamp(T0)))
    readies = [proc(52592, READY_A, created=T0 + 60), proc(57844, READY_B, created=T0 + 60)]
    repo.procs = readies
    first = watch(repo, T0 + 100)
    assert "Work started." in first
    repo.procs = readies + [export_child(57868, 52592, 999 if between else 52592),
                            export_child(43548, 57844, 999 if between else 57844)]
    assert [p["owner"] for p in repo.look(T0 + 120)["procs"]] == [None, None, 52592, 57844]
    second = watch(repo, T0 + 130, ack_of(first), every=1)
    assert "started" not in second and "finished" not in second
    repo.procs = readies
    third = watch(repo, T0 + 200, ack_of(second), every=1)
    assert "started" not in third and "finished" not in third


def test_an_export_check_run_by_hand_is_work(repo):
    repo.state(release(state="deployed", deployed_at=stamp(T0)))
    repo.procs = [export_child(57868, 52592, 999)]
    assert repo.look(T0 + 100)["procs"][0]["owner"] is None
    assert "Work started." in watch(repo, T0 + 100)


class Quiet(Exception):
    pass


def posts_nothing(repo, now, ack=None):
    """Ten looks go by without a message."""
    clock, looks = iter(range(int(now), int(now) + 600, 15)), []

    def sleep(seconds):
        looks.append(seconds)
        if len(looks) == 10:
            raise Quiet

    with pytest.raises(Quiet):
        ws.watch(repo.main / "feed.json", repo.look, 900, 15, ack, lambda: next(clock), sleep)
    return True


@pytest.mark.parametrize("command", ["status", "drop b", "hold b", "waive aws --reason x", "check-ship gamma abc",
                                     "mark-shipped gamma abc", "run --dry-run", "ready --help", "run -h"])
def test_an_instant_command_is_not_work(repo, command):
    repo.state(release(state="deployed", deployed_at=stamp(T0)))
    repo.procs = [proc(90, f"python tools/release.py {command}")]
    assert repo.look(T0 + 100)["procs"] == [] and posts_nothing(repo, T0 + 100)
    repo.procs = [proc(80, READY_A)]
    first = watch(repo, T0 + 200)
    repo.procs.append(proc(90, f"python tools/release.py {command}", created=T0 + 210))
    assert posts_nothing(repo, T0 + 220, ack_of(first))


def test_every_release_command_is_sorted_into_work_or_instant():
    source = (Path(ws.__file__).parent / "release.py").read_text(encoding="utf-8")
    loop = re.search(r"for n in \(([^)]*)\):\s+sub\.add_parser\(n\)", source)[1]
    names = set(re.findall(r'sub\.add_parser\("([a-z-]+)"\)', source)) | set(re.findall(r'"([a-z-]+)"', loop))
    work = {"ready", "requeue", "run", "merge", "undo", "intent", "export-check"}
    assert names == work | ws.INSTANT, "a release.py command is new or gone: say in work_status whether it is work"


def test_a_requeue_is_a_check_before_queueing(repo):
    repo.procs = [proc(80, "python tools/release.py requeue b"), proc(81, "python tools/run_tests.py", ppid=80)]
    s = repo.look(T0 + 100)
    assert [(p["sub"], p["branch"], p["owner"]) for p in s["procs"] if p["kind"] == "release"] == [("ready", "b", None)]
    assert [t["owner"] for t in s["tests"]] == [80]


def test_a_launcher_and_its_child_are_one_program(repo):
    repo.procs = [proc(79, r'"X:\venv\python.exe" tools/release.py merge'),
                  proc(80, r'"X:\base\python.exe" tools/release.py merge', ppid=79)]
    assert [p["pid"] for p in repo.look(T0 + 100)["procs"]] == [80]
    twice = {"release": None, "procs": [{"kind": "release", "sub": "merge", "pid": n, "created": T0} for n in (1, 2)]}
    keys = [f"release:{n}:{int(T0)}" for n in (1, 2)]
    assert ws.start_line(twice, keys, ["x"]) == "Also started: merging the next release."


@pytest.mark.parametrize("record", [False, True])
def test_a_lone_ready_beside_a_release_is_listed(records, record):
    records.state(release())
    records.procs = [RUN, proc(80, READY_A)]
    want = "Now:** Checking before queueing: First fix. Running for "
    assert want in ws.render(records.look(T0 + 100))  # open
    records.state(release(state="deployed", deployed_at=stamp(T0)))  # the next one is just starting
    if record:
        job_of(records, "release", "b")
    assert ws.render(records.look(T0 + 100)).count(want) == 1


def ready_job(records, **state):
    return job_of(records, "ready", "b", branch="b", summary="First fix", **state)


def ready_proc(job):
    return proc(job.state["pid"], READY_A, created=job.state["started"] - 3)


@pytest.mark.parametrize("verdict,detail,want", [
    ("green", "", "Queued: First fix"),
    ("failed", "the checks fail on a clean export.", "First fix did not get into the release queue: the checks fail "
     "on a clean export."),
    ("interrupted", "", "First fix did not get into the release queue: it was stopped by hand."),
])
def test_a_recorded_ready_tells_its_end_once(records, verdict, detail, want):
    job = ready_job(records)
    job.step("checks on a clean export")
    records.procs = [ready_proc(job)]
    now = ws.time.time()
    first = watch(records, now)
    assert first.count("Now:**") == 1 and "Step: checks on a clean export, " in first and "Also started" not in first
    job.end(verdict, detail)
    records.procs = []
    out = watch(records, now + 30, ack_of(first), every=1)
    assert out.split("\n")[1] == want and out.count(want) == 1
    assert "did not pass, or were stopped" not in out and "running work has finished" not in out
    assert posts_nothing(records, now + 200, ack_of(out))  # a restart


def test_a_killed_ready_says_it_stopped(records):
    job = ready_job(records)
    records.procs = [ready_proc(job)]
    now = ws.time.time()
    first = watch(records, now)
    job.state["proc_start"] = "gone"
    job.save()
    records.procs = []
    out = watch(records, now + 30, ack_of(first), every=60)
    assert "The check before queueing First fix stopped before finishing" in out
    assert "A check before queueing stopped before finishing**" in out and "test run" not in out.split("\n")[1]
    assert "did not pass" not in out and "running work has finished" not in out
    assert posts_nothing(records, now + 200, ack_of(out))  # a restart


def test_a_ready_seen_first_by_its_record_is_one_piece_of_work(records):
    job = ready_job(records)
    now = ws.time.time()
    records.procs = []
    first = watch(records, now)
    assert "Work started." in first and "First fix. Running for " in first
    records.procs = [ready_proc(job)]
    second = watch(records, now + 30, ack_of(first), every=1)
    assert "started" not in second and second.count("Now:**") == 1


STAMP = "20261228-165922"
BEGAN = ws.time.mktime(ws.time.strptime(STAMP, "%Y%m%d-%H%M%S"))
STALL = "STALLED: step 'ingest_tests' has run 120s, over its 120s budget.\n"
SLOW = "::step ingest_tests start\n"
ENDED = "::step ingest_tests end ok\n::step cdk_diff start\n"


class Deploy:
    def __init__(self, repo):
        self.repo = repo
        self.logs = repo.main / "local_data" / "deploy-logs"
        self.log = self.logs / f"gamma-aaaaaaa-{STAMP}.log"
        repo.state(release(state="deployed", deployed_at=stamp(T0)))

    def process(self, pid, since):
        self.repo.write(self.repo.common / "slay-my-stats-deploy.lock", json.dumps(
            {"what": "gamma deploy", "commit": "a" * 40, "since": since, "pid": pid}))
        self.repo.procs = [proc(pid, "python tools/deploy.py gamma", created=since)]

    def says(self, text):
        self.repo.write(self.log, text, BEGAN + 600)

    def alert(self, log, step="ingest_tests"):
        self.repo.write(self.logs / "ALERT", f"2026-12-28T17:01:41 STALLED gamma step={step} elapsed=120s "
                        f"budget=120s log={log}\n")


def test_a_stall_counts_only_while_its_step_has_not_ended(repo):
    deploy = Deploy(repo)
    deploy.process(50, BEGAN + 500)
    stalled = lambda: repo.look(BEGAN + 600)["deploy"]["stalled"]
    deploy.says(SLOW + STALL)
    deploy.alert(deploy.log)
    assert stalled() == [["ingest_tests", 1]]
    deploy.says(SLOW + STALL + ENDED)
    assert stalled() == [] and ws.judge(repo.look(BEGAN + 600))["state"] != "STUCK?"
    deploy.says(SLOW)  # only the ALERT file says it
    assert stalled() == [["ingest_tests", 1]]
    deploy.says(SLOW + ENDED)
    assert stalled() == []
    deploy.says(SLOW)
    deploy.alert(deploy.logs / "gamma-aaaaaaa-20261228-010101.log")
    assert stalled() == []


def test_a_stall_is_told_once_and_so_is_its_end(repo):
    deploy = Deploy(repo)
    deploy.process(50, BEGAN)
    deploy.says(SLOW + STALL)
    first = watch(repo, BEGAN + 200)
    assert first.count("Looks stuck") == 1
    repo.procs = []  # between two deploy.py processes no lock is held
    gap = watch(repo, BEGAN + 1200, ack_of(first), every=1)
    deploy.process(51, BEGAN + 1210)
    again = watch(repo, BEGAN + 1230, ack_of(gap), every=1)
    assert "Looks stuck" not in gap + again
    deploy.says(SLOW + STALL + ENDED)
    done = watch(repo, BEGAN + 1300, ack_of(again), every=1)
    assert done.count("The slow step finished: ingest tests.") == 1 and "STUCK?" not in done
    later = watch(repo, BEGAN + 1400, ack_of(done), every=1)
    assert "slow step" not in later and "Looks stuck" not in later


def test_a_slow_step_is_told_finished_after_the_deploy_is_over(repo):
    deploy = Deploy(repo)
    deploy.process(50, BEGAN)
    deploy.says(SLOW + STALL)
    first = watch(repo, BEGAN + 200)
    deploy.says(SLOW + STALL + ENDED)
    repo.procs = []
    assert "The slow step finished: ingest tests." in watch(repo, BEGAN + 300, ack_of(first), every=1)


def test_a_deploy_started_when_its_log_did(repo):
    deploy = Deploy(repo)
    deploy.says(SLOW)
    deploy.process(51, BEGAN + 599)  # a later process took the lock a moment ago
    s = repo.look(BEGAN + 600)
    assert s["deploy"]["since"] == BEGAN and "deploy has run 10 min" in ws.render(s)
    deploy.process(52, BEGAN + 700)  # it has not written to the log yet; ship.py has been running all along
    repo.procs.append(proc(40, "python tools/ship.py gamma", created=BEGAN - 1))
    assert repo.look(BEGAN + 701)["deploy"]["since"] == BEGAN


def test_a_saved_schema_8_stall_string_starts_cleanly_once(repo):
    deploy = Deploy(repo)
    deploy.process(50, BEGAN)
    deploy.says(SLOW + STALL)
    first = watch(repo, BEGAN + 200)
    saved = json.loads((repo.main / "feed.json").read_text())
    saved["schema"], saved["last"]["deploy"]["stalled"] = 8, "ingest_tests"
    repo.write(repo.main / "feed.json", json.dumps(saved))
    out = watch(repo, BEGAN + 1200, ack_of(first), every=1)
    assert "broken" not in out and "Looks stuck" not in out
    assert json.loads((repo.main / "feed.json").read_text())["schema"] == ws.SCHEMA
    assert "broken" not in watch(repo, BEGAN + 1300, ack_of(out), every=1)


def test_a_look_that_raises_value_error_is_dropped(repo):
    cur = repo.look(T0 + 60)
    cur["jobs"] = []
    bad = {**cur, "deploy": {"stage": "gamma", "sha7": "a", "since": 1, "failed": False, "stalled": "x", "steps": []}}
    ws.compare({"last": bad}, cur)


FAILED_END = SLOW + STALL + "::step ingest_tests end failed\n"


def test_a_slow_step_that_fails_between_looks_is_told_once(repo):
    deploy = Deploy(repo)
    deploy.process(50, BEGAN)
    deploy.says(SLOW + STALL)
    first = watch(repo, BEGAN + 200)
    deploy.says(FAILED_END)
    repo.procs = []
    out = watch(repo, BEGAN + 700, ack_of(first), every=1)
    assert out.count("Failed: The gamma deploy failed.") == 1
    assert posts_nothing(repo, BEGAN + 800, ack_of(out))


@pytest.mark.parametrize("post,said", [
    ("Failed: the undo test, at step ingest_tests.", []),
    ("The release run R2 ended failed: the deploy.", []),
    ("A test run stopped.", ["Failed: The gamma deploy failed."]),
])
def test_a_deploy_failure_another_post_tells_is_not_told_twice(repo, post, said):
    deploy = Deploy(repo)
    deploy.says(FAILED_END)
    memory = {"stalls": {"k": {"log": str(deploy.log), "step": "ingest_tests", "ends": 0, "done": False}}}
    assert ws.follow_stalls(memory, repo.look(BEGAN + 700), [post]) == said
    assert memory["stalls"]["k"]["done"]


def test_a_stall_whose_log_went_quiet_is_not_read_again(repo, monkeypatch):
    deploy = Deploy(repo)
    deploy.says(SLOW + STALL)
    cur = repo.look(BEGAN + 600 + ws.STALL_KEPT_S + 1)
    memory = {"stalls": {"k": {"log": str(deploy.log), "step": "ingest_tests", "ends": 0, "done": False}}}
    monkeypatch.setattr(ws, "read_text", lambda path: pytest.fail("read again"))
    assert ws.follow_stalls(memory, cur, []) == [] and memory["stalls"]["k"]["done"]


def test_a_dead_ready_with_a_newer_one_is_not_reported(records):
    old = ready_job(records, age=300, proc_start="gone")
    for suffix in (".json", ".jsonl"):  # both are this process: free the name for the newer one
        old.path.with_suffix(suffix).rename(old.path.with_name("ready-1-1" + suffix))
    ready_job(records)
    now = ws.time.time()
    first, second = records.look(now), records.look(now + 15)
    ws.confirm(first, second)
    assert not second["gone_confirmed"]


def test_a_ready_killed_after_it_queued_is_told_as_queued(records):
    job = ready_job(records)
    records.procs = [ready_proc(job)]
    now = ws.time.time()
    first = watch(records, now)
    job.state["proc_start"] = "gone"
    job.save()
    records.state(release(state="deployed", deployed_at=stamp(T0)),
                  entries={"b": {"summary": "First fix", "state": "ready", "ready_at": stamp(now + 5)}})
    records.procs = []
    out = watch(records, now + 30, ack_of(first), every=60)
    assert out.count("Queued: First fix") == 1 and "stopped before finishing" not in out
    assert posts_nothing(records, now + 200, ack_of(out))


def test_a_killed_ready_run_again_is_queued_once(records):
    dead = ready_job(records, age=300)
    records.procs = [ready_proc(dead)]
    now = ws.time.time()
    first = watch(records, now)
    for suffix in (".jsonl", ".json"):  # both are this process: free the name for the newer one
        dead.path.with_suffix(suffix).rename(dead.path.with_name("ready-1-1" + suffix))
    dead.path = dead.path.with_name("ready-1-1.json")
    dead.state["proc_start"] = "gone"
    dead.save()
    job = ready_job(records)
    records.procs = [ready_proc(job)]
    second = watch(records, now + 30, ack_of(first), every=60)
    job.end("green")
    records.state(release(state="deployed", deployed_at=stamp(T0)),
                  entries={"b": {"summary": "First fix", "state": "ready", "ready_at": stamp(now + 40)}})
    records.procs = []
    third = watch(records, now + 60, ack_of(second), every=60)
    assert third.count("Queued: First fix") == 1
    assert "stopped before finishing" not in second + third
    assert posts_nothing(records, now + 200, ack_of(third))


def test_a_step_without_its_start_time_still_renders(repo):
    repo.procs = [proc(60, "python tools/release.py ready b")]
    s = repo.look(T0 + 60)
    s["procs"][0].update(step="checks", step_started=None)
    assert "Step: checks." in ws.render(s)
