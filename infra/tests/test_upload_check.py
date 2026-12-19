"""tools/upload_check.py: host refusal, exit codes, exact refusals, redaction and the replay, on a fake HTTP layer.

    infra\\.venv\\Scripts\\python.exe -m unittest infra.tests.test_upload_check
"""
import gzip
import json
import re
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(REPO / "tools")]
import upload_check as uc  # noqa: E402

STEAM = "76561198000000001"
SECRET = "test-session-secret-value"
COMMIT = "a" * 40
S3_URL = "https://slay-my-stats-gamma-data.s3.amazonaws.com/"
FIELDS = {"key": "raw/76561198000000001/xyz", "policy": "POLICYVALUE123", "x-amz-signature": "SIGVALUE456789"}


class FakeSite:
    """Answers like gamma. `script` overrides by name; calls are kept for the asserts."""

    def __init__(self, **over):
        self.over, self.calls, self.uploads, self.n = over, [], 0, 0
        self.results = {}

    def __call__(self, method, url, headers, body, timeout):
        self.calls.append((method, url, dict(headers), body))
        if url == S3_URL:
            return 204, {}, b""
        path = url[len(uc.ORIGIN):]
        if path.startswith("/build.json"):
            return self.over.get("build", (200, {}, json.dumps({"commit": COMMIT}).encode()))
        if path == "/auth/upload":
            cookie = headers.get("Cookie")
            if not cookie:
                return 401, {}, json.dumps({"error": "signed_out", "message": "Sign in through Steam to upload."}).encode()
            if headers.get("Origin") != uc.ORIGIN:
                return self.over.get("origin", (403, {}, json.dumps(
                    {"error": "forbidden", "message": "Uploads must start from the site."}).encode()))
            if "authorize" in self.over:
                return self.over["authorize"]
            self.n += 1
            return 200, {}, json.dumps({"uploadId": f"id{self.n}", "url": self.over.get("url", S3_URL),
                                        "fields": FIELDS, "maxBytes": 1}).encode()
        m = re.match(r"/users/_uploads/(id\d+)\.json\.gz", path)
        if m:
            if "result" in self.over:
                return self.over["result"](m.group(1))
            first = m.group(1) == "id1"
            res = ({"status": "done", "slug": "tester", "added": 1, "duplicates": 0} if first
                   else {"status": "done", "slug": "tester", "added": 0, "duplicates": 1})
            return 200, {}, gzip.compress(json.dumps(res).encode())
        if path.startswith("/users/tester.json.gz"):
            ts = next(int(json.loads(gzip.decompress(self._run_body(c)))["start_time"]) for c in self.calls if c[1] == S3_URL)
            return 200, {}, json.dumps({"months": {"2026-12": [ts]}}).encode()
        return 404, {}, b""

    @staticmethod
    def _run_body(call):
        body = call[3]
        start = body.index(b"\r\n\r\n", body.index(b'name="file"')) + 4
        return body[start:body.rindex(b"\r\n--")]


class Clock:
    def __init__(self):
        self.t = 1_800_000_000.0

    def __call__(self):
        return self.t

    def sleep(self, s):
        self.t += s


def run_main(site, config=None, expect=COMMIT, host=None, clock=None):
    clock = clock or Clock()
    lines = []
    with tempfile.TemporaryDirectory() as d:
        path = Path(d) / "cdk.context.json"
        path.write_text(json.dumps(config if config is not None else
                                   {"gammaUploadCheckSteamId": STEAM, "gammaSessionSecret": SECRET,
                                    "gammaAllowedSteamIds": [STEAM]}))
        argv = ["--expect-commit", expect, "--config", str(path)] + (["--host", host] if host else [])
        code = uc.main(argv, transport=site, out=lines.append, sleep=clock.sleep, clock=clock)
    return code, lines


class UploadCheckTests(unittest.TestCase):
    def test_happy_path_proves(self):
        site = FakeSite()
        code, lines = run_main(site)
        self.assertEqual(code, 0, lines)
        text = "\n".join(lines)
        for step in ("version", "authorize", "send", "result", "profile", "replay", "no cookie", "bad origin"):
            self.assertIn(f"PASS  {step}", text)
        self.assertIn("uploadId id2", text)
        self.assertIn("slug tester", text)
        # the positive upload happens before any negative (the no-cookie call)
        urls = [(c[1], "Cookie" in c[2]) for c in site.calls]
        self.assertLess(urls.index((S3_URL, False)), urls.index((uc.ORIGIN + "/auth/upload", False)))

    def test_other_hosts_refused_without_any_request(self):
        for host in ("slay-my-stats.com", "www.slay-my-stats.com", "gamma.slay-my-stats.com.evil.test"):
            site = FakeSite()
            code, lines = run_main(site, host=host)
            self.assertEqual(code, 2)
            self.assertEqual(site.calls, [])
            self.assertIn("refused", "\n".join(lines))

    def test_presigned_host_must_be_the_gamma_bucket(self):
        good = [S3_URL, "https://slay-my-stats-gamma-data.s3.us-east-1.amazonaws.com/",
                "https://s3.us-east-1.amazonaws.com/slay-my-stats-gamma-data"]
        bad = ["https://slay-my-stats-data.s3.amazonaws.com/", "http://slay-my-stats-gamma-data.s3.amazonaws.com/",
               "https://slay-my-stats-gamma-data.s3.amazonaws.com.evil.test/", "https://evil.test/slay-my-stats-gamma-data",
               "https://slay-my-stats-gamma-data.s3.amazonaws.com@evil.test/", "https://s3.amazonaws.com/other-bucket"]
        self.assertTrue(all(uc.s3_host_ok(u) for u in good))
        self.assertFalse(any(uc.s3_host_ok(u) for u in bad))
        site = FakeSite(url="https://slay-my-stats-data.s3.amazonaws.com/")  # prod's bucket
        code, lines = run_main(site)
        self.assertEqual(code, 2)
        self.assertFalse(any(c[0] == "POST" and "amazonaws" in c[1] for c in site.calls))

    def test_cookie_never_goes_to_s3(self):
        site = FakeSite()
        run_main(site)
        s3 = [c for c in site.calls if c[1] == S3_URL]
        self.assertEqual(len(s3), 2)
        for c in s3:
            self.assertEqual(set(c[2]), {"Content-Type"})

    def test_rate_limit_and_timeout_are_not_proven(self):
        code, lines = run_main(FakeSite(authorize=(429, {}, json.dumps({"error": "cooldown"}).encode())))
        self.assertEqual(code, 2)
        self.assertIn("rate limited", "\n".join(lines))
        code, lines = run_main(FakeSite(result=lambda _id: (404, {}, b"")))
        self.assertEqual(code, 2)
        self.assertIn("TIMEOUT", "\n".join(lines))

    def test_wrong_result_fails(self):
        bad = lambda _id: (200, {}, json.dumps({"status": "done", "slug": "tester", "added": 0, "duplicates": 0}).encode())
        code, lines = run_main(FakeSite(result=bad))
        self.assertEqual(code, 1)
        self.assertIn("FAIL", "\n".join(lines))
        err = lambda _id: (200, {}, json.dumps({"status": "error", "message": "x"}).encode())
        self.assertEqual(run_main(FakeSite(result=err))[0], 1)

    def test_replay_must_report_duplicates(self):
        def result(i):
            res = {"status": "done", "slug": "tester", "added": 1 if i == "id1" else 1, "duplicates": 0}
            return 200, {}, json.dumps(res).encode()
        code, lines = run_main(FakeSite(result=result))
        self.assertEqual(code, 1)
        self.assertIn("replay", "\n".join(lines))

    def test_replay_waits_out_the_cooldown(self):
        clock = Clock()
        site = FakeSite()
        starts = []
        orig = site.__call__

        def spy(method, url, headers, body, timeout):
            if url.endswith("/auth/upload") and "Cookie" in headers and headers.get("Origin") == uc.ORIGIN:
                starts.append(clock())
            return orig(method, url, headers, body, timeout)
        self.assertEqual(run_main(spy, clock=clock)[0], 0)
        self.assertGreaterEqual(starts[1] - starts[0], 60)

    def test_negatives_are_exact(self):
        # right status, wrong body
        site = FakeSite(origin=(403, {}, json.dumps({"error": "other", "message": "x"}).encode()))
        self.assertEqual(run_main(site)[0], 1)
        # a redirect or 200 is not the 403
        self.assertEqual(run_main(FakeSite(origin=(302, {}, b"")))[0], 1)
        self.assertEqual(run_main(FakeSite(origin=(200, {}, b"{}")))[0], 1)

    def test_version_mismatch_or_missing_is_not_proven(self):
        self.assertEqual(run_main(FakeSite(), expect="b" * 40)[0], 2)
        self.assertEqual(run_main(FakeSite(build=(404, {}, b"")))[0], 2)
        self.assertEqual(run_main(FakeSite(), expect="abc")[0], 2)
        self.assertEqual(run_main(FakeSite(), expect=COMMIT[:7])[0], 0)

    def test_profile_late_is_not_proven_after_deadline(self):
        class Late(FakeSite):
            def __call__(s, method, url, headers, body, timeout):
                if url[len(uc.ORIGIN):].startswith("/users/tester.json.gz"):
                    return 200, {}, json.dumps({"months": {"2026-12": []}}).encode()
                return super().__call__(method, url, headers, body, timeout)
        clock = Clock()
        code, lines = run_main(Late(), clock=clock)
        self.assertEqual(code, 2)
        self.assertIn("profile not updated in time", "\n".join(lines))
        self.assertGreaterEqual(clock.t - 1_800_000_000.0, 80)

    def test_profile_wrong_shape_fails_cleanly(self):
        for doc in ([1, 2], "x", {"months": [1]}, {"months": {"2026-12": 5}}, {"months": {"a": [{"x": 1}]}},
                    {"runs": 3}):
            class Odd(FakeSite):
                def __call__(s, method, url, headers, body, timeout, doc=doc):
                    if url[len(uc.ORIGIN):].startswith("/users/tester.json.gz"):
                        return 200, {}, json.dumps(doc).encode()
                    return super().__call__(method, url, headers, body, timeout)
            code, lines = run_main(Odd())
            self.assertEqual(code, 1, doc)
            self.assertIn("unexpected profile shape", "\n".join(lines))
            self.assertNotIn("Traceback", "\n".join(lines))

    def test_short_served_commit_is_not_proven(self):
        for served in ("aaa", "aaaaaa", "", "zzzzzzzz"):
            site = FakeSite(build=(200, {}, json.dumps({"commit": served}).encode()))
            code, lines = run_main(site, expect=COMMIT)
            self.assertEqual(code, 2, served)
            self.assertIn("version", "\n".join(lines))

    def test_config_missing_is_not_proven(self):
        for config in ({}, {"gammaSessionSecret": SECRET}, {"gammaUploadCheckSteamId": "123", "gammaSessionSecret": SECRET},
                       {"gammaUploadCheckSteamId": STEAM, "gammaSessionSecret": SECRET, "gammaAllowedSteamIds": ["1" * 17]}):
            site = FakeSite()
            code, lines = run_main(site, config=config)
            self.assertEqual(code, 2)
            self.assertEqual(site.calls, [])

    def test_network_error_is_not_proven(self):
        def down(*a):
            raise OSError("connection reset")
        self.assertEqual(run_main(down)[0], 2)

    def test_nothing_secret_is_printed(self):
        clock = Clock()
        cookie = uc.mint_cookie(STEAM, SECRET, clock())
        for site in (FakeSite(), FakeSite(authorize=(500, {}, b"x"))):
            _, lines = run_main(site, clock=Clock())
            text = "\n".join(lines)
            for secret in (cookie, SECRET, "POLICYVALUE123", "SIGVALUE456789"):
                self.assertNotIn(secret, text)

        def leaks(method, url, headers, body, timeout):
            raise OSError(f"failed {url} with {headers.get('Cookie')} and {SECRET}")
        _, lines = run_main(leaks)
        self.assertNotIn(cookie, "\n".join(lines))
        self.assertNotIn(SECRET, "\n".join(lines))

    def test_redactor(self):
        r = uc.Redactor()
        r.add("presignedvalue")
        text = r(f"x presignedvalue __Host-gamma=abc.def {STEAM}.1800000000.{'a' * 64} "
                 "https://b.s3.amazonaws.com/?X-Amz-Signature=sig123&k=1")
        for s in ("presignedvalue", "abc.def", "a" * 64, "sig123"):
            self.assertNotIn(s, text)

    def test_minted_cookie_shape_and_run_uniqueness(self):
        cookie = uc.mint_cookie(STEAM, SECRET, 1_800_000_000)
        self.assertRegex(cookie, r"^\d{17}\.\d{10}\.[a-f0-9]{64}$")
        self.assertEqual(int(cookie.split(".")[1]), 1_800_000_000 + 300)
        self.assertNotEqual(uc.make_run(1)["seed"], uc.make_run(1)["seed"])

    def test_bucket_matches_deploy(self):
        text = (REPO / "tools" / "deploy.py").read_text(encoding="utf-8")
        self.assertIn(f'"gamma": "{uc.DATA_BUCKET}"', text)
        self.assertIn(f'"gamma": ("slay-my-stats-gamma-site", "{uc.HOST}"', text)


if __name__ == "__main__":
    unittest.main()
