"""tools/blob_cache.py: what may be served without a GET, on a fake S3 behind the real S3Store."""
import hashlib
import os
import sys
import tempfile
import unittest
import unittest.mock
from datetime import datetime, timezone
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent.parent
for _p in (_ROOT, _ROOT / "infra" / "lambda" / "ingest", _ROOT / "tools"):
    sys.path.insert(0, str(_p))
import blob_cache  # noqa: E402
import handler  # noqa: E402
import rebuild_profiles  # noqa: E402


class _ClientError(Exception):
    def __init__(self, code):
        super().__init__(code)
        self.response = {"Error": {"Code": code}, "ResponseMetadata": {}}


class _NoSuchKey(_ClientError):
    pass


class _Body:
    def __init__(self, data):
        self.data = data

    def read(self):
        return self.data


class FakeS3:
    class exceptions:
        ClientError = _ClientError
        NoSuchKey = _NoSuchKey

    def __init__(self):
        self.objects = {}  # key -> (body, metadata, modified seconds)
        self.clock = 1_700_000_000
        self.gets = self.bytes = 0
        self.cut = 0

    def set(self, key, body, metadata=None):
        self.clock += 1
        self.objects[key] = (body, dict(metadata or {}), self.clock)

    def etag(self, key):
        return f'"{hashlib.md5(self.objects[key][0]).hexdigest()}"'

    def get_object(self, Bucket, Key):
        self.gets += 1
        if Key not in self.objects:
            raise _NoSuchKey("NoSuchKey")
        body, meta, when = self.objects[Key]
        sent = body[:len(body) - self.cut]
        self.bytes += len(sent)
        return {"Body": _Body(sent), "ContentLength": len(body), "ETag": self.etag(Key), "Metadata": dict(meta),
                "LastModified": datetime.fromtimestamp(when, timezone.utc)}

    def put_object(self, Bucket, Key, Body, Metadata, IfMatch=None, IfNoneMatch=None, **kw):
        if (IfMatch and (Key not in self.objects or self.etag(Key) != IfMatch)) or (IfNoneMatch and Key in self.objects):
            raise _ClientError("PreconditionFailed")
        self.set(Key, Body, Metadata)

    def delete_object(self, Bucket, Key, IfMatch=None):
        self.objects.pop(Key, None)

    def get_paginator(self, name):
        fake = self

        class Pages:
            def paginate(self, Bucket, Prefix, Delimiter=None):
                found = [{"Key": k, "ETag": fake.etag(k), "Size": len(v[0]),
                          "LastModified": datetime.fromtimestamp(v[2], timezone.utc)}
                         for k, v in sorted(fake.objects.items())
                         if k.startswith(Prefix) and not (Delimiter and Delimiter in k[len(Prefix):])]
                return [{"Contents": found}]
        return Pages()


RAW = "raw/1/a.ndjson.gz"
MONTH = "users/bob/2026-01.json.gz"
LOG = "telemetry/1/5.json.gz"


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / "blobs"
        self.s3 = FakeS3()
        self.s3.set(RAW, b"raw-one", {"a": "1"})
        self.s3.set(MONTH, handler._pack({"v": 2, "runs": []}))
        self.s3.set(LOG, b"log-one")

    def live(self):
        store = handler.S3Store.__new__(handler.S3Store)
        store._s3, store._bucket = self.s3, "b"
        return store

    def cached(self):
        return blob_cache.attach(self.live(), blob_cache.BlobCache(self.root))


class BlobCacheTests(Base):
    def test_cached_and_live_tuples_are_identical(self):
        self.cached().get(RAW)
        gets = self.s3.gets
        served = self.cached().get(RAW)
        self.assertEqual(self.s3.gets, gets)
        self.assertEqual(served, self.live().get(RAW))

    def test_second_run_makes_no_get_for_unchanged_objects(self):
        for key in (RAW, MONTH, LOG):
            self.cached().get(key)
        self.s3.gets = self.s3.bytes = 0
        store = self.cached()
        for key in (RAW, MONTH, LOG):
            store.get(key)
        self.assertEqual((self.s3.gets, self.s3.bytes), (0, 0))

    def test_replaced_object_is_fetched(self):
        self.cached().get(RAW)
        _, meta, when = self.s3.objects[RAW]
        self.s3.objects[RAW] = (b"raw-two", meta, when)  # same size, same second: only the ETag differs
        self.assertEqual(self.cached().get(RAW)[0], b"raw-two")

    def test_metadata_only_rewrite_is_fetched(self):
        self.cached().get(RAW)
        self.s3.set(RAW, b"raw-one", {"a": "2"})
        self.assertEqual(self.cached().get(RAW)[3], {"a": "2"})

    def test_deleted_object_is_not_served(self):
        self.cached().get(RAW)
        del self.s3.objects[RAW]
        self.assertIsNone(self.cached().get(RAW))

    def test_key_created_after_the_listing_is_fetched(self):
        store = self.cached()
        store.get(RAW)
        self.s3.set("raw/1/b.ndjson.gz", b"late")
        self.assertEqual(store.get("raw/1/b.ndjson.gz")[0], b"late")

    def test_cut_short_download_is_never_indexed(self):
        self.s3.cut = 2
        with self.assertRaises(OSError):
            self.cached().get(RAW)
        self.s3.cut = 0
        self.s3.gets = 0
        self.assertEqual(self.cached().get(RAW)[0], b"raw-one")
        self.assertEqual(self.s3.gets, 1)

    def test_edited_cache_file_is_fetched_again_and_repaired(self):
        self.cached().get(RAW)
        sha = hashlib.sha256(b"raw-one").hexdigest()
        (self.root / sha[:2] / sha).write_bytes(b"raw-bad")
        self.s3.gets = 0
        self.assertEqual(self.cached().get(RAW)[0], b"raw-one")
        self.assertEqual(self.cached().get(RAW)[0], b"raw-one")
        self.assertEqual(self.s3.gets, 1)

    def test_upload_after_the_listing_keeps_both_runs(self):
        self.cached().get(MONTH)
        store = self.cached()
        store.get(MONTH)  # listed and served before the upload
        self.s3.set(MONTH, handler._pack({"v": 2, "runs": [{"ts": 1}]}))  # the upload
        handler._merge_month(store, "bob", "2026-01", [{"ts": 2}])
        runs = handler._unpack(self.s3.objects[MONTH][0])["runs"]
        self.assertEqual(sorted(r["ts"] for r in runs), [1, 2])

    def test_log_is_listed_again_after_a_month_read(self):
        store = self.cached()
        store.get(LOG)
        self.s3.set(LOG, b"log-two")
        store.get(MONTH)
        self.assertEqual(store.get(LOG)[0], b"log-two")

    def test_own_write_and_delete_are_read_back_live(self):
        store = self.cached()
        etag = store.get(MONTH)[2]
        store.put(MONTH, b"mine", {}, etag)
        self.assertEqual(store.get(MONTH)[0], b"mine")
        store.delete(MONTH)
        self.assertIsNone(store.get(MONTH))

    def test_shared_files_are_always_live(self):
        for key in ("coop/S.json.gz", "users/bob.json.gz", "users/bob/_coop.json.gz", "users/_stats.json.gz"):
            self.s3.set(key, b"x")
            self.cached().get(key)
            gets = self.s3.gets
            self.cached().get(key)
            self.assertEqual(self.s3.gets, gets + 1, key)

    def test_rebuild_workers_read_through_the_cache(self):
        self.addCleanup(setattr, rebuild_profiles, "_STORE", rebuild_profiles._STORE)
        store = self.live()  # built before S3Store is patched
        with unittest.mock.patch.object(handler, "S3Store", lambda *a, **k: store), \
                unittest.mock.patch.dict(os.environ, {blob_cache.ENV_ROOT: str(self.root)}):
            rebuild_profiles._init_worker("b", "unused")
            rebuild_profiles._STORE.get(RAW)
            self.s3.set(RAW, b"raw-two")
            rebuild_profiles._new_scope()
            self.assertEqual(rebuild_profiles._STORE.get(RAW)[0], b"raw-two")
            rebuild_profiles._STORE.get(RAW)
        self.assertEqual(self.s3.gets, 2)

    def test_an_unusable_cache_still_reads(self):
        self.root.write_bytes(b"a file where the folder should be")
        self.assertEqual(self.cached().get(RAW)[0], b"raw-one")


if __name__ == "__main__":
    unittest.main()
