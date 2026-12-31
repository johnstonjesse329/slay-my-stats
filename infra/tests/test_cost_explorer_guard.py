"""Cost Explorer costs $0.01 a request: no tool asks it unless --cost-explorer is given."""
import ast
import contextlib
import io
import sys
import unittest
import unittest.mock
from pathlib import Path

TOOLS = Path(__file__).resolve().parent.parent.parent / "tools"
sys.path.insert(0, str(TOOLS))
import apply_agent_readonly  # noqa: E402
import s3_burst_report  # noqa: E402

# (file, top-level function) that may ask, each behind the flag and covered by a run below
GATED = {("apply_agent_readonly.py", "check"), ("s3_burst_report.py", "cost_explorer")}


def callers(source):
    """The top-level functions that name the call: an attribute, a getattr string or the CLI form."""
    found = set()
    for top in ast.parse(source).body:
        if isinstance(top, ast.Expr):
            continue  # the module docstring
        for node in ast.walk(top):
            text = node.value if isinstance(node, ast.Constant) and isinstance(node.value, str) else ""
            if (isinstance(node, ast.Attribute) and node.attr == "get_cost_and_usage"
                    or text in ("get_cost_and_usage", "get-cost-and-usage")):
                found.add(getattr(top, "name", "<module>"))
    return found


class Guard(unittest.TestCase):
    def test_only_the_gated_functions_ask(self):
        found = {(p.relative_to(TOOLS).as_posix(), f) for p in TOOLS.rglob("*.py")
                 if not p.name.startswith("test_") for f in callers(p.read_text(encoding="utf-8-sig"))}
        self.assertEqual(found, GATED)

    def test_planted_calls_are_seen(self):
        for source in ("def f(ce):\n    ce.get_cost_and_usage()\n",
                       "def f(ce):\n    getattr(ce, 'get_cost_and_usage')()\n",
                       "def f():\n    run(['aws', 'ce', 'get-cost-and-usage'])\n"):
            self.assertEqual(callers(source), {"f"}, source)


class Flag(unittest.TestCase):
    """boto3 is faked: every client is one mock, so a Cost Explorer call shows up on it."""

    def asked(self, main, argv):
        boto = unittest.mock.MagicMock()
        client = boto.client.return_value
        boto.Session.return_value.client.return_value = client
        client.get_paginator.return_value.paginate.return_value = []  # no access logs
        client.get_cost_and_usage.return_value = {"ResultsByTime": []}
        out = io.StringIO()
        with unittest.mock.patch.dict(sys.modules, {"boto3": boto}), \
                unittest.mock.patch.object(apply_agent_readonly, "boto3", boto), contextlib.redirect_stdout(out):
            try:
                main(argv)
            except SystemExit:
                pass  # the fake allows the secret probes, and --help exits
        return client.get_cost_and_usage.call_count, out.getvalue()

    def test_burst_report(self):
        for argv, calls in ((["--site", "prod"], 0), (["--site", "prod", "--cost-explorer"], 1)):
            self.assertEqual(self.asked(s3_burst_report.main, argv)[0], calls, argv)

    def test_agent_check(self):
        for argv, calls in ((["--check"], 0), (["--check", "--cost-explorer"], 1)):
            self.assertEqual(self.asked(apply_agent_readonly.main, argv)[0], calls, argv)

    def test_abbreviated_flag_does_not_ask(self):
        for main, argv in ((s3_burst_report.main, ["--site", "prod", "--cost"]),
                           (apply_agent_readonly.main, ["--check", "--cost"])):
            with contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(self.asked(main, argv)[0], 0, argv)

    def test_help_says_the_price(self):
        for main in (s3_burst_report.main, apply_agent_readonly.main):
            self.assertIn("$0.01 a request", " ".join(self.asked(main, ["--help"])[1].split()))


if __name__ == "__main__":
    unittest.main()
