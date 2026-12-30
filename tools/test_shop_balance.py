"""shop_balance.py on hand-built visits. A draw of 0.5 prices every item at its list price (card slot 4 is on
sale at half), and draws 0 and 1 roll the first two relic slots Common (175) and Uncommon (225); the third is
the Shop slot (200)."""
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import run  # noqa: E402
import shop_balance as sb  # noqa: E402
import shop_prices_seed as sps  # noqa: E402

VERSION = (0, 115, 0)
RARITY = {"RELIC.A": "Common", "RELIC.B": "Uncommon", "RELIC.S": "Shop", "RELIC.C": "Common",
          sps.MEMBERSHIP: "Shop"}
CARDS = {"CARD.A1": ("Common", "Attack"), "CARD.A2": ("Common", "Attack"), "CARD.K1": ("Common", "Skill"),
         "CARD.K2": ("Common", "Skill"), "CARD.P": ("Common", "Power"),
         "CARD.U": ("Uncommon", sps.COLOURLESS), "CARD.R": ("Rare", sps.COLOURLESS)}


def rolls(extra=()):
    out = [0.5] * 42
    out[0], out[1], out[40] = 0.2, 0.6, 0.9
    return out + list(extra)


def shop(spent, end, gained=0, relics=("RELIC.A", "RELIC.B", "RELIC.S"), bought=(), potions=0, **more):
    return {"gold_spent": spent, "current_gold": end, "gold_gained": gained,
            "relic_choices": [{"choice": r, "was_picked": True} for r in bought]
            + [{"choice": r, "was_picked": False} for r in relics],
            "bought_relics": list(bought), "bought_potions": ["POTION.X"] * potions, **more}


def solve(ps, held=(), left=(), cards=(), draws=None, version=VERSION, ascension=0, removals=0, maw=False,
          gold_before=None):
    return sb.solve(ps, held=set(held), got={r["choice"] for r in ps["relic_choices"] if r["was_picked"]},
                    split={"left": [sps.Left(c) for c in left], "bought": list(cards)}, version=version,
                    ascension=ascension, rolls=draws or rolls(), removals=removals, card_info=CARDS.get,
                    relic_rarity=RARITY.get, maw=maw, hoarder=False, gold_before=gold_before)


class Verdicts(unittest.TestCase):
    def test_affordable_in_every_order(self):
        _, relics, why = solve(shop(50, 250, potions=1))
        self.assertIsNone(why)
        self.assertEqual(relics, {0: None, 1: None, 2: None})

    def test_order_dependent(self):
        # a Foul Potion's 100 and a 50 potion: 200 is held only if the potion was thrown first
        _, relics, why = solve(shop(50, 150, gained=100, potions=1))
        self.assertIsNone(why)
        self.assertEqual(relics, {0: "price_unknown", 1: "gold", 2: "price_unknown"})

    def test_the_purchase_order_decides(self):
        # Membership (200) and a potion: with the card first the potion costs 25, else 50
        ps = shop(225, 0, relics=("RELIC.A", "RELIC.B"), bought=(sps.MEMBERSHIP,), potions=1)
        _, relics, why = solve(ps)
        self.assertIsNone(why)
        self.assertEqual(relics, {1: None, 2: None})

    def test_membership_halves_only_what_follows(self):
        ps = shop(200, 110, relics=("RELIC.A", "RELIC.B"), bought=(sps.MEMBERSHIP,))
        _, relics, why = solve(ps)
        self.assertIsNone(why)
        self.assertEqual(relics, {1: None, 2: None})    # 87 and 112 once the card is held, 110 left
        ps = shop(200, 20, relics=("RELIC.A", "RELIC.B"), bought=(sps.MEMBERSHIP,))
        self.assertEqual(solve(ps)[1], {1: None, 2: "gold"})   # 175 at 220 before buying, 225 never

    def test_no_order_fits(self):
        cards, relics, why = solve(shop(37, 100, potions=1))
        self.assertEqual((cards, relics), ([], {}))
        self.assertIn("no order", why)

    def test_gold_lost_and_a_record_that_does_not_add_up(self):
        self.assertIn("lost", solve(shop(50, 100, potions=1, gold_lost=5))[2])
        self.assertIn("add up", solve(shop(50, 100, potions=1), gold_before=151)[2])

    def test_a_gain_nothing_explains(self):
        self.assertIn("nothing explains", solve(shop(50, 100, gained=7, potions=1))[2])

    def test_maw_bank_pays_on_entry(self):
        _, relics, why = solve(shop(50, 137, gained=12, potions=1), maw=True)
        self.assertIsNone(why)
        self.assertEqual(relics[0], None)    # 175 + 12 on walking in


class CardsAndRemoval(unittest.TestCase):
    LEFT = [c for c in CARDS if c != "CARD.A1"]

    def test_gold_held_while_a_card_is_paid_for_does_not_count(self):
        # 190 on arrival, 205 once the card is in the deck, 155 left: the 200 relic was never within reach
        ps = shop(50, 155, gained=15, cards_gained=[{"id": "CARD.A1"}])
        _, relics, why = solve(ps, held=[sb.LUCKY_FYSH], left=self.LEFT, cards=["CARD.A1"])
        self.assertIsNone(why)
        self.assertEqual(relics, {0: None, 1: "gold", 2: "gold"})

    def test_lucky_fysh_pays_per_card(self):
        ps = shop(50, 65, gained=15, cards_gained=[{"id": "CARD.A1"}])
        cards, _, why = solve(ps, held=[sb.LUCKY_FYSH], left=self.LEFT, cards=["CARD.A1"])
        self.assertIsNone(why)
        self.assertEqual(len(cards), 6)
        self.assertIsNone(cards[0])     # the other Attack, 50 of the 100 held

    def test_removal_price_by_ascension_and_build(self):
        ps = shop(100, 75, cards_removed=[{"id": "CARD.A1"}])
        self.assertIsNone(solve(ps, ascension=6)[2])
        self.assertIsNotNone(solve(ps, ascension=5)[2])
        self.assertIsNone(solve(ps, ascension=5, removals=1)[2])
        self.assertIsNotNone(solve(ps, ascension=6, version=(0, 101, 0), draws=[0.5] * 28)[2])


class Courier(unittest.TestCase):
    def test_a_restock_is_judged_from_when_it_appears(self):
        # the Shop relic bought for 160; its slot restocks a Common (140) with 10 gold left
        ps = shop(160, 10, relics=("RELIC.A", "RELIC.B", "RELIC.C"), bought=("RELIC.S",))
        _, relics, why = solve(ps, held=[sps.COURIER], draws=rolls([0.2, 0.5]))
        self.assertIsNone(why)
        self.assertEqual(relics, {1: None, 2: "gold", 3: "gold"})

    def test_a_restocked_card_is_priced_by_its_own_draw(self):
        # an Attack bought for 40; the slot's restock is priced by draw 45 (0.5 -> 40)
        ps = shop(40, 60, cards_gained=[{"id": "CARD.A2"}])
        cards, _, why = solve(ps, held=[sps.COURIER], left=list(CARDS), cards=["CARD.A2"],
                              draws=rolls([0.5] * 4))
        self.assertIsNone(why)
        self.assertEqual(cards[:2], [None, None])
        self.assertEqual(cards[6], "gold")    # the rare colourless card asks 138


class SearchLimit(unittest.TestCase):
    ARGS = shop(50, 150, gained=100, potions=1)

    def test_a_longer_search_is_given_up(self):
        with patch.object(sb, "MAX_WORK", 2):
            self.assertIn("too many", solve(self.ARGS)[2])

    def test_every_arrangement_draws_on_one_budget(self):
        visits, arrangements = [], sb._Visit.arrangements

        def twice(visit, fallen):
            visits.append(visit)
            for found in arrangements(visit, fallen):
                yield found
                yield found

        self.assertIsNone(solve(self.ARGS)[2])
        with patch.object(sb._Visit, "arrangements", twice):
            self.assertIsNone(solve(self.ARGS)[2])
            once = visits[0].work // 2
            with patch.object(sb, "MAX_WORK", once):
                self.assertIn("too many", solve(self.ARGS)[2])

    def test_the_visits_of_one_run_share_one_budget(self):
        def visit(budget):
            ps = self.ARGS
            return sb.solve(ps, held=set(), got=set(), split={"left": [], "bought": []}, version=VERSION,
                            ascension=0, rolls=rolls(), removals=0, card_info=CARDS.get,
                            relic_rarity=RARITY.get, maw=False, hoarder=False, budget=budget)[2]

        budget = [10_000]
        self.assertIsNone(visit(budget))
        once = 10_000 - budget[0]
        budget = [once]
        self.assertIsNone(visit(budget))
        self.assertIn("too many", visit(budget))

    def test_more_purchases_than_a_visit_can_hold_are_not_searched(self):
        self.assertIn("too many", solve(shop(0, 10 ** 12, gained=10 ** 12))[2])


def node_relics(ps, gold_before, held=()):
    return run._node_relics(ps=ps, ntype="shop", rtype="shop", enc="", held=set(held), gold_before=gold_before,
                            build="v0.115.0", blitz=False, multiplayer=False, chest=False, vote=None, quotes=None,
                            entry_gold=0, logged=None, hoarder=False)


class NoVerdictWithoutAReplay(unittest.TestCase):
    """What the bounds alone cannot prove is "price_unknown"; a replay of the visit may still settle it."""

    def test_a_price_the_membership_card_may_have_halved(self):
        ps = {"current_gold": 3, "gold_spent": 175, "relic_choices": [
            {"choice": sps.MEMBERSHIP, "was_picked": True}, {"choice": "RELIC.NUNCHAKU", "was_picked": False}]}
        self.assertEqual(node_relics(ps, 178)[-1][1], {"picked": False, "void": "price_unknown"})

    def test_gold_gained_in_the_visit_that_purchases_may_have_needed(self):
        # 126 on arrival, 136 spent: some purchase needed part of the 30 Lucky Fysh paid
        ps = {"current_gold": 20, "gold_spent": 136, "gold_gained": 30, "cards_gained": [{}, {}]}
        held = {sb.LUCKY_FYSH}
        gold = run._sure_of_end(run._gold_range(ps, 126, 0, held), ps)
        left = sps.Left("CARD.A1", bounds=(130, 144))
        self.assertEqual(run._card_void(left, ps, gold, run._gold_reach(ps, 126, 0, held)), "price_unknown")
        self.assertEqual(run._card_void(sps.Left("CARD.A1", bounds=(157, 170)), ps, gold,
                                        run._gold_reach(ps, 126, 0, held)), "gold")


class PossibleRestock(unittest.TestCase):
    def test_a_replayed_price_does_not_settle_what_may_be_a_restock(self):
        # 162 left covers the replayed 156, not the 184 a restock of a 230 list price can ask
        ps = {"current_gold": 162, "gold_spent": 796, "relic_choices": [
            {"choice": "RELIC.LUNAR_PASTRY", "was_picked": True},
            {"choice": "RELIC.NUNCHAKU", "was_picked": False}]}
        rows = run._node_relics(ps=ps, ntype="shop", rtype="shop", enc="", held={sps.COURIER}, gold_before=958,
                                build="v0.115.0", blitz=False, multiplayer=False, chest=False, vote=None,
                                quotes=[None, {156}], entry_gold=0, logged=None, hoarder=False)
        self.assertEqual(rows[-1][1], {"picked": False, "void": "price_unknown"})

    def test_a_courier_walk_has_the_shorter_limit(self):
        ps = shop(160, 10, relics=("RELIC.A", "RELIC.B", "RELIC.C"), bought=("RELIC.S",))
        with patch.object(sb, "MAX_RESTOCK_WORK", 0):
            self.assertIn("too many", solve(ps, held=[sps.COURIER], draws=rolls([0.2, 0.5]))[2])


class Wiring(unittest.TestCase):
    def test_settled_rows_stay_as_they_were(self):
        rows = [("RELIC.S", {"picked": True}), ("RELIC.A", {"picked": False, "void": "gold"}),
                ("RELIC.B", {"picked": False, "void": "price_unknown"})]
        ps = {"relic_choices": [{"choice": "RELIC.S", "was_picked": True}, {"choice": "RELIC.A"},
                                {"choice": "RELIC.B"}]}
        with patch.object(run.shop_balance, "solve", return_value=(["gold", "gold"], {1: None, 2: None}, None)):
            cards, relics = run._balance_voids(
                {"build_id": "v0.115.0"}, ps, {}, [None, "price_unknown"], rows, held=set(), rolls=[],
                removals=0, maw=False, hoarder=False, gold_before=None)
        self.assertEqual(cards, [None, "gold"])
        self.assertEqual(relics, [rows[0], rows[1], ("RELIC.B", {"picked": False})])


if __name__ == "__main__":
    unittest.main()
