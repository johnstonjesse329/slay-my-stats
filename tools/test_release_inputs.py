"""Checks of this repo's own files against the deploy tools:  python -m pytest tools/test_release_inputs.py

They live outside select_tests.TOOL_TESTS so that a change to a file they read (run.py, the Lambda
handler) still picks them when no workflow tool changed."""
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

TOOLS = Path(__file__).resolve().parent
ROOT = TOOLS.parent
sys.path.insert(0, str(TOOLS))

# The rebuild script deploy.py runs.
REBUILD_SCRIPT = TOOLS / "rebuild_profiles.py"


class ScriptDirImports(unittest.TestCase):
    """ship.py and rebuild_profiles.py run as scripts, so only tools/ is on sys.path. Run isolated from a
    temp cwd, the way they really run, so a missing repo-root path entry shows up."""

    def run_isolated(self, code):
        return subprocess.run([sys.executable, "-I", "-c", code], cwd=tempfile.mkdtemp(), capture_output=True, text=True, timeout=120)

    def test_rebuild_profiles_imports_from_the_script_dir(self):
        code = (
            "import sys\n"
            f"sys.path.insert(0, {str(ROOT / 'tools')!r})\n"
            f"import {REBUILD_SCRIPT.stem}\n"
            "print('ok')\n"
        )
        p = self.run_isolated(code)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("ok", p.stdout)


if __name__ == "__main__":
    unittest.main()
