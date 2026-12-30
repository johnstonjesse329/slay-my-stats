"""Relics merely obtained are counted apart from relics chosen: run.py marks a row "granted" (obtained, no recorded
choice) or "void" (no choice to be had), and handler.py's site totals and the Relics page's own-run figures must
read those rows the same way.

Run with: infra/.venv/Scripts/python -m unittest tools.test_relic_split  (from the repo root)
"""
import json
import shutil
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "infra" / "lambda" / "ingest"), str(ROOT / "tools")]
import handler  # noqa: E402

NODE = shutil.which("node")


def row(floor, type_, picked, enc="E", **flags):
    return {"floor": floor, "type": type_, "enc": enc, "picked": picked, **flags}


def a_run(won, **relics):
    return {"char": "IRONCLAD", "won": won, "mins": 9, "ts": 1, "seed": "S",
            "relicsOffered": {f"RELIC.{k}": v for k, v in relics.items()}}


RUNS = [
    a_run(True,
          ELITE=[row(5, "elite", True, granted=True)],
          BOUGHT=[row(8, "shop", True)],
          SHELF=[row(8, "shop", False)],
          POOR=[row(8, "shop", False, void="gold")],
          PARASOL=[row(20, "shop", True, granted=True)],     # Lord's Parasol / Blitz: handed over at a shop
          LOST=[row(12, "treasure", False, void="vote")],
          PARTIAL=[row(17, "ancient", True, enc="EVENT.PAEL")]),
    a_run(False,
          ELITE=[row(5, "elite", True, granted=True)],
          BOUGHT=[row(8, "shop", False)],
          SHELF=[row(8, "shop", True), row(30, "shop", False, void="gold")],
          LOST=[row(12, "treasure", True)]),
    a_run(True, BOUGHT=[row(8, "shop", True)], PARASOL=[row(3, "monster", False)]),
]


def relics(total):
    return total["solo"]["picks"]["IRONCLAD"]["relics"]


class TotalsTests(unittest.TestCase):
    """[obtained, wins, bought, wins bought, offers, wins skipped, granted, wins granted, shop offers,
    wins of shop offers not bought]"""

    def test_granted_void_shop_and_parasol_rows(self):
        got = relics(handler.tally(RUNS, "a"))
        self.assertEqual(got["RELIC.ELITE"], [2, 1, 0, 0, 0, 0, 2, 1, 0, 0])
        self.assertEqual(got["RELIC.BOUGHT"], [2, 2, 2, 2, 3, 0, 0, 0, 3, 0])
        self.assertEqual(got["RELIC.SHELF"], [1, 0, 1, 0, 2, 1, 0, 0, 2, 1])
        self.assertNotIn("RELIC.POOR", got)
        self.assertEqual(got["RELIC.PARASOL"], [1, 1, 0, 0, 1, 1, 1, 1, 0, 0])
        self.assertEqual(got["RELIC.LOST"], [1, 0, 0, 0, 1, 0, 0, 0, 0, 0])
        self.assertEqual(got["RELIC.PARTIAL"], [1, 1, 0, 0, 0, 0, 1, 1, 0, 0])

    def test_published_layout(self):
        stats = handler.empty_stats()
        self.assertEqual((stats["pickSlots"], stats["givenVersion"]), (7, 1))
        self.assertEqual((handler.PICK_SLOTS, handler.OFFERS_VERSION), (10, 6))

    def test_ten_slot_tallies_merge_onto_a_seven_slot_total_which_gains_no_given_version(self):
        old = {"pickSlots": 7, "solo": {"picks": {"IRONCLAD": {"relics": {"RELIC.ELITE": [3, 2, 0, 0, 1, 0, 1]}}}}}
        total = handler.merge_stats(old, handler.tally(RUNS, "a"))
        self.assertEqual(relics(total)["RELIC.ELITE"], [5, 3, 0, 0, 1, 0, 3, 1, 0, 0])
        self.assertNotIn("givenVersion", total)
        self.assertEqual(total["pickSlots"], 7)

    def test_a_seven_slot_tally_merges_onto_a_ten_slot_total(self):
        total = handler.tally(RUNS, "a")
        handler.merge_stats(total, {"solo": {"picks": {"IRONCLAD": {"relics": {"RELIC.ELITE": [1, 1, 0, 0, 0, 0, 1]}}}}})
        self.assertEqual(relics(total)["RELIC.ELITE"], [3, 2, 0, 0, 0, 0, 3, 1, 0, 0])

    def test_the_acts_file_carries_given_version_and_never_gains_it(self):
        total = handler.tally(RUNS, "a")
        self.assertEqual(handler.split_acts(total)["givenVersion"], 1)
        self.assertEqual(handler.empty_acts()["givenVersion"], 1)
        old = handler.empty_acts()
        del old["givenVersion"]
        handler.merge_acts(old, handler.split_acts(handler.tally(RUNS, "a")))
        self.assertNotIn("givenVersion", old)
        stats = handler.empty_stats()
        del stats["givenVersion"]
        self.assertNotIn("givenVersion", handler.split_acts(stats))

    def test_seed_file_marks_void_rows(self):
        r = handler.seed_entry(RUNS[0])["r"]
        self.assertEqual(r["RELIC.POOR"], [[8, "shop", "E", 0, 0, 1]])
        self.assertEqual(r["RELIC.SHELF"], [[8, "shop", "E", 0]])
        self.assertEqual(r["RELIC.ELITE"], [[5, "elite", "E", 1, 1]])


PAGE = r"""
const fs = require('fs'), vm = require('vm');
const read = f => fs.readFileSync(%r + '/' + f, 'utf8');
const cut = (src, from, to) => { const a = src.indexOf(from), b = src.indexOf(to, a); if (a < 0 || b < 0) throw new Error('marker ' + from); return src.slice(a, b); };
const input = JSON.parse(fs.readFileSync(0, 'utf8'));
const els = {};
const el = id => els[id] || (els[id] = { id, textContent: '', innerHTML: '', hidden: false, value: '', parentElement: {},
  classList: { add() {}, remove() {}, toggle() {} }, addEventListener() {}, insertBefore() {},
  querySelector: () => ({ innerHTML: '' }), querySelectorAll: () => [] });
const ctx = { console, document: { getElementById: el, createElement: () => ({}) },
  window: { matchMedia: () => ({ matches: false, addEventListener() {} }) }, PHONE_MQ: { matches: false }, isPhone: () => false,
  DATA: { relicData: {}, characters: ['IRONCLAD'], builds: [], ascensions: [], cardData: {}, cardChar: {} },
  sharedActiveChar: 'ALL', activeAct: () => 0, offerAct: () => 1, actPending: () => false,
  filterRuns: () => input.runs, fmtInt: String, fmtRelicLabel: id => id, fmtCharName: c => c,
  winPctNum: (w, n) => n ? Math.round(w / n * 100) : null, setEmptyClearSlot() {}, bindEnterSpace() {}, fadeMoreRight() {},
  relicImgSrc: () => '', thumbSrc: s => s, bindRelicTips() {} };
vm.createContext(ctx);
const load = src => vm.runInContext(src, ctx);
load(cut(read('js/data.js'), 'const countedRelicCache', '\nDATA.runsData.forEach(run => { if (run.relicsOffered)'));
load(cut(read('js/cards-page.js'), '// Both pick tables open sorted', '// ---- The Cards page itself').replace(/\b(let|const) /g, 'var '));
load(cut(read('js/cards-page.js'), 'function favTalliesYou', '// The public cohorts'));
load(cut(read('js/cards-page.js'), 'function siteTotalsGiven', '// The public cohorts'));
load('var FAV_MIN_SHARE = 0.10, favBuyCounts = () => true;');
load(cut(read('js/cards-page.js'), 'function favPicksFor', '// One item: picture'));
load(cut(read('js/cards-page.js'), 'function favMetricFigures', "// One character's row"));
load('var siteStatsForFavs; const favActScale = t => t; const favTalliesAll = () => ({ picks: input.totals, runs: {} });');
load(read('js/relics-page.js').replace(/\b(let|const) /g, 'var ').split('// The relic opens on hover')[0]);
ctx.bindRelicTips = () => {}; ctx.input = input;
const rows = () => {
  let html = [];
  ctx.fillTableProgressively = (tbody, list, one) => { html = list.map(one); };
  load('renderRelicsTable()');
  return Object.fromEntries(html.map(h => [h.match(/data-relic-id="([^"]+)"/)[1],
    [...h.matchAll(/<td class="relics-num[^"]*">(.*?)<\/td>/g)].map(m => m[1].replace(/<[^>]+>/g, ''))]));
};
const out = { agg: load('aggregateRelics()'), fav: load('favTalliesYou(0)').picks.IRONCLAD.relics };
ctx.siteStatsForFavs = { pickSlots: 7, givenVersion: 1 };
out.table = rows();
ctx.siteStatsForFavs = { pickSlots: 7 };
out.old = rows();
// An act picked: the acts file decides, not the main total.
ctx.siteStatsForFavs = { pickSlots: 7, givenVersion: 1 };
ctx.activeAct = () => 1;
let actsDoc = {};
ctx.actStatsFor = act => act ? actsDoc : null;
out.oldActs = rows();
actsDoc = { givenVersion: 1 };
out.newActs = rows();
ctx.activeAct = () => 0;
const picked = (given, q) => {
  const f = ctx.favPicksFor({ picks: { X: { relics: q } }, runs: { X: 1 }, given }, { kind: 'relics', test: () => true }, ['X']);
  return [f.picked && f.picked.id, f.picked && ctx.favMetricFigures('picked', f.picked), f.win && f.win.id, f.bought && f.bought.id];
};
const q = { elite: [9, 9, 0, 0, 0, 0, 9, 9], chosen: [4, 1, 1, 0, 6, 1, 2, 0] };
out.favs = [picked(true, q), picked(false, q)];
console.log(JSON.stringify(out));
""" % str(ROOT).replace("\\", "/")


@unittest.skipIf(NODE is None, "node is not installed")
class PageTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.totals = handler.tally(RUNS, "a")["solo"]["picks"]
        out = subprocess.run([NODE, "-e", PAGE], input=json.dumps({"runs": RUNS, "totals": cls.totals}),
                             capture_output=True, text=True, timeout=120, encoding="utf-8")
        if out.returncode:
            raise AssertionError(out.stderr)
        cls.page = json.loads(out.stdout)

    def test_own_runs_count_as_the_site_totals_do(self):
        want = self.totals["IRONCLAD"]["relics"]
        self.assertEqual(sorted(self.page["agg"]), sorted(want))
        for rid, q in want.items():
            b = self.page["agg"][rid]
            self.assertEqual([b["obtained"], b["wonObtained"], b["offered"], b["wonWhenSkipped"]],
                             [q[0], q[1], q[4], q[5]], rid)
            self.assertEqual([b["picked"], b["wonWhenPicked"], b["skipped"]],
                             [q[0] - q[6], q[1] - q[7], q[4] - (q[0] - q[6])], rid)
            f = self.page["fav"].get(rid, [0] * 8)
            self.assertEqual([f[i] for i in (0, 1, 2, 3, 6, 7)], [q[i] for i in (0, 1, 2, 3, 6, 7)], rid)

    def test_the_table_shows_the_same_figures_for_you_and_all_players(self):
        for rid, cells in self.page["table"].items():
            self.assertEqual(len(cells), 14, rid)
            self.assertEqual(cells[:7], cells[7:], rid)

    def test_never_a_choice_reads_dashes(self):
        self.assertEqual(self.page["table"]["RELIC.ELITE"][:7], ["—", "—", "—", "—", "—", "2", "50.0%"])

    def test_totals_without_given_version_dash_only_all_players_win_picked(self):
        for rid, cells in self.page["old"].items():
            want = list(self.page["table"][rid])
            want[9] = "—"
            self.assertEqual(cells, want, rid)
        self.assertEqual(self.page["old"]["RELIC.BOUGHT"][9], "—")
        self.assertEqual(self.page["table"]["RELIC.BOUGHT"][9], "100.0%")

    def test_an_act_filter_reads_given_version_from_the_acts_file(self):
        self.assertEqual(self.page["oldActs"], self.page["old"])
        self.assertEqual(self.page["newActs"], self.page["table"])

    def test_favourites(self):
        new, old = self.page["favs"]
        # Most picked counts choices (chosen: 2 of 4), best win % every relic obtained, most bought leaves granted out.
        self.assertEqual(new, ["chosen", [50, "2 picks"], "elite", "chosen"])
        self.assertEqual(old, ["chosen", [None, "2 picks"], "elite", "chosen"])


if __name__ == "__main__":
    unittest.main()
