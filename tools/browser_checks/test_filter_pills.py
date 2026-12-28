"""Playwright checks for the filter bar's pills, "Clear filters" and the empty lists, on a local preview.

    python tools/preview.py --port 8172
    infra/.venv/Scripts/python tools/browser_checks/test_filter_pills.py --base http://127.0.0.1:8172

At desktop and phone width: a profile shows no pill exactly when the bar is at its built-in default, on
Overview, Runs and Cards; "Clear filters" keeps the saved default and drops ?filters=; an empty Runs list
puts the run detail away; a #detail/<ts> link still opens. Changes only isolated browser storage.
"""
import argparse
import json
from urllib.parse import urlencode

from playwright.sync_api import sync_playwright

KEY = "sts2_filter_prefs"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", default="http://127.0.0.1:8172")
    parser.add_argument("--slug", default="splitswigs")
    parser.add_argument("--shots", help="folder to write screenshots into")
    args = parser.parse_args()
    errors = []
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        for width, height in ((1920, 1080), (390, 844)):
            page = browser.new_context(viewport={"width": width, "height": height}).new_page()
            page.on("pageerror", lambda e: errors.append(e.stack))

            def load(tab="overview", query=""):
                page.goto("about:blank")
                page.goto(f"{args.base}/u/{args.slug}{query}#{tab}")
                page.wait_for_selector(f"#page-{tab.split('/')[0]}[data-ready]", state="attached", timeout=30000)

            def tab(name):
                page.locator(f"#tab-{name}").click()

            def pills():
                return page.locator("#shared-filter-pills:not([hidden]) .pill")

            def labels():   # the pill is a flex box, so its text and × come out on two lines
                return [" ".join(t.split()) for t in pills().all_inner_texts()]

            def active():
                return page.locator("#shared-filter-bar").evaluate("e => e.classList.contains('filters-active')")

            def shot(name):
                if args.shots:
                    page.screenshot(path=f"{args.shots}/{name}-{width}.png")

            phone = width <= 700
            clear = "#shared-filter-clear-phone" if phone else "#shared-filters-clear"

            def toggle_bar():   # phones keep the pills and the page's own rows inside the closed bar
                if phone:
                    page.locator("#shared-filter-summary").click()

            def change(patch, name):
                page.evaluate("p => { applySharedFilterState({ ...liveSharedFilterState(), ...p }); rerenderCurrentPage(); }", patch)
                assert pills().count() == 1 and active(), (name, patch, pills().all_inner_texts())

            load()
            for name in ("overview", "detail", "cards"):
                tab(name)
                assert pills().count() == 0 and not active(), (name, pills().all_inner_texts())
                assert not page.locator("#shared-filters-clear").is_visible()
                group = "runModes" if name == "detail" else "modes"
                patches = [{group: ["daily"]}, {"tsFrom": 4102444800}, {"builds": [], "allBuilds": False}]
                if name != "overview":
                    patches += [{"char": "IRONCLAD"}, {"players": "solo"}, {"mods": "modded"}, {"ascs": []}]
                for patch in patches:
                    change(patch, name)
                    # Desktop: the pill row shows with the bar closed. Phones: Clear shows there, the pills once open.
                    assert page.locator("#shared-filter-summary").get_attribute("aria-expanded") == "false"
                    assert pills().first.is_visible() != phone
                    assert page.locator(clear).is_visible()
                    toggle_bar()
                    assert pills().first.get_attribute("aria-label").startswith("Remove ")
                    pills().first.click()
                    toggle_bar()
                    assert pills().count() == 0 and not active(), (name, patch, pills().all_inner_texts())
                    assert page.evaluate("sharedFilterStateEquals(liveSharedFilterState(), SHARED_FILTER_HARDCODED_DEFAULTS)"), (name, patch)

            # "Split columns" is a column layout, not a filter: no pill, and the bar stays inactive.
            tab("cards")
            page.evaluate("() => { applySharedFilterState({ ...liveSharedFilterState(), ascGranular: true }); rerenderCurrentPage(); }")
            assert pills().count() == 0 and not active(), labels()
            assert not page.evaluate("sharedFilterStateEquals(liveSharedFilterState(), SHARED_FILTER_HARDCODED_DEFAULTS)")
            page.evaluate("() => { applySharedFilterState(SHARED_FILTER_HARDCODED_DEFAULTS); rerenderCurrentPage(); }")

            # Overview's Clear resets only its own filters.
            tab("detail")
            change({"players": "solo"}, "detail")
            tab("overview")
            assert pills().count() == 0, labels()
            change({"modes": ["daily"]}, "overview")
            page.locator(clear).click()
            assert pills().count() == 0
            tab("detail")
            assert labels() == ["Solo ×"], labels()

            # A shared link plus a saved default: Clear drops the link's parameter and keeps the save.
            load("detail")
            saved = page.evaluate("({ ...currentSharedFilterState(), players: 'multi' })")
            page.evaluate("([k, s]) => localStorage.setItem(k, JSON.stringify(s))", [KEY, saved])
            stored = page.evaluate("k => localStorage.getItem(k)", KEY)
            load("detail", "?" + urlencode({"filters": json.dumps({**saved, "players": "solo"})}))
            assert labels() == ["Solo ×"]
            if phone:
                toggle_bar()
            else:
                page.locator(".tag-filter-summary").last.click()
            page.locator("#detail-act-filter [data-act='3']").click()
            assert labels() == ["Solo ×", "Act 3 ×"], labels()
            total = page.evaluate("DATA.runsData.length")
            shown = page.evaluate("detailListRuns().length")
            assert page.locator("#shared-filter-summary strong").inner_text() == f"{shown:,} of {total:,} runs"
            shot("runs-pills")
            page.locator(clear).click()
            assert pills().count() == 0 and "filters=" not in page.url, page.url
            assert page.evaluate("k => localStorage.getItem(k)", KEY) == stored
            assert page.locator("#shared-filter-presets").input_value() == "default"
            assert page.locator("#shared-filter-summary strong").inner_text() == f"{total:,} runs"

            # Nothing to list: the run and its Jump to bar go away, and the button brings them back.
            page.evaluate("localStorage.clear()")
            load("detail")
            assert page.locator("#detail-content").is_visible()
            page.evaluate("() => { applySharedFilterState({ ...liveSharedFilterState(), tsFrom: 4102444800 }); rerenderCurrentPage(); }")
            assert page.locator(".detail-run-item").count() == 0
            assert not page.locator("#detail-content").is_visible()
            assert not page.locator("#detail-content .detail-section-nav").is_visible()
            assert "No runs match the current filters." in page.locator("#detail-run-list").inner_text()
            shot("runs-empty")
            page.locator("#detail-run-list [data-clear-empty]").click()
            assert page.locator("#detail-content").is_visible() and page.locator(".detail-run-item").count() > 0

            # Each other list empties on its own search and on the shared filters, and the button undoes both.
            for name, search, empty, rows in (
                    ("cards", "#cards-name-filter", "#cards-empty-action", "#cards-tbody tr"),
                    ("relics", "#relics-name-filter", "#relics-empty-action", "#relics-tbody tr"),
                    ("events", "#events-search", "#events-list .event-none", "#events-list .event-card")):
                tab(name)
                page.locator(rows).first.wait_for(state="attached")
                assert page.locator(f"{empty} [data-clear-empty]").count() == 0
                page.locator(search).fill("zzzz-no-such-name")
                page.wait_for_function("s => !document.querySelector(s)", arg=rows)
                page.locator(f"{empty} [data-clear-empty]").click()
                assert page.locator(search).input_value() == ""
                assert page.locator(f"{empty} [data-clear-empty]").count() == 0
                page.locator(rows).first.wait_for(state="attached")
            tab("seeds")
            page.evaluate("() => { applySharedFilterState({ ...liveSharedFilterState(), tsFrom: 4102444800 }); rerenderCurrentPage(); }")
            page.locator("#seeds-tbody [data-clear-empty]").click()
            assert page.locator("#seeds-tbody [data-clear-empty]").count() == 0 and pills().count() == 0
            tab("overview")
            page.evaluate("() => { applySharedFilterState({ ...liveSharedFilterState(), tsFrom: 4102444800 }); rerenderCurrentPage(); }")
            shot("overview-empty")
            page.locator("#overview-empty-action [data-clear-empty]").click()
            assert not page.locator("#overview-empty-action").is_visible() and pills().count() == 0

            # Off Runs, Clear filters leaves the Runs list's filters and the other page group's mode ticks.
            for name in ("cards", "relics", "events", "seeds"):
                load(name)
                page.evaluate("""() => { detailActs.add(3);
                    applySharedFilterState({ ...liveSharedFilterState(), modes: ["standard"], runModes: ["daily"] });
                    rerenderCurrentPage(); }""")
                page.locator(clear).click()
                state, acts = page.evaluate("[liveSharedFilterState(), [...detailActs]]")
                default = page.evaluate("SHARED_FILTER_HARDCODED_DEFAULTS")
                want = ({"modes": ["standard"], "runModes": default["runModes"]} if name == "seeds"
                        else {"modes": default["modes"], "runModes": ["daily"]})
                assert acts == [3] and {k: sorted(state[k]) for k in want} == {k: sorted(v) for k, v in want.items()}, \
                    (name, acts, state)
                assert pills().count() == 0, (name, labels())

            # A run link opens a run the saved default hides, after the list was emptied by it too.
            load("detail")
            ts = page.evaluate("DATA.runsData.find(r => !r.mp).ts")
            page.evaluate("([k, s]) => localStorage.setItem(k, JSON.stringify(s))",
                          [KEY, page.evaluate("({ ...currentSharedFilterState(), tsFrom: 4102444800 })")])
            load("detail")
            assert not page.locator("#detail-content").is_visible()
            load(f"detail/{ts}")
            assert page.locator("#detail-content").is_visible()
            assert page.locator(f".detail-run-item.active[data-ts='{ts}']").count() == 1
            if phone:
                # The Favorites select follows a switch made with the buttons on a wider window.
                page.evaluate("localStorage.clear()")   # the run-link case above saved an empty date range
                load("relics")
                page.set_viewport_size({"width": 900, "height": height})
                page.locator("#relics-who-all").click()
                page.set_viewport_size({"width": width, "height": height})
                assert page.locator("#relics-fav-selects option:checked").inner_text() == "All players"

                # Cards and Relics share the act: the page left behind redraws with the new pick.
                load("cards")
                toggle_bar()
                page.locator("#cards-act-group [data-act='1']").click()
                tab("relics")
                tab("cards")
                page.locator("#cards-act-group [data-act='2']").click()
                tab("relics")
                page.locator("#relics-act-group .active", has_text="Act 2").wait_for(state="attached")
                assert "Act 2" in page.locator("#shared-filter-bar .filters-text").inner_text()
            page.context.close()
        browser.close()
    assert not errors, errors
    print("PASS: pills match the non-default filters, Clear filters keeps the saved default, empty lists and run links work.")


if __name__ == "__main__":
    main()
