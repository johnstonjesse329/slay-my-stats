"""tools/refresh_fight_demand.py: the freshness rule, the shape check and the atomic write (fakes, no AWS).

    python tools/test_refresh_fight_demand.py
"""
import datetime
import gzip
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import refresh_fight_demand as rfd  # noqa: E402

UTC = datetime.timezone.utc
NOW = datetime.datetime(2026, 12, 14, 12, 0, tzinfo=UTC)
CUTS = {"guard": [0.7, 1.5], "pace": [0.9, 1.1]}


def good():
    return {"encounters": {"E1": {"tiers": [1, 2]}}, "cuts": {"acts": [dict(CUTS) for _ in range(3)], "run": dict(CUTS)}}


class FakeS3:
    def __init__(self, doc, raw=None):
        self.body = raw if raw is not None else gzip.compress(json.dumps(doc).encode())

    def get_object(self, Bucket, Key):
        assert (Bucket, Key) == (rfd.BUCKET, rfd.KEY)
        return {"LastModified": datetime.datetime(2026, 12, 14, 3, 0, tzinfo=UTC), "Body": io.BytesIO(self.body)}


class Freshness(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.path = Path(self.dir.name) / "fight_demand.json"

    def tearDown(self):
        self.dir.cleanup()

    def check(self, doc):
        self.path.write_text(json.dumps(doc), encoding="utf-8")
        return rfd.freshness(self.path, NOW)

    def stamp(self, delta):
        return {"fetched": {"s3_last_modified": (NOW - delta).isoformat()}}

    def test_fresh(self):
        ok, msg = self.check(self.stamp(datetime.timedelta(hours=5)))
        self.assertTrue(ok, msg)

    def test_stale_names_age_and_command(self):
        ok, msg = self.check(self.stamp(datetime.timedelta(days=5)))
        self.assertFalse(ok)
        self.assertIn("5.0 days", msg)
        self.assertIn(rfd.COMMAND, msg)

    def test_future(self):
        ok, msg = self.check(self.stamp(-datetime.timedelta(hours=2)))
        self.assertFalse(ok)
        self.assertIn("in the future", msg)
        self.assertIn("2.0 hours", msg)

    def test_missing_file(self):
        ok, msg = rfd.freshness(self.path, NOW)
        self.assertFalse(ok)
        self.assertIn("missing", msg)
        self.assertIn(rfd.COMMAND, msg)

    def test_missing_or_malformed_fetched(self):
        for doc in ({}, {"fetched": 3}, {"fetched": {}}, {"fetched": {"s3_last_modified": "yesterday"}},
                    {"fetched": {"s3_last_modified": "2026-12-14T00:00:00"}}):  # no zone
            ok, msg = self.check(doc)
            self.assertFalse(ok, doc)
            self.assertIn("malformed", msg)

    def test_z_suffix_parses(self):
        ok, _ = self.check({"fetched": {"s3_last_modified": "2026-12-14T08:00:00Z"}})
        self.assertTrue(ok)


class Validation(unittest.TestCase):
    def test_good_accepted(self):
        rfd.validate(good())

    def test_bad_shapes_rejected(self):
        cases = []
        for mutate in (
            lambda d: d.pop("encounters"), lambda d: d.update(encounters={}),
            lambda d: d.update(encounters={"E": {"tiers": "x"}}), lambda d: d.pop("cuts"),
            lambda d: d["cuts"].update(acts=d["cuts"]["acts"][:2]),
            lambda d: d["cuts"]["acts"][1].update(guard=[1]), lambda d: d["cuts"]["acts"][0].pop("pace"),
            lambda d: d["cuts"].pop("run"), lambda d: d["cuts"]["run"].update(pace=["a", "b"]),
        ):
            d = good()
            mutate(d)
            cases.append(d)
        cases.append([1, 2])
        for d in cases:
            with self.assertRaises(rfd.RefreshError, msg=str(d)[:80]):
                rfd.validate(d)


class Refresh(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.path = Path(self.dir.name) / "fight_demand.json"

    def tearDown(self):
        self.dir.cleanup()

    def test_writes_validated_file_with_fetched_block(self):
        line = rfd.refresh(self.path, FakeS3(good()), NOW)
        doc = json.loads(self.path.read_text(encoding="utf-8"))
        self.assertEqual(doc["fetched"], {"s3_last_modified": "2026-12-14T03:00:00+00:00", "at": NOW.isoformat()})
        self.assertIn("9.0 hours", line)
        self.assertTrue(rfd.freshness(self.path, NOW)[0])

    def test_bad_download_leaves_old_file(self):
        self.path.write_text("OLD", encoding="utf-8")
        bad = good()
        bad["cuts"].pop("run")
        for client in (FakeS3(bad), FakeS3(None, raw=b"not json")):
            with self.assertRaises(rfd.RefreshError):
                rfd.refresh(self.path, client, NOW)
            self.assertEqual(self.path.read_text(encoding="utf-8"), "OLD")
        self.assertEqual([p.name for p in self.path.parent.iterdir()], ["fight_demand.json"])

    def test_failed_write_leaves_old_file_and_no_temp(self):
        self.path.write_text("OLD", encoding="utf-8")
        with self.assertRaises(TypeError):
            rfd.write_atomic(self.path, {"x": object()})
        self.assertEqual(self.path.read_text(encoding="utf-8"), "OLD")
        self.assertEqual([p.name for p in self.path.parent.iterdir()], ["fight_demand.json"])

    def test_fetch_failure_is_a_refresh_error(self):
        class Down:
            def get_object(self, **kw):
                raise OSError("no network")
        with self.assertRaises(rfd.RefreshError):
            rfd.refresh(self.path, Down(), NOW)


if __name__ == "__main__":
    unittest.main()
