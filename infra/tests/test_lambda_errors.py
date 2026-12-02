"""tools/lambda_errors.py: the pure parts (log groups, trimming, summaries) and per-call denial."""
import sys
import unittest
from datetime import datetime, timezone
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(REPO / "tools")]

import lambda_errors as le  # noqa: E402

RID = "11111111-2222-3333-4444-555555555555"
TB = ("[ERROR] KeyError: 'model_id'\nTraceback (most recent call last):\n"
      '  File "/var/task/handler.py", line 10, in handler\n    run()\n'
      '  File "/var/task/fight_demand.py", line 176, in run\n    x = d["model_id"]\n'
      "KeyError: 'model_id'\nRequestId: " + RID)


class T(unittest.TestCase):
    def test_log_group(self):
        self.assertEqual(le.log_group({"FunctionName": "f"}), "/aws/lambda/f")
        self.assertEqual(le.log_group({"FunctionName": "f", "LoggingConfig": {"LogGroup": "/x/y"}}), "/x/y")
        self.assertEqual(le.log_group({"FunctionName": "f", "LoggingConfig": {}}), "/aws/lambda/f")

    def test_stage(self):
        self.assertEqual(le.stage_of("SlayMyStatsStack-A"), "prod")
        self.assertEqual(le.stage_of("SlayMyStatsGammaStack-A"), "gamma")
        self.assertIsNone(le.stage_of("Other"))

    def test_short_name(self):
        self.assertEqual(le.short_name("SlayMyStatsStack-BenchmarkFunction1A2B3C4D-AbCdEfGhIjKl"), "BenchmarkFunction")

    def test_exception_line(self):
        self.assertEqual(le.exception_line(TB), "KeyError: 'model_id' at fight_demand.py:176")
        self.assertIn("Task timed out", le.exception_line("Task timed out after 3.00 seconds"))

    def test_trim_keeps_tail(self):
        long = "Traceback (most recent call last):\n" + "".join('  File "a.py", line %d, in f\n    x\n' % i for i in range(20)) + "ValueError: bad"
        out = le.trim_traceback(long).splitlines()
        self.assertLessEqual(len(out), 7)
        self.assertEqual(out[-1], "ValueError: bad")
        self.assertNotIn("line 0,", "\n".join(out))

    def test_first_per_request(self):
        ev = [{"timestamp": 2, "message": "boom RequestId: " + RID}, {"timestamp": 1, "message": "[ERROR] x RequestId: " + RID},
              {"timestamp": 3, "message": "other 99999999-2222-3333-4444-555555555555"}]
        got = le.first_per_request(ev)
        self.assertEqual(len(got), 2)
        self.assertEqual(got[0][1]["timestamp"], 1)

    def test_summary(self):
        t = [datetime(2026, 12, 2, 10, 25, tzinfo=timezone.utc), datetime(2026, 12, 2, 10, 35, tzinfo=timezone.utc)]
        self.assertEqual(le.summary_line("prod", "Benchmark", 3, 0, t, "KeyError: 'model_id' at fight_demand.py:176"),
                         "prod Benchmark: 3 errors 10:25-10:35 UTC, KeyError: 'model_id' at fight_demand.py:176")

    def test_parse_report(self):
        self.assertEqual(le.parse_report("REPORT Duration: 3000.5 ms Memory Size: 512 MB Max Memory Used: 100 MB"),
                         "duration 3000.5 ms, memory 100/512 MB")

    def test_nbsp_and_report_match_by_stream(self):
        msg = ("[ERROR] KeyError: \'m\'\nTraceback (most recent call last):\n"
               "\xa0\xa0File \"/v/a.py\", line 3, in f\nKeyError: \'m\'")
        self.assertEqual(le.exception_line(msg), "KeyError: 'm' at a.py:3")
        self.assertEqual(le.trim_traceback(msg).count("KeyError"), 1)
        err = {"timestamp": 5, "logStreamName": "s", "message": msg}
        reps = [{"timestamp": 4, "logStreamName": "s", "message": "REPORT Duration: 1 ms"},
                {"timestamp": 9, "logStreamName": "s", "message": "REPORT Duration: 7.5 ms Memory Size: 512 MB Max Memory Used: 90 MB"}]
        self.assertEqual(le.report_for(reps, err), "duration 7.5 ms, memory 90/512 MB")

    def test_denied_message(self):
        class E(Exception):
            response = {"Error": {"Code": "AccessDenied"}}
        self.assertTrue(le.denied("logs:FilterLogEvents", E()))

    def test_metric_counts_stub(self):
        t = datetime(2026, 12, 2, 10, 30, tzinfo=timezone.utc)

        class CW:
            def get_metric_data(self, **kw):
                return {"MetricDataResults": [{"Label": "F|Errors", "Timestamps": [t], "Values": [2.0]},
                                              {"Label": "F|Throttles", "Timestamps": [t], "Values": [0.0]}]}
        out = le.metric_counts(CW(), [{"FunctionName": "F"}], t, t)
        self.assertEqual(list(out), [("F", "Errors")])


if __name__ == "__main__":
    unittest.main()
