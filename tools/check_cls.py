"""
Browser check for layout shift while a page loads. Local only: it starts its own preview server
(like tools/check_layout_shift.py) and never touches a live site.

    python tools/check_cls.py                      # about 1 min
    python tools/check_cls.py -v --sizes 390x844m

Every page is opened with the network slowed through the browser (CDP: LATENCY_MS on every request
and THROUGHPUT_KBPS), so the profile data, the app script and the images all arrive late. A
PerformanceObserver on "layout-shift" adds up every shift (the ones right after a click too: a
response that lands after a tap is still a shift) from the start of the load until the page has
been still for a while.

Pages: the profile's Overview, the Runs tab (a solo run and a multiplayer run opened by link, and the
tab clicked from Overview), and /op-runs. Sizes: 1920x1080 and 390x844 (phone).

What fails (one line each, "FAIL <size> <page> <what>: <numbers>"):
  layout shift       the summed layout-shift value is above MAX_CLS (0.1, the "good" bar), with the
                     biggest single shifts and the elements that moved
  nothing measured   the page never drew the element it is meant to show (the check would pass for nothing)
Exit 1 on any failure, 2 when it cannot run, 0 when clean.
"""
import argparse
import sys
import time
from pathlib import Path
from urllib.parse import urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parent))
from check_popups import ROOT, start_server, stop_server   # noqa: E402
from check_overflow import choose_runs, parse_sizes, size_label, new_context   # noqa: E402

MAX_CLS = 0.1
LATENCY_MS = 350
THROUGHPUT_KBPS = 4000
DEFAULT_SIZES = "1920x1080,390x844m"

INIT_JS = """
window.__shifts = []; window.__shiftTotal = 0;
new PerformanceObserver(list => {
  for (const e of list.getEntries()) {
    window.__shiftTotal += e.value;
    window.__shifts.push({ v: e.value, t: Math.round(e.startTime),
      n: (e.sources || []).slice(0, 2).map(s => { const n = s.node; return n ? (n.id ? '#' + n.id : (n.className && n.className.baseVal === undefined ? n.tagName.toLowerCase() + '.' + String(n.className).split(' ')[0] : (n.tagName || '?').toLowerCase())) : '?'; }) });
  }
}).observe({ type: 'layout-shift', buffered: true });
"""

RESET_JS = "() => { window.__shifts = []; window.__shiftTotal = 0; }"
READ_JS = "() => ({ total: window.__shiftTotal, shifts: window.__shifts })"


def throttle(ctx, page):
    cdp = ctx.new_cdp_session(page)
    cdp.send("Network.enable")
    cdp.send("Network.emulateNetworkConditions", {
        "offline": False, "latency": LATENCY_MS,
        "downloadThroughput": THROUGHPUT_KBPS * 1024 / 8, "uploadThroughput": THROUGHPUT_KBPS * 1024 / 8})


def quiet(page, still_ms=2500, limit_ms=60000):
    """Wait until no layout shift has been seen for still_ms (and the images that are loading have landed)."""
    last, last_change, start = -1, time.time(), time.time()
    while time.time() - start < limit_ms / 1000:
        n = page.evaluate("() => window.__shifts.length + document.images.length * 1000 + [...document.images].filter(i => i.complete).length")
        if n != last:
            last, last_change = n, time.time()
        elif time.time() - last_change > still_ms / 1000:
            return
        page.wait_for_timeout(300)


def report(name, label, page, fails, counts, shots, shotname, ready_sel):
    got = page.evaluate(READ_JS)
    counts[(label, name)] = got["total"]
    seen = page.evaluate("(s) => [...document.querySelectorAll(s)].some(e => e.getClientRects().length > 0)", ready_sel)
    if not seen:
        fails.append((label, name, "nothing measured", f"{ready_sel} never showed"))
    if got["total"] > MAX_CLS:
        big = sorted(got["shifts"], key=lambda s: -s["v"])[:3]
        detail = f"{got['total']:.3f} (limit {MAX_CLS}); biggest " + ", ".join(f"{s['v']:.3f}@{s['t']}ms {'/'.join(s['n'])}" for s in big)
        fails.append((label, name, "layout shift", detail))
    if shots:
        shots.mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(shots / f"{shotname}-{label}.png"))


def one_page(browser, size, label, name, fn, fails, counts, shots):
    ctx = new_context(browser, size)
    ctx.add_init_script(INIT_JS)
    page = ctx.new_page()
    page.set_default_timeout(60000)
    throttle(ctx, page)
    try:
        fn(page, label, name, fails, counts, shots)
    finally:
        ctx.close()


def main():
    ap = argparse.ArgumentParser(description="Check layout shift while pages load slowly (local only).")
    ap.add_argument("--base", help="use this already running local server (localhost / 127.0.0.1 only)")
    ap.add_argument("--profile", help="profile slug (default: first local profile with a solo and a linked multiplayer run)")
    ap.add_argument("--sizes", default=DEFAULT_SIZES)
    ap.add_argument("--shots", type=Path, help="folder for a screenshot of each page once it settled")
    ap.add_argument("-v", "--verbose", action="store_true")
    args = ap.parse_args()
    if args.base and urlsplit(args.base).hostname not in ("localhost", "127.0.0.1"):
        sys.exit(f"check_cls: refusing {args.base}: only localhost / 127.0.0.1 is allowed")
    if not (ROOT / "dist" / "index.html").exists():
        print("check_cls: no dist/ here; run python build_site.py first", file=sys.stderr)
        return 2
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        print("check_cls: Playwright is missing (use infra/.venv/Scripts/python)", file=sys.stderr)
        return 2

    started, proc, fails, counts = time.time(), None, [], {}
    try:
        base = args.base.rstrip("/") if args.base else None
        if not base:
            proc, base = start_server()
        with sync_playwright() as p:
            browser = p.chromium.launch()
            try:
                slug, runs = choose_runs(browser, base, args.profile)
                solo, multi = runs["solo"], runs["multi"]

                def overview(page, label, name, fails, counts, shots):
                    page.goto(f"{base}/u/{slug}", wait_until="domcontentloaded")
                    page.wait_for_function("window.DATA && DATA.runsData && DATA.runsData.length")
                    quiet(page)
                    report(name, label, page, fails, counts, shots, "overview", ".asc-card")

                def runs_link(page, label, name, fails, counts, shots):
                    page.goto(f"{base}/u/{slug}#detail/{solo}", wait_until="domcontentloaded")
                    page.wait_for_function("window.DATA && DATA.runsData && DATA.runsData.length")
                    quiet(page)
                    report(name, label, page, fails, counts, shots, "runs-link", "#detail-run-header .rh-stats-wide, #detail-run-header .rh-stats-phone, .deck-tile-row")

                def runs_multi(page, label, name, fails, counts, shots):
                    page.goto(f"{base}/u/{slug}#detail/{multi}", wait_until="domcontentloaded")
                    page.wait_for_function("window.DATA && DATA.runsData && DATA.runsData.length")
                    quiet(page)
                    report(name, label, page, fails, counts, shots, "runs-multi", "#detail-run-header .rh-stats-wide, #detail-run-header .rh-stats-phone, .deck-tile-row")

                def runs_click(page, label, name, fails, counts, shots):
                    page.goto(f"{base}/u/{slug}", wait_until="domcontentloaded")
                    page.wait_for_function("window.DATA && DATA.runsData && DATA.runsData.length")
                    quiet(page)
                    page.evaluate(RESET_JS)
                    page.click("#tab-detail")
                    page.wait_for_timeout(500)
                    quiet(page)
                    report(name, label, page, fails, counts, shots, "runs-click", "#detail-run-header .rh-stats-wide, #detail-run-header .rh-stats-phone, .deck-tile-row")

                def op_runs(page, label, name, fails, counts, shots):
                    page.goto(f"{base}/op-runs", wait_until="domcontentloaded")
                    page.wait_for_selector(".opb-tile", state="attached")
                    quiet(page)
                    report(name, label, page, fails, counts, shots, "op-runs", ".opb-tile")

                for size in parse_sizes(args.sizes):
                    label = size_label(size)
                    for name, fn in (("overview", overview), ("runs (link)", runs_link),
                                     ("runs (multiplayer link)", runs_multi), ("runs (click)", runs_click), ("op-runs", op_runs)):
                        one_page(browser, size, label, name, fn, fails, counts, args.shots)
            finally:
                browser.close()
    except Exception as exc:   # no verdict: not a pass
        print(f"check_cls: could not finish ({type(exc).__name__}): {str(exc).splitlines()[0][:300]}", file=sys.stderr)
        return 2
    finally:
        stop_server(proc)

    for label, name, what, detail in fails:
        print(f"FAIL {label} {name} {what}: {detail}")
    if args.verbose:
        for (label, name), v in counts.items():
            print(f"CLS {label} {name}: {v:.3f}")
    print(f"check_cls: {len(fails)} failed ({time.time() - started:.0f} s)")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
