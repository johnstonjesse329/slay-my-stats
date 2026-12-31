"""tools/blob_cache.py: what may be served without a GET, on a fake S3 behind the real S3Store."""
import collections
import contextlib
import hashlib
import io
import os
import sys
import tempfile
import unittest
import unittest.mock
from datetime import datetime, timezone
from email.utils import formatdate
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent.parent
for _p in (_ROOT, _ROOT / "infra" / "lambda" / "ingest", _ROOT / "tools"):
    sys.path.insert(0, str(_p))
import blob_cache  # noqa: E402
import handler  # noqa: E402
import rebuild_profiles  # noqa: E402
import rebuild_stats  # noqa: E402
import test_ingest  # noqa: E402  (the module, so its tests are not collected twice)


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
        self.gets = self.bytes = self.lists = 0
        self.fetched = []
        self.cut = 0

    def set(self, key, body, metadata=None):
        self.clock += 1
        self.objects[key] = (body, dict(metadata or {}), self.clock)

    def etag(self, key):
        return f'"{hashlib.md5(self.objects[key][0]).hexdigest()}"'

    def get_object(self, Bucket, Key, IfNoneMatch=None):
        self.gets += 1
        self.fetched.append(Key)
        if Key not in self.objects:
            raise _NoSuchKey("NoSuchKey")
        body, meta, when = self.objects[Key]
        if IfNoneMatch == self.etag(Key):
            unchanged = _ClientError("304")
            unchanged.response["ResponseMetadata"] = {"HTTPHeaders": {"last-modified": formatdate(when, usegmt=True)}}
            raise unchanged
        sent = body[:len(body) - self.cut]
        self.bytes += len(sent)
        return {"Body": _Body(sent), "ContentLength": len(body), "ETag": self.etag(Key), "Metadata": dict(meta),
                "LastModified": datetime.fromtimestamp(when, timezone.utc)}

    def put_object(self, Bucket, Key, Body, Metadata, IfMatch=None, IfNoneMatch=None, **kw):
        if (IfMatch and (Key not in self.objects or self.etag(Key) != IfMatch)) or (IfNoneMatch and Key in self.objects):
            raise _ClientError("PreconditionFailed")
        self.set(Key, Body, Metadata)
        return {"ETag": self.etag(Key)}

    def head_object(self, Bucket, Key):
        if Key not in self.objects:
            raise _ClientError("404")
        return {"ETag": self.etag(Key)}

    def delete_object(self, Bucket, Key, IfMatch=None):
        if IfMatch and (Key not in self.objects or self.etag(Key) != IfMatch):
            raise _ClientError("PreconditionFailed")
        self.objects.pop(Key, None)

    def get_paginator(self, name):
        fake = self

        class Pages:
            def paginate(self, Bucket, Prefix, Delimiter=None):
                found = [{"Key": k, "ETag": fake.etag(k), "Size": len(v[0]),
                          "LastModified": datetime.fromtimestamp(v[2], timezone.utc)}
                         for k, v in sorted(fake.objects.items())
                         if k.startswith(Prefix) and not (Delimiter and Delimiter in k[len(Prefix):])]
                fake.lists += max(1, -(-len(found) // 1000))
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


class SecondRunTests(unittest.TestCase):
    """The whole offline rebuild (profiles, links pass, recount) twice over a fake bucket."""

    def test_second_rebuild_gets_only_what_changed(self):
        world = test_ingest.CoopLinkTests("test_rebuild_relinks")
        world.setUp()
        self.addCleanup(world.doCleanups)
        world._ambiguous_games()
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        s3 = FakeS3()
        for key in world.store.list(""):
            got = world.store.get(key)
            s3.set(key, got[0], got[3])
        live = handler.S3Store.__new__(handler.S3Store)
        live._s3, live._bucket = s3, "b"
        fetched = {}  # key -> the version a GET last brought
        real_get = s3.get_object

        def get_object(Bucket, Key, **condition):
            listed = bool(blob_cache.CACHEABLE.match(Key))
            if Key not in s3.objects:
                kinds["absent"] += 1
            else:
                unchanged = fetched.get(Key) == (s3.etag(Key), s3.objects[Key][2])
                kinds["live" if not listed else "unchanged" if unchanged else "changed"] += 1
                fetched[Key] = (s3.etag(Key), s3.objects[Key][2])
            return real_get(Bucket=Bucket, Key=Key, **condition)

        s3.get_object = get_object
        self.addCleanup(setattr, rebuild_profiles, "_STORE", rebuild_profiles._STORE)
        counts = []
        for run in range(2):
            kinds = collections.Counter()
            s3.gets = s3.lists = 0
            with unittest.mock.patch.object(handler, "S3Store", lambda *a, **k: _fresh(live)), \
                    unittest.mock.patch.object(handler, "known_ids", return_value=frozenset()), \
                    unittest.mock.patch.dict(os.environ, {blob_cache.ENV_ROOT: tmp.name}), \
                    contextlib.redirect_stdout(io.StringIO()):
                for tool, args in ((rebuild_profiles, ["--all", "--strict", "--workers", "1"]),
                                   (rebuild_stats, ["--workers", "1"])):
                    with unittest.mock.patch.object(sys, "argv", [tool.__name__, "--bucket", "b", *args]):
                        tool.main()
            counts.append((s3.gets, s3.lists))
        print(f"\n(GETs, LISTs) per run: {counts}; second run GETs: {dict(kinds)}")
        self.assertEqual(kinds["unchanged"], 0, "the second run fetched objects that had not changed")
        self.assertLess(counts[1][0], counts[0][0])


def _fresh(live):
    store = object.__new__(type(live))  # handler.S3Store itself is patched here
    store._s3, store._bucket = live._s3, live._bucket
    return store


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

    def test_a_listing_mismatch_is_not_settled_by_a_304(self):
        self.cached().get(RAW)
        self.s3.set(RAW, b"raw-one", {"a": "2"})
        real_get = self.s3.get_object

        def bare_304(**asked):  # a 304 with no Last-Modified to tell the rewrite by
            try:
                return real_get(**asked)
            except _ClientError as e:
                e.response["ResponseMetadata"] = {}
                raise

        self.s3.get_object = bare_304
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
        self.s3.set(MONTH, handler._pack({"v": 2, "runs": [{"ts": 1}]}))  # the same upload
        store.get(MONTH)
        self.assertEqual(store.get(LOG)[0], b"log-two")

    def test_own_write_and_delete_are_read_back_live(self):
        store = self.cached()
        etag = store.get(MONTH)[2]
        store.put(MONTH, b"mine", {}, etag)
        self.assertEqual(store.get(MONTH)[0], b"mine")
        store.delete(MONTH)
        self.assertIsNone(store.get(MONTH))

    def test_a_write_is_read_back_by_another_process_with_no_get(self):
        writer = self.cached()
        for key in (MONTH, RAW, "coop/S.json.gz"):
            writer.put(key, b"mine", {"a": "3"}, writer.etag(key))
        self.s3.gets = 0
        reader = self.cached()
        for key in (MONTH, RAW, "coop/S.json.gz"):
            self.assertEqual(reader.get(key), self.live().get(key), key)
            self.s3.gets -= 1  # the live read it was compared with
        self.assertEqual(self.s3.gets, 0)

    def test_a_written_shared_file_is_not_downloaded(self):
        store = self.cached()
        for key in ("users/bob.json.gz", "users/bob/_seeds.json.gz", "users/_stats.json.gz", MONTH):
            store.put(key, b"mine", {}, store.etag(key))
            self.s3.bytes = 0
            self.assertEqual(store.get(key)[0], b"mine")
            self.assertEqual(self.cached().get(key)[0], b"mine")
            self.assertEqual(self.s3.bytes, 0, key)

    def test_another_writer_after_our_put_is_fetched(self):
        for key in (MONTH, "users/bob/_seeds.json.gz"):
            self.cached().put(key, b"mine", {}, self.live().etag(key))
            self.s3.set(key, b"them")  # same size
            self.assertEqual(self.cached().get(key)[0], b"them", key)

    def test_a_listed_put_takes_its_last_modified(self):
        store = self.cached()
        store.put(MONTH, b"mine", {}, store.etag(MONTH))
        self.cached().get(MONTH)
        self.s3.set(MONTH, b"mine", {"a": "4"})  # metadata only, later
        self.assertEqual(self.cached().get(MONTH)[3], {"a": "4"})

    def test_failed_put_is_not_cached(self):
        store = self.cached()
        with self.assertRaises(handler.StoreConflict):
            store.put(MONTH, b"refused", {}, '"stale"')
        self.assertIsNone(blob_cache.BlobCache(self.root).row("b", MONTH))

    def test_coop_is_listed_again_after_a_links_read(self):
        coop, links = "coop/S.json.gz", "users/bob/_coop.json.gz"
        self.s3.set(coop, b"old")
        self.s3.set(links, b"links")
        store = self.cached()
        store.get(coop)
        self.s3.set(coop, b"new")  # another writer
        self.s3.set(links, b"links-two")
        store.get(links)
        self.assertEqual(store.get(coop)[0], b"new")

    def test_emptying_a_coop_file_keeps_an_entry_added_since(self):
        self.s3.set("coop/S.json.gz", b"mine")
        store = self.cached()
        store.get("coop/S.json.gz")
        self.s3.set("coop/S.json.gz", b"mine and theirs")
        with self.assertRaises(handler.StoreConflict):
            store.delete("coop/S.json.gz")
        self.assertEqual(store.get("coop/S.json.gz")[0], b"mine and theirs")

    def test_coop_is_served_from_its_listing(self):
        self.s3.set("coop/S.json.gz", b"x")
        self.cached().get("coop/S.json.gz")
        self.s3.gets = 0
        self.cached().get("coop/S.json.gz")
        self.assertEqual(self.s3.gets, 0)

    def test_shared_files_are_always_live(self):
        for key in ("ids/1.json.gz", "users/bob.json.gz", "users/bob/_coop.json.gz",
                    "users/bob/_seeds.json.gz", "users/_index.json.gz", "users/_stats.json.gz"):
            self.s3.set(key, b"x")
            store = self.cached()
            store.get(key)
            gets, lists = self.s3.gets, self.s3.lists
            store.get(key)
            self.assertEqual((self.s3.gets, self.s3.lists), (gets + 1, lists), key)

    def test_rebuild_workers_read_through_the_cache(self):
        self.addCleanup(setattr, rebuild_profiles, "_STORE", rebuild_profiles._STORE)
        store = self.live()  # built before S3Store is patched
        with unittest.mock.patch.object(handler, "S3Store", lambda *a, **k: store), \
                unittest.mock.patch.dict(os.environ, {blob_cache.ENV_ROOT: str(self.root)}):
            rebuild_profiles._init_worker("b", "unused")
            rebuild_profiles._STORE.get(RAW)
            self.s3.set(RAW, b"raw-two")
            rebuild_profiles._STORE.start_pass()  # the next pass
            self.assertEqual(rebuild_profiles._STORE.get(RAW)[0], b"raw-two")
            rebuild_profiles._STORE.get(RAW)
        self.assertEqual(self.s3.gets, 2)

    def test_lists_do_not_grow_with_players_and_workers_list_nothing(self):
        counts = []
        for players in (2, 40):
            keys = [f"raw/{i}/a.ndjson.gz" for i in range(players)] + [f"coop/S{i}.json.gz" for i in range(players)]
            for key in keys:
                self.s3.set(key, b"x")
            parent, before = self.cached(), self.s3.lists
            pass_id = parent.start_pass()
            for key in keys:
                worker = self.cached()
                worker.join_pass(pass_id)
                worker.get(key)
                worker.new_scope()
            counts.append(self.s3.lists - before)
        self.assertEqual(counts, [len(blob_cache.FAMILIES)] * 2)

    def test_a_write_by_another_process_after_the_listing_is_read_fresh(self):
        self.cached().get(MONTH)
        reader, writer = self.cached(), self.cached()
        writer.join_pass(reader.start_pass())
        writer.put(MONTH, b"theirs", {}, writer.get(MONTH)[2])
        self.s3.bytes = 0
        self.assertEqual(reader.get(MONTH)[0], b"theirs")
        self.assertEqual(self.s3.bytes, 0)  # off the shared listing: a 304, not a whole download

    def test_a_412_gets_that_key_and_lists_nothing(self):
        self.cached().get(MONTH)
        store = self.cached()
        etag = store.get(MONTH)[2]
        self.s3.set(MONTH, b"upload")  # after the listing
        with self.assertRaises(handler.StoreConflict):
            store.put(MONTH, b"mine", {}, etag)
        lists, gets = self.s3.lists, self.s3.gets
        self.assertEqual(store.get(MONTH)[0], b"upload")
        self.assertEqual((self.s3.lists, self.s3.gets), (lists, gets + 1))

    def test_an_upload_after_the_listing_is_not_hidden_behind_its_summary(self):
        summary, new = "users/bob.json.gz", "raw/1/late.ndjson.gz"
        self.s3.set(summary, b"old")
        self.cached().get(MONTH)
        store = self.cached()
        store.start_pass()
        self.s3.set(new, b"late")
        self.s3.set(MONTH, b"month-two")
        self.s3.set(summary, b"new")
        self.assertEqual(store.get(new)[0], b"late")
        store.get(summary)
        self.assertEqual(store.get(MONTH)[0], b"month-two")

    def test_a_previous_passes_listing_is_never_reused(self):
        first = self.cached()
        old = first.start_pass()
        first.get(RAW)
        self.s3.set(RAW, b"raw-two")
        self.assertEqual(self.cached().get(RAW)[0], b"raw-two")
        self.assertIsNone(blob_cache.BlobCache(self.root).listed(old, "b", RAW))

    def test_an_unusable_cache_still_reads(self):
        self.root.write_bytes(b"a file where the folder should be")
        self.assertEqual(self.cached().get(RAW)[0], b"raw-one")


if __name__ == "__main__":
    unittest.main()
