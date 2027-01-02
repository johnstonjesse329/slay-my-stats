"""Check the Run page's floor-range selection: drag a chart, add up what changed.

Dragging across a floor chart picks the floors under the pointer and the page adds up what the
run changed in them. This test holds the first-hover hint and the drag pointer to the gesture,
drags the Keeping Up damage chart over floors it knows changed the deck, holds the panel to the
run file (the floors, fights and damage, the cards that came in and the relics), checks the band
is drawn on every floor chart, and that a click clears it.

Run with infra/.venv/Scripts/python tools/browser_checks/test_range_select.py
Needs tools/serve_site.py on 8000 (or SMS_SITE) and splitswigs' local profile (local_data/users, or SMS_LOCAL_USERS).
"""
import gzip
import json
import os
from pathlib import Path

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[2]
RUN_FILE = Path(os.environ.get("SMS_LOCAL_USERS") or ROOT / "local_data" / "users") / "splitswigs" / "2026-11.json.gz"
RUN_TS = 1793922945
BASE = os.environ.get("SMS_SITE", "http://127.0.0.1:8000")
URL = f"{BASE}/u/splitswigs#detail/{RUN_TS}"
FROM, TO = 9, 15


def load_run():
    with gzip.open(RUN_FILE, "rt", encoding="utf-8") as f:
        return next(r for r in json.load(f)["runs"] if r.get("ts") == RUN_TS)


def expected(run):
    """What the panel should say for the span, from the run file alone: the floors, fights and
    damage, and the cards and relics whose floor_added_to_deck falls inside it."""
    nodes = [n for n in run["timeline"] if FROM <= n["floor"] + 1 <= TO]
    cards_in = {c["id"] for c, added in zip(run.get("finalDeck") or [], run.get("deckAdded") or [])
                if FROM <= added <= TO}
    relics_in = {r["id"] for r, added in zip(run.get("finalRelics") or [], run.get("relicsAdded") or [])
                 if FROM <= added <= TO}
    # A card or relic that came in and later went out isn't in the final list, but it still
    # came in.
    cards_in |= {cid for cid, added, *_ in run.get("cardsLost") or [] if FROM <= added <= TO}
    relics_in |= {rid for rid, added, _ in run.get("relicsLost") or [] if FROM <= added <= TO}
    return {
        "floors": len(nodes),
        "fights": sum(1 for n in nodes if n.get("turns")),
        "damage": sum(n.get("dmg") or 0 for n in nodes),
        "cards_in": cards_in,
        "relics_in": relics_in,
    }


def drag(page, canvas_id, from_floor, to_floor):
    """Drag the mouse across the chart from one floor's column to the other's."""
    el = page.locator(f"#{canvas_id}")
    el.scroll_into_view_if_needed()
    page.wait_for_timeout(300)
    box = el.bounding_box()
    xs = page.evaluate(
        """([id, from, to]) => {
             const c = Chart.getChart(document.getElementById(id));
             const at = floor => c.data.labels.findIndex(l => Number(l) === floor);
             const m = c.getDatasetMeta(0);
             return [m.data[at(from)].x, m.data[at(to)].x];
           }""",
        [canvas_id, from_floor, to_floor])
    y = box["y"] + 60
    page.mouse.move(box["x"] + xs[0], y)
    # The press has to reach the chart: a pop-up left over the plot would take it instead.
    hit = page.evaluate("([x, y]) => { const e = document.elementFromPoint(x, y); return e.tagName + '#' + e.id + '.' + e.className; }",
                        [box["x"] + xs[0], y])
    assert hit == f"CANVAS#{canvas_id}.", f"something covers the drag's start on {canvas_id}: {hit}"
    page.mouse.down()
    page.mouse.move(box["x"] + xs[1], y, steps=10)
    page.mouse.up()
    page.wait_for_timeout(400)


def group_ids(page, head):
    return set(page.evaluate(
        """head => {
             for (const g of document.querySelectorAll('#detail-range-panel .range-group')) {
               if (g.querySelector('.range-head').textContent.trim() === head)
                 return [...g.querySelectorAll('.range-chip')].map(c => c.dataset.id);
             }
             return [];
           }""", head))


def main():
    if not RUN_FILE.exists():
        print("skipped: needs splitswigs' local profile")
        return
    run = load_run()
    want = expected(run)
    assert want["cards_in"], "the span should have brought cards in"

    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 1920, "height": 1080})
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.goto(URL)
        page.wait_for_selector("#detail-keep-damage-chart", state="attached", timeout=20000)
        page.wait_for_function("() => typeof detailKeepCharts !== 'undefined' && detailKeepCharts.length > 0")

        # The gesture is invisible, so the first hover on a chart floats the advice over the plot.
        # (One jump, not a sweep: crossing a chart on the way trips its own first hover.)
        el = page.locator("#detail-keep-damage-chart")
        el.scroll_into_view_if_needed()
        box = el.bounding_box()
        page.mouse.move(box["x"] + box["width"] * 0.5, box["y"] + box["height"] * 0.5)
        page.wait_for_timeout(400)
        assert page.locator(".drag-hint").count() == 1, "the first hover should explain the drag"
        assert "drag" in page.locator(".drag-hint").inner_text().lower()
        assert el.evaluate("el => getComputedStyle(el).cursor") == "crosshair"

        # On a floor with no point the chart shows the nearest floor's box (index mode); the box keeps
        # clear of the pointer, not just of its own floor's column, so it never sits under the pointer.
        gap = page.evaluate("""() => {
          const c = Chart.getChart(document.getElementById('detail-keep-damage-chart'));
          const d = c.data.datasets[0].data, m = c.getDatasetMeta(0);
          for (let i = 1; i < d.length - 1; i++)
            if (d[i] == null && d[i - 1] != null) return {i, x: m.data[i].x, y: (c.chartArea.top + c.chartArea.bottom) / 2};
          return null;
        }""")
        assert gap, "the damage chart should have an empty floor beside a fight"
        page.mouse.move(box["x"] + gap["x"], box["y"] + gap["y"])
        page.wait_for_timeout(400)
        tip = page.evaluate("""() => floorTip && floorTip.style.display === 'block'
          ? (b => ({left: b.left, right: b.right, top: b.top, bottom: b.bottom}))(floorTip.getBoundingClientRect()) : null""")
        px, py = box["x"] + gap["x"], box["y"] + gap["y"]
        assert tip, "hovering an empty floor beside a fight should show the fight's box"
        assert not (tip["left"] <= px <= tip["right"] and tip["top"] <= py <= tip["bottom"]), ("the box sits under the pointer", gap, tip)
        page.mouse.move(5, 5)
        page.wait_for_timeout(600)

        drag(page, "detail-keep-damage-chart", FROM, TO)
        assert page.locator(".drag-hint").count() == 0, "the pill goes once the chart is dragged"

        panel = page.locator("#detail-range-panel")
        assert panel.count() == 1, "the drag should open the panel"
        # ...under every floor chart, so the list is read beside whichever chart is in view.
        assert page.locator(".range-panel").count() == 9, page.locator(".range-panel").count()
        text = panel.inner_text()
        assert f"Floors {FROM}–{TO}" in text, text
        assert f"{want['floors']} floors" in text, text
        assert f"{want['fights']} fights" in text, text
        assert f"{want['damage']} damage taken" in text, text
        assert group_ids(page, "Cards in") == want["cards_in"], (group_ids(page, "Cards in"), want["cards_in"])
        assert group_ids(page, "Relics in") == want["relics_in"], (group_ids(page, "Relics in"), want["relics_in"])

        # A chip is small: hovering one opens the full card face, a relic the relic tooltip.
        for sel, want_cls in ((".range-chip[data-range-tip^='card:']", ".card-tooltip"),
                              (".range-chip[data-range-tip^='relic:']", ".relic-tooltip-wrap, .relic-tooltip")):
            chip = panel.locator(sel).first
            if chip.count():
                # Scroll first, then hover: a scroll holds hover tooltips back until the mouse next
                # moves (card-face.js), and hover() alone can scroll after its own move.
                chip.scroll_into_view_if_needed()
                page.wait_for_timeout(200)
                chip.hover()
                page.wait_for_timeout(300)
                shown = page.locator(".chart-tooltip-rich.tip-live")
                assert shown.count() == 1 and shown.locator(want_cls).count(), (sel, shown.count(), shown.inner_html()[:300] if shown.count() else "")
                page.mouse.move(5, 5)
                page.wait_for_timeout(200)

        # The same span is drawn on every floor chart, not just the one dragged.
        drawn = page.evaluate(
            """() => [detailHpChart, detailGoldChart, detailDeckChart, detailRelicChart, ...detailKeepCharts]
                 .filter(Boolean).filter(c => c.config.plugins.some(p => p.id === 'rangeBand')).length""")
        charts = page.evaluate(
            """() => [detailHpChart, detailGoldChart, detailDeckChart, detailRelicChart, ...detailKeepCharts]
                 .filter(Boolean).length""")
        assert drawn == charts and charts >= 4, (drawn, charts)

        # A drag on another chart moves the panel to it and takes the new span.
        drag(page, "detail-hp-chart", FROM + 2, TO + 2)
        assert page.locator("#detail-range-panel").count() == 1, "still one panel"
        assert f"Floors {FROM + 2}–{TO + 2}" in page.locator("#detail-range-panel").inner_text()

        # A click clears it, and the bands go with it.
        page.mouse.click(30, 30)
        page.wait_for_timeout(300)
        assert page.locator("#detail-range-panel").count() == 0, "a click should clear the span"

        # In the large view the summary docks beside the chart (stacked under it when narrow): the
        # overlay body never scrolls and the chart's top (legend, y axis) stays on screen. Esc closes
        # the summary first, the next Esc the overlay.
        def expanded_state():
            return page.evaluate("""() => {
              const b = document.querySelector('.chart-expand-body');
              const c = b.querySelector('canvas').getBoundingClientRect();
              const head = document.querySelector('.chart-expand-head').getBoundingClientRect();
              const s = b.querySelector('.range-panel')?.getBoundingClientRect();
              return { scroll: b.scrollHeight - b.clientHeight, top: c.top, bottom: c.bottom, headBottom: head.bottom,
                       vh: innerHeight, cls: b.className, sumW: s && s.width, sumLeft: s && s.left, canvasRight: c.right };
            }""")
        page.locator('button.chart-expand[aria-label="Expand HP by floor"]').scroll_into_view_if_needed()
        page.locator('button.chart-expand[aria-label="Expand HP by floor"]').click()
        page.wait_for_timeout(600)
        before = expanded_state()
        drag(page, "detail-hp-chart", FROM, TO)
        page.mouse.move(2, 2)
        page.wait_for_timeout(400)
        wide = expanded_state()
        assert "range-wide" in wide["cls"], wide
        assert wide["scroll"] <= 1, ("the overlay body scrolls with the summary open", wide)
        assert wide["headBottom"] - 1 <= wide["top"] and wide["bottom"] <= wide["vh"], ("the chart is cut off", wide)
        assert abs(wide["sumW"] - 420) <= 1 and wide["sumLeft"] >= wide["canvasRight"], ("the summary isn't docked to the right", wide)
        assert page.locator(".chart-expand-body .range-panel").count() == 1
        band = page.evaluate("""() => { const c = detailHpChart; const x = c.scales.x; return [x.left, x.right, c.chartArea.right <= c.canvas.getBoundingClientRect().width]; }""")
        assert band[2], "the chart wasn't redrawn to its resized canvas"
        page.set_viewport_size({"width": 800, "height": 900})
        page.wait_for_timeout(600)
        narrow = expanded_state()
        assert "range-stacked" in narrow["cls"] and narrow["scroll"] <= 1, narrow
        assert narrow["headBottom"] - 1 <= narrow["top"] and narrow["bottom"] <= narrow["vh"], narrow
        page.set_viewport_size({"width": 1920, "height": 1080})
        page.wait_for_timeout(600)
        page.keyboard.press("Escape")
        page.wait_for_timeout(400)
        assert page.locator(".chart-expand-body .range-panel").count() == 0, "Esc should close the summary first"
        assert page.locator(".chart-expand-overlay").count() == 1, "...and leave the overlay open"
        after = expanded_state()
        assert "with-range" not in after["cls"] and abs(after["bottom"] - after["top"] - (before["bottom"] - before["top"])) <= 2, ("the chart didn't get its size back", before, after)
        page.keyboard.press("Escape")
        page.wait_for_timeout(300)
        assert page.locator(".chart-expand-overlay").count() == 0, "a second Esc should close the overlay"

        assert not errors, errors
        print(f"range select: floors {FROM}-{TO}, {want['cards_in']} cards in, "
              f"{want['relics_in']} relics, band on {charts} charts, clear on click.")

        browser.close()


if __name__ == "__main__":
    main()
