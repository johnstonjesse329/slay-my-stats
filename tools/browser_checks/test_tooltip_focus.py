"""A card or tooltip pops only while the pointer is over its own trigger.

Rule: it must never stay open after a mouse click once the pointer has left. Keyboard Tab onto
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

Run with infra/.venv/Scripts/python tools/browser_checks/test_tooltip_focus.py [--base URL] [--only NAME]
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

ROOT = Path(__file__).resolve().parents[2]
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
    ("dashboard.css", ":root.kbd-nav .fav-item:is(:focus-visible, :has(:focus-visible)) .card-tooltip-wrap", "keyboard (Tab) gate"),
    ("dashboard.css", ":root.kbd-nav .fav-item:is(:focus-visible, :has(:focus-visible)) .relic-tooltip-wrap", "keyboard (Tab) gate"),
    ("dashboard.css", ":root.kbd-nav .node-card:focus-visible .node-tooltip", "keyboard (Tab) gate"),
    ("dashboard.css", ":root.kbd-nav .run-boon-wrap:is(:focus-visible, :has(:focus-visible)) .relic-tooltip-wrap", "keyboard (Tab) gate"),
    ("dashboard.css", ":root.kbd-nav .card-tile:is(:focus-visible, :has(:focus-visible)) > .deck-offers-tip", "keyboard (Tab) gate"),
    ("dashboard.css", ":root.kbd-nav .card-tile:is(:focus-visible, :has(:focus-visible)) .card-tooltip-wrap", "keyboard (Tab) gate"),
    ("dashboard.css", ":root.kbd-nav #detail-deck-relics .relic-tile:is(:focus-visible, :has(:focus-visible)) > .relic-tooltip-wrap", "keyboard (Tab) gate"),
    ("dashboard.css", ":root.kbd-nav .card-tile:is(:focus-visible, :has(:focus-visible))", "z-index only"),
    ("dashboard.css", "body.suppress-hover-tooltips .run-boon-wrap:is(.boon-reopened, .tip-open) .relic-tooltip-wrap", "boon suppression override: keyboard (boon-reopened) or tap"),
    ("dashboard.css", "#detail-deck-relics .relic-tile:focus", "outline only"),
    ("dashboard.css", ":root.kbd-nav .event-art-thumbnail:focus-visible + .event-art-preview", "events: keyboard (Tab) gate"),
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

    def __init__(self, name, page, touch, mouse, hybrid=False):
        self.name, self.page, self.touch, self.mouse, self.hybrid = name, page, touch, mouse, hybrid
        self.failures, self.passes, self.skips = [], 0, []  # skips: n/a by design, named; a missing control is a failure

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
        else:
            page.mouse.click(x, y)
        page.evaluate("document.activeElement && document.activeElement.blur && document.activeElement.blur()")
        page.wait_for_timeout(450)
        return page.evaluate(ANY_OPEN_JS)

    def narrow(self):
        return self.page.evaluate("innerWidth <= 600")

    def opened(self, handle, tip):
        return self.page.evaluate(OPENED_JS, [handle, tip])


def first_visible(page, selector, ok_js=None):
    loc = page.locator(selector)
    for attempt in range(2):
        for i in range(min(loc.count(), 80)):
            item = loc.nth(i)
            if item.is_visible() and (not ok_js or item.evaluate(ok_js)):
                return item
        if attempt == 0 and loc.count():
            # Lazy art keeps tiles zero-height until they are scrolled near: go to the first one and look again.
            loc.first.evaluate("e => e.scrollIntoView({ block: 'center' })")
            page.wait_for_timeout(1200)
    return None


def run_control(case, ctrl):
    try:
        _run_control(case, ctrl)
    except Exception as exc:  # noqa: BLE001 -- a step that cannot run is a failure of that control
        case.record(ctrl["name"], "ran to the end", False, f"({type(exc).__name__}: {str(exc).splitlines()[0][:120]})")


def _run_control(case, ctrl):
    """The behaviours that apply to one control in this configuration."""
    page, name = case.page, ctrl["name"]
    when = ctrl.get("when")
    if when == "narrow" and not case.narrow():
        case.skips.append(f"{name}: n/a, its popup exists only in the phone portrait layout (width <= 600)")
        return
    if when == "wide" and page.evaluate("innerWidth <= 560"):
        case.skips.append(f"{name}: n/a, at width <= 560 a tap opens the card large instead and the tile's own popup is display:none (dashboard.css)")
        return
    if when == "touch-only-no-hybrid" and case.hybrid:
        case.skips.append(f"{name}: n/a, its tap path is the hover:none rule, which a hybrid device does not match")
        return
    loc = first_visible(page, ctrl["sel"], ctrl.get("ok_js"))
    if loc is None:
        case.record(name, "control is on the page", False, f"(nothing matches {ctrl['sel']!r}: a missing control is a failure, not a skip)")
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
        # A key pressed after the click (focus is still on the control) makes :focus-visible true in Chromium:
        # the CSS openers must not read that as keyboard arrival.
        page.keyboard.press("ArrowDown")
        page.wait_for_timeout(500)
        expect("mouse click, leave, then ArrowDown stays closed", False, f"(focus stayed on it: {focused})")
        # Tab onto it.
        case.reset()
        page.keyboard.press("Shift")
        target = loc.locator(ctrl["tab"]).first if ctrl.get("tab") else loc
        th = target.element_handle()
        if not page.evaluate(PREV_TABBABLE_JS, th):
            case.record(name, "Tab step can run", False, "(no tabbable control before it, or it is not tabbable)")
        else:
            page.keyboard.press("Tab")
            page.wait_for_timeout(500)
            landed = page.evaluate("el => el === document.activeElement", th)
            if not landed:
                case.record(name, "Tab lands on the control", False)
            else:
                expect("Tab opens" if not never else "Tab opens nothing", not never)
        # Tab from far away: the page scrolls to the control, and that scroll shuts every hover popup
        # (body.suppress-hover-tooltips). The popup the Tab opened must survive it.
        if not never:
            case.reset()
            page.evaluate("window.scrollTo(0, document.documentElement.scrollHeight)" if page.evaluate("el => el.getBoundingClientRect().top + scrollY < innerHeight * 1.5", th)
                          else "window.scrollTo(0, 0)")
            page.wait_for_timeout(400)
            page.keyboard.press("Shift")
            offscreen = page.evaluate("el => { const r = el.getBoundingClientRect(); return r.bottom < 0 || r.top > innerHeight; }", th)
            if not offscreen:
                case.skips.append(f"{name}: n/a, Tab from afar: the page is too short to put it off screen")
            elif not page.evaluate(PREV_TABBABLE_JS, th):
                case.record(name, "Tab from afar can run", False)
            else:
                page.keyboard.press("Tab")
                page.wait_for_timeout(900)
                case.record(name, "Tab from afar scrolled the page", page.evaluate("el => { const r = el.getBoundingClientRect(); return r.bottom > 0 && r.top < innerHeight; }", th))
                expect("Tab from afar opens (after the scroll)", True)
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
    case.reset()


# ---------------------------------------------------------------------------------------------
# Controls (those the local data has). `sel` finds the control, `hot` the spot hover and click use,
# `tip` where a CSS tooltip lives, `never` that the control must open nothing at all.
# ---------------------------------------------------------------------------------------------
HELP_PILL = "#detail-help .run-help-floor > summary [data-card-pop]"


def open_help(page):
    page.wait_for_selector("#detail-help .run-help", state="attached", timeout=30000)
    # Desktop is a <details>; a phone has a header button instead.
    page.evaluate("""() => {
        const details = document.querySelector('#detail-help details.run-help');
        if (details) { details.open = true; return; }
        const head = document.querySelector('#detail-help .run-help-head-btn');
        if (head.getAttribute('aria-expanded') !== 'true') head.click();
    }""")
    page.wait_for_timeout(500)


RUN_CONTROLS = [
    dict(name="Help pill", sel=HELP_PILL, prep=open_help),
    dict(name="Help floor row (summary)", sel="#detail-help .run-help-floor > summary", never=True,
         hot=".run-help-floor-n", prep=open_help),
    dict(name="Deck tile (card tooltip)", sel=".card-tile:has(.card-tooltip-wrap)", tip=".card-tooltip-wrap", when="wide"),
    dict(name="Deck tile (offers tip, fixture)", sel="#fx-offers", tip=":scope > .deck-offers-tip", when="wide"),
    dict(name="Map node tooltip", sel=".node-card:has(.node-tooltip)", tip=".node-tooltip"),
    dict(name="Relic tile (fixture tooltip)", sel="#detail-deck-relics .relic-tile:has(.relic-tooltip-wrap)", tip=".relic-tooltip-wrap", when="narrow"),
    dict(name="Ancient boon (fixture tooltip)", sel=".run-boon-wrap:has(.relic-tooltip-wrap)", tip=".relic-tooltip-wrap"),
    dict(name="Relic tip [data-relic-tip] (fixture)", sel="#fx-relic-tip"),
    dict(name="Range chip (fixture panel)", sel="#tip-fixture [data-range-tip]"),
    dict(name="Modded tag [data-tip]", sel=".run-modded-tag[tabindex]"),
]
PAGE_CONTROLS = [
    ("Cards page favourite", "/u/beerozz#cards", dict(name="Cards page favourite", sel=".fav-item[data-fav-id]", hot=".fav-item-face, .fav-pic, [data-card-pop]")),
    ("Relics page row", "/u/beerozz#relics", dict(name="Relics page row (fixture relic data)", sel=".fav-item[data-relic-id]")),
    ("Event art", "/u/beerozz#events", dict(name="Event art thumbnail", sel=".event-art-thumbnail", tip="next", when="touch-only-no-hybrid")),
    ("Home list row", "/", dict(name="Home list row (site-tip)", sel=".site-tip[tabindex]")),
]


def run_config(p, cfg, only, report):
    engine, device = cfg["engine"], cfg["device"]
    browser = getattr(p, engine).launch()
    context = browser.new_context(**device)
    page = context.new_page()
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    case = Case(cfg["name"], page, touch=cfg["touch"], mouse=cfg["mouse"], hybrid=cfg.get("hybrid", False))
    try:
        # --- run page controls
        page.goto(BASE + RUN_URL)
        page.wait_for_selector(".node-card, .card-tile", state="attached", timeout=30000)
        page.wait_for_timeout(1500)
        add_fixtures(page)
        for ctrl in RUN_CONTROLS:
            if only and only.lower() not in ctrl["name"].lower():
                continue
            if ctrl.get("prep"):
                ctrl["prep"](page)
            run_control(case, dict(ctrl))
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
        # --- Synergy items (fixture button): the click and tap open the lightbox, not a tooltip
        if not only or "synergy" in only.lower():
            synergy_case(case)
        # --- other pages
        for label, url, ctrl in PAGE_CONTROLS:
            if only and only.lower() not in label.lower():
                continue
            page.goto(BASE + url)
            page.wait_for_timeout(3500)
            add_fixtures(page)
            run_control(case, ctrl)
    finally:
        browser.close()
    for e in errors:
        if "ResizeObserver" in e:
            continue  # a browser warning about layout loops, not ours
        case.failures.append(f"[{case.name}] page error: {e[:160]}")
    report.append(case)


# ---------------------------------------------------------------------------------------------
# Fixtures. The local profile has no relic data, no boon or relic-tile tooltip, no synergy explorer and no
# dragged range, so those controls are added to the live page here, built by the page's own code
# (makeRangePanel, buildRelicTooltip over a fixture relic, the page's delegated synergy handlers) so the
# real listeners and CSS run. Nothing is stubbed that the behaviour depends on.
# ---------------------------------------------------------------------------------------------
FIXTURE_JS = """() => {
  DATA.relicData = DATA.relicData || {};
  const fake = id => { if (!DATA.relicData[id]) DATA.relicData[id] = { title: 'Fixture ' + id.slice(6), rarity: 'Common', desc: 'Fixture relic text.', vars: {} }; };
  fake('RELIC.FIXTURE');
  document.querySelectorAll('.fav-item[data-relic-id]').forEach(e => fake(e.dataset.relicId));
  if (document.getElementById('tip-fixture')) return;
  const box = '<div class="relic-tooltip-wrap"><div class="relic-tooltip"><div class="rt-header">Fixture</div><div class="rt-desc">Fixture relic text.</div></div></div>';
  document.querySelectorAll('#detail-deck-relics .relic-tile, .run-boon-wrap').forEach(t => {
    if (!t.querySelector('.relic-tooltip-wrap')) t.insertAdjacentHTML('beforeend', box);
  });
  // The list variant of a deck tile is tabbable (js/card-face.js); the face variant is not: make them all tabbable.
  document.querySelectorAll('.card-tile').forEach(t => t.setAttribute('tabindex', '0'));
  const plain = [...document.querySelectorAll('.card-tile')].find(t => !t.querySelector('.card-tooltip-wrap') && !t.querySelector(':scope > .deck-offers-tip'));
  if (plain) {
    plain.id = 'fx-offers';
    plain.insertAdjacentHTML('beforeend', '<div class="node-tooltip deck-offers-tip">Fixture offers</div>');
  }
  const pill = [...document.querySelectorAll('[data-card-pop]')].find(e => renderCardFace(e.dataset.cardPop, 0, 100));
  const cardId = pill ? pill.dataset.cardPop : 'CARD.STRIKE_IRONCLAD';
  const enc = encodeURIComponent(JSON.stringify({ id: cardId, upgrade: 0 }));
  const fx = document.createElement('div');
  fx.id = 'tip-fixture';
  fx.setAttribute('style', 'position:relative;z-index:50;padding:140px 16px 20px;display:flex;flex-wrap:wrap;gap:24px;background:#111;align-items:center');
  fx.innerHTML = '<button type="button" id="fx-first">Fixture start</button><span id="fx-relic-tip" data-relic-tip="RELIC.FIXTURE" tabindex="0">Fixture relic</span>'
    + '<button id="fx-synergy" type="button" data-synergy-item="' + enc + '">Inspect fixture card</button>';
  const panel = makeRangePanel();
  panel.innerHTML = '<span class="range-chip" data-range-tip="card:' + cardId + ':0" tabindex="0">fixture chip</span>';
  fx.appendChild(panel);
  document.body.prepend(fx);
}"""


def add_fixtures(page):
    page.evaluate(FIXTURE_JS)
    page.wait_for_timeout(300)


def synergy_case(case):
    """A synergy item: hover shows its tooltip (mouse), Tab shows it, a click or tap opens the lightbox with no
    tooltip left behind, and Escape or a tap closes the lightbox."""
    page, name = case.page, "Synergy item (fixture)"
    try:
        btn = page.locator("#fx-synergy")
        btn.scroll_into_view_if_needed()
        page.wait_for_timeout(250)
        handle = btn.element_handle()

        def lightbox():
            return page.locator(".card-lightbox").count()

        def close_lightbox():
            if lightbox():
                page.keyboard.press("Escape")
                page.wait_for_timeout(300)
            if lightbox():
                page.evaluate("document.querySelector('.card-lightbox').click()")
                page.wait_for_timeout(300)

        case.reset()
        if case.mouse:
            btn.hover()
            page.wait_for_timeout(500)
            case.record(name, "hover opens the tooltip", bool(case.opened(handle, None)), f"(got {case.opened(handle, None)})")
            x, y = case.blank(handle)
            page.mouse.move(x, y)
            page.wait_for_timeout(500)
            case.record(name, "leaving closes it", not case.opened(handle, None))
            btn.click()
            page.wait_for_timeout(600)
            case.record(name, "click opens the lightbox", lightbox() == 1)
            case.record(name, "click leaves no tooltip behind", page.evaluate(ANY_OPEN_JS) is None, f"(got {page.evaluate(ANY_OPEN_JS)})")
            close_lightbox()
            case.reset()
            case.record(name, "closed and clean after the lightbox", lightbox() == 0 and page.evaluate(ANY_OPEN_JS) is None)
            page.keyboard.press("Shift")
            if not page.evaluate(PREV_TABBABLE_JS, handle):
                case.record(name, "Tab step can run", False)
            else:
                page.keyboard.press("Tab")
                page.wait_for_timeout(500)
                case.record(name, "Tab lands on it", page.evaluate("el => el === document.activeElement", handle))
                case.record(name, "Tab opens the tooltip", bool(case.opened(handle, None)))
                case.record(name, "Enter opens the lightbox", (page.keyboard.press("Enter") or True) and (page.wait_for_timeout(500) or True) and lightbox() == 1)
                close_lightbox()
        if case.touch:
            case.reset()
            btn.tap()
            page.wait_for_timeout(700)
            case.record(name, "tap opens the lightbox", lightbox() == 1)
            case.record(name, "tap leaves no tooltip behind", page.evaluate(ANY_OPEN_JS) is None, f"(got {page.evaluate(ANY_OPEN_JS)})")
            close_lightbox()
        case.reset()
    except Exception as exc:  # noqa: BLE001
        case.record(name, "ran to the end", False, f"({type(exc).__name__}: {str(exc).splitlines()[0][:120]})")


MIXED_STATE_JS = """el => ({ cls: el.classList.contains('tip-open'), hover: el.matches(':hover'),
  vis: [...el.querySelectorAll('.card-tooltip-wrap, .relic-tooltip-wrap, .node-tooltip, .deck-offers-tip')].some(b => {
    const cs = getComputedStyle(b); return cs.display !== 'none' && cs.visibility !== 'hidden'; }) })"""
MIXED_CONTROLS = [
    ("Deck tile", ".card-tile:has(.card-tooltip-wrap)"),
    ("Map node", ".node-card:has(.node-tooltip)"),
]


def mixed_input(p, report):
    """A hybrid device (touchscreen and mouse): a tap owns a popup only until the input changes. Tap, then
    a mouse hover and leave; and tap, then Tab away. Each scenario starts in its own context because Chromium
    replays the last mouse position after a tap."""
    for scenario in ("tap, then mouse hover and leave", "tap, then Tab away"):
        for label, sel in MIXED_CONTROLS:
            browser = p.chromium.launch()
            context = browser.new_context(viewport={"width": 1920, "height": 1080}, has_touch=True)
            page = context.new_page()
            case = Case(f"chromium-1920-hybrid-mixed", page, touch=True, mouse=True, hybrid=True)
            errors = []
            page.on("pageerror", lambda e: errors.append(str(e)))
            name = f"{label}: {scenario}"
            try:
                page.goto(BASE + RUN_URL)
                page.wait_for_selector(".node-card, .card-tile", state="attached", timeout=30000)
                page.wait_for_timeout(1500)
                add_fixtures(page)
                loc = first_visible(page, sel)
                if loc is None:
                    case.record(name, "control is on the page", False)
                else:
                    loc.scroll_into_view_if_needed()
                    page.wait_for_timeout(300)
                    handle = loc.element_handle()
                    loc.tap()
                    page.wait_for_timeout(500)
                    st = page.evaluate(MIXED_STATE_JS, handle)
                    case.record(name, "tap opens it", st["cls"] and st["vis"], f"({st})")
                    if scenario.endswith("leave"):
                        box = loc.bounding_box()
                        page.mouse.move(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
                        page.wait_for_timeout(300)
                        x, y = case.blank(handle)
                        page.mouse.move(x, y)
                    else:
                        page.keyboard.press("Tab")
                    page.wait_for_timeout(600)
                    st = page.evaluate(MIXED_STATE_JS, handle)
                    ok = (not st["cls"]) and (st["hover"] or not st["vis"])
                    case.record(name, "the tap's popup is gone once the input changes", ok, f"({st})")
            except Exception as exc:  # noqa: BLE001
                case.record(name, "ran to the end", False, f"({type(exc).__name__}: {str(exc).splitlines()[0][:120]})")
            finally:
                browser.close()
            case.failures += [f"[{case.name}] page error: {e[:160]}" for e in errors if "ResizeObserver" not in e]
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
        case.record("Jump to Suggestions", "bar button is on the page", False)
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
        for cfg in ([] if args.only == "mixed" else configs):
            if args.only and args.only.lower() in {c["name"] for c in configs} and args.only != cfg["name"]:
                continue
            print(f"--- {cfg['name']}", flush=True)
            run_config(p, cfg, "" if args.only in {c["name"] for c in configs} else args.only, report)
        if not args.only or "mixed" in args.only.lower() or "hybrid" in args.only.lower():
            print("--- chromium-1920-hybrid-mixed", flush=True)
            mixed_input(p, report)

    failures = list(problems)
    for case in report:
        print(f"{case.name}: {case.passes} checks passed, {len(case.failures)} failed")
        for s in case.skips:
            print(f"  n/a: {s}")
        failures += case.failures
    for f in failures:
        print("FAIL:", f)
    print("PASS" if not failures else f"{len(failures)} FAILURES")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
