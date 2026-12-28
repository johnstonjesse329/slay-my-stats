"""The run page's and the Overview's Jump to bars list every section under them, in page order.

A section added to #detail-content without a button is how Run records and
Suggestions went missing from the bar; this fails until the two match.
"""
import unittest
from html.parser import HTMLParser
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "source", "track", "wbr"}
# Direct children of #detail-content that are not sections of the page.
NOT_SECTIONS = {"detail-run-line"}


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
        nav = ('<nav class="detail-section-nav"><button data-section="a">A</button>'
               '<button data-section="b">B</button></nav>')
        wrap = lambda body: f'<div id="detail-content">{nav}{body}</div><div id="after"></div>'
        ok = '<div id="a" tabindex="-1"><p><img src="x">text</p></div><section id="b" tabindex="-1"></section>'
        self.assertEqual(problems(wrap(ok)), [])
        self.assertTrue(any("#c has no Jump to button" in p for p in problems(wrap(ok + '<div id="c" tabindex="-1"></div>'))))
        self.assertTrue(any("tabindex" in p for p in problems(wrap(ok.replace(' tabindex="-1"></section>', "></section>")))))
        self.assertTrue(any("not a section" in p for p in problems(wrap('<div id="a" tabindex="-1"></div>'))))
        swapped = '<section id="b" tabindex="-1"></section><div id="a" tabindex="-1"></div>'
        self.assertTrue(any("differs from page order" in p for p in problems(wrap(swapped))))

    def test_every_target_has_a_heading_with_its_button_text(self):
        """Landing on a Jump to target must show a heading that says what the button said."""
        # Where each section's first heading is written (the JS that renders it, or run.py's markup).
        where = {
            "detail-run-header": "js/run-detail.js", "detail-synergies": "js/card-face.js", "detail-deck-relics": "js/card-face.js",
            "detail-whatif": "js/whatif.js", "detail-timeline": "js/run-detail.js",
            "detail-maps": "js/run-detail.js", "detail-records": "js/run-records.js",
            "detail-help": "js/run-help.js", "detail-floor-charts": "run.py",
        }
        run_py = (REPO / "run.py").read_text(encoding="utf-8")
        page = parse(run_py[run_py.index('<div id="detail-content"'):run_py.index("<!-- end #page-detail -->")])
        for ident, label in page.buttons:
            self.assertIn(ident, where, f"#{ident}: say which source file writes its heading")
            source = (REPO / where[ident]).read_text(encoding="utf-8")
            if ident == "detail-help":    # js/run-help.js takes its title from HELP_WORDS
                self.assertIn(f'title: "{label.strip()}"', source)
                self.assertIn("<h2>${HELP_WORDS.title}", source)
                continue
            # A button may carry a count after " · " (Synergies · 3): the heading is the part before it.
            text = label.strip().split(" · ")[0]
            self.assertRegex(source, rf"<h2[^>]*>{text}\s*(<|\n|$)",
                             f'#{ident} has no <h2> reading "{text}" in {where[ident]}')
        # The heading is the first thing in the section it names.
        card = (REPO / "js" / "card-face.js").read_text(encoding="utf-8")
        self.assertRegex(card, r'getElementById\("detail-deck-relics"\)\.innerHTML = `\s*<section class="chart-box"[^>]*>\s*<h2>Final deck</h2>')
        # The Synergies heading opens the explorer, which fills its own section after the deck's.
        self.assertRegex(card, r'head = only \? [^\n]*\n\s*: `<h2>Synergies</h2>')
        self.assertIn('return only ? explorer : `<div class="chart-box">${explorer}</div>`', card)
        self.assertRegex(card, r'getElementById\("detail-synergies"\)\.innerHTML = renderDeckLinksHtml')
        detail = (REPO / "js" / "run-detail.js").read_text(encoding="utf-8")
        self.assertRegex(detail, r'getElementById\("detail-run-header"\)\.innerHTML = `\s*<h2[^>]*>Run summary</h2>')
        self.assertIn('const html = `<section class="chart-box" aria-label="Timeline"><h2>Timeline</h2>`', detail)
        self.assertRegex(run_py, r'<section id="detail-floor-charts"[^>]*>\s*<h2[^>]*>Floor charts</h2>')


# ---- Overview ----
# A group heading owns the boxes after it (Run statistics: its table; By ascension: both charts of its
# row; Choices and Fights: their charts). Each Jump to button lands on such a heading, or on a box
# whose own title is the button text (Time played, OP runs).
OWNED_BOXES = {"overview-ascensions": 1, "overview-run-stats": 1, "overview-drafting-help": 1,
               "overview-run-readings": 1, "overview-synergies-head": 1, "overview-by-month": 1,
               "overview-by-ascension": 2, "overview-choices": 99, "overview-fights": 99}
# Boxes that carry their own title instead of a group heading.
TITLED_BOXES = {"overview-time", "op-board"}
# Hidden while empty: its button is hidden with it (js/jump-bar.js syncOverviewJump).
# Group headings over boxes that every filter leaves shown (their code never hides them), checked
# in the built page under all modes, Daily only and no modes.
ALWAYS_SHOWN = {"overview-ascensions", "overview-run-stats", "overview-synergies-head", "overview-by-month",
                "overview-by-ascension", "overview-choices", "overview-fights"}
MAY_BE_HIDDEN = {"asc-readings-chart", "op-board"}


class _Overview(HTMLParser):
    """The Overview's Jump to buttons and its sections: group headings and chart boxes, either
    directly in #page-overview or one level down in a .grid-N row."""

    def __init__(self):
        super().__init__()
        self.depth = None
        self.in_nav = False
        self.button = None
        self.buttons = []
        self.items = []            # (id, attrs, hidden) in page order
        self.row_depth = None
        self.texts = {}            # id -> text of its heading (group heading) or first h2/h3 (box)
        self.cur = None
        self.cap = None
        self.row_ids = []          # ids of boxes inside the current grid row
        self.in_row = set()        # ids of boxes that share a grid row with another

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        cls = (attrs.get("class") or "").split()
        if self.depth is None:
            if attrs.get("id") == "page-overview":
                self.depth = 0
            return
        if self.in_nav and "data-section" in attrs:
            self.button = [attrs["data-section"], ""]
        top_level = self.depth == 0 or (self.depth == 1 and self.row_depth == 1)
        if self.depth == 0 and "detail-section-nav" in cls:
            self.in_nav = True
        elif top_level and ("chart-box" in cls or "group-head" in cls):
            self.items.append((attrs.get("id"), attrs, "group-head" in cls))
            if self.depth == 1:
                self.row_ids.append(attrs.get("id"))
            self.cur = attrs.get("id")
            if "group-head" in cls:
                self.cap = self.cur
                self.texts[self.cur] = ""
        elif self.depth == 0 and any(c.startswith("grid-") for c in cls):
            self.row_depth = 1
        elif tag in ("h2", "h3") and self.cur and self.cur not in self.texts:
            self.cap = self.cur
            self.texts[self.cur] = ""
        if tag not in VOID:
            self.depth += 1

    def handle_data(self, data):
        if self.button:
            self.button[1] += data
        if self.cap:
            self.texts[self.cap] += data

    def handle_endtag(self, tag):
        if self.depth is None or tag in VOID:
            return
        if self.cap and tag in ("h2", "h3"):
            self.cap = None
        if self.button and tag == "button":
            self.buttons.append(tuple(self.button))
            self.button = None
        if self.depth == 1 and self.row_depth == 1:
            if len(self.row_ids) > 1:
                self.in_row.update(i for i in self.row_ids if i)
            self.row_ids = []
        self.depth -= 1
        if self.depth == 0:
            self.in_nav = False
            self.row_depth = None
        if self.depth < 0:
            self.depth = None


def overview_problems(html):
    page = _Overview()
    page.feed(html)
    found, sections, owned = [], [], 0
    for ident, attrs, is_head in page.items:
        if owned > 0 and not is_head:
            owned -= 1
            continue
        owned = OWNED_BOXES.get(ident, 0)
        sections.append((ident, attrs))
    for ident, attrs in sections:
        if not ident:
            found.append(f"an Overview section has no id: {attrs}")
        elif attrs.get("tabindex") != "-1":
            found.append(f'#{ident} needs tabindex="-1" so its Jump to button can focus it')
    ids = [i for i, _ in sections if i]
    listed = [s for s, _ in page.buttons]
    for ident in ids:
        if ident not in listed:
            found.append(f"#{ident} has no Jump to button")
    for ident in listed:
        if ident not in ids:
            found.append(f"Jump to button points at #{ident}, which is not an Overview section")
    if not found and listed != ids:
        found.append(f"Jump to order {listed} differs from page order {ids}")
    heads = {i for i, _, is_head in page.items if is_head}
    for ident, label in page.buttons:
        if not label.strip():
            found.append(f"Jump to button for #{ident} has no label")
        elif ident in heads or (ident in TITLED_BOXES and ident in page.texts):
            title = " ".join(page.texts.get(ident, "").split())
            if title != label.strip():
                found.append(f'Jump to "{label.strip()}" lands on #{ident}, whose heading reads "{title}"')
        elif ident in TITLED_BOXES:
            pass                     # filled in by js/op-board.js: checked in test_titled_boxes
        elif ident in ids:
            found.append(f'Jump to "{label.strip()}" lands on #{ident}, which is not a group heading')
    if len(set(listed)) != len(listed):
        found.append("two Jump to buttons point at the same section")
    for ident in listed:
        if ident in page.in_row:
            found.append(f"#{ident} shares a grid row with another section: give the row one group heading above it")
    return found, page


class OverviewT(unittest.TestCase):
    def test_overview(self):
        source = (REPO / "run.py").read_text(encoding="utf-8")
        html = source[source.index('<div id="page-overview"'):source.index("<!-- end #page-overview -->")]
        found, page = overview_problems(html)
        self.assertGreaterEqual(len(page.buttons), 11, "Overview Jump to bar not found in run.py")
        self.assertEqual(found, [])

    def test_titled_boxes(self):
        ops = (REPO / "js" / "op-board.js").read_text(encoding="utf-8")
        self.assertIn('heading: "OP runs"', ops)
        self.assertIn("<h3>${OP_BOARD_TEXT.heading}</h3>", ops)

    def test_hidden_heading_follows_its_section(self):
        source = (REPO / "run.py").read_text(encoding="utf-8")
        self.assertRegex(source, r'id="overview-run-readings"[^>]*data-follows="asc-readings-chart"[^>]*hidden>')

    def test_every_group_heading_is_covered(self):
        """A group heading hides with the box under it: it owns a box that is always shown, or
        names (data-follows) the boxes that may hide, and hides when all of them are."""
        import re
        source = (REPO / "run.py").read_text(encoding="utf-8")
        html = source[source.index('<div id="page-overview"'):source.index("<!-- end #page-overview -->")]
        heads = re.findall(r'<h2 class="group-head" id="([^"]+)"([^>]*)>', html)
        self.assertGreaterEqual(len(heads), 9)
        for ident, rest in heads:
            follows = re.search(r'data-follows="([^"]+)"', rest)
            if follows:
                for owner in follows.group(1).split():
                    self.assertIn(f'id="{owner}"', html, f"#{ident} follows #{owner}, which does not exist")
            else:
                self.assertIn(ident, ALWAYS_SHOWN, f"#{ident} sits over boxes that may be hidden? add data-follows, or list it in ALWAYS_SHOWN once checked")
        for ident in ALWAYS_SHOWN:
            self.assertIn(f'id="{ident}"', html)
        self.assertIn('data-follows="helpWinBox"', html)
        jump = (REPO / "js" / "jump-bar.js").read_text(encoding="utf-8")
        self.assertIn("dataset.follows.split", jump)

    def test_hideable_sections_exist(self):
        source = (REPO / "run.py").read_text(encoding="utf-8")
        for ident in MAY_BE_HIDDEN:
            self.assertIn(f'id="{ident}"', source)

    def test_catches_drift(self):
        nav = '<nav class="detail-section-nav"><button data-section="a">A</button><button data-section="b">B</button></nav>'
        ok = '<h2 class="group-head" id="a" tabindex="-1">A</h2><div class="grid-1"><h2 class="group-head" id="b" tabindex="-1">B</h2></div>'
        wrap = lambda body: f'<div id="page-overview">{nav}{body}</div>'
        self.assertEqual(overview_problems(wrap(ok))[0], [])
        extra = ok + '<div class="grid-2"><div class="chart-box" id="c" tabindex="-1"></div></div>'
        self.assertTrue(any("heading reads" in p for p in overview_problems(wrap(ok.replace(">B<", ">Bee<")))[0]))
        pair = '<div class="grid-2"><div class="chart-box" id="c" tabindex="-1"></div><div class="chart-box" id="d" tabindex="-1"></div></div>'
        nav2 = '<nav class="detail-section-nav"><button data-section="c">C</button><button data-section="d">D</button></nav>'
        self.assertTrue(any("shares a grid row" in p for p in overview_problems(f'<div id="page-overview">{nav2}{pair}</div>')[0]))
        self.assertTrue(any("#c has no Jump to button" in p for p in overview_problems(wrap(extra))[0]))
        self.assertTrue(any("no id" in p for p in overview_problems(wrap(ok + '<div class="chart-box"></div>'))[0]))


if __name__ == "__main__":
    unittest.main()
