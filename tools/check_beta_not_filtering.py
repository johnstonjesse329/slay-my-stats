"""Fails when code reads the beta-build list to leave runs out.

    python tools/check_beta_not_filtering.py

The rule: a beta build is a normal build. Its runs are shown, counted, ranked and studied like any
other. tools/game_builds_policy.json's "beta" list (and builds.json's `beta` flag) is information only:
a label and a way to pick which game-data snapshot the aggregate pages draw. Nothing may use it to
untick a build, hold a run back, or drop a run from a count, a benchmark or a study.

This scans the code that handles runs (js/, site/, run.py, the ingest Lambda, build_site.py, and the
tools that are not game-data tooling) for the ways that list is read. A line that reads it for
information only carries `beta-info-ok` and says why. tools/game_builds.py, refresh_game_data.py
and build_watch.py work on game-data snapshots, not runs, and are not scanned.
The browser check (tools/browser_checks/test_default_view_shows_all_runs.py) and the unit tests prove the behaviour;
this keeps the code from growing a new read of the list.
"""
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SKIP_FILES = {"tools/game_builds.py", "tools/refresh_game_data.py", "tools/build_watch.py",
              "tools/game_data_resolver.py", "tools/check_beta_not_filtering.py",
              "tools/deploy.py", "tools/build_known_ids.py"}
# How the list is read: the policy key, the helper functions, the JS set, a JS field.
READS = re.compile(r"""\[\s*["']beta["']\s*\]|\.get\(\s*["']beta["']|\bis_beta\s*\(|\bbeta_builds\b|\b_beta_builds\b"""
                   r"""|\bexcluded_beta\b|\bINCLUDE_BETA\b|\bbetaBuilds\b|\??\.beta\b|\bbeta\s*:\s*true\b"""
                   r"""|\bversionStatus\b""")
# A run's versionStatus ("unverified" until its game version is confirmed) is a label: runs are published
# and counted either way. A line that writes or draws the label carries `beta-info-ok`.
FIX = ("a beta build is a normal build: never filter, untick, hold or count runs by the beta list. Show or label it at most; "
       "if the line only reads it for information, add `beta-info-ok` and the reason.")


def files():
    pats = ("js/*.js", "site/*.js", "run.py", "build_site.py", "infra/lambda/ingest/*.py", "tools/*.py")
    for pat in pats:
        for p in sorted(ROOT.glob(pat)):
            rel = p.relative_to(ROOT).as_posix()
            if rel in SKIP_FILES or p.name.startswith("test_") or p.name.startswith("check_"):
                continue
            yield rel, p


def problems(items=None):
    out = []
    for rel, p in (items if items is not None else files()):
        for n, line in enumerate(p.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
            code = line.split("//")[0] if rel.endswith(".js") else line.split("#")[0]
            if READS.search(code) and "beta-info-ok" not in line:
                out.append(f"{rel}:{n}: {line.strip()[:120]}")
    return out


def main():
    found = problems()
    if found:
        print("check_beta_not_filtering: code reads the beta list.\n  " + FIX)
        print("\n".join("  " + f for f in found))
        return 1
    print("check_beta_not_filtering: OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
