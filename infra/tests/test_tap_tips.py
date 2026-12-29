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
    page.evaluate("() => scrollTo(0, 0)")
    page.wait_for_timeout(50)
    box = page.locator(sel).bounding_box()
    return box["x"] + box["width"] / 2, box["y"] + box["height"] / 2


def tap(page, sel, wait=200):   # 200 ms: past the 150 ms hide grace
    page.touchscreen.tap(*centre(page, sel))
    page.wait_for_timeout(wait)
    return page.evaluate(OPEN_JS)


def pointer_gesture(page, sel, dy=0, cancel=False):
    """A touch as pointer events alone: no mouse events or focus follow it."""
    page.evaluate("""([sel, dy, cancel]) => { const el = document.querySelector(sel), r = el.getBoundingClientRect();
      const ev = (type, d) => el.dispatchEvent(new PointerEvent(type, { bubbles: true, pointerType: 'touch',
        pointerId: 7, isPrimary: true, clientX: r.x + r.width / 2, clientY: r.y + r.height / 2 + d }));
      ev('pointerdown', 0); if (dy) ev('pointermove', dy); ev(cancel ? 'pointercancel' : 'pointerup', dy); }""",
                  [sel, dy, cancel])
    page.wait_for_timeout(200)
    return page.evaluate(OPEN_JS)


def swipe(page, sel="body"):
    """Scrolls the page with a finger that starts on `sel` (the left margin for body). WebKit has no swipe
    to drive, so it gets the pointer events a swipe sends."""
    if page.context.browser.browser_type.name != "chromium":
        return pointer_gesture(page, sel, dy=-140, cancel=True)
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
    assert tap(phone, sel) == text
    for attempt in range(3):
        assert swipe(phone) is None, "the swipe closes it"
        assert tap(phone, sel) == text, f"reopen {attempt + 1}"
    assert tap(phone, sel) == text, "a second tap leaves it open"


def test_tap_on_another_tip_switches_and_stays(phone):
    assert tap(phone, "#focusable") == "Focusable tip"
    assert tap(phone, "#plain", wait=500) == "Plain tip"
    assert tap(phone, "#focusable", wait=500) == "Focusable tip"
    swipe(phone)
    assert tap(phone, "#plain", wait=500) == "Plain tip"


def test_only_a_tap_opens(phone):
    assert tap(phone, "#plain") == "Plain tip"
    swipe(phone)
    assert swipe(phone, "#plain") is None, "a swipe that starts on the tip"
    assert pointer_gesture(phone, "#plain", dy=20) is None, "a press that moved"
    assert pointer_gesture(phone, "#in-box") is None, "a press inside a tooltip box"
    assert pointer_gesture(phone, "#plain", dy=4) == "Plain tip", "a small wobble"


@pytest.mark.parametrize("sel", ["#in-button", "#in-link"])
def test_a_tip_inside_a_control_is_left_to_the_control(phone, sel):
    assert pointer_gesture(phone, sel) is None
    tap(phone, sel)
    swipe(phone)
    assert tap(phone, sel) is None
    if sel == "#in-button":
        assert phone.locator("button").get_attribute("data-clicks") == "2"


def test_mouse_hover_opens_and_closes(browser):
    context = browser.new_context(viewport={"width": 800, "height": 600})
    page = load(context)
    for sel, text in (("#focusable", "Focusable tip"), ("#plain", "Plain tip")):
        page.hover(sel)
        page.wait_for_timeout(250)
        assert page.evaluate(OPEN_JS) == text
        page.mouse.move(700, 20)
        page.wait_for_timeout(300)
        assert page.evaluate(OPEN_JS) is None
    context.close()
