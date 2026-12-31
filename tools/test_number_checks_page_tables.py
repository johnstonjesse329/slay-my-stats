r"""page_tables: made-up runs pass, and each planted change to a published figure fails.

    infra\.venv\Scripts\python.exe -m unittest tools.test_number_checks_page_tables
"""
import copy
import gzip
import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import check_published as cp  # noqa: E402
from number_checks import page_tables  # noqa: E402
from number_checks.base import Player  # noqa: E402

BUILD = "v0.115.0"
EVENT = "EVENT.DOLL_ROOM"


def made(ts, won):
    """One solo run: an Ancient's screen, a card reward, a shop and an event, with what is published from it."""
    floors = [
        ("ancient", "event", "EVENT.NEOW", {"ancient_choice": [{"TextKey": "ANCHOR", "was_chosen": True},
                                                               {"TextKey": "LANTERN", "was_chosen": False}],
                                             "relic_choices": [{"choice": "RELIC.ANCHOR", "was_picked": True}]}),
        ("monster", "monster", "ENCOUNTER.M", {"card_choices": [{"card": {"id": "CARD.ANGUISH"}, "was_picked": True},
                                                                {"card": {"id": "CARD.BASH"}, "was_picked": False}],
                                               "cards_gained": [{"id": "CARD.ANGUISH"}]}),
        ("shop", "shop", None, {"relic_choices": [{"choice": "RELIC.VAJRA", "was_picked": True}],
                                "bought_relics": ["RELIC.VAJRA"]}),
        ("unknown", "event", EVENT, {"event_choices": [
            {"title": {"key": "DOLL_ROOM.pages.INITIAL.options.EXAMINE.title"}},
            {"title": {"key": "BING_BONG.title"}}]}),
    ]
    nodes, timeline = [], []
    for i, (kind, room, enc, stats) in enumerate(floors):
        nodes.append({"map_point_type": kind, "rooms": [{"room_type": room, "model_id": enc}],
                      "player_stats": [{"current_hp": 80, "max_hp": 80, **stats}]})
        timeline.append({"act": 1, "floor": i, "type": kind, "enc": enc or "", "hpBefore": 80, "hpAfter": 80,
                         "hpKnown": True, "maxHp": 80, "dmg": 0, "healed": 0, "gold": 0, "goldGained": 0, "turns": 0,
                         "cardsSkipped": [], "cardsBought": [], "cardsRewarded": [], "cardsRemoved": [],
                         "relicsBought": [], "relicsRewarded": [], "relicsForSale": [], "potionsBought": [],
                         "potionsRewarded": [], "potionsForSale": [], "upgradedCards": []})
    deck = ["CARD.STRIKE_IRONCLAD", "CARD.ANGUISH"]
    relics = ["RELIC.ANCHOR", "RELIC.VAJRA"]
    doc = {"start_time": ts, "build_id": BUILD, "win": won, "ascension": 0, "game_mode": "standard",
           "run_time": 600, "seed": str(ts),
           "players": [{"character": "CHARACTER.IRONCLAD", "deck": [{"id": c, "floor_added_to_deck": 1} for c in deck],
                        "relics": [{"id": r, "floor_added_to_deck": 1} for r in relics]}],
           "map_point_history": [nodes]}
    anc = {"floor": 0, "type": "ancient", "enc": "EVENT.NEOW"}
    reward = {"floor": 1, "type": "monster", "enc": "ENCOUNTER.M"}
    stages = [["DOLL_ROOM.pages.INITIAL.options.EXAMINE.title", "INITIAL", "EXAMINE"],
              ["BING_BONG.title", "DOLL", "BING_BONG"]]
    pub = {"ts": ts, "char": "IRONCLAD", "asc": 0, "won": won, "mode": "standard", "mins": 10.0, "floor": 4,
           "cards": 2, "relics": 2, "strikes": 1, "defends": 0, "seed": str(ts), "build": BUILD,
           "party": ["IRONCLAD"], "mp": False, "goldGained": 0, "timeline": timeline, "fights": [],
           "finalDeck": [{"id": c, "upgrade": 0} for c in deck], "finalRelics": [{"id": r} for r in relics],
           "restChoices": {}, "end": {"abandoned": False},
           "cardsOffered": {"CARD.ANGUISH": [{**reward, "picked": True}],
                            "CARD.BASH": [{**reward, "picked": False}]},
           "relicsOffered": {"RELIC.ANCHOR": [{**anc, "picked": True}], "RELIC.LANTERN": [{**anc, "picked": False}],
                             "RELIC.VAJRA": [{"floor": 2, "type": "shop", "enc": "", "picked": True}]},
           "events": [[EVENT, "EXAMINE", [], stages]]}
    return doc, pub


RUNS = [made(1_700_000_000, True), made(1_700_100_000, False)]


def rows(pub, kind, item):
    return pub[kind + "Offered"][item]


PLANTED = {
    "card offered": lambda p: rows(p, "cards", "CARD.BASH").append(dict(rows(p, "cards", "CARD.BASH")[0])),
    "card picked": lambda p: rows(p, "cards", "CARD.BASH")[0].update(picked=True),
    "card listed": lambda p: p["cardsOffered"].pop("CARD.BASH"),
    "card act": lambda p: rows(p, "cards", "CARD.BASH")[0].update(floor=99),
    "card wins": lambda p: p.update(won=False),
    "card builds": lambda p: p.update(build="v0.114.0"),
    "relic offered": lambda p: p["relicsOffered"].pop("RELIC.LANTERN"),
    "relic picked": lambda p: rows(p, "relics", "RELIC.LANTERN")[0].update(picked=True),
    "relic obtained": lambda p: p["relicsOffered"].pop("RELIC.VAJRA"),
    "relic bought": lambda p: rows(p, "relics", "RELIC.VAJRA")[0].update(type="elite"),
    "relic taken with no choice": lambda p: rows(p, "relics", "RELIC.ANCHOR")[0].update(granted=True),
    "event visits": lambda p: p["events"].append(copy.deepcopy(p["events"][0])),
    "event option": lambda p: p["events"][0].__setitem__(1, "OTHER"),
    "event stage choice": lambda p: p["events"][0][3].pop(),
}


@unittest.skipUnless(shutil.which("node"), "node is not installed")
class PageTables(unittest.TestCase):
    def check(self, change=None):
        with tempfile.TemporaryDirectory() as tmp:
            pubs, docs = {}, {}
            for doc, pub in copy.deepcopy(RUNS):
                pubs[pub["ts"]], docs[pub["ts"]] = pub, doc
            if change:
                change(pubs[1_700_000_000])
            player = Player("p", None, "P", Path(tmp), pubs=pubs, docs=docs, seats=dict.fromkeys(pubs, 0))
            return page_tables.tables_partial(player)

    def test_made_up_runs_pass(self):
        n, bad, _ = self.check()
        self.assertGreater(n, 100)
        self.assertEqual(bad, [])

    def test_planted_mistakes_fail(self):
        for name, change in PLANTED.items():
            with self.subTest(name):
                self.assertTrue(self.check(change)[1])


def shelf_run(ts, won):
    """made() with one card left on the shop's shelf."""
    doc, pub = copy.deepcopy(made(ts, won))
    doc["map_point_history"][0][2]["player_stats"][0]["card_choices"] = [
        {"card": {"id": "CARD.ANGER"}, "was_picked": False}]
    pub["cardsOffered"]["CARD.ANGER"] = [{"floor": 2, "type": "shop", "enc": "", "picked": False}]
    return doc, pub


@unittest.skipUnless(shutil.which("node"), "node is not installed")
class ShopTables(unittest.TestCase):
    def check(self, change=None):
        with tempfile.TemporaryDirectory() as tmp:
            doc, pub = shelf_run(1_700_000_000, True)
            run = cp.Run(copy.deepcopy(pub), doc, 0, None, cp.Game(card_types={}, known=frozenset()),
                         parser=cp.CARD_VOID_PARSER)
            if change:
                change(pub)
            player = Player("p", None, "P", Path(tmp), pubs={pub["ts"]: pub}, docs={pub["ts"]: doc},
                            seats={pub["ts"]: 0}, runs={pub["ts"]: run})
            return page_tables.tables_partial(player)[1]

    def test_the_shelf_is_counted_apart_from_the_rewards(self):
        self.assertEqual(self.check(), [])
        shelf = lambda p: p["cardsOffered"]["CARD.ANGER"][0]
        for change in (lambda p: shelf(p).update(picked=True), lambda p: shelf(p).update(reward=True),
                       lambda p: p["cardsOffered"].pop("CARD.ANGER")):
            self.assertTrue(self.check(change))


class FavoriteBuys(unittest.TestCase):
    def test_a_reward_screen_in_a_shop_is_a_buy_only_in_blitz(self):
        for blitz, buys in ((False, 0), (True, 1)):
            run = {"char": "IRONCLAD", "won": True, "blitz": blitz, "ambiguous": set(), "got": {},
                   "nodes": [{"type": "shop", "act": 1}], "cards_at": {"A": {0: (1, 0)}}, "shop_at": {}}
            self.assertEqual(page_tables.favorite_tallies([run], 0)["IRONCLAD", "cards", "A"], [1, 1, buys, buys, 0])


class SkippedDenominator(unittest.TestCase):
    def test_a_wrong_left_count_fails(self):
        want = {"A": {"skippedRuns": 2}}
        for got, fails in ((2, False), (1, True)):
            t = page_tables.page.Tally("p")
            page_tables.compare(t, "cards", {"A": {"skippedRuns": got}}, want)
            self.assertEqual(bool(t.bad), fails)



    def test_a_pick_that_is_not_the_top_one_fails(self):
        tallies = {("IRONCLAD", "cards", "A"): [2, 2, 1, 1], ("IRONCLAD", "cards", "B"): [1, 0, 0, 0]}
        real = {k: q[0] for k, q in tallies.items()}
        per_char = {("IRONCLAD", "cards"): 2}
        cards = {"A": {"pool": "IRONCLAD"}, "B": {"pool": "IRONCLAD"}}
        right = {"list": ["IRONCLAD"], "picked": "A", "win": "A", "bought": "A"}
        for field, wrong in (("picked", "B"), ("win", "B"), ("bought", None)):
            for choice, fails in ((right, False), ({**right, field: wrong}, True)):
                t = page_tables.page.Tally("p")
                page_tables.check_picks(t, "f", {"ALL/cards": choice}, tallies, real, per_char, cards)
                self.assertEqual(bool(t.bad), fails, field)


def stored():
    """Made-up site totals: one solo character at A8 with a card, a relic and an event."""
    picks = {"IRONCLAD": {"cards": {"CARD.BASH": [12, 6, 2, 1, 20, 4, 0, 0, 5, 1]},
                          "cardsSince": {},
                          "relics": {"RELIC.ANCHOR": [11, 7, 3, 2, 14, 1, 2, 1]},
                          "events": {EVENT: {"v": 3, "h": 3, "o": {"EXAMINE": [3, 1, {}]},
                                             "s": {"INITIAL": {"EXAMINE": [3, 1, {}]}}}}}}
    chars = {"IRONCLAD": [12, 7]}
    solo = {"runs": 12, "wins": 7, "minutes": 600, "chars": chars, "killers": {"ENCOUNTER.M": 5},
            "cards": {"CARD.OFFERING": [11, 6]}, "relics": {"RELIC.ANCHOR": [11, 7]},
            "ascPicks": {"8": {"chars": chars, "picks": picks}}}
    multi = {"runs": 0, "wins": 0, "minutes": 0, "chars": {}, "killers": {}, "cards": {}, "relics": {},
             "ascPicks": {}}
    stats = {"v": 1, "pickSlots": 7, "givenVersion": 1, "shopVersion": 1, "ascPickVersion": 1, "eventsVersion": 1,
             "sinceVersion": 2, "allRuns": 12, "solo": solo, "multi": multi}
    by_act = {str(n): {"picks": picks, "asc": {"8": picks}} for n in (1, 2, 3)}
    acts = {"v": 1, "actPickVersion": 1, "givenVersion": 1, "shopVersion": 1, "solo": {"actPicks": by_act},
            "multi": {"actPicks": {}}}
    index = {"players": [{"slug": "p", "name": "P", "runs": 12, "wins": 7, "a10": 1, "dread": 0}]}
    return {"_stats": stats, "_stats_acts": acts, "_index": index}


def nodes(tree):
    yield tree
    for child in tree.get("k") or ():
        yield from nodes(child)


def tile(reply, label, at):
    node = next(n for n in nodes(reply["home"]["top"]) if n.get("c") == "card"
                and page_tables.texts(n)[0] == label)
    [n for n in nodes(node) if n.get("t")][at]["t"] = "999"


def listed(reply, index):
    section = [n for n in nodes(reply["home"]["lists"]) if (n.get("c") or "").split(" ")[0] == "site-list"][index]
    next(n for n in nodes(section) if "%" in n.get("t", ""))["t"] = "99.9%"


def view(reply, name="all"):
    return reply["views"][name]


SHOWN = {
    "card": lambda r: view(r)["cards"]["CARD.BASH"].__setitem__(0, 13),
    "shop card": lambda r: view(r)["cardsShops"]["CARD.BASH"].__setitem__(1, 3),
    "card act": lambda r: view(r, "act 2")["cards"]["CARD.BASH"].__setitem__(1, 0),
    "card since change": lambda r: view(r, "since change")["cards"].update({"CARD.ANGUISH": [1, 0, 0, 0]}),
    "relic": lambda r: view(r)["relics"]["RELIC.ANCHOR"].__setitem__(4, 0),
    "event": lambda r: view(r)["events"][EVENT].update(v=4),
    "favorite": lambda r: view(r)["fav"]["picks"]["ALL/cards"].update(picked=None),
    "players": lambda r: tile(r, "Players", 1),
    "runs": lambda r: tile(r, "Runs uploaded", 2),
    "hours": lambda r: tile(r, "Hours played", 1),
    "solo win": lambda r: tile(r, "Solo win %", 1),
    "multi win": lambda r: tile(r, "Multi win %", 1),
    "character rate": lambda r: listed(r, 0),
    "deadliest": lambda r: listed(r, 1),
    "cards in wins": lambda r: listed(r, 2),
    "relics in wins": lambda r: listed(r, 3),
}


@unittest.skipUnless(shutil.which("node"), "node is not installed")
class AllPlayers(unittest.TestCase):
    def test_made_up_totals_pass_and_each_wrong_figure_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "users").mkdir()
            for name, doc in stored().items():
                with gzip.open(Path(tmp) / "users" / f"{name}.json.gz", "wt", encoding="utf-8") as f:
                    json.dump(doc, f)
            real = page_tables.node_ask
            replies = []
            page_tables.node_ask = lambda q: replies.append(real(q)) or copy.deepcopy(replies[-1])
            try:
                n, bad, _ = page_tables.tables_finish(Path(tmp), {})
                self.assertGreater(n, 50)
                self.assertEqual(bad, [])
                for name, change in SHOWN.items():
                    reply = copy.deepcopy(replies[0])
                    change(reply)
                    page_tables.node_ask = lambda q: reply
                    with self.subTest(name):
                        self.assertTrue(page_tables.tables_finish(Path(tmp), {})[1])
            finally:
                page_tables.node_ask = real


def fought(ts, won):
    """One solo run of three Act 1 fights: the run file and what is published from it."""
    doc, pub = made(ts, won)
    nodes, timeline = doc["map_point_history"][0], pub["timeline"]
    for i in range(1, 4):
        dmg = 4 if i < 3 else 9
        nodes[i] = {"map_point_type": "monster", "rooms": [{"room_type": "monster", "model_id": "ENCOUNTER.M",
                                                            "monster_ids": ["M"], "turns_taken": 4}],
                    "player_stats": [{"current_hp": 80, "max_hp": 80, "damage_taken": dmg}]}
        timeline[i] = {**timeline[i], "type": "monster", "enc": "ENCOUNTER.M", "turns": 4, "dmg": dmg}
    return doc, {**pub, "cardsOffered": {}, "relicsOffered": {}, "events": []}


DEMAND = {"encounters": {"ENCOUNTER.M": {"many": False, "count": 1, "pool": [40, 44],
                                         "tiers": [{"turns": 4.0, "taken": 6.0, "n": 20}, {}]}},
          "cuts": {"acts": [{"guard": [0.7, 1.5], "pace": [0.9, 1.1]}], "run": {"guard": [0.7, 1.5],
                                                                                "pace": [0.9, 1.1]}},
          "ratings": {"IRONCLAD": {"0": [1, 2, 3, 4]}}}


def word(reply, at, value):
    reply["runs"]["1700000000"][at[0]][at[1]] = value


def chart(reply, kind):
    rows = reply["filters"]["all runs shown"][kind]
    rows["IRONCLAD"] = rows["IRONCLAD"].replace("Hype: ", "Hype: 9")


RATED = {
    "act turns": lambda r: r["runs"]["1700000000"]["acts"][0].__setitem__(1, 13),
    "act taken": lambda r: r["runs"]["1700000000"]["acts"][0].__setitem__(2, 0),
    "winners taken": lambda r: r["runs"]["1700000000"]["acts"][0].__setitem__(4, 1),
    "act word": lambda r: r["runs"]["1700000000"]["acts"][0].__setitem__(5, "behind"),
    "hype cut": lambda r: r["runs"]["1700000000"]["acts"][0].__setitem__(6, 99),
    "rough cut": lambda r: word(r, ("total", 5), 99),
    "fast turns cut": lambda r: word(r, ("total", 6), 99),
    "slow turns cut": lambda r: word(r, ("total", 7), 99),
    "run op": lambda r: word(r, ("total", 9), True),
    "own count": lambda r: chart(r, "readings"),
    "all players count": lambda r: chart(r, "pool"),
}


@unittest.skipUnless(shutil.which("node"), "node is not installed")
class Ratings(unittest.TestCase):
    def test_made_up_runs_pass_and_each_wrong_figure_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "users").mkdir()
            with gzip.open(Path(tmp) / "users" / "_fight-demand.json.gz", "wt", encoding="utf-8") as f:
                json.dump(DEMAND, f)
            pubs, docs = {}, {}
            for doc, pub in (fought(1_700_000_000, True), fought(1_700_100_000, False)):
                pubs[pub["ts"]], docs[pub["ts"]] = pub, doc

            def check():
                return page_tables.ratings_partial(Player("p", None, "P", Path(tmp), pubs=pubs, docs=docs,
                                                          seats=dict.fromkeys(pubs, 0)))

            real, replies = page_tables.node_ask, []
            page_tables.node_ask = lambda q: replies.append(real(q)) or copy.deepcopy(replies[-1])
            try:
                n, bad, _ = check()
                self.assertGreater(n, 10)
                self.assertEqual(bad, [])
                for name, change in RATED.items():
                    reply = copy.deepcopy(replies[0])
                    change(reply)
                    page_tables.node_ask = lambda q: reply
                    with self.subTest(name):
                        self.assertTrue(check()[1])
            finally:
                page_tables.node_ask = real

    def test_a_run_exactly_on_a_cut_reads_the_same_on_the_page_and_in_python(self):
        """Winners' 0.1, 0.2 and 2.1 add up to 2.4000000000000004 one at a time and to 2.4 in Python's sum, so
        with no damage taken guard is a hair over or exactly on the 3.4 that Hype starts above."""
        demand = copy.deepcopy(DEMAND)
        for k, taken in enumerate((0.1, 0.2, 2.1)):
            demand["encounters"][f"ENCOUNTER.C{k}"] = {**DEMAND["encounters"]["ENCOUNTER.M"],
                                                       "tiers": [{"turns": 4.0, "taken": taken, "n": 20}, {}]}
        demand["cuts"] = {"acts": [{"guard": [0.7, 3.4], "pace": [0.9, 1.1]}],
                          "run": {"guard": [0.7, 3.4], "pace": [0.9, 1.1]}}
        doc, pub = fought(1_700_000_000, True)
        for k, (node, at) in enumerate(zip(doc["map_point_history"][0][1:], pub["timeline"][1:])):
            node["rooms"][0]["model_id"] = at["enc"] = f"ENCOUNTER.C{k}"
            node["player_stats"][0]["damage_taken"] = at["dmg"] = 0
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "users").mkdir()
            with gzip.open(Path(tmp) / "users" / "_fight-demand.json.gz", "wt", encoding="utf-8") as f:
                json.dump(demand, f)
            player = Player("p", None, "P", Path(tmp), pubs={pub["ts"]: pub}, docs={pub["ts"]: doc},
                            seats={pub["ts"]: 0})
            real, replies = page_tables.node_ask, []
            page_tables.node_ask = lambda q: replies.append(real(q)) or replies[-1]
            def planted(q):
                reply = copy.deepcopy(replies[0])
                reply["runs"]["1700000000"]["acts"][0][5] = "ahead"
                return reply

            try:
                _, bad, _ = page_tables.ratings_partial(player)
                page_tables.node_ask = planted
                _, caught, _ = page_tables.ratings_partial(player)
            finally:
                page_tables.node_ask = real
        got = replies[0]["runs"]["1700000000"]
        self.assertEqual([got["acts"][0][5], got["total"][4]], ["meeting", "meeting"])
        self.assertEqual([b for b in bad if "per rating" not in b[0]], [])
        self.assertTrue([b for b in caught if "act and run words" in b[0]])


if __name__ == "__main__":
    unittest.main()
