"""Dread as a difficulty label goes through the shared helper (dreadLabelHtml in js/data.js), so the
word and the gem stay reconciled everywhere and the gem never shifts the layout."""
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
JS = ROOT / "js"
SOURCES = sorted(JS.glob("*.js")) + [ROOT / "site" / "boot.js"]

# Every non-comment source line that mentions the word "Dread" must be listed here, each with its
# reason. A new line that renders a bare "Dread" label fails until it goes through dreadLabelHtml
# (or is added with a reason).
ALLOWED = [
    ("data.js", "const ascLabel = asc =>", "plain-text label (a <option>, a joined text summary, a chart tooltip)"),
    ("data.js", 'dreadLabelHtml = ', "the shared helper itself"),
    ("data.js", ": `Dread <img", "the shared helper itself (full variant)"),
    ("data.js", 'alt="Dread" data-tip="Dread"', "the shared helper itself (compact variant)"),
    ("charts.js", 'label === "Dread"', "chart axis: the gem is drawn on the canvas in place of the text"),
    ("charts.js", '"Dread" : asc', "chart axis data key"),
    ("charts.js", 'ctx[0].label === "Dread" ? "Dread"', "chart tooltip title (plain text)"),
    ("charts.js", 'indexOf("Dread")', "chart axis data key lookup"),
    ("render-helpers.js", "no runs yet", "hover tip text on the milestone gem"),
    ("render-helpers.js", "Dread · ${fmtRecord", "hover tip text on the milestone gem"),
    ("render-helpers.js", "Dread and runs without enough data are unrated", "chart caption prose"),
    ("run-detail.js", 'run-dread-tag">Dread</span>', "run mode pill: a pill with its own height, left as text"),
    ("update.js", 'dread: "Dread"', "MODE_LABELS data key, plain text for summaries"),
    ("boot.js", '["dread", "Dread"]', "Hall of Fame Game mode option data; drawn through withDreadGem"),
    ("boot.js", '"Longest Dread win streak"', "Hall of Fame streak title data; drawn through withDreadGem"),
    ("boot.js", 'label.split("Dread")', "withDreadGem: boot.js\'s gem label, where the bundle\'s helper is not loaded"),
    ("boot.js", "${before}Dread ", "withDreadGem: word then gem"),
    ("boot.js", 'dread: "Dread wins"', "sort option text is an <option>, cannot hold an image"),
    ("boot.js", 'alt: "Dread", title: "Dread"', "the gem alone names itself: a player card, a Hall of Fame ascension cell"),
    ("boot.js", "Dread <img", "players page tile label: word then gem"),
    ("boot.js", "with a Dread win", "Players tile caption: a plain sentence, the count and the word read together"),
]


WORD = re.compile(r"(?<![A-Za-z_])Dread(?![A-Za-z_])")   # the word, not an identifier like drawDreadGem


def code_lines(path):
    in_block = False
    for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        s = line.strip()
        if in_block:
            in_block = "*/" not in s
            continue
        if s.startswith("/*"):
            in_block = "*/" not in s
            continue
        if s.startswith("//"):
            continue
        yield n, line


class DreadIconLabels(unittest.TestCase):
    def test_no_bare_dread_label(self):
        bad = []
        for path in SOURCES:
            for n, line in code_lines(path):
                if not WORD.search(re.sub(r"\s//.*$", "", line)):
                    continue
                if not any(path.name == f and snip in line for f, snip, _ in ALLOWED):
                    bad.append(f"{path.name}:{n}: {line.strip()[:120]}")
        self.assertEqual(bad, [], "bare 'Dread' label: use dreadLabelHtml() or add an allow-list entry with a reason")

    def test_every_dread_img_reserves_its_size(self):
        bad = []
        for path in SOURCES:
            for n, line in code_lines(path):
                for m in re.finditer(r"<img[^>]*dread\.png[^>]*>", line):
                    if "width=" not in m.group(0) or "height=" not in m.group(0):
                        bad.append(f"{path.name}:{n}")
        self.assertEqual(bad, [])

    def test_helper_shapes(self):
        src = (JS / "data.js").read_text(encoding="utf-8")
        self.assertIn('`Dread <img class="${cls}" src="/ui_icons/dread.png" width="64" height="64" alt="">`', src)
        self.assertIn('alt="Dread" data-tip="Dread"', src)

    def test_places_use_the_right_variant(self):
        rh = (JS / "render-helpers.js").read_text(encoding="utf-8")
        self.assertIn('const dreadLabel = dreadLabelHtml("full", "detail-run-dread")', rh)
        self.assertIn("</b>${dreadLabel} ${modeName(mode)}`", rh)
        self.assertIn("</b>${dreadLabel} ${modeName(mode)} streak`", rh)
        self.assertIn('<span class="asc-current">${dreadLabelHtml("full", "detail-run-dread")}:</span>', rh)
        self.assertIn('groups.push([dreadLabelHtml("full", "detail-run-dread"), dr])', rh)
        self.assertIn('ascHtml(DREAD_ASC, "detail-run-dread", true)', rh)   # personal-bests column: compact
        self.assertIn('dreadLabelHtml("full")', (JS / "page-nav.js").read_text(encoding="utf-8"))

    def test_drafting_help_uses_icon(self):
        src = (JS / "charts.js").read_text(encoding="utf-8")
        self.assertIn("values.first.innerHTML = lastRise ? ascHtml(", src)
        self.assertIn('row("Highest ascension won", rise ? ascHtml(', src)


if __name__ == "__main__":
    unittest.main()
