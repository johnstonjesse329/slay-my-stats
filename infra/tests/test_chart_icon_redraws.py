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
const frames = [], images = [], calls = { a: 0, b: 0, gone: 0 };
const requestAnimationFrame = fn => frames.push(fn);
class Image {
  constructor() { this.complete = false; this.listeners = []; images.push(this); }
  addEventListener(type, fn) { this.listeners.push(fn); }
  load() { this.complete = true; this.listeners.splice(0).forEach(fn => fn()); }
}
const DATA = { nodeIcons: Object.fromEntries([...Array(8)].map((_, i) => ["k" + i, i + ".png"])) };
const isPhone = () => true, CHART_POINT_HOVER = 3, FIGHT_POINT = 20, nodePointImages = new Map();
const nodePointSize = () => 17, iconClip = () => false, nodeIconKey = n => n.key;
const chart = name => ({ canvas: {}, update() { calls[name]++; }, draw() { calls[name]++; } });
"""
RUN = r"""
const nodes = [...Array(50)].map((_, i) => ({ type: "event", key: "k" + i % 8 }));
let a, b, gone;
// Two datasets of one chart, a second chart, and one a newer render destroys; all built after nodePoints.
nodePoints(nodes, () => a, () => true); nodePoints(nodes, () => a, () => true);
nodePoints(nodes, () => b, () => true); nodePoints(nodes, () => gone, () => true);
a = chart("a"); b = chart("b"); gone = chart("gone"); gone.canvas = null;
const listeners = images.reduce((n, img) => n + img.listeners.length, 0);
images.forEach(img => img.load());
frames.splice(0).forEach(fn => fn());
console.log(JSON.stringify({ images: images.length, listeners, calls }));
"""


@unittest.skipUnless(shutil.which("node"), "Node required")
class ChartIconRedraws(unittest.TestCase):
    def test_one_listener_per_image_and_one_redraw_per_chart_per_frame(self):
        helper = piece(r"^const iconWaits = .*?^function redrawIconCharts.*?^}\n")
        script = HARNESS + helper + piece(r"^function nodePoints.*?^}\n") + RUN
        out = json.loads(subprocess.check_output([shutil.which("node"), "-e", script]))
        self.assertEqual(out, {"images": 8, "listeners": 8, "calls": {"a": 1, "b": 1, "gone": 0}})


if __name__ == "__main__":
    unittest.main()
