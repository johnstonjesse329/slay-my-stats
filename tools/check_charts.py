"""
Browser check for the chart spec (docs: output/visual-oomph, Terra C.3; REPORT.md batch 7). It opens a
profile's Overview, a solo run and a multiplayer run, and fails when:

  unnamed chart            a chart canvas has no role="img" + aria-label (every chart needs a name)
  per-player chart short   a multiplayer per-player chart's plot is under MIN_PLOT px tall (spec: 160)
  patch strip too tall     the strip above a monthly chart's plot is taller than the rows its labels use
  patch labels overlap     two build labels in the same row overlap
  patch labels dropped     a monthly chart draws fewer build labels than the builds it has dashed lines for
                           (the spec shows every version; narrow charts stagger them into more rows)
  act picker ignored       on a phone, choosing another act does not move the Deck, Gold and Relics charts
                           (they must show one act's floors, like HP and Keeping Up)

    python tools/check_charts.py                 # 1920x1080 and 390x844 phone
    python tools/check_charts.py --sizes 390x844m -v

Local only: starts its own preview server (like tools/check_overflow.py) and needs a built dist/, Playwright
(infra/.venv) and synced local profiles (local_data/users). Exit 1 on a failure, 2 when it cannot run, 0 clean.
"""
import argparse
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from preview_server import start_server, stop_server   # noqa: E402
import check_overflow as co                            # noqa: E402

MIN_PLOT = 160
DEFAULT_SIZES = "1920x1080,390x844m"

NAMES_JS = """() => [...document.querySelectorAll('canvas')].filter(c => window.Chart && Chart.getChart(c)).map(c => ({
  id: c.id || c.parentElement.className, role: c.getAttribute('role'), label: (c.getAttribute('aria-label') || '').trim() }))"""

PLAYER_JS = """() => [...document.querySelectorAll('.party-floor-player canvas')].filter(c => c.offsetParent && Chart.getChart(c)).map(c => {
  const a = Chart.getChart(c).chartArea; return { id: c.closest('.party-floor-player').dataset.player, plot: Math.round(a.bottom - a.top) }; })"""

PATCH_JS = """() => {
  const total = monthlyPatch.builds.reduce((n, g) => n + g.builds.length, 0);
  return [...document.querySelectorAll('#monthlyWinGrid canvas')].map(c => {
    const ch = Chart.getChart(c), d = ch.$patchDrawn || { labels: -1, rows: 0 };
    return { id: c.id, total, drawn: d.labels, strip: ch.options.layout.padding.top, rows: d.rows, boxes: d.boxes || [] };
  });
}"""

ACT_JS = """([act]) => {
  document.querySelector(`#detail-keep-actpick button[data-act="${act}"]`)?.click();
  return ['detail-gold-chart', 'detail-deck-chart', 'detail-relic-chart'].map(id => {
    const ch = Chart.getChart(document.getElementById(id)); const x = ch && ch.scales.x;
    return { id, min: x ? x.min : null, max: x ? x.max : null, floors: ch ? ch.data.labels.length : 0 };
  });
}"""


def acts_available(page):
    return page.evaluate("() => [...document.querySelectorAll('#detail-keep-actpick button[data-act]')].map(b => +b.dataset.act)")


def run_size(base, slug, runs, size, verbose):
    from playwright.sync_api import sync_playwright
    fails, notes = [], []
    label = co.size_label(size)
    phone = size[3]
    with sync_playwright() as p:
        browser = p.chromium.launch()
        try:
            for name, hash_ in (("overview", "#overview"), ("solo", f"#detail/{runs['solo']}"), ("multi", f"#detail/{runs['multi']}")):
                ctx, page, errors = co.open_profile(browser, base, slug, size, hash_, False)
                try:
                    page.wait_for_timeout(2500)
                    for e in errors[:3]:
                        fails.append((name, "script error", e))
                    for c in page.evaluate(NAMES_JS):
                        if c["role"] != "img" or not c["label"]:
                            fails.append((name, "unnamed chart", f"{c['id']} (role={c['role']!r}, label={c['label']!r})"))
                    notes.append(f"{name}: charts checked")
                    if name == "overview":
                        for c in page.evaluate(PATCH_JS):
                            if c["drawn"] != c["total"]:
                                fails.append((name, "patch labels dropped", f"{c['id']} draws {c['drawn']} of {c['total']} version labels"))
                            elif c["rows"] * 15 + 10 > c["strip"]:
                                fails.append((name, "patch labels clipped", f"{c['id']} needs {c['rows']} rows, strip is {c['strip']}px"))
                            elif c["strip"] > (c["rows"] * 15 + 10 if c["rows"] else 8):
                                fails.append((name, "patch strip too tall", f"{c['id']} uses {c['rows']} row(s) (needs {c['rows'] * 15 + 10}px), strip is {c['strip']}px"))
                            bx = c["boxes"]
                            hits = sum(1 for i in range(len(bx)) for j in range(i + 1, len(bx))
                                       if bx[i]["row"] == bx[j]["row"] and bx[i]["x0"] < bx[j]["x1"] and bx[j]["x0"] < bx[i]["x1"])
                            if hits:
                                fails.append((name, "patch labels overlap", f"{c['id']} has {hits} overlapping label pair(s)"))
                        notes.append(f"overview: patch labels {page.evaluate(PATCH_JS)[0]['drawn']} of {page.evaluate(PATCH_JS)[0]['total']}")
                    if name == "multi":
                        plots = page.evaluate(PLAYER_JS)
                        for c in plots:
                            if c["plot"] < MIN_PLOT:
                                fails.append((name, "per-player chart short", f"player {c['id']} plot is {c['plot']}px, spec minimum {MIN_PLOT}"))
                        notes.append(f"multi: {len(plots)} per-player plots, min {min([c['plot'] for c in plots] or [0])}px")
                    if name in ("solo", "multi") and phone:
                        acts = acts_available(page)
                        if len(acts) < 2:
                            notes.append(f"{name}: only {len(acts)} act on the picker, act check skipped")
                        else:
                            first = page.evaluate(ACT_JS, [acts[0]])
                            second = page.evaluate(ACT_JS, [acts[1]])
                            for a, b in zip(first, second):
                                if a["min"] == b["min"] and a["max"] == b["max"]:
                                    fails.append((name, "act picker ignored", f"{a['id']} shows floors {a['min']}-{a['max']} in both Act {acts[0]} and Act {acts[1]}"))
                                elif a["max"] - a["min"] >= a["floors"] - 1:
                                    fails.append((name, "act picker ignored", f"{a['id']} still shows the whole run in Act {acts[0]}"))
                            notes.append(f"{name}: act picker moves {len(first)} charts")
                finally:
                    ctx.close()
        finally:
            browser.close()
    return label, fails, notes


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--sizes", default=DEFAULT_SIZES)
    ap.add_argument("--base", help="use a running preview instead of starting one")
    ap.add_argument("--profile")
    ap.add_argument("-v", "--verbose", action="store_true")
    args = ap.parse_args()
    sizes = co.parse_sizes(args.sizes)
    if not (co.ROOT / "dist").exists() and not args.base:
        print("check_charts: no dist/ (run python build_site.py)", file=sys.stderr)
        return 2
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        print("check_charts: Playwright is missing (use infra/.venv/Scripts/python)", file=sys.stderr)
        return 2
    started, proc, results = time.time(), None, []
    try:
        if args.base:
            base = args.base.rstrip("/")
        else:
            proc, base = start_server()
        with sync_playwright() as p:
            browser = p.chromium.launch()
            try:
                slug, runs = co.choose_runs(browser, base, args.profile)
            finally:
                browser.close()
        for size in sizes:
            results.append(run_size(base, slug, runs, size, args.verbose))
    except Exception as exc:
        print(f"check_charts: could not finish ({type(exc).__name__}): {str(exc).splitlines()[0][:300]}", file=sys.stderr)
        return 2
    finally:
        stop_server(proc)
    failed = 0
    for label, fails, notes in results:
        for name, what, detail in fails:
            failed += 1
            print(f"FAIL {label} {name} {what}: {detail}")
        if args.verbose:
            for n in notes:
                print(f"pass {label} {n}")
    print(f"check_charts: {len(results)} sizes, {failed} failed ({time.time() - started:.0f} s)")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
