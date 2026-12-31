"""tools/carry.py, the number check's digest and the spend estimate: what may be skipped, and what never is."""
import sys
from pathlib import Path

import pytest

TOOLS = Path(__file__).resolve().parent
sys.path[:0] = [str(TOOLS), str(TOOLS / "power_curve"), str(TOOLS.parent)]
import carry
import number_check
import spend_check


@pytest.fixture
def tree(tmp_path):
    files = {"tools/leaf.py": "X = 1\n",
             "tools/mid.py": "import leaf\n",
             "tools/top.py": "import mid\n",
             "tools/other.py": "",
             "tools/test_far.py": "import top\n",
             "tools/test_other.py": "import other\n",
             "tools/test_walks.py": "from pathlib import Path\nimport other\nfor f in Path('.').glob('*'):\n    pass\n",
             "tools/test_data.py": "import other\nNAME = 'named.bin'\n",
             "named.bin": "", "loose.bin": ""}
    for name, text in files.items():
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text(text, encoding="utf-8")
    import subprocess
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    subprocess.run(["git", "add", "-A"], cwd=tmp_path, check=True)
    return tmp_path, ["tools/test_far.py", "tools/test_other.py", "tools/test_walks.py", "tools/test_data.py"]


def kept(tree, *changed):
    return carry.keep(tree[0], tree[1], list(changed))[0]


def test_a_fix_two_imports_away_drops_the_pass(tree):
    assert kept(tree, "tools/leaf.py") == {"tools/test_other.py", "tools/test_data.py"}


def test_a_named_data_file_drops_only_its_reader(tree):
    assert kept(tree, "named.bin") == {"tools/test_far.py", "tools/test_other.py"}


def test_a_file_no_test_can_be_linked_to_drops_every_pass(tree):
    assert carry.keep(tree[0], tree[1], ["loose.bin"]) == (set(), "no test can be linked to loose.bin")


@pytest.mark.parametrize("path", ["tools/run_tests.py", "conftest.py", "infra/requirements.txt"])
def test_a_change_to_how_tests_run_drops_every_pass(tree, path):
    assert kept(tree, path) == set()


def test_a_test_that_lists_a_folder_never_keeps_its_pass(tree):
    assert "tools/test_walks.py" not in kept(tree, "tools/leaf.py")


@pytest.mark.parametrize("source", ["p.glob('*.py')", "os.walk(x)", "(ROOT / name).read_text()",
                                    "os.path.join(ROOT, name)", "run(['git', 'ls-files'])", "runpy.run_path(p)", "("])
def test_names_built_at_run_time_are_seen(source):
    assert carry.built_names(source)


def test_a_fixed_path_is_not_built():
    assert not carry.built_names("(ROOT / 'tools' / 'x.py').read_text()\n(tmp_path / name).touch()\n")


def test_the_release_command_keeps_cpu_0_free(monkeypatch):
    import cpu_affinity
    import release
    seen: list = []
    monkeypatch.setattr(cpu_affinity, "avoid_cpu0", lambda: seen.append(1))
    with pytest.raises(SystemExit):
        release.main(["--help"])
    assert seen == [1]


def test_the_number_check_follows_number_code_only():
    from number_checks import registry
    rules = registry.all_rules()
    for path in ("run.py", "infra/lambda/ingest/handler.py", "tools/number_checks/page.py", "build_site.py"):
        assert number_check.makes_numbers(path, rules), path
    for path in ("infra/slay_my_stats/slay_my_stats_stack.py", "tools/detach.py", "tools/release.py", "docs/a.md"):
        assert not number_check.makes_numbers(path, rules), path


def test_the_spend_estimate_counts_a_rebuild_only_when_one_can_happen(tmp_path, monkeypatch):
    monkeypatch.setattr(spend_check, "read_spend", lambda: 2.0)
    said: list = []
    assert spend_check.check(said.append, tmp_path / "log", changed=["dashboard.css", "tools/areas.py"])
    assert not spend_check.check(said.append, tmp_path / "log", changed=["infra/lambda/ingest/handler.py"])
    assert not spend_check.check(said.append, tmp_path / "log", changed=None)
