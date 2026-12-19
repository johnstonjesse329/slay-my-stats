"""The upload page's stall report: POST /auth/upload-report, its log line and the digest's "Upload stalls" row.

    infra\\.venv\\Scripts\\python.exe -m unittest infra.tests.test_upload_stall_report

No AWS: the handler is run with the store and boto3 made to fail loudly, the log client is a fake.
"""
import base64
import contextlib
import io
import json
import os
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path[:0] = [str(HERE), str(ROOT), str(ROOT / "infra" / "lambda" / "ingest")]
import handler  # noqa: E402
import health  # noqa: E402
import session  # noqa: E402

SID = "76561198000000001"
ORIGIN = "https://slay-my-stats.test"
NOW = 1_800_000_000.0


def site_refusal_matches(obj) -> bool:
    """The prod SiteUploadRefusals filter: via = "site", status >= 400, not cooldown/conflict."""
    return (obj.get("via") == "site" and isinstance(obj.get("status"), (int, float)) and obj["status"] >= 400
            and obj.get("code") not in ("cooldown", "conflict"))


def mod_refusal_matches(obj) -> bool:
    """The prod ModRefusals filter: via = "mod" and (401, 403, >= 500, or 429 that is not a cooldown)."""
    s = obj.get("status")
    return (obj.get("via") == "mod" and isinstance(s, (int, float))
            and (s in (401, 403) or s >= 500 or (s == 429 and obj.get("code") != "cooldown")))


def event(body, base64_body=False, path="/auth/upload-report"):
    raw = body if isinstance(body, str) else json.dumps(body)
    if base64_body:
        raw = base64.b64encode(raw.encode()).decode()
    return {"rawPath": path, "body": raw, "isBase64Encoded": base64_body}


class Handler(unittest.TestCase):
    def setUp(self):
        handler._stall_seen.clear()
        self.addCleanup(handler._stall_seen.clear)
        for target in ("_get_store", "S3Store"):
            p = patch.object(handler, target, side_effect=AssertionError("the stall report touched the store"))
            p.start()
            self.addCleanup(p.stop)
        p = patch("boto3.client", side_effect=AssertionError("the stall report touched AWS"))
        p.start()
        self.addCleanup(p.stop)
        self.outputs = []

    def call(self, ev, steam=SID):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            resp = handler._site_stall_report(ev, steam)
        lines = [l for l in out.getvalue().splitlines() if l.strip()]
        self.outputs.append((resp, lines))
        return resp["statusCode"], lines

    def test_each_reason_logs_exactly_one_line(self):
        for reason in ("no_files", "send_failed", "no_answer", "unreachable"):
            handler._stall_seen.clear()
            status, lines = self.call(event({"reason": reason}))
            self.assertEqual(status, 204)
            self.assertEqual(lines, [json.dumps({"upload_stall": reason})])
            self.assertNotIn(SID, lines[0])

    def test_base64_body_is_read(self):
        self.assertEqual(self.call(event({"reason": "no_files"}, base64_body=True))[0], 204)

    def test_rejected_bodies_log_nothing(self):
        big = {"reason": "no_files", "pad": "x" * 300}
        bad = [event({"reason": "size_limit"}), event({"reason": 1}), event({"reason": ["no_files"]}),
               event({"other": "no_files"}), event([1]), event("not json"), event(""), event(big),
               event(big, base64_body=True), event({"reason": "no_files"}) | {"body": None},
               event({"reason": "no_files"}) | {"body": "!!!", "isBase64Encoded": True},
               event({"reason": "x" * 5000}, base64_body=True)]
        for ev in bad:
            status, lines = self.call(ev)
            self.assertEqual((status, lines), (400, []), ev)

    def test_exactly_256_bytes_is_allowed_and_257_is_not(self):
        pad = 256 - len(json.dumps({"reason": "no_files", "p": ""}))
        ok = json.dumps({"reason": "no_files", "p": "x" * pad})
        self.assertEqual(len(ok), 256)
        self.assertEqual(self.call(event(ok))[0], 204)
        self.assertEqual(self.call(event(ok.replace('"p": "', '"p": "x')))[0], 400)

    def test_rate_limit_is_5_per_10_minutes_per_steam_id(self):
        with patch.object(handler.time, "time", return_value=NOW):
            codes = [self.call(event({"reason": "no_files"}))[1] for _ in range(7)]
            self.assertEqual([len(c) for c in codes], [1] * 5 + [0, 0])
            self.assertEqual(self.outputs[-1][0]["statusCode"], 204)  # over the limit still answers 204
            self.assertEqual(len(self.call(event({"reason": "no_files"}), steam="76561198000000002")[1]), 1)
        with patch.object(handler.time, "time", return_value=NOW + 601):
            self.assertEqual(len(self.call(event({"reason": "no_files"}))[1]), 1)
            self.assertNotIn("76561198000000002", handler._stall_seen)  # pruned

    def test_no_output_matches_an_existing_filter_or_failure_scan(self):
        with patch.object(handler.time, "time", return_value=NOW):
            for reason in ("no_files", "send_failed", "no_answer", "unreachable", "bogus"):
                for steam in (SID, "76561198000000009"):
                    self.call(event({"reason": reason}), steam)
            self.call(event("nope"))
        seen = 0
        for resp, lines in self.outputs:
            for line in lines + [resp.get("body", "")]:
                if not line:
                    continue
                seen += 1
                self.assertEqual(health.failure_keys(line), [], line)
                try:
                    obj = json.loads(line)
                except ValueError:
                    continue
                self.assertFalse(site_refusal_matches(obj), line)
                self.assertFalse(mod_refusal_matches(obj), line)
                self.assertNotIn("via", obj)
                self.assertNotIn("status", obj)
        self.assertGreater(seen, 3)

    def test_filters_do_match_real_refusals(self):  # the evaluators above are not vacuous
        self.assertTrue(site_refusal_matches({"via": "site", "status": 429, "code": "rate_limited"}))
        self.assertFalse(site_refusal_matches({"via": "site", "status": 200}))
        self.assertTrue(mod_refusal_matches({"via": "mod", "status": 401}))
        self.assertEqual(health.failure_keys('{"x_failed": 1}'), ["x_failed"])


class Routing(unittest.TestCase):
    def setUp(self):
        env = patch.dict(os.environ, {"SITE_ORIGIN": ORIGIN, "SESSION_SECRET": "k" * 64})
        env.start()
        self.addCleanup(env.stop)
        for name in ("GAMMA_ORIGIN", "ALLOWED_STEAM_IDS"):
            os.environ.pop(name, None)
        self.cookie = session.session_cookie(SID).split(";", 1)[0]
        self.calls = []

    def ev(self, path, method="POST", cookies=True, origin=ORIGIN):
        return {"rawPath": path, "rawQueryString": "", "cookies": [self.cookie] if cookies else [],
                "headers": {"origin": origin} if origin else {}, "requestContext": {"http": {"method": method}}}

    def handle(self, ev, **kw):
        def spy(name):
            return lambda e, steam: (self.calls.append((name, steam)) or {"statusCode": 204, "body": ""})
        return session.handle(ev, upload=spy("upload"), report=spy("report"), **kw)["statusCode"]

    def test_order_method_then_session_then_origin_then_report(self):
        path = "/auth/upload-report"
        self.assertEqual(self.handle(self.ev(path, method="GET", cookies=False, origin=None)), 405)
        self.assertEqual(self.handle(self.ev(path, cookies=False, origin=None)), 401)
        self.assertEqual(self.handle(self.ev(path, origin="https://evil.test")), 403)
        self.assertEqual(self.handle(self.ev(path, origin=None)), 403)
        self.assertEqual(self.calls, [])
        self.assertEqual(self.handle(self.ev(path)), 204)
        self.assertEqual(self.calls, [("report", SID)])

    def test_without_a_report_callable_the_path_is_not_served(self):
        self.assertEqual(session.handle(self.ev("/auth/upload-report", method="GET"))["statusCode"], 404)
        self.assertEqual(session.handle(self.ev("/auth/upload-report"), upload=lambda e, s: {"statusCode": 200})["statusCode"], 405)
        self.assertEqual(self.calls, [])

    def test_auth_upload_is_unchanged(self):
        self.assertEqual(self.handle(self.ev("/auth/upload", method="GET")), 405)
        self.assertEqual(self.handle(self.ev("/auth/upload", cookies=False)), 401)
        self.assertEqual(self.handle(self.ev("/auth/upload", origin="https://evil.test")), 403)
        self.assertEqual(self.calls, [])
        self.assertEqual(self.handle(self.ev("/auth/upload")), 204)
        self.assertEqual(self.calls, [("upload", SID)])

    def test_lambda_handler_passes_the_report(self):
        seen = {}
        with patch.object(session, "handle", side_effect=lambda ev, **kw: seen.update(kw) or {"statusCode": 204}):
            handler.lambda_handler({"rawPath": "/auth/upload-report", "requestContext": {"http": {"method": "POST"}}}, None)
        self.assertIs(seen["upload"], handler._site_upload)
        self.assertIs(seen["report"], handler._site_stall_report)


class FakeLogs:
    def __init__(self, pages, error=None):
        self.pages, self.error, self.calls = pages, error, []

    def filter_log_events(self, **kw):
        self.calls.append(kw)
        if self.error:
            raise self.error
        i = int(kw.get("nextToken", 0))
        events = [{"message": m} for m in self.pages[i]]
        out = {"events": events}
        if i + 1 < len(self.pages):
            out["nextToken"] = str(i + 1)
        return out


def stall(reason):
    return json.dumps({"upload_stall": reason})


GROUPS = [("Ingest", "/ingest"), ("Mod", "/mod")]


class DigestRow(unittest.TestCase):
    def test_none(self):
        logs = FakeLogs([[]])
        self.assertEqual(health.upload_stall_rows(logs, GROUPS, NOW),
                         [{"label": "Upload stalls", "text": "none in the last 24 hours", "flag": False}])
        self.assertEqual(logs.calls[0]["logGroupName"], "/ingest")
        self.assertEqual(logs.calls[0]["filterPattern"], "{ $.upload_stall = * }")
        self.assertEqual(len(logs.calls), 1)

    def test_counts_by_reason_across_pages_including_empty_ones(self):
        logs = FakeLogs([[stall("no_files"), stall("send_failed")], [], [stall("no_files"), "junk", '{"upload_stall": 3}']])
        [r] = health.upload_stall_rows(logs, GROUPS, NOW)
        self.assertEqual(r["text"], "3 (no_files x2, send_failed x1)")
        self.assertFalse(r["flag"])
        self.assertEqual(len(logs.calls), 3)
        self.assertEqual([c.get("nextToken") for c in logs.calls], [None, "1", "2"])

    def test_error_gives_an_unflagged_row(self):
        [r] = health.upload_stall_rows(FakeLogs([], error=ValueError("x")), GROUPS, NOW)
        self.assertEqual((r["text"], r["flag"]), ("could not be read (ValueError)", False))

    def test_early_stop_says_partly_read_and_is_not_flagged(self):
        logs = FakeLogs([[stall("no_answer")]] * 5)
        [r] = health.upload_stall_rows(logs, GROUPS, NOW, pages=2)
        self.assertEqual((r["text"], r["flag"]), ("2 (no_answer x2) - partly read", False))
        ticks = iter([0, 0, 100, 100, 100])
        [r] = health.upload_stall_rows(FakeLogs([[stall("no_answer")]] * 5), GROUPS, NOW, budget_s=10, clock=lambda: next(ticks))
        self.assertIn("partly read", r["text"])
        self.assertFalse(r["flag"])

    def test_no_ingest_group_gives_no_row(self):
        self.assertEqual(health.upload_stall_rows(FakeLogs([[]]), [("Mod", "/mod")], NOW), [])

    def test_health_section_wires_it_in_after_quiet_failures(self):
        logs = FakeLogs([[stall("no_files")]])

        class Store:
            def get(self, key): return None
            def list_modified(self, key): return []
        with patch.dict(os.environ, {"HEALTH_LOG_GROUPS": "Ingest=/ingest"}, clear=False):
            os.environ.pop("S3_ACCESS_LOG_PREFIX", None)
            os.environ.pop("HEALTH_PICKS_FRESHNESS", None)
            out = handler.health_section(Store(), NOW, "2026-12-18", {}, logs_client=logs)
        labels = [r["label"] for r in out["rows"]]
        self.assertEqual(labels[:2], ["Failed quietly", "Upload stalls"])
        self.assertEqual(out["rows"][1]["text"], "1 (no_files x1)")
        self.assertEqual(out["flagged"], 0 + sum(r["flag"] for r in out["rows"]))


class Stack(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from test_secrets_not_in_lambda_env import synth_templates
        cls.templates = synth_templates()

    def paths(self, label):
        for r in self.templates[label]["Resources"].values():
            if r["Type"] == "AWS::CloudFront::Distribution":
                cfg = r["Properties"]["DistributionConfig"]
                domains = {o["Id"]: json.dumps(o["DomainName"], sort_keys=True) for o in cfg["Origins"]}
                behaviors = [{"PathPattern": b["PathPattern"], "TargetOriginId": domains[b["TargetOriginId"]]}
                             for b in cfg.get("CacheBehaviors", [])]
                return [b["PathPattern"] for b in behaviors], behaviors
        self.fail("no distribution")

    def test_gamma_routes_the_report_to_ingest_before_auth_star(self):
        paths, behaviors = self.paths("gamma")
        self.assertIn("auth/upload-report", paths)
        self.assertLess(paths.index("auth/upload-report"), paths.index("auth/*"))
        by = {b["PathPattern"]: b["TargetOriginId"] for b in behaviors}
        self.assertEqual(by["auth/upload-report"], by["auth/upload"])
        self.assertNotEqual(by["auth/upload-report"], by["auth/*"])

    def test_prod_has_no_extra_behavior_and_one_auth_star(self):
        paths, _ = self.paths("prod")
        self.assertNotIn("auth/upload-report", paths)
        self.assertEqual(paths.count("auth/*"), 1)
        self.assertNotIn("upload-report", json.dumps(self.templates["prod"]))


if __name__ == "__main__":
    unittest.main()
