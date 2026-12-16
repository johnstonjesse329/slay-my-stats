r"""Deploy step timings, S3 retry configuration and the rebuild's per-profile failure handling.

    infra\.venv\Scripts\python.exe -m unittest infra/tests/test_deploy_timings.py

Nothing here touches AWS: the S3 retry test talks to a throwaway local HTTP server.
"""
import contextlib
import io
import json
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(REPO), str(REPO / "infra" / "lambda" / "ingest"), str(REPO / "tools")]

import deploy  # noqa: E402
import handler  # noqa: E402
import rebuild_profiles  # noqa: E402
from botocore.exceptions import ClientError  # noqa: E402

STEAM_ID = "76561198000000001"
OTHER_ID = "76561198000000002"


class FakeClock:
    def __init__(self):
        self.now = 100.0

    def __call__(self):
        return self.now

    def advance(self, seconds):
        self.now += seconds


class TimingsTests(unittest.TestCase):
    def setUp(self):
        self.clock = FakeClock()
        self.t = deploy.Timings(clock=self.clock)

    def run_steps(self):
        with self.t.step("export"):
            self.clock.advance(12.3)
        with self.t.step("popup check") as st:
            st.skip("no pop-up file changed")
        with self.t.step("rebuild_profiles", warn_on=(ValueError,)) as st:
            self.clock.advance(65.5)
            st.note("slow")

    def test_table_has_every_step_status_and_total(self):
        self.run_steps()
        lines = self.t.table("Deploy timings (gamma, abc1234, commit export)").splitlines()
        self.assertEqual(lines[0], "Deploy timings (gamma, abc1234, commit export)")
        self.assertRegex(lines[1], r"^step\s+status\s+time\s+note$")
        self.assertRegex(lines[2], r"^export\s+ok\s+12\.3s$")
        self.assertRegex(lines[3], r"^popup check\s+skipped\s+0\.0s\s+no pop-up file changed$")
        self.assertRegex(lines[4], r"^rebuild_profiles\s+ok\s+1m05\.5s\s+slow$")
        self.assertRegex(lines[5], r"^total\s+1m17\.8s$")

    def test_a_failing_step_is_recorded_and_the_error_propagates(self):
        with self.assertRaises(deploy.DeployError):
            with self.t.step("cdk diff"):
                self.clock.advance(3)
                raise deploy.DeployError("boom")
        rec = self.t.record("gamma", "abc1234" + "0" * 33, "commit export")
        self.assertEqual(rec["failed_step"], "cdk diff")
        self.assertEqual(rec["steps"][0]["status"], "failed")
        self.assertEqual(rec["steps"][0]["seconds"], 3.0)

    def test_a_warned_step_and_a_skip_are_not_failures(self):
        with self.assertRaises(ValueError):
            with self.t.step("rebuild_profiles", warn_on=(ValueError,)):
                raise ValueError("S3")
        self.t.skipped("cdk deploy", "no changes")
        rec = self.t.record("gamma", "c" * 40, "dirty working tree")
        self.assertIsNone(rec["failed_step"])
        self.assertEqual([s["status"] for s in rec["steps"]], ["warned", "skipped"])
        self.assertEqual(rec["skipped"], ["cdk deploy"])
        self.assertEqual(rec["source"], "dirty working tree")

    def test_report_prints_the_table_and_appends_one_json_line(self):
        self.run_steps()
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "local_data" / "deploy-timings.jsonl"
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                deploy.report_timings(self.t, "gamma", "a" * 40, "commit export", path)
                deploy.report_timings(self.t, "gamma", "a" * 40, "commit export", path)
            lines = path.read_text(encoding="utf-8").splitlines()
        self.assertEqual(len(lines), 2)
        rec = json.loads(lines[0])
        self.assertEqual((rec["stage"], rec["commit"], rec["source"]), ("gamma", "a" * 40, "commit export"))
        self.assertEqual(rec["total_s"], 77.8)
        self.assertEqual([s["step"] for s in rec["steps"]], ["export", "popup check", "rebuild_profiles"])
        self.assertEqual(rec["skipped"], ["popup check"])
        self.assertIn("Deploy timings (gamma, aaaaaaa, commit export)", out.getvalue())

    def test_a_logging_failure_only_warns(self):
        self.run_steps()
        with tempfile.TemporaryDirectory() as d:
            # The file's own path is a directory, so opening it for append fails.
            path = Path(d) / "deploy-timings.jsonl"
            path.mkdir()
            err = io.StringIO()
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(err):
                deploy.report_timings(self.t, "gamma", "a" * 40, "commit export", path)
        self.assertIn("could not record deploy timings", err.getvalue())

    def test_an_exception_outside_warn_on_is_failed_and_sets_failed_step(self):
        with self.assertRaises(KeyError):
            with self.t.step("rebuild gate", warn_on=(ValueError,)):
                raise KeyError("marker")
        rec = self.t.record("gamma", "c" * 40, "commit export")
        self.assertEqual(rec["steps"][0]["status"], "failed")
        self.assertEqual(rec["failed_step"], "rebuild gate")

    def test_the_fallback_warning_cannot_raise(self):
        self.run_steps()

        class Broken:
            def write(self, *a):
                raise OSError("closed")

            def flush(self):
                raise OSError("closed")

        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "deploy-timings.jsonl"
            path.mkdir()  # the append fails, so the warning runs, onto a broken stderr
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(Broken()):
                deploy.report_timings(self.t, "gamma", "a" * 40, "commit export", path)

    def test_a_broken_stdout_does_not_raise_either(self):
        self.run_steps()

        class Broken:
            def write(self, *a):
                raise OSError("closed")

            def flush(self):
                raise OSError("closed")

        with contextlib.redirect_stdout(Broken()), contextlib.redirect_stderr(Broken()):
            deploy.report_timings(self.t, "gamma", "a" * 40, "commit export", Path("unused.jsonl"))

    def test_synthesis_time_from_cdk_output_is_a_nested_row(self):
        with mock.patch.object(deploy, "TIMINGS", self.t):
            deploy.note_synth_time("x\n\u2728  Synthesis time: 8.25s\ny", "cdk diff")
        self.assertEqual(self.t.rows[0]["step"], "cdk synth")
        self.assertEqual(self.t.rows[0]["seconds"], 8.25)
        self.assertIn("  - cdk synth", self.t.table())

    def test_skipped_ui_check_says_why(self):
        with mock.patch.object(deploy, "TIMINGS", self.t):
            with self.t.step("ui checks") as st:
                deploy.check_ui("prod", None, st)
        self.assertEqual((self.t.rows[0]["status"], self.t.rows[0]["note"]), ("skipped", "gamma only"))


def client_error(code, retries):
    return ClientError({"Error": {"Code": code}, "ResponseMetadata": {"RetryAttempts": retries}}, "PutObject")


class FakeS3:
    exceptions = mock.Mock(ClientError=ClientError, NoSuchKey=type("NoSuchKey", (Exception,), {}))

    """put_object always fails; get_object returns `stored` with metadata `stored_meta`, where
    write-id "ours" stands for the id the put sent."""

    def __init__(self, error, stored, stored_meta="ours"):
        self.error, self.stored, self.stored_meta, self.reads, self.sent = error, stored, stored_meta, 0, None

    def put_object(self, **kw):
        self.sent = kw["Metadata"]["write-id"]
        raise self.error

    def get_object(self, **kw):
        self.reads += 1
        wid = self.sent if self.stored_meta == "ours" else self.stored_meta
        return {"Body": io.BytesIO(self.stored), "LastModified": mock.Mock(timestamp=lambda: 1.0),
                "ETag": '"e"', "Metadata": {"write-id": wid}}


def store_with(s3):
    store = handler.S3Store.__new__(handler.S3Store)
    store._s3, store._bucket = s3, "b"
    return store


class ConditionalPutTests(unittest.TestCase):
    def test_a_retry_that_meets_our_own_write_is_success(self):
        s3 = FakeS3(client_error("PreconditionFailed", 2), b"mine")
        store_with(s3).put("users/x.json.gz", b"mine", {}, '"old"')
        self.assertEqual(s3.reads, 1)

    def test_the_same_bytes_with_another_write_id_are_a_conflict(self):
        s3 = FakeS3(client_error("PreconditionFailed", 2), b"mine", stored_meta="someone-else")
        with self.assertRaises(handler.StoreConflict):
            store_with(s3).put("users/x.json.gz", b"mine", {}, None)
        self.assertEqual(s3.reads, 1)

    def test_every_put_carries_a_fresh_write_id(self):
        ids = []
        for _ in range(2):
            s3 = FakeS3(client_error("PreconditionFailed", 0), b"mine")
            with self.assertRaises(handler.StoreConflict):
                store_with(s3).put("k", b"mine", {"other": "x"}, '"old"')
            ids.append(s3.sent)
        self.assertNotEqual(ids[0], ids[1])

    def test_a_different_object_after_a_retry_is_a_conflict(self):
        s3 = FakeS3(client_error("PreconditionFailed", 1), b"someone else's upload", stored_meta="theirs")
        with self.assertRaises(handler.StoreConflict):
            store_with(s3).put("users/x.json.gz", b"mine", {}, '"old"')

    def test_without_a_retry_the_precondition_failure_is_a_conflict_unread(self):
        s3 = FakeS3(client_error("PreconditionFailed", 0), b"mine")
        with self.assertRaises(handler.StoreConflict):
            store_with(s3).put("users/x.json.gz", b"mine", {}, '"old"')
        self.assertEqual(s3.reads, 0)

    def test_other_errors_still_raise(self):
        s3 = FakeS3(client_error("InternalError", 7), b"mine")
        with self.assertRaises(ClientError):
            store_with(s3).put("users/x.json.gz", b"mine", {}, '"old"')


class RetryConfigTests(unittest.TestCase):
    def test_config_is_adaptive_with_eight_attempts(self):
        cfg = handler.s3_client_config()
        self.assertEqual(cfg.retries, {"mode": "adaptive", "total_max_attempts": 8})

    def test_the_ingest_path_keeps_the_default_client_and_tools_get_the_config(self):
        with mock.patch("boto3.client") as client:
            handler.S3Store("b")
            self.assertEqual(client.call_args.kwargs, {})
            handler.S3Store("b", config=handler.s3_client_config())
            self.assertIn("config", client.call_args.kwargs)
        self.assertIn("config=handler.s3_client_config()", (REPO / "tools" / "rebuild_profiles.py").read_text(encoding="utf-8"))
        self.assertIn("config=handler.s3_client_config()", (REPO / "tools" / "rebuild_stats.py").read_text(encoding="utf-8"))

    def test_a_put_that_fails_twice_with_internal_error_then_succeeds(self):
        import boto3
        seen = []

        class H(BaseHTTPRequestHandler):
            def do_PUT(self):
                self.rfile.read(int(self.headers.get("Content-Length", 0)))
                seen.append(1)
                if len(seen) <= 2:
                    body = (b'<?xml version="1.0"?><Error><Code>InternalError</Code>'
                            b'<Message>We encountered an internal error.</Message></Error>')
                    self.send_response(500)
                else:
                    body = b""
                    self.send_response(200)
                    self.send_header("ETag", '"abc"')
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *a):
                pass

        srv = HTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.shutdown)
        store = handler.S3Store.__new__(handler.S3Store)
        store._bucket = "b"
        store._s3 = boto3.client("s3", endpoint_url=f"http://127.0.0.1:{srv.server_port}", region_name="us-east-1",
                                 aws_access_key_id="x", aws_secret_access_key="x",
                                 config=handler.s3_client_config().merge(
                                     __import__("botocore.config", fromlist=["Config"]).Config(s3={"addressing_style": "path"})))
        store.put("k.json.gz", b"data", {}, None)
        self.assertEqual(len(seen), 3)


class FakeStore:
    def list(self, prefix):
        return []

    def get(self, key):
        return None


class RebuildFailureTests(unittest.TestCase):
    def run_main(self, rebuild, relink=None, strict=True):
        players = {STEAM_ID: "alpha", OTHER_ID: "beta"}
        argv = ["rebuild_profiles.py", "--all", "--workers", "1"] + (["--strict"] if strict else [])
        summary = {"slug": "x", "runs": 1, "fromRaw": 1, "noRaw": 0, "dropped": 0, "held": 0, "unreadableUploads": 0}
        out, err = io.StringIO(), io.StringIO()
        code = None
        with mock.patch.object(sys, "argv", argv), \
                mock.patch.object(rebuild_profiles.handler, "DirStore", lambda d: FakeStore()), \
                mock.patch.object(rebuild_profiles.handler, "known_ids", return_value={"a": 1}), \
                mock.patch.object(rebuild_profiles, "_players", return_value=players), \
                mock.patch.object(rebuild_profiles.handler, "rebuild_profile",
                                  side_effect=lambda store, sid, **kw: rebuild(sid, summary)), \
                mock.patch.object(rebuild_profiles.handler, "refresh_profile_links",
                                  side_effect=lambda store, sid: (relink or (lambda s: None))(sid)), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                rebuild_profiles.main()
            except SystemExit as e:
                code = e.code
        return code, out.getvalue() + err.getvalue()

    def test_exhausted_retries_fail_one_profile_the_pool_finishes(self):
        done = []

        def rebuild(sid, summary):
            if sid == STEAM_ID:
                raise client_error("InternalError", 7)  # what botocore raises after its 8 attempts
            done.append(sid)
            return summary

        code, text = self.run_main(rebuild)
        self.assertEqual(done, [OTHER_ID])
        self.assertIsNotNone(code)
        self.assertIn("Failed: alpha", text)
        self.assertNotIn(STEAM_ID, text)
        self.assertNotIn(OTHER_ID, text)

    def test_not_strict_does_not_exit_non_zero(self):
        def rebuild(sid, summary):
            raise RuntimeError(f"bad {sid}")

        code, text = self.run_main(rebuild, strict=False)
        self.assertIsNone(code)
        self.assertIn("Failed: alpha, beta", text)
        self.assertNotIn(STEAM_ID, text)

    def test_eventual_success_is_not_a_failure(self):
        code, text = self.run_main(lambda sid, summary: summary)
        self.assertIsNone(code)
        self.assertNotIn("Failed:", text)

    def test_a_failure_in_the_links_pass_is_listed_by_slug(self):
        def relink(sid):
            if sid == OTHER_ID:
                raise client_error("SlowDown", 7)

        code, text = self.run_main(lambda sid, summary: summary, relink)
        self.assertIsNotNone(code)
        self.assertIn("Failed: beta", text)
        self.assertNotIn(OTHER_ID, text)


if __name__ == "__main__":
    unittest.main()
