"""Tests for tools/run_tests.py using a tiny fake test tree."""
import json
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


@pytest.fixture()
def tree():
    (REPO / "local_data").mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=REPO / "local_data", prefix="fake_") as d:
        root = Path(d)
        (root / "infra" / "tests").mkdir(parents=True)
        (root / "tools").mkdir()
        yield root


def add(root, name, body):
    p = root / "infra" / "tests" / name
    p.write_text(body, encoding="utf-8")
    return p


def run(root, *args, baseline=None):
    bl = baseline or (root / "baseline.json")
    cmd = [sys.executable, str(RUNNER), "--root", str(root), "--baseline", str(bl),
           "--workers", "4", *args]
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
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


def test_timeout_kills_grandchild(tree):
    pidfile = tree / "pid.txt"
    add(tree, "test_t.py",
        "import subprocess, sys, time\n"
        "def test_hang():\n"
        "    p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(120)'])\n"
        f"    open({str(pidfile)!r}, 'w').write(str(p.pid))\n"
        "    time.sleep(120)\n")
    rc, out = run(tree, "--cap", "4")
    assert rc == 1 and "TIMEOUT" in out
    pid = int(pidfile.read_text())
    time.sleep(0.5)
    if sys.platform == "win32":
        r = subprocess.run(["tasklist", "/FI", f"PID eq {pid}"], capture_output=True, text=True)
        assert str(pid) not in r.stdout
    else:
        import os
        with pytest.raises(ProcessLookupError):
            os.kill(pid, 0)


def test_deadline_marks_not_run(tree):
    add(tree, "test_s1.py", "import time\ndef test_s():\n    time.sleep(60)\n")
    add(tree, "test_s2.py", PASS)
    cmd = [sys.executable, str(RUNNER), "--root", str(tree), "--baseline", str(tree / "b.json"),
           "--workers", "1", "--deadline", "4", "--cap", "100"]
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
    out = r.stdout + r.stderr
    assert r.returncode == 1 and "TIMEOUT" in out and "NOT RUN" in out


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
