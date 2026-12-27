"""
Browser check for thousands separators in RENDERED text. It opens every profile tab of a profile
(Overview, Runs and one run, Partners, Cards, Relics, Events, Seeds) plus the site's Players and
OP runs at 1920x1080 and 390x844 (phone), reads every visible text node, and fails on any token that
is a bare integer of 1000 or more without a separator ("1339", "2304 visits", "1390 picks"). A
regex over the source (check_styles.py scan_counts) misses counts built a few lines away from the
template; this looks at what the page actually shows. Local only: it starts its own preview server
(like tools/check_overflow.py) and never touches a live site.

    python tools/check_numbers.py [--sizes 1920x1080,390x844m] [--profile splitswigs] [-v]

Left out, on purpose and narrowly (EXCLUDED_* below):
  years        a four-digit token from 1990 to 2099
  dates/times  a token joined to another number by - / : or . (2026-12-09, 12:30, 1.2345, v0.110.1)
  seeds        text inside .rh-seed, #seeds-table .seed-cell, [data-seed] (a seed is a code, not a count)
  versions/ids a token glued to letters or # (v1000, #1234, abc1234), and text inside an <a> whose
               href is an external URL
  inputs       input / textarea / select values, and script, style, noscript, template contents
Hidden elements (display none, zero size) are not read.

What fails (one line each, "FAIL <size> <page> bare number: <token> in <context>").
Exit 1 on any failure, 2 when it cannot run, 0 when clean.
"""
import argparse
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from preview_server import start_server, stop_server   # noqa: E402
import check_overflow as co                            # noqa: E402

DEFAULT_SIZES = "1920x1080,390x844m"
PROFILE_TABS = ["overview", "runs", "run", "richest run", "partners", "cards", "relics", "events", "seeds"]
# The pages --pages names (the same names tools/ui_checks.py uses) and the scenarios each one reads; the two
# run tabs belong to solo-run, the Players and OP runs pages are their own.
PAGES = {"overview": ["overview"], "runs": ["runs"], "solo-run": ["run", "richest run"], "partners": ["partners"],
         "cards": ["cards"], "relics": ["relics"], "events": ["events"], "seeds": ["seeds"],
         "players": ["players"], "op-runs": ["op-runs"], "hall-of-fame": ["hall-of-fame"]}

READ_JS = r"""() => {
  const SKIP_TAGS = new Set(['SCRIPT', 'STYLE', 'NOSCRIPT', 'TEMPLATE', 'INPUT', 'TEXTAREA', 'SELECT', 'OPTION', 'CANVAS']);
  const SEED = '.rh-seed, #seeds-table .seed-cell, [data-seed]';
  const out = [];
  const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
  for (let n = walker.nextNode(); n; n = walker.nextNode()) {
    const el = n.parentElement;
    if (!el || SKIP_TAGS.has(el.tagName) || el.closest('script,style,noscript,template,input,textarea,select')) continue;
    if (el.closest(SEED)) continue;
    const a = el.closest('a[href]');
    if (a && /^https?:\/\//i.test(a.getAttribute('href') || '')) continue;
    if (!el.getClientRects().length) continue;
    const cs = getComputedStyle(el);
    if (cs.visibility === 'hidden' || cs.display === 'none') continue;
    const text = n.nodeValue;
    const re = /\d+/g;
    let m;
    while ((m = re.exec(text))) {
      const tok = m[0], i = m.index, before = text[i - 1] || '', after = text[i + tok.length] || '';
      if (tok.length < 4) continue;
      if (tok.length === 4 && +tok >= 1990 && +tok <= 2099) continue;                 // year
      if (/[-\/:.,]/.test(before) && /\d/.test(text[i - 2] || '')) continue;           // tail of 1,234 / 12:30 / 1.5
      if (/[-\/:.,]/.test(after) && /\d/.test(text[i + tok.length + 1] || '')) continue; // head of 2026-12 / 1.2 / 1,234
      if (/[A-Za-z#_]/.test(before) || /^[A-Za-z_]{2,}/.test(text.slice(i + tok.length))) continue;   // v1000, #1234, abc1234, 1000px (but "1009L" is a count)
      out.push({ tok, ctx: text.slice(Math.max(0, i - 20), i + tok.length + 20).replace(/\s+/g, ' ').trim(), cls: (el.className && el.className.baseVal === undefined ? String(el.className) : el.tagName).slice(0, 40) });
    }
  }
  return out;
}"""


def read(page):
    return page.evaluate(READ_JS)


def settle(page, ms=1200):
    page.wait_for_timeout(ms)


def run_size(base, slug, runs, size, wanted=None):
    from playwright.sync_api import sync_playwright
    label = co.size_label(size)
    fails, seen = [], 0
    with sync_playwright() as p:
        browser = p.chromium.launch()
        try:
            ctx, page, errors = co.open_profile(browser, base, slug, size, "#overview", False)
            hashes = {"overview": "#overview", "runs": "#detail", "run": f"#detail/{runs['solo']}", "partners": "#partners",
                      "cards": "#cards", "relics": "#relics", "events": "#events", "seeds": "#seeds"}
            # The run that earned the most gold: the headline shows it, and it is the likeliest to pass 999.
            rich = page.evaluate("() => DATA.runsData.reduce((a, r) => (r.goldGained || 0) > (a.goldGained || 0) ? r : a).ts")
            hashes["richest run"] = f"#detail/{rich}"
            for name in PROFILE_TABS:
                if wanted is not None and name not in wanted:
                    continue
                page.evaluate("h => { location.hash = h; window.scrollTo(0, 0); }", hashes[name])
                settle(page, 1800)
                co.expand_folds(page)
                for h in read(page):
                    fails.append((name, h))
                seen += 1
            ctx.close()
            for name, url in (("players", "/players"), ("op-runs", "/op-runs"), ("hall-of-fame", "/hall-of-fame")):
                if wanted is not None and name not in wanted:
                    continue
                ctx, page, errors = co.open_profile(browser, base, slug, size, "", False)
                page.goto(f"{base}{url}", wait_until="domcontentloaded")
                page.wait_for_timeout(2500)
                for h in read(page):
                    fails.append((name, h))
                seen += 1
                ctx.close()
        finally:
            browser.close()
    return label, fails, seen


def main():
    ap = argparse.ArgumentParser(description="Fail on bare integers of 1000 or more in rendered text (local only).")
    ap.add_argument("--base")
    ap.add_argument("--profile", default="splitswigs")
    ap.add_argument("--sizes", default=DEFAULT_SIZES)
    ap.add_argument("--pages", help="comma list of " + ",".join(PAGES) + " (default all)")
    ap.add_argument("-v", "--verbose", action="store_true")
    args = ap.parse_args()
    wanted = None
    if args.pages:
        bad = [p for p in args.pages.split(",") if p not in PAGES]
        if bad:
            sys.exit(f"check_numbers: unknown page {bad[0]!r}; choose from {', '.join(PAGES)}")
        wanted = {s for p in args.pages.split(",") for s in PAGES[p]}
    if not (co.ROOT / "dist").exists() and not args.base:
        print("check_numbers: no dist/ (run python build_site.py)", file=sys.stderr)
        return 2
    try:
        from playwright.sync_api import sync_playwright   # noqa: F401
    except ImportError:
        print("check_numbers: Playwright is missing (use infra/.venv/Scripts/python)", file=sys.stderr)
        return 2
    started, proc, total, nfail = time.time(), None, 0, 0
    try:
        base = args.base.rstrip("/") if args.base else None
        if not base:
            proc, base = start_server()
        from playwright.sync_api import sync_playwright
        with sync_playwright() as p:
            b = p.chromium.launch()
            try:
                slug, runs = co.choose_runs(b, base, args.profile)
            finally:
                b.close()
        for size in co.parse_sizes(args.sizes):
            label, fails, seen = run_size(base, slug, runs, size, wanted)
            total += seen
            for name, h in fails:
                print(f"FAIL {label} {name} bare number: {h['tok']} in \"{h['ctx']}\" ({h['cls']})")
            nfail += len(fails)
    except Exception as exc:   # no verdict: not a pass
        print(f"check_numbers: could not finish ({type(exc).__name__}): {str(exc).splitlines()[0][:300]}", file=sys.stderr)
        return 2
    finally:
        stop_server(proc)
    print(f"check_numbers: {total} pages read, {nfail} bare number(s) ({time.time() - started:.0f} s)")
    return 1 if nfail else 0


if __name__ == "__main__":
    sys.exit(main())
