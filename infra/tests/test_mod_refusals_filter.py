"""The prod ModRefusals metric filter counts refusals and failures, not the mod's cooldown.

    infra\\.venv\\Scripts\\python.exe -m unittest infra.tests.test_mod_refusals_filter
"""
import sys
import unittest
from pathlib import Path

sys.path[:0] = [str(Path(__file__).resolve().parent)]

from test_secrets_not_in_lambda_env import synth_templates  # noqa: E402


class ModRefusalsFilter(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.template = synth_templates()["prod"]

    def pattern(self):
        found = [r["Properties"]["FilterPattern"] for r in self.template["Resources"].values()
                 if r["Type"] == "AWS::Logs::MetricFilter"
                 and r["Properties"]["MetricTransformations"][0]["MetricName"] == "ModRefusals"]
        self.assertEqual(len(found), 1)
        return found[0]

    def test_pattern_terms(self):
        p = self.pattern()
        for term in ('$.via = "mod"', "$.status = 401", "$.status = 403", "$.status >= 500",
                     "$.status = 429", '$.code != "cooldown"'):
            self.assertIn(term, p)
        for left_out in ("$.status = 400", "$.status = 409"):
            self.assertNotIn(left_out, p)

    def test_cooldown_only_excludes_429(self):
        p = self.pattern()
        self.assertEqual(p.count("cooldown"), 1)
        self.assertIn('($.status = 429) && ($.code != "cooldown")', p.replace("  ", " "))


if __name__ == "__main__":
    unittest.main()
