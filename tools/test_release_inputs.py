"""Checks of this repo's own files against the release tools:  python -m pytest tools/test_release_inputs.py

They live outside select_tests.TOOL_TESTS so that a change to a file they read (the CDK stack, run.py, the Lambda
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

import release_run  # noqa: E402

STACK = ROOT / "infra" / "slay_my_stats" / "slay_my_stats_stack.py"
# What ship.rebuild_preview reads, run.py and handler.py, and the script it shares them with.
REBUILD_SCRIPT = TOOLS / "rebuild_profiles.py"


class UploadInputs(unittest.TestCase):
    def test_every_file_the_stack_bundles_is_listed(self):
        src = STACK.read_text(encoding="utf-8")
        named = set(re.findall(r'(?:/ |with_name\()"([\w/]+\.(?:py|json))"', src))
        named |= set(re.findall(r'"((?:tools/)?\w+\.(?:py|json))"', src.split("SYNERGY_SOURCES = [")[1].split("]")[0]))
        ignored = {"card_data.json", "relic_data.json", "power_data.json", "data_provenance.json", "MANIFEST.json",
                   "measured_cards.json", "known_ids.json", "game_version.json", "showcase_synergy.json",
                   "mod_synergy.json", "pick_cards.json", "synergy_in.json",
                   "game_ids.json", "run_ids.json", "potion_data.json", "enchantments_data.json"}
        listed = {Path(p).name for p in release_run.LAMBDA_INPUTS}
        self.assertEqual({Path(n).name for n in named} - ignored - listed, set())


class ScriptDirImports(unittest.TestCase):
    """ship.py and rebuild_profiles.py run as scripts, so only tools/ is on sys.path. Run isolated from a
    temp cwd, the way they really run, so a missing repo-root path entry shows up."""

    def run_isolated(self, code):
        return subprocess.run([sys.executable, "-I", "-c", code], cwd=tempfile.mkdtemp(), capture_output=True, text=True, timeout=120)

    def test_rebuild_preview_resolves_its_imports_from_the_script_dir(self):
        code = (
            "import sys\n"
            f"sys.path.insert(0, {str(ROOT / 'tools')!r})\n"
            f"root = {str(ROOT.resolve())!r}\n"
            "assert root not in [__import__('os').path.realpath(p) for p in sys.path], 'repo root already on sys.path'\n"
            "import ship\n"
            "print(ship.rebuild_preview('gamma', ship.REPO, lambda s: {}))\n"
        )
        p = self.run_isolated(code)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertNotIn("rebuild: unknown", p.stdout)
        self.assertTrue(p.stdout.startswith("  rebuild: "), p.stdout)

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
