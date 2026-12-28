"""Phone layouts of Runs, the ascension tracker and Partners, and none of them on a desktop.

At 390px: the line over the Jump to bar names the selected run and follows a tap on another row; a jump lands its
section below the bar; a character's row in the tracker opens and closes, and stays open across a filter change;
a partner tile is one short row. At 1280px the line and the rows' buttons are not there to see.

Starts its own preview of the built dist/ (run build_site.py first):

    SMS_LOCAL_USERS=<local_data/users> python tools/browser_checks/test_phone_pages.py [slug]
"""
import sys
from pathlib import Path

from playwright.sync_api import sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from preview_server import start_server, stop_server   # noqa: E402

SLUG = sys.argv[1] if len(sys.argv) > 1 else "splitswigs"
# The line's text against the selected row's cells, both as drawn.
AGREES = """() => {
  const line = document.getElementById('detail-run-line').textContent.replace(/\\s+/g, ' ').trim();
  const row = document.querySelector('.detail-run-item.active');
  const cell = name => row.querySelector('.detail-run-' + name).textContent.trim();
  const who = row.querySelector('.detail-run-char .char-label').textContent.trim();
  const word = cell('won') === 'W' ? 'Win' : 'Loss';
  const asc = cell('asc');   // empty for Dread, which is its gem
  // A row for one of several same-day attempts shows only the start time; the line has the date before it.
  const date = cell('date'), tail = line.split(' · ').pop();
  const dated = date.includes('/') ? tail === date : /^\\d+\\/\\d+\\/\\d\\d /.test(tail) && tail.endsWith(' ' + date);
  return line.startsWith(who + ' ' + asc) && line.includes(word + ' · ' + cell('floor') + ' · ') && dated;
}"""
# The open row is the run asked for and the line matches it (the line waits for the run's build data).
SHOWS = "ts => document.querySelector('.detail-run-item.active')?.dataset.ts === ts && (" + AGREES + ")()"
# The stuck floor-chart controls against the bottom of the Jump to bar.
JOIN = """() => {
  const nav = document.querySelector('#detail-content .detail-section-nav').getBoundingClientRect();
  const controls = document.querySelector('#detail-content .detail-floor-controls').getBoundingClientRect();
  return {height: controls.height, gap: controls.top - nav.bottom};
}"""
# Where the jump landed: the section's top against the bottom of the line and bar.
LANDING = """id => {
  const line = document.getElementById('detail-run-line').getBoundingClientRect();
  const nav = document.querySelector('#detail-content .detail-section-nav').getBoundingClientRect();
  return {lineTop: line.top, lineBottom: line.bottom, navTop: nav.top, navBottom: nav.bottom,
          top: document.getElementById(id).getBoundingClientRect().top};
}"""
NO_OVERFLOW = "() => document.documentElement.scrollWidth <= document.documentElement.clientWidth"


def open_page(browser, base, path, ready, errors, width=390, height=844):
    phone = width <= 700
    context = browser.new_context(viewport={"width": width, "height": height}, has_touch=phone, is_mobile=phone,
                                  reduced_motion="reduce")
    page = context.new_page()
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.goto(base + path)
    page.wait_for_selector(ready, timeout=60000)
    page.wait_for_load_state("networkidle")
    return page


def runs(browser, base, errors):
    page = open_page(browser, base, f"/u/{SLUG}#detail", ".detail-run-item.active", errors)
    line = page.locator("#detail-run-line")
    assert line.is_visible() and page.evaluate(AGREES), line.inner_text()
    rows = page.locator(".detail-run-item")
    first, second = (rows.nth(i).get_attribute("data-ts") for i in (0, 1))
    rows.nth(1).click()
    page.wait_for_function(SHOWS, arg=second)
    # A link to the first run again (the hash) is followed by the line too.
    page.evaluate("ts => { location.hash = 'detail/' + ts; }", first)
    page.wait_for_function(SHOWS, arg=first)
    for section in ("detail-deck-relics", "detail-timeline", "detail-floor-charts"):
        page.click(f"#detail-content [data-section='{section}']")
        page.wait_for_timeout(600)
        got = page.evaluate(LANDING, section)
        assert got["lineTop"] <= 0.5 and got["navTop"] <= got["lineBottom"] + 0.5, got   # stuck, with no gap
        assert got["navBottom"] - 0.5 <= got["top"] < got["navBottom"] + 60, (section, got)
    # Further into the floor charts their controls are stuck, flush under the bar.
    page.evaluate("scrollBy(0, 600)")
    page.wait_for_timeout(600)
    got = page.evaluate(JOIN)
    assert got["height"] > 0 and abs(got["gap"]) <= 0.5, got
    assert page.evaluate(NO_OVERFLOW)
    page.context.close()


def tracker(browser, base, errors):
    page = open_page(browser, base, f"/u/{SLUG}", "#asc-tracker-cards .asc-card", errors)
    card = page.locator("#asc-tracker-cards .asc-card").first
    button = card.locator(".asc-toggle")
    pips = card.locator(".asc-pips").first
    assert button.get_attribute("aria-expanded") == "false" and not pips.is_visible()
    assert button.bounding_box()["height"] >= 44
    button.click()
    assert button.get_attribute("aria-expanded") == "true" and pips.is_visible()
    assert card.locator(".asc-milestone-open").first.is_visible()
    card.locator(".asc-milestone-open").first.click()
    page.click(".asc-dialog-close")
    assert button.get_attribute("aria-expanded") == "true"
    # A filter change draws the cards again.
    page.evaluate("() => { document.querySelector('.asc-card').dataset.old = '1'; updateAll(filterRuns()); }")
    assert card.get_attribute("data-old") is None
    assert button.get_attribute("aria-expanded") == "true" and pips.is_visible()
    button.click()
    assert button.get_attribute("aria-expanded") == "false" and not pips.is_visible()
    assert page.evaluate(NO_OVERFLOW)
    # On the closed row the A10 figure is still its own link: it jumps to the run and opens nothing.
    link = card.locator(".asc-big .pb-stat-link").first
    assert link.bounding_box()["height"] >= 44
    link.click()
    page.wait_for_selector(".detail-run-item.active")
    assert page.evaluate("() => location.hash.startsWith('#detail/')")
    assert button.get_attribute("aria-expanded") == "false"
    page.context.close()


def partners(browser, base, errors):
    page = open_page(browser, base, f"/u/{SLUG}#partners", ".partners-grid .roster-card", errors)
    tile = page.locator(".partners-grid .roster-card").first
    names, figures = tile.locator(".partners-names").bounding_box(), tile.locator(".rs-tiles").bounding_box()
    assert figures["x"] >= names["x"] + names["width"] and 44 <= tile.bounding_box()["height"] < 120
    assert page.evaluate(NO_OVERFLOW)
    page.context.close()


def desktop(browser, base, errors):
    page = open_page(browser, base, f"/u/{SLUG}", "#asc-tracker-cards .asc-card", errors, 1280, 800)
    assert page.locator(".asc-toggle:visible").count() == 0
    assert page.locator("#asc-tracker-cards .asc-pips:visible").count() > 0
    assert page.locator(".asc-mode-label").nth(1).inner_text() == "Multiplayer"
    page.context.close()
    page = open_page(browser, base, f"/u/{SLUG}#detail", ".detail-run-item.active", errors, 1280, 800)
    assert not page.locator("#detail-run-line").is_visible()
    page.context.close()


def main():
    proc, base = start_server()
    errors = []
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch()
            for check in (runs, tracker, partners, desktop):
                check(browser, base, errors)
                print("ok:", check.__name__, flush=True)
            browser.close()
    finally:
        stop_server(proc)
    assert not errors, errors
    print("ok")


if __name__ == "__main__":
    main()
