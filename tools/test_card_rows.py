r"""The pages' card tallies over shop rows: a "void" row is neither offered nor skipped, a "reward" row
is not a buy. Synthetic runs, the shipped functions under node.

    infra\.venv\Scripts\python.exe -m unittest tools.test_card_rows
"""
import json
import shutil
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
NODE = shutil.which("node")

PAGE = r"""
const fs = require('fs'), vm = require('vm');
const read = f => fs.readFileSync(%r + '/' + f, 'utf8');
const cut = (src, from, to) => { const a = src.indexOf(from), b = src.indexOf(to, a); if (a < 0 || b < 0) throw new Error('marker ' + from); return src.slice(a, b); };
const input = JSON.parse(fs.readFileSync(0, 'utf8'));
const ctx = { console, DATA: { cardLastChange: {} }, cardsSinceChange: false, activeAct: () => 0,
  offerAct: () => 1, filterRuns: () => input, buildBefore: (a, b) => a < b, runCountsSince: () => true };
vm.createContext(ctx);
const load = src => vm.runInContext(src, ctx);
load(cut(read('js/data.js'), 'const countedRelicCache', '\nDATA.runsData.forEach(run => { if (run.relicsOffered)'));
load(cut(read('js/cards-page.js'), 'function aggregateCards', "// Everybody's tally"));
load(cut(read('js/cards-page.js'), 'function favTalliesYou', '// Whether the totals'));
load(cut(read('js/partners.js'), 'function partnersFavoriteCards', '// The synergies'));
ctx.matched = input.map(run => ({ owner: { run }, players: [{ run }] }));
console.log(JSON.stringify({
  agg: (ctx.cardsView = 'shops', load('aggregateCards()')),
  rewards: (ctx.cardsView = 'rewards', load('aggregateCards()')), fav: load('favTalliesYou(0)').picks.IRONCLAD.cards,
  partners: load("partnersFavoriteCards(matched, 0, new Set(input_ids), 9, 1)".replace('input_ids', JSON.stringify(
    ['CARD.BUY', 'CARD.VOID', 'CARD.MIX', 'CARD.REWARD']))),
}));
""" % str(ROOT).replace("\\", "/")


def row(floor, picked=False, **flags):
    return {"floor": floor, "type": "shop", "picked": picked, **flags}


def a_run(won, build, offered):
    return {"char": "IRONCLAD", "won": won, "build": build,
            "finalDeck": [{"id": c} for c in offered], "cardsOffered": offered}


RUNS = [
    a_run(True, "v0.2.0", {
        "CARD.BUY": [row(3, True)],
        "CARD.VOID": [row(3, void="gold"), row(7, void="price_unknown")],
        "CARD.MIX": [row(3, void="gold"), row(7)],
        "CARD.REWARD": [row(3, True, reward=True), row(7, reward=True)],
    }),
    # an older run, parsed before the flags: every row counts
    a_run(False, "v0.1.0", {"CARD.MIX": [row(2, True)], "CARD.VOID": [row(2, void="gold")]}),
]


@unittest.skipIf(NODE is None, "node is not installed")
class CardRows(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        out = subprocess.run([NODE, "-e", PAGE], input=json.dumps(RUNS), capture_output=True, text=True,
                             timeout=60, encoding="utf-8")
        if out.returncode:
            raise AssertionError(out.stderr)
        cls.page = json.loads(out.stdout)

    def figures(self, card, view="agg"):
        b = self.page[view][card]
        return [b["runs"], b["offered"], b["picked"], b["skippedRuns"], b["wonWhenSkipped"]]

    def test_a_card_with_only_void_rows_counts_nowhere(self):
        self.assertNotIn("CARD.VOID", self.page["agg"])
        self.assertNotIn("CARD.VOID", self.page["rewards"])
        self.assertNotIn("CARD.VOID", self.page["fav"])

    def test_void_rows_are_neither_offered_nor_skipped(self):
        self.assertEqual(self.figures("CARD.MIX"), [2, 2, 1, 1, 1])
        self.assertEqual(self.page["agg"]["CARD.MIX"]["first"], "v0.1.0")

    def test_a_reward_row_is_offered_and_picked_but_not_a_buy(self):
        self.assertEqual(self.figures("CARD.REWARD", "rewards"), [1, 2, 1, 1, 1])
        self.assertNotIn("CARD.REWARD", self.page["agg"])
        # [obtained, wins, buys, buy wins]
        self.assertEqual(self.page["fav"]["CARD.REWARD"][:4], [1, 1, 0, 0])
        self.assertEqual(self.page["fav"]["CARD.BUY"][:4], [1, 1, 1, 1])

    def test_partners_leave_void_and_shop_rows_out(self):
        got = {c["id"]: [c["offered"], c["picked"]] for c in self.page["partners"]}
        self.assertEqual(got, {"CARD.BUY": [0, 0], "CARD.VOID": [0, 0], "CARD.MIX": [0, 0], "CARD.REWARD": [2, 1]})


if __name__ == "__main__":
    unittest.main()
