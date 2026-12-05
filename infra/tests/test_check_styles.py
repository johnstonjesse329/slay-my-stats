"""tools/check_styles.py: which font sizes pass, phone-block detection, and the live tree."""
import importlib.util
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
# Loaded by path: putting tools/ on sys.path would shadow infra/tests' own test_*.py
# with tools/ files of the same name when the whole folder is discovered.
_spec = importlib.util.spec_from_file_location("check_styles", REPO / "tools" / "check_styles.py")
cs = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(cs)


def scan(css):
    with tempfile.TemporaryDirectory() as d:
        root = Path(d)
        path = root / "x.css"
        path.write_text(css, encoding="utf-8")
        old = cs.ROOT
        cs.ROOT = root
        try:
            return cs.scan_css(path)
        finally:
            cs.ROOT = old


class T(unittest.TestCase):
    def test_judge(self):
        self.assertIsNone(cs.judge("var(--fs-sm)", narrow=False))
        self.assertIsNone(cs.judge("inherit", narrow=False))
        self.assertIn("not a type-scale token", cs.judge("0.9rem", narrow=False))
        self.assertIn("unknown token", cs.judge("var(--fs-xxl)", narrow=False))
        self.assertIn("below the floor", cs.judge("12px", narrow=True))
        self.assertIn("below the floor", cs.judge("0.7rem", narrow=False))
        self.assertIsNone(cs.judge("0.9rem", narrow=True))    # 14.4px in a phone block
        self.assertIn("below the floor", cs.judge("0.85rem", narrow=True))  # 13.6px
        self.assertIsNone(cs.judge("1.1em", narrow=True))
        self.assertIsNotNone(cs.judge("0.9em", narrow=True))  # can't prove it clears the floor

    def test_narrow_blocks(self):
        self.assertTrue(cs._prelude_is_narrow("@media (max-width: 700px)"))
        self.assertTrue(cs._prelude_is_narrow("@media (max-width: 700px), (orientation: landscape) and (max-height: 500px)"))
        self.assertTrue(cs._prelude_is_narrow("@container (max-width: 19rem)"))
        self.assertFalse(cs._prelude_is_narrow("@media (max-width: 1200px)"))
        self.assertFalse(cs._prelude_is_narrow("@media (max-width: 999px), (max-height: 599px)"))  # a tablet branch
        self.assertFalse(cs._prelude_is_narrow("@media (min-width: 900px)"))
        self.assertFalse(cs._prelude_is_narrow("@media (hover: none)"))

    def test_scan_css(self):
        css = """/* font-size: 9px in a comment is ignored */
.a { color: red; font-size: 0.9rem; }
.b { font-size: var(--fs-md); }
@media (max-width: 700px) { .c { font-size: 0.9rem; } .d { font-size: 11px; } }
@media (min-width: 1000px) { .e { font: 600 1.1rem/1.2 serif; } }
.f { font: inherit; }
"""
        found = scan(css)
        self.assertEqual(len(found), 3, found)
        self.assertTrue(found[0].startswith("x.css:2: .a "))
        self.assertIn(".d", found[1])
        self.assertIn(".e", found[2])

    def test_scan_inline(self):
        js = (":host{font:12px/1.45 system-ui;}\n"
              ":host{font:var(--fs-sm)/1.45 system-ui;}\n"
              "el.style.fontSize = x; s = `.a{font-size:11px}`;\n"
              ".b{font-size:${size}px}\n")
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            path = root / "x.js"
            path.write_text(js, encoding="utf-8")
            old = cs.ROOT
            cs.ROOT = root
            try:
                found = cs.scan_inline(path)
            finally:
                cs.ROOT = old
        self.assertEqual(len(found), 2, found)
        self.assertTrue(found[0].startswith("x.js:1: "), found)
        self.assertTrue(found[1].startswith("x.js:3: "), found)

    def test_tree_passes(self):
        self.assertEqual(cs.main(), 0)


if __name__ == "__main__":
    unittest.main()
