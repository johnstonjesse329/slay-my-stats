"""The run page's Jump to bar lists every section under it, in page order.

A section added to #detail-content without a button is how Run records and
Suggestions went missing from the bar; this fails until the two match.
"""
import unittest
from html.parser import HTMLParser
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "source", "track", "wbr"}
# Direct children of #detail-content that are not sections of the page.
NOT_SECTIONS = set()


class _Content(HTMLParser):
    """Collects the Jump to buttons and the direct children of #detail-content."""

    def __init__(self):
        super().__init__()
        self.depth = None          # depth inside #detail-content, None outside it
        self.in_nav = False
        self.button = None
        self.buttons = []          # (section id, label)
        self.children = []         # (id, attrs) of each direct child after the nav

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if self.depth is None:
            if attrs.get("id") == "detail-content":
                self.depth = 0
            return
        if self.depth == 0:
            if "detail-section-nav" in (attrs.get("class") or ""):
                self.in_nav = True
            else:
                self.children.append((attrs.get("id"), attrs))
        if self.in_nav and "data-section" in attrs:
            self.button = [attrs["data-section"], ""]
        if tag not in VOID:
            self.depth += 1

    def handle_data(self, data):
        if self.button:
            self.button[1] += data

    def handle_endtag(self, tag):
        if self.depth is None or tag in VOID:
            return
        if self.button and tag == "button":
            self.buttons.append(tuple(self.button))
            self.button = None
        self.depth -= 1
        if self.depth == 0:
            self.in_nav = False
        if self.depth < 0:
            self.depth = None


def parse(html):
    parser = _Content()
    parser.feed(html)
    return parser


def problems(html):
    page = parse(html)
    found = []
    sections = [(i, a) for i, a in page.children if i not in NOT_SECTIONS]
    for ident, attrs in sections:
        if not ident:
            found.append(f"a child of #detail-content has no id: {attrs}")
        elif attrs.get("tabindex") != "-1":
            found.append(f'#{ident} needs tabindex="-1" so its Jump to button can focus it')
    ids = [i for i, _ in sections if i]
    listed = [s for s, _ in page.buttons]
    for ident in ids:
        if ident not in listed:
            found.append(f"#{ident} has no Jump to button (add one, or list it in NOT_SECTIONS)")
    for ident in listed:
        if ident not in ids:
            found.append(f"Jump to button points at #{ident}, which is not a section of #detail-content")
    if not found and listed != ids:
        found.append(f"Jump to order {listed} differs from page order {ids}")
    for ident, label in page.buttons:
        if not label.strip():
            found.append(f"Jump to button for #{ident} has no label")
    return found


class T(unittest.TestCase):
    def test_run_page(self):
        source = (REPO / "run.py").read_text(encoding="utf-8")
        # Only the run page's markup: the Python around it is not HTML.
        start, end = source.index('<div id="detail-content"'), source.index("<!-- end #page-detail -->")
        html = source[start:end]
        page = parse(html)
        self.assertGreaterEqual(len(page.buttons), 8, "Jump to bar not found in run.py")
        self.assertEqual(problems(html), [])

    def test_catches_drift(self):
        nav = '<nav class="detail-section-nav"><button data-section="a">A</button><button data-section="b">B</button></nav>'
        wrap = lambda body: f'<div id="detail-content">{nav}{body}</div><div id="after"></div>'
        ok = '<div id="a" tabindex="-1"><p><img src="x">text</p></div><section id="b" tabindex="-1"></section>'
        self.assertEqual(problems(wrap(ok)), [])
        self.assertTrue(any("#c has no Jump to button" in p for p in problems(wrap(ok + '<div id="c" tabindex="-1"></div>'))))
        self.assertTrue(any("tabindex" in p for p in problems(wrap(ok.replace(' tabindex="-1"></section>', "></section>")))))
        self.assertTrue(any("not a section" in p for p in problems(wrap('<div id="a" tabindex="-1"></div>'))))
        swapped = '<section id="b" tabindex="-1"></section><div id="a" tabindex="-1"></div>'
        self.assertTrue(any("differs from page order" in p for p in problems(wrap(swapped))))


if __name__ == "__main__":
    unittest.main()
