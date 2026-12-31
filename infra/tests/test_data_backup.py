"""tools/data_backup.py: snapshots of a fake bucket against an independent full copy."""
import hashlib
import json
import sys
import tempfile
import unittest
from pathlib import Path

_HERE = Path(__file__).resolve().parent
for _p in (_HERE, _HERE.parent.parent / "tools"):
    sys.path.insert(0, str(_p))
import blob_cache  # noqa: E402
import data_backup  # noqa: E402
from test_blob_cache import FakeS3  # noqa: E402

BUCKET = data_backup.BUCKETS["gamma"]


class HeaderS3(FakeS3):
    """FakeS3 whose objects also carry content headers."""

    def __init__(self):
        super().__init__()
        self.headers = {}

    def put(self, key, body, metadata=None, **headers):
        self.set(key, body, metadata)
        self.headers[key] = headers

    def get_object(self, Bucket, Key):
        got = super().get_object(Bucket, Key)
        return {**got, **self.headers.get(Key, {})}


def full_copy(s3):
    """What a copy that downloads everything holds: {key: (body, metadata, type, encoding, cache)}."""
    out = {}
    for key, (body, meta, _) in s3.objects.items():
        if not key.startswith("raw/"):
            h = s3.headers.get(key, {})
            out[key] = (body, meta, h.get("ContentType"), h.get("ContentEncoding"), h.get("CacheControl"))
    return out


def held(folder):
    """The same, read from a snapshot or export: the files on disk and what the manifest says of them."""
    objects = json.loads((folder / "manifest.json").read_text())["objects"]
    data = folder / "data"
    out = {}
    for path in data.rglob("*"):
        if path.is_file():
            key = path.relative_to(data).as_posix()
            o, body = objects[key], path.read_bytes()
            assert o["sha"] == hashlib.sha256(body).hexdigest() and o["s"] == len(body)
            out[key] = (body, o["meta"], o["ct"], o["ce"], o["cc"])
    assert set(out) == {k for k in objects if not k.startswith("raw/")}
    return out


class DataBackupTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.s3 = HeaderS3()
        self.s3.put("users/bob/2026-01.json.gz", b"month", {"write-id": "1"}, ContentType="application/json",
                    ContentEncoding="gzip", CacheControl="no-cache")
        self.s3.put("users/_stats.json.gz", b"stats", ContentType="application/json")
        self.s3.put("telemetry/1/5.json.gz", b"log-one")
        self.s3.put("ids/1", b"bob", {"a": "1"})
        self.s3.put("raw/1/a.ndjson.gz", b"raw-one")

    def take(self, name, **kw):
        cache = blob_cache.BlobCache(self.tmp / "cache")
        data_backup.take("gamma", self.tmp / name, s3=self.s3, cache=cache, **kw)
        return self.tmp / name

    def exported(self, snapshot):
        to = self.tmp / (snapshot.name + "-export")
        data_backup.export(snapshot, to)
        return to

    def test_export_equals_a_full_copy_after_delete_change_and_metadata_change(self):
        first_copy = full_copy(self.s3)
        first = self.take("first")
        del self.s3.objects["telemetry/1/5.json.gz"]
        self.s3.put("users/_stats.json.gz", b"stats-2", ContentType="application/json")
        self.s3.put("ids/1", b"bob", {"a": "2"})
        self.s3.put("users/bob/2026-01.json.gz", b"month", {"write-id": "1"}, ContentType="text/plain")
        self.s3.gets = 0
        second = self.take("second")
        self.assertEqual(self.s3.gets, 3)
        self.assertEqual(held(self.exported(second)), full_copy(self.s3))
        # the earlier snapshot is untouched by what the cache has seen since
        self.assertEqual(held(first), first_copy)
        self.assertEqual(held(self.exported(first)), first_copy)

    def test_second_take_makes_no_get(self):
        self.take("first")
        self.s3.gets = self.s3.bytes = 0
        self.assertEqual(held(self.take("second")), full_copy(self.s3))
        self.assertEqual((self.s3.gets, self.s3.bytes), (0, 0))

    def test_raw_is_listed_and_never_read(self):
        snapshot = self.take("first")
        self.assertEqual(self.s3.gets, len(full_copy(self.s3)))
        objects = json.loads((snapshot / "manifest.json").read_text())["objects"]
        self.assertEqual(sorted(objects["raw/1/a.ndjson.gz"]), ["e", "m", "s"])

    def test_interrupted_take_leaves_no_snapshot_and_resumes(self):
        real, data_backup.WORKERS = data_backup.WORKERS, 1
        self.addCleanup(setattr, data_backup, "WORKERS", real)
        get = self.s3.get_object

        def cut(Bucket, Key):
            self.s3.cut = 1 if Key == "users/_stats.json.gz" else 0
            return get(Bucket, Key)

        self.s3.get_object = cut
        with self.assertRaisesRegex(data_backup.BackupError, "cut short"):
            self.take("first")
        self.assertFalse((self.tmp / "first").exists())
        self.assertEqual(list(self.tmp.glob("first.partial*")), [])
        self.s3.get_object, self.s3.cut, self.s3.gets = get, 0, 0
        self.assertEqual(held(self.take("first")), full_copy(self.s3))
        self.assertEqual(self.s3.gets, 1)
        self.assertEqual(list(self.tmp.glob("first.partial*")), [])

    def test_another_folder_named_partial_is_never_deleted(self):
        other = self.tmp / "prod.partial"
        other.mkdir()
        (other / "manifest.json").write_text("{}")
        self.take("prod")
        self.assertTrue((other / "manifest.json").exists())
        with self.assertRaisesRegex(data_backup.BackupError, "cannot contain"):
            self.take("prod.partial")
        self.assertTrue((other / "manifest.json").exists())

    def test_a_name_taken_during_the_take_is_not_replaced(self):
        get = self.s3.get_object

        def racing(Bucket, Key):
            (self.tmp / "first").mkdir(exist_ok=True)
            return get(Bucket, Key)

        self.s3.get_object = racing
        with self.assertRaisesRegex(data_backup.BackupError, "already exists"):
            self.take("first")
        self.assertEqual(list((self.tmp / "first").iterdir()), [])
        self.assertEqual(list(self.tmp.glob("first.partial*")), [])

    def after_first_get(self, change):
        """Run `change` once, after an object has been read."""
        real, data_backup.WORKERS = data_backup.WORKERS, 1
        self.addCleanup(setattr, data_backup, "WORKERS", real)
        get, done = self.s3.get_object, []

        def wrapped(Bucket, Key):
            got = get(Bucket, Key)
            if not done:
                done.append(1)
                change()
            return got

        self.s3.get_object = wrapped

    def test_uploads_landing_mid_take_are_read_again(self):
        def upload():
            self.s3.put("users/bob/2026-01.json.gz", b"month-2")   # already read
            self.s3.put("users/bob/2026-02.json.gz", b"new-month")
            self.s3.put("raw/1/b.ndjson.gz", b"raw-two")
            del self.s3.objects["ids/1"]

        self.after_first_get(upload)
        snapshot = self.take("first")
        self.assertEqual(held(snapshot), full_copy(self.s3))
        self.assertIn("raw/1/b.ndjson.gz", json.loads((snapshot / "manifest.json").read_text())["objects"])

    def test_a_retry_can_turn_a_folder_of_keys_into_one_key(self):
        self.s3.put("ids/team/a/member", b"x")
        get, done = self.s3.get_object, []

        def wrapped(Bucket, Key):
            got = get(Bucket, Key)
            if Key == "ids/team/a/member" and not done:
                done.append(1)
                del self.s3.objects[Key]
                self.s3.put("ids/team", b"y")
            return got

        self.s3.get_object = wrapped
        self.assertEqual(held(self.take("first")), full_copy(self.s3))

    def test_a_missing_get_of_a_listed_key_is_retried(self):
        get, missed = self.s3.get_object, []

        def flaky(Bucket, Key):
            if Key == "ids/1" and not missed:
                missed.append(1)
                raise self.s3.exceptions.NoSuchKey("NoSuchKey")
            return get(Bucket, Key)

        self.s3.get_object = flaky
        self.assertEqual(held(self.take("first")), full_copy(self.s3))

    def test_a_bucket_that_keeps_changing_leaves_no_snapshot(self):
        get, n = self.s3.get_object, []

        def busy(Bucket, Key):
            n.append(1)
            self.s3.put(f"ids/new-{len(n)}", b"x")
            return get(Bucket, Key)

        self.s3.get_object = busy
        with self.assertRaisesRegex(data_backup.BackupError, "still changing"):
            self.take("first")
        self.assertEqual(list(self.tmp.glob("first*")), [])

    def test_files_are_copies_not_links(self):
        snapshot = self.take("first")
        self.assertEqual({p.stat().st_nlink for p in (snapshot / "data").rglob("*") if p.is_file()}, {1})

    def test_damaged_cache_is_fetched_again(self):
        self.take("first")
        sha = hashlib.sha256(b"log-one").hexdigest()
        (self.tmp / "cache" / sha[:2] / sha).write_bytes(b"log-bad")
        self.s3.gets = 0
        self.assertEqual(held(self.take("second")), full_copy(self.s3))
        self.assertEqual(self.s3.gets, 1)

    def test_damaged_snapshot_fails_verify_and_export(self):
        snapshot = self.take("first")
        (snapshot / "data" / "ids" / "1").write_bytes(b"bad")
        self.assertEqual(data_backup.verify(snapshot), ["ids/1"])
        with self.assertRaises(data_backup.BackupError):
            data_backup.export(snapshot, self.tmp / "out")
        self.assertFalse((self.tmp / "out").exists())

    def test_existing_name_is_refused_without_a_request(self):
        self.take("first")
        self.s3 = None
        with self.assertRaisesRegex(data_backup.BackupError, "already exists"):
            data_backup.take("gamma", self.tmp / "first", s3=object(), cache=object())

    def test_low_disk_is_refused_before_any_get(self):
        with self.assertRaisesRegex(data_backup.BackupError, "low disk"):
            self.take("first", free=lambda path: data_backup.SPARE_BYTES)
        self.assertEqual(self.s3.gets, 0)
        self.assertFalse((self.tmp / "first").exists())

    def test_keys_that_share_a_file_are_refused(self):
        self.s3.put("ids/A", b"1")
        self.s3.put("ids/a", b"2")
        with self.assertRaisesRegex(data_backup.BackupError, "one file"):
            self.take("first")


if __name__ == "__main__":
    unittest.main()
