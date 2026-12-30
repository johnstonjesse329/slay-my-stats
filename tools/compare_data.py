"""
tools/compare_data.py -- what differs between two copies of the data store.

    python tools/compare_data.py OLD NEW [--expect REGEX]... [--out rows.jsonl] [--workers N]

OLD and NEW are each a folder laid out like the data store (users/, telemetry/, ...) with listing.json
(tools/daily_data_check.py writes one) or manifest.json in it, or a snapshot folder holding manifest.json
and the store in data/. Every .json and .json.gz file is compared, all fields; raw/, listing.json and
manifest.json are not. Rows of a list are matched by ts, start_time or floor where one names every row once,
else by position. Writes nothing to either side.

--expect names a difference that is meant: a regex that must match all of "<file kind>:<field path>" as the
summary prints it ("month:runs[].records.*"). Such differences are counted apart and do not fail. A whole file
added or removed is only covered by a regex that spells out "(file)" ("profile:(file)", not "profile:.*").

A file its side's list names must be in that side's folder, and a file under users/ or mod/ in a folder must be in
the list; otherwise it is not compared. The one exception: with listing.json, the users/ and mod/ kinds
tools/daily_data_check.py never downloads are counted as never downloaded and not compared.

Exit 0: no unexpected difference, and everything but the never-downloaded files compared. 1: unexpected
differences. 2: something was not compared (each is listed with its reason), or the two cannot be compared.
"""

import argparse
import datetime
import gzip
import json
import math
import os
import re
import sys
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import cpu_affinity
import daily_data_check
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


def _is_time(value, manifest):
    """A listing.json value is unix seconds; a manifest.json entry holds an ISO time as "m"."""
    if not manifest:
        return type(value) in (int, float) and math.isfinite(value)
    try:
        datetime.datetime.fromisoformat(value["m"])
    except (KeyError, TypeError, ValueError):
        return False
    return True


def never_downloaded(key):
    """A key of the store that tools/daily_data_check.py lists but never fetches."""
    return key.startswith(("users/", "mod/")) and not daily_data_check.published(key)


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
    if not all(_is_time(v, manifest) for v in keys.values()):
        raise CannotCompare(f"{folder}: {listed.name} holds a value that is not a time")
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
    """A file's JSON bytes. The store's Content-Encoding can leave gzip under a plain .json name."""
    raw = Path(path).read_bytes()
    return gzip.decompress(raw) if path.endswith(".gz") or raw.startswith(b"\x1f\x8b") else raw


def _parse(data):
    """One JSON document, or a file of one per line (cache/benchmark-uploads) as a list."""
    try:
        return json.loads(data)
    except json.JSONDecodeError:
        lines = [line for line in data.split(b"\n") if line.strip()]
        if len(lines) < 2:
            raise
        return [json.loads(line) for line in lines]


def compare(job):
    """(key, rows, why not compared) of one file. A side that is None does not hold the file."""
    key, old, new = job
    try:
        if old is None or new is None:
            _parse(_read(old or new))  # a file that cannot be read is not a known addition
            return key, [{"path": "(file)", "field": "(file)", "change": "added" if old is None else "removed"}], None
        a = _read(old)
        b = a if Path(new).read_bytes() == Path(old).read_bytes() else _read(new)
        if a == b:
            _parse(a)  # the same bytes on both sides can still be a broken file
            return key, [], None
        rows = []
        for path, x, y in measured_diff._diff(_parse(a), _parse(b), (), keys=("ts", "start_time", "floor"),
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
    # copied; listing.json also lists store keys that are never downloaded.
    gone, never = set(), set()
    for label, listed, manifest, here, there in (("OLD", old_listed, old_manifest, old, new),
                                                 ("NEW", new_listed, new_manifest, new, old)):
        for key in sorted(listed - here.keys()):
            if not key.endswith(SUFFIXES) or key.startswith("raw/") or key in LISTS:
                continue
            if not manifest and never_downloaded(key):
                never.add(key)
            else:
                skipped.append((f"{label} {key}", "listed in its file-time list but not in the folder"))
                gone.add(key)
        for key in sorted(here.keys() - listed):
            if key.startswith(("users/", "mod/")):
                skipped.append((f"{label} {key}", "not in its file-time list"))
                gone.add(key)

    jobs = [(key, old.get(key), new.get(key)) for key in sorted((old.keys() | new.keys()) - gone - never)]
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
                hits = [text for text, r in expect if r.fullmatch(named)
                        and (row["field"] != "(file)" or "(file)" in text.replace("\\", ""))]
                used.update(hits)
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
    for text, _ in expect:
        if text not in used:
            print(f"\n--expect matched nothing: {text}")
    if never:
        kinds = ", ".join(f"{k} {n}" for k, n in sorted(Counter(map(kind, never)).items()))
        print(f"\nnever downloaded, not compared: {len(never)} listed file(s) the daily check does not fetch ({kinds})")
    if skipped:
        print(f"\nNot compared: {len(skipped)}")
        shown = skipped[:SKIPS_SHOWN] if args.out else skipped
        for key, why in shown:
            print(f"  {key}: {why}")
        if len(shown) < len(skipped):
            print(f"  and {len(skipped) - len(shown)} more, all in {args.out}")

    unexpected = sum(groups[False].values())
    nothing = not (compared or one_sided)
    if skipped or nothing:
        print(f"\nRESULT: INCOMPLETE ({'no file was compared' if nothing else 'not everything was compared'}; "
              f"{unexpected} unexpected difference(s) in what was)")
        return 2
    if unexpected:
        print(f"\nRESULT: DIFFERENT ({unexpected} unexpected difference(s))")
        return 1
    left = f"; {len(never)} file(s) never downloaded were not compared" if never else ""
    print(f"\nRESULT: PASS (no unexpected difference{left})")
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
        # "(file)" is the name of a whole file in the summary, not a regex group
        return run(args, [(x, re.compile(re.sub(r"(?<!\\)\(file\)", r"\\(file\\)", x))) for x in args.expect])
    except CannotCompare as e:
        print(f"Cannot compare: {e}")
    except Exception as e:  # noqa: BLE001 -- a crash must not exit 1, which means "differences"
        print(f"Cannot compare: {type(e).__name__}: {e}")
    return 2


if __name__ == "__main__":
    sys.exit(main())
