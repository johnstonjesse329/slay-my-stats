"""On a phone, opening or closing a character's row on the Overview must not move its portrait.

    infra/.venv/Scripts/python tools/check_portraits.py [--profile SLUG]

WebKit as an iPhone, at four widths: every row's portrait and caret is measured from its own card's top left
corner before the row opens, open, after a redraw while open, and closed again, and all must be the same. A row
The rows are also checked after the phone is turned and back while open. Closed rows must all be the same height
with their Solo and Multi labels level. Starts its own preview of
the built dist/ (python build_site.py first). Exits 1 on a failure, 2 when it cannot run.
"""
import argparse
import sys
from pathlib import Path

from playwright.sync_api import sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parent))
from preview_server import OVERFLOW_PROFILE, pinned_slug, start_server, stop_server   # noqa: E402

# Common iPhone widths, and one under the 380px rules.
WIDTHS = (430, 390, 375, 320)
PLACES = """() => [...document.querySelectorAll('#asc-tracker-cards .asc-card')].map(card => {
  const c = card.getBoundingClientRect();
  const r = card.querySelector('.asc-portrait').getBoundingClientRect();
  const button = card.querySelector('.asc-toggle'), b = button.getBoundingClientRect();
  // The caret is drawn centred in the button, at its right edge.
  return {name: card.querySelector('.asc-name').textContent.trim(), open: button.getAttribute('aria-expanded') === 'true',
          height: Math.round(c.height),
          labels: [...card.querySelectorAll('.asc-mode-label')].map(l => Math.round(l.getBoundingClientRect().top - c.top)),
          portrait: [r.left - c.left, r.top - c.top, r.width, r.height].map(Math.round),
          caret: [b.top - c.top + b.height / 2, c.right - b.right].map(Math.round)};
})"""


def toggle_all(page):
    buttons = page.locator("#asc-tracker-cards .asc-toggle")
    for i in range(buttons.count()):
        buttons.nth(i).click(position={"x": 10, "y": 10})   # the middle is close to the A10 link


def differences(label, want, got, is_open):
    if len(want) != len(got):
        return [f"{label}: {len(want)} rows became {len(got)}"]
    out = []
    for was, now in zip(want, got):
        if now["open"] != is_open:
            out.append(f"{label} {now['name']}: expected the row {'open' if is_open else 'closed'}")
        elif (was["portrait"], was["caret"]) != (now["portrait"], now["caret"]):
            out.append(f"{label} {was['name']}: portrait {was['portrait']} -> {now['portrait']}, "
                       f"caret {was['caret']} -> {now['caret']}")
    return out


def uneven(label, rows):
    """Closed rows of different heights, or with Solo and Multi labels not level."""
    out = [f"{label} {r['name']}: Solo and Multi labels at {r['labels']}" for r in rows if len(set(r["labels"])) != 1]
    heights = {r["height"] for r in rows}
    if len(heights) != 1:
        out.append(f"{label}: closed rows have heights {sorted(heights)}")
    return out


def measure(page, width):
    """The failures at one width, and how many rows were measured."""
    before = page.evaluate(PLACES)
    toggle_all(page)
    out = uneven(f"{width}px", before)
    out += differences(f"{width}px open", before, page.evaluate(PLACES), True)
    page.evaluate("() => updateAll(filterRuns())")
    out += differences(f"{width}px redrawn while open", before, page.evaluate(PLACES), True)
    # Turned to landscape (past the phone layout) and back with the rows still open, then closed.
    for size in ({"width": 844, "height": width}, {"width": width, "height": 800}):
        page.set_viewport_size(size)
        page.wait_for_timeout(300)
    out += differences(f"{width}px open, turned and back", before, page.evaluate(PLACES), True)
    toggle_all(page)
    closed = page.evaluate(PLACES)
    out += differences(f"{width}px closed again", before, closed, False) + uneven(f"{width}px closed again", closed)
    return out, len(before)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile", default=OVERFLOW_PROFILE)
    slug = pinned_slug(parser.parse_args().profile)
    proc, base = start_server()
    failures, rows = [], 0
    try:
        with sync_playwright() as pw:
            browser = pw.webkit.launch()
            for width in WIDTHS:
                context = browser.new_context(**{**pw.devices["iPhone 13"], "viewport": {"width": width, "height": 800}},
                                              reduced_motion="reduce")
                page = context.new_page()
                page.on("pageerror", lambda e: failures.append(f"page error: {e}"))
                page.goto(f"{base}/u/{slug}")
                page.wait_for_selector("#asc-tracker-cards .asc-portrait", timeout=60000)
                page.wait_for_load_state("networkidle")
                page.wait_for_function("() => [...document.querySelectorAll('.asc-portrait')].every(i => i.complete)")
                found, n = measure(page, width)
                failures += found
                rows += n
                context.close()
            browser.close()
    finally:
        stop_server(proc)
    if not rows:
        print("check_portraits: cannot run: no character rows", file=sys.stderr)
        return 2
    for f in failures:
        print("FAIL " + f)
    print(f"check_portraits: {len(failures)} failures, {rows} rows measured")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
