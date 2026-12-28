r"""js/popup-place.js: where placePopup puts a box, under node.

    infra\.venv\Scripts\python.exe -m unittest tools.test_popup_place

The file is plain functions; this loads it with a stub window and box and calls placePopup.
"""
import json
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
HARNESS = r"""
const fs = require("fs"), vm = require("vm");
const src = fs.readFileSync(process.argv[1], "utf8");
const input = JSON.parse(fs.readFileSync(0, "utf8"));
const bar = { getBoundingClientRect: () => ({ top: 0, bottom: input.sticky, height: input.sticky }) };
const box = { document: { documentElement: { clientWidth: input.window[0], clientHeight: input.window[1] }, querySelectorAll: () => [bar] },
  getComputedStyle: () => ({ position: "sticky", top: "0px" }) };
vm.createContext(box);
vm.runInContext(src + "\n;globalThis.place = placePopup;", box);
const el = { style: {}, dataset: {}, classList: { add() {}, remove() {} }, offsetWidth: input.box[0], offsetHeight: input.box[1] };
console.log(JSON.stringify(box.place(el, input.anchor, input.opts)));
"""


def rect(left, top, right, bottom):
    return {"left": left, "top": top, "right": right, "bottom": bottom}


def place(**payload):
    out = subprocess.run(["node", "-e", HARNESS, str(ROOT / "js" / "popup-place.js")], input=json.dumps(payload),
                         capture_output=True, text=True, check=True)
    return json.loads(out.stdout)


class FarSlide(unittest.TestCase):
    """A wide floor box whose only side is beside the hovered column, where the Feedback tab sits in its way."""

    column = rect(749.8, 159, 755.8, 609.4)
    tab = rect(1495.3, 375.9, 1600, 414.1)

    def place(self, keep_out):
        panel = rect(461, -170, 1568, 686)
        return place(window=[1600, 790], sticky=151, box=[802, 308], anchor=self.column, opts={
            "sides": ["below", "above", "clear-left", "clear-right", "right", "left"], "gap": {"x": 13, "y": 12},
            "center": {"y": 383.6}, "avoid": [rect(530, 159, 1522, 609.4), rect(482, 38, 1547, 113)],
            "keepOut": keep_out, "clearFrom": panel, "within": panel, "scrollable": True})

    def test_slides_under_the_tab_instead_of_covering_the_column(self):
        res = self.place([self.tab])
        self.assertEqual(res["side"], "right")
        self.assertTrue(res["fits"])
        self.assertGreaterEqual(res["left"], self.column["right"])
        self.assertGreaterEqual(res["top"], self.tab["bottom"])
        self.assertLessEqual(res["top"] + 308, 790)

    def test_without_the_tab_the_box_stays_level_with_the_pointer(self):
        res = self.place([])
        self.assertEqual((res["side"], round(res["top"])), ("right", 230))

    def test_same_place_either_side_of_the_tabs_middle(self):
        def top(y):
            return place(window=[1000, 800], sticky=0, box=[550, 300], anchor=rect(400, 100, 406, 700), opts={
                "sides": ["right"], "center": {"y": y}, "keepOut": [rect(900, 380, 1000, 420)]})["top"]
        self.assertEqual(top(399), top(401))

    def test_a_side_that_fits_normally_beats_an_earlier_one_needing_a_long_slide(self):
        res = place(window=[1600, 800], sticky=0, box=[550, 300], anchor=rect(800, 100, 806, 700), opts={
            "sides": ["right", "left"], "center": {"y": 400}, "keepOut": [rect(1300, 380, 1600, 420)]})
        self.assertEqual((res["side"], round(res["top"])), ("left", 250))


if __name__ == "__main__":
    unittest.main()
