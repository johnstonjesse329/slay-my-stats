"""tools/areas.py: a change runs what it can break, never everything unasked."""
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import areas
import run_tests as rt
import select_tests

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture
def tree(tmp_path):
    files = {"tools/thing.py": "def f():\n    return 1\n",
             "tools/user.py": "import thing\n",
             "tools/test_thing.py": "import thing\n",
             "tools/test_far.py": "import other\n",
             "tools/other.py": "import user\n",
             "infra/x.py": "import thing\n",
             "tools/lonely.py": "",
             "tools/hidden.py": "import lonely\n",
             "tools/test_hidden.py": "import hidden\n",
             "tools/data.json": "{}",
             "dashboard.css": ""}
    for name, text in files.items():
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text(text, encoding="utf-8")
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    subprocess.run(["git", "add", "-A"], cwd=tmp_path, check=True)
    return tmp_path, ["tools/test_thing.py", "tools/test_far.py", "tools/test_hidden.py"]


def picked(tree, *changed):
    root, tests = tree
    return set(areas.pick(root, list(changed), tests)[0])


def test_a_module_runs_its_importers_and_the_own_tests_of_its_users(tree):
    root, tests = tree
    (root / "tools" / "test_user.py").write_text("", encoding="utf-8")   # user.py's own test, importing nothing
    (root / "tools" / "test_on_user.py").write_text("import user\n", encoding="utf-8")
    subprocess.run(["git", "add", "-A"], cwd=root, check=True)
    tests = [*tests, "tools/test_user.py", "tools/test_on_user.py"]
    assert picked((root, tests), "tools/thing.py") == {"tools/test_thing.py", "tools/test_user.py"}


def test_a_module_no_test_imports_runs_the_tests_of_its_users(tree):
    assert picked(tree, "tools/lonely.py") == {"tools/test_hidden.py"}


def test_an_ignore_list_line_runs_only_the_tests_that_read_it(tree):
    """Planted mistake: a test that writes its own .gitignore in a temp repo names the file and must not run."""
    root, tests = tree
    (root / ".gitignore").write_text("x\n", encoding="utf-8")
    for name in ("test_game_builds.py", "test_writes_one.py"):
        (root / "tools" / name).write_text("open('.gitignore', 'w')\n", encoding="utf-8")
    subprocess.run(["git", "add", "-A"], cwd=root, check=True)
    tests += ["tools/test_game_builds.py", "tools/test_writes_one.py"]
    assert picked((root, tests), ".gitignore") == {"tools/test_game_builds.py"}


def test_more_than_a_third_of_the_suite_needs_a_reason():
    picked = {f"t{i}": "why" for i in range(11)}
    assert "11 of 30" in rt.too_many(picked, 30) and "11 file(s): why" in rt.too_many(picked, 30)
    assert rt.too_many(dict(list(picked.items())[:10]), 30) == ""
    assert rt.too_many(picked, 29) == ""


def test_a_style_sheet_runs_no_unit_test_that_merely_scans_it(tree):
    assert picked(tree, "dashboard.css") == set()


def test_a_file_no_test_sees_is_named(tree):
    assert areas.pick(tree[0], ["tools/data.json"], tree[1])[1] == ["tools/data.json"]


def test_unmapped_files_and_conftest_stop_with_their_names():
    assert "brand_new/x.go" in areas.stops(["brand_new/x.go"])[0]
    assert "conftest.py" in areas.stops(["conftest.py"])[0]
    assert areas.stops(["run.py", "js/a.js", "tools/x.py"]) == []


def test_every_guard_of_the_selector_has_its_patterns():
    assert set(select_tests.ALWAYS + select_tests.GUARDS) == set(areas.GUARDS)


def test_all_needs_a_written_reason(capsys):
    for args in (["--all"], ["--all", "--reason", "  "]):
        with pytest.raises(SystemExit):
            rt.main(args)
        assert "--reason" in capsys.readouterr().err


def test_a_change_that_cannot_be_tested_by_areas_stops_and_never_runs_everything(monkeypatch, capsys):
    import ui_checks
    monkeypatch.setattr(ui_checks, "changed_since", lambda *a, **k: ["brand_new/x.go"])
    assert rt.changed_files([], ROOT, "origin/main", False) is None
    assert "brand_new/x.go" in capsys.readouterr().err


def rerun_tree(tmp_path, body):
    f = tmp_path / "infra" / "tests" / "test_flaky.py"
    f.parent.mkdir(parents=True)
    f.write_text(body, encoding="utf-8")
    return ["--root", str(tmp_path), "--baseline", str(tmp_path / "b.json"), "--workers", "1",
            "--all", "--reason", "test"]


def test_one_failed_file_that_passes_alone_counts_and_is_shown(tmp_path, capsys):
    once = ("from pathlib import Path\ndef test_once():\n    m = Path(__file__).with_name('seen')\n"
            "    first = not m.exists()\n    m.write_text('x')\n    assert not first\n")
    assert rt.main(rerun_tree(tmp_path, once)) == 0
    out = capsys.readouterr().out
    assert "PASSED ON RERUN: infra/tests/test_flaky.py" in out and "NEW FAILURE" in out


def test_a_file_that_fails_twice_stays_failed(tmp_path, capsys):
    assert rt.main(rerun_tree(tmp_path, "def test_bad():\n    assert False\n")) == 1
    assert "FAILED AGAIN ON RERUN" in capsys.readouterr().out


def test_the_published_record_rules_run_the_daily_data_check_tests():
    """Its fixtures are a made-up published run, so a new rule in check_published.py can turn them red."""
    tests = ["tools/test_daily_data_check.py", "tools/test_areas.py"]  # without test_check_published: direct only
    picked = areas.pick(ROOT, ["tools/check_published.py"], tests)[0]
    assert "tools/test_daily_data_check.py" in picked
