"""
Browser check for clipped table cells and sideways page scroll (local only: it starts its own preview server).

    python tools/check_table_clip.py                      # the Partners team pages (2, 3 and 4 players)
    python tools/check_table_clip.py --url "/u/<slug>#overview" --scope "#page-overview"   # any other page

Needs a built dist/ (python build_site.py; exit 2 without one) and Playwright (infra/.venv). At 393x852
(phone) and 1920x1080 it fails when, on a page:
  a. a table cell or header (td / th that takes space) is clipped: its scrollWidth is over its clientWidth
     while its overflow is hidden or clip (the same for a clipping element inside the cell);
  b0. a table is wider than its scrolling wrapper by more than 1px (it would scroll sideways: a column is cut
     off until the reader scrolls). A table that must scroll opts in with data-scroll-ok on it or a parent,
     with a comment saying why;
  b1. the table, and its scrolling wrapper, each lie inside the card (checked separately: an oversized wrapper
     that fits its table still fails);
  b. a cell lies outside its panel's box (--panel, default .chart-box, the nearest match) with no
     sideways-scrolling (overflow-x auto or scroll) wrapper between. Rotated headers (a transform) are skipped, their box is not their layout;
  c. the page scrolls horizontally (the document is wider than the window).
--url is a path on the preview, repeatable, with the hash the page opens on; --wait is the selector that
shows the page has drawn (default: #partners-box .partners-figs for the Partners pages). Without --url the
Partners pages come from tools/partners_pages.py.

Output: one line per failure,
  FAIL <WxH> <page>: <what, naming the table, column and numbers>
then `check_table_clip: ...`; exit 1 on a failure, 2 when it cannot run.
"""
import argparse
import sys
import time

import partners_pages as pp

SIZES = [(393, 852), (1920, 1080)]

CLIP_JS = r"""([scope, panelSel]) => {
  const root = document.querySelector(scope) || document.body;
  const out = [];
  const R = r => `${Math.round(r.left)}..${Math.round(r.right)} x ${Math.round(r.top)}..${Math.round(r.bottom)}`;
  const desc = e => `${e.tagName.toLowerCase()}${e.className && typeof e.className === 'string' ? '.' + e.className.trim().split(/\s+/).join('.') : ''}`;
  const scrolls = cs => cs.overflowX === 'auto' || cs.overflowX === 'scroll';
  const clips = cs => cs.overflowX === 'hidden' || cs.overflowX === 'clip';
  for (const t of root.querySelectorAll('table')) {
    if (!t.getClientRects().length) continue;
    const panel = t.closest(panelSel);
    const title = panel?.querySelector('h2')?.textContent.trim() || desc(t);
    let scroller = null;   // a wrapper between the table and its panel that scrolls sideways: its content is reachable
    for (let a = t.parentElement; a && a !== panel && a !== document.body; a = a.parentElement)
      if (scrolls(getComputedStyle(a))) { scroller = a; break; }
    if (scroller && scroller.scrollWidth > scroller.clientWidth + 1)
      if (!t.closest('[data-scroll-ok]'))
        out.push({ rule: 'wider-than-wrapper', what: `table "${title}"`, detail: `table ${t.offsetWidth}px, wrapper ${desc(scroller)} scrollWidth ${scroller.scrollWidth} > clientWidth ${scroller.clientWidth} (a table that must scroll opts in with data-scroll-ok and a comment saying why)`, rect: R(t.getBoundingClientRect()), panel: R(scroller.getBoundingClientRect()) });
    if (panel) {   // the table and its wrapper are each held to the card, so a wrapper wider than its card fails even when it fits its table
      const p = panel.getBoundingClientRect();
      if (scroller) {
        const w = scroller.getBoundingClientRect();
        if (w.right > p.right + 1 || w.left < p.left - 1)
          out.push({ rule: 'wrapper-outside-card', what: `table "${title}"`, detail: `wrapper ${desc(scroller)} sticks out of its card`, rect: R(w), panel: R(p) });
      }
      const tr = t.getBoundingClientRect();
      if (!t.closest('[data-scroll-ok]') && (tr.right > p.right + 1 || tr.left < p.left - 1))
        out.push({ rule: 'table-outside-card', what: `table "${title}"`, detail: `table sticks out of its card`, rect: R(tr), panel: R(p) });
    }
    const heads = [...t.querySelectorAll('thead th, thead td')];
    for (const c of t.querySelectorAll('td, th')) {
      if (!c.getClientRects().length || !c.offsetWidth) continue;
      const cs = getComputedStyle(c);
      const label = (c.textContent || '').trim().slice(0, 24) || '(empty)';
      const col = c.cellIndex, head = (heads[col]?.textContent || '').trim().slice(0, 24);
      const who = `table "${title}" ${desc(c)} col ${col}${head ? ` "${head}"` : ''} "${label}"`;
      // a. truncated: more content than the box, on an element that clips instead of scrolling
      if (c.scrollWidth > c.clientWidth + 1 && clips(cs))
        out.push({ rule: 'clipped', what: who, detail: `scrollWidth ${c.scrollWidth} > clientWidth ${c.clientWidth}, overflow-x ${cs.overflowX}`, rect: R(c.getBoundingClientRect()) });
      for (const e of c.querySelectorAll('*')) {   // content inside the cell that overflows a clipping child (a bar, a name)
        const es = getComputedStyle(e);
        if (clips(es) && e.clientWidth && e.scrollWidth > e.clientWidth + 1 && es.textOverflow !== 'clip' || (clips(es) && es.textOverflow === 'ellipsis' && e.scrollWidth > e.clientWidth + 1))
          out.push({ rule: 'truncated', what: `${who} > ${desc(e)}`, detail: `scrollWidth ${e.scrollWidth} > clientWidth ${e.clientWidth}, overflow-x ${es.overflowX}, text-overflow ${es.textOverflow}`, rect: R(e.getBoundingClientRect()) });
      }
      // b. outside the panel with no scrolling wrapper between (a rotated cell's box is not its layout box: skipped)
      if (panel && !scroller && cs.transform === 'none') {
        const r = c.getBoundingClientRect(), p = panel.getBoundingClientRect();
        if (r.right > p.right + 1 || r.left < p.left - 1)
          out.push({ rule: 'outside-panel', what: who, detail: `no scroll wrapper in between`, rect: R(r), panel: R(p) });
      }
    }
  }
  const de = document.documentElement;
  if (de.scrollWidth > de.clientWidth + 1) out.push({ rule: 'page-scroll', what: 'document', detail: `scrollWidth ${de.scrollWidth} > clientWidth ${de.clientWidth}`, rect: '' });
  return out;
}"""


def main():
    try:
        return run()
    except SystemExit as exc:   # the preview server failing to start exits with a message
        if exc.code in (0, 1, 2, None) or isinstance(exc.code, int):
            raise
        print(f"check_table_clip: could not run: {exc.code}"[:400], file=sys.stderr)
        return 2
    except Exception as exc:   # a browser that won't start, a page that never draws: not a layout failure
        print(f"check_table_clip: could not run: {type(exc).__name__}: {str(exc).splitlines()[0][:300]}", file=sys.stderr)
        return 2


def run():
    ap = argparse.ArgumentParser(description="Fail on clipped table cells and a sideways-scrolling page.")
    ap.add_argument("--url", action="append", help="path on the preview with its hash, repeatable (default: the Partners team pages)")
    ap.add_argument("--wait", default="#partners-box .partners-figs", help="selector that shows the page has drawn")
    ap.add_argument("--scope", default="#partners-box", help="element whose tables are checked")
    ap.add_argument("--panel", default=".chart-box", help="selector of the panel box a cell must stay inside")
    ap.add_argument("-v", "--verbose", action="store_true")
    args = ap.parse_args()
    if not (pp.ROOT / "dist" / "index.html").exists():
        print("check_table_clip: no dist/ here; run python build_site.py first", file=sys.stderr)
        return 2
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        print("check_table_clip: Playwright is missing (use infra/.venv/Scripts/python)", file=sys.stderr)
        return 2
    pages = [{"name": u, "url": u} for u in args.url] if args.url else \
        [{"name": f"{t['size']}-player {t['owner']}+{t['key']}", "url": t["url"]} for t in pp.team_pages()]
    started = time.time()
    fails, cases = [], 0
    proc = None
    try:
        proc, base = pp.start_server()
        with sync_playwright() as p:
            browser = p.chromium.launch()
            try:
                for w, h in SIZES:
                    page = browser.new_context(viewport={"width": w, "height": h}).new_page()
                    for pg in pages:
                        path, _, frag = pg["url"].partition("#")
                        page.goto(base + path, wait_until="domcontentloaded")
                        page.wait_for_function("window.DATA && DATA.runsData && DATA.runsData.length", timeout=90000)
                        if frag:
                            page.evaluate("h => { location.hash = h; }", frag)
                        cases += 1
                        pp.wait_drawn(page, args.wait, 30000)
                        found = page.evaluate(CLIP_JS, [args.scope, args.panel])
                        fails += [f"FAIL {w}x{h} {pg['name']}: [{f['rule']}] {f['what']}: {f['detail']}; rect {f['rect']}" + (f"; panel {f['panel']}" if f.get('panel') else "") for f in found]
                        if args.verbose and not found:
                            print(f"ok {w}x{h} {pg['name']}")
                    page.context.close()
            finally:
                browser.close()
    finally:
        pp.stop_server(proc)
    print("\n".join(fails))
    print(f"check_table_clip: {cases} pages, {len(fails)} failed, {time.time() - started:.0f} s")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
