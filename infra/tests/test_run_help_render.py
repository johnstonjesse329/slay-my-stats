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
const ctx = { console, MAP_TYPE_NAMES: { Monster: "Fight" }, DATA: {}, document: {},
  escapeHtml: s => String(s), fmtCardLabel: id => id.replace(/^CARD\./, ""), fmtRelicLabel: id => id.replace(/^RELIC\./, ""),
  titleCaseId: id => String(id), cardPopAttrs: () => "", nodeIconHtml: key => `<icon:${key}>`, keepBarsHtml: () => "<bars>", isPhone: () => false };
vm.createContext(ctx);
const input = JSON.parse(fs.readFileSync(0, "utf8"));
const src = fs.readFileSync(process.argv[1], "utf8").replace('HELP_COUNTS_VARIANT = "B"', `HELP_COUNTS_VARIANT = "${input.variant}"`) + "\nthis.out = { floor: helpFloorHtml, panel: helpPanelHtml, tags: helpFloorTags };";
vm.runInContext(src, ctx);
const o = ctx.out;
console.log(JSON.stringify({ floor: o.floor(input.run, input.floor, input.entries), tags: o.tags(input.run, input.node), panel: o.panel(input.run) }));
"""


def render(run, floor, entries, node=None, variant="B"):
    out = subprocess.run([NODE, "-e", HARNESS, str(REPO / "js" / "run-help.js")], input=json.dumps(
        {"run": run, "floor": floor, "entries": entries, "node": node or {"floor": floor - 1}, "variant": variant}),
        capture_output=True, text=True, encoding="utf-8", check=True)
    return json.loads(out.stdout)


@unittest.skipUnless(NODE, "node is not installed")
class RunHelpRender(unittest.TestCase):
    CARD = {"kind": "card", "floor": 2, "asked": True, "options": [{"id": "CARD.A"}, {"id": "CARD.B"}],
            "taken": ["CARD.A"], "call": {"src": "bot", "pick": 0}, "followedCall": True}

    def test_one_tag_pill_after_the_shown_option_not_inside_it(self):
        for src, text in (("bot", "Bot"), ("ours", "Slay My Stats")):
            html = render({}, 2, [dict(self.CARD, call={"src": src, "pick": 0})])["floor"]
            self.assertEqual(html.count('class="run-help-src"'), 2, src)  # closed line and open line, same markup
            self.assertRegex(html, rf'run-help-opt[^>]*>[^<]*<span class="run-help-src">{text}</span></span>')  # inside the pick's pill
            self.assertNotIn('</span><span class="run-help-src">', html)  # never a pill of its own
            self.assertNotIn("run-help-src-", html)  # one style for both

    def test_skip_pick_gets_its_own_tag_pill(self):
        entry = dict(self.CARD, skip=True, taken=["CARD.A"], call={"src": "ours", "pick": -1}, followedCall=False)
        html = render({}, 2, [entry])["floor"]
        self.assertIn('>Skip<span class="run-help-src">Slay My Stats</span></span>', html)
        self.assertIn("Went another way", html)

    def test_a_map_option_with_no_known_node_type_is_the_unknown_room_icon(self):
        entry = {"kind": "map_pick", "floor": 3, "act": 0, "asked": False, "options": [[1, 1], [1, 2]], "taken": "1_2",
                 "call": {"src": "bot", "pick": 1}, "followedCall": True}
        run = {"maps": [{"act": 0, "nodes": [[1, 2, "Monster", []]]}]}
        html = render(run, 3, [entry])["floor"]
        self.assertNotIn("Node", html)  # no word; the option keeps its place as the "?" room icon
        self.assertEqual(html.count("<icon:unknown>"), 1)  # listed on the open line, in position (the closed line holds only what was taken)
        self.assertLess(html.index("<icon:unknown>"), html.rindex("Fight"))  # keeps its position
        self.assertIn('class="run-help-src">Bot</span></span>', html)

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

    def test_floor_tile_tag_is_the_same_pill(self):
        tags = render({"help": [dict(self.CARD)]}, 2, [], node={"floor": 1})["tags"]
        self.assertIn('<span class="run-help-src">Bot</span>', tags)
        self.assertEqual(render({"help": [dict(self.CARD)]}, 2, [], node={"floor": 5})["tags"], "")  # another floor
        run = {"help": [dict(self.CARD, call={"src": "ours", "pick": 0})]}
        tags = render(run, 2, [], node={"floor": 1})["tags"]
        self.assertIn('<span class="run-help-src">Slay My Stats</span>', tags)
        self.assertIn("Followed", tags)


    def test_no_kind_label_on_any_line(self):
        entries = [dict(self.CARD), {"kind": "rest", "floor": 2, "options": ["HEAL"], "taken": "HEAL",
                                     "call": {"src": "bot", "pick": 0}, "followedCall": True}]
        html = render({"help": entries}, 2, entries)["floor"]
        self.assertNotIn("run-help-for", html)
        self.assertNotRegex(html, r">(Card|Rest|Path|Shop|Neow|Event|Reward|Treasure|Other)<")

    def test_header_variants(self):
        asked = dict(self.CARD)  # asked, followed
        missed = dict(self.CARD, floor=3, followedCall=False)
        unasked = dict(self.CARD, floor=4, asked=False)
        old = {"kind": "card", "floor": 5, "asked": False, "options": [{"id": "CARD.A"}]}
        run = {"help": [asked, missed, unasked, old], "maps": []}
        b = render(run, 2, [])["panel"]
        self.assertRegex(b, r'deck-group-count">2 · followed 1 of 2 · Not asked 2 · followed 1 of 1<')
        self.assertNotIn("run-help-counts", b)
        a = render(run, 2, [], variant="A")["panel"]
        self.assertEqual(a.count('class="run-help-count"'), 3)  # Card, Shop, Path: no Other box
        self.assertRegex(a, r'deck-group-count">2 · Not asked 2<')
        self.assertNotIn("Other", a)


class OpenFloorSaysOnlyItsNumber(unittest.TestCase):
    def test_css_hides_the_head_of_an_open_floor(self):
        css = (REPO / "js" / "run-help.js").read_text(encoding="utf-8")
        self.assertIn(".run-help-floor[open] > summary .run-help-head { display: none; }", css)


if __name__ == "__main__":
    unittest.main()
