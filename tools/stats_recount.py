"""Deterministic recount of win-rate statistics from a pinned local copy of the raw uploads.

    python tools/stats_recount.py SNAPSHOT_DIR [--pin]

SNAPSHOT_DIR holds raw/<player>/*.gz, ids/ and users/ (the site profiles). --pin writes manifest.json once; later runs refuse
to start if a file differs from it. Read-only otherwise. Prints no player ids.
"""
import collections
import datetime as dt
import gzip
import hashlib
import json
import logging
import random
import statistics
import sys
from multiprocessing import Pool
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import run  # the site's own parser: win flag, suggestion log and auto-play rule

logging.disable(logging.CRITICAL)  # the parser's warnings name the player
DEC1 = int(dt.datetime(2026, 12, 1, tzinfo=dt.timezone.utc).timestamp())
END = int(dt.datetime(2026, 12, 25, tzinfo=dt.timezone.utc).timestamp())
GROUPS = ("auto-play", "no mod list", "mod list, no suggestion log", "suggestion log")
BANDS = ("<40%", "40-60%", "60-80%", "80%+")
TIERS = ("A0", "A1-7", "A8-9", "A10")


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def manifest(root, pin):
    now = {p.relative_to(root).as_posix(): sha(p) for d in ("raw", "ids", "users") for p in sorted((root / d).rglob("*.gz"))}
    mf = root / "manifest.json"
    if pin and not mf.exists():
        mf.write_text(json.dumps(now, indent=0, sort_keys=True))
    if json.loads(mf.read_text()) != now:
        raise SystemExit("snapshot differs from manifest.json")
    return hashlib.sha256(mf.read_bytes()).hexdigest()[:12], len(now)


def screens(parsed, act1_floors):
    """Act 1 card rewards that carried a suggestion: (took it, player asked, followed the model call)."""
    out = []
    for e in sorted(parsed.get("help") or [], key=lambda e: e.get("floor") or 0):
        if e.get("kind") != "card" or not 0 < (e.get("floor") or 0) <= act1_floors:
            continue
        took = e.get("followedCall", e.get("followed"))
        marked = e.get("skip") or any(o.get("mark") in ("green", "yellow") for o in e.get("options", []))
        if took is None or not ("followedCall" in e or marked):
            continue
        call = e.get("followedCall") if len(e.get("options", [])) > 1 else None
        out.append((bool(took), bool(e.get("asked")), call))
    return out


def on_site(root):
    """(player, start time) of every run on a site profile: the site holds back runs naming modded content."""
    slug = {p.name.split(".")[0]: json.load(gzip.open(p))["slug"] for p in sorted((root / "ids").glob("*.json.gz"))}
    have = {(p.parent.name, r["ts"]): bool(r["won"]) for p in sorted(root.glob("users/*/20*.json.gz")) for r in json.load(gzip.open(p))["runs"]}
    return {(player, ts): won for player, name in slug.items() for (n, ts), won in have.items() if n == name}


def read_file(path):
    player, out, bad = path.parent.name, [], 0
    for line in gzip.open(path, "rt", encoding="utf-8"):
        if not line.strip():
            continue
        try:
            raw = json.loads(line)
            p = run.parse_run_data(raw, player)
            acts = raw.get("map_point_history") or [[]]
            mm = raw.get("slay_my_stats_mod") or {}
            out.append({
                "player": player, "ts": p["ts"], "seed": p["seed"], "char": p["char"], "asc": p["asc"],
                "won": p["won"], "abandoned": bool(raw.get("was_abandoned")), "multi": p["mp"],
                "standard": p["mode"] == "standard" and not p.get("modifiers"), "floor": p["floor"],
                "auto": run.is_assisted_upload(raw), "modlist": isinstance(mm.get("mods"), list),
                "log": len(p.get("help") or []), "screens": screens(p, len(acts[0])),
                "build": p["build"],
            })
        except Exception as exc:  # counted and reported, never silently dropped
            bad += 1
            print("unreadable record:", type(exc).__name__, file=sys.stderr)
    return out, bad


def merge(copies):
    copies = sorted(copies, key=lambda r: json.dumps(r, sort_keys=True))
    best = max(copies, key=lambda r: (r["modlist"], r["log"], len(r["screens"])))
    return dict(best, auto=any(r["auto"] for r in copies), modlist=any(r["modlist"] for r in copies),
                won_conflict=len({r["won"] for r in copies}) > 1)


def group(r):
    if r["auto"]:
        return GROUPS[0]
    if not r["modlist"]:
        return GROUPS[1]
    return GROUPS[3] if r["log"] else GROUPS[2]


def tier(asc):
    return "A0" if asc == 0 else "A1-7" if asc <= 7 else "A8-9" if asc <= 9 else "A10"


def band(share):
    return BANDS[0] if share < .4 else BANDS[1] if share < .6 else BANDS[2] if share < .8 else BANDS[3]


def cell(rows):
    if not rows:
        return "0/0"
    wins = sum(r["won"] for r in rows)
    by = collections.Counter(r["player"] for r in rows)
    flag = " !small" if len(rows) < 20 else ""
    flag += " !one-player" if max(by.values()) > len(rows) / 2 else ""
    return (f"{wins}/{len(rows)} {100 * wins / len(rows):.0f}% "
            f"({len(by)} players, top {100 * max(by.values()) / len(rows):.0f}%){flag}")


def match_table(title, rows, pick):
    """rows: solo suggestion-log runs since Dec 1. pick(screens) -> list of bools, or None to leave the run out."""
    kept = []
    for r in rows:
        got = pick(r["screens"])
        if got:
            kept.append((r, sum(got) / len(got)))
    print(f"\n## {title}: {len(kept)} runs")
    for t in TIERS + ("All",):
        for b in BANDS:
            print(f"{t:5} {b:7} {cell([r for r, s in kept if b == band(s) and t in ('All', tier(r['asc']))])}")
    return kept


def within_player(kept):
    strata = collections.defaultdict(list)
    for r, share in kept:
        strata[(r["player"], r["char"], r["asc"])].append((share, r["won"]))
    diffs = collections.defaultdict(list)  # player -> [(difference, weight)]
    for key, rows in sorted(strata.items()):
        mid = statistics.median(s for s, _ in rows)
        hi = [w for s, w in rows if s > mid]
        lo = [w for s, w in rows if s <= mid]
        if hi and lo:
            diffs[key[0]].append((sum(hi) / len(hi) - sum(lo) / len(lo), min(len(hi), len(lo))))

    def est(players):
        pairs = [x for p in players for x in diffs[p]]
        return 100 * sum(d * w for d, w in pairs) / sum(w for _, w in pairs)

    players = sorted(diffs)
    rng = random.Random(1)
    boot = sorted(est(rng.choices(players, k=len(players))) for _ in range(5000))
    print(f"\nwithin player+character+ascension, above vs at-or-below own median: {est(players):+.1f} points, "
          f"95% range {boot[125]:+.1f} to {boot[4874]:+.1f} ({len(players)} players)")


def main():
    root = Path(sys.argv[1])
    digest, nfiles = manifest(root, "--pin" in sys.argv)
    print(f"snapshot manifest {digest}, {nfiles} raw files, parser run.py sha {sha(Path(run.__file__))[:12]}")

    files = sorted((root / "raw").rglob("*.gz"))
    with Pool() as pool:
        results = pool.map(read_file, files, chunksize=4)
    copies = collections.defaultdict(list)
    for rows, _ in results:
        for r in rows:
            copies[(r["player"], r["ts"])].append(r)
    merged = [merge(v) for _, v in sorted(copies.items())]
    print(f"records {sum(len(x) for x, _ in results)}, unreadable {sum(b for _, b in results)}, "
          f"runs after merging copies {len(merged)}, copies disagreeing on the win {sum(r['won_conflict'] for r in merged)}")

    same = collections.defaultdict(list)
    for r in merged:
        if not r["multi"]:
            same[(r["seed"], r["ts"], r["char"])].append(r)
    drop = {id(r) for v in same.values() for r in sorted(v, key=lambda r: (not r["modlist"], -r["log"], r["player"]))[1:]}
    # an auto-play flag on any duplicate applies to the copy that stays
    for v in same.values():
        if any(r["auto"] for r in v):
            for r in v:
                r["auto"] = True
    runs = [r for r in merged if id(r) not in drop]
    site = on_site(root)
    held = [r for r in runs if (r["player"], r["ts"]) not in site and r["floor"] >= 3 and r["standard"]]
    print(f"not on a site profile (held back by the site) {len(held)}, of those Dec 1 on: "
          f"{sum(r['ts'] >= DEC1 for r in held)} with {sum(r['won'] for r in held if r['ts'] >= DEC1)} wins")
    held_high = [r for r in held if not r["multi"] and r["asc"] >= 8 and r["ts"] >= DEC1]
    print(f"held solo A8+ since Dec 1 by group: all {len(held_high)}")
    for g in GROUPS:
        print(f"  {g:28} {cell([r for r in held_high if group(r) == g])}")
    short = [r for r in runs if r["floor"] < 3]
    runs = [r for r in runs if (r["player"], r["ts"]) in site]
    flipped = [r for r in runs if r["won"] != site[(r["player"], r["ts"])]]
    print(f"win taken from the site copy where the raw copies disagree: {len(flipped)} "
          f"(auto-play {sum(r['auto'] for r in flipped)})")
    for r in flipped:
        r["won"] = site[(r["player"], r["ts"])]
    odd = [r for r in runs if r["floor"] >= 3 and not r["standard"]]
    runs = [r for r in runs if r["floor"] >= 3 and r["standard"] and r["ts"] < END]
    print(f"same solo run under two players {len(drop)}, ended before floor 3 {len(short)}, "
          f"not standard {len(odd)}, kept {len(runs)}")

    solo = [r for r in runs if not r["multi"]]
    since = [r for r in solo if r["ts"] >= DEC1]
    print("\n## Solo win rate since Dec 1 by group")
    for name, rows in (("A8+", [r for r in since if r["asc"] >= 8]), ("A10", [r for r in since if r["asc"] == 10]),
                       ("A8+, abandoned left out", [r for r in since if r["asc"] >= 8 and not r["abandoned"]])):
        split = {g: [r for r in rows if group(r) == g] for g in GROUPS}
        assert sum(map(len, split.values())) == len(rows)
        print(f"{name}: all {len(rows)}")
        for g in GROUPS:
            print(f"  {g:28} {cell(split[g])}")
    necro = [r for r in since if r["asc"] == 10 and "NECRO" in r["char"].upper()]
    print("Necrobinder A10 since Dec 1:", ", ".join(f"{g} {cell([r for r in necro if group(r) == g])}" for g in GROUPS))
    late = [r for r in since if r["ts"] >= 1796183936 and r["asc"] >= 8]
    print("A8+ from the first logged run (2026-12-02 03:58), the earlier window:",
          ", ".join(f"{g} {cell([r for r in late if group(r) == g])}" for g in GROUPS))
    print("short runs since Dec 1 A8+ solo:", sum(1 for r in short if r["ts"] >= DEC1 and r["asc"] >= 8 and not r["multi"]))

    logged = [r for r in since if group(r) == GROUPS[3]]
    four = lambda s: [t for t, *_ in s] if len(s) >= 4 else None
    kept = match_table("Act 1 suggestion match, 4+ screens (took pick, else green/yellow)", logged, four)
    print("never asked:", sum(1 for r, _ in kept if not any(x[1] for x in r["screens"])))
    within_player(kept)
    match_table("first 4 screens only", logged, lambda s: [t for t, *_ in s[:4]] if len(s) >= 4 else None)
    match_table("asked screens only, 4+", logged, lambda s: four([x for x in s if x[1]]))
    calls = match_table("pick model call only (the earlier definition), 4+", logged,
                        lambda s: four([(x[2],) for x in s if x[2] is not None]))
    within_player(calls)
    multi = [r for r in runs if r["multi"] and r["ts"] >= DEC1 and group(r) == GROUPS[3]]
    match_table("Multi (one row per uploading player, not per game)", multi, four)

    before = collections.defaultdict(list)
    for r in solo:
        if r["ts"] < DEC1 and r["asc"] >= 8 and not r["auto"]:
            before[r["player"]].append(r["won"])
    print("\n## Expected wins from each player's earlier A8+ solo rate")
    for name, rows in (("any mod status, not auto-play", [r for r in logged if r["asc"] >= 8]),):
        have = [r for r in rows if before[r["player"]]]
        exp = sum(sum(before[r["player"]]) / len(before[r["player"]]) for r in have)
        print(f"{name}: expected {exp:.1f}, got {sum(r['won'] for r in have)}, runs {len(have)}, "
              f"players {len({r['player'] for r in have})}, runs with no earlier history {len(rows) - len(have)}")


if __name__ == "__main__":
    main()
