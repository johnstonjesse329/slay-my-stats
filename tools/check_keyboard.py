"""
Browser check for keyboard use and what assistive technology is told. Local only: starts its own
preview server (like tools/check_overflow.py) and never touches a live site.

    python tools/check_keyboard.py [--slug splitswigs] [--shots output/keyboard]

Needs a built dist/ (python build_site.py), Playwright (infra/.venv) and local_data/users.

Fails (one line each, exit 1) when:
  tab selected      the active profile tab has no aria-current="page", or another tab has one
  run list          the run list is not one Tab stop with role="listbox"/"option", ArrowDown does not move
                    focus to the next row, or Enter on it does not open that run
  banner stat       a run banner stat with a tooltip cannot take focus, or focusing it shows no tooltip
  Esc Filters       Escape does not fold the Filters panel, or focus does not return to its button
  Esc dropdown      the same for the build dropdown and the run list's archetype/act dropdowns
Exit 2 when it cannot run.
"""
import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from preview_server import ROOT, start_server, stop_server, local_slugs   # noqa: E402


def run(base, slug, shots):
    from playwright.sync_api import sync_playwright
    fails = []
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page(viewport={"width": 1920, "height": 1080})
        page.set_default_timeout(30000)
        page.goto(f"{base}/u/{slug}#detail", wait_until="domcontentloaded")
        page.wait_for_function("window.DATA && DATA.runsData && DATA.runsData.length", timeout=60000)
        page.wait_for_timeout(800)
        if shots:
            Path(shots).mkdir(parents=True, exist_ok=True)

        # 1. profile tabs
        cur = page.eval_on_selector_all(".page-tab", "els => els.map(e => [e.classList.contains('active'), e.getAttribute('aria-current')])")
        if not cur or any((a and c != "page") or (not a and c) for a, c in cur):
            fails.append(f"tab selected: active/aria-current per tab = {cur}")

        # 2. run list
        stops = page.eval_on_selector_all("#detail-run-list .detail-run-item", "els => els.filter(e => e.tabIndex >= 0).length")
        n_rows = page.locator("#detail-run-list .detail-run-item").count()
        roles = page.evaluate("""() => [document.querySelector('#detail-run-list [role=listbox]') !== null,
            [...document.querySelectorAll('#detail-run-list .detail-run-item')].every(e => e.getAttribute('role') === 'option')]""")
        if stops != 1 or not all(roles):
            fails.append(f"run list: {stops} Tab stops over {n_rows} rows, listbox/option roles = {roles}")
        active = page.locator("#detail-run-list .detail-run-item.active")
        active.focus()
        before = active.get_attribute("data-ts")
        page.keyboard.press("ArrowDown")
        nxt = page.evaluate("document.activeElement.dataset ? document.activeElement.dataset.ts : null")
        if not nxt or nxt == before:
            fails.append(f"run list: ArrowDown left focus on {nxt} (was {before})")
        else:
            page.keyboard.press("Enter")
            page.wait_for_timeout(300)
            if f"/{nxt}" not in page.evaluate("location.hash") or page.get_attribute("#detail-run-list .detail-run-item.active", "data-ts") != nxt:
                fails.append(f"run list: Enter on row {nxt} did not open it (hash {page.evaluate('location.hash')})")
        # Tab out of the list goes past all the rows in one press
        page.locator("#detail-run-list .detail-run-item.active").focus()
        page.keyboard.press("Tab")
        if page.evaluate("!!document.activeElement.closest('#detail-run-list')"):
            fails.append("run list: Tab stayed inside the list")

        # 3. banner stats
        tips = page.locator(".run-headline-stat[data-tip]")
        if tips.count() == 0:
            fails.append("banner stat: no tooltip stat found on the run page")
        else:
            first = tips.first
            if first.get_attribute("tabindex") != "0":
                fails.append("banner stat: tooltip stat has no tabindex")
            else:
                page.keyboard.press("Escape")
                page.locator("body").press("Tab")   # make the last input the keyboard
                first.focus()
                page.wait_for_timeout(250)
                tip = first.get_attribute("data-tip")
                if not page.evaluate("""(tip) => [...document.querySelectorAll('body *')].some(e => e.children.length === 0
                        && e.textContent.trim() === tip && e.getClientRects().length && !e.closest('.run-headline-stat'))""", tip):
                    fails.append("banner stat: focusing it shows no tooltip")
                if shots:
                    page.screenshot(path=str(Path(shots) / "banner-focus.png"))

        # 4. Esc on Filters (profile page) and the build dropdown
        summary = page.locator("#shared-filter-summary")
        if summary.get_attribute("aria-expanded") != "true":
            summary.click()
        page.wait_for_timeout(150)
        page.locator("#shared-build-toggle").click()
        page.wait_for_timeout(150)
        page.keyboard.press("Escape")
        if page.locator("#shared-build-panel").is_visible() or page.evaluate("document.activeElement.id") != "shared-build-toggle":
            fails.append("Esc dropdown: build dropdown still open or focus not on its button")
        if summary.get_attribute("aria-expanded") != "true":
            fails.append("Esc dropdown: one Escape also folded the Filters panel (should close only the innermost)")
        page.keyboard.press("Escape")
        if summary.get_attribute("aria-expanded") != "false" or page.evaluate("document.activeElement.id") != "shared-filter-summary":
            fails.append("Esc Filters: panel still open or focus not back on its button")

        # 5. Esc on a run-list dropdown
        for sel in ("#detail-act-filter", "#detail-tag-filter", "#detail-partner-filter"):
            btn = page.locator(f"{sel} .tag-filter-summary")
            if not btn.is_visible():
                continue
            btn.click()
            page.keyboard.press("Escape")
            if btn.get_attribute("aria-expanded") != "false" or not page.evaluate(f"document.activeElement === document.querySelector('{sel} .tag-filter-summary')"):
                fails.append(f"Esc dropdown: {sel} still open or focus not on its button")
        browser.close()
    return fails


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--slug", default="splitswigs")
    ap.add_argument("--shots")
    args = ap.parse_args()
    if not (ROOT / "dist").is_dir():
        sys.exit("check_keyboard: no dist/; run python build_site.py first")
    if args.slug not in local_slugs():
        print(f"check_keyboard: profile {args.slug} not in local_data/users")
        sys.exit(2)
    proc, base = start_server()
    try:
        fails = run(base, args.slug, args.shots)
    finally:
        stop_server(proc)
    for f in fails:
        print("FAIL", f)
    print(f"check_keyboard: {len(fails)} failure(s)")
    sys.exit(1 if fails else 0)


if __name__ == "__main__":
    main()
