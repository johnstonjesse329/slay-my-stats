"""Tests for tools/progress.py."""
import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import progress  # noqa: E402

TOOLS = Path(__file__).resolve().parent


@pytest.fixture(autouse=True)
def folder(tmp_path, monkeypatch):
    d = tmp_path / "progress"
    monkeypatch.setenv(progress.DIR_VAR, str(d))
    return d


def snap(job):
    return json.loads(job.path.read_text(encoding="utf-8"))


def journal(job):
    return [json.loads(x) for x in job.path.with_suffix(".jsonl").read_text(encoding="utf-8").splitlines()]


def test_snapshot_journal_and_history(folder):
    job = progress.start("tests", "wt", total=3, parent="r1", note="x")
    assert job.path.parent == folder and job.path.name.startswith(f"tests-{os.getpid()}-")
    s = snap(job)
    assert (s["pid"], s["parent"], s["note"], s["total"]) == (os.getpid(), "r1", "x", 3)
    assert s["proc_start"] == progress.proc_start(os.getpid()) and s["worktree"] == str(progress.REPO)
    job.waiting("someone (pid 1)")
    before = snap(job)
    assert before["waiting_on"] == "someone (pid 1)" and before["last_progress_at"] == s["last_progress_at"]
    time.sleep(0.02)
    job.resumed()
    job.plan(3, 12.0)
    job.step("tests", 1, 2)
    job.count(1)
    job.count(1, ["a", "b"])
    job.count(1, list("cdefg"))
    s = snap(job)
    assert (s["done"], s["failed"], s["failures"]) == (3, 7, ["a", "b", "c", "d", "e"])
    assert s["waited_s"] > 0 and s["waiting_since"] is None and (s["step_n"], s["step_of"]) == (1, 2)
    job.end("green", "fine")
    job.end("not green")   # only the first end counts
    s = snap(job)
    assert s["verdict"] == "green" and s["ended"] and "tests" in s["steps"]
    events = journal(job)
    assert [e["event"] for e in events] == ["started", "waiting", "resumed", "step", "first failure", "ended"]
    assert [e["n"] for e in events] == list(range(1, 7))
    [row] = [json.loads(x) for x in (folder / "history.jsonl").read_text(encoding="utf-8").splitlines()]
    assert (row["kind"], row["name"], row["verdict"], row["total"]) == ("tests", "wt", "green", 3)
    assert "tests" in row["steps"] and row["waited_s"] == s["waited_s"] and row["expected_s"] == 12.0
    assert list(folder.glob("*.tmp")) == []


def test_a_wait_is_left_out_of_the_step_times(folder, monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(progress.time, "time", lambda: now[0])
    job = progress.start("tests", "wt")

    def at(seconds, call, *args):
        now[0] = 1000.0 + seconds
        call(*args)

    at(0, job.step, "preflight")
    at(10, job.waiting, "a release")
    at(40, job.step, "tests")   # the wait runs on into the next step
    at(100, job.resumed)
    at(150, job.waiting, "a release")
    at(170, job.resumed)
    at(200, job.end, "green")
    assert snap(job)["steps"] == {"preflight": 10, "tests": 80}


def test_a_busy_file_is_retried(monkeypatch, capsys):
    job = progress.start("tests", "wt")
    real, left = os.replace, [3]

    def busy(a, b):
        if left[0]:
            left[0] -= 1
            raise PermissionError("in use")
        real(a, b)

    monkeypatch.setattr(progress.os, "replace", busy)
    job.step("x")
    assert snap(job)["step"] == "x" and capsys.readouterr().err == ""


def test_a_file_that_stays_busy_warns_once_and_leaves_no_temp(folder, monkeypatch, capsys):
    job = progress.start("tests", "wt")

    def busy(a, b):
        raise PermissionError("in use")

    monkeypatch.setattr(progress.os, "replace", busy)
    started = time.monotonic()
    job.count(1)
    job.count(1)
    job.end("green")
    assert time.monotonic() - started < 6
    assert capsys.readouterr().err.count("progress was not recorded") == 1
    assert list(folder.glob("*.tmp")) == []


def test_an_unwritable_folder_never_raises(tmp_path, monkeypatch, capsys):
    (tmp_path / "file").write_text("x")
    monkeypatch.setenv(progress.DIR_VAR, str(tmp_path / "file" / "sub"))
    job = progress.start("tests", "wt")
    job.plan(1, 1.0)
    job.step("a")
    job.count(1, ["x"])
    job.waiting("y")
    job.resumed()
    job.end("green")
    progress.close_for(os.getpid(), "x")
    assert job.path is None and capsys.readouterr().err.count("WARNING") == 1


def test_counts_from_many_threads(folder):
    job = progress.start("tests", "wt")
    threads = [threading.Thread(target=lambda: [job.count(1, ["f"]) for _ in range(25)]) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert (snap(job)["done"], snap(job)["failed"]) == (200, 200)
    assert [e["event"] for e in journal(job)] == ["started", "first failure"]
    assert list(folder.glob("*.tmp")) == []


def test_close_for_ends_the_killed_job(folder):
    job = progress.start("tests", "wt")
    progress.close_for(os.getpid() + 1_000_000, "nobody")
    assert snap(job)["ended"] is None
    progress.close_for(os.getppid(), "killed on purpose")   # a venv launcher's pid is the record's parent
    s = snap(job)
    assert (s["verdict"], s["detail"]) == ("replaced", "killed on purpose")
    assert [e["n"] for e in journal(job)] == [1, 2]
    assert "replaced" in (folder / "history.jsonl").read_text(encoding="utf-8")


def test_start_sweeps_old_ended_and_dead_jobs(folder):
    old = time.time() - progress.KEEP_S - 60

    def make(name, **change):
        job = progress.start("tests", name)
        path = folder / f"tests-{len(name)}{len(change)}-{name}.json"
        path.write_text(json.dumps({**job.state, **change}), encoding="utf-8")
        path.with_suffix(".jsonl").write_text("{}\n")
        job.path.unlink()
        job.path.with_suffix(".jsonl").unlink()
        return path

    ended = make("ended", ended=old)
    dead = make("dead", proc_start="0.0")
    alive = make("alive")
    recent = make("recent", ended=time.time())
    for p in (ended, dead, alive):
        os.utime(p, (old, old))
    progress.start("tests", "next")
    assert not ended.exists() and not dead.exists() and not ended.with_suffix(".jsonl").exists()
    assert alive.exists() and recent.exists()


def test_a_dead_process_has_no_start_time():
    proc = subprocess.Popen([sys.executable, "-c", ""])
    proc.wait()
    assert progress.proc_start(proc.pid) is None


def test_folder_is_shared_by_worktrees(tmp_path, monkeypatch):
    monkeypatch.delenv(progress.DIR_VAR)
    main, linked = tmp_path / "main", tmp_path / "linked"
    gitdir = main / ".git" / "worktrees" / "linked"
    gitdir.mkdir(parents=True)
    linked.mkdir()
    (gitdir / "commondir").write_text("../..")
    (gitdir / "HEAD").write_text("ref: refs/heads/claude/x\n")
    (linked / ".git").write_text(f"gitdir: {gitdir}\n")
    assert progress.folder_for(linked) == progress.folder_for(main) == (main / ".git" / "progress").resolve()
    assert progress.branch_of(linked) == "claude/x"


def test_long_running_tools_record_progress():
    """Every tool among these that can run over a minute leaves a record of it. deploy.py keeps its own: ::step
    lines and deploy-timings.jsonl."""
    for name in ("run_tests.py", "release_run.py"):
        source = (TOOLS / name).read_text(encoding="utf-8")
        assert "progress.start(" in source and ".end(" in source, name
    deploy = (TOOLS / "deploy.py").read_text(encoding="utf-8")
    assert "::step" in deploy and "deploy-timings.jsonl" in deploy


def test_count_gives_up_quickly(folder, monkeypatch):
    job = progress.start("tests", "wt")
    budgets = []
    monkeypatch.setattr(job, "save", lambda budget=progress.RETRY_S: budgets.append(budget))
    job.count(1)
    assert budgets == [0.02]


def test_sweep_leaves_foreign_files_and_trims_history(folder):
    folder.mkdir(parents=True)
    old = time.time() - progress.KEEP_S - 100
    names = ("feed.json", "feed.json.tmp", "a-b-c.json", "tests-1-2.json", "tests-1-3.json")
    for name in names:
        path = folder / name
        path.write_text("{}" if name != "tests-1-3.json" else '{"schema": 1, "ended": 1}', encoding="utf-8")
        os.utime(path, (old, old))
    (folder / "history.jsonl").write_text("".join(f'{{"n": {i}}}\n' for i in range(700)), encoding="utf-8")
    progress.sweep(folder)
    assert sorted(p.name for p in folder.iterdir()) == ["a-b-c.json", "feed.json", "feed.json.tmp", "history.jsonl",
                                                        "tests-1-2.json"]
    rows = (folder / "history.jsonl").read_text(encoding="utf-8").splitlines()
    assert len(rows) == progress.HISTORY_ROWS and rows[-1] == '{"n": 699}'


def test_not_green_reason_names_what_was_wrong():
    import run_tests
    reason = run_tests.not_green_reason(0, 2, 1, True, 3)
    assert all(x in reason for x in ("2 test files", "1 timed out or not run", "left behind", "residue"))


@pytest.mark.parametrize("alive", [True, False])
def test_only_a_suite_that_was_alive_is_recorded_as_replaced(monkeypatch, alive):
    import release_run
    closed = []
    monkeypatch.setattr(release_run.progress, "close_for", lambda *a: closed.append(a))
    monkeypatch.setattr(release_run, "proc_start", lambda pid: "1" if alive else None)
    handle = type("H", (), {"pid": 5, "kill": lambda self: None})()
    runner = type("R", (), {"repo": ".", "rel": lambda self: None})()
    cls = next(c for c in vars(release_run).values() if isinstance(c, type) and "stop_tests" in vars(c))
    cls.stop_tests(runner, (handle, None))
    assert bool(closed) is alive
