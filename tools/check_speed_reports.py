"""
Browser check for the page speed reports (site/speed.js): what /perf.txt is asked for. Local only: it starts its
own preview server and never touches a live site.

    python tools/check_speed_reports.py [--profile SLUG] [-v]     # about a minute

Needs dist/ (python build_site.py), Playwright (infra/.venv) and a local profile with a solo run, a run of an
older game build and a run made with mods (local_data/users, $SMS_LOCAL_USERS, or the main checkout's).

It proves: a run opened by link is timed, and a slow month file and a slow build catalog are in that time (the
catalog is not in dl); a page left before it was drawn says so; switching runs and tabs is timed once and a filter
is not; a slow tap names its control; a pop-up that shuts by itself is counted and one that stays is not; a script
error sends its file and line and never its message; no report names the player or a run; an automated browser
sends nothing; and speed.js does not slow a page down. Exit 1 on a failure, 2 when it cannot run, 0 when clean.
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
RISE_MS = (1700, 3500)
PAGES = ("home|players|op-runs|hall-of-fame|tips|feedback|whats-new|about|upload|other|overview|run|cards|relics|"
         "events|seeds|partners")
CONTROLS = "modded|run-row|tab|filter|link|card|relic|chart|button|other"
QUERY = re.compile(
    rf"v=1&b=[0-9a-f]{{8}}&p=(?:{PAGES})&d=(?:phone|desktop)&t=(?:"
    r"view&k=(?:load|move)&s=(?:shown|left|failed)&ms=\d+(?:&dl=\d+)?"
    rf"|taps&n=\d+&ms=\d+&c=(?:{CONTROLS})(?:&ev=\d+)?(?:&m=\d+&mm=\d+&mx=\d+)?(?:&ox=\d+)?"
    r"|err&e=[A-Za-z]{1,40}&f=[a-z-]+\.js&l=\d+&c=\d+)")

# Playwright drives the browser, so speed.js would stay silent without this.
NOT_AUTOMATED = "Object.defineProperty(Navigator.prototype, 'webdriver', { get: () => false });"
HIDE = """() => {
  Object.defineProperty(document, 'visibilityState', { configurable: true, get: () => 'hidden' });
  document.dispatchEvent(new Event('visibilitychange'));
  delete document.visibilityState;
}"""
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
    solo = [r for r in runs if not r.get("mp")]
    pick = {"new": next((r for r in solo if r["build"] == builds[-1]), None),
            "old": next((r for r in solo if r["build"] in builds[:-1]), None),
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

    def __init__(self, browser, base, sent, automated=False, **options):
        self.browser, self.base, self.sent, self.automated, self.options = browser, base, sent, automated, options
        self.got = []

    async def __aenter__(self):
        self.context = await self.browser.new_context(**{"viewport": {"width": 1920, "height": 1080}, **self.options})
        if not self.automated:
            await self.context.add_init_script(NOT_AUTOMATED)
        self.context.on("request", self._seen)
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
    def __init__(self, browser, base, log, profile, verbose):
        self.browser, self.base, self.log, self.profile, self.verbose = browser, base, log, profile, verbose
        self.sent, self.fails, self.notes = [], [], []

    def visit(self, **kwargs):
        return Visit(self.browser, self.base, self.sent, **kwargs)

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
            await asyncio.sleep(seconds / 2)
            if midway:
                await midway()
            await asyncio.sleep(seconds / 2)
            await route.continue_()
            released.set()
        await context.route(pattern, hold)
        return released

    async def load(self, run, pattern=None, while_held=None):
        """(ms, dl) of a run opened by link, ADDED_MS put on the files matching `pattern`."""
        async with self.visit() as v:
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
            return int(r["ms"]), int(r.get("dl", -1)), held

    async def timed_loads(self):
        month = re.compile(rf"/users/{self.profile['slug']}/{self.profile['new']['month']}\.json\.gz")
        ms, dl, _ = await self.load("new")
        slow_ms, slow_dl, _ = await self.load("new", month)
        self.note(f"month file +{ADDED_MS} ms: ms {ms} -> {slow_ms}, dl {dl} -> {slow_dl}")
        for name, rise in (("ms", slow_ms - ms), ("dl", slow_dl - dl)):
            self.expect(RISE_MS[0] <= rise <= RISE_MS[1], f"slow month file: {name} rose by {rise} ms, not {RISE_MS}")

        catalog = re.compile(rf"/catalog-{re.escape(self.profile['old']['build'])}\.[0-9a-f]+\.json")
        ms, dl, _ = await self.load("old")

        async def ready_early(page):
            return await page.evaluate("!!document.querySelector('#page-detail[data-ready]')")
        slow_ms, slow_dl, held = await self.load("old", catalog, ready_early)
        self.note(f"{self.profile['old']['build']} catalog +{ADDED_MS} ms: ms {ms} -> {slow_ms}, dl {dl} -> {slow_dl}")
        self.expect(held == [False], f"the run was marked ready while its build's catalog was held: {held}")
        self.expect(RISE_MS[0] <= slow_ms - ms <= RISE_MS[1], f"slow catalog: ms rose by {slow_ms - ms} ms, not {RISE_MS}")
        self.expect(abs(slow_dl - dl) < 1000, f"slow catalog: dl moved from {dl} to {slow_dl}")

        async with self.visit() as v:
            await v.context.route(catalog, lambda route: route.fulfill(status=404, body=""))
            await v.goto(self.url("old"))
            found = await v.wait("view", seconds=10)
            self.expect(bool(found) and found[0]["s"] == "shown", f"a catalog that will not load: sent {found}")

    async def left(self):
        before = len(logged_reports(self.log))
        async with self.visit() as v:
            await self.delayed(v.context, re.compile(r"/users/[^/]+/\d{4}-\d{2}\.json\.gz"), 30)
            await v.goto(self.url("new"))
            await v.page.wait_for_timeout(1500)
            await v.page.goto("about:blank")
            await asyncio.sleep(1)
            await v.context.unroute_all(behavior="ignoreErrors")
        found = logged_reports(self.log)[before:]
        fields = [{k: x[0] for k, x in parse_qs(q).items()} for q in found]
        ok = len(fields) == 1 and fields[0].get("s") == "left" and int(fields[0]["ms"]) >= 1000
        self.expect(ok, f"left before it was drawn: {found}")
        self.sent += [{"query": q, "url": "/perf.txt", "referer": ""} for q in found]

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

            baseline, normal = await tap(1), await tap(2)
            await v.page.evaluate("""document.addEventListener('click', () => {
              const end = performance.now() + 400; while (performance.now() < end); }, true)""")
            slow = await tap(3)
            self.note(f"tap ms: baseline {baseline['ms']}, normal {normal['ms']}, handler blocked 400 ms {slow['ms']}"
                      f" (ev {slow.get('ev', 'none')})")
            self.expect(baseline["c"] == slow["c"] == "run-row" and slow["n"] == "1", f"tap reports: {baseline} {slow}")
            self.expect(int(slow["ms"]) >= 400, f"a handler blocked 400 ms reported {slow['ms']} ms")
            self.expect(0 <= int(normal["ms"]) < int(baseline["ms"]) + 200,
                        f"a normal tap reported {normal['ms']} ms after {baseline['ms']}")

    async def popups(self):
        phone = {"viewport": {"width": 390, "height": 844}, "has_touch": True, "is_mobile": True}
        results = {}
        for name, shut_after in (("stays", None), ("forced shut", 200)):
            async with self.visit(**phone) as v:
                await v.goto(self.url("modded"))
                await v.wait("view")
                tag = v.page.locator("#detail-content .run-modded-tag").first
                await tag.scroll_into_view_if_needed()
                await v.page.wait_for_timeout(500)   # the scroll is over before the box opens
                await tag.tap()
                if shut_after:
                    await v.page.wait_for_timeout(shut_after)
                    await v.page.evaluate("hideSharedTooltip()")
                else:
                    self.expect(await v.page.locator(".chart-tooltip.tip-live").count() == 1, "the Modded box did not open")
                    await v.page.wait_for_timeout(900)
                await v.flush()
                found = await v.wait("taps")
                results[name] = found[-1] if found else {}
        for name, mx in (("stays", "0"), ("forced shut", "1")):
            r = results[name]
            self.expect((r.get("m"), r.get("mx"), r.get("ox"), r.get("d"), r.get("c")) == ("1", mx, None, "phone", "modded"),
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
        self.note(f"{len(self.sent)} reports checked for form and for the player's name and runs")

    async def run(self):
        for step in (self.timed_loads, self.left, self.moves, self.slow_tap, self.popups, self.errors,
                     self.automated, self.cost):
            started = time.monotonic()
            try:
                await step()
            except Exception as exc:
                self.fails.append(f"{step.__name__}: {type(exc).__name__}: {str(exc)[:300]}")
            if self.verbose:
                print(f"  {step.__name__} {time.monotonic() - started:.1f} s", flush=True)
        self.private()


async def run_all(base, log, profile, verbose):
    from playwright.async_api import async_playwright
    async with async_playwright() as p:
        browser = await p.chromium.launch()
        try:
            check = Check(browser, base, log, profile, verbose)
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
        check = asyncio.run(run_all(base, log, profile, args.verbose))
    except (Exception, SystemExit) as exc:   # no verdict: not a pass
        print(f"check_speed_reports: could not finish ({type(exc).__name__}): {str(exc)[:400]}", file=sys.stderr)
        return 2
    finally:
        stop_server(proc)
        shutil.rmtree(work, ignore_errors=True)
    for line in check.notes:
        print(line)
    for why in check.fails:
        print(f"FAIL {why}")
    print(f"check_speed_reports: {len(check.fails)} failed ({time.time() - started:.0f} s)")
    return 1 if check.fails else 0


if __name__ == "__main__":
    sys.exit(main())
