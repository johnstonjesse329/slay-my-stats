"""
Browser check that images and the heading font do not move the layout. Local only: it starts its
own preview server (like tools/check_overflow.py) and never touches a live site.

    python tools/check_layout_shift.py            # about 40 s
    python tools/check_layout_shift.py -v --shots output/layout-shift

Each page below is loaded twice with a fresh browser context:
  1. images held back (requests parked, nothing shown yet) -> sizes measured -> images released ->
     sizes measured again. A slot whose size differs between "no image yet" and "image loaded"
     is a layout shift.
  2. every image request refused (art missing) -> sizes measured, compared with the loaded sizes
     of load 1. A slot that collapses to an alt-text strip differs from the loaded one.
Slots: every img.cardface (final deck, OP runs) and the Dread mark on Players. On the front page
the heading font is held back the same way and .hero-copy must keep its height (within FONT_TOL px;
the fallback face in dashboard.css matches Kreon's metrics, but not to the pixel).

What fails (one line each, "FAIL <page> <what>: <numbers>"):
  card slot resized      an img.cardface differs in width or height between two states
  card slot collapsed    a card face is shorter than its 332:454 ratio gives, before or after loading
  mark resized           the Dread mark on Players differs in size between two states
  hero reflows           .hero-copy height differs by more than FONT_TOL px after the font loads
  nothing measured       a page had no slot to look at (the check would pass for nothing)
Exit 1 on any failure, 2 when it cannot run, 0 when clean.
"""
import argparse
import sys
import time
from pathlib import Path
from urllib.parse import urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parent))
from preview_server import ROOT, start_server, stop_server   # noqa: E402
from check_overflow import choose_runs, open_profile, new_context   # noqa: E402

FONT_TOL = 8      # px, hero copy height with the fallback face vs Kreon
RATIO_TOL = 2     # px, rounding on card slot height

MEASURE_JS = """() => {
  const rect = e => { const r = e.getBoundingClientRect(); return [Math.round(r.width * 10) / 10, Math.round(r.height * 10) / 10]; };
  const vis = e => e.getClientRects().length > 0;
  return {
    // Faces inside a closed panel (a collapsed synergy flow) are 0 wide whatever the art does; leave them out.\n    cards: [...document.querySelectorAll('img.cardface')].filter(e => vis(e) && e.closest('.synergy-flow') === null).map(rect),
    marks: [...document.querySelectorAll('.rs-dreadmark')].filter(vis).map(rect),
    hero: [...document.querySelectorAll('.hero-copy')].filter(vis).map(rect),
  };
}"""

EAGER_JS = "() => document.querySelectorAll('img[loading=lazy]').forEach(i => { i.loading = 'eager'; })"


def measure(page):
    return page.evaluate(MEASURE_JS)


def compare(name, label_a, a, label_b, b, fails):
    for key, what in (("cards", "card slot resized"), ("marks", "mark resized")):
        if len(a[key]) != len(b[key]):
            fails.append((name, what, f"{len(a[key])} slots {label_a} vs {len(b[key])} {label_b}"))
            continue
        bad = [(i, x, y) for i, (x, y) in enumerate(zip(a[key], b[key])) if abs(x[0] - y[0]) > 0.6 or abs(x[1] - y[1]) > 0.6]
        if bad:
            i, x, y = bad[0]
            fails.append((name, what, f"{len(bad)} of {len(a[key])}; slot {i}: {x[0]}x{x[1]} {label_a} vs {y[0]}x{y[1]} {label_b}"))
    for label, m in ((label_a, a), (label_b, b)):
        short = [(w, h) for w, h in m["cards"] if w > 0 and h < w * 454 / 332 - RATIO_TOL]
        if short:
            fails.append((name, "card slot collapsed", f"{len(short)} of {len(m['cards'])} {label}; e.g. {short[0][0]}x{short[0][1]}"))


def is_image(route):
    return route.request.resource_type == "image"


def check_page(browser, base, name, url, ready, size, slug, fails, shots):
    """Two loads of one page: held then released, and refused. `ready` is a selector that appears
    once the page has drawn its slots."""
    results = {}
    for mode in ("hold", "refuse"):
        ctx = new_context(browser, size)
        page = ctx.new_page()
        page.set_default_timeout(30000)
        held = []
        if mode == "hold":
            page.route("**/*", lambda r: (held.append(r) if is_image(r) else r.fallback()))
        else:
            page.route("**/*", lambda r: (r.abort() if is_image(r) else r.fallback()))
        if name == "deck":
            from check_overflow import install_fixtures, newest_month
            install_fixtures(page, slug, newest_month(slug), False)
        page.goto(f"{base}{url}", wait_until="domcontentloaded")
        if name == "deck":
            page.wait_for_function("window.DATA && DATA.runsData && DATA.runsData.length", timeout=60000)
        try:
            page.wait_for_selector(ready, state="attached", timeout=20000)
        except Exception:
            fails.append((name, "nothing measured", f"{ready} never appeared"))
            ctx.close()
            return
        page.evaluate(EAGER_JS)
        page.wait_for_timeout(1200)
        results[mode] = measure(page)
        if mode == "hold":
            for r in held:
                try:
                    r.continue_()
                except Exception:
                    pass
            held.clear()
            page.evaluate(EAGER_JS)
            page.wait_for_timeout(500)
            page.evaluate("() => Promise.all([...document.images].filter(i => !i.complete).map(i => new Promise(r => { i.onload = i.onerror = r; setTimeout(r, 4000); })))")
            for r in held:   # requests that came after the release (lazy ones turned eager)
                r.continue_()
            page.wait_for_timeout(800)
            results["loaded"] = measure(page)
        if shots and name in ("deck", "players", "op-runs"):
            shots.mkdir(parents=True, exist_ok=True)
            page.screenshot(path=str(shots / f"{name}-{mode}.png"))
        ctx.close()
    n = len(results["loaded"]["cards"]) + len(results["loaded"]["marks"])
    if not n:
        fails.append((name, "nothing measured", "no card face or Dread mark on the page"))
        return
    compare(name, "pending", results["hold"], "loaded", results["loaded"], fails)
    compare(name, "missing", results["refuse"], "loaded", results["loaded"], fails)
    return n


def check_hero(browser, base, size, fails):
    heights = {}
    for mode in ("font-held", "font-loaded"):
        ctx = new_context(browser, size)
        page = ctx.new_page()
        held = []
        if mode == "font-held":
            page.route("**/*", lambda r: (held.append(r) if r.request.resource_type == "font" else r.fallback()))
        page.goto(f"{base}/", wait_until="domcontentloaded")
        page.wait_for_selector(".hero-copy", state="attached")
        page.wait_for_timeout(1500)
        if mode == "font-held":
            heights["fallback"] = measure(page)["hero"]
            for r in held:
                r.continue_()
            page.evaluate("() => document.fonts.ready")
            page.wait_for_timeout(1000)
            heights["swapped"] = measure(page)["hero"]
        ctx.close()
    a, b = heights["fallback"], heights["swapped"]
    if not a or not b:
        fails.append(("home", "nothing measured", "no .hero-copy"))
    elif abs(a[0][1] - b[0][1]) > FONT_TOL:
        fails.append(("home", "hero reflows", f".hero-copy {a[0][1]} px with the fallback face vs {b[0][1]} px with Kreon (tolerance {FONT_TOL})"))


def main():
    ap = argparse.ArgumentParser(description="Check that images and the heading font do not shift the layout (local only).")
    ap.add_argument("--base", help="use this already running local server (localhost / 127.0.0.1 only)")
    ap.add_argument("--profile", help="profile slug (default: first local profile with a solo and a linked multiplayer run)")
    ap.add_argument("--shots", type=Path, help="folder for screenshots of the held-back state")
    ap.add_argument("-v", "--verbose", action="store_true")
    args = ap.parse_args()
    if args.base and urlsplit(args.base).hostname not in ("localhost", "127.0.0.1"):
        sys.exit(f"check_layout_shift: refusing {args.base}: only localhost / 127.0.0.1 is allowed")
    if not (ROOT / "dist" / "index.html").exists():
        print("check_layout_shift: no dist/ here; run python build_site.py first", file=sys.stderr)
        return 2
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        print("check_layout_shift: Playwright is missing (use infra/.venv/Scripts/python)", file=sys.stderr)
        return 2

    started, proc, fails, counts = time.time(), None, [], {}
    size = (1920, 1080, 1, False)
    try:
        base = args.base.rstrip("/") if args.base else None
        if not base:
            proc, base = start_server()
        with sync_playwright() as p:
            browser = p.chromium.launch()
            try:
                slug, runs = choose_runs(browser, base, args.profile)
                pages = [("deck", f"/u/{slug}#detail/{runs['solo']}", ".deck-tile-row .cardface, img.cardface"),
                         ("op-runs", "/op-runs", "img.cardface"),
                         ("players", "/players", ".rs-dreadmark")]
                for name, url, ready in pages:
                    counts[name] = check_page(browser, base, name, url, ready, size, slug, fails, args.shots)
                check_hero(browser, base, size, fails)
            finally:
                browser.close()
    except Exception as exc:   # no verdict: not a pass
        print(f"check_layout_shift: could not finish ({type(exc).__name__}): {str(exc).splitlines()[0][:300]}", file=sys.stderr)
        return 2
    finally:
        stop_server(proc)

    for name, what, detail in fails:
        print(f"FAIL {name} {what}: {detail}")
    if args.verbose:
        for name, n in counts.items():
            print(f"measured {name}: {n} slots")
    print(f"check_layout_shift: {len(fails)} failed ({time.time() - started:.0f} s)")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
