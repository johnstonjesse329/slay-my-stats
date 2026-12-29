"""Floor icons loading redraw each chart once per frame (js/run-detail.js redrawOnLoad)."""
import json
import re
import shutil
import subprocess
import unittest
from pathlib import Path

SRC = (Path(__file__).resolve().parents[2] / "js" / "run-detail.js").read_text(encoding="utf-8")


def piece(pattern):
    found = re.search(pattern, SRC, re.S | re.M)
    return found[0] if found else ""


HARNESS = r"""
const frames = [], images = [], errors = [];
const requestAnimationFrame = fn => frames.push(fn);
const console_ = console;
console.error = e => errors.push(e.message);
class Image {
  constructor() { this.complete = false; this.on = {}; images.push(this); }
  addEventListener(type, fn) { (this.on[type] ||= []).push(fn); }
  fire(type) { this.complete = true; const fns = this.on[type] || []; delete this.on[type]; fns.forEach(fn => fn()); }
}
const DATA = { nodeIcons: {} };
const isPhone = () => true, CHART_POINT_HOVER = 3, FIGHT_POINT = 20, nodePointImages = new Map();
const nodePointSize = () => 17, iconClip = () => false, nodeIconKey = n => n.key;
const chart = (broken) => {
  const c = { canvas: {}, calls: { update: [], draw: [] } };
  for (const how of ["update", "draw"]) c[how] = (...args) => { c.calls[how].push(args); if (broken) throw new Error("broken chart"); };
  return c;
};
// 50 floors over 8 icons, all of them new to the page.
let round = 0;
const floors = () => {
  round++;
  for (let i = 0; i < 8; i++) DATA.nodeIcons[round + "k" + i] = round + "-" + i + ".png";
  return [...Array(50)].map((_, i) => ({ type: "event", key: round + "k" + i % 8 }));
};
const listeners = (imgs, type) => imgs.reduce((n, img) => n + (img.on[type] || []).length, 0);
const settle = (type = "load") => {
  images.splice(0).forEach(img => img.fire(type));
  frames.splice(0).forEach(fn => fn());
};
const report = out => console_.log(JSON.stringify(out));
"""


def run(body):
    helper = piece(r"^const iconWaits = .*?^function redrawIconCharts.*?^}\n")
    script = HARNESS + helper + piece(r"^function nodePoints.*?^}\n") + body
    return json.loads(subprocess.check_output([shutil.which("node"), "-e", script]))


ONCE = {"update": [["none"]], "draw": []}


@unittest.skipUnless(shutil.which("node"), "Node required")
class ChartIconRedraws(unittest.TestCase):
    def test_one_listener_per_image_and_one_update_per_chart_per_frame(self):
        out = run(r"""
let a, b, gone;
// Two datasets of one chart, a second chart, and one a newer render destroys; all built after nodePoints.
const nodes = floors();
nodePoints(nodes, () => a, () => true); nodePoints(nodes, () => a, () => true);
nodePoints(nodes, () => b, () => true); nodePoints(nodes, () => gone, () => true);
a = chart(); b = chart(); gone = chart(); gone.canvas = null;
const first = { images: images.length, load: listeners(images, "load") };
settle();
const one = JSON.parse(JSON.stringify([a.calls, b.calls, gone.calls]));
const next = floors();
nodePoints(next, () => a, () => true); nodePoints(next, () => b, () => true);
settle();
report({ first, one, two: [a.calls, b.calls] });
""")
        self.assertEqual(out["first"], {"images": 8, "load": 8})
        self.assertEqual(out["one"], [ONCE, ONCE, {"update": [], "draw": []}])
        twice = {"update": [["none"], ["none"]], "draw": []}
        self.assertEqual(out["two"], [twice, twice])

    def test_a_throwing_chart_or_getter_does_not_stop_the_others(self):
        out = run(r"""
const bad = chart(true), good = chart();
const go = () => {
  const nodes = floors();
  nodePoints(nodes, () => { throw new Error("broken getter"); }, () => true);
  nodePoints(nodes, () => bad, () => true);
  nodePoints(nodes, () => good, () => true);
  settle();
};
go(); go();
report({ good: good.calls.update.length, bad: bad.calls.update.length, errors });
""")
        self.assertEqual((out["good"], out["bad"]), (2, 2))
        self.assertEqual(out["errors"], ["broken getter", "broken chart"] * 2)

    def test_a_failed_image_redraws_nothing(self):
        out = run(r"""
const a = chart();
nodePoints(floors(), () => a, () => true);
const imgs = [...images];
const error = listeners(imgs, "error");
settle("error");
report({ error, kept: imgs.filter(img => iconWaits.has(img)).length, calls: a.calls });
""")
        self.assertEqual(out, {"error": 8, "kept": 0, "calls": {"update": [], "draw": []}})

    def test_load_and_error_empty_the_map_the_other_listener_holds(self):
        out = run(r"""
const left = ["load", "error"].map(type => {
  const img = new Image();
  redrawOnLoad(img, chart());
  const waiting = iconWaits.get(img), before = waiting.size;
  img.fire(type);
  const other = type === "load" ? "error" : "load";
  return [before, waiting.size, listeners([img], other)];
});
report(left);
""")
        # [charts waiting before, after, listeners of the other kind still attached]
        self.assertEqual(out, [[1, 0, 1], [1, 0, 1]])

    def test_a_chart_passed_as_itself_is_drawn(self):
        # The deck and relic marks' path (makeMarkPlugin).
        out = run(r"""
const c = chart(), img = new Image();
redrawOnLoad(img, c); redrawOnLoad(img, c);
settle();
report(c.calls);
""")
        self.assertEqual(out, {"update": [], "draw": [["none"]]})
        self.assertIn("redrawOnLoad(img, chart);", SRC)


if __name__ == "__main__":
    unittest.main()
