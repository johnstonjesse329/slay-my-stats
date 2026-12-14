"""The beta-list guard passes on the repo and catches each way of reading the list to leave runs out."""
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import check_beta_not_filtering as chk  # noqa: E402


class BetaGuard(unittest.TestCase):
    def test_the_repo_is_clean(self):
        self.assertEqual(chk.problems(), [])

    def test_each_read_of_the_list_is_caught(self):
        cases = {
            "a.py": ['runs = [r for r in runs if r["build"] not in policy["beta"]]',
                     'beta = set(p.get("beta") or [])', "if is_beta(build): continue",
                     "if excluded_beta(entry): continue", "if not INCLUDE_BETA: drop()",
                     'runs = [r for r in runs if r.get("versionStatus") == "confirmed"]'],
            "a.js": ["const on = !betaBuilds.has(build);", "DATA.builds.filter(b => !DATA.gameBuilds.builds[b].beta)",
                     "const x = info?.beta;", 'runs.filter(r => r.versionStatus !== "unverified")'],
        }
        with tempfile.TemporaryDirectory() as t:
            for name, lines in cases.items():
                for line in lines:
                    p = Path(t) / name
                    p.write_text(line + "\n", encoding="utf-8")
                    self.assertEqual(len(chk.problems([(name, p)])), 1, line)
                    p.write_text(line + "  # beta-info-ok: label\n" if name.endswith(".py") else line + " // beta-info-ok: label\n",
                                 encoding="utf-8")
                    self.assertEqual(chk.problems([(name, p)]), [], line)


if __name__ == "__main__":
    unittest.main()
