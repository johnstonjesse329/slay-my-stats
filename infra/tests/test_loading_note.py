"""The "Loading runs" note (site/boot.js): its text changes after 8 s and it goes when loading ends."""
import json
import re
import shutil
import subprocess
import unittest
from pathlib import Path

NODE = shutil.which("node")
SRC = (Path(__file__).resolve().parents[2] / "site" / "boot.js").read_text(encoding="utf-8")

HARNESS = r"""
const { src, steps } = JSON.parse(require("fs").readFileSync(0, "utf8"));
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
