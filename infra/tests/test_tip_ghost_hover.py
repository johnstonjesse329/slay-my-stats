"""A tap that swaps the page leaves no tip open on what appears under the finger (js/tooltip.js).

WebKit re-hit-tests the tap's point a moment later and sends mouse-type hover events to the new element
there, though nothing moved. Playwright's WebKit sends them when the swap also scrolls the page (as opening a
run on a phone does), so the swap here scrolls a little; without a scroll it only sets :hover. Runs the real js/popup-place.js and js/tooltip.js in Chromium and WebKit on a
phone profile. Skipped when Playwright or a browser is missing.

    infra\\.venv\\Scripts\\python.exe -m pytest infra/tests/test_tip_ghost_hover.py
"""
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
SCRIPTS = [REPO / "js" / "popup-place.js", REPO / "js" / "tooltip.js"]

sync_api = pytest.importorskip("playwright.sync_api")

PAGE = """<!doctype html><html><head><meta name="viewport" content="width=device-width, initial-scale=1">
<style>
  body { margin: 0; height: 3000px }
  #go, .swapped { position: absolute; top: 200px; left: 0; width: 100%; height: 80px }
  .chart-tooltip { position: fixed; opacity: 0; pointer-events: none; background: #333; color: #fff }
  .chart-tooltip.tip-live { pointer-events: auto }
  .relic-tooltip-wrap { display: none }
  .run-boon-wrap:is(:hover, .tip-open) .relic-tooltip-wrap { display: block }
  body.suppress-hover-tooltips .relic-tooltip-wrap:not(.tip-open > *) { display: none !important }
</style></head><body>
<button id="go" type="button">Go</button>
<template id="tip"><div class="swapped" data-tip="Ghost tip">New page</div></template>
<template id="boon"><div class="swapped run-boon-wrap">New page<div class="relic-tooltip-wrap">Boon</div></div></template>
<script>window.Chart = { defaults: { plugins: { tooltip: {} } }, instances: {} };
  function swapTo(id, scroll) {
    const go = document.getElementById('go');
    go.onclick = () => { go.replaceWith(document.getElementById(id).content.cloneNode(true)); scrollBy(0, scroll); };
  }</script>
</body></html>"""

# The js/card-face.js lines: a scroll suppresses the :hover popups, the next mouse movement lifts that.
SUPPRESS_JS = """
window.addEventListener("scroll", () => document.body.classList.add("suppress-hover-tooltips"), { passive: true });
window.addEventListener("mousemove", () => document.body.classList.remove("suppress-hover-tooltips"));
"""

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


@pytest.fixture()
def phone(browser, playwright):
    context = browser.new_context(**playwright.devices["iPhone 14"])
    page = context.new_page()
    page.route("http://tips.test/", lambda route: route.fulfill(content_type="text/html", body=PAGE))
    page.goto("http://tips.test/")
    for script in SCRIPTS:
        page.add_script_tag(content=script.read_text(encoding="utf-8"))
    page.add_script_tag(content=SUPPRESS_JS)
    yield page
    context.close()


def swap(page, template, scroll=20):
    """Taps the button, which puts `template` under the finger, and waits out the late hover events.
    Returns the tapped point."""
    page.evaluate("([id, by]) => swapTo(id, by)", [template, scroll])
    box = page.locator("#go").bounding_box()
    point = box["x"] + box["width"] / 2, box["y"] + box["height"] / 2
    page.touchscreen.tap(*point)
    page.locator(".swapped").wait_for()
    page.wait_for_timeout(600)
    return point


def boon_shows(page):
    return page.locator(".relic-tooltip-wrap").is_visible()


def test_no_tip_opens_on_what_the_tap_revealed(phone):
    swap(phone, "tip")
    assert phone.evaluate(OPEN_JS) is None


@pytest.mark.parametrize("scroll", [20, 0])
def test_no_hover_popup_opens_on_what_the_tap_revealed(phone, scroll):
    swap(phone, "boon", scroll)
    assert not boon_shows(phone)


@pytest.mark.parametrize("dx", [0, 60])
def test_a_tap_then_opens_the_new_tip(phone, dx):
    x, y = swap(phone, "tip")
    phone.touchscreen.tap(x + dx, y)
    phone.wait_for_function(f"() => ({OPEN_JS})() === 'Ghost tip'", timeout=3000)
    phone.wait_for_timeout(300)
    assert phone.evaluate(OPEN_JS) == "Ghost tip"


def test_a_tap_then_opens_the_new_hover_popup(phone):
    x, y = swap(phone, "boon")
    phone.touchscreen.tap(x, y)
    phone.locator(".relic-tooltip-wrap").wait_for(timeout=3000)


@pytest.mark.parametrize("template", ["tip", "boon"])
def test_a_real_mouse_after_a_tap_opens_it(phone, template):
    x, y = swap(phone, template)
    phone.mouse.move(x, y + 200)
    phone.mouse.move(x + 30, y)
    if template == "tip":
        phone.wait_for_function(f"() => ({OPEN_JS})() === 'Ghost tip'", timeout=3000)
    else:
        phone.locator(".relic-tooltip-wrap").wait_for(timeout=3000)
