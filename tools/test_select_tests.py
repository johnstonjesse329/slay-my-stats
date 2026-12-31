"""The changed-file test selector (tools/select_tests.py):  python -m pytest tools/test_select_tests.py"""
import ast
import re
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import run_tests  # noqa: E402
import select_tests as st  # noqa: E402
import ui_checks  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
SCANS = {"rglob", "glob", "iterdir", "walk", "scandir", "listdir"}


def scans_the_tree(source: str) -> bool:
    """A directory scan or a git file listing on a path derived from __file__."""
    tree = ast.parse(source)

    def names(n):
        return {x.id for x in ast.walk(n) if isinstance(x, ast.Name)}

    def rooted(n):   # reaches the repo: a path from __file__, or the folder the runner starts tests in
        return bool(names(n) & taint) or any(
            isinstance(x, ast.Call) and ast.unparse(x.func) in ("Path.cwd", "os.getcwd") for x in ast.walk(n))

    taint = {"__file__"}
    for _ in range(5):
        for n in ast.walk(tree):
            if isinstance(n, ast.Assign) and rooted(n.value):
                taint.update(*(names(t) for t in n.targets))
            if isinstance(n, (ast.For, ast.comprehension)) and rooted(n.iter):
                taint.update(names(n.target))
    for n in ast.walk(tree):
        if isinstance(n, ast.Constant) and n.value in ("ls-files", "ls-tree"):
            return True
        if (isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr in SCANS
                and rooted(n) and ast.unparse(n.func) != "ast.walk"):
            return True
    return False


def test_every_tree_scanning_test_is_on_the_always_list():
    tests = [p.relative_to(ROOT).as_posix() for p in run_tests.discover(ROOT)]
    found = {t for t in tests if t != "tools/test_select_tests.py"
             and scans_the_tree((ROOT / t).read_text(encoding="utf-8"))}
    missing = sorted(found - set(st.ALWAYS) - set(st.NOT_TREE_SCAN))
    assert missing == [], "add to select_tests.ALWAYS (or NOT_TREE_SCAN with the reason)"
    assert sorted((set(st.ALWAYS) | set(st.NOT_TREE_SCAN)) - set(tests)) == [], "stale entry"


def test_page_code_picks_the_page_number_rule_tests():
    tests = [p.relative_to(ROOT).as_posix() for p in run_tests.discover(ROOT)]
    want = {"tools/test_number_checks_page%s.py" % n for n in ("", "_partners", "_run", "_tables")}
    for changed in ("js/render-helpers.js", "site/boot.js"):
        picked, reason = st.select(ROOT, [changed], tests)
        assert reason == "" and want <= set(picked), (changed, sorted(want - set(picked)))


def test_a_js_glob_in_a_helper_counts(tree):
    (tree[0] / "tools" / "helper.py").write_text("FILES = 'js/*.js'\n", encoding="utf-8")
    picked, _ = st.select(tree[0], ["js/a.js"], tree[1])
    assert "tools/test_imports.py" not in picked
    (tree[0] / "tools" / "mid.py").write_text("FILES = 'js/*.js'\n", encoding="utf-8")
    picked, _ = st.select(tree[0], ["js/a.js"], tree[1])
    assert "tools/test_imports.py" in picked


def test_the_detector_sees_a_scan():
    assert scans_the_tree("R = Path(__file__).parent\nfor p in (R / 'js').glob('*.js'):\n    pass\n")
    assert not scans_the_tree("for p in Path(tmp).rglob('*'):\n    pass\n")
    assert scans_the_tree("for p in Path.cwd().rglob('*'):\n    pass\n")
    assert scans_the_tree("R = os.getcwd()\nos.listdir(R)\n")


@pytest.fixture
def tree(tmp_path):
    files = {
        "tools/helper.py": "X = 1\n",
        "tools/mid.py": "import helper\n",
        "tools/cli.py": "pass\n",
        "tools/test_imports.py": "import mid\n",
        "tools/test_path.py": "spec('x', HERE / 'cli.py')\n",
        "tools/test_other.py": "import talk\n",
        "tools/talk.py": "print('see cli.py for usage')\n",
        "build_site.py": "D = ROOT / 'js'\n",
        "tools/test_build.py": "import build_site\n",
    }
    for rel, text in files.items():
        (tmp_path / rel).parent.mkdir(exist_ok=True)
        (tmp_path / rel).write_text(text, encoding="utf-8")
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    return tmp_path, [f for f in files if "/test_" in f]


@pytest.mark.parametrize("changed, want", [
    (["tools/helper.py"], ["tools/test_imports.py"]),       # transitive import
    (["tools/cli.py"], ["tools/test_path.py"]),             # loaded by path
    (["tools/gone.py"], []),                                # deleted, nothing uses it
    (["js/a.js"], ["tools/test_build.py"]),                 # folder read by a module a test loads
    (["tools/test_other.py"], ["tools/test_other.py"]),
])
def test_selection(tree, changed, want):
    picked, reason = st.select(tree[0], changed, tree[1])
    assert (sorted(picked), reason) == (want, "")


def test_a_deleted_module_still_selects_its_importers(tree):
    (tree[0] / "tools" / "helper.py").unlink()
    assert list(st.select(tree[0], ["tools/helper.py"], tree[1])[0]) == ["tools/test_imports.py"]


@pytest.mark.parametrize("path", ["run.py", "tools/conftest.py", "infra/requirements.txt",
                                  "some_data.json", "githooks/pre-commit",
                                  "infra/tests/fixtures/x.gz", "new_thing.py", "new_thing.mjs"])
def test_full_suite(tree, path):
    picked, reason = st.select(tree[0], ["tools/helper.py", path], tree[1])
    assert sorted(picked) == sorted(tree[1]) and path in reason


def test_a_tool_script_selects_what_reaches_the_python_that_starts_it(tree):
    (tree[0] / "tools" / "cli.py").write_text("run(['node', HERE / 'server.mjs'])\n", encoding="utf-8")
    assert st.select(tree[0], ["tools/server.mjs"], tree[1]) == ({"tools/test_path.py": "reaches tools/server.mjs"}, "")
    assert st.select(tree[0], ["tools/unused.mjs"], tree[1]) == ({}, "")


def test_an_unreadable_diff_is_the_full_suite(tree):
    assert len(st.select(tree[0], None, tree[1])[0]) == len(tree[1])


def test_a_module_a_conftest_imports_is_the_full_suite(tree):
    (tree[0] / "tools" / "conftest.py").write_text("import mid\n", encoding="utf-8")
    picked, reason = st.select(tree[0], ["tools/helper.py"], tree[1])   # conftest -> mid -> helper
    assert sorted(picked) == sorted(tree[1]) and "conftest.py" in reason


def test_a_web_file_does_not_walk_past_the_tests_that_load_its_readers(tree):
    (tree[0] / "tools" / "site_user.py").write_text("import build_site\n", encoding="utf-8")
    (tree[0] / "tools" / "test_far.py").write_text("import site_user\n", encoding="utf-8")
    picked, _ = st.select(tree[0], ["js/a.js"], [*tree[1], "tools/test_far.py"])
    assert sorted(picked) == ["tools/test_build.py"]


def test_a_conftest_behind_a_web_file_reader_is_the_full_suite(tree):
    (tree[0] / "tools" / "site_user.py").write_text("import build_site\n", encoding="utf-8")
    (tree[0] / "tools" / "conftest.py").write_text("import site_user\n", encoding="utf-8")
    picked, reason = st.select(tree[0], ["js/a.js"], tree[1])
    assert sorted(picked) == sorted(tree[1]) and "conftest.py" in reason


@pytest.mark.parametrize("changed, runs", [
    (["dashboard.css"], False),
    (["js/a.js", "site/a.html"], False),
    (["docs/a.md"], True),                  # only web files and intent checks were reviewed for NOT_WEB
    (["dashboard.css", "intent-checks/a.json"], False),
    (["intent-checks/a.json"], False),
    (["intent-checks/README.md"], True),
    (["dashboard.css", "docs/a.md"], True),
    (["js/a.js", "tools/helper.py"], True),
])
def test_web_only_changes_skip_the_scans_that_read_no_web_file(tree, changed, runs):
    scan_test = "tools/test_no_detached_process.py"
    picked, _ = st.select(tree[0], changed, [*tree[1], scan_test])
    assert (scan_test in picked) == runs
    assert set(st.NOT_WEB) <= set(st.ALWAYS)


def test_a_stylesheet_change_runs_a_small_part_of_this_repo():
    tests = [p.relative_to(ROOT).as_posix() for p in run_tests.discover(ROOT)]
    picked, reason = st.select(ROOT, ["dashboard.css"], tests)
    assert reason == "" and len(picked) < 45, sorted(picked)
    assert {"infra/tests/test_check_styles.py", "infra/tests/test_sticky_z_index.py",    # style
            "infra/tests/test_whats_new.py"} <= set(picked)                             # page building
    assert not {"tools/test_run_db.py", "tools/test_release.py", "tools/test_run_tests.py",
                "infra/tests/test_ship.py", "infra/tests/test_ingest.py"} & set(picked), "cannot see a stylesheet"


def test_no_scan_left_out_for_web_files_reads_an_intent_check():
    """NOT_WEB is also what an intent check allows to be left out."""
    named = [t for t in st.NOT_WEB if re.search(r"intent[-_]checks", (ROOT / t).read_text(encoding="utf-8"), re.I)]
    assert named == [], "it may read intent-checks/: take it out of NOT_WEB, or give intent checks their own list"


@pytest.fixture(scope="module")
def shared():
    tests = [p.relative_to(ROOT).as_posix() for p in run_tests.discover(ROOT)]
    graph = st.Graph(ROOT, st.py_files(ROOT), [])

    def pick(*changed):
        with pytest.MonkeyPatch.context() as m:
            m.setattr(st, "Graph", lambda *_: graph)
            picked, reason = st.select(ROOT, list(changed), tests)
        assert reason == ""
        return set(picked)
    return pick


def test_an_intent_check_beside_a_stylesheet_adds_only_what_it_needs(shared):
    check = "intent-checks/some-branch.json"
    assert shared("dashboard.css", check) == shared("dashboard.css") | shared(check)
    assert not set(st.NOT_WEB) & {t for t in shared("dashboard.css", check)} - shared("dashboard.css") - shared(check)
    assert len(shared("dashboard.css", check)) < 45


def test_a_stylesheet_keeps_its_narrow_rule_beside_other_files(shared):
    for other in ("tools/brand_new_tool.py", "docs/site-tour.md", "site/pages/x.html"):
        both = shared("dashboard.css", other)
        assert both == shared("dashboard.css") | shared(other), other
        assert {"tools/test_versioned_game_data.py", "infra/tests/test_s3_reads_guard.py"} <= both, other


def test_a_web_file_is_judged_by_itself(tree):
    root = tree[0]
    (root / "tools" / "names_js.py").write_text("D = 'js'\n", encoding="utf-8")
    (root / "tools" / "test_names_js.py").write_text("import names_js\n", encoding="utf-8")
    tests = [*tree[1], "tools/test_names_js.py"]
    for other in ("tools/helper.py", "docs/a.md", "site/pages/a.html"):
        alone = set(st.select(root, [other], tests)[0])
        web = set(st.select(root, ["js/a.js"], tests)[0])
        assert set(st.select(root, ["js/a.js", other], tests)[0]) == web | alone, other
    assert "tools/test_names_js.py" not in st.select(root, ["js/a.js"], tests)[0]
    # site/pages/ keeps the wider rule: the code naming its folder and what loads that code
    (root / "tools" / "names_js.py").write_text("D = 'site'\n", encoding="utf-8")
    assert "tools/test_names_js.py" in st.select(root, ["site/pages/a.html"], tests)[0]
    assert "tools/test_names_js.py" not in st.select(root, ["site/a.html"], tests)[0]


@pytest.mark.parametrize("other", ["tools/local_game_data.py", "conftest.py", "infra/requirements.txt",
                                   "notes.txt", "tools/unlisted.ps1", "infra/slay_my_stats/__init__.py"])
def test_doubt_beside_a_web_file_is_the_full_suite(tree, other):
    picked, reason = st.select(tree[0], ["dashboard.css", other], tree[1])
    assert set(picked) == set(tree[1]) and other in reason


@pytest.mark.parametrize("name, text", [("tools/broken.py", "def (:\n"),
                                        ("tools/conftest.py", "import build_site\n")])
def test_a_broken_source_or_a_conftest_beside_a_web_file_is_the_full_suite(tree, name, text):
    (tree[0] / name).write_text(text, encoding="utf-8")
    for changed in (["js/a.js"], ["js/a.js", "tools/cli.py"]):
        picked, reason = st.select(tree[0], changed, tree[1])
        assert reason and set(picked) == set(tree[1]), changed


def test_every_listed_installer_and_its_tests_exist():
    assert set(st.INSTALLERS) <= set(st.WORKFLOW)
    listed = [*st.INSTALLERS, *(t for tests in st.INSTALLERS.values() for t in tests)]
    assert [f for f in listed if not (ROOT / f).is_file()] == []


def test_a_changed_installer_selects_the_check_that_it_exists(shared):
    for script in st.INSTALLERS:
        assert "tools/test_select_tests.py" in shared(script), script


def test_a_listed_installer_selects_its_tests(shared):
    for script, tests in st.INSTALLERS.items():
        picked = shared(script)
        assert set(tests) <= picked and len(picked) <= len(st.ALWAYS) + 3, (script, sorted(picked))


def test_an_installer_is_a_workflow_file(workflow):
    script = "tools/install_daily_tests.ps1"
    tests = [*workflow[1], "tools/test_daily_tests.py"]
    picked, reason = st.select(workflow[0], ["docs/x.md", script], tests)
    assert reason == "" and {"tools/test_daily_tests.py", "tools/test_release.py"} <= set(picked)


def test_every_test_naming_a_script_is_selected_for_it(monkeypatch):
    tests = [p.relative_to(ROOT).as_posix() for p in run_tests.discover(ROOT)]
    source = {t: (ROOT / t).read_text(encoding="utf-8") for t in tests}
    scripts = subprocess.run(["git", "ls-files", "js/*.js"], cwd=ROOT, capture_output=True, text=True,
                             check=True).stdout.split()
    assert scripts
    graph = st.Graph(ROOT, st.py_files(ROOT), [])    # no script is a .py stem: one parse serves them all
    monkeypatch.setattr(st, "Graph", lambda *_: graph)
    for script in scripts:
        picked = st.select(ROOT, [script], tests)[0]
        missed = [t for t in tests if Path(script).name in source[t] and t not in picked and t not in st.TOOL_TESTS]
        assert missed == [], script
    # read by the script alone, not through page building
    assert "infra/tests/test_jump_bar.py" in st.select(ROOT, ["js/jump-bar.js"], tests)[0]
    assert "tools/test_partners.py" in st.select(ROOT, ["js/partners.js"], tests)[0]


def test_parsing_with_run_py_is_not_page_rendering(tree):
    (tree[0] / "run.py").write_text("D = 'js'\ndef read_js():\n    return D\ndef parse(x):\n    return x\n",
                                    encoding="utf-8")
    (tree[0] / "tools" / "test_parse.py").write_text("import run\nrun.parse(1)\n", encoding="utf-8")
    (tree[0] / "tools" / "test_page.py").write_text("import run\nrun.read_js()\n", encoding="utf-8")
    tests = ["tools/test_parse.py", "tools/test_page.py"]
    assert list(st.select(tree[0], ["js/a.js"], tests)[0]) == ["tools/test_page.py"]
    assert {"build_site", "D", "read_js"} == st.page_names(tree[0])


def test_a_failed_listing_of_new_files_is_no_diff(monkeypatch):
    import ui_checks
    monkeypatch.setattr(ui_checks.subprocess, "run", lambda cmd, **kw: subprocess.CompletedProcess(
        cmd, 1 if "ls-files" in cmd else 0, "a.py\n", ""))
    assert ui_checks.changed_since("x") is None


@pytest.mark.parametrize("path", ["tools/test_timings.json", "tools/test_baseline_failures.json"])
def test_the_runners_recorded_data_selects_only_its_tests(tree, path):
    tests = [*tree[1], "tools/test_run_tests.py", "infra/tests/test_deploy.py"]
    picked, reason = st.select(tree[0], [path], tests)
    assert (sorted(picked), reason) == (["infra/tests/test_deploy.py", "tools/test_run_tests.py"], "")   # plus ALWAYS


RUN_PY = (ROOT / "run.py").read_text(encoding="utf-8")


def _insert(source: str, function: str, code: str) -> str:
    """`source` with `code` as the first statement of a top-level function."""
    node = next(n for n in ast.parse(source).body if getattr(n, "name", None) == function)
    stmt = node.body[1] if isinstance(node.body[0], ast.Expr) and len(node.body) > 1 else node.body[0]
    lines = source.split("\n")
    lines.insert(stmt.lineno - 1, " " * stmt.col_offset + code)
    return "\n".join(lines)


def _replace(old: str, new: str) -> str:
    assert old in RUN_PY, old
    return RUN_PY.replace(old, new, 1)


@pytest.fixture(scope="module")
def real():
    tests = [p.relative_to(ROOT).as_posix() for p in run_tests.discover(ROOT)]
    return tests, st.Graph(ROOT, st.py_files(ROOT), [])


def _pick(monkeypatch, real, edited, base=RUN_PY, changed=("run.py",)):
    tests, graph = real
    monkeypatch.setitem(graph.text, "run.py", edited)
    monkeypatch.setattr(st, "Graph", lambda *_: graph)
    monkeypatch.setattr(st, "base_text", lambda *_: base)
    return st.select(ROOT, list(changed), tests, base="x")


PAGE = _insert(_insert(RUN_PY, "dashboard_body_html", "extra = '<p>one</p>'"),
               "dashboard_body_html", "extra = '<p>two</p>'")


def test_a_page_edit_of_run_py_is_narrow(monkeypatch, real):
    picked, reason = _pick(monkeypatch, real, PAGE)
    assert reason == "" and len(picked) < len(real[0]) / 2, (reason, sorted(picked))
    names = {Path(t).name for t in picked}
    assert {"test_tips.py", "test_whats_new.py", "test_check_styles.py", "test_deploy.py",
            "test_jump_bar.py"} <= names
    assert not set(st.NOT_PAGE) & {t for t, why in picked.items() if why.startswith("always")}


def test_comments_between_definitions_do_not_count(monkeypatch, real):
    edited = PAGE.replace("\ndef parse_run(", "\n# note\n\ndef parse_run(", 1)
    assert _pick(monkeypatch, real, edited)[1] == ""


@pytest.mark.parametrize("edited", [
    _insert(RUN_PY, "parse_run", "extra = 1"),
    _insert(PAGE, "parse_run", "extra = 1"),                                    # page edit plus parser edit
    _insert(RUN_PY, "main", "extra = 1"),
    _replace("PARSER_VERSION = ", "PARSER_VERSION = 1 + "),
    _replace("\nimport ", "\nimport colorsys\nimport "),
    _replace("\ndef build_html(", "\ndef _new_helper():\n    return ''\n\n\ndef build_html("),
    _replace('def dashboard_body_html(subtitle: str = ""', 'def dashboard_body_html(subtitle: str = "x"'),
    _replace("\ndef build_html(", "\ndef build_html(:"),
], ids=["parser", "page+parser", "main", "constant", "import", "new-helper", "signature", "syntax"])
def test_other_edits_of_run_py_are_the_full_suite(monkeypatch, real, edited):
    picked, reason = _pick(monkeypatch, real, edited)
    try:
        ast.parse(edited)
        want = set(real[0]) - set(st.TOOL_TESTS)
    except SyntaxError:     # not a confirmed edit, so the tool tests run too
        want = set(real[0])
    assert set(picked) == want and reason


def test_a_page_helper_that_parser_code_also_calls_is_the_full_suite(monkeypatch, real):
    base = _insert(RUN_PY, "build_html", "extra = strip_prefix('x', 'y')")      # strip_prefix is the parser's too
    picked, reason = _pick(monkeypatch, real, _insert(base, "strip_prefix", "extra = 1"), base=base)
    assert set(picked) == set(real[0]) - set(st.TOOL_TESTS) and reason


def test_an_unreadable_base_of_run_py_is_the_full_suite(monkeypatch, real):
    picked, reason = _pick(monkeypatch, real, PAGE, base=None)
    assert set(picked) == set(real[0]) and "run.py" in reason
    monkeypatch.undo()
    assert st.base_text(ROOT, "no-such-ref", "run.py") is None


def test_a_helper_the_parser_also_uses_is_not_page_only():
    source = ("def esc(x):\n    return x\ndef build_html(r):\n    return esc(r)\n"
              "def dashboard_body_html():\n    return ''\n")
    assert "esc" in st._page_only(st._statements(source), set())
    for extra in ("def parse(x):\n    return esc(x)\n", "T = {'k': esc}\n", "N = 'esc'\n"):
        assert "esc" not in st._page_only(st._statements(source + extra), set()), extra


def test_runner_edits_run_the_runners_tests(real):
    picked, reason = st.select(ROOT, list(st.RUNNER), real[0])
    assert reason == "" and set(st.RUNNER_TESTS) <= set(picked)
    assert "infra/tests/test_ingest.py" not in picked


@pytest.fixture
def workflow(tmp_path):
    files = {
        "tools/release.py": "X = 1\n",
        "tools/other.py": "X = 1\n",
        "docs/x.md": "x\n",
        "tools/test_release.py": "import release\nimport other\nD = 'docs/x.md'\n",
        "tools/test_run_lock.py": "D = 'docs/x.md'\n",
        "tools/test_other.py": "import other\nD = 'docs/x.md'\n",
    }
    for rel, text in files.items():
        (tmp_path / rel).parent.mkdir(exist_ok=True)
        (tmp_path / rel).write_text(text, encoding="utf-8")
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    return tmp_path, [f for f in files if "/test_" in f]


@pytest.mark.parametrize("changed, want", [
    (["docs/x.md"], {"tools/test_other.py"}),
    (["tools/other.py"], {"tools/test_other.py"}),
    (["docs/x.md", "tools/release.py"], {"tools/test_release.py", "tools/test_run_lock.py", "tools/test_other.py"}),
    (["docs/x.md", "tools/test_run_lock.py"], {"tools/test_run_lock.py", "tools/test_other.py"}),
])
def test_tool_tests_run_only_for_a_workflow_change(workflow, changed, want):
    picked, reason = st.select(workflow[0], changed, workflow[1])
    assert reason == "" and set(picked) - set(st.ALWAYS) == want


def test_a_run_py_full_suite_leaves_the_tool_tests_out(workflow, monkeypatch):
    root, tests = workflow
    (root / "run.py").write_text("X = 2\n", encoding="utf-8")
    monkeypatch.setattr(st, "base_text", lambda *_: "X = 1\n")
    picked, reason = st.select(root, ["run.py"], tests)
    assert "run.py" in reason and set(picked) == {"tools/test_other.py"}
    picked, _ = st.select(root, ["run.py", "tools/test_run_lock.py"], tests)
    assert set(picked) == {"tools/test_other.py", "tools/test_run_lock.py"}
    assert set(st.select(root, ["run.py", "tools/release.py"], tests)[0]) == set(tests)


@pytest.mark.parametrize("changed", [None, ["run.py", "tools/local_game_data.py"], ["run.py", "notes.txt"]])
def test_doubt_keeps_the_tool_tests(workflow, changed):
    picked, reason = st.select(workflow[0], changed, workflow[1])
    assert reason and set(picked) == set(workflow[1])


@pytest.mark.parametrize("base", [None, "def (:\n"])
def test_a_run_py_that_cannot_be_checked_keeps_the_tool_tests(workflow, monkeypatch, base):
    root, tests = workflow
    (root / "run.py").write_text("X = 2\n", encoding="utf-8")
    monkeypatch.setattr(st, "base_text", lambda *_: base)
    picked, reason = st.select(root, ["run.py"], tests)
    assert "could not be read" in reason and set(picked) == set(tests)


def test_a_package_file_beside_run_py_keeps_the_tool_tests(workflow, monkeypatch):
    root, tests = workflow
    (root / "run.py").write_text("X = 2\n", encoding="utf-8")
    monkeypatch.setattr(st, "base_text", lambda *_: "X = 1\n")
    picked, reason = st.select(root, ["run.py", "infra/slay_my_stats/__init__.py"], tests)
    assert "package file" in reason and set(picked) == set(tests)


@pytest.mark.parametrize("name, text", [("tools/broken.py", "def (:\n"), ("tools/conftest.py", "import other\n")])
def test_a_broken_source_or_a_conftest_keeps_the_tool_tests(workflow, monkeypatch, name, text):
    root, tests = workflow
    (root / "run.py").write_text("X = 2\n", encoding="utf-8")
    monkeypatch.setattr(st, "base_text", lambda *_: "X = 1\n")
    (root / name).write_text(text, encoding="utf-8")
    for changed in (["tools/other.py"], ["run.py", "tools/other.py"]):
        picked, reason = st.select(root, changed, tests)
        assert reason and set(picked) == set(tests)


# Tools a TOOL_TESTS file reaches without its result depending on them: not followed further either.
_DEPLOY = "a step only a real deploy runs; the tests stub it"
_BROWSER = "a browser check; the tests stub the run"
_REFRESH = "a step of refresh_game_data.py, which the tests stub"
_PATHS = "release_run.py and intent_check.py name it; the tests never run it"


def browser_checks(checks) -> dict:
    """The browser checks, read from ui_checks' own table: each check's script, and the tools those import."""
    local = {p.stem for p in (ROOT / "tools").glob("*.py")}
    scripts = {c.own for c in checks}
    for script in list(scripts):
        imports, _ = st.scan((ROOT / script).read_text(encoding="utf-8"))
        scripts |= {f"tools/{n}.py" for n in imports & local}
    return {f: _BROWSER for f in scripts if f not in st.WORKFLOW}


UNTESTED_BY_HAND = {
    **{f"tools/{n}.py": _DEPLOY for n in ("art_manifest", "build_known_ids", "rebuild_stats", "smoke_site")},
    **{f"tools/{n}.py": _REFRESH for n in (
        "bake_card_chrome", "bake_char_icons", "bake_thumbs", "downscale_art", "downscale_portraits",
        "export_game_data", "extract_card_data", "import_game_data")},
    **{f"tools/{n}.py": _PATHS for n in (
        "build_measured_cards", "preview", "serve_site", "synergy_precision")},
    "tools/build_card_versions.py": "auto_queue.py runs it; its test stubs the run",
}
UNTESTED = {**browser_checks((*ui_checks.CHECKS, ui_checks.CLS_FULL)), **UNTESTED_BY_HAND}


def reached_tools(untested) -> dict:
    """tool -> the file that reaches it, from TOOL_TESTS through imports and paths or module names in strings,
    transitively within tools/. A test file counts only when imported, select_tests.py's strings only pick files, and
    FULL files already run everything."""
    tools = {p.stem: f"tools/{p.name}" for p in (ROOT / "tools").glob("*.py")}
    found, todo = {}, list(st.TOOL_TESTS)
    while todo:
        source = todo.pop()
        imports, strings = st.scan((ROOT / source).read_text(encoding="utf-8"))
        names = set(imports)
        if source != "tools/select_tests.py":
            for s in strings:
                if re.fullmatch(r"[\w./\\-]*\w\.py", s):
                    stem = re.split(r"[/\\]", s)[-1][:-3]
                elif re.fullmatch(r"tools(\.\w+)+", s):
                    stem = s.split(".")[-1]
                else:
                    continue
                if not stem.startswith("test_"):
                    names.add(stem)
        for f in {tools[n] for n in names if n in tools} - set(found):
            if not st._match(f, st.FULL):
                found[f] = source
                if f not in untested:
                    todo.append(f)
    return found


def unlisted(workflow, untested) -> list:
    return sorted(f"{f} (from {by})" for f, by in reached_tools(untested).items()
                  if f not in workflow and f not in untested and f not in st.TOOL_TESTS)


def test_every_tool_a_workflow_test_reaches_is_listed():
    assert unlisted(st.WORKFLOW, UNTESTED) == [], "add to select_tests.WORKFLOW (or UNTESTED with the reason)"
    assert sorted(set(UNTESTED_BY_HAND) - set(reached_tools(UNTESTED))) == [], "stale exception"
    assert sorted(set(UNTESTED) & set(st.WORKFLOW)) == []
    assert [f for f in (*st.WORKFLOW, *st.TOOL_TESTS) if not (ROOT / f).is_file()] == []
    assert run_tests.TOOL_TESTS == st.TOOL_TESTS


def test_browser_checks_come_from_the_check_table():
    """Planted mistake: without its row in ui_checks, a check script is unlisted again; with it, nothing to add."""
    rows = (*ui_checks.CHECKS, ui_checks.CLS_FULL)
    without = {**browser_checks([c for c in rows if c.own != "tools/check_popups.py"]), **UNTESTED_BY_HAND}
    assert any(x.startswith("tools/check_popups.py ") for x in unlisted(st.WORKFLOW, without))
    assert browser_checks(rows)["tools/check_popups.py"] == _BROWSER


def test_a_touched_tool_picks_the_tool_list_guard():
    tests = [p.relative_to(ROOT).as_posix() for p in run_tests.discover(ROOT)]
    for changed in ("tools/brand_new_check.py", "tools/check_popups.py"):
        assert set(st.GUARDS) <= set(st.select(ROOT, [changed], tests)[0]), changed
    assert "checks the lists of tools" not in st.select(ROOT, ["docs/site-tour.md"], tests)[0].values()


@pytest.mark.parametrize("gone", ["tools/release.py", "tools/worktree_setup.py", "tools/cpu_affinity.py"])
def test_the_guard_sees_a_missing_entry(gone):
    assert any(x.startswith(gone) for x in unlisted(set(st.WORKFLOW) - {gone}, UNTESTED))


@pytest.mark.parametrize("changed", ["infra/slay_my_stats/slay_my_stats_stack.py", "infra/lambda/ingest/handler.py",
                                     "tools/rebuild_profiles.py"])
def test_a_change_to_a_release_input_picks_its_checks(real, changed):
    picked, _ = st.select(ROOT, [changed], real[0])
    assert "tools/test_release_inputs.py" in picked


@pytest.mark.parametrize("changed, name", [("js/a.js", "a.js"), ("dashboard.css", "dashboard.css")])
def test_a_web_file_picks_tests_of_a_module_that_names_it(tree, changed, name):
    root = tree[0]
    (root / "tools" / "reader.py").write_text(f"SRC = '{name}'\n", encoding="utf-8")
    (root / "tools" / "test_reader.py").write_text("import reader\n", encoding="utf-8")
    (root / "tools" / "test_other.py").write_text("import os\n", encoding="utf-8")
    picked, reason = st.select(root, [changed], ["tools/test_reader.py", "tools/test_other.py"])
    assert reason == "" and picked == {"tools/test_reader.py": f"reaches tools/reader.py, which names {name}"}
