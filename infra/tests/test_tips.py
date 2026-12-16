"""Tips page: the committed tips (site/tips/tips.json) pass build_site.tips_data(), a bad tip fails it loudly, and
site/tips.js's filtering, counts, spread pick and address logic (run in node).

    infra\\.venv\\Scripts\\python.exe -m unittest infra.tests.test_tips
"""
import copy
import datetime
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

    def test_every_video_has_a_valid_upload_date_and_none_is_unused(self):
        videos = DOC.get("videos")
        self.assertIsInstance(videos, dict, "tips.json has no 'videos' object")
        today = datetime.date.today()
        used = {t["video"] for t in DOC["tips"]}
        for vid in sorted(used - set(videos)):
            self.fail(f"video {vid} has tips but no entry in 'videos'")
        for vid in sorted(set(videos) - used):
            self.fail(f"video {vid} is in 'videos' but has no tips")
        for vid, info in videos.items():
            raw = info.get("date") if isinstance(info, dict) else None
            self.assertIsInstance(raw, str, f"video {vid}: date missing")
            self.assertRegex(raw, r"^\d{4}-\d{2}-\d{2}$", f"video {vid}: date {raw!r} is not YYYY-MM-DD")
            try:
                day = datetime.date.fromisoformat(raw)
            except ValueError:
                self.fail(f"video {vid}: date {raw!r} is not a real date")
            self.assertLessEqual(day, today, f"video {vid}: date {raw} is in the future")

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

    # ---- lifecycle ----
    def lifecycle(self, mutate):
        """DOC with tips 0..3 changed by mutate(tips); returns the checked doc or raises PageError."""
        doc = copy.deepcopy(DOC)
        mutate(doc["tips"], doc)
        return self.check(doc)

    def fails(self, mutate, word):
        with self.assertRaises(build_site.PageError) as cm:
            self.lifecycle(mutate)
        self.assertIn(word, str(cm.exception))

    @staticmethod
    def mark(tip, status, **extra):
        tip.update(status=status, **extra)
        if status != "active":
            tip.setdefault("statusReason", "changed in a later patch")

    def test_every_video_has_a_game_build(self):
        for info in DOC["videos"].values():
            self.assertRegex(info["gameBuild"], r"^v\d+\.\d+\.\d+$")
        self.fails(lambda ts, d: d["videos"][ts[0]["video"]].pop("gameBuild"), "gameBuild")
        self.fails(lambda ts, d: d["videos"][ts[0]["video"]].update(gameBuild=" "), "gameBuild")

    def test_public_build_guard(self):
        for info in DOC["videos"].values():
            self.assertRegex(info["publicBuild"], r"^v\d+\.\d+\.\d+$")
        self.fails(lambda ts, d: d["videos"][ts[0]["video"]].update(publicBuild="0.1"), "publicBuild")
        self.fails(lambda ts, d: d["videos"][ts[0]["video"]].update(publicBuild=5), "publicBuild")
        self.lifecycle(lambda ts, d: d["videos"][ts[0]["video"]].pop("publicBuild"))

    def test_game_build_dates_file(self):
        doc = json.loads((ROOT / "tools" / "game_build_dates.json").read_text(encoding="utf-8"))
        rows = doc["builds"]
        self.assertIn("_note", doc)
        dates = [datetime.datetime.strptime(r["date"], "%Y-%m-%dT%H:%MZ") for r in rows]
        self.assertEqual(dates, sorted(dates, reverse=True))          # newest first
        ids = [r["buildId"] for r in rows]
        self.assertEqual(len(ids), len(set(ids)))
        for r in rows:
            self.assertIsInstance(r["public"], bool)
            self.assertTrue(r["version"] is None or __import__("re").fullmatch(r"v\d+\.\d+\.\d+", r["version"]))
        versioned = [r for r in rows if r["version"]]
        for vid, info in DOC["videos"].items():
            end = datetime.datetime.strptime(info["date"], "%Y-%m-%d") + datetime.timedelta(days=1)
            def newest(public_only):
                for r, d in zip(rows, dates):
                    if r["version"] and d < end and (r["public"] or not public_only):
                        return r["version"]
            self.assertIn(info["gameBuild"], {r["version"] for r in versioned}, vid)
            self.assertIn(info["publicBuild"], {r["version"] for r in versioned if r["public"]}, vid)
            self.assertEqual(info["gameBuild"], newest(False), vid)
            self.assertEqual(info["publicBuild"], newest(True), vid)

    def test_status_guards(self):
        self.fails(lambda ts, d: ts[0].update(status="old"), "unknown status")
        self.fails(lambda ts, d: ts[0].update(status="outdated"), "statusReason")
        self.fails(lambda ts, d: ts[0].update(status="retired", statusReason=" "), "statusReason")
        self.lifecycle(lambda ts, d: ts[0].update(status="active"))
        self.lifecycle(lambda ts, d: ts[0].update(status="outdated", statusReason="x"))

    def test_reviewed_build_and_mechanics_guards(self):
        self.fails(lambda ts, d: ts[0].update(reviewedBuild=5), "reviewedBuild")
        self.fails(lambda ts, d: ts[0].update(mechanics="CARD.X"), "mechanics")
        self.fails(lambda ts, d: ts[0].update(mechanics=["CARD.X", 3]), "mechanics")
        self.lifecycle(lambda ts, d: ts[0].update(mechanics=["CARD.X", "RELIC.Y"], reviewedBuild="v0.115.0"))

    def test_superseded_by_guards(self):
        a, b, c = 0, 1, 2
        self.fails(lambda ts, d: (self.mark(ts[a], "outdated", supersededBy="nope")), "not a tip id")
        self.fails(lambda ts, d: (self.mark(ts[a], "outdated", supersededBy=ts[a]["id"])), "itself")

        def loop(ts, d):
            self.mark(ts[a], "outdated", supersededBy=ts[b]["id"])
            self.mark(ts[b], "outdated", supersededBy=ts[a]["id"])
        self.fails(loop, "loops")

        def three_loop(ts, d):
            self.mark(ts[a], "outdated", supersededBy=ts[b]["id"])
            self.mark(ts[b], "outdated", supersededBy=ts[c]["id"])
            self.mark(ts[c], "outdated", supersededBy=ts[a]["id"])
        self.fails(three_loop, "loops")

        def ends_outdated(ts, d):
            self.mark(ts[a], "outdated", supersededBy=ts[b]["id"])
            self.mark(ts[b], "outdated")
        self.fails(ends_outdated, "not active")

        def ends_retired(ts, d):
            self.mark(ts[a], "outdated", supersededBy=ts[b]["id"])
            self.mark(ts[b], "retired")
        self.fails(ends_retired, "not active")

    def test_page_data_strips_retired_and_reasons_and_resolves_chains(self):
        doc = copy.deepcopy(DOC)
        t = doc["tips"]
        self.mark(t[0], "outdated", supersededBy=t[1]["id"], statusReason="SECRET-A", reviewedBuild="v0.115.0", mechanics=["CARD.X"])
        self.mark(t[1], "outdated", supersededBy=t[2]["id"], statusReason="SECRET-B")
        self.mark(t[3], "outdated", statusReason="SECRET-C")
        self.mark(t[4], "retired", statusReason="SECRET-D")
        page = build_site.tips_page_doc(self.check(doc))
        by = {x["id"]: x for x in page["tips"]}
        self.assertNotIn(t[4]["id"], by)
        self.assertEqual(len(page["tips"]), len(DOC["tips"]) - 1)
        self.assertEqual(by[t[0]["id"]]["supersededBy"], t[2]["id"])  # resolved to the active end of the chain
        self.assertEqual(by[t[1]["id"]]["supersededBy"], t[2]["id"])
        self.assertIsNone(by[t[3]["id"]]["supersededBy"])
        self.assertEqual(by[t[0]["id"]]["status"], "outdated")
        self.assertNotIn("status", by[t[2]["id"]])
        text = json.dumps(page)
        self.assertNotIn("SECRET", text)
        for key in ("statusReason", "reviewedBuild", "mechanics"):
            self.assertNotIn(f'"{key}":', text)
        self.assertTrue(all("gameBuild" in v and "publicBuild" not in v for v in page["videos"].values()))

    def test_site_data_is_built_from_the_page_doc(self):
        out = json.loads(build_site.tips_site_data())
        self.assertEqual(len(out["tips"]), len(DOC["tips"]))
        self.assertNotIn("statusReason", json.dumps(out))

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

    def test_groups_list_newest_video_first_and_preview_draws_newest_per_creator(self):
        doc = {"topics": ["pathing"], "videos": {"old": {"date": "2026-01-02"}, "new": {"date": "2026-03-04"}}, "tips": [
            {**tip("A", "pathing", n=1), "video": "old"}, {**tip("A", "pathing", n=2), "video": "new"},
            {**tip("B", "pathing", n=3), "video": "old"}, {**tip("B", "pathing", n=4), "video": "old"},
            {**tip("C", "pathing", n=5), "video": "new"}]}
        out = TipsDataTest.node("""
          const S = require(process.argv[1]), doc = JSON.parse(require('fs').readFileSync(0, 'utf8'));
          const g = S.groups(doc, { char: "all", topic: "all", creator: "all" }, new Set())[0];
          console.log(JSON.stringify([g.tips.map(t => t.t), g.shown.map(t => t.t), S.fmtDate("2026-03-08").includes("2026")]));
        """, doc)
        self.assertEqual(out, [[2, 5, 1, 3, 4], [2, 5, 3], True])

    def test_address_round_trip_drops_defaults_and_ignores_unknowns(self):
        out = self.run_js("""
          const a = S.parseQuery("?char=Silent&topic=elites&creator=frost-prime", doc);
          const b = S.parseQuery("?char=fool&topic=nope&creator=x", doc);
          console.log(JSON.stringify([a, S.buildQuery(a), b, S.buildQuery(b), S.buildQuery({ char: "all", topic: "elites", creator: "all" })]));
        """)
        self.assertEqual(out, [{"char": "silent", "topic": "elites", "creator": "frost-prime", "outdated": False},
                               "?char=silent&topic=elites&creator=frost-prime",
                               {"char": "all", "topic": "all", "creator": "all", "outdated": False}, "", "?topic=elites"])

    def test_outdated_tips_hide_by_default_and_the_address_keeps_the_switch(self):
        doc = {"topics": ["pathing"], "videos": {"v": {"date": "2026-01-02", "gameBuild": "v0.100.0"}}, "tips": [
            tip("A", "pathing", n=1), {**tip("A", "pathing", n=2), "status": "outdated", "supersededBy": "A-pathing-1"},
            {**tip("B", "pathing", "Silent", n=3), "status": "outdated", "supersededBy": None}]}
        out = TipsDataTest.node("""
          const S = require(process.argv[1]), doc = JSON.parse(require('fs').readFileSync(0, 'utf8'));
          const off = { char: "all", topic: "all", creator: "all", outdated: false }, on = { ...off, outdated: true };
          const q = S.parseQuery("?outdated=1&topic=pathing", doc), none = S.parseQuery("?outdated=1", { ...doc, tips: [doc.tips[0]] });
          const g = (st, n) => S.groups(doc, st, new Set())[0].tips.length;
          console.log(JSON.stringify([S.matching(doc.tips, off).length, S.matching(doc.tips, on).length, g(off), g(on),
            S.count(doc.tips, off, "char", "char", "silent"), S.count(doc.tips, on, "char", "char", "silent"),
            q, S.buildQuery(q), S.buildQuery(on), S.buildQuery(off), S.parseQuery("?outdated=0", doc).outdated, none.outdated,
            S.videoBuild(doc, doc.tips[0]), S.TEXT.outdatedNote("v0.100.0"), S.TEXT.seeNewer, S.TEXT.buildAtUpload("v0.100.0"), S.TEXT.showOutdated]));
        """, doc)
        self.assertEqual(out, [1, 3, 1, 3, 0, 1, {"char": "all", "topic": "pathing", "creator": "all", "outdated": True},
                               "?topic=pathing&outdated=1", "?outdated=1", "", False, False, "v0.100.0",
                               "From build v0.100.0, since changed.", "See the newer tip.",
                               "Build current at upload: v0.100.0", "Show outdated tips"])

    def test_newer_tip_link_clears_filters_only_when_the_target_is_filtered_out(self):
        doc = {"topics": ["pathing", "elites"], "tips": [
            tip("A", "elites", "Silent", n=1), {**tip("B", "pathing", n=2), "status": "outdated", "supersededBy": "A-elites-1"}]}
        out = TipsDataTest.node("""
          const S = require(process.argv[1]), doc = JSON.parse(require('fs').readFileSync(0, 'utf8'));
          const st = { char: "all", topic: "all", creator: "all", outdated: true };
          console.log(JSON.stringify([S.reveal(doc, st, "A-elites-1"), S.reveal(doc, { ...st, char: "defect" }, "A-elites-1"),
            S.reveal(doc, { ...st, topic: "pathing" }, "A-elites-1"), S.reveal(doc, st, "nope")]));
        """, doc)
        clear = {"char": "all", "topic": "all", "creator": "all"}
        self.assertEqual(out, [{"patch": {}, "topic": "elites"}, {"patch": clear, "topic": "elites"},
                               {"patch": clear, "topic": "elites"}, None])

    def test_time_and_link(self):
        out = self.run_js("""console.log(JSON.stringify([S.fmtTime(5), S.fmtTime(65), S.fmtTime(3600), S.fmtTime(3725), S.videoUrl({ video: "abc", t: 90 })]))""")
        self.assertEqual(out, ["0:05", "1:05", "1:00:00", "1:02:05", "https://www.youtube.com/watch?v=abc&t=90"])


if __name__ == "__main__":
    unittest.main()
