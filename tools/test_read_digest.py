"""tools/read_digest.py against a fake S3.

    infra\\.venv\\Scripts\\python.exe tools/test_read_digest.py
"""
import contextlib
import datetime as dt
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import read_digest  # noqa: E402

import handler  # noqa: E402  (read_digest puts the ingest folder on the path)
import health  # noqa: E402

NOW = dt.datetime(2026, 12, 16, 18, 0, tzinfo=dt.timezone.utc).timestamp()  # Wednesday
TEXT = "Alice: 1 new run\n\nSite total: 5 runs, 2 players.\n\nHealth\n------\nAll clear."


class NoSuchKey(Exception):
    pass


class FakeS3:
    class exceptions:
        NoSuchKey = NoSuchKey
        ClientError = RuntimeError

    def __init__(self, objects=None, error=None):
        self.objects, self.error, self.writes = dict(objects or {}), error, []

    def get_object(self, Bucket, Key):
        if self.error:
            raise self.error
        if Key not in self.objects:
            raise NoSuchKey()
        return {"Body": io.BytesIO(self.objects[Key]), "ETag": "e",
                "LastModified": dt.datetime.fromtimestamp(NOW, dt.timezone.utc)}

    def put_object(self, **kwargs):
        self.writes.append(kwargs)

    delete_object = put_object


def copy(at, text=TEXT, weekday=2):
    doc = {"schema": 1, "at": int(at), "transport": "ses", "subject": "Subj", "text": text, "html": "<p/>"}
    return {f"{health.DIGEST_SENT_PREFIX}{weekday}.json.gz": handler._pack(doc)}


class ReadDigestTests(unittest.TestCase):
    def run_main(self, s3, *argv, last=None, now=NOW):
        with tempfile.TemporaryDirectory() as home:
            if last:
                folder = Path(home, "local_data", "daily_data_check")
                folder.mkdir(parents=True)
                (folder / "last.json").write_text(json.dumps(last), encoding="utf-8")
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                code = read_digest.main(list(argv), read_digest.make_store(s3), now, Path(home))
        self.assertEqual(s3.writes, [])
        return code, out.getvalue()

    def test_ok(self):
        code, out = self.run_main(FakeS3(copy(NOW - 3600)))
        self.assertEqual(code, 0)
        self.assertTrue(out.startswith("OK:"), out)
        for part in ("Accepted by SES: 2026-12-16 11:00 CST", "Subject: Subj", TEXT):
            self.assertIn(part, out)

    def test_missing_prints_old_figures_only_with_latest(self):
        s3 = FakeS3(copy(NOW - 7 * 86400))
        code, out = self.run_main(s3)
        self.assertEqual(code, 1)
        self.assertTrue(out.startswith("MISSING: no copy dated 2026-12-16; the newest held is dated 2026-12-09"), out)
        self.assertNotIn("Site total", out)
        self.assertNotIn("Subj", out)
        code, out = self.run_main(s3, "--latest")
        self.assertEqual(code, 1)
        self.assertTrue(out.startswith("MISSING:"), out)
        self.assertIn("=== NOT today's (dated 2026-12-09) ===\n" + TEXT, out)

    def test_nothing_held_is_missing(self):
        code, out = self.run_main(FakeS3())
        self.assertTrue(out.startswith("MISSING: no copy dated 2026-12-16; no copy is held"), out)
        self.assertEqual(code, 1)

    def test_incomplete(self):
        quoted = 'Bob: "the Site total: 5 runs, 2 players. looks off, and Health ------ too"'
        for text in ("Health\n------\nAll clear.", "Site total: 5 runs, 2 players.",
                     f"{quoted}\n\nHealth\n------\nAll clear.", f"{quoted}\n\nSite total: 5 runs, 2 players."):
            code, out = self.run_main(FakeS3(copy(NOW, text)))
            self.assertEqual(code, 1)
            self.assertTrue(out.startswith("INCOMPLETE:"), out)

    def test_unreadable_is_never_missing(self):
        bad = {f"{health.DIGEST_SENT_PREFIX}2.json.gz": b"junk"}
        for s3 in (FakeS3(error=OSError("no network")), FakeS3(bad)):
            code, out = self.run_main(s3)
            self.assertEqual(code, 1)
            self.assertTrue(out.startswith("UNREADABLE:"), out)
            self.assertNotIn("MISSING", out)

    def test_all_goes_by_date_across_the_week_boundary(self):
        monday = NOW - 2 * 86400  # slot 0; Sunday is slot 6, last Tuesday slot 1
        s3 = FakeS3({**copy(monday, TEXT + "\nmon", 0), **copy(monday - 6 * 86400, TEXT + "\ntue", 1),
                     **copy(monday - 86400, TEXT + "\nsun", 6)})
        code, out = self.run_main(s3, "--all", now=monday + 3600)
        self.assertEqual(code, 0)
        self.assertTrue(out.startswith("OK: today's digest (2026-12-14)"), out)
        heads = [line for line in out.splitlines() if line.startswith("===")]
        self.assertEqual(heads, ["=== today's (dated 2026-12-14) ===", "=== NOT today's (dated 2026-12-13) ===",
                                 "=== NOT today's (dated 2026-12-08) ==="])
        self.assertLess(out.index("\nmon"), out.index("\nsun"))
        self.assertLess(out.index("\nsun"), out.index("\ntue"))

    def test_all_with_today_missing(self):
        code, out = self.run_main(FakeS3(copy(NOW - 86400, weekday=1)), "--all")
        self.assertEqual(code, 1)
        self.assertTrue(out.startswith("MISSING:"), out)
        self.assertIn("=== NOT today's (dated 2026-12-15) ===", out)
        self.assertIn(TEXT, out)

    def test_all_names_a_corrupt_slot_and_prints_the_others(self):
        s3 = FakeS3({**copy(NOW), **copy(NOW - 2 * 86400, weekday=0),
                     f"{health.DIGEST_SENT_PREFIX}1.json.gz": b"junk"})
        code, out = self.run_main(s3, "--all")
        self.assertEqual(code, 0)
        self.assertIn(f"could not read {health.DIGEST_SENT_PREFIX}1.json.gz", out)
        self.assertIn("(dated 2026-12-16)", out)
        self.assertIn("(dated 2026-12-14)", out)

    def test_rebuild_is_labelled_and_has_no_site_total(self):
        s3 = FakeS3({health.DIGEST_KEY: handler._pack({"at": int(NOW)})})
        s3.get_paginator = lambda name: type("P", (), {"paginate": lambda self, **kw: [{}]})()
        code, out = self.run_main(s3, "--rebuild")
        self.assertEqual(code, 1)
        self.assertIn("=== REBUILT (NOT what was sent) ===", out)
        self.assertIn("No uploads yesterday.", out)
        self.assertNotIn("Site total", out)

    def test_the_store_refuses_writes(self):
        store = read_digest.make_store(FakeS3())
        with self.assertRaises(PermissionError):
            store.put("k", b"", {}, None)
        with self.assertRaises(PermissionError):
            store.delete("k")

    def test_the_number_check_is_stale_unless_started_today(self):
        last = {"status": "finished", "started": "2026-12-16T05:15:00-06:00", "commit": "abc", "log": "x.log"}
        _, out = self.run_main(FakeS3(), last=last)
        self.assertIn("commit: abc", out)
        self.assertNotIn("STALE", out)
        _, out = self.run_main(FakeS3(), last={**last, "started": "2026-12-15T05:15:00-06:00"})
        self.assertIn("STALE", out)


if __name__ == "__main__":
    unittest.main()
