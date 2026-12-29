"""Check that a tab or run opens at once with a spinner and is drawn a frame later (js/page-nav.js openDraw).

The draw is held by wrapping requestAnimationFrame, or a partner's month file is held in the browser's
request, so nothing here depends on timing.

Run with infra/.venv/Scripts/python tools/browser_checks/test_page_opening.py
Starts its own preview server (dist/ from python build_site.py) unless SMS_SITE names one. Needs atkins'
local profile with a linked multiplayer run (SMS_LOCAL_USERS names the profiles folder in a worktree).
"""
import os
import re
import sys
from pathlib import Path

from playwright.sync_api import sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from preview_server import start_server, stop_server   # noqa: E402

SLUG = "atkins"
# Holds openDraw's frame while __hold is set; counts tab draws and records the runs drawn.
HARNESS = """() => {
  window.__held = []; window.__draws = []; window.__runs = []; window.__views = [];
  const frame = window.requestAnimationFrame.bind(window);
  window.requestAnimationFrame = cb => window.__hold ? window.__held.push(cb) : frame(cb);
  for (const page of Object.keys(PAGE_RENDERERS)) {
    const render = PAGE_RENDERERS[page];
    PAGE_RENDERERS[page] = (...args) => { window.__draws.push(page); return render(...args); };
  }
  const show = window.showRunCopy;
  window.showRunCopy = (...args) => { window.__runs.push(args[1].ts); return show(...args); };
  const view = window.noteView;
  window.noteView = (tab, run) => { window.__views.push([tab, run]); return view?.(tab, run); };
}"""
RELEASE = "() => { window.__hold = false; window.__held.splice(0).forEach(cb => cb(performance.now())); }"


def hold(page):
    page.evaluate("() => { window.__hold = true; window.__draws.length = 0; window.__runs.length = 0; }")


def release(page, name):
    page.evaluate(RELEASE)
    page.wait_for_selector(f"#page-{name}[data-ready]", state="attached", timeout=30000)


def state(page, name):
    return page.evaluate("""name => {
      const s = document.getElementById("page-" + name), tab = document.getElementById("tab-" + name);
      return { shown: s.style.display !== "none", opening: s.classList.contains("is-opening"),
        note: s.querySelector(":scope > .loading-note span")?.textContent || null, ready: s.hasAttribute("data-ready"),
        current: tab.getAttribute("aria-current"), draws: [...window.__draws] };
    }""", name)


RUN_AREA = """() => { const c = document.getElementById("detail-content");
  const seen = e => !!e && getComputedStyle(e).display !== "none" && +getComputedStyle(e).opacity > 0;
  return { opening: c.classList.contains("is-opening"), note: !!c.querySelector(":scope > .loading-note"),
    oldSeen: [...c.children].some(e => !e.matches(".loading-note") && seen(e)),
    oldLive: [...c.children].some(e => !e.matches(".loading-note") && !e.inert),
    runs: [...window.__runs],
    active: +document.querySelector(".detail-run-item.active")?.dataset.ts }; }"""


def open_page(browser, base, size, errors, url="#overview", ready="overview", touch=False):
    context = browser.new_context(viewport={"width": size[0], "height": size[1]}, has_touch=touch, is_mobile=touch)
    page = context.new_page()
    page.on("pageerror", lambda e: errors.append(str(e)))
    # The preview server has no sign-in routes, and local data may lack the confirmed versions list: those
    # requests failing is not an error of the page's.
    page.on("console", lambda m: errors.append(f"{m.text} {m.location.get('url', '')}") if m.type == "error"
            and not re.search(r"/auth/|/users/_versions", m.location.get("url", "")) else None)
    page.goto(f"{base}/u/{SLUG}{url}")
    page.wait_for_selector(f"#page-{ready}[data-ready]", state="attached", timeout=40000)
    page.wait_for_function("() => !document.documentElement.classList.contains('profile-loading') || location.hash !== ''")
    page.evaluate(HARNESS)
    return page


def check_tabs(browser, base, errors):
    page = open_page(browser, base, (1440, 1000), errors)
    # Everybody's totals arriving redraws the pick page on show, which is not a tap's draw: fetched first.
    page.evaluate("loadSiteStatsForFavs()")
    page.wait_for_function("!!siteStatsForFavs")
    hold(page)
    page.click("#tab-relics")
    s = state(page, "relics")
    assert s == {"shown": True, "opening": True, "note": "Loading\u2026", "ready": False, "current": "page", "draws": []}, s
    assert page.evaluate("getComputedStyle(document.querySelector('#page-relics > .loading-note')).animationDelay") == "0.15s"
    page.wait_for_function("getComputedStyle(document.querySelector('#page-relics > .loading-note')).opacity === '1'")
    # Read, changed and read again in one evaluate: the page's own late changes cannot land in between.
    before, after = page.evaluate("""() => { const s = document.getElementById("page-relics"), top = s.getBoundingClientRect().top;
      s.querySelector(":scope > .loading-note").remove(); return [top, s.getBoundingClientRect().top]; }""")
    assert after == before, (before, after)
    release(page, "relics")
    s = state(page, "relics")
    assert s["draws"] == ["relics"] and not s["opening"] and s["note"] is None and s["ready"], s

    # A clean tab: shown at once, no spinner, no draw.
    page.click("#tab-overview")
    page.wait_for_selector("#page-overview[data-ready]", state="attached")
    hold(page)
    page.click("#tab-relics")
    s = state(page, "relics")
    assert s["ready"] and not s["opening"] and s["draws"] == [], s
    page.evaluate(RELEASE)

    # Cards with a character picked, then Overview: one draw, after the frame.
    page.click("#shared-filter-summary")
    page.locator("#shared-char-selector .char-btn[data-char]").first.click()
    hold(page)
    page.click("#tab-overview")
    assert state(page, "overview")["draws"] == []
    release(page, "overview")
    assert state(page, "overview")["draws"] == ["overview"], state(page, "overview")

    # Left during the wait: stays dirty, and coming back draws it.
    hold(page)
    page.click("#tab-events")
    page.click("#tab-overview")
    page.click("#tab-events")
    s = state(page, "events")
    assert s["opening"] and s["draws"] == [], s
    release(page, "events")
    assert state(page, "events")["draws"] == ["events"]

    # A filter during the wait draws once, at once.
    page.evaluate("pageDirty.events = true")
    hold(page)
    page.click("#tab-events")
    page.evaluate("rerenderCurrentPage()")
    s = state(page, "events")
    assert s["draws"] == ["events"] and not s["opening"] and s["ready"], s
    page.evaluate(RELEASE)
    page.evaluate("() => new Promise(done => setTimeout(done, 50))")
    assert state(page, "events")["draws"] == ["events"]

    # A draw that throws clears the opening state, and the tab draws the next time.
    seen = len(errors)
    page.evaluate("""() => { const real = PAGE_RENDERERS.seeds;
      PAGE_RENDERERS.seeds = () => { PAGE_RENDERERS.seeds = real; throw new Error("draw failed on purpose"); }; }""")
    with page.expect_event("pageerror"):
        page.click("#tab-seeds")
    s = state(page, "seeds")
    assert not s["opening"] and s["note"] is None, s
    assert page.evaluate("document.getElementById('page-seeds').style.minHeight") == ""
    assert all("on purpose" in e for e in errors[seen:]), errors[seen:]
    del errors[seen:]
    page.click("#tab-overview")
    page.click("#tab-seeds")
    page.wait_for_selector("#page-seeds[data-ready]", state="attached")
    page.context.close()


def check_history(browser, base, errors):
    page = open_page(browser, base, (1440, 1000), errors)
    start = page.evaluate("history.length")
    page.click("#tab-detail")
    page.wait_for_selector("#page-detail[data-ready]", state="attached")
    run = page.evaluate("detailSelectedTs")
    assert page.evaluate("location.hash").startswith(f"#detail/{run}"), page.evaluate("location.hash")
    assert page.evaluate("history.length") == start + 1
    views = page.evaluate("window.__views")
    assert views and all(v == ["detail", run] for v in views), views
    page.click("#tab-cards")
    page.wait_for_selector("#page-cards[data-ready]", state="attached")
    page.go_back()
    page.wait_for_selector("#page-detail[data-ready]", state="attached")
    assert page.evaluate("currentPage") == "detail" and page.evaluate("detailSelectedTs") == run
    page.go_back()
    page.wait_for_function("currentPage === 'overview'")
    page.go_forward()
    page.wait_for_selector("#page-detail[data-ready]", state="attached")
    assert page.evaluate("location.hash").startswith(f"#detail/{run}")
    page.context.close()


def check_runs(browser, base, errors):
    page = open_page(browser, base, (1440, 1000), errors, "#detail", "detail")
    rows = page.eval_on_selector_all(".detail-run-item", "els => els.map(e => +e.dataset.ts)")
    hold(page)
    # Both heights in one evaluate: a line of the run can wrap shortly after its draw.
    height, held_height = page.evaluate("""ts => { const c = document.getElementById("detail-content"), before = c.offsetHeight;
      document.querySelector(`.detail-run-item[data-ts='${ts}']`).click(); return [before, c.offsetHeight]; }""", rows[1])
    a = page.evaluate(RUN_AREA)
    assert a["opening"] and a["note"] and not a["oldSeen"] and not a["oldLive"] and a["active"] == rows[1] and a["runs"] == [], a
    assert abs(held_height - height) <= 1, (held_height, height)
    assert not page.evaluate("document.querySelector('#page-detail').hasAttribute('data-ready')")
    page.click(f".detail-run-item[data-ts='{rows[2]}']")
    page.locator(f".detail-run-item[data-ts='{rows[3]}']").press("Enter")
    release(page, "detail")
    a = page.evaluate(RUN_AREA)
    assert a["runs"] == [rows[3]] and not a["opening"] and not a["note"], a
    assert page.evaluate("document.getElementById('detail-content').style.minHeight") == ""

    # Next page: the row is marked and the run area opens the same way.
    if page.locator("#detail-runs-next").is_enabled():
        hold(page)
        page.click("#detail-runs-next")
        a = page.evaluate(RUN_AREA)
        assert a["opening"] and a["runs"] == [] and a["active"] not in rows, a
        release(page, "detail")
        assert page.evaluate(RUN_AREA)["runs"] == [a["active"]]
        page.click("#detail-runs-previous")
        page.wait_for_selector("#page-detail[data-ready]", state="attached")

    # A sort or filter during the wait draws once, at once.
    rows = page.eval_on_selector_all(".detail-run-item", "els => els.map(e => +e.dataset.ts)")
    hold(page)
    page.click(f".detail-run-item[data-ts='{rows[4]}']")
    page.evaluate("rerenderCurrentPage()")
    page.evaluate(RELEASE)
    page.evaluate("() => new Promise(done => setTimeout(done, 50))")
    a = page.evaluate(RUN_AREA)
    assert a["runs"] == [rows[4]] and not a["opening"], a

    # Game data still loading: the spinner, never the old run.
    page.evaluate("""() => { window.__real = [gameDataFor, loadGameData];
      window.gameDataFor = () => ({ file: "held" });
      window.loadGameData = () => new Promise(done => { window.__data = () => done(null); }); }""")
    page.evaluate("window.__runs.length = 0")
    page.click(f".detail-run-item[data-ts='{rows[5]}']")
    page.wait_for_function("!!window.__data")
    a = page.evaluate(RUN_AREA)
    assert a["opening"] and a["note"] and not a["oldSeen"] and not a["oldLive"] and a["runs"] == [], a
    page.evaluate("() => { [window.gameDataFor, window.loadGameData] = window.__real; window.__data(); }")
    page.wait_for_selector("#page-detail[data-ready]", state="attached")
    a = page.evaluate(RUN_AREA)
    assert a["runs"] == [rows[5]] and not a["opening"], a
    page.context.close()


def check_party(browser, base, errors):
    """A multiplayer run's partner copies held: first load keeps its note, a new run keeps the spinner, another
    player of the same run keeps the dimmed content."""
    page = open_page(browser, base, (1440, 1000), errors, "#detail", "detail")
    runs = page.evaluate("DATA.runsData.filter(r => r.coop && r.coop.with.length).map(r => r.ts)")
    assert runs, "no linked multiplayer run"
    page.context.close()

    held = []
    context = browser.new_context(viewport={"width": 1440, "height": 1000})
    page = context.new_page()
    page.on("pageerror", lambda e: errors.append(str(e)))
    partner = re.compile(rf"/users/(?!{SLUG}[/.]|_)[^/]+/\d{{4}}-\d{{2}}\.json\.gz")
    page.route(partner, lambda route: held.append(route))
    page.goto(f"{base}/u/{SLUG}#detail/{runs[0]}/all")
    page.wait_for_selector("#detail-content.is-opening", state="attached", timeout=40000)
    page.wait_for_function("() => performance.getEntriesByType('resource').some(e => e.name.includes('/app.'))")
    assert page.locator("#profile-loading-note").count() == 1, "the first load's note left before the run was drawn"
    assert not page.locator("#detail-content > .loading-note i").is_visible(), "two spinners on first load"

    # The first note goes with the tab left; back on the run still waiting, its own spinner shows.
    spinners = ".loading-note i:visible"   # the run area's note has no height, its glyph does
    assert page.locator(spinners).count() == 1
    page.click("#tab-cards")
    page.wait_for_selector("#profile-loading-note", state="detached")
    page.click("#tab-detail")
    assert page.locator("#detail-content.is-opening").count() == 1
    assert page.locator(spinners).count() == 1

    # Let the held requests go; any asked for after them pass as they come.
    page.route(partner, lambda route: route.continue_())
    while held:
        held.pop().continue_()
    page.wait_for_selector("#page-detail[data-ready]", state="attached", timeout=40000)
    page.wait_for_selector("#profile-loading-note", state="detached")
    page.evaluate(HARNESS)
    # Another player of the same run: the dimmed content, no spinner.
    page.evaluate("() => { window.__real = loadPartnerCopy; window.loadPartnerCopy = () => new Promise(() => {}); }")
    tabs = page.locator("#detail-run-header .party-tab[aria-pressed='false']:not([data-who=''])")
    assert tabs.count(), "no partner tab"
    tabs.last.click()
    assert page.evaluate("detailView.who")
    assert page.locator("#detail-content.party-loading").count() == 1
    assert page.locator("#detail-content.is-opening").count() == 0
    context.close()


PARTNER = re.compile(rf"/users/(?!{SLUG}[/.]|_)[^/]+/\d{{4}}-\d{{2}}\.json\.gz")
NOTE = "#profile-loading-note"


def first_load(browser, base, errors, url, patch=None):
    """A first load with partner files held. `patch` = (text in app.js, its replacement)."""
    context = browser.new_context(viewport={"width": 1440, "height": 1000})
    page = context.new_page()
    page.on("pageerror", lambda e: errors.append(str(e)))
    held = []
    page.route(PARTNER, lambda route: held.append(route))
    if patch:
        def rewrite(route):
            response = route.fetch()
            body = response.text()
            assert body.count(patch[0]) == 1, patch[0]
            route.fulfill(response=response, body=body.replace(*patch))
        page.route(re.compile(r"/app(\.\w+)?\.js"), rewrite)
    page.goto(f"{base}/u/{SLUG}{url}")
    return context, page, held


def let_go(page, held):
    page.route(PARTNER, lambda route: route.continue_())
    while held:
        held.pop().continue_()


def wait_held(page, held):
    for _ in range(300):
        if held:
            return
        page.wait_for_timeout(100)
    raise AssertionError("no partner file was held")


def check_note_partners(browser, base, errors):
    """#partners draws tile by tile: no first-load note once there is content."""
    context, page, held = first_load(browser, base, errors, "#partners")
    wait_held(page, held)
    page.wait_for_selector("#page-partners *:visible", timeout=40000)
    page.wait_for_function("() => !!window.showPage")
    assert not page.evaluate("document.querySelector('#page-partners').hasAttribute('data-ready')")
    assert page.locator(NOTE).count() == 0, "the note stayed over the partners page"
    let_go(page, held)
    context.close()


def check_note_self(browser, base, errors):
    """#detail/<ts>/self draws the run before the partner copies come."""
    page = open_page(browser, base, (1440, 1000), errors, "#detail", "detail")
    runs = page.evaluate("DATA.runsData.filter(r => r.coop && r.coop.with.length && !hasCompletePartyCombat(r)).map(r => r.ts)")
    page.context.close()
    assert runs, "no multiplayer run that needs its partners' copies"
    context, page, held = first_load(browser, base, errors, f"#detail/{runs[0]}/self")
    wait_held(page, held)
    page.wait_for_selector("#detail-run-header > *", timeout=40000)
    assert not page.evaluate("document.querySelector('#page-detail').hasAttribute('data-ready')")
    assert page.locator(NOTE).count() == 0, "the note stayed over the drawn run"
    let_go(page, held)
    context.close()


def check_note_throw(browser, base, errors):
    """A draw that throws, at once or after the partner copies, leaves no note and no spinner."""
    page = open_page(browser, base, (1440, 1000), errors, "#detail", "detail")
    ts = page.evaluate("DATA.runsData.find(r => r.coop && r.coop.with.length).ts")
    page.context.close()
    for view, patch in (("self", ("function fillRunCopy(run, owner, note, players) {",
                                  "function fillRunCopy(run, owner, note, players) { throw new Error('draw failed on purpose');")),
                        ("all", ("showRunCopy(run, run, missing.length",
                                 "partyPlayers = null; partyPlayers(); showRunCopy(run, run, missing.length"))):
        seen = len(errors)
        context, page, held = first_load(browser, base, errors, f"#detail/{ts}/{view}", patch)
        if view == "all":
            wait_held(page, held)
            page.wait_for_selector("#detail-content.is-opening", state="attached", timeout=40000)
            assert page.locator(NOTE).count() == 1
            with page.expect_event("pageerror"):
                let_go(page, held)
        page.wait_for_selector("#page-detail[data-ready]", state="attached", timeout=40000)
        page.wait_for_selector(NOTE, state="detached", timeout=5000)
        a = page.evaluate("""() => { const c = document.getElementById("detail-content");
          return [c.classList.contains("is-opening"), c.style.display, !!c.querySelector(":scope > .loading-note")]; }""")
        assert a == [False, "none", False], (view, a)
        assert len(errors) > seen, "the error was swallowed"
        del errors[seen:]
        context.close()


def check_throw_later(browser, base, errors):
    """A list tap whose draw throws does not show the previous run under the new row."""
    page = open_page(browser, base, (1440, 1000), errors, "#detail", "detail")
    rows = page.eval_on_selector_all(".detail-run-item", "els => els.map(e => +e.dataset.ts)")
    seen = len(errors)
    page.evaluate("() => { window.__fill = fillRunCopy; window.fillRunCopy = () => { throw new Error('on purpose'); }; }")
    with page.expect_event("pageerror"):
        page.click(f".detail-run-item[data-ts='{rows[1]}']")
    assert page.locator("#detail-content").is_hidden()
    assert page.locator("#detail-content.is-opening").count() == 0
    page.evaluate("() => { window.fillRunCopy = window.__fill; }")
    page.click(f".detail-run-item[data-ts='{rows[2]}']")
    page.wait_for_selector("#detail-run-header > *")
    assert page.locator("#detail-content").is_visible()
    del errors[seen:]
    page.context.close()


def check_stale_reply(browser, base, errors):
    """An old partner reply arriving while another run waits to be drawn changes nothing."""
    page = open_page(browser, base, (1440, 1000), errors, "#detail", "detail")
    a, b = page.evaluate("DATA.runsData.filter(r => r.coop && r.coop.with.length).map(r => [r.ts, r.coop.with[0].slug]).slice(0, 2)")
    page.evaluate("() => { window.__replies = []; window.loadPartnerCopy = () => new Promise(done => window.__replies.push(done)); }")
    page.evaluate("([ts, slug]) => openRunLink(ts, slug)", a)
    page.wait_for_function("window.__replies.length > 0")
    hold(page)
    page.evaluate("([ts, slug]) => { location.hash = `detail/${ts}/${slug}`; }", b)
    page.wait_for_function(f"detailSelectedTs === {b[0]}")
    page.evaluate("window.__replies.splice(0).forEach(done => done(null))")
    page.evaluate("() => new Promise(done => setTimeout(done, 50))")
    got = page.evaluate("[location.hash, detailView.who, window.__runs]")
    assert got == [f"#detail/{b[0]}/{b[1]}", b[1], []], got
    page.context.close()


def check_summary(browser, base, errors):
    """One tap on Runs filters the history for the filter bar at most once, and not before the frame."""
    page = open_page(browser, base, (1440, 1000), errors)
    page.evaluate("() => { window.__lists = 0; const real = detailListRuns; window.detailListRuns = () => { window.__lists++; return real(); }; }")
    hold(page)
    page.click("#tab-detail")
    assert page.evaluate("window.__lists") == 0, page.evaluate("window.__lists")
    release(page, "detail")
    assert page.evaluate("window.__lists") == 0, page.evaluate("window.__lists")   # the list's own runs are reused
    text = page.evaluate("document.querySelector('#shared-filter-summary .filter-summary-text').textContent")
    assert str(page.evaluate("detailListRuns().length")) in text.replace(",", ""), text
    page.context.close()


def check_scrolled(browser, base, errors):
    """Several screens down, the spinner is in view and the page does not move; focus stays on the row."""
    page = open_page(browser, base, (1440, 800), errors, "#detail", "detail")
    rows = page.eval_on_selector_all(".detail-run-item", "els => els.map(e => +e.dataset.ts)")
    page.evaluate("window.scrollTo(0, 2500)")
    assert page.evaluate("scrollY") > 1600, page.evaluate("scrollY")
    hold(page)
    # Enter is sent inside the evaluate, between the two readings of the scroll position.
    y, top, bottom, height, after = page.evaluate("""ts => { const row = document.querySelector(`.detail-run-item[data-ts='${ts}']`);
      row.focus({ preventScroll: true });
      const y = scrollY;
      row.dispatchEvent(new KeyboardEvent("keydown", { key: "Enter", bubbles: true, cancelable: true }));
      const r = document.querySelector('#detail-content > .loading-note i').getBoundingClientRect();
      return [y, r.top, r.bottom, innerHeight, scrollY]; }""", rows[1])
    assert 0 < top and bottom < height and after == y, (y, top, bottom, height, after)
    focused = "+document.activeElement.dataset.ts"
    assert page.evaluate(focused) == rows[1]
    release(page, "detail")
    assert page.evaluate(focused) == rows[1]
    page.context.close()


def in_view(page, section):
    """The section's spinner glyph is on screen; returns the scroll position."""
    top, bottom, height, y = page.evaluate("""s => { const r = document.querySelector(s + ' > .loading-note i').getBoundingClientRect();
      return [r.top, r.bottom, innerHeight, scrollY]; }""", section)
    assert 0 < top and bottom < height, (section, top, bottom, height, y)
    return y


def check_scrolled_first_visit(browser, base, errors):
    """First visit to Runs or Cards from far down Overview: the spinner is on screen and the page does not move."""
    for tab, section in (("detail", "#detail-content"), ("cards", "#page-cards")):
        page = open_page(browser, base, (1440, 800), errors)
        page.evaluate("""() => { window.__real = [gameDataFor, loadGameData];
          window.gameDataFor = () => ({ file: "held" });
          window.loadGameData = () => new Promise(done => { window.__data = () => done(null); }); }""")
        page.evaluate("window.scrollTo(0, 2500)")
        assert page.evaluate("scrollY") > 2000, page.evaluate("scrollY")
        hold(page)
        # Read in the tap's own evaluate. The band and filter bar above differ by tab; from here nothing may move.
        y = page.evaluate("t => { document.getElementById('tab-' + t).click(); return scrollY; }", tab)
        assert y > 2000, y
        assert in_view(page, f"#page-{tab}") == y
        if tab == "detail":
            page.evaluate(RELEASE)
            page.wait_for_function("!!window.__data")
            assert in_view(page, section) == y
            page.evaluate("() => { [window.gameDataFor, window.loadGameData] = window.__real; window.__data(); }")
            page.wait_for_selector("#page-detail[data-ready]", state="attached")
            assert page.evaluate("[...['page-detail', 'detail-content'].map(i => document.getElementById(i).style.minHeight)]") == ["", ""]
        page.context.close()


def check_shift_and_hidden(browser, base, errors):
    """A real tab open and run open shift nothing on screen; a background tab draws without a frame."""
    # From Relics: the Overview's band is taller than the other tabs', which is the tabs' own layout.
    page = open_page(browser, base, (1440, 1000), errors, "#relics", "relics")
    page.evaluate("""() => { window.__shifts = []; new PerformanceObserver(list => list.getEntries().forEach(e =>
      (e.sources || []).forEach(s => { const r = s.previousRect, c = s.currentRect;
        const on = q => q.width && q.height && q.bottom > 0 && q.top < innerHeight;
        if (on(r) && on(c)) window.__shifts.push([s.node?.id || s.node?.className || s.node?.nodeName, r.x, r.y, c.x, c.y, e.value]); })))
      .observe({ type: "layout-shift" }); }""")
    settle = "() => new Promise(done => requestAnimationFrame(() => requestAnimationFrame(() => setTimeout(done, 300))))"
    page.click("#tab-detail")
    page.wait_for_selector("#page-detail[data-ready]", state="attached")
    page.evaluate(settle)
    page.click(".detail-run-item:nth-child(2)")
    page.wait_for_selector("#page-detail[data-ready]", state="attached")
    page.evaluate(settle)
    shifts = page.evaluate("window.__shifts")
    assert not shifts, shifts

    page.evaluate("Object.defineProperty(document, 'hidden', { get: () => true, configurable: true })")
    hold(page)
    page.click("#tab-events")
    s = state(page, "events")
    assert s["draws"] == ["events"] and s["ready"] and not s["opening"], s   # drawn with every frame still held
    page.context.close()


def check_phone(browser, base, errors):
    page = open_page(browser, base, (390, 844), errors, "#detail", "detail", touch=True)
    rows = page.eval_on_selector_all(".detail-run-item", "els => els.map(e => +e.dataset.ts)")
    hold(page)
    page.locator(f".detail-run-item[data-ts='{rows[1]}']").tap()
    top, note, glyph = page.evaluate("""() => { const c = document.getElementById("detail-content"), n = c.querySelector(":scope > .loading-note");
      return [c.getBoundingClientRect().top, n.getBoundingClientRect().top, n.querySelector("i").offsetTop]; }""")
    assert -1 <= top < 200 and abs(note - top) <= 1 and 30 <= glyph <= 36, (top, note, glyph)
    release(page, "detail")
    head = page.evaluate("document.getElementById('detail-run-header').getBoundingClientRect().top")
    assert -1 <= head < 300, head
    page.context.close()


def main():
    proc, base = (None, os.environ["SMS_SITE"]) if os.environ.get("SMS_SITE") else start_server()
    errors = []
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch()
            checks = (check_tabs, check_history, check_runs, check_party, check_phone, check_note_partners,
                      check_note_self, check_note_throw, check_throw_later, check_stale_reply, check_summary,
                      check_scrolled, check_scrolled_first_visit, check_shift_and_hidden)
            for check in [c for c in checks if len(sys.argv) < 2 or c.__name__ in sys.argv[1:]]:
                check(browser, base, errors)
                print(f"ok {check.__name__}")
            browser.close()
    finally:
        stop_server(proc)
    assert not errors, errors
    print("PASS: tabs and runs open with one spinner and draw once, a frame later.")


if __name__ == "__main__":
    main()
