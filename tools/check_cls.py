"""
Browser check for layout shift while a page loads. Local only: it starts its own preview server
(like tools/check_layout_shift.py) and never touches a live site.

    python tools/check_cls.py                      # about 4 min (the stillness check is most of it)
    python tools/check_cls.py --still              # the stillness check alone, about 2.5 min
    python tools/check_cls.py -v --sizes 390x844m

Every page is opened with the network slowed through the browser (CDP: LATENCY_MS on every request
and THROUGHPUT_KBPS), so the profile data, the app script and the images all arrive late. A
PerformanceObserver on "layout-shift" adds up every shift (the ones right after a click too: a
response that lands after a tap is still a shift) from the start of the load until the page has
been still for a while.

The stillness check (--still runs only it; --no-still skips it) is the strict one, owner decision D1: a
profile's Overview must not move once anything is painted. For splitswigs (six characters), huktuu (two
characters) and any one-character profile in local_data, at 1920x1080, 1600x790@1.25, 1280x720 and 390x844
phone, it fails on any layout-shift source that moves more than 4 px, on a summed shift above 0.01, and when
a tab of the top bar appears late or slides (the Partners tab). The 0.1 limit below is Google's bar for a
page, far too loose for a page that is meant to stand still.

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
from preview_server import ROOT, start_server, stop_server   # noqa: E402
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
// Tab bar guard: on a link to another tab (#detail/..., #cards, ...) the Overview tab is never drawn as the marked
// one (it has a background fill only when marked), sampled on every frame from the first one.
window.__overviewTabSeen = 0; const __loadHash = location.hash;
(function sample() {
  const t = document.getElementById('tab-overview');
  if (t && /^#(detail|partners|cards|relics|events|seeds)([/]|$)/.test(__loadHash) &&
      getComputedStyle(t).backgroundColor !== 'rgba(0, 0, 0, 0)') window.__overviewTabSeen++;   // drawn as the marked tab
  requestAnimationFrame(sample);
})();
"""

# The stillness guard (check_still): every layout-shift source with where it was and where it went,
# and where each tab of the top bar sits at every frame.
STILL_JS = """
window.__moves = []; window.__tabs = [];
new PerformanceObserver(list => {
  for (const e of list.getEntries()) for (const s of (e.sources || [])) {
    const a = s.previousRect, b = s.currentRect, n = s.node;
    if (!n || !a || !b || !a.width || !b.width) continue;   // an element that just appeared did not move
    const name = n.id ? '#' + n.id : (n.tagName || '?').toLowerCase() + (typeof n.className === 'string' && n.className ? '.' + n.className.split(' ')[0] : '');
    window.__moves.push({ t: Math.round(e.startTime), n: name, dx: Math.round(b.x - a.x), dy: Math.round(b.y - a.y) });
  }
}).observe({ type: 'layout-shift', buffered: true });
(function frame() {
  const nav = document.querySelector('.site-nav');
  const tabs = [...document.querySelectorAll('.page-tab')].filter(t => t.getClientRects().length && t.closest('.site-nav'))
    .map(t => t.id + '@' + Math.round(t.getBoundingClientRect().left) + ',' + Math.round(t.getBoundingClientRect().top + scrollY));
  if (tabs.length) window.__tabs.push({ t: Math.round(performance.now()), tabs });
  requestAnimationFrame(frame);
})();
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
    wrong = page.evaluate("() => window.__overviewTabSeen")
    if wrong:
        fails.append((label, name, "wrong tab marked", f"Overview was marked active on {wrong} frame(s) of a link to another tab"))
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


class StillOnly(Exception):
    pass


STILL_SIZES = "1920x1080,1600x790@1.25,1280x720,390x844m"
STILL_PROFILES = ("splitswigs", "huktuu")   # six characters, two characters (plus every one-character profile found)
MAX_MOVE_PX = 4
MAX_STILL_CLS = 0.01


def still_profiles():
    """The profiles whose Overview must stay still: the fixed pair plus any profile with a single character."""
    import gzip, json
    names = list(STILL_PROFILES)
    try:
        import os
        users = Path(os.environ.get("SMS_LOCAL_USERS") or ROOT / "local_data" / "users")
        index = json.load(gzip.open(users / "_index.json.gz"))["players"]
    except Exception:
        return names
    names += [p["slug"] for p in index if len(p.get("chars") or {}) == 1 and p["slug"] not in names][:1]
    return names


def check_still(browser, base, slug, size, fails, shots):
    """A profile's Overview must not move once something has been painted (owner decision D1): no layout-shift
    source moves more than MAX_MOVE_PX, the summed shift stays under MAX_STILL_CLS, the top bar's tabs never
    appear late or slide."""
    label = size_label(size)
    ctx = new_context(browser, size)
    ctx.add_init_script(INIT_JS)
    ctx.add_init_script(STILL_JS)
    page = ctx.new_page()
    page.set_default_timeout(60000)
    throttle(ctx, page)
    what = f"overview {slug}"
    # tab ids with where they sit: "tab-cards@362,9" -> ("tab-cards", 362, 9)
    def parse(tab):
        name, at = tab.split("@")
        x, y = at.split(",")
        return name, int(x), int(y)
    try:
        page.goto(f"{base}/u/{slug}", wait_until="domcontentloaded")
        page.wait_for_function("window.DATA && DATA.runsData && DATA.runsData.length")
        quiet(page, still_ms=3000)
        if not page.evaluate("() => [...document.querySelectorAll('.asc-card')].some(e => e.getClientRects().length > 0)"):
            fails.append((label, what, "nothing measured", ".asc-card never showed"))
        got = page.evaluate("() => ({ total: window.__shiftTotal, moves: window.__moves, tabs: window.__tabs })")
        big = [m for m in got["moves"] if max(abs(m["dx"]), abs(m["dy"])) > MAX_MOVE_PX]
        if big:
            worst = sorted(big, key=lambda m: -max(abs(m["dx"]), abs(m["dy"])))[:3]
            fails.append((label, what, "moved", f"{len(big)} moves over {MAX_MOVE_PX} px; " + ", ".join(
                f"{m['n']} {m['dx']:+.0f},{m['dy']:+.0f}@{m['t']}ms" for m in worst)))
        if got["total"] > MAX_STILL_CLS:
            fails.append((label, what, "layout shift", f"{got['total']:.3f} (limit {MAX_STILL_CLS})"))
        tabs = got["tabs"]
        if tabs:
            first = tabs[0]["tabs"]
            def same(a, b):
                return len(a) == len(b) and all(p[0] == q[0] and abs(p[1] - q[1]) <= MAX_MOVE_PX and abs(p[2] - q[2]) <= MAX_MOVE_PX
                                                for p, q in zip(map(parse, a), map(parse, b)))
            for sample in tabs[1:]:
                if not same(sample["tabs"], first):
                    fails.append((label, what, "tabs moved", f"{first} at {tabs[0]['t']}ms, then {sample['tabs']} at {sample['t']}ms"))
                    break
        else:
            fails.append((label, what, "nothing measured", "the top bar never showed tabs"))
        if shots:
            shots.mkdir(parents=True, exist_ok=True)
            page.screenshot(path=str(shots / f"still-{slug}-{label}.png"))
    finally:
        ctx.close()


def main():
    ap = argparse.ArgumentParser(description="Check layout shift while pages load slowly (local only).")
    ap.add_argument("--base", help="use this already running local server (localhost / 127.0.0.1 only)")
    ap.add_argument("--profile", help="profile slug (default: first local profile with a solo and a linked multiplayer run)")
    ap.add_argument("--sizes", default=DEFAULT_SIZES)
    ap.add_argument("--still-sizes", default=STILL_SIZES, help="window sizes of the stillness check (default: all of STILL_SIZES)")
    ap.add_argument("--still", action="store_true", help="only the stillness check of the Overview (STILL_SIZES, STILL_PROFILES)")
    ap.add_argument("--no-still", action="store_true", help="skip the stillness check")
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
                if not args.no_still:
                    for still_slug in ([args.profile] if args.profile else still_profiles()):
                        for size in parse_sizes(args.still_sizes):
                            check_still(browser, base, still_slug, size, fails, args.shots)
                if args.still:
                    raise StillOnly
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

                def hall_of_fame(page, label, name, fails, counts, shots):
                    page.goto(f"{base}/hall-of-fame", wait_until="domcontentloaded")
                    page.wait_for_selector(".hof-feat", state="attached")
                    quiet(page)
                    report(name, label, page, fails, counts, shots, "hall-of-fame", ".hof-feat")

                for size in parse_sizes(args.sizes):
                    label = size_label(size)
                    for name, fn in (("overview", overview), ("runs (link)", runs_link),
                                     ("runs (multiplayer link)", runs_multi), ("runs (click)", runs_click), ("op-runs", op_runs),
                                     ("hall-of-fame", hall_of_fame)):
                        one_page(browser, size, label, name, fn, fails, counts, args.shots)
            finally:
                browser.close()
    except StillOnly:
        pass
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
