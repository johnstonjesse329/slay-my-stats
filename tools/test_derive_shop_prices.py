"""The card shop price rule (shop_prices.json) and what the page makes of it.

Run with infra/.venv/Scripts/python tools/test_derive_shop_prices.py
"""
import importlib.util
import json
import re
import shutil
import struct
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
_SPEC = importlib.util.spec_from_file_location("derive_shop_prices", ROOT / "tools" / "derive_shop_prices.py")
shop = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(shop)

SOURCE = """
private static int GetCost(CardModel card)
{
    int num = card.Rarity switch { CardRarity.Rare => 150, CardRarity.Uncommon => 75, _ => 50, };
    if (card.Pool is ColorlessCardPool) { num = Mathf.RoundToInt((float)num * 1.15f); }
    return num;
}
"""
RULE = {"base": {"Rare": 150, "Uncommon": 75}, "default": 50, "colorlessMultiplier": 1.15}


def shipped():
    return json.loads((ROOT / "shop_prices.json").read_text(encoding="utf-8"))


class Rule(unittest.TestCase):
    def test_the_rule_is_read_from_the_source(self):
        self.assertEqual(shop.card_rule(SOURCE), RULE)

    def test_a_source_that_no_longer_reads_this_way_fails(self):
        with self.assertRaises(ValueError):
            shop.card_rule(SOURCE.replace("ColorlessCardPool", "OtherPool"))

    def test_a_disagreeing_file_is_reported(self):
        table = dict(RULE, default=55, discountRelics={})
        self.assertEqual(shop.mismatches(table, RULE, {}), ["default"])

    @unittest.skipUnless(shop.SOURCE.exists(), "the game's decompiled source is not on this machine")
    def test_the_checked_in_table_matches_the_source(self):
        rule = shop.card_rule(shop.SOURCE.read_text(encoding="utf-8-sig"))
        self.assertEqual(shop.mismatches(shipped(), rule, shop.discount_relics()), [])

    def test_the_run_db_uses_the_same_prices(self):
        sys.path.insert(0, str(ROOT / "tools"))
        import run_db
        table = shipped()
        for rarity in ("Common", "Uncommon", "Rare"):
            base = table["base"].get(rarity, table["default"])
            self.assertEqual(run_db.shop_base("card", rarity), base)
            # the game rounds a float32 product, halves to even
            product = struct.unpack("f", struct.pack("f", base * table["colorlessMultiplier"]))[0]
            self.assertEqual(run_db.shop_base("card", rarity, colorless=True), round(product))


class Earlier(unittest.TestCase):
    cards = {"CARD.T": {"title": "Taunt", "rarity": "Common"}, "CARD.A": {"title": "Salvo", "rarity": "Uncommon"},
             "CARD.B": {"title": "Splash", "rarity": "Rare"}, "CARD.O": {"title": "Outbreak", "rarity": "Rare"}}

    def note(self, version, date, *lines):
        return {"title": f"Patch Notes - {version}", "date": date, "contents": "".join(f"[*]{x}\n" for x in lines)}

    def test_changes_come_from_the_notes_first_version_first(self):
        notes = [
            self.note("v0.111.0", 1, "Changed [b]Salvo and Splash[/b] cards: swapped rarities, Splash is now Rare"),
            self.note("v0.111.1", 2, "Changed [b]Salvo and Splash[/b] cards: swapped rarities.",
                      "Changed [b]Taunt[/b] card: Block down. Rarity decreased from Uncommon \u2192 Common.",
                      'Reworked [b]Outbreak[/b] card: Uncommon - Power - "A rare thing." \u2192 Rare - Skill - "B."')]
        got = shop.earlier_rarities(notes, self.cards)
        self.assertEqual({k: [(e["before"], e["rarity"]) for e in v] for k, v in got.items()},
                         {"CARD.A": [("v0.111.0", "Rare")], "CARD.B": [("v0.111.0", "Uncommon")],
                          "CARD.O": [("v0.111.1", "Uncommon")], "CARD.T": [("v0.111.1", "Uncommon")]})

    def test_purchases_move_a_change_the_notes_state_late(self):
        notes = [self.note("v0.111.1", 1,
                           "Changed [b]Taunt[/b] card: Block down. Rarity decreased from Uncommon \u2192 Common.")]
        got = shop.earlier_rarities(notes, {"CARD.TAUNT": {"title": "Taunt", "rarity": "Common"}})
        self.assertEqual(got, {"CARD.TAUNT": [{"before": "v0.109.0", "rarity": "Uncommon", "source": "purchases"}]})

    def test_an_unread_rarity_note_fails(self):
        with self.assertRaises(ValueError):
            shop.rarity_changes("Changed Taunt card: it is of a lower rarity now")

    @unittest.skipUnless(shop.CARD_DATA.exists(), "card_data.json is not on this machine")
    def test_the_checked_in_section_matches_the_notes(self):
        self.assertEqual(shipped()["earlier"], shop.earlier_from_files())


def version_nums(build):
    return tuple(int(n) for n in re.findall(r"\d+", build))


def changes_between_mapped(mappings: dict, earlier: dict) -> list:
    """(card, run version, data version, change) for every "earlier" change that falls between
    a mapped version and the version it is drawn with: the page picks the rarity by the run's
    version, so it would disagree with the data shown."""
    return [(card, run, data, e["before"])
            for run, data in mappings.items() for card, changes in earlier.items() for e in changes
            if (version_nums(run) < version_nums(e["before"])) != (version_nums(data) < version_nums(e["before"]))]


class MappedVersions(unittest.TestCase):
    def test_a_change_between_the_two_versions_is_found(self):
        earlier = {"CARD.A": [{"before": "v0.113.1"}], "CARD.B": [{"before": "v0.114.0"}]}
        self.assertEqual(changes_between_mapped({"v0.113.1": "v0.113.0"}, earlier),
                         [("CARD.A", "v0.113.1", "v0.113.0", "v0.113.1")])

    def test_no_rarity_change_falls_between_a_mapped_version_and_its_data(self):
        policy = json.loads((ROOT / "tools" / "game_builds_policy.json").read_text(encoding="utf-8"))
        self.assertEqual(changes_between_mapped(policy["mappings"], shipped()["earlier"]), [])


class DiscountRelics(unittest.TestCase):
    def test_the_percentages_come_from_the_relics_themselves(self):
        got = shop.discount_relics()
        self.assertEqual(got["RELIC.MEMBERSHIP_CARD"], 50)
        self.assertEqual(got["RELIC.THE_COURIER"], 20)


def choice_js():
    """site/boot.js catalogChoice, the rule js/game-builds.js calls, with a window to hang it on."""
    boot = (ROOT / "site" / "boot.js").read_text(encoding="utf-8")
    return "const window = {};\n" + boot[boot.index("window.catalogChoice = function"):boot.index("// end catalogChoice")]


class PagePrice(unittest.TestCase):
    """shopPriceOf (js/card-face.js) through whatIfPrice (js/whatif.js), with each
    version's card data in DATA as js/game-builds.js puts it there."""

    @unittest.skipUnless(shutil.which("node"), "node not installed")
    def test_a_run_without_its_own_data_takes_the_earlier_rarity(self):
        face = (ROOT / "js" / "card-face.js").read_text(encoding="utf-8")
        cards = (ROOT / "js" / "cards-page.js").read_text(encoding="utf-8")
        builds = (ROOT / "js" / "game-builds.js").read_text(encoding="utf-8")
        data = {"shopPrices": shipped(),
                "gameBuilds": {"latest": "v0.115.0", "first": "v0.111.0",
                               "builds": {"v0.111.0": {}, "v0.115.0": {}}, "mappings": {"v0.111.1": "v0.111.0"}},
                "cardData": {"CARD.TAUNT": {"rarity": "Common"}, "CARD.BLOODLETTING": {"rarity": "Uncommon"}}}
        versions = ["v0.108.0", "v0.109.1", "v0.110.1", "v0.111.0", "v0.114.0", "UNKNOWN", None]
        script = "\n".join([
            "const DATA = %s; let gameDataWanted = null, gameDataShown = null;" % json.dumps(data),
            "const cardInfo = id => DATA.cardData[id] || null;",
            cards[cards.index("const buildNums"):cards.index('// "v0.113.0')],
            choice_js(),
            builds[builds.index("function gameDataFor"):builds.index("// Whether a build has game data")],
            face[face.index("function shopPriceOf"):face.index("// The relics the run was holding")],
            "console.log(JSON.stringify(%s.map(build => { gameDataWanted = {build}; gameDataShown = gameDataFor(build);"
            " return [shopPriceOf('CARD.TAUNT'), shopPriceOf('CARD.BLOODLETTING')]; })));" % json.dumps(versions),
        ])
        out = json.loads(subprocess.run([shutil.which("node"), "-e", script], capture_output=True,
                                        text=True, check=True).stdout)
        # v0.111.0 has its own data, so nothing overrides it
        self.assertEqual(out, [[75, 50], [50, 75], [50, 75], [50, 75], [50, 75], [50, 75], [50, 75]])

    @unittest.skipUnless(shutil.which("node"), "node not installed")
    def test_a_run_whose_data_would_not_load_takes_the_earlier_rarity(self):
        face = (ROOT / "js" / "card-face.js").read_text(encoding="utf-8")
        cards = (ROOT / "js" / "cards-page.js").read_text(encoding="utf-8")
        # v0.111.0 has data of its own, but it did not load: today's data is shown (gameDataShown is null)
        data = {"shopPrices": shipped(), "cardData": {"CARD.EXPLOSIVE_ARROWS": {"rarity": "Uncommon"}},
                "gameBuilds": {"latest": "v0.115.0", "builds": {"v0.111.0": {}, "v0.115.0": {}}}}
        script = "\n".join([
            "const DATA = %s; let gameDataWanted = {build: 'v0.111.0'}, gameDataShown = null;" % json.dumps(data),
            "const cardInfo = id => DATA.cardData[id] || null;",
            cards[cards.index("const buildNums"):cards.index('// "v0.113.0')],
            face[face.index("function shopPriceOf"):face.index("// The relics the run was holding")],
            "console.log(JSON.stringify(shopPriceOf('CARD.EXPLOSIVE_ARROWS')));",
        ])
        out = json.loads(subprocess.run([shutil.which("node"), "-e", script], capture_output=True,
                                        text=True, check=True).stdout)
        self.assertEqual(out, 150)

    @unittest.skipUnless(shutil.which("node"), "node not installed")
    def test_prices_follow_the_runs_card_data(self):
        face = (ROOT / "js" / "card-face.js").read_text(encoding="utf-8")
        whatif = (ROOT / "js" / "whatif.js").read_text(encoding="utf-8")

        def fn(src, name):
            start = src.index(f"function {name}(")
            return src[start:src.index("\n}", start) + 2]

        def card(rarity, pool="IRONCLAD"):
            return {"rarity": rarity, "pool": pool}

        old = {"CARD.TAUNT": card("Uncommon"), "CARD.MOTIF": card("Uncommon", "FOOL")}
        now = {"CARD.TAUNT": card("Common"), "CARD.MOTIF": card("Rare", "FOOL"),
               "CARD.CU": card("Uncommon", "colorless"), "CARD.CR": card("Rare", "colorless"),
               "CARD.CC": card("Common", "colorless"), "CARD.NONE": {"pool": "colorless"}}
        script = "\n".join([
            "const DATA = {shopPrices: %s, cardData: {}};" % json.dumps(shipped()),
            "const cardInfo = id => DATA.cardData[id] || null;",
            "const relicInfo = () => null; const fmtRelicLabel = id => id;",
            "const rarityForRun = (id, rarity) => rarity;",
            fn(face, "shopPriceOf"), fn(face, "shopDiscountOf"), fn(whatif, "whatIfPrice"),
            "const run = (cards, ids, relics = []) => { DATA.cardData = cards;"
            " return ids.map(id => whatIfPrice(id, relics)?.price ?? null); };",
            "const old = %s, now = %s;" % (json.dumps(old), json.dumps(now)),
            "console.log(JSON.stringify([run(old, ['CARD.TAUNT', 'CARD.MOTIF']), run(now, Object.keys(now)),"
            " run(now, ['CARD.MOTIF', 'CARD.CR'], ['RELIC.MEMBERSHIP_CARD']),"
            " run(now, ['CARD.MOTIF', 'CARD.MISSING'], ['RELIC.THE_COURIER'])]));",
        ])
        out = json.loads(subprocess.run([shutil.which("node"), "-e", script], capture_output=True,
                                        text=True, check=True).stdout)
        self.assertEqual(out, [[75, 75], [50, 150, 86, 172, 58, None], [75, 86], [120, None]])


if __name__ == "__main__":
    unittest.main()
