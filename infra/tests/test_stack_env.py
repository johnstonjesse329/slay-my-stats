"""Guard: every Lambda that can file a feedback note must be told who the admins are.

    infra\\.venv\\Scripts\\python.exe -m unittest discover infra/tests

feedback._create gives each admin in ADMIN_STEAM_IDS a follow row on every new note, which is what
badges the admin. A function with FEEDBACK_TABLE but no ADMIN_STEAM_IDS files notes nobody is told
about (the mod ingest function once did). The read-only digest function is the one exception.
"""
import ast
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


if __name__ == "__main__":
    unittest.main()
