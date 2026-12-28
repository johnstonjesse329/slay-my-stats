"""tools/prod_check.py: the fixed list of prod health checks, run offline against faked AWS, HTTP and git.

    infra\\.venv\\Scripts\\python.exe tools/test_prod_check.py

No network, no AWS, no git fetch, no Task Scheduler: every outside read is a function on Ctx, replaced here.
"""
import contextlib
import datetime as dt
import io
import json
import os
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import prod_check as pc  # noqa: E402

NOW = dt.datetime(2026, 12, 20, 12, 0, tzinfo=dt.timezone.utc)
SINCE = NOW - dt.timedelta(hours=24)
SHA_MAIN, SHA_GAMMA = "a" * 40, "b" * 40
P, G = pc.PROD_PREFIX, pc.GAMMA_PREFIX
PROD_TOPIC = P + "AlertTopic2720D535-x"
PROD_FN, GAMMA_FN = P + "IngestFunction-1", G + "IngestFunction-2"
GROUPS = [P + "IngestLogGroup131E2484-a1", P + "ModIngestLogGroup2615CD2B-b2", P + "ProcessLogGroup7A881554-c3",
          G + "IngestLogGroup131E2484-d4", P + "ProcessFailureLogGroupD4C92C47-e5",
          "/aws/lambda/" + P + "LogRetentionaae0aa3c5b4d4f87b02d8-drJLZweAJRsf"]
HELPER = GROUPS[-1]
WEST = pc.expected_alarms()["west"]
EDGE = pc.expected_alarms()["edge"]
WEST_NAMES = [f"{P}{n}Alarm{'0123ABCD'}-xyz123" for n in WEST]
LAMBDA_ALARM = WEST_NAMES[WEST.index("LambdaErrors")]


class Fake:
    """A canned AWS seam (pc.aws_call's shape): `data` overrides pieces of the all-quiet default."""

    def __init__(self, **over):
        self.alarm_state = over.get("alarm_state", "OK")
        self.history = over.get("history", [])
        self.metrics = over.get("metrics", {})     # (metric, dimension value) -> sum
        self.events = over.get("events", {})       # (group, pattern) -> [message or (ts, message)]
        self.retention = over.get("retention", {})  # group -> retentionInDays (absent = never expires)
        self.calls = []

    def __call__(self, region, service, op, **kw):
        self.calls.append((region, service, op, kw))
        if op == "describe_alarms":
            names = kw.get("AlarmNames") or WEST_NAMES + [G + "GammaOnlyAlarm0123ABCD-q"]
            return {"MetricAlarms": [{"AlarmName": n, "StateValue": self.alarm_state, "ActionsEnabled": True}
                                     for n in names]}
        if op == "describe_alarm_history":
            return {"AlarmHistoryItems": [i for i in self.history
                                          if i["HistoryItemType"] == kw["HistoryItemType"] and region == pc.REGION]}
        if op == "list_topics":
            return {"Topics": [{"TopicArn": "arn:aws:sns:us-west-2:1:" + PROD_TOPIC},
                               {"TopicArn": "arn:aws:sns:us-west-2:1:" + G + "AlertTopic2720D535-y"}]}
        if op == "get_metric_data":
            results = []
            for q in kw["MetricDataQueries"]:
                metric = q["MetricStat"]["Metric"]
                dim = metric["Dimensions"][0]["Value"] if metric["Dimensions"] else ""
                total = self.metrics.get((metric["MetricName"], dim), 0)
                results.append({"Id": q["Id"], "Values": [total] if total else [], "StatusCode": "Complete"})
            return {"MetricDataResults": results, "Messages": []}
        if op == "list_functions":
            return {"Functions": [{"FunctionName": n} for n in (PROD_FN, GAMMA_FN, "unrelated-fn")]}
        if op == "describe_log_groups":
            return {"logGroups": [{"logGroupName": g, **({"retentionInDays": self.retention[g]} if g in self.retention else {})}
                                  for g in GROUPS]}
        if op == "filter_log_events":
            out = []
            for i, m in enumerate(self.events.get((kw["logGroupName"], kw["filterPattern"]), [])):
                ts, msg = m if isinstance(m, tuple) else (None, m)
                # A message without a time sits i ms before the window's end.
                at = pc.ms(NOW) - i if ts is None else ts
                if ts is not None and ts < pc.ms(SINCE):
                    at = pc.ms(SINCE) + ts
                if kw["startTime"] <= at <= kw["endTime"]:
                    out.append({"eventId": f"e{i}", "timestamp": at, "message": msg})
            return {"events": out}
        raise AssertionError(f"unexpected aws call {service} {op}")


def history_item(kind, summary, name=LAMBDA_ALARM, new_state=None):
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
    return fn(ctx)[:2]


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

    def test_1_prod_differs(self):
        ctx = make_ctx(served_stamp=lambda stage: {"commit": "c" * 40 if stage == "prod" else SHA_GAMMA})
        s, ev = run_one(1, ctx)
        self.assertEqual(s, "FAIL")
        self.assertIn("origin/main", ev)
        self.assertIn("cccccc", ev)

    def test_1_gamma_drift_alone_passes_with_note(self):
        ctx = make_ctx(served_stamp=lambda stage: {"commit": SHA_MAIN if stage == "prod" else "c" * 40})
        s, ev = run_one(1, ctx)
        self.assertEqual(s, "PASS")
        self.assertIn("gamma drift", ev)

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
            def __call__(self, region, service, op, **kw):
                if region == pc.EDGE_REGION and op == "describe_alarms":
                    return {"MetricAlarms": []}
                return super().__call__(region, service, op, **kw)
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


class RetentionTests(unittest.TestCase):
    LONG = dt.timedelta(days=14)

    def ctx(self, retention, window):
        return make_ctx(Fake(retention=retention), since=NOW - window)

    def judge(self, n, ctx):
        """One check through the runner, so a raise shows as the FAIL it becomes."""
        checks = [c for c in pc.CHECKS if c[0] == n]
        r = pc.run_checks(ctx, checks=checks, expected=1)["checks"][0]
        return r["status"], r["evidence"]

    def test_window_older_than_prod_retention_is_not_ok(self):
        for n in (7, 8, 9):
            ctx = self.ctx({g: 7 for g in GROUPS}, self.LONG)
            s, ev = self.judge(n, ctx)
            self.assertEqual(s, "FAIL", n)
            self.assertIn("retention of 7 days", ev)
            self.assertIn(P, ev)

    def test_default_window_passes_with_short_retention(self):
        for n in (7, 8, 9):
            self.assertEqual(self.judge(n, self.ctx({g: 7 for g in GROUPS}, dt.timedelta(hours=24)))[0], "PASS", n)

    def test_no_retention_passes_long_window(self):
        for n in (7, 8, 9):
            self.assertEqual(self.judge(n, self.ctx({}, self.LONG))[0], "PASS", n)

    def test_helper_group_at_one_day_is_scanned_for_its_day_only(self):
        ret = {g: 7 for g in GROUPS}
        ret[HELPER] = 1
        ctx = self.ctx(ret, dt.timedelta(hours=48))
        s, ev = self.judge(7, ctx)
        self.assertEqual(s, "PASS", ev)
        self.assertIn("LogRetention helper scanned for its last 1 day only", ev)
        starts = [c[3]["startTime"] for c in ctx.aws.calls
                  if c[2] == "filter_log_events" and c[3]["logGroupName"] == HELPER]
        self.assertEqual(min(starts), pc.ms(NOW - dt.timedelta(days=1)))

    def test_error_in_helper_readable_day_still_fails(self):
        ret = {g: 7 for g in GROUPS}
        ret[HELPER] = 1
        fake = Fake(retention=ret, events={(HELPER, pc.ERROR_PATTERN): ["boom"]})
        s, ev = self.judge(7, make_ctx(fake, since=NOW - dt.timedelta(hours=48)))
        self.assertEqual(s, "FAIL", ev)

    def test_other_prod_group_at_one_day_still_fails_48h(self):
        ret = {g: 7 for g in GROUPS}
        ret[HELPER] = 1
        ret[GROUPS[2]] = 1
        s, ev = self.judge(7, self.ctx(ret, dt.timedelta(hours=48)))
        self.assertEqual(s, "FAIL", ev)
        self.assertIn("ProcessLogGroup", ev)

    def test_gamma_retention_does_not_fail_prod_check(self):
        ctx = self.ctx({g: 7 for g in GROUPS if g.startswith(G)}, self.LONG)
        self.assertEqual(self.judge(7, ctx)[0], "PASS")


class RevisionTests(unittest.TestCase):
    def test_inventory_from_stack_source(self):
        self.assertEqual(WEST, ["DataBucketSize", "FeedbackReadThrottles", "FeedbackWriteThrottles", "LambdaErrors",
                                "LambdaThrottles", "ModRefusals", "ModRequests", "SiteUploadRefusals"])
        self.assertEqual(len(EDGE), 2)

    def test_3_missing_expected_alarm_fails(self):
        class Lacking(Fake):
            def __call__(self, region, service, op, **kw):
                out = super().__call__(region, service, op, **kw)
                if op == "describe_alarms" and region == pc.REGION:
                    out["MetricAlarms"] = [a for a in out["MetricAlarms"] if "ModRequests" not in a["AlarmName"]]
                return out
        s, ev = run_one(3, make_ctx(Lacking()))
        self.assertEqual(s, "FAIL")
        self.assertIn("ModRequests=MISSING", ev)

    def test_3_actions_disabled_fails(self):
        class Disabled(Fake):
            def __call__(self, region, service, op, **kw):
                out = super().__call__(region, service, op, **kw)
                if op == "describe_alarms":
                    for a in out["MetricAlarms"]:
                        a["ActionsEnabled"] = False
                return out
        s, ev = run_one(3, make_ctx(Disabled()))
        self.assertEqual(s, "FAIL")
        self.assertIn("DISABLED", ev)

    def test_3_gamma_alarm_in_alarm_is_ignored_and_history_restricted(self):
        fake = Fake(history=[history_item("StateUpdate", "x", name=G + "GammaOnlyAlarm0123ABCD-q", new_state="ALARM"),
                             history_item("StateUpdate", "y", name="somebody-elses-alarm", new_state="ALARM")])
        self.assertEqual(run_one(3, make_ctx(fake))[0], "PASS")
        self.assertEqual(run_one(4, make_ctx(fake))[0], "PASS")

    def test_truncation_fails_not_silent(self):
        class Big(Fake):
            def __call__(self, region, service, op, **kw):
                if op == "filter_log_events":
                    return {"events": [{"eventId": "e", "timestamp": 1, "message": "x"}] * pc.MAX_EVENTS}
                return super().__call__(region, service, op, **kw)
        for n in (7, 8, 9):
            with self.assertRaises(RuntimeError) as cm:
                run_one(n, make_ctx(Big()))
            self.assertIn("truncated at", str(cm.exception))
        report = pc.run_checks(make_ctx(Big()))
        self.assertIn("truncated at", report["checks"][6]["evidence"])
        self.assertEqual(report["checks"][6]["status"], "FAIL")

    def test_truncation_counts_the_total_across_pages(self):
        class Spread(Fake):
            def __call__(self, region, service, op, **kw):
                if op == "filter_log_events":
                    page = int(kw.get("nextToken", 0))
                    n = pc.MAX_EVENTS // 2 + 1
                    return {"events": [{"eventId": f"{page}-{i}", "timestamp": 1, "message": "x"} for i in range(n)],
                            **({} if page else {"nextToken": "1"})}
                return super().__call__(region, service, op, **kw)
        with self.assertRaisesRegex(RuntimeError, "truncated at"):
            run_one(8, make_ctx(Spread()))

    def test_metric_period_valid(self):
        for hours in (1, 24, 24 * 14, 24 * 20, 24 * 80):
            since = NOW - dt.timedelta(hours=hours)
            period = pc.metric_period(since, NOW)
            self.assertEqual(period % 60, 0)
            self.assertLessEqual(hours * 3600 / period, 1440)
            if hours >= 24 * 15:
                self.assertEqual(period % 3600, 0)

    def test_period_reaches_the_api(self):
        fake = Fake()
        run_one(6, make_ctx(fake))
        periods = [q["MetricStat"]["Period"] for c in fake.calls if c[2] == "get_metric_data"
                   for q in c[3]["MetricDataQueries"]]
        self.assertTrue(periods)
        self.assertTrue(all(p % 60 == 0 and 86400 / p <= 1440 for p in periods))

    def test_5_no_datapoints_is_explicit(self):
        s, ev = run_one(5, make_ctx(Fake()))
        self.assertIn("no datapoints", ev)

    def test_6_empty_errors_explicit_and_metric_included(self):
        s, ev = run_one(6, make_ctx(Fake()))
        self.assertEqual(s, "PASS")
        self.assertIn("no datapoints = zero", ev)
        self.assertIn("ProdLambdaErrors 0", ev)
        self.assertNotIn("gamma included", ev)

    def test_6_prod_errors_metric_fails(self):
        fake = Fake(metrics={("ProdLambdaErrors", ""): 2})
        s, ev = run_one(6, make_ctx(fake))
        self.assertEqual(s, "FAIL")
        self.assertIn("ProdLambdaErrors 2", ev)

    def test_group_boundary_exact(self):
        ctx = make_ctx()
        self.assertEqual(ctx.prod_group("IngestLogGroup"), GROUPS[0])
        self.assertEqual(ctx.prod_group("ModIngestLogGroup"), GROUPS[1])
        self.assertEqual(ctx.prod_group("ProcessLogGroup"), GROUPS[2])

    def test_group_zero_or_two_matches_fail(self):
        ctx = make_ctx()
        ctx.cache["groups"] = [g for g in GROUPS if "ModIngest" not in g]
        with self.assertRaises(RuntimeError):
            ctx.prod_group("ModIngestLogGroup")
        ctx2 = make_ctx()
        ctx2.cache["groups"] = GROUPS + [P + "IngestLogGroup131E2484-zz"]
        with self.assertRaises(RuntimeError):
            ctx2.prod_group("IngestLogGroup")

    def test_pattern_list_matches_stack(self):
        """prod_check's failure terms must be the stack's PROD_FAILURE_TERMS (the ProdLambdaErrors filter)."""
        candidates = [pc.STACK_FILE, HERE.parents[1] / "smst-wt-prod-alarm-scope" / "infra" / "slay_my_stats" / "slay_my_stats_stack.py"]
        for path in candidates:
            if path.exists():
                for terms_name in ("PROD_LAMBDA_ERROR_TERMS", "PROD_FAILURE_TERMS"):
                    try:
                        consts = pc.module_constants(path, terms_name, "PROD_ERRORS_METRIC")
                        break
                    except RuntimeError:
                        consts = None
                if consts is None:
                    continue
                self.assertEqual(tuple(consts[terms_name]), pc.FAILURE_TERMS)
                self.assertEqual(consts["PROD_ERRORS_METRIC"], pc.PROD_ERRORS_METRIC)
                return
        self.skipTest("PROD_FAILURE_TERMS is not in this checkout's stack yet and the prod-alarm-scope worktree is absent")

    def test_pattern_literal(self):
        self.assertEqual(pc.FAILURE_TERMS, ("Traceback (most recent call last)", "Status: error", "Status: timeout",
                                            "Task timed out", "Runtime.", "Runtime exited"))
        self.assertNotIn("invariant", pc.ERROR_PATTERN)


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


def entry(name, status="PASS", items=None, crashed=False):
    return {"n": 1, "name": name, "status": status, "evidence": "ev", "crashed": crashed,
            "kind": "state" if name in pc.STATE_CHECKS else "event",
            "items": items if items is not None else ([name] if status == "FAIL" else [])}


def report_of(*entries, dropped=False):
    return {"now": pc.iso(SINCE), "dropped": dropped, "checks": list(entries)}


class SideBySide(unittest.TestCase):
    def test_shared_reads_once_and_log_requests_are_capped(self):
        lock, running, peak = threading.Lock(), [0], [0]

        class Slow(Fake):
            def __call__(self, region, service, op, **kw):
                logs = op == "filter_log_events"
                with lock:
                    running[0] += logs
                    peak[0] = max(peak[0], running[0])
                time.sleep(0.005)
                with lock:
                    running[0] -= logs
                return super().__call__(region, service, op, **kw)
        fake = Slow()
        report = pc.run_checks(make_ctx(fake))
        self.assertEqual([r["n"] for r in report["checks"]], list(range(1, 11)))
        self.assertTrue(report["ok"], report["checks"])
        calls = [repr(c) for c in fake.calls]
        self.assertEqual(len(calls), len(set(calls)), "a value was fetched twice")
        self.assertTrue(1 < peak[0] <= pc.LOG_REQUESTS, peak[0])


class Failing(Fake):
    """Raises `error` from every call of `op`."""

    def __init__(self, op, error, **over):
        super().__init__(**over)
        self.op, self.error = op, error

    def __call__(self, region, service, op, **kw):
        if op == self.op:
            raise self.error
        return super().__call__(region, service, op, **kw)


class FailedReads(unittest.TestCase):
    """A read that fails is a crashed check, never a quiet one."""

    USERS = {"describe_alarms": (3, 4, 5), "describe_alarm_history": (4, 5), "list_topics": (5,),
             "get_metric_data": (5, 6), "list_functions": (6,), "describe_log_groups": (7, 8, 9),
             "filter_log_events": (7, 8, 9)}

    def test_throttle_denial_and_timeout(self):
        from botocore.exceptions import ClientError, ReadTimeoutError
        errors = [ClientError({"Error": {"Code": "ThrottlingException", "Message": "Rate exceeded"}}, "Op"),
                  ClientError({"Error": {"Code": "AccessDeniedException", "Message": "no"}}, "Op"),
                  ReadTimeoutError(endpoint_url="https://x")]
        for op, numbers in self.USERS.items():
            for error in errors:
                checks = pc.run_checks(make_ctx(Failing(op, error)))["checks"]
                for n in numbers:
                    r = checks[n - 1]
                    self.assertEqual((r["status"], r["crashed"]), ("FAIL", True), (op, n, r["evidence"]))
                    self.assertIn(type(error).__name__, r["evidence"])


class MissingKey(unittest.TestCase):
    def test_an_answer_without_its_list_is_a_crash_not_empty(self):
        for op, numbers in FailedReads.USERS.items():
            class Html(Fake):
                def __call__(self, region, service, called, **kw):
                    if called == op:
                        return {"ResponseMetadata": {"HTTPStatusCode": 200}}
                    return super().__call__(region, service, called, **kw)
            checks = pc.run_checks(make_ctx(Html()))["checks"]
            for n in numbers:
                r = checks[n - 1]
                self.assertEqual((r["status"], r["crashed"]), ("FAIL", True), (op, n, r["evidence"]))
                self.assertIn("answered without", r["evidence"])


class PastWindow(unittest.TestCase):
    """--until: what CloudWatch still holds depends on today, not on the window's end."""

    def test_retention_and_period_count_from_today(self):
        ctx = make_ctx(Fake(retention={g: 7 for g in GROUPS}), today=NOW + dt.timedelta(days=20))
        with self.assertRaisesRegex(RuntimeError, "retention of 7 days"):
            ctx.filter_events(GROUPS[0], "p")
        ctx.metrics(pc.REGION, [("n", "m", None)])
        self.assertEqual(ctx.aws.calls[-1][3]["MetricDataQueries"][0]["MetricStat"]["Period"], 3600)


class TwoPages(Fake):
    """Splits `op`'s answer in two pages; the first is empty and only carries the token."""

    TOKENS = {"list_functions": ("Marker", "NextMarker"), "describe_log_groups": ("nextToken", "nextToken"),
              "filter_log_events": ("nextToken", "nextToken")}

    def __init__(self, op, **over):
        super().__init__(**over)
        self.op, self.second = op, 0

    def __call__(self, region, service, op, **kw):
        if op != self.op:
            return super().__call__(region, service, op, **kw)
        token, out_token = self.TOKENS.get(op, ("NextToken", "NextToken"))
        sent = kw.pop(token, None)
        answer = super().__call__(region, service, op, **kw)
        if sent is None:
            empty = {k: [] for k in answer}
            if op == "get_metric_data":
                empty["MetricDataResults"] = [{"Id": r["Id"], "Values": r["Values"], "StatusCode": "PartialData"}
                                              for r in answer["MetricDataResults"]]
            return {**empty, out_token: "page2"}
        assert sent == "page2", sent
        self.second += 1
        return answer


class Paging(unittest.TestCase):
    def both(self, op, number, **over):
        fake = TwoPages(op, **over)
        status, evidence = run_one(number, make_ctx(fake))
        self.assertTrue(fake.second, f"{op}: the second page was not read")
        return status, evidence

    def test_alarms_both_regions(self):
        self.assertEqual(self.both("describe_alarms", 3)[0], "PASS")

    def test_history_both_regions(self):
        fake = TwoPages("describe_alarm_history",
                        history=[history_item("StateUpdate", "x", new_state="ALARM")])
        self.assertEqual(run_one(4, make_ctx(fake))[0], "FAIL")
        self.assertEqual(fake.second, 4)

    def test_topics_functions_groups(self):
        self.assertEqual(self.both("list_topics", 5)[0], "PASS")
        self.assertEqual(self.both("list_functions", 6, metrics={("Errors", PROD_FN): 1})[0], "FAIL")
        self.assertEqual(self.both("describe_log_groups", 7)[0], "PASS")

    def test_events(self):
        s, ev = self.both("filter_log_events", 7, events={(GROUPS[0], pc.ERROR_PATTERN): ["boom"]})
        self.assertEqual(s, "FAIL", ev)

    def test_metrics_pages_accumulate(self):
        fake = TwoPages("get_metric_data", metrics={("ProdLambdaErrors", ""): 2})
        self.assertEqual(make_ctx(fake).metrics(pc.REGION, [("n", "ProdLambdaErrors", None)]), [(4, 2)])
        self.assertTrue(fake.second)


class MetricAnswers(unittest.TestCase):
    Q = [("AWS/Lambda", "Errors", ("FunctionName", PROD_FN)), ("AWS/Lambda", "Throttles", ("FunctionName", PROD_FN))]

    def ask(self, change):
        def aws(region, service, op, **kw):
            return change(Fake(metrics={("Errors", PROD_FN): 3})(region, service, op, **kw))
        return make_ctx(aws).metrics(pc.REGION, self.Q)

    def test_sum_and_count(self):
        self.assertEqual(self.ask(lambda a: a), [(3, 1), (0, 0)])

    def test_partial_missing_and_messages_raise(self):
        def partial(a):
            a["MetricDataResults"][1]["StatusCode"] = "PartialData"
            return a

        def missing(a):
            del a["MetricDataResults"][1]
            return a

        def message(a):
            a["Messages"] = [{"Code": "x", "Value": "too many"}]
            return a

        def inner(a):
            a["MetricDataResults"][0]["Messages"] = [{"Code": "Forbidden"}]
            return a
        for change, text in ((partial, "not Complete"), (missing, "no answer"), (message, "too many"),
                             (inner, "Forbidden")):
            with self.assertRaisesRegex(RuntimeError, text):
                self.ask(change)

    def test_batches_of_500(self):
        fake = Fake()
        out = make_ctx(fake).metrics(pc.REGION, [("n", "m", None)] * 1001)
        self.assertEqual(len(out), 1001)
        self.assertEqual([len(c[3]["MetricDataQueries"]) for c in fake.calls], [500, 500, 1])


class EventReads(unittest.TestCase):
    def test_one_request_chain_covers_the_whole_window(self):
        fake = Fake(events={(GROUPS[0], "p"): [(pc.ms(NOW), "last")]})
        self.assertEqual([e["message"] for e in make_ctx(fake).filter_events(GROUPS[0], "p")], ["last"])
        self.assertEqual([(c[3]["startTime"], c[3]["endTime"]) for c in fake.calls if c[2] == "filter_log_events"],
                         [(pc.ms(SINCE), pc.ms(NOW))])

    def test_an_event_read_twice_is_an_error(self):
        def aws(region, service, op, **kw):
            if op == "filter_log_events":
                return {"events": [{"eventId": "same", "timestamp": 1, "message": "x"}] * 2}
            return Fake()(region, service, op, **kw)
        with self.assertRaisesRegex(RuntimeError, "twice"):
            make_ctx(aws).filter_events(GROUPS[0], "p")


class LogRate(unittest.TestCase):
    def test_limiter_spaces_calls_without_bursts(self):
        now, slept, late = [100.0], [], [0.0]

        def sleep(seconds):
            slept.append(seconds)
            now[0] += seconds + late[0]
        limiter = pc.RateLimiter(5, clock=lambda: now[0], sleep=sleep)
        for _ in range(3):
            limiter.wait()
        self.assertEqual([round(x, 3) for x in slept], [0.2, 0.2])
        now[0] += 10   # an idle stretch saves up nothing
        del slept[:]
        limiter.wait()
        limiter.wait()
        self.assertEqual([round(x, 3) for x in slept], [0.2])
        del slept[:]
        late[0] = 1.0   # an overslept caller: the next one is spaced from when it really went
        limiter.wait()
        late[0] = 0.0
        limiter.wait()
        self.assertEqual([round(x, 3) for x in slept], [0.2, 0.2])
        self.assertLess(pc.LOG_RATE, 10)

    def test_every_attempt_of_a_log_request_waits_and_throttles_are_retried(self):
        from botocore.awsrequest import AWSResponse
        with offline_aws(AWS_ACCESS_KEY_ID="x", AWS_SECRET_ACCESS_KEY="x"):
            pc.connect()
            client = pc._CLIENTS["logs", pc.REGION]
            self.assertEqual(client.meta.config.retries["mode"], "adaptive")
            self.assertEqual(client.meta.config.retries["total_max_attempts"], pc.MAX_ATTEMPTS)
            answers = [(400, b'{"__type": "ThrottlingException", "message": "Rate exceeded"}'), (200, b'{"events": []}')]

            def send(request, **_):
                status, body = answers.pop(0)
                response = AWSResponse(request.url, status, {}, None)
                response._content = body
                return response
            client.meta.events.register_last("before-send.cloudwatch-logs.FilterLogEvents", send)
            with mock.patch.object(pc.LOG_LIMITER, "wait") as wait, mock.patch("time.sleep"):
                self.assertEqual(client.filter_log_events(logGroupName="g")["events"], [])
        self.assertEqual((wait.call_count, answers), (2, []))


@contextlib.contextmanager
def offline_aws(**env):
    """An environment whose only AWS config is a made-up sms-claude profile, with `env` on top and no clients."""
    with tempfile.TemporaryDirectory() as tmp:
        config = Path(tmp) / "config"
        config.write_text("[profile sms-claude]\naws_access_key_id = from-profile\naws_secret_access_key = y\n",
                          encoding="utf-8")
        clean = {k: v for k, v in os.environ.items() if not k.startswith("AWS_")}
        clean.update(AWS_CONFIG_FILE=str(config), AWS_SHARED_CREDENTIALS_FILE=str(Path(tmp) / "none"), **env)
        with mock.patch.dict(os.environ, clean, clear=True), mock.patch.dict(pc._CLIENTS, clear=True), \
                mock.patch("boto3.DEFAULT_SESSION", None):
            yield


class Credentials(unittest.TestCase):
    def key(self):
        pc.connect()
        return pc._CLIENTS["logs", pc.REGION]._request_signer._credentials.access_key

    def test_environment_keys_win(self):
        with offline_aws(AWS_ACCESS_KEY_ID="from-env", AWS_SECRET_ACCESS_KEY="x"):
            self.assertEqual(self.key(), "from-env")
            self.assertNotIn("AWS_PROFILE", os.environ)

    def test_environment_keys_need_no_local_profile(self):
        with offline_aws(AWS_ACCESS_KEY_ID="from-env", AWS_SECRET_ACCESS_KEY="x"):
            Path(os.environ["AWS_CONFIG_FILE"]).write_text("", encoding="utf-8")
            self.assertEqual(self.key(), "from-env")

    def test_else_the_default_profile(self):
        with offline_aws():
            self.assertEqual(self.key(), "from-profile")

    def test_a_missing_profile_is_one_line_and_exit_2(self):
        err = io.StringIO()
        with offline_aws(AWS_PROFILE="no-such-profile"), contextlib.redirect_stderr(err):
            self.assertEqual(pc.main(["--json"]), 2)
        self.assertEqual(len(err.getvalue().splitlines()), 1)
        self.assertIn("ProfileNotFound", err.getvalue())


class NoBoto(unittest.TestCase):
    def test_exit_2_and_one_line(self):
        err = io.StringIO()
        with mock.patch.dict(sys.modules, {"boto3": None}), contextlib.redirect_stderr(err):
            code = pc.main(["--json"])
        self.assertEqual(code, 2)
        self.assertEqual(len(err.getvalue().splitlines()), 1)
        self.assertIn(".venv", err.getvalue())


class Items(unittest.TestCase):
    def test_items_and_kinds_in_report_but_not_in_human_output(self):
        report = pc.run_checks(make_ctx(Fake(metrics={("Errors", PROD_FN): 3})))
        six = report["checks"][5]
        self.assertEqual((six["kind"], six["items"]), ("event", [PROD_FN.removeprefix(P) + " errors"]))
        self.assertEqual({r["name"] for r in report["checks"] if r["kind"] == "state"}, pc.STATE_CHECKS)
        bare = {**report, "checks": [{k: r[k] for k in ("n", "name", "status", "evidence")} for r in report["checks"]]}
        self.assertEqual(pc.render(report), pc.render(bare))

    def test_alarm_and_page_keys_are_stable(self):
        report = pc.run_checks(make_ctx(Fake(alarm_state="ALARM"),
                                        site_problems=lambda b, p: ["HTTP 500"] if p == "/u/smoke" else []))
        self.assertEqual(report["checks"][1]["items"], ["/u/smoke"])
        self.assertIn("LambdaErrors", report["checks"][2]["items"])

    def test_fail_without_items_is_the_check_name_and_a_crash_is_marked(self):
        def boom(ctx):
            raise ValueError("x")
        r = pc.run_checks(make_ctx(), checks=[(1, "a", lambda c: ("FAIL", "no")), (2, "b", boom)], expected=2)
        self.assertEqual([(c["items"], c["crashed"]) for c in r["checks"]], [(["a"], False), (["b"], True)])


class Compare(unittest.TestCase):
    def test_state_new_only_when_not_failing_before(self):
        before = report_of(entry("alarms now", "FAIL", ["A"]))
        out = pc.compare(before, report_of(entry("alarms now", "FAIL", ["A", "B"])))
        self.assertEqual(out["new"], ["alarms now: B"])
        self.assertEqual(out["new_state"], ["alarms now: B"])
        self.assertEqual(out["still"], ["alarms now: A: still failing (was failing before)"])

    def test_event_is_new_even_if_it_failed_before(self):
        before = report_of(entry("log error scan", "FAIL", ["A"]))
        out = pc.compare(before, report_of(entry("log error scan", "FAIL", ["A"])))
        self.assertEqual(out, {"new": ["log error scan: A (also failed before)"], "unchecked": [], "still": [],
                               "new_state": []})

    def test_skip_or_crash_after_a_verdict_is_unchecked(self):
        before = report_of(entry("versions"), entry("SNS", "FAIL"))
        out = pc.compare(before, report_of(entry("versions", "SKIP"), entry("SNS", "FAIL", crashed=True)))
        self.assertEqual((out["new"], len(out["unchecked"])), ([], 2))

    def test_skip_or_crash_now_is_unchecked_even_if_not_checked_before(self):
        before = report_of(entry("versions", "SKIP"), entry("SNS", "FAIL", crashed=True))
        out = pc.compare(before, report_of(entry("versions", "SKIP"), entry("SNS", "FAIL", crashed=True),
                                           entry("site", "SKIP")))
        self.assertEqual((out["new"], out["still"], len(out["unchecked"])), ([], [], 3))
        self.assertTrue(all(x.endswith("(not checked before either)") for x in out["unchecked"]))

    def test_new_state_holds_only_state_checks(self):
        out = pc.compare(report_of(entry("versions"), entry("SNS")),
                         report_of(entry("versions", "FAIL"), entry("SNS", "FAIL")))
        self.assertEqual((out["new"], out["new_state"]), (["versions", "SNS"], ["versions"]))

    def test_unusable_before_is_unchecked(self):
        after = report_of(entry("SNS", "FAIL"))
        for before in (None, {}, [], report_of(entry("SNS"), dropped=True)):
            out = pc.compare(before, after)
            self.assertEqual((out["new"], len(out["unchecked"])), ([], 1), before)

    def test_missing_file_and_utf16_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "b.json"
            self.assertIsNone(pc.load_report(path))
            path.write_text("not json", encoding="utf-8")
            self.assertIsNone(pc.load_report(path))
            path.write_text(json.dumps(report_of(entry("SNS"))), encoding="utf-16")
            self.assertTrue(pc._usable(pc.load_report(path)))


class StateItems(unittest.TestCase):
    """An event check's state item is compared like a state check's."""

    def report(self):
        def sns(ctx):
            return pc.FAIL, "none", [pc.State("AlertTopic missing or duplicated")]
        return json.loads(json.dumps(pc.run_checks(make_ctx(), checks=[(1, "SNS", sns)], expected=1))), pc.run_checks(
            make_ctx(), checks=[(1, "SNS", sns)], expected=1)

    def test_new_is_state_and_unchanged_is_still_failing(self):
        old, after = self.report()
        out = pc.compare(report_of(entry("SNS")), after)
        self.assertEqual(out["new_state"], ["SNS: AlertTopic missing or duplicated"])
        out = pc.compare(old, after)
        self.assertEqual(out["new"], [])
        self.assertEqual(len(out["still"]), 1)


class AgainstCli(unittest.TestCase):
    def run_main(self, before, after_entries):
        seen = []

        def fake_run(ctx):
            seen.append(ctx.since)
            return {**report_of(*after_entries), "since": pc.iso(ctx.since), "ran": len(after_entries),
                    "expected": len(after_entries), "counts": {}, "ok": False}
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "before.json"
            if before is not None:
                path.write_text(json.dumps(before), encoding="utf-8")
            out = io.StringIO()
            with mock.patch.object(pc, "run_checks", fake_run), mock.patch.object(pc, "connect", lambda: None), \
                    contextlib.redirect_stdout(out):
                code = pc.main(["--against", str(path)])
        return code, out.getvalue(), seen[0]

    def test_exit_codes_and_window(self):
        before = report_of(entry("versions"), entry("site", "FAIL"))
        code, out, since = self.run_main(before, [entry("versions"), entry("site", "FAIL")])
        self.assertEqual((code, since), (0, SINCE))
        self.assertIn("still failing", out)
        code, out, _ = self.run_main(before, [entry("versions", "FAIL"), entry("site", "SKIP")])
        self.assertEqual(code, 1)
        self.assertIn("NEW: versions", out)
        self.assertEqual(self.run_main(before, [entry("versions", "SKIP"), entry("site")])[0], 2)
        self.assertEqual(self.run_main(None, [entry("versions")])[0], 2)


if __name__ == "__main__":
    unittest.main()
