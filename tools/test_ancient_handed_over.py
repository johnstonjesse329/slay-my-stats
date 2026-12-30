"""What an ancient's pick hands over (Capsule contents, Touch of Orobas' starter upgrade) is never an offered
relic: run.py ancient_handed_over() is the one rule, js/data.js ancientHandedOver() its twin, and the tallies
(the ingest Lambda's pick counts, the seed files, the run database, the Relics page) read through them.
Real screens from tools/test_data/ancient_screens.json.

Run with: infra/.venv/Scripts/python -m unittest tools.test_ancient_handed_over  (from the repo root)
"""
import copy
import json
import shutil
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "infra" / "lambda" / "ingest"), str(ROOT / "tools")]
import run  # noqa: E402
import handler  # noqa: E402

FIX = json.loads((ROOT / "tools" / "test_data" / "ancient_screens.json").read_text(encoding="utf-8"))
RECORDS = FIX["records"]
NODE = shutil.which("node")


def tally(name, won=True):
    rec = RECORDS[name]
    picks = {}
    handler._tally_picks(picks, rec, won)
    return picks[rec["char"]]["relics"]


class HelperTests(unittest.TestCase):
    def test_touch_pick_marks_the_upgrade_granted(self):
        rec = RECORDS["touch_of_orobas"]
        before = copy.deepcopy(rec["relicsOffered"])
        got = run.ancient_handed_over(rec["relicsOffered"], rec["char"])
        self.assertEqual(got["RELIC.INFUSED_CORE"], [
            {"floor": 16, "type": "ancient", "enc": "EVENT.OROBAS", "picked": True, "granted": True}])
        self.assertEqual({k: v for k, v in got.items() if k != "RELIC.INFUSED_CORE"},
                         {k: v for k, v in before.items() if k != "RELIC.INFUSED_CORE"})
        self.assertEqual(rec["relicsOffered"], before, "the argument must not be changed")

    def test_touch_skipped_drops_the_upgrade_row(self):
        rec = RECORDS["touch_skipped"]
        self.assertIn("RELIC.BLACK_BLOOD", rec["relicsOffered"])
        got = run.ancient_handed_over(rec["relicsOffered"], rec["char"])
        self.assertNotIn("RELIC.BLACK_BLOOD", got)
        self.assertEqual(sorted(got), ["RELIC.DRIFTWOOD", "RELIC.GLASS_EYE", "RELIC.TOUCH_OF_OROBAS"])

    def test_records_already_clean_come_back_unchanged(self):
        for name in ("large_capsule", "small_capsule", "touch_fool"):
            rec = RECORDS[name]
            self.assertEqual(run.ancient_handed_over(rec["relicsOffered"], rec["char"]), rec["relicsOffered"], name)
        for name in ("touch_of_orobas", "touch_skipped"):
            rec = RECORDS[name]
            once = run.ancient_handed_over(rec["relicsOffered"], rec["char"])
            self.assertEqual(run.ancient_handed_over(once, rec["char"]), once, name)

    def test_every_character_has_its_upgrade(self):
        self.assertEqual(set(run.TOUCH_UPGRADES), {"IRONCLAD", "SILENT", "DEFECT", "REGENT", "NECROBINDER", "FOOL"})


class TallyTests(unittest.TestCase):
    """[obtained, wins, buys, buyWins, offers, skipWins, granted, grantedWins] per relic, a won run."""

    def test_touch_upgrade_is_handed_over_not_offered(self):
        got = tally("touch_of_orobas")
        self.assertEqual(got["RELIC.INFUSED_CORE"], [1, 1, 0, 0, 0, 0, 1, 1, 0, 0])    # was [1, 1, 0, 0, 1, 0, 0, 0, 0, 0]
        self.assertEqual(got["RELIC.TOUCH_OF_OROBAS"], [1, 1, 0, 0, 1, 0, 0, 0, 0, 0])
        self.assertEqual(got["RELIC.SAND_CASTLE"], [0, 0, 0, 0, 1, 1, 0, 0, 0, 0])

    def test_skipped_touch_has_no_upgrade_tally(self):
        got = tally("touch_skipped")
        self.assertNotIn("RELIC.BLACK_BLOOD", got)                              # was offered 1, skipped 1
        self.assertEqual(got["RELIC.TOUCH_OF_OROBAS"], [0, 0, 0, 0, 1, 1, 0, 0, 0, 0])

    def test_capsule_contents_are_handed_over(self):
        got = tally("large_capsule")
        self.assertEqual(got["RELIC.LARGE_CAPSULE"], [1, 1, 0, 0, 1, 0, 0, 0, 0, 0])
        self.assertEqual(got["RELIC.BLOOD_VIAL"], [1, 1, 0, 0, 0, 0, 1, 1, 0, 0])
        self.assertEqual(got["RELIC.POWER_CELL"], [1, 1, 0, 0, 0, 0, 1, 1, 0, 0])
        self.assertEqual(tally("small_capsule")["RELIC.PETRIFIED_TOAD"], [1, 1, 0, 0, 0, 0, 1, 1, 0, 0])

    def test_fool_upgrade_was_and_stays_handed_over(self):
        self.assertEqual(tally("touch_fool")["RELIC.STORYTELLER"], [1, 1, 0, 0, 0, 0, 1, 1, 0, 0])

    def test_partial_old_node_with_touch_is_still_partial(self):
        # a node an old profile lists as only the relic taken (Touch + its upgrade) must not read as a 2-relic offer
        offered = {"RELIC.TOUCH_OF_OROBAS": [{"floor": 16, "type": "ancient", "enc": "EVENT.OROBAS", "picked": True}],
                   "RELIC.INFUSED_CORE": [{"floor": 16, "type": "ancient", "enc": "EVENT.OROBAS", "picked": True}]}
        picks = {}
        handler._tally_picks(picks, {"char": "DEFECT", "relicsOffered": offered}, True)
        self.assertEqual(picks["DEFECT"]["relics"], {   # obtained, but no offer: not a 2-relic one
            rid: [1, 1, 0, 0, 0, 0, 1, 1, 0, 0] for rid in offered})


class ParserTests(unittest.TestCase):
    """The parser emits the clean shape itself, from the real run-file screens."""

    def parse(self, name, choose=None):
        fx = copy.deepcopy(FIX["run_files"][name])
        ps = fx["node"]["player_stats"][0]
        if choose:   # turn down the pick: the screen as it would be saved had another relic been taken
            ps["relic_choices"] = [{"choice": f"RELIC.{choose}", "was_picked": True}]
            for c in ps["ancient_choice"]:
                c["was_chosen"] = c["TextKey"] == choose
        hist = [[] for _ in range(fx["act_index"])] + [[fx["node"]]]
        data = {"ascension": 0, "win": False, "start_time": 1000, "build_id": "v0.1", "seed": "S",
                "players": [{"character": fx["character"], "id": 1, "deck": [], "relics": []}], "map_point_history": hist}
        return run.parse_run_data(data, None, 1000)["relicsOffered"]

    def flags(self, got, rid):
        return [(bool(l["picked"]), bool(l.get("granted"))) for l in got.get(f"RELIC.{rid}", [])]

    def test_touch_pick_emits_the_upgrade_as_granted(self):
        got = self.parse("touch_of_orobas")
        self.assertEqual(self.flags(got, "RING_OF_THE_DRAKE"), [(True, True)])
        self.assertEqual(self.flags(got, "TOUCH_OF_OROBAS"), [(True, False)])
        self.assertEqual(self.flags(got, "GLASS_EYE"), [(False, False)])

    def test_another_pick_emits_no_upgrade(self):
        got = self.parse("touch_of_orobas", choose="GLASS_EYE")
        self.assertNotIn("RELIC.RING_OF_THE_DRAKE", got)
        self.assertEqual(self.flags(got, "TOUCH_OF_OROBAS"), [(False, False)])

    def test_capsule_contents_are_granted(self):
        got = self.parse("large_capsule")
        self.assertEqual(self.flags(got, "LARGE_CAPSULE"), [(True, False)])
        self.assertEqual(self.flags(got, "ETERNAL_FEATHER"), [(True, True)])
        self.assertEqual(self.flags(got, "RED_SKULL"), [(True, True)])


class SeedTests(unittest.TestCase):
    def entry(self, name):
        rec = RECORDS[name]
        return handler.seed_entry({"seed": "S", "char": rec["char"], "ts": rec["ts"], "relicsOffered": rec["relicsOffered"]})["r"]

    def test_the_seed_file_marks_what_was_handed_over(self):
        r = self.entry("touch_of_orobas")
        self.assertEqual(r["RELIC.INFUSED_CORE"], [[16, "ancient", "EVENT.OROBAS", 1, 1]])
        self.assertEqual(r["RELIC.TOUCH_OF_OROBAS"], [[16, "ancient", "EVENT.OROBAS", 1]])
        r = self.entry("large_capsule")
        self.assertEqual(r["RELIC.BLOOD_VIAL"], [[0, "ancient", "EVENT.NEOW", 1, 1]])
        self.assertEqual(r["RELIC.LARGE_CAPSULE"], [[0, "ancient", "EVENT.NEOW", 1]])
        self.assertNotIn("RELIC.BLACK_BLOOD", self.entry("touch_skipped"))


@unittest.skipIf(NODE is None, "node is not installed")
class PageTwinTests(unittest.TestCase):
    """js/data.js ancientHandedOver() says what run.ancient_handed_over() says; the Relics page's counts on
    the same records. node runs the page's own functions, cut out of the files."""

    @staticmethod
    def node(script, payload):
        out = subprocess.run([NODE, "-e", script], input=json.dumps(payload), capture_output=True, text=True,
                             timeout=120, encoding="utf-8")
        if out.returncode:
            raise AssertionError(out.stderr)
        return json.loads(out.stdout)

    PRELUDE = r"""
const fs = require('fs'), vm = require('vm');
const read = f => fs.readFileSync(%r + '/' + f, 'utf8');
const cut = (src, from, to) => { const a = src.indexOf(from), b = src.indexOf(to, a); if (a < 0 || b < 0) throw new Error('marker ' + from); return src.slice(a, b); };
const ctx = { console }; vm.createContext(ctx);
vm.runInContext(cut(read('js/data.js'), 'const TOUCH_UPGRADES', '\nDATA.runsData.forEach(run => { if (run.relicsOffered)'), ctx);
vm.runInContext(cut(read('js/relics-page.js'), 'function aggregateRelics()', "// Everybody's tally"), ctx);
vm.runInContext(cut(read('js/seeds.js'), 'function expandSeedLocs', 'function loadSeedOthers'), ctx);
const input = JSON.parse(fs.readFileSync(0, 'utf8'));
""" % str(ROOT).replace("\\", "/")

    def test_same_rule_in_both_languages(self):
        names = list(RECORDS)
        got = self.node(self.PRELUDE + "console.log(JSON.stringify(input.map(r => vm.runInContext('ancientHandedOver', ctx)(r.relicsOffered, r.char))));",
                        [RECORDS[n] for n in names])
        for name, js in zip(names, got):
            rec = RECORDS[name]
            self.assertEqual(js, run.ancient_handed_over(rec["relicsOffered"], rec["char"]), name)
        self.assertEqual(self.node(self.PRELUDE + "console.log(JSON.stringify(ctx.TOUCH_UPGRADES || vm.runInContext('TOUCH_UPGRADES', ctx)));", None),
                         run.TOUCH_UPGRADES)

    def test_relics_page_counts(self):
        script = self.PRELUDE + """
ctx.activeAct = () => 0; ctx.offerAct = () => 1;
const out = {};
for (const [name, rec] of Object.entries(input)) {
  const run = { ...rec, won: true, relicsOffered: vm.runInContext('ancientHandedOver', ctx)(rec.relicsOffered, rec.char) };
  ctx.filterRuns = () => [run];
  const agg = vm.runInContext('aggregateRelics()', ctx);
  out[name] = Object.fromEntries(Object.entries(agg).map(([k, v]) => [k, [v.offered, v.picked, v.skipped, v.obtained]]));
}
console.log(JSON.stringify(out));"""
        got = self.node(script, RECORDS)
        # [offered, picked, skipped, obtained]; the upgrade was [1, 1, 0] offered and picked before
        self.assertEqual(got["touch_of_orobas"]["RELIC.INFUSED_CORE"], [0, 0, 0, 1])
        self.assertEqual(got["touch_of_orobas"]["RELIC.TOUCH_OF_OROBAS"], [1, 1, 0, 1])
        self.assertNotIn("RELIC.BLACK_BLOOD", got["touch_skipped"])
        self.assertEqual(got["touch_skipped"]["RELIC.TOUCH_OF_OROBAS"], [1, 0, 1, 0])
        self.assertEqual(got["large_capsule"]["RELIC.BLOOD_VIAL"], [0, 0, 0, 1])
        self.assertEqual(got["large_capsule"]["RELIC.LARGE_CAPSULE"], [1, 1, 0, 1])
        self.assertEqual(got["small_capsule"]["RELIC.PETRIFIED_TOAD"], [0, 0, 0, 1])
        self.assertEqual(got["touch_fool"]["RELIC.STORYTELLER"], [0, 0, 0, 1])

    def test_seed_file_rows_keep_the_handed_over_flag(self):
        got = self.node(self.PRELUDE + "console.log(JSON.stringify(vm.runInContext('expandSeedLocs', ctx)(input)));",
                        {"RELIC.A": [[16, "ancient", "EVENT.OROBAS", 1, 1]], "RELIC.B": [[16, "ancient", "EVENT.OROBAS", 0]]})
        self.assertEqual(got["RELIC.A"], [{"floor": 16, "type": "ancient", "enc": "EVENT.OROBAS", "picked": True, "granted": True}])
        self.assertEqual(got["RELIC.B"], [{"floor": 16, "type": "ancient", "enc": "EVENT.OROBAS", "picked": False}])


if __name__ == "__main__":
    unittest.main()
