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

STEAM = "76561190000000001"  # secrets-ok: synthetic, below the real account range
SECRET = "test-session-secret-value"
COMMIT = "a" * 40
S3_URL = "https://slay-my-stats-gamma-data.s3.amazonaws.com/"
FIELDS = {"key": "raw/76561190000000001/xyz", "policy": "POLICYVALUE123", "x-amz-signature": "SIGVALUE456789"}  # secrets-ok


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
        if path.startswith("/users/uploadchecktest.json.gz"):
            return self.over.get("player", (200, {}, b""))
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
        for step in ("version", "player", "authorize", "send", "result", "profile", "replay", "no cookie", "bad origin"):
            self.assertIn(f"PASS  {step}", text)
        self.assertIn("uploadId id2", text)
        self.assertIn("slug tester", text)
        # the positive upload happens before any negative (the no-cookie call)
        urls = [(c[1], "Cookie" in c[2]) for c in site.calls]
        self.assertLess(urls.index((S3_URL, False)), urls.index((uc.ORIGIN + "/auth/upload", False)))

    def test_missing_player_is_exit_3_with_no_upload_and_no_polling(self):
        for status in (403, 404):
            site, clock = FakeSite(player=(status, {}, b"")), Clock()
            code, lines = run_main(site, clock=clock)
            self.assertEqual(code, 3, lines)
            self.assertEqual(lines[-1], "NOT PROVEN: the test player is missing on gamma; run "
                                        "tools/upload_check.py --seed (needs AWS credentials)")
            self.assertEqual([c[0] for c in site.calls], ["GET", "GET"])  # build.json, the profile
            self.assertIn("?cb=", site.calls[1][1])
            self.assertIn("Cookie", site.calls[1][2])
            self.assertEqual(clock.t, Clock().t)

    def test_player_step_other_statuses(self):
        for status, want in ((429, 2), (500, 1)):
            site = FakeSite(player=(status, {}, b""))
            code, lines = run_main(site)
            self.assertEqual(code, want, lines)
            self.assertFalse(any(c[0] == "POST" for c in site.calls))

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
        self.assertIn("rate limited (429 cooldown)", "\n".join(lines))
        code, lines = run_main(FakeSite(authorize=(429, {}, json.dumps({"error": "rate_limited"}).encode())))
        self.assertEqual(code, 2)
        self.assertIn("rate limited (429 rate_limited)", "\n".join(lines))
        code, lines = run_main(FakeSite(authorize=(429, {}, b"<html>busy</html>")))
        self.assertEqual(code, 2)
        self.assertIn("rate limited (429)", "\n".join(lines))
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




class FakeStore:
    """The S3Store interface in memory: put refuses an existing key when if_match is None."""

    def __init__(self, bucket=uc.DATA_BUCKET):
        self.bucket, self.objs, self.deleted, self.writes = bucket, {}, [], []

    def get(self, key):
        v = self.objs.get(key)
        return (v, 0.0, f'"{hash(v)}"', {}) if v is not None else None

    def put(self, key, data, metadata, if_match):
        cur = self.get(key)
        if (cur[2] if cur else None) != if_match:
            raise uc.load_handler().StoreConflict()
        self.objs[key] = data
        self.writes.append(key)

    def delete(self, key, if_match=None):
        self.objs.pop(key, None)
        self.deleted.append(key)

    def list(self, prefix):
        return sorted(k for k in self.objs if k.startswith(prefix))


TEST_STEAM = "76561190000000001"  # secrets-ok: synthetic test ID
OTHER = "76561198000000002"


class SeedCleanupTest(unittest.TestCase):
    def setUp(self):
        self.h = uc.load_handler()
        self.store = FakeStore()
        self.lines = []

    def out(self, line):
        self.lines.append(line)

    def put_other(self):
        for k in (f"ids/{OTHER}.json.gz", "users/bob.json.gz", "users/bob/2026-01.json.gz", f"raw/{OTHER}/20260101T000000Z-AAAAAAAAAAAAAAAA.ndjson.gz",
                  "users/_uploads/ZZZZZZZZZZZZZZZZ.json.gz", "users/_index.json.gz"):
            self.store.objs[k] = b"x"
        self.store.objs[self.h.INDEX_KEY] = self.h._pack({"v": 1, "players": [{"slug": "bob"}, {"slug": uc.TEST_SLUG}]})

    def test_seed_writes_the_handlers_shapes_and_not_the_index(self):
        written = uc.seed(self.store, TEST_STEAM, self.out)
        self.assertEqual(written, [f"users/{uc.TEST_SLUG}.json.gz", f"ids/{TEST_STEAM}.json.gz"])
        self.assertEqual(self.h._unpack(self.store.objs[f"ids/{TEST_STEAM}.json.gz"]), {"slug": uc.TEST_SLUG})
        doc = self.h._unpack(self.store.objs[f"users/{uc.TEST_SLUG}.json.gz"])
        self.assertEqual((doc["v"], doc["name"], doc["months"], doc["noRaw"]), (2, uc.TEST_NAME, {}, []))
        self.assertNotIn(self.h.INDEX_KEY, self.store.objs)
        slug, _, got = self.h._read_profile(self.store, TEST_STEAM)  # ingest sees a returning player
        self.assertEqual(slug, uc.TEST_SLUG)
        self.assertIsNotNone(got)

    def test_seed_is_idempotent(self):
        uc.seed(self.store, TEST_STEAM, self.out)
        before = dict(self.store.objs)
        self.assertEqual(uc.seed(self.store, TEST_STEAM, self.out), [])
        self.assertEqual(self.store.objs, before)

    def test_seed_keeps_a_profile_that_has_runs(self):
        self.store.objs[f"users/{uc.TEST_SLUG}.json.gz"] = b"has-runs"
        uc.seed(self.store, TEST_STEAM, self.out)
        self.assertEqual(self.store.objs[f"users/{uc.TEST_SLUG}.json.gz"], b"has-runs")
        self.assertIn(f"ids/{TEST_STEAM}.json.gz", self.store.objs)

    def test_seed_refuses_an_id_tied_to_another_slug(self):
        self.store.objs[f"ids/{TEST_STEAM}.json.gz"] = self.h._pack({"slug": "someoneelse"})
        with self.assertRaises(uc.Refused):
            uc.seed(self.store, TEST_STEAM, self.out)
        self.assertEqual(self.store.writes, [])

    def test_other_bucket_is_refused(self):
        with self.assertRaises(uc.Refused):
            uc.open_store("slay-my-stats-prod-data")

    def test_cleanup_dry_run_deletes_nothing(self):
        uc.seed(self.store, TEST_STEAM, self.out)
        before = dict(self.store.objs)
        plan = uc.cleanup(self.store, TEST_STEAM, False, self.out)
        self.assertEqual(self.store.objs, before)
        self.assertEqual(self.store.deleted, [])
        self.assertEqual(len(plan["keys"]), 2)
        self.assertTrue(any(l.startswith("WOULD DELETE") for l in self.lines))

    def test_cleanup_deletes_only_the_test_players_objects(self):
        self.put_other()
        up = "UPLOADIDUPLOAD01"
        for k in (f"raw/{TEST_STEAM}/20260101T000000Z-{up}.ndjson.gz", f"users/{uc.TEST_SLUG}.json.gz",
                  f"users/{uc.TEST_SLUG}/2026-12.json.gz", f"ids/{TEST_STEAM}.json.gz", f"users/_uploads/{up}.json.gz"):
            self.store.objs[k] = b"x"
        self.store.objs[f"ids/{TEST_STEAM}.json.gz"] = self.h._pack({"slug": uc.TEST_SLUG})
        others = {k: v for k, v in self.store.objs.items() if k not in self.store.list(f"raw/{TEST_STEAM}/")
                  and TEST_STEAM not in k and uc.TEST_SLUG not in k and up not in k and k != self.h.INDEX_KEY}
        uc.cleanup(self.store, TEST_STEAM, True, self.out)
        self.assertEqual(sorted(self.store.deleted), sorted([
            f"ids/{TEST_STEAM}.json.gz", f"raw/{TEST_STEAM}/20260101T000000Z-{up}.ndjson.gz",
            f"users/_uploads/{up}.json.gz", f"users/{uc.TEST_SLUG}.json.gz", f"users/{uc.TEST_SLUG}/2026-12.json.gz"]))
        for k, v in others.items():
            self.assertEqual(self.store.objs[k], v)
        self.assertEqual([p["slug"] for p in self.h._unpack(self.store.objs[self.h.INDEX_KEY])["players"]], ["bob"])

    def test_cleanup_puts_an_empty_player_back(self):
        uc.seed(self.store, TEST_STEAM, self.out)
        empty = self.h._unpack(self.store.objs[f"users/{uc.TEST_SLUG}.json.gz"])
        self.store.objs[f"users/{uc.TEST_SLUG}.json.gz"] = b"has-runs"
        self.store.objs[f"users/{uc.TEST_SLUG}/2026-12.json.gz"] = b"x"
        uc.cleanup(self.store, TEST_STEAM, True, self.out)
        self.assertEqual(self.h._unpack(self.store.objs[f"users/{uc.TEST_SLUG}.json.gz"]), empty)
        self.assertEqual(sorted(self.store.objs), [f"ids/{TEST_STEAM}.json.gz", f"users/{uc.TEST_SLUG}.json.gz"])

    def test_in_scope_refuses_other_keys(self):
        ok = lambda k: uc.in_scope(self.h, k, TEST_STEAM, uc.TEST_SLUG, ["UPLOADIDUPLOAD01"])
        for k in (f"ids/{OTHER}.json.gz", "users/bob.json.gz", "users/_index.json.gz", f"raw/{OTHER}/x",
                  "users/_uploads/OTHERUPLOADID001.json.gz", "users/uploadchecktest2.json.gz", "stats/total.json.gz",
                  f"users/{uc.TEST_SLUG}.json.gz.bak", "ids/"):
            self.assertFalse(ok(k), k)
        for k in (f"ids/{TEST_STEAM}.json.gz", f"users/{uc.TEST_SLUG}.json.gz", "users/_uploads/UPLOADIDUPLOAD01.json.gz",
                  f"raw/{TEST_STEAM}/a.ndjson.gz", f"users/{uc.TEST_SLUG}/2026-12.json.gz"):
            self.assertTrue(ok(k), k)

    def test_cleanup_refuses_a_wrong_slug_or_id(self):
        with self.assertRaises(uc.Refused):
            uc.check_ids(TEST_STEAM, "bob")
        with self.assertRaises(uc.Refused):
            uc.cleanup_plan(self.store, "123", self.h)

    def test_real_range_id_is_refused_everywhere(self):
        real = str(uc.FIRST_REAL_ID)
        for sid in (real, "76561198000000001"):
            with self.assertRaises(uc.Refused):
                uc.check_ids(sid, uc.TEST_SLUG)
            with self.assertRaises(uc.Refused):
                uc.seed(self.store, sid, self.out)
            with self.assertRaises(uc.Refused):
                uc.cleanup_plan(self.store, sid, self.h)
            cfg = Path(tempfile.mkdtemp()) / "c.json"
            cfg.write_text(json.dumps({"gammaUploadCheckSteamId": sid, "gammaSessionSecret": SECRET}))
            with self.assertRaises(uc.NotProven):
                uc.load_config(cfg)
            lines = []
            site = FakeSite()
            self.assertEqual(uc.main(["--expect-commit", COMMIT, "--config", str(cfg)], transport=site, out=lines.append), 2)
            self.assertEqual(site.calls, [])
            for args in (["--seed"], ["--cleanup"], ["--cleanup", "--yes"]):
                self.assertEqual(uc.main([*args, "--config", str(cfg)], out=lines.append, store=self.store), 2)
            self.assertNotIn(sid, "\n".join(lines))
        self.assertEqual((self.store.writes, self.store.deleted), ([], []))
        below = str(uc.FIRST_REAL_ID - 1)
        uc.check_ids(below, uc.TEST_SLUG)

    def test_cleanup_refuses_a_record_naming_another_slug(self):
        self.put_other()
        self.store.objs[f"ids/{TEST_STEAM}.json.gz"] = self.h._pack({"slug": "bob"})
        self.store.objs[f"raw/{TEST_STEAM}/20260101T000000Z-AAAAAAAAAAAAAAAB.ndjson.gz"] = b"x"
        for yes in (False, True):
            with self.assertRaises(uc.Refused):
                uc.cleanup(self.store, TEST_STEAM, yes, self.out)
        self.assertEqual(self.store.deleted, [])

    def test_cleanup_refuses_an_unreadable_record(self):
        for bad in (b"not gzip", self.h._pack(["no", "slug"]), self.h._pack({})):
            self.store.objs[f"ids/{TEST_STEAM}.json.gz"] = bad
            with self.assertRaises(uc.Refused):
                uc.cleanup(self.store, TEST_STEAM, True, self.out)
        self.assertEqual(self.store.deleted, [])

    def test_cleanup_works_with_a_missing_record(self):
        up = "UPLOADIDUPLOAD01"
        self.store.objs[f"raw/{TEST_STEAM}/20260101T000000Z-{up}.ndjson.gz"] = b"x"
        self.store.objs[f"users/{uc.TEST_SLUG}.json.gz"] = b"x"
        uc.cleanup(self.store, TEST_STEAM, True, self.out)
        self.assertEqual(len(self.store.deleted), 2)

    def test_main_seed_and_cleanup_use_the_given_store_and_need_no_http(self):
        cfg = Path(tempfile.mkdtemp()) / "c.json"
        cfg.write_text(json.dumps({"gammaUploadCheckSteamId": TEST_STEAM, "gammaSessionSecret": SECRET}))
        lines = []
        self.assertEqual(uc.main(["--seed", "--config", str(cfg)], out=lines.append, store=self.store), 0)
        self.assertIn(f"ids/{TEST_STEAM}.json.gz", self.store.objs)
        self.assertEqual(uc.main(["--cleanup", "--config", str(cfg)], out=lines.append, store=self.store), 0)
        self.assertIn(f"ids/{TEST_STEAM}.json.gz", self.store.objs)  # dry run
        self.assertIn("then puts the empty test player back", "\n".join(lines))
        self.assertEqual(uc.main(["--cleanup", "--yes", "--config", str(cfg)], out=lines.append, store=self.store), 0)
        self.assertIn(f"ids/{TEST_STEAM}.json.gz", self.store.objs)  # put back
        del lines[:]
        both = ["--cleanup", "--remove-player", "--config", str(cfg)]
        self.assertEqual(uc.main(both, out=lines.append, store=self.store), 0)
        self.assertIn("leaves no test player", "\n".join(lines))
        self.assertEqual(uc.main([*both, "--yes"], out=lines.append, store=self.store), 0)
        self.assertEqual(self.store.objs, {})
        self.assertEqual(uc.main(["--remove-player", "--config", str(cfg)], out=lines.append, store=self.store), 2)
        self.assertEqual(uc.main(["--seed", "--remove-player", "--config", str(cfg)], out=lines.append,
                                 store=self.store), 2)
        self.assertEqual(self.store.objs, {})
        self.assertEqual(uc.main(["--yes", "--config", str(cfg)], out=lines.append, store=self.store), 2)


if __name__ == "__main__":
    unittest.main()