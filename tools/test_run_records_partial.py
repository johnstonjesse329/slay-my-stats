r"""Run records on a run whose event log missed fights. Under node.

    infra\.venv\Scripts\python.exe -m unittest tools.test_run_records_partial

Loads js/run-records.js and keepFight from js/run-detail.js over a stub DOM and renders the box.
"""
import json
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
HARNESS = r"""
const fs = require("fs"), vm = require("vm");
const [records, detail] = process.argv.slice(1).map(f => fs.readFileSync(f, "utf8").replace(/\r\n/g, "\n"));
const keep = detail.match(/^const keepFight = .*$/m)[0];
const o = JSON.parse(fs.readFileSync(0, "utf8"));   // run, data
const host = { innerHTML: "" };
const sandbox = {
  DATA: o.data, document: { getElementById: id => id === "detail-records" ? host : {} },
  fmtInt: String, fmtCardLabel: String, escapeHtml: String,
  encLabel: e => e.enc, encounterTipAttrs: () => "",
};
vm.createContext(sandbox);
vm.runInContext(keep + "\n" + records, sandbox);
sandbox.run = o.run;
vm.runInContext("renderRunRecords(run)", sandbox);
process.stdout.write(JSON.stringify(host.innerHTML));
"""

NOTE = "Some fights weren't fully recorded, so these numbers may be too low."
FIGURES = {"overkillTotal": 7, "blockTotal": 40, "blockInTurn": {"n": 12, "turn": 2, "enc": "A"}}
TIMELINE = [{"floor": 1, "type": "monster", "turns": 3, "enc": "A"},
            {"floor": 2, "type": "rest"},
            {"floor": 3, "type": "elite", "turns": 4, "enc": "B_ELITE"}]
WHOLE = [{"floor": 2}, {"floor": 4}]


def render(records=FIGURES, measured=WHOLE, timeline=TIMELINE, data=None):
    run = {"ts": 1, "timeline": timeline}
    if records is not None:
        run.update(records=records, badges=[])
    if measured is not None:
        run["measured"] = measured
    out = subprocess.run(["node", "-e", HARNESS, str(ROOT / "js" / "run-records.js"), str(ROOT / "js" / "run-detail.js")],
                         input=json.dumps({"run": run, "data": data or {}}),
                         capture_output=True, text=True, encoding="utf-8", timeout=30)
    if out.returncode:
        raise AssertionError(out.stderr)
    return json.loads(out.stdout)


class Partial(unittest.TestCase):
    def assert_partial(self, html):
        self.assertIn(f'<p class="chart-caption">{NOTE}</p>', html)
        self.assertLess(html.index(NOTE), html.index("run-records-peaks\">"))
        for label in ("Largest recorded", "Overkill, recorded turns", "Block gained, recorded turns"):
            self.assertIn(label, html)
        self.assertNotIn("whole run", html)
        self.assertNotIn("Largest of the run", html)

    def assert_whole(self, html):
        self.assertNotIn("chart-caption", html)
        for label in ("Largest of the run", "Overkill, whole run", "Block gained, whole run"):
            self.assertIn(label, html)
        self.assertNotIn("recorded turns", html)

    def test_whole_run_is_unchanged(self):
        html = render()
        self.assert_whole(html)
        self.assertIn('<div>\n    <div class="run-records-peaks">', html)   # nothing put above the tiles
        self.assertEqual(html, render(measured=WHOLE + [{"floor": 9}]))

    def test_a_missing_fight(self):
        self.assert_partial(render(measured=[{"floor": 2}]))

    def test_no_measured_rows_but_figures(self):
        self.assert_partial(render(measured=None))
        self.assert_partial(render(measured=[]))

    def test_a_zero_is_a_figure(self):
        self.assert_partial(render(records={"overkillTotal": 0}, measured=[]))

    def test_no_figures_no_note(self):
        html = render(records={"overkillTotal": None, "blockTotal": None, "events": 5}, measured=[])
        self.assertNotIn(NOTE, html)
        self.assertIn("Overkill, whole run", html)

    def test_event_fight_missing_its_row(self):
        fight = {"floor": 5, "type": "unknown", "turns": 2, "enc": "EVENT.X"}
        self.assert_partial(render(timeline=TIMELINE + [fight]))
        self.assert_whole(render(timeline=TIMELINE + [fight], measured=WHOLE + [{"floor": 6}]))

    def test_local_preview_fallback_gets_no_note(self):
        data = {"runRecords": {"runs": {"1": {"records": FIGURES, "badges": []}}}}
        html = render(records=None, measured=[], data=data)
        self.assert_whole(html)


if __name__ == "__main__":
    unittest.main()
