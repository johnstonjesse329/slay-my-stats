"""Tests for the mod snapshot check (snapshots.py): which stats snapshot each uploaded run was
rated on, compared with the current pack, reported to the owner in the morning digest only.

    infra\\.venv\\Scripts\\python.exe -m unittest discover infra/tests
"""
import contextlib
import gzip
import io
import json
import sys
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(REPO), str(REPO / "infra" / "lambda" / "ingest"), str(REPO / "tools")]

import digest_html  # noqa: E402
import handler  # noqa: E402
import snapshots  # noqa: E402
from test_ingest import NOW, STEAM_ID, MemStore, Uploads, body_of, colour_of, minimal_run  # noqa: E402

DAY = 86400
BUILT = 1_700_000_000
PACK = {"built": BUILT, "id": "cafe000001"}
ENDED = BUILT + 3600  # a run that ended an hour after the pack was built


def mod_run(start, version="0.0.13", snapshot=None, **mod):
    r = minimal_run(start)
    r["slay_my_stats_mod"] = {"version": version, "mods": [], **mod}
    if snapshot is not None:
        r["slay_my_stats_mod"]["health"] = {"snapshot": snapshot}
    return r


def snap(built=BUILT, **kw):
    return {"source": "downloaded", "built": built, "id": "old0000001", "ageDays": 0, **kw}


class ClassifyTests(unittest.TestCase):
    def cls(self, record, ended=ENDED, pack=PACK):
        return snapshots.classify(record, ended, pack)

    def test_same_id_is_current_even_when_far_apart_in_time(self):
        self.assertEqual(self.cls({**snapshots.read_record(mod_run(1, snapshot=snap(5, id="cafe000001")))[1]}), "current")

    def test_within_two_days_is_current_older_is_stale(self):
        for age, want in ((0, "current"), (2 * DAY, "current"), (2 * DAY + 1, "stale"), (7 * DAY, "stale")):
            with self.subTest(age=age):
                rec = snapshots.read_record(mod_run(1, snapshot=snap(BUILT - age)))[1]
                self.assertEqual(self.cls(rec), want)

    def test_clock_skew_up_to_a_day_ahead_is_current_beyond_is_bad(self):
        for ahead, want in ((DAY - 60, "current"), (DAY, "current"), (DAY + 1, "bad")):
            with self.subTest(ahead=ahead):
                rec = snapshots.read_record(mod_run(1, snapshot=snap(BUILT + ahead)))[1]
                self.assertEqual(self.cls(rec, ended=ENDED + 10 * DAY), want)

    def test_a_late_upload_is_judged_against_the_pack_of_its_day(self):
        # The run ended two days before the current pack was built, on the pack of that day.
        ended = BUILT - 2 * DAY
        rec = snapshots.read_record(mod_run(1, snapshot=snap(ended - 3600)))[1]
        self.assertEqual(self.cls(rec, ended=ended), "current")

    def test_bad_build_times(self):
        for built in (None, 0, -5, "yesterday", True, 10 ** 12, float("nan"), [1]):
            with self.subTest(built=built):
                rec = snapshots.read_record(mod_run(1, snapshot={"source": "downloaded", "built": built}))[1]
                self.assertEqual(self.cls(rec), "bad")

    def test_none_source_without_a_build_time_is_bad(self):
        rec = snapshots.read_record(mod_run(1, snapshot={"source": "none"}))[1]
        self.assertEqual(self.cls(rec), "bad")

    def test_override_wins_and_no_record_is_unknown(self):
        rec = snapshots.read_record(mod_run(1, snapshot=snap(override="cdn.example.test")))[1]
        self.assertEqual((rec["override"], self.cls(rec)), ("cdn.example.test", "override"))
        self.assertEqual(self.cls(None), "unknown")

    def test_without_pack_meta_nothing_is_judged_stale(self):
        rec = snapshots.read_record(mod_run(1, snapshot=snap(1)))[1]
        self.assertEqual(self.cls(rec, pack=None), "unchecked")
        self.assertEqual(self.cls(None, pack=None), "unknown")


class ReadRecordTests(unittest.TestCase):
    def test_run_without_the_mod_object_is_not_counted(self):
        self.assertIsNone(snapshots.read_record(minimal_run(1)))
        self.assertIsNone(snapshots.read_record({"slay_my_stats_mod": "x"}))

    def test_mod_without_a_record_is_unknown_and_keeps_its_version(self):
        self.assertEqual(snapshots.read_record(mod_run(1, "0.0.9")), ("0.0.9", None))

    def test_wrong_types_are_ignored_never_raise(self):
        for health in (None, [], "x", {"snapshot": []}, {"snapshot": "x"}, {"snapshot": None}):
            with self.subTest(health=health):
                r = mod_run(1)
                r["slay_my_stats_mod"]["health"] = health
                self.assertEqual(snapshots.read_record(r), ("0.0.13", None))
        r = mod_run(1, snapshot={"source": 5, "built": {"a": 1}, "id": ["x"], "override": 7, "ageDays": "x"})
        version, rec = snapshots.read_record(r)
        self.assertEqual(rec, {"source": None, "built": None, "id": None, "override": "?"})
        self.assertEqual(snapshots.read_record(mod_run(1, version=["1"]))[0], "?")
        self.assertEqual(snapshots.read_record(mod_run(1, version="x" * 500))[0], "?")

    def test_odd_strings_are_dropped(self):
        rec = snapshots.read_record(mod_run(1, snapshot=snap(id="a b<script>", override="x y")))[1]
        self.assertEqual((rec["id"], rec["override"]), (None, "?"))


class NoteTests(unittest.TestCase):
    def test_counts_per_version_and_class_and_short_case_list(self):
        runs = [(ENDED + i, "0.0.13", snapshots.read_record(mod_run(1, snapshot=snap(ENDED - 9 * DAY)))[1])
                for i in range(15)]
        runs += [(ENDED, "0.0.13", snapshots.read_record(mod_run(1, snapshot=snap(ENDED)))[1]),
                 (ENDED, "0.0.8", None)]
        note = snapshots.upload_note(runs, PACK, "mrbean", NOW)
        self.assertEqual(note["versions"], {"0.0.13": {"stale": 15, "current": 1}, "0.0.8": {"unknown": 1}})
        self.assertEqual(len(note["cases"]), snapshots.MAX_CASES_PER_UPLOAD)
        self.assertEqual(set(note["cases"][0]), {"class", "run", "v"})  # the profile is the note's
        self.assertEqual(note["cases"][0]["v"], "0.0.13")
        self.assertIsNone(snapshots.upload_note([], PACK, "x", NOW))

    def test_many_versions_are_capped(self):
        runs = [(ENDED, f"v{i}", None) for i in range(50)]
        note = snapshots.upload_note(runs, PACK, "x", NOW)
        self.assertLessEqual(len(note["versions"]), snapshots.MAX_VERSIONS + 1)


class IngestTests(Uploads, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.store.clock = NOW
        self.store.put(snapshots.PACK_META_KEY, gzip.compress(json.dumps(
            {"built": int(NOW) - 3600, "id": "cafe000001"}).encode()), {}, None)

    def upload(self, *runs, mod=True, n=0):
        key = handler.raw_key(STEAM_ID, f"abcDEF12345678{n:02d}", NOW + n, mod=mod)
        self.store.put(key, body_of(*runs), {}, None)
        return self.process(key, now=NOW + n)

    def notes(self):
        return [self.store.json(k) for k in self.store.list(snapshots.NOTE_PREFIX)]

    def test_each_class_is_counted_per_mod_version(self):
        ended = int(NOW) - 600
        self.upload(
            mod_run(ended - 1, snapshot=snap(ended - 100)),                       # current
            mod_run(ended - 2, snapshot=snap(ended - 9 * DAY)),                   # stale
            mod_run(ended - 3, snapshot={"source": "none"}),                      # bad
            mod_run(ended - 4, snapshot=snap(ended, override="cdn.example.test")),  # override
            mod_run(ended - 5, version="0.0.8"),                                  # unknown
            minimal_run(ended - 6))                                               # not the mod's: not counted
        [note] = self.notes()
        self.assertEqual(note["versions"], {"0.0.13": {"current": 1, "stale": 1, "bad": 1, "override": 1},
                                            "0.0.8": {"unknown": 1}})
        self.assertEqual({c["class"] for c in note["cases"]}, {"stale", "bad", "override"})
        self.assertEqual(note["slug"], "mrbean")

    def test_a_resent_run_is_not_counted_twice(self):
        run = mod_run(int(NOW) - 600, snapshot=snap(int(NOW) - 700))
        self.upload(run, n=0)
        self.upload(run, n=1)
        self.assertEqual(len(self.notes()), 1)

    def test_site_uploads_and_runs_without_the_mod_object_leave_no_note(self):
        self.upload(mod_run(int(NOW) - 600, snapshot=snap()), mod=False)
        self.upload(minimal_run(int(NOW) - 900), n=1)
        self.assertEqual(self.notes(), [])

    def test_a_broken_note_write_never_costs_the_upload(self):
        class Boom(type(self.store)):
            def put(self, key, *a):
                if key.startswith(snapshots.NOTE_PREFIX):
                    raise RuntimeError("down")
                return super().put(key, *a)
        boom = Boom()
        boom.objects = self.store.objects
        self.store = boom
        res = self.upload(mod_run(int(NOW) - 600, snapshot=snap()))
        self.assertEqual((res["status"], res["added"]), ("done", 1))

    def test_nothing_public_changes(self):
        plain = mod_run(int(NOW) - 600)
        res_with = self.upload(mod_run(int(NOW) - 600, snapshot=snap(1, override="cdn.example.test"),
                                       ), n=0)
        public = {k: v for k, v in self.store.objects.items() if not k.startswith(("analytics/", "raw/", "ids/"))}
        blob = b"".join(v[0] for v in public.values())
        for needle in (b"cdn.example.test", b"override", b"snapshot", b"cafe000001"):
            self.assertNotIn(needle, gzip.decompress(self.store.objects["users/mrbean.json.gz"][0]))
        self.assertNotIn(b"cdn.example.test", blob)
        for key in public:
            self.assertFalse(key.startswith("analytics/"))
        for k in ("snapshot", "snapshots", "stale", "mismatch"):
            self.assertNotIn(k, res_with)
        # the same run with and without a record produces identical public files
        other = type(self)("test_nothing_public_changes")
        other.setUp()
        other.upload(plain, n=0)
        for key in ("users/mrbean.json.gz", handler.month_key("mrbean", "2027-01")):
            if key in self.store.objects and key in other.store.objects:
                self.assertEqual(gzip.decompress(self.store.objects[key][0]),
                                 gzip.decompress(other.store.objects[key][0]))


class DigestTests(Uploads, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.store.clock = NOW
        self.store.put(snapshots.PACK_META_KEY, gzip.compress(json.dumps(
            {"built": int(NOW) - 3600, "id": "cafe000001"}).encode()), {}, None)

    def add(self, n, *runs):
        key = handler.raw_key(STEAM_ID, f"abcDEF12345678{n:02d}", NOW + n, mod=True)
        self.store.put(key, body_of(*runs), {}, None)
        self.process(key, now=NOW + n)

    def test_counts_per_version_and_an_immediate_line_for_trouble(self):
        ended = int(NOW) - 600
        self.add(0, mod_run(ended - 1, snapshot=snap(ended - 50)), mod_run(ended - 2, snapshot=snap(ended - 9 * DAY)),
                 mod_run(ended - 3, version="0.0.12"))
        data = snapshots.report_data(self.store, NOW + 3600)
        self.assertEqual(data["trouble"], {"stale": 1, "bad": 0, "override": 0})
        text = snapshots.section(data, "slay.test")
        self.assertEqual(text[0], "Mod snapshot check")
        self.assertEqual(text[1].splitlines()[0], "mod 0.0.13: 1 current, 1 stale")
        self.assertIn("mod 0.0.12: 1 unknown", text[1])
        self.assertIn(f"stale: https://slay.test/u/mrbean run {ended - 2}", text[1])
        self.assertEqual(snapshots.alert_line(data),
                         "MOD SNAPSHOT MISMATCH: 1 stale run(s) rated on a snapshot that is not the current one.")

    def test_all_current_has_no_alert(self):
        ended = int(NOW) - 600
        self.add(0, mod_run(ended - 1, snapshot=snap(ended - 50)))
        data = snapshots.report_data(self.store, NOW + 3600)
        self.assertIsNone(snapshots.alert_line(data))
        self.assertIn("mod 0.0.13: 1 current", snapshots.section(data, "slay.test")[1])

    def test_nothing_checked_reports_nothing(self):
        self.assertIsNone(snapshots.report_data(self.store, NOW + 3600))
        self.assertIsNone(snapshots.section(None, "slay.test"))
        self.assertIsNone(snapshots.alert_line(None))

    def test_notes_older_than_a_day_and_broken_notes_are_left_out(self):
        self.store.put(snapshots.NOTE_PREFIX + "bad.json.gz", b"not gzip", {}, None)
        self.store.put(snapshots.NOTE_PREFIX + "list.json.gz", gzip.compress(b"[1]"), {}, None)
        self.store.put(snapshots.NOTE_PREFIX + "types.json.gz", gzip.compress(json.dumps(
            {"versions": {"0.1": {"stale": "x", "weird": 3, "current": True}, "0.2": 5}, "cases": [1, {"class": "x"}]}).encode()), {}, None)
        self.assertIsNone(snapshots.report_data(self.store, NOW + 3600))
        self.assertIsNone(snapshots.report_data(self.store, NOW + 3 * DAY))

    def test_html_gets_a_banner_and_the_table(self):
        ended = int(NOW) - 600
        self.add(0, mod_run(ended - 2, snapshot=snap(ended - 9 * DAY)))
        up = {}
        handler.build_digest(self.store, NOW + 3600, data=up)
        snap_data = snapshots.report_data(self.store, NOW + 3600)
        html = digest_html.render(up, [], None, "slay.test", snap_data)
        self.assertIn("MOD SNAPSHOT MISMATCH", html)
        self.assertIn("Mod snapshot check", html)
        self.assertNotIn("MOD SNAPSHOT MISMATCH", digest_html.render(up, [], None, "slay.test"))

    def test_the_digest_handler_puts_the_line_first_and_in_the_subject(self):
        import os
        from unittest.mock import patch
        ended = int(NOW) - 600
        self.add(0, mod_run(ended - 2, snapshot=snap(ended - 9 * DAY)))
        sent = []
        with patch.object(handler, "_get_store", return_value=self.store), \
                patch.object(handler.time, "time", return_value=NOW + 3600), \
                patch.object(handler, "record_adoption"), \
                patch.object(handler, "feedback_sections", return_value=[]), \
                patch.object(handler, "_send_digest", lambda s, t, h: sent.append((s, t, h))), \
                patch.object(handler, "workshop_report", return_value={"items": [], "failed": [], "found": {}, "state": None}), \
                patch.object(handler.spirenet, "rows", return_value=[]), \
                patch.object(handler, "_live_deployed", side_effect=OSError), \
                patch.object(snapshots.urllib.request, "urlopen", side_effect=OSError), \
                patch.dict(os.environ, {}, clear=False):
            os.environ.pop("ACCESS_LOG_BUCKET", None)
            os.environ.pop("ADOPTION_TABLE", None)
            handler.digest_handler({}, None)
        [(subject, text, html)] = sent
        self.assertTrue(text.startswith("MOD SNAPSHOT MISMATCH: 1 stale"))
        self.assertIn("mod snapshot mismatch", subject)
        self.assertIn("Mod snapshot check", text)
        self.assertIn("MOD SNAPSHOT MISMATCH", html)


def manifest(body):
    """A fake urlopen answering the published manifest with `body` (bytes, or an exception)."""
    def urlopen(req, timeout):
        assert req.full_url == snapshots.PUBLISHED_URL
        if isinstance(body, Exception):
            raise body
        return contextlib.closing(io.BytesIO(body))
    return urlopen


def published(version):
    return manifest(json.dumps({"id": "SlayMyStats", "version": version}).encode())


class PublishedVersionTests(unittest.TestCase):
    OLD = {"versions": {"v0.0.22": {"current": 17}, "v0.0.21": {"stale": 2}, "v0.0.19": {"stale": 1}},
           "trouble": {"stale": 3, "bad": 0, "override": 0}, "casesTotal": 2,
           "cases": [{"class": "stale", "slug": "oldone", "run": 11, "v": "v0.0.21"},
                     {"class": "stale", "slug": "noversion", "run": 12}]}

    def judged(self, urlopen, **versions):
        data = json.loads(json.dumps(self.OLD))
        data["versions"].update(versions)
        for counts in versions.values():
            data["trouble"]["stale"] += counts.get("stale", 0)
        with contextlib.redirect_stdout(io.StringIO()) as out:
            snapshots.mark_published(data, urlopen)
        self.printed = out.getvalue()
        return data

    def test_only_the_newest_published_version_alerts(self):
        data = self.judged(published("v0.0.22"))
        self.assertIsNone(snapshots.alert_line(data))
        data = self.judged(published("v0.0.22"), **{"v0.0.22": {"current": 17, "stale": 4}})
        self.assertEqual(snapshots.alert_line(data), "MOD SNAPSHOT MISMATCH: 4 stale run(s) on mod v0.0.22 "
                                                     "rated on a snapshot that is not the current one.")

    def test_a_version_written_without_its_v_still_matches(self):
        data = self.judged(published("v0.0.23"), **{"0.0.23": {"stale": 1}})
        self.assertIn("1 stale run(s) on mod v0.0.23", snapshots.alert_line(data))

    def test_the_alerting_versions_cases_are_listed_before_the_cut(self):
        store = MemStore()
        store.clock = NOW
        for key, version, runs in (("a", "v0.0.21", range(100, 125)), ("z", "v0.0.22", range(900, 902))):
            store.put(f"{snapshots.NOTE_PREFIX}{key}.json.gz", gzip.compress(json.dumps(
                {"slug": key, "versions": {version: {"stale": len(runs)}},
                 "cases": [{"class": "stale", "run": run, "v": version} for run in runs]}).encode()), {}, None)
        data = snapshots.report_data(store, NOW + 3600)
        snapshots.mark_published(data, published("v0.0.22"))
        text = snapshots.section(data, "slay.test")[1]
        html = digest_html._snapshots(data, "slay.test")
        for run in (900, 901):
            self.assertIn(f"run {run}", text)
            self.assertIn(f"run {run}", html)
        for part in (text, html):
            self.assertEqual(part.count("stale") - part.count(": 25 stale") - part.count(": 2 stale")
                             - part.count(">stale</th>"), snapshots.MAX_CASES_REPORTED)
            self.assertIn("... and 7 more", part)

    def test_an_unreadable_newest_version_alerts_on_everything(self):
        for urlopen in (manifest(OSError()), manifest(TimeoutError()), manifest(b"<html>"), manifest(b"{}"),
                        published("latest"), published(None)):
            data = self.judged(urlopen)
            self.assertEqual(snapshots.alert_line(data), "MOD SNAPSHOT MISMATCH: 3 stale run(s) rated on a "
                             "snapshot that is not the current one (newest mod version could not be read, "
                             "so all versions are counted).")
            self.assertIn("published_mod_version_failed", self.printed)

    def test_nothing_is_fetched_when_there_is_no_trouble(self):
        def never(req, timeout):
            raise AssertionError("fetched")
        data = {"versions": {"v1": {"current": 1}}, "trouble": {"stale": 0, "bad": 0, "override": 0}}
        snapshots.mark_published(data, never)
        snapshots.mark_published(None, never)
        self.assertNotIn("published", data)

    def test_colour_follows_the_version_that_alerts(self):
        data = self.judged(published("v0.0.22"), **{"v0.0.22": {"stale": 4}})
        data["cases"].append({"class": "stale", "slug": "newone", "run": 13, "v": "v0.0.22"})
        html = digest_html._snapshots(data, "slay.test")
        self.assertEqual(colour_of(html, "4"), digest_html.WARN)
        self.assertNotEqual(colour_of(html, "2"), digest_html.WARN)
        self.assertEqual(colour_of(html, " run 13"), digest_html.WARN)
        self.assertNotEqual(colour_of(html, " run 11"), digest_html.WARN)
        self.assertNotEqual(colour_of(html, " run 12"), digest_html.WARN)

    def test_the_digest_handler_judges_by_the_published_version(self):
        import os
        from unittest.mock import patch
        store = MemStore()
        store.clock = NOW
        store.put(snapshots.NOTE_PREFIX + "a.json.gz", gzip.compress(json.dumps(
            {"slug": "mrbean", "versions": {"v0.0.21": {"stale": 2}},
             "cases": [{"class": "stale", "run": 5, "v": "v0.0.21"}]}).encode()), {}, None)
        for version, alerts in (("v0.0.22", False), ("v0.0.21", True)):
            sent = []
            with patch.object(handler, "_get_store", return_value=store), \
                    patch.object(handler.time, "time", return_value=NOW + 3600), \
                    patch.object(handler, "record_adoption"), \
                    patch.object(handler, "feedback_sections", return_value=[]), \
                    patch.object(handler, "_send_digest", lambda s, t, h: sent.append((s, t, h))), \
                    patch.object(handler, "workshop_report",
                                 return_value={"items": [], "failed": [], "found": {}, "state": None}), \
                    patch.object(handler.spirenet, "rows", return_value=[]), \
                patch.object(handler, "_live_deployed", side_effect=OSError), \
                    patch.object(snapshots.urllib.request, "urlopen", published(version)), \
                    patch.dict(os.environ, {}, clear=False), contextlib.redirect_stdout(io.StringIO()):
                os.environ.pop("ACCESS_LOG_BUCKET", None)
                os.environ.pop("ADOPTION_TABLE", None)
                handler.digest_handler({}, None)
            [(subject, text, html)] = sent
            self.assertEqual("mod snapshot mismatch" in subject, alerts)
            self.assertEqual(text.startswith("MOD SNAPSHOT MISMATCH"), alerts)
            self.assertEqual("MOD SNAPSHOT MISMATCH" in html, alerts)


if __name__ == "__main__":
    unittest.main()
