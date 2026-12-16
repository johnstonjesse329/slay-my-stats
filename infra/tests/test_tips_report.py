"""Pure-logic tests for tools/tips_report.py: fixtures only, no network."""
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools"))
import tips_report as tr  # noqa: E402

CHANGES = {"changes": {
    "CARD.BANSHEES_CRY": [{"build": "v0.108.0"}, {"build": "v0.112.0"}],
    "CARD.ABRASIVE": [{"build": "v0.104.0"}],
    "RELIC.BYRDPIP": [{"build": "v0.113.0"}],
}}
NOTES = {"items": [
    {"title": "Beta Patch Notes - v0.104.0", "date": 1776988800, "contents": "[*]Changed [b]Abrasive[/b]"},
    {"title": "Beta Patch Notes - v0.108.0", "date": 1783036800, "contents": "[*]Nerfed [b]Test Boss[/b]"},
]}
BDATES = {"builds": [
    {"buildId": 3, "date": "2026-12-10T00:00Z", "version": "v0.115.0", "public": False},
    {"buildId": 2, "date": "2026-04-24T00:11Z", "version": "v0.104.0", "public": True},
    {"buildId": 1, "date": "2026-07-03T03:24Z", "version": "v0.108.0", "public": False},
]}


def sources():
    return tr.load_builds(CHANGES, NOTES, BDATES)


class Builds(unittest.TestCase):
    def test_builds_sorted_and_dated(self):
        builds, dates, ent, src = sources()
        self.assertEqual(builds, ["v0.104.0", "v0.108.0", "v0.112.0", "v0.113.0", "v0.115.0"])
        self.assertEqual(dates["v0.115.0"], "2026-12-10")
        self.assertEqual(dates["v0.104.0"], "2026-04-24")
        self.assertEqual(dates["v0.108.0"], "2026-07-03")      # dates come from game_build_dates.json only
        self.assertEqual(tr.beta_only_builds(BDATES), {"v0.115.0", "v0.108.0"})
        self.assertEqual(len(src), 3)
        self.assertIn("banshees cry", ent)
        self.assertIn("test boss", ent)       # enemy named only in patch notes

    def test_build_current_at(self):
        builds, dates, _, _ = sources()
        self.assertEqual(tr.build_current_at(builds, dates, "2026-05-01"), "v0.104.0")
        self.assertIsNone(tr.build_current_at(builds, dates, "2026-01-01"))


class Staleness(unittest.TestCase):
    def setUp(self):
        self.builds, self.dates, self.ent, _ = sources()

    def find(self, tips, videos):
        return tr.staleness_findings(tips, videos, self.builds, self.dates, self.ent)

    def test_baseline_is_max_of_reviewed_video_and_date(self):
        tip = {"id": "a", "video": "v", "reviewedBuild": "v0.108.0"}
        self.assertEqual(tr.tip_baseline(tip, {"date": "2026-05-01"}, self.builds, self.dates), "v0.108.0")
        tip = {"id": "a", "video": "v"}
        self.assertEqual(tr.tip_baseline(tip, {"date": "2026-05-01"}, self.builds, self.dates), "v0.104.0")
        self.assertEqual(tr.tip_baseline(tip, {"gameBuild": "v0.113.0", "publicBuild": "v0.104.0"},
                                         self.builds, self.dates), "v0.104.0")   # public build wins over beta
        self.assertEqual(tr.tip_baseline(tip, {"date": "2026-05-01", "gameBuild": "v0.113.0"},
                                         self.builds, self.dates), "v0.113.0")

    def test_name_match_only_after_baseline(self):
        tip = {"id": "t1", "video": "v", "text": "Banshee's Cry is great here."}
        f = self.find([tip], {"v": {"date": "2026-05-01"}})
        self.assertEqual({x["build"] for x in f.values()}, {"v0.108.0", "v0.112.0"})
        tip["reviewedBuild"] = "v0.108.0"
        f = self.find([tip], {"v": {"date": "2026-05-01"}})
        self.assertEqual({x["build"] for x in f.values()}, {"v0.112.0"})
        tip["reviewedBuild"] = "v0.115.0"
        self.assertEqual(self.find([tip], {"v": {"date": "2026-05-01"}}), {})

    def test_lead_marks_beta_only_builds(self):
        tip = {"id": "t1", "video": "v", "text": "Banshee's Cry is great here."}
        f = tr.staleness_findings([tip], {"v": {"date": "2026-05-01"}}, self.builds, self.dates, self.ent,
                                  tr.beta_only_builds(BDATES))
        by = {x["build"]: x["betaOnly"] for x in f.values()}
        self.assertEqual(by, {"v0.108.0": True, "v0.112.0": False})

    def test_tag_match_and_flag(self):
        tip = {"id": "t2", "video": "v", "text": "Keep it simple.", "mechanics": ["Byrdpip"]}
        f = self.find([tip], {"v": {"date": "2026-12-01"}})
        self.assertEqual(len(f), 1)
        self.assertTrue(next(iter(f.values()))["tagged"])

    def test_age_flag_needs_three_builds_and_no_tags(self):
        tip = {"id": "t3", "video": "v", "text": "Plain advice."}
        f = self.find([tip], {"v": {"date": "2026-05-01"}})      # baseline v0.104.0, 4 later builds
        self.assertEqual(list(f), ["t3|v0.115.0|age"])
        tagged = dict(tip, id="t4", mechanics=["Nothing"])
        self.assertEqual(self.find([tagged], {"v": {"date": "2026-05-01"}}), {})
        recent = {"id": "t5", "video": "v", "text": "Plain."}
        self.assertEqual(self.find([recent], {"v": {"date": "2026-12-11"}}), {})   # 0 builds later

    def test_retired_tip_ignored(self):
        tip = {"id": "t6", "video": "v", "text": "Banshee's Cry", "retired": True}
        self.assertEqual(self.find([tip], {"v": {"date": "2026-05-01"}}), {})

    def test_short_word_not_matched_inside_word(self):
        tip = {"id": "t7", "video": "v", "text": "The abrasives of life", "reviewedBuild": "v0.103.0"}
        self.assertEqual([x for x in self.find([tip], {}).values() if x["kind"] == "lead"], [])

    def test_merge_does_not_duplicate_and_resolves(self):
        cur = {"a|v0.108.0|x": {"tip": "a", "build": "v0.108.0", "kind": "lead"}}
        m, new = tr.merge_findings({}, cur, "2026-12-16", {})
        self.assertEqual(new, ["a|v0.108.0|x"])
        m2, new2 = tr.merge_findings(m, cur, "2027-01-20", {})
        self.assertEqual(new2, [])
        self.assertEqual(m2["a|v0.108.0|x"]["first_seen"], "2026-12-16")
        m3, _ = tr.merge_findings(m2, {}, "2027-02-01", {})
        self.assertEqual(m3, {})


class Links(unittest.TestCase):
    OK = {"ok": True, "status": 200, "attempts": 1, "title": "T", "author": "A", "author_url": "u"}
    BAD = {"ok": False, "status": 404, "attempts": 1, "definitive": True}

    def test_two_runs_needed_for_dead(self):
        e, v = tr.apply_link_result(None, self.OK, "r1")
        self.assertEqual(v, "ok")
        e, v = tr.apply_link_result(e, self.BAD, "r2")
        self.assertEqual(v, "failing")
        e, v = tr.apply_link_result(e, self.BAD, "r2")      # same run again does not count twice
        self.assertEqual(v, "failing")
        e, v = tr.apply_link_result(e, self.BAD, "r3")
        self.assertEqual(v, "dead")

    def test_success_resets(self):
        e, _ = tr.apply_link_result(None, self.BAD, "r1")
        e, v = tr.apply_link_result(e, self.OK, "r2")
        self.assertEqual((v, e["fail_runs"]), ("ok", []))
        e, v = tr.apply_link_result(e, self.BAD, "r3")
        self.assertEqual(v, "failing")

    def test_three_retries_in_one_run_is_dead(self):
        out = {"ok": False, "status": "network", "attempts": 3}
        _, v = tr.apply_link_result(None, out, "r1")
        self.assertEqual(v, "dead")

    def test_metadata_change_is_not_access_failure(self):
        e, _ = tr.apply_link_result(None, self.OK, "r1")
        e, v = tr.apply_link_result(e, dict(self.OK, title="New"), "r2")
        self.assertEqual((v, e["changed"], e["fail_runs"]), ("metadata", ["title"], []))

    def test_oembed_retries_transient_then_stops_on_404(self):
        calls = []

        def flaky(url):
            calls.append(url)
            raise OSError("boom")
        out = tr.oembed_check("abc", flaky)
        self.assertEqual((out["ok"], out["attempts"], len(calls)), (False, 3, 3))
        out = tr.oembed_check("abc", lambda u: (404, ""))
        self.assertEqual((out["attempts"], out["definitive"]), (1, True))
        body = json.dumps({"title": "T", "author_name": "A", "author_url": "u"})
        self.assertTrue(tr.oembed_check("abc", lambda u: (200, body))["ok"])


class NewVideos(unittest.TestCase):
    FEED = """<feed xmlns="http://www.w3.org/2005/Atom" xmlns:yt="http://www.youtube.com/xml/schemas/2015">
    <entry><yt:videoId>new1</yt:videoId><title>New</title><published>2026-12-10T10:00:00+00:00</published></entry>
    <entry><yt:videoId>old1</yt:videoId><title>Old</title><published>2026-01-10T10:00:00+00:00</published></entry>
    <entry><yt:videoId>known</yt:videoId><title>K</title><published>2026-12-11T10:00:00+00:00</published></entry>
    <entry><yt:videoId>rej</yt:videoId><title>R</title><published>2026-12-12T10:00:00+00:00</published></entry>
    </feed>"""

    def test_dedup(self):
        feed = tr.parse_feed(self.FEED)
        self.assertEqual(len(feed), 4)
        cands = {}
        fresh = tr.new_candidates(feed, "X", {"known"}, {"rej": "rejected"}, cands, "2026-12-01")
        self.assertEqual(fresh, ["new1"])
        self.assertEqual(cands["new1"]["captions"], "pending")
        again = tr.new_candidates(feed, "X", {"known"}, {"rej": "rejected"}, cands, "2026-12-01")
        self.assertEqual(again, [])

    def test_channel_id_from_page(self):
        self.assertEqual(tr.channel_id_from_page('x "channelId":"UC' + "a" * 22 + '" y'), "UC" + "a" * 22)
        self.assertIsNone(tr.channel_id_from_page("nothing"))

    def test_resolve_channels(self):
        page = '"channelId":"UC' + "b" * 22 + '"'
        watch = {"creators": [{"name": "A", "channelId": ""}, {"name": "B", "channelId": "UCfixed"},
                              {"name": "Riptide Labs", "channelId": ""}]}
        tips = [{"creator": "A", "video": "v1"}]
        chans = {}
        left = tr.resolve_channels(watch, tips, {"v1": {"author_url": "https://youtube.com/@a"}}, chans,
                                   lambda u: (200, page))
        self.assertEqual(chans, {"A": "UC" + "b" * 22, "B": "UCfixed"})
        self.assertEqual(left, ["Riptide Labs"])


class OfflineRun(unittest.TestCase):
    def test_offline_run_writes_report_and_persists_findings_once(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d) / "repo"
            (root / "site" / "tips").mkdir(parents=True)
            (root / "tools").mkdir()
            (root / "site" / "tips" / "tips.json").write_text(json.dumps({
                "videos": {"v": {"date": "2026-05-01"}},
                "tips": [{"id": "t1", "video": "v", "text": "Banshee's Cry"}]}), encoding="utf-8")
            (root / "card_versions_changes.json").write_text(json.dumps(CHANGES), encoding="utf-8")
            (root / "tools" / "patch_notes_card_changes.json").write_text(json.dumps(NOTES), encoding="utf-8")
            sd = Path(d) / "state"
            rep = tr.run(offline=True, today="2026-12-16", root=root, state_dir=sd)
            text = rep.read_text(encoding="utf-8")
            self.assertIn("banshee", text.lower())
            self.assertIn("Not checked (offline run)", text)
            n = len(json.loads((sd / "state.json").read_text())["findings"])
            tr.run(offline=True, today="2026-12-17", root=root, state_dir=sd)
            st = json.loads((sd / "state.json").read_text())
            self.assertEqual(len(st["findings"]), n)
            self.assertEqual(st["runs"], 2)
            self.assertTrue(all(f["first_seen"] == "2026-12-16" for f in st["findings"].values()))


class CaptionCap(unittest.TestCase):
    def _setup(self, d, n):
        root = Path(d) / "repo"
        (root / "site" / "tips").mkdir(parents=True)
        (root / "tools").mkdir()
        (root / "site" / "tips" / "tips.json").write_text(json.dumps({"videos": {}, "tips": []}), encoding="utf-8")
        (root / "tools" / "tips_watchlist.json").write_text(
            json.dumps({"creators": [{"name": "X", "channelId": "UCx"}]}), encoding="utf-8")
        sd = Path(d) / "state"
        sd.mkdir()
        cands = {"v%02d" % i: {"creator": "X", "title": "t", "published": "2026-12-%02d" % (i + 1),
                               "captions": "pending", "caption_attempts": 0} for i in range(n)}
        (sd / "state.json").write_text(json.dumps({"candidates": cands, "channels": {"X": "UCx"}}), encoding="utf-8")
        return root, sd

    @staticmethod
    def _get(url):
        return 200, '<feed xmlns="http://www.w3.org/2005/Atom"></feed>'

    def _run(self, d, n, fetch, cap):
        root, sd = self._setup(d, n)
        sleeps = []
        rep = tr.run(today="2026-12-16", root=root, state_dir=sd, get=self._get,
                     fetch_captions=fetch, max_captions=cap, sleep=sleeps.append)
        return rep.read_text(encoding="utf-8"), json.loads((sd / "state.json").read_text()), sleeps

    def test_cap_oldest_first_and_sleeps(self):
        seen = []

        def fetch(vid, cache):
            seen.append(vid)
            return "ok", ""
        with tempfile.TemporaryDirectory() as d:
            _, st, sleeps = self._run(d, 10, fetch, 3)
        self.assertEqual(seen, ["v00", "v01", "v02"])
        self.assertEqual(len(sleeps), 2)
        self.assertTrue(all(3 <= s <= 6 for s in sleeps))
        self.assertEqual(sum(c["captions"] == "pending" for c in st["candidates"].values()), 7)

    def test_block_stops_run_without_attempt(self):
        seen = []

        def fetch(vid, cache):
            seen.append(vid)
            return ("ok", "") if len(seen) == 1 else ("blocked", "IpBlocked")
        with tempfile.TemporaryDirectory() as d:
            text, st, _ = self._run(d, 10, fetch, 6)
        self.assertEqual(len(seen), 2)
        self.assertIn("YouTube blocked this IP for captions; retry later", text)
        pend = [c for c in st["candidates"].values() if c["captions"] == "pending"]
        self.assertEqual(len(pend), 9)
        self.assertTrue(all(c["caption_attempts"] == 0 for c in pend))

    def test_try_captions_maps_ip_block(self):
        import types
        mod = types.ModuleType("youtube_transcript_api")

        class IpBlocked(Exception):
            pass

        class Api:
            @staticmethod
            def get_transcript(v):
                raise IpBlocked()
        mod.YouTubeTranscriptApi = Api
        sys.modules["youtube_transcript_api"] = mod
        try:
            with tempfile.TemporaryDirectory() as d:
                self.assertEqual(tr.try_captions("v", Path(d)), ("blocked", "IpBlocked"))
        finally:
            del sys.modules["youtube_transcript_api"]


if __name__ == "__main__":
    unittest.main()
