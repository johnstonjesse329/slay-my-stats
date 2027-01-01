"""How many stored runs' advice rows change with the current run.py against another copy of it.

    python tools/taken_from_file_scan.py --data <copy of the data store> --before <run.py of the old code> [--show TS,TS]

Parses the latest uploaded copy of every stored run with both and compares "help". Read only. Never prints an account id.
"""
import argparse
import gzip
import importlib.util
import json
import logging
import sys
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
MODS = {}


def load(path, name):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


def seat_index(run, doc, account):
    players = doc.get("players") or []
    return next((i for i, p in enumerate(players) if str(p.get("id")) == account), 0)


def uploads(folder):
    """{start_time: latest uploaded copy}."""
    out = {}
    for path in sorted(folder.glob("*.gz"), key=lambda p: p.name):
        with gzip.open(path, "rt", encoding="utf-8") as f:
            for line in f:
                try:
                    doc = json.loads(line)
                except ValueError:
                    continue
                if isinstance(doc, dict):
                    out[doc.get("start_time")] = doc
    return out


def scan(job):
    folder, before, show = job
    logging.disable(logging.CRITICAL)
    for name, path in (("old_run", before), ("new_run", ROOT / "run.py")):
        if name not in MODS:
            MODS[name] = load(path, name)
    counts, found = Counter(), []
    for ts, doc in uploads(Path(folder)).items():
        entries = (doc.get("slay_my_stats_mod") or {}).get("help") if isinstance(doc.get("slay_my_stats_mod"), dict) else None
        if not entries:
            continue
        counts["runs with a help log"] += 1
        rows = {}
        try:
            for name, mod in MODS.items():
                rows[name] = mod.parse_run_data(json.loads(json.dumps(doc)),
                                                steam_id=Path(folder).name, fallback_ts=ts).get("help") or []
        except Exception as e:  # noqa: BLE001 - the type only: a message may name an account
            counts[f"not parsed ({type(e).__name__})"] += 1
            continue
        if rows["old_run"] == rows["new_run"] and str(ts) not in show:
            continue
        diff = [(a, b) for a, b in zip(rows["old_run"], rows["new_run"]) if a != b or str(ts) in show]
        changed = rows["old_run"] != rows["new_run"]
        counts["runs that change"] += changed
        for a, b in zip(rows["old_run"], rows["new_run"]):
            if a != b:
                counts[f"rows that change: {a['kind']}"] += 1
                if a.get("followedCall") != b.get("followedCall"):
                    counts[f"followedCall {a.get('followedCall')} -> {b.get('followedCall')}"] += 1
        keys = ("kind", "floor", "taken", "takenFrom", "modTaken", "followed", "followedCall")
        for a, b in diff:
            if a != b or a["kind"] == "ancient":
                call = a.get("call") or {}
                opts = [o.get("id") if isinstance(o, dict) else o for o in a.get("options") or []]
                pick = call.get("pick", a.get("suggestion"))
                found.append((ts, {k: a.get(k) for k in keys if k in a}, {k: b.get(k) for k in keys if k in b},
                              {"options": opts, "src": call.get("src"), "pick": pick}))
    return counts, found


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", required=True, type=Path)
    ap.add_argument("--before", required=True, type=Path)
    ap.add_argument("--show", default="")
    args = ap.parse_args()
    show = set(filter(None, args.show.split(",")))
    jobs = [(str(p), args.before.resolve(), show) for p in sorted((args.data / "raw").iterdir()) if p.is_dir()]
    total, rows = Counter(), []
    with ProcessPoolExecutor(8) as pool:
        for counts, found in pool.map(scan, jobs):
            total += counts
            rows += found
    for ts, a, b, extra in sorted(rows, key=lambda r: (str(r[0]), r[1]["floor"])):
        print(ts, "\n  before", a, "\n  after ", b, "\n  ", extra)
    print(json.dumps(dict(sorted(total.items())), indent=1))


if __name__ == "__main__":
    main()
