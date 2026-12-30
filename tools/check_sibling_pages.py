"""
Browser check that the Cards and Relics tabs behave the same wherever they show the same kind of thing. Local
only: it starts its own preview server (like tools/check_overflow.py) and never touches a live site.

    python tools/check_sibling_pages.py [--profile SLUG] [--base http://127.0.0.1:PORT] [-v]

It opens both tabs of the pinned profile at 1920x1080 and 390x844 (phone). The all-players totals are a fixed
fixture served in place of /users/_stats.json.gz, so both blocks of figures always render.

What fails (one line each, "FAIL <size> <tab> <what>: <detail>"):
  select               a native <select> on the tab
  switch control       a switch that is not the segmented control (.roster-seg, .roster-seg-btn, aria-pressed)
  switch missing       a switch the tab should have is not there
  audience switch      a You / All players switch shows on one tab and not the other, or not on a phone
  switch row           (phone) two switches share a row, a button is under 44px, or a control has to scroll
  sideways overflow    the page scrolls sideways
  default sort         the two tables open sorted by different columns or directions
  shared columns       the four shared figure columns differ in name or order, in either block
  off screen           the sorted column, or (phone) one of the four shared headings, is not fully on screen
  audience sort        (phone) switching to All players and back does not keep the sort on the same figure

Exit 1 on any failure, 2 when it cannot run, 0 when clean.
"""
import argparse
import json
import re
import sys
from pathlib import Path
from urllib.parse import urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parent))
from preview_server import ROOT, start_server, stop_server, pinned_slug, OVERFLOW_PROFILE   # noqa: E402
import check_overflow as co                                                                 # noqa: E402

TABS = ("cards", "relics")
SIZES = ((1920, 1080, 1, False), (390, 844, 3, True))
# Each switch: its name, the tabs that have it, and what finds its buttons on a tab. Found by what the buttons
# do, not by their classes, so a switch built another way is still found and reported.
SWITCHES = (
    ("favorites metric", ("cards",), "#page-{tab} [data-fav-metric]"),
    ("favorites audience", TABS, "#page-{tab} [data-fav-who]"),
    ("table audience", TABS, "#page-{tab} [id$='-who-you'][id*='{tab}'], #page-{tab} [id$='-who-all'][id*='{tab}']"),
    ("card source", ("cards",), "#page-{tab} [id^='cards-view-']"),
)
TABLE = {"cards": "#cards-table-main", "relics": "#relics-table"}


def stats_fixture():
    """Fixed all-players totals in the shape the pick tables read (handler.py's slots)."""
    row = [40, 20, 8, 4, 100, 30, 0, 0, 10, 3]
    kinds = {"cards": {"CARD.BASH": row}, "cardsSince": {}, "relics": {"RELIC.ANCHOR": row}}
    lane = {"chars": {"IRONCLAD": [100, 40]}, "picks": {"IRONCLAD": kinds}}
    return {"pickSlots": 7, "givenVersion": 1, "shopVersion": 1, "sinceVersion": 2,
            "solo": lane, "multi": {"chars": {}, "picks": {}}}


STATE_JS = r"""
([tab, table, switches]) => {
  const vw = document.documentElement.clientWidth;
  const page = document.getElementById("page-" + tab);
  const shown = e => !!e && e.getClientRects().length > 0 && getComputedStyle(e).visibility !== "hidden";
  const head = document.querySelector(table + " thead tr:last-child");
  const all = head ? [...head.children] : [];
  const figures = block => all.filter(th => th.classList.contains("cards-num") && th.classList.contains("cards-all-col") === block)
    .slice(0, 4).map(th => ({ key: th.dataset.sort, label: th.textContent.replace(/[▾▴]/g, "").trim() }));
  const scroller = document.querySelector(table).closest(".pivot-wrap");
  const box = scroller.getBoundingClientRect();
  const clip = getComputedStyle(scroller).overflowX === "visible" ? vw : Math.min(vw, box.right);
  const onScreen = th => { const r = th.getBoundingClientRect(); return shown(th) && r.left >= -1 && r.right <= clip + 1 && th.scrollWidth <= th.clientWidth + 1; };
  const sorted = all.find(th => th.classList.contains("cards-sorted"));
  const shownFigures = all.filter(th => th.classList.contains("cards-num") && shown(th)).slice(0, 4);
  return {
    selects: [...page.querySelectorAll("select"), ...document.querySelectorAll("#filter-page-slot select")].length,
    overflow: document.documentElement.scrollWidth - vw,
    switches: switches.map(([name, tabs, sel]) => {
      const buttons = [...document.querySelectorAll(sel.replaceAll("{tab}", tab))];
      const seg = buttons[0] && buttons[0].closest(".roster-seg");
      const r = seg && shown(seg) ? seg.getBoundingClientRect() : null;
      return { name, expected: tabs.includes(tab), found: buttons.length,
        visible: buttons.some(shown),
        segmented: buttons.length > 0 && !!seg && buttons.every(b => b.matches(".roster-seg-btn[aria-pressed]") && b.closest(".roster-seg") === seg),
        top: r && r.top, bottom: r && r.bottom, scrolls: !!seg && shown(seg) && seg.scrollWidth > seg.clientWidth + 1,
        low: buttons.filter(shown).some(b => b.getBoundingClientRect().height < 43.5) };
    }),
    sort: sorted ? { key: sorted.dataset.sort, arrow: (sorted.textContent.match(/[▾▴]/) || [""])[0], onScreen: onScreen(sorted) } : null,
    you: figures(false), all: figures(true),
    clipped: shownFigures.filter(th => !onScreen(th)).map(th => th.textContent.trim()),
    figuresShown: shownFigures.length,
  };
}
"""


def judge(label, phone, states):
    """The failures of one window size, from each tab's state: [(tab, what, detail)]."""
    fails = []
    for tab, s in states.items():
        if s["selects"]:
            fails.append((tab, "select", f"{s['selects']} native <select> on the tab"))
        if s["overflow"] > 1:
            fails.append((tab, "sideways overflow", f"{s['overflow']}px wider than the window"))
        for sw in s["switches"]:
            if not sw["expected"]:
                continue
            if not sw["found"]:
                fails.append((tab, "switch missing", sw["name"]))
            elif not sw["segmented"]:
                fails.append((tab, "switch control", f"{sw['name']} is not the segmented control with aria-pressed"))
            elif phone and (not sw["visible"] or sw["low"] or sw["scrolls"]):
                fails.append((tab, "switch row", f"{sw['name']}: visible {sw['visible']}, a button under 44px {sw['low']}, scrolls {sw['scrolls']}"))
        rows = sorted((sw["top"], sw["bottom"], sw["name"]) for sw in s["switches"] if sw["top"] is not None)
        if phone:
            for a, b in zip(rows, rows[1:]):
                if b[0] < a[1] - 1:
                    fails.append((tab, "switch row", f"{a[2]} and {b[2]} share a row"))
        if not s["sort"]:
            fails.append((tab, "default sort", "no column is marked as sorted"))
        elif not s["sort"]["onScreen"]:
            fails.append((tab, "off screen", f"the sorted column {s['sort']['key']}"))
        if phone and (s["clipped"] or s["figuresShown"] < 4):
            fails.append((tab, "off screen", f"shared headings: {s['figuresShown']} shown, cut: {s['clipped']}"))
        if len(s["you"]) < 4 or len(s["all"]) < 4:
            fails.append((tab, "shared columns", f"You has {len(s['you'])}, All players has {len(s['all'])} of 4"))
    cards, relics = states["cards"], states["relics"]
    if cards["sort"] and relics["sort"]:
        a, b = ((s["sort"]["key"], s["sort"]["arrow"]) for s in (cards, relics))
        if a != b:
            fails.append(("relics", "default sort", f"cards {a}, relics {b}"))
    for block in ("you", "all"):
        if cards[block] != relics[block]:
            a, b = ([c["label"] for c in s[block]] for s in (cards, relics))
            fails.append(("relics", "shared columns", f"{block}: cards {a}, relics {b}"))
    for name, tabs, _ in SWITCHES:
        if tabs != TABS:
            continue
        seen = {tab: next(sw["visible"] for sw in s["switches"] if sw["name"] == name) for tab, s in states.items()}
        if len(set(seen.values())) > 1 or (phone and not all(seen.values())):
            fails.append(("relics", "audience switch", f"{name} visible: {seen}"))
    return [(label, *f) for f in fails]


def check_size(browser, base, slug, size, verbose):
    label, phone = co.size_label(size), size[3]
    totals = json.dumps(stats_fixture())

    def fixtures(page):
        page.route(re.compile(r"/users/_stats\.json\.gz"),
                   lambda route: route.fulfill(status=200, content_type="application/json", body=totals))

    ctx, page, errors = co.open_profile(browser, base, slug, size, "#cards", False, on_page=fixtures)
    states, fails = {}, []
    try:
        for tab in TABS:
            page.evaluate("h => { location.hash = h; window.scrollTo(0, 0); }", "#" + tab)
            page.wait_for_selector(f"{TABLE[tab]} thead th.cards-all-col", state="attached", timeout=30000)
            page.wait_for_selector(f"#page-{tab}[data-ready]", state="attached", timeout=30000)
            co.settle(page, 800)
            args = [tab, TABLE[tab], [list(sw) for sw in SWITCHES]]
            states[tab] = page.evaluate(STATE_JS, args)
            if verbose:
                print(f"state {label} {tab}: {json.dumps(states[tab], ensure_ascii=True)}")
            button = page.locator(f"#page-{tab} [id$='-who-all'][id*='{tab}']").last   # the table's is the last
            if not (phone and button.count() and button.is_visible() and states[tab]["sort"]):
                continue
            key = states[tab]["sort"]["key"]
            for who, want in (("all", "g" + key[0].upper() + key[1:]), ("you", key)):
                page.locator(f"#page-{tab} [id$='-who-{who}'][id*='{tab}']").last.click()
                page.wait_for_timeout(500)
                after = page.evaluate(STATE_JS, args)
                sort = after["sort"]
                if not (sort and sort["key"] == want and sort["onScreen"] and not after["clipped"]):
                    fails.append((label, tab, "audience sort", f"after {who}: sort {sort}, wanted {want} on screen; cut: {after['clipped']}"))
        fails += [(label, "-", "script error", e) for e in errors[:3]]
    finally:
        ctx.close()
    return judge(label, phone, states) + fails


def main():
    ap = argparse.ArgumentParser(description="Check that the Cards and Relics tabs behave the same (local only).")
    ap.add_argument("--base", help="use this already running local server (localhost / 127.0.0.1 only)")
    ap.add_argument("--profile", help=f"profile slug (default: {OVERFLOW_PROFILE})")
    ap.add_argument("-v", "--verbose", action="store_true", help="print what was read on each tab")
    args = ap.parse_args()
    if args.base and urlsplit(args.base).hostname not in ("localhost", "127.0.0.1"):
        sys.exit(f"check_sibling_pages: refusing {args.base}: only localhost / 127.0.0.1 is allowed")
    if not args.base and not (ROOT / "dist" / "index.html").exists():
        print("check_sibling_pages: no dist/ here; run python build_site.py first", file=sys.stderr)
        return 2
    proc, fails = None, []
    try:
        from playwright.sync_api import sync_playwright
        if args.base:
            base = args.base.rstrip("/")
        else:
            proc, base = start_server()
        slug = args.profile or pinned_slug(OVERFLOW_PROFILE)
        with sync_playwright() as p:
            browser = p.chromium.launch()
            try:
                for size in SIZES:
                    fails += check_size(browser, base, slug, size, args.verbose)
            finally:
                browser.close()
    except Exception as exc:   # no verdict: not a pass
        print(f"check_sibling_pages: could not finish ({type(exc).__name__}): {str(exc).splitlines()[0][:300]}", file=sys.stderr)
        return 2
    finally:
        stop_server(proc)
    for label, tab, what, detail in fails:
        print(f"FAIL {label} {tab} {what}: {detail}".encode("ascii", "backslashreplace").decode())
    print(f"check_sibling_pages: {len(SIZES)} sizes, {len(fails)} failed")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
