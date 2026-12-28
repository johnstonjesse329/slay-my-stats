"""Guard for the site bar on phones: the site's name must never overlap the Menu button (the bar's
right-hand pages fold into it at 1000px and below), and the bar must not scroll sideways.

    infra/.venv/Scripts/python tools/check_nav_overlap.py [--base URL] [--pages /,/about]

Compares the name's text (not its box, which can be squeezed to nothing while the text runs on).
Opens the bar at 320 to 414 px (and 700 and 1000 px, the breakpoints) with the menu's unread dot forced on,
and fails when the bounding boxes of .site-brand and .site-more-btn intersect, when anything in the button
(the dot included) overlaps the Upload link, when the Upload link is not on screen, when the GitHub icon is
shown on a phone (700px and under; the menu links to GitHub there) or not on screen above that, or when the
page is wider than the window. Starts its own server unless --base is given. Needs dist built
(python build_site.py). Exit 1 on a failure.
"""
import argparse
import sys
from pathlib import Path

from playwright.sync_api import sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parent))
from preview_server import start_server, stop_server   # noqa: E402

WIDTHS = (320, 360, 375, 390, 414, 700, 1000)
PHONE_MAX = 700
JS = """() => {
  document.documentElement.classList.add('new-unseen');
  const box = s => { const e = document.querySelector(s); if (!e) return null; const r = e.getBoundingClientRect(); return {l: r.left, r: r.right, t: r.top, b: r.bottom}; };
  // The name's text, not its box: a grid cell squeezed to nothing leaves the box tiny while the text runs on.
  const nb = document.querySelector('.site-brand'), rg = document.createRange(); rg.selectNodeContents(nb);
  const tr = rg.getBoundingClientRect(), text = {l: tr.left, r: tr.right, t: tr.top, b: tr.bottom};
  const parts = [...document.querySelectorAll('.site-more-btn, .site-more-btn *')].map(e => e.getBoundingClientRect())
    .filter(r => r.width && r.height).map(r => ({l: r.left, r: r.right, t: r.top, b: r.bottom}));
  const dot = document.querySelector('.more-dot');
  return {parts, dot: !!dot && dot.getBoundingClientRect().width > 0, brand: text, clipped: nb.scrollWidth > nb.clientWidth, more: box('.site-more-btn'), upload: box('.site-links > .site-link[href="/upload"]'),
          github: box('.site-github'), over: document.documentElement.scrollWidth - window.innerWidth, vw: window.innerWidth};
}"""


def hit(a, b):
    return a["l"] < b["r"] and b["l"] < a["r"] and a["t"] < b["b"] and b["t"] < a["b"]


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--base", help="an already running site (default: start one)")
    ap.add_argument("--pages", default="/,/about", help="comma-separated paths")
    args = ap.parse_args()
    server, base = (None, args.base.rstrip("/")) if args.base else start_server()
    fails = []
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch()
            for path in args.pages.split(","):
                for w in WIDTHS:
                    page = browser.new_page(viewport={"width": w, "height": 800})
                    errs = []
                    page.on("pageerror", lambda e: errs.append(str(e)))
                    page.goto(base + path)
                    page.wait_for_selector(".site-more-btn", state="attached", timeout=30000)
                    page.wait_for_timeout(500)
                    m = page.evaluate(JS)
                    tag = f"{path} at {w}px"
                    if not (m["brand"] and m["more"]):
                        fails.append(f"{tag}: brand or Menu button missing")
                    elif hit(m["brand"], m["more"]):
                        fails.append(f"{tag}: the site name {m['brand']} overlaps the Menu button {m['more']}")
                    if m["clipped"]:
                        fails.append(f"{tag}: the site name is cut short")
                    if not m["dot"]:
                        fails.append(f"{tag}: the menu's unread dot is not shown, so it was not checked")
                    if m["upload"] and any(hit(p, m["upload"]) for p in m["parts"]):
                        fails.append(f"{tag}: part of the Menu button overlaps the Upload link {m['upload']}")
                    if w <= PHONE_MAX and m["github"] and m["github"]["r"] > m["github"]["l"]:
                        fails.append(f"{tag}: the GitHub icon is shown on a phone: {m['github']}")
                    for k in ("upload",) if w <= PHONE_MAX else ("upload", "github"):
                        if not m[k] or m[k]["r"] > m["vw"] + 0.5 or m[k]["l"] < 0:
                            fails.append(f"{tag}: {k} is off screen: {m[k]}")
                    if m["over"] > 0:
                        fails.append(f"{tag}: page scrolls sideways by {m['over']}px")
                    fails += [f"{tag}: page error {e}" for e in errs]
                    page.close()
            browser.close()
    finally:
        stop_server(server)
    if fails:
        print("check_nav_overlap: FAILED", file=sys.stderr)
        for f in fails:
            print("  " + f, file=sys.stderr)
        return 1
    print(f"check_nav_overlap: OK (name, Menu and Upload clear of each other at {', '.join(map(str, WIDTHS))} px)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
