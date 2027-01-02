r"""js/partners.js: matching a team's runs and the record math, under node.

    infra\.venv\Scripts\python.exe -m unittest tools.test_partners

The file's top is plain functions; this loads it with a stub DATA/document and calls them.
"""
import json
import random
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
HARNESS = r"""
const fs = require("fs"), vm = require("vm");
const src = fs.readFileSync(process.argv[1], "utf8");
const input = JSON.parse(fs.readFileSync(0, "utf8"));
const stubs = { charIconHtml: c => `[${c}]`, escapeHtml: s => String(s).replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;"), opBoardCardHtml: () => "<card/>", cardPopAttrs: () => "", cardInfo: () => null, fmtCardLabel: id => id,
  DREAD_ASC: 11, runAsc: r => r.mode === "dread" ? 11 : r.asc, ascHtml: a => a === 11 ? "<dread/>" : `A${a}`, encLabel: l => `L:${l.enc}`, fmtInt: n => Number(n).toLocaleString("en-US") };
const box = { ...stubs, DATA: { profile: input.profile || null, runsData: input.runsData || [], cardCoop: input.coop || [] }, document: { getElementById: () => null } };
vm.createContext(box);
// The shared shop-row rule (js/data.js), which partners.js reads as a global on the page.
vm.runInContext(fs.readFileSync(process.argv[1].replace(/partners\.js$/, "data.js"), "utf8").match(/^const isShopRow = .*$/m)[0], box);
vm.runInContext(src + "\n;globalThis.api = { partnersTeamSlugs, partnersTeamKey, partnersTeamLinks, partnersTeamMatch, partnersExact, partnersSummary, partnersFastest, partnersEnabled, partnersRecords, partnersRolls, partnersRollsRow, partnersLineups, partnersFavoriteCards, partnersFavMinRuns, partnersSynergies, partnersGroupSets, partnersLinked, partnersRateCount, partnersElites, partnersUnmatched, partnersExactLink, partnersPct, partnersRowHtml, partnersRecordCell, partnersCardsHtml, partnersLineupsHtml, partnersShowRow, partnersDisagree, partnersBosses, partnersLethal, partnersAscRange, partnersAscHtml, partnersCombat };", box);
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
  exact: a.partnersExact(m.matched).map(x => x.owner.run.ts),
  summary: a.partnersSummary(m.matched), fastest: a.partnersFastest(m.matched),
  records: a.partnersRecords(m.matched, input.players), rolls: a.partnersRolls(m.matched, input.players ?? n), elites: a.partnersElites(m.matched), unmatchedExact: a.partnersUnmatched(links, slugs, a.partnersExact(m.matched)), lineups: a.partnersLineups(m.matched),
  fav: Array.from({ length: n }, (_, i) => a.partnersFavoriteCards(m.matched, i, coopIds, 5, a.partnersFavMinRuns(m.matched.length))),
  favMin: [1, 9, 10, 40].map(a.partnersFavMinRuns),
  synOwner: a.partnersSynergies(m.matched, 0, run => new Set(run.syn || [])),
  keys: (input.keys || []).map(k => a.partnersTeamKey("amy", k)),
  groups: input.profile ? a.partnersGroupSets() : null,
  calls: (input.calls || []).map(c => vm.runInContext(c, box)),
  bosses: a.partnersBosses(m.matched), lethal: a.partnersLethal(m.matched), combatConflict: m.matched.map(x => a.partnersCombat(x).conflict),
  ascHtml: m.matched.length ? a.partnersAscHtml(a.partnersAscRange(m.matched.map(x => x.owner.run))) : null,
  enabled: input.enabled && a.partnersEnabled(input.enabled.run, input.enabled.seat, input.enabled.others, input.enabled.key),
}));
"""


def run_node(payload):
    out = subprocess.run(["node", "-e", HARNESS, str(ROOT / "js" / "partners.js")], input=json.dumps(payload),
                         capture_output=True, text=True, encoding="utf-8", check=True)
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
    {"ts": 120, "won": True, "party": ["SILENT", "IRONCLAD"], "finalDeck": [{"id": "CARD.M"}]},       # owner lost: copies disagree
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

    def test_deck_relic_and_flawless_records_and_elites_are_a_team_total_not_a_player_record(self):
        self.assertEqual((self.rec["relics"]["cells"][0]["n"], self.rec["relics"]["cells"][1]["n"]), (3, 1))
        self.assertNotIn("elites", self.rec)
        self.assertEqual(self.r["elites"], 1)  # the owner's copy: one elite won in the shared runs
        flawless = self.rec["flawless"]
        self.assertTrue(flawless["totals"])
        self.assertEqual(flawless["cells"][0]["n"], 1)
        self.assertNotIn("ts", flawless["cells"][0])  # a total has no run to link
        self.assertEqual((self.rec["copies"]["cells"][0]["n"], self.rec["copies"]["cells"][0]["id"]), (2, "CARD.A"))
        self.assertEqual(self.rec["deck"]["cells"][0]["n"], 3)

    def test_favorite_multiplayer_cards_count_shared_runs(self):
        self.assertEqual(self.r["fav"][0], [{"id": "CARD.M", "n": 2, "wins": 1, "offered": 0, "picked": 0}])

    def test_small_teams_count_a_card_held_in_one_run(self):
        # Under 10 runs together a card held once counts; from 10 runs on it needs 2.
        self.assertEqual(self.r["favMin"], [1, 1, 2, 2])

    def test_pick_rate_comes_from_each_players_own_offers_and_win_rate_from_the_team_result(self):
        # Bob was offered the card twice and took it once; both shared runs had it in his deck, the team won one.
        self.assertEqual(self.r["fav"][1], [{"id": "CARD.M", "n": 2, "wins": 1, "offered": 2, "picked": 1}])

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
        # Run 2 has a 4th player who is not an uploader: every uploader in it is the group, so it is the group's own game.
        self.assertEqual((r["matched"], r["exact"]), ([1, 2], [1, 2]))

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
        self.assertEqual(rows, [(["IRONCLAD", "SILENT", "DEFECT"], ["NECROBINDER"], 1, 1), (["IRONCLAD", "SILENT", None], [], 1, 0)])  # cy's seat is unknown: no left-over party member can be named

    def test_lineups_most_played_first_then_by_key(self):
        owner = [trio_run(1, True, self.P3, 0, 101, 201, 1, 2), trio_run(2, True, ["IRONCLAD", "SILENT", "REGENT"], 0, 102, 202, 1, 2),
                 trio_run(3, False, ["IRONCLAD", "SILENT", "REGENT"], 0, 103, 203, 1, 2)]
        bob = [{"ts": 100 + t, "won": o["won"], "party": o["party"]} for t, o in zip(range(1, 4), owner)]
        cy = [{"ts": 200 + t, "won": o["won"], "party": o["party"]} for t, o in zip(range(1, 4), owner)]
        coops = ({str(100 + t): self.back(100 + t, 1, t) for t in range(1, 4)}, {str(200 + t): self.back(200 + t, 2, t) for t in range(1, 4)})
        r = self.team(owner, bob, cy, *coops)
        self.assertEqual([l["chars"][2] for l in r["lineups"]], ["REGENT", "DEFECT"])


def call(payload, *exprs):
    return run_node({**payload, "calls": list(exprs)})["calls"]


class Round2(unittest.TestCase):
    NONE = pair([], [], {})

    def test_hype_and_op_never_count_the_same_reading_twice(self):
        reads = [{"op": True, "verdict": "ahead"}, {"op": False, "verdict": "ahead"}, {"op": False, "verdict": "meeting"}, None]
        hype, op, none = call(self.NONE, f"api.partnersRateCount({json.dumps(reads)}, 'hype')", f"api.partnersRateCount({json.dumps(reads)}, 'op')",
                              "api.partnersRateCount([null, null], 'op')")
        self.assertEqual((hype, op, none), (1, 1, None))  # an OP-and-ahead reading is 1 OP, 0 Hype

    def test_an_empty_exact_result_keeps_the_player_columns(self):
        row, = call(self.NONE, "api.partnersRowHtml('L', '', [null, null, null])")
        self.assertIn('colspan="3"', row)
        self.assertNotIn('colspan="0"', row)
        r = run_node({**self.NONE, "players": 3})
        self.assertTrue(all(len(rec["cells"]) == 3 and rec["cells"] == [None] * 3 for rec in r["records"]))

    def test_record_row_labels_have_no_tooltip(self):
        row, = call(self.NONE, "api.partnersRowHtml('L', '', [null, null])")
        self.assertNotIn("title=", row)

    def test_a_recorded_zero_shows_0_and_only_missing_data_is_a_dash(self):
        zero, one, absent = call(self.NONE, "api.partnersRecordCell({n: 0, k: 1, ts: 5, slug: 'bob'})", "api.partnersRecordCell({n: 2, k: 1, ts: 5, slug: 'bob'})",
                                 "api.partnersRecordCell(null)")
        self.assertEqual(zero["n"], 0)
        self.assertIn("<b>0</b>", zero["html"])
        self.assertIsNone(absent)
        row_zero, row_none = call(self.NONE, "api.partnersRowHtml('F', '', [api.partnersRecordCell({n: 0, k: 1}), api.partnersRecordCell({n: 0, k: 1})])",
                                  "api.partnersRowHtml('F', '', [null, null])")
        self.assertNotIn("Not recorded", row_zero)  # all recorded zeros: the row reads 0, 0
        self.assertIn("Not recorded", row_none)

    def test_coverage_is_said_in_the_caption_not_in_each_cell(self):
        cell, rated, mod = call(self.NONE, "api.partnersRecordCell({n: 4, k: 1, id: 'CARD.X', ts: 5, slug: 'bob'})",
                                "PARTNERS_TEXT.ratedCaption", "PARTNERS_TEXT.modCaption")
        self.assertNotRegex(cell["html"], r"in \d+ of \d+")
        self.assertIn("<small>CARD.X</small>", cell["html"])
        self.assertEqual((rated, mod), ("Hype and OP only count rated runs.", "Turn, teammate and debuff records only count runs the mod tracked."))
        src = (ROOT / "js" / "partners.js").read_text(encoding="utf-8")
        self.assertIn('${PARTNERS_TEXT.ratedCaption}${modShown ? ` ${PARTNERS_TEXT.modCaption}` : ""}', src)

    def test_mod_rows_show_when_any_player_has_data_and_hide_only_when_nobody_does(self):
        have, nobody, keep, empty_run = call(self.NONE, "api.partnersShowRow({mod: true, cells: [null, {n: 3}]}, 2)", "api.partnersShowRow({mod: true, cells: [null, null]}, 2)",
                                             "api.partnersShowRow({mod: false, cells: [null, null]}, 2)", "api.partnersShowRow({mod: true, cells: [null, null]}, 0)")
        self.assertEqual((have, nobody, keep, empty_run), (True, False, True, True))

    def test_names_with_markup_are_escaped_everywhere_they_are_drawn(self):
        evil = "<em>Bob</em>"
        lineups = [{"chars": ["A", "B"], "extras": ["C"], "extraWho": [{"slug": "x", "name": evil}], "wins": 1, "losses": 0}]
        html, = call(self.NONE, f"api.partnersLineupsHtml({json.dumps(lineups)}, [{json.dumps(evil)}, 'bob'])")
        self.assertNotIn("<em>", html)
        self.assertIn("&lt;em&gt;Bob&lt;/em&gt;", html)

    def test_an_extra_player_off_the_site_is_a_bare_icon_and_unknown_is_for_unknown_characters(self):
        lineups = [{"chars": ["A", "B"], "extras": ["C", None], "extraWho": [None, None], "wins": 1, "losses": 0},
                   {"chars": ["A", "B"], "extras": ["C"], "extraWho": [{"slug": "x", "name": "Xan"}], "wins": 1, "losses": 0}]
        html, = call(self.NONE, f"api.partnersLineupsHtml({json.dumps(lineups)}, ['amy', 'bob'])")
        rows = html.split("<tr>")[1:]
        self.assertEqual(rows[1].count("[C]"), 1)
        self.assertEqual(rows[1].count("Unknown"), 1)  # the second extra has no character
        self.assertNotIn("Unknown", rows[2])
        self.assertIn(">Xan</a>", rows[2])

    def test_elites_count_once_on_the_partys_outcome_even_after_the_owner_died(self):
        def run(ts, fights, slot):
            return {"ts": ts, "won": True, "party": ["A", "B"], "fights": fights, "coop": {"i": 0, "with": [link("bob", ts + 100, 1)]}}
        owner = [run(1, [fight("elite", False), fight("boss", False)], 0)]  # the owner died on the elite
        bob = [{"ts": 101, "won": True, "party": ["A", "B"], "fights": [fight("elite", True), fight("boss", True)]}]
        r = run_node(pair(owner, bob, {"101": {"i": 1, "with": [link("amy", 1, 0)]}}))
        self.assertEqual(r["elites"], 1)  # one elite, won by the party
        none = run_node(pair([{"ts": 1, "won": True, "party": ["A", "B"], "coop": {"i": 0, "with": [link("bob", 101, 1)]}}], [{"ts": 101, "won": True, "party": ["A", "B"]}],
                             {"101": {"i": 1, "with": [link("amy", 1, 0)]}}))
        self.assertIsNone(none["elites"])  # no copy lists fights: nothing shown, not 0

    def test_an_elite_only_a_player_outside_the_group_survived_still_counts_when_the_run_goes_on(self):
        def pair_with(won, fights):
            owner = [{"ts": 1, "won": won, "party": ["A", "B", "C"], "fights": fights, "coop": {"i": 0, "with": [link("bob", 101, 1)]}}]
            bob = [{"ts": 101, "won": won, "party": ["A", "B", "C"], "fights": fights}]
            return run_node(pair(owner, bob, {"101": {"i": 1, "with": [link("amy", 1, 0)]}}))["elites"]
        died = [fight("elite", False)]  # both selected players died on the elite; the third (not on the site) finished it
        self.assertEqual(pair_with(True, died), 1)  # the run was won
        self.assertEqual(pair_with(False, [fight("elite", False), fight("boss", False)]), 1)  # the run went on to a boss
        self.assertEqual(pair_with(False, died), 0)  # lost, and it ended there

    def test_an_elite_counts_when_the_timeline_has_a_later_floor_of_any_kind(self):
        def count(timeline):
            fights = [fight("elite", False)]  # both selected players died on it; an outsider finished it
            owner = [{"ts": 1, "won": False, "party": ["A", "B", "C"], "fights": fights, "timeline": timeline, "coop": {"i": 0, "with": [link("bob", 101, 1)]}}]
            bob = [{"ts": 101, "won": False, "party": ["A", "B", "C"], "fights": fights, "timeline": timeline}]
            return run_node(pair(owner, bob, {"101": {"i": 1, "with": [link("amy", 1, 0)]}}))["elites"]
        node = lambda floor, kind: {"act": 1, "floor": floor, "type": kind}
        self.assertEqual(count([node(0, "elite"), node(1, "monster")]), 1)  # the party then died in a normal fight
        self.assertEqual(count([node(0, "elite"), node(1, "rest_site")]), 1)
        self.assertEqual(count([node(0, "elite")]), 0)  # nothing after it

    def test_copies_that_list_the_party_in_another_order_do_not_disagree_but_different_characters_do(self):
        owner = [{"ts": 1, "won": True, "party": ["A", "B"], "coop": {"i": 0, "with": [link("bob", 101, 1)]}}]
        back = {"101": {"i": 0, "with": [link("amy", 1, 1)]}}
        same = run_node(pair(owner, [{"ts": 101, "won": True, "party": ["B", "A"]}], back))
        self.assertEqual(same["disagree"], [False])
        other = run_node(pair(owner, [{"ts": 101, "won": True, "party": ["B", "C"]}], back))
        self.assertEqual(other["disagree"], [True])
        missing = run_node(pair(owner, [{"ts": 101, "won": True}], back))
        self.assertEqual(missing["disagree"], [False])  # a copy with no party list is not a disagreement
        swapped = run_node(pair(owner, [{"ts": 101, "won": True, "party": ["A", "B"]}], back))  # bob's copy puts him on A, the owner's says he is B
        self.assertEqual(swapped["disagree"], [True])

    def test_member_records_use_that_copys_own_seat_and_frame(self):
        # amy sits first in her copy, bob second; bob's copy lists the party the other way round.
        owner = [{"ts": 1, "won": True, "party": ["A", "B"], "coop": {"i": 0, "with": [link("bob", 101, 1)]},
                  "measured": [{"floor": 2, "turnPeakBySlot": [{"from": 0, "to": 1, "damage": 5, "block": 0}], "debuffsBySlot": [3, 1]}]}]
        bob = [{"ts": 101, "won": True, "party": ["B", "A"],
                "measured": [{"floor": 2, "turnPeakBySlot": [{"from": 0, "to": 1, "damage": 7, "block": 0}, {"from": 1, "to": 0, "damage": 99, "block": 0}], "debuffsBySlot": [9, 2]}]}]
        r = run_node(pair(owner, bob, {"101": {"i": 0, "with": [link("amy", 1, 1)]}}))
        rec = {row["key"]: row["cells"] for row in r["records"]}
        self.assertEqual([c["n"] for c in rec["enabledDamage"]], [5, 7])
        self.assertEqual([c["n"] for c in rec["debuffs"]], [3, 9])  # bob's own seat is 0, not 1
        self.assertEqual(r["lineups"][0]["chars"], ["A", "B"])  # the lineup still reads the owner's party order

    def test_favourites_sort_by_count_then_wins(self):
        def run(ts, won, cards):
            return {"ts": ts, "won": won, "party": ["A", "B"], "finalDeck": [{"id": c} for c in cards], "coop": {"i": 0, "with": [link("bob", ts + 100, 1)]}}
        owner = [run(1, True, ["X", "Y"]), run(2, False, ["X", "Z"]), run(3, True, ["Y", "Z"]), run(4, True, ["Z", "W"])]
        bob = [{"ts": o["ts"] + 100, "won": o["won"], "party": ["A", "B"]} for o in owner]
        r = run_node({**pair(owner, bob, {str(o["ts"] + 100): {"i": 1, "with": [link("amy", o["ts"], 0)]} for o in owner}), "coop": ["X", "Y", "Z", "W"]})
        self.assertEqual([c["id"] for c in r["fav"][0]], ["Z", "Y", "X", "W"])  # Z 3 runs; Y and X 2 each, Y won more; W (1 run) counts in a small team, last

    def test_the_pick_line_is_left_out_when_a_card_was_never_offered(self):
        never, offered = call(self.NONE, "api.partnersCardsHtml([{id: 'X', n: 2, wins: 1, offered: 0, picked: 0}])",
                              "api.partnersCardsHtml([{id: 'X', n: 2, wins: 1, offered: 2, picked: 1}])")
        self.assertNotIn("Pick", never)
        self.assertIn("Pick 50%", offered)

    def test_group_discovery_lists_each_set_of_two_or_three_other_players_once(self):
        def run(ts, *others):
            return {"ts": ts, "coop": {"i": 0, "with": [{"slug": s, "name": s.title(), "ts": ts, "i": n + 1} for n, s in enumerate(others)]}}
        runs = [run(1, "bob", "cy"), run(2, "cy", "bob"), run(3, "bob"), run(4, "bob", "cy", "dee"), run(5, "bob", "cy", "dee", "eve"), {"ts": 6}]
        r = run_node({**self.NONE, "profile": {"slug": "amy"}, "runsData": runs})
        self.assertEqual(sorted(g["key"] for g in r["groups"]), ["bob+cy", "bob+cy+dee"])  # 1 other player is a partner, 4 is too many

    def test_team_page_counts_only_games_with_exactly_this_group(self):
        P = ["IRONCLAD", "SILENT", "DEFECT"]
        dee = {"slug": "dee", "ts": 999, "i": 3}
        owner = [trio_run(1, True, P, 0, 101, 201, 1, 2), trio_run(2, True, P + ["NECROBINDER"], 0, 102, 202, 1, 2), trio_run(3, False, P + ["REGENT"], 0, 103, 203, 1, 2),
                 trio_run(4, True, P, 0, 104, 204, 1, 2)]
        owner[2]["coop"]["with"].append(dee)  # a third uploader joined run 3: not this group's game
        bob = [{"ts": 100 + t, "won": o["won"], "party": o["party"]} for t, o in zip(range(1, 5), owner)]
        cy = [{"ts": 200 + t, "won": o["won"], "party": o["party"]} for t, o in zip(range(1, 5), owner) if t != 4]  # run 4: cy's copy is missing
        back = lambda ts, i, o: {"with": [link("amy", o, 0)], "i": i}
        r = run_node({"owner": owner, "slugs": ["bob", "cy"], "coop": [], "members": {
            "bob": {"runs": bob, "coop": {str(100 + t): back(100 + t, 1, t) for t in range(1, 5)}},
            "cy": {"runs": cy, "coop": {str(200 + t): back(200 + t, 2, t) for t in range(1, 5)}}}})
        self.assertEqual((r["matched"], r["exact"]), ([1, 2, 3], [1, 2]))  # 3 matched, 2 with exactly this group
        self.assertEqual((r["unmatched"], r["unmatchedExact"]), (1, 1))  # run 4 is unmatched either way

    def test_team_page_renders_no_played_together_control(self):
        src = (ROOT / "js" / "partners.js").read_text(encoding="utf8")
        for gone in ("Played together", "Only this group", "data-partners-exact", "partnersExactOnly", "Includes games with other players"):
            self.assertNotIn(gone, src)

    def test_show_all_lists_every_lineup_when_there_are_more_than_eight(self):
        chars = ["C%d" % n for n in range(9)]
        owner = [{"ts": n + 1, "won": True, "party": ["A", "B", c], "coop": {"i": 0, "with": [link("bob", n + 101, 1), link("cy", n + 201, 2)]}} for n, c in enumerate(chars)]
        lineups = [{"chars": ["A", "B", c], "extras": [], "extraWho": [], "wins": 1, "losses": 0} for c in chars]
        few, many, fewer_btn = call(self.NONE,
            f"(partnersAllLineups = false, api.partnersLineupsHtml({json.dumps(lineups)}, ['amy', 'bob', 'cy']))",
            f"(partnersAllLineups = true, api.partnersLineupsHtml({json.dumps(lineups)}, ['amy', 'bob', 'cy']))",
            f"(partnersAllLineups = false, api.partnersLineupsHtml({json.dumps(lineups[:8])}, ['amy', 'bob', 'cy']))")
        self.assertEqual((few.count("<tr>") - 1, many.count("<tr>") - 1), (8, 9))
        self.assertIn("Show all 9 lineups", few)
        self.assertIn("Show fewer", many)
        self.assertNotIn("data-partners-lineups", fewer_btn)  # 8 or fewer: no button


def chest(floor, who, got_seat, seats=2, **kw):
    """One logged award of one relic that the seats in `who` rolled for; got_seat won it."""
    rolls = [{"relic": 0, "who": who, "rounds": []}] if len(who) > 1 else []
    return {"floor": floor, "relics": ["X"], "votes": [0 if s in who else -1 for s in range(seats)],
            "got": [got_seat], "rolls": rolls, **kw}


class Rolls(unittest.TestCase):
    """Run 1: amy and bob. Seats are each copy's own: amy's copy lists amy first, bob's may list bob first."""

    def rolls(self, mine=None, theirs=None, amy_seat=0, bob_view=(1, 0)):
        bob_seat, amy_in_bobs = bob_view
        o = {"ts": 1, "won": True, "coop": {"i": amy_seat, "with": [link("bob", 101, 1 - amy_seat if amy_seat is not None else 1)]}}
        b = {"ts": 101, "won": True}
        if mine is not None:
            o["relicRolls"] = mine
        if theirs is not None:
            b["relicRolls"] = theirs
        return run_node(pair([o], [b], {"101": {"i": bob_seat, "with": [link("amy", 1, amy_in_bobs)]}}))["rolls"]

    def test_two_copies_of_one_run_count_once(self):
        log = [chest(9, [0, 1], 0)]
        self.assertEqual(self.rolls(log, log), [{"won": 1, "lost": 0}, {"won": 0, "lost": 1}])

    def test_copies_with_different_seat_orders(self):
        # In bob's copy bob is seat 0 and amy seat 1: the second floor is only in his copy, and bob won it.
        got = self.rolls([chest(9, [0, 1], 0)], [chest(9, [0, 1], 1), chest(20, [0, 1], 0)], bob_view=(0, 1))
        self.assertEqual(got, [{"won": 1, "lost": 1}, {"won": 1, "lost": 1}])

    def test_three_players_with_one_out(self):
        # amy, bob and a stranger at seat 2: the stranger beat amy, bob was not in that roll.
        got = self.rolls([chest(9, [0, 2], 2, seats=3), chest(20, [0, 1, 2], 1, seats=3)])
        self.assertEqual(got, [{"won": 0, "lost": 2}, {"won": 1, "lost": 0}])

    def test_only_the_partners_copy_has_a_log(self):
        self.assertEqual(self.rolls(None, [chest(9, [0, 1], 1)]), [{"won": 0, "lost": 1}, {"won": 1, "lost": 0}])

    def test_a_copy_with_an_unknown_seat_is_skipped(self):
        log = [chest(9, [0, 1], 0)]
        self.assertEqual(self.rolls(log, None, amy_seat=None), [None, None])
        self.assertEqual(self.rolls(log, [chest(9, [0, 1], 1)], amy_seat=None, bob_view=(1, 0)),
                         [{"won": 0, "lost": 1}, {"won": 1, "lost": 0}])

    def test_blitz_two_rounds_on_one_floor_both_count(self):
        log = [chest(9, [0, 1], 0, blitz=True), chest(9, [0, 1], 1, blitz=True, round=1)]
        self.assertEqual(self.rolls(log), [{"won": 1, "lost": 1}, {"won": 1, "lost": 1}])

    def test_no_log_hides_the_row_and_a_log_with_no_roll_shows_zero(self):
        self.assertEqual(self.rolls(), [None, None])
        self.assertEqual(self.rolls([chest(9, [0], 0)]), [{"won": 0, "lost": 0}] * 2)
        none, zero, some = call(pair([], [], {}), "api.partnersRollsRow([null, null])",
                                "api.partnersRollsRow([{won: 0, lost: 0}, null])", "api.partnersRollsRow([{won: 2, lost: 1}, {won: 1, lost: 2}])")
        self.assertEqual(none, "")
        self.assertIn('aria-label="0 won, 0 lost">0–0</b>', zero)
        self.assertIn('aria-label="2 won, 1 lost">2–1</b>', some)
        self.assertIn("Rock paper scissors<small>won–lost</small>", some)


# The real matching and partnersRolls over many runs, one node call. Per run: [matched runs, cells].
ROLL_RUNS = """(S => S.map(s => {
  const coops = new Map(s.slugs.map(x => [x, s.members[x].coop]));
  const copies = new Map(s.slugs.map(x => [x, new Map(s.members[x].runs.map(r => [r.ts, r]))]));
  const m = api.partnersTeamMatch(api.partnersTeamLinks(s.owner, s.slugs), "amy", s.slugs, coops, copies);
  return [m.matched.length, api.partnersRolls(m.matched, s.slugs.length + 1)];
}))"""


def made_up_run(rng, ts):
    """One run generated from the truth: who sat in the party, every chest and who won each roll. Returns
    (its copies for the page, the won/lost each team member should get). Every copy lists the party in its
    own order and may miss chests or the whole log; a party member can be someone not on the team."""
    slugs = ["bob", "cy", "dee"][:rng.randint(1, 3)]
    team = ["amy", *slugs]
    party = team + [f"stranger{n}" for n in range(rng.randint(len(team), 4) - len(team))]
    blitz = rng.random() < 0.3
    chests = []  # (floor, award, [(players in the roll, winner)])
    for floor in sorted(rng.sample(range(2, 40), rng.randint(1, 4))):
        for award in range(2 if blitz else 1):
            rolls, free = [], rng.sample(party, len(party))
            while len(free) > 1 and rng.random() < 0.6:
                size = rng.randint(2, len(free))
                who, free = free[:size], free[size:]
                rolls.append((who, rng.choice(who)))
            chests.append((floor, award, rolls))
    orders = {s: rng.sample(party, len(party)) for s in team}
    stamp = {s: ts + n for n, s in enumerate(team)}
    copies, logged = {}, set()
    for slug in team:
        order = orders[slug]
        mine = []
        for n, (floor, award, rolls) in enumerate(chests):
            if rng.random() < 0.35:
                continue
            logged.add(n)
            got = [order.index(winner) for _, winner in rolls] or [-1]
            mine.append({"floor": floor, **({"blitz": True} if blitz else {}), **({"round": 1} if award else {}),
                         "relics": ["X"] * len(got), "got": got,
                         "rolls": [{"relic": i, "who": sorted(order.index(p) for p in who), "rounds": []}
                                   for i, (who, _) in enumerate(rolls)]})
        copies[slug] = {"ts": stamp[slug], "won": True, **({"relicRolls": mine} if mine else {})}
    coop = {s: {"i": orders[s].index(s), "with": [link(t, stamp[t], orders[s].index(t)) for t in team if t != s]}
            for s in team}
    payload = {"owner": [{**copies["amy"], "coop": coop["amy"]}], "slugs": slugs,
               "members": {s: {"runs": [copies[s]], "coop": {str(stamp[s]): coop[s]}} for s in slugs}}
    cells = [None] * len(team)
    if logged:
        rolled = [roll for n in logged for roll in chests[n][2]]
        cells = [{"won": sum(w == s for who, w in rolled if s in who),
                  "lost": sum(w != s for who, w in rolled if s in who)} for s in team]
    return payload, cells


class GeneratedRolls(unittest.TestCase):
    def test_won_and_lost_match_the_generated_truth(self):
        rng = random.Random(20260701)
        runs = [made_up_run(rng, 1000 * n) for n in range(1, 401)]
        got = call(pair([], [], {}), f"{ROLL_RUNS}({json.dumps([p for p, _ in runs])})")[0]
        self.assertEqual(got, [[1, cells] for _, cells in runs])
        self.assertTrue(any(c is None for _, cells in runs for c in cells))  # a run no copy logged
        self.assertGreater(sum(c["won"] for _, cells in runs for c in cells if c), 100)


def node(act, floor, kind, enc=None, hp=None, **kw):
    n = {"act": act, "floor": floor, "type": kind, "enc": enc}
    if hp is not None:
        n["hpAfter"] = hp
    n.update(kw)
    return n


def end(room, abandoned=False, room_type="boss", enc=None, event=None):
    return {"abandoned": abandoned, "room_type": room_type, "room_id": room, "killed_by_encounter": enc, "killed_by_event": event}


def duo(owner_tl, bob_tl=None, won=False, end_block=None, bob_end=None, party=("A", "B"), asc=5, bob_asc=None, seats=True, extra=None):
    """One shared run: amy (seat 0, timeline owner_tl, bob's seat kept in partySeats) and bob's own copy."""
    o = {"ts": 1, "won": won, "asc": asc, "party": list(party), "timeline": owner_tl, "coop": {"i": 0, "with": [link("bob", 101, 1)]}}
    if seats:
        o["partySeats"] = [None, {"timeline": bob_tl if bob_tl is not None else owner_tl}]
    if end_block is not None:
        o["end"] = end_block
    o.update(extra or {})
    b = {"ts": 101, "won": won, "asc": asc if bob_asc is None else bob_asc, "party": list(party), "timeline": bob_tl if bob_tl is not None else owner_tl}
    if bob_end is not None:
        b["end"] = bob_end
    return run_node(pair([o], [b], {"101": {"i": 1, "with": [link("amy", 1, 0)]}}))


def wipe(floor_hp=0):
    return [node(1, 0, "monster", "ENC.A", 40), node(3, 40, "boss", "BOSS.ONE", floor_hp)]


class Extras(unittest.TestCase):
    def test_a10_stage_one_won_then_stage_two_lost(self):
        tl = [node(3, 40, "boss", "BOSS.ONE", 30), node(3, 41, "boss", "BOSS.TWO", 0)]
        r = duo(tl, end_block=end("BOSS.TWO"))
        self.assertEqual(r["bosses"], {"rows": [{"enc": "BOSS.ONE", "fought": 1, "won": 1, "unknown": 0}, {"enc": "BOSS.TWO", "fought": 1, "won": 0, "unknown": 0}], "unknown": 0})
        self.assertEqual(r["combatConflict"], [False])

    def test_a10_both_stages_won_and_a_won_run_counts_the_last_boss(self):
        tl = [node(3, 40, "boss", "BOSS.ONE", 30), node(3, 41, "boss", "BOSS.TWO", 20)]
        r = duo(tl, won=True, end_block=end(None, room_type=None))
        self.assertEqual([(x["enc"], x["won"]) for x in r["bosses"]["rows"]], [("BOSS.ONE", 1), ("BOSS.TWO", 1)])

    def test_final_boss_fought_counts_every_visit_and_the_rate_leaves_unknowns_out(self):
        def mk(ts, tl, e=None):
            o = {"ts": ts, "won": False, "party": ["A", "B"], "timeline": tl, "partySeats": [None, {"timeline": tl}], "coop": {"i": 0, "with": [link("bob", ts + 100, 1)]}}
            return o, {"ts": ts + 100, "won": False, "party": ["A", "B"], "timeline": tl}
        won = [node(3, 40, "boss", "BOSS.QUEEN", 9), node(3, 41, "rest_site", None, 9)]
        pairs = [mk(1, won), mk(2, won), mk(3, won), mk(4, [node(3, 40, "boss", "BOSS.QUEEN", 0)])]  # the last: lost, no end block
        r = run_node(pair([o for o, _ in pairs], [b for _, b in pairs], {str(ts + 100): {"i": 1, "with": [link("amy", ts, 0)]} for ts in (1, 2, 3, 4)}))
        self.assertEqual(r["bosses"], {"rows": [{"enc": "BOSS.QUEEN", "fought": 4, "won": 3, "unknown": 1}], "unknown": 1})
        row = r["bosses"]["rows"][0]
        self.assertEqual(round(row["won"] / (row["fought"] - row["unknown"]) * 100), 100)

    def test_older_records_without_end_leave_a_death_unknown_but_progress_still_counts(self):
        r = duo([node(3, 40, "boss", "BOSS.ONE", 0)])
        self.assertEqual(r["bosses"], {"rows": [{"enc": "BOSS.ONE", "fought": 1, "won": 0, "unknown": 1}], "unknown": 1})
        self.assertEqual(r["lethal"], [])  # a final boss is only in Final bosses
        later = duo([node(3, 40, "boss", "BOSS.ONE", 10), node(3, 41, "rest_site", None, 10)])
        self.assertEqual(later["bosses"]["rows"], [{"enc": "BOSS.ONE", "fought": 1, "won": 1, "unknown": 0}])

    def test_no_encounter_is_in_both_final_bosses_and_most_lethal(self):
        tl = [node(1, 0, "monster", "ENC.A", 9), node(2, 20, "boss", "BOSS.ACT2", 9), node(3, 40, "boss", "BOSS.ONE", 30), node(3, 41, "boss", "BOSS.TWO", 0)]
        r = duo(tl, end_block=end("BOSS.TWO"))
        final = {x["enc"] for x in r["bosses"]["rows"]}
        lethal = {x["enc"] for x in r["lethal"]}
        self.assertEqual(final, {"BOSS.ONE", "BOSS.TWO"})
        self.assertEqual(lethal, {"ENC.A", "BOSS.ACT2"})  # act 1 and 2 fights stay
        self.assertEqual(final & lethal, set())

    def test_missing_hp_is_unknown_never_zero(self):
        # the owner's HP is explicit 0 but bob's seat has no HP recorded: no wipe can be confirmed
        owner = [node(3, 40, "boss", "BOSS.ONE", 0)]
        bob = [node(3, 40, "boss", "BOSS.ONE")]
        r = duo(owner, bob, end_block=end("BOSS.ONE"), bob_end=end("BOSS.ONE"), extra={"partySeats": [None, {"timeline": bob}]})
        self.assertEqual(r["bosses"], {"rows": [{"enc": "BOSS.ONE", "fought": 1, "won": 0, "unknown": 1}], "unknown": 1})
        full = duo(owner, [node(3, 40, "boss", "BOSS.ONE", 0)], end_block=end("BOSS.ONE"))
        self.assertEqual(full["bosses"]["rows"], [{"enc": "BOSS.ONE", "fought": 1, "won": 0, "unknown": 0}])

    def test_abandoned_is_not_charged(self):
        r = duo(wipe(), end_block=end("BOSS.ONE", abandoned=True))
        self.assertEqual(r["bosses"], {"rows": [], "unknown": 0})  # abandoned there: left out of the table
        self.assertEqual([x["enc"] for x in r["lethal"]], ["ENC.A"])  # the visit abandoned there is left out of both tables

    def test_the_same_encounter_fought_twice_charges_only_the_occurrence_the_run_ended_in(self):
        tl = [node(1, 0, "monster", "ENC.A", 9), node(1, 1, "monster", "ENC.A", 0)]  # won first, died second
        e = end("ENC.A", room_type="monster", enc="ENC.A")
        r = duo(tl, end_block=e, bob_end=e)
        self.assertEqual([(x["enc"], x["fought"], x["ended"], x["unknown"], x["rate"]) for x in r["lethal"]], [("ENC.A", 2, 1, 0, 0.5)])
        self.assertEqual((r["combatConflict"], r["disagree"]), ([False], [False]))

    def test_an_elite_beaten_early_and_fatal_later_with_agreeing_copies(self):
        tl = [node(1, 6, "elite", "ENC.EEL", 40), node(1, 10, "monster", "ENC.A", 30), node(1, 14, "elite", "ENC.EEL", 0)]
        e = end("ENC.EEL", room_type="elite", enc="ENC.EEL")
        r = duo(tl, end_block=e, bob_end=e)
        self.assertEqual((r["combatConflict"], r["disagree"]), ([False], [False]))
        self.assertEqual([(x["enc"], x["fought"], x["ended"], x["unknown"], x["rate"]) for x in r["lethal"] if x["enc"] == "ENC.EEL"], [("ENC.EEL", 2, 1, 0, 0.5)])

    def test_a_fight_in_an_unknown_room_is_a_fight(self):
        tl = [node(1, 0, "unknown", "ENCOUNTER.Q_ELITE", 9), node(1, 1, "unknown", "EVENT.X", 9),
              node(1, 2, "unknown", "ENCOUNTER.R", 0)]
        e = end("ENCOUNTER.R", room_type="monster", enc="ENCOUNTER.R")
        r = duo(tl, end_block=e, bob_end=e)
        self.assertEqual([(x["enc"], x["type"], x["fought"], x["ended"]) for x in r["lethal"]],
                         [("ENCOUNTER.R", "monster", 1, 1), ("ENCOUNTER.Q_ELITE", "elite", 1, 0)])
        self.assertEqual(r["combatConflict"], [False])

    def test_a_death_outside_combat_is_not_charged_to_the_last_fight(self):
        tl = [node(1, 0, "monster", "ENC.A", 40), node(1, 1, "unknown", "EVENT.X", 0)]
        r = duo(tl, end_block=end("EVENT.X", room_type="event", event="EVENT.X"))
        row = r["lethal"][0]
        self.assertEqual((row["enc"], row["fought"], row["ended"], row["unknown"]), ("ENC.A", 1, 0, 0))

    def test_a_combat_death_is_charged_once_with_its_rate(self):
        r = duo([node(1, 0, "monster", "ENC.A", 10), node(1, 1, "elite", "ENC.E", 0)], end_block=end("ENC.E", room_type="elite", enc="ENC.E"))
        self.assertEqual([(x["enc"], x["fought"], x["ended"], x["rate"]) for x in r["lethal"]], [("ENC.E", 1, 1, 1.0), ("ENC.A", 1, 0, 0.0)])

    def test_a_lost_run_without_end_leaves_its_last_fight_not_known(self):
        r = duo([node(1, 0, "monster", "ENC.A", 10), node(1, 1, "monster", "ENC.B", 0)])  # lost, no end block
        by = {x["enc"]: x for x in r["lethal"]}
        self.assertEqual((by["ENC.B"]["ended"], by["ENC.B"]["unknown"], by["ENC.B"]["rate"]), (0, 1, None))
        self.assertEqual((by["ENC.A"]["ended"], by["ENC.A"]["unknown"]), (0, 0))  # the run went on past it

    def test_lethal_sorts_by_ended_then_rate_then_not_known_then_fought(self):
        def mk(ts, tl, e=None):
            o = {"ts": ts, "won": False, "party": ["A", "B"], "timeline": tl, "partySeats": [None, {"timeline": tl}], "coop": {"i": 0, "with": [link("bob", ts + 100, 1)]}}
            if e:
                o["end"] = e
            return o, {"ts": ts + 100, "won": False, "party": ["A", "B"], "timeline": tl}
        pairs = [mk(1, [node(1, 0, "monster", "ENC.C", 9), node(1, 1, "monster", "ENC.E", 0)], end("ENC.E", room_type="monster", enc="ENC.E")),
                 mk(2, [node(1, 0, "monster", "ENC.C", 9), node(1, 1, "monster", "ENC.U", 0)]),
                 mk(3, [node(1, 0, "monster", "ENC.C", 9), node(1, 1, "monster", "ENC.C", 0)])]
        r = run_node(pair([o for o, _ in pairs], [b for _, b in pairs], {str(ts + 100): {"i": 1, "with": [link("amy", ts, 0)]} for ts in (1, 2, 3)}))
        self.assertEqual([(x["enc"], x["ended"], x["unknown"], x["fought"]) for x in r["lethal"]],
                         [("ENC.E", 1, 0, 1), ("ENC.C", 0, 1, 4), ("ENC.U", 0, 1, 1)])

    def test_an_event_fight_is_charged_by_its_fight_id(self):
        tl = [node(1, 1, "unknown", "EVENT.X", 0, fight="ENC.EV")]
        r = duo(tl, end_block=end("EVENT.X", room_type="event", enc="ENC.EV"))
        self.assertEqual([(x["enc"], x["ended"]) for x in r["lethal"]], [("ENC.EV", 1)])

    def test_conflicting_copies_are_unknown_and_listed(self):
        # the owner's copy shows the run going on past the boss; bob's end block says it ended there
        owner = [node(3, 40, "boss", "BOSS.ONE", 0), node(3, 41, "rest_site", None, 0)]
        r = duo(owner, [owner[0]], bob_end=end("BOSS.ONE"))  # bob's own timeline stops at the boss
        self.assertEqual(r["combatConflict"], [True])
        self.assertEqual(r["bosses"], {"rows": [{"enc": "BOSS.ONE", "fought": 1, "won": 0, "unknown": 1}], "unknown": 1})
        # copies naming different bosses at one floor: the run is out of the table and listed
        d = duo([node(3, 40, "boss", "BOSS.ONE", 0)], [node(3, 40, "boss", "BOSS.TWO", 0)], extra={"partySeats": [None, {"timeline": [node(3, 40, "boss", "BOSS.ONE", 0)]}]})
        self.assertEqual((d["bosses"], d["combatConflict"]), ({"rows": [], "unknown": 0}, [True]))
        e = duo(wipe(), end_block=end("BOSS.ONE"), bob_end=end("ENC.A", room_type="monster"))
        self.assertEqual(e["combatConflict"], [True])

    def test_an_end_block_that_does_not_match_its_own_timeline_is_unknown_and_listed(self):
        # the first version of the conflict fixture: one timeline with progress past the boss, an end block naming the boss
        owner = [node(3, 40, "boss", "BOSS.ONE", 0), node(3, 41, "rest_site", None, 0)]
        r = duo(owner, owner, end_block=end("BOSS.ONE"))
        self.assertEqual(r["combatConflict"], [True])
        self.assertEqual(r["bosses"], {"rows": [{"enc": "BOSS.ONE", "fought": 1, "won": 0, "unknown": 1}], "unknown": 1})

    def test_conflicting_end_blocks_never_give_a_confirmed_win(self):
        # the owner's copy shows the run going on past the boss and its end names a later room; bob's copy says it ended at the boss
        tl = [node(3, 40, "boss", "BOSS.ONE", 0), node(3, 41, "rest_site", None, 0)]
        r = duo(tl, [tl[0]], end_block=end("REST", room_type="rest_site"), bob_end=end("BOSS.ONE"))
        self.assertEqual(r["bosses"], {"rows": [{"enc": "BOSS.ONE", "fought": 1, "won": 0, "unknown": 1}], "unknown": 1})
        self.assertEqual(r["combatConflict"], [True])
        # the same progress with agreeing end blocks naming a later room is a plain win
        ok = duo(tl, end_block=end("REST", room_type="rest_site"), bob_end=end("REST", room_type="rest_site"))
        self.assertEqual(ok["bosses"]["rows"], [{"enc": "BOSS.ONE", "fought": 1, "won": 1, "unknown": 0}])

    def test_hp_known_false_from_the_real_parser_is_never_a_death(self):
        import sys
        sys.path.insert(0, str(ROOT))
        import run as parser

        def parsed(**stats):
            raw = {"start_time": 1700000001, "run_time": 1200, "ascension": 3, "win": False, "was_abandoned": False,
                   "killed_by_encounter": "ENCOUNTER.BOSS", "seed": "S", "build_id": "v0.99.1", "game_mode": "standard",
                   "players": [{"character": "CHARACTER.IRONCLAD", "deck": [], "relics": []}],
                   "map_point_history": [[], [], [{"map_point_type": "boss", "rooms": [{"room_type": "boss", "model_id": "ENCOUNTER.BOSS", "monster_ids": ["M"]}],
                                          "player_stats": [stats]}]]}
            return parser.parse_run_data(raw)
        missing = parsed(max_hp=80)                    # the save has no HP for the seat
        self.assertIs(missing["timeline"][0]["hpKnown"], False)
        r = duo(missing["timeline"], end_block=missing["end"])
        self.assertEqual((r["bosses"], [(x["ended"], x["unknown"]) for x in r["lethal"]]), ({"rows": [{"enc": "ENCOUNTER.BOSS", "fought": 1, "won": 0, "unknown": 1}], "unknown": 1}, []))
        known = parsed(current_hp=0, max_hp=80)         # a recorded 0 is a death
        self.assertIs(known["timeline"][0]["hpKnown"], True)
        k = duo(known["timeline"], end_block=known["end"])
        self.assertEqual(k["bosses"]["rows"], [{"enc": "ENCOUNTER.BOSS", "fought": 1, "won": 0, "unknown": 0}])

    def test_copies_disagreeing_on_ascension_are_listed(self):
        self.assertEqual(duo(wipe(), asc=5, bob_asc=6)["disagree"], [True])
        self.assertEqual(duo(wipe(), asc=5, bob_asc=5)["disagree"], [False])

    def test_ascension_range_single_value_and_dread(self):
        def runs(*ascs):
            owner = [{"ts": i + 1, "won": True, "party": ["A", "B"], "asc": a[0], "mode": a[1], "coop": {"i": 0, "with": [link("bob", i + 101, 1)]}} for i, a in enumerate(ascs)]
            bob = [{"ts": i + 101, "won": True, "party": ["A", "B"], "asc": a[0], "mode": a[1]} for i, a in enumerate(ascs)]
            return run_node(pair(owner, bob, {str(i + 101): {"i": 1, "with": [link("amy", i + 1, 0)]} for i in range(len(ascs))}))
        self.assertEqual(runs((3, None), (10, None), (5, None))["ascHtml"], "A3 to A10")
        self.assertEqual(runs((4, None), (4, None))["ascHtml"], "A4")
        self.assertEqual(runs((3, None), (10, "dread"))["ascHtml"], "A3 <dread/>")
        self.assertEqual(runs((10, "dread"))["ascHtml"], "<dread/>")
        self.assertEqual([l["asc"] for l in runs((3, None), (7, None))["lineups"]], [{"min": 3, "max": 7, "dread": False}])


if __name__ == "__main__":
    unittest.main()
