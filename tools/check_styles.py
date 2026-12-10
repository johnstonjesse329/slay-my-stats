"""
Keeps the site on its type scale: fails (exit 1) when
  - a font-size outside a phone/narrow block is not one of the tokens
    var(--fs-xs|sm|md|lg|xl) (dashboard.css :root), or
  - any font-size, phone blocks included, is below --fs-xs (14px), the floor, or
  - text in a character colour, the loss colour or a card-type colour is under 4.5:1 on the surfaces
    it sits on (see check_contrast below), or
  - a pop-up box (POPUP_ROOTS) sets its own size limit (max-height, height,
    max-width, overflow) outside a popup-sizing block, see below.

    python tools/check_styles.py

What it reads: the site's stylesheets (dashboard.css, site/*.css) with their
@media/@container context, plus every `font-size:` written inline in the
page's JS and HTML templates (js/*.js, site/*.js, run.py), which count as
"outside a phone block" because they apply at every width. The rule itself,
and which token is for what, is in AGENTS.md ("Styling").

A phone/narrow block is an @media whose every branch caps the width at 900px
or less (or the height at 600px or less, the landscape-phone case), or any
@container (max-width: ...) query. Inside one, a raw size is fine as long as
it is at least the floor; em/% sizes there must be 1em or more, since the
check can't tell what they resolve to.

Pop-up sizing: a pop-up box's size limits are decided in ONE place, because a
second rule on the same box (a max-height or overflow of its own) once beat the
shared placement in js/ and cut the box off with scrollbars while the window had
room. So any max-height, height (other than auto), max-width, overflow,
overflow-x or overflow-y declared on a selector whose last compound targets a
POPUP_ROOTS class -- the root itself or a variant of it (.floor-tip.docked,
.floor-tip:has(...)), not a descendant (.floor-tip table) -- is an error unless
it sits between the comments
    /* popup-sizing:start */ ... /* popup-sizing:end */
in the stylesheet. Browser check for the result: tools/check_popups.py.

A real exception goes in ALLOW below with the reason beside it. Keep it short:
an entry is for something that is not body text (a glyph, a count inside a
badge, the hero headline), never for "it looked better smaller".
"""
import pathlib, re, sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
CSS_FILES = [ROOT / "dashboard.css", *sorted((ROOT / "site").glob("*.css"))]
INLINE_FILES = [*sorted((ROOT / "js").glob("*.js")), *sorted((ROOT / "site").glob("*.js")), ROOT / "run.py"]

TOKENS = {"xs", "sm", "md", "lg", "xl", "fig", "lead", "sec", "num", "big", "asc", "out", "hero"}
FLOOR_PX = 14.0  # --fs-xs: 0.875rem
NARROW_MAX_WIDTH = 900
NARROW_MAX_HEIGHT = 600

# (file relative to the repo, text the CSS selector -- or, in JS/py, the line --
#  must contain, reason). "*" covers the whole file.
ALLOW = [
    ("site/players.css", ".fb-unread", "unread count inside the 1.15rem gold badge on the Feedback link"),
    ("site/players.css", ".site-brand", "site wordmark, sized to the nav bar rather than to a text level"),
    ("dashboard.css", ".detail-run-sort.asc > span::after", "sort-direction arrow glyph, half the header's size"),
    ("dashboard.css", ".ks-zone b", "zone labels printed inside a 14px-tall bar segment"),
    ("dashboard.css", ".kt-zone", "zone labels printed inside a 14px-tall bar segment"),
    ("dashboard.css", ".synergy-archetype > summary::after", "the +/- expand glyph"),
    ("dashboard.css", ".synergy-flow-arrow", "arrow glyph between the two synergy columns"),
    ("dashboard.css", ".act-map-large-head button", "close (x) glyph on the enlarged act map"),
    ("site/feedback.js", "#close{display:flex", "close (x) glyph in the 30px round button"),
    ("site/feedback.js", "#launcher:not(.sent){width:44px", "pencil glyph of the icon-only phone launcher"),
]

# The root element class of every pop-up box (a box that floats over the page and is placed or
# sized by hand). ADD NEW POP-UP ROOTS HERE, so their size limits are held to the popup-sizing
# block rule; tools/check_popups.py should get a case for the new kind too.
POPUP_ROOTS = {
    "floor-tip",             # the run page's floor box (js/run-detail.js showFloorTip)
    "chart-tooltip",         # shared chart / table-cell / rich card+relic tip (js/tooltip.js)
    "node-tooltip",          # map node tooltip
    "card-tooltip-wrap",     # hover card tooltip on a card tile
    "relic-tooltip-wrap",    # hover relic tooltip
    "card-pop",              # enlarged card beside a hovered card (js/item-tips.js)
    "event-art-preview",     # the Events page's uncropped illustration (js/events-page.js)
    "pb-pop",                # personal-best pop-over (js/render-helpers.js)
    "filter-dropdown-panel", # filter bar dropdown
    "seeds-dropdown",        # seed search suggestions
}
POPUP_PROPS = {"max-height", "height", "max-width", "overflow", "overflow-x", "overflow-y"}
POPUP_BLOCK_RE = re.compile(r"/\*\s*popup-sizing:start\s*\*/.*?/\*\s*popup-sizing:end\s*\*/", re.S)

TOKEN_RE = re.compile(r"^var\(--fs-([a-z]+)\)$")
NUM_RE = re.compile(r"^(\d*\.?\d+)(px|rem|em|%)$")
KEYWORDS = {"inherit", "initial", "unset", "revert"}


def _px(value):
    """A plain px/rem size in px, or None when it isn't one."""
    m = NUM_RE.match(value)
    if not m or m.group(2) not in ("px", "rem"):
        return None
    n = float(m.group(1))
    return n * 16 if m.group(2) == "rem" else n


def _branch_is_narrow(branch):
    for feat, num, unit in re.findall(r"max-(width|height)\s*:\s*(\d*\.?\d+)(px|rem|em)", branch):
        px = float(num) * (16 if unit in ("rem", "em") else 1)
        if feat == "width" and px <= NARROW_MAX_WIDTH:
            return True
        if feat == "height" and px <= NARROW_MAX_HEIGHT:
            return True
    return False


def _prelude_is_narrow(prelude):
    p = prelude.strip()
    if p.startswith("@container"):
        return "max-width" in p
    if p.startswith("@media"):
        branches = [b for b in p[len("@media"):].split(",") if b.strip()]
        return bool(branches) and all(_branch_is_narrow(b) for b in branches)
    return False


def _allowed(rel, where):
    return any(f == rel and (key == "*" or key in where) for f, key, _ in ALLOW)


def judge(value, narrow):
    """Why this font-size value breaks the rule, or None if it's fine."""
    v = value.strip().removesuffix("!important").strip()
    m = TOKEN_RE.match(v)
    if m:
        return None if m.group(1) in TOKENS else f"unknown token {v}"
    if v in KEYWORDS:
        return None
    px = _px(v)
    if px is not None and px < FLOOR_PX:
        return f"{v} is below the floor (--fs-xs, 14px)"
    if not narrow:
        return f"{v} is not a type-scale token"
    if px is not None:
        return None
    m = NUM_RE.match(v)
    if m and m.group(2) in ("em", "%") and float(m.group(1)) >= (1 if m.group(2) == "em" else 100):
        return None
    return f"{v} in a phone block can't be shown to clear the floor; use a token"


def _blank_comments(text):
    # Same length and line breaks, so offsets still map to line numbers.
    return re.sub(r"/\*.*?\*/", lambda m: re.sub(r"[^\n]", " ", m.group(0)), text, flags=re.S)


def _split_top(text, seps):
    """Split text at the separator characters that are not inside (...) or [...]."""
    parts, depth, cur = [], 0, ""
    for ch in text:
        if ch in "([":
            depth += 1
        elif ch in ")]":
            depth -= 1
        if depth == 0 and ch in seps:
            parts.append(cur)
            cur = ""
        else:
            cur += ch
    return parts + [cur]


def targets_popup_root(selector):
    """True when any comma branch of the selector ends in a compound that carries a POPUP_ROOTS
    class (a root or a variant of it, not a descendant of one)."""
    for branch in _split_top(selector, ","):
        compounds = [c for c in _split_top(branch, " >+~\t\n") if c]
        if not compounds:
            continue
        subject = re.sub(r"\([^()]*(?:\([^()]*\)[^()]*)*\)|\[[^\]]*\]", "", compounds[-1])
        if "::" in subject:
            continue  # ::before/::after is a strip or glyph of the box, not the box
        if any(re.search(r"\.%s(?![\w-])" % re.escape(r), subject) for r in POPUP_ROOTS):
            return True
    return False


def popup_sizing_problem(selector, prop, value):
    """Why this declaration must live in a popup-sizing block, or None."""
    if prop not in POPUP_PROPS or value.strip().removesuffix("!important").strip() == "auto" and prop in ("height", "max-height"):
        return None
    return f"{prop} on a pop-up box outside a popup-sizing block" if targets_popup_root(selector) else None


def scan_css(path):
    rel = path.relative_to(ROOT).as_posix()
    raw = path.read_text(encoding="utf-8")
    text = _blank_comments(raw)
    blocks = [m.span() for m in POPUP_BLOCK_RE.finditer(raw)]
    problems = []
    stack = []  # (prelude, narrow)
    start = 0   # where the current prelude or declaration began
    for i, ch in enumerate(text):
        if ch == "{":
            prelude = " ".join(text[start:i].split())
            narrow = _prelude_is_narrow(prelude) or any(n for _, n in stack)
            stack.append((prelude, narrow))
            start = i + 1
        elif ch in ";}":
            decl = text[start:i]
            selector = stack[-1][0] if stack else ""
            narrow = bool(stack) and stack[-1][1]
            m = re.match(r"\s*(font-size|font)\s*:\s*(.+?)\s*$", decl, flags=re.S)
            if m:
                prop, value = m.groups()
                if prop == "font":
                    # Only the shorthand's size part matters: "600 0.9rem/1.2 serif" -> 0.9rem.
                    sm = re.search(r"(?:^|\s)(\d*\.?\d+(?:px|rem|em|%))(?:/|\s|$)", value)
                    value = sm.group(1) if sm else None
                why = value and judge(value, narrow)
                if why and not _allowed(rel, selector):
                    line = text.count("\n", 0, start + len(decl) - len(decl.lstrip())) + 1
                    problems.append(f"{rel}:{line}: {selector} {{ font-size: {value} }} -- {why}")
            pm = re.match(r"\s*([a-z-]+)\s*:\s*(.+?)\s*$", decl, flags=re.S)
            if pm and stack and not any(a <= i < b for a, b in blocks):
                why = popup_sizing_problem(selector, pm.group(1), pm.group(2))
                if why:
                    line = text.count("\n", 0, start + len(decl) - len(decl.lstrip())) + 1
                    problems.append(f"{rel}:{line}: {selector} {{ {pm.group(1)}: {pm.group(2)} }} -- {why}"
                                    " (move it into /* popup-sizing:start */ ... /* popup-sizing:end */)")
            if ch == "}" and stack:
                stack.pop()
            start = i + 1
    return problems


def scan_inline(path):
    rel = path.relative_to(ROOT).as_posix()
    problems = []
    for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        # font-size: and the size in a font: shorthand (font: 14px/1.45 ... -> 14px)
        values = re.findall(r"font-size\s*:\s*([^;\"'`}]+)", line)
        values += re.findall(r"(?<![-\w])font\s*:\s*(var\([^)]*\)|[\d.]+(?:px|rem|em|%))", line)
        for value in values:
            if "${" in value:
                continue  # a size computed in JS: not a literal to check
            why = judge(value, narrow=False)
            if why and not _allowed(rel, line):
                problems.append(f"{rel}:{n}: font-size: {value.strip()} -- {why}")
    return problems


COUNT_RE = re.compile(r"\$\{(?!fmtInt\()(?![^}]*toLowerCase)[^}]*\}\s+(?:runs?|fights?|cards?|relics?)\b")


# A number that is the whole content of a tile, badge or cell: `<b>${row.n}</b>`, `<td>${r.offered}</td>`.
# Only placeholders that read as a count (a field or variable named n, total, wins, ... or a .length).
COUNT_CELL_RE = re.compile(
    r"<(b|strong|span|em|i|td|div|p)\b[^>]*>\$\{(?!fmtInt\()"
    r"([\w.?]*?(?:\.n|\.length|\.count|\.total|\.runs|\.wins|\.losses|\.offered|\.picked|\.taken|\.fought|\.won|\.ended|\.unknown"
    r"|\bn|\bwins|\blosses|\btotal|\bcount|\bruns|\boffered|\bpicked))\}</\1>")
# Pages that do not load js/tooltip.js (owner-only tools), so fmtInt does not exist there.
NO_FMTINT = {"site/feedback.js"}


def scan_counts(path):
    """A count shown to players must go through fmtInt() (js/tooltip.js), so 10000 prints "10,000" like
    the rest of the site. Two shapes: a placeholder followed by a noun (`${n} runs`, `${n} fights`...) and a
    count that is the whole content of a tile, badge or cell (`<b>${row.n}</b>`). Comment lines are skipped."""
    problems = []
    rel = path.relative_to(ROOT).as_posix()
    if path.suffix != ".js" or rel in NO_FMTINT:
        return problems
    for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if line.lstrip().startswith("//"):
            continue
        for m in COUNT_RE.finditer(line):
            problems.append(f"{rel}:{n}: count without fmtInt: {m.group(0)} -- wrap the number in fmtInt()")
        for m in COUNT_CELL_RE.finditer(line):
            problems.append(f"{rel}:{n}: count without fmtInt: {m.group(0)} -- wrap the number in fmtInt()")
    return problems


# ---- Contrast: character / loss / card-type colours used as text ----
MIN_CONTRAST = 4.5


def _lum(hexcolor):
    h = hexcolor.lstrip("#")
    ch = [int(h[i:i + 2], 16) / 255 for i in (0, 2, 4)]
    ch = [c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4 for c in ch]
    return 0.2126 * ch[0] + 0.7152 * ch[1] + 0.0722 * ch[2]


def _ratio(a, b):
    hi, lo = sorted((_lum(a), _lum(b)), reverse=True)
    return (hi + 0.05) / (lo + 0.05)


def _mix(top, bottom, pct):
    t, b = top.lstrip("#"), bottom.lstrip("#")
    return "#" + "".join("%02x" % round(int(t[i:i + 2], 16) * pct + int(b[i:i + 2], 16) * (1 - pct)) for i in (0, 2, 4))


def check_contrast():
    """Every colour the site draws text in for a character, a loss or a card type must read at 4.5:1
    on the panels it sits on. A raw colour that falls short needs a lighter text tint: CHAR_TEXT_TINT
    (js/data.js), CARD_TYPE_TEXT (js/run-detail.js) or --loss-text (dashboard.css :root)."""
    css = (ROOT / "dashboard.css").read_text(encoding="utf-8")
    token = lambda name: re.search(r"--%s:\s*(#[0-9a-fA-F]{6})" % name, css).group(1)
    surfaces = {n: token(n) for n in ("panel", "panel-2", "raise")}
    problems = []
    run_py = (ROOT / "run.py").read_text(encoding="utf-8")
    char_colors = re.findall(r'"[A-Z]+":\s*"(#[0-9a-fA-F]{6})",\s*#', run_py.split("CHAR_COLORS = {", 1)[1].split("}", 1)[0])
    data_js = (ROOT / "js" / "data.js").read_text(encoding="utf-8")
    tints = dict(re.findall(r'"(#[0-9a-fA-F]{6})":\s*"(#[0-9a-fA-F]{6})"', re.search(r"CHAR_TEXT_TINT = \{(.*?)\}", data_js, re.S).group(1)))
    # The tracker tile header fades the character colour (20% at its top edge, about 10% where the name sits) into panel-2.
    for raw in char_colors:
        text = tints.get(raw.lower(), raw)
        for name, surf in {**surfaces, "tracker tile header": _mix(raw, surfaces["panel-2"], 0.10)}.items():
            r = _ratio(text, surf)
            if r < MIN_CONTRAST:
                problems.append(f"character colour {raw} as text{' (tint ' + text + ')' if text != raw else ''} is {r:.2f}:1 on {name} {surf}"
                                " -- add or lighten its entry in CHAR_TEXT_TINT (js/data.js)")
    loss = token("loss-text")
    for name, surf in surfaces.items():
        r = _ratio(loss, surf)
        if r < MIN_CONTRAST:
            problems.append(f"--loss-text {loss} is {r:.2f}:1 on {name}")
    if re.search(r"(?<![-\w])color:\s*var\(--loss\)", css):
        problems.append("dashboard.css: text uses color: var(--loss); use var(--loss-text) (--loss is for fills)")
    rd = (ROOT / "js" / "run-detail.js").read_text(encoding="utf-8")
    type_text = re.search(r"CARD_TYPE_TEXT = \{(.*?)\}", rd, re.S).group(1)
    for typ, col in re.findall(r"(\w+):\s*\"(#[0-9a-fA-F]{6})\"", type_text):
        for name, surf in surfaces.items():
            r = _ratio(col, surf)
            if r < MIN_CONTRAST:
                problems.append(f"card-type text {typ} {col} is {r:.2f}:1 on {name}")
    if "var(--char-text, var(--char-color" not in css:
        problems.append(".char-label must read --char-text before --char-color")
    return problems


def main():
    problems = check_contrast()
    for path in CSS_FILES:
        problems += scan_css(path)
    for path in INLINE_FILES:
        if path.exists():
            problems += scan_inline(path)
            problems += scan_counts(path)
    if problems:
        print("check_styles: style rule broken (see AGENTS.md, Styling):", file=sys.stderr)
        for p in problems:
            print("  " + p, file=sys.stderr)
        print(f"{len(problems)} problem(s). Use var(--fs-*), keep pop-up size limits in a popup-sizing "
              "block, or add a real exception to ALLOW in tools/check_styles.py with its reason.", file=sys.stderr)
        return 1
    print(f"check_styles: OK ({len(CSS_FILES)} stylesheets, {len(INLINE_FILES)} inline sources)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
