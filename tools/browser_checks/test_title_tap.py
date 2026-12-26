"""Text that lives only in a title attribute or an SVG <title> opens on a tap (js/tooltip.js).

Chromium and WebKit with a touchscreen at 390 and 320 wide: the site's title kinds open, each close path
closes, controls and run rows keep their one tap, a swipe or a second finger opens nothing, and the box
stays inside the window. With a mouse (1920x1080) only the browser's native title shows.

Run with infra/.venv/Scripts/python tools/browser_checks/test_title_tap.py [--base URL]
Needs a built dist/ (python build_site.py) and beerozz's local profile (run 1796580199); it starts its own
preview server unless --base names one.
"""
import argparse
import sys
from pathlib import Path

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools"))
from preview_server import start_server, stop_server  # noqa: E402

RUN_URL = "/u/beerozz#detail/1796580199"

# The box's text while a title tip is open, else null.
OPEN_JS = """() => { const b = document.querySelector('.chart-tooltip.tip-live');
  return b && b.style.opacity === '1' && b.querySelector('.tap-title-line')
    ? [...b.children].map(c => c.textContent).join('\\n') : null; }"""

# Titled things placed where the site's own data may not put one: every edge, several lines, markup in a
# name, a nested scroller, a modal dialog, a control and a pointer-cursor block.
FIXTURE_JS = """() => {
  const add = (html, css, parent = document.body) => { const d = document.createElement('div');
    d.style.cssText = 'position:fixed;z-index:800;background:#333;padding:8px;' + css; d.innerHTML = html;
    parent.appendChild(d); return d; };
  const t = (id, title, text) => `<span id="${id}" title="${title}">${text}</span>`;
  add(t('tt-tl', 'Top left '.repeat(20), 'TL'), 'left:0;top:0');
  add(t('tt-tr', 'Top right '.repeat(20), 'TR'), 'right:0;top:0');
  add(t('tt-bl', 'Bottom left '.repeat(20), 'BL'), 'left:0;bottom:0');
  add(t('tt-br', 'x'.repeat(200), 'BR'), 'right:0;bottom:0;z-index:2147483647');   // above the feedback launcher
  add(t('tt-multi', 'one&#10;&lt;img src=x onerror=alert(1)&gt;', 'multi'), 'left:60px;top:200px');
  add('<svg width="40" height="40"><g><title>Svg words</title><rect id="tt-svg" width="40" height="40" fill="red"/></g></svg>', 'left:60px;top:570px');
  add('<div id="tt-scroll" style="height:40px;overflow:auto">' + t('tt-nested', 'Nested', 'nested') + '<div style="height:200px"></div></div>', 'left:60px;top:340px');
  add('<button type="button" title="A control"><span id="tt-btn">btn</span></button>', 'left:60px;top:410px');
  add('<button type="button" id="tt-off" disabled title="Why it is off">off</button>', 'left:140px;top:410px');
  add('<span style="cursor:pointer">' + t('tt-pointer', 'Clickable', 'pointer') + '</span>', 'left:60px;top:470px');
  add('<span id="tt-tip" data-tip="Own tip">tip</span>', 'left:60px;top:520px');
  add('<span id="tt-blank">blank</span>', 'left:200px;top:520px');
}"""

failures = []


def check(ok, name):
    if not ok:
        failures.append(name)
        print("FAIL", name)


def centre(loc):
    loc.scroll_into_view_if_needed()
    box = loc.bounding_box()
    return box["x"] + box["width"] / 2, box["y"] + box["height"] / 2


def tap(page, loc):
    x, y = centre(loc)
    page.wait_for_timeout(450)   # past the scroll grace
    page.touchscreen.tap(x, y)
    page.wait_for_timeout(250)   # past the hide grace
    return page.evaluate(OPEN_JS)


def gesture(page, sel, moves=(), second=False, cancel=False):
    """A touch gesture as pointer events: WebKit has no swipe or two-finger input to drive."""
    page.evaluate("""([sel, moves, second, cancel]) => { const el = document.querySelector(sel);
      const r = el.getBoundingClientRect(), x = r.x + r.width / 2, y = r.y + r.height / 2;
      const ev = (type, dx, dy, extra) => el.dispatchEvent(new PointerEvent(type, { bubbles: true, pointerType: 'touch',
        pointerId: 7, isPrimary: true, clientX: x + dx, clientY: y + dy, ...extra }));
      ev('pointerdown', 0, 0);
      if (second) ev('pointerdown', 30, 0, { pointerId: 8, isPrimary: false });
      for (const [dx, dy] of moves) ev('pointermove', dx, dy);
      if (cancel) ev('pointercancel', 0, 0);
      ev('pointerup', 0, 0); }""", [sel, list(moves), second, cancel])
    return page.evaluate(OPEN_JS)


def load_run(page, base):
    page.goto("about:blank")   # the same URL with a hash would not reload
    page.goto(base + RUN_URL)
    page.locator(".ka-vs").first.wait_for(timeout=60000)
    page.wait_for_timeout(1000)


def load_players(page, base):
    page.goto("about:blank")
    page.goto(base + "/players")
    page.locator(".rs-cell[title]").first.wait_for(timeout=60000)
    page.wait_for_timeout(1000)


def touch_checks(page, base, tag):
    load_run(page, base)
    for sel in (".ka-vs[title]", ".keep-meter[title]", ".act-count[title]"):
        loc = page.locator(sel).locator("visible=true").first
        if not loc.count():
            check(False, f"{tag} no visible {sel}")
            continue
        check(tap(page, loc) == loc.get_attribute("title"), f"{tag} {sel} opens its title")
    cue = page.locator(".ka-vs[title]").first.evaluate("e => getComputedStyle(e).textDecorationStyle")
    check(cue == "dotted", f"{tag} titled text is underlined, got {cue}")

    # An SVG <title>: a tap on the page's map opens it large, and there the title opens.
    head = page.locator(".act-map-head").first
    tap(page, head)
    # A checkout without the map art draws nothing to tap, so the first titled node gets a shape of its own.
    page.evaluate("""() => { const g = document.querySelector('.act-map-overlay svg g:has(> title)');
      g?.insertAdjacentHTML('afterbegin', '<circle r="90" fill="red"/>'); }""")
    node = page.locator(".act-map-overlay svg g:has(> title)").first
    check(node.count() == 1 and tap(page, node) == node.locator(":scope > title").text_content(),
          f"{tag} a map's SVG title opens on the large map")
    load_run(page, base)

    # A run row still selects with one tap, even on its titled party cell.
    other = page.locator('.detail-run-item[aria-selected="false"]').first
    ts = other.get_attribute("data-ts")
    opened = tap(page, other.locator(".detail-run-players"))
    check(opened is None, f"{tag} a run row's titled cell opens no tip")
    try:
        page.locator(f'.detail-run-item[data-ts="{ts}"][aria-selected="true"]').wait_for(state="attached", timeout=5000)
    except Exception:
        check(False, f"{tag} a run row selects with one tap")

    page.goto(base + "/players")
    cell = page.locator(".rs-cell[title]").first
    cell.wait_for(timeout=60000)
    face = cell.locator(".rs-asc")
    got = tap(page, face)
    # The roster card's link may be stretched over the cell; then the tap belongs to the link.
    covered = face.evaluate("""e => { const r = e.getBoundingClientRect();
      return !!document.elementFromPoint(r.x + r.width / 2, r.y + r.height / 2)?.closest('a'); }""")
    check(covered or got == cell.get_attribute("title"), f"{tag} roster portrait title, got {got}")

    # The fixtures go on the Players page: the run page is wider than a 320 screen on its own.
    load_players(page, base)
    page.evaluate(FIXTURE_JS)
    w, h = page.viewport_size["width"], page.viewport_size["height"]
    for sel in ("#tt-tl", "#tt-tr", "#tt-bl", "#tt-br"):
        if tap(page, page.locator(sel)) is None:
            check(False, f"{tag} {sel} opens")
            continue
        b = page.locator(".chart-tooltip.tip-live").bounding_box()
        check(b and b["x"] >= 0 and b["y"] >= 0 and b["x"] + b["width"] <= w + 0.5 and b["y"] + b["height"] <= h + 0.5,
              f"{tag} {sel} box inside the window: {b}")
    page.keyboard.press("Escape")
    check(page.evaluate(OPEN_JS) is None, f"{tag} Escape closes")

    check(tap(page, page.locator("#tt-multi")) == "one\n<img src=x onerror=alert(1)>", f"{tag} lines shown as text")
    check(page.locator(".chart-tooltip img").count() == 0, f"{tag} no markup from a title")
    check(tap(page, page.locator("#tt-svg")) == "Svg words", f"{tag} switching to an SVG title")
    check(tap(page, page.locator("#tt-svg")) == "Svg words", f"{tag} a second tap keeps it")
    check(tap(page, page.locator("#tt-blank")) is None, f"{tag} an outside tap closes")
    for sel in ("#tt-btn", "#tt-pointer"):
        check(tap(page, page.locator(sel)) is None, f"{tag} {sel} is skipped")
    check(tap(page, page.locator("#tt-off")) == "Why it is off", f"{tag} a disabled button's title opens")
    tap(page, page.locator("#tt-tip"))
    check(tap(page, page.locator("#tt-multi")) is not None, f"{tag} from a data-tip to a title stays open")

    for name, kw in (("swipe", {"moves": [(0, -40), (0, 0)]}), ("a 10px move", {"moves": [(10, 0)]}),
                     ("a second finger", {"second": True}), ("pointercancel", {"cancel": True})):
        page.keyboard.press("Escape")
        check(gesture(page, "#tt-multi", **kw) is None, f"{tag} {name} opens nothing")
    check(gesture(page, "#tt-multi", moves=[(4, 4)]) is not None, f"{tag} a small wobble still opens")

    tap(page, page.locator("#tt-nested"))
    page.locator("#tt-scroll").evaluate("e => e.scrollTop = 30")
    page.wait_for_timeout(100)
    check(page.evaluate(OPEN_JS) == "Nested", f"{tag} a scroll inside the grace keeps it")
    page.wait_for_timeout(450)
    page.locator("#tt-scroll").evaluate("e => e.scrollTop = 60")
    page.wait_for_timeout(100)
    check(page.evaluate(OPEN_JS) is None, f"{tag} a nested scroll closes")

    # The feedback element picker owns every press while it is active.
    load_players(page, base)
    page.locator("#launcher").tap()
    page.locator("#tab-compose").tap()
    page.locator("#pick").tap()
    check(page.evaluate("document.documentElement.style.touchAction") == "none", f"{tag} the picker is active")
    page.evaluate(FIXTURE_JS)
    check(tap(page, page.locator("#tt-multi")) is None, f"{tag} nothing opens while picking")


def mouse_checks(page, base, tag):
    load_run(page, base)
    for sel in (".ka-vs[title]", ".act-count[title]"):
        loc = page.locator(sel).locator("visible=true").first
        loc.hover()
        page.wait_for_timeout(200)
        check(page.evaluate(OPEN_JS) is None, f"{tag} hovering {sel} leaves the native title only")
        loc.click()
        page.wait_for_timeout(200)
        check(page.evaluate(OPEN_JS) is None, f"{tag} clicking {sel} opens nothing")
    check(page.locator(".ka-vs[title]").first.evaluate("e => getComputedStyle(e).textDecorationStyle") != "dotted",
          f"{tag} no underline with a mouse")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--base")
    args = ap.parse_args()
    server, base = (None, args.base) if args.base else start_server()
    try:
        with sync_playwright() as p:
            for engine in (p.chromium, p.webkit):
                browser = engine.launch()
                for w, h in ((390, 844), (320, 640)):
                    ctx = browser.new_context(viewport={"width": w, "height": h}, has_touch=True, is_mobile=True)
                    page = ctx.new_page()
                    touch_checks(page, base, f"{engine.name} {w}")
                    ctx.close()
                ctx = browser.new_context(viewport={"width": 1920, "height": 1080})
                mouse_checks(ctx.new_page(), base, f"{engine.name} 1920 mouse")
                ctx.close()
                browser.close()
    finally:
        stop_server(server)
    print(f"test_title_tap: {len(failures)} failure(s)")
    sys.exit(1 if failures else 0)


if __name__ == "__main__":
    main()
