"""Check the Overview's "Wins and drafting help" hover: pointing at any of a character's three plots (suggestions
asked, win %, highest ascension won) puts a crosshair at the same run on all three and shows one box with the three
stats of that run. Run on the page, opened large, and at phone width.

Run with infra/.venv/Scripts/python tools/browser_checks/test_help_hover.py [--base URL] [--slug NAME]
Needs tools/preview.py's server (or SMS_SITE) and a local profile.
"""
import argparse
import os
import sys

from playwright.sync_api import sync_playwright

BASE = os.environ.get("SMS_SITE", "http://127.0.0.1:8091")

# Hover each shown cell over each of its three plots at 70% of the plot's width; report what the three charts and
# the box show.
PROBE = """async (where) => {
  const out = [];
  for (const c of helpCharts) {
    if (c.cell.hidden) continue;
    if (where === "large") { c.cell.querySelector(".chart-expand").click(); await new Promise(r => setTimeout(r, 400)); }
    for (const key of ["asked", "win", "first"]) {
      const chart = c[key];
      if (!chart.canvas.offsetParent) continue;
      const r = chart.canvas.getBoundingClientRect(), a = chart.chartArea;
      const x = r.left + a.left + (a.right - a.left) * 0.7, y = r.top + (a.top + a.bottom) / 2;
      c.stack.dispatchEvent(new PointerEvent("pointermove", { clientX: x, clientY: y, pointerType: "mouse", bubbles: true }));
      const tip = document.querySelector(".chart-tooltip");
      out.push({ char: c.char, key, runs: [c.asked.$helpRun, c.win.$helpRun, c.first.$helpRun],
        text: tip.innerText, shown: tip.style.opacity === "1" });
    }
    c.stack.dispatchEvent(new PointerEvent("pointerleave", { pointerType: "mouse" }));
    out.push({ char: c.char, key: "left", runs: [c.asked.$helpRun, c.win.$helpRun, c.first.$helpRun], shown: document.querySelector(".chart-tooltip").style.opacity === "1" });
    if (where === "large") { document.querySelector(".chart-expand-close").click(); await new Promise(r => setTimeout(r, 200)); }
  }
  return out;
}"""


def judge(where, rows, errors):
    if not any(r["key"] == "asked" for r in rows):
        errors.append(f"{where}: no character shown")
    for r in rows:
        name = f"{where} {r['char']} {r['key']}: "
        if r["key"] == "left":
            if any(v is not None for v in r["runs"]) or r["shown"]:
                errors.append(name + f"crosshair or box stayed after the pointer left: {r['runs']}")
            continue
        if None in r["runs"] or len(set(r["runs"])) != 1:
            errors.append(name + f"crosshair not at one run on all three plots: {r['runs']}")
        for label in ("Suggestions asked", "Win %", "Highest ascension won", f"Run {r['runs'][0]}"):
            if label not in r["text"]:
                errors.append(name + f"box lacks {label!r}: {r['text']!r}")
        if not r["shown"]:
            errors.append(name + "box not visible")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default=BASE)
    ap.add_argument("--slug", default="splitswigs")
    args = ap.parse_args()
    errors = []
    with sync_playwright() as p:
        browser = p.chromium.launch()
        for name, size in (("desktop", (1920, 1080)), ("phone", (375, 812))):
            page = browser.new_page(viewport={"width": size[0], "height": size[1]})
            page.goto(f"{args.base}/u/{args.slug}")
            page.wait_for_function("typeof helpCharts !== 'undefined' && helpCharts.some(c => !c.cell.hidden)", timeout=30000)
            for where in ("page", "large"):
                page.evaluate("helpCharts[0].cell.scrollIntoView()")
                judge(f"{name} {where}", page.evaluate(PROBE, where), errors)
            page.close()
        browser.close()
    for e in errors:
        print("FAIL", e)
    print("ok" if not errors else f"{len(errors)} failure(s)")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
