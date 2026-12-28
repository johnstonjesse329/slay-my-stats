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
class BossActs(unittest.TestCase):
    def helpers(self, stubs=STUBS):
        return (stubs + cut("render-helpers.js", "const BOSS_ACT_BY_ID", r"^\);") + "\n"
                + cut("render-helpers.js", "const bossFightsCache", r"^const NO_BOSS_FIGHTS.*?;$") + "\n"
                + function("render-helpers.js", "bossFightsInAct") + "\n"
                + cut("render-helpers.js", "let bossWinAct", r";.*?$") + "\n"
                + cut("render-helpers.js", "const A10_STAGE_KEYS", r";$") + "\n"
                + function("render-helpers.js", "aggregateBossWins") + "\n")

    def won_by_act(self, runs, stubs=STUBS):
        """{act: the table's "all characters, all ascensions" bucket} with the switch on each act."""
        return node(self.helpers(stubs) + f"""const runs = {json.dumps(runs)};
console.log(JSON.stringify(Object.fromEntries([1, 2, 3].map(a => {{ bossWinAct = a; return [a, aggregateBossWins(runs).ALL.ALL]; }}))));""")

    def bests(self, runs, stubs=STUBS):
        """(the Overview run statistics table, {row label: its cell for the one character}) for `runs`."""
        html = node(self.helpers(stubs) + function("render-helpers.js", "renderPersonalBests") + f"""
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
        rows = re.findall(r'<th>((?:Act \d|Final) boss deaths)</th>.*?data-col="[^"]*">(.*?)</td>', html)
        return html, {label: re.search(r'data-tip="([^"]*)"', cell)[1] for label, cell in rows}

    def check(self, runs, reached_won, deaths, stubs=STUBS):
        self.assertEqual(self.won_by_act(runs, stubs),
                         {str(a): {"reached": r, "won": w} for a, (r, w) in zip((1, 2, 3), reached_won)})
        tips = self.bests(runs, stubs)[1]
        self.assertEqual(tips, {label: f"{n} of {len(runs)} run{'s' if len(runs) != 1 else ''}" for label, n in
                                zip(("Act 1 boss deaths", "Act 2 boss deaths", "Final boss deaths"), deaths)})

    def test_each_act_counts_its_own_bosses(self):
        runs = [run("A", [1], hp_won=[False]), run("A", [1, 2], hp_won=[True, False]),
                run("A", [1, 2, 3], hp_won=[True, True, False]), run("A", [1, 2, 3], won=True)]
        self.check(runs, [(4, 3), (3, 2), (2, 1)], [1, 1, 1])

    def test_a10_dying_to_the_second_act_3_boss_is_one_final_boss_death(self):
        self.check([run("A", [1, 2, 3, 3], asc=10, hp_won=[True, True, True, False])],
                   [(1, 1), (1, 1), (1, 0)], [0, 0, 1])

    def test_a_boss_node_with_no_act_falls_back_to_the_name_list(self):
        stubs = STUBS.replace("encGroups: []", """encGroups: [
            { label: "Act 1: Somewhere — Bosses", ids: ["ENCOUNTER.NEW_1_BOSS"] },
            { label: "Act 2 — Bosses", ids: ["ENCOUNTER.NEW_2_BOSS"] },
            { label: "Act 3 — Bosses", ids: ["ENCOUNTER.NEW_3_BOSS"] }]""")
        old = run("A", [1, 2, 3], hp_won=[True, True, False])
        old["timeline"] = [{"type": "boss"} for _ in old["timeline"]]
        self.check([old], [(1, 1), (1, 1), (1, 0)], [0, 0, 1], stubs)

    def test_the_switch_leaves_no_trace_and_only_final_splits_a10(self):
        runs = [run("A", [1, 2, 3, 3], asc=10, hp_won=[True, True, True, False])]
        got = node(self.helpers() + f"""const runs = {json.dumps(runs)};
const fresh = aggregateBossWins(runs);
bossWinAct = 1; const act1 = aggregateBossWins(runs).ALL;
bossWinAct = 2; aggregateBossWins(runs); bossWinAct = 3;
console.log(JSON.stringify([fresh, aggregateBossWins(runs), act1["10-1"].reached + act1["10-2"].reached]));""")
        self.assertEqual(got[0], got[1])
        self.assertEqual((got[0]["ALL"]["10-1"], got[0]["ALL"]["10-2"], got[2]),
                         ({"reached": 1, "won": 1}, {"reached": 1, "won": 0}, 0))

    def test_final_figures_for_an_a10_mix_bucketed_and_granular(self):
        runs = [run("A", [1, 2, 3], asc=10, hp_won=[True, True, False]),       # lost to the first Act 3 boss
                run("A", [1, 2, 3, 3], asc=10, hp_won=[True, True, True, False]),  # lost to the second
                run("A", [1, 2, 3, 3], asc=10, won=True),
                run("A", [1, 2, 3], asc=8, won=True)]
        b = lambda reached, won: {"reached": reached, "won": won}
        for granular, columns, expected in (
                ("false", '[{ key: "A8+", ascs: [8, 9, 10] }]', {"A8+": b(4, 3), "10-1": b(3, 2), "10-2": b(2, 1), "ALL": b(4, 2)}),
                ("true", '[{ key: 8, ascs: [8] }, { key: 10, ascs: [10] }]',
                 {"8": b(1, 1), "10": b(3, 1), "10-1": b(3, 2), "10-2": b(2, 1), "ALL": b(4, 2)})):
            stubs = (STUBS.replace("ascColumns = () => []", f"ascColumns = () => {columns}")
                     .replace('ascColumnKey = () => "x"', 'ascColumnKey = a => ' + ('a' if granular == "true" else '"A8+"'))
                     .replace("sharedAscGranular = false", f"sharedAscGranular = {granular}"))
            got = node(self.helpers(stubs) + f"console.log(JSON.stringify(aggregateBossWins({json.dumps(runs)}).ALL));")
            self.assertEqual(got, expected, f"granular={granular}")

    def test_the_switch_redraws_the_table_and_marks_the_chosen_act(self):
        got = node(STUBS.replace("ascColumns = () => []", 'ascColumns = () => [{ key: "x", ascs: [10] }]')
                   + cut("render-helpers.js", "const BOSS_ACT_BY_ID", r"^\);") + "\n"
                   + cut("render-helpers.js", "const bossFightsCache", r"^const NO_BOSS_FIGHTS.*?;$") + "\n"
                   + function("render-helpers.js", "bossFightsInAct") + "\n"
                   + cut("render-helpers.js", "let bossWinAct", r";.*?$") + "\n"
                   + cut("render-helpers.js", "const A10_STAGE_KEYS", r";$") + "\n"
                   + function("render-helpers.js", "aggregateBossWins") + "\n"
                   + function("render-helpers.js", "renderBossWinPivot") + "\n" + """
const buttons = [1, 2, 3].map(act => ({ dataset: { act: String(act) }, pressed: null,
  setAttribute(name, value) { this.pressed = value; }, closest() { return this; } }));
const els = { "final-boss-win-table": {}, "final-boss-a10-note": {},
  "boss-win-act": { addEventListener: (type, fn) => { els.click = fn; } } };
const document = { getElementById: id => els[id], querySelectorAll: () => buttons };
const overviewRuns = () => [], charNameCell = () => "", bossWinCell = () => "", COLORS = {};
""" + cut("render-helpers.js", 'document.getElementById("boss-win-act")', r"^}\);") + """
const seen = () => [buttons.map(b => b.pressed), els["final-boss-win-table"].innerHTML.includes("2nd Boss"),
  els["final-boss-a10-note"].hidden];
renderBossWinPivot([]);
const out = [seen()];
els.click({ target: buttons[0] }); out.push(seen());
renderBossWinPivot([]); out.push(seen());
console.log(JSON.stringify(out));""")
        final = [["false", "false", "true"], True, False]
        act1 = [["true", "false", "false"], False, True]
        self.assertEqual(got, [final, act1, act1])

    def test_personal_bests_print_thousands(self):
        runs = ([run("A", [1], hp_won=[False]), run("A", [1, 2, 3], hp_won=[True, True, False])]
                + [run("A", [1, 2, 3], won=True)] * 1200)
        html, tips = self.bests(runs)
        self.assertIn("1,200W / 2L", html)
        self.assertNotIn("NaN", html)
        self.assertEqual(tips["Final boss deaths"], "1 of 1,202 runs")


@unittest.skipUnless(NODE, "node is not installed")
class RunPage(unittest.TestCase):
    def test_header_and_act_pills_count_rooms_the_same_way(self):
        nodes = [{"type": "unknown", "enc": "EVENT.X"},                                    # event
                 {"type": "unknown", "enc": "EVENT.Y", "fight": "ENCOUNTER.Z", "turns": 3},  # event with a fight
                 {"type": "unknown", "enc": "ENCOUNTER.Y", "turns": 2},                      # "?" fight
                 {"type": "monster", "enc": "ENCOUNTER.M", "turns": 4},                      # plain fight
                 {"type": "unknown", "enc": "", "relicsRewarded": ["RELIC.R"]},              # "?" treasure
                 {"type": "ancient", "enc": "EVENT.NEOW"}]
        got = node(cut("run-detail.js", "const keepFight =", r";$") + "\n"
                   + cut("run-detail.js", "const roomKind", r";$") + "\n"
                   + 'const TYPE_ORDER = ["unknown", "monster"], TYPE_LABEL = { unknown: "Events", monster: "Fights" };\n'
                   + function("run-detail.js", "actCountPills")
                   + f"const n = {json.dumps(nodes)};"
                   + 'console.log(JSON.stringify([n.map(roomKind), actCountPills(n)]));')
        self.assertEqual(got, [["unknown", "monster", "monster", "monster", None, "ancient"],
                               '<span class="act-count-pill">1 Events</span><span class="act-count-pill">3 Fights</span>'])
        # the header counts with the same helper
        source = (REPO / "js" / "run-detail.js").read_text(encoding="utf-8")
        for label, kind in (("Fights", "monster"), ("Events", "unknown")):
            self.assertIn(f'{{ label: "{label}", value: tl.filter(n => roomKind(n) === "{kind}").length }}', source)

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


if __name__ == "__main__":
    unittest.main()
