"""The shop card table (card_shop.json) against its sources and the game-build snapshots.

Run with infra/.venv/Scripts/python tools/test_derive_card_shop.py
"""
import hashlib
import importlib.util
import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
_SPEC = importlib.util.spec_from_file_location("derive_card_shop", ROOT / "tools" / "derive_card_shop.py")
cards = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(cards)
sys.path.insert(0, str(ROOT))
import run  # noqa: E402
import shop_prices_seed as sps  # noqa: E402

# Parser version -> digest of the card table it shipped with. Stored runs are only re-read on a parser bump.
TABLE_DIGESTS = {35: "c0e5ef907bd5926e", 38: "eedeeb8cf28e2ff2"}


class Table(unittest.TestCase):
    def test_the_shipped_file_matches_its_sources(self):
        card_data = cards.snapshot_cards()
        if not card_data:
            self.skipTest("no game_builds snapshots")
        want = cards.table_from_sources(card_data, cards.read(cards.SHOP_PRICES), cards.read(cards.RETIRED_IDS), cards.snapshot_potions())
        self.assertEqual(cards.read(cards.OUT), want,
                         "card_shop.json is stale: python tools/derive_card_shop.py --write")

    def test_the_prices_are_the_replays(self):
        table = cards.read(cards.OUT)
        self.assertEqual((table["bases"], table["colourless"]), (sps.CARD_BASES, sps.COLOURLESS_FACTOR))
        self.assertEqual(cards.COLOURLESS, sps.COLOURLESS)

    def test_every_snapshot_agrees_with_the_table_at_its_version(self):
        snapshots = sorted((ROOT / "game_builds").glob("v*.json"))
        if not snapshots:
            self.skipTest("no game_builds snapshots")
        for path in snapshots:
            info = run._card_info(path.stem)
            wrong = {card: (tuple(was), info(card))
                     for card, was in cards.sold_cards(cards.read(path)["catalog"]["cardData"]).items()
                     if info(card) != tuple(was)}
            with self.subTest(path.stem):
                self.assertEqual(wrong, {})

    def test_the_first_boundary_above_the_version_that_names_a_field_wins(self):
        made = cards.earlier_values({"earlier": {"CARD.OUTBREAK": [{"before": "v0.110.0", "rarity": "Uncommon"}]}})
        self.assertEqual(made["CARD.OUTBREAK"], [{"before": "v0.110.0", "rarity": "Uncommon", "type": "Power"}])
        info = run._card_info("v0.109.0")
        self.assertEqual((info("CARD.OUTBREAK"), run._card_info("v0.115.0")("CARD.FEAR")),
                         (("Uncommon", "Power"), ("Common", "Skill")))
        self.assertEqual(run._card_info("v0.114.0")("CARD.FEAR"), ("Common", "Attack"))
        self.assertEqual(info("CARD.STRIKE_IRONCLAD"), ())     # a game card no shop sells
        self.assertIsNone(info("CARD.SOME_OTHER_MODS_CARD"))

    def test_a_changed_table_comes_with_a_parser_bump(self):
        table = cards.read(cards.OUT)
        digest = hashlib.sha256(json.dumps(table, sort_keys=True, separators=(",", ":")).encode()).hexdigest()[:16]
        pinned = TABLE_DIGESTS[max(v for v in TABLE_DIGESTS if v <= run.PARSER_VERSION)]
        self.assertEqual(digest, pinned, "card_shop.json changed. Stored runs are only re-read on a parser bump: "
                         "raise run.PARSER_VERSION and add that version with this digest to TABLE_DIGESTS")


if __name__ == "__main__":
    unittest.main()
