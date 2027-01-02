"""A picture the browser holds as broken never breaks a chart (js/charts.js safeDrawImage)."""
import json
import re
import shutil
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SRC = (ROOT / "js" / "charts.js").read_text(encoding="utf-8")
HELPER = r"^function safeDrawImage\(.*?^}\n"


def piece(pattern):
    found = re.search(pattern, SRC, re.S | re.M)
    return found[0] if found else ""


HARNESS = r"""
const DREAD_GEM = { naturalWidth: 20, naturalHeight: 20 };
let name = "InvalidStateError", draws = 0;
const ctx = { drawImage() { draws++; const e = new Error("drawImage failed"); e.name = name; throw e; } };
const chart = { ctx, data: { labels: ["0", "Dread"] }, scales: { x: { top: 0, getPixelForValue: i => i * 10 } } };
const attempt = fn => { try { fn(); return "ok"; } catch (e) { return e.name; } };
const both = () => [attempt(() => drawDreadGem(ctx, 10, 0, 18)), attempt(() => dreadGemTick.afterDraw(chart))];
"""


def run(body):
    script = (HARNESS + piece(HELPER) + piece(r"^function drawDreadGem\(.*?^}\n")
              + piece(r"^const dreadGemTick = .*?^};\n") + body)
    return json.loads(subprocess.check_output([shutil.which("node"), "-e", script]))


def raw_draws(root):
    """Files in js/ and site/ that call .drawImage( anywhere but inside the helper."""
    found = []
    for folder in ("js", "site"):
        for path in sorted((root / folder).rglob("*")):
            if path.suffix not in (".js", ".html"):
                continue
            text = path.read_text(encoding="utf-8")
            if path == root / "js" / "charts.js":
                text = re.sub(HELPER, "", text, flags=re.S | re.M)
            if re.search(r"\.drawImage\s*\(", text):
                found.append(path.relative_to(root).as_posix())
    return found


class SafeDrawImage(unittest.TestCase):
    @unittest.skipUnless(shutil.which("node"), "Node required")
    def test_a_broken_image_does_not_throw(self):
        out = run("console.log(JSON.stringify([both(), draws]));")
        self.assertEqual(out, [["ok", "ok"], 2])

    @unittest.skipUnless(shutil.which("node"), "Node required")
    def test_any_other_error_still_throws(self):
        out = run('name = "TypeError"; console.log(JSON.stringify(both()));')
        self.assertEqual(out, ["TypeError", "TypeError"])

    def test_every_draw_goes_through_the_helper(self):
        self.assertTrue(piece(HELPER))
        self.assertEqual(raw_draws(ROOT), [])


if __name__ == "__main__":
    unittest.main()
