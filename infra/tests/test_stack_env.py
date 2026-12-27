"""Guard: every Lambda that can file a feedback note must be told who the admins are.

    infra\\.venv\\Scripts\\python.exe -m unittest discover infra/tests

feedback._create gives each admin in ADMIN_STEAM_IDS a follow row on every new note, which is what
badges the admin. A function with FEEDBACK_TABLE but no ADMIN_STEAM_IDS files notes nobody is told
about (the mod ingest function once did). The read-only digest function is the one exception.
"""
import ast
import json
import unittest
from pathlib import Path

STACK = Path(__file__).resolve().parents[1] / "slay_my_stats" / "slay_my_stats_stack.py"
READ_ONLY_MARKER = "ALERT_TOPIC_ARN"  # the digest function only reads feedback


def env_dicts_with_feedback_table():
    found = []
    for node in ast.walk(ast.parse(STACK.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Dict):
            keys = {k.value for k in node.keys if isinstance(k, ast.Constant) and isinstance(k.value, str)}
            if "FEEDBACK_TABLE" in keys:
                found.append((node.lineno, keys))
    return found


class NoteFilingFunctionsKnowAdmins(unittest.TestCase):
    def test_every_note_filing_function_has_admin_ids(self):
        found = env_dicts_with_feedback_table()
        self.assertGreaterEqual(len(found), 4, "ingest, mod, auth and digest environments expected")
        for line, keys in found:
            if READ_ONLY_MARKER in keys:
                continue
            self.assertIn("ADMIN_STEAM_IDS", keys,
                          f"environment at stack line {line} has FEEDBACK_TABLE but no ADMIN_STEAM_IDS")


class DigestBudget(unittest.TestCase):
    def test_stage_limits_and_digest_read_permission(self):
        from test_secrets_not_in_lambda_env import synth_templates
        for stage, template in synth_templates().items():
            resources = template["Resources"].values()
            name = "slay-my-stats" + ("-gamma" if stage == "gamma" else "") + "-kill-switch"
            [budget] = [r["Properties"]["Budget"] for r in resources if r["Type"] == "AWS::Budgets::Budget"]
            self.assertEqual(budget["BudgetName"], name)
            self.assertEqual(budget["BudgetLimit"], {"Amount": 3, "Unit": "USD"})
            grants = [(r["Properties"]["Roles"], stmt) for r in resources if r["Type"] == "AWS::IAM::Policy"
                      for stmt in r["Properties"]["PolicyDocument"]["Statement"]
                      if stmt["Action"] == "budgets:ViewBudget"]
            if stage == "gamma":
                self.assertEqual(grants, [])
                continue
            [digest] = [r["Properties"] for r in resources if r["Type"] == "AWS::Lambda::Function"
                        and r["Properties"].get("Handler") == "handler.digest_handler"]
            env = digest["Environment"]["Variables"]
            self.assertEqual(env["KILL_SWITCH_BUDGET_NAME"], name)
            self.assertNotIn("BUDGET_ACCOUNT_ID", env)
            self.assertNotIn("S3_ACCESS_LOG_PREFIX", env)  # the digest no longer scans the S3 access logs
            self.assertIn("ACCESS_LOG_BUCKET", env)  # page views still read the site's logs
            self.assertNotIn("s3-data", json.dumps(digest_policy(resources, digest)))
            [(roles, statement)] = grants
            self.assertEqual(roles, [{"Ref": digest["Role"]["Fn::GetAtt"][0]}])
            self.assertEqual(statement["Effect"], "Allow")
            self.assertEqual(statement["Resource"], {"Fn::Join": ["", [
                "arn:", {"Ref": "AWS::Partition"}, f":budgets::111111111111:budget/{name}"]]})


class HallOfFameGrant(unittest.TestCase):
    def test_only_the_benchmark_writes_the_hall_of_fame_file(self):
        from test_secrets_not_in_lambda_env import synth_templates
        resources = synth_templates()["prod"]["Resources"].values()
        writers = [r["Properties"]["Roles"] for r in resources if r["Type"] == "AWS::IAM::Policy"
                   for stmt in r["Properties"]["PolicyDocument"]["Statement"]
                   if "users/_hall.json.gz" in json.dumps(stmt["Resource"]) and "s3:PutObject" in stmt["Action"]]
        [[role]] = writers
        self.assertTrue(role["Ref"].startswith("BenchmarkFunction"), role)


class BenchmarkSelfInvoke(unittest.TestCase):
    def test_the_benchmark_may_invoke_itself(self):
        from test_secrets_not_in_lambda_env import synth_templates
        resources = synth_templates()["prod"]["Resources"]
        [(name, fn)] = [(k, r["Properties"]) for k, r in resources.items() if r["Type"] == "AWS::Lambda::Function"
                        and r["Properties"].get("Handler") == "benchmark.refresh"]
        grants = [r["Properties"]["Roles"] for r in resources.values() if r["Type"] == "AWS::IAM::Policy"
                  for stmt in r["Properties"]["PolicyDocument"]["Statement"]
                  if stmt["Action"] == "lambda:InvokeFunction" and stmt["Resource"] == {"Fn::GetAtt": [name, "Arn"]}]
        self.assertIn([{"Ref": fn["Role"]["Fn::GetAtt"][0]}], grants)


def digest_policy(resources, digest):
    """The statements of the digest Lambda's role policy."""
    role = digest["Role"]["Fn::GetAtt"][0]
    return [r["Properties"]["PolicyDocument"]["Statement"] for r in resources
            if r["Type"] == "AWS::IAM::Policy" and {"Ref": role} in r["Properties"]["Roles"]]


if __name__ == "__main__":
    unittest.main()
