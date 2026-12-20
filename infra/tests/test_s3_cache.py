import sys
import tempfile
import unittest
import unittest.mock
from pathlib import Path

import importlib.util

_spec = importlib.util.spec_from_file_location(
    "s3_cache", Path(__file__).resolve().parent.parent.parent / "tools" / "s3_cache.py")
s3_cache = importlib.util.module_from_spec(_spec)
sys.modules["s3_cache"] = s3_cache
_spec.loader.exec_module(s3_cache)


class _Body:
    def __init__(self, b):
        self._b = b

    def read(self):
        return self._b


class FakeS3:
    def __init__(self, objects):
        self.objects = dict(objects)  # key -> bytes
        self.etags = {k: f'"{hash(v) & 0xffffff:x}"' for k, v in self.objects.items()}
        self.gets = 0
        self.lists = 0
        self.fail_on = None

    def put(self, key, data):
        self.objects[key] = data
        self.etags[key] = f'"{hash(data) & 0xffffff:x}-{len(data)}"'

    def get_paginator(self, name):
        fake = self

        class P:
            def paginate(self, Bucket, Prefix):
                fake.lists += 1
                keys = sorted(k for k in fake.objects if k.startswith(Prefix))
                for i in range(0, max(len(keys), 1), 2):  # two keys per page
                    yield {"Contents": [{"Key": k, "ETag": fake.etags[k], "Size": len(fake.objects[k])}
                                        for k in keys[i:i + 2]]}
        return P()

    def get_object(self, Bucket, Key):
        self.gets += 1
        if self.fail_on == Key:
            raise RuntimeError("boom")
        return {"Body": _Body(self.objects[Key])}


OBJS = {"raw/1/a": b"aa", "raw/1/b": b"bb", "raw/1/c": b"cc", "users/x": b"u", "telemetry/1/t": b"tt"}


class CacheTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.s3 = FakeS3(OBJS)
        self.cache = s3_cache.ObjectCache("b", "gamma", root=self.tmp.name, s3=self.s3)

    def test_first_sync_downloads_all(self):
        paths = self.cache.sync("raw/")
        self.assertEqual(set(paths), {"raw/1/a", "raw/1/b", "raw/1/c"})
        self.assertEqual(self.s3.gets, 3)
        self.assertEqual(self.cache.read("raw/1/b"), b"bb")
        self.assertEqual(self.cache.last_stats["downloaded"], 3)

    def test_second_sync_no_gets(self):
        self.cache.sync("raw/")
        self.s3.gets = 0
        self.s3.lists = 0
        self.cache.sync("raw/")
        self.assertEqual(self.s3.gets, 0)
        self.assertEqual(self.s3.lists, 1)
        self.assertEqual(self.cache.last_stats["reused"], 3)
        self.assertIn("reused 3", self.cache.describe())

    def test_changed_etag_redownloads_only_that_key(self):
        self.cache.sync("raw/")
        self.s3.put("raw/1/b", b"new!")
        self.s3.gets = 0
        self.cache.sync("raw/")
        self.assertEqual(self.s3.gets, 1)
        self.assertEqual(self.cache.read("raw/1/b"), b"new!")

    def test_removed_key_deleted_from_disk(self):
        paths = self.cache.sync("raw/")
        gone = paths["raw/1/a"]
        del self.s3.objects["raw/1/a"]
        self.cache.sync("raw/")
        self.assertFalse(gone.exists())
        self.assertEqual(self.cache.last_stats["deleted"], 1)
        with self.assertRaises(KeyError):
            self.cache.read("raw/1/a")

    def test_disallowed_prefix_raises(self):
        with self.assertRaises(ValueError) as cm:
            self.cache.sync("users/")
        self.assertIn("raw/", str(cm.exception))

    def test_unsafe_keys_rejected(self):
        for bad in ("raw/../x", "/raw/x", "raw/..\\x"):
            with self.assertRaises(ValueError):
                self.cache._path(bad)

    def test_escape_shapes_rejected_and_normal_keys_accepted(self):
        for bad in ("../x", "raw/../../x", "a/../../b", "a\\..\\..\\b", "C:/x", "C:\\x", "\\x", "/abs/x", ""):
            with self.assertRaises(ValueError, msg=bad):
                self.cache._path(bad)
        stage = (Path(self.tmp.name) / "gamma").resolve()
        for good in ("raw/1/b", "telemetry/1/t", "raw/1/a.json"):
            p = self.cache._path(good)
            self.assertEqual(p, stage / good)

    def test_relative_root_accepts_normal_keys(self):
        import os
        old = os.getcwd()
        self.addCleanup(os.chdir, old)
        os.chdir(self.tmp.name)
        cache = s3_cache.ObjectCache("b", "gamma", root="rel_cache", s3=self.s3)
        self.assertEqual(cache._path("raw/1/b"), (Path(self.tmp.name) / "rel_cache" / "gamma" / "raw/1/b").resolve())

    def test_link_pointing_outside_is_rejected(self):
        import subprocess
        stage = Path(self.tmp.name) / "gamma"
        stage.mkdir()
        outside = Path(self.tmp.name) / "outside"
        outside.mkdir()
        link = stage / "raw"
        try:
            if sys.platform == "win32":
                subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(outside)],
                               check=True, capture_output=True)
            else:
                link.symlink_to(outside, target_is_directory=True)
        except (OSError, subprocess.CalledProcessError):
            self.skipTest("cannot create a directory link here")
        with self.assertRaises(ValueError):
            self.cache._path("raw/1/b")

    @unittest.skipUnless(sys.platform == "win32", "extended-length prefix is Windows only")
    def test_extended_prefix_spelling_is_not_an_escape(self):
        # Windows sometimes resolves a child with a \\?\ prefix while the root
        # came back plain (seen when threads create folders at the same time).
        real = Path.resolve
        stage = self.cache.stage_dir

        def flaky(p, *a, **k):
            r = real(p, *a, **k)
            return r if r == real(stage) else Path("\\\\?\\" + str(r))

        with unittest.mock.patch.object(Path, "resolve", flaky):
            got = self.cache._path("raw/1/c")
        self.assertTrue(str(got).endswith("raw\\1\\c"))

    def test_concurrent_path_on_fresh_cache_folder(self):
        # Threads create directories while others resolve keys; the containment
        # check must not depend on whether the folder exists yet.
        from concurrent.futures import ThreadPoolExecutor
        for rep in range(40):
            cache = s3_cache.ObjectCache("b", f"fresh{rep}", root=self.tmp.name, s3=self.s3)

            def work(i, cache=cache):
                p = cache._path(f"raw/{i}/c")
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_bytes(b"x")
                return cache._path(f"raw/{i}/c")

            with ThreadPoolExecutor(max_workers=16) as pool:
                list(pool.map(work, range(64)))

    def test_failed_download_leaves_no_partial_file(self):
        self.s3.fail_on = "raw/1/b"
        with self.assertRaises(RuntimeError):
            self.cache.sync("raw/")
        leftovers = [p for p in Path(self.tmp.name).rglob("*.tmp")]
        self.assertEqual(leftovers, [])
        self.assertFalse((Path(self.tmp.name) / "gamma" / "raw/1/b").exists())
        # recovers on the next run
        self.s3.fail_on = None
        self.cache.sync("raw/")
        self.assertEqual(self.cache.read("raw/1/b"), b"bb")

    def test_read_unsynced_raises(self):
        with self.assertRaises(KeyError):
            self.cache.read("raw/1/a")


class WantTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.s3 = FakeS3(OBJS)
        self.cache = s3_cache.ObjectCache("b", "t", root=self.tmp.name, s3=self.s3)

    def test_want_limits_downloads_and_the_result(self):
        got = self.cache.sync("raw/", want=lambda k: k.endswith(("a", "b")))
        self.assertEqual(sorted(got), ["raw/1/a", "raw/1/b"])
        self.assertEqual(self.s3.gets, 2)
        self.assertEqual(self.cache.last_stats["listed"], 3)
        self.assertEqual(self.cache.read("raw/1/a"), b"aa")
        with self.assertRaises(KeyError):
            self.cache.read("raw/1/c")

    def test_a_live_key_outside_want_is_not_deleted(self):
        self.cache.sync("raw/")
        self.cache.sync("raw/", want=lambda k: k.endswith("a"))
        self.assertEqual(self.cache.last_stats["deleted"], 0)
        self.assertTrue((self.cache.stage_dir / "raw/1/c").is_file())
        self.s3.gets = 0
        self.cache.sync("raw/")
        self.assertEqual((self.s3.gets, self.cache.last_stats["reused"]), (0, 3))

    def test_a_key_gone_from_the_bucket_is_deleted_even_outside_want(self):
        self.cache.sync("raw/")
        del self.s3.objects["raw/1/c"]
        self.cache.sync("raw/", want=lambda k: k.endswith("a"))
        self.assertEqual(self.cache.last_stats["deleted"], 1)
        self.assertFalse((self.cache.stage_dir / "raw/1/c").exists())
        self.assertTrue((self.cache.stage_dir / "raw/1/b").is_file())

    def test_replace_retries_a_permission_error(self):
        real = s3_cache.os.replace
        calls = []

        def flaky(a, b):
            calls.append(1)
            if len(calls) < 3:
                raise PermissionError("in use")
            return real(a, b)
        with unittest.mock.patch.object(s3_cache.os, "replace", flaky), \
                unittest.mock.patch.object(s3_cache.time, "sleep"):
            s3_cache._atomic_write(Path(self.tmp.name) / "x", b"1")
        self.assertEqual(len(calls), 3)
        self.assertEqual((Path(self.tmp.name) / "x").read_bytes(), b"1")


class FakeStore:
    def __init__(self):
        self.calls = []

    def get(self, key):
        self.calls.append(("get", key))
        return (b"live", 1.0, '"e"', {})

    def list(self, prefix):
        self.calls.append(("list", prefix))
        return ["users/x"]

    def put(self, key, data, metadata, if_match):
        self.calls.append(("put", key))

    def presign_post(self, *a):
        return "signed"


class CachedStoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.s3 = FakeS3(OBJS)
        self.live = FakeStore()
        cache = s3_cache.ObjectCache("b", "gamma", root=self.tmp.name, s3=self.s3)
        self.store = s3_cache.CachedStore(self.live, cache)

    def test_passthrough_for_other_prefixes(self):
        self.assertEqual(self.store.list("users/"), ["users/x"])
        self.assertEqual(self.store.get("users/x")[0], b"live")
        self.store.put("users/x", b"", {}, None)
        self.assertEqual(self.store.presign_post(), "signed")
        self.assertEqual(self.s3.gets, 0)

    def test_cached_prefix_served_from_cache(self):
        self.assertEqual(sorted(self.store.list("raw/")), ["raw/1/a", "raw/1/b", "raw/1/c"])
        data, mtime, etag, meta = self.store.get("raw/1/a")
        self.assertEqual(data, b"aa")
        self.assertTrue(etag)
        self.assertEqual(meta, {})
        self.assertEqual(self.live.calls, [])


if __name__ == "__main__":
    unittest.main()
