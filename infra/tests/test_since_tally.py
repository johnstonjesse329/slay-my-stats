"""The all-players card tallies "since each card's last change" (handler.py cardsSince):
python -m unittest infra/tests/test_since_tally.py"""
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(REPO), str(REPO / "infra" / "lambda" / "ingest")]
import handler  # noqa: E402

RULES = ({"CARD.CHANGED": "v0.113.0"}, frozenset({"v0.115.0"}))


def run(build, won=True, picked=True, card="CARD.CHANGED", mode_mp=False):
    loc = {"floor": 3, "type": "combat", "enc": "E", "picked": picked}
    return {"char": "IRONCLAD", "build": build, "won": won, "floor": 40, "mode": "standard", "mp": mode_mp,
            "cardsOffered": {card: [loc], "CARD.OLD": [dict(loc)]},
            "timeline": [{}, {}, {}, {"act": 1, "type": "monster"}], "asc": 5}


class SinceTally(unittest.TestCase):
    def tally(self, *runs):
        with patch.object(handler, "_since_rules", [RULES]):
            return handler.tally(list(runs), "slug")

    def test_counts_only_builds_at_or_after_the_change_and_not_beta(self):
        s = self.tally(run("v0.112.0"), run("v0.113.0"), run("v0.114.0", won=False, picked=False),
                       run("v0.115.0"), run("UNKNOWN"), run(None))
        p = s["solo"]["picks"]["IRONCLAD"]
        # all history: every run; since: v0.113.0 and v0.114.0 only
        self.assertEqual(p["cards"]["CARD.CHANGED"], [5, 5, 0, 0, 6, 0, 0])
        self.assertEqual(p["cardsSince"]["CARD.CHANGED"], [1, 1, 0, 0, 2, 0, 0])

    def test_card_without_a_recorded_change_has_no_since_tally(self):
        s = self.tally(run("v0.113.0"))
        self.assertNotIn("CARD.OLD", s["solo"]["picks"]["IRONCLAD"]["cardsSince"])

    def test_no_run_in_range_leaves_no_entry(self):
        s = self.tally(run("v0.100.0"))
        self.assertNotIn("cardsSince", s["solo"]["picks"]["IRONCLAD"])

    def test_cohorts_acts_and_merges_carry_it(self):
        a, b = self.tally(run("v0.113.0")), self.tally(run("v0.114.0"))
        total = handler.empty_stats()
        handler.merge_stats(total, a)
        handler.merge_stats(total, b)
        self.assertEqual(total["sinceVersion"], handler.SINCE_VERSION)
        m = total["solo"]
        self.assertEqual(m["picks"]["IRONCLAD"]["cardsSince"]["CARD.CHANGED"][0], 2)
        self.assertEqual(m["ascPicks"]["5"]["picks"]["IRONCLAD"]["cardsSince"]["CARD.CHANGED"][0], 2)
        acts = handler.split_acts(total)
        self.assertEqual(acts["solo"]["actPicks"]["1"]["picks"]["IRONCLAD"]["cardsSince"]["CARD.CHANGED"][0], 2)

    def test_since_is_a_subset_of_all_history(self):
        s = self.tally(run("v0.112.0"), run("v0.114.0"))
        p = s["solo"]["picks"]["IRONCLAD"]
        for i, n in enumerate(p["cardsSince"]["CARD.CHANGED"]):
            self.assertLessEqual(n, p["cards"]["CARD.CHANGED"][i])

    def test_rule(self):
        beta = frozenset({"v0.115.0"})
        for build, want in (("v0.112.9", False), ("v0.113.0", True), ("v0.113.1", True), ("v0.115.0", False),
                            ("UNKNOWN", False), (None, False), ("v0.200.0", True)):
            self.assertEqual(handler.counts_since(build, "v0.113.0", beta), want, build)


if __name__ == "__main__":
    unittest.main()
