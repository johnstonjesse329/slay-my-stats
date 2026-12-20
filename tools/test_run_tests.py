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
