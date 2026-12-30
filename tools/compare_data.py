"""
tools/compare_data.py -- what differs between two copies of the data store.

    python tools/compare_data.py OLD NEW [--expect REGEX]... [--out rows.jsonl] [--workers N]

OLD and NEW are each a folder laid out like the data store (users/, telemetry/, ...) with listing.json
(tools/daily_data_check.py writes one) or manifest.json in it, or a snapshot folder holding manifest.json
and the store in data/. Every .json and .json.gz file is compared, all fields; raw/, listing.json and
manifest.json are not. Rows of a list are matched by ts, start_time or floor where one names every row once,
else by position. Writes nothing to either side.

--expect names a difference that is meant: a regex that must match all of "<file kind>:<field path>" as the
summary prints it ("month:runs[].records.*"). Such differences are counted apart and do not fail.

Exit 0: no unexpected difference and everything compared. 1: unexpected differences. 2: something was not
compared (each is listed with its reason), or the two cannot be compared.
"""

import argparse
import gzip
import json
import os
import re
import sys
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import cpu_affinity
import measured_diff

DEFAULT_WORKERS = 4
EXAMPLES = 2  # per kind and path
SKIPS_SHOWN = 40  # with --out, which holds them all
LISTS = ("listing.json", "manifest.json")
SUFFIXES = (".json", ".json.gz")
MISSING = "\x00missing"  # a string no published file holds, compared by value in every process
# A dict key that is an id (a number, a month, a game id such as CARD.X) is "*" in a generalized path.
ID_KEY = re.compile(r"\d+|\d{4}-\d{2}|[A-Z][A-Z0-9_]*\.[A-Z0-9_.+]+")


class CannotCompare(Exception):
    pass


def side(folder):
    """(data folder, listed keys, whether the list is a manifest) of one side."""
    folder = Path(folder)
    if not folder.is_dir():
        raise CannotCompare(f"{folder}: no such folder")
    listed = folder / "listing.json"
    if not listed.is_file():
        listed = folder / "manifest.json"
    if not listed.is_file():
        raise CannotCompare(f"{folder}: no file-time list (listing.json or manifest.json)")
    manifest = listed.name == "manifest.json"
    try:
        doc = json.loads(listed.read_bytes())
        keys = doc["objects"] if manifest else doc
        if not isinstance(keys, dict):
            raise ValueError("not an object")
    except (OSError, ValueError, KeyError, TypeError) as e:
        raise CannotCompare(f"{folder}: {listed.name} cannot be read ({type(e).__name__})") from None
    if not keys:
        raise CannotCompare(f"{folder}: {listed.name} is empty")
    root = folder / "data" if manifest and (folder / "data").is_dir() else folder
    return root, set(keys), manifest


def files(root):
    """({key: path} of what is to be compared, [(key, why not)])."""
    found, skipped = {}, []

    def unreadable(e):
        skipped.append((str(e.filename), f"folder cannot be listed ({type(e).__name__})"))

    for folder, folders, names in os.walk(root, onerror=unreadable):
        at = Path(folder).relative_to(root).as_posix()
        if at == ".":
            folders[:] = [f for f in folders if f != "raw"]
            names = [n for n in names if n not in LISTS]
        for name in names:
            key = name if at == "." else f"{at}/{name}"
            if name.endswith(SUFFIXES):
                found[key] = os.path.join(folder, name)
            else:
                skipped.append((key, "unknown type: not .json or .json.gz"))
    return found, skipped


def kind(key):
    """What sort of file a key is, without the player, account or date in it."""
    if measured_diff.MONTH_KEY_RE.match(key):
        return "month"
    parts = key.split("/")
    name = parts[-1].removesuffix(".gz").removesuffix(".json")
    if parts[0] == "users":
        if len(parts) > 2 and parts[1].startswith("_"):
            return f"users/{parts[1]}"  # a folder of the site's own, its files named at random
        if len(parts) == 2:
            return f"users/{name}" if name.startswith("_") else "profile"
        return f"users/*/{name}"
    if parts[0] == "mod":
        return "mod/" + re.sub(r"\.[0-9a-f]{8,}", "", name)
    return parts[0] if len(parts) > 1 else name


def _child(path, k):
    return path + ((f".{k}", ".*" if ID_KEY.fullmatch(str(k)) else f".{k}"),)


def _item(path, name, value):
    return path + ((f"[{value}]" if name is None else f"[{name}={value}]", "[]"),)


def _read(path):
    raw = Path(path).read_bytes()
    return raw, (gzip.decompress(raw) if path.endswith(".gz") else raw)


def compare(job):
    """(key, rows, why not compared) of one file. A side that is None does not hold the file."""
    key, old, new = job
    try:
        if old is None or new is None:
            json.loads(_read(old or new)[1])  # a file that cannot be read is not a known addition
            return key, [{"path": "(file)", "field": "(file)", "change": "added" if old is None else "removed"}], None
        raw_old = Path(old).read_bytes()
        raw_new = Path(new).read_bytes()
        unzip = gzip.decompress if key.endswith(".gz") else bytes
        a = unzip(raw_old)
        b = a if raw_new == raw_old else unzip(raw_new)
        if a == b:
            return key, [], None
        rows = []
        for path, x, y in measured_diff._diff(json.loads(a), json.loads(b), (), keys=("ts", "start_time", "floor"),
                                              strict=True, missing=MISSING, child=_child, item=_item):
            row = {"path": "".join(p[0] for p in path).lstrip(".") or "(root)",
                   "field": "".join(p[1] for p in path).lstrip(".") or "(root)",
                   "change": "added" if x == MISSING else "removed" if y == MISSING else "changed"}
            if x != MISSING:
                row["old"] = x
            if y != MISSING:
                row["new"] = y
            rows.append(row)
        return key, rows, None
    except Exception as e:  # noqa: BLE001 -- whatever stops a file from being compared is listed, never passed over
        return key, [], f"cannot be compared ({type(e).__name__}: {str(e)[:120]})"


def _inside(path, folder):
    path, folder = (os.path.normcase(os.path.realpath(p)) for p in (path, folder))
    return path == folder or path.startswith(folder.rstrip(os.sep) + os.sep)


def _short(value):
    text = json.dumps(value)
    return text if len(text) <= 60 else text[:57] + "..."


def run(args, expect):
    (old_root, old_listed, old_manifest), (new_root, new_listed, new_manifest) = side(args.old), side(args.new)
    if args.out and any(_inside(args.out, folder) for folder in (args.old, args.new, old_root, new_root)):
        raise CannotCompare(f"--out {args.out} is inside OLD or NEW")
    old, old_skips = files(old_root)
    new, new_skips = files(new_root)
    skipped = [(f"OLD {k}", why) for k, why in old_skips] + [(f"NEW {k}", why) for k, why in new_skips]

    # A listed file that is not there is a copy that is not whole, not a removal. A manifest lists what was
    # copied; listing.json also lists store keys that are never downloaded, so only the other side shows it.
    gone = set()
    for label, listed, manifest, here, there in (("OLD", old_listed, old_manifest, old, new),
                                                 ("NEW", new_listed, new_manifest, new, old)):
        for key in sorted(listed - here.keys()):
            if key.endswith(SUFFIXES) and not key.startswith("raw/") and key not in LISTS and (manifest or key in there):
                skipped.append((f"{label} {key}", "listed in its file-time list but not in the folder"))
                gone.add(key)

    jobs = [(key, old.get(key), new.get(key)) for key in sorted((old.keys() | new.keys()) - gone)]
    out = open(args.out, "w", encoding="utf-8") if args.out else None
    groups = {True: Counter(), False: Counter()}  # expected: {(kind, field, change): rows}
    examples, files_in, used = {}, Counter(), set()
    compared = one_sided = 0
    pool = ProcessPoolExecutor(args.workers) if args.workers > 1 else None
    try:
        results = pool.map(compare, jobs, chunksize=8) if pool else map(compare, jobs)
        for key, rows, why in results:
            if why:
                skipped.append((key, why))
                continue
            if key in old and key in new:
                compared += 1
            else:
                one_sided += 1
            what = kind(key)
            for row in rows:
                named = f"{what}:{row['field']}"
                hits = [r for r in expect if r.fullmatch(named)]
                used.update(r.pattern for r in hits)
                group = (what, row["field"], row["change"])
                groups[bool(hits)][group] += 1
                if (group, key) not in files_in:
                    files_in[group, key] = 1
                    files_in[group] += 1
                shown = examples.setdefault(group, [])
                if len(shown) < EXAMPLES:
                    values = " -> ".join(_short(row[s]) if s in row else "(none)" for s in ("old", "new"))
                    shown.append(f"{key} {row['path']}" + ("" if row["path"] == "(file)" else f": {values}"))
                if out:
                    out.write(json.dumps({"file": key, "kind": what, "expected": bool(hits), **row}) + "\n")
        if out:
            for key, why in skipped:
                out.write(json.dumps({"file": key, "skipped": why}) + "\n")
    finally:
        if pool:
            pool.shutdown(cancel_futures=True)
        if out:
            out.close()

    print(f"{compared} file(s) compared, {one_sided} on one side only, {len(skipped)} not compared.")
    for expected, title in ((False, "Unexpected differences"), (True, "Expected differences")):
        found = groups[expected]
        if not found:
            continue
        print(f"\n{title}: {sum(found.values())}")
        for group, n in sorted(found.items()):
            print(f"  {group[0]}:{group[1]}  {group[2]} {n} in {files_in[group]} file(s)")
            for line in examples[group]:
                print(f"      {line}")
    for r in expect:
        if r.pattern not in used:
            print(f"\n--expect matched nothing: {r.pattern}")
    if skipped:
        print(f"\nNot compared: {len(skipped)}")
        shown = skipped[:SKIPS_SHOWN] if args.out else skipped
        for key, why in shown:
            print(f"  {key}: {why}")
        if len(shown) < len(skipped):
            print(f"  and {len(skipped) - len(shown)} more, all in {args.out}")

    unexpected = sum(groups[False].values())
    if skipped or not compared:
        print(f"\nRESULT: INCOMPLETE ({'no file was compared' if not compared else 'not everything was compared'}; "
              f"{unexpected} unexpected difference(s) in what was)")
        return 2
    if unexpected:
        print(f"\nRESULT: DIFFERENT ({unexpected} unexpected difference(s))")
        return 1
    print("\nRESULT: PASS (no unexpected difference)")
    return 0


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("old", metavar="OLD")
    p.add_argument("new", metavar="NEW")
    p.add_argument("--expect", action="append", default=[], metavar="REGEX")
    p.add_argument("--out", metavar="FILE")
    p.add_argument("--workers", type=int, default=DEFAULT_WORKERS, metavar="N")
    args = p.parse_args(argv)
    cpu_affinity.avoid_cpu0()  # the worker processes inherit it
    try:
        return run(args, [re.compile(x) for x in args.expect])
    except CannotCompare as e:
        print(f"Cannot compare: {e}")
    except Exception as e:  # noqa: BLE001 -- a crash must not exit 1, which means "differences"
        print(f"Cannot compare: {type(e).__name__}: {e}")
    return 2


if __name__ == "__main__":
    sys.exit(main())
