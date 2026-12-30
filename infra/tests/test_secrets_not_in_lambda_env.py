"""Guard: the origin-verify and gamma session secrets never appear in a Lambda's environment.

A real synth of the prod and gamma stacks with dummy secrets; every AWS::Lambda::Function
environment is searched for the secret values (only their SHA-256 fingerprints may be there).
The CloudFront gate function (a CloudFront Function, not a Lambda) and the distribution's
custom header still carry them, as they must.

    infra\\.venv\\Scripts\\python.exe -m unittest infra.tests.test_secrets_not_in_lambda_env
"""
import hashlib
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

INFRA = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(INFRA)]

import aws_cdk as cdk  # noqa: E402
from slay_my_stats import slay_my_stats_stack as stack  # noqa: E402

ORIGIN_SECRET = "DUMMY-origin-secret-" + "o" * 30
GAMMA_SECRET = "DUMMY-gamma-session-" + "g" * 50
CONTEXT = {
    "certificateArn": "arn:aws:acm:us-east-1:111111111111:certificate/prod",  # secrets-ok: dummy
    "hostedZoneId": "Z0PROD", "gammaHostedZoneId": "Z0GAMMA",
    "gammaCertificateArn": "arn:aws:acm:us-east-1:111111111111:certificate/gamma",  # secrets-ok: dummy
    "alertEmail": "alerts@example.test", "gammaAllowedSteamIds": ["76561198000000001"],
    "gammaSessionSecret": GAMMA_SECRET, "originVerifySecret": ORIGIN_SECRET,
    "ownerSteamId": "76561198000000001",
}


def synth_templates(context: dict | None = None) -> dict:
    """The prod and gamma templates for a context; every call returns its own copy.

    Six test files need them, each in its own process. Under tools/run_tests.py SMST_SYNTH_CACHE names a folder
    inside that run's own temp folder, so one process synthesizes and the rest read the result. The folder is
    removed with the run, so no later run can read a stale template. Without the variable every call synthesizes.
    """
    context = context or CONTEXT
    cache = os.environ.get("SMST_SYNTH_CACHE")
    if not cache:
        return _synth(context)
    # CDK_CONTEXT_JSON: cdk.App reads more context from it
    inputs = [str(INFRA), context, os.environ.get("CDK_CONTEXT_JSON")]
    key = hashlib.sha256(json.dumps(inputs, sort_keys=True).encode()).hexdigest()
    Path(cache).mkdir(parents=True, exist_ok=True)
    path = Path(cache) / f"{key}.json"
    with stack._key_lock(path.with_suffix(".lock")):    # the others wait for the one synthesizing
        if not path.exists():
            part = path.with_suffix(".part")
            part.write_text(json.dumps(_synth(context)), encoding="utf-8")
            os.replace(part, path)                       # never a half-written template
    return json.loads(path.read_text(encoding="utf-8"))


def _synth(context: dict) -> dict:
    env = cdk.Environment(account="111111111111", region="us-west-2")
    def noop(_self, output_dir, *_a, **_kw):  # no pip install, no source copies
        Path(output_dir, "placeholder.txt").write_text("x")
        return True
    with tempfile.TemporaryDirectory() as out, \
            patch.object(stack._CopyIngestSources, "try_bundle", noop), \
            patch.object(stack._BuildPickLayer, "try_bundle", noop), \
            patch.object(stack._CopyPickSources, "try_bundle", noop):
        app = cdk.App(context=context, outdir=out)
        names = {"prod": stack.SlayMyStatsStack(app, "ProdUnderTest", env=env),
                 "gamma": stack.SlayMyStatsStack(app, "GammaUnderTest", stage="gamma", env=env)}
        assembly = app.synth()
        return {label: assembly.get_stack_by_name(s.stack_name).template for label, s in names.items()}


class SecretsStayOutOfLambdaEnvironments(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.templates = synth_templates()

    def functions(self, label):
        found = [r for r in self.templates[label]["Resources"].values() if r["Type"] == "AWS::Lambda::Function"]
        self.assertGreaterEqual(len(found), 3, f"{label}: Lambda functions expected in the template")
        return found

    def test_no_secret_value_in_any_lambda_environment(self):
        for label in self.templates:
            for fn in self.functions(label):
                text = json.dumps(fn.get("Properties", {}).get("Environment", {}))
                for secret in (ORIGIN_SECRET, GAMMA_SECRET):
                    self.assertNotIn(secret, text, f"{label}: a Lambda environment holds a secret")

    def test_functions_carry_the_fingerprints_instead(self):
        origin_sha = hashlib.sha256(ORIGIN_SECRET.encode()).hexdigest()
        gamma_sha = hashlib.sha256(GAMMA_SECRET.encode()).hexdigest()
        for label, want in (("prod", [origin_sha]), ("gamma", [origin_sha, gamma_sha])):
            text = json.dumps([fn["Properties"].get("Environment", {}) for fn in self.functions(label)])
            for sha in want:
                self.assertIn(sha, text, f"{label}: fingerprint missing")
        gamma = json.dumps([fn["Properties"].get("Environment", {}) for fn in self.functions("gamma")])
        self.assertIn(stack.GAMMA_SESSION_KEY_PARAM_NAME, gamma)


class OneSynthPerRun(unittest.TestCase):
    def test_a_context_is_synthesized_once_and_every_caller_gets_its_own_copy(self):
        with tempfile.TemporaryDirectory() as d, patch.dict(os.environ, {"SMST_SYNTH_CACHE": d}), \
                patch(f"{__name__}._synth", side_effect=lambda c: {"prod": {"Resources": dict(c)}}) as synth:
            first = synth_templates()
            first["prod"]["Resources"].clear()
            self.assertEqual(synth_templates()["prod"]["Resources"], CONTEXT)
            self.assertEqual(synth.call_count, 1)
            other = {**CONTEXT, "alertEmail": "other@example.test"}
            self.assertEqual(synth_templates(other)["prod"]["Resources"], other)
            self.assertEqual(synth.call_count, 2)


if __name__ == "__main__":
    unittest.main()
