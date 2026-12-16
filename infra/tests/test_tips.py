"""Tips page: the committed tips (site/tips/tips.json) pass build_site.tips_data(), a bad tip fails it loudly, and
site/tips.js's filtering, counts, spread pick and address logic (run in node).

    infra\\.venv\\Scripts\\python.exe -m unittest infra.tests.test_tips
"""
import copy
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

INFRA = Path(__file__).resolve().parents[1]
ROOT = INFRA.parent
sys.path[:0] = [str(INFRA), str(ROOT)]
import build_site  # noqa: E402

NODE = shutil.which("node")
DOC = json.loads(build_site.TIPS_FILE.read_text(encoding="utf-8"))


class TipsDataTest(unittest.TestCase):
    def check(self, doc):
        with tempfile.TemporaryDirectory() as tmp:
            f = Path(tmp) / "tips.json"
            f.write_text(json.dumps(doc), encoding="utf-8")
            return build_site.tips_data(f)

    def bad(self, mutate, word):
        doc = copy.deepcopy(DOC)
        mutate(doc["tips"][0])
        with self.assertRaises(build_site.PageError) as cm:
            self.check(doc)
        self.assertIn(word, str(cm.exception))

    def test_committed_tips_pass(self):
        doc = build_site.tips_data()
        self.assertGreater(len(doc["tips"]), 0)
        # every tip is in exactly one topic group
        self.assertEqual(sum(len([t for t in doc["tips"] if t["topic"] == k]) for k in doc["topics"]), len(doc["tips"]))

    def test_empty_text(self):
        self.bad(lambda t: t.update(text="  "), "text")

    def test_doubt_marker_fails(self):
        self.bad(lambda t: t.update(text="Take Shadowmeld (?) early"), "doubt marker")
        self.bad(lambda t: t.update(text="Fight the Frog Parasite? early"), "doubt marker")

    def test_missing_creator_and_video(self):
        self.bad(lambda t: t.pop("creator"), "creator")
        self.bad(lambda t: t.update(video=""), "video")

    def test_bad_time(self):
        self.bad(lambda t: t.update(t=-1), "whole number")
        self.bad(lambda t: t.update(t=1.5), "whole number")
        self.bad(lambda t: t.update(t="9"), "whole number")

    def test_unknown_character_topic_act(self):
        self.bad(lambda t: t.update(character="Nobody"), "character")
        self.bad(lambda t: t.update(topic="memes"), "topic")
        self.bad(lambda t: t.update(act="4"), "act")

    def test_repeated_id(self):
        doc = copy.deepcopy(DOC)
        doc["tips"][1]["id"] = doc["tips"][0]["id"]
        with self.assertRaises(build_site.PageError):
            self.check(doc)

    def test_topic_list_must_match(self):
        doc = copy.deepcopy(DOC)
        doc["topics"] = doc["topics"][::-1]
        with self.assertRaises(build_site.PageError):
            self.check(doc)

    def test_labels_cover_every_topic_and_creators_have_distinct_slugs(self):
        out = self.node("""
          const T = require(process.argv[1]).TEXT, doc = JSON.parse(require('fs').readFileSync(0, 'utf8'));
          const slugs = require(process.argv[1]).creators(doc.tips).map(c => c.key);
          console.log(JSON.stringify({ missing: doc.topics.filter(k => !T.topics[k]), dup: slugs.length - new Set(slugs).size }));
        """, DOC)
        self.assertEqual(out, {"missing": [], "dup": 0})

    @staticmethod
    def node(script, doc):
        if not NODE:
            raise unittest.SkipTest("node is not installed")
        r = subprocess.run([NODE, "-e", script, str(ROOT / "site" / "tips.js")], input=json.dumps(doc),
                           capture_output=True, text=True, encoding="utf-8", check=True)
        return json.loads(r.stdout)


def tip(creator, topic, character="any", act="any", n=0):
    return {"id": f"{creator}-{topic}-{n}", "text": "x", "topic": topic, "character": character, "act": act,
            "creator": creator, "video": "v", "t": n}


@unittest.skipUnless(NODE, "node is not installed")
class TipsLogicTest(unittest.TestCase):
    DOC = {"topics": ["pathing", "elites"], "tips": [
        tip("A", "elites", "Silent", n=1), tip("A", "elites", "any", n=2), tip("A", "elites", "any", n=3),
        tip("B", "elites", "Silent", n=4), tip("C", "elites", "Defect", n=5), tip("C", "pathing", "any", n=6),
        tip("Frost Prime", "pathing", "Silent", "1", n=7)]}

    def run_js(self, body):
        script = "const S = require(process.argv[1]), doc = JSON.parse(require('fs').readFileSync(0, 'utf8'));" + body
        return TipsDataTest.node(script, self.DOC)

    def test_tab_and_chip_counts_follow_the_other_filters(self):
        out = self.run_js("""
          const st = { char: "all", topic: "elites", creator: "all" };
          console.log(JSON.stringify({ chars: S.characters(doc.tips),
            silent: S.count(doc.tips, st, "char", "char", "silent"), all: S.matching(doc.tips, { ...st, char: "all" }).length,
            pathing: S.count(doc.tips, { ...st, char: "silent" }, "topic", "topic", "pathing"),
            shown: S.matching(doc.tips, { char: "silent", topic: "all", creator: "all" }).length }));
        """)
        self.assertEqual(out, {"chars": ["silent", "defect"], "silent": 2, "all": 5, "pathing": 1, "shown": 3})

    def test_character_tab_leaves_out_general_tips(self):
        out = self.run_js("""console.log(JSON.stringify(S.matching(doc.tips, { char: "silent", topic: "all", creator: "all" }).map(t => t.character)))""")
        self.assertEqual(set(out), {"Silent"})

    def test_all_topics_preview_spreads_creators_in_source_order(self):
        out = self.run_js("""
          const g = S.groups(doc, { char: "all", topic: "all", creator: "all" }, new Set());
          const open = S.groups(doc, { char: "all", topic: "all", creator: "all" }, new Set(["elites"]));
          const one = S.groups(doc, { char: "all", topic: "elites", creator: "all" }, new Set());
          console.log(JSON.stringify([g.map(x => [x.topic, x.tips.length, x.shown.map(t => t.t)]), open[1].shown.length, one.length, one[0].shown.length]));
        """)
        self.assertEqual(out, [[["pathing", 2, [6, 7]], ["elites", 5, [1, 4, 5]]], 5, 1, 5])

    def test_address_round_trip_drops_defaults_and_ignores_unknowns(self):
        out = self.run_js("""
          const a = S.parseQuery("?char=Silent&topic=elites&creator=frost-prime", doc);
          const b = S.parseQuery("?char=fool&topic=nope&creator=x", doc);
          console.log(JSON.stringify([a, S.buildQuery(a), b, S.buildQuery(b), S.buildQuery({ char: "all", topic: "elites", creator: "all" })]));
        """)
        self.assertEqual(out, [{"char": "silent", "topic": "elites", "creator": "frost-prime"},
                               "?char=silent&topic=elites&creator=frost-prime",
                               {"char": "all", "topic": "all", "creator": "all"}, "", "?topic=elites"])

    def test_time_and_link(self):
        out = self.run_js("""console.log(JSON.stringify([S.fmtTime(5), S.fmtTime(65), S.fmtTime(3600), S.fmtTime(3725), S.videoUrl({ video: "abc", t: 90 })]))""")
        self.assertEqual(out, ["0:05", "1:05", "1:00:00", "1:02:05", "https://www.youtube.com/watch?v=abc&t=90"])


if __name__ == "__main__":
    unittest.main()
