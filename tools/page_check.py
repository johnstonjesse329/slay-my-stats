"""
Light page check for releases: the few pages a change touches, at one phone and one desktop width.

    python tools/page_check.py                          # build this checkout, serve it here, check it
    python tools/page_check.py --live --range A..B      # the live site (tools/golive.py runs this)
    python tools/page_check.py --pages cards,relics     # name the pages yourself

Fails a page on: it does not answer 200; a script error or console error; a request to the site that fails or
answers 400 or more; its main content never shows; it scrolls sideways. Requests to other hosts are never
answered, so a page that waits for one does not show. Values on the page are not read.

Pages: the front page, plus what the changed files can change (tools/ui_checks.py's table), FALLBACK when a
changed file can change anything or nothing tells, MAX_PAGES at most. Local runs compare with origin/main.

It does not catch: wrong numbers or text, anything that only looks wrong, pages or tabs outside the list,
tabs, filters, pop-ups and taps, other widths, WebKit or Firefox, signed-in views, uploads.

Exit 0 clean, 1 a page failed, 2 the check could not run.
"""
import argparse
import asyncio
import fnmatch
import gzip
import json
import os
import subprocess
import sys
import time
import urllib.request
from pathlib import Path
from urllib.parse import urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parent))
import ui_checks                                                   # noqa: E402
from preview_server import ROOT, OVERFLOW_PROFILE, start_server, stop_server   # noqa: E402

LIVE = "https://slay-my-stats.com"
SIZES = {"phone": dict(viewport={"width": 390, "height": 844}, device_scale_factor=1, is_mobile=True, has_touch=True),
         "desktop": dict(viewport={"width": 1920, "height": 1080})}
MAX_PAGES = 6
FALLBACK = ("home", "overview", "solo-run", "cards")
# Hand-written pages and their scripts, which ui_checks' table leaves out.
OWN_FILES = {"site/upload.js": ("upload",), "site/upload.css": ("upload",), "site/feedback.js": ("feedback",),
             "site/whats-new.js": ("whats-new",), "site/whats-new/*": ("whats-new",), "site/players.css": ("players",),
             **{f"site/pages/{p}.html": (p,) for p in ui_checks.SITE_PAGES if p != "home"}}
# What shows that a page's main content is there. A player page also needs its section marked ready (js/page-nav.js).
PROFILE = {"overview": ("#overview", "#page-overview", ".asc-card"), "runs": ("#detail", "#page-detail", ".rh-date"),
           "solo-run": ("#detail/", "#page-detail", ".rh-date"), "multi-run": ("#detail/", "#page-detail", ".rh-date"),
           "partners": ("#partners", "#page-partners", None), "cards": ("#cards", "#page-cards", None),
           "relics": ("#relics", "#page-relics", ".relics-name"), "events": ("#events", "#page-events", None),
           "seeds": ("#seeds", "#page-seeds", "#seeds-table tr.seed-row")}
SITE = {"home": ("/", ".hero-copy"), "players": ("/players", ".rs-name"), "op-runs": ("/op-runs", ".opb-tile"),
        "hall-of-fame": ("/hall-of-fame", ".hof-top > h2"), "about": ("/about", ".about-sec"),
        "upload": ("/upload", ".upload-primary"), "whats-new": ("/whats-new", ".site-page article"),
        "feedback": ("/feedback", "#feedback-board > *"), "tips": ("/tips", "#tips > *")}
# Answers of 400 or more that a healthy page gets: (status, path). Signed out, and what the local preview lacks.
EXPECTED = {(401, "/auth/me"), (401, "/auth/feedback"), (403, "/users/_versions.json.gz")}
PREVIEW_LACKS = {(404, "/auth/feedback"), (404, "/auth/reactions")}

READY_JS = """([section, sel]) => {
  const vis = e => !!e && e.getClientRects().length > 0;
  if (section) {
    const s = document.querySelector(section);
    if (!vis(s) || !s.hasAttribute('data-ready') || s.innerText.trim().length <= 20) return false;
  }
  return !sel || [...document.querySelectorAll(sel)].some(vis);
}"""
PICK_JS = """multi => {
  const runs = DATA.runsData.filter(r => r.char && (r.timeline || []).length > 10 &&
    (multi ? r.mp && r.coop && r.coop.with.length : !r.mp && !r.coop));
  return runs.length ? Math.max(...runs.map(r => r.ts)) : null;
}"""
WIDTH_JS = "() => [document.documentElement.scrollWidth, document.documentElement.clientWidth]"


def pages_for(changed) -> list:
    """The pages to check for these changed files (None: not known)."""
    narrow, fallback = [], changed is None or not changed
    for path in changed or []:
        path = path.replace("\\", "/")
        pages = ui_checks.pages_of(path)
        if pages is None:
            pages = next((p for pattern, p in OWN_FILES.items() if fnmatch.fnmatch(path, pattern)), None)
        if pages is not None:
            narrow.append(pages)
        elif not path.startswith(("docs/", "infra/tests/", "tools/test_")):
            fallback = True
    wanted = ["home"]
    for pages in sorted(narrow, key=len):          # the file that names fewest pages says most about where to look
        wanted += sorted(pages, key=lambda p: p not in FALLBACK)
    if fallback or not narrow:
        wanted += FALLBACK
    return list(dict.fromkeys(wanted))[:MAX_PAGES]


def changed_files(rng: str) -> list | None:
    def git(*args):
        p = subprocess.run(["git", "-C", str(ROOT), *args], capture_output=True, text=True, encoding="utf-8")
        return p.stdout.split() if p.returncode == 0 else None
    if rng:
        return git("diff", "--name-only", rng)
    committed, working = git("diff", "--name-only", "origin/main...HEAD"), git("diff", "--name-only", "HEAD")
    return None if committed is None or working is None else committed + working


async def check_one(browser, base, slug, name, size, wait_ms) -> list:
    """The problems of one page at one size."""
    ctx = await browser.new_context(**SIZES[size])
    problems = []
    host = urlsplit(base).netloc
    expected = EXPECTED | (PREVIEW_LACKS if host.startswith(("127.0.0.1", "localhost")) else set())

    async def route(r):
        url = r.request.url
        if urlsplit(url).netloc == host or url.startswith(("data:", "blob:")):
            await r.continue_()
        # another host: never answered, as when it hangs

    try:
        await ctx.route("**/*", route)
        page = await ctx.new_page()
        page.on("pageerror", lambda e: problems.append(f"script error: {str(e).splitlines()[0][:160]}"))
        # A failed load also logs "Failed to load resource"; the request events below name the address.
        page.on("console", lambda m: problems.append(f"console error: {m.text[:160]}")
                if m.type == "error" and "Failed to load resource" not in m.text else None)
        page.on("requestfailed", lambda r: problems.append(f"request failed: {urlsplit(r.url).path}")
                if urlsplit(r.url).netloc == host and "ERR_ABORTED" not in (r.failure or "") else None)
        page.on("response", lambda r: problems.append(f"request answered {r.status}: {urlsplit(r.url).path}")
                if r.status >= 400 and urlsplit(r.url).netloc == host and (r.status, urlsplit(r.url).path) not in expected
                else None)
        try:
            if name in SITE:
                path, sel = SITE[name]
                await page.goto(base + path, wait_until="domcontentloaded", timeout=wait_ms)
                await page.wait_for_function(READY_JS, arg=[None, sel], timeout=wait_ms)
            else:
                hash_, section, sel = PROFILE[name]
                run = hash_.endswith("/")
                await page.goto(f"{base}/u/{slug}{'' if run else hash_}", wait_until="domcontentloaded", timeout=wait_ms)
                if run:
                    await page.wait_for_function("window.DATA && DATA.runsData && DATA.runsData.length", timeout=wait_ms)
                    ts = await page.evaluate(PICK_JS, name == "multi-run")
                    if ts is None:
                        return problems + [f"no {name} to open in {slug}'s runs"]
                    await page.evaluate("h => { location.hash = h; }", f"{hash_}{ts}")
                await page.wait_for_function(READY_JS, arg=[section, sel], timeout=wait_ms)
            await page.wait_for_timeout(300)   # lets what the content starts (images, a late error) report
            wide, room = await page.evaluate(WIDTH_JS)
            if wide > room + 1:
                problems.append(f"scrolls sideways: {wide} wide in {room}")
        except Exception as e:  # noqa: BLE001
            text = str(e).splitlines()[0][:160]
            problems.append("main content never showed" if "wait_for_function" in text else f"did not load: {text}")
        return list(dict.fromkeys(problems))
    finally:
        await ctx.close()


async def check(base, slug, pages, wait_ms) -> list:
    from playwright.async_api import async_playwright
    async with async_playwright() as p:
        browser = await p.chromium.launch()
        gate = asyncio.Semaphore(4)

        async def one(name, size):
            async with gate:
                return [f"FAIL {size} {name}: {x}" for x in await check_one(browser, base, slug, name, size, wait_ms)]
        try:
            results = await asyncio.gather(*(one(n, s) for n in pages for s in SIZES))
        finally:
            await browser.close()
    return [line for lines in results for line in lines]


def profile_slug(base: str, live: bool) -> str:
    """The pinned profile; on live, another one if it is gone (structure is all that is read)."""
    if not live:
        return OVERFLOW_PROFILE
    with urllib.request.urlopen(base + "/users/_index.json.gz", timeout=20) as r:
        body = r.read()
    if body[:2] == b"\x1f\x8b":
        body = gzip.decompress(body)
    slugs = [p["slug"] for p in json.loads(body)["players"]]
    return OVERFLOW_PROFILE if OVERFLOW_PROFILE in slugs else slugs[0]


def local_server(build: bool):
    if not (ROOT / "local_data" / "users").is_dir():
        common = subprocess.run(["git", "-C", str(ROOT), "rev-parse", "--path-format=absolute", "--git-common-dir"],
                                capture_output=True, text=True, check=True).stdout.strip()
        os.environ.setdefault("SMS_LOCAL_USERS", str(Path(common).parent / "local_data" / "users"))
    if build:
        p = subprocess.run([sys.executable, str(ROOT / "build_site.py")], cwd=ROOT, capture_output=True, text=True,
                           encoding="utf-8", errors="replace")
        if p.returncode:
            raise RuntimeError(f"the build failed: {(p.stderr or p.stdout).strip()[-600:]}")
    return start_server()


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Light check of the pages a change touches (see the file's top).")
    ap.add_argument("--live", action="store_true", help="check the live site")
    ap.add_argument("--base", help="check this address instead (a preview already running)")
    ap.add_argument("--range", help="git range whose changed files pick the pages (default: this branch and its edits)")
    ap.add_argument("--pages", help="comma list, instead of picking from the changed files")
    ap.add_argument("--no-build", action="store_true", help="serve dist/ as it is")
    args = ap.parse_args(argv)
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(errors="replace")
    start, proc = time.monotonic(), None
    try:
        pages = args.pages.split(",") if args.pages else pages_for(changed_files(args.range))
        unknown = [p for p in pages if p not in PROFILE and p not in SITE]
        if unknown:
            print(f"page check: unknown page(s) {', '.join(unknown)}")
            return 2
        base = args.base or (LIVE if args.live else None)
        if not base:
            proc, base = local_server(build=not args.no_build)
        built = time.monotonic() - start
        slug = profile_slug(base, args.live) if any(p in PROFILE for p in pages) else ""
        fails = asyncio.run(check(base, slug, pages, 20000 if args.live else 10000))
    except (Exception, SystemExit) as e:  # noqa: BLE001 -- preview_server exits; no verdict is not a pass
        print(f"page check could not run: {type(e).__name__}: {str(e)[:600]}")
        return 2
    finally:
        stop_server(proc)
    for line in fails:
        print(line)
    print(f"page check: {', '.join(pages)} at phone and desktop width, {len(fails)} failure(s) "
          f"({time.monotonic() - start:.0f} s, of which build and server {built:.0f} s)")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
