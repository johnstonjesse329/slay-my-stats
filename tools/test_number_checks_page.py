r"""page_overview: a made-up pair of runs passes, each planted change to a published figure fails, and
a looping harness ends as an error.

    infra\.venv\Scripts\python.exe -m unittest tools.test_number_checks_page
"""
from collections import Counter
import copy
import json
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from number_checks import page  # noqa: E402
from number_checks.base import Player  # noqa: E402


def made(ts, won, seed):
    """One solo run of an elite and an Act 1 boss: the run file and what is published from it."""
    nodes, timeline, before = [], [], 80
    for floor, (kind, enc, dmg) in enumerate((("elite", "ENCOUNTER.E", 5), ("boss", "ENCOUNTER.B", 7))):
        hp = 0 if kind == "boss" and not won else before - dmg
        nodes.append({"map_point_type": kind, "rooms": [{"room_type": kind, "model_id": enc, "monster_ids": ["M"],
                                                        "turns_taken": 3}],
                      "player_stats": [{"current_hp": hp, "max_hp": 80, "damage_taken": dmg, "gold_gained": 10,
                                        "rest_site_choices": []}]})
        timeline.append({"act": 1, "floor": floor, "type": kind, "enc": enc, "hpBefore": before, "hpAfter": hp,
                         "hpKnown": True, "maxHp": 80, "dmg": dmg, "healed": 0, "gold": 10, "goldGained": 10,
                         "turns": 3, "cardsSkipped": [], "cardsBought": [], "cardsRewarded": [], "cardsRemoved": [],
                         "relicsBought": [], "relicsRewarded": [], "relicsForSale": [], "potionsBought": [],
                         "potionsRewarded": [], "potionsForSale": [], "upgradedCards": []})
        before = hp
    deck = ["CARD.STRIKE_IRONCLAD", "CARD.DEFEND_IRONCLAD"]
    doc = {"start_time": ts, "win": won, "ascension": 0, "game_mode": "standard", "run_time": 600, "seed": seed,
           "players": [{"character": "CHARACTER.IRONCLAD", "deck": [{"id": c, "floor_added_to_deck": 1} for c in deck], "relics": []}],
           "map_point_history": [nodes]}
    fights = [{"enc": n["enc"], "type": n["type"], "char": "IRONCLAD", "asc": 0, "won": n["hpAfter"] > 0,
               "hp": n["hpBefore"], "maxHp": 80, "cards": 2 if n["floor"] else 0, "relics": 0, "potions": 0, "strikes": 1, "defends": 1,
               "dmg": n["dmg"], "turns": 3, "act": 1} for n in timeline]
    pub = {"ts": ts, "char": "IRONCLAD", "asc": 0, "won": won, "mode": "standard", "mins": 10.0, "floor": 2,
           "cards": 2, "relics": 0, "strikes": 1, "defends": 1, "seed": seed, "build": "v0.1.0",
           "party": ["IRONCLAD"], "mp": False, "goldGained": 20, "timeline": timeline, "fights": fights,
           "finalDeck": [{"id": c, "upgrade": 0} for c in deck], "finalRelics": [], "restChoices": {},
           "end": {"abandoned": False}, "cardsOffered": {}, "relicsOffered": {}, "events": []}
    return doc, pub


RUNS = [made(1_700_000_000, True, "S"), made(1_700_100_000, False, "S")]


def boss(pub):
    return pub["fights"][1]


PLANTED = {
    "win": lambda p: p.update(won=False),
    "minutes": lambda p: p.update(mins=11.0),
    "cards": lambda p: p.update(cards=3),
    "strikes": lambda p: p.update(strikes=2),
    "character": lambda p: p.update(char="SILENT"),
    "ascension": lambda p: p.update(asc=1),
    "mode": lambda p: p.update(mode="daily"),
    "gold": lambda p: p.update(goldGained=99),
    "boss result": lambda p: boss(p).update(won=False),
    "fight damage": lambda p: boss(p).update(dmg=50),
    "fight hp": lambda p: boss(p).update(hp=1),
    "seed attempt": lambda p: p.update(seed="OTHER"),
}


@unittest.skipUnless(shutil.which("node"), "node is not installed")
class PageOverview(unittest.TestCase):
    def check(self, change=None):
        with tempfile.TemporaryDirectory() as tmp:
            pubs, docs = {}, {}
            for doc, pub in copy.deepcopy(RUNS):
                pubs[pub["ts"]], docs[pub["ts"]] = pub, doc
            if change:
                change(pubs[1_700_000_000])
            player = Player("p", None, "P", Path(tmp), pubs=pubs, docs=docs, seats=dict.fromkeys(pubs, 0))
            return page.overview_partial(player)

    def test_only_working_rules_run(self):
        self.assertEqual([r.name for r in page.RULES], ["page_overview"])

    def test_made_up_runs_pass(self):
        n, bad, _ = self.check()
        self.assertGreater(n, 100)
        self.assertEqual(bad, [])

    def lost_on_a_boss(self, abandoned, hp, gold, card=False, max_hp=80, turns=3):
        """The two made-up runs, the second changed to end this way, with the boss its only Act 1 boss."""
        runs = copy.deepcopy(RUNS)
        doc, pub = runs[1]
        doc["was_abandoned"], pub["end"] = abandoned, {"abandoned": abandoned}
        node = doc["map_point_history"][0][1]
        node["rooms"][0]["turns_taken"] = turns
        node["player_stats"][0].update(
            current_hp=hp, max_hp=max_hp, gold_gained=gold,
            card_choices=[{"card": {"id": "CARD.BASH"}, "was_picked": False}] if card else [])
        pub["timeline"][1].update(hpAfter=hp, maxHp=max_hp, goldGained=gold, turns=turns,
                                  cardsSkipped=["CARD.BASH"] if card else [])
        return runs

    def overview(self, runs):
        with tempfile.TemporaryDirectory() as tmp:
            pubs = {p["ts"]: p for _, p in runs}
            docs = {p["ts"]: d for d, p in runs}
            player = Player("p", None, "P", Path(tmp), pubs=pubs, docs=docs, seats=dict.fromkeys(pubs, 0))
            _, bad, unjudged = page.overview_partial(player)
        return [row for row in bad if "boss beaten" in row[0]], unjudged

    def test_a_boss_on_a_lost_runs_last_floor_counts_only_once_it_fell(self):
        # name: how the second run ended, whether the boss fell (None: the file cannot say)
        cases = {
            "alive with the boss gold": (dict(abandoned=False, hp=70, gold=100), True),
            "abandoned on the reward screen": (dict(abandoned=True, hp=0, gold=75), True),
            "abandoned after the card reward": (dict(abandoned=True, hp=0, gold=0, card=True), True),
            "abandoned from the menu after the win": (dict(abandoned=True, hp=0, gold=0, max_hp=0), True),
            "abandoned from the menu before the fight": (dict(abandoned=True, hp=0, gold=0, max_hp=0, turns=0), False),
            **{f"abandoned with {g} gold": (dict(abandoned=True, hp=0, gold=g), False) for g in (12, 15, 20, 25)},
            "abandoned in game with nothing": (dict(abandoned=True, hp=0, gold=0), None),
            "died with gold taken in the fight": (dict(abandoned=False, hp=0, gold=100), False),
        }
        for name, (end, fell) in cases.items():
            with self.subTest(name):
                runs = self.lost_on_a_boss(**end)
                doc, pub = runs[1]
                self.assertIs(page.boss_defeated(page.facts(doc, 0, pub), 1), fell)
                bad, unjudged = self.overview(runs)
                self.assertEqual(bad, [])
                self.assertEqual(unjudged.get(page.UNSETTLED, 0), int(fell is None))

    def test_a_page_counting_a_20_gold_abandon_as_beaten_fails(self):
        runs = self.lost_on_a_boss(abandoned=True, hp=0, gold=20)
        self.assertEqual(self.overview(runs)[0], [])
        # The page is handed the boss gold so it counts the boss; the run file still says 20.
        runs[1][1]["timeline"][1]["goldGained"] = 100
        self.assertTrue(self.overview(runs)[0])

    def test_planted_mistakes_fail(self):
        for name, change in PLANTED.items():
            with self.subTest(name):
                self.assertTrue(self.check(change)[1])


class TimeLimit(unittest.TestCase):
    @unittest.skipUnless(shutil.which("node"), "node is not installed")
    def test_a_looping_harness_is_killed(self):
        kept = page.HARNESS, page.NODE_SECONDS, page._node
        with tempfile.TemporaryDirectory() as tmp:
            loop = Path(tmp) / "loop.js"
            loop.write_text("for (;;) {}", encoding="utf-8")
            page.HARNESS, page.NODE_SECONDS, page._node = loop, 1, None
            try:
                with self.assertRaisesRegex(RuntimeError, "was stopped"):
                    page.node_ask({"op": "player"})
                self.assertIsNone(page._node)
            finally:
                page.HARNESS, page.NODE_SECONDS, page._node = kept

    @unittest.skipUnless(shutil.which("node"), "node is not installed")
    def test_a_harness_error_says_only_its_type_and_line(self):
        with self.assertRaisesRegex(RuntimeError, r"^page harness: TypeError page_harness[.]js:[0-9:]+$"):
            page.node_ask({"op": "no such op"})

    @unittest.skipUnless(shutil.which("node"), "node is not installed")
    def test_the_harness_ends_itself_when_nothing_is_left_to_stop_it(self):
        # A limit of a millisecond stands for a loop: the request outlasts it and nothing here kills node.
        node = subprocess.Popen([shutil.which("node"), str(page.HARNESS), str(page.ROOT), "0.001"],
                                stdin=subprocess.PIPE, stdout=subprocess.PIPE, encoding="utf-8")
        try:
            time.sleep(0.5)  # the second thread has started
            runs = [dict(RUNS[0][1], ts=ts) for ts in range(3000)]
            out, _ = node.communicate(json.dumps({"op": "overview", "key": 0, "catalog": page.catalog(Path("none")),
                                                  "runs": runs, "filters": {}}) + "\n", timeout=30)
            self.assertEqual(out, "")
            self.assertNotEqual(node.returncode, 0)
        finally:
            node.kill()


if __name__ == "__main__":
    unittest.main()


class ShopViews(unittest.TestCase):
    FACTS = {"nodes": [{"i": 0, "type": "shop"}], "ambiguous": set(),
             "cards_at": {"CARD.BOUGHT": {0: (1, 0)}, "CARD.SHELF": {0: (0, 1)}, "CARD.ORRERY": {0: (1, 0), 3: (0, 1)}}}
    SPLIT = {0: {"bought": Counter({"CARD.BOUGHT": 1}), "shelf": Counter({"CARD.SHELF": 1}),
                 "rewards": Counter({"CARD.ORRERY": 1}), "screen": Counter()}}

    def test_a_shop_is_split_into_its_rewards_and_its_shelf(self):
        rewards, shops, out = page.shop_views(self.FACTS, {}, {}, self.SPLIT)
        self.assertEqual(rewards, {"CARD.ORRERY": {0: (1, 0), 3: (0, 1)}})
        self.assertEqual(shops, {"CARD.BOUGHT": {0: (1, 0)}, "CARD.SHELF": {0: (0, 1)}})
        self.assertEqual(out, set())

    def test_a_card_out_of_reach_is_not_offered_and_an_unsettled_shop_is_left_out(self):
        pub = {"cardsOffered": {"CARD.SHELF": [{"floor": 0, "picked": False, "void": "gold"}]}}
        self.assertNotIn("CARD.SHELF", page.shop_views(self.FACTS, {}, pub, self.SPLIT)[1])
        rewards, shops, out = page.shop_views(self.FACTS, {}, {}, {0: None})
        self.assertEqual((rewards, shops), ({"CARD.ORRERY": {3: (0, 1)}}, {}))
        self.assertEqual(out, {"CARD.BOUGHT", "CARD.SHELF", "CARD.ORRERY"})
