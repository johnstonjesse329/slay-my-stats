"""tools/after_data_change.py: it starts the daily data check task and only warns when it cannot. The task is
never started here: subprocess is faked."""
import contextlib
import io
import os
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

import after_data_change  # noqa: E402


class Start(unittest.TestCase):
    def go(self, **fake):
        said = io.StringIO()
        with mock.patch.object(subprocess, "run", **fake) as run, contextlib.redirect_stderr(said), \
                mock.patch.dict(os.environ), contextlib.redirect_stdout(io.StringIO()):
            os.environ.pop("PYTEST_CURRENT_TEST", None)   # subprocess is faked above
            return after_data_change.start(), run, said.getvalue()

    def test_under_pytest_nothing_is_started(self):
        with mock.patch.object(subprocess, "run") as run, \
                mock.patch.dict(os.environ, {"PYTEST_CURRENT_TEST": "x"}):
            self.assertFalse(after_data_change.start())
        run.assert_not_called()

    def test_it_starts_the_task(self):
        ok, run, said = self.go(return_value=mock.Mock(returncode=0))
        self.assertTrue(ok)
        self.assertEqual(run.call_args.args[0], ["schtasks", "/run", "/tn", "SlayMyStats daily data check"])
        self.assertEqual(said, "")

    def test_a_refusal_or_a_crash_warns_and_does_not_raise(self):
        for fake in ({"return_value": mock.Mock(returncode=1, stderr="no such task", stdout="")},
                     {"side_effect": FileNotFoundError("schtasks")},
                     {"side_effect": subprocess.TimeoutExpired("schtasks", 30)}):
            ok, _, said = self.go(**fake)
            self.assertFalse(ok)
            self.assertIn("NOT started", said)


if __name__ == "__main__":
    unittest.main()
