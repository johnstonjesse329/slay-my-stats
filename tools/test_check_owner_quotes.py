"""The owner-quote check (tools/check_owner_quotes.py).

    python tools/test_check_owner_quotes.py
"""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import check_owner_quotes as c  # noqa: E402

# Built from pieces so this file passes its own check.
WORD = "own" + "er"
BAD = f"// Red is kept for the cards never worth suggesting ({WORD}, 2026-12-06: \"Red reserved for straight up dumb stuff\")"
GOOD = "// Red is kept for the cards never worth suggesting."


class Lines(unittest.TestCase):
    def test_example_fails_and_cleaned_line_passes(self):
        self.assertTrue(c.is_hit(BAD))
        self.assertFalse(c.is_hit(GOOD))

    def test_other_forms(self):
        for line in (f"{WORD.capitalize()}, 2026-12-08: \"No bars\"", f"the {WORD} said yes", f"{WORD} confirmed it",
                     f"the {WORD}'s ruling", f"{WORD} approved \"Show all N fights\"", "he " + "asked for it"):
            self.assertTrue(c.is_hit(line), line)

    def test_legitimate_uses_pass(self):
        for line in (f"ask the {WORD} to map it", f"{WORD}-approved build mappings", f'{{"{WORD}": {WORD}, "slugs": []}}',
                     f"base.{WORD.capitalize()}.Creature", f"{WORD}SteamId = \"x\"", f"t['{WORD}']", f"The {WORD} is told when it fails.",
                     f"2026-12-08, partners-extras: approved. {WORD} calls stay open"):
            self.assertFalse(c.is_hit(line), line)


class CodeKey(unittest.TestCase):
    def test_an_object_key_passes(self):
        for line in (f'const W = {{ title: "32.4%", {WORD}: "12.2%", type: "7.4%" }};', f'    {WORD}: "partners",',
                     f"{{{WORD}: 'x'}}"):
            self.assertFalse(c.is_hit(line), line)

    def test_a_quote_is_still_caught(self):
        for line in (f'{WORD}: "No bars",', f'// {WORD}: "Never"', f'{{ {WORD}: "12%" }}  // the {WORD} said so',
                     f'x, {WORD}: "Show all fights" }}'):
            self.assertTrue(c.is_hit(line), line)


    def test_the_key_exemption_does_not_hide_a_remark(self):
        for line in (f'Shipped, {WORD}: "yes", 2026-12-28', f'- x, {WORD}: "no!", so cut',
                     f'Bars, {WORD}: "Never!", then', f'{WORD}: "2026-12-30",'):
            self.assertTrue(c.is_hit(line), line)


class LocalOnly(unittest.TestCase):
    def test_steering_paths(self):
        for p in ("CLAUDE.md", "AGENTS.md", ".claude/agents/slay-feedback.md", "sub/CLAUDE.md",
                  "docs/review/x-proof.md"):
            self.assertTrue(c.is_local_only(p), p)
        for p in (".claude/settings.json", "README.md", "docs/CLAUDE_notes.md", "docs/review-board.md"):
            self.assertFalse(c.is_local_only(p), p)


if __name__ == "__main__":
    unittest.main()
