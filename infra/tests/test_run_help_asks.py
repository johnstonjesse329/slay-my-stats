"""Ask counting in js/run-help.js and js/charts.js: one classifier (helpState) behind the header, the Overview chart and
its tooltip, run in node.

    infra\\.venv\\Scripts\\python.exe -m unittest tests.test_run_help_asks   (from infra/)
"""
import json
import re
import shutil
import subprocess
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
NODE = shutil.which("node")
FIXTURE = json.loads((Path(__file__).parent / "fixtures" / "help_asks_run.json").read_text(encoding="utf-8"))["help"]

HARNESS = r"""
const fs = require("fs"), vm = require("vm");
const ctx = { console, MAP_TYPE_NAMES: { Monster: "Fight" }, DATA: {}, document: {},
  escapeHtml: s => String(s).replace(/</g, "&lt;"), fmtCardLabel: id => id.replace(/^CARD\./, ""), fmtRelicLabel: id => id,
  titleCaseId: id => String(id), cardPopAttrs: () => "", nodeIconHtml: k => `<icon:${k}>`, keepBarsHtml: () => "", fmtInt: n => Number(n).toLocaleString(), isPhone: () => false };
vm.createContext(ctx);
const [helpJs, chartsJs] = process.argv.slice(1);
const asks = /^const helpAsks = .*;$/m.exec(fs.readFileSync(chartsJs, "utf8"))[0];
vm.runInContext(fs.readFileSync(helpJs, "utf8") + "\n" + asks + "\nthis.o = { helpFloorTags, helpTipHtml, helpState, helpDedupe, helpAsks, helpDotText, helpPanelHtml, helpFloorHtml, helpDrawn, helpSummaryRows };", ctx);
const o = ctx.o, input = JSON.parse(fs.readFileSync(0, "utf8")), run = input.run;
const entries = o.helpDrawn(run);
const out = {
  states: (run.help || []).map(o.helpState),
  deduped: o.helpDedupe(run.help).length,
  counts: o.helpAsks(run),
  summary: o.helpSummaryRows(entries),
  panel: o.helpPanelHtml(run),
  dot: o.helpDotText(12, o.helpAsks(run)),
  tags: Object.fromEntries((input.nodes || []).map(f => [f, o.helpFloorTags(run, { floor: f })])),
  tips: Object.fromEntries((input.nodes || []).map(f => [f, o.helpTipHtml(run, { floor: f })])),
  floors: Object.fromEntries([...new Set(entries.map(e => e.floor))].map(f => [f, o.helpFloorHtml(run, f, entries.filter(e => e.floor === f))])),
};
console.log(JSON.stringify(out));
"""


def run_js(help_entries, nodes=(), **extra):
    out = subprocess.run([NODE, "-e", HARNESS, str(REPO / "js" / "run-help.js"), str(REPO / "js" / "charts.js")],
                         input=json.dumps({"run": dict({"help": help_entries}, **extra), "nodes": list(nodes)}),
                         capture_output=True, text=True, encoding="utf-8", check=True)
    return json.loads(out.stdout)


def rows(r):
    return [[x["label"], x["count"], x["followed"]] for x in r["summary"]]


def pick(floor=3, **kw):
    return dict({"kind": "map_pick", "floor": floor, "options": ["1_1", "2_1"], "call": {"src": "bot", "pick": 0}, "taken": "1_1",
                 "followedCall": True}, **kw)


@unittest.skipUnless(NODE, "node is not installed")
class HelpAsks(unittest.TestCase):
    def test_map_pick_is_told_by_clicks(self):
        r = run_js([pick(asked=True), pick(asked=True, clicks=0), pick(asked=False, clicks=2), pick(asked=True, clicks=1)])
        self.assertEqual(r["states"], ["unknown", "notAsked", "asked", "asked"])

    def test_other_kinds_are_unchanged(self):
        card = {"kind": "card", "floor": 2, "options": [{"id": "CARD.A"}, {"id": "CARD.B"}], "taken": ["CARD.A"]}
        r = run_js([dict(card, asked=True), dict(card, asked=False), dict(card), {"kind": "map", "floor": 4, "options": [[1, 1]]},
                    {"kind": "rest", "floor": 5, "asked": False}])
        self.assertEqual(r["states"], ["asked", "notAsked", "asked", "asked", "notAsked"])

    def test_legacy_map_on_a_clicked_map_pick_floor_counts_once(self):
        legacy = {"kind": "map", "floor": 3, "options": [[1, 1], [2, 1]]}
        self.assertEqual(run_js([legacy, pick(clicks=2)])["counts"], {"asked": 1, "notAsked": 0, "unknown": 0})
        # no clicks, no dedupe: both stay (the map_pick is unknown, the legacy entry asked)
        self.assertEqual(run_js([legacy, pick()])["counts"], {"asked": 1, "notAsked": 0, "unknown": 1})
        self.assertEqual(run_js([dict(legacy, floor=9), pick(clicks=2)])["counts"]["asked"], 2)  # another floor

    def test_skip_pill_when_taken_skip_is_not_an_option(self):
        floor33 = FIXTURE[3]
        html = run_js([floor33])["floors"]["33"]
        body = html.split('class="run-help-floor-body"')[1]
        self.assertRegex(body, r'run-help-opt-none run-help-opt-taken">Skip<')
        self.assertEqual(len(re.findall(r'class="run-help-opt ', body)), 4)  # three cards and Skip

    def test_header_counts_unknown_apart(self):
        r = run_js(FIXTURE)
        self.assertEqual(r["counts"], {"asked": 1, "notAsked": 1, "unknown": 1})
        self.assertEqual(rows(r), [["Asked", 1, "1 of 1"], ["Not asked", 1, "0 of 1"],
                                   ["Not recorded", 1, "–"], ["Total", 3, "–"]])
        self.assertIn('<tr><th scope="row">Not asked</th><td>1</td><td>0 of 1</td></tr>', r["panel"])
        self.assertIn('<summary><h2>Suggestions <span class="deck-group-count">1 asked</span></h2></summary>', r["panel"])

    def test_header_string_without_unknown_or_unasked(self):
        entries = [pick(floor=f, clicks=1, followedCall=f % 2 == 0) for f in range(2, 8)]
        self.assertEqual(rows(run_js(entries)), [["Asked", 6, "3 of 6"], ["Not asked", 0, "–"], ["Not recorded", 0, "–"], ["Total", 6, "–"]])
        r = run_js(entries + [pick(floor=f) for f in range(10, 14)])
        self.assertEqual(rows(r), [["Asked", 6, "3 of 6"], ["Not asked", 0, "–"], ["Not recorded", 4, "–"], ["Total", 10, "–"]])

    def test_summary_table_sums_zero_asked_unknown_and_not_asked(self):
        unknown = [pick(floor=f) for f in range(2, 10)]  # 8 map_picks with no click count
        unasked = [pick(floor=f, clicks=0, followedCall=f < 22) for f in range(12, 30)]  # 18, 10 matched
        r = run_js(unknown + unasked)
        self.assertEqual(rows(r), [["Asked", 0, "–"], ["Not asked", 18, "10 of 18"],
                                   ["Not recorded", 8, "–"], ["Total", 26, "–"]])
        self.assertIn('<tr class="run-help-sum-total"><th scope="row">Total</th><td>26</td>', r["panel"])

    def test_every_entry_lands_in_exactly_one_row_and_numerators_stay_under_denominators(self):
        mixed = [pick(floor=2, clicks=3), pick(floor=3, clicks=0), pick(floor=4), pick(floor=5, clicks=1, followedCall=False),
                 {"kind": "card", "floor": 6, "asked": True, "options": [{"id": "A"}, {"id": "B"}], "call": {"src": "bot", "pick": 0}, "taken": ["A"], "followedCall": True},
                 {"kind": "card", "floor": 7, "asked": False, "options": [{"id": "A"}, {"id": "B"}], "call": {"src": "bot", "pick": 0}, "taken": ["B"], "followedCall": False},
                 {"kind": "map", "floor": 2, "asked": True, "options": ["1_1", "2_1"], "taken": "1_1"}]  # legacy twin of floor 2's click
        r = run_js(mixed)
        c = r["counts"]
        self.assertEqual(c, {"asked": 3, "notAsked": 2, "unknown": 1})  # the legacy map on floor 2 counts once
        self.assertEqual([x["count"] for x in r["summary"]], [3, 2, 1, 6])
        self.assertEqual(r["summary"][3]["count"], sum(c.values()))
        for x in r["summary"][:2]:
            m = re.fullmatch(r"(\d+) of (\d+)", x["followed"])
            self.assertTrue(m and int(m[1]) <= int(m[2]) <= x["count"], x)

    def test_all_silent_run_shows_a_dash_for_asked_not_zero_of_zero(self):
        r = run_js([pick(floor=f, clicks=0) for f in range(2, 5)])
        self.assertEqual(rows(r)[0], ["Asked", 0, "–"])
        self.assertNotIn("0 of 0", r["panel"])
        self.assertIn('<span class="deck-group-count">0 asked</span>', r["panel"])

    def test_unknown_row_reads_not_recorded_and_is_not_judged(self):
        html = run_js([pick(asked=True)])["floors"]["4"]  # shown on the next floor
        self.assertIn('title="Not recorded"', html)
        self.assertNotIn("Followed", html)
        self.assertNotIn("Went another way", html)
        self.assertNotIn("suggested", html)
        self.assertIn('<span class="run-help-none">Not recorded</span>', html)
        wrong = pick(floor=5, followedCall=False)  # taken another way, but unknown: still no verdict, in the closed line too
        self.assertNotIn("suggested", run_js([wrong])["floors"]["6"])
        self.assertIn("run-help-unasked", html)

    def test_header_chart_and_tooltip_agree_on_one_mixed_run(self):
        entries = [pick(floor=f, clicks=1) for f in range(2, 13)] + [pick(floor=f) for f in range(14, 18)]  # 11 asked, 4 unknown
        r = run_js(entries)
        self.assertEqual(rows(r), [["Asked", 11, "11 of 11"], ["Not asked", 0, "–"], ["Not recorded", 4, "–"], ["Total", 15, "–"]])
        self.assertEqual(r["counts"], {"asked": 11, "notAsked": 0, "unknown": 4})
        self.assertEqual(r["dot"], "Run 12: 11 asked · 4 screens not recorded")
        self.assertEqual(r["summary"][0]["count"], r["counts"]["asked"])

    def test_chart_and_header_use_one_filter_for_no_choice_and_reward_entries(self):
        no_choice = pick(floor=20, clicks=1, options=["1_1"])  # a src call on a one-option screen: no decision
        reward = {"kind": "reward", "floor": 21, "options": ["CARD.A", "POTION.B"], "asked": True, "taken": ["CARD.A"],
                  "call": {"src": "bot", "pick": 0}, "followedCall": True}  # a solo reward screen: a pickup order
        entries = [pick(floor=2, clicks=1), pick(floor=3), no_choice, reward]
        r = run_js(entries)
        self.assertEqual(r["counts"], {"asked": 1, "notAsked": 0, "unknown": 1})
        self.assertEqual(rows(r), [["Asked", 1, "1 of 1"], ["Not asked", 0, "–"], ["Not recorded", 1, "–"], ["Total", 2, "–"]])
        self.assertEqual(r["dot"], "Run 12: 1 asked · 1 screen not recorded")
        # in a multiplayer run the reward screen is a decision and both sides count it
        mp = run_js(entries, mp=True)
        self.assertEqual(mp["counts"]["asked"], 2)
        self.assertEqual(mp["summary"][0]["count"], 2)

    def test_unknown_map_pick_is_no_timeline_verdict(self):
        unknown, asked = pick(floor=3), pick(floor=5, clicks=1)
        r = run_js([unknown, asked], nodes=[3, 5])
        self.assertEqual(r["tags"]["3"], "")
        self.assertEqual(r["tips"]["3"], "")
        self.assertIn("Followed", r["tips"]["5"])
        self.assertIn("node-help", r["tags"]["5"])

    def test_chart_leaves_a_not_recorded_run_out_of_the_average(self):
        src = (REPO / "js" / "charts.js").read_text(encoding="utf-8")
        self.assertIn("helpAskCounts(helpDrawn(run))", src)
        self.assertIn("counted.filter((run, j) => !counts[j].unknown)", src)
        self.assertIn("for (let j = 2; j < sure.length; j++)", src)
        self.assertNotIn("e.asked !== false", src)
        self.assertNotIn("e.asked !== false", (REPO / "js" / "run-help.js").read_text(encoding="utf-8").split("function helpState")[1].split("const helpAsked")[1])


if __name__ == "__main__":
    unittest.main()
