"""A card or tooltip pops only while the pointer is over its own trigger.

Owner rule: it must never stay open after a mouse click once the pointer has left. Keyboard Tab onto
the trigger still opens it. A phone tap opens it and a tap elsewhere closes it.

This walks every focus-driven opener in the inventory (docs: cardpop-click-repro.md) that the local
data has, in real browsers with real input:

  Chromium and WebKit at 1920x1080  hover opens, moving away closes, a mouse click then leaving
                                    closes, Tab opens
  Chromium 1920 with a touchscreen  a hybrid device (it matches hover: hover): tap opens, a tap elsewhere
                                    closes. Touch only: Chromium replays the last mouse position after a
                                    tap, which would close the popup for a reason no phone has
  iPhone 16 portrait and landscape  (WebKit) tap opens, a tap elsewhere closes

and, besides the controls, the two fallbacks (a card without a baked face, the Jump to bar's script
focus) and a static inventory: every focusin / focus / :focus / :focus-within opener in js/, site/
and the CSS is listed below. A newcomer that is not on the list fails the test by name, so a new
opener has to be added to the list, which means it has been looked at.

Run with infra/.venv/Scripts/python tools/test_tooltip_focus.py [--base URL] [--only NAME]
Needs a local preview: `python build_site.py`, then `python tools/serve_site.py --port 8249`
(SMS_SITE or --base set another address), and beerozz's local profile (run 1796580199).
"""
import argparse
import os
import re
import sys
import urllib.request
from pathlib import Path

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[1]
BASE = os.environ.get("SMS_SITE", "http://127.0.0.1:8249")
RUN_URL = "/u/beerozz#detail/1796580199"

# ---------------------------------------------------------------------------------------------
# Inventory of focus-driven openers. Each entry is a (file, text) pair: the text must appear on the
# line (JS) or in the selector (CSS) of an opener found by scan_openers(). `why` is the decision.
# ---------------------------------------------------------------------------------------------
INVENTORY = [
    # JS: opens a popup. Keyboard focus only (keyboardFocus), plus an explicit tap path.
    ("js/item-tips.js", 'document.addEventListener("focusin", e => {\n  // Keyboard', "card pop: keyboardFocus; tap via pointerdown"),
    ("js/item-tips.js", "document.addEventListener(\"focusin\", e => { if (keyboardFocus(e.target)) relicTipOpen(e); });", "relic tip: keyboardFocus; tap via pointerdown"),
    ("js/card-face.js", 'document.addEventListener("focusin", e => { const button = e.target.closest("[data-synergy-item]");', "synergy item handler (next entry: the keyboardFocus gate)"),
    ("js/card-face.js", "if (button && keyboardFocus(e.target)) showSynergyItemTooltip(button);", "synergy item: keyboardFocus; click opens the lightbox"),
    ("js/run-detail.js", "wrap.addEventListener(\"focusin\", reveal);", "boon reopen: keyboardFocus; tap via .tip-open"),
    ("js/run-detail.js", "panel.addEventListener(\"focusin\", e => { if (keyboardFocus(e.target)) openTip(e); });", "range chips: keyboardFocus; tap via pointerdown"),
    ("js/tooltip.js", "el.addEventListener(\"focus\", () => { if (keyboardFocus(el)) show(); });", "bindFocusTip (cards page, relics page, home lists)"),
    # JS: positions or loads only, or reviewed and left alone.
    ("js/item-tips.js", "document.addEventListener(\"focusin\", e => loadTooltipArtNear(e.target));", "loads art only"),
    ("js/item-tips.js", "const t = e.target.closest?.(HOVER_TIP_TRIGGERS);\n  if (t) fitHoverTipSoon(t);", "positions only"),
    ("js/item-tips.js", 'hoverTipLast.matches(":hover, :focus-within, .tip-open")', "positions only (scroll refit)"),
    ("js/card-face.js", "document.addEventListener(\"focusin\", e => fitDeckOffersTipOf(", "positions only"),
    ("js/card-face.js", 'tile.matches(":hover, :focus-within, .tip-open")', "positions only (late image refit)"),
    ("js/card-face.js", '["pointerenter", "focus", "touchstart"]', "prefetches the Cards page data; shows nothing"),
    ("js/run-detail.js", "document.addEventListener(\"focusin\", e => {\n  const nodeCard", "positions only (node tooltip)"),
    ("js/run-detail.js", '.node-card:hover, .node-card:focus', "positions only (node tooltip refit)"),
    ("js/events-page.js", 'eventsList.addEventListener("focusin"', "positions only; opener is CSS :focus-visible / :focus under hover:none"),
    ("js/events-page.js", 'e.type === "pointerout" ? ":focus-visible" : ":hover"', "event preview close logic"),
    ("js/events-page.js", ".event-art-thumbnail:focus\")), { passive", "positions only (scroll)"),
    ("js/events-page.js", ".event-art-thumbnail:focus, .event-art-thumbnail:hover", "positions only (resize)"),
    ("js/tooltip.js", 'document.addEventListener("focusin", e => {\n  const target = e.target.closest("[data-tip]")', "[data-tip] text tip: hover closes it, a click leaves no stuck tip (tested: modded tag)"),
    ("js/seeds.js", 'input.addEventListener("focus", () => showDropdown', "seed text field's list, not a card or tooltip"),
    ("js/tooltip.js", 'el?.matches?.(":focus-visible")', "keyboardFocus itself"),
    ("js/tooltip.js", 'floatingTooltipEl.addEventListener("focusout"', "closes the party-support tooltip"),
    # CSS openers (selector text, whitespace-collapsed).
    ("dashboard.css", ".fav-item:is(.tip-open, :focus-visible, :has(:focus-visible)) .card-tooltip-wrap", "keyboard or tap"),
    ("dashboard.css", ".fav-item:is(.tip-open, :focus-visible, :has(:focus-visible)) .relic-tooltip-wrap", "keyboard or tap"),
    ("dashboard.css", ".node-card:is(.tip-open, :focus-visible) .node-tooltip", "keyboard or tap"),
    ("dashboard.css", ".run-boon-wrap:is(.tip-open, :focus-visible, :has(:focus-visible)) .relic-tooltip-wrap", "keyboard or tap"),
    ("dashboard.css", ".card-tile:is(.tip-open, :focus-visible, :has(:focus-visible)) > .deck-offers-tip", "keyboard or tap"),
    ("dashboard.css", ".card-tile:is(.tip-open, :focus-visible, :has(:focus-visible)) .card-tooltip-wrap", "keyboard or tap"),
    ("dashboard.css", "#detail-deck-relics .relic-tile:is(.tip-open, :focus-visible, :has(:focus-visible)) > .relic-tooltip-wrap", "keyboard or tap"),
    ("dashboard.css", ".card-tile:is(.tip-open, :focus-visible, :has(:focus-visible))", "z-index only"),
    ("dashboard.css", "body.suppress-hover-tooltips .run-boon-wrap:is(.boon-reopened, .tip-open) .relic-tooltip-wrap", "boon suppression override: keyboard or tap"),
    ("dashboard.css", "#detail-deck-relics .relic-tile:focus", "outline only"),
    ("dashboard.css", ".event-art-thumbnail:focus-visible + .event-art-preview", "events: keyboard"),
    ("dashboard.css", ".event-art-thumbnail:focus + .event-art-preview", "events: tap under hover:none"),
    ("dashboard.css", ".seeds-input:focus", "style only"),
]
# Rules that only restyle a focused control (an outline, a background) are not openers: a rule is
# listed above only when its body shows something (display / visibility / opacity) or it is a :focus
# or :focus-within rule outside the style-only files below.
STYLE_ONLY_FILES = {"site/players.css", "site/feedback.js"}


def _collapse(text):
    return re.sub(r"\s+", " ", text).strip()


def _top_level_split(selector):
    """A selector list split at its commas outside any parentheses."""
    parts, depth, cur = [], 0, ""
    for ch in selector:
        depth += ch == "(" 
        depth -= ch == ")"
        if ch == "," and depth == 0:
            parts.append(cur)
            cur = ""
        else:
            cur += ch
    return parts + [cur]


def scan_openers():
    """(file, snippet) for every focus-driven opener found in js/, site/ and the CSS."""
    found = []
    files = sorted(list((ROOT / "js").glob("*.js")) + list((ROOT / "site").glob("*.js"))
                   + [ROOT / "dashboard.css"] + list((ROOT / "site").glob("*.css")))
    js_pat = re.compile(r"""addEventListener\(\s*["'](focusin|focus)["']|["'`][^"'`\n]*:focus(?!-visible)[\w-]*|:focus-within|\bonfocus\b""")
    for path in files:
        rel = path.relative_to(ROOT).as_posix()
        if rel in STYLE_ONLY_FILES:
            continue
        text = path.read_text(encoding="utf-8")
        if path.suffix == ".js":
            for m in js_pat.finditer(text):
                line_start = text.rfind("\n", 0, m.start()) + 1
                line = text[line_start:text.find("\n", m.end())]
                if line.lstrip().startswith("//"):
                    continue
                # The line and the next: a handler's first statement says what it does.
                nxt = text.find("\n", line_start + len(line) + 1)
                found.append((rel, text[line_start:nxt if nxt > 0 else None]))
            # A focus-visible matcher that decides what stays open (events preview) is listed too.
            for m in re.finditer(r'":focus-visible"', text):
                line_start = text.rfind("\n", 0, m.start()) + 1
                found.append((rel, text[line_start:text.find("\n", m.end())]))
        else:
            css = re.sub(r"/\*.*?\*/", "", text, flags=re.S)
            for m in re.finditer(r"([^{}]+)\{([^{}]*)\}", css):
                sel, body = _collapse(m.group(1)), m.group(2)
                if ":focus" not in sel:
                    continue
                shows = re.search(r"display:\s*(block|flex|grid)|visibility:\s*visible|opacity:\s*1|z-index", body)
                if shows or re.search(r":focus(?!-visible)", sel):
                    for one in _top_level_split(sel):
                        if ":focus" in one:
                            found.append((rel, _collapse(one)))
    return found


def check_inventory():
    problems = []
    texts = {}
    for rel in {f for f, _, _ in INVENTORY}:
        texts[rel] = (ROOT / rel).read_text(encoding="utf-8")
    for rel, snippet in scan_openers():
        flat = _collapse(snippet)
        if not any(f == rel and _collapse(t.split("\n")[0]) in flat for f, t, _ in INVENTORY):
            problems.append(f"unlisted focus opener in {rel}: {flat[:140]}")
    for rel, text, why in INVENTORY:
        if text not in texts[rel] and _collapse(text) not in _collapse(texts[rel]):
            problems.append(f"inventory entry is gone from {rel} (remove it from the list): {text[:90]}")
    return problems


# ---------------------------------------------------------------------------------------------
# In-page helpers
# ---------------------------------------------------------------------------------------------
OPENED_JS = """([el, tip]) => {
  const vis = t => { if (!t) return false; const cs = getComputedStyle(t);
    return cs.display !== 'none' && cs.visibility !== 'hidden' && cs.opacity !== '0' && t.getClientRects().length > 0; };
  const near = t => t && (el.contains(t) || t.contains(el));
  const pop = document.querySelector('.card-pop.open');
  if (pop && near(cardPopTrigger)) return 'card-pop';
  const fl = document.querySelector('.chart-tooltip.tip-live');
  if (fl && getComputedStyle(fl).opacity === '1' && near(tipTrigger)) return 'floating';
  if (tip) { const t = tip === 'next' ? el.nextElementSibling : el.querySelector(tip); if (vis(t)) return 'css'; }
  return null;
}"""
ANY_OPEN_JS = """() => {
  const pop = document.querySelector('.card-pop.open');
  const fl = document.querySelector('.chart-tooltip.tip-live');
  if (pop) return 'card-pop';
  if (fl && getComputedStyle(fl).opacity === '1') return 'floating';
  return null;
}"""
BLANK_JS = """avoid => {
  const w = innerWidth, h = innerHeight;
  const cand = [[w - 6, h - 6], [6, h - 6], [w - 6, 6], [6, 6], [w / 2, h - 6], [w - 6, h / 2], [6, h / 2]];
  for (const [x, y] of cand) {
    const el = document.elementFromPoint(x, y);
    if (!el || el.closest('a, button, summary, [tabindex], input, select, label, canvas, .card-pop')) continue;
    if (avoid && avoid.contains(el)) continue;
    return [x, y];
  }
  return [6, 6];
}"""
PREV_TABBABLE_JS = """el => {
  const all = [...document.querySelectorAll('a[href], button:not([disabled]), input:not([disabled]), select, textarea, summary, [tabindex]:not([tabindex="-1"])')]
    .filter(e => e.getClientRects().length && getComputedStyle(e).visibility !== 'hidden');
  const i = all.indexOf(el);
  if (i < 1) return false;
  all[i - 1].focus({ preventScroll: true });
  return true;
}"""


class Fail(Exception):
    pass


class Case:
    """One browser configuration on one page, with a list of failures."""

    def __init__(self, name, page, touch, mouse):
        self.name, self.page, self.touch, self.mouse = name, page, touch, mouse
        self.failures, self.passes, self.skips = [], 0, []
        self.no_click = False  # a press on blank space clears the range span: that control resets without one

    def record(self, control, step, ok, detail=""):
        if ok:
            self.passes += 1
        else:
            self.failures.append(f"[{self.name}] {control}: {step} {detail}".strip())

    def blank(self, avoid=None):
        return self.page.evaluate(BLANK_JS, avoid)

    def reset(self):
        """Back to nothing open, by real input: move off, press a blank spot, blur."""
        page = self.page
        x, y = self.blank()
        if self.mouse:
            page.mouse.move(x, y)
        if self.touch and not self.mouse:
            page.touchscreen.tap(x, y)
        elif not self.no_click:
            page.mouse.click(x, y)
        page.evaluate("document.activeElement && document.activeElement.blur && document.activeElement.blur()")
        page.wait_for_timeout(450)
        return page.evaluate(ANY_OPEN_JS)

    def opened(self, handle, tip):
        return self.page.evaluate(OPENED_JS, [handle, tip])


def first_visible(page, selector, ok_js=None):
    loc = page.locator(selector)
    n = min(loc.count(), 80)
    for i in range(n):
        item = loc.nth(i)
        if item.is_visible() and (not ok_js or item.evaluate(ok_js)):
            return item
    return None


def run_control(case, ctrl):
    try:
        _run_control(case, ctrl)
    except Exception as exc:  # noqa: BLE001 -- a step that cannot run is a failure of that control
        case.record(ctrl["name"], "ran to the end", False, f"({type(exc).__name__}: {str(exc).splitlines()[0][:120]})")


def _run_control(case, ctrl):
    """The behaviours that apply to one control in this configuration."""
    page, name = case.page, ctrl["name"]
    loc = first_visible(page, ctrl["sel"], ctrl.get("ok_js"))
    if loc is None:
        case.skips.append(f"{name}: none on the page in this view")
        return
    loc.scroll_into_view_if_needed()
    page.wait_for_timeout(250)
    handle = loc.element_handle()
    tip = ctrl.get("tip")
    never = ctrl.get("never", False)
    hot = loc.locator(ctrl["hot"]).first if ctrl.get("hot") and loc.locator(ctrl["hot"]).count() else loc

    def state():
        return page.evaluate(ANY_OPEN_JS) if never else case.opened(handle, tip)

    def expect(step, want_open, detail=""):
        got = state()
        case.record(name, step, bool(got) == want_open, f"(expected {'open' if want_open else 'closed'}, got {got}) {detail}")

    stale = case.reset()
    if stale:
        case.record(name, "starts clean", False, f"(something is still open: {stale})")
    if ctrl.get("pre_tap_only") and not case.touch:
        pass

    if case.mouse:
        # Hover opens; moving away closes.
        if not never:
            hot.hover()
            page.wait_for_timeout(500)
            expect("hover opens", True)
            x, y = case.blank(handle)
            page.mouse.move(x, y)
            page.wait_for_timeout(500)
            expect("leaving closes", False)
        # A click, then the pointer leaves: nothing stays.
        case.reset()
        hot.click(position=ctrl.get("click_pos"))
        page.wait_for_timeout(300)
        x, y = case.blank(handle)
        page.mouse.move(x, y)
        page.wait_for_timeout(600)
        focused = page.evaluate("el => el.contains(document.activeElement)", handle)
        expect("mouse click then leave closes", False, f"(focus stayed on it: {focused})")
        if ctrl.get("click_effect"):
            ctrl["click_effect"](case, loc)
        # Tab onto it.
        case.reset()
        page.keyboard.press("Shift")
        target = loc.locator(ctrl["tab"]).first if ctrl.get("tab") else loc
        th = target.element_handle()
        if not page.evaluate(PREV_TABBABLE_JS, th):
            case.skips.append(f"{name}: Tab step needs a tabbable control before it")
        else:
            page.keyboard.press("Tab")
            page.wait_for_timeout(500)
            landed = page.evaluate("el => el === document.activeElement", th)
            if not landed:
                case.record(name, "Tab lands on the control", False)
            else:
                expect("Tab opens" if not never else "Tab opens nothing", not never)
    if case.touch:
        case.reset()
        x, y = case.blank()
        hot.tap()
        page.wait_for_timeout(500)
        if ctrl.get("tap_opens", True) and not never:
            expect("tap opens", True)
            x, y = case.blank(handle)
            page.touchscreen.tap(x, y)
            page.wait_for_timeout(500)
            expect("tap elsewhere closes", False)
        elif never:
            expect("tap opens nothing", False)
        if ctrl.get("click_effect"):
            ctrl["click_effect"](case, loc, tap=True)
    case.reset()


# ---------------------------------------------------------------------------------------------
# Controls (those the local data has). `sel` finds the control, `hot` the spot hover and click use,
# `tip` where a CSS tooltip lives, `never` that the control must open nothing at all.
# ---------------------------------------------------------------------------------------------
HELP_PILL = "#detail-help .run-help-floor > summary [data-card-pop]"


def open_help(page):
    page.wait_for_selector("#detail-help details.run-help", state="attached", timeout=30000)
    page.evaluate("document.querySelector('#detail-help details.run-help').open = true")
    page.wait_for_timeout(500)


RUN_CONTROLS = [
    dict(name="Help pill", sel=HELP_PILL, prep=open_help),
    dict(name="Help floor row (summary)", sel="#detail-help .run-help-floor > summary", never=True,
         hot=".run-help-floor-n", prep=open_help),
    dict(name="Deck tile (card tooltip)", sel=".card-tile:has(.card-tooltip-wrap)", tip=".card-tooltip-wrap"),
    dict(name="Map node tooltip", sel=".node-card:has(.node-tooltip)", tip=".node-tooltip"),
    dict(name="Relic tile", sel=".relic-tile:has(.relic-tooltip-wrap)", tip=".relic-tooltip-wrap"),
    dict(name="Ancient boon", sel=".run-boon-wrap:has(.relic-tooltip-wrap)", tip=".relic-tooltip-wrap"),
    dict(name="Modded tag [data-tip]", sel=".run-modded-tag[tabindex]", tap_opens=True),
]
PAGE_CONTROLS = [
    ("Cards page favourite", "/u/beerozz#cards", dict(name="Cards page favourite", sel=".fav-item[data-fav-id]", hot=".fav-item-face, .fav-pic, [data-card-pop]")),
    ("Relics page row", "/u/beerozz#relics", dict(name="Relics page row", sel=".fav-item[data-relic-id]", ok_js="e => buildRelicTooltip(e.dataset.relicId).length > 0")),
    ("Event art", "/u/beerozz#events", dict(name="Event art thumbnail", sel=".event-art-thumbnail", tip="next", hybrid_tap=False)),
    ("Home list row", "/", dict(name="Home list row (site-tip)", sel=".site-tip[tabindex]")),
]


def run_config(p, cfg, only, report):
    engine, device = cfg["engine"], cfg["device"]
    browser = getattr(p, engine).launch()
    context = browser.new_context(**device)
    page = context.new_page()
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    case = Case(cfg["name"], page, touch=cfg["touch"], mouse=cfg["mouse"])
    try:
        # --- run page controls
        page.goto(BASE + RUN_URL)
        page.wait_for_selector(".node-card, .card-tile", state="attached", timeout=30000)
        page.wait_for_timeout(1500)
        for ctrl in RUN_CONTROLS:
            if only and only.lower() not in ctrl["name"].lower():
                continue
            if ctrl.get("prep"):
                ctrl["prep"](page)
            c = dict(ctrl)
            run_control(case, c)
        # --- Help pill when the card has no baked face: the older floating tooltip
        if not only or "fallback" in only.lower() or "help" in only.lower():
            page.evaluate("window.__cardFinal = DATA.cardFinal; DATA.cardFinal = {}")
            open_help(page)
            fb = dict(name="Help pill, no baked face (fallback tooltip)", sel=HELP_PILL)
            run_control(case, fb)
            page.evaluate("DATA.cardFinal = window.__cardFinal")
        # --- Jump to: a script-focused section opens nothing
        if not only or "jump" in only.lower():
            jump_to(case)
        # --- Range chips and synergy items: need a dragged span, or the synergy explorer
        if not only or "range" in only.lower():
            range_chips(case, p)
        # --- other pages
        for label, url, ctrl in PAGE_CONTROLS:
            if only and only.lower() not in label.lower():
                continue
            if ctrl.get("hybrid_tap") is False and cfg.get("hybrid"):
                case.skips.append(f"{ctrl['name']}: its tap path is the hover:none rule, which a hybrid device does not match")
                continue
            page.goto(BASE + url)
            page.wait_for_timeout(3500)
            run_control(case, ctrl)
    finally:
        browser.close()
    for e in errors:
        if "ResizeObserver" in e:
            continue  # a browser warning about layout loops, not ours
        case.failures.append(f"[{case.name}] page error: {e[:160]}")
    report.append(case)


def jump_to(case):
    try:
        _jump_to(case)
    except Exception as exc:  # noqa: BLE001
        case.record("Jump to Suggestions", "ran to the end", False, f"({type(exc).__name__}: {str(exc).splitlines()[0][:120]})")


def _jump_to(case):
    """The Jump to bar focuses a section container (tabindex -1) by script: nothing may pop."""
    page = case.page
    page.evaluate("window.scrollTo(0, 0)")
    page.wait_for_timeout(200)
    button = page.locator("[data-section='detail-help']:visible").first
    if not button.count():
        case.skips.append("Jump to: no bar button visible")
        return
    for how in ("click", "keyboard") if case.mouse else ("tap",):
        case.reset()
        if how == "click":
            button.click()
        elif how == "tap":
            # The bar is a strip that scrolls on a phone: reach the button by script, the section's focus is the point.
            page.evaluate("document.querySelector(\"[data-section='detail-help']\").click()")
        else:
            page.keyboard.press("Shift")
            button.focus()
            page.keyboard.press("Enter")
        page.wait_for_timeout(700)
        got = page.evaluate(ANY_OPEN_JS)
        case.record("Jump to Suggestions", f"{how} opens no card or tooltip", got is None, f"(got {got})")
        landed = page.evaluate("document.activeElement && document.activeElement.id")
        case.record("Jump to Suggestions", f"{how} focused the section", landed == "detail-help", f"(active id {landed!r})")
    case.reset()


def range_chips(case, p):
    """Range chips: drag a floor chart; each chip's tooltip follows the same rule."""
    page = case.page
    if not case.mouse:
        case.skips.append("Range chips: the drag needs a mouse")
        return
    try:
        page.wait_for_function("() => typeof detailKeepCharts !== 'undefined' && detailKeepCharts.length > 0", timeout=8000)
        el = page.locator("#detail-keep-damage-chart")
        el.scroll_into_view_if_needed()
        page.wait_for_timeout(300)
        box = el.bounding_box()
        xs = page.evaluate("""id => { const c = Chart.getChart(document.getElementById(id)); const m = c.getDatasetMeta(0);
            const n = m.data.length; return [m.data[Math.floor(n * 0.1)].x, m.data[Math.floor(n * 0.5)].x]; }""", "detail-keep-damage-chart")
        y = box["y"] + 60
        page.mouse.move(box["x"] + xs[0], y)
        page.mouse.down()
        page.mouse.move(box["x"] + xs[1], y, steps=10)
        page.mouse.up()
        page.wait_for_timeout(500)
    except Exception as exc:  # noqa: BLE001
        case.skips.append(f"Range chips: could not drag a span ({str(exc)[:60]})")
        return
    if not page.locator("[data-range-tip]:visible").count():
        case.skips.append("Range chips: the span has no card or relic chips")
        return
    case.no_click = True
    run_control(case, dict(name="Range chip", sel="[data-range-tip]"))
    case.no_click = False
    # The span clears on any press elsewhere: leave the page as it was.
    page.keyboard.press("Escape")


CONFIGS = [
    dict(name="chromium-1920", engine="chromium", device={"viewport": {"width": 1920, "height": 1080}}, touch=False, mouse=True),
    dict(name="webkit-1920", engine="webkit", device={"viewport": {"width": 1920, "height": 1080}}, touch=False, mouse=True),
    dict(name="chromium-1920-touchscreen", engine="chromium", device={"viewport": {"width": 1920, "height": 1080}, "has_touch": True},
         touch=True, mouse=False, hybrid=True),
]


def main():
    global BASE
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default=BASE)
    ap.add_argument("--only", default="", help="run only controls or configs whose name has this text")
    args = ap.parse_args()
    BASE = args.base.rstrip("/")

    problems = check_inventory()
    for line in problems:
        print("INVENTORY FAIL:", line)
    print(f"inventory: {'FAIL' if problems else 'ok'} ({len(INVENTORY)} listed, {len(scan_openers())} found)")

    try:
        urllib.request.urlopen(BASE + "/", timeout=10).read(100)
    except Exception as exc:  # noqa: BLE001
        print(f"FAIL: no preview at {BASE} ({exc}). Run build_site.py and tools/serve_site.py --port 8249 first.")
        return 1

    report = []
    with sync_playwright() as p:
        configs = list(CONFIGS) + [
            dict(name="iphone16-portrait", engine="webkit", device=p.devices["iPhone 16"], touch=True, mouse=False),
            dict(name="iphone16-landscape", engine="webkit", device=p.devices["iPhone 16 landscape"], touch=True, mouse=False),
        ]
        for cfg in configs:
            if args.only and args.only.lower() in {c["name"] for c in configs} and args.only != cfg["name"]:
                continue
            print(f"--- {cfg['name']}", flush=True)
            run_config(p, cfg, "" if args.only in {c["name"] for c in configs} else args.only, report)

    failures = list(problems)
    for case in report:
        print(f"{case.name}: {case.passes} checks passed, {len(case.failures)} failed")
        for s in case.skips:
            print(f"  skipped: {s}")
        failures += case.failures
    for f in failures:
        print("FAIL:", f)
    print("PASS" if not failures else f"{len(failures)} FAILURES")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
