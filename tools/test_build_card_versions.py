"""python tools/test_build_card_versions.py"""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import build_card_versions as bcv  # noqa: E402


def item(title, day, *lines):
    return {"title": title, "date": day * 86400, "contents": "\n".join(f"[*]{l}" for l in lines)}


class CardVersions(unittest.TestCase):
    NEWS = [
        item("Patch v0.110.0", 1, "Nerfed [b]Havoc[/b] card cost."),
        item("Patch v0.112.0", 2, "Reworked [b]Havoc[/b] card.", "Fixed [b]Iron Wave[/b] card text."),
        item("Patch v0.115.0 beta", 3, "Buffed [b]Havoc[/b] card."),
        item("Patch v0.111.0", 4, "Buffed [b]Iron Wave[/b] card."),
    ]
    NAMES = {"CARD.HAVOC": "Havoc", "CARD.IRON_WAVE": "Iron Wave", "CARD.OTHER": "Other"}

    def test_newest_non_fixed_change_wins_and_beta_is_skipped(self):
        got = bcv.card_versions(self.NEWS, self.NAMES, beta=("v0.115.0",))
        self.assertEqual(got, {"CARD.HAVOC": "v0.112.0", "CARD.IRON_WAVE": "v0.111.0"})

    def test_without_the_beta_list_the_beta_change_counts(self):
        self.assertEqual(bcv.card_versions(self.NEWS, self.NAMES)["CARD.HAVOC"], "v0.115.0")


if __name__ == "__main__":
    unittest.main()
