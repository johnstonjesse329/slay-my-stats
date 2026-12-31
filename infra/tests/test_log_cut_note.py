"""Which floor the run page's "turn stats stop" note names (js/run-detail.js logCutFloor), and what
fightReadings shows for a fight whose row lacks figures."""
import json
import re
import shutil
import subprocess
import sys
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(REPO), str(REPO / "infra" / "lambda" / "ingest"), str(REPO / "tools" / "power_curve")]

import measured  # noqa: E402

SOURCE = (Path(__file__).resolve().parents[2] / "js" / "run-detail.js").read_text(encoding="utf-8")


@unittest.skipUnless(shutil.which("node"), "needs node")
class LogCutFloor(unittest.TestCase):
    def floor(self, rows, **run):
        function = re.search(r"^function logCutFloor\(run\) \{.*?^\}", SOURCE, re.M | re.S)[0]
        timeline = [{"floor": i, "turns": 3, "enc": "E"} for i in range(5)]  # combat floors 1 to 5
        run = {"timeline": timeline, "measured": [{"floor": f} for f in rows], **run}
        script = ("const keepFight = n => n.turns ? n.fight || n.enc : '';\n" + function +
                  f"\nconsole.log(JSON.stringify(logCutFloor({json.dumps(run)})))")
        return json.loads(subprocess.run(["node", "-e", script], capture_output=True, text=True, check=True).stdout)

    def test_only_a_log_that_stops(self):
        self.assertEqual(self.floor([1, 2, 3]), 4)
        self.assertIsNone(self.floor([1, 2, 3, 4, 5]))
        self.assertIsNone(self.floor([3, 4, 5]), "starts late")
        self.assertIsNone(self.floor([1, 2, 4, 5]), "a gap in the middle")
        self.assertIsNone(self.floor([]))
        self.assertIsNone(self.floor([1, 2, 3], mp=True))
        self.assertEqual(self.floor([1, 2, 3], logCut={"floor": 2}), 2)

    def test_an_unsettled_fight_is_not_a_cut(self):
        self.assertIsNone(self.floor([1, 2, 3, 4], logUnsettled=[5]))
        self.assertEqual(self.floor([1, 2], logUnsettled=[3]), 4)

    def test_a_last_fight_two_attempts_could_be_is_not_a_cut(self):
        events = []
        for enc, block in (("ENCOUNTER.TOAD", 1), ("ENCOUNTER.RAT", 2), ("ENCOUNTER.RAT", 3)):
            for k, a in (("fight0", {"enc": enc}), ("turn0", {"turn": 1, "energy": 3}),
                         ("blk", {"c": "P", "n": block}), ("fight1", {})):
                events.append({"q": len(events), "f": len(events) // 4, "t": 1, "k": k, "a": a})
        timeline = [{"floor": 0, "turns": 1, "enc": "ENCOUNTER.TOAD"}, {"floor": 1, "turns": 1, "enc": "ENCOUNTER.RAT"}]
        floors = []
        rows = measured.measured({"v": 3, "log": events}, timeline, build="v0.114.0", unsettled_floors=floors)
        self.assertEqual(([row["floor"] for row in rows], floors), ([1], [2]))
        self.assertIsNone(self.floor([1], timeline=timeline, measured=rows, logUnsettled=floors))

    def test_a_partial_row_is_not_given_the_table_as_damage_done(self):
        function = re.search(r"^function fightReadings\(.*?^\}", SOURCE, re.M | re.S)[0]
        script = """const DATA = {fightDemand: {encounters: {E: {pool: [100, 100]}}}};
const keepFight = n => n.enc, keepShare = () => 1, keepWinners = () => null;
const furCoatPickupFloor = () => null, furCoatFight = () => false;
const recordedPartyIncoming = () => null, partyPlayAt = () => null, partyResourcesAt = () => null, resourceRate = () => null;
""" + function + """
const nodes = [{enc: "E", turns: 2}, {enc: "E", turns: 2}, {enc: "E", turns: 2}];
const rows = fightReadings({won: true}, nodes, [{floor: 1, enemyTurns: 1}, undefined, {removed: 60}]);
console.log(JSON.stringify(rows.map(r => [r.pool, r.damageDone ?? null])));"""
        out = subprocess.run(["node", "-e", script], capture_output=True, text=True, check=True).stdout
        self.assertEqual(json.loads(out), [[100, None], [100, 100], [60, 60]])


if __name__ == "__main__":
    unittest.main()
