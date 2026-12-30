"""
Browser check of the tables on a phone, in WebKit (the iPhone's engine) at 375, 390 and 430 px. Local only: it starts
its own preview server (like tools/check_overflow.py) and never touches a live site.

    python tools/check_phone_tables.py [--pages cards,relics,...] [--all] [--plant NAME] [-v]

PAGES below is the one list of pages with tables. Those marked enforced fail the check; --all also opens the rest
and prints their faults as NOTE lines without failing. Each page is scrolled to its end as it opens; a long list's
further batches are not loaded.

What fails, one line each ("FAIL <width> <page> <view> <what>: <detail>"):
  row name         a body row, or a picture in a favorites grid, with no name a reader can see (card art carries its own)
  picture size     the pictures of one table's first column differ in size, or a row has none while others do
  doubled line     a cell draws its bottom line twice, or a pinned cell sits in a collapsed-border table
  partial line     a line between rows that stops short of the table's width
  divider          a vertical line after the name column while nothing is scrolled under it
  sort arrow       the arrow is on another line than its heading's word
  column gap       two columns' text closer than GAP px
  control edge     a search box or switch above a table whose left or right edge is not the table's
  decimals         percentages in one column with different numbers of decimals
  figure weight    a pick table's figure columns in different font weights or sizes
  box edge         text in a Cards or Relics panel (.chart-box) closer than INSET px to the panel's side edge
  row version      a row that shows a version range or a run count under its name
  sideways scroll  the Cards table is wider than its scroller

--plant NAME breaks the page on purpose (PLANTS) to show the matching line appears. Exit 1 on a failure, 2 when it
cannot run, 0 when clean.
"""
import argparse
import sys
from pathlib import Path
from urllib.parse import urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parent))
from preview_server import ROOT, start_server, stop_server, pinned_slug, OVERFLOW_PROFILE   # noqa: E402
import check_overflow as co                                                                 # noqa: E402
import check_sibling_pages as sp                                                            # noqa: E402

WIDTHS = ((375, 812), (390, 844), (430, 932))
GAP = 5
INSET = 12
# name: (path after the server's address, enforced). "{p}" is the profile.
PAGES = {
    "cards": ("/u/{p}#cards", True),
    "relics": ("/u/{p}#relics", True),
    "overview": ("/u/{p}#overview", False),
    "runs": ("/u/{p}#runs", False),
    "events": ("/u/{p}#events", False),
    "seeds": ("/u/{p}#seeds", False),
    "partners": ("/u/{p}#partners", False),
    "players": ("/players", False),
    "op-runs": ("/op-runs", False),
    "hall-of-fame": ("/hall-of-fame", False),
}
# Views of a page: (name, the buttons to press).
VIEWS = {
    "cards": [(f"{v}/{w}", [f"#cards-view-{v}", f"#cards-who-{w}"]) for v in ("rewards", "shops") for w in ("you", "all")],
    "relics": [(w, [f"#relics-table-who-{w}"]) for w in ("you", "all")],
}
PLANTS = {
    "name": "document.querySelector('#page-{page} tbody .relics-name').childNodes.forEach(n => { if (n.nodeType === 3) n.textContent = ''; else if (n.className === 'cards-title-block') n.textContent = ''; })",
    "gap": "document.querySelectorAll('#page-{page} tbody td.cards-key span').forEach(s => { s.style.position = 'relative'; s.style.left = '-40px'; })",
    "picture": "const e = document.querySelector('#page-{page} #{page}-tbody, #{page}-tbody').querySelectorAll('tr')[2].querySelector('.cardface, .fav-pic'); e.style.width = '20px'; e.style.height = '20px'",
}

SCAN_JS = r"""
([GAP, INSET]) => {
  const out = [], shown = e => !!e && e.getClientRects().length > 0 && getComputedStyle(e).visibility !== "hidden";
  const add = (what, detail) => { if (!out.some(o => o[0] === what && o[1].split(":")[0] === detail.split(":")[0])) out.push([what, detail]); };
  const inkRects = el => {
    const rects = [], walk = document.createTreeWalker(el, NodeFilter.SHOW_TEXT);
    for (let n; (n = walk.nextNode());) {
      if (!n.textContent.trim() || !shown(n.parentElement) || n.parentElement.closest("[role=tooltip], .card-tooltip-wrap, .relic-tooltip-wrap, .node-tooltip, .vh")) continue;
      const r = document.createRange(); r.selectNodeContents(n);
      rects.push(...[...r.getClientRects()].filter(b => b.width));
    }
    return rects;
  };
  const px = v => parseFloat(v) || 0;
  const xLine = (s, side) => px(s[`border${side}Width`]) > 0 && s[`border${side}Style`] !== "none" && !/, 0\)$/.test(s[`border${side}Color`]);
  const inset = s => (s.boxShadow === "none" ? [] : s.boxShadow.split(/,(?![^(]*\))/)).filter(p => p.includes("inset"))
    .map(p => p.replace(/rgba?\([^)]*\)/, "").trim().split(/\s+/).filter(t => /px$|^0$/.test(t)).map(px));
  const tables = [...document.querySelectorAll("table")].filter(t => shown(t) && !t.parentElement.closest("table"));
  tables.forEach(table => {
    const id = table.id || table.className.split(" ").pop() || "table";
    const collapse = getComputedStyle(table).borderCollapse === "collapse";
    const rows = [...table.querySelectorAll(":scope > * > tr:not(.table-more)")].filter(shown);
    const tbox = table.getBoundingClientRect();
    const scroller = table.closest(".pivot-wrap");
    const scrolled = scroller ? scroller.scrollLeft > 1 : false;
    if (table.id === "cards-table-main" && scroller && scroller.scrollWidth > scroller.clientWidth + 1)
      add("sideways scroll", `${id}: ${scroller.scrollWidth}px in ${scroller.clientWidth}px`);
    const pics = new Map();
    let withoutPic = [];
    rows.forEach((tr, i) => {
      const body = tr.parentElement.tagName !== "THEAD";
      const cells = [...tr.cells].filter(shown);
      if (!cells.length) return;
      const first = cells[0], label = `${id} row ${i}`;
      const firstInk = inkRects(first);
      if (body) {
        const box = first.getBoundingClientRect();
        const isLabelRow = !table.classList.contains("fav-card-table");
        if (isLabelRow && cells.length > 1 && !first.querySelector("img") && !firstInk.length) add("row name", `${label}: the first cell is empty`);
        else if (isLabelRow && firstInk.some(r => r.right > box.right + 1 || r.left < box.left - 1)) add("row name", `${label}: "${first.innerText.trim().slice(0, 40)}" runs out of its cell`);
        else if (isLabelRow && first.querySelector("img, .fav-pic, .cards-thumb-wrap") && !firstInk.length) add("row name", `${label}: a picture with no name`);
        const pic = first.querySelector(".cardface, .cards-thumb, .cards-thumb-missing, .fav-pic");
        if (isLabelRow && !table.classList.contains("fav-card-table")) {
          if (pic && shown(pic)) { const r = pic.getBoundingClientRect(); pics.set(`${Math.round(r.width)}x${Math.round(r.height)}`, label); }
          else withoutPic.push(label);
        }
      }
      tr.querySelectorAll(".fav-item").forEach(item => {
        if (!shown(item) || !item.closest(".fav-card-table") || !item.querySelector(".fav-pic")) return;
        const name = item.querySelector(".fav-name");
        if (!shown(name)) add("row name", `${id} favorites: a picture with no name (${item.getAttribute("aria-label")?.slice(0, 40)})`);
        else if (name.scrollHeight > name.clientHeight + 1) add("row name", `${id} cut: "${name.textContent}" is cut off`);
      });
      let lined = 0, any = false;
      cells.forEach((cell, c) => {
        const s = getComputedStyle(cell), sh = inset(s), r = cell.getBoundingClientRect();
        const border = xLine(s, "Bottom"), shadow = sh.some(v => v[1] < 0);
        if (border && shadow) add("doubled line", `${id}: ${label} cell ${c} has a border and an inset shadow below`);
        if (collapse && s.position === "sticky" && c === 0 && (border || shadow)) add("doubled line", `${id} pinned: ${label} is pinned in a collapsed-border table`);
        if (border || xLine(s, "Top") || shadow) { lined += r.width; any = true; }
        if (!scrolled && (c === 0 || c === 1)) {
          const x = c === 0 ? (xLine(s, "Right") || sh.some(v => v[0] < 0)) : (xLine(s, "Left") || sh.some(v => v[0] > 0));
          if (x && cells.length > 2) add("divider", `${id}: ${label} cell ${c} draws a vertical line`);
        }
      });
      const rowWidth = cells.reduce((w, c) => w + c.getBoundingClientRect().width, 0);
      if (any && lined < Math.min(tbox.width, Math.max(rowWidth, tbox.width)) - 2 && lined > 0 && getComputedStyle(tr).display !== "table-row")
        add("partial line", `${id}: ${label} draws ${Math.round(lined)} of ${Math.round(tbox.width)}px`);
      else if (any && getComputedStyle(tr).display === "grid" && lined < tbox.width - 2)
        add("partial line", `${id}: ${label} draws ${Math.round(lined)} of ${Math.round(tbox.width)}px`);
      if (!table.classList.contains("fav-card-table")) {
        const inks = cells.map(inkRects);
        for (let c = 1; c < cells.length; c++) {
          if (!inks[c - 1].length || !inks[c].length) continue;
          const gap = Math.min(...inks[c].map(r => r.left)) - Math.max(...inks[c - 1].map(r => r.right));
          if (gap < GAP - 0.5) add("column gap", `${id} columns ${c - 1}/${c}: ${label} leaves ${gap.toFixed(1)}px`);
        }
      }
    });
    if (pics.size > 1) add("picture size", `${id}: ${[...pics].map(([k, v]) => `${k} (${v})`).join(", ")}`);
    if (pics.size && withoutPic.length) add("picture size", `${id} missing: ${withoutPic.length} rows with no picture, first ${withoutPic[0]}`);
    table.querySelectorAll("thead th").forEach(th => {
      if (!shown(th)) return;
      const walk = document.createTreeWalker(th, NodeFilter.SHOW_TEXT), chars = [];
      for (let n; (n = walk.nextNode());) [...n.textContent].forEach((ch, k) => {
        if (!ch.trim()) return;
        const r = document.createRange(); r.setStart(n, k); r.setEnd(n, k + 1);
        chars.push([ch, r.getBoundingClientRect()]);
      });
      const at = chars.findIndex(([ch]) => ch === "\u25be" || ch === "\u25b4");
      if (at > 0) {
        const a = chars[at][1], w = chars[at - 1][1], mid = (a.top + a.bottom) / 2;
        if (mid < w.top || mid > w.bottom) add("sort arrow", `${id}: "${th.textContent.trim()}" wraps the arrow`);
      }
    });
    const heads = table.querySelector("thead tr:last-child");
    if (heads) [...heads.cells].forEach((th, c) => {
      const tds = rows.filter(tr => tr.parentElement.tagName === "TBODY").map(tr => tr.cells[c]).filter(shown);
      const decimals = new Set(tds.map(td => td.textContent.trim().match(/^\d+(?:\.(\d+))?%$/)).filter(Boolean).map(m => (m[1] || "").length));
      if (decimals.size > 1) add("decimals", `${id} column "${th.textContent.trim()}": ${[...decimals].join(" and ")}`);
    });
    if (/^(cards-table-main|relics-table)$/.test(id)) {
      const styles = new Set(rows.slice(0, 40).flatMap(tr => [...tr.querySelectorAll("td.relics-num")].filter(shown))
        .map(td => { const s = getComputedStyle(td.querySelector("span") || td); return `${s.fontWeight} ${s.fontSize}`; }));
      if (styles.size > 1) add("figure weight", `${id}: ${[...styles].join(", ")}`);
      const dated = rows.map(tr => tr.cells[0]).find(td => /v\d+\.\d+|\d+ runs?\b/.test(td.innerText));
      if (dated) add("row version", `${id}: "${dated.innerText.replace(/\s+/g, " ").slice(0, 60)}"`);
    }
    // Search boxes and switches beside the table share its edges.
    const holder = table.closest(".edge-fade") || scroller || table;
    const edge = holder.getBoundingClientRect();
    [...holder.parentElement.children].forEach(el => {
      if (!shown(el) || !el.matches("input, .roster-seg")) return;
      const r = el.getBoundingClientRect();
      if (Math.abs(r.left - edge.left) > 1.5 || Math.abs(r.right - edge.right) > 1.5)
        add("control edge", `${id} ${el.id || el.className}: ${Math.round(r.left)}-${Math.round(r.right)}, table ${Math.round(edge.left)}-${Math.round(edge.right)}`);
    });
  });
  document.querySelectorAll("#page-cards .chart-box, #page-relics .chart-box").forEach(panel => {
    if (!shown(panel)) return;
    const box = panel.getBoundingClientRect();
    const walk = document.createTreeWalker(panel, NodeFilter.SHOW_ELEMENT);
    for (let el = panel; el; el = walk.nextNode()) {
      const own = [...el.childNodes].filter(n => n.nodeType === 3 && n.textContent.trim());
      if (!own.length || !shown(el) || el.closest("[role=tooltip], .card-tooltip-wrap, .relic-tooltip-wrap, .node-tooltip, .vh, option")) continue;
      // Text scrolled out of a sideways scroller is not on screen: cut each rect to what its ancestors show.
      let lo = -Infinity, hi = Infinity;
      for (let a = el; a !== panel; a = a.parentElement) {
        if (getComputedStyle(a).overflowX === "visible") continue;
        const r = a.getBoundingClientRect();
        lo = Math.max(lo, r.left); hi = Math.min(hi, r.right);
      }
      own.forEach(n => {
        const range = document.createRange(); range.selectNodeContents(n);
        [...range.getClientRects()].forEach(r => {
          const left = Math.max(r.left, lo), right = Math.min(r.right, hi);
          if (right <= left) return;
          const inset = Math.min(left - box.left, box.right - right);
          if (inset < INSET - 0.5) add("box edge", `${panel.closest("#page-cards, #page-relics").id}: "${n.textContent.trim().slice(0, 30)}" is ${inset.toFixed(1)}px inside its panel`);
        });
      });
    }
  });
  return { faults: out, tables: tables.length };
}
"""


def scroll_through(page):
    height = page.evaluate("() => document.documentElement.scrollHeight")
    for y in range(0, min(height, 12000), 600):
        page.evaluate("y => window.scrollTo(0, y)", y)
        page.wait_for_timeout(40)
    page.evaluate("() => window.scrollTo(0, 0)")
    page.wait_for_timeout(300)


def check_page(browser, base, slug, size, name, plant, verbose):
    path, enforced = PAGES[name]
    label = f"{size[0]}"
    viewport = (size[0], size[1], 2, True)
    fails = []
    if path.startswith("/u/"):
        ctx, page, errors = co.open_profile(browser, base, slug, viewport, path[path.index("#"):], False, on_page=sp.fixtures_on)
    else:
        ctx, page, errors = co.new_context(browser, viewport), None, []
        page = ctx.new_page()
        page.on("pageerror", lambda e: errors.append(str(e).splitlines()[0][:160]))
        page.goto(base + path, wait_until="domcontentloaded")
    try:
        page.wait_for_load_state("load")
        if name in VIEWS:
            page.wait_for_selector(f"#page-{name}[data-ready]", state="attached", timeout=30000)
        co.settle(page, 1200)
        for view, buttons in VIEWS.get(name, [("-", [])]):
            for button in buttons:
                if page.locator(button).count() and page.locator(button).is_visible():
                    page.locator(button).click()
                    page.wait_for_timeout(300)
            scroll_through(page)
            page.mouse.move(0, 0)
            if plant:
                page.evaluate(f"() => {{ {PLANTS[plant].replace('{page}', name)} }}")
            found = page.evaluate(SCAN_JS, [GAP, INSET])
            if verbose:
                print(f"read {label} {name} {view}: {found['tables']} tables")
            if not found["tables"] and enforced:
                fails.append((label, name, view, "no table", "nothing to read"))
            fails += [(label, name, view, what, detail) for what, detail in found["faults"]]
        fails += [(label, name, "-", "script error", e) for e in errors[:3]]
    finally:
        ctx.close()
    return fails


def main():
    ap = argparse.ArgumentParser(description="Check the tables on a phone (local only).")
    ap.add_argument("--base", help="use this already running local server (localhost / 127.0.0.1 only)")
    ap.add_argument("--profile", help=f"profile slug (default: {OVERFLOW_PROFILE})")
    ap.add_argument("--pages", help="comma list of PAGES names (default: the enforced ones)")
    ap.add_argument("--all", action="store_true", help="every page; unenforced faults print as NOTE")
    ap.add_argument("--engine", choices=("webkit", "chromium"), default="webkit")
    ap.add_argument("--plant", choices=sorted(PLANTS), help="break the page on purpose first")
    ap.add_argument("-v", "--verbose", action="store_true")
    args = ap.parse_args()
    if args.base and urlsplit(args.base).hostname not in ("localhost", "127.0.0.1"):
        sys.exit(f"check_phone_tables: refusing {args.base}: only localhost / 127.0.0.1 is allowed")
    if not args.base and not (ROOT / "dist" / "index.html").exists():
        print("check_phone_tables: no dist/ here; run python build_site.py first", file=sys.stderr)
        return 2
    names = args.pages.split(",") if args.pages else [n for n, (_, on) in PAGES.items() if on or args.all]
    proc, found = None, []
    try:
        from playwright.sync_api import sync_playwright
        if args.base:
            base = args.base.rstrip("/")
        else:
            proc, base = start_server()
        slug = args.profile or pinned_slug(OVERFLOW_PROFILE)
        with sync_playwright() as p:
            browser = getattr(p, args.engine).launch()
            try:
                for size in WIDTHS:
                    for name in names:
                        found += check_page(browser, base, slug, size, name, args.plant, args.verbose)
            finally:
                browser.close()
    except Exception as exc:   # no verdict: not a pass
        print(f"check_phone_tables: could not finish ({type(exc).__name__}): {str(exc).splitlines()[0][:300]}", file=sys.stderr)
        return 2
    finally:
        stop_server(proc)
    failed = 0
    for label, name, view, what, detail in found:
        enforced = PAGES[name][1]
        failed += enforced
        print(f"{'FAIL' if enforced else 'NOTE'} {label} {name} {view} {what}: {detail}".encode("ascii", "backslashreplace").decode())
    print(f"check_phone_tables: {len(WIDTHS)} widths, {len(names)} pages, {failed} failed, {len(found) - failed} noted")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
