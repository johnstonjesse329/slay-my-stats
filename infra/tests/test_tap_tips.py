"""A tap opens a [data-tip] every time (js/tooltip.js), in a bare browser page on a phone profile.

A swipe closes the box without sending mouse events or moving focus, so the trigger still counts as hovered
and focused and the next tap fires neither mouseover nor focusin: the tap has to open the box itself.
Runs the real js/popup-place.js and js/tooltip.js in Chromium and WebKit. Skipped when Playwright or a
browser is missing.

    infra\\.venv\\Scripts\\python.exe -m pytest infra/tests/test_tap_tips.py
"""
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
SCRIPTS = [REPO / "js" / "popup-place.js", REPO / "js" / "tooltip.js"]

sync_api = pytest.importorskip("playwright.sync_api")

PAGE = """<!doctype html><html><head><meta name="viewport" content="width=device-width, initial-scale=1">
<style>
  body { margin: 0; height: 3000px }
  .at { position: absolute; left: 40px; padding: 8px }
  .chart-tooltip { position: fixed; opacity: 0; pointer-events: none; background: #333; color: #fff }
  .chart-tooltip.tip-live { pointer-events: auto }
</style></head><body>
<span class="at" style="top:100px" id="focusable" tabindex="0" data-tip="Focusable tip">Focusable</span>
<span class="at" style="top:220px" id="plain" data-tip="Plain tip">Plain</span>
<button class="at" style="top:320px" type="button" onclick="this.dataset.clicks = +(this.dataset.clicks || 0) + 1">
  <span id="in-button" data-tip="Button tip">Button</span></button>
<a class="at" style="top:400px" href="#there"><span id="in-link" data-tip="Link tip">Link</span></a>
<div class="at card-tooltip-wrap" style="top:480px"><span id="in-box" data-tip="Boxed tip">Boxed</span></div>
<script>window.Chart = { defaults: { plugins: { tooltip: {} } }, instances: {} };</script>
</body></html>"""

# The open box's text, else null.
OPEN_JS = """() => { const b = document.querySelector('.chart-tooltip');
  return b && b.style.opacity === '1' ? b.textContent : null; }"""


@pytest.fixture(scope="module")
def playwright():
    with sync_api.sync_playwright() as p:
        yield p


@pytest.fixture(scope="module", params=["chromium", "webkit"])
def browser(request, playwright):
    try:
        b = getattr(playwright, request.param).launch()
    except Exception as exc:
        pytest.skip(f"no {request.param}: {exc}")
    yield b
    b.close()


def load(context):
    page = context.new_page()
    page.route("http://tips.test/", lambda route: route.fulfill(content_type="text/html", body=PAGE))
    page.goto("http://tips.test/")
    for script in SCRIPTS:
        page.add_script_tag(content=script.read_text(encoding="utf-8"))
    return page


@pytest.fixture()
def phone(browser, playwright):
    context = browser.new_context(**playwright.devices["iPhone 14"])
    yield load(context)
    context.close()


def centre(page, sel):
    if page.evaluate("() => scrollY > 0 && (scrollTo(0, 0), true)"):
        page.wait_for_timeout(150)   # past the 100 ms in which a press counts as stopping a scroll
    box = page.locator(sel).bounding_box()
    return box["x"] + box["width"] / 2, box["y"] + box["height"] / 2


def opens(page, text):
    """Waits for the box to show `text` (None: to be closed)."""
    page.wait_for_function(f"t => ({OPEN_JS})() === t", arg=text, timeout=3000)


def stays(page):
    """What is open after the 150 ms hide grace has passed."""
    page.wait_for_timeout(200)
    return page.evaluate(OPEN_JS)


def tap(page, sel):
    page.touchscreen.tap(*centre(page, sel))


def pointer_gesture(page, sel, dy=0, cancel=False, scrolled=False):
    """A touch as pointer events alone: no mouse events or focus follow it. `scrolled`: the page scrolled
    just before it."""
    page.evaluate("""([sel, dy, cancel, scrolled]) => {
      const el = document.querySelector(sel), r = el.getBoundingClientRect();
      const ev = (type, d) => el.dispatchEvent(new PointerEvent(type, { bubbles: true, pointerType: 'touch',
        pointerId: 7, isPrimary: true, clientX: r.x + r.width / 2, clientY: r.y + r.height / 2 + d }));
      if (scrolled) document.dispatchEvent(new Event('scroll'));
      ev('pointerdown', 0); if (dy) ev('pointermove', dy); ev(cancel ? 'pointercancel' : 'pointerup', dy); }""",
                  [sel, dy, cancel, scrolled])


def swipe(page, sel="body"):
    """Scrolls the page with a finger that starts on `sel` (the left margin for body). WebKit has no swipe
    to drive, so it gets the pointer events a swipe sends."""
    if page.context.browser.browser_type.name != "chromium":
        pointer_gesture(page, sel, dy=-140, cancel=True)
        return stays(page)
    x, y = (15, 560) if sel == "body" else centre(page, sel)
    cdp = page.context.new_cdp_session(page)
    cdp.send("Input.dispatchTouchEvent", {"type": "touchStart", "touchPoints": [{"x": x, "y": y}]})
    for k in range(1, 8):
        cdp.send("Input.dispatchTouchEvent", {"type": "touchMove", "touchPoints": [{"x": x, "y": y - 20 * k}]})
        page.wait_for_timeout(16)
    page.wait_for_timeout(100)   # the finger rests, or the page flings on and the next tap only stops it
    cdp.send("Input.dispatchTouchEvent", {"type": "touchEnd", "touchPoints": []})
    cdp.detach()
    page.wait_for_timeout(200)
    return page.evaluate(OPEN_JS)


@pytest.mark.parametrize("sel, text", [("#focusable", "Focusable tip"), ("#plain", "Plain tip")])
def test_tap_reopens_after_a_swipe_closed_it(phone, sel, text):
    tap(phone, sel)
    opens(phone, text)
    assert swipe(phone) is None, "the swipe closes it"
    tap(phone, sel)
    opens(phone, text)
    tap(phone, sel)
    assert stays(phone) == text, "a second tap leaves it open"


def test_tap_on_another_tip_switches_and_stays(phone):
    for sel, text in (("#focusable", "Focusable tip"), ("#plain", "Plain tip"), ("#focusable", "Focusable tip")):
        tap(phone, sel)
        opens(phone, text)
        assert stays(phone) == text
    swipe(phone)
    tap(phone, "#plain")
    opens(phone, "Plain tip")
    assert stays(phone) == "Plain tip"


def test_only_a_tap_opens(phone):
    tap(phone, "#plain")
    opens(phone, "Plain tip")
    swipe(phone)
    assert swipe(phone, "#plain") is None, "a swipe that starts on the tip"
    pointer_gesture(phone, "#plain", dy=20)
    assert stays(phone) is None, "a press that moved"
    pointer_gesture(phone, "#in-box")
    assert stays(phone) is None, "a press inside a tooltip box"
    pointer_gesture(phone, "#plain", dy=4)   # a small wobble
    opens(phone, "Plain tip")


def test_a_touch_that_stops_a_scroll_opens_nothing(phone):
    pointer_gesture(phone, "#plain", scrolled=True)
    assert stays(phone) is None
    tap(phone, "#plain")
    opens(phone, "Plain tip")


@pytest.mark.parametrize("sel, text", [("#focusable", "Focusable tip"), ("#plain", "Plain tip")])
def test_a_tapped_box_closes_on_a_page_scroll(phone, sel, text):
    tap(phone, sel)
    opens(phone, text)
    phone.wait_for_timeout(450)   # past the 400 ms in which the tap's own focus may scroll
    phone.evaluate("() => document.querySelector('.chart-tooltip').dispatchEvent(new Event('scroll'))")
    assert stays(phone) == text, "a scroll inside the box keeps it"
    if phone.context.browser.browser_type.name == "chromium":
        swipe(phone, sel)
    else:
        phone.evaluate("() => document.dispatchEvent(new Event('scroll'))")
    opens(phone, None)


@pytest.mark.parametrize("sel", ["#in-button", "#in-link"])
def test_a_tip_inside_a_control_is_left_to_the_control(phone, sel):
    pointer_gesture(phone, sel)
    assert stays(phone) is None
    tap(phone, sel)
    swipe(phone)
    tap(phone, sel)
    if sel == "#in-button":
        phone.wait_for_function("() => document.querySelector('button').dataset.clicks === '2'", timeout=3000)


def test_mouse_hover_opens_and_closes(browser):
    context = browser.new_context(viewport={"width": 800, "height": 600})
    page = load(context)
    for sel, text in (("#focusable", "Focusable tip"), ("#plain", "Plain tip")):
        page.hover(sel)
        opens(page, text)
        page.mouse.move(700, 20)
        opens(page, None)
    context.close()
