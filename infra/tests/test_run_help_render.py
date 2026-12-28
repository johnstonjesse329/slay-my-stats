"""Render tests for js/run-help.js (the Suggestions section): run in node with the few globals the file needs stubbed.

    infra\\.venv\\Scripts\\python.exe -m unittest tests.test_run_help_render   (from infra/)
"""
import json
import re
import shutil
import subprocess
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
NODE = shutil.which("node")

HARNESS = r"""
const fs = require("fs"), vm = require("vm");
const ctx = { console, MAP_TYPE_NAMES: { Monster: "Fight", Elite: "Elite", Unknown: "?" }, DATA: {}, document: {},
  escapeHtml: s => String(s).replace(/</g, "&lt;"), fmtCardLabel: id => id.replace(/^CARD\./, ""), fmtRelicLabel: id => id.replace(/^RELIC\./, ""),
  titleCaseId: id => String(id), cardPopAttrs: () => "", nodeIconHtml: key => `<icon:${key}>`, keepBarsHtml: () => "<bars>", fmtInt: n => Number(n).toLocaleString(), isPhone: () => !!input.phone };
vm.createContext(ctx);
const input = JSON.parse(fs.readFileSync(0, "utf8"));
const src = fs.readFileSync(process.argv[1], "utf8") + "\nthis.out = { floor: helpFloorHtml, panel: helpPanelHtml, tags: helpFloorTags, plan: helpTipHtml };";
vm.runInContext(src, ctx);
const o = ctx.out;
console.log(JSON.stringify({ floor: o.floor(input.run, input.floor, input.entries), tags: o.tags(input.run, input.node), plan: o.plan(input.run, input.node), panel: o.panel(input.run) }));
"""


def render(run, floor, entries, node=None, phone=False):
    out = subprocess.run([NODE, "-e", HARNESS, str(REPO / "js" / "run-help.js")], input=json.dumps(
        {"run": run, "floor": floor, "entries": entries, "node": node or {"floor": floor - 1},
         "phone": phone}),
        capture_output=True, text=True, encoding="utf-8", check=True)
    return json.loads(out.stdout)


def table(panel):
    """The summary table of a panel as {row label: (screens, followed cell)}."""
    return {m[0]: (m[1], m[2]) for m in re.findall(r'<tr[^>]*><th scope="row">([^<]*)</th><td>([^<]*)</td><td>([^<]*)</td></tr>', panel)}


@unittest.skipUnless(NODE, "node is not installed")
class RunHelpRender(unittest.TestCase):
    CARD = {"kind": "card", "floor": 2, "asked": True, "options": [{"id": "CARD.A"}, {"id": "CARD.B"}],
            "taken": ["CARD.A"], "call": {"src": "bot", "pick": 0}, "followedCall": True}

    def test_a_one_card_shop_stays_when_asked_on_or_bought_from(self):
        def tags(**extra):
            shop = {"kind": "shop", "floor": 2, "options": [{"id": "CARD.A"}], "taken": [], "modTaken": [],
                    "call": {"src": "bot", "pick": -1}, **extra}
            return render({"help": [shop]}, 2, [shop])["panel"].count('class="run-help-floor-n"')
        self.assertEqual(tags(asked=True), 1)
        self.assertEqual(tags(asked=False), 0)
        self.assertEqual(tags(asked=False, taken=["RELIC.X"], modTaken=["RELIC.X"]), 1)

    def test_no_source_label_anywhere_and_both_sources_look_the_same(self):
        out = {}
        for src in ("bot", "ours"):
            r = render({"help": [dict(self.CARD, call={"src": src, "pick": 0})]}, 2, [dict(self.CARD, call={"src": src, "pick": 0})],
                       node={"floor": 1})
            for key in ("floor", "tags", "panel"):
                self.assertNotIn("Bot", r[key], (src, key))
                self.assertNotIn("Slay My Stats", r[key], (src, key))
                self.assertNotIn("run-help-src", r[key], (src, key))
            out[src] = r
        self.assertEqual(out["bot"], out["ours"])  # the source is not drawn at all

    def test_the_shown_pick_is_drawn_as_a_suggested_green_pick(self):
        html = render({}, 2, [dict(self.CARD, taken=["CARD.B"], followedCall=False)])["floor"]
        body = html.split('class="run-help-floor-body"')[1]
        self.assertRegex(body, r'run-help-opt-green[^>]*>CARD\.A|run-help-opt-green[^>]*>A')
        self.assertNotRegex(body, r'run-help-opt-green[^>]*>B')

    def test_skip_pick_is_the_green_skip_pill(self):
        entry = dict(self.CARD, skip=True, taken=["CARD.A"], call={"src": "ours", "pick": -1}, followedCall=False)
        html = render({}, 2, [entry])["floor"]
        self.assertRegex(html, r'run-help-opt-green[^>]*>Skip</span>')
        self.assertIn("Went another way", html)

    def test_a_map_option_with_no_known_node_type_is_the_unknown_room_icon(self):
        entry = {"kind": "map_pick", "clicks": 0, "floor": 3, "act": 0, "asked": False, "options": [[1, 1], [1, 2]], "taken": "1_2",
                 "call": {"src": "bot", "pick": 1}, "followedCall": True}
        run = {"maps": [{"act": 0, "nodes": [[1, 2, "Monster", []]]}]}
        html = render(run, 3, [entry])["floor"]
        self.assertNotIn("Node", html)  # no word; the option keeps its place as the "?" room icon
        self.assertEqual(html.count("<icon:unknown>"), 1)  # listed on the open line, in position (the closed line holds only what was taken)
        self.assertLess(html.index("<icon:unknown>"), html.rindex("Fight"))  # keeps its position

    def test_a_screen_is_one_line_with_the_verdict_before_its_options(self):
        body = render({}, 2, [self.CARD])["floor"].split('class="run-help-floor-body"')[1]
        self.assertEqual(len(re.findall(r'class="run-help-entry[ "]', body)), 1)
        self.assertLess(body.index("Followed"), body.index("run-help-opt"))
        self.assertNotIn("run-help-entry-top\"></div>", body)

    def test_an_old_entry_has_no_tag_and_keeps_its_bars(self):
        call = {"model": 1, "pick": 0, "bars": 2, "conf": 0.5, "take": [0.5, 0.2], "skip": 0.3}
        html = render({}, 2, [dict(self.CARD, call=call, followedCall=None)])["floor"]
        self.assertNotIn('class="run-help-src"', html)
        self.assertIn("<bars>", html)

    def test_floor_tile_has_only_the_verdict(self):
        tags = render({"help": [dict(self.CARD)]}, 2, [], node={"floor": 1})["tags"]
        self.assertIn("Card ✓", tags)
        self.assertEqual(render({"help": [dict(self.CARD)]}, 2, [], node={"floor": 5})["tags"], "")  # another floor

    def test_went_another_way_names_the_advised_option_and_followed_does_not(self):
        missed = dict(self.CARD, taken=["CARD.B"], followedCall=False)  # advised A, took B
        r = render({}, 2, [missed])["floor"]
        body = r.split('class="run-help-floor-body"')[1]
        self.assertIn("Went another way · suggested A</span>", body)
        self.assertEqual(r.count("Went another way · suggested A"), 2)  # the open line and the closed summary
        skip = dict(self.CARD, skip=True, call={"src": "bot", "pick": -1}, followedCall=False)
        self.assertIn("Went another way · suggested Skip</span>", render({}, 2, [skip])["floor"])
        node = {"kind": "map_pick", "floor": 3, "act": 0, "options": [[1, 1], [1, 2]], "taken": "1_1", "clicks": 1,
                "call": {"src": "bot", "pick": 1}, "followedCall": False}
        run = {"maps": [{"act": 0, "nodes": [[1, 1, "Elite", []], [1, 2, "Monster", []]]}]}
        self.assertIn("Went another way · suggested Fight</span>", render(run, 3, [node])["floor"])  # the room name the pills show
        followed = render({}, 2, [self.CARD])["floor"]
        self.assertNotIn("Went another way", followed)
        self.assertNotRegex(followed, r"Followed ·")
        old = render({}, 2, [{"kind": "card", "floor": 2, "options": [{"id": "CARD.A", "mark": "green"}], "taken": ["CARD.B"],
                              "followed": False}])["floor"]
        self.assertNotIn("Went another way ·", old)  # old entries are unchanged
        tile = render({"help": [missed]}, 2, [], node={"floor": 1})["tags"]
        self.assertIn("Card ✗</span>", tile)  # labelled, no taken name

    def test_tooltip_section_lists_each_judged_decision_route_first(self):
        missed = dict(self.CARD, taken=["CARD.B"], followedCall=False)  # advised A, took B
        node = {"floor": 1}
        html = render({"help": [missed]}, 2, [], node=node)["plan"]
        self.assertIn("Suggested by Slay My Stats", html)
        self.assertIn('Card \u00b7 A <span class="nt-help-verdict run-help-no">\u2717 Player took B</span>', html)
        self.assertNotIn("nt-glow", html)
        self.assertIn('\u2713 Followed</span>', render({"help": [dict(self.CARD)]}, 2, [], node=node)["plan"])
        skipped = dict(self.CARD, taken=[], followedCall=False)
        self.assertIn("\u2717 Player took nothing", render({"help": [skipped]}, 2, [], node=node)["plan"])
        self.assertEqual(render({"help": [dict(self.CARD)]}, 2, [], node={"floor": 5})["plan"], "")  # no judged decision: no section

    def test_tooltip_section_names_the_route_and_what_was_taken(self):
        node_entry = {"kind": "map_pick", "clicks": 1, "floor": 3, "act": 0, "options": [[1, 1], [1, 2]], "taken": "1_1",
                      "call": {"src": "bot", "pick": 1}, "followedCall": False}
        card = dict(self.CARD, floor=4)
        run = {"maps": [{"act": 0, "nodes": [[1, 1, "Elite", []], [1, 2, "Monster", []]]}], "help": [card, node_entry]}
        html = render(run, 4, [], node={"floor": 3})["plan"]
        self.assertIn("Route \u00b7 Fight <span", html)
        self.assertIn("\u2717 Player took Elite</span>", html)
        self.assertLess(html.index("Route"), html.index("Card"))  # Route first
        ok = dict(node_entry, taken="1_2", followedCall=True)
        self.assertIn("Route \u00b7 Fight <span", render(dict(run, help=[ok]), 3, [], node={"floor": 3})["plan"])

    def test_tooltip_names_route_nodes_by_room_type(self):
        nodes = [[1, 1, "Elite", []], [1, 2, "Monster", []], [1, 3, "Monster", []], [1, 4, "Unknown", []]]
        entry = lambda pick, taken, ok: {"kind": "map_pick", "clicks": 1, "floor": 3, "options": ["1_1", "2_1", "3_1", "4_1"], "taken": taken,
                                         "call": {"src": "bot", "pick": pick}, "followedCall": ok}  # no act on the entry
        run = lambda e, maps=[{"act": 0, "nodes": nodes}]: {"maps": maps, "help": [e]}
        got = lambda e, **kw: render(run(e, **kw), 3, [], node={"floor": 3})["plan"]
        self.assertIn("Route \u00b7 Elite <span", got(entry(0, "4_1", False)))
        self.assertIn("\u2717 Player took Event</span>", got(entry(0, "4_1", False)))
        self.assertIn("Route \u00b7 Fight (left) <span", got(entry(1, "3_1", False)))  # same type: position tells them apart
        self.assertIn("\u2717 Player took Fight (right)</span>", got(entry(1, "3_1", False)))
        self.assertIn("Route \u00b7 Fight <span", got(entry(1, "2_1", True)))  # followed: the type only
        self.assertIn("Route \u00b7 Node", got(entry(1, "3_1", False), maps=[]))  # no act map: today's text

    def test_a_map_move_sits_on_the_tile_of_the_room_it_went_to(self):
        entry = {"kind": "map_pick", "clicks": 1, "floor": 3, "options": ["1_1", "2_1"], "taken": "2_1", "call": {"src": "bot", "pick": 1}, "followedCall": True}
        run = {"maps": [{"act": 0, "nodes": [[1, 1, "Elite", []], [1, 2, "Monster", []]]}], "help": [entry]}
        for floor, want in ((2, False), (3, True), (4, False)):  # tile floor 3 (F4) is the room reached
            r = render(run, 3, [], node={"floor": floor})
            self.assertEqual("Route" in r["tags"], want, floor)
            self.assertEqual("Route" in r["plan"], want, floor)
        self.assertIn("Floor 4", render(run, 3, [])["panel"])  # the panel lists it with that floor too
        ancient = {"kind": "ancient", "floor": 0, "options": ["RELIC.A", "RELIC.B"], "taken": "RELIC.A", "call": {"src": "bot", "pick": 0}, "followedCall": True}
        self.assertIn("Ancient", render({"help": [ancient]}, 0, [], node={"floor": 0})["tags"])  # the Ancient screen stays on floor 0

    def test_calls_that_were_no_choice_are_not_judged_anywhere(self):
        rest = {"kind": "rest", "floor": 3, "options": [], "taken": "PROCEED", "call": {"src": "bot", "pick": -1}, "followedCall": False}
        one = {"kind": "map_pick", "clicks": 1, "floor": 3, "act": 0, "options": ["3_16"], "taken": "3_16", "call": {"src": "bot", "pick": 0},
               "followedCall": True}
        heal = {"kind": "rest", "floor": 3, "options": ["HEAL", "SMITH"], "taken": "HEAL", "call": {"src": "bot", "pick": 0},
                "followedCall": True}
        r = render({"help": [heal, rest, one]}, 3, [rest, one], node={"floor": 2})
        self.assertIn("Rest \u2713", r["tags"])
        self.assertNotIn("1/2", r["tags"])
        self.assertNotIn("Route", r["tags"])
        self.assertNotIn("Route", r["plan"])
        self.assertNotIn("Followed", r["floor"])  # the panel draws neither verdict
        self.assertEqual(len(re.findall(r'class="run-help-entry[ "]', r["panel"])), 1)  # the Heal; the Proceed and the single node are not drawn at all
        self.assertNotIn("Proceed", r["panel"])
        self.assertEqual(table(r["panel"])["Asked"][1], "1 of 1")  # only the Heal is judged
        self.assertEqual(table(render({"help": [heal, rest, one]}, 3, [heal, rest, one])["panel"])["Asked"][1], "1 of 1")

    def test_a_screen_asked_again_after_each_pickup_is_one_decision(self):
        ask = lambda opts, taken, pick, ok: {"kind": "card", "floor": 4, "asked": False, "options": [{"id": i} for i in opts],
                                              "taken": taken, "call": {"src": "bot", "pick": pick}, "followedCall": ok}
        asks = [ask(["CARD.A", "CARD.B", "CARD.C"], ["CARD.B"], 0, False), ask(["CARD.A", "CARD.C"], ["CARD.A"], 0, True),
                ask(["CARD.C"], ["CARD.C"], 0, True)]
        run = {"help": asks}
        r = render(run, 4, [], node={"floor": 3})
        self.assertEqual(r["panel"].count("run-help-floor-body"), 1)
        self.assertEqual(len(re.findall(r'class="run-help-entry[ "]', r["panel"])), 1)  # one row, the first ask's full option set
        self.assertEqual(table(r["panel"])["Not asked"][1], "1 of 1")  # the first pick (A) was taken during the visit
        self.assertIn("Card \u2713", r["tags"])
        self.assertNotIn("Card 2", r["tags"])
        missed = [dict(asks[0], taken=["CARD.B"]), ask(["CARD.A", "CARD.C"], ["CARD.C"], 0, False)]
        self.assertIn("Card \u2717", render({"help": missed}, 4, [], node={"floor": 3})["tags"])
        other = [asks[0], dict(asks[1], options=[{"id": "CARD.Z"}, {"id": "CARD.A"}])]  # not a subset: two decisions
        self.assertEqual(0, 0)

    def test_solo_reward_pickup_order_is_not_a_decision_and_bare_rows_are_not_drawn(self):
        reward = lambda taken, pick, call=True: {"kind": "reward", "floor": 5, "asked": False, "options": ["GAME_PIECE", "CARD"],
            "taken": taken, **({"call": {"src": "bot", "pick": pick}, "followedCall": taken == "SKIP"} if call else {})}
        helped = [reward("POTION", 1), reward("CARD", 1), reward("SKIP", -1), reward("CARD", 0, call=False)]
        panel = render({"help": helped}, 5, [])["panel"]
        self.assertEqual(len(re.findall(r'class="run-help-entry[ "]', panel)), 1)  # only the Skip pick stays; pickups and the bare row go
        self.assertEqual(table(panel)["Not asked"][1], "1 of 1")  # the Skip pick, taken
        multi = render({"mp": True, "help": helped[:2]}, 5, [])["panel"]
        self.assertEqual(len(re.findall(r'class="run-help-entry[ "]', multi)), 1)  # a party's pickups are kept (the two asks collapse into one decision)

    SHOP = {"kind": "shop", "floor": 3, "asked": True, "options": [{"id": "CARD.A"}, {"id": "CARD.B"}], "taken": ["CARD.A"],
            "modTaken": ["CARD.A", "RELIC.X", "CARD_REMOVAL"], "call": {"src": "bot", "pick": 1}, "bot": {"id": "CARD.B"},
            "followedCall": False}

    def test_shop_rows_and_entries_marked_apart_are_not_folded_into_the_one_before(self):
        count = lambda help, floor: table(render({"help": help}, floor, [])["panel"])["Total"][0]
        self.assertEqual(count([self.SHOP, self.SHOP], 3), "2")
        sel = {"kind": "card_select", "floor": 4, "asked": True, "options": ["CARD.A", "CARD.B"], "taken": ["CARD.A"],
               "call": {"src": "bot", "pick": 0}, "followedCall": True}
        self.assertEqual(count([sel, sel], 4), "1")
        self.assertEqual(count([sel, dict(sel, apart=True)], 4), "2")
        dropped = dict(sel, options=["CARD.A"], apart=True)  # a one-option call is not drawn; its mark carries on
        self.assertEqual(count([sel, dropped, sel], 4), "2")

    def test_shop_lists_every_purchase_and_names_the_advised_card(self):
        html = render({}, 3, [self.SHOP])["floor"]
        self.assertIn("Went another way · suggested B</span>", html)
        for bought in ("X", "Card Removal Service"):
            self.assertIn(bought, html)
        old = render({}, 3, [{"kind": "shop", "floor": 3, "asked": True, "options": [{"id": "CARD.A", "mark": "green"}],
                              "taken": ["CARD.A"], "modTaken": ["CARD.A", "RELIC.X"], "followed": True}])["floor"]
        self.assertNotIn("X", old.replace("Remove", ""))  # an old shop keeps listing only what the run file says

    def test_shop_removal_and_relic_picks_are_options_in_their_place(self):
        removal = dict(self.SHOP, call={"src": "bot", "pick": -1}, bot={"id": "CARD_REMOVAL"}, taken=[], modTaken=["CARD.A"])
        html = render({}, 3, [removal])["floor"]
        self.assertIn("Went another way · suggested Card Removal Service</span>", html)  # the game's own name
        self.assertNotIn(">Skip<", html)  # -1 with a removal id is the removal, not leaving
        self.assertNotIn(">Proceed<", html)
        leave = dict(self.SHOP, call={"src": "bot", "pick": -1}, bot={"id": "LEAVE"}, modTaken=["CARD.A"])
        self.assertIn("Went another way · suggested Proceed</span>", render({}, 3, [leave])["floor"])  # the game's leave button
        relic = dict(self.SHOP, call={"src": "bot", "pick": -1}, bot={"id": "RELIC.X"}, modTaken=["CARD.A"])
        self.assertIn("Went another way · suggested X</span>", render({}, 3, [relic])["floor"])

    def test_card_select_is_drawn_and_a_minus_one_names_nothing(self):
        sel = {"kind": "card_select", "floor": 4, "select": "Upgrade", "asked": False, "options": ["CARD.A", "CARD.B"],
               "call": {"src": "bot", "pick": 1}, "taken": ["CARD.A"], "followedCall": False}
        html = render({}, 4, [sel])["floor"]
        self.assertIn("Went another way · suggested B</span>", html)
        body = html.split('class="run-help-floor-body"')[1]
        self.assertNotIn("run-help-opt-green", body)  # the logged options are a slice of the deck: no offer list
        self.assertEqual(len(re.findall(r'run-help-opt ', body)), 1)  # only the taken card (A)
        nothing = dict(sel, call={"src": "bot", "pick": -1})
        nothing.pop("followedCall")
        html = render({}, 4, [nothing])["floor"]
        self.assertNotIn("Skip", html)
        self.assertNotIn("run-help-opt-green", html)

    def test_card_select_label_per_select_and_no_offer_list(self):
        base = {"kind": "card_select", "floor": 4, "asked": False, "options": ["CARD.A", "CARD.B"],
                "call": {"src": "bot", "pick": 0}, "taken": ["CARD.B"], "followedCall": False}
        for select, label in (("DeckUpgrade", "Upgrade"), ("DeckRemoval", "Remove"), ("DeckTransform", "Transform"),
                              ("DeckEnchant", "Enchant"), ("Other", "Deck"), (None, "Deck")):
            entry = dict(base, select=select) if select else dict(base)
            body = render({}, 4, [entry])["floor"].split('class="run-help-floor-body"')[1]
            self.assertIn(f'<span class="run-help-screen">{label}</span>', body, select)
            self.assertEqual(len(re.findall(r'run-help-opt ', body)), 1, select)  # taken pill only
            self.assertRegex(body, r'run-help-opt[^>]*>B</span>')

    def test_card_select_tile_and_tooltip_label_follows_the_select(self):
        sel = {"kind": "card_select", "floor": 4, "select": "DeckUpgrade", "asked": False, "options": ["CARD.A", "CARD.B"],
               "call": {"src": "bot", "pick": 1}, "taken": ["CARD.A"], "followedCall": False}
        r = render({"help": [sel]}, 4, [], node={"floor": 3})
        self.assertIn("Upgrade ✗</span>", r["tags"])
        self.assertNotIn("Remove", r["tags"])
        self.assertIn("Upgrade · B <span", r["plan"])
        self.assertNotIn("Remove", r["plan"])
        rem = render({"help": [dict(sel, select="DeckRemoval")]}, 4, [], node={"floor": 3})
        self.assertIn("Remove ✗</span>", rem["tags"])

    def test_deck_picker_with_a_pick_past_the_logged_slice(self):
        opts = [f"CARD.C{i}" for i in range(12)]
        entry = {"kind": "card_select", "floor": 44, "select": "DeckUpgrade", "asked": False, "options": opts,
                 "call": {"src": "bot", "pick": 16}, "taken": ["CARD.TYRANNY"]}
        html = render({}, 44, [entry])["floor"]
        body = html.split('class="run-help-floor-body"')[1]
        self.assertIn(">Upgrade</span>", body)
        self.assertIn("TYRANNY", body)
        self.assertNotIn("C0", body)
        self.assertNotIn("Went another way", html)  # the pick is past the slice: no verdict is invented

    def test_room_entries_with_col_row_nodes_and_the_proceed_button(self):
        run = {"maps": [{"act": 0, "nodes": [[1, 2, "Monster", []]]}]}  # [row, col, type]; the mod's "2_1" is col 2, row 1
        node = {"kind": "map_pick", "clicks": 0, "floor": 3, "act": 0, "asked": False, "options": ["2_1", "3_1"], "taken": "3_1",
                "call": {"src": "bot", "pick": 0}, "followedCall": False}
        html = render(run, 3, [node])["floor"]
        self.assertIn("Went another way · suggested Fight</span>", html)  # "2_1" is the Monster node at row 1, col 2
        self.assertIn("<icon:unknown>", html)  # "3_1" has no type on the map
        rest = {"kind": "rest", "floor": 4, "asked": False, "options": ["HEAL", "SMITH"], "taken": "PROCEED",
                "call": {"src": "bot", "pick": -1}, "followedCall": True}
        html = render({}, 4, [rest])["floor"]
        self.assertRegex(html, r'run-help-opt-green[^>]*>Proceed</span>')  # the advised -1 and the taken PROCEED are one pill
        self.assertEqual(html.count("Proceed"), 2)  # open line and closed summary (no Skip pill besides)
        self.assertNotIn(">Skip<", html)

    def test_no_kind_label_on_any_line(self):
        entries = [dict(self.CARD), {"kind": "rest", "floor": 2, "options": ["HEAL"], "taken": "HEAL",
                                     "call": {"src": "bot", "pick": 0}, "followedCall": True}]
        html = render({"help": entries}, 2, entries)["floor"]
        self.assertNotIn("run-help-for", html)
        self.assertNotRegex(html, r">(Card|Rest|Path|Shop|Neow|Event|Reward|Treasure|Other)<")

    def test_open_rows_name_their_screen_and_the_closed_line_does_not(self):
        node = {"kind": "map_pick", "floor": 3, "act": 0, "options": [[1, 1], [1, 2]], "taken": "1_1", "clicks": 1,
                "call": {"src": "bot", "pick": 1}, "followedCall": False}
        rest = {"kind": "rest", "floor": 3, "options": ["HEAL", "SMITH"], "taken": "HEAL", "call": {"src": "bot", "pick": 0},
                "followedCall": True}
        for entry, word in ((node, "Path"), (rest, "Rest site"), (self.SHOP, "Shop")):
            html = render({}, 3, [entry])["floor"]
            head, body = html.split('class="run-help-floor-body"')
            self.assertEqual(body.count(f'<span class="run-help-screen">{word}</span>'), 1, word)
            self.assertNotIn("run-help-screen", head, word)
            self.assertLess(body.index("run-help-ico"), body.index("run-help-screen"))
            self.assertLess(body.index("run-help-screen"), body.index("run-help-yes" if entry is rest else "run-help-no"))
        card = render({}, 2, [self.CARD])["floor"]
        self.assertNotIn("run-help-screen", card)

    def test_header_variants(self):
        asked = dict(self.CARD)  # asked, followed
        missed = dict(self.CARD, floor=3, followedCall=False)
        unasked = dict(self.CARD, floor=4, asked=False)
        old = {"kind": "card", "floor": 5, "asked": False, "options": [{"id": "CARD.A"}]}
        run = {"help": [asked, missed, unasked, old], "maps": []}
        b = render(run, 2, [])["panel"]
        self.assertEqual(table(b), {"Asked": ("2", "1 of 2"), "Not asked": ("2", "1 of 1"), "Not recorded": ("0", "–"), "Total": ("4", "–")})
        self.assertIn('<span class="deck-group-count">2 asked</span></h2></summary>', b)
        self.assertNotIn("run-help-counts", b)
        self.assertIn('<details class="run-help chart-box" open>', b)

    def test_phone_keeps_the_table_out_of_the_collapsed_part(self):
        panel = render({"help": [dict(self.CARD)]}, 2, [], phone=True)["panel"]
        self.assertNotIn('<details class="run-help ', panel)
        self.assertNotIn('<details class="run-help"', panel)
        self.assertIn('aria-expanded="false" aria-controls="run-help-body"', panel)
        self.assertIn('<div id="run-help-body" hidden>', panel)
        self.assertLess(panel.index('<table class="run-help-sum"'), panel.index('<div id="run-help-body" hidden>'))
        self.assertLess(panel.index('<div id="run-help-body" hidden>'), panel.index("data-help-toggle"))
        self.assertIn('<span class="deck-group-count">1 asked</span></button></h2>', panel)


class OpenFloorSaysOnlyItsNumber(unittest.TestCase):
    def test_css_hides_the_head_of_an_open_floor(self):
        css = (REPO / "js" / "run-help.js").read_text(encoding="utf-8")
        self.assertIn(".run-help-floor[open] > summary .run-help-head { display: none; }", css)


if __name__ == "__main__":
    unittest.main()
