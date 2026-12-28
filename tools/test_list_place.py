r"""The filter bar's Build list: opens below its button, or above when the button is low. Under node.

    infra\.venv\Scripts\python.exe -m unittest tools.test_list_place

Loads js/popup-place.js and the Build dropdown block of js/page-nav.js over a stub DOM, clicks the
button and works out where the list ends up from the class and max-height it was given.
"""
import json
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
HARNESS = r"""
const fs = require("fs"), vm = require("vm");
const [place, nav] = process.argv.slice(1).map(f => fs.readFileSync(f, "utf8").replace(/\r\n/g, "\n"));
const block = nav.slice(nav.indexOf("// ---- Shared build dropdown ----"), nav.indexOf("// Disclosure-panel convention"));
const o = JSON.parse(fs.readFileSync(0, "utf8"));   // vh, btnTop, btnBottom, natural, bars
const CSS_CAP = 260, classes = new Set();
const wrap = { getBoundingClientRect: () => ({ top: o.btnTop, bottom: o.btnBottom }) };
const panel = {
  style: { display: "none", maxHeight: "" }, parentElement: wrap, contains: () => false,
  classList: { add: c => classes.add(c), remove: c => classes.delete(c), toggle: (c, on) => on ? classes.add(c) : classes.delete(c) },
  get offsetHeight() { return Math.min(o.natural, CSS_CAP, parseFloat(this.style.maxHeight) || Infinity); },
  getBoundingClientRect() {
    const h = this.offsetHeight, top = classes.has("opens-up") ? o.btnTop - 4 - h : o.btnBottom + 4;
    return { top, bottom: top + h };
  },
};
let click;
const toggle = { addEventListener: (type, fn) => { click = fn; }, setAttribute() {} };
const bars = (o.bars || []).map(b => ({ css: { position: "sticky", top: `${b.top}px` }, contains: x => !!b.holdsList && x === panel,
  getBoundingClientRect: () => ({ top: b.top, bottom: b.bottom, height: b.bottom - b.top }) }));
const box = {
  document: {
    documentElement: { clientWidth: 1280, clientHeight: o.vh },
    getElementById: id => id === "shared-build-panel" ? panel : id === "shared-build-toggle" ? toggle : {},
    querySelectorAll: () => bars, addEventListener() {},
  },
  getComputedStyle: el => el.css,
};
vm.createContext(box);
vm.runInContext(place + "\n" + block, box);
const open = () => { click({ stopPropagation() {} }); const r = panel.getBoundingClientRect();
  return { top: r.top, bottom: r.bottom, up: classes.has("opens-up"), maxHeight: panel.style.maxHeight }; };
const first = open();
click({ stopPropagation() {} });   // close
Object.assign(o, o.then || {});
console.log(JSON.stringify([first, open()]));
"""


def opened(btn_top, natural=260, vh=720, bars=(), then=None):
    out = subprocess.run(["node", "-e", HARNESS, str(ROOT / "js" / "popup-place.js"), str(ROOT / "js" / "page-nav.js")],
                         input=json.dumps({"vh": vh, "btnTop": btn_top, "btnBottom": btn_top + 30, "natural": natural,
                                           "bars": list(bars), "then": then}),
                         capture_output=True, text=True, encoding="utf-8", timeout=30)
    if out.returncode:
        raise AssertionError(out.stderr)
    first, second = json.loads(out.stdout)
    return second if then else first


class ListPlace(unittest.TestCase):
    def test_fits_below_stays_below(self):
        r = opened(100)
        self.assertEqual((r["up"], r["top"], r["maxHeight"]), (False, 134, ""))

    def test_low_button_opens_up_inside_the_window(self):
        r = opened(595.5)
        self.assertLessEqual(r["bottom"], 720 - 8)
        self.assertEqual((r["up"], r["bottom"], r["maxHeight"]), (True, 591.5, ""))

    def test_no_full_fit_takes_the_roomier_side_capped(self):
        down = opened(100, vh=360)   # 218 below, 88 above
        self.assertEqual((down["up"], down["maxHeight"], down["bottom"]), (False, "218px", 352))
        up = opened(200, vh=360)     # 118 below, 188 above
        self.assertEqual((up["up"], up["maxHeight"], up["top"]), (True, "188px", 8))

    def test_room_above_starts_under_a_sticky_bar(self):
        r = opened(200, vh=360, bars=[{"top": 0, "bottom": 50}])
        self.assertEqual((r["up"], r["maxHeight"], r["top"]), (True, "140px", 56))

    def test_the_bar_holding_the_list_is_not_counted(self):
        r = opened(200, vh=360, bars=[{"top": 0, "bottom": 250, "holdsList": True}])
        self.assertEqual((r["maxHeight"], r["top"]), ("188px", 8))

    def test_reopening_drops_the_old_side_and_cap(self):
        r = opened(200, vh=360, then={"btnTop": 40, "btnBottom": 70, "vh": 720})
        self.assertEqual((r["up"], r["maxHeight"], r["top"]), (False, "", 74))


if __name__ == "__main__":
    unittest.main()
