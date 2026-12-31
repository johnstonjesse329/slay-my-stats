"""A player who never had a profile is skipped by both rebuild paths, broken uploads or not, and counted
by reason; one who should have a profile and gets none is a failure. No AWS: the store is in memory."""
import io
import sys
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(REPO), str(REPO / "infra" / "lambda" / "ingest"), str(REPO / "tools"),
                str(REPO / "infra" / "tests")]

import handler  # noqa: E402
import rebuild_profiles  # noqa: E402
from test_ingest import STEAM_ID, NOW, Uploads, body_of, minimal_run  # noqa: E402

OTHER_ID = "76561198000000002"


class NoProfile(Uploads, unittest.TestCase):
    def setUp(self):
        super().setUp()
        p = patch.object(handler, "lookup_steam_name", lambda steam_id: "Other")  # never ask Steam
        p.start()
        self.addCleanup(p.stop)
        self.ingest(body_of(minimal_run(1700000001)))

    def add_raw(self, body):
        self.store.put(handler.raw_key(OTHER_ID, "A" * 16, NOW), body, {}, None)

    def nothing_to_build(self):
        """An upload that is read through and adds no run, so no profile comes out of it."""
        self.add_raw(body_of(minimal_run(1700000002)))
        real = handler._merge_upload

        def merge(store, steam_id, *args, **kw):
            if steam_id == OTHER_ID:
                return {"added": 0, "held": 0, "slug": None}
            return real(store, steam_id, *args, **kw)
        p = patch.object(handler, "_merge_upload", merge)
        p.start()
        self.addCleanup(p.stop)

    def script(self):
        out = io.StringIO()
        with patch.object(rebuild_profiles, "_dir_store", lambda d: self.store), \
                patch.object(handler, "known_ids", return_value=handler.known_ids() or frozenset()), \
                patch.object(sys, "argv", ["rebuild_profiles.py", "--all", "--strict", "--workers", "1"]), \
                redirect_stdout(out):
            try:
                rebuild_profiles.main()
                code = 0
            except SystemExit as e:
                code = e.code
        return code, out.getvalue()

    def coordinator(self):
        def invoke(steam_id, dry_run, client=None, links=False, allow_drop=None):
            return handler.rebuild_worker_handler({"steamId": steam_id, "links": links}, None)
        with patch.object(handler, "_get_store", return_value=self.store), \
                patch.object(handler, "known_ids", return_value=handler.known_ids() or frozenset()), \
                patch.object(handler, "_invoke_worker", invoke), patch.object(handler, "_worker_client"), \
                redirect_stdout(io.StringIO()):
            return handler.rebuild_handler({"all": True, "stats": False}, None)["passes"]

    def test_script_skips_and_counts_a_player_with_nothing_to_build(self):
        self.nothing_to_build()
        code, out = self.script()
        self.assertEqual(code, 0, out)
        self.assertIn("1 player(s) skipped: nothing to build a profile from.", out)
        self.assertIn("1 profile(s) rebuilt", out)
        self.assertNotIn(OTHER_ID, out)

    def test_lambda_skips_and_counts_a_player_with_nothing_to_build(self):
        self.nothing_to_build()
        first, links = self.coordinator()
        self.assertEqual((first["rebuilt"], first["noProfile"], first["failed"]), (1, 1, []))
        self.assertEqual((links["rebuilt"], links["failed"]), (1, []))

    def assertBuildFails(self):
        with redirect_stdout(io.StringIO()), self.assertRaises(handler.IngestError) as cm:
            handler.rebuild_profile(self.store, OTHER_ID)
        self.assertEqual(cm.exception.code, "build_failed")
        self.assertNotIn(OTHER_ID, cm.exception.message)

    def test_a_run_refused_for_an_unsafe_card_prop_is_skipped_not_failed(self):
        bad = minimal_run(1700000002)
        bad["players"][0]["deck"] = [{"id": "CARD.MAD_SCIENCE",
                                      "props": {"strings": [{"name": "x", "value": "bad value<script>"}]}}]
        self.add_raw(body_of(bad))
        with redirect_stdout(io.StringIO()):
            out = handler.rebuild_profile(self.store, OTHER_ID)
        self.assertEqual((out["noProfile"], out["rejected"], out["unreadableUploads"]), (True, 1, 0))
        code, text = self.script()
        self.assertEqual(code, 0, text)
        self.assertIn("1 player(s) skipped", text)

    def assertSkipped(self, reasons):
        for dry_run in (True, False):
            with self.subTest(dry_run=dry_run), redirect_stdout(io.StringIO()):
                out = handler.rebuild_profile(self.store, OTHER_ID, dry_run=dry_run, strict=True)
                self.assertEqual((out.get("noProfile"), out.get("skipReasons")), (True, reasons))
        self.assertIsNone(self.store.get(handler.id_key(OTHER_ID)))

    def test_a_run_the_parser_raises_on_is_skipped(self):
        self.add_raw(body_of(minimal_run(1700000002)))
        with patch.object(handler.run, "parse_run_data", side_effect=KeyError("boom")):
            self.assertSkipped({"broken KeyError": 1})

    def test_a_crash_outside_the_per_run_catch_is_skipped(self):
        self.add_raw(body_of(minimal_run(1700000002)))
        with patch.object(handler.run, "parse_run_data", side_effect=ZeroDivisionError("boom")):
            self.assertSkipped({"broken ZeroDivisionError": 1})

    def test_a_missing_or_unreadable_raw_object_is_skipped(self):
        self.add_raw(body_of(minimal_run(1700000002)))
        real = self.store.get

        def get(k, fail):
            if not k.startswith(f"raw/{OTHER_ID}/"):
                return real(k)
            if fail:
                raise OSError("boom")
            return None
        for fail in (False, True):
            with self.subTest(fail=fail), patch.object(self.store, "get", lambda k: get(k, fail)):
                self.assertSkipped({"unreadable": 1})

    def test_accepted_runs_with_no_profile_built_fail(self):
        self.add_raw(body_of(minimal_run(1700000002)))
        with redirect_stdout(io.StringIO()), self.assertRaises(handler.IngestError) as cm:
            handler.rebuild_profile(self.store, OTHER_ID, lookup_name=lambda s: None)
        self.assertEqual(cm.exception.code, "build_failed")

    def test_an_unread_upload_beside_accepted_runs_fails(self):
        self.add_raw(body_of(minimal_run(1700000002)))
        self.store.put(handler.raw_key(OTHER_ID, "B" * 16, NOW), body_of(minimal_run(1700000003)), {}, None)
        real = self.store.get

        def get(k):
            if k.startswith(f"raw/{OTHER_ID}/") and "B" * 16 in k:
                raise OSError("boom")
            return real(k)
        with patch.object(self.store, "get", get):
            self.assertBuildFails()

    def test_a_failed_save_after_runs_were_accepted_fails(self):
        self.add_raw(body_of(minimal_run(1700000002)))
        for status, code in ((503, "busy"), (409, "conflict")):
            with self.subTest(code=code), \
                    patch.object(handler, "_merge_month", side_effect=handler.IngestError(status, code, "x")):
                self.assertBuildFails()
            self.store.delete(handler.id_key(OTHER_ID))

    def test_a_crashed_upload_before_an_accepted_one_fails(self):
        self.add_raw(body_of(minimal_run(1700000002)))
        self.store.put(handler.raw_key(OTHER_ID, "B" * 16, NOW + 1), body_of(minimal_run(1700000003)), {}, None)
        real, calls = handler.run.parse_run_data, []

        def parse(*args, **kw):
            calls.append(1)
            if len(calls) == 1:
                raise ZeroDivisionError("boom")
            return real(*args, **kw)
        with patch.object(handler.run, "parse_run_data", parse):
            self.assertBuildFails()

    def test_an_id_record_with_no_profile_and_nothing_to_build_fails(self):
        self.store.put(handler.id_key(OTHER_ID), handler._pack({"slug": "gone"}), {}, None)
        self.assertBuildFails()      # no uploads at all
        self.nothing_to_build()
        self.assertBuildFails()      # uploads that give nothing

    def test_show_prints_the_players_with_nothing_to_build(self):
        import rebuild
        out = io.StringIO()
        with redirect_stdout(out):
            rebuild.show({"passes": [{"rebuilt": 1, "failed": [], "held": 0, "dropped": 0, "noProfile": 2}]})
        self.assertIn("2 with nothing to build a profile from", out.getvalue())

    def test_no_profile_is_claimed_when_none_was_saved(self):
        self.nothing_to_build()
        with redirect_stdout(io.StringIO()):
            out = handler.rebuild_profile(self.store, OTHER_ID)
        self.assertEqual((out["slug"], out["new"], out["noProfile"]), (None, False, True))

    def test_a_dry_run_replay_line_names_no_steam_id(self):
        self.add_raw(body_of(minimal_run(1700000002)))
        out = io.StringIO()
        with patch.object(rebuild_profiles, "_dir_store", lambda d: self.store), \
                patch.object(handler, "known_ids", return_value=handler.known_ids() or frozenset()), \
                patch.object(sys, "argv", ["rebuild_profiles.py", "--all", "--dry-run", "--workers", "1"]), \
                redirect_stdout(out):
            rebuild_profiles.main()
        lines = [line for line in out.getvalue().splitlines() if line.startswith("  [")]
        self.assertTrue(any("(no slug): 1 runs" in line for line in lines), lines)
        self.assertFalse(any(OTHER_ID in line for line in lines), lines)

    def test_script_skips_and_counts_by_reason_when_the_uploads_cannot_be_read(self):
        self.add_raw(b"not gzip")
        code, out = self.script()
        self.assertEqual(code, 0, out)
        self.assertIn("Left out of those, by reason: unreadable 1.", out)
        self.assertNotIn(OTHER_ID, out)

    def test_script_dry_run_shows_the_counts(self):
        self.add_raw(b"not gzip")
        out = io.StringIO()
        with patch.object(rebuild_profiles, "_dir_store", lambda d: self.store), \
                patch.object(handler, "known_ids", return_value=handler.known_ids() or frozenset()), \
                patch.object(sys, "argv", ["rebuild_profiles.py", "--all", "--dry-run", "--workers", "1"]), \
                redirect_stdout(out):
            rebuild_profiles.main()
        self.assertIn("1 player(s) skipped", out.getvalue())
        self.assertIn("by reason: unreadable 1.", out.getvalue())

    def test_lambda_skips_and_counts_by_reason_when_the_uploads_cannot_be_read(self):
        import rebuild
        self.add_raw(b"not gzip")
        first = self.coordinator()[0]
        self.assertEqual((first["failed"], first["noProfile"], first.get("skipReasons")), ([], 1, {"unreadable": 1}))
        out = io.StringIO()
        with redirect_stdout(out):
            rebuild.show({"passes": [first]})
        self.assertIn("by reason: unreadable 1", out.getvalue())

    def test_a_profile_gone_by_the_links_pass_fails(self):
        with patch.object(handler, "_worker_client"), \
                patch.object(handler, "_invoke_worker", return_value={"error": "no_profile", "message": "gone"}), \
                redirect_stdout(io.StringIO()):
            out = handler._rebuild_pass([STEAM_ID], False, 1, links=True)
        self.assertEqual(len(out["failed"]), 1)


if __name__ == "__main__":
    unittest.main()
