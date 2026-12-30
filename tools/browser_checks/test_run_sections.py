"""Check that a newly opened run shows its header first and its sections in page order, the floor charts last
(js/run-detail.js startRunQueue), and that a linked run's game data is asked for early (site/boot.js).

The queue is held at its animation frame, or a month file in the browser's request, so nothing depends on timing.

Run with infra/.venv/Scripts/python tools/browser_checks/test_run_sections.py
Starts its own preview server (dist/ from python build_site.py) unless SMS_SITE names one. Needs atkins'
local profile (SMS_LOCAL_USERS names the profiles folder in a worktree). Args name checks to run.
"""
import os
import re
import sys
from pathlib import Path

from playwright.sync_api import sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from preview_server import start_server, stop_server   # noqa: E402

SLUG = "atkins"
ORDER = ["deck-relics", "whatif", "timeline", "maps", "records", "help", "floor-charts"]
# Holds animation frames while __hold is set, and counts each section's draws.
HARNESS = """() => {
  if (!window.__held) {
    window.__held = [];
    const frame = window.requestAnimationFrame.bind(window);
    window.requestAnimationFrame = cb => window.__hold ? window.__held.push(cb) : frame(cb);
  }
  window.__calls = {}; window.__seq = [];
  for (const name of ["renderDetailDeckRelics", "renderDetailWhatIf", "renderDetailTimeline", "renderDetailMaps",
      "renderRunRecords", "renderRunHelp", "renderDetailHpChart"]) {
    const real = window[name];
    window[name] = (...args) => { window.__calls[name] = (window.__calls[name] || 0) + 1; window.__seq.push(name); return real(...args); };
  }
}"""
# The sections' renderers, in the order a run draws them.
SEQUENCE = ["renderDetailDeckRelics", "renderDetailWhatIf", "renderDetailTimeline", "renderDetailMaps",
            "renderRunRecords", "renderRunHelp", "renderDetailHpChart"]
PARTNER = re.compile(rf"/users/(?!{SLUG}[/.]|_)[^/]+/\d{{4}}-\d{{2}}\.json\.gz")
# One held frame, and the task it posts.
STEP = """() => new Promise(done => { window.__held.splice(0).forEach(cb => cb(performance.now())); setTimeout(done, 20); })"""
RELEASE = "() => { window.__hold = false; window.__held.splice(0).forEach(cb => cb(performance.now())); }"
STATE = """order => {
  const c = document.getElementById("detail-content");
  const el = id => document.getElementById("detail-" + id);
  const drawn = order.filter(id => id === "floor-charts" ? !el(id).hidden : el(id).innerHTML !== "");
  const notes = [...c.querySelectorAll(":scope > .loading-note")];
  return { drawn, header: !!el("run-header").firstElementChild && +getComputedStyle(el("run-header")).opacity > 0,
    notes: notes.length, noteLast: notes.length === 1 && c.lastElementChild === notes[0],
    ready: document.getElementById("page-detail").hasAttribute("data-ready"), shown: detailShownRun?.ts,
    bar: [...c.querySelectorAll(".detail-section-nav [data-section]")].filter(b => !b.hidden).map(b => b.textContent) };
}"""
# Whether a run's build is drawn with the data the page started with.
DEFAULT = "const isDefault = r => gameDataFor(r.build).file === DATA.gameBuilds.builds[DATA.gameBuilds.latest].catalog;"
SIZES = {"desktop": (1440, 1000), "phone": (390, 844)}


def open_page(browser, base, errors, size="desktop", url="#detail"):
    touch = size == "phone"
    context = browser.new_context(viewport=dict(zip(("width", "height"), SIZES[size])), has_touch=touch, is_mobile=touch)
    page = context.new_page()
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.goto(f"{base}/u/{SLUG}{url}")
    page.wait_for_selector("#page-detail[data-ready]", state="attached", timeout=60000)
    page.evaluate(HARNESS)
    return page


def rows(page):
    return page.eval_on_selector_all(".detail-run-item", "els => els.map(e => +e.dataset.ts)")


def pick(page, ts):
    page.evaluate("ts => document.querySelector(`.detail-run-item[data-ts='${ts}']`).click()", ts)


def state(page):
    return page.evaluate(STATE, ORDER)


def hold_and_pick(page, ts):
    page.evaluate("() => { window.__hold = true; window.__calls = {}; }")
    pick(page, ts)
    page.evaluate(STEP)   # openDraw's frame: the header, at once or when the run's game data is in
    page.wait_for_function("!document.getElementById('detail-content').classList.contains('is-opening')", polling=50)
    s = state(page)
    assert s["header"] and s["shown"] == ts and s["drawn"] == [] and s["noteLast"] and not s["ready"], s
    return s


def finish(page):
    for _ in range(20):
        if state(page)["ready"]:
            break
        page.evaluate(STEP)
    page.evaluate(RELEASE)
    s = state(page)
    assert s["ready"] and s["notes"] == 0, s
    return s


def check_order(browser, base, errors):
    for size in SIZES:
        page = open_page(browser, base, errors, size)
        ts = rows(page)
        page.evaluate("""() => { window.__shifts = [];
          new PerformanceObserver(list => { for (const e of list.getEntries()) {
            const moved = (e.sources || []).filter(s => s.node && s.currentRect.width && s.currentRect.height);
            if (moved.length) window.__shifts.push(moved.map(s => (s.node.id || s.node.className || s.node.nodeName) +
              ` ${s.previousRect.y}->${s.currentRect.y}`)); } }).observe({ type: "layout-shift" }); }""")
        for target in ts[1:6]:
            first = hold_and_pick(page, target)
            page.evaluate("() => { window.__seq = []; }")
            page.evaluate("() => { window.__shifts.length = 0; }")
            seen = [[]]
            for _ in range(20):
                page.evaluate(STEP)
                s = state(page)
                assert s["drawn"] == [i for i in ORDER if i in s["drawn"]], s
                # Every drawn set is the last one plus later sections (empty ones never show).
                assert s["drawn"][:len(seen[-1])] == seen[-1], (seen, s)
                assert s["ready"] == (s["notes"] == 0) and (s["ready"] or s["noteLast"]), s
                seen.append(s["drawn"])
                if s["ready"]:
                    break
            assert "floor-charts" in seen[-1] and "floor-charts" not in seen[-2], seen
            assert max(len(b) - len(a) for a, b in zip(seen, seen[1:])) == 1, seen
            assert page.evaluate("window.__seq") == SEQUENCE, page.evaluate("window.__seq")
            assert finish(page)["bar"] == first["bar"], (size, first["bar"], state(page)["bar"])
            page.evaluate("() => new Promise(done => setTimeout(done, 100))")
            assert page.evaluate("window.__shifts") == [], (size, page.evaluate("window.__shifts"))
        page.context.close()


def check_bar(browser, base, errors):
    """The Jump to buttons are right when the header is, for a run with the maps and one without."""
    page = open_page(browser, base, errors)
    with_maps, without = page.evaluate("""() => [DATA.runsData.filter(r => (r.maps || []).length).at(-1).ts,
      DATA.runsData.find(r => !(r.maps || []).length).ts]""")
    for ts in (without, with_maps, without):
        page.evaluate("() => { window.__hold = true; }")
        page.evaluate("ts => openRunLink(ts)", ts)
        page.evaluate(STEP)
        page.wait_for_function("ts => detailShownRun?.ts === ts && "
                               "!document.getElementById('detail-content').classList.contains('is-opening')", arg=ts, polling=50)
        first = state(page)["bar"]
        assert finish(page)["bar"] == first and ("Act maps" in first) == (ts == with_maps), (ts, first, state(page)["bar"])
    page.context.close()


def check_taps(browser, base, errors):
    page = open_page(browser, base, errors)
    ts = rows(page)
    page.evaluate("() => { window.__hold = true; window.__calls = {}; window.__seq = []; }")
    for target in ts[1:4]:
        pick(page, target)
    s = finish(page)
    assert s["shown"] == ts[3], s
    assert page.evaluate("window.__seq") == SEQUENCE, page.evaluate("window.__seq")
    # And a tap while the sections of another are still coming.
    hold_and_pick(page, ts[1])
    page.evaluate(STEP)
    hold_and_pick(page, ts[2])
    assert finish(page)["shown"] == ts[2]
    assert page.evaluate("window.__calls.renderDetailHpChart") == 1
    page.context.close()


def check_leave(browser, base, errors):
    page = open_page(browser, base, errors)
    ts = rows(page)
    hold_and_pick(page, ts[1])
    page.evaluate(STEP)
    drawn = state(page)["drawn"]
    page.click("#tab-cards")
    for _ in range(10):
        page.evaluate(STEP)
    s = state(page)
    assert s["drawn"] == drawn and not s["ready"] and s["notes"] == 0, s
    assert page.evaluate("pageDirty.detail")
    page.click("#tab-detail")
    s = finish(page)
    assert s["shown"] == ts[1] and "floor-charts" in s["drawn"], s

    # Back (to the tab before) and forward again mid-queue: the entries the tab clicks above made.
    move = "way => new Promise(done => { addEventListener('hashchange', () => done(), { once: true }); history[way](); })"
    hold_and_pick(page, ts[2])
    page.evaluate(STEP)
    drawn = state(page)["drawn"]
    page.evaluate(move, "back")
    assert page.evaluate("currentPage") == "cards"
    for _ in range(10):
        page.evaluate(STEP)
    s = state(page)
    assert s["drawn"] == drawn and not s["ready"] and s["notes"] == 0, s
    page.evaluate(move, "forward")
    s = finish(page)
    assert s["shown"] == ts[2] and "floor-charts" in s["drawn"], (s, ts)

    # The address changed to another run mid-queue.
    hold_and_pick(page, ts[1])
    page.evaluate("ts => { location.hash = 'detail/' + ts; }", ts[3])
    page.evaluate("() => new Promise(done => setTimeout(done, 20))")
    s = finish(page)
    assert s["shown"] == ts[3] and "floor-charts" in s["drawn"], (s, ts)
    page.context.close()


def check_reopen(browser, base, errors):
    """A dirty Runs tab opened again is drawn like a new run, keeping the player view, and ends the same."""
    page = open_page(browser, base, errors)
    solo = rows(page)[1]
    party = page.evaluate("DATA.runsData.find(r => r.coop && r.coop.with.length).ts")
    # Every map drawn first: which are otherwise depends on whether the observer has fired yet.
    grab = ("() => { document.querySelectorAll('#detail-maps .act-map').forEach(card => drawActMap(card));"
            " return document.getElementById('detail-content').outerHTML.replace(' rh-new', ''); }")
    for ts, view in ((solo, ""), (party, "all")):
        page.evaluate("([ts, view]) => openRunLink(ts, view)", [ts, view])
        page.wait_for_function("ts => detailDrawnTs === ts && "
                               "document.getElementById('page-detail').hasAttribute('data-ready')", arg=ts)
        fresh = page.evaluate(grab)
        page.click("#tab-cards")
        page.wait_for_selector("#page-cards[data-ready]", state="attached")
        page.evaluate("() => { pageDirty.detail = true; window.__hold = true; window.__calls = {}; }")
        page.click("#tab-detail")
        page.evaluate(STEP)
        page.wait_for_function("!document.getElementById('detail-content').classList.contains('is-opening')", polling=50)
        s = state(page)
        assert s["header"] and s["shown"] == ts and s["drawn"] == [] and s["noteLast"] and not s["ready"], s
        finish(page)
        calls = page.evaluate("window.__calls")
        assert set(calls.values()) == {1}, calls
        assert page.evaluate(grab) == fresh, (ts, view)
        assert not view or page.evaluate("detailView.who") == view
    page.context.close()


def check_jump(browser, base, errors):
    for size in SIZES:
        page = open_page(browser, base, errors, size)
        ts = rows(page)
        # A section in the middle: it and those above, no further.
        hold_and_pick(page, ts[1])
        page.evaluate("document.querySelector('.detail-section-nav [data-section=detail-timeline]').click()")
        s = state(page)
        assert "timeline" in s["drawn"] and "floor-charts" not in s["drawn"] and s["noteLast"], s
        page.evaluate("document.querySelector('.detail-section-nav [data-section=detail-floor-charts]').click()")
        s = state(page)
        assert "floor-charts" in s["drawn"] and s["ready"] and s["notes"] == 0, s
        top = page.evaluate("document.getElementById('detail-floor-charts').getBoundingClientRect().top")
        assert 0 <= top < 400, top
        page.evaluate(RELEASE)
        mapped = page.evaluate("ts => ts.find(t => (DATA.runsData.find(r => r.ts === t)?.maps || []).length)", ts[2:])
        assert mapped, "no run with maps to print"
        hold_and_pick(page, mapped)
        page.evaluate("dispatchEvent(new Event('beforeprint'))")
        assert "floor-charts" in state(page)["drawn"] and state(page)["ready"]
        # Printed without scrolling: every map has its picture.
        pictures = page.evaluate("[...document.querySelectorAll('#detail-maps .act-map-body > svg')]"
                                 ".map(svg => svg.childElementCount)")
        assert pictures and all(pictures), pictures
        page.evaluate(RELEASE)
        page.context.close()


def check_breakpoint(browser, base, errors):
    page = open_page(browser, base, errors)
    ts = rows(page)
    hold_and_pick(page, ts[1])
    page.set_viewport_size({"width": 390, "height": 844})
    page.wait_for_function("isPhone()")
    page.evaluate("() => new Promise(done => setTimeout(done, 100))")
    assert not page.evaluate("window.__calls.renderDetailHpChart") and "floor-charts" not in state(page)["drawn"]
    finish(page)
    assert page.evaluate("window.__calls.renderDetailHpChart") == 1
    page.set_viewport_size({"width": 1440, "height": 1000})
    page.wait_for_function("window.__calls.renderDetailHpChart === 2")
    page.context.close()


def check_hidden(browser, base, errors):
    page = open_page(browser, base, errors)
    ts = rows(page)
    hidden = "value => Object.defineProperty(document, 'hidden', { configurable: true, get: () => value })"
    # Hidden mid-queue: it goes on with the frames held.
    hold_and_pick(page, ts[1])
    page.evaluate(hidden, True)
    page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
    page.wait_for_selector("#page-detail[data-ready]", state="attached")
    assert "floor-charts" in state(page)["drawn"]
    # Hidden from the start.
    page.evaluate("() => { window.__hold = true; }")
    pick(page, ts[2])
    page.wait_for_selector("#page-detail[data-ready]", state="attached")
    assert state(page)["shown"] == ts[2] and "floor-charts" in state(page)["drawn"]
    page.evaluate(RELEASE)
    page.context.close()


def check_throw(browser, base, errors):
    page = open_page(browser, base, errors)
    ts = rows(page)
    seen = len(errors)
    page.evaluate("() => { window.__maps = renderDetailMaps; window.renderDetailMaps = () => { throw new Error('on purpose'); }; }")
    hold_and_pick(page, ts[1])
    for _ in range(6):
        page.evaluate(STEP)
    s = state(page)
    assert s["ready"] and s["notes"] == 0 and s["header"] and "timeline" in s["drawn"], s
    assert "maps" not in s["drawn"] and "floor-charts" not in s["drawn"], s
    assert len(errors) == seen + 1 and "on purpose" in errors[-1], errors[seen:]
    del errors[seen:]
    page.evaluate("() => { window.renderDetailMaps = window.__maps; window.__hold = false; }")
    pick(page, ts[2])
    page.wait_for_selector("#page-detail[data-ready]", state="attached")
    assert "floor-charts" in finish(page)["drawn"]
    page.context.close()


def check_chart_throw(browser, base, errors):
    """A throwing chart: the floor charts go again, and no button leads to what was not drawn."""
    page = open_page(browser, base, errors)
    ts = rows(page)
    seen = len(errors)
    page.evaluate("() => { window.renderDetailDeckChart = () => { throw new Error('on purpose'); }; }")
    hold_and_pick(page, ts[1])
    for _ in range(8):
        page.evaluate(STEP)
    s = state(page)
    assert s["ready"] and s["notes"] == 0 and "floor-charts" not in s["drawn"], s
    assert "Floor charts" not in s["bar"] and "Timeline" in s["bar"], s
    assert len(errors) == seen + 1 and "on purpose" in errors[-1], errors[seen:]
    del errors[seen:]
    # And an earlier one: nothing below it has a button.
    page.evaluate("() => { window.renderDetailTimeline = () => { throw new Error('on purpose'); }; }")
    hold_and_pick(page, ts[2])
    for _ in range(8):
        page.evaluate(STEP)
    bar = state(page)["bar"]
    assert not {"Timeline", "Act maps", "Run records", "Suggestions", "Floor charts"} & set(bar), bar
    del errors[seen:]
    page.context.close()


def check_away(browser, base, errors):
    """A partner reply that lands after the reader left draws nothing; back again, What if is a fresh page's."""
    what_if = "() => document.getElementById('detail-whatif').innerHTML"
    listing = open_page(browser, base, errors)
    ts = listing.evaluate(f"() => {{ {DEFAULT} return DATA.runsData.find(r => r.coop && r.coop.with.length && "
                          "!isDefault(r))?.ts; }")
    listing.context.close()
    assert ts, "no party run on an older build"

    def load(held):
        context = browser.new_context(viewport={"width": 1440, "height": 1000})
        page = context.new_page()
        page.on("pageerror", lambda e: errors.append(str(e)))
        if held is not None:
            page.route(PARTNER, lambda route: held.append(route))
        page.goto(f"{base}/u/{SLUG}#detail/{ts}/all")
        return context, page

    context, page = load(None)
    page.wait_for_selector("#page-detail[data-ready]", state="attached", timeout=60000)
    fresh = page.evaluate(what_if)
    context.close()
    held = []
    context, page = load(held)
    for _ in range(300):
        if held and page.evaluate("!!window.showPage"):
            break
        page.wait_for_timeout(100)
    assert held, "no partner file was held"
    page.click("#tab-cards")
    page.wait_for_selector("#page-cards[data-ready]", state="attached")
    page.evaluate(HARNESS)
    page.evaluate("""() => { window.__computed = 0; const real = window.whatIfBranches;
      window.whatIfBranches = run => { window.__computed++; return real(run); }; }""")
    page.route(PARTNER, lambda route: route.continue_())
    while held:
        held.pop().continue_()
    page.wait_for_load_state("networkidle")
    page.wait_for_timeout(500)
    # What if is worked out once per run: nothing may work it out with the other tabs' data.
    assert page.evaluate("!window.__seq.length && !window.__computed && pageDirty.detail"), page.evaluate("window.__computed")
    page.click("#tab-detail")
    page.wait_for_selector("#page-detail[data-ready]", state="attached", timeout=60000)
    assert page.evaluate(what_if) == fresh
    context.close()


def check_default(browser, base, errors):
    """The page's own catalog stands in for a build's only when it says it is that build's."""
    listing = open_page(browser, base, errors)
    ts = listing.evaluate("DATA.runsData.find(r => gameDataFor(r.build).build === DATA.gameBuilds.latest).ts")
    listing.context.close()
    for stamp, expected in ((None, 0), ("v0.0.1", 1), ("", 1)):
        context = browser.new_context(viewport={"width": 1440, "height": 1000})
        page = context.new_page()
        page.on("pageerror", lambda e: errors.append(str(e)))
        asked = []
        page.on("request", lambda r: asked.append(r.url) if re.search(r"/catalog-v", r.url) else None)
        if stamp is not None:
            def rewrite(route):
                response = route.fetch()
                body = response.json()
                body.pop("gameBuild", None)
                if stamp:
                    body["gameBuild"] = stamp
                route.fulfill(response=response, json=body)
            page.route(re.compile(r"/catalog(\.[0-9a-f]+)?\.json"), rewrite)
        page.goto(f"{base}/u/{SLUG}#detail/{ts}")
        page.wait_for_selector("#page-detail[data-ready]", state="attached", timeout=60000)
        assert len(asked) == expected, (stamp, asked)
        context.close()


def check_head_start(browser, base, errors):
    """An index naming a latest build it does not list: the early request is skipped, the months still load."""
    listing = open_page(browser, base, errors)
    ts = listing.evaluate("DATA.runsData.find(r => DATA.gameBuilds.builds[r.build]).ts")
    listing.context.close()
    context = browser.new_context(viewport={"width": 1440, "height": 1000})
    page = context.new_page()
    page.on("pageerror", lambda e: errors.append(str(e)))

    def rewrite(route):
        response = route.fetch()
        route.fulfill(response=response, json={**response.json(), "latest": "v9.9.9"})
    page.route(re.compile(r"/builds(\.[0-9a-f]+)?\.json"), rewrite)
    page.goto(f"{base}/u/{SLUG}#detail/{ts}")
    page.wait_for_selector("#detail-run-header > *", state="attached", timeout=30000)
    context.close()


def check_portrait(browser, base, errors):
    """The header's portrait is asked for before the header is drawn (a tap, a dirty tab, a link), once."""
    listing = open_page(browser, base, errors)
    # One run per character, none in the newest month, and none of the character the Runs tab opens on.
    found = listing.evaluate("""() => { const month = ts => new Date(ts * 1000).toISOString().slice(0, 7);
      const newest = DATA.runsData.map(r => month(r.ts)).sort().at(-1), runs = {};
      for (const r of DATA.runsData) if (month(r.ts) !== newest && r.char !== detailShownRun.char &&
          DATA.charIcons[r.char]?.select) runs[r.char] = [r.ts, DATA.charIcons[r.char].select];
      return { newest, runs: Object.values(runs) }; }""")
    listing.context.close()
    assert len(found["runs"]) >= 2, found

    def watch(page, src):
        pattern = re.compile(re.escape(src.split("/")[-1]) + "$")
        asked, held = [], []
        page.on("request", lambda r: asked.append(r.url) if pattern.search(r.url) else None)
        page.route(pattern, lambda route: held.append(route))
        return pattern, asked, held

    def let_image_go(page, pattern, held):
        page.route(pattern, lambda route: route.continue_())
        while held:
            held.pop().continue_()

    for way, (ts, src) in zip(("tap", "tab"), found["runs"]):
        page = open_page(browser, base, errors)
        if way == "tab":
            page.click("#tab-cards")
            page.wait_for_selector("#page-cards[data-ready]", state="attached")
        pattern, asked, held = watch(page, src)
        page.evaluate("() => { window.__hold = true; }")
        with page.expect_request(pattern, timeout=5000):
            if way == "tap":
                page.evaluate("ts => { detailSelectedTs = ts; openRun(DATA.runsData.find(r => r.ts === ts)); }", ts)
            else:
                page.evaluate("ts => { detailSelectedTs = ts; pageDirty.detail = true; showPage('detail'); }", ts)
        assert page.evaluate("detailShownRun.ts") != ts, way
        let_image_go(page, pattern, held)
        finish(page)
        assert len(asked) == 1, (way, asked)
        page.context.close()

    ts, src = found["runs"][0]
    context = browser.new_context(viewport={"width": 1440, "height": 1000})
    page = context.new_page()
    page.on("pageerror", lambda e: errors.append(str(e)))
    pattern, asked, held = watch(page, src)
    month, months = re.compile(rf"/users/{SLUG}/{found['newest']}\.json\.gz"), []
    page.route(month, lambda route: months.append(route))
    with page.expect_request(pattern, timeout=20000):
        page.goto(f"{base}/u/{SLUG}#detail/{ts}")
    assert not page.evaluate("!!window.DATA"), "the newest month was not held"
    let_image_go(page, pattern, held)
    page.route(month, lambda route: route.continue_())
    while months:
        months.pop().continue_()
    page.wait_for_selector("#page-detail[data-ready]", state="attached", timeout=60000)
    assert len(asked) == 1, asked
    context.close()


def check_party(browser, base, errors):
    page = open_page(browser, base, errors)
    ts = page.evaluate("DATA.runsData.find(r => r.coop && r.coop.with.length).ts")
    page.evaluate("ts => openRunLink(ts, 'self')", ts)
    page.wait_for_selector("#page-detail[data-ready] #detail-party-toggle button", state="attached")
    button = page.locator("#detail-party-toggle button[aria-pressed='false']").first
    button.scroll_into_view_if_needed()
    page.evaluate("""() => { window.__hold = true; window.__calls = {}; window.__blank = 0;
      new MutationObserver(() => { if (document.getElementById("detail-floor-charts").hidden) window.__blank++; })
        .observe(document.getElementById("detail-floor-charts"), { attributes: true }); }""")
    before = page.evaluate("[scrollY, document.getElementById('detail-party-toggle').getBoundingClientRect().top]")
    button.click()
    page.wait_for_selector("#page-detail[data-ready]", state="attached")
    after = page.evaluate("[scrollY, document.getElementById('detail-party-toggle').getBoundingClientRect().top]")
    s = state(page)
    assert "floor-charts" in s["drawn"] and s["notes"] == 0 and page.evaluate("window.__blank") == 0, s
    assert page.evaluate("window.__calls.renderDetailHpChart") == 1
    assert abs(after[1] - before[1]) <= 1, (before, after)
    page.evaluate(RELEASE)
    page.context.close()


def check_first_load(browser, base, errors):
    """A run link: the header is drawn with the app, the first-load note goes and the section spinner takes over."""
    listing = open_page(browser, base, errors)
    ts = listing.evaluate(f"() => {{ {DEFAULT} return DATA.runsData.find(r => isDefault(r)).ts; }}")
    listing.context.close()
    context = browser.new_context(viewport={"width": 1440, "height": 1000})
    page = context.new_page()
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.add_init_script("""window.__held = []; window.__hold = true;
      const frame = window.requestAnimationFrame.bind(window);
      window.requestAnimationFrame = cb => window.__hold ? window.__held.push(cb) : frame(cb);""")
    page.goto(f"{base}/u/{SLUG}#detail/{ts}")
    page.wait_for_selector("#detail-run-header > *", state="attached", timeout=60000)
    page.wait_for_selector("#profile-loading-note", state="detached")
    s = state(page)
    assert s["header"] and s["shown"] == ts and s["drawn"] == [] and s["noteLast"] and not s["ready"], s
    finish(page)
    context.close()


def check_catalog(browser, base, errors):
    listing = open_page(browser, base, errors)
    # A run on a build of its own, outside the newest month, and one on the default build.
    found = listing.evaluate("""() => { """ + DEFAULT + """ const month = ts => new Date(ts * 1000).toISOString().slice(0, 7);
      const newest = DATA.runsData.map(r => month(r.ts)).sort().at(-1);
      const own = DATA.runsData.find(r => month(r.ts) !== newest && !isDefault(r));
      const latest = DATA.runsData.find(r => isDefault(r));
      return own && latest && { newest, ts: own.ts, file: gameDataFor(own.build).file, latest: latest.ts }; }""")
    listing.context.close()
    assert found, "no run for the catalog check"
    for ts, expected, file in ((found["ts"], 1, found["file"]), (found["latest"], 0, None)):
        context = browser.new_context(viewport={"width": 1440, "height": 1000})
        page = context.new_page()
        page.on("pageerror", lambda e: errors.append(str(e)))
        asked, held = [], []
        page.on("request", lambda r: asked.append(r.url) if re.search(r"/catalog-v", r.url) else None)
        month = re.compile(rf"/users/{SLUG}/{found['newest']}\.json\.gz")
        if file:
            page.route(month, lambda route: held.append(route))
        with_file = (lambda r: r.url.endswith("/" + file)) if file else None
        if file:
            with page.expect_request(with_file, timeout=30000):
                page.goto(f"{base}/u/{SLUG}#detail/{ts}")
            assert held and not page.evaluate("!!window.DATA"), "the newest month was not held"
            page.route(month, lambda route: route.continue_())
            while held:
                held.pop().continue_()
        else:
            page.goto(f"{base}/u/{SLUG}#detail/{ts}")
        page.wait_for_selector("#page-detail[data-ready]", state="attached", timeout=60000)
        assert page.evaluate("detailShownRun.ts") == ts
        assert len(asked) == expected, (ts, asked)
        context.close()


def main():
    proc, base = (None, os.environ["SMS_SITE"]) if os.environ.get("SMS_SITE") else start_server()
    errors = []
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch()
            checks = (check_order, check_bar, check_taps, check_leave, check_reopen, check_jump, check_breakpoint, check_hidden, check_throw,
                      check_chart_throw, check_away, check_default, check_head_start,
                      check_portrait,
                      check_party, check_first_load, check_catalog)
            for check in [c for c in checks if len(sys.argv) < 2 or c.__name__ in sys.argv[1:]]:
                check(browser, base, errors)
                print(f"ok {check.__name__}", flush=True)
            browser.close()
    finally:
        stop_server(proc)
    assert not errors, errors
    print("PASS: a run's header comes first, its sections follow in order.")


if __name__ == "__main__":
    main()
