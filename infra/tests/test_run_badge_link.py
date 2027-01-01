"""The run header's rating badges (js/run-detail.js runActMarksHtml) point at rating cards the page draws
(renderKeepActs), and the Run badge's hover gives the damage figures its card's meters show.

Runs the page's own rating functions in node, with the page's other helpers stubbed.
"""
import html
import json
import re
import shutil
import subprocess
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
SOURCE = (REPO / "js" / "run-detail.js").read_text(encoding="utf-8")


def grab(name):
    """The top-level function or const `name`, as written in js/run-detail.js."""
    found = (re.search(rf"^function {name}\(.*?^\}}", SOURCE, re.M | re.S)
             or re.search(rf"^const {name} = [^\n]*(?:\{{|`|=>)\n.*?^\}};", SOURCE, re.M | re.S)
             if not re.search(rf"^const {name} = [^\n]*;(?:\s*//[^\n]*)?$", SOURCE, re.M)
             else re.search(rf"^const {name} = [^\n]*;", SOURCE, re.M))
    assert found, name
    return found[0]


NAMES = [
    "CUT_SCALE", "atCut", "keepMark", "keepActCut", "keepCuts", "keepFastTurns", "keepVerdict", "actReadings",
    "runReading", "keepRunReadings", "runReadingOf", "keepRule", "keepTurnCuts", "keepOpLine", "keepBadgeTip",
    "runReadingHtml", "KEEP_BAR_LEVEL", "keepBarsHtml", "KEEP_WORDS", "KEEP_ACT_MIN", "KEEP_OP_ACTS",
    "keepTaken", "runActMarksHtml", "partyRatingGridHtml", "renderKeepActs",
]

STUBS = """
const input = JSON.parse(require("fs").readFileSync(0, "utf8"));
const DATA = {fightDemand: {encounters: {E: {taken: 20, turns: 4, count: 1}},
  cuts: {run: {guard: [0.8, 1.25], pace: [0.8, 1.25]}, acts: []}}};
const box = {style: {}}, coverage = {};
const document = {getElementById: id => id === "detail-keep-acts" ? box : coverage};
const escapeHtml = s => String(s).replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/"/g, "&quot;");
const keepFight = n => n.turns ? n.enc : "", keepWinners = (run, d) => d, keepEndingFight = () => -1;
const furCoatPickupFloor = () => null, measuredStrengthByNode = () => null, keepIconKey = () => "x";
const furCoatFight = n => !!n.furCoat;
const KEEP_KINDS = {x: "Normal"}, KEEP_RESOURCE_LINES = {}, KEEP_LINES = {taken: {}, damage: {}, energy: {}, drawn: {}, played: {}};
const KEEP_DEMAND_COLOR = "", NO_MOD_DATA_NOTE = "", resourceRate = () => null;
const keepIcon = () => "", nodeIconHtml = () => "", encounterTipAttrs = () => "", fmtNodeLabel = k => k;
const logNotes = () => [], partyActFlowHtml = () => "", partyChartSwatch = () => "", fmtCharName = c => c;
const partyRoster = () => [{self: true, label: "Me"}, {slug: "pal", label: "P&<al>"}];
const partyViewOf = () => "pal";
let noCharts = false;
const noMapsOrCharts = () => noCharts;
let detailParty = null, detailOwnerRun = null, partyReading = null;
const partyRunReading = () => detailParty && partyReading;
const partyFightCosts = () => null;
"""

MAIN = """
noCharts = !!input.noCharts;
const run = input.run;
detailOwnerRun = input.partner ? {mp: true} : run;
let party = null;
if (input.party) {
  const acts = actReadings(input.party, input.party.timeline, null);
  partyReading = {acts, reading: runReading(acts), roster: partyRoster()};
  detailParty = [{run: input.party, label: "Me"}];
  party = partyReading;
}
const header = runActMarksHtml(run, party, detailOwnerRun);
renderKeepActs(run, run.timeline, null);
console.log(JSON.stringify({header, cards: box.innerHTML}));
"""


def fights(act, dmg, healed=0, n=3, **extra):
    return [{"act": act, "enc": "E", "turns": 4, "dmg": dmg, "healed": healed, **extra} for _ in range(n)]


def render(timeline, **options):
    script = STUBS + "\n".join(grab(name) for name in NAMES) + MAIN
    payload = {"run": {"timeline": timeline, "mp": False}, **options}
    out = subprocess.run(["node", "-e", script], input=json.dumps(payload), capture_output=True, text=True,
                         encoding="utf-8")
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout)


def badges(header):
    """[(tag, class, card it jumps to, tip as the tooltip renders it)] for each badge."""
    out = []
    for tag, attrs in re.findall(r'<(button|span)\b((?:\s+[\w-]+="[^"]*")*)>', header):
        if not re.search(r'class="ram-(?:act|run)"', attrs):
            continue
        jump = re.search(r'data-keep-jump="([^"]*)"', attrs)
        tip = re.search(r'data-tip="([^"]*)"', attrs)
        cls = re.search(r'class="(ram-\w+)"', attrs)[1]
        out.append((tag, cls, jump and jump[1], tip and html.unescape(tip[1])))
    return out


def card_figures(cards):
    """The Run rating card's damage taken and the average win's, as its meters show them."""
    run_card = cards.split('data-keep-card="run"')[1].split('data-keep-card="1"')[0]
    found = re.search(r'Damage taken</span><b class="ka-fig">(\d+)</b><span class="ka-vs"[^>]*>avg win (\d+)<', run_card)
    return int(found[1]), int(found[2])


def tip_figures(tip):
    found = re.search(r"took (\d+) after healing on those floors\. The average win took (\d+)\.", tip)
    return int(found[1]), int(found[2])


@unittest.skipUnless(shutil.which("node"), "needs node")
class RunBadgeLink(unittest.TestCase):
    def check_links(self, page):
        cards = re.findall(r'data-keep-card="([^"]*)" tabindex="-1"', page["cards"])
        for tag, _, jump, _ in badges(page["header"]):
            self.assertEqual(tag == "button", jump is not None)
            if jump:
                self.assertIn(jump, cards)
        return [(tag, jump) for tag, _, jump, _ in badges(page["header"])]

    def test_badges_point_at_their_cards(self):
        # Act 1 rated, act 2 too few fights (no card), act 3 rated.
        page = render(fights(1, 30, 5) + fights(2, 10, n=1) + fights(3, 12, 2))
        self.assertEqual(self.check_links(page), [("button", "1"), ("span", None), ("button", "3"), ("button", "run")])

    def test_an_act_left_out_for_fur_coat_has_a_card(self):
        page = render(fights(1, 30) + fights(2, 10, n=1, furCoat=True))
        # Act 2 is unrated, its one marked fight left out: its card is the Fur Coat note.
        self.assertEqual(self.check_links(page), [("button", "1"), ("button", "2"), ("button", "run")])

    def test_no_badge_is_a_button_without_the_charts(self):
        page = render(fights(1, 30), noCharts=True)
        self.assertEqual({tag for tag, *_ in badges(page["header"])}, {"span"})

    def test_run_tip_matches_the_card(self):
        page = render(fights(1, 30, 5) + fights(2, 27, 3) + fights(3, 12, 2))
        tip = badges(page["header"])[-1][3]
        self.assertTrue(tip.startswith("Mid compares damage with the average win on the same fights. You took "), tip)
        self.assertEqual(tip_figures(tip), card_figures(page["cards"]))
        self.assertEqual(tip_figures(tip), (177, 180))

    def test_an_op_run_keeps_the_op_line(self):
        page = render(fights(1, 20) + fights(2, 2) + fights(3, 2))
        tip = badges(page["header"])[-1][3]
        first, second = tip.split("\n")
        self.assertIn("OP: Acts 2 and 3 each rated Hype on their own", first)
        self.assertEqual(second, "Compared with the average win on the same fights: You took 72 after healing on "
                                 "those floors. The average win took 180.")
        self.assertEqual(tip_figures(tip), card_figures(page["cards"]))

    def test_a_partner_is_named(self):
        tip = badges(render(fights(1, 30), partner=True)["header"])[-1][3]
        self.assertNotIn("You", tip)
        self.assertIn("P&amp;&lt;al> took 90 ", tip)   # the tooltip renders HTML: the name stays text

    def test_the_party_view(self):
        page = render(fights(1, 30), party={"timeline": fights(1, 10)})
        self.check_links(page)
        party, own = [b for b in badges(page["header"]) if b[1] == "ram-run"]
        self.assertIn(" Party average took 30 ", party[3])
        self.assertIn(" Me took 90 ", own[3])
        self.assertEqual(tip_figures(party[3]), card_figures(page["cards"]))
        self.assertEqual((party[2], own[2]), ("run", "run"))


if __name__ == "__main__":
    unittest.main()
