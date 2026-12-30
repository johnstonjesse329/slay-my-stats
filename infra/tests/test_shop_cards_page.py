"""The shop hover (js/card-face.js) and What if (js/whatif.js) read a shop floor's cardsOffered rows."""
import json
import shutil
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
FACE = (ROOT / "js" / "card-face.js").read_text(encoding="utf-8")
WHATIF = (ROOT / "js" / "whatif.js").read_text(encoding="utf-8")

# every card lists at 100; the run walked in with 80 gold
STUBS = """
const shopPriceOf = () => 100, cardPopAttrs = () => "", renderCardFace = id => "",
  nodeCardRow = () => "", fmtCardLabel = x => x, fmtRelicLabel = x => x;
"""


def cut(src, start, end):
    at = src.index(start)
    return src[at:src.index(end, at)]


def fn(src, name):
    start = src.index(f"function {name}(")
    return src[start:src.index("\n}", start) + 2]


def run_js(body):
    rows = cut(FACE, "function shopCardRows", "// A shop's shelf with what each card cost")
    script = "\n".join([STUBS, rows, fn(FACE, "relicsHeldBefore"), fn(FACE, "deckShelfRowHtml"),
                        fn(FACE, "deckOffersTipHtml"), fn(WHATIF, "whatIfChoicePoints"),
                        fn(WHATIF, "whatIfFreeCopies"), body])
    return json.loads(subprocess.run([shutil.which("node"), "-e", script], capture_output=True,
                                     text=True, check=True).stdout)


def row(picked=False, floor=3, **flags):
    return {"floor": floor, "type": "shop", "picked": picked, **flags}


def hover(offered, gold=80):
    node = {"floor": 3, "type": "shop", "cardsSkipped": list(offered)}
    html = run_js(f"""
const html = deckOffersTipHtml({json.dumps(node)}, 4, {gold}, null, null, shopCardRows({json.dumps(offered)}));
const out = {{}};
for (const cell of html.split('data-card="').slice(1)) {{
  const price = cell.match(/class="deck-shop-price( deck-shop-price-over)?"( title="([^"]*)")?>(\\d+)</);
  out[cell.split('"')[0]] = price ? [!!price[1], price[3] || "", Number(price[4])] : null;
}}
console.log(JSON.stringify(out));""")
    return html


@unittest.skipUnless(shutil.which("node"), "Node required")
class ShopHover(unittest.TestCase):
    def test_reach_comes_from_the_row(self):
        got = hover({"POOR": [row(void="gold")], "SALE": [row()], "UNSURE": [row(void="price_unknown")],
                     "DECLINED": [row(reward=True)], "BOTH": [row(reward=True), row()]})
        self.assertEqual(got, {"POOR": [True, "More than the 80 gold the run had", 100],
                               "SALE": None, "UNSURE": [False, "", 100], "BOTH": None})

    def test_the_gold_sentence_needs_a_listed_price_above_the_gold(self):
        offered = {"POOR": [row(void="gold")]}
        self.assertEqual(hover(offered, gold=100), {"POOR": [True, "", 100]})
        self.assertEqual(hover(offered, gold=99), {"POOR": [True, "More than the 99 gold the run had", 100]})

    def test_a_run_without_flags_keeps_the_gold_rule(self):
        got = hover({"LEFT": [row()]})
        self.assertEqual(got, {"LEFT": [True, "More than the 80 gold the run had", 100]})


@unittest.skipUnless(shutil.which("node"), "Node required")
class WhatIfShop(unittest.TestCase):
    def points(self, run):
        return run_js(f"console.log(JSON.stringify(whatIfChoicePoints({json.dumps(run)})));")

    def test_declined_rewards_and_free_copies(self):
        node = {"floor": 3, "type": "shop", "gold": 0, "cardsBought": ["A"],
                "cardsRewarded": ["A", "A", "A", "ORRERY", "MIRRORED"], "cardsSkipped": ["LEFT", "DECLINED"]}
        offered = {"A": [row(True), row(True, reward=True)], "LEFT": [row()], "DECLINED": [row(reward=True)],
                   "ORRERY": [row(True, reward=True)]}
        base = {"timeline": [node], "cardsOffered": offered, "finalRelics": [{"id": "RELIC.BING_BONG"}]}
        point = self.points(base)[0]
        self.assertEqual(point["options"], ["A", "LEFT"])
        self.assertEqual(point["copies"], {"A": 1})
        # Hoarder adds two more per purchase, and the reward pick of the same card is never a copy
        self.assertEqual(self.points({**base, "modifiers": ["MODIFIER.HOARDER"]})[0]["copies"], {"A": 2})
        self.assertEqual(self.points({**base, "finalRelics": []})[0]["copies"], {})


import run


def booked_run(**over):
    """A multiplayer shop as a run file from another player's PC records it."""
    shop = {"player_id": 1, "current_gold": 100, "gold_spent": 0, "gold_lost": 80,
            "card_choices": [{"card": {"id": "CARD.SHRUG_IT_OFF"}, "was_picked": True}]
            + [{"card": {"id": c}, "was_picked": False} for c in SHELF_CARDS],
            "cards_gained": [{"id": "CARD.SHRUG_IT_OFF"}], **over}
    return {"build_id": "v0.114.0", "players": [{"id": 1}],
            "map_point_history": [[{"map_point_type": "shop", "rooms": [{"room_type": "shop"}],
                                    "player_stats": [shop]}]]}


SHELF_CARDS = ["CARD.ANGER", "CARD.SHRUG_IT_OFF", "CARD.INFLAME"]


class PurchasesBookedAsLostGold(unittest.TestCase):
    def shop(self, **over):
        data = booked_run(**over)
        floor = run.extract_timeline(data, 0)[0]
        return floor["cardsBought"], floor["cardsRewarded"], floor["cardsSkipped"]

    def test_a_covered_purchase_is_bought_and_its_shelf_copy_not_skipped(self):
        self.assertEqual(self.shop(), (["CARD.SHRUG_IT_OFF"], [], ["CARD.ANGER", "CARD.INFLAME"]))

    def test_unproven_ones_stay_as_before(self):
        for over in ({"gold_lost": 1}, {"gold_lost": 0},
                     {"relic_choices": [{"choice": "RELIC.ORRERY", "was_picked": True}]}):
            with self.subTest(over=over):
                self.assertEqual(self.shop(**over)[1], ["CARD.SHRUG_IT_OFF"])
        data = booked_run(potion_choices=[{"choice": "POTION.SOMEMOD-BREW", "was_picked": False}])
        self.assertEqual(run.extract_timeline(data, 0)[0]["cardsRewarded"], ["CARD.SHRUG_IT_OFF"])
        data = booked_run()
        data["modifiers"] = [{"id": "MODIFIER.X"}]
        self.assertEqual(run.extract_timeline(data, 0)[0]["cardsRewarded"], ["CARD.SHRUG_IT_OFF"])


if __name__ == "__main__":
    unittest.main()
