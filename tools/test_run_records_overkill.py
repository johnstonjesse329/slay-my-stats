"""export_run_records.records: overkill rides along, and damage figures stay exactly as they were.

    infra\.venv\Scripts\python.exe -m unittest tools.test_run_records_overkill
"""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import export_run_records as er  # noqa: E402


def log(*hits):
    ev = [{"k": "action0", "f": 0, "t": 1, "q": 0, "a": {}},
          {"k": "fight0", "f": 0, "t": 0, "q": 0, "a": {"enc": "ENCOUNTER.TOAD"}}]
    for i, a in enumerate(hits):
        ev.append({"k": "hit", "f": 0, "t": 1, "q": i + 1,
                   "a": {"by": "P", "t": "Toad", "enemy": True, "sourceSlot": 0, "card": "CARD.STRIKE", **a}})
    return {"log": ev}


class Overkill(unittest.TestCase):
    def test_peak_turn_damage_counts_overkill_like_the_largest_hit(self):
        r = er.records(log({"total": 12, "unb": 12, "ovk": 9}, {"total": 15, "unb": 15, "ovk": 0}), 0)
        self.assertEqual((r["largestHit"]["n"], r["largestHit"]["dealt"], r["largestHit"]["overkill"]), (21, 12, 9))
        d = r["damageInTurn"]
        self.assertEqual((d["n"], d["dealt"], d["overkill"]), (36, 27, 9))  # 12 + 15 dealt, 9 overkill
        self.assertEqual((r["mostOverkill"]["n"], r["overkillTotal"]), (9, 9))

    def test_overkill_decides_which_turn_is_the_peak(self):
        lg = log({"total": 20, "unb": 20, "ovk": 0})
        lg["log"].append({"k": "side0", "f": 0, "t": 2, "q": 8, "a": {"side": "Player", "turn": 2}})
        lg["log"].append({"k": "hit", "f": 0, "t": 2, "q": 9,
                          "a": {"by": "P", "t": "Toad", "enemy": True, "sourceSlot": 0, "card": "CARD.STRIKE",
                                "total": 15, "unb": 15, "ovk": 30}})
        d = er.records(lg, 0)["damageInTurn"]
        self.assertEqual((d["turn"], d["n"], d["dealt"], d["overkill"]), (2, 45, 15, 30))

    def test_turn_damage_of_a_log_without_ovk_is_dealt_only(self):
        d = er.records(log({"total": 12, "unb": 12}, {"total": 15, "unb": 15}), 0)["damageInTurn"]
        self.assertEqual(d["n"], 27)
        self.assertNotIn("dealt", d)
        self.assertNotIn("overkill", d)

    def test_a_log_without_ovk_says_nothing_about_overkill(self):
        r = er.records(log({"total": 12, "unb": 12}), 0)
        self.assertEqual((r["mostOverkill"], r["overkillTotal"]), (None, None))
        self.assertEqual(r["largestHit"]["n"], 12)

    def test_zero_overkill_is_recorded_as_zero(self):
        r = er.records(log({"total": 5, "unb": 5, "ovk": 0}), 0)
        self.assertEqual((r["mostOverkill"], r["overkillTotal"]), (None, 0))


if __name__ == "__main__":
    unittest.main()
