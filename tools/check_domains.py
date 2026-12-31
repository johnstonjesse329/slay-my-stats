"""Which check domain owns each file of the repo. Stdlib only.

Every tracked file has a domain. Membership is by folder, so a new file in a known folder joins by itself. A file in no
domain is "unmapped": release.py `ready` refuses a branch that changes one, and `release.py run` stops on one, until the
coordinator maps it here. A release whose files are all in light domains runs only the tests its changes pick; any
other release runs the full suite. A file matching both a full and a light domain is full.
"""
from __future__ import annotations

from fnmatch import fnmatchcase

# The browser checks' own files: every script and own_files entry of tools/ui_checks.py CHECKS, and nothing else
# (tools/test_page_checks.py holds the two equal). A change to one runs every page check (ui_checks.select).
# ui_checks.py itself and helpers that other tools also use stay full.
PAGE_CHECKS = tuple(f"tools/check_{n}.py" for n in (
    "bundle_smoke", "charts", "cls", "daily_only", "keyboard", "layout_shift", "nav_overlap", "numbers", "overflow",
    "partners_sections", "phone_tables", "polish", "popups", "portraits", "run_link", "sibling_pages", "table_clip",
)) + ("tools/partners_pages.py", "tools/stall_server.mjs")

# (domain, light, patterns), in order: the first match wins, except that "full" is looked at before every other.
# "*" crosses folders.
DOMAINS = (
    ("page_checks", True, PAGE_CHECKS),
    ("styling", True, ("dashboard.css", "site/*.css")),
    ("page", True, ("js/*", "site/*")),
    ("docs", True, ("docs/*", "*.md", "images/*", "intent-checks/*")),
    ("full", False, ("infra/*", "tools/*", "*.py", "*.json",
                     ".gitattributes", ".gitignore", "LICENSE", "githooks/*", ".claude/*",
                     "encounter_art/*", "vendor/*", "output/*",
                     # the signed-in upload path (release_run.UPLOAD_FILES)
                     "site/upload.js", "site/pages/upload.html", "site/boot.js")),
)
# Patterns of "full" that do not reach these: an intent check is JSON, and stays light, and so do the page checks.
FULL_EXCEPT = ("intent-checks/*", *PAGE_CHECKS)


def _match(path: str, patterns) -> bool:
    return any(fnmatchcase(path, p) for p in patterns)


def domain_of(path: str) -> str | None:
    """The domain that owns `path` (repo-relative, forward slashes), or None."""
    if not _match(path, FULL_EXCEPT) and any(name == "full" and _match(path, pats) for name, _, pats in DOMAINS):
        return "full"
    return next((name for name, light, pats in DOMAINS if light and _match(path, pats)), None)


def unmapped(files) -> list[str]:
    return [f for f in files if domain_of(f) is None]


def light_only(files) -> bool:
    """Whether there are files and every one is in a light domain."""
    light = {name for name, is_light, _ in DOMAINS if is_light}
    return bool(files) and all(domain_of(f) in light for f in files)


def unmapped_message(files: list[str]) -> str:
    return (f"no check domain owns {', '.join(files)}. This goes to the coordinator to be mapped in "
            "tools/check_domains.py")
