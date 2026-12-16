"""Check the Overview's "Wins and drafting help" plots (the Dread gem and the large view) and that a card
holding two charts side by side (Time played, Cards & relics) has one expand button per chart.

The highest-ascension plot has no gem on its axis (its labels are A0.. A10 only). A character with no Dread win
tops out at A10 and draws no gem; one with a Dread win draws the gem once, centred on the upper corner of the
step at its first Dread win (x of that run, y of the Dread level, labelled "Dread" on the axis) with room above it inside the canvas. Each
character's cell has an expand button that opens its three plots large, and the same gem rule holds there.

Run with infra/.venv/Scripts/python tools/test_help_gem.py [--base URL] [--slugs a,b,...]
Needs tools/preview.py's server (or SMS_SITE) and local profiles; passes only when at least one character with a
Dread win and one without were seen, so a profile list that proves nothing fails.
"""
import argparse
import os
import sys

from playwright.sync_api import sync_playwright

BASE = os.environ.get("SMS_SITE", "http://127.0.0.1:8091")
SLUGS = "splitswigs,sikigamiizumo,antonii,atkins,atom,avi"

# Record every gem the page draws: where, on which canvas.
HOOK = """() => {
  window.__gems = [];
  const real = window.drawDreadGem;
  window.drawDreadGem = (ctx, cx, y, h) => { window.__gems.push({ id: ctx.canvas.id, cx, y, h }); return real(ctx, cx, y, h); };
}"""

# What one "first" chart shows: its data, scales and the gems drawn on it by a fresh redraw.
STATE = """(id) => {
  const canvas = document.getElementById(id), chart = Chart.getChart(canvas);
  window.__gems = [];
  chart.draw();
  const gems = window.__gems.filter(g => g.id === id);
  const y = chart.scales.y, area = chart.chartArea;
  const pts = chart.data.datasets[0].data;
  const firstDread = pts.find(p => p.asc === 11 && !p.end);
  const dread = pts.some(p => p.asc === 11);
  const meta = chart.getDatasetMeta(0).data;
  const at = firstDread ? meta[pts.indexOf(firstDread)] : null;
  // Each rise is drawn at the run of the win: the step line rises at its point's x (stepped "before"), and that x
  // is the number of the first run that won at that level.
  const char = DATA.characters.find(c => id.includes("-" + c.toLowerCase() + "-"));
  const hist = helpHistory[char];
  const riseWrong = pts.filter(p => !p.end).filter(p => {
    const run = hist.runs.find(r => r.won && runAsc(r) === p.asc);
    return !run || hist.no.get(run) !== p.x || meta[pts.indexOf(p)].x !== chart.scales.x.getPixelForValue(hist.no.get(run));
  }).map(p => p.asc);
  const yScale = chart.scales.y;
  return { yMin: yScale.min, dreadY: yScale.getPixelForValue(14), riseWrong, stepped: chart.data.datasets[0].stepped, gems, dread, hasPoint: !!firstDread, ptX: at && at.x, ptY: at && at.y,
           yMax: y.max, areaLeft: area.left, areaTop: area.top, ticks: y.ticks.map(t => y.options.ticks.callback(t.value)) };
}"""


def judge(name, st, errors):
    where = f"{name}: "
    if st["stepped"] != "before":
        errors.append(where + f"line is stepped {st['stepped']!r}: a rise would be drawn before the win's run")
    if st["riseWrong"]:
        errors.append(where + f"rise to {st['riseWrong']} is not at the run of its first win")
    if any(g["cx"] < st["areaLeft"] for g in st["gems"]):
        errors.append(where + "a gem is drawn on the y axis")
    if st["ticks"] != (["A0", "A10", "Dread"] if st["dread"] else ["A0", "A10"]):
        errors.append(where + f"y labels {st['ticks']}: Dread only for a character with a Dread win, else A0 and A10")
    if not st["dread"]:
        if st["gems"]:
            errors.append(where + "gem drawn for a character with no Dread win")
        if st["yMax"] >= 11:
            errors.append(where + f"scale tops at {st['yMax']}, not A10")
        return "no-dread"
    if st["yMax"] != 16 or st["yMin"] != 0:
        errors.append(where + f"Dread scale {st['yMin']}..{st['yMax']}, not 0..16")
    if not st["hasPoint"]:
        if st["gems"]:
            errors.append(where + "gem drawn though the first Dread win is before the plotted range")
        return "dread-carried"
    if len(st["gems"]) != 1:
        errors.append(where + f"{len(st['gems'])} gems, not 1")
        return "dread"
    g = st["gems"][0]
    if abs(g["cx"] - st["ptX"]) > 0.5 or abs(g["y"] + g["h"] / 2 - st["ptY"]) > 0.5 or abs(st["ptY"] - st["dreadY"]) > 0.5:
        errors.append(where + f"gem not centred on the step corner ({g['cx']:.1f},{g['y'] + g['h'] / 2:.1f}) vs ({st['ptX']:.1f},{st['ptY']:.1f})")
    if g["h"] != 20:
        errors.append(where + f"gem is {g['h']}px, not 20")
    if st["ptY"] - 10 < 0:
        errors.append(where + "the gem's top is cut off by the canvas")
    return "dread"


LANE_CARDS = {"time-lanes": ["Hours", "Median run length"], "run-end-lanes": ["Cards", "Relics"]}


def check_lane_cards(page, errors):
    """Each lane of a two-chart card is its own chart: one button each, and it opens that chart alone."""
    for host, names in LANE_CARDS.items():
        card = page.locator(f"#{host}")
        if card.count() != 1 or card.locator(".re-block").count() != len(names):
            errors.append(f"{host}: expected {len(names)} charts side by side")
            continue
        if card.locator("button.chart-expand").count() != len(names) or page.locator(f"#{host}").locator("xpath=..").locator("> h3 button.chart-expand").count():
            errors.append(f"{host}: expected exactly {len(names)} expand buttons, one per chart, none on the card title")
            continue
        for i, name in enumerate(names):
            button = card.locator(".re-block").nth(i).locator("button.chart-expand")
            label = button.get_attribute("aria-label") or ""
            if not label.startswith("Expand ") or name not in label:
                errors.append(f"{host}: button {i} is labelled {label!r}, not for {name}")
            button.scroll_into_view_if_needed()
            button.click()
            page.wait_for_timeout(300)
            body = page.locator(".chart-expand-overlay .chart-expand-body")
            if body.locator(".re-rows").count() != 1 or body.locator(".fl-section").count():
                errors.append(f"{host}/{name}: the large view does not hold exactly that one chart")
            page.keyboard.press("Escape")
            page.wait_for_timeout(200)
            if page.locator(".chart-expand-overlay").count() or card.locator(".re-rows").count() != len(names):
                errors.append(f"{host}/{name}: closing did not put the chart back")


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--base", default=BASE)
    ap.add_argument("--slugs", default=SLUGS)
    args = ap.parse_args()
    errors, seen, expanded = [], set(), 0
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        for slug in args.slugs.split(","):
            page = browser.new_page(viewport={"width": 1600, "height": 1000})
            page.goto(f"{args.base}/u/{slug}", wait_until="networkidle")
            if not page.locator("#helpWinGrid > .multiple:not([hidden])").count():
                page.close()
                continue
            check_lane_cards(page, errors)
            page.evaluate(HOOK)
            page.wait_for_function("window.__gems !== undefined")
            cells = page.locator("#helpWinGrid > .multiple:not([hidden])")
            for i in range(cells.count()):
                cell = cells.nth(i)
                name = f"{slug}/{cell.locator('h4').inner_text().strip()}"
                first_id = cell.locator(".multiple-panel-first canvas").get_attribute("id")
                kind = judge(name, page.evaluate(STATE, first_id), errors)
                seen.add(kind)
                button = cell.locator("h4 button.chart-expand")
                if button.count() != 1 or not button.is_visible():
                    errors.append(f"{name}: no expand button beside the name")
                    continue
                cell.scroll_into_view_if_needed()
                button.click()
                page.wait_for_timeout(400)
                if page.locator(".chart-expand-overlay .chart-expand-body canvas").count() != 3:
                    errors.append(f"{name}: the large view does not hold the three plots")
                else:
                    big = page.evaluate(STATE, first_id)
                    if big["gems"] and any(g["cx"] < big["areaLeft"] for g in big["gems"]):
                        errors.append(f"{name}: gem on the axis in the large view")
                    judge(name + " (large)", big, errors)
                    heights = page.evaluate("[...document.querySelectorAll('.chart-expand-body canvas')].filter(c => c.offsetParent).map(c => c.getBoundingClientRect().height)")
                    if heights and min(heights) < 80:
                        errors.append(f"{name}: a plot is only {min(heights):.0f}px tall large")
                    expanded += 1
                page.keyboard.press("Escape")
                page.wait_for_timeout(200)
                if page.locator(".chart-expand-overlay").count():
                    errors.append(f"{name}: Esc did not close the large view")
                if cell.locator(".multiple-plot canvas").count() != 3:
                    errors.append(f"{name}: plots not back in the cell after closing")
                    break
            page.close()
        browser.close()
    for need in ("dread", "no-dread"):
        if need not in seen:
            errors.append(f"no character of kind {need} seen across the profiles; nothing proved for it")
    print(f"seen {sorted(seen)}; expanded {expanded} cells")
    if errors:
        print("\n".join(errors))
        sys.exit(1)
    print("OK")


if __name__ == "__main__":
    main()
