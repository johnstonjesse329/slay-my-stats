"""The ending fight (a lost run's fight on its final floor that the player did not survive) in a rating.

It counts only where it lowers the damage ratio, its turns earn nothing for speed, and dying never
raises a rating. Every case is read by fight_demand.py and by js/run-detail.js (under node), and both
must give the same acts, the same run and the expected result.

    python -m pytest tools/test_ending_fight.py
"""
import json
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


def run(timeline, won=False):
    return {"won": won, "asc": 0, "mp": False, "timeline": timeline}


CASES = {
    "boss death": run(fights(0, 0, 0) + [death(3, 80)]),
    "boss death left out": run(fights(0, 0, 0)),
    "low hp death": run(fights(20, 20, 20) + [death(3, 5)]),
    "low hp death left out": run(fights(20, 20, 20)),
    "survived, then an event killed": run(fights(0, 0, 0) + [node(3, 80, hp=3),
                                          {"act": 1, "floor": 4, "type": "unknown", "enc": "EVENT.X", "turns": 0, "hpAfter": 0}]),
    "abandoned after rewards": run(fights(0, 0, 0) + [node(3, 80, hp=0)]),
    "abandoned mid-fight": run(fights(0, 0, 0) + [node(3, 80, offer=False, hp=30)]),
    "two fights and a death": run(fights(10, 10) + [death(2, 100)]),
    "two easy fights and a light death": run(fights(0, 0) + [death(2, 15)]),
    "an act the death alone fills, after a rated one": run(
        fights(10, 10, 10) + fights(0, 0, act=2)[:2] + [death(5, 15, act=2)]),
    "slow death": run(fights(0, 0, 0) + [death(3, 80, turns=40)]),
    "a fight before the final floor": run(fights(0, 0, 0) + [node(3, 80, offer=False, hp=0),
                                          {"act": 1, "floor": 4, "type": "rest_site", "enc": "", "turns": 0, "hpAfter": 0}]),
    "won": run(fights(0, 0, 0, 80), won=True),
}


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

    def test_the_ending_fights_turns_earn_no_speed(self):
        got = self.both("slow death")
        self.assertEqual((got["run"]["turns"], got["run"]["winTurns"]), (16, 16))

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

    def test_two_fights_and_a_death_can_be_rough(self):
        self.assertEqual(self.both("two fights and a death")["acts"][0]["verdict"], "behind")

    def test_two_fights_and_a_death_is_never_hype(self):
        got = self.both("two easy fights and a light death")
        self.assertEqual((got["acts"], got["run"]), ([], None))
        other = self.both("an act the death alone fills, after a rated one")
        self.assertEqual([a["act"] for a in other["acts"]], [0])
        self.assertNotEqual(other["run"]["verdict"], "ahead")

    def test_a_won_run_counts_its_last_fight_as_any_other(self):
        got = self.both("won")
        self.assertEqual((got["acts"][0]["fights"], got["acts"][0]["ending"]), (4, None))


class NumberChecks(unittest.TestCase):
    """tools/number_checks recounts the ratings from run files with its own copy of the rule."""

    def test_the_recount_reads_every_case_the_same(self):
        from number_checks import page_tables
        keys = ("turns", "taken", "winTurns", "winTaken", "verdict")
        for name, case in CASES.items():
            nodes = [{**n, "fight": n["enc"], "survived": fd.node_survived(n)} for n in case["timeline"]]
            acts, total = page_tables.reading({"nodes": nodes, "won": case["won"], "asc": 0, "mp": False}, DEMAND)
            want = check.python_reading(case, DEMAND)
            self.assertEqual([row[:6] for row in acts], [[a["act"] + 1, *(a[k] for k in keys)] for a in want["acts"]], name)
            self.assertEqual(total and [*total[:5], total[-1]],
                             want["run"] and [*(want["run"][k] for k in keys), want["run"]["op"]], name)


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
        self.assertEqual(self.marks({"current_hp": 30}), (True, True))
        self.assertEqual(self.marks({"current_hp": 0, **offer}), (True, False))
        self.assertEqual(self.marks({"current_hp": 30, "gold_gained": 5}), (True, False))
        self.assertEqual(self.marks({"current_hp": 30}, after=[event]), (True, False))
        self.assertEqual(self.marks({"current_hp": 30}, win=True), (False, False))


if __name__ == "__main__":
    unittest.main()
