"""The prod LambdaErrors alarm counts failures logged by prod functions only, and the stack stays
inside CloudWatch's 10 free alarm metrics.

    infra\\.venv\\Scripts\\python.exe -m unittest infra.tests.test_prod_lambda_errors_alarm

The pattern was also run through `aws logs test-metric-filter` against real prod events: the
uncaught-exception, timeout and out-of-memory samples below are copies of them.
"""
import json
import re
import sys
import unittest
from pathlib import Path

sys.path[:0] = [str(Path(__file__).resolve().parent)]

from test_secrets_not_in_lambda_env import synth_templates  # noqa: E402
from slay_my_stats import slay_my_stats_stack as stack  # noqa: E402
from slay_my_stats.edge_alarms_stack import EDGE_ALARMS  # noqa: E402

UNCAUGHT = ("[ERROR] KeyError: 'model_id'\nTraceback (most recent call last):\n"
            "\u00a0\u00a0File \"/var/task/benchmark.py\", line 114, in refresh\n")
OUT_OF_MEMORY = ("REPORT RequestId: 8a6b1539\tDuration: 313552.08 ms\tMemory Size: 1024 MB\t"
                 "Max Memory Used: 1024 MB\tStatus: error\tError Type: Runtime.OutOfMemory\n")
TIMEOUT = "REPORT RequestId: 8a6b0ea1\tDuration: 300000.00 ms\tMemory Size: 512 MB\tStatus: timeout\n"
IMPORT_ERROR = "[ERROR] Runtime.ImportModuleError: Unable to import module 'handler': No module named 'x'\n"
ROUTINE = ["[ERROR]\t2026-12-15T04:00:49.569Z\t5d4d4541-7bda-4a3e-ac66-fccf1d3d55fe\t"
           "run.help invariant broken (steam_id=1 seed='X'): help[32] shop floor 22: nothing\n",
           "REPORT RequestId: 8a6b0ff3\tDuration: 76673.00 ms\tMemory Size: 512 MB\tMax Memory Used: 353 MB\t\n",
           "INIT_START Runtime Version: python:3.12.mainlinev2.v86\tRuntime Version ARN: arn:aws:lambda:us-west-2::runtime:9d\n",
           "START RequestId: x Version: $LATEST\n", "END RequestId: x\n",
           '{"via": "site", "status": 500, "code": "boom"}\n']


def matches(pattern: str, message: str) -> bool:
    """A '?"a" ?"b"' pattern: any quoted term is a case-sensitive substring of the message."""
    terms = re.findall(r'\?"([^"]*)"', pattern)
    assert terms and re.fullmatch(r'(\?"[^"]*"\s*)+', pattern), pattern
    return any(t in message for t in terms)


class ProdLambdaErrorsAlarm(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.templates = synth_templates()
        cls.prod = cls.templates["prod"]["Resources"]

    def of_type(self, label, kind):
        return {k: r for k, r in self.templates[label]["Resources"].items() if r["Type"] == kind}

    def error_filters(self):
        return [r["Properties"] for r in self.of_type("prod", "AWS::Logs::MetricFilter").values()
                if r["Properties"]["MetricTransformations"][0]["MetricName"] == stack.PROD_ERRORS_METRIC]

    def test_alarm_watches_the_prod_metric_not_lambdas_region_wide_one(self):
        alarms = [r["Properties"] for k, r in self.of_type("prod", "AWS::CloudWatch::Alarm").items()
                  if k.startswith("LambdaErrorsAlarm")]
        self.assertEqual(len(alarms), 1)
        a = alarms[0]
        self.assertEqual((a["Namespace"], a["MetricName"]), ("slay-my-stats", stack.PROD_ERRORS_METRIC))
        self.assertNotIn("Dimensions", a)
        throttles = [r["Properties"] for k, r in self.of_type("prod", "AWS::CloudWatch::Alarm").items()
                     if k.startswith("LambdaThrottlesAlarm")][0]
        self.assertEqual(throttles["Namespace"], "AWS/Lambda")  # unchanged, region-wide

    def test_filters_sit_on_every_prod_function_log_group_and_nothing_else(self):
        fns = [r["Properties"] for r in self.of_type("prod", "AWS::Lambda::Function").values()
               if "LoggingConfig" in r["Properties"]]
        want = {json.dumps(f["LoggingConfig"]["LogGroup"], sort_keys=True) for f in fns}
        self.assertGreaterEqual(len(want), 9)
        got = {json.dumps(f["LogGroupName"], sort_keys=True) for f in self.error_filters()}
        for g in want:  # each function with a log group of its own is covered
            self.assertIn(g, got)
        # the one extra is the benchmark function's implicit group (a LogRetention resource)
        self.assertEqual(len(got - want), 1)
        self.assertEqual(len(got), len(self.error_filters()), "one filter per log group")
        text = json.dumps(self.error_filters())
        self.assertNotIn("Gamma", text)
        self.assertEqual(self.of_type("gamma", "AWS::CloudWatch::Alarm"), {})
        gamma_metrics = [r for r in self.of_type("gamma", "AWS::Logs::MetricFilter").values()
                         if r["Properties"]["MetricTransformations"][0]["MetricName"] == stack.PROD_ERRORS_METRIC]
        self.assertEqual(gamma_metrics, [])

    def test_pattern_matches_real_failures_and_not_routine_error_lines(self):
        for f in self.error_filters():
            p = f["FilterPattern"]
            for sample in (UNCAUGHT, OUT_OF_MEMORY, TIMEOUT, IMPORT_ERROR):
                self.assertTrue(matches(p, sample), sample[:60])
            for sample in ROUTINE:
                self.assertFalse(matches(p, sample), sample[:60])

    def test_alarm_depends_on_every_filter(self):
        alarm = self.of_type("prod", "AWS::CloudWatch::Alarm")
        alarm = [r for k, r in alarm.items() if k.startswith("LambdaErrorsAlarm")][0]
        filters = {k for k, r in self.of_type("prod", "AWS::Logs::MetricFilter").items()
                   if r["Properties"]["MetricTransformations"][0]["MetricName"] == stack.PROD_ERRORS_METRIC}
        self.assertEqual(len(filters), 10)
        self.assertTrue(filters <= set(alarm.get("DependsOn", [])))

    def test_pattern_is_built_from_the_shared_terms(self):
        self.assertEqual(stack.PROD_LAMBDA_ERROR_TERMS, (
            "Traceback (most recent call last)", "Status: error", "Status: timeout",
            "Task timed out", "Runtime.", "Runtime exited"))
        want = " ".join('?"%s"' % t for t in stack.PROD_LAMBDA_ERROR_TERMS)
        for f in self.error_filters():
            self.assertEqual(f["FilterPattern"], want)

    def test_benchmark_log_group_adds_no_resource(self):
        kinds = [r["Type"] for r in self.prod.values()]
        self.assertEqual(kinds.count("Custom::LogRetention"), 1)  # the benchmark's, there before the filters

    def test_alarm_metrics_stay_inside_the_free_ten(self):
        n = len(self.of_type("prod", "AWS::CloudWatch::Alarm")) + len(EDGE_ALARMS)
        self.assertLessEqual(n, 10)


if __name__ == "__main__":
    unittest.main()
