"""The "Loading runs" note (site/boot.js): its text changes after 8 s without moving anything, and it goes
when loading ends. The layout test is skipped when Playwright or its browser is missing."""
import json
import re
import shutil
import subprocess
import unittest
from pathlib import Path

NODE = shutil.which("node")
REPO = Path(__file__).resolve().parents[2]
SRC = (REPO / "site" / "boot.js").read_text(encoding="utf-8")
CSS = (REPO / "dashboard.css").read_text(encoding="utf-8")
SIZES = ((1920, 1080), (1280, 720), (390, 844))

# The real el() and addLoadingNote, with the 8 s timer held until __later() is called.
MOUNT = r"""src => { new Function("setTimeout", src + "\naddLoadingNote();")(fn => { window.__later = fn; }); }"""

# Where the spinner's layout box (its rotation does not count) and the visible text start, and the note's size.
MEASURE = r"""() => {
  const note = document.getElementById("profile-loading-note"), [glyph, text] = note.children;
  const range = document.createRange();
  range.selectNodeContents(text.firstChild);
  const words = range.getBoundingClientRect(), box = note.getBoundingClientRect();
  return { text: text.textContent, spin: [box.x + glyph.offsetLeft, box.y + glyph.offsetTop],
    words: [words.x, words.y], heights: [box.height, text.offsetHeight],
    offCentre: (box.x + glyph.offsetLeft + text.getBoundingClientRect().right) / 2
      - document.documentElement.clientWidth / 2 };
}"""

HARNESS = r"""
const { src, steps } = JSON.parse(require("fs").readFileSync(0, "utf8"));
const window = {};
let note = null, timer = null, script = null;
const main = { prepend: n => { note = n; n.isConnected = true; } };
const el = (tag, props, children) => ({ ...props, children, setAttribute() {},
  remove() { this.isConnected = false; note = null; } });
const document = {
  getElementById: id => id === "main-content" ? main : id === "profile-loading-note" ? note : null,
  createElement: () => ({}), body: { appendChild: s => { script = s; } },
  documentElement: { classList: { remove() {} } }, querySelector: () => null,
};
const api = new Function("document", "el", "setTimeout", "clearTimeout",
  src + "\nreturn { addLoadingNote, releaseProfileLayout, loadAppScript };")(
  document, el, (fn, ms) => { timer = { fn, ms }; return timer; }, t => { if (t === timer) timer = null; });
let kept;
const seen = () => ({ text: kept.children[1].textContent, shown: !!note, wait: timer && timer.ms });
const out = steps.map(step => {
  if (step === "add") { api.addLoadingNote(); kept = note; }
  if (step === "wait") { const t = timer; timer = null; t.fn(); }
  if (step === "detach") kept.isConnected = false;
  if (step === "release") api.releaseProfileLayout();
  if (step === "app") api.loadAppScript();
  if (step === "onload") script.onload();
  if (step === "onerror") script.onerror();
  return seen();
});
console.log(JSON.stringify(out));
"""


def run(*steps):
    src = "".join(re.search(pattern, SRC, re.S | re.M)[0] for pattern in (
        r"^  let loadingNoteTimer;.*?(?=^  // A profile's band)",
        r"^  function releaseProfileLayout\(\).*?^  }\n",
        r"^  function loadAppScript\(\).*?^  }\n"))
    out = subprocess.run([NODE, "-e", HARNESS], input=json.dumps({"src": src, "steps": steps}),
                         capture_output=True, text=True, encoding="utf-8", check=True, timeout=30)
    return json.loads(out.stdout)


def mount(page):
    src = "".join(re.search(pattern, SRC, re.S | re.M)[0] for pattern in (
        r"^  function el\(.*?^  }\n",
        r"^  let loadingNoteTimer;.*?(?=^  function removeLoadingNote)"))
    page.set_content('<!DOCTYPE html><html class="profile-loading tabs-joined"><head><style>' + CSS
                     + '</style></head><body><main id="main-content"></main></body></html>')
    page.evaluate(MOUNT, src)


class LoadingNoteLayout(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            from playwright.sync_api import sync_playwright
        except ImportError as exc:
            raise unittest.SkipTest(f"no playwright: {exc}")
        cls.playwright = sync_playwright().start()
        cls.addClassCleanup(cls.playwright.stop)
        try:
            cls.browser = cls.playwright.chromium.launch()
        except Exception as exc:
            raise unittest.SkipTest(f"no chromium: {exc}")
        cls.addClassCleanup(cls.browser.close)

    def test_the_change_of_text_moves_nothing(self):
        for width, height in SIZES:
            with self.subTest(size=f"{width}x{height}"):
                page = self.browser.new_page(viewport={"width": width, "height": height})
                self.addCleanup(page.close)
                mount(page)
                before = page.evaluate(MEASURE)
                page.evaluate("() => window.__later()")
                after = page.evaluate(MEASURE)
                self.assertEqual((before["text"], after["text"]), ("Loading runs…", "Still loading runs…"))
                for part in ("spin", "words"):
                    moved = [round(b - a, 2) for a, b in zip(before[part], after[part])]
                    self.assertLess(max(map(abs, moved)), 0.5, f"{part} moved {moved} px")
                self.assertEqual(before["heights"], after["heights"])
                for seen in (before, after):
                    self.assertLessEqual(abs(seen["offCentre"]), 1, seen)


@unittest.skipUnless(NODE, "node is not installed")
class LoadingNote(unittest.TestCase):
    def test_the_text_changes_after_8_seconds(self):
        first, later = run("add", "wait")
        self.assertEqual(first, {"text": "Loading runs…", "shown": True, "wait": 8000})
        self.assertEqual(later["text"], "Still loading runs…")

    def test_every_way_out_removes_it_and_stops_the_timer(self):
        for way in (["release"], ["app", "onload"], ["app", "onerror"]):
            last = run("add", *way)[-1]
            self.assertEqual((last["shown"], last["wait"]), (False, None), way)

    def test_a_removed_note_is_not_written_to(self):
        self.assertEqual(run("add", "detach", "wait")[-1]["text"], "Loading runs…")


if __name__ == "__main__":
    unittest.main()
