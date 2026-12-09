"""
Browser check for clipped table cells and sideways page scroll (local only: it starts its own preview server).

    python tools/check_table_clip.py                      # the Partners team pages (2, 3 and 4 players)
    python tools/check_table_clip.py --url "/u/<slug>#overview" --scope "#page-overview"   # any other page

Needs a built dist/ (python build_site.py; exit 2 without one) and Playwright (infra/.venv). At 393x852
(phone) and 1920x1080 it fails when, on a page:
  a. a table cell or header (td / th that takes space) is clipped: its scrollWidth is over its clientWidth
     while its overflow is hidden or clip;
  b. a cell lies outside its panel's box (--panel, default .chart-box, the nearest match) or outside the
     nearest ancestor that clips or scrolls sideways (so a column pushed out of a scrolling wrapper fails);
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

CLIP_JS = """([scope, panelSel]) => {
  const root = document.querySelector(scope) || document.body;
  const out = [];
  const where = t => {
    const p = t.closest(panelSel);
    return (p?.querySelector('h2')?.textContent.trim()) || t.className || 'table';
  };
  const rects = r => `${Math.round(r.left)}..${Math.round(r.right)}`;
  const sideways = cs => cs.overflowX !== 'visible';
  for (const t of root.querySelectorAll('table')) {
    if (!t.getClientRects().length) continue;
    const panel = t.closest(panelSel);
    let clip = null;
    for (let a = t.parentElement; a && a !== document.body; a = a.parentElement) {
      if (sideways(getComputedStyle(a))) { clip = a; break; }
    }
    const heads = [...t.querySelectorAll('thead th, thead td')];
    for (const c of t.querySelectorAll('td, th')) {
      if (!c.getClientRects().length) continue;
      const r = c.getBoundingClientRect();
      if (!r.width) continue;
      const label = (c.textContent || '').trim().slice(0, 24) || '(empty)';
      const col = c.cellIndex;
      const head = (heads[col]?.textContent || '').trim().slice(0, 24);
      const name = `table "${where(t)}" ${c.tagName.toLowerCase()} col ${col}${head ? ` "${head}"` : ''} "${label}"`;
      const cs = getComputedStyle(c);
      if (c.scrollWidth > c.clientWidth + 1 && ['hidden', 'clip'].includes(cs.overflowX))
        out.push(`${name}: clipped, scrollWidth ${c.scrollWidth} > clientWidth ${c.clientWidth} with overflow ${cs.overflowX}`);
      if (panel) {
        const p = panel.getBoundingClientRect();
        if (r.right > p.right + 1 || r.left < p.left - 1)
          out.push(`${name}: outside its panel (cell ${rects(r)}, panel ${rects(p)})`);
      }
      if (clip) {
        const b = clip.getBoundingClientRect();
        if (r.right > b.right + 1 || r.left < b.left - 1)
          out.push(`${name}: outside its ${clip.className || clip.tagName.toLowerCase()} wrapper (cell ${rects(r)}, wrapper ${rects(b)})`);
      }
    }
  }
  const de = document.documentElement;
  if (de.scrollWidth > de.clientWidth + 1) out.push(`page scrolls sideways: scrollWidth ${de.scrollWidth} > clientWidth ${de.clientWidth}`);
  return out;
}"""


def main():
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
                        if not pp.wait_drawn(page, args.wait, 30000):
                            fails.append(f"FAIL {w}x{h} {pg['name']}: the page did not draw ({args.wait} not found within 30 s)")
                            continue
                        found = page.evaluate(CLIP_JS, [args.scope, args.panel])
                        fails += [f"FAIL {w}x{h} {pg['name']}: {f}" for f in found]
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
