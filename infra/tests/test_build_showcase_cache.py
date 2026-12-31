"""tools/build_showcase.py reads the bucket through tools/blob_cache.py: a second run downloads nothing unchanged."""
import contextlib
import io
import os
import sys
import tempfile
import unittest
import unittest.mock

from test_blob_cache import FakeS3, _fresh  # noqa: E402  (sets sys.path)

import blob_cache  # noqa: E402
import build_showcase  # noqa: E402
import handler  # noqa: E402
import benchmark  # noqa: E402
import test_ingest  # noqa: E402


class SecondRunTests(unittest.TestCase):
    def test_second_refresh_downloads_nothing_unchanged(self):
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
        downloaded = []  # bytes per run; cuts_of is faked because this world has no won runs
        for _ in range(2):
            s3.bytes = 0
            with unittest.mock.patch.object(handler, "S3Store", lambda *a, **k: _fresh(live)), \
                    unittest.mock.patch.object(handler, "_store", None), \
                    unittest.mock.patch.object(handler, "known_ids", return_value=frozenset()), \
                    unittest.mock.patch.object(benchmark, "cuts_of", return_value={}), \
                    unittest.mock.patch.dict(os.environ, {blob_cache.ENV_ROOT: tmp.name}), \
                    unittest.mock.patch.object(sys, "argv", ["build_showcase.py", "--bucket", "b"]), \
                    contextlib.redirect_stdout(io.StringIO()):
                build_showcase.main()
            downloaded.append(s3.bytes)
        self.assertGreater(downloaded[0], 0)
        self.assertEqual(downloaded[1], 0)

    def test_object_replaced_after_the_listing_is_read_fresh(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        s3 = FakeS3()
        live = handler.S3Store.__new__(handler.S3Store)
        live._s3, live._bucket = s3, "b"
        key, read = "telemetry/1/2.json.gz", []
        s3.set(key, b"old", {})

        def refresh(*_):
            read.append(handler._store.get(key)[0])
            s3.set(key, b"new!", {})
            read.append(handler._store.get(key)[0])

        with unittest.mock.patch.object(handler, "S3Store", lambda *a, **k: _fresh(live)), \
                unittest.mock.patch.object(handler, "_store", None), \
                unittest.mock.patch.object(benchmark, "refresh", refresh), \
                unittest.mock.patch.dict(os.environ, {blob_cache.ENV_ROOT: tmp.name}), \
                unittest.mock.patch.object(sys, "argv", ["build_showcase.py", "--bucket", "b"]), \
                contextlib.redirect_stdout(io.StringIO()):
            build_showcase.main()
        self.assertEqual(read, [b"old", b"new!"])


if __name__ == "__main__":
    unittest.main()
