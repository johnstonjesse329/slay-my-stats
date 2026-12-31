"""tools/reads_hook.py: what a test opens, lists and starts is recorded; a run that could not see it says so."""
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent / "reads_plugin"))
import reads_hook

TEST = '''import json, subprocess, sys
from pathlib import Path
ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
import helper

def test_reads():
    helper.load("rates")
    list(ROOT.glob("sub/*.txt"))
'''


def run(tmp_path, extra=""):
    repo = tmp_path / "repo"
    (repo / "sub").mkdir(parents=True)
    (repo / "helper.py").write_text("from pathlib import Path\ndef load(n):\n"
                                    "    return (Path(__file__).parent / (n + '.json')).read_text()\n", encoding="utf-8")
    (repo / "rates.json").write_text("{}", encoding="utf-8")
    for name in ("sub/a.txt", "b.txt", "bypath.py"):
        (repo / name).write_text("", encoding="utf-8")
    (repo / "test_x.py").write_text(TEST + extra, encoding="utf-8")
    out = tmp_path / "out"
    out.mkdir()
    env = {**os.environ, **reads_hook.child_env(repo, out, os.environ.get("PYTHONPATH", ""))}
    subprocess.run([sys.executable, "-m", "pytest", "test_x.py", "-q", "-p", "no:cacheprovider"],
                   cwd=repo, env=env, check=True, capture_output=True)
    return repo, out


def test_a_name_built_by_a_helper_is_recorded(tmp_path):
    repo, out = run(tmp_path)
    got = reads_hook.collected(out)
    assert {"rates.json", "helper.py", "test_x.py"} <= set(got["files"])
    assert "sub" in got["folders"] and not got["spawned"]


CHILD = "\ndef test_child():\n    subprocess.run([sys.executable, {}'-c', {!r}], check=True)\n"


def test_copies_and_modules_loaded_by_path_are_recorded(tmp_path):
    repo, out = run(tmp_path, "\ndef test_copy(tmp_path):\n    import importlib.util, shutil\n"
                    "    shutil.copy2(ROOT / 'sub' / 'a.txt', tmp_path / 'a')\n    open(ROOT / 'b.txt', 'r+').read()\n"
                    "    spec = importlib.util.spec_from_file_location('byp', ROOT / 'bypath.py')\n"
                    "    spec.loader.exec_module(importlib.util.module_from_spec(spec))\n")
    assert {"sub/a.txt", "b.txt", "bypath.py"} <= set(reads_hook.collected(out)["files"])


def test_a_python_child_records_its_reads(tmp_path):
    repo, out = run(tmp_path, CHILD.format("", "open('helper.py').read(); open('rates.json')"))
    assert not reads_hook.collected(out)["spawned"]


@pytest.mark.parametrize("child", [CHILD.format("'-I', ", ""), CHILD.format("", "import os; os._exit(0)"),
                                   "\ndef test_child():\n    subprocess.run(['git', 'ls-files'], cwd=ROOT)\n"])
def test_a_process_that_cannot_record_marks_the_record_incomplete(tmp_path, child):
    repo, out = run(tmp_path, child)
    assert reads_hook.collected(out)["spawned"]


def test_records_are_kept_per_test_file_and_only_for_green_ones(tmp_path):
    store = tmp_path / "test-reads.json"
    rec = {"files": ["a"], "folders": [], "spawned": False}
    reads_hook.save(store, "abc", {"test_a.py": rec, "test_b.py": rec}, green={"test_a.py"})
    reads_hook.save(store, "def", {"test_c.py": rec}, green={"test_c.py"})
    got = json.loads(store.read_text())
    assert sorted(got) == ["test_a.py", "test_c.py"] and got["test_c.py"]["commit"] == "def"


def test_nothing_recorded_is_no_record(tmp_path):
    assert reads_hook.collected(tmp_path) is None
