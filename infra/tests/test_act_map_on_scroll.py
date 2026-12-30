"""The run page's Act maps draw each map only as its card nears the screen (js/run-detail.js renderDetailMaps).

    infra\\.venv\\Scripts\\python.exe -m unittest tests.test_act_map_on_scroll   (from infra/)
"""
import json
import re
import shutil
import subprocess
import sys
import unittest
from pathlib import Path

sys.path[:0] = [str(Path(__file__).resolve().parent)]
from test_act_map_elements import cut  # noqa: E402

NODE = shutil.which("node")

# A box whose innerHTML is parsed just far enough: one card per <section class="act-map">, its body's
# innerHTML settable. actMapSvg is stubbed, and every call to it is recorded.
HARNESS = """
const drawnCalls = [], overlays = [], observers = [], reported = [], handlers = {}, broken = new Set(), presses = [];
const card = html => {
  const body = { innerHTML: html.match(/<div class="act-map-body">(.*?)<\\/div><\\/section>/)[1], writes: 0 };
  const proxy = { set(t, k, v) { if (k === "innerHTML") t.writes++; t[k] = v; return true; } };
  const listeners = {};
  const bodyProxy = new Proxy(body, proxy);
  return { body, listeners,
    addEventListener: (type, fn) => listeners[type] = fn,
    querySelector: sel => sel === ".act-map-body" ? bodyProxy : sel === ".act-map-head" ? { innerHTML: "head" } : null };
};
const box = { cards: [], html: "",
  set innerHTML(v) { this.html = v; this.cards = (v.match(/<section class="act-map">.*?<\\/section>/g) || []).map(card); },
  get innerHTML() { return this.html; },
  querySelectorAll() { return this.cards; } };
class FakeObserver {
  constructor(cb, options) { this.cb = cb; this.options = options; this.watched = new Set(); this.off = false; observers.push(this); }
  observe(el) { this.watched.add(el); }
  unobserve(el) { this.watched.delete(el); }
  disconnect() { this.off = true; this.watched.clear(); }
  fire(el, isIntersecting = true) { this.cb([{ target: el, isIntersecting }]); }
  batch(els) { this.cb(els.map(target => ({ target, isIntersecting: true }))); }
}
const window = { IntersectionObserver: FakeObserver, reportError: err => reported.push(err.message),
  addEventListener: (type, fn) => handlers[type] = fn };
const IntersectionObserver = FakeObserver;
const document = {
  getElementById: () => box,
  querySelectorAll: sel => sel === "#detail-maps .act-map" ? box.cards : [],
  createElement: () => ({ addEventListener() {}, remove() {}, set innerHTML(v) { this.html = v; }, get innerHTML() { return this.html; } }),
  addEventListener: (type, fn) => { if (type === "pointerdown") presses.push(fn); }, removeEventListener() {}, body: { appendChild: el => overlays.push(el) },
};
const ACT_LABELS = {}, actName = () => "Hive", furCoatBadge = () => "", furCoatNodes = () => new Set();
const mapAsWalked = m => m, actRouteComparison = () => null;
const actMapSvg = m => {
  drawnCalls.push(m.tag);
  if (broken.has(m.tag)) throw new Error("bad " + m.tag);
  return `<svg>map ${m.tag}</svg>`;
};
const run = tag => ({ timeline: [], maps: [0, 1, 2].map(act => ({ act, tag: tag + act, path: [[0, 0]] })) });
const pictures = () => box.cards.map(c => c.body.innerHTML.includes(">map ") ? 1 : 0);
"""


PRINT = ('window.addEventListener("beforeprint"', r"^}\);")
# The part of fillRunCopy that empties the boxes for another run.
EMPTY = ("  if (!inPlace) {\n    // Nothing of the run before", r"^  }")
# tooltip.js's own note of how the last press began, which the map's click handler reads.
PRESS = ("let pressStartedInTip", r"^}, \{ capture: true, passive: true }\);")
TOOLTIP = (Path(__file__).resolve().parents[2] / "js" / "tooltip.js").read_text(encoding="utf-8")


def run_js(steps):
    press = re.search(rf"^{re.escape(PRESS[0])}.*?{PRESS[1]}", TOOLTIP, re.S | re.M)[0]
    code = HARNESS + "const TIP_BOXES = '.chart-tooltip';\n" + press + "\n" + "\n".join((
        cut("const ACT_MAP_SVG_OPEN", r";$"), cut("function renderDetailMaps(", r"^}"),
        cut("function dropMapObserver(", r"^}"), cut("function drawActMap(", r"^}"),
        cut("function tryDrawActMap(", r"^}"), cut("function openActMap(", r"^}"))) + steps
    out = subprocess.run([NODE, "-"], input=code, capture_output=True, text=True, encoding="utf-8", timeout=30)
    if out.returncode:
        raise AssertionError(out.stderr)
    return json.loads(out.stdout)


@unittest.skipUnless(NODE, "node is not installed")
class ActMapsOnScroll(unittest.TestCase):
    def test_nothing_is_drawn_until_a_card_nears_the_screen(self):
        got = run_js("""
renderDetailMaps(run("a"));
const after = { pictures: pictures(), calls: drawnCalls.slice(), empty: box.cards.map(c => c.body.innerHTML),
  watched: observers[0].watched.size, margin: observers[0].options.rootMargin };
observers[0].fire(box.cards[1], false);
const far = drawnCalls.length;
observers[0].fire(box.cards[1]);
observers[0].fire(box.cards[1]);
console.log(JSON.stringify({ after, far, pictures: pictures(), calls: drawnCalls,
  writes: box.cards.map(c => c.body.writes), watched: observers[0].watched.size }));
""")
        self.assertEqual(got["after"]["pictures"], [0, 0, 0])
        self.assertEqual(got["after"]["calls"], [])
        for empty in got["after"]["empty"]:
            self.assertRegex(empty, r'^<svg viewBox="-763.5 -2139 1527 3210" role="img" aria-label="[^"]+"></svg>$')
        self.assertEqual((got["after"]["watched"], got["after"]["margin"]), (3, "1000px 0px"))
        self.assertEqual(got["far"], 0)
        self.assertEqual(got["pictures"], [0, 1, 0])
        self.assertEqual(got["calls"], ["a1"])
        self.assertEqual(got["writes"], [0, 1, 0])
        self.assertEqual(got["watched"], 2)

    def test_a_new_render_drops_the_old_observer(self):
        """A late callback from the old observer can only draw into the card it was watching, which has left
        the page: nothing of the old run, and nothing early of the new one, lands in the live cards."""
        got = run_js("""
renderDetailMaps(run("a"));
const old = observers[0], stale = box.cards[0];
box.innerHTML = "";   // fillRunCopy empties the box for another run
renderDetailMaps(run("b"));
old.fire(stale);
console.log(JSON.stringify({ off: old.off, pictures: pictures(), watched: observers[1].watched.size,
  calls: drawnCalls, live: box.cards.map(c => c.body.innerHTML).join(""), stale: stale.body.innerHTML }));
""")
        self.assertTrue(got["off"])
        self.assertEqual(got["pictures"], [0, 0, 0])
        self.assertEqual(got["watched"], 3)
        self.assertNotIn("map a0", got["live"])
        self.assertEqual(got["calls"], ["a0"])
        self.assertIn("map a0", got["stale"])

    def test_a_map_that_throws_does_not_stop_the_others_and_is_tried_again(self):
        got = run_js("""
broken.add("a0");
renderDetailMaps(run("a"));
observers[0].batch(box.cards);
const after = { pictures: pictures(), reported: reported.slice(), pending: typeof box.cards[0].drawMap,
  watched: observers[0].watched.size };
const click = () => box.cards[0].listeners.click({ target: { closest: () => null } });
let thrown = "";
try { click(); } catch (e) { thrown = e.message; }
const failed = { thrown, overlays: overlays.length };
broken.clear();
click();
console.log(JSON.stringify({ after, failed, pictures: pictures(), large: overlays.map(o => o.innerHTML),
  calls: drawnCalls }));
""")
        self.assertEqual(got["after"], {"pictures": [0, 1, 1], "reported": ["bad a0"], "pending": "function",
                                        "watched": 0})
        self.assertEqual(got["failed"], {"thrown": "bad a0", "overlays": 0})
        self.assertEqual(got["pictures"], [1, 1, 1])
        self.assertEqual(len(got["large"]), 1)
        self.assertIn("<svg>map a0</svg>", got["large"][0])
        self.assertEqual(got["calls"], ["a0", "a1", "a2", "a0", "a0"])

    def test_a_throw_does_not_stop_the_maps_drawn_at_once(self):
        got = run_js("""
window.IntersectionObserver = undefined;
broken.add("a0");
renderDetailMaps(run("a"));
console.log(JSON.stringify({ pictures: pictures(), reported }));
""")
        self.assertEqual(got, {"pictures": [0, 1, 1], "reported": ["bad a0"]})

    def test_printing_draws_every_pending_map(self):
        # The queue's maps step runs inside drawRunThrough, so the pictures must come after it.
        got = run_js("const drawRunThrough = () => renderDetailMaps(run('a'));\n" + cut(*PRINT) + """
handlers.beforeprint();
console.log(JSON.stringify({ pictures: pictures(), calls: drawnCalls }));
""")
        self.assertEqual(got, {"pictures": [1, 1, 1], "calls": ["a0", "a1", "a2"]})

    def test_emptying_the_boxes_for_another_run_drops_the_observer(self):
        got = run_js("""
renderDetailMaps(run("a"));
const inPlace = false, steps = [{ ids: ["detail-maps"] }, { ids: [] }], chartsBox = {};
const runSectionsPresent = () => ({}), noMapsOrCharts = () => false, markDetailNavEdges = () => {};
const detailSectionNav = { querySelectorAll: () => [] };
""" + cut(*EMPTY) + """
console.log(JSON.stringify({ off: observers[0].off, held: box.mapObserver }));
""")
        self.assertEqual(got, {"off": True, "held": None})

    def test_no_maps_drops_the_old_observer(self):
        got = run_js("""
renderDetailMaps(run("a"));
renderDetailMaps({ maps: [] });
console.log(JSON.stringify({ off: observers[0].off, count: observers.length }));
""")
        self.assertEqual(got, {"off": True, "count": 1})

    def test_a_redraw_in_place_draws_the_drawn_positions_at_once(self):
        got = run_js("""
renderDetailMaps(run("a"));
observers[0].fire(box.cards[0]);
observers[0].fire(box.cards[2]);
renderDetailMaps(run("p"));
console.log(JSON.stringify({ pictures: pictures(), calls: drawnCalls, watched: observers[1].watched.size }));
""")
        self.assertEqual(got["pictures"], [1, 0, 1])
        self.assertEqual(got["calls"], ["a0", "a2", "p0", "p2"])
        self.assertEqual(got["watched"], 1)

    def test_opening_a_card_large_draws_it_first(self):
        got = run_js("""
renderDetailMaps(run("a"));
box.cards[2].listeners.click({ target: { closest: () => null } });
observers[0].fire(box.cards[2]);
console.log(JSON.stringify({ large: overlays[0].innerHTML, pictures: pictures(), calls: drawnCalls }));
""")
        self.assertIn("<svg>map a2</svg>", got["large"])
        self.assertEqual(got["pictures"], [0, 0, 1])
        self.assertEqual(got["calls"], ["a2"])

    def test_a_finger_on_a_fight_does_not_open_the_map_large(self):
        """The click carries no pointerType that says touch (WebKit), so only the press before it can."""
        got = run_js("""
renderDetailMaps(run("a"));
const at = tip => ({ closest: sel => tip && sel === "[data-encounter-tip]" ? {} : null });
const tap = (press, tip, click = {}) => {
  const before = overlays.length;
  if (press) presses.forEach(fn => fn({ pointerType: press, target: at(tip) }));
  box.cards[0].listeners.click({ ...click, target: at(tip) });
  return overlays.length - before;
};
console.log(JSON.stringify({
  finger: tap("touch", true), webkit: tap("touch", true, { pointerType: "mouse" }), pen: tap("pen", true),
  mouse: tap("mouse", true, { pointerType: "mouse" }), elsewhere: tap("touch", false),
  keyboard: (tap("touch", true), tap(null, false)) }));
""")
        self.assertEqual(got, {"finger": 0, "webkit": 0, "pen": 0, "mouse": 1, "elsewhere": 1, "keyboard": 1})

    def test_without_an_observer_all_are_drawn(self):
        got = run_js("""
window.IntersectionObserver = undefined;
renderDetailMaps(run("a"));
console.log(JSON.stringify({ pictures: pictures(), observers: observers.length }));
""")
        self.assertEqual(got, {"pictures": [1, 1, 1], "observers": 0})


if __name__ == "__main__":
    unittest.main()
