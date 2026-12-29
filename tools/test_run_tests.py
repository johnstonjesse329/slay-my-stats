"""Tests for tools/run_tests.py using a tiny fake test tree."""
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
RUNNER = REPO / "tools" / "run_tests.py"

PASS = "def test_ok():\n    assert True\n"
FAIL = "def test_bad():\n    assert 1 == 2, 'boom 5'\n"


_spec = importlib.util.spec_from_file_location("run_tests_under_test", RUNNER)
rt = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(rt)


@pytest.fixture()
def tree():
    # under the runner a child's temp dir is already inside its per-run folder; run by hand, keep it on the repo drive
    if os.environ.get("RUN_TESTS_CHILD"):
        base = tempfile.gettempdir()
    else:
        (REPO / "local_data").mkdir(exist_ok=True)
        base = REPO / "local_data"
    with tempfile.TemporaryDirectory(dir=base, prefix="fake_") as d:
        root = Path(d)
        (root / "infra" / "tests").mkdir(parents=True)
        (root / "tools").mkdir()
        # a repo of its own, so the nested runner's git checks work even under an outer runner's ceiling
        subprocess.run(["git", "init", "-q", str(root)], capture_output=True, env=_clean_env())
        yield root


_OUTER_VARS = ("GIT_CEILING_DIRECTORIES", "TMP", "TEMP", "TMPDIR", "PYTHONPYCACHEPREFIX", "RUN_TESTS_CHILD",
               "OMP_NUM_THREADS", "MKL_NUM_THREADS", "OPENBLAS_NUM_THREADS", "NUMEXPR_NUM_THREADS",
               "VECLIB_MAXIMUM_THREADS")


def _clean_env(extra=None):
    """os.environ minus what an outer runner sets for its children, so a nested runner starts from scratch."""
    env = {k: v for k, v in os.environ.items()
           if k not in _OUTER_VARS and not k.startswith(("SMST_", "PYTEST_"))}
    env.update(extra or {})
    return env


def records(folder):
    return [json.loads(p.read_text(encoding="utf-8")) for p in Path(folder).glob("tests-*.json")]


def as_this_repo(tree, tmp_path, monkeypatch):
    """main() run in process with the fake tree as "this repo", the only kind of run that records progress."""
    folder = tmp_path / "progress"
    monkeypatch.setenv("SMS_PROGRESS_DIR", str(folder))
    monkeypatch.delenv("RUN_TESTS_LOCK_HELD", raising=False)
    monkeypatch.delenv("GIT_CEILING_DIRECTORIES", raising=False)
    monkeypatch.setattr(rt, "REPO", tree.resolve())
    return folder, ["--root", str(tree), "--baseline", str(tree / "baseline.json"), "--workers", "2", "--all"]


def test_progress_counts_new_failures_only(tree, tmp_path, monkeypatch):
    folder, args = as_this_repo(tree, tmp_path, monkeypatch)
    monkeypatch.setenv("SMS_PROGRESS_PARENT", "r7")
    add(tree, "test_a.py", PASS)
    add(tree, "test_b.py", FAIL)
    assert rt.main(args) == 1
    [r] = records(folder)
    assert (r["done"], r["total"], r["failed"], r["verdict"], r["parent"]) == (2, 2, 1, "not green", "r7")
    assert r["failures"][0].endswith("::test_bad") and r["waiting_since"] is None and r["waited_s"] == 0
    journal = next(folder.glob("tests-*.jsonl")).read_text(encoding="utf-8")
    assert '"waiting"' not in journal and '"first failure"' in journal
    for f in folder.glob("tests-*"):
        f.unlink()
    assert rt.main([*args, "--update-baseline"]) == 0
    for f in folder.glob("tests-*"):
        f.unlink()
    assert rt.main(args) == 0
    [r] = records(folder)
    assert (r["done"], r["failed"], r["verdict"]) == (2, 0, "green")


def test_progress_records_the_wait_for_a_turn(tree, tmp_path, monkeypatch):
    folder, args = as_this_repo(tree, tmp_path, monkeypatch)
    add(tree, "test_a.py", PASS)
    locks = rt.run_lock.lock_dir(tree)
    locks.mkdir(parents=True)
    other = rt.run_lock._Lock(locks / "main.lock")
    assert other.try_take()
    other.write({"folder": "elsewhere", "pid": os.getppid()})
    try:
        assert rt.main([*args, "--max-wait", "0.2"]) == 2
    finally:
        other.drop()
    [r] = records(folder)
    assert r["verdict"] == "stopped" and r["waited_s"] > 0
    journal = next(folder.glob("tests-*.jsonl")).read_text(encoding="utf-8")
    assert f"elsewhere (pid {os.getppid()})" in journal


def test_child_and_foreign_root_runs_record_nothing(tree, tmp_path, monkeypatch):
    folder, args = as_this_repo(tree, tmp_path, monkeypatch)
    add(tree, "test_a.py", PASS)
    monkeypatch.setenv("RUN_TESTS_LOCK_HELD", "1")
    assert rt.main(args) == 0
    monkeypatch.delenv("RUN_TESTS_LOCK_HELD")
    assert rt.main([*args, "--lock-dir", str(tmp_path / "locks")]) == 0
    assert rt.main([*args, "--calibrate", str(tree / "infra" / "tests" / "test_a.py"),
                    "--timings", str(tmp_path / "t.json")]) == 0
    monkeypatch.setattr(rt, "REPO", REPO)
    assert rt.main(args) == 0
    assert records(folder) == []


def add(root, name, body):
    p = root / "infra" / "tests" / name
    p.write_text(body, encoding="utf-8")
    return p


def run(root, *args, baseline=None, env=None):
    bl = baseline or (root / "baseline.json")
    cmd = [sys.executable, str(RUNNER), "--root", str(root), "--baseline", str(bl),
           "--workers", "4", *args]
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=60,
                       env=_clean_env(env))
    return r.returncode, r.stdout + r.stderr


def test_pass_and_fail(tree):
    add(tree, "test_a.py", PASS)
    rc, out = run(tree)
    assert rc == 0 and "OK" in out and "collected=1 passed=1" in out
    add(tree, "test_b.py", FAIL)
    rc, out = run(tree)
    assert rc == 1 and "NEW FAILURE" in out


def test_known_and_changed_reason(tree):
    add(tree, "test_b.py", FAIL)
    bl = tree / "baseline.json"
    rc, out = run(tree, "--update-baseline", baseline=bl)
    assert rc == 0
    data = json.loads(bl.read_text())
    assert len(data) == 1
    rc, out = run(tree, baseline=bl)
    assert rc == 0 and "1 known failure" in out
    add(tree, "test_b.py", FAIL.replace("boom 5", "different problem"))
    rc, out = run(tree, baseline=bl)
    assert rc == 1 and "NEW FAILURE" in out and "baseline had" in out
    add(tree, "test_b.py", PASS.replace("test_ok", "test_bad"))
    rc, out = run(tree, baseline=bl)
    assert rc == 0 and "STALE" in out


def test_reasons_list_and_update_adds(tree):
    add(tree, "test_b.py", FAIL)
    bl = tree / "baseline.json"
    assert run(tree, "--update-baseline", baseline=bl)[0] == 0
    key, entry = next(iter(json.loads(bl.read_text()).items()))
    first = entry["reason"]
    # known with either reason
    bl.write_text(json.dumps({key: {"reason": "other", "reasons": [first]}}))
    rc, out = run(tree, baseline=bl)
    assert rc == 0 and "1 known failure" in out
    bl.write_text(json.dumps({key: {"reasons": [first, "other"]}}))
    assert run(tree, baseline=bl)[0] == 0
    # a third reason is new
    add(tree, "test_b.py", FAIL.replace("boom 5", "third problem"))
    rc, out = run(tree, baseline=bl)
    assert rc == 1 and "NEW FAILURE" in out
    # update adds it, keeping the old ones, and says so
    rc, out = run(tree, "--update-baseline", baseline=bl)
    assert rc == 0 and "added new reason" in out
    got = json.loads(bl.read_text())[key]
    assert got["reasons"] == [first, "other", "AssertionError: third problem"]
    assert run(tree, baseline=bl)[0] == 0


def test_collection_error_and_empty(tree):
    add(tree, "test_c.py", "import no_such_module_xyz\n")
    rc, out = run(tree)
    assert rc == 1 and "COLLECT ERROR" in out and "NEW FAILURE" in out
    (tree / "infra" / "tests" / "test_c.py").unlink()
    add(tree, "test_e.py", "x = 1\n")
    rc, out = run(tree)
    assert rc == 1 and "EMPTY" in out


def test_kill_tree_kills_the_grandchild(tmp_path):
    """The kill a timed-out file gets, applied once the grandchild has said it is up."""
    pidfile = tmp_path / "pid.txt"
    grandchild = ("import os, sys, time\n"
                  "open(sys.argv[1] + '.tmp', 'w').write(str(os.getpid()))\n"
                  "os.replace(sys.argv[1] + '.tmp', sys.argv[1])\n"
                  "time.sleep(120)\n")
    child = ("import subprocess, sys, time\n"
             "subprocess.Popen([sys.executable, '-c', sys.argv[1], sys.argv[2]])\n"
             "time.sleep(120)\n")
    kw = {"start_new_session": True} if os.name != "nt" else {}
    proc = subprocess.Popen([sys.executable, "-c", child, grandchild, str(pidfile)], stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL, **kw)
    try:
        end = time.monotonic() + 45
        while not pidfile.exists() and time.monotonic() < end:
            time.sleep(0.05)
        assert pidfile.exists(), "the grandchild never started"
        pid = int(pidfile.read_text())
        assert rt.pid_alive(pid)
    finally:
        rt.kill_tree(proc)
        proc.wait()
    end = time.monotonic() + 10
    while rt.pid_alive(pid) and time.monotonic() < end:
        time.sleep(0.05)
    assert not rt.pid_alive(pid)


def test_the_timeout_handler_kills_a_live_grandchild(tree, tmp_path, monkeypatch):
    """run_file's own handler: the cap "expires" only once the grandchild is known to be running."""
    pidfile = tmp_path / "pid.txt"
    path = add(tree, "test_t.py",
               "import os, subprocess, sys, time\n"
               "def test_hang():\n"
               "    p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(120)'])\n"
               f"    open({str(pidfile) + '.tmp'!r}, 'w').write(str(p.pid))\n"
               f"    os.replace({str(pidfile) + '.tmp'!r}, {str(pidfile)!r})\n"
               "    time.sleep(120)\n")
    real_spawn = rt.spawn

    def spawn(cmd, **kw):
        proc = real_spawn(cmd, **kw)
        real_wait = proc.wait

        def wait(timeout=None):
            if timeout is None:
                return real_wait()
            end = time.monotonic() + 45
            while not pidfile.exists() and time.monotonic() < end and proc.poll() is None:
                time.sleep(0.05)
            proc.wait = real_wait
            raise subprocess.TimeoutExpired(cmd, timeout)

        proc.wait = wait
        return proc

    monkeypatch.setattr(rt, "spawn", spawn)
    rt._STOP.clear()
    out = rt.run_file(path, tree, tmp_path, 0, 100, time.monotonic() + 100)
    assert out["status"] == "TIMEOUT" and pidfile.exists(), out
    pid = int(pidfile.read_text())
    end = time.monotonic() + 10
    while rt.pid_alive(pid) and time.monotonic() < end:
        time.sleep(0.05)
    assert not rt.pid_alive(pid)


def test_a_file_over_its_cap_is_a_timeout(tree):
    add(tree, "test_t.py", "import time\ndef test_hang():\n    time.sleep(120)\n")
    rc, out = run(tree, "--cap", "1")
    assert rc == 1 and "TIMEOUT: infra/tests/test_t.py" in out


def test_deadline_marks_not_run(tree):
    add(tree, "test_s1.py", "import time\ndef test_s():\n    time.sleep(60)\n")
    add(tree, "test_s2.py", PASS)
    cmd = [sys.executable, str(RUNNER), "--root", str(tree), "--baseline", str(tree / "b.json"),
           "--workers", "1", "--deadline", "3", "--cap", "100"]
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=60, env=_clean_env())
    out = r.stdout + r.stderr
    assert r.returncode == 1 and "TIMEOUT" in out and "NOT RUN" in out
    assert "NOT RUN: infra/tests/test_s2.py" in out and "TIMEOUT: infra/tests/test_s1.py" in out


def test_update_baseline_refused_when_filtered(tree):
    p = add(tree, "test_a.py", PASS)
    rc, out = run(tree, "--update-baseline", "--files", str(p))
    assert rc == 2 and "REFUSED" in out
    assert not (tree / "baseline.json").exists()


def sharded_tree(root):
    body = "\n".join(
        f"class Test{c}:\n" + "".join(f"    def test_{i}(self):\n        assert True\n" for i in range(n))
        for c, n in (("A", 3), ("B", 3), ("C", 3))) + "\ndef test_mod():\n    assert True\n"
    add(root, "test_slow.py", body)
    add(root, "test_fast.py", PASS)
    t = root / "timings.json"
    t.write_text(json.dumps({"infra/tests/test_slow.py": 40}))
    return t


def test_sharding_splits_by_class_and_merges(tree):
    t = sharded_tree(tree)
    rc, whole = run(tree, "--timings", str(tree / "none.json"))
    rc2, out = run(tree, "--timings", str(t), "--shard-target", "15")
    assert rc == 0 and rc2 == 0
    row = [l for l in out.splitlines() if "test_slow.py" in l][0]
    assert "(3 shards)" in row
    assert "collected=11 passed=11" in out and "collected=11 passed=11" in whole
    assert "shards" not in [l for l in out.splitlines() if "test_fast" in l][0]


def test_big_class_is_split_across_shards(tree):
    t = tree / "timings.json"
    t.write_text(json.dumps({"infra/tests/test_slow.py": 40}))
    ok = "    def test_{i}(self):\n        assert True\n"
    body = ("import unittest\nCOUNT = []\n"
            "class TestBig(unittest.TestCase):\n"
            "    @classmethod\n    def setUpClass(cls):\n        COUNT.append(1)\n"
            + "".join(ok.format(i=i) for i in range(12)))
    add(tree, "test_slow.py", body)
    rc, whole = run(tree, "--timings", str(tree / "none.json"))
    rc2, out = run(tree, "--timings", str(t), "--shard-target", "14")
    row = [l for l in out.splitlines() if "test_slow.py" in l][0]
    assert rc == 0 and rc2 == 0 and "(3 shards)" in row
    assert "collected=12 passed=12" in out and "collected=12 passed=12" in whole


def test_update_baseline_refused_on_collection_error(tree):
    add(tree, "test_c.py", "import no_such_module_xyz\n")
    bl = tree / "baseline.json"
    rc, out = run(tree, "--update-baseline", baseline=bl)
    assert rc == 2 and "REFUSED" in out and "test_c.py" in out
    assert not bl.exists()


def test_baselined_collection_error_does_not_pass(tree):
    add(tree, "test_c.py", "import no_such_module_xyz\n")
    bl = tree / "baseline.json"
    rc, out = run(tree, baseline=bl)
    key, reason = [l for l in out.splitlines() if l.startswith("NEW FAILURE")][0][len("NEW FAILURE "):].split(": ", 1)
    bl.write_text(json.dumps({key: {"reason": reason}}))
    rc, out = run(tree, baseline=bl)
    assert rc == 1 and "NEW FAILURE" in out


def test_update_timings_and_expected_empty(tree):
    sharded_tree(tree)
    add(tree, "test_script.py", "x = 1\n")
    t = tree / "t.json"
    t.write_text("{}")
    rc, out = run(tree, "--update-timings", "--timings", str(t))
    assert rc == 1 and "EMPTY" in out  # unlisted empty file is still a failure
    (tree / "infra" / "tests" / "test_script.py").unlink()
    (tree / "tools" / "test_roster.py").write_text("x = 1\n")  # listed in EXPECTED_EMPTY
    rc, out = run(tree, "--update-timings", "--timings", str(t))
    assert rc == 0 and "EMPTY (expected)" in out
    assert "infra/tests/test_slow.py" in json.loads(t.read_text())


def test_huge_shard_uses_args_file_and_odd_ids(tree):
    # 1,500 long ids (about 500k characters) exceed the Windows command-line limit;
    # ids with a space and a colon must survive the @file round trip
    body = ("import pytest\n"
            "LONG = 'x' * 300\n"
            "@pytest.mark.parametrize('v', [f'{LONG}{i}' for i in range(1500)])\n"
            "def test_long(v):\n    assert v\n"
            "@pytest.mark.parametrize('v', ['a b:c', 'd[e] f'])\n"
            "def test_odd(v):\n    assert v\n")
    add(tree, "test_slow.py", body)
    t = tree / "timings.json"
    t.write_text(json.dumps({"infra/tests/test_slow.py": 40}))
    rc, out = run(tree, "--timings", str(t), "--shard-target", "15")
    row = [l for l in out.splitlines() if "test_slow.py" in l][0]
    assert rc == 0 and "shards)" in row
    assert "collected=1502 passed=1502" in out


# --- A: reasons carry nothing checkout-specific ---------------------------------------

def _reason(root, text, run_tmp=None):
    rt.set_path_tokens(Path(root), Path(run_tmp) if run_tmp else None, Path("D:/sys tmp"))
    return rt.normalize_reason(text)


def test_same_failure_from_two_checkouts_normalizes_equal():
    msg = "FileNotFoundError: [Errno 2] No such file or directory: '{}'"
    a = _reason("D:/work/my clone", msg.format("D:\\\\work\\\\my clone\\\\dist\\\\build.json"))
    b = _reason("D:/other/clone", msg.format("D:\\other\\clone\\dist\\build.json"))
    c = _reason("/srv/ci/clone", msg.format("/srv/ci/clone/dist/build.json"))
    assert a == b == c
    assert a.endswith("<repo>/dist/build.json'") and "work" not in a
    # a path in another folder with a space still collapses to one token
    assert "Some Folder" not in _reason("D:/x", msg.format("C:\\Some Folder\\other-wt\\dist\\build.json"))


def test_different_missing_files_stay_different():
    msg = "FileNotFoundError: [Errno 2] No such file or directory: '{}'"
    a = _reason("D:/work/my clone", msg.format("D:\\work\\my clone\\dist\\build.json"))
    b = _reason("D:/work/my clone", msg.format("D:\\work\\my clone\\dist\\other.json"))
    assert a != b


def test_run_tmp_and_system_tmp_get_their_own_tokens():
    got = _reason("D:/work/clone", "No such file: 'D:\\work\\clone\\local_data\\run_tests_1_2\\t3\\x.txt'",
                  run_tmp="D:/work/clone/local_data/run_tests_1_2")
    assert got == "No such file: '<run-tmp>/tN/x.txt'"
    assert "<tmp>/a.db" in _reason("D:/work/clone", "cannot open D:\\sys tmp\\a.db")


def test_baseline_with_a_path_is_refused_on_load_and_write(tree, monkeypatch, capsys):
    add(tree, "test_a.py", PASS)
    bl = tree / "baseline.json"
    for reason in ("missing C:\\Users\\someone\\x", "missing D:/work/x", "missing /opt/app/data.json"):
        bl.write_text(json.dumps({"infra.tests.test_a::t": {"reason": reason}}))
        rc, out = run(tree, baseline=bl)
        assert rc == 2 and "checkout-specific" in out
    assert rt.baseline_path_problems({"k": {"reason": "<repo>/dist/a.json text/html"}}) == []
    # --update-baseline refuses to write one (force the failure reason past the normalizer)
    add(tree, "test_b.py", FAIL)
    bl.unlink()
    monkeypatch.setattr(rt, "normalize_reason", lambda t: "boom at D:\\work\\x")
    rc = rt.main(["--root", str(tree), "--baseline", str(bl), "--workers", "2", "--update-baseline"])
    assert rc == 2 and not bl.exists()
    assert "REFUSED" in capsys.readouterr().err


# --- B: temp isolation ------------------------------------------------------------------

def test_children_get_their_own_temp_and_one_thread_and_it_is_removed(tree):
    (tree / "out").mkdir()
    add(tree, "test_env.py",
        "import os, tempfile, pathlib\n"
        "def test_env():\n"
        "    out = pathlib.Path(os.getcwd()) / 'out' / 'seen.json'\n"
        "    import json\n"
        "    out.write_text(json.dumps({'tmp': tempfile.gettempdir(), 'omp': os.environ['OMP_NUM_THREADS'],\n"
        "        'mkl': os.environ['MKL_NUM_THREADS'], 'ob': os.environ['OPENBLAS_NUM_THREADS'],\n"
        "        'ne': os.environ['NUMEXPR_NUM_THREADS']}))\n")
    (tree / "local_data").mkdir()
    dead = tree / "local_data" / "run_tests_99999999_1"
    live = tree / "local_data" / f"run_tests_{os.getpid()}_1"
    other = tree / "local_data" / "keep_me"
    for d in (dead, live, other):
        d.mkdir()
    rc, out = run(tree)
    assert rc == 0, out
    seen = json.loads((tree / "out" / "seen.json").read_text())
    tmp = Path(seen["tmp"]).resolve()
    assert (tree / "local_data").resolve() in tmp.parents and tmp.parent.name.startswith("run_tests_")
    assert [seen[k] for k in ("omp", "mkl", "ob", "ne")] == ["1"] * 4
    assert not tmp.parent.exists()  # the per-run folder is gone
    assert not dead.exists() and live.exists() and other.exists()  # only dead runs are swept


def test_new_top_level_entry_fails_the_run_and_stays(tree):
    add(tree, "test_leaves.py",
        "import os\n"
        "def test_leaves():\n"
        "    open(os.path.join(os.getcwd(), 'tools', 'leftover.txt'), 'w').write('x')\n")
    rc, out = run(tree)
    assert rc == 1 and "NEW top-level" in out and "tools/leftover.txt" in out
    assert (tree / "tools" / "leftover.txt").exists() and "Deleted" not in out


def test_default_leaves_new_folder_in_place(tree):
    add(tree, "test_leaves.py",
        "import os\n"
        "def test_leaves():\n"
        "    os.makedirs(os.path.join(os.getcwd(), 'tools', 'newdir'))\n")
    rc, out = run(tree)
    assert rc == 1 and "tools/newdir" in out and (tree / "tools" / "newdir").is_dir()


def test_clean_new_removes_only_tempfile_folder(tree):
    (tree / "tools" / "mine").mkdir()
    add(tree, "test_leaves.py",
        "import os\n"
        "def test_leaves():\n"
        "    d = os.path.join(os.getcwd(), 'tools', 'tmpab12_x9z')\n"
        "    os.makedirs(os.path.join(d, 'gr'))\n"
        "    os.makedirs(os.path.join(os.getcwd(), 'tools', 'other_new'))\n"
        "    open(os.path.join(os.getcwd(), 'stray_root.txt'), 'w').write('x')\n")
    rc, out = run(tree, "--clean-new")
    assert rc == 1 and "tools/tmpab12_x9z" in out
    assert not (tree / "tools" / "tmpab12_x9z").exists()
    assert (tree / "tools" / "other_new").is_dir() and (tree / "stray_root.txt").exists()
    assert (tree / "tools" / "mine").is_dir() and "KEPT" in out and "other_new" in out


def test_child_git_cannot_walk_up_from_a_temp_dir(tree):
    add(tree, "test_git.py",
        "import subprocess, tempfile\n"
        "def test_git():\n"
        "    with tempfile.TemporaryDirectory() as d:\n"
        "        r = subprocess.run(['git', 'rev-parse'], cwd=d, capture_output=True, text=True)\n"
        "        assert r.returncode != 0 and 'not a git repository' in r.stderr, r.stderr\n")
    rc, out = run(tree)
    assert rc == 0 and "passed=1" in out, out


def test_remove_run_dir_handles_read_only_files(tree):
    d = tree / "run_tests_1_2" / "sub"
    d.mkdir(parents=True)
    f = d / "object"
    f.write_text("x")
    os.chmod(f, 0o444)  # like a git object file on Windows
    assert rt.remove_run_dir(tree / "run_tests_1_2", tries=1) and not (tree / "run_tests_1_2").exists()


def test_residue_fails_the_run_loudly(tree, monkeypatch, capsys):
    add(tree, "test_a.py", PASS)
    real = rt.remove_run_dir
    monkeypatch.setattr(rt, "remove_run_dir", lambda p, tries=12: (real(p), False)[1])
    rc = rt.main(["--root", str(tree), "--baseline", str(tree / "b.json"), "--workers", "2"])
    assert rc == 1 and "RESIDUE" in capsys.readouterr().out


def test_sharded_run_does_not_overwrite_timing(tree):
    sharded_tree(tree)
    t = tree / "t.json"
    t.write_text(json.dumps({"infra/tests/test_slow.py": {"seconds": 40, "basis": "alone"}}))
    rc, out = run(tree, "--update-timings", "--timings", str(t), "--shard-target", "15")
    assert rc == 0 and "(3 shards)" in out, out
    d = json.loads(t.read_text())
    assert d["infra/tests/test_slow.py"] == {"seconds": 40, "basis": "alone"}
    assert d["infra/tests/test_fast.py"]["basis"] == "run"
    t.write_text(json.dumps({"infra/tests/test_slow.py": 40}))  # old format, no new entry needed
    run(tree, "--update-timings", "--timings", str(t), "--shard-target", "15")
    assert json.loads(t.read_text())["infra/tests/test_slow.py"] == {"seconds": 40, "basis": "estimated"}


def test_calibrate_records_alone_seconds(tree):
    sharded_tree(tree)
    t = tree / "t.json"
    t.write_text(json.dumps({"infra/tests/test_fast.py": 9}))
    rc, out = run(tree, "--calibrate", str(tree / "infra" / "tests" / "test_slow.py"), "--timings", str(t))
    assert rc == 0 and "alone" in out, out
    d = json.loads(t.read_text())
    assert d["infra/tests/test_slow.py"]["basis"] == "alone" and "calibrated" in d["infra/tests/test_slow.py"]
    assert d["infra/tests/test_fast.py"] == {"seconds": 9, "basis": "estimated"} or d["infra/tests/test_fast.py"] == 9


def test_old_plain_number_timings_load(tmp_path):
    p = tmp_path / "t.json"
    p.write_text(json.dumps({"a.py": 12, "b.py": {"seconds": 3, "basis": "alone"}}))
    got = rt.load_timings(p)
    assert got["a.py"] == {"seconds": 12, "basis": "estimated"}
    assert got["b.py"]["basis"] == "alone"


# --- C: load robustness -----------------------------------------------------------------

def test_timing_warnings_and_preflight(tree):
    add(tree, "test_a.py", PASS)
    add(tree, "test_b.py", "import time\ndef test_b():\n    time.sleep(3.1)\n")
    add(tree, "test_c.py", PASS)
    t = tree / "t.json"
    t.write_text(json.dumps({"infra/tests/test_a.py": 100, "infra/tests/test_b.py": 1}))
    rc, out = run(tree, "--timings", str(t), "--deadline", "150", "--shard-over", "1000")
    assert rc == 0, out
    assert "estimated wall 100s" in out and "over 60%" in out
    assert "no timing entry for 1 file(s)" in out and "test_c.py" in out


# --- D: correctness -----------------------------------------------------------------------

def test_shards_must_equal_the_collected_ids():
    full = ["f.py::A::t1", "f.py::A::t2", "f.py::t3", "f.py::t3"]
    rt.verify_partition(full, [full[:2], full[2:]])
    for bad in ([full[:2], full[2:3]], [full[:2], full[2:], ["f.py::A::t1"]], [full[:2], full[2:], []],
                [full[:2], ["f.py::t3", "f.py::A::t2"]]):
        with pytest.raises(rt.PlanError):
            rt.verify_partition(full, bad)


CONFTEST = """
import os, time, pytest
FAULT = os.environ.get("RUNNER_FAULT", "")

@pytest.hookimpl(trylast=True)
def pytest_sessionfinish(session, exitstatus):
    xml = getattr(session.config.option, "xmlpath", None)
    if not xml or not os.path.exists(xml):
        return
    if FAULT == "truncate":
        data = open(xml, "rb").read()
        open(xml, "wb").write(data[: len(data) // 2])
    elif FAULT == "stale":
        old = time.time() - 3600
        os.utime(xml, (old, old))
    elif FAULT == "exit":
        session.exitstatus = 1

def pytest_collection_modifyitems(config, items):
    if FAULT == "empty" and getattr(config.option, "xmlpath", None):
        items[:] = []
"""


@pytest.mark.parametrize("fault,detail", [("truncate", "truncated"), ("stale", "stale"),
                                           ("exit", "exit code 1 but"), ("empty", "ran 0 of")])
def test_fault_injection_never_passes(tree, fault, detail):
    sharded_tree(tree)
    (tree / "conftest.py").write_text(CONFTEST)
    rc, out = run(tree, "--timings", str(tree / "timings.json"), "--shard-target", "15",
                  env={"RUNNER_FAULT": fault})
    assert rc == 1 and "CRASH" in out and detail in out, out


def test_a_child_that_dies_is_a_crash(tree):
    add(tree, "test_die.py", "import os\ndef test_die():\n    os._exit(137)\n")
    rc, out = run(tree)
    assert rc == 1 and "CRASH" in out and "no JUnit XML" in out


def test_teardown_error_counts_once(tree):
    add(tree, "test_td.py",
        "import pytest\n"
        "@pytest.fixture\n"
        "def f():\n    yield\n    raise RuntimeError('teardown boom')\n"
        "def test_x(f):\n    assert False, 'call boom'\n")
    rc, out = run(tree)
    assert rc == 1 and "collected=1 passed=0 failed=1" in out
    new = [l for l in out.splitlines() if l.startswith("NEW FAILURE")]
    assert len(new) == 2 and "[teardown]" in new[1]
    # a baselined call failure does not hide the teardown error
    key, reason = new[0][len("NEW FAILURE "):].split(": ", 1)
    (tree / "baseline.json").write_text(json.dumps({key: {"reason": reason}}))
    rc, out = run(tree)
    assert rc == 1 and "1 known failure" in out and "teardown boom" in out


# --- E: NO DATA -------------------------------------------------------------------------------

LOCAL_DATA = """
from pathlib import Path
DATA_DEPENDENT = ("test_needs.py",)
def status(root=None):
    root = Path(root)
    have = [(root / n).exists() for n in ("a.flag", "b.flag")]
    if all(have):
        return "present", []
    missing = [n for n, h in zip(("a.flag", "b.flag"), have) if not h]
    return ("absent" if not any(have) else "partial"), missing
"""


def data_tree(root, flags=(), where="new"):
    """where: "new" writes tools/local_game_data.py (repo-relative paths), "old" the earlier
    tools/power_curve/local_data.py (bare names)."""
    pc = root / "tools" / "power_curve"
    pc.mkdir(parents=True, exist_ok=True)
    if where == "new":
        (root / "tools" / "local_game_data.py").write_text(
            LOCAL_DATA.replace('("test_needs.py",)', '("tools/power_curve/test_needs.py",)'))
    else:
        (pc / "local_data.py").write_text(LOCAL_DATA)
    (pc / "test_needs.py").write_text("import not_there_without_data\ndef test_n():\n    pass\n")
    (pc / "test_free.py").write_text(PASS)
    for f in ("a.flag", "b.flag"):
        (root / f).unlink(missing_ok=True)
    for f in flags:
        (root / f).write_text("")


def test_no_data_files_are_listed_not_run_and_not_failures(tree):
    data_tree(tree)
    rc, out = run(tree)
    assert rc == 0, out
    row = [l for l in out.splitlines() if "test_needs.py" in l][0]
    assert row.rstrip().endswith("NO DATA")
    assert "NO DATA: 1 file(s) not run" in out and "a.flag, b.flag" in out
    assert "test_free.py" in out and "collected=1 passed=1" in out


def test_the_old_local_data_location_still_works(tree):
    data_tree(tree, where="old")
    rc, out = run(tree)
    assert rc == 0, out
    assert [l for l in out.splitlines() if "test_needs.py" in l][0].rstrip().endswith("NO DATA")


def test_the_new_location_wins_over_the_old_one(tree):
    data_tree(tree, where="old")
    data_tree(tree, where="new")
    (tree / "tools" / "power_curve" / "local_data.py").write_text(
        "def status(root=None):\n    return 'present', []\nDATA_DEPENDENT = ()\n")
    rc, out = run(tree)
    assert rc == 0 and "NO DATA: 1 file(s) not run" in out, out


def test_partial_data_stops_the_run(tree):
    data_tree(tree, ("a.flag",))
    rc, out = run(tree)
    assert rc == 2 and "incomplete" in out and "b.flag" in out


def test_present_data_runs_them_and_no_skip_for_lack_of_data(tree):
    data_tree(tree, ("a.flag", "b.flag"))
    (tree / "tools" / "power_curve" / "test_needs.py").write_text(
        "import pytest\ndef test_n():\n    pytest.skip('no local game data (x)')\n")
    rc, out = run(tree)
    assert rc == 1 and "DATA SKIPPED" in out
    (tree / "tools" / "power_curve" / "test_needs.py").write_text(PASS)
    rc, out = run(tree)
    assert rc == 0 and "Data state: full-data" in out


def test_skips_for_missing_run_logs_are_counted_on_one_line_and_stay_green(tree):
    add(tree, "test_logs.py", "import pytest\n" + "".join(
        f"class Test{c}:\n" + "".join(
            f"    def test_{i}(self):\n        pytest.skip('no logged runs here')\n" for i in range(3))
        for c in "AB"))
    add(tree, "test_other.py", "import pytest\ndef test_n():\n    pytest.skip('other')\n")
    timings = tree / "timings.json"
    timings.write_text(json.dumps({"infra/tests/test_logs.py": 40}))
    line = "NO RUN LOGS: 6 test(s) skipped (infra/tests/test_logs.py: 6):"
    for args in (("--timings", str(tree / "none.json")), ("--timings", str(timings), "--shard-target", "20")):
        rc, out = run(tree, *args)
        assert rc == 0 and line in out, out
        assert out.index(line) < out.index("RESULT: green"), out
    assert "(2 shards)" in out, out
    (tree / "infra" / "tests" / "test_logs.py").write_text(PASS)
    rc, out = run(tree)
    assert rc == 0 and "NO RUN LOGS" not in out, out


def test_baseline_records_its_state_and_warns_on_another(tree):
    data_tree(tree)
    add(tree, "test_b.py", FAIL)
    bl = tree / "baseline.json"
    rc, out = run(tree, "--update-baseline", baseline=bl)
    assert rc == 0 and "Baseline state: no-data" in out
    data = json.loads(bl.read_text())
    assert data["_state"] == "no-data" and len(data) == 2
    rc, out = run(tree, baseline=bl)
    assert rc == 0 and "not checked" not in out and "1 known failure" in out
    data_tree(tree, ("a.flag", "b.flag"))
    (tree / "tools" / "power_curve" / "test_needs.py").write_text(PASS)
    rc, out = run(tree, baseline=bl)
    assert rc == 0 and 'WARNING: the baseline was generated with no-data; this run has full-data' in out
    assert '"not checked"' in out


# --- F: stopping, collect check, baseline state, timings, environment --------------------------

def test_ctrl_c_kills_live_children_and_starts_no_queued_unit(tree, monkeypatch):
    for n in ("a", "b", "c"):
        add(tree, f"test_{n}.py", "import time\ndef test_s():\n    time.sleep(60)\n")

    def interrupt(fut):
        end = time.monotonic() + 20
        while not rt._LIVE and time.monotonic() < end:
            time.sleep(0.05)
        raise KeyboardInterrupt

    monkeypatch.setattr(rt, "wait_result", interrupt)
    t = time.monotonic()
    with pytest.raises(KeyboardInterrupt):
        rt.main(["--root", str(tree), "--baseline", str(tree / "b.json"), "--workers", "1"])
    assert time.monotonic() - t < 40
    assert len(rt._LIVE) == 1 and rt._LIVE[0].poll() is not None
    assert not list((tree / "local_data").glob("run_tests_*"))


def test_broken_collect_check_fails_the_run(tree, monkeypatch, capsys):
    add(tree, "test_a.py", PASS)
    monkeypatch.setattr(rt, "collect_check", lambda *a, **k: None)
    rc = rt.main(["--root", str(tree), "--baseline", str(tree / "b.json"), "--collect-check"])
    assert rc == 1 and "collect check failed or timed out" in capsys.readouterr().out


def test_parse_collect_count():
    assert rt.parse_collect_count("3 tests collected in 0.1s", 0) == 3
    assert rt.parse_collect_count("no tests collected in 0.1s", 5) == 0
    assert rt.parse_collect_count("no tests collected, 1 error in 0.1s", 2) is None
    assert rt.parse_collect_count("", 5) is None


def test_collect_check_stays_inside_the_deadline(monkeypatch):
    caps = []
    monkeypatch.setattr(rt, "collect_check", lambda files, root, cap, env=None: caps.append(cap) or 1)
    got = rt.bounded_collect_check([], REPO, 240, time.monotonic() - 1)
    assert got[0] is None and "not run" in got[1] and not caps
    assert rt.bounded_collect_check([], REPO, 240, time.monotonic() + 5) == (1, "")
    assert 0 < caps[0] <= 5


def test_update_baseline_refuses_another_data_state(tree):
    data_tree(tree)
    add(tree, "test_b.py", FAIL)
    bl = tree / "baseline.json"
    assert run(tree, "--update-baseline", baseline=bl)[0] == 0
    before = bl.read_text()
    data_tree(tree, ("a.flag", "b.flag"))
    (tree / "tools" / "power_curve" / "test_needs.py").write_text(PASS)
    rc, out = run(tree, "--update-baseline", baseline=bl)
    assert rc == 2 and "--replace-state" in out and bl.read_text() == before
    rc, out = run(tree, "--update-baseline", "--replace-state", baseline=bl)
    assert rc == 0 and json.loads(bl.read_text())["_state"] == "full-data", out


def test_bad_results_keep_their_old_timing(tree):
    add(tree, "test_c.py", "import no_such_module_xyz\n")
    data_tree(tree)
    t = tree / "t.json"
    old = {"seconds": 7, "basis": "alone"}
    needs = "tools/power_curve/test_needs.py"
    t.write_text(json.dumps({"infra/tests/test_c.py": old, needs: old}))
    run(tree, "--update-timings", "--timings", str(t))
    got = json.loads(t.read_text())
    assert got["infra/tests/test_c.py"] == old and got[needs] == old
    assert got["tools/power_curve/test_free.py"]["basis"] == "run"
    rc, out = run(tree, "--calibrate", str(tree / "infra" / "tests" / "test_c.py"), str(tree / needs),
                  "--timings", str(t))
    got = json.loads(t.read_text())
    assert got["infra/tests/test_c.py"] == old and got[needs] == old, out
    assert "COLLECT ERROR, entry unchanged" in out and "NO DATA, entry unchanged" in out


def test_child_env_drops_inherited_pytest_and_git_settings(tmp_path, monkeypatch):
    for v in ("PYTEST_ADDOPTS", "GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "PYTEST_PLUGINS"):
        monkeypatch.setenv(v, "x")
    env = rt.child_env(tmp_path, 1)
    assert not [v for v in ("PYTEST_ADDOPTS", "GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE") if v in env]
    assert env["PYTEST_PLUGINS"] == "x"


def test_child_env_keeps_compiled_files_and_the_synth_in_the_run_folder(tmp_path, monkeypatch):
    monkeypatch.setenv("PYTHONDONTWRITEBYTECODE", "1")
    env = rt.child_env(tmp_path, 1)
    assert "PYTHONDONTWRITEBYTECODE" not in env
    assert Path(env["PYTHONPYCACHEPREFIX"]).parent == tmp_path
    assert Path(env["SMST_SYNTH_CACHE"]).parent == tmp_path


def test_a_second_child_reuses_the_compiled_file_from_the_run_folder(monkeypatch):
    monkeypatch.setenv("PYTHONDONTWRITEBYTECODE", "1")
    # not tmp_path: the compiled file's path holds the source's whole path under the run folder, and two long
    # paths together pass Windows' 260 characters
    with tempfile.TemporaryDirectory() as d:
        src, run_dir = Path(d, "src"), Path(d, "run")
        src.mkdir()
        run_dir.mkdir()
        (src / "small_mod.py").write_text("VALUE = 1\n", encoding="utf-8")
        env = rt.child_env(run_dir, 1)
        cmd = [sys.executable, "-c", "import sys; sys.path.insert(0, sys.argv[1]); import small_mod", str(src)]
        written = []
        for _ in range(2):
            subprocess.run(cmd, env=env, check=True, timeout=60)
            [pyc] = (run_dir / "pyc").rglob("small_mod.*.pyc")
            written.append(pyc.stat().st_mtime_ns)
        assert written[0] == written[1]
        assert not list(src.rglob("*.pyc"))


def test_child_env_keeps_the_run_db_pool_small_unless_the_caller_set_it(tmp_path, monkeypatch):
    monkeypatch.delenv("RUN_DB_PROCESSES", raising=False)
    assert rt.child_env(tmp_path, 1)["RUN_DB_PROCESSES"] == "2"
    monkeypatch.setenv("RUN_DB_PROCESSES", "5")
    assert rt.child_env(tmp_path, 1)["RUN_DB_PROCESSES"] == "5"


def test_avoid_cpu0_drops_cpu_0_and_a_grandchild_inherits_it():
    if (os.cpu_count() or 1) < 2:
        pytest.skip("only one CPU")
    mask = """
import os, sys
def mask():
    if sys.platform != "win32":
        return sum(1 << c for c in os.sched_getaffinity(0))
    import ctypes
    from ctypes import wintypes
    k32 = ctypes.WinDLL("kernel32")
    k32.GetCurrentProcess.restype = wintypes.HANDLE
    k32.GetProcessAffinityMask.argtypes = [wintypes.HANDLE] + [ctypes.POINTER(ctypes.c_size_t)] * 2
    k32.SetProcessAffinityMask.argtypes = [wintypes.HANDLE, ctypes.c_size_t]
    mine, system = ctypes.c_size_t(), ctypes.c_size_t()
    assert k32.GetProcessAffinityMask(k32.GetCurrentProcess(), ctypes.byref(mine), ctypes.byref(system))
    return mine.value
def use_every_cpu():  # this test may itself run under run_tests.py, already off CPU 0
    if sys.platform != "win32":
        os.sched_setaffinity(0, range(os.cpu_count()))
        return
    import ctypes
    from ctypes import wintypes
    k32 = ctypes.WinDLL("kernel32")
    k32.GetCurrentProcess.restype = wintypes.HANDLE
    k32.SetProcessAffinityMask.argtypes = [wintypes.HANDLE, ctypes.c_size_t]
    assert k32.SetProcessAffinityMask(k32.GetCurrentProcess(), (1 << os.cpu_count()) - 1)
"""
    child = mask + """
import subprocess
use_every_cpu()
assert mask() & 1
import cpu_affinity
cpu_affinity.avoid_cpu0()
print(mask(), flush=True)
subprocess.run([sys.executable, "-c", sys.argv[1] + "print(mask())"], check=True)
"""
    p = subprocess.run([sys.executable, "-c", child, mask], cwd=REPO / "tools", capture_output=True,
                       text=True, timeout=60)
    assert p.returncode == 0, p.stderr
    mine, grandchild = (int(x) for x in p.stdout.split())
    assert mine and not mine & 1 and grandchild == mine


def test_a_partial_run_says_so_again_in_the_summary(tree):
    add(tree, "test_a.py", PASS)
    add(tree, "test_b.py", PASS)
    for args in (("add", "-A"), ("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "x")):
        subprocess.run(["git", *args], cwd=tree, check=True, capture_output=True, env=_clean_env())
    add(tree, "test_a.py", PASS + "\n")
    rc, out = run(tree, "--changed", "HEAD")
    assert rc == 0 and "PARTIAL RUN" in out.split("TOTAL ")[1], out


def test_tool_and_study_tests_run_only_when_the_diff_selects_them(tmp_path):
    for rel, text in {
        "tools/release.py": "X = 1\n",
        "tools/test_release.py": "import release\ndef test_a():\n    pass\n",
        "tools/power_curve/study.py": "Y = 1\n",
        "tools/power_curve/test_study.py": "import study\ndef test_a():\n    pass\n",
        "tools/power_curve/test_real_runs.py": "def test_a():\n    pass\n",
        "infra/tests/test_upload_check.py": "def test_a():\n    pass\n",
    }.items():
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_text(text, encoding="utf-8")
    (tmp_path / ".gitignore").write_text("local_data/\n__pycache__/\n", encoding="utf-8")
    found = rt.discover(tmp_path)
    names = lambda files: sorted(f.name for f in files)
    assert names(rt.left_out(found, tmp_path)) == []                  # no repository: the diff cannot be read
    git = ["git", "-c", "user.name=t", "-c", "user.email=t@t", "-c", "core.autocrlf=false"]
    for args in (["init", "-q"], ["add", "-A"], ["commit", "-qm", "base"],
                 ["update-ref", "refs/remotes/origin/main", "HEAD"]):
        subprocess.run([*git, *args], cwd=tmp_path, check=True)
    assert names(rt.left_out(found, tmp_path)) == ["test_release.py", "test_study.py"]
    (tmp_path / "tools" / "release.py").write_text("X = 2\n", encoding="utf-8")     # uncommitted
    assert names(rt.left_out(found, tmp_path)) == ["test_study.py"]
    (tmp_path / "tools" / "power_curve" / "weights.json").write_text("{}", encoding="utf-8")
    assert rt.left_out(found, tmp_path) == []                         # a file it cannot classify


def test_a_plain_run_says_what_it_left_out_and_all_runs_it(tree, monkeypatch, capsys):
    monkeypatch.setattr(rt, "left_out", lambda found, root, base: found[:1])
    add(tree, "test_a.py", PASS)
    add(tree, "test_b.py", PASS)
    args = ["--root", str(tree), "--no-baseline", "--timings", str(tree / "timings.json")]
    n = len(rt.discover(tree))
    rt.main(args)
    out = capsys.readouterr().out
    assert "LEFT OUT: 1 " in out and f"Discovered {n - 1} files" in out
    gone = rt.discover(tree)[0].relative_to(tree).as_posix()
    assert f"--files.\n  {gone}\n" in out
    for extra in (["--all"], ["--files", str(rt.discover(tree)[0])]):
        rt.main(args + extra)
        assert "LEFT OUT" not in capsys.readouterr().out


def test_the_base_of_the_left_out_diff_can_be_given(tree, capsys):
    (tree / "tools" / "release.py").write_text("X = 1\n", encoding="utf-8")
    (tree / "tools" / "test_release.py").write_text("def test_a():\n    pass\n# release.py\nN = 'release.py'\n",
                                                   encoding="utf-8")
    add(tree, "test_a.py", PASS)
    (tree / ".gitignore").write_text("local_data/\n__pycache__/\ntimings.json\n", encoding="utf-8")

    def git(*args):
        subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *args], cwd=tree, check=True,
                       capture_output=True, env=_clean_env())

    git("add", "-A")
    git("commit", "-qm", "before")
    git("tag", "before")
    (tree / "tools" / "release.py").write_text("X = 2\n", encoding="utf-8")
    git("commit", "-qam", "release")
    git("update-ref", "refs/remotes/origin/main", "HEAD")    # prod has moved main to the release
    args = ["--root", str(tree), "--no-baseline", "--timings", str(tree / "timings.json")]
    out = lambda *extra: (rt.main(args + list(extra)), capsys.readouterr().out)[1]
    got = out()
    assert "LEFT OUT: 1 " in got and "against origin/main " in got and got.count("pass --base COMMIT or --all") == 2
    got = out("--base", "before")
    assert "Discovered 2 files" in got and "LEFT OUT" not in got and "WARNING: HEAD" not in got
    got = out("--base", "nowhere")
    assert "Discovered 2 files" in got and "base nowhere does not resolve" in got and "LEFT OUT" not in got
    (tree / "tools" / "new.py").write_text("", encoding="utf-8")      # uncommitted: no warning
    got = out()
    assert "against origin/main " in got and "WARNING: HEAD" not in got
    with pytest.raises(SystemExit):
        rt.main(args + ["--base", "before", "--changed"])


@pytest.mark.parametrize("entry, explicit, want", [
    (None, None, 240),                                       # unknown
    ({"seconds": 0}, None, 240),
    ({"seconds": 30}, None, 240),                            # normal
    ({"seconds": 150}, None, 450),                           # slow
    ({"seconds": 400}, None, 600),                           # over the ceiling
    ({"seconds": 150, "capped": True}, None, 240),
    ({"seconds": 150}, 5, 5),                                # explicit --cap
    ({"seconds": 400}, 900, 900),
])
def test_file_cap(entry, explicit, want):
    assert rt.file_cap(entry, explicit) == want


# Seconds from a loaded full run against recorded ones. That run's median load was only 1.09 (many entries were
# themselves recorded under load), so files recorded alone can still warn at it; at 1.5 they do not.
@pytest.mark.parametrize("actual, usual, load, slow", [
    (39.1, 2, 1.09, True),                                   # test_deploy_reuse with its old entry
    (39.1, 35, 1.09, False),                                 # and with its calibrated one
    (41.7, 20, 1.09, False),                                 # test_ingest
    (52.5, 19, 1.09, True),                                  # test_feedback
    (59.1, 24, 1.09, True),                                  # test_intent_check
    (52.5, 19, 1.5, False),
    (59.1, 24, 1.5, False),
    (100, 20, 1.5, True),                                    # 5x over
    (500, None, 1.0, False),
])
def test_slow_line_allows_for_the_runs_load(actual, usual, load, slow):
    line = rt.slow_line("a.py", actual, usual, load)
    assert bool(line) == slow
    assert not slow or f"usually {usual} s (this run's load {load:.1f}x)" in line


def test_run_load_needs_three_long_files_recorded_alone():
    long = {"seconds": 10, "basis": "alone"}
    others = [(30, {"seconds": 2, "basis": "alone"}), (30, {"seconds": 10, "basis": "run"}),
              (30, {"seconds": 10, "basis": "estimated"}), (30, {**long, "capped": True})] * 3
    assert rt.run_load([(30, long)] * 2 + others) is None
    assert rt.run_load([(30, long)] * 3 + others) == 3
    assert rt.run_load([(1, long)] * 3) == 1


# A loaded full run: (file, seconds, recorded, basis, shards). test_deploy_reuse has its calibrated time here.
FULL_RUN = [
    ("deploy", 40.1, 22, "alone", 0), ("deploy_reuse", 39.1, 35, "alone", 0), ("feedback", 52.5, 19, "alone", 0),
    ("ingest", 41.7, 20, "alone", 0), ("pick_layer_cache", 71.5, 23, "alone", 0),
    ("intent_check", 59.1, 24, "alone", 0), ("pick_model", 69.4, 50, "alone", 2), ("run_db", 83.8, 23, "alone", 2),
    ("ship", 75.1, 109, "alone", 3), ("run_tests", 105.2, 179, "estimated", 4),
    ("auto_queue", 39.1, 43, "estimated", 0), ("whats_new", 53.2, 33, "estimated", 0),
]


def test_only_run_db_is_slow_in_the_loaded_run():
    entry = {name: {"seconds": rec, "basis": basis} for name, _, rec, basis, _ in FULL_RUN}
    load = rt.run_load((took, entry[name]) for name, took, _, _, shards in FULL_RUN if not shards)
    slow = [name for name, took, rec, _, shards in FULL_RUN
            if rt.slow_line(name, took, rec / shards + 1.1 if shards else rec, load)]
    assert round(load, 2) == 2.27 and slow == ["run_db"]


def test_a_slow_file_warns_and_still_passes(tree, monkeypatch, capsys):
    add(tree, "test_b.py", "import time\ndef test_b():\n    time.sleep(2.5)\n")
    t = tree / "t.json"
    entries = {"infra/tests/test_b.py": 1}
    for i in range(3):    # the reference files the load is read from
        add(tree, f"test_ref{i}.py", PASS)
        entries[f"infra/tests/test_ref{i}.py"] = {"seconds": 60, "basis": "alone"}
    t.write_text(json.dumps(entries))
    monkeypatch.setattr(rt, "SLOW_MARGIN_S", 0)
    rc = rt.main(["--root", str(tree), "--baseline", str(tree / "b.json"), "--timings", str(t),
                  "--shard-over", "1000"])
    out = capsys.readouterr().out
    assert rc == 0 and "!! SLOW: infra/tests/test_b.py took" in out, out
    assert "of the 900s deadline" in out


def test_a_stuck_test_times_out_on_the_default_cap(tree, monkeypatch, capsys):
    add(tree, "test_t.py", "import time\ndef test_hang():\n    time.sleep(120)\n")
    monkeypatch.setattr(rt, "CAP_FLOOR_S", 2)
    rc = rt.main(["--root", str(tree), "--baseline", str(tree / "b.json"), "--timings", str(tree / "t.json")])
    assert rc == 1 and "TIMEOUT: infra/tests/test_t.py" in capsys.readouterr().out
