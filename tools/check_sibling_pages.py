"""
Browser check that the Cards and Relics tabs behave the same wherever they show the same kind of thing. Local
only: it starts its own preview server (like tools/check_overflow.py) and never touches a live site.

    python tools/check_sibling_pages.py [--profile SLUG] [--base http://127.0.0.1:PORT] [-v]

It opens both tabs of the pinned profile at 1920x1080, 820x1180 (tablet) and 390x844 (phone), with every
character and then with Ironclad alone (the Favorites checks). The all-players
totals are a fixed fixture served in place of /users/_stats.json.gz, so both blocks of figures always render;
it gives every card and relic either 100 offers or under 50.

What fails (one line each, "FAIL <size> <tab> <what>: <detail>"):
  select               a native <select> on the tab
  switch control       a switch that is not the segmented control (.roster-seg, .roster-seg-btn, aria-pressed)
  switch missing       a switch the tab should have is not there
  audience switch      a You / All players switch shows on one tab and not the other, not at or under 900px,
                       or (the table's) over it
  one block            (900px and under) both blocks of figures show at once
  switch row           (phone) two switches share a row, a button is under 44px, or a control has to scroll
  sideways overflow    (phone) the page scrolls sideways
  default sort         a table does not open sorted by Offered, descending
  shared columns       a block of a table does not start with Offered, Pick rate, Win % picked, Win % skipped
  off screen           the sorted column, or (900px and under) one of the four shared headings, is not fully on screen
  audience sort        (900px and under) switching to All players and back loses the sort's figure or direction
  favorites structure  with Ironclad picked, a tab's Favorites are not the one grid (.fav-card-table) with You and
                       All players in each cell
  favorites rows       with Ironclad picked, the Cards Favorites' row headings are not exactly Most picked,
                       Best win %, Most bought
  one character        with Ironclad picked, the Favorites do not come to show Ironclad alone
  thin offers          an All players rate sort, either direction, lists an item with under 50 offers above one with more
  resize               a sort made on a wide window is out of sight, or the wrong one, after the window narrowed
                       while the other tab was open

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
SIZES = ((1920, 1080, 1, False), (820, 1180, 2, True), (390, 844, 3, True))
ONE_BLOCK_WIDTH, PHONE_WIDTH = 900, 700
# The figures both tables start with, and the sort they open with: fixed here, so two tables that are wrong
# the same way still fail.
COLUMNS = [("offered", "Offered"), ("pickRate", "Pick rate"), ("winPicked", "Win % picked"), ("winSkipped", "Win % skipped")]
DEFAULT_SORT = ("offered", "\u25be")
UP = "\u25b4"
FAV_ROWS = ["Most picked", "Best win %", "Most bought"]   # the Cards Favorites' rows for one character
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
    """Fixed all-players totals in the shape the pick tables read (handler.py's slots). Of every four items two
    have 100 offers and a 30% pick rate, one has 10 offers all picked and one 10 offers never picked."""
    thick = [30, 10, 0, 0, 100, 20, 0, 0, 0, 0]
    rows = ([10, 5, 0, 0, 10, 0, 0, 0, 0, 0], thick, [0, 0, 0, 0, 10, 3, 0, 0, 0, 0], thick)
    ids = {kind: sorted(json.loads((ROOT / f"{kind[:-1]}_data.json").read_text(encoding="utf-8")))
           for kind in ("cards", "relics")}
    kinds = {kind: {id_: rows[i % 4] for i, id_ in enumerate(found)} for kind, found in ids.items()}
    kinds["cardsSince"] = kinds["cards"]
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
    blocks: [false, true].filter(b => all.some(th => th.classList.contains("cards-num") && th.classList.contains("cards-all-col") === b && shown(th))).length,
    figuresShown: shownFigures.length,
  };
}
"""


# The all-players offers of the rows drawn, top first (0 where there are none).
OFFERS_JS = r"""
(table) => {
  const at = [...document.querySelector(table + " thead tr:last-child").children].findIndex(th => th.dataset.sort === "gOffered");
  return [...document.querySelectorAll(table + " tbody tr:not(.table-more)")]
    .map(tr => parseInt(tr.children[at].textContent.replace(/,/g, ""), 10) || 0);
}
"""


# What the Favorites are built from: the grid, any table besides it, and each cell's halves.
FAVS_JS = r"""
(tab) => {
  const box = document.getElementById(tab + "-favorites");
  const cells = [...box.querySelectorAll(".fav-card-table tbody td")];
  return {
    grids: box.querySelectorAll("table.fav-card-table").length,
    others: box.querySelectorAll("table:not(.fav-card-table)").length,
    cells: cells.length,
    paired: cells.filter(td => [...td.children].map(e => e.className.match(/fav-half-(you|all)/)?.[1]).join() === "you,all").length,
    rows: [...box.querySelectorAll(".fav-card-table tbody th.fav-char")].map(th => th.textContent.trim()),
    audience: [...box.querySelectorAll("[data-fav-who]")].some(b => b.getClientRects().length > 0),
  };
}
"""


def favorites_checks(page, label):
    """One character picked (by its button's own handler): both tabs' Favorites are the same grid."""
    fails, seen = [], {}
    page.evaluate("() => document.querySelector(\".char-btn[data-char='IRONCLAD']\").click()")
    for tab in TABS:
        show(page, tab)
        try:   # every row of the grid is one character's, so no other character's row is left
            page.wait_for_function("""tab => { const box = document.getElementById(tab + "-favorites");
                const names = [...box.querySelectorAll("th.fav-char")].map(th => th.textContent);
                return box.querySelector("table") && !names.some(n => /Silent|Defect|Regent|Necrobinder/.test(n)); }""",
                arg=tab, timeout=10000)
        except Exception:
            fails.append((label, tab, "one character", "Favorites still show other characters"))
        s = seen[tab] = page.evaluate(FAVS_JS, tab)
        if s["grids"] != 1 or s["others"] or not s["cells"] or s["paired"] != s["cells"]:
            fails.append((label, tab, "favorites structure", f"{s}"))
    if seen["cards"]["rows"] != FAV_ROWS:
        fails.append((label, "cards", "favorites rows", f"{seen['cards']['rows']}, not {FAV_ROWS}"))
    if seen["cards"]["audience"] != seen["relics"]["audience"]:
        fails.append((label, "cards", "audience switch", f"favorites with Ironclad: { {t: s['audience'] for t, s in seen.items()} }"))
    return fails


def judge(label, width, states):
    """The failures of one window size, from each tab's state: [(tab, what, detail)]."""
    fails = []
    phone, one_block = width <= PHONE_WIDTH, width <= ONE_BLOCK_WIDTH
    for tab, s in states.items():
        if s["selects"]:
            fails.append((tab, "select", f"{s['selects']} native <select> on the tab"))
        if phone and s["overflow"] > 1:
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
        if not s["sort"] or (s["sort"]["key"], s["sort"]["arrow"]) != DEFAULT_SORT:
            fails.append((tab, "default sort", f"opens with {s['sort']}, not Offered descending"))
        elif not s["sort"]["onScreen"]:
            fails.append((tab, "off screen", f"the sorted column {s['sort']['key']}"))
        if one_block and (s["clipped"] or s["figuresShown"] < 4):
            fails.append((tab, "off screen", f"shared headings: {s['figuresShown']} shown, cut: {s['clipped']}"))
        if one_block and s["blocks"] != 1:
            fails.append((tab, "one block", f"{s['blocks']} blocks of figures on screen"))
        for block, name in (("you", "You"), ("all", "All players")):
            want = [(("g" + k[0].upper() + k[1:]) if block == "all" else k, label_) for k, label_ in COLUMNS]
            got = [(c["key"], c["label"]) for c in s[block]]
            if got != want:
                fails.append((tab, "shared columns", f"{name}: {[c[1] for c in got]}"))
    for name, tabs, _ in SWITCHES:
        if tabs != TABS:
            continue
        seen = {tab: next(sw["visible"] for sw in s["switches"] if sw["name"] == name) for tab, s in states.items()}
        wrong = (one_block and not all(seen.values())) or (name == "table audience" and not one_block and any(seen.values()))
        if len(set(seen.values())) > 1 or wrong:
            fails.append(("relics", "audience switch", f"{name} visible: {seen}"))
    return [(label, *f) for f in fails]


def fixtures_on(page):
    totals = json.dumps(stats_fixture())
    page.route(re.compile(r"/users/_stats\.json\.gz"),
               lambda route: route.fulfill(status=200, content_type="application/json", body=totals))


def show(page, tab):
    page.evaluate("h => { location.hash = h; window.scrollTo(0, 0); }", "#" + tab)
    page.wait_for_selector(f"{TABLE[tab]} thead th.cards-all-col", state="attached", timeout=30000)
    page.wait_for_selector(f"#page-{tab}[data-ready]", state="attached", timeout=30000)
    co.settle(page, 500)


def read(page, tab):
    return page.evaluate(STATE_JS, [tab, TABLE[tab], [list(sw) for sw in SWITCHES]])


def sort_by(page, tab, key):
    page.locator(f"{TABLE[tab]} thead th[data-sort='{key}']").click()
    page.wait_for_timeout(300)


def switch_to(page, tab, who):
    page.locator(f"#page-{tab} [id$='-who-{who}'][id*='{tab}']").last.click()   # the table's is the last
    page.wait_for_timeout(300)


def audience_checks(page, label, tab):
    """One block at a time: the default sort and an ascending one on another figure both survive the switch."""
    fails = []
    for case, (key, arrow) in (("default", DEFAULT_SORT), ("ascending", ("pickRate", UP))):
        if case == "ascending":
            sort_by(page, tab, key)
            sort_by(page, tab, key)
        for who, want in (("all", "g" + key[0].upper() + key[1:]), ("you", key)):
            switch_to(page, tab, who)
            s = read(page, tab)
            sort = s["sort"]
            if not (sort and (sort["key"], sort["arrow"]) == (want, arrow) and sort["onScreen"] and not s["clipped"]):
                fails.append((label, tab, "audience sort", f"{case}, after {who}: sort {sort}, wanted {want} {arrow!a} on screen; cut: {s['clipped']}"))
    return fails


def thin_checks(page, label, tab, one_block):
    """All players' pick rate, both directions: nothing with under 50 offers above something with more."""
    if one_block:
        switch_to(page, tab, "all")
    fails = []
    for direction in ("first click", "second click"):
        sort_by(page, tab, "gPickRate")
        offers = page.evaluate(OFFERS_JS, TABLE[tab])
        thin = [n < 50 for n in offers]
        if not offers or thin[0] or thin != sorted(thin):
            fails.append((label, tab, "thin offers", f"{direction}: offers from the top {offers[:8]}"))
    return fails


def resize_checks(browser, base, slug):
    """A sort made wide, the other tab opened, the window narrowed, then back: (sort made, width, sort wanted)."""
    fails = []
    for made, size, want in (("gPickRate", (820, 1180), "pickRate"), ("rarity", (390, 844), DEFAULT_SORT[0])):
        for tab, other in (TABS, TABS[::-1]):
            ctx, page, _ = co.open_profile(browser, base, slug, SIZES[0], "#" + tab, False, on_page=fixtures_on)
            try:
                show(page, tab)
                sort_by(page, tab, made)
                show(page, other)
                page.set_viewport_size({"width": size[0], "height": size[1]})
                page.wait_for_timeout(500)
                show(page, tab)
                sort = read(page, tab)["sort"]
                if not (sort and sort["key"] == want and sort["onScreen"]):
                    fails.append((f"{size[0]}x{size[1]}", tab, "resize", f"sorted by {made} when wide, now {sort}, wanted {want} on screen"))
            finally:
                ctx.close()
    return fails


def check_size(browser, base, slug, size, verbose):
    label, width = co.size_label(size), size[0]
    one_block = width <= ONE_BLOCK_WIDTH
    ctx, page, errors = co.open_profile(browser, base, slug, size, "#cards", False, on_page=fixtures_on)
    states, fails = {}, []
    try:
        for tab in TABS:
            show(page, tab)
            states[tab] = read(page, tab)
            if verbose:
                print(f"state {label} {tab}: {json.dumps(states[tab], ensure_ascii=True)}")
            button = page.locator(f"#page-{tab} [id$='-who-all'][id*='{tab}']").last
            switchable = one_block and button.count() and button.is_visible()
            if switchable:
                fails += audience_checks(page, label, tab)
            if switchable or not one_block:
                fails += thin_checks(page, label, tab, one_block)
        fails += favorites_checks(page, label)
        fails += [(label, "-", "script error", e) for e in errors[:3]]
    finally:
        ctx.close()
    return judge(label, width, states) + fails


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
                fails += resize_checks(browser, base, slug)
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
