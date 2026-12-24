"""Recheck of the local pilot ("what if") numbers from the raw records, on the same pinned snapshot.

    python tools/stats_recount_pilot.py SNAPSHOT_DIR SPIRENET_STUDY_DIR FIGHT_DEMAND_JSON

SPIRENET_STUDY_DIR is local_data/sim_learn/spirenet (the harness case files and fight logs).
Read-only, deterministic. Prints no player ids.
"""
import collections
import glob
import gzip
import json
import logging
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent)]
import run
import run_db  # the site's run rating, to pick out OP runs
import stats_recount as s


def raw_runs(root):
    """(seed, start time) -> every raw copy of that run."""
    out = collections.defaultdict(list)
    for path in sorted((root / "raw").rglob("*.gz")):
        for line in gzip.open(path, "rt", encoding="utf-8"):
            if line.strip():
                x = json.loads(line)
                out[(x.get("seed"), x.get("start_time"))].append(x)
    return out


def cards(deck):
    return collections.Counter((c["id"], c.get("current_upgrade_level", 0)) for c in deck)


def check_cases(study, raws, name, swapped=False):
    """Each fight setup against its raw run: ascension, character, bosses, deck, result."""
    cases = json.loads((study / "whatif_harness" / name).read_text(encoding="utf-8"))
    bad, kinds, rows = collections.Counter(), collections.Counter(), []
    for c in cases:
        ts = c.get("ts") or int(c["run_id"].rsplit("-", 1)[1])
        copies = raws.get((c["seed"], ts))
        if not copies:
            bad["no raw run in snapshot"] += 1
            continue
        x = max(copies, key=lambda x: (bool(x.get("win")), sum(map(len, x["map_point_history"]))))
        kind = ("auto-play" if any(run.is_assisted_upload(y) for y in copies) else
                "player" if any("mods" in (y.get("slay_my_stats_mod") or {}) for y in copies) else "no mod list")
        kinds[kind] += 1
        act3 = x["map_point_history"][2]
        first = sum(map(len, x["map_point_history"][:2])) + next(
            i for i, m in enumerate(act3) if m["map_point_type"] == "boss") + 1
        pl = x["players"][0]
        bosses = [m["rooms"][0]["model_id"] for m in act3 if m["map_point_type"] == "boss"]
        want_asc = c.get("real_ascension", c.get("ascension", 10))
        bad["ascension differs"] += x["ascension"] != want_asc
        bad["character differs"] += not pl["character"].endswith(c["character"])
        bad["boss differs"] += c["bosses"] != bosses[:len(c["bosses"])]
        if not swapped:
            bad["deck differs"] += cards(c["deck"]) != cards(
                [d for d in pl["deck"] if d.get("floor_added_to_deck", 0) < first])
            bad["result differs"] += c["won"] != bool(x.get("win"))
        rows.append(c | {"kind": kind})
    print(f"{name}: {len(cases)} fights; played by {dict(sorted(kinds.items()))}; "
          f"won runs {sum(bool(c['won']) for c in cases)}; A10 {sum(c.get('ascension', 10) == 10 for c in cases)}; "
          f"problems {dict((k, v) for k, v in sorted(bad.items()) if v) or 'none'}")
    return rows


def fights(study, pattern):
    """case -> {trial: won the fight} from the host logs."""
    out, failed = collections.defaultdict(dict), set()
    for f in sorted(glob.glob(str(study / "whatif_harness" / "runs" / pattern / "host-*.jsonl"))):
        for line in open(f, encoding="utf-8"):
            e = json.loads(line)
            if e["ev"] == "end":
                out[e["case"]][e["trial"]] = e["outcome"] == "Win"
            elif e["ev"] == "setup" and not e["ok"]:
                failed.add(e["case"])
    return out, failed


def rates(rows, out, failed):
    return {c["case"]: sum(out[c["case"]].values()) / len(out[c["case"]])
            for c in rows if out.get(c["case"]) and c["case"] not in failed}


def mean(v):
    v = list(v)
    return sum(v) / len(v) if v else float("nan")


def pilot_check(study, raws):
    rows = check_cases(study, raws, "cases.json")
    got = rates(rows, *fights(study, "full-*"))
    for label, keep in (("all", rows), ("without auto-play", [c for c in rows if c["kind"] != "auto-play"])):
        won = [got[c["case"]] for c in keep if c["won"] and c["case"] in got]
        lost = [got[c["case"]] for c in keep if not c["won"] and c["case"] in got]
        auc = mean((w > l) + .5 * (w == l) for w in won for l in lost)
        hp = mean((w > l) + .5 * (w == l) for w in [c["hp"] / c["max_hp"] for c in keep if c["won"]]
                  for l in [c["hp"] / c["max_hp"] for c in keep if not c["won"]])
        print(f"  {label}: {len(won)} winning + {len(lost)} losing decks, AUC {auc:.2f}, HP-only AUC {hp:.2f}, "
              f"winning decks mean {mean(won):.0%}, losing {mean(lost):.0%}")


def what_if(study, raws):
    real = rates(json.loads((study / "whatif_harness" / "cases.json").read_text(encoding="utf-8")),
                 *fights(study, "full-*"))
    by_run = {c["run_id"]: real.get(c["case"]) for c in
              json.loads((study / "whatif_harness" / "cases.json").read_text(encoding="utf-8"))}
    pairs = []
    for n in (1, 2):
        rows = check_cases(study, raws, f"cases_whatif_{n}.json", swapped=True)
        got = rates(rows, *fights(study, f"whatif{n}-*"))
        pairs += [(got[c["case"]], by_run.get(c["run_id"])) for c in rows if c["case"] in got]
    both = [(a, b) for a, b in pairs if b is not None]
    print(f"  what-if fights {len(pairs)}, with a real-deck result {len(both)}: what-if mean "
          f"{mean(a for a, _ in both):.1%}, real {mean(b for _, b in both):.1%}; worse {sum(a < b for a, b in both)}, "
          f"tied {sum(a == b for a, b in both)}, better {sum(a > b for a, b in both)}")


def op_decks(study, raws):
    rows = check_cases(study, raws, "cases_op.json") + check_cases(study, raws, "cases_op2.json")
    out, failed = collections.defaultdict(dict), set()
    for pattern in ("op-*", "opb*-*"):
        o, f = fights(study, pattern)
        for case, trials in o.items():
            out[case].update(trials)
        failed |= f
    got = rates(rows, out, failed)
    print(f"  setups {len(rows)}, distinct case numbers {len({c['case'] for c in rows})}, setup failed {len(failed)}")
    counted = [c for c in rows if c["case"] in got]
    print(f"  fights logged out of 20 per deck: {sum(20 - len(out[c['case']]) for c in counted)} missing tries across "
          f"{len(counted)} counted decks, decks with no result {len(rows) - len(counted)}, "
          f"A10 decks {sum(c.get('ascension', 10) == 10 for c in rows)} of {len(rows)} "
          f"({sum(c.get('ascension', 10) == 10 for c in counted)} of the counted)")
    for kind in ("player", "auto-play", "no mod list"):
        keep = [c for c in rows if c["kind"] == kind]
        v = [got[c["case"]] for c in keep if c["case"] in got]
        print(f"  {kind}: {len(v)} decks of {len(keep)}, half or more {sum(x >= .5 for x in v)}, "
              f"mean {mean(v):.0%}, real runs won {sum(c['won'] for c in keep if c['case'] in got)}")


def seeds48(study, raws):
    d = study / "whatif_seed_trial_20261223"
    pilot = {}
    for line in open(d / "out" / "games.jsonl", encoding="utf-8"):
        g = json.loads(line)
        pilot[g["seed"]] = bool(g["win"])
    tally = collections.defaultdict(lambda: [0, 0, 0])
    bad = collections.Counter()
    humans = json.loads((d / "human.json").read_text(encoding="utf-8"))
    for name, seed, won, _floor, _file in humans:
        copies = raws.get((seed, int(name.rsplit("-", 1)[1])))
        if not copies:
            bad["not in snapshot"] += 1
            continue
        kind = ("auto-play" if any(run.is_assisted_upload(y) for y in copies) else
                "player" if any("mods" in (y.get("slay_my_stats_mod") or {}) for y in copies) else "no mod list")
        bad["win differs from raw"] += bool(won) != any(y.get("win") for y in copies)
        t = tally[kind]
        t[0] += 1
        t[1] += bool(won)
        t[2] += pilot[seed]
    print(f"48 seeds: {len(humans)} player runs, pilot games {len(pilot)}, pilot wins {sum(pilot.values())}, "
          f"problems {dict((k, v) for k, v in sorted(bad.items()) if v) or 'none'}")
    for k, (n, players, bot) in sorted(tally.items()):
        print(f"  {k}: {n} seeds, players won {players}, pilot won {bot}")


def picks(root, demand):
    slug_runs = {}
    for f in sorted(root.glob("users/*/20*.json.gz")):
        for r in json.load(gzip.open(f))["runs"]:
            slug_runs[(f.parent.name, r["ts"])] = r
    fd = json.loads(Path(demand).read_text(encoding="utf-8"))
    tally = collections.defaultdict(collections.Counter)
    for key in sorted(slug_runs):
        r = slug_runs[key]
        if not r["build"].startswith("v0.115") or r.get("mode") != "standard" or r.get("mp") or r.get("party"):
            continue
        nodes = [{"act": t.get("act"), "floor": t.get("floor"), "enc": t.get("enc"), "fight": t.get("fight"),
                  "dmg": t.get("dmg"), "healed": t.get("healed"), "turns": t.get("turns"), "relic_picked": None}
                 for t in r.get("timeline") or []]
        if not nodes or run_db.rate_run({"won": bool(r.get("won")), "mp": False, "asc": r.get("asc") or 0},
                                        nodes, fd["encounters"], fd["cuts"]) != "OP":
            continue
        c = collections.Counter()
        for h in r.get("help") or []:
            call = h.get("call") or {}
            ours = (h.get("ours") or {}).get("pick")
            if h.get("kind") != "card" or not h.get("bot") or call.get("src") != "bot" or ours is None:
                continue
            ids = [o["id"] for o in h["options"]]
            name = lambda i: "SKIP" if i == -1 else ids[i]
            c["screens"] += 1
            c["ours = pilot"] += name(ours) == name(call["pick"])
            if h.get("taken"):
                c["taken known"] += 1
                c["took ours"] += name(ours) in h["taken"]
                c["took pilot"] += name(call["pick"]) in h["taken"]
        if c["screens"]:
            who = "auto-play" if run.run_is_assisted(r) else "player" if r.get("mods") else "no mod list"
            tally[who] += c + collections.Counter(runs=1)
    print("pick counts, v0.115 solo OP runs with pilot picks logged:")
    for k, v in sorted(tally.items()):
        print(f"  {k}: {dict(sorted(v.items()))}")


def main():
    root, study = Path(sys.argv[1]), Path(sys.argv[2])
    logging.disable(logging.CRITICAL)
    digest, _ = s.manifest(root, False)
    print(f"snapshot manifest {digest}")
    raws = raw_runs(root)
    pilot_check(study, raws)
    what_if(study, raws)
    op_decks(study, raws)
    seeds48(study, raws)
    picks(root, sys.argv[3])


if __name__ == "__main__":
    main()
