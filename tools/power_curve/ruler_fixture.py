"""Write the cases the mod's copy of the ruler is checked against.

The mod ports fight_demand.py to C# (Ruler.cs in slay-my-stats-mod). This writes runs, the
table and cuts to read them against, and what fight_demand.py reads from each; the mod's
`SlayMyStatsProbe ruler <file>` must read the same. Rerun it after any change to the ruler
and commit the file in the mod repo:

    python tools/power_curve/ruler_fixture.py ../slay-my-stats-mod/Probe/ruler_fixture.json

The runs are made up. To check real ones too, point --history at a folder of run files and
--pack at a mod snapshot, and keep that output out of both repos.
"""

import argparse
import gzip
import json
import random
from pathlib import Path

import fight_demand as fd

CUTS = {"acts": [{"guard": [0.8, 1.3], "pace": [0.9, 1.1]}, {"guard": [0.75, 1.5], "pace": [0.88, 1.18]}],
        "run": {"guard": [0.82, 1.25], "pace": [0.9, 1.12]}}


def demand(rng):
    """A table with every gap the real one can have."""
    def line(party=False):
        out = {"turns": rng.choice([2, 3, 4, 5, 3.53, 4.19, 6.07]),
               "taken": rng.choice([0, 1.65, 4, 8, 12.5, 20]), "n": rng.randint(3, 90)}
        if party:
            out["coop"] = {"turns": rng.choice([2, 4, 4.31, 5]), "taken": rng.choice([0, 1.91, 6, 15]), "n": 7}
        return out

    out = {f"ENCOUNTER.TEST_{i}": {"pool": [40 + 7 * i, 45 + 8 * i], "tiers": [line(i % 2 == 0), line(i % 3 == 0)]}
           for i in range(12)}
    out["ENCOUNTER.NO_WINS_HIGH"] = {"pool": [60, 66], "tiers": [line(), {}]}
    out["ENCOUNTER.NO_WINS"] = {"pool": [60, 66], "tiers": [{}, {}]}
    out["ENCOUNTER.NO_HP"] = {"pool": [0, 0], "tiers": [line(), line()]}
    return out


def run(rng, table):
    """A made-up run file, as far as the ruler reads one."""
    party = rng.choice([1, 1, 1, 2, 4])
    skill = rng.choice([0.4, 0.7, 1.0, 1.5, 3.0])  # how long its fights run, against winners'
    guard = rng.choice([0.1, 0.5, 1.0, 1.8, 4.0])  # how much it gets hit
    names = list(table) + ["ENCOUNTER.NOT_IN_TABLE"]
    coat = rng.random() < 0.2
    coat_by_relic = rng.random() < 0.5
    acts, floor = [], 0
    for act in range(rng.randint(1, 4)):
        points = []
        for i in range(rng.randint(2, 9)):
            floor += 1
            enc = rng.choice(names)
            how = (table.get(enc) or {"tiers": [{}]})["tiers"][0]
            turns = max(0 if rng.random() < 0.03 else 1, round(how.get("turns", 4) * skill * rng.uniform(0.6, 1.4)))
            if coat and rng.random() < 0.2:
                turns = 1
            stats = [{"player_id": p + 1,
                      "damage_taken": round((how.get("taken", 5) + 1) * guard * rng.uniform(0, 2)),
                      "hp_healed": rng.choice([0, 0, 0, 3, 40])} for p in range(party)]
            if coat and not coat_by_relic and act == 0 and i == 1:
                stats[-1]["relic_choices"] = [{"choice": fd.FUR_COAT, "was_picked": True}]
            fought = rng.random() < 0.85
            points.append({"map_point_type": "boss" if i == 0 and rng.random() < 0.5 else "monster",
                           "player_stats": [] if party == 1 and rng.random() < 0.02 else stats,
                           "rooms": [{"model_id": enc, "monster_ids": ["MONSTER.TEST"] if fought else [],
                                      "turns_taken": turns}]})
        acts.append(points)
    players = [{"relics": []} for _ in range(party)]
    if coat and coat_by_relic:
        players[-1]["relics"] = [{"id": fd.FUR_COAT, "floor_added_to_deck": rng.randint(1, max(1, floor))}]
    return {"players": players, "ascension": rng.choice([0, 5, 7, 8, 10]), "win": rng.random() < 0.5,
            "was_abandoned": rng.random() < 0.04, "game_mode": "daily" if rng.random() < 0.04 else "standard",
            "map_point_history": acts}


def expected(raw, table, cuts):
    """What fight_demand.py reads from one run, as each player of it."""
    found = fd.run_fights({"run": raw})
    fights = found[0] if found else []
    players = []
    for who in range(len(fights[0]["each"]) if fights else 0):
        acts = fd.act_readings(fights, table, cuts, lambda f: f["each"][who], who)
        players.append({"acts": acts, "run": fd.run_reading(acts, cuts)})
    return {"fights": len(fights),
            "readings": [{k: r[k] for k in ("enc", "act", "ask", "doing", "damage")}
                         for r in fd.readings(fights, table)],
            "players": players}


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("out", type=Path)
    parser.add_argument("--history", type=Path, help="read the run files under this folder instead")
    parser.add_argument("--pack", type=Path, help="pack.json.gz whose table and cuts --history is read against")
    parser.add_argument("--runs", type=int, default=150, help="how many runs to make up")
    args = parser.parse_args()

    if args.history:
        if not args.pack:
            parser.error("--history needs --pack")
        ruler = json.loads(gzip.decompress(args.pack.read_bytes()))["ruler"]
        table, cuts = ruler["encounters"], ruler["cuts"]
        runs = [json.loads(p.read_text(encoding="utf-8")) for p in sorted(args.history.rglob("*.run"))]
    else:
        rng = random.Random(1)
        table, cuts = demand(rng), CUTS
        runs = [run(rng, table) for _ in range(args.runs)]

    cases = [{"run": raw, "expect": expected(raw, table, cuts)} for raw in runs]
    readings = [p for c in cases for p in c["expect"]["players"]]
    acts = [a for p in readings for a in p["acts"]]
    seen = {a["verdict"] for a in acts} | {a["lacking"] for a in acts if a["lacking"]}
    seen |= {"op" for p in readings if p["run"] and p["run"]["op"]}
    wanted = {"ahead", "meeting", "behind", "damage", "block", "op"}
    if not args.history and wanted - seen:
        raise SystemExit(f"The made-up runs never read {sorted(wanted - seen)}.")

    # One case to a line, so a change to the ruler shows up as the cases it moved.
    body = ",\n".join(json.dumps(c, separators=(",", ":")) for c in cases)
    args.out.write_text(f'{{"ruler":{json.dumps({"encounters": table, "cuts": cuts}, separators=(",", ":"))},'
                        f'\n"cases":[\n{body}\n]}}\n', encoding="utf-8", newline="\n")
    print(f"{args.out}: {len(cases)} runs, {sum(c['expect']['fights'] for c in cases)} fights, "
          f"{len(acts)} act readings")


if __name__ == "__main__":
    main()
