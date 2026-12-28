"""Numbers the page code works out for itself: run its functions in node with the globals they need stubbed."""
import json
import re
import shutil
import subprocess
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
NODE = shutil.which("node")


def cut(name, start, end):
    """The source of js/<name> from the line starting `start` up to and including `end`."""
    src = (REPO / "js" / name).read_text(encoding="utf-8")
    return re.search(rf"^{re.escape(start)}.*?{end}", src, re.S | re.M)[0]


def node(code):
    out = subprocess.run([NODE, "-"], input=code, capture_output=True, text=True, encoding="utf-8", timeout=30)
    if out.returncode:
        raise AssertionError(out.stderr)
    return json.loads(out.stdout)


def function(name, fn):
    return cut(name, f"function {fn}(", r"^}")


def run(char, acts, won=False, asc=9, hp_won=None, **extra):
    """A run that fought one boss per entry of `acts`; `hp_won` says which of them were won (default all)."""
    hp_won = hp_won if hp_won is not None else [True] * len(acts)
    return {"char": char, "asc": asc, "won": won, "ts": 1, "mode": "standard",
            "fights": [{"type": "boss", "enc": f"ENCOUNTER.NEW_{a}_BOSS", "won": w, "turns": a}
                       for a, w in zip(acts, hp_won)],
            "timeline": [{"type": "boss", "act": a} for a in acts], **extra}


STUBS = """
const DATA = { characters: ["A"], encGroups: [] };
const ascColumns = () => [], ascColumnKey = () => "x", runAsc = r => r.asc, sharedAscGranular = false;
"""


@unittest.skipUnless(NODE, "node is not installed")
class FinalBoss(unittest.TestCase):
    def helpers(self):
        return (STUBS + cut("render-helpers.js", "const ACT3_BOSS_IDS", r"^\);") + "\n"
                + function("render-helpers.js", "act3BossFights"))

    def test_only_an_act_3_boss_is_the_final_boss(self):
        runs = [run("A", [1]), run("A", [1, 2], hp_won=[True, False]), run("A", [1, 2, 3], won=True),
                run("A", [1, 2, 3], hp_won=[True, True, False])]
        got = node(self.helpers() + cut("render-helpers.js", "const A10_STAGE_KEYS", r";$") + "\n" + function("render-helpers.js", "aggregateFinalBossWins")
                   + f"console.log(JSON.stringify(aggregateFinalBossWins({json.dumps(runs)}).ALL.ALL));")
        self.assertEqual(got, {"reached": 2, "won": 1})

    def test_personal_bests_count_act_3_deaths_and_print_thousands(self):
        runs = ([run("A", [1], hp_won=[False]), run("A", [1, 2, 3], hp_won=[True, True, False])]
                + [run("A", [1, 2, 3], won=True)] * 1200)
        html = node(self.helpers() + function("render-helpers.js", "renderPersonalBests") + f"""
const el = {{ innerHTML: "", querySelectorAll: () => [], querySelector: () => null, addEventListener: () => {{}}, setAttribute: () => {{}}, appendChild: () => {{}} }};
const document = {{ getElementById: () => el, querySelectorAll: () => [], createElement: () => el, body: {{ appendChild: () => {{}} }}, addEventListener: () => {{}}, setAttribute: () => {{}}, appendChild: () => {{}} }};
const window = {{ addEventListener: () => {{}}, setAttribute: () => {{}}, appendChild: () => {{}} }};
const filterRuns = () => {json.dumps(runs)};
const currentPage = "overview", ASC_RANGES = [], DREAD_ASC = 11;
const fmtInt = n => Number(n).toLocaleString("en-US"), fmtRecord = (w, l) => `${{fmtInt(w)}}W / ${{fmtInt(l)}}L`;
const fmtWinPct = (n, d) => Math.round(n / d * 100) + "%", runIsAssisted = () => false;
const charColor = () => "", charTextColor = () => "", charIconUrl = () => "", fmtCharName = c => c;
const median = v => v[0], fmtHrsMin = v => v, ascHtml = () => "", escapeHtml = v => v;
renderPersonalBests();
console.log(JSON.stringify(el.innerHTML));""")
        self.assertIn("1,200W / 2L", html)
        self.assertNotIn("NaN", html)
        self.assertIn('data-tip="1 of 1,202 runs"', html)  # the one death: at the Act 3 boss


@unittest.skipUnless(NODE, "node is not installed")
class RunPage(unittest.TestCase):
    def test_only_a_question_room_with_an_event_is_an_event(self):
        nodes = [{"type": "unknown", "enc": "EVENT.X"}, {"type": "unknown", "enc": ""},
                 {"type": "unknown", "enc": "ENCOUNTER.Y"}, {"type": "ancient", "enc": "EVENT.NEOW"}]
        got = node(cut("run-detail.js", "const isEventNode", r";$") + "\n"
                   + 'const TYPE_ORDER = ["unknown"], TYPE_LABEL = { unknown: "Events" };\n'
                   + function("run-detail.js", "actCountPills")
                   + f"const n = {json.dumps(nodes)};"
                   + "console.log(JSON.stringify([n.filter(isEventNode).length, actCountPills(n)]));")
        self.assertEqual(got, [1, '<span class="act-count-pill">1 Events</span>'])

    def test_every_rarity_is_in_the_hover(self):
        got = node(cut("run-detail.js", "const CARD_RARITY_ORDER", r"^}") + """
console.log(JSON.stringify([
  rarityTitle(["Curse", "Brand new", "Basic", "Status", "Rare", undefined], CARD_RARITY_ORDER),
  rarityTitle(["Shop", "Starter", "None", undefined], RELIC_RARITY_ORDER)]));""")
        self.assertEqual(got, ["1 Starter, 1 Rare, 1 Curse, 1 Status, 1 Brand new, 1 Unknown",
                               "1 Starter, 1 Shop, 2 Unknown"])


@unittest.skipUnless(NODE, "node is not installed")
class Seeds(unittest.TestCase):
    def test_the_floor_badge_counts_from_one(self):
        got = node("""
const nodeColor = () => "", encLabel = () => "", encounterTipAttrs = () => "", nodeTypeLabel = () => "M";
const escapeHtml = v => v, COLORS = {};
""" + function("seeds.js", "locBadge") + 'console.log(JSON.stringify(locBadge({ floor: 0, type: "ancient" })));')
        self.assertIn(">1</span>", got)


@unittest.skipUnless(NODE, "node is not installed")
class Favorites(unittest.TestCase):
    def test_a_handed_over_relic_is_not_your_pick(self):
        runs = [{"char": "A", "won": True, "relicsOffered": {
            "RELIC.GIVEN": [{"floor": 1, "picked": True, "granted": True}],
            "RELIC.TAKEN": [{"floor": 1, "picked": True}]}}]
        got = node(f"const filterRuns = () => {json.dumps(runs)};\n" + function("cards-page.js", "favTalliesYou")
                   + "console.log(JSON.stringify(Object.keys(favTalliesYou().picks.A.relics)));")
        self.assertEqual(got, ["RELIC.TAKEN"])

    def test_the_site_totals_leave_handed_over_picks_out_of_the_count(self):
        # [picks, wins, buys, buyWins, offers, skipWins, handed over]; a row without the last slot counts as is.
        tallies = {"runs": {"A": 10}, "picks": {"A": {"relics": {
            "GIVEN": [9, 6, 0, 0, 2, 0, 8], "OLD": [4, 2, 0, 0]}}}}
        got = node("const FAV_MIN_SHARE = 0.1, favBuyCounts = () => true;\n" + function("cards-page.js", "favPicksFor")
                   + f"const f = favPicksFor({json.dumps(tallies)}, {{ kind: 'relics', test: () => true }}, ['A']);"
                   + "console.log(JSON.stringify([f.picked.id, f.picked.picks, f.picked.winOf]));")
        self.assertEqual(got, ["OLD", 4, 4])

    def test_the_relics_table_leaves_handed_over_out_of_picked(self):
        src = (REPO / "js" / "relics-page.js").read_text(encoding="utf-8")
        row = re.search(r"^      picked: .*?$", src, re.M)[0] + "\n" + re.search(r"^      gPicked: .*?$", src, re.M)[0]
        got = node("const b = { picked: 9, granted: 8 }, g = [9, 6, 0, 0, 2, 0, 8];\n"
                   + f"console.log(JSON.stringify(Object.values({{\n{row}\n}})));")
        self.assertEqual(got, [1, 1])


if __name__ == "__main__":
    unittest.main()
