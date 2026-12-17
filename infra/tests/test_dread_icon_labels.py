"""Dread used as a difficulty label is the gem icon (ascHtml), not the bare word."""
import unittest
from pathlib import Path

JS = Path(__file__).resolve().parents[2] / "js"


class DreadIconLabels(unittest.TestCase):
    def test_tracker_and_milestones_use_icon(self):
        src = (JS / "render-helpers.js").read_text(encoding="utf-8")
        self.assertIn('const dreadIcon = ascHtml(DREAD_ASC, "detail-run-dread", true)', src)
        self.assertIn("${dreadIcon} ${modeName(mode)} streak", src)
        self.assertNotIn("</b>Dread ${modeName", src)
        self.assertIn('groups.push([`Dread ${ascHtml(DREAD_ASC', src)
        self.assertNotIn('<span class="asc-current">Dread:</span>', src)

    def test_drafting_help_uses_icon(self):
        src = (JS / "charts.js").read_text(encoding="utf-8")
        self.assertIn("values.first.innerHTML = lastRise ? ascHtml(", src)
        self.assertIn('row("Highest ascension won", rise ? ascHtml(', src)


if __name__ == "__main__":
    unittest.main()
