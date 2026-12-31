"""The fight the player died in (a lost run's fight on its final floor, not survived) in a rating.

It counts like any other fight, toward the act's minimum too, except that its turns are waived: none for the
player, none for the winners. Every page case is read by fight_demand.py and by js/run-detail.js (under node),
which must agree. The number checks' two recounts are held to the same readings.

    python -m pytest tools/test_ending_fight.py
"""
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
sys.path.insert(0, str(ROOT / "tools" / "power_curve"))

import check_ending_fight as check  # noqa: E402
import fight_demand as fd  # noqa: E402
from number_checks import page_tables, site_files  # noqa: E402
sys.path.append(str(ROOT / "infra" / "tests"))
import fixture_ids  # noqa: E402

_IDS = fixture_ids.table("CHARACTER.X", "ENCOUNTER.A", "MONSTER.A")  # made-up IDs of these fixtures


def setUpModule():
    _IDS.start()


def tearDownModule():
    _IDS.stop()


CUTS = {"guard": [0.8, 1.3], "pace": [0.9, 1.1]}
ENCOUNTERS = {"ENCOUNTER.A": {"pool": [50, 55], "count": 1, "tiers": [{"turns": 4, "taken": 10}] * 2}}
DEMAND = {"encounters": ENCOUNTERS, "cuts": {"acts": [CUTS] * 3, "run": CUTS}}


def node(floor, taken, turns=4, offer=True, hp=40, **extra):
    """A fight node that was won unless offer is off and hp is 0."""
    return {"act": 1, "floor": floor, "type": "monster", "enc": "ENCOUNTER.A", "turns": turns, "dmg": taken,
            "healed": 0, "hpAfter": hp, **({"cardsSkipped": ["CARD.X"]} if offer else {}), **extra}


def run(last, clears=3, won=False, **extra):
    return {"won": won, "asc": 0, "mp": False, "timeline": [node(i, 0) for i in range(clears)] + [last], **extra}


def death(floor=3, **extra):
    return node(floor, 80, turns=40, offer=False, hp=0, **extra)


def then_event(case):
    """The same run with an event after its last fight, which is where it was lost."""
    event = {"act": 1, "floor": 4, "type": "unknown", "enc": "EVENT.X", "turns": 0, "hpAfter": 0}
    return {**case, "timeline": [*case["timeline"], event]}


# (the run, whether its last fight is one the player died in)
CASES = {
    "died": (run(death()), True),
    "two fights and a death": (run(death(floor=2), clears=2), True),
    "abandoned mid-fight": (run(death(), end={"abandoned": True}), True),
    "abandoned after the gold": (run(death(goldGained=15), end={"abandoned": True}), False),
    "gold on a real death": (run(death(goldGained=15)), True),
    "abandoned with Maw Bank's 12": (run(death(goldGained=12), end={"abandoned": True},
                                         finalRelics=[{"id": "RELIC.MAW_BANK"}]), True),
    "abandoned with 12, no Maw Bank": (run(death(goldGained=12), end={"abandoned": True}), False),
    "abandoned with 12, Maw Bank lost": (run(death(goldGained=12), end={"abandoned": True},
                                             relicsLost=[["RELIC.MAW_BANK", 2]]), False),
    "abandoned with Maw Bank and a reward": (run(death(goldGained=27), end={"abandoned": True},
                                                 finalRelics=[{"id": "RELIC.MAW_BANK"}]), False),
    "card offer": (run(node(3, 80, turns=40, hp=0)), False),
    "HP left": (run(node(3, 80, turns=40, offer=False, hp=30)), False),
    "an event killed later": (then_event(run(node(3, 80, turns=40, hp=3))), False),
    "won": (run(node(3, 80, turns=40), won=True), False),
}


@unittest.skipUnless(shutil.which("node"), "node is needed to run the site's own rating code")
class EndingFight(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with tempfile.TemporaryDirectory() as tmp:
            site = check.page_readings(ROOT, DEMAND, [r for r, _ in CASES.values()], Path(tmp))
        cls.page = dict(zip(CASES, site))

    def test_the_page_and_the_ruler_agree(self):
        for name, (case, _) in CASES.items():
            self.assertEqual(self.page[name], check.python_reading(case, DEMAND), name)

    def test_a_death_counts_its_damage_and_no_turns(self):
        for name, (case, died) in CASES.items():
            got, fought = self.page[name]["run"], [n for n in case["timeline"] if n["turns"]]
            turns = sum(n["turns"] for n in fought) - (40 if died else 0)
            self.assertEqual((got["turns"], got["winTurns"], got["taken"], got["winTaken"]),
                             (turns, 4 * (len(fought) - died), 80, 10 * len(fought)), name)

    def test_a_death_counts_toward_the_minimum(self):
        got = self.page["two fights and a death"]
        self.assertEqual((got["acts"][0]["fights"], got["run"]["verdict"]), (3, "behind"))


class NumberChecks(unittest.TestCase):
    """tools/number_checks recounts the ratings from run files with its own copy of the rule."""

    def test_the_run_page_recount_reads_every_case_the_same(self):
        keys = ("turns", "taken", "winTurns", "winTaken", "verdict")
        for name, (case, _) in CASES.items():
            nodes = [{**n, "fight": n["enc"], "gold": n.get("goldGained", 0),
                      "came_through": n.get("hpAfter", 0) > 0 or check.offered(n)} for n in case["timeline"]]
            final = [r["id"] for r in case.get("finalRelics", [])]
            held = [(i, 1, None) for i in [*final, *(r[0] for r in case.get("relicsLost", []))]]  # as page.py builds it
            acts, total = page_tables.reading({"nodes": nodes, "won": case["won"], "asc": 0, "mp": False,
                                               "abandoned": check.abandoned(case), "held_relics": held,
                                               "relic_ids": final}, DEMAND)
            want = check.python_reading(case, DEMAND)
            self.assertEqual([row[:6] for row in acts], [[a["act"] + 1, *(a[k] for k in keys)] for a in want["acts"]], name)
            self.assertEqual(total[:5], [want["run"][k] for k in keys], name)


class RunFiles(unittest.TestCase):
    """run_fights and the fight averages' recount read the same fight from a run file."""

    @staticmethod
    def raw(last, win=False, after=()):
        def point(stats):
            return {"map_point_type": "monster", "player_stats": [stats],
                    "rooms": [{"model_id": "ENCOUNTER.A", "monster_ids": ["MONSTER.A"], "turns_taken": 4}]}
        won = point({"current_hp": 40, "card_choices": [{}]})
        return {"players": [{"character": "CHARACTER.X"}], "win": win, "ascension": 0,
                "map_point_history": [[won, won, point(last), *after]]}

    def test_which_last_fight_the_player_died_in(self):
        event = {"map_point_type": "unknown", "player_stats": [{"current_hp": 0}], "rooms": []}
        cases = [(self.raw({"current_hp": 0, "damage_taken": 80}), True),
                 (self.raw({"current_hp": 0, "gold_gained": 5}), True),
                 (self.raw({"current_hp": 30}), False),
                 (self.raw({"current_hp": 0, "card_choices": [{}]}), False),
                 (self.raw({"current_hp": 30}, after=[event]), False),
                 (self.raw({"current_hp": 30}, win=True), False)]
        for raw, died in cases:
            fights = fd.run_fights({"r": raw})[0]
            self.assertEqual(fights[-1]["died_in"], died, raw)
            nodes = [point for points in raw["map_point_history"] for point in points]
            recount = site_files.fights_of({"doc": raw, "nodes": nodes, "assisted": False})
            self.assertEqual(recount[-1][site_files.DIED_IN], died, raw)
            sums = [(a["act"], a["turns"], a["winTurns"], a["taken"], a["winTaken"])
                    for a in fd.act_readings(fights, ENCOUNTERS, DEMAND["cuts"])]
            row = {"fights": recount, "asc": 0, "coop": False, "won": raw["win"]}
            self.assertEqual(site_files.act_sums(row, ENCOUNTERS), sums, raw)


if __name__ == "__main__":
    unittest.main()
