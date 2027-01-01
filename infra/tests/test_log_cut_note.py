"""Which notes about missing turn stats the run page shows (js/run-detail.js logNotes), and what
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

SOURCE = (REPO / "js" / "run-detail.js").read_text(encoding="utf-8")
STOP = "Mod issue encountered: turn stats stop at floor {}."
START = "Mod issue encountered: turn stats start at floor {}."
GAP = "Mod issue encountered: some floors have no turn stats."


@unittest.skipUnless(shutil.which("node"), "needs node")
class LogNotes(unittest.TestCase):
    def notes(self, rows, **run):
        """[(floor the note is placed by, its text)] for rows on `rows` in a run with combat floors 1 to 5."""
        parts = [re.search(pattern, SOURCE, re.M | re.S)[0] for pattern in (
            r"^const logCutNote = .*?;$", r"^const logLateNote = .*?;$", r"^const LOG_GAP_NOTE = .*?;$",
            r"^function logNotes\(run\) \{.*?^\}")]
        timeline = [{"floor": i, "turns": 3, "enc": "E"} for i in range(5)]
        run = {"timeline": timeline, "measured": [{"floor": f} for f in rows], **run}
        script = ("const keepFight = n => n.turns ? n.fight || n.enc : '';\n" + "\n".join(parts) +
                  f"\nconsole.log(JSON.stringify(logNotes({json.dumps(run)})))")
        out = subprocess.run(["node", "-e", script], capture_output=True, text=True, check=True).stdout
        return [(note["floor"], note["text"]) for note in json.loads(out)]

    def test_a_log_that_stops(self):
        self.assertEqual(self.notes([1, 2, 3]), [(4, STOP.format(4))])
        self.assertEqual(self.notes([1], logCut={"floor": 2}), [(2, STOP.format(2))])
        self.assertEqual(self.notes([], logCut={"floor": 2}), [(2, STOP.format(2))])

    def test_a_log_that_starts_late(self):
        self.assertEqual(self.notes([3, 4, 5]), [(3, START.format(3))])
        self.assertEqual(self.notes([3, 4, 5], logCut={"floor": 1}), [(3, START.format(3))])
        self.assertEqual(self.notes([2, 3]), [(2, START.format(2)), (4, STOP.format(4))])

    def test_a_gap_replaces_the_stop_note(self):
        self.assertEqual(self.notes([1, 2, 4, 5]), [(3, GAP)])
        self.assertEqual(self.notes([1, 2, 4, 5], logCut={"floor": 3}), [(3, GAP)])
        self.assertEqual(self.notes([1, 3]), [(2, GAP)])
        self.assertEqual(self.notes([2, 4, 5]), [(2, START.format(2)), (3, GAP)])

    def test_no_note(self):
        self.assertEqual(self.notes([1, 2, 3, 4, 5]), [])
        self.assertEqual(self.notes([]), [])
        self.assertEqual(self.notes([2, 4], mp=True), [])
        self.assertEqual(self.notes([3, 4, 5], logUnsettled=[1, 2]), [], "unproven at the start")
        self.assertEqual(self.notes([1, 2, 4, 5], logUnsettled=[3]), [], "unproven in the middle")
        self.assertEqual(self.notes([1, 2, 3, 4], logUnsettled=[5]), [], "unproven at the end")

    def test_an_unsettled_fight_is_not_where_the_log_stops(self):
        self.assertEqual(self.notes([1, 2], logUnsettled=[3]), [(4, STOP.format(4))])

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
        self.assertEqual(self.notes([1], timeline=timeline, measured=rows, logUnsettled=floors), [])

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
