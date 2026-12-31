"""The ending fight (a lost run's fight on its final floor that the player did not survive) in a rating.

It counts only where it lowers the damage ratio, its turns count on neither side, and dying never raises a
verdict, speed mark or damage mark. Every case is read by fight_demand.py and by js/run-detail.js (under
node), which must give the same acts, the same run and the expected result. The two number-check recounts
(page_tables and site_files) are held to fight_demand.py too.

    python -m pytest tools/test_ending_fight.py
"""
import json
import random
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
sys.path.insert(0, str(ROOT / "tools" / "power_curve"))

import check_ending_fight as check  # noqa: E402
import fight_demand as fd  # noqa: E402
import ruler_fixture  # noqa: E402
from number_checks import page_tables, site_files  # noqa: E402

CUTS = {"guard": [0.8, 1.3], "pace": [0.9, 1.1]}
ENCOUNTERS = {"ENCOUNTER.A": {"pool": [50, 55], "count": 1, "tiers": [{"turns": 4, "taken": 10}] * 2}}
DEMAND = {"encounters": ENCOUNTERS, "cuts": {"acts": [CUTS] * 3, "run": CUTS}}


def node(floor, taken, turns=4, offer=True, hp=40, act=1, **extra):
    """A fight node that was won unless offer is off."""
    return {"act": act, "floor": floor, "type": "monster", "enc": "ENCOUNTER.A", "turns": turns, "dmg": taken,
            "healed": 0, "hpAfter": hp, **({"cardsSkipped": ["CARD.X"]} if offer else {}), **extra}


def death(floor, taken, **extra):
    return node(floor, taken, offer=False, hp=0, **extra)


def fights(*taken, act=1):
    return [node(i, t, act=act) for i, t in enumerate(taken)]


def run(timeline, won=False, **extra):
    return {"won": won, "asc": 0, "mp": False, "timeline": timeline, **extra}


def quit_run(gold, relics=(), cards=(), enc="ENCOUNTER.A", asc=0):
    """Three clears, then a run abandoned on a fight floor with no offer and `gold` gained."""
    last = node(3, 80, offer=False, hp=0, goldGained=gold)
    return run(fights(0, 0, 0) + [{**last, "enc": enc}], asc=asc, end={"abandoned": True},
               finalRelics=[{"id": i} for i in relics], finalDeck=[{"id": i} for i in cards])


CASES = {
    "boss death": run(fights(0, 0, 0) + [death(3, 80)]),
    "boss death left out": run(fights(0, 0, 0)),
    "low hp death": run(fights(20, 20, 20) + [death(3, 5)]),
    "low hp death left out": run(fights(20, 20, 20)),
    "survived, then an event killed": run(fights(0, 0, 0) + [node(3, 80, hp=3),
                                          {"act": 1, "floor": 4, "type": "unknown", "enc": "EVENT.X", "turns": 0, "hpAfter": 0}]),
    "abandoned after rewards": run(fights(0, 0, 0) + [node(3, 80, hp=0)]),
    "abandoned mid-fight": run(fights(0, 0, 0) + [node(3, 80, offer=False, hp=0)], end={"abandoned": True}),
    "HP left, no offer": run(fights(0, 0, 0) + [node(3, 80, offer=False, hp=30)], end={"abandoned": True}),
    "two fights and a death": run(fights(10, 10) + [death(2, 100)]),
    "two easy fights and a light death": run(fights(0, 0) + [death(2, 15)]),
    "an act the death alone fills, after a rated one": run(
        fights(10, 10, 10) + fights(0, 0, act=2)[:2] + [death(5, 15, act=2)]),
    "slow death": run(fights(0, 0, 0) + [death(3, 80, turns=40)]),
    "slow clears, then a death": run([node(i, 0, turns=8) for i in range(3)] + [death(3, 80, turns=1)]),
    "slow clears left out": run([node(i, 0, turns=8) for i in range(3)]),
    "a fight before the final floor": run(fights(0, 0, 0) + [node(3, 80, offer=False, hp=0),
                                          {"act": 1, "floor": 4, "type": "rest_site", "enc": "", "turns": 0, "hpAfter": 0}]),
    "won": run(fights(0, 0, 0, 80), won=True),
    # The second act is rated only with the death, and its two quick fights would lift the run's speed mark.
    "a death in an act it alone fills, after slow clears": run(
        [node(i, 6, turns=5) for i in range(5)] + [node(5, 6, turns=2, act=2), node(6, 6, turns=2, act=2),
                                                    death(7, 80, act=2)]),
}
# Abandoned on the reward screen or in the fight, told apart by the gold: (case, whether the fight was won).
GOLD = {
    "reward gold": (quit_run(15), True),
    "boss reward": (quit_run(100, enc="ENCOUNTER.A_BOSS"), True),
    "boss reward from Poverty": (quit_run(75, enc="ENCOUNTER.A_BOSS", asc=3), True),
    "boss fight, Maw Bank only": (quit_run(12, ["RELIC.MAW_BANK"], enc="ENCOUNTER.A_BOSS"), False),
    "Maw Bank only": (quit_run(12, ["RELIC.MAW_BANK"]), False),
    "Maw Bank and a reward": (quit_run(27, ["RELIC.MAW_BANK"]), True),
    "12 without Maw Bank": (quit_run(12), True),
    "Hand of Greed's gold": (quit_run(20, cards=["CARD.HAND_OF_GREED"]), False),
    "elite reward with Hand of Greed": (quit_run(38, cards=["CARD.HAND_OF_GREED"], enc="ENCOUNTER.A_ELITE"), True),
    "less than the reward": (quit_run(5), False),
    "no gold": (quit_run(0), False),
}
for name, (case, _) in GOLD.items():
    CASES[name] = case
    for row in case["timeline"]:
        ENCOUNTERS.setdefault(row["enc"], ENCOUNTERS["ENCOUNTER.A"])
# The same gold without an abandoned run is a death.
CASES["gold on a real death"] = {**quit_run(15), "end": {"abandoned": False}}


@unittest.skipUnless(shutil.which("node"), "node is needed to run the site's own rating code")
class EndingFight(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with tempfile.TemporaryDirectory() as tmp:
            site = check.page_readings(ROOT, DEMAND, list(CASES.values()), Path(tmp))
        cls.page = dict(zip(CASES, site))
        cls.python = {name: check.python_reading(r, DEMAND) for name, r in CASES.items()}

    def both(self, name):
        """The reading of a case, after holding the page's to fight_demand.py's."""
        self.assertEqual(self.page[name], self.python[name], name)
        return self.page[name]

    def test_every_case_reads_the_same_in_both(self):
        for name in CASES:
            self.both(name)

    def test_a_death_to_the_boss_lowers_the_rating(self):
        got, before = self.both("boss death"), self.both("boss death left out")
        self.assertEqual((before["run"]["verdict"], before["acts"][0]["verdict"]), ("ahead", "ahead"))
        self.assertEqual((got["run"]["verdict"], got["acts"][0]["verdict"]), ("behind", "behind"))
        self.assertEqual((got["acts"][0]["ending"], got["run"]["ending"]), (True, "counted"))
        self.assertEqual((got["run"]["taken"], got["run"]["winTaken"]), (80, 40))

    def test_dying_with_little_damage_raises_nothing(self):
        got, before = self.both("low hp death"), self.both("low hp death left out")
        self.assertEqual((got["acts"][0]["ending"], got["run"]["ending"]), (False, "left"))
        for key in ("turns", "winTurns", "taken", "winTaken", "verdict"):
            self.assertEqual((got["run"][key], got["acts"][0][key]), (before["run"][key], before["acts"][0][key]), key)

    def test_the_ending_fights_turns_count_on_neither_side(self):
        got = self.both("slow death")
        self.assertEqual((got["run"]["turns"], got["run"]["winTurns"]), (12, 12))

    def test_dying_never_raises_the_speed_mark(self):
        got, before = self.both("slow clears, then a death"), self.both("slow clears left out")
        self.assertEqual(got["run"]["ending"], "counted")
        for x, y in ((got["run"], before["run"]), (got["acts"][0], before["acts"][0])):
            self.assertEqual((x["turns"], x["winTurns"]), (y["turns"], y["winTurns"]))
        self.assertEqual(check.better_than(got, before, DEMAND["cuts"]), set())

    def test_no_random_lost_run_reads_better_in_any_mark_for_its_ending_fight(self):
        rng = random.Random(3)
        runs = []
        for _ in range(400):
            taken = [rng.choice([0, 3, 8, 10, 12, 20, 45]) for _ in range(rng.randint(0, 7))]
            turns = [rng.choice([1, 3, 4, 5, 9]) for _ in taken]
            acts = sorted(rng.choice([1, 2]) for _ in taken)
            clears = [node(i, t, turns=n, act=a) for i, (t, n, a) in enumerate(zip(taken, turns, acts))]
            last = death(len(clears), rng.choice([0, 5, 10, 30, 90]), turns=rng.choice([1, 4, 12]),
                         act=max(acts, default=1))
            runs.append(run(clears + [last]))
        for case in runs:
            got = check.python_reading(case, DEMAND)
            bare = check.python_reading({**case, "timeline": [*case["timeline"][:-1], {**case["timeline"][-1], "turns": 0}]},
                                        DEMAND)
            self.assertEqual(check.better_than(got, bare, DEMAND["cuts"]), set(), case)
            self.assertEqual(check.wrongly_left(case, got, bare, DEMAND), set(), case)

    def test_gold_from_the_reward_screen_means_the_fight_was_won(self):
        for name, (_, won) in GOLD.items():
            self.assertEqual(self.both(name)["run"]["ending"] is None, won, name)
        self.assertIsNotNone(self.both("gold on a real death")["run"]["ending"])

    def test_a_fight_survived_before_an_event_death_counts_whole(self):
        got = self.both("survived, then an event killed")
        self.assertEqual((got["acts"][0]["fights"], got["acts"][0]["turns"], got["acts"][0]["ending"]), (4, 16, None))

    def test_only_a_fight_on_the_final_floor_ends_a_run(self):
        got = self.both("a fight before the final floor")
        self.assertEqual((got["acts"][0]["fights"], got["run"]["ending"]), (4, None))

    def test_abandoning_after_rewards_is_an_ordinary_fight(self):
        self.assertIsNone(self.both("abandoned after rewards")["run"]["ending"])

    def test_abandoning_mid_fight_is_the_ending_fight(self):
        self.assertEqual(self.both("abandoned mid-fight")["run"]["ending"], "counted")

    def test_hp_left_means_the_fight_was_survived(self):
        self.assertIsNone(self.both("HP left, no offer")["run"]["ending"])

    def test_two_fights_and_a_death_can_be_rough(self):
        self.assertEqual(self.both("two fights and a death")["acts"][0]["verdict"], "behind")

    def test_two_fights_and_a_death_is_never_hype(self):
        got = self.both("two easy fights and a light death")
        self.assertEqual((got["acts"], got["run"]), ([], None))
        other = self.both("an act the death alone fills, after a rated one")
        self.assertEqual([a["act"] for a in other["acts"]], [0])
        self.assertNotEqual(other["run"]["verdict"], "ahead")

    def test_a_death_is_not_dropped_with_the_fights_that_would_lift_the_run(self):
        got = self.both("a death in an act it alone fills, after slow clears")
        self.assertEqual((got["run"]["verdict"], got["run"]["ending"]), ("behind", "counted"))
        self.assertEqual((got["run"]["turns"], got["run"]["taken"]), (25, 110))

    def test_a_won_run_counts_its_last_fight_as_any_other(self):
        got = self.both("won")
        self.assertEqual((got["acts"][0]["fights"], got["acts"][0]["ending"]), (4, None))


class NumberChecks(unittest.TestCase):
    """tools/number_checks recounts the ratings from run files with its own copy of the rule."""

    def test_the_recount_reads_every_case_the_same(self):
        keys = ("turns", "taken", "winTurns", "winTaken", "verdict")
        for name, case in CASES.items():
            nodes = [{**n, "fight": n["enc"], "gold": n.get("goldGained", 0), "survived": fd.node_survived(n)}
                     for n in case["timeline"]]
            acts, total = page_tables.reading(
                {"nodes": nodes, "won": case["won"], "asc": case["asc"], "mp": False,
                 "abandoned": bool(case.get("end", {}).get("abandoned")),
                 "held_cards": [(c["id"], 1, None) for c in case.get("finalDeck", [])],
                 "held_relics": [(r["id"], 1, None) for r in case.get("finalRelics", [])]}, DEMAND)
            want = check.python_reading(case, DEMAND)
            self.assertEqual([row[:6] for row in acts], [[a["act"] + 1, *(a[k] for k in keys)] for a in want["acts"]], name)
            self.assertEqual(total and [*total[:5], total[-1]],
                             want["run"] and [*(want["run"][k] for k in keys), want["run"]["op"]], name)


class FightAverages(unittest.TestCase):
    """site_files reads run files for the winners' averages and each character's rating mix, which the server
    builds with fight_demand.py."""

    @staticmethod
    def read(raw, table, cuts):
        """(site_files' word, fight_demand.py's) for one run file."""
        nodes = [point for points in raw["map_point_history"] for point in points]
        fights = site_files.fights_of({"doc": raw, "nodes": nodes, "assisted": False})
        ours = fd.run_fights({"r": raw})
        if not fights or raw.get("game_mode", "standard") != "standard":
            return None, None
        row = {"fights": fights, "asc": raw["ascension"], "coop": len(raw["players"]) > 1, "won": raw["win"]}
        reading = fd.run_reading(fd.act_readings(ours[0], table, cuts), cuts)
        return (site_files.reading(row, table, cuts),
                reading and ("op" if reading["op"] else reading["verdict"]))

    def test_a_lost_run_with_easy_fights_reads_the_same(self):
        def point(taken, hp, offer):
            stats = {"damage_taken": taken, "current_hp": hp, **({"card_choices": [{}]} if offer else {})}
            return {"map_point_type": "monster", "player_stats": [stats],
                    "rooms": [{"model_id": "ENCOUNTER.A", "monster_ids": ["MONSTER.A"], "turns_taken": 4}]}
        raw = {"players": [{"character": "CHARACTER.X"}], "win": False, "ascension": 0,
               "map_point_history": [[point(0, 40, True)] * 3 + [point(80, 0, False)]]}
        self.assertEqual(self.read(raw, ENCOUNTERS, DEMAND["cuts"]), ("behind", "behind"))

    def test_a_death_is_not_dropped_with_the_fights_that_would_lift_the_run(self):
        def point(taken, turns, hp=40):
            stats = {"damage_taken": taken, "current_hp": hp, **({"card_choices": [{}]} if hp else {})}
            return {"map_point_type": "monster", "player_stats": [stats],
                    "rooms": [{"model_id": "ENCOUNTER.A", "monster_ids": ["MONSTER.A"], "turns_taken": turns}]}
        raw = {"players": [{"character": "CHARACTER.X"}], "win": False, "ascension": 0,
               "map_point_history": [[point(6, 5) for _ in range(5)],
                                     [point(6, 2), point(6, 2), point(80, 4, hp=0)]]}
        self.assertEqual(self.read(raw, ENCOUNTERS, DEMAND["cuts"]), ("behind", "behind"))

    def test_random_run_files_read_the_same(self):
        rng = random.Random(5)
        table = ruler_fixture.demand(rng)
        lost = 0
        for _ in range(1500):
            raw = ruler_fixture.run(rng, table)
            for points in raw["map_point_history"]:
                for point in points:
                    for stats in point["player_stats"]:
                        stats["current_hp"] = rng.choice([0, 30])
                        if rng.random() < 0.6:
                            stats["card_choices"] = [{}]
            ours, theirs = self.read(raw, table, ruler_fixture.CUTS)
            self.assertEqual(ours, theirs, json.dumps(raw))
            lost += not raw["win"] and ours is not None
        self.assertGreater(lost, 100)


class RunFiles(unittest.TestCase):
    """run_fights marks the same fight from a run file."""

    @staticmethod
    def raw(last, win=False, after=()):
        def point(stats):
            return {"map_point_type": "monster", "player_stats": [stats],
                    "rooms": [{"model_id": "ENCOUNTER.A", "monster_ids": ["MONSTER.A"], "turns_taken": 4}]}
        won = point({"current_hp": 40, "card_choices": [{"card": {"id": "CARD.X"}}]})
        return {"players": [{"character": "CHARACTER.X"}], "win": win, "ascension": 0,
                "map_point_history": [[won, point(last), *after]]}

    def marks(self, *args, **kw):
        last = fd.run_fights({"r": self.raw(*args, **kw)})[0][-1]
        return last["died"], fd.ended(last)

    def test_which_last_fight_is_the_ending_one(self):
        offer = {"card_choices": [{"card": {"id": "CARD.X"}}]}
        event = {"map_point_type": "unknown", "player_stats": [{"current_hp": 0}], "rooms": []}
        self.assertEqual(self.marks({"current_hp": 0}), (True, True))
        self.assertEqual(self.marks({"current_hp": 0, "gold_gained": 5}), (True, True))
        self.assertEqual(self.marks({"current_hp": 30}), (True, False))
        self.assertEqual(self.marks({"current_hp": 0, **offer}), (True, False))
        self.assertEqual(self.marks({"current_hp": 30}, after=[event]), (True, False))
        self.assertEqual(self.marks({"current_hp": 30}, win=True), (False, False))


if __name__ == "__main__":
    unittest.main()
