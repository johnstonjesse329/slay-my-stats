"""
Cheap browser smoke check of the site's scripts. Local only: it starts its own preview server (like
tools/check_overflow.py) and never touches a live site.

    python tools/check_bundle_smoke.py [--profile SLUG] [-v]

At 1920x1080, one browser, it visits every profile tab (Overview, Runs, a solo run, a multiplayer run,
Partners, Cards, Relics, Events, Seeds) of a local profile and every site page entry point (the front
page, Players, OP runs, About, Upload, What's new, Feedback), waits for each page's ready signal, and
fails (exit 1, one "FAIL <page> <what>" line each) on:
  script error     an uncaught exception or an unhandled promise rejection in the page
  script load      a script that failed to load (a request that failed, or an answer of 400 or more)
  not ready        the page never showed its ready signal (a profile: DATA and the tab's section; a site page:
                   the site bar and some text), which is what a script that stops half way looks like
It is the safety net under the narrower checks: a change to any js/*.js or site/*.js file runs it, so a
file no other check is mapped to still gets looked at. About 10 s.
Exit 2 when it cannot run (no dist/, no Playwright, no local profile), 0 when clean.
"""
import argparse
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from preview_server import start_server, stop_server   # noqa: E402
import check_overflow as co                            # noqa: E402

SIZE = (1920, 1080, 1, False)
# (name, hash, section that must show text). The same tabs check_numbers.py reads.
PROFILE_TABS = [("overview", "#overview", "#page-overview"), ("runs", "#detail", "#page-detail"),
                ("solo run", "#detail/{solo}", "#page-detail"), ("multi run", "#detail/{multi}", "#page-detail"),
                ("partners", "#partners", "#page-partners"), ("cards", "#cards", "#page-cards"),
                ("relics", "#relics", "#page-relics"), ("events", "#events", "#page-events"),
                ("seeds", "#seeds", "#page-seeds")]
SITE_PAGES = ["/", "/players", "/op-runs", "/hall-of-fame", "/about", "/upload", "/whats-new", "/feedback", "/tips"]
# The tab's section is marked data-ready by the app once its render, charts included, has finished (js/page-nav.js).
SECTION_JS = "sel => { const e = document.querySelector(sel); return !!e && e.hasAttribute('data-ready') && e.innerText.trim().length > 20; }"
# Setting a new hash first clears the target section's mark, so a mark left from the last visit is not mistaken for this one.
HOP_JS = "([h, sel]) => { if (location.hash !== h) { document.querySelector(sel)?.removeAttribute('data-ready'); location.hash = h; } window.scrollTo(0, 0); }"
SITE_READY_JS = "() => !!document.querySelector('.site-links .site-link') && document.body.innerText.trim().length > 40"


def watch(page, bag):
    page.on("pageerror", lambda e: bag.append(("script error", str(e).splitlines()[0][:200])))
    page.on("requestfailed", lambda r: bag.append(("script load", f"{r.url.rsplit('/', 1)[-1][:60]} failed"))
            if r.resource_type == "script" else None)
    page.on("response", lambda r: bag.append(("script load", f"{r.url.rsplit('/', 1)[-1][:60]} answered {r.status}"))
            if r.request.resource_type == "script" and r.status >= 400 else None)


def run(base, profile):
    from playwright.sync_api import sync_playwright
    fails, seen = [], 0
    with sync_playwright() as p:
        browser = p.chromium.launch()
        try:
            slug, runs = co.choose_runs(browser, base, profile)
            bag = []
            ctx, page, _ = co.open_profile(browser, base, slug, SIZE, "#overview", False, on_page=lambda pg: watch(pg, bag))
            for name, h, section in PROFILE_TABS:
                page.evaluate(HOP_JS, [h.format(**runs), section])
                try:
                    page.wait_for_function(SECTION_JS, arg=section, timeout=20000)
                except Exception:
                    fails.append((name, "not ready", f"{section} is not ready (no data-ready, or no text) after 20 s"))
                seen += 1
                fails += [(name, what, detail) for what, detail in bag]
                bag.clear()
            ctx.close()
            for url in SITE_PAGES:
                ctx = co.new_context(browser, SIZE)
                page = ctx.new_page()
                bag = []
                watch(page, bag)
                page.set_default_timeout(30000)
                page.goto(base + url, wait_until="domcontentloaded")
                try:
                    page.wait_for_function(SITE_READY_JS, timeout=20000)
                except Exception:
                    fails.append((url, "not ready", "no site bar and text after 20 s"))
                page.wait_for_timeout(300)
                seen += 1
                fails += [(url, what, detail) for what, detail in bag]
                ctx.close()
        finally:
            browser.close()
    return slug, fails, seen


def main():
    ap = argparse.ArgumentParser(description="Smoke check of the site's scripts: no script error or failed load on any page (local only).")
    ap.add_argument("--profile", help="profile slug (default: first local profile with a solo and a multiplayer run)")
    ap.add_argument("-v", "--verbose", action="store_true")
    args = ap.parse_args()
    if not (co.ROOT / "dist").exists():
        print("check_bundle_smoke: no dist/ (run python build_site.py)", file=sys.stderr)
        return 2
    try:
        from playwright.sync_api import sync_playwright   # noqa: F401
    except ImportError:
        print("check_bundle_smoke: Playwright is missing (use infra/.venv/Scripts/python)", file=sys.stderr)
        return 2
    started, proc = time.time(), None
    try:
        proc, base = start_server()
        if args.verbose:
            print(f"check_bundle_smoke: server up ({time.time() - started:.1f} s)")
        slug, fails, seen = run(base, args.profile)
    except Exception as exc:   # no verdict: not a pass
        print(f"check_bundle_smoke: could not finish ({type(exc).__name__}): {str(exc).splitlines()[0][:300]}", file=sys.stderr)
        return 2
    finally:
        stop_server(proc)
    for page, what, detail in fails:
        print(f"FAIL {page} {what}: {detail}")
    print(f"check_bundle_smoke: {seen} pages, {len(fails)} failure(s) ({time.time() - started:.0f} s)")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
