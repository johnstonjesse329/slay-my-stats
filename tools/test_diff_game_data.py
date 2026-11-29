"""Tests for the vanished-field gate in diff_game_data.py:  python -m unittest tools/test_diff_game_data.py"""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from diff_game_data import vanished_fields


def cards(n, **fields):
    return {f"C.{i}": {"title": "x", **{k: v(i) for k, v in fields.items()}} for i in range(n)}


class VanishedFields(unittest.TestCase):
    def test_flags_vanished_field(self):
        old = {"cards": cards(70, energyUpgraded=lambda i: 0)}
        new = {"cards": cards(70)}
        self.assertEqual(vanished_fields(old, new),
                         [{"kind": "cards", "field": "energyUpgraded", "before": 70, "after": 0}])

    def test_few_entries_not_flagged(self):
        old = {"cards": cards(70, a=lambda i: 1 if i < 5 else None)}
        for c in old["cards"].values():
            if c["a"] is None:
                del c["a"]
        self.assertEqual(vanished_fields(old, {"cards": cards(70)}), [])

    def test_mostly_kept_not_flagged(self):
        old = {"cards": cards(50, a=lambda i: 1)}
        new = {"cards": cards(50, a=lambda i: 1)}
        for i in range(10):
            del new["cards"][f"C.{i}"]["a"]
        self.assertEqual(vanished_fields(old, new), [])

    def test_new_field_not_flagged(self):
        self.assertEqual(vanished_fields({"cards": cards(30)}, {"cards": cards(30, a=lambda i: 1)}), [])

    def test_removed_entries_not_counted(self):
        old = {"relics": cards(30, a=lambda i: 1)}
        new = {"relics": {k: v for k, v in cards(30, a=lambda i: 1).items() if k == "C.0"}}
        self.assertEqual(vanished_fields(old, new), [])


if __name__ == "__main__":
    unittest.main()
