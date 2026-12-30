r"""Card rewards and shop cards are counted apart: handler.py keeps the shop's share in slots 8 and 9, and the
Cards page reads each side from them for all players and from the run's rows for the player's own. Synthetic runs,
the shipped functions under node.

    infra\.venv\Scripts\python.exe -m unittest tools.test_shop_split
"""
import json
import shutil
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "infra" / "lambda" / "ingest"), str(ROOT / "tools")]
import handler  # noqa: E402

NODE = shutil.which("node")
TIMELINE = [{"act": 1, "type": "monster"}, {"act": 1, "type": "shop"}, {"act": 2, "type": "shop"}]


def row(floor, type_="shop", picked=False, **flags):
    return {"floor": floor, "type": type_, "enc": "E", "picked": picked, **flags}


def a_run(won, asc=5, **cards):
    return {"char": "IRONCLAD", "won": won, "asc": asc, "mins": 9, "ts": 1, "build": "v0.114.0", "timeline": TIMELINE,
            "cardsOffered": {f"CARD.{k}": v for k, v in cards.items()}}


RUNS = [
    a_run(True, A=[row(0, "monster", True), row(1, "shop", True), row(2)],
          B=[row(1, "shop", True, reward=True), row(1, void="gold")],
          G=[row(0, "monster", True, granted=True)]),
    a_run(False, A=[row(0, "monster"), row(1)], S=[row(2, "shop", True)]),
    a_run(True, asc=10, A=[row(0, "monster"), row(1)]),
]


def stats():
    with mock.patch.object(handler, "_since_rules", [{"CARD.A": "v0.113.0"}]), \
            mock.patch.object(handler, "counts_since", lambda build, since: True):
        return handler.tally(RUNS, "a")


class Totals(unittest.TestCase):
    """[obtained, wins, bought, wins bought, offers, wins skipped, granted, wins granted, shop offers,
    wins of shop offers not bought]"""

    def test_each_kind_of_row(self):
        got = stats()["solo"]["picks"]["IRONCLAD"]["cards"]
        self.assertEqual(got["CARD.A"], [2, 2, 1, 1, 7, 3, 0, 0, 4, 2])
        self.assertEqual(got["CARD.B"], [1, 1, 0, 0, 1, 0, 0, 0, 0, 0])   # a reward screen in a shop; void row
        self.assertEqual(got["CARD.G"], [1, 1, 0, 0, 0, 0, 1, 1, 0, 0])
        self.assertEqual(got["CARD.S"], [1, 0, 1, 0, 1, 0, 0, 0, 1, 0])

    def test_cohorts_acts_and_since(self):
        total = stats()
        picks = total["solo"]["picks"]["IRONCLAD"]
        self.assertEqual(picks["cardsSince"]["CARD.A"], picks["cards"]["CARD.A"])
        self.assertEqual(total["solo"]["ascPicks"]["10"]["picks"]["IRONCLAD"]["cards"]["CARD.A"],
                         [0, 0, 0, 0, 2, 2, 0, 0, 1, 1])
        acts = handler.split_acts(total)
        self.assertEqual(acts["shopVersion"], 1)
        self.assertEqual(acts["solo"]["actPicks"]["2"]["picks"]["IRONCLAD"]["cards"]["CARD.A"],
                         [0, 0, 0, 0, 1, 1, 0, 0, 1, 1])

    def test_published_and_never_gained_by_a_merge(self):
        self.assertEqual((handler.PICK_SLOTS, handler.OFFERS_VERSION, handler.SHOP_VERSION), (10, 6, 1))
        self.assertEqual(handler.empty_stats()["shopVersion"], 1)
        self.assertEqual(handler.empty_acts()["shopVersion"], 1)
        old = handler.empty_stats()
        del old["shopVersion"]
        old["solo"]["picks"] = {"IRONCLAD": {"cards": {"CARD.A": [1, 1, 0, 0, 1, 0, 0, 0]}}}
        handler.merge_stats(old, stats())
        self.assertNotIn("shopVersion", old)
        self.assertEqual(old["solo"]["picks"]["IRONCLAD"]["cards"]["CARD.A"], [3, 3, 1, 1, 8, 3, 0, 0, 4, 2])
        self.assertNotIn("shopVersion", handler.split_acts(old))
        acts = handler.empty_acts()
        del acts["shopVersion"]
        handler.merge_acts(acts, handler.split_acts(stats()))
        self.assertNotIn("shopVersion", acts)


PAGE = r"""
const fs = require('fs'), vm = require('vm');
const read = f => fs.readFileSync(%r + '/' + f, 'utf8');
const cut = (src, from, to) => { const a = src.indexOf(from), b = src.indexOf(to, a); if (a < 0 || b < 0) throw new Error('marker ' + from); return src.slice(a, b); };
const input = JSON.parse(fs.readFileSync(0, 'utf8'));
const ctx = { console, window: { matchMedia: () => ({ matches: false }) }, PHONE_MQ: { matches: false }, DATA: { cardLastChange: { 'CARD.A': 'v0.113.0' }, cardChar: { 'CARD.A': 'IRONCLAD', 'CARD.S': 'SILENT' },
    builds: [], ascensions: [] },
  filterRuns: () => input.runs, offerAct: (run, floor) => run.timeline[floor].act, buildBefore: (a, b) => a < b,
  runCountsSince: () => true, sharedActiveChar: 'ALL', sharedActiveModes: new Set(['standard', 'dread']),
  sharedActiveBuilds: new Set(), sharedActiveMods: 'all', sharedTsFrom: 0, sharedTsTo: 0, TS_NO_UPPER_BOUND: 0,
  sharedAscGranular: false, sharedActiveAscs: new Set(), sharedActivePlayers: 'all', DREAD_ASC: 11,
  mergeEventTally() {}, favActScale: t => t };
vm.createContext(ctx);
const load = src => vm.runInContext(src.replace(/^(let|const) /gm, 'var '), ctx);
const page = read('js/cards-page.js');
load(cut(read('js/data.js'), 'const countedRelicCache', '\nDATA.runsData.forEach(run => { if (run.relicsOffered)'));
load(cut(page, '// Both pick tables open sorted', '// ---- The Cards page itself'));
load(cut(page, 'let cardsSortKey', '(function initCardsFilters'));
load(cut(page, 'function aggregateCards', 'function renderCardsPage'));
load(cut(page, 'const FAV_MIN_SHARE', '// { picks: { char'));
load(cut(page, 'function favTalliesYou', '// The public cohorts'));
load(cut(page, 'function siteTotalsGiven', '// One act sees only'));
load(cut(page, 'function favPicksFor', '// One item: picture'));
load(cut(read('js/partners.js'), 'function partnersFavoriteCards', '// The synergies'));

let act = 0, main = input.stats, acts = input.acts;
ctx.activeAct = () => act;
ctx.actPending = () => false;
ctx.actStatsFor = a => a ? acts : null;
const set = () => { ctx.siteStatsForFavs = main; ctx.siteActStats = acts; };
const out = {};
for (const view of ['rewards', 'shops']) {
  for (const since of [true, false]) {
    for (act of [0, 2]) {
      ctx.cardsView = view; ctx.cardsSinceChange = since; set();
      out[[view, since, act].join()] = { own: load('aggregateCards()'), all: load('globalCardTallies()') };
    }
  }
}
ctx.cardsView = 'shops';
const without = doc => { const d = { ...doc }; delete d.shopVersion; return d; };
act = 0; main = without(input.stats); set(); out.oldMain = load('globalCardTallies()');
act = 2; main = input.stats; acts = without(input.acts); set(); out.oldActs = load('globalCardTallies()');
act = 0; set(); out.mainWithOldActs = !!load('globalCardTallies()');

const sorted = (key, dir) => {
  ctx.cardsSortKey = key; ctx.cardsSortDir = dir;
  ctx.list = [['thin', 49, 100], ['low', 50, 10], ['high', 500, 90], ['none', null, null]]
    .map(([title, gOffered, v]) => ({ title, gOffered, gPickRate: v, gWinPicked: v, gWinSkipped: v, offered: gOffered }));
  return load('sortCardRows(list)').map(r => r.title);
};
out.sort = ['gPickRate', 'gWinPicked', 'gWinSkipped', 'offered'].map(k => [sorted(k, -1), sorted(k, 1)]);

const you = load('favTalliesYou(0)');
const fav = (kind, id) => {
  const t = { picks: { IRONCLAD: { [kind]: { [id]: you.picks.IRONCLAD.cards[id] } } }, runs: { IRONCLAD: 3 } };
  ctx.t = t; ctx.slot = { kind, test: () => true };
  const f = load("favPicksFor(t, slot, ['IRONCLAD'])");
  return f.picked && [f.picked.real, f.picked.realWins, f.picked.picks, f.bought && f.bought.buys];
};
out.fav = { cards: fav('cards', 'CARD.A'), relics: fav('relics', 'CARD.A'), otherPool: fav('cards', 'CARD.S') };
ctx.matched = input.runs.map(run => ({ owner: { run }, players: [{ run: { ...run, finalDeck: [{ id: 'CARD.A' }] } }] }));
out.partners = load("partnersFavoriteCards(matched, 0, new Set(['CARD.A']), 9, 1)");

// A Blitz run: its shop picks are reward screens.
const blitz = input.blitz;
ctx.filterRuns = () => [blitz]; ctx.cardsSinceChange = false; act = 0;
const side = v => { ctx.cardsView = v; return load('aggregateCards()'); };
const mine = load('favTalliesYou(0)');
ctx.t = mine; ctx.scaled = load('favTalliesYou(2)');
load(cut(page, 'function favActScale', '// The three picks'));
ctx.scaled = load('favActScale(scaled, t)');
const best = (name, kind) => {
  if (kind === 'relics') ctx.t2 = { picks: { IRONCLAD: { relics: ctx[name].picks.IRONCLAD.cards } }, runs: { IRONCLAD: 1 } };
  ctx.slot = { kind, test: () => true };
  const f = load("favPicksFor(" + (kind === 'relics' ? 't2' : name) + ", slot, ['IRONCLAD'])");
  return [f.picked && [f.picked.real, f.picked.realWins], f.bought && [f.bought.buys, f.bought.buyWins]];
};
ctx.matched = [{ owner: { run: blitz }, players: [{ run: { ...blitz, finalDeck: [{ id: 'CARD.A' }] } }] }];
out.blitz = { rewards: side('rewards'), shops: side('shops'), cards: best('t', 'cards'), relics: best('t', 'relics'),
  act: best('scaled', 'cards'), partners: load("partnersFavoriteCards(matched, 0, new Set(['CARD.A']), 9, 1)") };

// Switching the view or typing in the name filter leaves the favorites alone.
const calls = { fav: 0, tally: 0, table: 0 }, on = {};
ctx.document = { getElementById: id => ({ addEventListener: (type, fn) => { on[id] = fn; }, setAttribute() {},
  classList: { toggle() {} } }) };
ctx.updateFilterSummary = () => {};
load(cut(page, 'function renderCardsPage', 'function renderCardsTable'));
ctx.renderCardFavorites = () => { calls.fav++; };
ctx.favTalliesYou = () => { calls.tally++; };
ctx.renderCardsTable = () => { calls.table++; };
vm.runInContext(cut(page, '(function initCardsFilters', '// Whether a run of').replace(/^(let|const) /gm, 'var '), ctx);
on['cards-view-shops']();
on['cards-name-filter']({ target: { value: 'a' } });
out.calls = { ...calls };
on['cards-since-change']({ target: { checked: true } });
out.callsAfterFilter = calls;
console.log(JSON.stringify(out));
""" % str(ROOT).replace("\\", "/")


@unittest.skipIf(NODE is None, "node is not installed")
class Page(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        total = stats()
        acts = handler.split_acts(total)
        blitz = {**a_run(True, A=[row(1, "shop", True), row(2, "shop", True)]), "mode": "blitz"}
        out = subprocess.run([NODE, "-e", PAGE],
                             input=json.dumps({"runs": RUNS, "blitz": blitz, "stats": total, "acts": acts}),
                             capture_output=True, text=True, timeout=60, encoding="utf-8")
        if out.returncode:
            raise AssertionError(out.stderr)
        cls.page = json.loads(out.stdout)

    def own(self, key, card):
        b = self.page[key]["own"][card]
        return [b["runs"], b["offered"], b["picked"], b["wonWhenPicked"], b["wonWhenSkipped"]]

    def test_own_runs_count_one_side(self):
        self.assertEqual(self.own("rewards,false,0", "CARD.A"), [3, 3, 1, 1, 1])
        self.assertEqual(self.own("shops,false,0", "CARD.A"), [3, 4, 1, 1, 2])
        self.assertEqual(self.own("shops,false,2", "CARD.A"), [1, 1, 0, 0, 1])
        self.assertNotIn("CARD.A", self.page["rewards,false,2"]["own"])
        self.assertNotIn("CARD.S", self.page["rewards,false,0"]["own"])   # only shop rows: its run doesn't count
        self.assertNotIn("CARD.B", self.page["shops,false,0"]["own"])

    def test_all_players_figures_match_the_same_runs(self):
        for key, got in self.page.items():
            if not key.startswith(("rewards,", "shops,")):
                continue
            for card, b in got["own"].items():
                if card == "CARD.G":   # a granted row is no offer in the site totals
                    continue
                self.assertEqual(got["all"][card], [b["offered"], b["picked"], b["wonWhenPicked"], b["wonWhenSkipped"]],
                                 (key, card))

    def test_a_total_without_shop_version_hides_all_players(self):
        self.assertIsNone(self.page["oldMain"])
        self.assertIsNone(self.page["oldActs"])
        self.assertTrue(self.page["mainWithOldActs"])

    def test_thin_rates_sort_last_in_both_directions(self):
        for down, up in self.page["sort"][:3]:
            self.assertEqual(down[:2], ["high", "low"])
            self.assertEqual(up[:2], ["low", "high"])
            self.assertEqual(sorted(down[2:]), ["none", "thin"])
            self.assertEqual(sorted(up[2:]), ["none", "thin"])
        self.assertEqual(self.page["sort"][3], [["high", "low", "thin", "none"], ["none", "thin", "low", "high"]])

    def test_most_picked_counts_rewards_only_for_cards(self):
        # [choices, wins of them, times obtained, buys]
        self.assertEqual(self.page["fav"]["cards"], [1, 1, 2, 1])
        self.assertEqual(self.page["fav"]["relics"], [2, 2, 2, 1])
        self.assertIsNone(self.page["fav"]["otherPool"])   # its one pick was a buy, which "bought" leaves out

    def test_partners_leave_shop_rows_out(self):
        self.assertEqual([[c["offered"], c["picked"]] for c in self.page["partners"]], [[3, 1]])

    def test_blitz_shop_picks_are_rewards(self):
        got = self.page["blitz"]
        self.assertEqual([got["rewards"]["CARD.A"][k] for k in ("offered", "picked")], [2, 2])
        self.assertEqual(got["shops"], {})
        self.assertEqual(got["cards"], [[2, 2], [2, 2]])    # Most picked keeps them, Most bought still lists them
        self.assertEqual(got["relics"], [[2, 2], [2, 2]])
        self.assertEqual(got["act"], [[1, 1], [1, 1]])
        self.assertEqual([[c["offered"], c["picked"]] for c in got["partners"]], [[2, 2]])

    def test_view_and_name_filter_redraw_only_the_table(self):
        self.assertEqual(self.page["calls"], {"fav": 0, "tally": 0, "table": 2})
        self.assertEqual(self.page["callsAfterFilter"], {"fav": 1, "tally": 0, "table": 3})


if __name__ == "__main__":
    unittest.main()
