"""
Browser check for the phone and press-feedback polish. Local only (its own preview server, like
tools/check_overflow.py). Needs a built dist/ and synced local profiles.

    python tools/check_polish.py            # starts its own server
    python tools/check_polish.py --base http://127.0.0.1:8415 -v

Fails (exit 1) when, on the 390x844 phone profile and pages:
  input font       an input, select or textarea computes under 16px (iOS zooms the page in on focus)
  touch target     a profile bar or tab control (page tab, filter summary, toggle/char button, segmented
                   button on Players and OP runs) is under 44px tall
And at 1920x1080, when pressing the mouse down on a pill/tab/button or a run row changes nothing
(no shared :active rule: the computed transform and background are the same as at rest).
Exit 2 when it cannot run, 0 when clean.
"""
import argparse
import sys
import time
from pathlib import Path
from urllib.parse import urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parent))
from preview_server import ROOT, start_server, stop_server   # noqa: E402
from check_overflow import open_profile, candidate_slugs, new_context, expand_folds   # noqa: E402

PHONE = (390, 844, 2, True)
DESKTOP = (1920, 1080, 1, False)
# Controls that must be 44px tall on the phone profile (visible ones only).
TOUCH = ".page-tab, .filter-summary, .toggle-btn, .char-btn, .roster-seg-btn, .opb-tab"
# Controls that must change when pressed.
PRESS = [".page-tab", ".toggle-btn", ".char-btn", ".detail-run-item:not(.active)", ".roster-seg-btn", ".site-link", ".opb-tab", ".pill"]

INPUT_JS = """() => [...document.querySelectorAll('input, select, textarea')]
  .filter(e => !['checkbox', 'radio', 'hidden', 'range', 'color', 'file'].includes(e.type) && e.getClientRects().length)
  .map(e => [e.tagName.toLowerCase() + (e.id ? '#' + e.id : '') + (e.className && typeof e.className === 'string' ? '.' + e.className.split(' ')[0] : ''), parseFloat(getComputedStyle(e).fontSize)])
  .filter(([, fs]) => fs < 16)"""

TOUCH_JS = """sel => [...document.querySelectorAll(sel)]
  .filter(e => e.getClientRects().length && getComputedStyle(e).visibility !== 'hidden')
  .map(e => [e.tagName.toLowerCase() + '.' + String(e.className).split(' ')[0], Math.round(e.getBoundingClientRect().height * 10) / 10])
  .filter(([, h]) => h < 44)"""

STATE_JS = "e => { const s = getComputedStyle(e); return [s.transform, s.backgroundColor]; }"


def phone_checks(browser, base, slug, fails, verbose):
    ctx, page, _ = open_profile(browser, base, slug, PHONE, "#overview")
    try:
        for tab in ("overview", "cards", "seeds", "detail", "events"):
            page.evaluate("h => { location.hash = h; }", "#" + tab)
            page.wait_for_timeout(500)
            expand_folds(page)
            for name, fs in page.evaluate(INPUT_JS):
                fails.append(f"input font   phone profile #{tab} {name}: {fs}px")
            for name, h in page.evaluate(TOUCH_JS, TOUCH):
                fails.append(f"touch target phone profile #{tab} {name}: {h}px tall")
    finally:
        ctx.close()
    for url in ("/players", "/op-runs"):
        ctx = new_context(browser, PHONE)
        page = ctx.new_page()
        try:
            page.goto(f"{base}{url}", wait_until="domcontentloaded")
            page.wait_for_timeout(1500)
            for name, fs in page.evaluate(INPUT_JS):
                fails.append(f"input font   phone {url} {name}: {fs}px")
            for name, h in page.evaluate(TOUCH_JS, TOUCH):
                fails.append(f"touch target phone {url} {name}: {h}px tall")
        finally:
            ctx.close()


def press_checks(browser, base, slug, fails, verbose):
    ctx, page, _ = open_profile(browser, base, slug, DESKTOP, "#detail")
    try:
        page.wait_for_timeout(1000)
        seen = 0
        for sel in PRESS:
            el = next((e for e in page.query_selector_all(sel) if e.is_visible()), None)
            if not el:
                continue
            seen += 1
            el.scroll_into_view_if_needed()
            box = el.bounding_box()
            page.mouse.move(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
            page.wait_for_timeout(300)
            hover = el.evaluate(STATE_JS)
            page.mouse.down()
            page.wait_for_timeout(250)
            down = el.evaluate(STATE_JS)
            page.mouse.move(2, 2)   # release off the control: no click
            page.mouse.up()
            if verbose:
                print(f"  press {sel}: {hover} -> {down}")
            if down == hover:
                fails.append(f"no :active   {sel} looks the same pressed as hovered {hover}")
        if seen < 4:
            fails.append(f"no :active   only {seen} of the control types were found to press")
    finally:
        ctx.close()


def main():
    ap = argparse.ArgumentParser(description="Phone input size, touch targets and pressed state (local only).")
    ap.add_argument("--base")
    ap.add_argument("--profile")
    ap.add_argument("-v", "--verbose", action="store_true")
    args = ap.parse_args()
    if args.base and urlsplit(args.base).hostname not in ("localhost", "127.0.0.1"):
        sys.exit(f"check_polish: refusing {args.base}: only localhost / 127.0.0.1 is allowed")
    if not (ROOT / "dist" / "index.html").exists():
        print("check_polish: no dist/ here; run python build_site.py first", file=sys.stderr)
        return 2
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        print("check_polish: Playwright is missing (use infra/.venv/Scripts/python)", file=sys.stderr)
        return 2
    proc, fails = None, []
    try:
        base, slug = (args.base.rstrip("/"), None) if args.base else (None, None)
        if not base:
            proc, base = start_server()
        slug = args.profile or candidate_slugs()[0]
        with sync_playwright() as p:
            browser = p.chromium.launch()
            try:
                phone_checks(browser, base, slug, fails, args.verbose)
                press_checks(browser, base, slug, fails, args.verbose)
            finally:
                browser.close()
    except Exception as exc:
        print(f"check_polish: could not finish ({type(exc).__name__}): {str(exc).splitlines()[0][:300]}", file=sys.stderr)
        return 2
    finally:
        stop_server(proc)
    if fails:
        print(f"check_polish: {len(fails)} problem(s):", file=sys.stderr)
        for f in fails:
            print("  FAIL " + f, file=sys.stderr)
        return 1
    print("check_polish: OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
