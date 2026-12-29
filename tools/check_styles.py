"""
Keeps the site on its type scale: fails (exit 1) when
  - a font-size outside a phone/narrow block is not one of the tokens
    var(--fs-xs|sm|md|lg|xl) (dashboard.css :root), or
  - any font-size, phone blocks included, is below --fs-xs (14px), the floor, or
  - text in a character colour, the loss colour or a card-type colour is under 4.5:1 on the surfaces
    it sits on (see check_contrast below), or
  - a pop-up box (POPUP_ROOTS) sets its own size limit (max-height, height,
    max-width, overflow) outside a popup-sizing block, see below, or
  - a click handler uses closest("[data-X]") where <body>/<html> also sets data-X, without a .contains() check, or
  - a card face (img.cardface) gets a width that is not one of the four sizes, see below, or
  - a stylesheet puts :has() on html, body, #main-content or a #page- section: the browser rechecks it for every
    element added under it, which slows every draw (HAS_ALLOWED lists the ones already there).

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

Card face sizes: every card face on the site is one of four sizes, the --card-s|m|l|xl tokens
in dashboard.css :root (AGENTS.md, "Styling"). The check fails on
  - a CSS `width` on a .cardface / .cardface-* / .opb-card selector that is not var(--card-s|m|l|xl),
    100% (a face filling a wrapper that is itself token-sized) or a component variable, and any
    !important on it;
  - a card-face component variable (CARD_VARS: --fav-card-w, --cards-thumb-w, ...) set to anything but
    a token or another component variable (--nt-card-w is also set by fitNodeTooltip in JS, only ever
    down from --card-l when the window is too small);
  - a --card-* token defined outside :root;
  - JS that calls renderCardFace() with a size other than "s", "m", "l" or "xl", or writes
    class="cardface" / an inline cardface width by hand, unless the line is in READING_VIEWS: the hover
    card pop-up, the phone lightbox and the older card tooltip are reading views and size themselves.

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

# Card faces: the sizes, and the one place each reading view (not a card on a page) is allowed to size itself.
CARD_SIZES = {"s", "m", "l", "xl"}
CARD_VARS = {"--fav-card-w", "--cards-thumb-w", "--whatif-card-w", "--nt-card-w", "--synergy-card-width"}
READING_VIEWS = [
    ("js/item-tips.js", "function cardFaceWidth", "the width helper of the reading views"),
    ("js/item-tips.js", "cardFaceWidth(210, 300)", "the hover card pop-up (cardPopShow)"),
    ("js/card-face.js", "cardFaceWidth(150, 210)", "the older card tooltip (buildCardTooltip)"),
    ("site/boot.js", "cardFaceWidth(150, 210)", "a card tooltip on the home page"),
    ("js/card-face.js", "min(86vw, 340px)", "the phone lightbox (openCardLightbox)"),
]
CARD_SELECTOR_RE = re.compile(r"\.(?:cardface|cardface-(?:s|m|l|xl)|opb-card|ft-card)(?![\w-])")
# A hover box (the floor box's big card) may also cap its token to the window: min(var(--card-xl), 24vh).
HOVER_BOX_RE = re.compile(r"\.ft-card(?![\w-])")
HOVER_CAP_RE = re.compile(r"^min\(var\(--card-(?:s|m|l|xl)\),\s*[\d.]+d?v[hw]\)$")
CARD_WIDTH_OK_RE = re.compile(r"^(?:100%%|var\(--card-(?:s|m|l|xl)\)|var\((?:%s)\))$" % "|".join(re.escape(v) for v in sorted(CARD_VARS)))
CARD_VAR_OK_RE = re.compile(r"^var\(--(?:card-(?:s|m|l|xl)|(?:%s))\)$" % "|".join(re.escape(v[2:]) for v in sorted(CARD_VARS)))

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


def scan_card_css(path):
    """Card face widths in a stylesheet: only the four tokens (see the module docstring)."""
    rel = path.relative_to(ROOT).as_posix()
    text = _blank_comments(path.read_text(encoding="utf-8"))
    problems = []
    for m in re.finditer(r"([^{}]+)\{([^{}]*)\}", text):
        selector = " ".join(m.group(1).split())
        body_at = m.start(2)
        for dm in re.finditer(r"([a-z-]+)\s*:\s*([^;]+?)\s*(?:;|$)", m.group(2)):
            prop, value = dm.group(1), dm.group(2)
            line = text.count("\n", 0, body_at + dm.start()) + 1
            branches = [_split_top(b, " >+~\t\n")[-1] for b in _split_top(selector, ",")]
            if prop == "width" and any(CARD_SELECTOR_RE.search(re.sub(r"\([^()]*\)", "", b)) for b in branches):
                capped = HOVER_CAP_RE.match(value) and all(HOVER_BOX_RE.search(b) for b in branches)
                if not CARD_WIDTH_OK_RE.match(value) and not capped:
                    problems.append(f"{rel}:{line}: {selector} {{ width: {value} }} -- a card face is --card-s|m|l|xl or 100% of a token-sized wrapper")
            elif prop in CARD_VARS and not CARD_VAR_OK_RE.match(value):
                problems.append(f"{rel}:{line}: {selector} {{ {prop}: {value} }} -- a card-face variable may only alias var(--card-s|m|l|xl)")
            elif re.match(r"--card-(?:s|m|l|xl)$", prop) and selector != ":root":
                problems.append(f"{rel}:{line}: {selector} {{ {prop} }} -- the card sizes are defined once, in :root")
    return problems


def _call_args(line, start):
    """The top-level arguments of the call whose '(' is at line[start], or None if it is not closed on this line."""
    depth, cur, args = 0, "", []
    for ch in line[start:]:
        if ch in "([{":
            depth += 1
            if depth == 1:
                continue
        elif ch in ")]}":
            depth -= 1
            if depth == 0:
                return args + [cur]
        if depth == 1 and ch == ",":
            args.append(cur)
            cur = ""
        else:
            cur += ch
    return None


def scan_card_inline(path):
    """Card faces built in JS: renderCardFace takes a size name, never a width."""
    rel = path.relative_to(ROOT).as_posix()
    problems = []
    for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if any(f == rel and key in line for f, key, _ in READING_VIEWS):
            continue
        for m in re.finditer(r"(?<!function )renderCardFace\(", line):
            args = _call_args(line, m.end() - 1)
            size = args[2].strip() if args and len(args) > 2 else None
            if size is None or size.strip("\"'") not in CARD_SIZES or size[0] not in "\"'":
                problems.append(f"{rel}:{n}: renderCardFace size {size!r} -- pass \"s\", \"m\", \"l\" or \"xl\"")
        if re.search(r"class=[\"']cardface[\"' ]|cardFaceWidth\(", line):
            problems.append(f"{rel}:{n}: a hand-sized card face -- use renderCardFace(id, up, \"s\"|\"m\"|\"l\"|\"xl\")")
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


def root_data_names(files):
    """data-* names set on <body>/<html>: dataset.X =, setAttribute("data-x"), or a tag in an .html file."""
    names = set()
    for path in files:
        text = path.read_text(encoding="utf-8", errors="replace")
        for m in re.finditer(r"(?:body|documentElement)\.dataset\.(\w+)\s*=", text):
            names.add(re.sub(r"([A-Z])", lambda c: "-" + c.group(1).lower(), m.group(1)))
        for m in re.finditer(r"""(?:body|documentElement)\.setAttribute\(\s*["'](data-[\w-]+)""", text):
            names.add(m.group(1)[5:])
        if path.suffix == ".html":
            for tag in re.finditer(r"<(?:body|html)\b[^>]*>", text):
                names.update(a[5:] for a in re.findall(r"\bdata-[\w-]+", tag.group(0)))
    return names


def scan_root_closest(path, names):
    """closest("[data-NAME]") where NAME is also set on <body>/<html> can match the page root itself, so the
    handler must check .contains(match) on the next 2 lines."""
    problems = []
    lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    for i, line in enumerate(lines):
        for m in re.finditer(r"""closest\(\s*(["'])\[data-([\w-]+)[^\]]*\]\1""", line):
            if m.group(2) not in names:
                continue
            var = re.search(r"(?:const|let|var)\s+(\w+)\s*=[^;]*$", line[:m.start()])
            nxt = "\n".join(lines[i + 1:i + 3])
            if var and re.search(r"\.contains\([^)]*\b" + var.group(1) + r"\b", nxt):
                continue
            rel = path.relative_to(ROOT) if path.is_relative_to(ROOT) else path
            problems.append(f'{rel}:{i + 1}: closest("[data-{m.group(2)}]") also matches <body>/<html>, which sets '
                            "that attribute; rename it or check .contains(match) within 2 lines")
    return problems


# :has() anchored on the whole page or a page section (see the docstring). These only read <body>'s data-page.
HAS_ALLOWED = {
    'html:has(body[data-page="detail"])',
    'html:not(:has(body[data-page]:not([data-page="overview"])))',
}


def page_has_selectors(css):
    """The compound selectors in `css` that put :has() on html, body, #main-content or a #page- section."""
    found = []
    for head in re.findall(r"([^{};]+)\{", re.sub(r"/\*.*?\*/", "", css, flags=re.S)):
        compound, depth = "", 0
        for ch in head + ",":
            if depth == 0 and (ch.isspace() or ch in ",>+~"):
                outer = compound
                while "(" in outer:
                    outer, n = re.subn(r"\([^()]*\)", "", outer)
                    if not n:
                        break
                if ":has(" in compound and re.match(r"(html|body|:root|#main-content|#page-[\w-]+)(?![\w-])", outer):
                    found.append(compound)
                compound = ""
                continue
            depth += (ch == "(") - (ch == ")")
            compound += ch
    return found


def check_page_has():
    return [f"{path.relative_to(ROOT).as_posix()}: {s} puts :has() on the page itself (use a class or a sibling rule)"
            for path in CSS_FILES for s in page_has_selectors(path.read_text(encoding="utf-8")) if s not in HAS_ALLOWED]


def main():
    problems = check_contrast() + check_page_has()
    root_names = root_data_names([*INLINE_FILES, *ROOT.glob("*.html"), *(ROOT / "site").glob("*.html")])
    for path in CSS_FILES:
        problems += scan_css(path)
        problems += scan_card_css(path)
    for path in INLINE_FILES:
        if path.exists():
            problems += scan_inline(path)
            problems += scan_counts(path)
            problems += scan_card_inline(path)
            problems += scan_root_closest(path, root_names)
    if problems:
        print("check_styles: style rule broken (see AGENTS.md, Styling):", file=sys.stderr)
        for p in problems:
            print("  " + p, file=sys.stderr)
        print(f"{len(problems)} problem(s). Use var(--fs-*), keep pop-up size limits in a popup-sizing "
              "block, size card faces with the --card-* tokens, or add a real exception to ALLOW in tools/check_styles.py "
              "with its reason.", file=sys.stderr)
        return 1
    print(f"check_styles: OK ({len(CSS_FILES)} stylesheets, {len(INLINE_FILES)} inline sources)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
