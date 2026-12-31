"""Reads every stored run's act and run ratings with the page's own code (tools/number_checks/page_harness.js,
"ratings") and with tools/power_curve/fight_demand.py and run_db.py, holds them together, and counts what differs
from --base (the code at that git revision). --demand reads another cuts file instead, such as the
fight_demand.json a local build carries. Exit 1 when the copies disagree on any run, or when there is no run to compare.

    python tools/check_rating_cuts.py --site <folder with users/*/YYYY-MM.json.gz and _fight-demand.json.gz>

The daily number checks hold the page to fight_demand.py the same way (page_ratings); this adds the comparison
with another revision. A run that held Fur Coat is counted apart: which fights it halved comes from the mod's log.
"""
import argparse
import collections
import importlib.util
import json
import subprocess
import sys
import tarfile
import tempfile
from io import BytesIO
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "tools"), str(ROOT / "tools" / "power_curve")]

import check_ending_fight as ending  # noqa: E402
from cpu_affinity import avoid_cpu0  # noqa: E402
from number_checks import page  # noqa: E402


def page_reply(nodes, root, catalog, key, runs):
    """{ts: {acts, total}} of one profile's runs, from root's own page code. nodes keeps one node per root."""
    page.ROOT, page._node = root, nodes.get(root)
    got = page.node_ask({"op": "ratings", "key": key, "runs": runs, "catalog": catalog, "filters": {}})
    nodes[root] = page._node
    return {int(ts): v for ts, v in got["runs"].items()}


def page_words(got):
    total = got["total"]
    return [[a[0], a[5]] for a in got["acts"]], total and [total[4], total[-1]]


def python_words(reading):
    run = reading["run"]
    return [[a["act"] + 1, a["verdict"]] for a in reading["acts"]], run and [run["verdict"], run["op"]]


def db_word(word):
    return "Unrated" if not word else "OP" if word[1] else ending.WORDS[word[0]]


def failed(counts):
    """A disagreement, or nothing compared: dread and Fur Coat runs are not held against Python."""
    nothing = counts["runs"] <= counts["Fur Coat runs"]
    return nothing or any(counts[w] for w in counts if w.startswith("DISAGREE"))


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--site", type=Path, required=True)
    parser.add_argument("--base", default="origin/main")
    parser.add_argument("--demand", type=Path)
    args = parser.parse_args()
    avoid_cpu0()
    data = args.site if (args.site / "users").is_dir() else args.site.parent
    users = data / "users"
    demand = (json.loads(args.demand.read_text(encoding="utf-8")) if args.demand
              else page.read_gz(users / "_fight-demand.json.gz"))
    profiles = collections.defaultdict(list)
    for path in sorted(users.glob("*/????-??.json.gz")):
        profiles[path.parent.name].append(path)
    if not profiles:
        print(f"FAIL no run compared: no */????-??.json.gz under {users}")
        return 1
    counts, examples, nodes = collections.Counter(), collections.defaultdict(list), {}

    def note(what, who):
        counts[what] += 1
        if len(examples[what]) < 8:
            examples[what].append(who)

    with tempfile.TemporaryDirectory() as tmp:
        base = Path(tmp) / "base"
        packed = subprocess.run(["git", "archive", args.base, "run.py", "build_site.py", "js", "site/boot.js",
                                 "tools/power_curve/fight_demand.py"], cwd=ROOT, check=True, capture_output=True).stdout
        with tarfile.open(fileobj=BytesIO(packed)) as tar:
            tar.extractall(base, filter="data")
        spec = importlib.util.spec_from_file_location("base_fight_demand", base / "tools/power_curve/fight_demand.py")
        old = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(old)
        catalog = page.full_catalog(data)  # from this checkout, which has the game data; both builds read it
        catalog["fightDemand"] = demand
        new_fd = ending.fd
        # One profile at a time: every run at once does not fit in memory.
        for key, (slug, paths) in enumerate(profiles.items()):
            runs = sorted((r for path in paths for r in page.read_gz(path)["runs"]), key=lambda r: r["ts"])
            head_page = page_reply(nodes, ROOT, catalog, key, runs)
            base_page = page_reply(nodes, base, catalog, key, runs)
            for run in runs:
                if run.get("mode") == "dread":
                    continue
                who = f"{slug} {run['ts']}"
                got, was = head_page[run["ts"]], base_page[run["ts"]]
                py = python_words(ending.python_reading(run, demand))
                db = ending.db_word(run, demand) or "Unrated"
                ending.fd = old
                py_was = python_words(ending.python_reading(run, demand))
                ending.fd = new_fd
                now, before = page_words(got), page_words(was)
                coat = "FUR_COAT" in json.dumps(run)
                counts["runs"] += 1
                counts["acts"] += len(now[0])
                counts["Fur Coat runs"] += coat
                if not coat:
                    if now != py:
                        note("DISAGREE page / fight_demand.py", who)
                    if db != db_word(now[1]):
                        note("DISAGREE page / run_db.py", who)
                    if before != py_was:
                        note(f"disagreed at {args.base}: page / fight_demand.py", who)
                old_acts, new_acts = dict(before[0]), dict(now[0])
                for act in sorted(set(old_acts) | set(new_acts)):
                    if old_acts.get(act) != new_acts.get(act):
                        note("page act ratings changed", f"{who} act {act}: {old_acts.get(act)} -> {new_acts.get(act)}")
                if before[1] != now[1]:
                    note("page run ratings changed",
                         f"{who} (won {run['won']}): {db_word(before[1])} -> {db_word(now[1])}")
                if py_was != py:
                    note("fight_demand.py ratings changed", who)
                # [turns, taken, winners' turns, winners' taken, word, the four hover thresholds]
                shown = lambda g: [a[6:10] for a in g["acts"]] + [g["total"] and g["total"][5:9]]
                if shown(got) != shown(was):
                    note("hover thresholds changed", who)
        for node in nodes.values():
            node.kill()
            node.wait()
    print(f"runs read: {counts['runs']} with {counts['acts']} rated acts ({counts['Fur Coat runs']} held Fur Coat), "
          f"against {args.base}")
    for what in ("DISAGREE page / fight_demand.py", "DISAGREE page / run_db.py",
                 f"disagreed at {args.base}: page / fight_demand.py", "page run ratings changed",
                 "page act ratings changed", "fight_demand.py ratings changed", "hover thresholds changed"):
        print(f"{what}: {counts[what]}")
        for example in examples[what]:
            print(f"    {example}")
    bad = failed(counts)
    print("FAIL" if bad else "OK")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
