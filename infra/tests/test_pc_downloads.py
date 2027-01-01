"""The PC does not download an S3 object it already has unchanged: one cache folder for every
checkout, the two caches read each other, and tools/s3_ledger.py records what was downloaded."""
import hashlib
import importlib.util
import json
import os
import subprocess
import sys
import sysconfig
import tempfile
import time
import unittest
import unittest.mock
from datetime import datetime, timezone
from pathlib import Path

from test_blob_cache import FakeS3  # noqa: E402  (sets sys.path)

import blob_cache  # noqa: E402
import builds  # noqa: E402
import cache_home  # noqa: E402
import find_unknown_ids  # noqa: E402
import daily_data_check as ddc  # noqa: E402
import data_backup  # noqa: E402
import deploy  # noqa: E402
import handler  # noqa: E402
import install_s3_ledger  # noqa: E402
import refresh_fight_demand  # noqa: E402
import s3_cache  # noqa: E402
from test_data_backup import HeaderS3  # noqa: E402

TOOLS = Path(__file__).resolve().parents[2] / "tools"
BUCKET = "slay-my-stats-data"
RAW, LOG = "raw/1/a.ndjson.gz", "telemetry/1/5.json.gz"
USER = "users/bob/2026-01.json.gz"


def _load_ledger():
    """The repo's copy, even where an installed one is already loaded."""
    spec = importlib.util.spec_from_file_location("s3_ledger_repo", TOOLS / "s3_ledger.py")
    module = importlib.util.module_from_spec(spec)
    with unittest.mock.patch.object(sys, "meta_path", list(sys.meta_path)), \
            unittest.mock.patch.dict(sys.modules, {"botocore.client": None}):
        sys.modules.pop("botocore.client")
        spec.loader.exec_module(module)
    return module


ledger = _load_ledger()


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        env = unittest.mock.patch.dict(os.environ)
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop("SMS_BLOB_CACHE", None)
        os.environ.pop("SMST_S3_CACHE", None)


class CacheFolderTests(Base):
    def test_a_worktree_elsewhere_resolves_to_the_same_root(self):
        main = self.tmp / "e" / "site"
        (main / ".git" / "worktrees" / "wt").mkdir(parents=True)
        other = self.tmp / "d" / "deep" / "wt"
        other.mkdir(parents=True)
        (other / ".git").write_text(f"gitdir: {(main / '.git' / 'worktrees' / 'wt').as_posix()}\n", encoding="utf-8")
        self.assertEqual(cache_home.folder(other), cache_home.folder(main))
        self.assertEqual(cache_home.folder(other), main.resolve().parent / "smst-s3-cache")
        with unittest.mock.patch.object(blob_cache, "_REPO_ROOT", other):
            self.assertEqual(blob_cache.default_root(), main.resolve().parent / "smst-s3-cache" / "blobs")
            os.environ["SMS_BLOB_CACHE"] = str(self.tmp / "given")
            self.assertEqual(blob_cache.default_root(), self.tmp / "given")


class CrossReadTests(Base):
    def setUp(self):
        super().setUp()
        self.s3 = FakeS3()
        self.s3.set(RAW, b"raw-one")
        self.s3.set(LOG, b"log-one")
        self.s3.set(USER, b"user-one", {"k": "v"})

    def mirror(self, prefixes=("raw/", "telemetry/")):
        cache = s3_cache.ObjectCache(BUCKET, "prod", prefixes=prefixes, root=self.tmp, s3=self.s3)
        for prefix in prefixes:
            cache.sync(prefix)
        return cache

    def store(self, revalidate=True):
        live = handler.S3Store.__new__(handler.S3Store)
        live._s3, live._bucket = self.s3, BUCKET
        return blob_cache.attach(live, blob_cache.BlobCache(self.tmp / "blobs"), revalidate=revalidate)

    def test_mirror_then_store_downloads_nothing(self):
        self.mirror()
        before = self.s3.bytes
        store = self.store()
        self.assertEqual([store.get(RAW)[0], store.get(LOG)[0]], [b"raw-one", b"log-one"])
        self.assertEqual(self.s3.bytes, before)

    def test_store_then_mirror_downloads_nothing(self):
        store = self.store()
        store.get(RAW), store.get(LOG)
        before = self.s3.gets
        cache = self.mirror()
        self.assertEqual(self.s3.gets, before)
        self.assertEqual([cache.read(RAW), cache.read(LOG)], [b"raw-one", b"log-one"])

    def test_a_changed_object_is_downloaded(self):
        self.store().get(RAW)
        self.s3.set(RAW, b"raw-two")
        self.assertEqual(self.mirror().read(RAW), b"raw-two")

    def copy_by_hand(self, key, body):
        """A file in the mirror folder that the blob cache knows nothing of."""
        path = self.tmp / "prod" / key
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(body)

    def test_other_keys_keep_their_metadata(self):
        self.copy_by_hand(USER, b"user-one")
        self.assertEqual(self.store(revalidate=False).get(USER)[3], {"k": "v"})

    def test_the_mirror_serves_a_store_that_may_use_listings(self):
        self.copy_by_hand(RAW, b"raw-one")
        self.assertEqual(self.store(revalidate=False).get(RAW)[0], b"raw-one")
        self.assertEqual(self.s3.gets, 0)

    def test_a_revalidating_store_asks_s3(self):
        self.copy_by_hand(LOG, b"log-one")
        store = self.store()
        self.assertEqual(store.get(LOG)[0], b"log-one")
        self.s3.set(LOG, b"log-two", {"n": "2"})
        got = store.get(LOG)
        self.assertEqual((got[0], got[3]), (b"log-two", {"n": "2"}))


class MirrorFillsTheBlobCacheTests(Base):
    def setUp(self):
        super().setUp()
        self.s3 = HeaderS3()
        self.s3.put(USER, b"month", {"write-id": "1"}, ContentType="application/json", CacheControl="no-cache")
        self.s3.put(LOG, b"log-one")

    def test_the_daily_checks_download_serves_blob_readers_and_backups(self):
        cache = s3_cache.ObjectCache(BUCKET, "prod", prefixes=("users/", "telemetry/"), root=self.tmp,
                                     s3=ddc.Counted(self.s3))
        cache.sync("users/"), cache.sync("telemetry/")
        self.assertEqual(self.s3.gets, 2)
        blobs = blob_cache.BlobCache(self.tmp / "blobs")
        live = handler.S3Store.__new__(handler.S3Store)
        live._s3, live._bucket = self.s3, BUCKET
        got = blob_cache.attach(live, blobs).get(USER)
        self.assertEqual((got[0], got[3]), (b"month", {"write-id": "1"}))
        self.assertEqual(blobs.row(BUCKET, USER)[4], {"ContentType": "application/json", "CacheControl": "no-cache"})
        data_backup.take("prod", self.tmp / "snapshot", s3=self.s3, cache=blobs)
        self.assertEqual(self.s3.gets, 2)

    def test_a_key_gone_from_the_bucket_leaves_the_blob_cache(self):
        twin = "telemetry/1/6.json.gz"  # the same bytes as LOG, so one blob file for both
        self.s3.put(twin, b"log-one")
        cache = s3_cache.ObjectCache(BUCKET, "prod", root=self.tmp, s3=self.s3)
        cache.sync("telemetry/")
        blobs = blob_cache.BlobCache(self.tmp / "blobs")
        blob = blobs._blob(hashlib.sha256(b"log-one").hexdigest())
        del self.s3.objects[LOG]
        cache.sync("telemetry/")
        self.assertIsNone(blobs.row(BUCKET, LOG))
        self.assertEqual((blobs.row(BUCKET, twin)[0], blob.is_file()), (b"log-one", True))
        del self.s3.objects[twin]
        cache.sync("telemetry/")
        self.assertIsNone(blobs.row(BUCKET, twin))
        self.assertFalse(blob.exists())


class ToolTests(Base):
    def test_a_tool_run_twice_downloads_once(self):
        os.environ["SMS_BLOB_CACHE"] = str(self.tmp / "blobs")
        s3 = FakeS3()
        key = "raw/76561198000000001/20260101T000000Z-abcdefghijklmnop.ndjson.gz"
        s3.set(key, b"not gzip: the tool skips it")

        def live(bucket, config=None):
            store = real.__new__(real)
            store._s3, store._bucket = s3, bucket
            return store

        real = handler.S3Store
        with unittest.mock.patch.object(handler, "S3Store", live), \
                unittest.mock.patch.object(handler, "known_ids", lambda: {"x"}), \
                unittest.mock.patch.object(sys, "argv", ["find_unknown_ids.py", "--bucket", "b"]):
            find_unknown_ids.main()
            first = s3.bytes
            find_unknown_ids.main()
        self.assertEqual((s3.gets, s3.bytes), (2, first))  # the second GET is a 304
        self.assertGreater(first, 0)


class Client:
    def __init__(self):
        self.response = {"ETag": '"e"', "ContentLength": 3, "Body": object()}
        self.calls = []

    def _make_api_call(self, operation_name, api_params):
        self.calls.append((operation_name, dict(api_params)))
        return self.response


class LedgerTests(Base):
    def setUp(self):
        super().setUp()
        os.environ.pop("PYTEST_CURRENT_TEST", None)
        os.environ.pop("AWS_LAMBDA_FUNCTION_NAME", None)
        self.path = self.tmp / "ledger" / ledger.FILE
        where = unittest.mock.patch.object(ledger, "ledger_path", lambda: str(self.path))
        where.start()
        self.addCleanup(where.stop)

        class Wrapped(Client):
            pass

        Wrapped._make_api_call = Client._make_api_call
        ledger.wrap(Wrapped)
        self.client = Wrapped()

    def get(self, **params):
        return self.client._make_api_call("GetObject", {"Bucket": BUCKET, "Key": RAW, **params})

    def test_a_double_download_is_reported(self):
        start = time.time() - 1
        with unittest.mock.patch.object(sys, "argv", ["C:/x/one.py", "--secret"]):
            self.get()
        self.assertEqual(ledger.repeats(start), [])
        with unittest.mock.patch.object(sys, "argv", ["two.py"]):
            self.get()
        self.assertEqual(ledger.repeats(start), [{"bucket": BUCKET, "key": RAW, "etag": '"e"', "times": 2,
                                                  "scripts": ["one.py", "two.py"]}])
        self.assertEqual(ledger.repeats(time.time() + 60), [])

    def put_row(self, at, key=RAW, modified=1.0):
        db = ledger._connect(str(self.path))
        with db:
            db.execute("INSERT INTO downloads VALUES (?, ?, ?, ?, ?, ?, ?)",
                       (at, "deploy.py", BUCKET, key, '"e"', 3, modified))
        db.close()

    def test_only_downloads_since_then_are_counted(self):
        self.put_row(100.0)
        self.put_row(1000.0)
        self.assertEqual(ledger.repeats(500), [])
        self.put_row(1001.0)
        self.assertEqual([r["times"] for r in ledger.repeats(500)], [2])

    def test_a_new_last_modified_is_a_changed_object(self):
        self.client.response["LastModified"] = datetime.fromtimestamp(1, timezone.utc)
        self.get()
        self.client.response["LastModified"] = datetime.fromtimestamp(2, timezone.utc)
        self.get()
        self.assertEqual(ledger.repeats(0), [])
        self.get()
        self.assertEqual([r["times"] for r in ledger.repeats(0)], [2])

    def test_markers_read_by_every_deploy_pass(self):
        keys = (deploy.PROFILE_REBUILD_KEY, deploy.ART_MANIFEST_KEY, builds.REGISTRY_KEY, refresh_fight_demand.KEY)
        for key in keys:
            self.put_row(1000.0, key)
            self.put_row(1001.0, key)
        self.assertEqual(ledger.repeats(0), [])

    def test_ranges_other_buckets_tests_and_lambda_are_not_recorded(self):
        for _ in range(2):
            self.get(Range="bytes=0-1")
            self.client._make_api_call("GetObject", {"Bucket": "other", "Key": RAW})
            self.client._make_api_call("HeadObject", {"Bucket": BUCKET, "Key": RAW})
            for name in ("PYTEST_CURRENT_TEST", "AWS_LAMBDA_FUNCTION_NAME"):
                with unittest.mock.patch.dict(os.environ, {name: "x"}):
                    self.get()
        self.assertEqual(ledger.repeats(0), [])

    def test_the_request_and_response_pass_through_even_when_recording_fails(self):
        sent = dict(self.client.response)
        self.assertIs(self.get(IfMatch='"e"'), self.client.response)
        self.assertEqual(self.client.response, sent)
        self.assertEqual(self.client.calls, [("GetObject", {"Bucket": BUCKET, "Key": RAW, "IfMatch": '"e"'})])
        with unittest.mock.patch.object(ledger, "_connect", side_effect=OSError("disk")):
            self.assertIs(self.get(), self.client.response)

    def test_importing_does_not_import_botocore_and_the_real_client_is_recorded(self):
        site = self.tmp / "site"
        site.mkdir()
        install_s3_ledger.install(site, self.tmp / "real")
        script = self.tmp / "probe.py"
        script.write_text(f"""
import io, json, sys
sys.path += {[str(site), sysconfig.get_paths()['purelib']]!r}
import s3_ledger
early = "botocore" in sys.modules
import botocore.session
from botocore.response import StreamingBody
from botocore.stub import Stubber
s3 = botocore.session.get_session().create_client("s3", region_name="us-west-2",
                                                  aws_access_key_id="x", aws_secret_access_key="x")
body = StreamingBody(io.BytesIO(b"abc"), 3)
with Stubber(s3) as stub:
    stub.add_response("get_object", {{"Body": body, "ETag": '"e"', "ContentLength": 3}})
    got = s3.get_object(Bucket={BUCKET!r}, Key="raw/1/a")
print(json.dumps([early, got["Body"] is body, got["Body"].read().decode(),
                  len(s3_ledger.repeats(0))]))
with Stubber(s3) as stub:
    stub.add_response("get_object", {{"Body": body, "ETag": '"e"', "ContentLength": 3}})
    s3.get_object(Bucket={BUCKET!r}, Key="raw/1/a")
print(json.dumps([r["scripts"] for r in s3_ledger.repeats(0)]))
""", encoding="utf-8")
        env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
        out = subprocess.run([sys.executable, "-S", str(script)], env=env, capture_output=True, text=True,
                             timeout=120, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual([json.loads(x) for x in out.stdout.split("\n") if x],
                         [[False, True, "abc", 0], [["probe.py"]]])

    def test_the_daily_check_fails_on_a_repeat_a_missing_copy_or_a_different_one(self):
        site = self.tmp / "site"
        site.mkdir()
        self.assertIn("not installed", install_s3_ledger.problem(site, 0))
        install_s3_ledger.install(site, self.path.parent)
        self.assertEqual(install_s3_ledger.problem(site, 0), "")
        with unittest.mock.patch.object(sys, "argv", ["one.py"]):
            self.get()
            self.get()
        with unittest.mock.patch.dict(sys.modules, {"s3_ledger": ledger}):
            found = install_s3_ledger.problem(site, 0)
        self.assertIn("1 unchanged S3 objects", found)
        self.assertIn("one.py", found)
        self.assertNotIn(RAW, found)
        (site / "s3_ledger.py").write_text("# old\n", encoding="utf-8")
        self.assertIn("differs", install_s3_ledger.problem(site, 0))


if __name__ == "__main__":
    unittest.main()
