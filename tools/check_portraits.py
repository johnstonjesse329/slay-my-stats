"""On a phone, opening or closing a character's row on the Overview must not move its portrait.

    infra/.venv/Scripts/python tools/check_portraits.py [--profile SLUG]

WebKit as an iPhone, at four widths: every row's portrait and caret is measured from its own card's top left
corner before the row opens, open, and closed again, and all three must be the same. Starts its own preview of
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
  const button = card.querySelector('.asc-toggle'), caret = getComputedStyle(button);
  return {name: card.querySelector('.asc-name').textContent.trim(),
          portrait: [r.left - c.left, r.top - c.top, r.width, r.height].map(Math.round),
          caret: [Math.round(button.getBoundingClientRect().top - c.top + parseFloat(caret.paddingTop)), caret.alignItems]};
})"""


def measure(page):
    """(before, open, closed again) for every row."""
    buttons = page.locator("#asc-tracker-cards .asc-toggle")
    states = [page.evaluate(PLACES)]
    for _ in range(2):
        for i in range(buttons.count()):
            buttons.nth(i).click()
        states.append(page.evaluate(PLACES))
    return states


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
                before, opened, closed = measure(page)
                rows += len(before)
                for state, got in (("open", opened), ("closed again", closed)):
                    for was, now in zip(before, got):
                        if was != now:
                            failures.append(f"{width}px {was['name']}, {state}: portrait {was['portrait']} -> "
                                            f"{now['portrait']}, caret {was['caret']} -> {now['caret']}")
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
