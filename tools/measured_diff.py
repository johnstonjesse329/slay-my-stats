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
sys.path.append(str(_ROOT / "tools"))
import blob_cache
import handler

MONTH_KEY_RE = re.compile(r"^users/([^/]+)/\d{4}-\d{2}\.json\.gz$")  # not _seeds or _coop beside them
FIELDS = ("measured", "records", "logCut", "logUnsettled")


def _store(where: str):
    if where.startswith("s3://"):
        return blob_cache.attach(handler.S3Store(where[5:].strip("/"), config=handler.s3_client_config()),
                                 revalidate=True)
    if not Path(where).is_dir():
        sys.exit(f"No folder {where}.")
    return handler.DirStore(where)


def _dotted(path, key):
    return f"{path}.{key}"


def _keyed(path, name, value):
    return f"{path}[{name}={value}]"


def _same(a, b):
    """Equal as JSON: 1, 1.0 and true are three values."""
    return (a == b or a != a) and json.dumps(a, sort_keys=True) == json.dumps(b, sort_keys=True)


def _match_key(old, new, keys):
    """The first of `keys` that names every row of both lists once, or None."""
    for key in keys:
        if all(all(isinstance(x, dict) and isinstance(x.get(key), (int, float, str)) for x in v)
               and len({x[key] for x in v}) == len(v) for v in (old, new)):
            return key
    return None


def _diff(old, new, path, *, keys=("floor",), strict=False, missing=None, child=_dotted, item=_keyed):
    """(path, old, new) of every difference. Floor rows are matched by floor, not by position.

    tools/compare_data.py passes the rest: `keys` to match rows by, `child` and `item` to build paths, and
    `strict`, under which types count, an absent field or row is `missing` (not the same as null), other
    lists are compared by position and matched rows that changed order are reported."""
    if strict:
        if old is not missing and new is not missing and _same(old, new):
            return
    elif old == new:
        return
    how = dict(keys=keys, strict=strict, missing=missing, child=child, item=item)
    if isinstance(old, dict) and isinstance(new, dict):
        for k in sorted(old.keys() | new.keys()):
            yield from _diff(old.get(k, missing), new.get(k, missing), child(path, k), **how)
        return
    if isinstance(old, list) and isinstance(new, list):
        key = _match_key(old, new, keys)
        if key is not None:
            a, b = ({x[key]: x for x in v} for v in (old, new))
            if strict:
                order = [x for x in a if x in b], [x for x in b if x in a]
                if order[0] != order[1]:
                    yield child(path, "(order)"), *order
            for value in sorted(a.keys() | b.keys(), key=lambda v: (type(v).__name__, v)):  # a key may change type
                yield from _diff(a.get(value, missing), b.get(value, missing), item(path, key, value), **how)
            return
        if strict:
            for i in range(max(len(old), len(new))):
                yield from _diff(old[i] if i < len(old) else missing, new[i] if i < len(new) else missing,
                                 item(path, None, i), **how)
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
