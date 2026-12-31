"""Reads many real runs with the run page's rating code and with fight_demand.py, and holds them together.

For every run of every profile under --site (the public users/ files, downloaded) it checks that
  - js/run-detail.js and fight_demand.py give the same acts and the same run reading,
  - in no lost run or act is the verdict, speed mark or damage mark better than with its ending fight left out,
  - the ending fight adds nothing to fight turns,
  - a run never leaves out an ending fight that lowers the damage ratio of the reading without it,
  - the displayed totals give the displayed verdict,
and counts the runs whose rating differs from --base (the code at that git revision). It also checks that
the winners' table and cut points built from those runs are byte-identical to --base's. Exit 1 on any failure.

    python tools/check_ending_fight.py --site <folder with users/*/YYYY-MM.json.gz and _fight-demand.json.gz>
"""
import argparse
import collections
import gzip
import json
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools" / "power_curve"))

import fight_demand as fd  # noqa: E402

SUMS = ("turns", "winTurns", "taken", "winTaken")
RANK = {"behind": 0, "meeting": 1, "ahead": 2}
NODE = r"""
const fs = require("fs");
const src = fs.readFileSync(process.argv[2], "utf8").split("\n").filter(l => !/^\s*\/\//.test(l)).join("\n");
function grab(name) {
  let i = src.search(new RegExp(`^(async )?function ${name}\\(|^const ${name} =`, "m"));
  if (i < 0) return "";
  let depth = 0, j = i, seenBody = false, isFn = src.startsWith("function", i);
  for (; j < src.length; j++) {
    const c = src[j];
    if ("({[".includes(c)) { depth++; if (c === "{") seenBody = true; }
    else if (")}]".includes(c)) { depth--; if (isFn && seenBody && depth === 0) { j++; break; } }
    else if (c === ";" && !isFn && depth === 0) { j++; break; }
  }
  return src.slice(i, j);
}
const names = ["KEEP_ACT_MIN", "KEEP_OP_ACTS", "keepTier", "keepTaken", "keepWinners", "keepFight",
  "furCoatPickupFloor", "furCoatFight", "keepMark", "keepVerdict", "keepActCut", "measuredStrengthByNode",
  "KEEP_REWARD_GOLD", "KEEP_MAW_GOLD", "keepRewardTaken", "keepSurvived", "keepEndingFight", "keepPlus", "keepGuard", "KEEP_RANK", "actReadings", "runReading"];
const input = JSON.parse(fs.readFileSync(0, "utf8"));
const code = `
const DATA = { fightDemand: input.demand, measuredRuns: {} };
const keepIconKey = () => "x", KEEP_RESOURCE_LINES = {}, resourceRate = () => null;
${names.map(grab).join("\n")}
return input.runs.map(run => {
  const acts = actReadings(run, run.timeline || [], null), r = runReading(acts);
  const sums = x => ({ turns: x.turns, winTurns: x.winTurns, taken: x.taken, winTaken: x.winTaken, verdict: x.verdict });
  return { acts: acts.map(a => ({ act: a.act - 1, fights: a.fights, ...sums(a), ending: a.ending ? a.ending.counted : null })),
    run: r && { ...sums(r), op: r.op, ending: r.ending ?? null } };
});`;
console.log(JSON.stringify(new Function("input", code)(input)));
"""


def page_readings(root, demand, runs, tmp):
    """What root's js/run-detail.js reads from each run."""
    harness = Path(tmp) / "harness.js"
    harness.write_text(NODE, encoding="utf-8")
    keys = ("won", "asc", "mp", "ts", "timeline", "relicsAdded", "relicsLost", "finalRelics", "finalDeck",
            "cardsLost", "end")
    payload = {"demand": demand, "runs": [{k: r[k] for k in keys if k in r} for r in runs]}
    out = subprocess.run(["node", "--max-old-space-size=4096", str(harness), str(Path(root) / "js" / "run-detail.js")],
                         input=json.dumps(payload), capture_output=True, text=True, encoding="utf-8", timeout=600)
    if out.returncode:
        raise SystemExit(out.stderr)
    return json.loads(out.stdout)


def pickup_of(run):
    """The page's furCoatPickupFloor."""
    relic = "RELIC.FUR_COAT"
    at = next((i for i, r in enumerate(run.get("finalRelics") or []) if (r.get("id") if isinstance(r, dict) else r) == relic), None)
    added = run.get("relicsAdded") or []
    if at is not None and at < len(added):
        return added[at]
    lost = next((x[1] for x in run.get("relicsLost") or [] if x[0] == relic), None)
    if lost is not None:
        return lost
    return next((n["floor"] + 1 for n in run.get("timeline") or [] if n.get("relicPicked") == relic), float("inf"))


def python_reading(run, demand):
    """What fight_demand.py reads from one stored run, in the shape page_readings returns."""
    fights = fd.timeline_fights(run.get("timeline") or [], demand["encounters"], run["won"], run.get("asc") or 0,
                                run.get("mp", False), pickup_of(run), held=fd.held_if_abandoned(run))
    acts = fd.act_readings(fights, demand["encounters"], demand["cuts"])
    r = fd.run_reading(acts, demand["cuts"])

    def sums(x):
        return {**{k: x[k] for k in SUMS}, "verdict": x["verdict"]}

    return {"acts": [{"act": a["act"], "fights": a["fights"], **sums(a), "ending": a["ending"]} for a in acts],
            "run": r and {**sums(r), "op": r["op"], "ending": r["ending"]}}


def load(path):
    with gzip.open(path, "rt", encoding="utf-8") as f:
        return json.load(f)


def word(reading):
    r = reading["run"]
    return "Unrated" if not r else "OP" if r["op"] else {"ahead": "Hype", "meeting": "Mid", "behind": "Rough"}[r["verdict"]]


def better_than(got, bare, cuts):
    """What a lost run's reading gets better from its ending fight, against `bare`, the same run read with that
    fight left out: every mark per act and for the run."""
    out = set()
    before = {a["act"]: a for a in bare["acts"]}
    pairs = [(a, before.get(a["act"]), fd.act_cut(cuts, a["act"]), "an act") for a in got["acts"]]
    if got["run"]:
        pairs.append((got["run"], bare["run"], cuts["run"], "a run"))
    for now, was, cut, what in pairs:
        if was is None:
            if now["verdict"] == "ahead":
                out.add(f"{what} rated only through the ending fight reads Hype")
            continue
        for name, a, b in zip(("verdict", "speed mark", "damage mark"), marks_of(now, cut), marks_of(was, cut)):
            if RANK[a] > RANK[b]:
                out.add(f"{what}'s {name} is better than with the ending fight left out")
        if what == "an act" and (now["turns"], now["winTurns"]) != (was["turns"], was["winTurns"]):
            out.add("the ending fight added fight turns")
    if got["run"] and bare["run"] and got["run"]["op"] > bare["run"]["op"]:
        out.add("a run reads OP only through the ending fight")
    return out


def wrongly_left(run, got, bare, demand):
    """Whether the run says the ending fight was left out although it lowers the damage ratio of `bare`."""
    if not got["run"] or not bare["run"] or got["run"]["ending"] != "left":
        return set()
    fights = fd.timeline_fights(run.get("timeline") or [], demand["encounters"], run["won"], run.get("asc") or 0,
                                run.get("mp", False), pickup_of(run), held=fd.held_if_abandoned(run))
    end, was = fd.act_readings(fights, demand["encounters"], demand["cuts"]).ending, bare["run"]
    lowers = fd.guard_of(fd.plus(was, end)) < fd.guard_of(was)
    return {"a run leaves out an ending fight that lowers its damage ratio"} if lowers else set()


def marks_of(x, cut):
    return (x["verdict"], fd.mark(x["winTurns"] / x["turns"], cut["pace"]),
            fd.mark((x["winTaken"] + 1) / (x["taken"] + 1), cut["guard"]))


def base_code(rev, tmp):
    """(a folder with js/run-detail.js, the fight_demand module) as they are at rev."""
    out = Path(tmp) / "base"
    for rel in ("js/run-detail.js", "tools/power_curve/fight_demand.py"):
        (out / rel).parent.mkdir(parents=True, exist_ok=True)
        (out / rel).write_bytes(subprocess.run(["git", "show", f"{rev}:{rel}"], cwd=ROOT, check=True,
                                               capture_output=True).stdout)
    import importlib.util
    spec = importlib.util.spec_from_file_location("base_fight_demand", out / "tools/power_curve/fight_demand.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return out, module


def winners_bytes(module, runs, demand):
    """The winners' table lines and cut points `module` builds from these runs, as bytes. Both revisions are
    given the same fights (the ending mark is ignored by code that predates it; a won run has none)."""
    built = []
    for r in runs:
        fights = fd.timeline_fights(r.get("timeline") or [], demand, r["won"], r.get("asc") or 0, r.get("mp", False))
        if not fights:
            continue
        for f in fights:
            f.update(gross_taken=f["taken"], each=[f["taken"]], build=(0, 111), share=1, ids=["MONSTER.TEST"], died=False)
        fights[-1]["died"] = not r["won"]
        built.append(fights)
    wins = collections.defaultdict(list)
    for fights in built:
        if not fights[-1]["died"]:
            for f in fights:
                if not f["possible_fur_coat"]:
                    wins[f["enc"]].append(f)
    lines = {enc: [module.lines([f for f in got if module.tier(f["asc"]) == t]) for t in range(module.TIERS)]
             for enc, got in sorted(wins.items())}
    return json.dumps({"lines": lines, "cuts": module.cuts_of(built, demand)}).encode()


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--site", type=Path, required=True)
    parser.add_argument("--base", default="origin/main")
    args = parser.parse_args()
    users = args.site / "users" if (args.site / "users").is_dir() else args.site
    demand = load(users / "_fight-demand.json.gz")
    runs = [r for path in sorted(users.glob("*/????-??.json.gz")) for r in load(path)["runs"] if r.get("mode") != "dread"]
    failures = collections.defaultdict(list)
    with tempfile.TemporaryDirectory() as tmp:
        old_root, old = base_code(args.base, tmp)
        page = page_readings(ROOT, demand, runs, tmp)
        # The same runs with every ending fight's node no longer a fight (still the final floor): "left out".
        without = [{**r, "timeline": [*r["timeline"][:-1], {**r["timeline"][-1], "turns": 0}]} if ending_at(r) else r
                   for r in runs]
        left_out = page_readings(ROOT, demand, without, tmp)
        before = page_readings(old_root, demand, runs, tmp)
        same_winners = winners_bytes(old, runs, demand["encounters"]) == winners_bytes(fd, runs, demand["encounters"])
    moved, counts, ending, movers = (collections.Counter() for _ in range(4))
    raised = []
    for run, got, bare, was in zip(runs, page, left_out, before):
        who = run.get("ts")
        if got != python_reading(run, demand):
            failures["page and fight_demand.py differ"].append(who)
        if word(was) != word(got):
            moved[f"{word(was)} -> {word(got)}"] += 1
            # The old code held out every lost run's last fight; one that was survived now counts.
            why = "won" if run["won"] else "ending fight" if ending_at(run) else "survived last fight now counts"
            movers[why] += 1
            order = ("Unrated", "Rough", "Mid", "Hype", "OP")
            if run["won"]:
                failures["a won run's rating changed"].append(who)
            elif why == "ending fight" and word(was) != "Unrated" and order.index(word(got)) > order.index(word(was)):
                failures["an ending fight raised a rating"].append(who)
            if order.index(word(got)) > order.index(word(was)) and word(was) != "Unrated":
                raised.append(f"{word(was)} -> {word(got)} {why} {who}")
        counts["won" if run["won"] else "lost"] += 1
        for x in [*got["acts"], *([got["run"]] if got["run"] else [])]:
            pace, guard = x["winTurns"] / x["turns"], (x["winTaken"] + 1) / (x["taken"] + 1)
            cut = demand["cuts"]["run"] if "act" not in x else fd.act_cut(demand["cuts"], x["act"])
            if fd.verdict(pace, guard, cut) != x["verdict"]:
                failures["shown totals give another verdict"].append(who)
        if run["won"] or not ending_at(run):
            continue
        ending[(got["run"] or {}).get("ending")] += 1
        broken = better_than(got, bare, demand["cuts"]) | wrongly_left(run, got, bare, demand)
        for what in broken:
            failures[what].append(who)
    print(f"runs read: {len(runs)} ({counts['won']} won, {counts['lost']} lost) against {args.base}")
    print(f"lost runs with an ending fight: {sum(ending.values())} "
          f"(counted {ending['counted']}, left out {ending['left']}, no run reading {ending[None]})")
    print(f"run rating changed: {sum(moved.values())}")
    for change, n in sorted(moved.items(), key=lambda kv: -kv[1]):
        print(f"  {change}: {n}")
    print(f"  by cause: {dict(movers)}")
    print(f"ratings that go up (from a rated one): {len(raised)} "
          f"{dict(collections.Counter(r.rsplit(' ', 1)[0] for r in raised))}")
    print(f"winners' lines and cut points byte-identical to {args.base}: {same_winners}")
    if not same_winners:
        failures["winners' lines or cut points changed"].append("all")
    for what, whos in failures.items():
        print(f"FAIL {what}: {len(whos)} (e.g. {whos[:5]})")
    if not failures:
        print("OK")
    return 1 if failures else 0


def ending_at(run):
    """Whether the run's last node is its ending fight."""
    tl = run.get("timeline") or []
    return bool(not run["won"] and tl and tl[-1].get("turns")
                and not fd.node_survived(tl[-1], run.get("asc") or 0, fd.held_if_abandoned(run)))


if __name__ == "__main__":
    sys.exit(main())
