"""tools/check_popups.py's own guards, in a bare browser page (no server, no built site).

A pop-up measured before its picture loaded (a 2x2 border-only box) must be reported as "not sized",
not as "clipped or covered"; settle() must wait for a box that is itself a picture; and a trigger
that names the box it should open (`expect`) fails with the box's state instead of passing as
"no pop-up". Skipped when Playwright or its browser is missing.

    infra\\.venv\\Scripts\\python.exe -m pytest infra/tests/test_check_popups.py
"""
import base64
import json
import sys
import time
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(REPO / "tools")]

sync_api = pytest.importorskip("playwright.sync_api")
import check_popups  # noqa: E402

PNG = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==")
DATA_URL = "data:image/png;base64," + base64.b64encode(PNG).decode()
SCRIPT = check_popups.HELPERS.replace("%INVENTORY%", json.dumps(check_popups.INVENTORY))


@pytest.fixture(scope="module")
def browser():
    with sync_api.sync_playwright() as p:
        try:
            b = p.chromium.launch()
        except Exception as exc:
            pytest.skip(f"no chromium: {exc}")
        yield b
        b.close()


@pytest.fixture()
def page(browser):
    pg = browser.new_page(viewport={"width": 800, "height": 600})
    yield pg
    pg.close()


def load(page, body, style="", wait="load"):
    page.set_content(f"<html><head><style>body{{margin:0}}{style}</style></head><body>{body}</body></html>", wait_until=wait)
    page.evaluate(SCRIPT)
    page.evaluate("() => window.__pc.snap()")


def inspect(page):
    return page.evaluate("async () => { await window.__pc.settle(); return window.__pc.inspect({rects: [], pts: []}); }")


def problems(res):
    return [p for r in res for p in r["probs"]]


def test_unsized_box_is_not_blamed_on_what_covers_it(page):
    # A border-only 2x2 box next to a sibling: its corners all land on the sibling.
    load(page, '<div id="head" style="position:absolute;left:100px;top:100px;width:300px;height:100px;background:#ccc"></div>'
               '<div class="event-art-preview" data-placed="1" style="position:absolute;left:200px;top:150px;'
               'width:0;height:0;border:1px solid red;padding:0"></div>')
    probs = problems(inspect(page))
    assert any("popup not sized" in p or "too small" in p for p in probs), probs
    assert not any("not the box (clipped or covered)" in p for p in probs), probs


def test_normal_box_has_no_problems(page):
    load(page, '<div class="event-art-preview" data-placed="1" style="position:absolute;left:200px;top:150px;'
               'width:200px;height:100px;background:#468"></div>')
    assert problems(inspect(page)) == []


def test_settle_waits_for_a_box_that_is_itself_a_picture(page):
    held = []
    page.route("**/slow.png", lambda route: held.append(route))
    load(page, '<img class="event-art-preview" data-placed="1" src="http://example.test/slow.png" '
               'style="position:absolute;left:200px;top:150px;min-width:20px;min-height:20px">', wait="commit")
    assert page.evaluate("() => !document.querySelector('.event-art-preview').complete")
    page.evaluate("() => { window.__done = false; window.__pc.settle().then(() => { window.__done = true; }); }")
    time.sleep(0.2)
    assert page.evaluate("() => window.__done") is False
    deadline = time.time() + 5
    while not held and time.time() < deadline:
        page.wait_for_timeout(20)
    assert held, "the picture request never started"
    held[0].fulfill(status=200, content_type="image/png", body=PNG)
    page.wait_for_function("() => window.__done === true", timeout=5000)
    assert page.evaluate("() => document.querySelector('.event-art-preview').complete")


def test_expect_fails_a_box_that_loads_but_stays_hidden(page):
    load(page, f'<img class="trigger" src="{DATA_URL}" style="position:absolute;left:100px;top:100px;width:60px;height:60px">'
               f'<img class="event-art-preview" src="{DATA_URL}" style="position:absolute;left:300px;top:100px;width:100px;height:100px">',
         ".event-art-preview{display:none;visibility:hidden}.trigger:hover + .event-art-preview{display:block}")
    page.wait_for_function("() => [...document.images].every(i => i.complete)")
    rep = check_popups.Report(None, False, None)
    check_popups.run_element_group(page, rep, (800, 600), "solo", "event-art", ".trigger", modes=("center",),
                                   edge_modes=("center",), limit=1, expect=".event-art-preview")
    assert rep.failed == 1, (rep.fails, rep.skipped)
    assert "image loaded but box stays hidden (display block, visibility hidden)" in rep.fails[0], rep.fails
