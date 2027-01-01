"""Which tests a change runs: only those that see the files it touches, plus the tree guards that scan them.
Stdlib only. The full suite is never picked here; it needs an explicit --all.

For each changed file, in this order:
1. a test file runs itself;
2. the tests that directly import or name it;
3. if none does, the tests of the modules that import or name it (one step, not the whole import graph);
4. if none does, nothing but the guards, and the file is printed as covered by no test.
A page file uses the selector's page rules (select_tests.select), which already follow how pages are rendered.
A file no check domain owns, or one that changes every test (conftest, requirements), stops the run with its name.
"""
from __future__ import annotations

from fnmatch import fnmatchcase
from pathlib import Path

import check_domains
import select_tests

PAGE = ("js/*.js", "site/*.js", "site/*.html")
# A style sheet cannot change what a unit test computes: its guards and the page checks (tools/ui_checks.py) cover it.
STYLES = ("dashboard.css", "site/*.css")
# The tests that read the repo's own ignore list. Many others name ".gitignore" only to write one in a temp repo.
IGNORE_READERS = ("tools/test_game_builds.py", "tools/test_number_checks_coverage.py", "tools/test_preview.py")
TEXT = ("docs/*", "*.md", "images/*", "intent-checks/*")          # seen only by a test that names the file
EVERY_TEST = ("conftest.py", "*/conftest.py", "*requirements*")

# Each guard of select_tests.ALWAYS -> the changed files that can turn it red. tools/test_areas.py holds the two
# lists equal, so a new guard cannot be left out by silence.
GUARDS = {
    "tools/test_check_domains.py": ("*",),
    "infra/tests/test_check_styles.py": ("*.css", "js/*", "site/*", "run.py", "tools/check_style*"),
    "infra/tests/test_cost_explorer_guard.py": ("tools/*.py",),
    "infra/tests/test_deploy.py": ("js/*", "site/*", "tools/check_*.py"),
    "infra/tests/test_dread_icon_labels.py": ("js/*.js",),
    "infra/tests/test_in_site_links.py": ("run.py", "build_site.py", "js/*", "site/*"),
    "infra/tests/test_modded.py": ("run.py", "infra/lambda/*.py", "tools/*.py"),
    "infra/tests/test_month_fetch_options.py": ("js/*.js", "site/*.js"),
    "infra/tests/test_no_syntax_warnings.py": ("infra/lambda/*.py",),
    "infra/tests/test_s3_reads_guard.py": ("tools/*.py",),
    "infra/tests/test_secrets_not_in_lambda_env.py": ("infra/slay_my_stats/*", "infra/lambda/*", "infra/app.py"),
    "infra/tests/test_spirenet.py": ("infra/tests/*", "infra/lambda/*digest*", "*spirenet*"),
    "infra/tests/test_sticky_z_index.py": ("*.css",),
    "tools/power_curve/test_derive_telemetry.py": ("run.py", "infra/lambda/*.py", "tools/power_curve/*.py", "tools/log_health_report*"),
    "tools/test_check_beta_not_filtering.py": ("*.py", "js/*"),
    "tools/test_command_contract.py": ("*.py", ".claude/*", "githooks/*"),
    "tools/test_local_game_data.py": ("tools/power_curve/*", "tools/local_game_data*"),
    "tools/test_no_detached_process.py": ("tools/*.py",),
    "tools/test_number_checks_base.py": ("tools/number_checks/*",),
    "tools/test_versioned_game_data.py": ("tools/*.py",),
    "tools/test_select_tests.py": ("tools/*.py",),
}


def _match(path: str, patterns) -> bool:
    return any(fnmatchcase(path, p) for p in patterns)


class CannotPick(Exception):
    """This change cannot be tested by areas; the message says why."""


def guard_needed(test: str, changed) -> bool:
    """A guard with no entry runs always, and so does every guard when nothing is named as changed."""
    return not changed or any(_match(f, GUARDS.get(test, ("*",))) for f in changed)


def stops(changed) -> list[str]:
    """Why this change cannot be tested by areas, one line per file; empty when it can."""
    out = [f"{f}: no check domain owns it (map it in tools/check_domains.py)" for f in check_domains.unmapped(changed)]
    return out + [f"{f}: it changes every test, so only an --all run the owner asks for covers it"
                  for f in changed if _match(f, EVERY_TEST)]


def pick(root: Path, changed: list[str], tests: list[str], base: str | None = None) -> tuple[dict, list[str]]:
    """(test file -> why, changed files no test sees)."""
    graph = select_tests.Graph(root, select_tests.py_files(root), changed)
    known = set(tests)
    picked: dict = {}
    unseen: list = []

    def add(found, why):
        for t in found:
            picked.setdefault(t, why)

    def naming(name):
        return {f for f, strings in graph.strings.items() if any(s.split("/")[-1].split("\\")[-1] == name for s in strings)}

    def direct_imports(test):
        """What a test reaches without a step: a test file it imports counts as part of it."""
        return [o for stem, who in graph.users.items() if test in who
                for o in known if Path(o).stem == stem and o != test]

    def own(path):
        return {t for t in known if Path(t).name == f"test_{Path(path).stem}.py"} if path.endswith(".py") else set()

    def users(path):
        out = naming(Path(path).name)
        if path.endswith(".py"):
            out |= graph.users.get(Path(path).stem, set())
        return out - {path, "tools/select_tests.py", "tools/areas.py"}

    page = [f for f in changed if _match(f, PAGE)]
    if page:
        seen, _ = select_tests.select(root, page, tests, base=base)
        if _:
            raise CannotPick(f"the page tests cannot be worked out ({_}): fix that first")
        add([t for t, why in seen.items() if not why.startswith("always")], "sees a changed page file")
    for path in changed:
        if path in known:
            add([path], "changed")
            continue
        if path in page or _match(path, STYLES) or path.endswith("/__init__.py"):
            continue
        if path == ".gitignore":
            add(known & set(IGNORE_READERS), "reads the repo's ignore list")
            continue
        direct = users(path)
        found = direct & known
        add(found, f"imports or names {path}")
        if _match(path, TEXT):
            continue
        named = own(path) | {t for m in direct - known for t in own(m)}
        add(named, f"the own test of {path} or of a file using it")
        if not found:   # nothing imports it by name: every test of what uses it, one step
            via = {t for m in direct - known for t in users(m) & known}
            add(via, f"tests a user of {path}")
            found = via | named
        if not found:
            unseen.append(path)
    for t in known:   # a test built on a picked test file runs with it
        if t not in picked and any(o in picked for o in direct_imports(t)):
            picked[t] = "imports a picked test file"
    for t in select_tests.ALWAYS + select_tests.GUARDS:
        if t in known and guard_needed(t, changed):
            picked.setdefault(t, "guard that scans a changed file")
    return picked, unseen
