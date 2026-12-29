"""The relic list prices (relic_prices.json) against the rule read from the game's source.

Run with infra/.venv/Scripts/python tools/test_derive_relic_prices.py
"""
import hashlib
import importlib.util
import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
_SPEC = importlib.util.spec_from_file_location("derive_relic_prices", ROOT / "tools" / "derive_relic_prices.py")
relics = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(relics)
sys.path.insert(0, str(ROOT))
import run  # noqa: E402

# Parser version -> digest of the price table it shipped with. Stored runs are only re-read on a parser bump.
PRICE_DIGESTS = {33: "34b4e8eb5c35a600"}
# The list price of each rarity a shop sells (the game's RelicModel.MerchantCost).
SOLD = {"Common": 175, "Uncommon": 225, "Rare": 275, "Shop": 200}

SOURCE = """
public virtual int MerchantCost => Rarity switch
{
    RelicRarity.Common => 175, RelicRarity.Uncommon => 225, RelicRarity.Rare => 275, RelicRarity.Shop => 200,
    RelicRarity.Ancient => 999999999, RelicRarity.None => 1,
};
"""
CLASS = "public override RelicRarity Rarity => RelicRarity.%s;"


class Rule(unittest.TestCase):
    def test_price_by_rarity_override_or_not_sold(self):
        by_rarity = relics.rarity_prices(SOURCE)
        self.assertEqual(relics.relic_price(CLASS % "Rare", by_rarity), 275)
        self.assertEqual(relics.relic_price("public override int MerchantCost => 50;", by_rarity), 50)
        self.assertIsNone(relics.relic_price(CLASS % "Ancient", by_rarity))
        self.assertEqual(relics.relic_id("FakeLeesWaffle"), "RELIC.FAKE_LEES_WAFFLE")

    def test_a_source_that_no_longer_reads_this_way_fails(self):
        by_rarity = relics.rarity_prices(SOURCE)
        for bad in (SOURCE.replace("RelicRarity.Shop", "RelicRarity.Store"), "no rule here"):
            with self.assertRaises(ValueError):
                relics.rarity_prices(bad)
        with self.assertRaises(ValueError):
            relics.relic_price("public override int MerchantCost => Cost();", by_rarity)

    def test_the_shipped_file_matches_the_source(self):
        if not (relics.MODELS / "RelicModel.cs").exists():
            self.skipTest("no decompiled game (pck_recover_full)")
        self.assertEqual(json.loads(relics.OUT.read_text(encoding="utf-8")), relics.table_from_source(relics.MODELS))


class Table(unittest.TestCase):
    def test_every_relic_a_shop_sells_has_its_price(self):
        data = ROOT / "relic_data.json"
        if not data.is_file():
            self.skipTest("no relic_data.json")
        prices = json.loads(relics.OUT.read_text(encoding="utf-8"))["prices"]
        wrong = {rid: (info["rarity"], prices.get(rid))
                 for rid, info in json.loads(data.read_text(encoding="utf-8")).items()
                 if info.get("rarity") in SOLD and prices.get(rid) != SOLD[info["rarity"]]}
        self.assertEqual(wrong, {}, "relic_prices.json is stale: python tools/derive_relic_prices.py --write")

    def test_a_changed_price_table_comes_with_a_parser_bump(self):
        table = json.loads(relics.OUT.read_text(encoding="utf-8"))
        digest = hashlib.sha256(json.dumps(table, sort_keys=True, separators=(",", ":")).encode()).hexdigest()[:16]
        pinned = PRICE_DIGESTS[max(v for v in PRICE_DIGESTS if v <= run.PARSER_VERSION)]
        self.assertEqual(digest, pinned, "relic_prices.json changed. Stored runs are only re-read on a parser bump: "
                         "raise run.PARSER_VERSION and add that version with this digest to PRICE_DIGESTS")


if __name__ == "__main__":
    unittest.main()
