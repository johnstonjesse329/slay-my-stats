"""The Hall of Fame page's own code (placeHallOfFame, site/boot.js), run in node with a stand-in DOM."""
import json
import re
import shutil
import subprocess
import unittest
from pathlib import Path

BOOT = Path(__file__).resolve().parents[2] / "site" / "boot.js"
NODE = shutil.which("node")

STUBS = """
const make = tag => ({ tag, children: [], dataset: {},
  append(...c) { this.children.push(...c); }, replaceChildren(...c) { this.children = c; }, setAttribute() {} });
const document = { createElement: make };
const CHAR_FALLBACK_COLOR = "", whenLabel = () => "", fmtInt = String, titleCaseId = String, fmtCard = String;
const paintTablePager = () => {}, setupJumpBar = () => ({ markSection() {}, markEdges() {} });
const segmented = () => ({ group: make("div"), mark() {} });
const fetchCatalog = async () => ({ ok: true, json: async () => ({}) });
"""


@unittest.skipUnless(NODE, "node is not installed")
class AscensionCells(unittest.TestCase):
    def test_a_dread_run_shows_the_gem_where_others_show_their_ascension(self):
        src = BOOT.read_text(encoding="utf-8")
        el = re.search(r"^  function el\(.*?^  }$", src, re.S | re.M)[0]
        page = re.search(r'^  // "flawless" is not a record table.*?^  async function placeHallOfFame.*?^  }$',
                         src, re.S | re.M)[0]
        rows = [{"slug": "s", "name": "n", "ts": ts, "asc": 10, "n": 1, **extra}
                for ts, extra in ((1, {"mode": "dread"}), (2, {}))]
        doc = {"feats": {"deck_big": rows}, "flawless": rows}
        code = STUBS + el + "\n" + page + f"""
const fetch = async () => ({{ ok: true, json: async () => ({json.dumps(doc)}) }});
const found = [];
const walk = node => {{
  if (node.className === "showcase-asc") found.push(node.children.map(c => typeof c === "string" ? c
    : [c.tag, c.className, c.src, c.alt, c.title]));
  else if (node.children) node.children.forEach(walk);
}};
const host = make("div");
placeHallOfFame(host).then(() => {{ walk(host); console.log(JSON.stringify(found)); }});
"""
        out = subprocess.run([NODE, "-"], input=code, capture_output=True, text=True, encoding="utf-8", timeout=30)
        self.assertEqual(out.returncode, 0, out.stderr)
        gem = [["img", "detail-run-dread", "/ui_icons/dread.png", "Dread", "Dread"]]
        # The record table (deck_big), then the flawless table.
        self.assertEqual(json.loads(out.stdout), [gem, ["A10"], gem, ["A10"]])


if __name__ == "__main__":
    unittest.main()
