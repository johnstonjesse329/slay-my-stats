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
            self.assertEqual(budget["BudgetLimit"], {"Amount": 3 if stage == "gamma" else 5, "Unit": "USD"})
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


class RebuildHeadroom(unittest.TestCase):
    def test_the_coordinator_stays_under_the_worker_limit(self):
        from test_secrets_not_in_lambda_env import synth_templates, stack
        for stage, template in synth_templates().items():
            with self.subTest(stage=stage):
                functions = {r["Properties"].get("Handler"): r["Properties"] for r in template["Resources"].values()
                             if r["Type"] == "AWS::Lambda::Function"}
                limit = functions["handler.rebuild_worker_handler"]["ReservedConcurrentExecutions"]
                value = functions["handler.rebuild_handler"]["Environment"]["Variables"]["REBUILD_PARALLEL"]
                self.assertEqual(value, str(limit - stack.REBUILD_HEADROOM))
                self.assertTrue(0 < stack.REBUILD_HEADROOM < limit)


class UploadCheckAccount(unittest.TestCase):
    """gammaUploadCheckSteamId reaches gamma's upload function only, and only if it is a synthetic allowed ID."""

    CHECK_ID = "76561190000000001"  # secrets-ok: synthetic, below the real account range

    def synth(self, check_id, allowed=True):
        from test_secrets_not_in_lambda_env import CONTEXT, synth_templates
        ids = CONTEXT["gammaAllowedSteamIds"] + ([check_id] if allowed else [])
        return synth_templates({**CONTEXT, "gammaAllowedSteamIds": ids, "gammaUploadCheckSteamId": check_id})

    @staticmethod
    def values(template):
        envs = [r["Properties"].get("Environment", {}).get("Variables", {})
                for r in template["Resources"].values() if r["Type"] == "AWS::Lambda::Function"]
        return [env["UPLOAD_CHECK_STEAM_ID"] for env in envs if "UPLOAD_CHECK_STEAM_ID" in env]

    def test_gamma_gets_it_and_prod_does_not(self):
        templates = self.synth(self.CHECK_ID)
        self.assertEqual(self.values(templates["gamma"]), [self.CHECK_ID])
        self.assertEqual(self.values(templates["prod"]), [])

    def test_no_key_means_no_variable(self):
        from test_secrets_not_in_lambda_env import synth_templates
        for template in synth_templates().values():
            self.assertEqual(self.values(template), [])

    def test_synth_refuses_a_bad_id(self):
        cases = [("123", False, "SteamID64"), ("", False, "SteamID64"),
                 ("76561197960265728", True, "synthetic"),  # secrets-ok: a range bound
                 ("76561198000000001", True, "synthetic"),  # secrets-ok: dummy
                 (self.CHECK_ID, False, "gammaAllowedSteamIds")]
        for check_id, allowed, message in cases:
            with self.subTest(check_id=check_id, allowed=allowed):
                with self.assertRaisesRegex(ValueError, f"gammaUploadCheckSteamId.*{message}"):
                    self.synth(check_id, allowed)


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


class BenchmarkMemory(unittest.TestCase):
    def test_the_benchmark_has_2048_mb(self):
        from test_secrets_not_in_lambda_env import synth_templates
        [fn] = [r["Properties"] for r in synth_templates()["prod"]["Resources"].values()
                if r["Type"] == "AWS::Lambda::Function" and r["Properties"].get("Handler") == "benchmark.refresh"]
        self.assertEqual(fn["MemorySize"], 2048)


def digest_policy(resources, digest):
    """The statements of the digest Lambda's role policy."""
    role = digest["Role"]["Fn::GetAtt"][0]
    return [r["Properties"]["PolicyDocument"]["Statement"] for r in resources
            if r["Type"] == "AWS::IAM::Policy" and {"Ref": role} in r["Properties"]["Roles"]]


if __name__ == "__main__":
    unittest.main()
