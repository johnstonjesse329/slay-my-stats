"""
Browser check for the page speed reports (site/speed.js): what /perf.txt is asked for. Local only: it starts its
own preview server and never touches a live site.

    python tools/check_speed_reports.py [--browser chromium|webkit] [--profile SLUG] [-v]     # about a minute

Needs dist/ (python build_site.py), Playwright (infra/.venv) and a local profile with a solo run, a run of an
older game build and a run made with mods (local_data/users, $SMS_LOCAL_USERS, or the main checkout's).

It proves: a run opened by link is timed, and a slow month file and a slow build catalog are in that time (the
catalog is not in dl); a page left before it was drawn says so; switching runs and tabs is timed once and a filter
is not; a second tab tapped soon after a first is timed from its own tap; a slow tap names its control and is not lengthened by a later hover or tap; a switch keeps the wait of a
busy page; a catalog that arrives after the Runs tab was left is not put on the other tabs; a pop-up that shuts by itself is counted, and one that stays or that the page closes on purpose is not; a script
error sends its file and line and never its message; no report names the player or a run; an automated browser
sends nothing; and speed.js does not slow a page down. A late party copy is the party wait of both multiplayer
views; a run sorted while it draws sends no section figures; a page opened in the background times what is
navigated to once it is in front; sections drawn in one task are laid out once; a copied link carries no test mark. What a browser cannot do is printed as SKIP. Exit 1 on a failure, 2 when it cannot run, 0 when clean.
"""
import argparse
import asyncio
import gzip
import json
import os
import re
import shutil
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from urllib.parse import parse_qs, unquote_plus, urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parent))
from check_month_stall import users_dir                            # noqa: E402
from preview_server import ROOT, art_fallback_args, stop_server    # noqa: E402

DEFAULT_PROFILE = "antonii"
ADDED_MS = 2000
RISE_MS = (1500, 3500)
PAGES = ("home|players|op-runs|hall-of-fame|tips|feedback|whats-new|about|upload|other|overview|run|cards|relics|"
         "events|seeds|partners")
CONTROLS = "modded|run-row|tab|filter|link|card|relic|chart|button|other"
QUERY = re.compile(
    rf"v=1&b=[0-9a-f]{{8}}&p=(?:{PAGES})&d=(?:phone|desktop)&t=(?:"
    r"view&k=(?:load|move)&s=(?:shown|left|failed|hidden)&ms=\d+(?:&dl=\d+)?(?:&su=\d+)?(?:&qd=\d+)?"
    r"(?:&js=\d+)?(?:&ly=\d+)?(?:&pw=\d+)?(?:&a=1)?(?:&fa=1)?(?:&pr=1)?"
    rf"|taps&n=\d+&ms=\d+&c=(?:{CONTROLS})(?:&ev=\d+)?(?:&m=\d+&mm=\d+&mx=\d+)?(?:&ox=\d+)?"
    r"|err&e=[A-Za-z]{1,40}&f=[a-z-]+\.js&l=\d+&c=\d+)&q=\d+(?:&x=[abc])?")
DRAWING = ("su", "qd", "js", "ly", "a", "pw", "fa")
PLANT_MS = 200

# Playwright drives the browser, so speed.js would stay silent without this.
NOT_AUTOMATED = "Object.defineProperty(Navigator.prototype, 'webdriver', { get: () => false });"
HIDE = """() => {
  Object.defineProperty(document, 'visibilityState', { configurable: true, get: () => 'hidden' });
  document.dispatchEvent(new Event('visibilitychange'));
  delete document.visibilityState;
}"""
PHONE = {"viewport": {"width": 390, "height": 844}, "has_touch": True, "is_mobile": True}
# Buttons of the check's own, so a tap on each is all that happens.
BUTTONS = """document.body.insertAdjacentHTML('beforeend', ['a', 'b'].map((n, i) =>
  `<button id="t-${n}" style="position:fixed;left:${20 + i * 150}px;top:300px;width:90px;height:50px;z-index:99999">${n}</button>`).join(''));"""
TIP_OPEN = ".chart-tooltip.tip-live"
# When the run page was first ready and painted, and its summary first painted, seen apart from speed.js.
SEEN_JS = """new MutationObserver((_, watch) => {
  if (document.querySelector('#detail-run-header .detail-run-header-bar')) {
    watch.disconnect(); requestAnimationFrame(() => setTimeout(() => { window.__summary = performance.now(); }, 0)); }
}).observe(document, { subtree: true, childList: true });
new MutationObserver((_, watch) => {
  if (document.querySelector('#page-detail[data-ready]')) {
    watch.disconnect(); requestAnimationFrame(() => setTimeout(() => { window.__seen = performance.now(); }, 0)); }
}).observe(document, { subtree: true, attributes: true, childList: true });"""
# When the Overview was first ready, for the load comparison.
READY_JS = """new MutationObserver((_, watch) => {
  if (document.querySelector('#page-overview[data-ready]')) { window.__ready = performance.now(); watch.disconnect(); }
}).observe(document, { subtree: true, attributes: true, childList: true });"""


def build_key(build):
    return tuple(int(x) for x in re.findall(r"\d+", build or ""))


def read_profile(users, slug):
    """The player's name, the runs the scenarios open (newest of each kind) and each run's month."""
    doc = json.load(gzip.open(users / f"{slug}.json.gz"))
    runs = []
    for month in doc.get("months") or {}:
        for run in json.load(gzip.open(users / slug / f"{month}.json.gz")).get("runs") or []:
            runs.append({**run, "month": month})
    runs.sort(key=lambda r: -r["ts"])
    builds = sorted((p.stem for p in (ROOT / "game_builds").glob("v*.json")), key=build_key)
    if len(builds) < 2:
        raise RuntimeError("game_builds/ needs at least two snapshots (copy them from the main checkout)")
    # The latest released build's data comes with the page, so "old" is a build whose catalog is asked for.
    beta = json.loads((ROOT / "tools" / "game_builds_policy.json").read_text(encoding="utf-8")).get("beta") or []
    latest = [b for b in builds if b not in beta][-1]
    solo = [r for r in runs if not r.get("mp")]
    pick = {"new": next((r for r in solo if r["build"] == builds[-1]), None),
            "old": next((r for r in solo if r["build"] in builds[:-1] and r["build"] != latest), None),
            "modded": next((r for r in solo if r.get("mods")), None)}
    missing = [k for k, v in pick.items() if not v]
    if missing:
        raise RuntimeError(f"profile {slug} has no solo run for: {', '.join(missing)}")
    return {"slug": slug, "name": doc.get("name") or slug, "runs": runs, **pick}


def start_logged_server(work):
    """tools/serve_site.py on a port it picks, its request log kept: (process, base URL, log file). The log is
    what sees a report sent while a page is being left, which the browser's own request events miss."""
    portfile, log = work / "port", work / "server.log"
    with open(log, "wb") as err:
        proc = subprocess.Popen([sys.executable, str(ROOT / "tools" / "serve_site.py"), "--port", "0", "--port-file",
                                 str(portfile), *art_fallback_args()], cwd=ROOT, stdout=subprocess.DEVNULL, stderr=err)
    deadline = time.time() + 60
    while time.time() < deadline and proc.poll() is None:
        if portfile.exists() and portfile.read_text(encoding="utf-8").strip():
            return proc, f"http://127.0.0.1:{int(portfile.read_text(encoding='utf-8'))}", log
        time.sleep(0.25)
    stop_server(proc)
    raise RuntimeError(f"the preview server did not start: {log.read_text(errors='replace')[-600:]}")


def logged_reports(log):
    return [m.group(1) for m in re.finditer(r'"GET /perf\.txt\?(\S*) HTTP', log.read_text(errors="replace"))]


class Visit:
    """One browser context on the preview, with every /perf.txt request it made."""

    def __init__(self, browser, base, sent, automated=False, visits=None, **options):
        self.browser, self.base, self.sent, self.automated, self.options = browser, base, sent, automated, options
        self.visits = visits
        self.got = []

    async def __aenter__(self):
        self.context = await self.browser.new_context(**{"viewport": {"width": 1920, "height": 1080}, **self.options})
        if not self.automated:
            await self.context.add_init_script(NOT_AUTOMATED)
        self.context.on("request", self._seen)
        if self.visits is not None:
            self.visits.append(self.got)
        self.page = await self.context.new_page()
        return self

    async def __aexit__(self, *exc):
        await self.context.close()

    def _seen(self, request):
        parts = urlsplit(request.url)
        if parts.path == "/perf.txt":
            entry = {"query": parts.query, "url": request.url, "referer": request.headers.get("referer", ""),
                     **{k: v[0] for k, v in parse_qs(parts.query).items()}}
            self.got.append(entry)
            self.sent.append(entry)

    async def goto(self, path):
        await self.page.goto(self.base + path, wait_until="commit")

    async def wait(self, t, count=1, seconds=15, **match):
        """The reports of type `t` matching `match`, once there are `count` (or what there is after `seconds`)."""
        end = time.monotonic() + seconds
        while True:
            found = [r for r in self.got if r.get("t") == t and all(r.get(k) == v for k, v in match.items())]
            if len(found) >= count or time.monotonic() > end:
                return found
            await self.page.wait_for_timeout(50)

    async def ready(self, section="#page-detail"):
        await self.page.wait_for_selector(f"{section}[data-ready]", state="attached", timeout=20000)

    async def flush(self):
        """What a hidden page sends, after the last tap has had its half second."""
        await self.page.wait_for_timeout(700)
        await self.page.evaluate(HIDE)
        await self.page.wait_for_timeout(300)


class Check:
    def __init__(self, name, browser, base, log, profile, verbose):
        self.name, self.coarse = name, True
        self.browser, self.base, self.log, self.profile, self.verbose = browser, base, log, profile, verbose
        self.sent, self.fails, self.notes, self.skips = [], [], [], []
        self.visits = []   # the reports of each page load, for their numbering

    def visit(self, **kwargs):
        return Visit(self.browser, self.base, self.sent, visits=self.visits, **kwargs)

    def expect(self, ok, what):
        if not ok:
            self.fails.append(what)

    def note(self, line):
        self.notes.append(line)

    def url(self, run):
        return f"/u/{self.profile['slug']}#detail/{self.profile[run]['ts']}"

    async def delayed(self, context, pattern, seconds, midway=None):
        """Holds the files matching `pattern` for `seconds`; the event it returns is set once one is let go."""
        released = asyncio.Event()

        async def hold(route):
            if route.request.method == "HEAD":   # a month is asked for twice (HEAD, then GET): one hold, not two
                return await route.continue_()
            await asyncio.sleep(seconds / 2)
            if midway:
                await midway()
            await asyncio.sleep(seconds / 2)
            await route.continue_()
            released.set()
        await context.route(pattern, hold)
        return released

    async def load(self, run, pattern=None, while_held=None):
        """(ms, dl, when the check itself saw it ready) of a run opened by link, ADDED_MS put on the files matching
        `pattern`."""
        async with self.visit() as v:
            await v.context.add_init_script(SEEN_JS)
            held, released = [], None
            if pattern:
                async def look():
                    if while_held and not held:
                        held.append(await while_held(v.page))
                released = await self.delayed(v.context, pattern, ADDED_MS / 1000, look)
            await v.goto(self.url(run))
            found = await v.wait("view")
            if not found:
                raise RuntimeError(f"no view report for the {run} run")
            if released:
                await asyncio.wait_for(released.wait(), 10)
            r = found[0]
            self.expect((r["k"], r["s"], r["p"]) == ("load", "shown", "run"), f"{run} run load sent {r['query']}")
            seen = await v.page.evaluate("window.__seen || -1")
            summary = await v.page.evaluate("window.__summary || -1")
            su = int(r.get("su", -1))
            self.expect(0 < su <= int(r["ms"]) and summary > 0 and abs(su - summary) < 150,
                        f"{run} run: su {su}, ms {r['ms']}, but the summary was seen painted at {summary:.0f}")
            self.expect(all(k in r for k in ("qd", "js", "ly")) and int(r["qd"]) <= int(r["ms"]),
                        f"{run} run: its drawing figures: {r['query']}")
            self.expect(seen > 0 and abs(int(r["ms"]) - seen) < 150, f"{run} run: ms {r['ms']}, but it was seen ready at {seen:.0f}")
            return int(r["ms"]), int(r.get("dl", -1)), seen, held

    async def timed_loads(self):
        month = re.compile(rf"/users/{self.profile['slug']}/{self.profile['new']['month']}\.json\.gz")
        await self.load("new")   # the browser's first load is much slower than its later ones: not measured
        ms, dl, seen, _ = await self.load("new")
        slow_ms, slow_dl, slow_seen, _ = await self.load("new", month)
        self.note(f"month file +{ADDED_MS} ms: ms {ms} -> {slow_ms}, dl {dl} -> {slow_dl}, "
                  f"seen ready {seen:.0f} -> {slow_seen:.0f}")
        self.expect(RISE_MS[0] <= slow_dl - dl <= RISE_MS[1], f"slow month file: dl rose by {slow_dl - dl} ms, not {RISE_MS}")
        rise, real = slow_ms - ms, slow_seen - seen
        # A page that had other work to do while the file was held is ready less than the delay later.
        if self.name == "webkit" and real < RISE_MS[0] and abs(rise - real) < 200:
            self.skips.append(f"ms rising by the whole delay: {self.name}'s page was ready only {real:.0f} ms later "
                              f"(it does other work while the file is held); ms rose by {rise}, matching")
        else:
            self.expect(RISE_MS[0] <= rise <= RISE_MS[1], f"slow month file: ms rose by {rise} ms, not {RISE_MS}")

        catalog = re.compile(rf"/catalog-{re.escape(self.profile['old']['build'])}\.[0-9a-f]+\.json")
        ms, dl, _, _ = await self.load("old")

        async def ready_early(page):
            return await page.evaluate("!!document.querySelector('#page-detail[data-ready]')")
        slow_ms, slow_dl, _, held = await self.load("old", catalog, ready_early)
        self.note(f"{self.profile['old']['build']} catalog +{ADDED_MS} ms: ms {ms} -> {slow_ms}, dl {dl} -> {slow_dl}")
        self.expect(held == [False], f"the run was marked ready while its build's catalog was held: {held}")
        self.expect(RISE_MS[0] <= slow_ms - ms <= RISE_MS[1], f"slow catalog: ms rose by {slow_ms - ms} ms, not {RISE_MS}")
        self.expect(abs(slow_dl - dl) < 1000, f"slow catalog: dl moved from {dl} to {slow_dl}")

        async with self.visit() as v:
            await v.context.route(catalog, lambda route: route.fulfill(status=404, body=""))
            await v.goto(self.url("old"))
            found = await v.wait("view", seconds=10)
            self.expect(bool(found) and found[0]["s"] == "shown", f"a catalog that will not load: sent {found}")

    async def parts_of(self, plant=None, path=None, hold=None):
        """The view report of a run opened by link. `plant` is (function, its wrapper's delay) added to
        app.js; `hold` is a context hook."""
        async with self.visit() as v:
            if plant:
                async def add(route):
                    response = await route.fetch()
                    extra = (f"\nconst __kept = {plant}; {plant} = function (...args) {{"
                             f" const end = performance.now() + {PLANT_MS}; while (performance.now() < end);"
                             " return __kept.apply(this, args); };\n")
                    await route.fulfill(response=response, body=await response.text() + extra)
                await v.context.route(re.compile(r"/app\.[0-9a-f]+\.js"), add)
            if hold:
                await hold(v.context)
            await v.goto(path or self.url("new"))
            found = await v.wait("view")
            if not found:
                raise RuntimeError("no view report")
            return {k: int(found[0].get(k, -1)) for k in ("ms", "su", "qd", "js", "ly", "pw")}

    async def planted(self):
        async def median(**kw):
            got = [await self.parts_of(**kw) for _ in range(3)]
            return {k: statistics.median(g[k] for g in got) for k in got[0]}
        plain = await median()
        section = await median(plant="renderDetailTimeline")
        head = await median(plant="runHeaderBarHtml")
        for name, got in (("section", section), ("summary", head)):
            self.note(f"{PLANT_MS} ms planted in the {name}: js {plain['js']} -> {got['js']}, su {plain['su']} -> "
                      f"{got['su']}, ly {plain['ly']} -> {got['ly']}")
        self.expect(abs(section["js"] - plain["js"] - PLANT_MS) <= 60, "a busy section did not raise js by its time")
        self.expect(section["su"] - plain["su"] < 100, "a busy section raised su")
        self.expect(head["su"] - plain["su"] >= PLANT_MS - 60, "a busy summary did not raise su")
        self.expect(head["js"] - plain["js"] < 100, "js counts the summary's own code")

    def party_hold(self, seconds):
        """A context hook: the newest run is made a co-op run whose partner's copy, served by the check, is
        held for `seconds`. No local profile has a linked co-op run."""
        run = self.profile["new"]
        copy = {k: v for k, v in run.items() if k != "month"}
        month = re.compile(rf"/users/{self.profile['slug']}/{run['month']}\.json\.gz")
        async def put(context):
            async def linked(route):
                if route.request.method == "HEAD":
                    return await route.continue_()
                response = await route.fetch()
                doc = await response.json()
                for r in doc["runs"]:
                    if r["ts"] == run["ts"]:
                        r.update(mp=True, coop={"with": [{"slug": "zz-partner", "ts": r["ts"], "name": "Partner"}]})
                await route.fulfill(response=response, json=doc)

            async def partner(route):
                await asyncio.sleep(seconds)
                await route.fulfill(json={"runs": [copy]})
            await context.route(month, linked)
            await context.route(re.compile(r"/users/zz-partner\.json\.gz"), partner)
        return put

    async def party_wait(self):
        solo = await self.parts_of()
        self.expect(solo["pw"] == -1, f"a solo run sent pw {solo['pw']}")
        for name, path in (("default", self.url("new")), ("own copy", f"{self.url('new')}/self")):
            quick = await self.parts_of(path=path, hold=self.party_hold(0))
            slow = await self.parts_of(path=path, hold=self.party_hold(ADDED_MS / 1000))
            self.note(f"party copy +{ADDED_MS} ms, {name} view: ms {quick['ms']} -> {slow['ms']}, "
                      f"su {quick['su']} -> {slow['su']}, qd {quick['qd']} -> {slow['qd']}, pw {quick['pw']} -> {slow['pw']}")
            self.expect(quick["pw"] >= 0 and slow["pw"] - quick["pw"] >= 1000,
                        f"{name} view: a late party copy did not raise pw by its delay")
            self.expect(slow["ms"] - quick["ms"] >= 1000, f"{name} view: a late party copy did not raise ms")
            if name == "default":
                self.expect(slow["su"] - quick["su"] >= 1000, "default view: su does not include the party wait")
            else:
                self.expect(abs(slow["qd"] - quick["qd"]) < 500, "own copy: a late party copy raised qd")

    def shaped(self, won, acts):
        """A context hook: the newest run made won or lost, its floors spread over `acts` acts."""
        run = self.profile["new"]
        month = re.compile(rf"/users/{self.profile['slug']}/{run['month']}\.json\.gz")

        async def put(context):
            async def changed(route):
                if route.request.method == "HEAD":
                    return await route.continue_()
                response = await route.fetch()
                doc = await response.json()
                for r in doc["runs"]:
                    if r["ts"] == run["ts"]:
                        floors = r["timeline"]
                        r["won"] = won
                        for i, node in enumerate(floors):
                            node["act"] = 1 + i * acts // len(floors)
                await route.fulfill(response=response, json=doc)
            await context.route(month, changed)
        return put

    async def full_runs(self):
        for won, acts, want in ((True, 3, "1"), (False, 3, None), (True, 2, None)):
            async with self.visit() as v:
                await self.shaped(won, acts)(v.context)
                await v.goto(self.url("new"))
                found = await v.wait("view")
                got = found[0] if found else {}
                self.expect(got.get("s") == "shown" and got.get("fa") == want,
                            f"a {'won' if won else 'lost'} run with {acts} acts: {got.get('query')}")

    async def background(self):
        async with self.visit() as v:
            await v.context.add_init_script("""window.__vis = 'hidden';
                Object.defineProperty(document, 'visibilityState', { configurable: true, get: () => window.__vis });""")
            await v.goto(self.url("new"))
            await v.ready()
            await v.page.evaluate("window.__vis = 'visible'; document.dispatchEvent(new Event('visibilitychange'))")
            await v.page.wait_for_timeout(2500)
            found = await v.wait("view", 0)
            got = [(r.get("s"), r.get("k"), r.get("ms")) for r in found]
            self.expect(got == [("hidden", "load", "0")], f"opened hidden, then brought to the front: {got}")
            await v.page.evaluate("location.hash = 'cards'")   # no press: the address bar, or Back
            moved = await v.wait("view", 2)
            got = [(r.get("p"), r.get("k"), r.get("s")) for r in moved[1:]]
            self.expect(got == [("cards", "move", "shown")], f"opened hidden, then navigated by address: {got}")

    async def in_one_task(self, script, hold=None):
        """A run opened by link, `script` run when its header is in and no section under it is drawn yet: what
        the script left in window.__done, and the view report. `hold` is a context hook."""
        async with self.visit() as v:
            await v.context.add_init_script("""new MutationObserver((_, watch) => {
                if (!document.querySelector('#detail-run-header .detail-run-header-bar') || !runQueue) return;
                watch.disconnect(); %s }).observe(document, { subtree: true, childList: true });""" % script)
            if hold:
                await hold(v.context)
            await v.goto(self.url("new"))
            found = await v.wait("view")
            return await v.page.evaluate("window.__done ?? null"), found[0] if found else {}

    async def drawn_twice(self):
        click = "document.querySelector('.detail-run-sort[data-col=floor]').click(); window.__done = true;"
        done, r = await self.in_one_task(click)
        self.expect(done and "su" in r and not any(k in r for k in ("qd", "js", "ly")),
                    f"sorted while drawing: {done}, {r.get('query')}")
        # The second drawing has the party copy cached: pw keeps the first one's wait.
        done, r = await self.in_one_task(click, hold=self.party_hold(ADDED_MS / 1000))
        self.expect(done and int(r.get("pw", -1)) >= 1000 and not any(k in r for k in ("qd", "js", "ly")),
                    f"multiplayer run sorted while drawing: {done}, {r.get('query')}")

    async def one_layout(self):
        done, r = await self.in_one_task("""
            const content = document.getElementById('detail-content'), steps = runQueue.steps.length;
            const own = Object.getOwnPropertyDescriptor(HTMLElement.prototype, 'offsetHeight');
            let forced = 0;
            Object.defineProperty(content, 'offsetHeight', { configurable: true, get() {
              if (new Error().stack.includes('drawRunStep')) forced++; return own.get.call(this); } });
            window.dispatchEvent(new Event('beforeprint'));
            delete content.offsetHeight;
            window.__done = [steps, forced, !runQueue];""")
        self.expect(bool(done) and done[0] > 1 and done[1] == 1 and done[2] and "ly" in r,
                    f"printing while drawing: [steps, layouts forced, all drawn] {done}, {r.get('query')}")

    async def copied_links(self):
        async with self.visit() as v:
            await v.context.add_init_script("""Object.defineProperty(navigator, 'clipboard', { configurable: true,
                value: { writeText: text => { window.__copied = text; return Promise.resolve(); } } });""")
            ts = self.profile["new"]["ts"]
            await v.goto(f"/u/{self.profile['slug']}?test=a&keep=1#detail/{ts}")
            await v.ready()
            await v.page.locator("#detail-run-header .run-copy-link:visible, "
                                 "#detail-run-header .run-copy-link-icon:visible").first.click()
            run = urlsplit(await v.page.evaluate("window.__copied"))
            self.expect((run.query, run.fragment) == ("keep=1", f"detail/{ts}"), f"copied run link: {run.geturl()}")
            await v.page.locator("#shared-filter-summary").click()
            await v.page.locator("#shared-filter-copy-link").click()
            shared = urlsplit(await v.page.evaluate("window.__copied"))
            kept = parse_qs(shared.query)
            self.expect("test" not in kept and kept.get("keep") == ["1"] and "filters" in kept,
                        f"copied filter link: {shared.geturl()}")
            self.expect("test=a" in await v.page.evaluate("location.search"), "copying a link changed the test visit")

    async def test_marks(self):
        shadows = """sel => [...document.querySelectorAll(sel)].flatMap(el => ['', '::before', '::after'].map(
            p => getComputedStyle(el, p))).filter(s => s.boxShadow !== 'none' || s.textShadow !== 'none').length"""
        header = "#detail-run-header, #detail-run-header *"
        slug, ts = self.profile["slug"], self.profile["new"]["ts"]
        for letter in ("a", "b", "c", "d", None):
            async with self.visit() as v:
                thrown = []
                v.page.on("pageerror", lambda e: thrown.append(str(e)))
                query = f"?test={letter}" if letter else ""
                await v.goto(f"/u/{slug}{query}#detail/{ts}")
                found = await v.wait("view")
                await v.ready()
                mark = letter if letter in ("a", "b", "c") else None
                self.expect(bool(found) and found[0]["s"] == "shown" and found[0].get("x") == mark
                            and "su" in found[0], f"{query or 'no mark'}: sent {[r['query'] for r in found]}")
                maps = await v.page.locator("#detail-maps .act-maps").count()
                charts = await v.page.locator("#detail-floor-charts").is_visible()
                jump = await v.page.locator("[data-section=detail-maps], [data-section=detail-floor-charts]").evaluate_all(
                    "all => all.filter(b => !b.hidden).length")
                if letter == "c":
                    self.expect(not maps and not charts and not jump,
                                f"variant c: maps {maps}, charts shown {charts}, jump buttons {jump}")
                    self.expect(await v.page.locator("#detail-timeline > *").count() > 0, "variant c: no timeline")
                else:
                    self.expect(maps and charts and jump == 2, f"{letter}: maps {maps}, charts {charts}, jump {jump}")
                if letter == "a":
                    self.expect(await v.page.evaluate(shadows, header) > 0, "variant a: the run header has no shadow")
                if letter == "b":
                    left = await v.page.evaluate(shadows, header), await v.page.evaluate(shadows, "*")
                    self.expect(left == (0, 0), f"variant b: shadows left (header, page): {left}")
                await v.page.locator("#tab-cards").click()
                moved = await v.wait("view", 2)
                self.expect(len(moved) == 2 and moved[-1].get("x") == mark,
                            f"{query}: after moving to Cards: {[r['query'] for r in moved]}")
                await v.flush()
                self.expect(all(r.get("x") == mark for r in v.got), f"{query}: a report without its mark")
                self.expect(not thrown and not await v.wait("err", 0), f"{query}: errors {thrown}")

    async def left(self):
        before = len(logged_reports(self.log))
        async with self.visit() as v:
            # What the page asked for, kept: a browser may lose a request made while a page is being left.
            await v.context.add_init_script("""const send = window.fetch; window.fetch = (url, options) => {
                if (String(url).startsWith('/perf.txt?')) localStorage.asked = (localStorage.asked || '') + url.slice(10) + ' ';
                return send(url, options); };""")
            await self.delayed(v.context, re.compile(r"/users/[^/]+/\d{4}-\d{2}\.json\.gz"), 30)
            await v.goto(self.url("new"))
            await v.page.wait_for_timeout(1500)
            await v.page.goto(self.base + "/unload-target")
            await asyncio.sleep(1)
            asked = (await v.page.evaluate("localStorage.asked || ''")).split()
            await v.context.unroute_all(behavior="ignoreErrors")
        arrived = logged_reports(self.log)[before:]
        self.sent += [{"query": q, "url": "/perf.txt", "referer": ""} for q in arrived]
        fields = [{k: x[0] for k, x in parse_qs(q).items()} for q in asked]
        ok = len(fields) == 1 and fields[0].get("s") == "left" and int(fields[0]["ms"]) >= 1000
        self.expect(ok, f"left before it was drawn: the page asked for {asked}")
        if ok and not arrived and self.name == "webkit":
            self.skips.append("arrival of the report of a page navigated away from: speed.js asked for it, but this "
                              "webkit build did not get it to the server (it does on some runs)")
        else:
            self.expect(arrived == asked, f"left before it was drawn: the server got {arrived}, the page asked {asked}")

    async def moves(self):
        async with self.visit() as v:
            await v.goto(self.url("new"))
            await v.wait("view")
            steps = [("run", ".detail-run-item:not(.active)"), ("cards", "#tab-cards"), ("overview", "#tab-overview"),
                     ("run", "#tab-detail"), ("cards", "#tab-cards")]
            for n, (page, selector) in enumerate(steps, 2):
                await v.page.locator(selector).first.click()
                found = await v.wait("view", n)
                last = found[-1]
                # Only the return to Runs (step 5) is a run still drawn; the switch before it was drawn anew.
                back, drawn = n == 5, n == 2
                self.expect(last.get("a") == ("1" if back else None) and ("su" in last) == drawn,
                            f"after clicking {selector}: a or su wrong in {last['query']}")
                self.expect(len(found) == n and (last["k"], last["s"], last["p"]) == ("move", "shown", page),
                            f"after clicking {selector}: {[r['query'] for r in found[n - 1:]] or 'no report'}")
            before = len(await v.wait("view", 0))
            await v.page.locator("#shared-filter-summary").click()
            await v.page.locator("#shared-char-selector .char-btn[data-char]").first.click()
            await v.page.wait_for_timeout(1200)
            after = await v.wait("view", 0)
            self.expect(len(after) == before, f"a filter sent {[r['query'] for r in after[before:]]}")
            await v.flush()
            pages = {r["p"] for r in await v.wait("taps", 0)}
            self.expect({"run", "cards", "overview"} <= pages, f"taps of the pages left: {sorted(pages)}")

    async def slow_tap(self):
        async with self.visit() as v:
            await v.goto(self.url("new"))
            await v.wait("view")

            async def tap(n):
                await v.page.locator(".detail-run-item.active").click()
                await v.flush()
                found = await v.wait("taps", n)
                return found[n - 1] if len(found) >= n else {"ms": "-1", "c": "none", "n": "0"}

            timing = await v.page.evaluate("PerformanceObserver.supportedEntryTypes.includes('event')")
            baseline, normal = await tap(1), await tap(2)
            await v.page.evaluate("""document.addEventListener('click', () => {
              const end = performance.now() + 400; while (performance.now() < end); }, true)""")
            slow = await tap(3)
            self.note(f"tap ms: baseline {baseline['ms']}, normal {normal['ms']}, handler blocked 400 ms {slow['ms']}"
                      f" (ev {slow.get('ev', 'none')})")
            self.expect(baseline["c"] == slow["c"] == "run-row" and slow["n"] == "1", f"tap reports: {baseline} {slow}")
            self.expect(int(slow["ms"]) >= 400, f"a handler blocked 400 ms reported {slow['ms']} ms")
            if timing:
                self.expect(int(slow.get("ev", 0)) >= 400, f"Event Timing of the blocked tap: {slow.get('ev')}")
            else:
                self.skips.append(f"ev (Event Timing): {self.name} has no 'event' entries, so none is sent or checked")
            self.expect(0 <= int(normal["ms"]) < int(baseline["ms"]) + 200,
                        f"a normal tap reported {normal['ms']} ms after {baseline['ms']}")

    async def later_hover(self):
        async with self.visit() as v:
            await v.goto(self.url("new"))
            await v.wait("view")
            await v.page.evaluate(BUTTONS + "document.getElementById('t-b').dataset.tip = 'b';")
            await v.page.locator("#t-a").click()
            await v.page.wait_for_timeout(300)
            await v.page.locator("#t-b").hover()
            self.expect(await v.page.locator(TIP_OPEN).count() == 1, "the hovered tip did not open")
            await v.flush()
            r = (await v.wait("taps") or [{}])[-1]
            self.note(f"click, then a mouse hover 300 ms later: tap ms {r.get('ms')}")
            self.expect(r.get("n") == "1" and int(r["ms"]) < 250, f"a hover lengthened the click: {r.get('query')}")

    async def two_taps(self):
        async with self.visit(**PHONE) as v:
            await v.goto(self.url("new"))
            await v.wait("view")
            # b opens its box on pointerdown, before its own pointerup.
            await v.page.evaluate(BUTTONS + """const b = document.getElementById('t-b');
                bindFocusTip(b, () => showFloatingHtmlTooltip(b, 'b'));""")
            await v.page.locator("#t-a").tap()
            await v.page.wait_for_timeout(300)
            await v.page.locator("#t-b").tap()
            self.expect(await v.page.locator(TIP_OPEN).count() == 1, "the second tap's box did not open")
            await v.flush()
            r = (await v.wait("taps") or [{}])[-1]
            self.note(f"two touch taps 300 ms apart: n {r.get('n')}, slowest ms {r.get('ms')}")
            self.expect(r.get("n") == "2" and int(r["ms"]) < 250, f"two taps ran into each other: {r.get('query')}")

    async def two_tabs(self):
        async with self.visit() as v:
            await v.goto(self.url("new"))
            await v.wait("view")
            points = []
            for tab in ("#tab-cards", "#tab-relics"):
                box = await v.page.locator(tab).bounding_box()
                points.append((box["x"] + box["width"] / 2, box["y"] + box["height"] / 2))
            # Seen apart from speed.js: the second tap, and that tab being ready and painted.
            await v.page.evaluate("""addEventListener('pointerup', e => { window.__up = e.timeStamp; }, true);
                addEventListener('hashchange', () => { window.__nav ??= performance.now(); }, true);
                const section = document.getElementById('page-relics');
                new MutationObserver((_, watch) => {
                  if (section.hasAttribute('data-ready')) {
                    watch.disconnect(); requestAnimationFrame(() => setTimeout(() => { window.__seen = performance.now(); }, 0)); }
                }).observe(section, { attributes: true });""")
            await v.page.mouse.click(*points[0])
            await v.page.wait_for_timeout(300)
            await v.page.mouse.click(*points[1])
            found = await v.wait("view", p="relics", k="move", s="shown")
            await v.page.wait_for_function("window.__seen", timeout=10000)
            up, nav, seen = await v.page.evaluate("[window.__up, window.__nav, window.__seen]")
            r = found[-1] if found else {}
            if up - nav >= 500:
                self.skips.append(f"two tab taps: the second came {up - nav:.0f} ms after the first tab's hashchange, "
                                  f"too late to set up (move ms {r.get('ms')})")
                return
            self.note(f"tab tapped {up - nav:.0f} ms after another tab's hashchange: move ms {r.get('ms')}, "
                      f"seen ready {seen - up:.0f} ms after the tap")
            self.expect(bool(r) and abs(int(r["ms"]) - (seen - up)) < 150,
                        f"the second tab's move: ms {r.get('ms')}, but it was seen ready {seen - up:.0f} ms after its tap")

    async def busy_switch(self):
        async with self.visit() as v:
            await v.goto(self.url("new"))
            await v.wait("view")
            box = await v.page.locator("#tab-cards").bounding_box()
            await v.page.mouse.move(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
            await v.page.evaluate("""addEventListener('pointerup', e => { window.__up = e.timeStamp; }, true);
                setTimeout(() => { const end = performance.now() + 900; while (performance.now() < end);
                  window.__blockEnd = end; }, 50);""")
            await asyncio.sleep(0.15)
            # Both sent while the page is busy: one waiting for the other would be let go only after it.
            await asyncio.gather(v.page.mouse.down(), v.page.mouse.up())
            found = await v.wait("view", 2)
            up, end = await v.page.evaluate("[window.__up, window.__blockEnd]")
            r = found[-1] if len(found) > 1 else {}
            if up is None or end - up < 650:
                self.skips.append(f"busy page: {self.name} stamped the tap {round(end - (up or end))} ms before the "
                                  f"block ended, so the wait cannot be set up (move ms {r.get('ms')})")
                return
            self.note(f"tab tapped {round(end - up)} ms before a busy page was free: move ms {r.get('ms')}")
            self.expect((r.get("k"), r.get("p")) == ("move", "cards") and int(r["ms"]) >= 600,
                        f"the busy page's wait was lost: {r.get('query')}")

    async def left_tab(self):
        catalog = re.compile(rf"/catalog-{re.escape(self.profile['old']['build'])}\.[0-9a-f]+\.json")
        default = "DATA.cardData === gameDataDefault.cardData"
        async with self.visit() as v:
            asked, let_go = asyncio.Event(), asyncio.Event()

            async def hold(route):
                asked.set()
                await let_go.wait()
                await route.continue_()
            await v.context.route(catalog, hold)
            await v.goto(self.url("old"))
            await asyncio.wait_for(asked.wait(), 20)
            await v.page.locator("#tab-cards").click()
            await v.ready("#page-cards")
            async with v.page.expect_response(catalog) as response:
                let_go.set()
            await (await response.value).finished()
            await v.page.wait_for_timeout(500)
            self.expect(await v.page.evaluate(default), "a run's catalog was put on the Cards tab")
            await v.page.locator("#tab-detail").click()
            await v.ready()
            self.expect(await v.page.evaluate(f"!({default})") and await v.page.locator("#detail-content").is_visible(),
                        "back on Runs, the run was not drawn with its own build's data")
            back = await v.wait("view", p="run", k="move", s="shown")
            self.expect(bool(back) and "a" not in back[0], f"back on Runs sent {[r['query'] for r in v.got]}")

    async def popups(self):
        phone = PHONE
        results = {}
        # "closed by the page": showPage closes the box because the player moved on.
        for name, shut in (("stays", None), ("forced shut", "hideSharedTooltip()"), ("closed by the page", "showPage('detail')")):
            async with self.visit(**phone) as v:
                await v.goto(self.url("modded"))
                await v.wait("view")
                self.coarse = await v.page.evaluate("matchMedia('(pointer: coarse)').matches")
                if not self.coarse and name == "stays":
                    self.skips.append(f"d=phone: {self.name}'s touch context has no coarse pointer, so it reports desktop")
                tag = v.page.locator("#detail-content .run-modded-tag").first
                await tag.scroll_into_view_if_needed()
                await v.page.wait_for_timeout(500)   # the scroll is over before the box opens
                await tag.tap()
                if shut:
                    await v.page.wait_for_timeout(200)
                    await v.page.evaluate(shut)
                    self.expect(await v.page.locator(".chart-tooltip.tip-live").count() == 0, f"the Modded box was not {name}")
                else:
                    self.expect(await v.page.locator(".chart-tooltip.tip-live").count() == 1, "the Modded box did not open")
                    await v.page.wait_for_timeout(900)
                await v.flush()
                found = await v.wait("taps")
                results[name] = found[-1] if found else {}
        for name, mx in (("stays", "0"), ("forced shut", "1"), ("closed by the page", "0")):
            r = results[name]
            d = "phone" if self.coarse else "desktop"
            self.expect((r.get("m"), r.get("mx"), r.get("ox"), r.get("d"), r.get("c")) == ("1", mx, None, d, "modded"),
                        f"Modded box that {name}: {r.get('query', 'no taps report')}")

    async def errors(self):
        secret = f"{self.profile['name']} {self.profile['new']['ts']}"
        # In time order: one thrown twice, a rejection, then two more, of which the cap lets one through.
        extra = ("\nfunction __boom(E, ms) { setTimeout(function () { throw new E(%s); }, ms); }"
                 "\n__boom(TypeError, 0); __boom(TypeError, 100);"
                 "\nsetTimeout(function () { Promise.reject(new RangeError(%s)); }, 200);"
                 "\n__boom(SyntaxError, 600); __boom(EvalError, 900);\n") % ((json.dumps(secret),) * 2)
        lines = []

        async def add(route):
            response = await route.fetch()
            body = await response.text()
            lines.append(body.count("\n") + 2)   # the line __boom is on
            await route.fulfill(response=response, body=body + extra)
        async with self.visit() as v:
            await v.context.route(re.compile(r"/app\.[0-9a-f]+\.js"), add)
            await v.goto(self.url("new"))
            await v.wait("err", 3)
            await v.page.wait_for_timeout(1000)
            found = await v.wait("err", 3)
            kinds = sorted((r["e"], r["f"], r["l"]) for r in found)
            line = lines[0] if lines else 0
            self.expect(len(found) == 3 and ("TypeError", "app.js", str(line)) in kinds
                        and ("RangeError", "app.js", str(line + 2)) in kinds,
                        f"errors sent {kinds}, expected 3 with TypeError on line {line} and RangeError on {line + 2}")

    async def automated(self):
        async with self.visit(automated=True) as v:
            await v.goto(self.url("new"))
            await v.ready()
            await v.page.locator(".detail-run-item.active").click()
            await v.flush()
            await v.page.goto("about:blank")
            await asyncio.sleep(0.5)
            self.expect(not v.got, f"an automated browser sent {[r['query'] for r in v.got]}")

    async def cost(self):
        times = {"with": [], "without": []}
        for _ in range(5):
            for name in times:
                async with self.visit() as v:
                    async def serve(route, empty=name == "without"):
                        if empty:
                            await route.fulfill(content_type="text/javascript", body="")
                        else:
                            await route.continue_()
                    await v.context.add_init_script(READY_JS)
                    await v.context.route(re.compile(r"/speed\.[0-9a-f]+\.js"), serve)
                    await v.goto(f"/u/{self.profile['slug']}")
                    await v.page.wait_for_function("window.__ready", timeout=20000)
                    times[name].append(await v.page.evaluate("window.__ready"))
        medians = {k: statistics.median(t) for k, t in times.items()}
        self.note(f"Overview ready, median of 5: with speed.js {medians['with']:.0f} ms, without {medians['without']:.0f} ms")
        self.expect(medians["with"] - medians["without"] <= 100, "speed.js makes the page more than 100 ms slower")

    def private(self):
        hidden = [self.profile["slug"], self.profile["name"], *(str(r["ts"]) for r in self.profile["runs"])]
        for r in self.sent:
            self.expect(QUERY.fullmatch(r["query"]), f"not in the agreed form: {r['query']}")
            text = unquote_plus(f"{urlsplit(r['url']).path}?{r['query']} {r['referer']}").lower()
            self.expect(not any(h.lower() in text for h in hidden), f"names the player or a run: {text}")
            self.expect(not r["referer"], f"sent a referrer: {r['referer']}")
            if (r.get("p"), r.get("t"), r.get("s")) != ("run", "view", "shown"):
                self.expect(not any(k in r for k in DRAWING), f"a run page field elsewhere: {r['query']}")
            self.expect("pr" not in r or r.get("s") == "hidden", f"pr elsewhere: {r['query']}")
        for got in self.visits:
            numbers = sorted(int(r.get("q", 0)) for r in got)
            self.expect(numbers == list(range(1, len(got) + 1)), f"q has gaps or repeats: {numbers}")
        self.note(f"{len(self.sent)} reports checked for form and for the player's name and runs")

    async def run(self):
        for step in (self.timed_loads, self.planted, self.party_wait, self.full_runs, self.background, self.drawn_twice,
                     self.one_layout, self.copied_links, self.test_marks, self.left, self.moves, self.slow_tap, self.later_hover, self.two_taps,
                     self.two_tabs, self.busy_switch, self.left_tab, self.popups, self.errors, self.automated, self.cost):
            started = time.monotonic()
            try:
                await step()
            except Exception as exc:
                self.fails.append(f"{step.__name__}: {type(exc).__name__}: {str(exc)[:300]}")
            if self.verbose:
                print(f"  {step.__name__} {time.monotonic() - started:.1f} s", flush=True)
        self.private()


async def run_all(name, base, log, profile, verbose):
    from playwright.async_api import async_playwright
    async with async_playwright() as p:
        browser = await getattr(p, name).launch()
        try:
            check = Check(name, browser, base, log, profile, verbose)
            await check.run()
            if verbose:
                for r in check.sent:
                    print("    " + r["query"])
            return check
        finally:
            await browser.close()


def main():
    ap = argparse.ArgumentParser(description="Check the page speed reports on a local preview.")
    ap.add_argument("--profile", default=DEFAULT_PROFILE)
    ap.add_argument("--browser", choices=("chromium", "webkit"), default="chromium")
    ap.add_argument("-v", "--verbose", action="store_true", help="time each step and list every report")
    args = ap.parse_args()
    if not (ROOT / "dist" / "index.html").is_file():
        print("check_speed_reports: no dist/ here; run python build_site.py first", file=sys.stderr)
        return 2
    try:
        import playwright   # noqa: F401
    except ImportError:
        print("check_speed_reports: Playwright is missing (use infra/.venv/Scripts/python)", file=sys.stderr)
        return 2
    started, proc, work = time.time(), None, Path(tempfile.mkdtemp(prefix="smst-speed-"))
    try:
        users = users_dir()
        os.environ["SMS_LOCAL_USERS"] = str(users)
        profile = read_profile(users, args.profile)
        proc, base, log = start_logged_server(work)
        check = asyncio.run(run_all(args.browser, base, log, profile, args.verbose))
    except (Exception, SystemExit) as exc:   # no verdict: not a pass
        print(f"check_speed_reports: could not finish ({type(exc).__name__}): {str(exc)[:400]}", file=sys.stderr)
        return 2
    finally:
        stop_server(proc)
        shutil.rmtree(work, ignore_errors=True)
    for line in check.notes:
        print(line)
    for why in check.skips:
        print(f"SKIP {why}")
    for why in check.fails:
        print(f"FAIL {why}")
    print(f"check_speed_reports ({args.browser}): {len(check.fails)} failed, {len(check.skips)} skipped "
          f"({time.time() - started:.0f} s)")
    return 1 if check.fails else 0


if __name__ == "__main__":
    sys.exit(main())
