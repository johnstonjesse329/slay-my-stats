"""check_rating_cuts.py: a run that compared nothing is a failure, not a pass."""
import collections
import gzip
import json
import sys
import tempfile
import unittest
import unittest.mock
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import check_rating_cuts as check  # noqa: E402

# A stored run whose whole-run guard is exactly on the Hype cut, with that day's winners' figures (the ones its
# branch's intent check serves): 2.99 + 1.53 + 1.91 is 6.430000000000001 added one at a time, as the page adds, and
# 6.43 to Python's compensated sum(). It took 4 damage and the cut is 1.486.
ON_CUT_RUN = {"ts": 1797737564, "won": False, "asc": 10, "mp": False, "mode": "standard", "char": "REGENT",
              "end": {"abandoned": True}, "timeline": [
                  {"floor": floor, "act": 1, "type": "monster", "enc": "ENCOUNTER." + enc, "turns": turns, "dmg": dmg,
                   "healed": 0, "goldGained": 11, "hpAfter": 60, "cardsRewarded": ["CARD.BASH"]}
                  for floor, (enc, turns, dmg) in enumerate(
                      (("NIBBITS_WEAK", 3, 0), ("FUZZY_WURM_CRAWLER_WEAK", 5, 4), ("SLIMES_WEAK", 5, 0)), 2)]}


class RunOnTheCut(unittest.TestCase):
    def test_the_page_and_python_both_read_mid(self):
        spec = json.loads((check.ROOT / "intent-checks" / "claude-rating-cut-rounding.json").read_text(encoding="utf-8"))
        demand = spec["checks"][0]["fight_demand_stub"]
        winners = [demand["encounters"][n["enc"]]["tiers"][1]["taken"] for n in ON_CUT_RUN["timeline"]]
        one_at_a_time = 0
        for x in winners:
            one_at_a_time += x
        self.assertGreater((one_at_a_time + 1) / 5, demand["cuts"]["run"]["guard"][1])   # the fixture is on the edge
        self.assertEqual((sum(winners) + 1) / 5, demand["cuts"]["run"]["guard"][1])
        nodes = {}
        with tempfile.TemporaryDirectory() as tmp:
            catalog = {**check.page.full_catalog(Path(tmp)), "fightDemand": demand}
            try:
                got = check.page_reply(nodes, check.ROOT, catalog, 0, [ON_CUT_RUN])[ON_CUT_RUN["ts"]]
            finally:
                for node in nodes.values():
                    node.kill()
                    node.wait()
        self.assertEqual(check.page_words(got), ([[1, "meeting"]], ["meeting", False]))
        self.assertEqual(check.python_words(check.ending.python_reading(ON_CUT_RUN, demand)),
                         ([[1, "meeting"]], ["meeting", False]))


class NothingCompared(unittest.TestCase):
    def test_no_eligible_run_fails(self):
        self.assertTrue(check.failed(collections.Counter()))
        self.assertTrue(check.failed(collections.Counter({"runs": 2, "Fur Coat runs": 2})))
        self.assertFalse(check.failed(collections.Counter({"runs": 2, "Fur Coat runs": 1})))
        self.assertTrue(check.failed(collections.Counter({"runs": 2, "DISAGREE page / run_db.py": 1})))

    def test_a_folder_with_no_run_files_exits_1(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "users").mkdir()
            with gzip.open(Path(tmp) / "users" / "_fight-demand.json.gz", "wt", encoding="utf-8") as f:
                json.dump({}, f)
            with unittest.mock.patch.object(sys, "argv", ["x", "--site", tmp]), \
                    unittest.mock.patch.object(check, "avoid_cpu0"):
                self.assertEqual(check.main(), 1)


if __name__ == "__main__":
    unittest.main()
