"""
Data check: lists runs whose character is empty or missing.

    python tools/check_run_data.py                 # every local profile in local_data/users
    python tools/check_run_data.py PATH [PATH ...] # a profile file (<slug>.json.gz), a month file or a folder

run.py writes `character` as "" when a save has no usable player entry (a run record with no
`players` list, or a player without `character`). The site cannot draw such a run on a
character's page or chart, so boot.js leaves it out of the character list; this check says which
runs they are, so the cause can be looked at. It is a report, not a build blocker: nothing
calls it from the build or the deploy.

A profile file's months are read from the folder beside it (<slug>/YYYY-MM.json.gz); a profile
from before month files has its runs in the file itself. Files starting with "_" (the index,
stats, uploads) are not profiles and are skipped.

Output: one line per run, "EMPTY-CHAR <slug> <file> ts <start time> char=<value>", then
"check_run_data: N runs scanned, M without a character". Exit 1 when M > 0, 2 when a path cannot be read.
"""
import gzip
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def default_dir():
    return Path(os.environ.get("SMS_LOCAL_USERS") or ROOT / "local_data" / "users")


def read(path):
    with gzip.open(path, "rt", encoding="utf-8") as f:
        return json.load(f)


def has_character(run):
    char = run.get("char") if isinstance(run, dict) else None
    return isinstance(char, str) and bool(char.strip())


def files_for(path):
    """(slug, file) pairs holding runs, for a profile file, a month file or a folder."""
    path = Path(path)
    if path.is_dir():
        found = []
        for f in sorted(path.glob("*.json.gz")):
            found += files_for(f)
        return found
    if path.name.startswith("_") or not path.name.endswith(".json.gz"):
        return []
    parent = path.parent
    if parent.name and len(path.name) == len("YYYY-MM.json.gz") and path.name[4] == "-":
        return [(parent.name, path)]   # a month file
    slug = path.name[:-len(".json.gz")]
    found = [(slug, path)]
    found += [(slug, m) for m in sorted((parent / slug).glob("????-??.json.gz"))]
    return found


def scan(paths):
    """Returns (runs scanned, [(slug, file name, ts, char value)])."""
    scanned, bad = 0, []
    for slug, f in [pair for p in paths for pair in files_for(p)]:
        for run in (read(f).get("runs") or []):
            scanned += 1
            if not has_character(run):
                bad.append((slug, f.name, run.get("ts") if isinstance(run, dict) else None,
                            run.get("char", "<missing>") if isinstance(run, dict) else "<not a run>"))
    return scanned, bad


def main(argv):
    paths = argv or [default_dir()]
    try:
        scanned, bad = scan(paths)
    except (OSError, ValueError) as exc:
        print(f"check_run_data: cannot read: {exc}", file=sys.stderr)
        return 2
    for slug, name, ts, char in bad:
        print(f"EMPTY-CHAR {slug} {name} ts {ts} char={char!r}")
    print(f"check_run_data: {scanned} runs scanned, {len(bad)} without a character")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
