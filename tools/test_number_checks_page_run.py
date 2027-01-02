r"""page_run: a made-up run passes and each planted change to a published figure fails under that figure.

    infra\.venv\Scripts\python.exe -m unittest tools.test_number_checks_page_run
"""
import copy
import gzip
import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import check_published as cp  # noqa: E402
from number_checks import page_run  # noqa: E402
from number_checks.base import Player  # noqa: E402

TS = 1_700_000_000
STRIKE, DEFEND, BASH, SHIV, FLASH = ("CARD.STRIKE_IRONCLAD", "CARD.DEFEND_IRONCLAD", "CARD.BASH",
                                     "CARD.SHRUG_IT_OFF", "CARD.FLASH_OF_STEEL")
START, BOUGHT = "RELIC.BURNING_BLOOD", "RELIC.ANCHOR"


def card(i, floor):
    return {"id": i, "floor_added_to_deck": floor}


def made():
    """A monster floor, an elite, a shop, a rest site, an event and a skipped reward."""
    stats = [
        ("monster", "monster", "ENCOUNTER.M", 2, 74, dict(damage_taken=6, gold_gained=15,
         card_choices=[{"card": {"id": SHIV}, "was_picked": True}], cards_gained=[{"id": SHIV}],
         potion_choices=[{"choice": "POTION.A", "was_picked": True}])),
        ("elite", "elite", "ENCOUNTER.E", 4, 60, dict(damage_taken=20, hp_healed=6, gold_gained=30,
         card_choices=[{"card": {"id": BASH}, "was_picked": False}])),
        ("shop", "shop", "", 0, 60, dict(cards_gained=[{"id": FLASH}], bought_colorless=[FLASH],
         bought_relics=[BOUGHT], bought_potions=["POTION.B"], potion_choices=[{"choice": "POTION.B", "was_picked": True}], relic_choices=[{"choice": BOUGHT, "was_picked": True}],
         cards_removed=[card(STRIKE, 1)])),
        ("rest_site", "rest_site", "", 0, 70, dict(hp_healed=10, rest_site_choices=["HEAL"])),
        ("unknown", "event", "EVENT.X", 0, 70, {}),
    ]
    nodes, timeline, before, gold = [], [], 80, 100
    for i, (kind, room, enc, turns, hp, s) in enumerate(stats):
        gold += s.get("gold_gained", 0)
        nodes.append({"map_point_type": kind,
                      "rooms": [{"room_type": room, "model_id": enc, "turns_taken": turns,
                                 **({"monster_ids": ["M"]} if turns else {})}],
                      "player_stats": [{"current_hp": hp, "max_hp": 80, "current_gold": gold, **s}]})
        shop = kind == "shop"
        timeline.append({
            "act": 1, "floor": i, "type": kind, "enc": enc, "turns": turns, "hpBefore": before, "hpAfter": hp,
            "hpKnown": True, "maxHp": 80, "gold": gold, "dmg": s.get("damage_taken", 0),
            "healed": s.get("hp_healed", 0), "goldGained": s.get("gold_gained", 0),
            "cardsRewarded": [] if shop else [c["card"]["id"] for c in s.get("card_choices", []) if c["was_picked"]],
            "cardsSkipped": [c["card"]["id"] for c in s.get("card_choices", []) if not c["was_picked"]],
            "cardsBought": [FLASH] if shop else [], "relicsBought": s.get("bought_relics", []),
            "potionsBought": s.get("bought_potions", []),
            "potionsRewarded": [p["choice"] for p in s.get("potion_choices", [])
                                if p["choice"] not in s.get("bought_potions", [])],
            "cardsRemoved": [c["id"] for c in s.get("cards_removed", [])], "upgradedCards": []})
        before = hp
    doc = {"start_time": TS, "win": False, "game_mode": "standard", "map_point_history": [nodes],
           "players": [{"character": "CHARACTER.IRONCLAD",
                        "deck": [card(DEFEND, 1), card(SHIV, 1), card(FLASH, 3)],
                        "relics": [{"id": START, "floor_added_to_deck": 1}, {"id": BOUGHT, "floor_added_to_deck": 3}]}]}
    pub = {"ts": TS, "char": "IRONCLAD", "asc": 0, "won": False, "mode": "standard", "mp": False,
           "party": ["IRONCLAD"], "timeline": timeline,
           "fights": [{"enc": "ENCOUNTER.E", "type": "elite", "act": 1, "won": True, "dmg": 20, "turns": 4}],
           "finalDeck": [{"id": i} for i in (DEFEND, SHIV, FLASH)], "deckAdded": [1, 1, 3],
           "cardsLost": [[STRIKE, 1, 3]], "finalRelics": [{"id": START}, {"id": BOUGHT}], "relicsAdded": [1, 3],
           "relicsLost": []}
    return doc, pub


GAME = cp.Game(card_types={}, known=frozenset())  # no card data: a shop's cards are counted, not placed


def player_of(tmp, pub, doc):
    run = cp.Run(pub, doc, 0, None, GAME, parser=cp.CARD_VOID_PARSER)
    return Player("p", None, "P", Path(tmp), pubs={TS: pub}, docs={TS: doc}, seats={TS: 0}, runs={TS: run})


def floor(pub, i):
    return pub["timeline"][i]


PLANTED = {
    "header elites": lambda p: p["fights"][0].update(won=False),
    "header cards": lambda p: (p["finalDeck"].pop(0), p["deckAdded"].pop(0)),
    "header relics": lambda p: (p["finalRelics"].pop(), p["relicsAdded"].pop()),
    "header cardRarity": lambda p: p["finalDeck"][0].update(id=BASH + "_NONE"),
    "header relicRarity": lambda p: p["finalRelics"][1].update(id=START),
    "header gold": lambda p: floor(p, 0).update(goldGained=16),
    "header dmg": lambda p: floor(p, 0).update(dmg=7),
    "header healed": lambda p: floor(p, 3).update(healed=11),
    "header colorlessBought": lambda p: floor(p, 2).update(cardsBought=[BASH]),
    "header otherCardsBought": lambda p: floor(p, 2).update(cardsBought=[FLASH, BASH]),
    "header relicsBought": lambda p: floor(p, 2).update(relicsBought=[]),
    "header removes": lambda p: floor(p, 0).update(cardsRemoved=[STRIKE]),
    "header shopRemoves": lambda p: floor(p, 2).update(cardsRemoved=[]),
    "header potions": lambda p: floor(p, 0).update(potionsRewarded=[]),
    "header potionsBought": lambda p: floor(p, 2).update(potionsBought=[]),
    "header skipped": lambda p: floor(p, 1).update(cardsSkipped=[]),
    "header fights": lambda p: floor(p, 0).update(type="unknown", turns=0),
    "header events": lambda p: floor(p, 4).update(enc="ENCOUNTER.Z"),
    "header rests": lambda p: floor(p, 3).update(type="treasure"),
    "header shops": lambda p: floor(p, 2).update(type="treasure"),
    "HP line": lambda p: floor(p, 1).update(hpAfter=61),
    "max HP line": lambda p: floor(p, 1).update(maxHp=81),
    "gold line": lambda p: floor(p, 1).update(gold=1),
    "damage taken per turn line": lambda p: floor(p, 1).update(turns=5),
    "held by floor, rarity": lambda p: p["deckAdded"].__setitem__(1, 2),
    "held by floor, type": lambda p: p["cardsLost"][0].__setitem__(2, 4),
    "held by floor, relic": lambda p: p["relicsAdded"].__setitem__(1, 2),
    "floor changes, cards": lambda p: p["deckAdded"].__setitem__(2, 4),
    "floor changes, relics": lambda p: p["relicsAdded"].__setitem__(1, 4),
    "drag panel": lambda p: floor(p, 4).update(hpAfter=1),
    "average damage in ENCOUNTER.M": lambda p: floor(p, 0).update(dmg=9),
}


@unittest.skipUnless(shutil.which("node"), "node is not installed")
class PageRun(unittest.TestCase):
    def setUp(self):
        # no rule on the published fields reports anything here, so page_run judges every planted figure
        behind = mock.patch.object(page_run, "RULES_BEHIND", ())
        behind.start()
        self.addCleanup(behind.stop)

    def check(self, change=None):
        doc, pub = copy.deepcopy(made())
        if change:
            change(pub)
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "users").mkdir()
            with gzip.open(Path(tmp) / "users" / "_fight-demand.json.gz", "wt", encoding="utf-8") as f:
                json.dump({"encounters": {}}, f)
            player = player_of(tmp, pub, doc)
            return page_run.run_partial(player)

    def test_a_run_is_counted_with_its_own_versions_game_data(self):
        def older(pub):
            pub["build"] = "v0.113.0"  # Heavy Shot was Common then, Uncommon in the latest data
        doc, pub = copy.deepcopy(made())
        shot = "CARD.HEAVY_SHOT"
        doc["build_id"] = "v0.113.0"
        doc["players"][0]["deck"].append(card(shot, 1))
        pub["finalDeck"].append({"id": shot})
        pub["deckAdded"].append(1)
        older(pub)
        view = page_run.file_view(doc, 0, pub["timeline"], player_of(".", pub, doc).runs[TS].shop_splits())
        self.assertEqual(page_run.header(view)["cardRarity"].get("Common"), 2)  # with Shrug It Off
        self.assertEqual(self.faulted(doc, pub), {})

    def faulted(self, doc, pub):
        """{field: the known mistake it is labelled with, or None} of the failing rows."""
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "users").mkdir()
            with gzip.open(Path(tmp) / "users" / "_fight-demand.json.gz", "wt", encoding="utf-8") as f:
                json.dump({"encounters": {}}, f)
            player = player_of(tmp, pub, doc)
            bad = page_run.run_partial(player)[1]
        return {field: next((why for why, test in page_run.RULES[0].faults if test(None, field, a, b)), None)
                for field, a, b in bad}

    def check_fault(self, doc, pub, mark, figure, other):
        """The traced mistake is labelled; a different wrong value on the same figure is not."""
        rows = self.faulted(doc, pub)
        self.assertEqual([why for field, why in rows.items() if figure in field], [page_run.MARKED[mark]], rows)
        other(pub)
        rows = self.faulted(doc, pub)
        self.assertEqual([why for field, why in rows.items() if figure in field], [None], rows)

    def test_a_mad_science_published_without_its_roll_fails_unlabelled(self):
        doc, pub = made()
        rolled = {"id": "CARD.MAD_SCIENCE", "floor_added_to_deck": 1,
                  "props": {"ints": [{"name": "TinkerTimeType", "value": 3}, {"name": "TinkerTimeRider", "value": 8}]}}
        doc["map_point_history"][0][2]["player_stats"][0]["cards_removed"] = [rolled]
        floor(pub, 2)["cardsRemoved"] = ["CARD.MAD_SCIENCE"]
        roll = {"TinkerTimeType": 3, "TinkerTimeRider": 8}
        pub["cardsLost"] = [["CARD.MAD_SCIENCE", 1, 3, roll]]
        self.assertEqual({k: v for k, v in self.faulted(doc, pub).items() if "type" in k}, {})
        pub["cardsLost"] = [["CARD.MAD_SCIENCE", 1, 3]]  # the planted mistake: the roll dropped
        self.assertEqual([why for field, why in self.faulted(doc, pub).items() if "held by floor, type" in field], [None])

    def test_an_event_room_with_no_id_is_a_known_mistake(self):
        doc, pub = made()
        del doc["map_point_history"][0][4]["rooms"][0]["model_id"]
        floor(pub, 4)["enc"] = ""
        self.check_fault(doc, pub, page_run.NO_EVENT_ID, "header events", lambda p: (
            floor(p, 3).update(type="unknown", enc="EVENT.Y"), floor(p, 4).update(enc="EVENT.X")))

    def test_a_fight_with_no_encounter_id_is_a_known_mistake(self):
        doc, pub = made()
        del doc["map_point_history"][0][0]["rooms"][0]["model_id"]
        floor(pub, 0)["enc"] = ""
        self.check_fault(doc, pub, page_run.NO_FIGHT_ID, "damage taken per turn line",
                         lambda p: floor(p, 1).update(turns=5))

    def test_an_elite_fight_written_as_two_floors_is_counted_once(self):
        doc, pub = made()
        nodes = doc["map_point_history"][0]
        again = copy.deepcopy(nodes[1])
        del again["rooms"][0]["monster_ids"]
        again["rooms"][0]["turns_taken"] = 0
        nodes[1]["player_stats"][0].update(current_hp=0, max_hp=0)
        nodes.insert(2, again)
        view = page_run.file_view(doc, 0, pub["timeline"], player_of(".", pub, doc).runs[TS].shop_splits())
        self.assertEqual(view["elites"], 1)

    def test_made_up_run_passes(self):
        n, bad, unjudged = self.check()
        self.assertEqual((bad, unjudged), ([], {}))
        self.assertGreater(n, 30)

    def test_a_chart_drawing_other_than_the_published_line_fails(self):
        doc, pub = made()
        view = page_run.file_view(doc, 0, pub["timeline"], player_of(".", pub, doc).runs[TS].shop_splits())
        p = page_run.Player(Player("p", None, "P", Path("none"), runs={}))
        drawn = {"hp": [n["hpAfter"] for n in pub["timeline"]], "maxHp": [n["maxHp"] for n in pub["timeline"]],
                 "gold": [n["gold"] for n in pub["timeline"]]}
        page_run.lines(p, TS, pub, view, drawn)
        self.assertEqual(p.t.bad, [])
        page_run.lines(p, TS, pub, view, {**drawn, "gold": drawn["gold"][:-1]})
        self.assertEqual([row[0] for row in p.t.bad], [f"p: {TS} gold line"])

    def test_planted_mistakes_fail(self):
        for figure, change in PLANTED.items():
            with self.subTest(figure):
                self.assertTrue(any(figure in field for field, *_ in self.check(change)[1]))


if __name__ == "__main__":
    unittest.main()
