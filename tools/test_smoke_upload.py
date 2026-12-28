"""The site smoke test's upload check (tools/smoke_site.py), against a local stub server.

    python tools/test_smoke_upload.py

Touches no AWS and no real site. The last test drives the real ingest handler to show the failure
the check exists for: a wrong x-origin-verify header makes every visitor look like the edge address.
"""
import contextlib
import hashlib
import http.server
import io
import ipaddress
import json
import os
import sys
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "tools"), str(ROOT), str(ROOT / "infra" / "lambda" / "ingest")]
import smoke_site  # noqa: E402

GOOD = {"uploadId": "abc", "maxBytes": 1000, "slug": None, "url": "https://s3.example/", "fields": {"key": "raw/x"}}
EDGE_NETS = [ipaddress.ip_network("203.0.113.0/24"), ipaddress.ip_network("2001:db8::/32")]


class Stub(http.server.BaseHTTPRequestHandler):
    answer = (200, GOOD)
    seen = []

    def do_POST(self):
        Stub.seen.append((self.path, self.headers.get("Cookie"), self.headers.get("Origin")))
        status, body = Stub.answer
        raw = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def log_message(self, *args):
        pass


class UploadCheckTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = http.server.HTTPServer(("127.0.0.1", 0), Stub)
        cls.host = f"127.0.0.1:{cls.server.server_port}"
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def setUp(self):
        for p in (patch.object(smoke_site, "SESSION_COOKIE", "secret-cookie-value"),
                  patch.dict(os.environ, {}, clear=False)):
            p.start()
            self.addCleanup(p.stop)
        os.environ.pop("SMS_SMOKE_BUCKET", None)
        Stub.seen.clear()

    def run_check(self, status, body):
        Stub.answer = (status, body)
        return smoke_site.check_upload(self.host, scheme="http")

    def test_good_answer_passes_and_sends_cookie_and_origin(self):
        self.assertEqual(self.run_check(200, GOOD), [])
        path, cookie, origin = Stub.seen[0]
        self.assertEqual((path, cookie, origin), ("/auth/upload", "__Host-gamma=secret-cookie-value", f"http://{self.host}"))

    def test_broken_answers_fail_and_name_status_and_code(self):
        cases = [(403, {"error": "forbidden"}, "403 forbidden"), (401, {"error": "signed_out"}, "401 signed_out"),
                 (500, {"error": "internal"}, "500 internal"), (500, b"oops", "HTTP 500")]
        for status, body, text in cases:
            problems = self.run_check(status, body)
            self.assertEqual(len(problems), 1, (status, body))
            self.assertIn(text, problems[0])
            self.assertNotIn("secret-cookie-value", problems[0])

    def test_rate_limited_could_not_check(self):
        problems = self.run_check(429, {"error": "rate_limited"})
        self.assertEqual(len(problems), 1)
        self.assertTrue(problems[0].startswith("COULD NOT CHECK: /auth/upload"))
        self.assertIn("viewer-address check did NOT run", problems[0])
        self.assertIn("ORIGIN_VERIFY_SHA256", problems[0])

    def test_cooldown_is_retried_once(self):
        Stub.answer = (429, {"error": "cooldown"})
        waits = []
        problems = smoke_site.check_upload(self.host, scheme="http", sleep=waits.append)
        self.assertEqual((waits, len(Stub.seen)), ([smoke_site.COOLDOWN_WAIT], 2))
        self.assertTrue(problems[0].startswith("COULD NOT CHECK:"))
        Stub.seen.clear()
        ok = lambda _s: setattr(Stub, "answer", (200, GOOD))
        Stub.answer = (429, {"error": "cooldown"})
        self.assertEqual(smoke_site.check_upload(self.host, scheme="http", sleep=ok), [])

    def test_bucket_set_without_boto3_could_not_check(self):
        os.environ["SMS_SMOKE_BUCKET"] = "bucket"
        with patch.dict(sys.modules, {"boto3": None}):
            problems = self.run_check(200, GOOD)
        self.assertTrue(problems[0].startswith("COULD NOT CHECK:"))
        self.assertIn("boto3", problems[0])

    def test_no_bucket_is_only_a_note(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(self.run_check(200, GOOD), [])
        self.assertTrue(out.getvalue().startswith("Note:"))

    def test_only_unchecked_fails_at_once_and_other_problems_retry(self):
        def run(results):
            with patch.object(smoke_site, "run_once", side_effect=results) as once,                     patch.object(smoke_site.time, "sleep"), patch.object(sys, "argv", ["smoke_site.py"]),                     contextlib.redirect_stderr(io.StringIO()), contextlib.redirect_stdout(io.StringIO()):
                return smoke_site.main(), once.call_count
        self.assertEqual(run([["COULD NOT CHECK: x"]]), (1, 1))
        self.assertEqual(run([["COULD NOT CHECK: x", "/: HTTP 500"], []]), (0, 2))

    def test_200_without_presigned_post_fails(self):
        for missing in ("url", "fields", "uploadId", "maxBytes"):
            body = {k: v for k, v in GOOD.items() if k != missing}
            problems = self.run_check(200, body)
            self.assertEqual(len(problems), 1, missing)
            self.assertIn(missing, problems[0])

    def test_viewer_address_is_checked_when_a_bucket_is_set(self):
        os.environ["SMS_SMOKE_BUCKET"] = "bucket"
        with patch.object(smoke_site, "cloudfront_networks", return_value=EDGE_NETS):
            with patch.object(smoke_site, "read_upload_note", return_value={"ip": "203.0.113.9"}) as read:
                self.assertEqual(len(self.run_check(200, GOOD)), 1)
                read.assert_called_once_with("bucket", "abc")
            with patch.object(smoke_site, "read_upload_note", return_value={"ip": "198.51.100.4"}):
                self.assertEqual(self.run_check(200, GOOD), [])


class ViewerAddressTests(unittest.TestCase):
    def test_edge_address_fails(self):
        self.assertEqual(len(smoke_site.check_viewer_address({"ip": "203.0.113.200"}, EDGE_NETS)), 1)
        self.assertEqual(len(smoke_site.check_viewer_address({"ip": "2001:db8::1"}, EDGE_NETS)), 1)

    def test_empty_missing_or_junk_fails(self):
        for note in ({"ip": ""}, {}, None, {"ip": "not-an-ip"}):
            self.assertEqual(len(smoke_site.check_viewer_address(note, EDGE_NETS)), 1, note)

    def test_ordinary_address_passes(self):
        self.assertEqual(smoke_site.check_viewer_address({"ip": "198.51.100.4"}, EDGE_NETS), [])
        self.assertEqual(smoke_site.check_viewer_address({"ip": "2001:db9::1"}, EDGE_NETS), [])


class RealHandlerTests(unittest.TestCase):
    """handler.viewer_ip with and without the right x-origin-verify header."""

    def test_wrong_origin_verify_makes_visitors_look_like_the_edge(self):
        import handler
        secret = "s" * 40
        event = {"requestContext": {"http": {"sourceIp": "192.0.2.9"}},
                 "headers": {"cloudfront-viewer-address": "198.51.100.4:5000", "x-origin-verify": secret}}
        with patch.dict(os.environ, {"ORIGIN_VERIFY_SHA256": hashlib.sha256(secret.encode()).hexdigest()}):
            self.assertEqual(handler.viewer_ip(event), "198.51.100.4")
            wrong = {**event, "headers": {**event["headers"], "x-origin-verify": "x" * 40}}
            self.assertEqual(handler.viewer_ip(wrong), "192.0.2.9")  # the edge address: the failure
            missing = {**event, "headers": {"cloudfront-viewer-address": "198.51.100.4:5000"}}
            self.assertEqual(handler.viewer_ip(missing), "192.0.2.9")
        with patch.dict(os.environ, {"ORIGIN_VERIFY_SHA256": hashlib.sha256(b"other").hexdigest()}):
            self.assertEqual(handler.viewer_ip(event), "192.0.2.9")  # deployed hash differs from the header secret

    def test_site_upload_through_session_handle(self):
        """The same failure end to end: the address limit trips for the second visitor behind a shared edge."""
        import session
        sys.path.insert(0, str(ROOT / "infra" / "tests"))
        from test_ingest import MemStore, fake_presign
        import handler
        store = MemStore()
        store.presign_post = fake_presign
        secret = "s" * 40
        env = {"SESSION_SECRET": "k", "SITE_ORIGIN": "https://site.test",
               "ORIGIN_VERIFY_SHA256": hashlib.sha256(secret.encode()).hexdigest()}
        for var in ("GAMMA_ORIGIN", "ALLOWED_STEAM_IDS"):
            os.environ.pop(var, None)
        with patch.dict(os.environ, env), patch.object(handler, "_get_store", return_value=store):
            session._secret = None
            self.addCleanup(setattr, session, "_secret", None)

            def post(steam, header):
                cookie = session.session_cookie(steam).split(";", 1)[0]
                event = {"rawPath": "/auth/upload", "requestContext": {"http": {"method": "POST", "sourceIp": "192.0.2.9"}},
                         "headers": {"origin": "https://site.test", "x-origin-verify": header,
                                     "cloudfront-viewer-address": f"198.51.100.{steam[-1]}:1"},
                         "cookies": [cookie]}
                return session.handle(event, upload=handler._site_upload)["statusCode"]
            steams = [f"7656119800000000{i}" for i in range(1, 8)]
            self.assertEqual([post(s, secret) for s in steams], [200] * 7)  # each visitor has their own address
            steams = [f"7656119800000001{i}" for i in range(1, 8)]
            codes = [post(s, "wrong") for s in steams]
            self.assertEqual(codes, [200] * 5 + [429] * 2)  # all share the edge address: 5 an hour


if __name__ == "__main__":
    unittest.main()
