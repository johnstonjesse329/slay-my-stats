"""tools/prod_check.py: the fixed list of prod health checks, run offline against faked AWS, HTTP and git.

    infra\\.venv\\Scripts\\python.exe tools/test_prod_check.py

No network, no AWS, no git fetch, no Task Scheduler: every outside read is a function on Ctx, replaced here.
"""
import datetime as dt
import json
import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import prod_check as pc  # noqa: E402

NOW = dt.datetime(2026, 12, 20, 12, 0, tzinfo=dt.timezone.utc)
SINCE = NOW - dt.timedelta(hours=24)
SHA_MAIN, SHA_GAMMA = "a" * 40, "b" * 40
P, G = pc.PROD_PREFIX, pc.GAMMA_PREFIX
PROD_TOPIC = P + "AlertTopic2720D535-x"
PROD_FN, GAMMA_FN = P + "IngestFunction-1", G + "IngestFunction-2"
GROUPS = [P + "IngestLogGroup-1", P + "ModIngestLogGroup-1", P + "ProcessLogGroup-1", G + "IngestLogGroup-2"]
EDGE = ["slay-my-stats-edge-Prod5xx", "slay-my-stats-edge-ProdRequestSpike"]


class Fake:
    """A canned aws CLI: `data` overrides pieces of the all-quiet default."""

    def __init__(self, **over):
        self.alarm_state = over.get("alarm_state", "OK")
        self.history = over.get("history", [])
        self.metrics = over.get("metrics", {})     # (metric, dimension value) -> sum
        self.events = over.get("events", {})       # (group, pattern) -> [message or (ts, message)]
        self.calls = []

    def __call__(self, region, *args):
        self.calls.append((region, args))
        a = list(args)
        if a[:2] == ["cloudwatch", "describe-alarms"]:
            names = a[a.index("--alarm-names") + 1:] if "--alarm-names" in a else [P + "LambdaErrorsAlarm-1", P + "ModRefusalsAlarm-1"]
            return {"MetricAlarms": [{"AlarmName": n, "StateValue": self.alarm_state} for n in names]}
        if a[:2] == ["cloudwatch", "describe-alarm-history"]:
            kind = a[a.index("--history-item-type") + 1]
            return {"AlarmHistoryItems": [i for i in self.history if i["HistoryItemType"] == kind and region == pc.REGION]}
        if a[:2] == ["sns", "list-topics"]:
            return {"Topics": [{"TopicArn": "arn:aws:sns:us-west-2:1:" + PROD_TOPIC},
                               {"TopicArn": "arn:aws:sns:us-west-2:1:" + G + "AlertTopic2720D535-y"}]}
        if a[:2] == ["cloudwatch", "get-metric-statistics"]:
            metric = a[a.index("--metric-name") + 1]
            dim = a[a.index("--dimensions") + 1].split("Value=")[1] if "--dimensions" in a else ""
            total = self.metrics.get((metric, dim), 0)
            return {"Datapoints": [{"Sum": total}] if total else []}
        if a[:2] == ["lambda", "list-functions"]:
            return {"Functions": [{"FunctionName": n} for n in (PROD_FN, GAMMA_FN, "unrelated-fn")]}
        if a[:2] == ["logs", "describe-log-groups"]:
            return {"logGroups": [{"logGroupName": g} for g in GROUPS]}
        if a[:2] == ["logs", "filter-log-events"]:
            group, pattern = a[a.index("--log-group-name") + 1], a[a.index("--filter-pattern") + 1]
            out = []
            for i, m in enumerate(self.events.get((group, pattern), [])):
                ts, msg = m if isinstance(m, tuple) else (1_000_000 + i, m)
                out.append({"timestamp": ts, "message": msg})
            return {"events": out}
        raise AssertionError(f"unexpected aws call {args}")


def history_item(kind, summary, name=P + "LambdaErrorsAlarm-1", new_state=None):
    item = {"AlarmName": name, "Timestamp": "2026-12-20T05:00:00+00:00", "HistoryItemType": kind, "HistorySummary": summary}
    if new_state:
        item["HistoryData"] = json.dumps({"newState": {"stateValue": new_state}})
    return item


def make_ctx(fake=None, **kw):
    ctx = pc.Ctx(since=SINCE, now=NOW)
    ctx.aws = fake or Fake()
    ctx.git_tip = lambda branch: SHA_MAIN if branch == "main" else SHA_GAMMA
    ctx.served_stamp = lambda stage: {"commit": SHA_MAIN if stage == "prod" else SHA_GAMMA}
    ctx.site_problems = lambda base, path: []
    ctx.gate_problems = lambda host: []
    ctx.task_info = lambda: {"last": (NOW - dt.timedelta(minutes=30)).isoformat(), "result": 0, "state": "Ready"}
    for k, v in kw.items():
        setattr(ctx, k, v)
    return ctx


def run_one(number, ctx):
    fn = next(f for n, _, f in pc.CHECKS if n == number)
    return fn(ctx)


class AllPass(unittest.TestCase):
    def test_every_check_passes_when_quiet(self):
        report = pc.run_checks(make_ctx())
        self.assertEqual([r["status"] for r in report["checks"]], ["PASS"] * 10, report["checks"])
        self.assertTrue(report["ok"])
        self.assertEqual((report["ran"], report["expected"]), (10, 10))
        self.assertIn("ran 10 of 10 checks", pc.render(report))


class OneFailPerCheck(unittest.TestCase):
    def status(self, number, ctx):
        s, evidence = run_one(number, ctx)
        self.assertTrue(evidence)
        return s

    def test_1_versions_differ(self):
        ctx = make_ctx(served_stamp=lambda stage: {"commit": "c" * 40})
        s, ev = run_one(1, ctx)
        self.assertEqual(s, "FAIL")
        self.assertIn("origin/main", ev)
        self.assertIn("cccccc", ev)

    def test_1_gamma_unreadable_is_skip_with_reason(self):
        def stamp(stage):
            if stage == "gamma":
                raise RuntimeError("needs cookie")
            return {"commit": SHA_MAIN}
        s, ev = run_one(1, make_ctx(served_stamp=stamp))
        self.assertEqual(s, "SKIP")
        self.assertIn("gamma", ev)

    def test_2_site_broken(self):
        ctx = make_ctx(site_problems=lambda base, path: ["HTTP 500"] if path == "/u/smoke" else [])
        self.assertEqual(self.status(2, ctx), "FAIL")

    def test_2_gamma_redirect_issue_is_only_a_note(self):
        ctx = make_ctx(gate_problems=lambda host: ["gamma did not require sign-in"])
        self.assertEqual(self.status(2, ctx), "PASS")

    def test_3_alarm_not_ok(self):
        self.assertEqual(self.status(3, make_ctx(Fake(alarm_state="ALARM"))), "FAIL")

    def test_3_missing_edge_alarm(self):
        class NoEdge(Fake):
            def __call__(self, region, *args):
                if region == pc.EDGE_REGION and args[1] == "describe-alarms":
                    return {"MetricAlarms": []}
                return super().__call__(region, *args)
        s, ev = run_one(3, make_ctx(NoEdge()))
        self.assertEqual(s, "FAIL")
        self.assertIn("MISSING", ev)

    def test_4_alarm_transition(self):
        fake = Fake(history=[history_item("StateUpdate", "Alarm updated from OK to ALARM", new_state="ALARM")])
        s, ev = run_one(4, make_ctx(fake))
        self.assertEqual(s, "FAIL")
        self.assertIn("LambdaErrorsAlarm", ev)
        self.assertIn("2026-12-20 05:00:00Z", ev)

    def test_4_failed_action(self):
        fake = Fake(history=[history_item("Action", "Failed to execute action arn:aws:sns:us-west-2:1:T")])
        self.assertEqual(self.status(4, make_ctx(fake)), "FAIL")

    def test_4_return_to_ok_is_not_a_failure(self):
        fake = Fake(history=[history_item("StateUpdate", "Alarm updated from ALARM to OK", new_state="OK")])
        self.assertEqual(self.status(4, make_ctx(fake)), "PASS")

    def test_5_failed_notifications(self):
        fake = Fake(metrics={("NumberOfNotificationsFailed", PROD_TOPIC): 2})
        self.assertEqual(self.status(5, make_ctx(fake)), "FAIL")

    def test_5_published_without_history(self):
        fake = Fake(metrics={("NumberOfMessagesPublished", PROD_TOPIC): 1})
        s, ev = run_one(5, make_ctx(fake))
        self.assertEqual(s, "FAIL")
        self.assertIn("no matching alarm history", ev)

    def test_5_history_without_published(self):
        fake = Fake(history=[history_item("Action", f"Successfully executed action arn:aws:sns:us-west-2:1:{PROD_TOPIC}")])
        s, ev = run_one(5, make_ctx(fake))
        self.assertEqual(s, "FAIL")
        self.assertIn("published none", ev)

    def test_5_matching_publish_and_history_pass(self):
        fake = Fake(metrics={("NumberOfMessagesPublished", PROD_TOPIC): 1},
                    history=[history_item("StateUpdate", "x", new_state="ALARM"),
                             history_item("Action", f"Successfully executed action arn:aws:sns:us-west-2:1:{PROD_TOPIC}")])
        self.assertEqual(self.status(5, make_ctx(fake)), "PASS")

    def test_6_prod_error_fails_gamma_error_only_notes(self):
        self.assertEqual(self.status(6, make_ctx(Fake(metrics={("Errors", PROD_FN): 1}))), "FAIL")
        s, ev = run_one(6, make_ctx(Fake(metrics={("Errors", GAMMA_FN): 4})))
        self.assertEqual(s, "PASS")
        self.assertIn("gamma errors: 4", ev)

    def test_6_prod_throttle_fails(self):
        self.assertEqual(self.status(6, make_ctx(Fake(metrics={("Throttles", PROD_FN): 1}))), "FAIL")

    def test_7_prod_traceback_fails_gamma_notes_and_invariant_is_info(self):
        pat = pc.ERROR_PATTERN
        fake = Fake(events={(GROUPS[0], pat): ["Traceback (most recent call last)"],
                            (GROUPS[3], pat): ["Task timed out"],
                            (GROUPS[2], pc.INVARIANT_PATTERN): ["[ERROR]\trun.help invariant broken"] * 3})
        s, ev = run_one(7, make_ctx(fake))
        self.assertEqual(s, "FAIL")
        self.assertIn("IngestLogGroup", ev)
        quiet = Fake(events={(GROUPS[3], pat): ["Task timed out"], (GROUPS[2], pc.INVARIANT_PATTERN): ["x"] * 3})
        s, ev = run_one(7, make_ctx(quiet))
        self.assertEqual(s, "PASS")
        self.assertIn("invariant lines (prod Process): 3", ev)
        self.assertIn("gamma matches: 1", ev)

    def test_8_stalls_are_info(self):
        fake = Fake(events={(GROUPS[0], pc.STALL_PATTERN): ['{"upload_stall": "hung"}', '{"upload_stall": "hung"}']})
        s, ev = run_one(8, make_ctx(fake))
        self.assertEqual(s, "PASS")
        self.assertIn("2 upload_stall", ev)

    def lines(self, via, statuses):
        return [json.dumps({"via": via, **s}) for s in statuses]

    def test_9_server_side_failure_fails(self):
        fake = Fake(events={(GROUPS[1], pc.REQUEST_PATTERN): self.lines("mod", [{"status": 200}, {"status": 502}])})
        s, ev = run_one(9, make_ctx(fake))
        self.assertEqual(s, "FAIL")
        self.assertIn("server-side", ev)

    def test_9_refusals_over_threshold_fail(self):
        msgs = self.lines("mod", [{"status": 401}] * 10)
        fake = Fake(events={(GROUPS[1], pc.REQUEST_PATTERN): [(1_000_000 + i, m) for i, m in enumerate(msgs)]})
        s, ev = run_one(9, make_ctx(fake))
        self.assertEqual(s, "FAIL")
        self.assertIn("alarm threshold", ev)

    def test_9_site_refusals_over_threshold_fail(self):
        msgs = self.lines("site", [{"status": 400, "code": "bad"}] * 2)
        fake = Fake(events={(GROUPS[0], pc.REQUEST_PATTERN): msgs})
        self.assertEqual(self.status(9, make_ctx(fake)), "FAIL")

    def test_9_few_refusals_and_cooldowns_pass(self):
        msgs = self.lines("mod", [{"status": 200}, {"status": 401}, {"status": 429, "code": "cooldown"}])
        fake = Fake(events={(GROUPS[1], pc.REQUEST_PATTERN): msgs})
        s, ev = run_one(9, make_ctx(fake))
        self.assertEqual(s, "PASS")
        self.assertIn("1 accepted, 1 refused", ev)

    def test_10_watch_old_or_failed(self):
        old = make_ctx(task_info=lambda: {"last": (NOW - dt.timedelta(hours=3)).isoformat(), "result": 0})
        self.assertEqual(self.status(10, old), "FAIL")
        failed = make_ctx(task_info=lambda: {"last": NOW.isoformat(), "result": 1})
        self.assertEqual(self.status(10, failed), "FAIL")

    def test_10_task_missing_is_skip_with_reason(self):
        def missing():
            raise LookupError("no such task")
        s, ev = run_one(10, make_ctx(task_info=missing))
        self.assertEqual(s, "SKIP")
        self.assertIn("not found", ev)


class Harness(unittest.TestCase):
    def test_exception_is_a_fail_for_that_check_only(self):
        def boom(ctx):
            raise ValueError("kaput")
        checks = [(1, "a", lambda c: ("PASS", "ok")), (2, "b", boom)]
        report = pc.run_checks(make_ctx(), checks=checks, expected=2)
        self.assertEqual([r["status"] for r in report["checks"]], ["PASS", "FAIL"])
        self.assertIn("ValueError", report["checks"][1]["evidence"])
        self.assertFalse(report["ok"])

    def test_dropped_check_fails_the_run(self):
        checks = [(n, name, fn) for n, name, fn in pc.CHECKS if n != 4]
        report = pc.run_checks(make_ctx(), checks=checks)
        self.assertTrue(report["dropped"])
        self.assertFalse(report["ok"])
        self.assertIn("ran 9 of 10", pc.render(report))

    def test_registry_is_the_fixed_ten(self):
        self.assertEqual([n for n, _, _ in pc.CHECKS], list(range(1, pc.EXPECTED_CHECKS + 1)))
        self.assertEqual(pc.EXPECTED_CHECKS, 10)

    def test_skip_does_not_fail_the_run(self):
        report = pc.run_checks(make_ctx(), checks=[(1, "a", lambda c: ("SKIP", "why"))], expected=1)
        self.assertTrue(report["ok"])

    def test_since_forms(self):
        self.assertEqual(pc.parse_since("90m", NOW), NOW - dt.timedelta(minutes=90))
        self.assertEqual(pc.parse_since("2d", NOW), NOW - dt.timedelta(days=2))
        self.assertEqual(pc.parse_since("2026-12-19T00:00:00Z", NOW), dt.datetime(2026, 12, 19, tzinfo=dt.timezone.utc))

    def test_stage_names(self):
        self.assertEqual(pc.stage_of(G + "x"), "gamma")
        self.assertEqual(pc.stage_of(P + "x"), "prod")
        self.assertEqual(pc.stage_of("other"), "other")

    def test_stack_constants_are_read_from_source(self):
        self.assertEqual(pc.stack_alarm_thresholds(), {"mod": (10, 15), "site": (2, 60)})
        edge = pc.module_constants(pc.EDGE_FILE, "EDGE_ALARM_PREFIX", "EDGE_ALARMS")
        self.assertEqual(edge["EDGE_ALARMS"], ("Prod5xx", "ProdRequestSpike"))


if __name__ == "__main__":
    unittest.main()
