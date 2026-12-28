"""
tools/measured_diff.py -- what a re-read of the stored logs changed.

    python tools/measured_diff.py <old> <new>

Each side is a folder laid out like the data store (local_data/, or a --backup-dir of
tools/rebuild_profiles.py) or s3://<bucket>. Every month file of <old> is compared with the
same one in <new>, so put the backup first: months only in <new> are not looked at.
Prints one JSON line per changed field of a run's measured, records and logCut
(slug, ts, path, old, new), and a total on stderr. Writes nothing to either side.
"""

import json
import re
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(_ROOT), str(_ROOT / "infra" / "lambda" / "ingest")]  # the handler imports run.py
import handler

MONTH_KEY_RE = re.compile(r"^users/([^/]+)/\d{4}-\d{2}\.json\.gz$")  # not _seeds or _coop beside them
FIELDS = ("measured", "records", "logCut")


def _store(where: str):
    if where.startswith("s3://"):
        return handler.S3Store(where[5:].strip("/"), config=handler.s3_client_config())
    if not Path(where).is_dir():
        sys.exit(f"No folder {where}.")
    return handler.DirStore(where)


def _diff(old, new, path):
    """(path, old, new) of every difference. Floor rows are matched by floor, not by position."""
    if old == new:
        return
    if isinstance(old, dict) and isinstance(new, dict):
        for k in sorted(old.keys() | new.keys()):
            yield from _diff(old.get(k), new.get(k), f"{path}.{k}")
        return
    if all(isinstance(v, list) and all(isinstance(x, dict) and "floor" in x for x in v) for v in (old, new)):
        a, b = ({x["floor"]: x for x in v} for v in (old, new))
        for floor in sorted(a.keys() | b.keys()):
            yield from _diff(a.get(floor), b.get(floor), f"{path}[floor={floor}]")
        return
    yield path, old, new


def changes(old_store, new_store, keys):
    """One dict per changed field, a month at a time."""
    for key in sorted(keys):
        m = MONTH_KEY_RE.match(key)
        if not m:
            continue
        sides = []
        for store in (old_store, new_store):
            got = store.get(key)
            sides.append({r["ts"]: r for r in handler._unpack(got[0])["runs"]} if got else {})
        old, new = sides
        for ts in sorted(old.keys() | new.keys()):
            for field in FIELDS:
                for path, a, b in _diff(old.get(ts, {}).get(field), new.get(ts, {}).get(field), field):
                    yield {"slug": m[1], "ts": ts, "path": path, "old": a, "new": b}


def _keys(where: str, store):
    if where.startswith("s3://"):
        return store.list("users/")
    root = Path(where)
    return [p.relative_to(root).as_posix() for p in (root / "users").rglob("*.json.gz")]


def main(argv=None):
    args = sys.argv[1:] if argv is None else argv
    if len(args) != 2:
        sys.exit(__doc__)
    old, new = _store(args[0]), _store(args[1])
    fields, runs = 0, set()
    for row in changes(old, new, _keys(args[0], old)):
        print(json.dumps(row))
        fields += 1
        runs.add((row["slug"], row["ts"]))
    print(f"{len(runs)} run(s) changed, {fields} field(s).", file=sys.stderr)


if __name__ == "__main__":
    main()
