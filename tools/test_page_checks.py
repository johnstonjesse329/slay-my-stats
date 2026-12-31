"""The page_checks domain (tools/check_domains.py): its files are the browser checks' own, a change to one runs every
check, and a check that does not load or is dropped from the table fails here.

Not covered: a check that runs and always passes. No test runs each check against a page it has to reject."""
import shutil
import sys
from pathlib import Path

import pytest

import check_domains as cd
import select_tests as st
import ui_checks as uc

ROOT = Path(__file__).resolve().parents[1]
ALL = {c.name for c in uc.CHECKS}
BY_NAME = pytest.mark.parametrize("check", uc.CHECKS, ids=lambda c: c.name)


def table_gaps(table):
    """What differs between the domain's files and the files of `table`."""
    return set(cd.PAGE_CHECKS) ^ ({f for c in table for f in (c.own, *c.own_files)} - {"tools/stall_server.mjs"})


def test_the_domain_is_the_tables_files():
    assert table_gaps(uc.CHECKS) == set()
    assert {cd.domain_of(f) for f in cd.PAGE_CHECKS} == {"page_checks"}
    assert cd.light_only(list(cd.PAGE_CHECKS))
    assert all((ROOT / f).is_file() for f in cd.PAGE_CHECKS)


@BY_NAME
def test_a_check_removed_from_the_table_is_seen(check):
    assert table_gaps([c for c in uc.CHECKS if c is not check])


def test_a_helper_another_tool_uses_stays_full():
    assert cd.domain_of("tools/stall_server.mjs") == "full"
    assert "tools/stall_server.mjs" not in uc.CHECK_FILES
    assert set(uc.select(["tools/stall_server.mjs"]).picked) == {"run_link"}


def test_what_decides_a_release_stays_full():
    for name in ("release", "release_run", "select_tests", "check_domains", "deploy", "export_check", "run_tests",
                 "ui_checks"):
        assert cd.domain_of(f"tools/{name}.py") == "full", name


@pytest.mark.parametrize("path", cd.PAGE_CHECKS)
def test_a_changed_check_file_runs_every_check_whole(path):
    sel = uc.select([path])
    assert set(sel.picked) == ALL and set(sel.pages.values()) == {None}
    assert all(uc.affects(uc.Job.whole(c), path) for c in uc.CHECKS)    # so no earlier pass is reused


def test_these_guards_run_with_the_domain():
    assert "tools/test_page_checks.py" in st.GUARDS
    assert {"infra/tests/test_deploy.py", "tools/test_check_domains.py"} <= set(st.ALWAYS)


@pytest.fixture(scope="module")
def copied_tools(tmp_path_factory):
    root = tmp_path_factory.mktemp("checks")
    shutil.copytree(ROOT / "tools", root / "tools", ignore=shutil.ignore_patterns("__pycache__", "power_curve"))
    return root


@BY_NAME
def test_a_check_loads(check):
    compile((ROOT / check.own).read_bytes(), check.own, "exec")
    __import__(Path(check.script).stem)


@BY_NAME
@pytest.mark.parametrize("breakage", ["def (:", "import no_such_module_planted"], ids=["syntax", "import"])
def test_the_runner_fails_a_broken_check(copied_tools, check, breakage):
    script = copied_tools / check.own
    good = script.read_bytes()
    lines = good.decode("utf-8").splitlines()
    at = next(i for i, line in enumerate(lines) if line.startswith("if __name__"))
    lines.insert(at, breakage)
    script.write_text("\n".join(lines), encoding="utf-8")
    try:
        got = uc.run_one(uc.Job.whole(check), None, copied_tools, sys.executable, timeout=60)
    finally:
        script.write_bytes(good)
    assert got.status == "FAILED", got.err[-500:]
    # An unbroken check can fail too (no dist/), so the failure has to be the planted one.
    assert ("SyntaxError" if breakage == "def (:" else "no_such_module_planted") in got.err, got.err[-500:]
