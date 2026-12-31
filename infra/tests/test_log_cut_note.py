"""Which floor the run page's "turn stats stop" note names (js/run-detail.js logCutFloor)."""
import json
import re
import shutil
import subprocess
import unittest
from pathlib import Path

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


if __name__ == "__main__":
    unittest.main()
