"""tools/adopt_local_copies.py: files already on the PC go into the blob cache with no body download."""
import contextlib
import io
import os
import tempfile
import unittest
import unittest.mock
from datetime import datetime, timezone
from pathlib import Path

from test_blob_cache import FakeS3  # noqa: E402  (sets sys.path)

import adopt_local_copies as adopt  # noqa: E402
import blob_cache  # noqa: E402
import handler  # noqa: E402

BUCKET = "slay-my-stats-data"
MONTH = "users/bob/2026-01.json.gz"


class HeadS3(FakeS3):
    """FakeS3 with a whole HEAD, and no body to be had while `refuse` is on."""

    def __init__(self):
        super().__init__()
        self.refuse, self.heads, self.extra, self.etags = True, [], {}, {}
        self.errors, self.bucket_error = {}, None

    def get_object(self, Bucket, Key, IfNoneMatch=None):
        if self.refuse:
            raise AssertionError("adopting must never get an object")
        return super().get_object(Bucket, Key, IfNoneMatch)

    def etag(self, key):
        return self.etags.get(key) or super().etag(key)

    def head_bucket(self, Bucket):
        if self.bucket_error:
            raise self.exceptions.ClientError(self.bucket_error)

    def head_object(self, Bucket, Key):
        self.heads.append(Key)
        if Key in self.errors:
            raise self.exceptions.ClientError(self.errors[Key])
        body, meta, when = self.objects[Key]
        return {"ETag": self.etag(Key), "ContentLength": len(body), "Metadata": dict(meta),
                "LastModified": datetime.fromtimestamp(when, timezone.utc), "ContentType": "application/json",
                **self.extra.get(Key, {})}


class AdoptTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        env = unittest.mock.patch.dict(os.environ, {"SMS_BLOB_CACHE": str(self.tmp / "blobs"),
                                                    "SMST_S3_CACHE": str(self.tmp / "mirror")})
        env.start()
        self.addCleanup(env.stop)
        self.files = self.tmp / "files"
        (self.files / "deep").mkdir(parents=True)
        self.s3 = HeadS3()
        self.s3.set(MONTH, b"month-bytes", {"write-id": "1"})
        self.cache = blob_cache.BlobCache()

    def local(self, name, body):
        (self.files / name).write_bytes(body)

    def run_tool(self, *extra):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            adopt.main(["--from", str(self.files), *extra], s3=self.s3)
        return out.getvalue()

    def test_a_matching_file_is_adopted_and_then_read_with_no_get(self):
        self.local("deep/any name.bak", b"month-bytes")
        text = self.run_tool()
        self.assertIn("adopted: 1 (", text)
        self.assertIn("still to fetch: 0 (", text)
        row = self.cache.row(BUCKET, MONTH)
        self.assertEqual((row[0], row[3], row[4]), (b"month-bytes", {"write-id": "1"},
                                                    {"ContentType": "application/json"}))
        self.s3.refuse = False
        live = handler.S3Store.__new__(handler.S3Store)
        live._s3, live._bucket = self.s3, BUCKET
        got = blob_cache.attach(live, self.cache).get(MONTH)
        self.assertEqual((got[0], got[3], self.s3.gets), (b"month-bytes", {"write-id": "1"}, 0))
        self.assertIn("already held: 1 (", self.run_tool())

    def test_same_size_other_content_is_not_adopted(self):
        self.local("a", b"other-bytes")
        text = self.run_tool()
        self.assertIsNone(self.cache.row(BUCKET, MONTH))
        self.assertIn("users/ 1 (", text)
        self.assertEqual(self.s3.heads, [])

    def test_multipart_encrypted_and_changed_objects_are_skipped(self):
        for key, body in (("raw/1/multi", b"multi"), ("raw/1/kms", b"kms-body"), ("raw/1/ssec", b"ssec-body!"),
                          ("raw/1/moved", b"moved-body!!")):
            self.s3.set(key, body)
            self.local(key.rsplit("/", 1)[1], body)
        self.s3.etags["raw/1/multi"] = '"abc-2"'
        self.s3.extra["raw/1/kms"] = {"ServerSideEncryption": "aws:kms"}
        self.s3.extra["raw/1/ssec"] = {"SSECustomerAlgorithm": "AES256"}
        self.s3.extra["raw/1/moved"] = {"ETag": '"newer"'}
        text = self.run_tool()
        for key in ("raw/1/multi", "raw/1/kms", "raw/1/ssec", "raw/1/moved"):
            self.assertIsNone(self.cache.row(BUCKET, key), key)
        self.assertIn("raw/ 4 (", text)
        self.assertIn("multipart 1, SSE-KMS or SSE-C 2", text)

    def test_a_refused_head_fails_the_run(self):
        self.local("a", b"month-bytes")
        for code, bucket_error in (("403", None), ("500", None), ("400", "403")):
            self.s3.errors[MONTH], self.s3.bucket_error = code, bucket_error
            with self.assertRaises(self.s3.exceptions.ClientError):
                self.run_tool()

    def test_a_400_on_one_object_and_a_404_are_left_to_fetch(self):
        self.local("a", b"month-bytes")
        self.s3.errors[MONTH] = "400"
        self.assertIn("HEAD refused (400) 1", self.run_tool())
        self.s3.errors[MONTH] = "404"
        text = self.run_tool()
        self.assertIn("HEAD refused (400) 0", text)
        self.assertIn("still to fetch: 1 (", text)

    def test_a_copy_with_another_last_modified_is_not_held(self):
        self.local("a", b"month-bytes")
        self.run_tool()
        self.s3.set(MONTH, b"month-bytes", {"write-id": "2"})  # the same bytes written again
        text = self.run_tool()
        self.assertIn("already held: 0 (", text)
        self.assertEqual(self.cache.row(BUCKET, MONTH)[3], {"write-id": "2"})

    def test_a_dry_run_writes_nothing_and_sends_no_head(self):
        self.local("a", b"month-bytes")
        text = self.run_tool("--dry-run")
        self.assertIn("would adopt: 1 (", text)
        self.assertEqual((self.s3.heads, (self.tmp / "blobs").exists()), ([], False))

    def test_the_default_folders(self):
        self.assertEqual(adopt.default_folders()[:2], [self.tmp / "mirror" / "prod", self.tmp / "mirror" / "gamma"])
        self.assertEqual([p.name for p in adopt.default_folders()[2:]], ["local_data", "SlayMyStats"])


if __name__ == "__main__":
    unittest.main()
