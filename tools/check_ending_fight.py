"""Reads many real runs with the run page's rating code, fight_demand.py and run_db.py, and holds them together.

For every run of every profile under --site (the public users/ files, downloaded) it checks that
  - js/run-detail.js and fight_demand.py give the same acts and the same run reading,
  - run_db.py's rating word is the page's,
and counts the runs whose rating differs from --base (the code at that git revision). It also checks that
the winners' table and cut points built from those runs are byte-identical to --base's. Exit 1 on any failure.

    python tools/check_ending_fight.py --site <folder with users/*/YYYY-MM.json.gz and _fight-demand.json.gz>
"""
import argparse
import collections
import gzip
import importlib.util
import json
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "tools"), str(ROOT / "tools" / "power_curve")]

import fight_demand as fd  # noqa: E402
import run_db  # noqa: E402

SUMS = ("turns", "winTurns", "taken", "winTaken")
OFFERS = ("cardsRewarded", "cardsSkipped", "relicsRewarded", "relicsForSale")
WORDS = {"ahead": "Hype", "meeting": "Mid", "behind": "Rough"}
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
  "furCoatPickupFloor", "furCoatFight", "CUT_SCALE", "atCut", "keepMark", "keepVerdict", "keepActCut", "measuredStrengthByNode",
  "keepEndingFight", "actReadings", "runReading"];
const input = JSON.parse(fs.readFileSync(0, "utf8"));
const code = `
const DATA = { fightDemand: input.demand, measuredRuns: {} };
const keepIconKey = () => "x", KEEP_RESOURCE_LINES = {}, resourceRate = () => null;
${names.map(grab).join("\n")}
return input.runs.map(run => {
  const acts = actReadings(run, run.timeline || [], null), r = runReading(acts);
  const sums = x => ({ turns: x.turns, winTurns: x.winTurns, taken: x.taken, winTaken: x.winTaken, verdict: x.verdict });
  return { acts: acts.map(a => ({ act: a.act - 1, fights: a.fights, ...sums(a) })), run: r && { ...sums(r), op: r.op } };
});`;
console.log(JSON.stringify(new Function("input", code)(input)));
"""


def page_readings(root, demand, runs, tmp):
    """What root's js/run-detail.js reads from each run."""
    harness = Path(tmp) / "harness.js"
    harness.write_text(NODE, encoding="utf-8")
    keys = ("won", "asc", "mp", "ts", "timeline", "relicsAdded", "relicsLost", "finalRelics", "end")
    payload = {"demand": demand, "runs": [{k: r[k] for k in keys if k in r} for r in runs]}
    out = subprocess.run(["node", "--max-old-space-size=4096", str(harness), str(Path(root) / "js" / "run-detail.js")],
                         input=json.dumps(payload), capture_output=True, text=True, encoding="utf-8", timeout=600)
    if out.returncode:
        raise SystemExit(out.stderr)
    return json.loads(out.stdout)


def offered(node):
    return any(node.get(k) for k in OFFERS)


def abandoned(run):
    return bool((run.get("end") or {}).get("abandoned"))


def holds_maw(run):
    return any(r.get("id") == "RELIC.MAW_BANK" for r in run.get("finalRelics") or [])


def died_in(run):
    """Whether the run's last node is the fight the player died in: the page's keepEndingFight."""
    tl = run.get("timeline") or []
    if run["won"] or not tl or not tl[-1].get("turns"):
        return False
    n = tl[-1]
    gold = n.get("goldGained") or 0
    reward = abandoned(run) and gold > 0 and not (gold == 12 and holds_maw(run))
    return not (n.get("hpAfter") or 0) > 0 and not offered(n) and not reward


def fights_of(run, demand):
    """A stored run's fights in fight_demand.py's shape, the ones the winners have an encounter for."""
    tl = run.get("timeline") or []
    fights = []
    for i, n in enumerate(tl):
        enc = (n.get("fight") or n.get("enc")) if n.get("turns") else ""
        if enc in demand:
            fights.append({"enc": enc, "act": n["act"] - 1, "t": n["turns"], "asc": run.get("asc") or 0,
                           "coop": run.get("mp", False), "died": False,
                           "died_in": i == len(tl) - 1 and died_in(run),
                           "taken": max(0, (n.get("dmg") or 0) - (n.get("healed") or 0))})
    return fights


def python_reading(run, demand):
    """What fight_demand.py reads from one stored run, in the shape page_readings returns."""
    acts = fd.act_readings(fights_of(run, demand["encounters"]), demand["encounters"], demand["cuts"])
    r = fd.run_reading(acts, demand["cuts"])

    def sums(x):
        return {**{k: x[k] for k in SUMS}, "verdict": x["verdict"]}

    return {"acts": [{"act": a["act"], "fights": a["fights"], **sums(a)} for a in acts],
            "run": r and {**sums(r), "op": r["op"]}}


def db_word(run, demand):
    """run_db.py's rating word for one stored run."""
    nodes = [{**n, "hp_after": n.get("hpAfter"), "gold": n.get("goldGained"), "offered": offered(n)}
             for n in run.get("timeline") or []]
    return run_db.rate_run({"won": run["won"], "mp": run.get("mp", False), "asc": run.get("asc") or 0,
                            "abandoned": abandoned(run), "maw": holds_maw(run)}, nodes, demand["encounters"], demand["cuts"])


def rounded(reading):
    """Sums of winners' averages differ in the last bit between the two languages."""
    def one(x):
        return x and {k: round(v, 6) if isinstance(v, float) else v for k, v in x.items()}
    return {"acts": [one(a) for a in reading["acts"]], "run": one(reading["run"])}


def load(path):
    with gzip.open(path, "rt", encoding="utf-8") as f:
        return json.load(f)


def word(reading):
    r = reading["run"]
    return "Unrated" if not r else "OP" if r["op"] else WORDS[r["verdict"]]


def base_code(rev, tmp):
    """(a folder with js/run-detail.js, the fight_demand module) as they are at rev."""
    out = Path(tmp) / "base"
    for rel in ("js/run-detail.js", "tools/power_curve/fight_demand.py"):
        (out / rel).parent.mkdir(parents=True, exist_ok=True)
        (out / rel).write_bytes(subprocess.run(["git", "show", f"{rev}:{rel}"], cwd=ROOT, check=True,
                                               capture_output=True).stdout)
    spec = importlib.util.spec_from_file_location("base_fight_demand", out / "tools/power_curve/fight_demand.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return out, module


def winners_bytes(module, runs, demand):
    """The winners' table lines and cut points `module` builds from these runs, as bytes."""
    built = []
    for r in runs:
        fights = fights_of(r, demand)
        if not fights:
            continue
        for f in fights:
            f.update(gross_taken=f["taken"], each=[f["taken"]], build=(0, 111), share=1, ids=["MONSTER.TEST"])
        fights[-1]["died"] = not r["won"]
        built.append(fights)
    wins = collections.defaultdict(list)
    for fights in built:
        if not fights[-1]["died"]:
            for f in fights:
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
        before = page_readings(old_root, demand, runs, tmp)
        same_winners = winners_bytes(old, runs, demand["encounters"]) == winners_bytes(fd, runs, demand["encounters"])
    moved = collections.Counter()
    for run, got, was in zip(runs, page, before):
        if rounded(got) != rounded(python_reading(run, demand)):
            failures["page and fight_demand.py differ"].append(run.get("ts"))
        # run_db also applies Fur Coat from the log's figures, which this page run is not given.
        if "FUR_COAT" not in json.dumps(run) and (db_word(run, demand) or "Unrated") != word(got):
            failures["page and run_db.py differ"].append(run.get("ts"))
        if word(was) != word(got):
            moved[f"{word(was)} -> {word(got)}"] += 1
            if run["won"]:
                failures["a won run's rating changed"].append(run.get("ts"))
    print(f"runs read: {len(runs)} ({sum(r['won'] for r in runs)} won), "
          f"{sum(died_in(r) for r in runs)} with a fight the player died in, against {args.base}")
    print(f"run rating changed: {sum(moved.values())}")
    for change, n in sorted(moved.items(), key=lambda kv: -kv[1]):
        print(f"  {change}: {n}")
    print(f"winners' lines and cut points byte-identical to {args.base}: {same_winners}")
    if not same_winners:
        failures["winners' lines or cut points changed"].append("all")
    for what, whos in failures.items():
        print(f"FAIL {what}: {len(whos)} (e.g. {whos[:5]})")
    if not failures:
        print("OK")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
