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

    def test_popup_sizing_selectors(self):
        self.assertTrue(cs.targets_popup_root(".floor-tip"))
        self.assertTrue(cs.targets_popup_root(".floor-tip.docked"))
        self.assertTrue(cs.targets_popup_root(".floor-tip:not(.docked):has(.ft-party-player, .ft-party-overall)"))
        self.assertTrue(cs.targets_popup_root(".run-boon-wrap .relic-tooltip-wrap"))
        self.assertTrue(cs.targets_popup_root(".a, .chart-tooltip.chart-tooltip-rich"))
        self.assertFalse(cs.targets_popup_root(".floor-tip table"))
        self.assertFalse(cs.targets_popup_root(".floor-tip > .ft-row"))
        self.assertFalse(cs.targets_popup_root(".card:has(.floor-tip)"))
        self.assertFalse(cs.targets_popup_root(".floor-tip::before"))
        self.assertFalse(cs.targets_popup_root(".floor-tip-note"))

    def test_popup_sizing_block(self):
        css = """.floor-tip { max-width: 90vw; color: red; }
.floor-tip.docked { overflow: auto; height: auto; max-height: auto; }
.floor-tip.clipped { overflow-y: hidden; max-width: none }
.floor-tip table { max-width: 10px; overflow: hidden; }
.floor-tip::before { height: 12px; }
@media (max-width: 640px) { .node-tooltip:has(.x) { max-height: 88vh } }
/* popup-sizing:start */
.floor-tip { max-width: 90vw; }
@media (max-width: 640px) { .node-tooltip { max-height: 88vh } }
/* popup-sizing:end */
.floor-tip { max-height: 5px; }
"""
        found = scan(css)
        lines = [f.split(": ")[0] for f in found]
        # outside the block: max-width, overflow (height/max-height: auto is fine), the variant's
        # overflow-y and max-width, the :has rule in the media query, the last rule
        self.assertEqual(lines, ["x.css:1", "x.css:2", "x.css:3", "x.css:3", "x.css:6", "x.css:11"], found)
        self.assertIn("popup-sizing", found[0])

    def _scan_cards(self, name, text, fn):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            path = root / name
            path.write_text(text, encoding="utf-8")
            old = cs.ROOT
            cs.ROOT = root
            try:
                return getattr(cs, fn)(path)
            finally:
                cs.ROOT = old

    def test_card_css_sizes(self):
        good = """:root { --card-s: 64px; --card-xl: 216px; }
.cardface-m { width: var(--card-m); }
.deck-tile-row .cardface { width: 100%; }
.cards-thumb-wrap .cardface { width: var(--cards-thumb-w); }
.cards-thumb-wrap { --cards-thumb-w: var(--card-m); }
.opb-card { width: var(--card-l); }
.other img { width: 120px; }
.floor-tip .ft-card { width: min(var(--card-xl), 24vh); max-width: 100%; }
"""
        self.assertEqual(self._scan_cards("x.css", good, "scan_card_css"), [])
        for bad in (".deck .cardface { width: 232px; }",
                    ".deck .cardface { width: clamp(166px, 38vw, 232px); }",
                    "@media (max-width: 560px) { .deck .cardface { width: 100% !important; } }",
                    ".opb-card { width: 142px; }",
                    ".opb-card { width: min(var(--card-l), 20vh); }",   # a viewport cap is for hover boxes only
                    ".floor-tip .ft-card { width: 190px; }",
                    ".whatif-box { --whatif-card-w: 96px; }",
                    ".x { --card-m: 90px; }"):
            self.assertEqual(len(self._scan_cards("x.css", bad, "scan_card_css")), 1, bad)

    def test_card_js_sizes(self):
        ok = ('a = renderCardFace(c.id, c.upgrade, "xl", { props: c.props });' + chr(10)
              + 'function renderCardFace(id, upgrade = 0, size = "l", opts = {}) {')
        self.assertEqual(self._scan_cards("x.js", ok, "scan_card_inline"), [])
        for bad in ('renderCardFace(id, 0, 190)', 'renderCardFace(id, 0, "var(--nt-card-w)")', 'renderCardFace(id, 0)',
                    'renderCardFace(id, 0, size)', 'x = `<img class="cardface" style="width:120px">`',
                    'w = cardFaceWidth(150, 210)'):
            self.assertEqual(len(self._scan_cards("x.js", bad, "scan_card_inline")), 1, bad)

    def test_tree_passes(self):
        self.assertEqual(cs.main(), 0)


class RootClosest(unittest.TestCase):
    def run_scan(self, js, root_js="document.body.dataset.page = page;"):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            (root / "nav.js").write_text(root_js, encoding="utf-8")
            (root / "x.js").write_text(js, encoding="utf-8")
            names = cs.root_data_names([root / "nav.js"])
            old = cs.ROOT
            cs.ROOT = root
            try:
                return cs.scan_root_closest(root / "x.js", names)
            finally:
                cs.ROOT = old

    def test_bare_collision_fails(self):
        out = self.run_scan('const go = e.target.closest("[data-page]");\nif (go) {}\n')
        self.assertEqual(len(out), 1)
        self.assertIn("x.js:1", out[0])

    def test_scoped_with_contains_passes(self):
        self.assertEqual(self.run_scan("const go = e.target.closest('[data-page]');\nif (go && box.contains(go)) {}\n"), [])

    def test_unrelated_name_passes(self):
        self.assertEqual(self.run_scan('const t = e.target.closest("[data-goto-page]");\n'), [])

    def test_set_attribute_source(self):
        js = 'const go = e.target.closest("[data-mode]");\n'
        self.assertEqual(len(self.run_scan(js, 'document.documentElement.setAttribute("data-mode", m);')), 1)
        self.assertEqual(len(self.run_scan(js, "document.body.dataset.mode = m;")), 1)

    def test_camel_case_is_kebab(self):
        js = 'const go = e.target.closest("[data-view-mode]");\n'
        self.assertEqual(len(self.run_scan(js, "document.body.dataset.viewMode = m;")), 1)


if __name__ == "__main__":
    unittest.main()
