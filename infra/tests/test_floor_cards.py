"""The cards a floor tooltip on the run page lists (js/run-detail.js), run in node.

    infra\\.venv\\Scripts\\python.exe -m unittest tests.test_floor_cards   (from infra/)
"""
import json
import re
import shutil
import subprocess
import sys
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
NODE = shutil.which("node")
sys.path.insert(0, str(REPO / "tools"))
import check_published  # noqa: E402


def cut(name, start, end):
    """The source of js/<name> from the line starting `start` up to and including `end`."""
    src = (REPO / "js" / name).read_text(encoding="utf-8")
    return re.search(rf"^{re.escape(start)}.*?{end}", src, re.S | re.M)[0]


def function(name, fn):
    return cut(name, f"function {fn}(", r"^}")


def node(code):
    out = subprocess.run([NODE, "-"], input=code, capture_output=True, text=True, encoding="utf-8", timeout=30)
    if out.returncode:
        raise AssertionError(out.stderr)
    return json.loads(out.stdout)


STUBS = """
const renderCardFace = id => ART ? `<img class="cardface" alt="${id}">` : "";
const cardPopAttrs = id => `data-card-pop="${id}"`, fmtCardLabel = id => id.replace(/^CARD\\./, "");
const fmtPotionLabel = id => id, fmtRelicLabel = id => id, fmtNodeLabel = id => id, fmtInt = String;
const thumbSrc = s => s, relicImgSrc = () => "", potionImgSrc = () => "", encounterArtHtml = () => "", helpTipHtml = () => "";
const detailForeign = false, _encAvgDmg = {};
"""


def ids(*names):
    return [f"CARD.{n}" for n in names]


STARTER = ids(*["STRIKE_IRONCLAD"] * 5, *["DEFEND_IRONCLAD"] * 4, "BASH", "ASCENDERS_BANE")


def run(floors, deck=(), added=(), lost=(), **extra):
    """A run of `floors` timeline nodes: {floor number (1-based): node fields}."""
    return {"char": "IRONCLAD", "finalDeck": [{"id": i} for i in deck], "deckAdded": list(added),
            "cardsLost": [list(x) for x in lost],
            "timeline": [{"floor": f - 1, "type": "monster", **fields} for f, fields in floors.items()], **extra}


@unittest.skipUnless(NODE, "node is not installed")
class FloorCards(unittest.TestCase):
    def code(self, art=True):
        return (f"const ART = {json.dumps(art)};" + STUBS
                + cut("run-detail.js", "const STARTING_DECKS", r";$") + "\n"
                + "".join(function("run-detail.js", f) + "\n"
                          for f in ("heldItems", "floorCardsGained", "nodeCardRow", "buildNodeTooltip")))

    def gained(self, data):
        """{floor number (1-based): gained ids}."""
        got = node(self.code() + f"console.log(JSON.stringify([...floorCardsGained({json.dumps(data)})]));")
        return {floor + 1: cards for floor, cards in got}

    def tooltip(self, data, floor, art=True):
        """[(section heading, [(card id, count)])] of one floor's card rows."""
        html = node(self.code(art) + f"""const run = {json.dumps(data)};
            const n = run.timeline.find(n => n.floor === {floor - 1});
            console.log(JSON.stringify(buildNodeTooltip(n, run, floorCardsGained(run).get(n.floor))));""")
        out = []
        for part in html.split('<div class="nt-section">')[1:]:
            heading = part.split("<")[0]
            cards = []
            for face in part.split('<div class="nt-cardface')[1:]:
                card = face.split('data-card="')[1].split('"')[0]
                count = face.split('<span class="tile-count">×')
                cards.append((card, int(count[1].split("<")[0]) if len(count) > 1 else 1))
            out.append((heading, cards))
        return out

    def test_starting_decks_match_the_daily_check(self):
        """Two hand-written tables; Ascender's Bane is in both."""
        page = node(cut("run-detail.js", "const STARTING_DECKS", r";$")
                    + "\nconsole.log(JSON.stringify(STARTING_DECKS));")
        bane = "CARD.ASCENDERS_BANE"
        self.assertEqual({char: {i: n for i, n in deck if i != bane} for char, deck in page.items()},
                         {char: {i: n for i, n in deck.items() if i != bane}
                          for char, deck in check_published.STARTING_CARDS.items()})

    def test_relic_cards_show(self):
        cards = ids("ANGER", "CLEAVE", "FEED")
        data = run({7: {}}, cards, [7, 7, 7])
        self.assertEqual(self.gained(data), {7: cards})
        self.assertEqual(self.tooltip(data, 7), [("Rewards:", [(c, 1) for c in cards])])

    def test_a_picked_card_is_not_doubled(self):
        data = run({3: {"cardsRewarded": ids("ANGER")}}, ids("ANGER"), [3])
        self.assertEqual(self.gained(data), {})
        self.assertEqual(self.tooltip(data, 3), [("Rewards:", [("CARD.ANGER", 1)])])

    def test_a_second_copy_of_a_picked_card_counts(self):
        data = run({3: {"cardsRewarded": ids("ANGER")}}, ids("ANGER", "ANGER"), [3, 3])
        self.assertEqual(self.gained(data), {3: ids("ANGER")})
        self.assertEqual(self.tooltip(data, 3), [("Rewards:", [("CARD.ANGER", 2)])])

    def test_floor_one_leaves_out_the_starting_deck(self):
        deck = STARTER + ids("OFFERING")
        self.assertEqual(self.gained(run({1: {}}, deck, [1] * len(deck))), {1: ids("OFFERING")})

    def test_an_extra_strike_on_floor_one_shows(self):
        deck = STARTER + ids("STRIKE_IRONCLAD")
        self.assertEqual(self.gained(run({1: {}}, deck, [1] * len(deck))), {1: ids("STRIKE_IRONCLAD")})

    def test_a_card_later_removed_still_shows(self):
        data = run({4: {}, 9: {}}, lost=[("CARD.CLUMSY", 4, 9)])
        self.assertEqual(self.gained(data), {4: ids("CLUMSY")})

    def test_a_transform_result_shows(self):
        deck = STARTER[1:] + ids("WHIRLWIND")
        data = run({1: {}, 5: {}}, deck, [1] * (len(deck) - 1) + [5], [("CARD.STRIKE_IRONCLAD", 1, 5)])
        self.assertEqual(self.gained(data), {5: ids("WHIRLWIND")})

    def test_a_shop_lists_only_what_was_gained(self):
        data = run({6: {"type": "shop", "cardsBought": ids("ANGER"), "cardsSkipped": ids("CLASH"),
                        "cardsRemoved": ids("BASH")}}, ids("ANGER", "FEED"), [6, 6])
        self.assertEqual(self.tooltip(data, 6), [
            ("Cards offered:", [("CARD.ANGER", 1), ("CARD.CLASH", 1)]),
            ("Rewards:", [("CARD.FEED", 1)]),
            ("Card removed:", [("CARD.BASH", 1)])])

    def shop_sections(self, bought=(), rewarded=(), copies=1):
        data = run({6: {"type": "shop", "cardsBought": list(bought), "cardsRewarded": list(rewarded)}},
                   ids(*["FEED"] * copies), [6] * copies)
        return self.tooltip(data, 6)

    def test_a_shop_card_bought_is_not_in_rewards(self):
        self.assertEqual(self.shop_sections(bought=ids("FEED")), [("Cards offered:", [("CARD.FEED", 1)])])

    def test_a_shop_card_rewarded_shows_once_in_rewards(self):
        self.assertEqual(self.shop_sections(rewarded=ids("FEED")), [("Rewards:", [("CARD.FEED", 1)])])

    def test_one_shop_copy_bought_and_one_rewarded(self):
        self.assertEqual(self.shop_sections(ids("FEED"), ids("FEED"), copies=2), [
            ("Cards offered:", [("CARD.FEED", 1)]), ("Rewards:", [("CARD.FEED", 1)])])

    def test_nothing_without_a_floor_per_card(self):
        for extra in ({"deckAdded": None}, {"deckAdded": [2]}, {"finalDeck": None, "cardsLost": None, "timeline": None}):
            data = run({2: {}}, ids("ANGER", "FEED"), [2, 2], **extra)
            self.assertEqual(self.gained(data), {}, extra)

    def test_many_copies_are_one_face(self):
        data = run({8: {}}, ids(*["SOUL"] * 1458), [8] * 1458)
        self.assertEqual(self.tooltip(data, 8), [("Rewards:", [("CARD.SOUL", 1458)])])

    def test_the_skipped_row_is_not_collapsed(self):
        data = run({2: {"cardsSkipped": ids("CLASH", "CLASH")}})
        self.assertEqual(self.tooltip(data, 2), [("Skipped:", [("CARD.CLASH", 1), ("CARD.CLASH", 1)])])

    def test_without_art_the_count_follows_the_name(self):
        data = run({2: {}}, ids("ANGER", "ANGER"), [2, 2])
        html = node(self.code(art=False)
                    + f"console.log(JSON.stringify(buildNodeTooltip({json.dumps(data['timeline'][0])}, {{}}, {json.dumps(ids('ANGER', 'ANGER'))})));")
        self.assertIn('<div class="nt-reward-card">ANGER ×2</div>', html)


if __name__ == "__main__":
    unittest.main()
