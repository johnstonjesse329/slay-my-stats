"""Links within the site open in the same tab, and Back returns to the scroll spot.

On a desktop (Chromium) and an iPhone (WebKit): a player, an OP run tile and "See all OP runs" open in the same
tab from the Players page, the OP runs page and the home page; Ctrl/Cmd and middle click still open a new tab;
no rendered link to this site asks for one. Back returns to the scroll spot when the list shown is the same one
as when the visitor left, and starts at the top when it isn't (a dropped search, sort, page or switch). The filters
an address keeps (/players ?sort ?page, /op-runs ?player ?char ?mode ?players) apply when it is opened.

Starts its own preview of the built dist/ (run build_site.py first):

    SMS_LOCAL_USERS=<local_data/users> python tools/browser_checks/test_players_same_tab.py [case ...]
"""
import gzip
import json
import os
import sys
from pathlib import Path

from playwright.sync_api import sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from preview_server import start_server, stop_server   # noqa: E402

SLUG = "splitswigs"
TIMEOUT = 30000
# What each page shows once every list on it is drawn.
READY = {
    "/players": ["#players-roster .roster-card"],
    "/op-runs": ["#op-runs .opb-tile"],
    "/": [".showcase-op .opb-tile", ".showcase-wins tbody tr", ".recent-uploads li", "#player-head.band-hero"],
    "/u/": [".detail-run-item.active, #asc-tracker-cards .asc-card"],
}
NEW_TAB_LINKS = """() => [...document.querySelectorAll('a[href][target]')]
  .filter(a => a.target !== '_self' && new URL(a.href, location.href).origin === location.origin)
  .map(a => a.getAttribute('href'))"""
SHOWN = """() => [...document.querySelectorAll('#main-content a[href^="/u/"], #main-content .opb-tile')]
  .map(n => n.getAttribute('href') || n.dataset.slug + '/' + n.dataset.ts).join(' ')"""
FRAMES = "() => new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)))"


class Device:
    def __init__(self, name, browser, base, phone, options):
        self.name, self.base, self.phone = name, base, phone
        self.context = browser.new_context(**options)
        self.context.set_default_timeout(TIMEOUT)
        self.opened, self.errors = [], []
        self.page = self.context.new_page()
        # WebKit reports a data download cut off by leaving the page as a page error; that one is expected here.
        self.page.on("pageerror", lambda e: "due to access control checks" in str(e) or self.errors.append(str(e)))
        self.context.on("page", lambda p: self.opened.append(p))

    def ready(self, path):
        for selector in READY["/u/" if path.startswith("/u/") else path.split("?")[0]]:
            self.page.wait_for_selector(selector, state="attached")
        self.page.wait_for_load_state("networkidle")
        self.page.evaluate(FRAMES)

    def go(self, path):
        self.page.goto(self.base + path)
        self.ready(path)

    def press(self, selector):
        target = self.page.locator(selector).first
        target.tap() if self.phone else target.click()


def same_tab(d, path, selector, url_part, act=None):
    d.go(path)
    before = len(d.opened)
    act() if act else d.press(selector)
    d.page.wait_for_url(lambda u: url_part in u, timeout=5000)
    d.page.evaluate(FRAMES)
    assert len(d.opened) == before, f"{d.name} {path} {selector}: a new tab opened"


def new_tab(d, path, selector, **how):
    d.go(path)
    url = d.page.url
    with d.context.expect_page(timeout=5000) as info:
        d.page.locator(selector).first.click(**how)
    info.value.close()
    assert d.page.url == url, f"{d.name} {path} {selector} {how}: the page itself moved to {d.page.url}"


def links(d):
    for path, selector, part in (
            ("/players", ".rs-cardlink", "/u/"),
            ("/players", "a.rs-op", "/op-runs?player="),
            ("/op-runs", ".opb-tile .opb-date", "#detail/"),
            ("/op-runs", ".opb-player", "/u/"),
            ("/", ".showcase-op .opb-tile .opb-date", "#detail/"),
            ("/", ".showcase-op .opb-player", "/u/"),
            ("/", ".showcase-op-all", "/op-runs"),
            ("/", ".showcase-wins tbody a.site-row-name", "#detail/"),
            ("/", ".recent-uploads li a", "/u/")):
        same_tab(d, path, selector, part)
    for path in ("/op-runs", "/"):
        for key in ("Enter", "Space"):
            same_tab(d, path, f".opb-tile + {key}", "#detail/",
                     act=lambda: d.page.locator(".opb-tile").first.press(key))
    if d.phone:
        return
    for path, selector in (("/players", ".rs-cardlink"), ("/players", "a.rs-op"), ("/op-runs", ".opb-tile .opb-date"),
                           ("/op-runs", ".opb-player"), ("/", ".showcase-op .opb-tile .opb-date"),
                           ("/", ".showcase-op-all")):
        new_tab(d, path, selector, modifiers=["ControlOrMeta"])
        new_tab(d, path, selector, button="middle")
    d.go("/op-runs")
    with d.context.expect_page(timeout=5000) as info:
        d.page.locator(".opb-tile").first.press("ControlOrMeta+Enter")
    info.value.close()


def no_new_tab_links(d):
    for path in ("/", "/players", "/op-runs", f"/u/{SLUG}"):
        d.go(path)
        bad = d.page.evaluate(NEW_TAB_LINKS)
        assert not bad, f"{d.name} {path}: in-site links ask for a new tab: {bad[:5]}"


def leave_and_back(d, path, prepare=None, y=700, link='a[href^="/u/"]'):
    """Open the page, prepare it, scroll, open a player, go Back. Returns (left, back): what was on screen each time."""
    d.go(path)
    if prepare:
        prepare()
    d.page.evaluate("y => scrollTo(0, y)", y)
    d.page.evaluate(FRAMES)
    state = lambda: d.page.evaluate("""shown => ({y: scrollY, shown: eval(shown)(), url: location.pathname + location.search,
        search: document.querySelector('#main-content input[type=search]')?.value || ''})""", SHOWN)
    left = state()
    assert left["y"] > 100, f"{d.name} {path}: nothing to scroll ({left['y']})"
    # A DOM click: a real one could scroll the link into view first and move the spot being tested.
    d.page.evaluate("""link => [...document.querySelectorAll('#main-content ' + link)]
        .find(a => a.getClientRects().length).click()""", link)
    target = "/op-runs" if "op" in link else "/u/"
    d.page.wait_for_url(lambda u: target in u, timeout=5000)
    d.ready(target)
    d.page.go_back()
    d.ready(path.split("?")[0])
    return left, state


def expect_same_spot(d, path, prepare=None, **how):
    left, state = leave_and_back(d, path, prepare, **how)
    try:
        d.page.wait_for_function("y => Math.abs(scrollY - y) <= 2", arg=left["y"], timeout=5000)
    except Exception:
        pass
    back = state()
    assert back["shown"] == left["shown"] and back["url"] == left["url"], f"{d.name} {path}: another list after Back"
    assert abs(back["y"] - left["y"]) <= 2, f"{d.name} {path}: left at {left['y']}, Back shows {back['y']}"
    print(f"   {d.name} {left['url']}: left at {left['y']}, Back at {back['y']}", flush=True)


def expect_top(d, path, prepare):
    left, state = leave_and_back(d, path, prepare)
    back = state()
    assert back["shown"] != left["shown"], f"{d.name} {path}: the list is the same, this case tests nothing"
    assert back["y"] == 0, f"{d.name} {path}: another list, but Back shows {back['y']} (left at {left['y']})"
    assert back["search"] == "", f"{d.name} {path}: the search came back as {back['search']!r}"
    print(f"   {d.name} {left['url']}: left at {left['y']}, another list, Back at {back['y']}", flush=True)


def sort_players(d):
    select = d.page.locator(".roster-sortsel")
    if select.is_visible():
        select.select_option("a10")
    else:
        d.page.locator(".roster-sortseg button").filter(has_text="A10 wins").click()
    d.page.wait_for_function("() => location.search.includes('sort=a10')")


def back_players(d):
    expect_same_spot(d, "/players")
    expect_same_spot(d, "/players", link="a.rs-op")
    expect_same_spot(d, "/players", lambda: sort_players(d))

    def page_two():
        sort_players(d)
        d.press(".list-pager button:has-text('Next')")
        d.page.wait_for_function("() => location.search.includes('page=2')")
    expect_same_spot(d, "/players", page_two)

    def search():
        d.page.fill("#players-roster input[type=search]", "a")
        d.page.wait_for_function("() => !document.querySelector('.list-pager [data-goto-page]') "
                                 "|| document.querySelector('.opb-range').textContent.split(' of ')[1] !== '81'")
    expect_top(d, "/players", search)
    # The bar's own link is a fresh visit: top, whatever this tab's history holds.
    d.page.evaluate("() => document.querySelector(\"a.site-link[href='/players']\").click()")
    d.page.wait_for_load_state("load")
    d.ready("/players")
    assert d.page.evaluate("scrollY") == 0, f"{d.name}: a nav bar click did not start at the top"


def back_op_runs(d):
    expect_same_spot(d, "/op-runs")
    expect_same_spot(d, "/op-runs?char=ironclad")   # a choice the address already keeps
    expect_top(d, "/op-runs", lambda: d.page.locator("#op-runs select.roster-sort").last.select_option("oldest"))


def back_home(d):
    expect_same_spot(d, "/")
    # To a page that rewrites its own address as it loads: WebKit drops the left entry's history.state then.
    expect_same_spot(d, "/", link=".showcase-op-all")

    def switch():
        before = d.page.evaluate(SHOWN)
        d.page.locator(".showcase-tabs [role=tab]").nth(1).evaluate("b => b.click()")
        d.page.wait_for_function("([f, before]) => eval(f)() !== before", arg=[SHOWN, before])
    expect_top(d, "/", switch)


def local_file(name):
    users = Path(os.environ.get("SMS_LOCAL_USERS") or Path(__file__).resolve().parents[2] / "local_data" / "users")
    return json.load(gzip.open(users / name))


def url_filters(d):
    runs = local_file("_op-runs.json.gz")["runs"]
    mode_of = lambda r: r.get("mode") or "standard"
    usual = [r for r in runs if mode_of(r) in ("standard", "dread")]
    other = next(m for m in ("daily", "blitz", "custom") if any(mode_of(r) == m for r in runs))
    player, char = usual[0]["slug"], usual[0]["char"]
    for query, wanted in (
            (f"player={player}", [r for r in usual if r["slug"] == player]),
            (f"char={char.lower()}", [r for r in usual if r["char"] == char]),
            (f"mode={other}", [r for r in runs if mode_of(r) == other]),
            ("players=multi", [r for r in usual if r.get("mp")]),
            ("players=solo", [r for r in usual if not r.get("mp")])):
        d.go(f"/op-runs?{query}")
        shown = d.page.evaluate("() => [...document.querySelectorAll('#op-runs .opb-tile')]"
                                ".map(n => n.dataset.slug + '/' + n.dataset.ts)")
        keys = {f"{r['slug']}/{r['ts']}" for r in wanted}
        assert shown and set(shown) <= keys, f"{d.name} /op-runs?{query}: not applied ({len(set(shown) - keys)} others)"
        assert query in d.page.url, f"{d.name} /op-runs?{query}: the address became {d.page.url}"

    players = local_file("_index.json.gz")["players"]
    by = {"recent": lambda p: (p.get("last") or 0,),
          "a10": lambda p: (p.get("a10") or 0, p.get("dread") or 0, p.get("last") or 0)}
    for query, sort, page in (("sort=a10", "a10", 1), ("page=2", "recent", 2), ("sort=a10&page=2", "a10", 2)):
        d.go(f"/players?{query}")
        shown = d.page.evaluate("() => [...document.querySelectorAll('#players-roster .rs-cardlink')]"
                                ".map(a => a.getAttribute('href').slice(3))")
        ordered = [p["slug"] for p in sorted(players, key=by[sort], reverse=True)]
        assert shown == ordered[(page - 1) * 25:page * 25], f"{d.name} /players?{query}: not applied: {shown[:3]}"
        assert d.page.locator(".roster-sortsel").input_value() == sort, f"{d.name} /players?{query}: sort control"


CASES = (links, no_new_tab_links, url_filters, back_players, back_op_runs, back_home)


def main():
    wanted = sys.argv[1:]
    proc, base = start_server()
    failed = []
    try:
        with sync_playwright() as pw:
            for engine, name, phone in ((pw.chromium, "desktop-chromium", False), (pw.webkit, "iphone-webkit", True)):
                browser = engine.launch()
                options = dict(pw.devices["iPhone 13"]) if phone else {"viewport": {"width": 1280, "height": 800}}
                for case in CASES:
                    if wanted and case.__name__ not in wanted:
                        continue
                    device = Device(name, browser, base, phone, options)
                    try:
                        case(device)
                        assert not device.errors, device.errors
                        print("ok:", name, case.__name__, flush=True)
                    except Exception as exc:
                        failed.append(case.__name__)
                        print("FAIL:", name, case.__name__, " | ".join(str(exc).split("\n")[:4])[:400], flush=True)
                    device.context.close()
                browser.close()
    finally:
        stop_server(proc)
    print("FAILED:" if failed else "ok", ", ".join(sorted(set(failed))))
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
