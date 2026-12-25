"""Data for the Hall of Fame mock-up (tools/hall_of_fame_mockup.py).

Reads the published player files in local_data/users/ (<slug>/YYYY-MM.json.gz; names from
_index.json.gz, only players listed there), writes one JSON and prints each feat's winner, the
eligible and covered counts, each record's top 10 runs, and the flawless final boss list checked
against _showcase.json.gz.

Eligible for the feats and A10: a won standard or dread run that run.run_is_assisted does not
flag. The flawless final boss list takes wins in every mode, assisted ones still left out. Other
mods never drop a run. Each record lists the top 10 runs (a player may repeat), ties earliest
run first; a run without the figure is not in that record.

    python tools/hall_of_fame_data.py [--users DIR] [--out FILE]
"""
import argparse
import gzip
import json
import re
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import run as run_py  # noqa: E402

CHARS = ["DEFECT", "FOOL", "IRONCLAD", "NECROBINDER", "REGENT", "SILENT"]
MODES = ("standard", "dread")
MONTH = re.compile(r"\d{4}-\d{2}\.json\.gz")
TOP = 10


def load(path):
    with gzip.open(path, "rt", encoding="utf-8") as f:
        return json.load(f)


def mode_of(r):
    return r.get("mode") or "standard"


def eligible(r):
    return bool(r.get("won")) and mode_of(r) in MODES and not run_py.run_is_assisted(r)


def record(r, key):
    return ((r.get("records") or {}).get(key) or {}).get("n")


# (key, section, label, figure of a run or None, True when the largest wins)
FEATS = [
    ("deck_big", "all", "Biggest winning deck", lambda r: len(r.get("finalDeck") or []) or None, True),
    ("deck_small", "all", "Smallest winning deck", lambda r: len(r.get("finalDeck") or []) or None, False),
    ("fastest", "all", "Fastest win", lambda r: r.get("mins") or None, False),
    ("damage", "mod", "Most damage in a turn", lambda r: record(r, "damageInTurn"), True),
    ("hit", "mod", "Biggest card hit", lambda r: record(r, "largestHit"), True),
    ("block", "mod", "Most Block in a turn", lambda r: record(r, "blockInTurn"), True),
    ("cards", "mod", "Most cards played in a turn", lambda r: record(r, "cardsInTurn"), True),
    ("energy", "mod", "Most energy in a turn", lambda r: record(r, "energyInTurn"), True),
]


def flawless(r):
    fights = r.get("fights") or []
    if not r.get("won") or not fights:
        return False
    last = fights[-1]
    return last.get("type") == "boss" and bool(last.get("won")) and last.get("dmg") == 0


def ends_on_won_boss(r):
    fights = r.get("fights") or []
    last = fights[-1] if fights else {}
    return last.get("type") == "boss" and bool(last.get("won"))


def read_runs(users):
    names = {p["slug"]: p.get("name") or p["slug"] for p in load(users / "_index.json.gz")["players"]}
    runs = {}
    for slug in sorted(names):
        for path in sorted((users / slug).glob("*.json.gz")):
            if MONTH.fullmatch(path.name):
                for r in load(path)["runs"]:
                    runs[slug, r["ts"]] = r
    return names, runs


def check_showcase(users, runs, flawless_keys):
    doc = load(users / "_showcase.json.gz")
    since = doc["at"] - doc["days"] * 86400
    theirs = {(c["slug"], c["ts"]) for c in doc.get("boss_no_damage") or []}
    mine = {k for k in flawless_keys if since <= k[1] <= doc["at"]}

    def why(key):
        r = runs.get(key)
        if r is None:
            return "run not in the local player files"
        fights = r.get("fights") or []
        last = fights[-1] if fights else {}
        return (f"mode={mode_of(r)} won={r.get('won')} assisted={run_py.run_is_assisted(r)} asc={r.get('asc')} "
                f"mp={r.get('mp')} last fight={last.get('enc')} type={last.get('type')} dmg={last.get('dmg')}")

    later = sorted(k for k in flawless_keys if k[1] > doc["at"])
    return {
        "showcase": len(theirs), "ours": len(mine), "match": len(mine & theirs),
        "only_ours": [{"slug": s, "ts": t, "why": why((s, t))} for s, t in sorted(mine - theirs)],
        "only_showcase": [{"slug": s, "ts": t, "why": why((s, t))} for s, t in sorted(theirs - mine)],
        "newer_than_showcase": len(later),
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--users", type=Path, default=ROOT / "local_data" / "users")
    ap.add_argument("--out", type=Path, default=ROOT / "output" / "hall-of-fame" / "data.json")
    args = ap.parse_args()

    names, runs = read_runs(args.users)
    pool = sorted(((slug, r) for (slug, _), r in runs.items() if eligible(r)), key=lambda x: (x[1]["ts"], x[0]))
    print(f"{len(names)} players, {len(runs)} runs, {len(pool)} eligible wins")

    def player(slug):
        return {"slug": slug, "name": names[slug]}

    feats, failed, total = [], [], 0
    for key, section, label, figure, largest in FEATS:
        covered = [(figure(r), slug, r) for slug, r in pool if figure(r) is not None]
        # pool is oldest first and the sort is stable, so equals stay in run order.
        top = sorted(covered, key=lambda x: -x[0] if largest else x[0])[:TOP]
        most = max(Counter(slug for _, slug, _ in top).values(), default=0)
        print(f"\n{label}: covered {len(covered)}/{len(pool)}, at most {most} of {len(top)} rows one player")
        rows = []
        for n, slug, r in top:
            card = ((r.get("records") or {}).get("largestHit") or {}).get("card") if key == "hit" else None
            ok = bool(r.get("won")) and ends_on_won_boss(r)
            total += 1
            if not ok:
                failed.append(f"{label}: {slug} ts={r['ts']}")
            print(f"  {n}{f' ({card})' if card else ''} | {names[slug]} | {r['char']} A{r.get('asc')} | ts={r['ts']} | "
                  f"{mode_of(r)}{' multiplayer' if r.get('mp') else ''} | "
                  f"modifiers: {', '.join(r.get('modifiers') or []) or 'none'}{'' if ok else ' | NOT a won boss ending'}")
            rows.append({**player(slug), "ts": r["ts"], "char": r["char"], "asc": r.get("asc"),
                         "mp": bool(r.get("mp")), "n": n, "card": card})
        feats.append({"key": key, "section": section, "label": label, "rows": rows})
    print(f"\nWon and ending on a won boss fight: {total - len(failed)} of {total} rows"
          + "".join(f"\n  FAILED {f}" for f in failed) + "\n")

    # The flawless list takes every mode, as the home page's table does; only assisted runs stay out.
    wins = sorted(((slug, r) for (slug, _), r in runs.items() if r.get("won") and not run_py.run_is_assisted(r)),
                  key=lambda x: (x[1]["ts"], x[0]), reverse=True)
    flat = [(slug, r) for slug, r in wins if flawless(r)]
    print(f"Flawless final boss: {len(flat)} of {len(wins)} unassisted wins in any mode "
          f"({sum(1 for _, r in flat if r.get('mp'))} multiplayer); "
          f"{sum(1 for _, r in wins if r.get('fights'))} have fights")
    for slug, r in flat[:6]:
        print(f"  {names[slug]} | {r['char']} | A{r.get('asc')} | ts={r['ts']} | {mode_of(r)}{' multiplayer' if r.get('mp') else ''}")
    check = check_showcase(args.users, runs, {(slug, r["ts"]) for slug, r in flat})
    print("Showcase check: " + json.dumps(check, indent=1))

    a10 = {}
    for slug, r in pool:
        if r.get("asc") == 10:
            a10.setdefault(slug, set()).add(r["char"])
    every = sorted((s for s, chars in a10.items() if chars >= set(CHARS)), key=lambda s: (names[s].casefold(), s))
    print(f"A10 on every character: {len(every)} - {', '.join(names[s] for s in every)}")

    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps({
        "feats": feats,
        "flawless": [{**player(slug), "ts": r["ts"], "char": r["char"], "asc": r.get("asc"), "mp": bool(r.get("mp"))}
                     for slug, r in flat],
        "a10": [player(s) for s in every],
        "chars": CHARS,
    }), encoding="utf-8")
    print(f"wrote {args.out}")


if __name__ == "__main__":
    main()
