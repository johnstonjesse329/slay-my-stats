"""tools/check_domains.py: every tracked file has a domain, and what `ready` and `release.py run` do with the map."""
import subprocess
from pathlib import Path
from unittest import mock

import pytest

import check_domains as cd
import release
import release_run
import run_tests
import select_tests as st

ROOT = Path(__file__).resolve().parents[1]


def tracked():
    out = subprocess.run(["git", "ls-files", "-z"], cwd=ROOT, capture_output=True, check=True,
                         stdin=subprocess.DEVNULL).stdout.decode("utf-8")
    return [p for p in out.split("\0") if p]


def test_every_tracked_file_has_a_domain():
    assert cd.unmapped(tracked()) == [], "map these in tools/check_domains.py"


def test_this_test_runs_in_every_run():
    assert "tools/test_check_domains.py" in st.ALWAYS and "tools/test_check_domains.py" not in st.TOOL_TESTS


@pytest.mark.parametrize("path, domain", [
    ("dashboard.css", "styling"), ("site/pages/x.css", "styling"), ("js/new.js", "page"),
    ("site/whats-new/a.html", "page"), ("docs/a.md", "docs"), ("README.md", "docs"), ("intent-checks/a.json", "docs"),
    ("tools/a.md", "full"), ("site/a.json", "full"), ("run.py", "full"), ("infra/lambda/ingest/handler.py", "full"),
    ("docs/a.py", "full"), ("new_folder/a.js", None), ("new.css", None),
])
def test_domains(path, domain):
    assert cd.domain_of(path) == domain


def test_light_only():
    assert cd.light_only(["dashboard.css", "js/a.js", "docs/a.md"])
    assert not cd.light_only([])
    assert not cd.light_only(["js/a.js", "infra/lambda/ingest/handler.py"])
    assert not cd.light_only(["js/a.js", "new_folder/a"])


def scope(files, mapped=True):
    with mock.patch.object(release, "domain_map", lambda *a: cd if mapped else None):
        return release_run.suite_scope(ROOT, "base", "tip", files)


def test_what_a_release_runs():
    assert scope(["dashboard.css"]) == ["styling"]
    assert scope(["js/a.js", "docs/a.md"]) == ["docs", "page"]
    assert scope(["js/a.js", "infra/lambda/ingest/handler.py"]) == ["full", "page"]   # picked from the changes too
    assert scope(["card_versions.json"]) == ["full"]
    assert scope(["new_folder/a"], mapped=False) is None
    with pytest.raises(release_run.Stop, match="new_folder/a.*coordinator"):
        scope(["js/a.js", "new_folder/a"])


def test_the_upload_path_is_full():
    assert {p: cd.domain_of(p) for p in release_run.UPLOAD_FILES if cd.domain_of(p) != "full"} == {}


def test_the_map_is_read_from_the_commit_being_released(tmp_path):
    def git(*args):
        subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *args], cwd=tmp_path, check=True,
                       capture_output=True, stdin=subprocess.DEVNULL)

    git("init", "-q")
    git("commit", "-q", "--allow-empty", "-m", "none")
    assert release.domain_map(tmp_path, "HEAD") is None
    assert release_run.suite_scope(tmp_path, "HEAD", "HEAD", ["js/a.js"]) is None
    (tmp_path / "tools").mkdir()
    own = (ROOT / "tools" / "check_domains.py").read_text(encoding="utf-8").replace('("styling", True, (', '("styling", True, ("new_folder/*", ')
    (tmp_path / "tools" / "check_domains.py").write_text(own, encoding="utf-8")
    git("add", "-A")
    git("commit", "-q", "-m", "map")
    assert cd.domain_of("new_folder/a") is None
    assert release_run.suite_scope(tmp_path, "HEAD", "HEAD", ["new_folder/a"]) == ["styling"]


def test_an_error_deciding_is_never_the_full_suite():
    with mock.patch.object(cd, "domain_of", side_effect=RuntimeError):
        assert scope(["js/a.js"]) == ["areas unknown"]


def test_a_changed_page_file_keeps_the_test_naming_it():
    """Planted mistake: a pick without the test that names the file must not pass."""
    tests = [p.relative_to(ROOT).as_posix() for p in run_tests.discover(ROOT)]
    picked, reason = st.select(ROOT, ["js/partners.js"], tests)
    assert reason == "" and "tools/test_partners.py" in picked and len(picked) < len(tests)
    full, why = st.select(ROOT, ["js/partners.js", "infra/lambda/ingest/handler.py", "new_folder/a"], tests)
    assert why and set(full) == set(tests)
