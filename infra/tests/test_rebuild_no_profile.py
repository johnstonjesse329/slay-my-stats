"""A player with raw uploads that give no profile is skipped by both rebuild paths; one whose uploads
can't be read is a failure. No AWS: the store is in memory."""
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

    def test_a_run_the_parser_raises_on_fails(self):
        self.add_raw(body_of(minimal_run(1700000002)))
        with patch.object(handler.run, "parse_run_data", side_effect=KeyError("boom")):
            self.assertBuildFails()

    def test_a_listed_upload_that_reads_as_nothing_fails(self):
        self.add_raw(body_of(minimal_run(1700000002)))
        real = self.store.get
        with patch.object(self.store, "get", lambda k: None if k.startswith(f"raw/{OTHER_ID}/") else real(k)):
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

    def test_script_fails_when_the_uploads_cannot_be_read(self):
        self.add_raw(b"not gzip")
        code, out = self.script()
        self.assertEqual(code, "1 profile(s) could not be rebuilt.", out)
        self.assertNotIn("skipped: nothing", out)

    def test_lambda_fails_when_the_uploads_cannot_be_read(self):
        self.add_raw(b"not gzip")
        first = self.coordinator()[0]
        self.assertEqual(first["errors"], {"build_failed": 1})

    def test_a_profile_gone_by_the_links_pass_fails(self):
        with patch.object(handler, "_worker_client"), \
                patch.object(handler, "_invoke_worker", return_value={"error": "no_profile", "message": "gone"}), \
                redirect_stdout(io.StringIO()):
            out = handler._rebuild_pass([STEAM_ID], False, 1, links=True)
        self.assertEqual(len(out["failed"]), 1)


if __name__ == "__main__":
    unittest.main()
