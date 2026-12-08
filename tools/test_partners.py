r"""js/partners.js: matching a pair's runs and the record math, under node.

    infra\.venv\Scripts\python.exe -m unittest tools.test_partners

The file's top is plain functions; this loads it with a stub DATA/document and calls them.
"""
import json
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
HARNESS = r"""
const fs = require("fs"), vm = require("vm");
const src = fs.readFileSync(process.argv[1], "utf8");
const input = JSON.parse(fs.readFileSync(0, "utf8"));
const box = { DATA: { profile: null, runsData: [], cardCoop: input.coop || [] }, document: { getElementById: () => null } };
vm.createContext(box);
vm.runInContext(src + "\n;globalThis.api = { partnersLinks, partnersMatch, partnersRecords, partnersCombos, partnersFavoriteCards, partnersSynergies };", box);
const a = box.api;
const links = a.partnersLinks(input.owner, "bob");
const copies = new Map(input.theirs.map(r => [r.ts, r]));
const m = a.partnersMatch(links, "amy", "bob", input.theirCoop, copies);
console.log(JSON.stringify({
  total: m.total, unmatched: m.unmatched, matched: m.matched.map(x => x.me.run.ts), disagree: m.matched.map(x => x.disagree),
  records: a.partnersRecords(m.matched), combos: a.partnersCombos(m.matched),
  favMe: a.partnersFavoriteCards(m.matched, "me", new Set(input.coop || [])),
  favThem: a.partnersFavoriteCards(m.matched, "them", new Set(input.coop || [])),
  synMe: a.partnersSynergies(m.matched, "me", run => new Set(run.syn || [])),
}));
"""


def run_node(payload):
    out = subprocess.run(["node", "-e", HARNESS, str(ROOT / "js" / "partners.js")], input=json.dumps(payload),
                         capture_output=True, text=True, check=True)
    return json.loads(out.stdout)


def fight(kind, won=True, dmg=0):
    return {"type": kind, "won": won, "dmg": dmg}


OWNER = [
    {"ts": 10, "won": True, "mins": 50, "syn": ["Poison", "Shiv"], "party": ["IRONCLAD", "SILENT"], "coop": {"i": 0, "with": [{"slug": "bob", "ts": 110, "i": 1}]},
     "records": {"damageInTurn": {"n": 40}, "blockInTurn": {"n": 20}}, "finalRelics": [1, 2, 3], "finalDeck": [{"id": "CARD.A"}, {"id": "CARD.A"}, {"id": "CARD.M"}],
     "fights": [fight("elite"), fight("boss", True, 0), fight("boss", True, 5)],
     "measured": [{"floor": 2, "turnPeakBySlot": [{"from": 0, "to": 1, "damage": 12, "block": 3}, {"from": 1, "to": 0, "damage": 99, "block": 99}],
                   "debuffsBySlot": [4, 1], "cardsGivenBySlot": [2, 0]}]},
    {"ts": 20, "won": False, "mins": 30, "syn": ["Poison"], "party": ["SILENT", "IRONCLAD"], "coop": {"i": 1, "with": [{"slug": "bob", "ts": 120, "i": 0}]},
     "finalDeck": [{"id": "CARD.M"}]},
    {"ts": 30, "won": True, "mins": 20, "party": ["IRONCLAD", "SILENT"], "coop": {"i": 0, "with": [{"slug": "bob", "ts": 130, "i": 1}]}},
    {"ts": 40, "won": True, "party": ["IRONCLAD", "SILENT", "DEFECT"], "coop": {"i": 0, "with": [{"slug": "bob", "ts": 140, "i": 1}, {"slug": "cy", "ts": 240, "i": 2}]}},
    {"ts": 50, "won": True, "party": ["IRONCLAD"]},
]
THEIRS = [
    {"ts": 110, "won": True, "mins": 50, "party": ["IRONCLAD", "SILENT"], "records": {"damageInTurn": {"n": 55}}, "finalRelics": [1],
     "finalDeck": [{"id": "CARD.M"}], "measured": [{"floor": 2, "debuffsBySlot": [4, 6]}, {"floor": 5, "debuffsBySlot": [9, 2]}],
     "cardsOffered": {"CARD.M": [{"floor": 1, "picked": True}, {"floor": 3, "picked": False}]}},
    {"ts": 120, "won": True, "party": ["SILENT", "IRONCLAD"]},       # owner lost: copies disagree
    # 130: the partner's copy is missing
    {"ts": 140, "won": True, "party": ["IRONCLAD", "SILENT", "DEFECT"]},  # partner's _coop does not link back
]
THEIR_COOP = {"110": {"i": 1, "with": [{"slug": "amy", "ts": 10, "i": 0}]}, "120": {"i": 0, "with": [{"slug": "amy", "ts": 20, "i": 1}]},
              "130": {"i": 1, "with": [{"slug": "amy", "ts": 30, "i": 0}]}, "140": {"i": 1, "with": []}}


class Partners(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.r = run_node({"owner": OWNER, "theirs": THEIRS, "theirCoop": THEIR_COOP, "coop": ["CARD.M"]})
        cls.rec = {row["key"]: row for row in cls.r["records"]}

    def test_only_runs_both_sides_confirm_are_matched(self):
        self.assertEqual((self.r["total"], self.r["unmatched"], self.r["matched"]), (4, 2, [10, 20]))

    def test_disagreeing_copies_are_marked(self):
        self.assertEqual(self.r["disagree"], [False, True])

    def test_combos_put_the_owner_first(self):
        by = {"|".join(c["combo"]): (c["wins"], c["losses"]) for c in self.r["combos"]}
        self.assertEqual(by, {"IRONCLAD|SILENT": (1, 1)})  # run 20 seats the owner second

    def test_combos_split_by_party_size_and_list_full_parties(self):
        owner = [
            {"ts": 1, "won": True, "party": ["DEFECT", "IRONCLAD", "SILENT", "NECROBINDER"], "coop": {"i": 1, "with": [{"slug": "bob", "ts": 101, "i": 2}]}},
            {"ts": 2, "won": False, "party": ["NECROBINDER", "SILENT", "IRONCLAD", "DEFECT"], "coop": {"i": 2, "with": [{"slug": "bob", "ts": 102, "i": 1}]}},
            {"ts": 3, "won": True, "party": ["IRONCLAD", "SILENT", "DEFECT", "DEFECT"], "coop": {"i": 0, "with": [{"slug": "bob", "ts": 103, "i": 1}]}},
            {"ts": 4, "won": True, "party": ["IRONCLAD", "SILENT"], "coop": {"i": 0, "with": [{"slug": "bob", "ts": 104, "i": 1}]}},
            {"ts": 5, "won": False, "party": ["IRONCLAD", "SILENT", None], "coop": {"i": 0, "with": [{"slug": "bob", "ts": 105, "i": 1}]}},
        ]
        theirs = [{"ts": o["ts"] + 100, "won": o["won"], "party": o["party"]} for o in owner]
        coop = {str(o["ts"] + 100): {"with": [{"slug": "amy", "ts": o["ts"]}]} for o in owner}
        r = run_node({"owner": owner, "theirs": theirs, "theirCoop": coop, "coop": []})
        self.assertEqual(len(r["combos"]), 1)
        c = r["combos"][0]
        self.assertEqual((c["combo"], c["wins"], c["losses"]), (["IRONCLAD", "SILENT"], 3, 2))
        self.assertEqual([(z["size"], z["wins"], z["losses"]) for z in c["sizes"]], [(2, 1, 0), (3, 0, 1), (4, 2, 1)])
        parties = {"|".join(x or "?" for x in p["others"]): (p["wins"], p["losses"]) for p in c["parties"]}
        self.assertEqual(parties, {"DEFECT|NECROBINDER": (1, 1), "DEFECT|DEFECT": (1, 0), "": (1, 0), "?": (0, 1)})
        self.assertEqual(sum(z["wins"] + z["losses"] for z in c["sizes"]), c["wins"] + c["losses"])

    def test_each_player_best_comes_from_their_own_copy(self):
        d = self.rec["damageTurn"]
        self.assertEqual((d["me"]["n"], d["me"]["ts"], d["them"]["n"], d["them"]["ts"]), (40, 10, 55, 110))
        self.assertEqual((d["covered"], d["of"]), (1, 2))
        self.assertIsNone(self.rec["blockTurn"]["them"])

    def test_enabled_turns_use_the_givers_seat_to_the_partner_only(self):
        self.assertEqual(self.rec["enabledDamage"]["me"]["n"], 12)
        self.assertIsNone(self.rec["enabledDamage"]["them"])  # not recorded in their copy: a dash, not zero
        self.assertEqual((self.rec["debuffs"]["me"]["n"], self.rec["debuffs"]["them"]["n"]), (4, 6))  # the best single fight
        self.assertEqual(self.rec["cardsGiven"]["me"]["n"], 2)

    def test_deck_relic_elite_and_flawless_records(self):
        self.assertEqual((self.rec["relics"]["me"]["n"], self.rec["relics"]["them"]["n"]), (3, 1))
        self.assertEqual(self.rec["elites"]["me"]["n"], 1)
        self.assertEqual(self.rec["flawless"]["me"]["n"], 1)
        self.assertEqual((self.rec["copies"]["me"]["n"], self.rec["copies"]["me"]["id"]), (2, "CARD.A"))
        self.assertEqual(self.rec["deck"]["me"]["n"], 3)

    def test_fastest_win_is_the_owners_winning_run(self):
        f = self.rec["fastest"]["fastest"]
        self.assertEqual((f["n"], f["me"]["ts"], f["them"]["ts"]), (50, 10, 110))

    def test_favorite_multiplayer_cards_count_shared_runs(self):
        self.assertEqual(self.r["favMe"], [{"id": "CARD.M", "n": 2, "wins": 1, "offered": 0, "picked": 0}])

    def test_pick_rate_comes_from_each_players_own_offers_and_win_rate_from_the_pair_result(self):
        # Bob was offered the card twice and took it once; both shared runs had it in his deck, the pair won one.
        self.assertEqual(self.r["favThem"], [{"id": "CARD.M", "n": 1, "wins": 1, "offered": 2, "picked": 1}])

    def test_synergies_count_runs_and_the_pair_result(self):
        self.assertEqual(self.r["synMe"], [{"name": "Poison", "wins": 1, "losses": 1}, {"name": "Shiv", "wins": 1, "losses": 0}])


if __name__ == "__main__":
    unittest.main()
