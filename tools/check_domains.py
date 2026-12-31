"""Which check domain owns each file of the repo. Stdlib only.

Every tracked file has a domain. Membership is by folder, so a new file in a known folder joins by itself. A file in no
domain is "unmapped": release.py `ready` refuses a branch that changes one, and `release.py run` stops on one, until the
coordinator maps it here. A release whose files are all in light domains runs only the tests its changes pick; any
other release runs the full suite. A file matching both a full and a light domain is full.
"""
from __future__ import annotations

from fnmatch import fnmatchcase

# (domain, light, patterns), in order: the first match wins, except that "full" is looked at before every other.
# "*" crosses folders.
DOMAINS = (
    ("styling", True, ("dashboard.css", "site/*.css")),
    ("page", True, ("js/*", "site/*")),
    ("docs", True, ("docs/*", "*.md", "images/*", "intent-checks/*")),
    ("full", False, ("infra/*", "tools/*", "*.py", "*.json",
                     ".gitattributes", ".gitignore", "LICENSE", "githooks/*", ".claude/*",
                     "encounter_art/*", "vendor/*", "output/*",
                     # the signed-in upload path (release_run.UPLOAD_FILES)
                     "site/upload.js", "site/pages/upload.html", "site/boot.js")),
)
# Patterns of "full" that do not reach into this folder: an intent check is JSON, and stays light.
FULL_EXCEPT = ("intent-checks/*",)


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
