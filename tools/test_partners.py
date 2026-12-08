r"""js/partners.js: matching a team's runs and the record math, under node.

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
vm.runInContext(src + "\n;globalThis.api = { partnersTeamSlugs, partnersTeamKey, partnersTeamLinks, partnersTeamMatch, partnersExact, partnersSummary, partnersFastest, partnersEnabled, partnersRecords, partnersLineups, partnersFavoriteCards, partnersSynergies };", box);
const a = box.api;
const slugs = input.slugs;
const links = a.partnersTeamLinks(input.owner, slugs);
const coops = new Map(slugs.map(s => [s, input.members[s].coop]));
const copies = new Map(slugs.map(s => [s, new Map(input.members[s].runs.map(r => [r.ts, r]))]));
const m = a.partnersTeamMatch(links, "amy", slugs, coops, copies);
const coopIds = new Set(input.coop || []);
const n = slugs.length + 1;
console.log(JSON.stringify({
  total: m.total, unmatched: m.unmatched, matched: m.matched.map(x => x.owner.run.ts), disagree: m.matched.map(x => x.disagree),
  players: m.matched.map(x => x.players.map(p => p.slug)),
  exact: a.partnersExact(m.matched, n).map(x => x.owner.run.ts),
  summary: a.partnersSummary(m.matched), fastest: a.partnersFastest(m.matched),
  records: a.partnersRecords(m.matched), lineups: a.partnersLineups(m.matched),
  fav: Array.from({ length: n }, (_, i) => a.partnersFavoriteCards(m.matched, i, coopIds)),
  synOwner: a.partnersSynergies(m.matched, 0, run => new Set(run.syn || [])),
  keys: (input.keys || []).map(k => a.partnersTeamKey("amy", k)),
  enabled: input.enabled && a.partnersEnabled(input.enabled.run, input.enabled.seat, input.enabled.others, input.enabled.key),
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


def pair(owner, theirs, coop, extra=None):
    return {"owner": owner, "slugs": ["bob"], "members": {"bob": {"runs": theirs, "coop": coop}}, **(extra or {})}


class Partners(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.r = run_node(pair(OWNER, THEIRS, THEIR_COOP, {"coop": ["CARD.M"]}))
        cls.rec = {row["key"]: row for row in cls.r["records"]}

    def test_only_runs_both_sides_confirm_are_matched(self):
        self.assertEqual((self.r["total"], self.r["unmatched"], self.r["matched"]), (4, 2, [10, 20]))
        self.assertEqual(self.r["players"], [["amy", "bob"], ["amy", "bob"]])

    def test_disagreeing_copies_are_marked(self):
        self.assertEqual(self.r["disagree"], [False, True])

    def test_summary_and_fastest_win_come_from_the_owners_copy(self):
        self.assertEqual(self.r["summary"], {"runs": 2, "wins": 1, "losses": 1})
        self.assertEqual(self.r["fastest"], {"n": 50, "ts": 10, "slug": "amy"})

    def test_lineups_follow_the_player_columns(self):
        by = {"|".join(l["chars"]): (l["wins"], l["losses"]) for l in self.r["lineups"]}
        self.assertEqual(by, {"IRONCLAD|SILENT": (1, 1)})  # run 20 seats the owner second: columns still owner first

    def test_each_player_best_comes_from_their_own_copy(self):
        d = self.rec["damageTurn"]["cells"]
        self.assertEqual((d[0]["n"], d[0]["ts"], d[0]["slug"], d[0]["k"]), (40, 10, "amy", 1))
        self.assertEqual((d[1]["n"], d[1]["ts"], d[1]["slug"], d[1]["k"]), (55, 110, "bob", 1))
        self.assertEqual(self.rec["damageTurn"]["of"], 2)
        self.assertIsNone(self.rec["blockTurn"]["cells"][1])

    def test_enabled_turns_use_the_givers_seat_to_the_teammates_only(self):
        cells = self.rec["enabledDamage"]["cells"]
        self.assertEqual(cells[0]["n"], 12)
        self.assertIsNone(cells[1])  # not recorded in their copy: not recorded, not zero
        d = self.rec["debuffs"]["cells"]
        self.assertEqual((d[0]["n"], d[1]["n"]), (4, 6))  # the best single fight
        self.assertEqual(self.rec["cardsGiven"]["cells"][0]["n"], 2)

    def test_enabled_counts_a_hand_to_any_selected_teammate(self):
        run = {"measured": [{"turnPeakBySlot": [{"from": 0, "to": 1, "damage": 5, "block": 1}, {"from": 0, "to": 2, "damage": 9, "block": 0},
                                                {"from": 0, "to": 3, "damage": 50, "block": 0}]}]}
        both = run_node({**pair([], [], {}), "enabled": {"run": run, "seat": 0, "others": [1, 2], "key": "damage"}})
        self.assertEqual(both["enabled"], 9)  # seat 3 is not on the team
        one = run_node({**pair([], [], {}), "enabled": {"run": run, "seat": 0, "others": [1], "key": "damage"}})
        self.assertEqual(one["enabled"], 5)
        none = run_node({**pair([], [], {}), "enabled": {"run": run, "seat": None, "others": [1], "key": "damage"}})
        self.assertIsNone(none["enabled"])

    def test_deck_relic_elite_and_flawless_records(self):
        self.assertEqual((self.rec["relics"]["cells"][0]["n"], self.rec["relics"]["cells"][1]["n"]), (3, 1))
        self.assertEqual(self.rec["elites"]["cells"][0]["n"], 1)
        flawless = self.rec["flawless"]
        self.assertTrue(flawless["totals"])
        self.assertEqual(flawless["cells"][0]["n"], 1)
        self.assertNotIn("ts", flawless["cells"][0])  # a total has no run to link
        self.assertEqual((self.rec["copies"]["cells"][0]["n"], self.rec["copies"]["cells"][0]["id"]), (2, "CARD.A"))
        self.assertEqual(self.rec["deck"]["cells"][0]["n"], 3)

    def test_favorite_multiplayer_cards_count_shared_runs(self):
        self.assertEqual(self.r["fav"][0], [{"id": "CARD.M", "n": 2, "wins": 1, "offered": 0, "picked": 0}])

    def test_pick_rate_comes_from_each_players_own_offers_and_win_rate_from_the_team_result(self):
        # Bob was offered the card twice and took it once; both shared runs had it in his deck, the team won one.
        self.assertEqual(self.r["fav"][1], [{"id": "CARD.M", "n": 1, "wins": 1, "offered": 2, "picked": 1}])

    def test_synergies_count_runs_and_the_team_result(self):
        self.assertEqual(self.r["synOwner"], [{"name": "Poison", "wins": 1, "losses": 1}, {"name": "Shiv", "wins": 1, "losses": 0}])

    def test_team_key_is_sorted_deduped_and_without_the_owner(self):
        r = run_node({**pair([], [], {}), "keys": ["zed+bob", "Bob+amy+bob+cy", ["cy", "bob"], "amy", ""]})
        self.assertEqual(r["keys"], ["bob+zed", "bob+cy", "bob+cy", "", ""])


def link(slug, ts, i):
    return {"slug": slug, "ts": ts, "i": i}


def trio_run(ts, won, party, i, bob_ts, cy_ts, bi, ci):
    return {"ts": ts, "won": won, "party": party, "coop": {"i": i, "with": [link("bob", bob_ts, bi), link("cy", cy_ts, ci)]}}


class Team(unittest.TestCase):
    P3 = ["IRONCLAD", "SILENT", "DEFECT"]
    P4 = ["IRONCLAD", "SILENT", "DEFECT", "NECROBINDER"]

    def team(self, owner, bob_runs, cy_runs, bob_coop, cy_coop):
        return run_node({"owner": owner, "slugs": ["bob", "cy"], "coop": [],
                         "members": {"bob": {"runs": bob_runs, "coop": bob_coop}, "cy": {"runs": cy_runs, "coop": cy_coop}}})

    def back(self, ts, i, ots):
        return {"with": [link("amy", ots, 0)], "i": i}

    def test_three_player_run_needs_every_members_copy_and_link_back(self):
        owner = [trio_run(1, True, self.P3, 0, 101, 201, 1, 2), trio_run(2, True, self.P3, 0, 102, 202, 1, 2),
                 trio_run(3, False, self.P3, 0, 103, 203, 1, 2), trio_run(4, True, self.P3, 0, 104, 204, 1, 2)]
        bob = [{"ts": 100 + t, "won": o["won"], "party": self.P3} for t, o in zip(range(1, 5), owner)]
        cy = [{"ts": 200 + t, "won": o["won"], "party": self.P3} for t, o in zip(range(1, 5), owner) if t != 2]  # run 2: cy's copy is missing
        bob_coop = {str(100 + t): self.back(100 + t, 1, t) for t in range(1, 5)}
        cy_coop = {str(200 + t): self.back(200 + t, 2, t) for t in range(1, 5) if t != 4}
        cy_coop["203"] = {"with": [link("amy", 99, 0)], "i": 2}  # run 3: links back to a different run
        r = self.team(owner, bob, cy, bob_coop, cy_coop)
        self.assertEqual((r["total"], r["unmatched"], r["matched"]), (4, 3, [1]))  # 4: no link back
        self.assertEqual(r["players"], [["amy", "bob", "cy"]])
        self.assertEqual(r["summary"], {"runs": 1, "wins": 1, "losses": 0})

    def test_a_run_missing_one_member_in_its_links_is_not_a_team_run(self):
        owner = [trio_run(1, True, self.P3, 0, 101, 201, 1, 2), {"ts": 2, "won": True, "party": self.P3, "coop": {"i": 0, "with": [link("bob", 102, 1)]}}]
        r = self.team(owner, [{"ts": 101, "won": True}, {"ts": 102, "won": True}], [{"ts": 201, "won": True}],
                      {"101": self.back(101, 1, 1), "102": self.back(102, 1, 2)}, {"201": self.back(201, 2, 1)})
        self.assertEqual((r["total"], r["matched"]), (1, [1]))

    def test_exact_party_keeps_only_runs_with_exactly_the_group(self):
        owner = [trio_run(1, True, self.P3, 0, 101, 201, 1, 2), trio_run(2, False, self.P4, 0, 102, 202, 1, 2)]
        bob = [{"ts": 101, "won": True, "party": self.P3}, {"ts": 102, "won": False, "party": self.P4}]
        cy = [{"ts": 201, "won": True, "party": self.P3}, {"ts": 202, "won": False, "party": self.P4}]
        coops = ({"101": self.back(101, 1, 1), "102": self.back(102, 1, 2)}, {"201": self.back(201, 2, 1), "202": self.back(202, 2, 2)})
        r = self.team(owner, bob, cy, *coops)
        self.assertEqual((r["matched"], r["exact"]), ([1, 2], [1]))

    def test_lineups_have_extras_and_unknown_seats(self):
        owner = [trio_run(1, True, self.P4, 0, 101, 201, 1, 2),
                 trio_run(2, False, self.P4, 0, 102, 202, 1, 2),
                 trio_run(3, True, self.P3, 0, 103, 203, 1, None)]  # cy's seat is not known
        bob = [{"ts": 100 + t, "won": o["won"], "party": o["party"]} for t, o in zip(range(1, 4), owner)]
        cy = [{"ts": 200 + t, "won": o["won"], "party": o["party"]} for t, o in zip(range(1, 4), owner)]
        coops = ({str(100 + t): self.back(100 + t, 1, t) for t in range(1, 4)}, {str(200 + t): self.back(200 + t, 2, t) for t in range(1, 4)})
        r = self.team(owner, bob, cy, *coops)
        self.assertEqual(r["matched"], [1, 2, 3])
        rows = [(l["chars"], l["extras"], l["wins"], l["losses"]) for l in r["lineups"]]
        self.assertEqual(rows, [(["IRONCLAD", "SILENT", "DEFECT"], ["NECROBINDER"], 1, 1), (["IRONCLAD", "SILENT", None], ["DEFECT"], 1, 0)])

    def test_lineups_most_played_first_then_by_key(self):
        owner = [trio_run(1, True, self.P3, 0, 101, 201, 1, 2), trio_run(2, True, ["IRONCLAD", "SILENT", "REGENT"], 0, 102, 202, 1, 2),
                 trio_run(3, False, ["IRONCLAD", "SILENT", "REGENT"], 0, 103, 203, 1, 2)]
        bob = [{"ts": 100 + t, "won": o["won"], "party": o["party"]} for t, o in zip(range(1, 4), owner)]
        cy = [{"ts": 200 + t, "won": o["won"], "party": o["party"]} for t, o in zip(range(1, 4), owner)]
        coops = ({str(100 + t): self.back(100 + t, 1, t) for t in range(1, 4)}, {str(200 + t): self.back(200 + t, 2, t) for t in range(1, 4)})
        r = self.team(owner, bob, cy, *coops)
        self.assertEqual([l["chars"][2] for l in r["lineups"]], ["REGENT", "DEFECT"])


if __name__ == "__main__":
    unittest.main()
