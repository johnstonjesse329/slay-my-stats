"""Only prod emails: gamma has nobody to email, and the throttle alarm counts prod functions alone
(ingest/throttle_watch.py), firing too when that function goes silent.

    infra\\.venv\\Scripts\\python.exe -m unittest infra.tests.test_prod_only_alarms
"""
import contextlib
import functools
from datetime import datetime, timezone
import io
import json
import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent / "lambda" / "ingest")]

from test_secrets_not_in_lambda_env import synth_templates  # noqa: E402
from slay_my_stats import slay_my_stats_stack as stack  # noqa: E402
import health  # noqa: E402
import throttle_watch  # noqa: E402

synth = functools.lru_cache(maxsize=None)(synth_templates)  # both classes read one synth
PARAM = stack.THROTTLE_WATCH_PARAM_NAME
NOW = 1_900_000_000 // 60 * 60  # on a minute


class NotFound(Exception):
    pass


class FakeSSM:
    class exceptions:
        ParameterNotFound = NotFound

    def __init__(self):
        self.value, self.broken = None, False

    def get_parameter(self, Name):
        assert Name == PARAM, Name
        if self.value is None:
            raise NotFound()
        return {"Parameter": {"Value": self.value}}

    def put_parameter(self, Name, Value, Type, Overwrite):
        assert (Name, Type, Overwrite) == (PARAM, "String", True)
        assert len(Value) <= 4096, len(Value)
        if self.broken:
            raise OSError("no write")
        self.value = Value


class FakeCloudWatch:
    """throttles: [(function, epoch seconds, count)]. A query takes [start, end) like the real one."""
    def __init__(self, throttles=(), broken=()):
        self.throttles, self.broken = list(throttles), set(broken)

    def get_metric_statistics(self, Namespace, MetricName, Dimensions, StartTime, EndTime, Period, Statistics):
        assert (Namespace, MetricName, Period, Statistics) == ("AWS/Lambda", "Throttles", 60, ["Sum"])
        [dim] = Dimensions
        if dim["Value"] in self.broken:
            raise OSError("boom")
        return {"Datapoints": [{"Sum": float(n), "Timestamp": datetime.fromtimestamp(t, timezone.utc)}
                               for name, t, n in self.throttles
                               if name == dim["Value"] and StartTime.timestamp() <= t < EndTime.timestamp()]}


def run(names, cloudwatch, ssm, now):
    """(the lines printed, the error raised or None)"""
    out, error = io.StringIO(), None
    with contextlib.redirect_stdout(out):
        try:
            throttle_watch.watch(names, PARAM, cloudwatch, ssm, now)
        except RuntimeError as e:
            error = e
    return [json.loads(line) for line in out.getvalue().splitlines()], error


def state(end):
    return json.dumps({"end": end, "seen": {}})


def resources(template, kind):
    return {k: r for k, r in template["Resources"].items() if r["Type"] == kind}


class Templates(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        templates = synth()
        cls.prod, cls.gamma = templates["prod"], templates["gamma"]
        [(cls.watch_id, cls.watch)] = [
            (k, r["Properties"]) for k, r in resources(cls.prod, "AWS::Lambda::Function").items()
            if r["Properties"].get("Handler") == "throttle_watch.lambda_handler"]

    def inventory(self):
        """The logical ids FUNCTION_NAMES resolves to."""
        value = self.watch["Environment"]["Variables"]["FUNCTION_NAMES"]
        sep, parts = value["Fn::Join"]
        self.assertEqual(sep, ",")
        return [p["Ref"] for p in parts]  # every name is a reference, none typed in

    def statements(self, template, function_id):
        role = template["Resources"][function_id]["Properties"]["Role"]["Fn::GetAtt"][0]
        return [s for p in resources(template, "AWS::IAM::Policy").values()
                if {"Ref": role} in p["Properties"]["Roles"]
                for s in p["Properties"]["PolicyDocument"]["Statement"]]

    def alarm(self, prefix):
        [alarm] = [r for k, r in resources(self.prod, "AWS::CloudWatch::Alarm").items() if k.startswith(prefix)]
        return alarm

    def test_gamma_emails_nobody(self):
        emails = [r for r in resources(self.gamma, "AWS::SNS::Subscription").values()
                  if r["Properties"]["Protocol"].startswith("email")]
        self.assertEqual(emails, [])
        self.assertEqual(resources(self.gamma, "AWS::CloudWatch::Alarm"), {})
        self.assertEqual(len([r for r in resources(self.prod, "AWS::SNS::Subscription").values()
                              if r["Properties"]["Protocol"] == "email"]), 1)

    def test_no_alarm_watches_lambdas_region_wide_metrics(self):
        for template in (self.prod, self.gamma):
            for r in resources(template, "AWS::CloudWatch::Alarm").values():
                self.assertNotIn("AWS/Lambda", json.dumps(r["Properties"]))

    def test_throttle_alarm_watches_the_watch_and_breaches_on_silence(self):
        alarm = self.alarm("LambdaThrottlesAlarm")
        p = alarm["Properties"]
        self.assertEqual((p["Namespace"], p["MetricName"], p["Statistic"]),
                         ("slay-my-stats", stack.PROD_THROTTLES_METRIC, "Sum"))
        self.assertEqual((p["Period"], p["EvaluationPeriods"], p["Threshold"], p["TreatMissingData"]),
                         (900, 1, 1, "breaching"))
        text = json.dumps(p["AlarmDescription"])
        self.assertIn("stopped reporting", text)
        self.assertIn('{"Ref": "%s"}' % self.watch["LoggingConfig"]["LogGroup"]["Ref"], text)
        [(filter_id, f)] = [(k, r["Properties"]) for k, r in resources(self.prod, "AWS::Logs::MetricFilter").items()
                            if r["Properties"]["MetricTransformations"][0]["MetricName"] == stack.PROD_THROTTLES_METRIC]
        self.assertIn(filter_id, alarm["DependsOn"])
        [(first_id, first)] = [(k, r["Properties"]) for k, r in resources(self.prod, "Custom::AWS").items()
                               if k.startswith("ProdThrottlesFirstDatapoint")]
        self.assertIn(first_id, alarm["DependsOn"])
        call = json.loads(first["Create"])
        self.assertEqual(call["parameters"], {"Namespace": "slay-my-stats", "MetricData": [
            {"MetricName": stack.PROD_THROTTLES_METRIC, "Value": 0}]})
        self.assertNotIn("Update", first)
        [schedule] = [r for k, r in resources(self.prod, "AWS::Scheduler::Schedule").items()
                      if k.startswith("ThrottleWatchSchedule")]
        self.assertIn(filter_id, schedule["DependsOn"])
        self.assertEqual(f["LogGroupName"], self.watch["LoggingConfig"]["LogGroup"])
        self.assertEqual(f["FilterPattern"], "{ $.prod_throttles >= 0 }")
        [t] = f["MetricTransformations"]
        self.assertEqual((t["MetricValue"], t["MetricNamespace"]), ("$.prod_throttles", "slay-my-stats"))
        self.assertNotIn("DefaultValue", t)
        for other in ("LambdaErrorsAlarm", "FeedbackWriteThrottlesAlarm", "DataBucketSizeAlarm"):
            self.assertEqual(self.alarm(other)["Properties"]["TreatMissingData"], "notBreaching")

    def test_the_watch_lists_exactly_prods_other_functions(self):
        want = set(resources(self.prod, "AWS::Lambda::Function")) - {self.watch_id}
        got = self.inventory()
        self.assertEqual(len(got), len(set(got)))
        self.assertEqual(set(got), want)
        self.assertGreaterEqual(len(want), 10)

    def test_the_watch_runs_every_five_minutes_without_retries_or_overlap(self):
        self.assertEqual(self.watch["ReservedConcurrentExecutions"], 1)
        self.assertEqual((self.watch["Timeout"], self.watch["MemorySize"]), (60, 128))
        [schedule] = [r["Properties"] for k, r in resources(self.prod, "AWS::Scheduler::Schedule").items()
                      if k.startswith("ThrottleWatchSchedule")]
        self.assertEqual(schedule["ScheduleExpression"], "rate(5 minutes)")
        self.assertEqual(schedule["Target"]["RetryPolicy"]["MaximumRetryAttempts"], 0)
        [config] = [r["Properties"] for r in resources(self.prod, "AWS::Lambda::EventInvokeConfig").values()
                    if r["Properties"]["FunctionName"] == {"Ref": self.watch_id}]
        self.assertEqual((config["MaximumRetryAttempts"], config["MaximumEventAgeInSeconds"]), (0, 300))
        for r in resources(self.prod, "AWS::Lambda::Function").values():
            targets = r["Properties"].get("Environment", {}).get("Variables", {}).get("TARGET_FUNCTION_NAMES")
            if targets is not None:  # the kill switch
                self.assertNotIn(self.watch_id, json.dumps(targets))

    def test_the_watchs_grants(self):
        found = {}
        for s in self.statements(self.prod, self.watch_id):
            for action in [s["Action"]] if isinstance(s["Action"], str) else s["Action"]:
                found[action] = s["Resource"]
        self.assertEqual(set(found), {"cloudwatch:GetMetricStatistics", "ssm:GetParameter", "ssm:PutParameter"})
        self.assertEqual(found["cloudwatch:GetMetricStatistics"], "*")
        for action in ("ssm:GetParameter", "ssm:PutParameter"):
            self.assertTrue(json.dumps(found[action]).endswith(':parameter%s"]]}' % PARAM), found[action])

    def test_the_digests_grants_and_gamma_line(self):
        [(digest_id, digest)] = [(k, r["Properties"]) for k, r in resources(self.prod, "AWS::Lambda::Function").items()
                                 if r["Properties"].get("Handler") == "handler.digest_handler"]
        self.assertEqual(digest["Environment"]["Variables"]["HEALTH_GAMMA_PREFIX"], "SlayMyStatsGammaStack-")
        actions = json.dumps([s["Action"] for s in self.statements(self.prod, digest_id)])
        self.assertIn("cloudwatch:GetMetricStatistics", actions)
        self.assertIn("cloudwatch:ListMetrics", actions)
        app = (HERE.parent / "app.py").read_text(encoding="utf-8")
        self.assertIn('"SlayMyStatsGammaStack"', app)  # the prefix is that stack's name


class Watch(unittest.TestCase):
    """The handler, run with the synthesized inventory."""
    @classmethod
    def setUpClass(cls):
        t = Templates
        t.setUpClass()
        cls.names = t("test_gamma_emails_nobody").inventory()

    def test_a_clean_run_prints_zero_and_moves_the_watermark(self):
        ssm = FakeSSM()
        lines, error = run(self.names, FakeCloudWatch(), ssm, NOW)
        self.assertIsNone(error)
        self.assertEqual(lines, [{"prod_throttles": 0, "functions": {}}])
        self.assertEqual(json.loads(ssm.value), {"end": NOW - 60, "seen": {}})

    def test_a_throttle_on_any_one_function_is_counted(self):
        for name in self.names:
            lines, _ = run(self.names, FakeCloudWatch([(name, NOW - 360, 2)]), FakeSSM(), NOW)
            self.assertEqual(lines, [{"prod_throttles": 2, "functions": {name: 2}}])

    def test_a_gamma_throttle_is_not_counted(self):
        gamma = [("SlayMyStatsGammaStack-RebuildWorkerFunction-x", NOW - 360, 2)]
        lines, _ = run(self.names, FakeCloudWatch(gamma), FakeSSM(), NOW)
        self.assertEqual(lines[0]["prod_throttles"], 0)

    def test_two_incidents_are_each_counted_once(self):
        name, ssm = self.names[0], FakeSSM()
        cw = FakeCloudWatch([(name, NOW - 240, 1), (name, NOW + 1200, 3)])
        counts = [run(self.names, cw, ssm, NOW + 300 * i)[0][0]["prod_throttles"] for i in range(10)]
        self.assertEqual([c for c in counts if c], [1, 3])

    def test_missed_runs_are_made_up_up_to_a_day(self):
        name, ssm = self.names[0], FakeSSM()
        ssm.value = state(NOW - 7200)
        lines, _ = run(self.names, FakeCloudWatch([(name, NOW - 7200, 4)]), ssm, NOW)
        self.assertEqual(lines[0]["prod_throttles"], 4)
        ssm.value = state(NOW - 3 * 86400)
        cw = FakeCloudWatch([(name, NOW - 2 * 86400, 7), (name, NOW - 86000, 1)])
        self.assertEqual(run(self.names, cw, ssm, NOW)[0][0]["prod_throttles"], 1)

    def test_a_failed_query_prints_only_what_was_found_and_does_not_advance(self):
        first, last = self.names[0], self.names[-1]
        ssm = FakeSSM()
        ssm.value = state(NOW - 900)
        lines, error = run(self.names, FakeCloudWatch(broken=[first]), ssm, NOW)
        self.assertEqual(lines, [])  # silent, so a lasting failure breaches on missing data
        self.assertIn(first, str(error))
        lines, error = run(self.names, FakeCloudWatch([(last, NOW - 360, 1)], broken=[first]), ssm, NOW)
        self.assertEqual(lines, [{"prod_throttles": 1, "functions": {last: 1}}])
        self.assertIsNotNone(error)
        self.assertEqual(json.loads(ssm.value)["end"], NOW - 900)
        # that one was already counted, though "end" did not move
        lines, _ = run(self.names, FakeCloudWatch([(last, NOW - 360, 1)]), ssm, NOW + 60)
        self.assertEqual(lines, [{"prod_throttles": 0, "functions": {}}])

    def test_one_failed_query_only_logs_a_retry(self):
        first = self.names[0]
        ssm = FakeSSM()
        ssm.value = state(NOW - 360)
        lines, error = run(self.names, FakeCloudWatch(broken=[first]), ssm, NOW)
        self.assertIsNone(error)
        self.assertEqual(lines, [{"throttle_watch_retry": [f"{first} (OSError)"]}])
        self.assertEqual(json.loads(ssm.value)["end"], NOW - 360)
        _, error = run(self.names, FakeCloudWatch(broken=[first]), ssm, NOW + 300)
        self.assertIsNotNone(error)

    def test_a_late_datapoint_is_counted_once(self):
        name, ssm, cw = self.names[0], FakeSSM(), FakeCloudWatch()
        run(self.names, cw, ssm, NOW)
        cw.throttles.append((name, NOW - 120, 2))  # behind "end" when it shows up
        counts = [run(self.names, cw, ssm, NOW + 300 * i)[0][0]["prod_throttles"] for i in (1, 2, 3)]
        self.assertEqual(counts, [2, 0, 0])

    def test_a_failed_state_write_prints_no_zero_line(self):
        ssm, out = FakeSSM(), io.StringIO()
        ssm.broken = True
        with contextlib.redirect_stdout(out), self.assertRaises(OSError):
            throttle_watch.watch(self.names, PARAM, FakeCloudWatch(), ssm, NOW)
        self.assertEqual(out.getvalue(), "")

    def test_an_old_integer_state_is_a_first_run_and_the_state_stays_small(self):
        ssm = FakeSSM()
        ssm.value = str(NOW - 7200)
        cw = FakeCloudWatch([(n, NOW - 60 * m, 1000) for n in self.names * 4 for m in range(2, 12)])
        self.assertTrue(run(self.names * 4, cw, ssm, NOW)[0])
        self.assertLessEqual(len(ssm.value), 4096)

    def test_self_test_prints_a_count_without_reading_anything(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            throttle_watch.lambda_handler({"self_test": True}, None)
        self.assertEqual(json.loads(out.getvalue())["prod_throttles"], 1)


class FakeMetrics:
    def __init__(self, sums):
        self.sums = sums  # {(metric, function): sum}

    def list_metrics(self, Namespace, MetricName, NextToken=None):
        found = [{"Dimensions": [{"Name": "FunctionName", "Value": f}]} for m, f in self.sums if m == MetricName]
        if found:  # an alias series of the same function, which must not count twice
            found.append({"Dimensions": found[0]["Dimensions"] + [{"Name": "Resource", "Value": "x"}]})
        if NextToken is None and len(found) > 1:
            return {"Metrics": found[:1], "NextToken": "1"}
        return {"Metrics": found[1:] if NextToken else found}

    def get_metric_statistics(self, MetricName, Dimensions, **kw):
        return {"Datapoints": [{"Sum": float(self.sums[MetricName, Dimensions[0]["Value"]])}]}


class DigestGammaLine(unittest.TestCase):
    def test_sums_gamma_functions_only_across_pages_and_is_not_flagged(self):
        g = "SlayMyStatsGammaStack-"
        client = FakeMetrics({("Throttles", g + "a"): 2, ("Throttles", g + "b"): 1,
                              ("Throttles", "SlayMyStatsStack-a"): 50, ("Errors", g + "a"): 4,
                              ("Errors", "SlayMyStatsStack-a"): 60})
        self.assertEqual(health.gamma_rows(client, g, NOW), [health.row(
            "Test site (gamma)", "3 throttled calls, 4 function errors in the last 24 hours",
            warn=True)])  # any error on the test site is shown in the warning colour, never flagged

    def test_a_failure_is_its_own_row(self):
        class Broken:
            def list_metrics(self, **kw):
                raise OSError("no")
        [row] = health.run_check("Test site (gamma)", lambda: health.gamma_rows(Broken(), "x", NOW))
        self.assertEqual((row["text"], row["flag"]), ("could not run: OSError", True))

    def test_the_email_shows_the_line(self):
        import os
        from unittest.mock import patch
        import handler

        class Empty:
            def get(self, key):
                return None
        client = FakeMetrics({("Errors", "SlayMyStatsGammaStack-a"): 1})
        with patch.dict(os.environ, {"HEALTH_GAMMA_PREFIX": "SlayMyStatsGammaStack-"}):
            rows = handler.health_section(Empty(), NOW, "2026-01-01", {}, metrics_client=client)["rows"]
        self.assertIn("0 throttled calls, 1 function errors in the last 24 hours",
                      [r["text"] for r in rows])


if __name__ == "__main__":
    unittest.main()
