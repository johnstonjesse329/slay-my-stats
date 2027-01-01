"""
Light page check for releases: the few pages a change touches, at one phone and one desktop width.

    python tools/page_check.py                          # build this checkout, serve it here, check it
    python tools/page_check.py --live --range A..B      # the live site (tools/golive.py runs this)
    python tools/page_check.py --pages cards,relics     # name the pages yourself

Fails a page on: it does not answer 200; a script error or console error; a request to the site that fails or
answers 400 or more; its main content never shows; it scrolls sideways. Requests to other hosts are never
answered, so a page that waits for one before drawing does not show. Values on the page are not read.
Also a name or stat that is cut off, spills out of its box or runs into the next table cell, by the rules of
tools/check_overflow.py (its TARGETS); on Relics every name in relic_data.json (the main checkout's, else this
one's) is tried in the name column, and a table with no name to try them in is a failure. A selector that matches
nothing is not. With no names to read from either file, the relic names are not checked.

Pages: the front page, plus what the changed files can change (tools/ui_checks.py's table), FALLBACK when a
changed file can change anything or nothing tells, MAX_PAGES at most. Local runs compare with origin/main.

--live with --range first waits (VERSION_WAIT_S at most) until the front page carries this checkout's site code
(build_site.site_code()). The browser checks then get DEADLINE_S; a page not finished by then is not checked.
On --live a page that stalls (STALLS) is tried once more and the second result counts.

It does not catch: wrong numbers or text, anything else that only looks wrong, cut-off text outside TARGETS,
elements left outside the window without sideways scroll, squeezed icons, pages or tabs outside the list,
tabs, filters, pop-ups and taps, other widths, WebKit or Firefox, signed-in views, uploads; an upload script that
never runs (signed out it draws nothing on the Upload page); the feedback notes (signed out there is only the
sign-in button, and the local preview has no feedback service, so only that the board was built); an old version
still being served when the release changed no site code (pages' own text, data, the Lambda).

Exit 0 clean, 1 a page failed, 2 the check, or part of it, could not run.
"""
import argparse
import asyncio
import fnmatch
import gzip
import json
import os
import re
import subprocess
import sys
import time
import urllib.request
from pathlib import Path
from urllib.parse import urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parent))
import ui_checks                                                   # noqa: E402
import check_overflow                                              # noqa: E402  the rules for cut-off names
from preview_server import ROOT, OVERFLOW_PROFILE, start_server, stop_server   # noqa: E402

LIVE = "https://slay-my-stats.com"
SIZES = {"phone": dict(viewport={"width": 390, "height": 844}, device_scale_factor=1, is_mobile=True, has_touch=True),
         "desktop": dict(viewport={"width": 1920, "height": 1080})}
MAX_PAGES = 6
DEADLINE_S = 40
VERSION_WAIT_S = 30
STALLS = ("did not load", "main content never showed")
FALLBACK = ("home", "overview", "solo-run", "cards")
# Hand-written pages and their scripts, which ui_checks' table leaves out.
OWN_FILES = {"site/upload.js": ("upload",), "site/upload.css": ("upload",), "site/feedback.js": ("feedback",),
             "site/whats-new.js": ("whats-new",), "site/whats-new/*": ("whats-new",),
             **{f"site/pages/{p}.html": (p,) for p in ui_checks.SITE_PAGES if p != "home"}}
# What shows that a page's main content is there. A player page also needs its section marked ready (js/page-nav.js).
PROFILE = {"overview": ("#overview", "#page-overview", ".asc-card"), "runs": ("#detail", "#page-detail", ".rh-date"),
           "solo-run": ("#detail/", "#page-detail", ".rh-date"), "multi-run": ("#detail/", "#page-detail", ".rh-date"),
           "partners": ("#partners", "#page-partners", None), "cards": ("#cards", "#page-cards", None),
           "relics": ("#relics", "#page-relics", ".relics-name"), "events": ("#events", "#page-events", None),
           "seeds": ("#seeds", "#page-seeds", "#seeds-table tr.seed-row")}
# The front page's content arrives in pieces after its hero (site/boot.js showFinder), so all of these must show.
HOME = (".hero-copy", ".site-cards .card .value", ".recent-uploads a", ".showcase-op .opb-tile")
# "host >>> selector" looks inside the host's shadow root (site/feedback.js draws the board there).
SITE = {"home": ("/", HOME), "players": ("/players", ".rs-name"), "op-runs": ("/op-runs", ".opb-tile"),
        "hall-of-fame": ("/hall-of-fame", ".hof-top > h2"), "about": ("/about", ".about-sec"),
        "upload": ("/upload", ".upload-primary"), "whats-new": ("/whats-new", ".site-page article"),
        "feedback": ("/feedback", "#feedback-board-host >>> #board-sign-in"), "tips": ("/tips", "#tips > *")}
# Answers of 400 or more that a healthy page gets: (status, path). Signed out, and what the local preview lacks.
EXPECTED = {(401, "/auth/me"), (401, "/auth/feedback"), (403, "/users/_versions.json.gz")}
PREVIEW_LACKS = {(404, "/auth/feedback"), (404, "/auth/reactions")}
PREVIEW_SHOWS = {"feedback": "#feedback-board-host >>> #board-body"}   # no sign-in answer there to draw the button

READY_JS = """([section, sel]) => {
  const vis = e => !!e && e.getClientRects().length > 0;
  if (section) {
    const s = document.querySelector(section);
    if (!vis(s) || !s.hasAttribute('data-ready') || s.innerText.trim().length <= 20) return false;
  }
  const found = one => {
    const [outer, inner] = one.split(' >>> ');
    const root = inner ? document.querySelector(outer)?.shadowRoot : document;
    return !!root && [...root.querySelectorAll(inner || outer)].some(vis);
  };
  return !sel || [].concat(sel).every(found);
}"""
PICK_JS = """multi => {
  const runs = DATA.runsData.filter(r => r.char && (r.timeline || []).length > 10 &&
    (multi ? r.mp && r.coop && r.coop.with.length : !r.mp && !r.coop));
  return runs.length ? Math.max(...runs.map(r => r.ts)) : null;
}"""
WIDTH_JS = "() => [document.documentElement.scrollWidth, document.documentElement.clientWidth]"
CUT = re.compile(r"cut off:|spills|runs into the next cell")   # of what check_overflow.PAGE_JS reports


def main_checkout() -> Path:
    common = subprocess.run(["git", "-C", str(ROOT), "rev-parse", "--path-format=absolute", "--git-common-dir"],
                            capture_output=True, text=True, check=True).stdout.strip()
    return Path(common).parent


def relics_to_try() -> list:
    """Every relic name, from the main checkout's data first: a release worktree's untracked copy goes stale."""
    roots = [ROOT]
    try:
        roots.insert(0, main_checkout())
    except (OSError, subprocess.CalledProcessError):
        pass
    for root in roots:
        try:
            names = check_overflow.relic_names(root)
        except (OSError, ValueError, AttributeError):
            continue
        if names:
            return names
    return []


async def cut_names(page, name) -> list:
    """The names this page shows cut off."""
    labels = {t[0] for t in check_overflow.TARGETS}   # its page-wide findings have other labels
    cfg = {"section": None, "minText": 0, "expect": [], "ellipsis": check_overflow.ELLIPSIS_OK,
           "icons": ":not(*)"}   # matches nothing: squeezed icons are not reported here
    found = await page.evaluate(check_overflow.PAGE_JS, [[list(t) for t in check_overflow.TARGETS], cfg])
    found = [f"{label}: {detail}" for label, detail in found if label in labels and CUT.search(detail)]
    if name != "relics":
        return found
    names = relics_to_try()   # none: check() says so; the table is still looked at
    bad = await page.evaluate(check_overflow.RELIC_NAMES_JS, names)
    if bad and not bad[0][1]:   # its answer when the table has no name to put them in
        found.append("no relic name to measure")
    elif bad:
        worst = ", ".join(f"{n!r} by {px}px" for n, px in sorted(bad, key=lambda b: -b[1])[:3])
        found.append(f"relic name clipped: {len(bad)} of {len(names)} relic names do not fit: {worst}")
    return found


def pages_for(changed, limit=MAX_PAGES) -> list:
    """The pages to check for these changed files (None: not known); limit None: all of them, uncut."""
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
    return list(dict.fromkeys(wanted))[:limit]


def changed_files(rng: str) -> list | None:
    def git(*args):
        p = subprocess.run(["git", "-C", str(ROOT), *args], capture_output=True, text=True, encoding="utf-8")
        return p.stdout.splitlines() if p.returncode == 0 else None
    if rng:
        return git("diff", "--name-only", rng)
    base = git("merge-base", "origin/main", "HEAD")
    return ui_checks.changed_since(base[0], ROOT) if base else None   # uncommitted and untracked files too


async def check_one(browser, base, slug, name, size, wait_ms) -> list:
    """The problems of one page at one size."""
    ctx = await browser.new_context(**SIZES[size])
    problems = []
    host = urlsplit(base).netloc
    preview = host.startswith(("127.0.0.1", "localhost"))
    expected = EXPECTED | (PREVIEW_LACKS if preview else set())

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
                sel = PREVIEW_SHOWS.get(name, sel) if preview else sel
                await page.goto(base + path, wait_until="commit", timeout=wait_ms)
                await page.wait_for_function(READY_JS, arg=[None, sel], timeout=wait_ms)
            else:
                hash_, section, sel = PROFILE[name]
                run = hash_.endswith("/")
                await page.goto(f"{base}/u/{slug}{'' if run else hash_}", wait_until="commit", timeout=wait_ms)
                if run:
                    await page.wait_for_function("window.DATA && DATA.runsData && DATA.runsData.length", timeout=wait_ms)
                    ts = await page.evaluate(PICK_JS, name == "multi-run")
                    if ts is None:
                        return problems + [f"no {name} to open in {slug}'s runs"]
                    await page.evaluate("h => { location.hash = h; }", f"{hash_}{ts}")
                await page.wait_for_function(READY_JS, arg=[section, sel], timeout=wait_ms)
            try:   # the deferred scripts run, so their errors are heard; a held one does not fail shown content
                await page.wait_for_load_state("domcontentloaded", timeout=min(3000, wait_ms))
            except Exception:  # noqa: BLE001
                pass
            await page.wait_for_timeout(300)   # lets what the content starts (images, a late error) report
            wide, room = await page.evaluate(WIDTH_JS)
            if wide > room + 1:
                problems.append(f"scrolls sideways: {wide} wide in {room}")
            problems += await cut_names(page, name)
        except Exception as e:  # noqa: BLE001
            text = str(e).splitlines()[0][:160]
            problems.append("main content never showed" if "wait_for_function" in text else f"did not load: {text}")
        return list(dict.fromkeys(problems))
    finally:
        await ctx.close()


async def check(base, slug, pages, wait_ms, deadline_s=DEADLINE_S, retry=False) -> tuple:
    """(FAIL lines, "size page" not finished in time). Each is printed as soon as it is known."""
    from playwright.async_api import async_playwright
    end = time.monotonic() + deadline_s
    fails, unchecked, first = [], [], {}
    if "relics" in pages and not relics_to_try():
        unchecked.append("relic names")
        print("not checked: relic names (no relic_data.json with names in the main checkout or this one)", flush=True)

    def report(name, size, found):
        for x in found:
            fails.append(f"FAIL {size} {name}: {x}")
            print(fails[-1], flush=True)
    async with async_playwright() as p:
        browser = await p.chromium.launch()
        gate = asyncio.Semaphore(4)

        async def one(name, size):
            async with gate:
                found = await check_one(browser, base, slug, name, size, wait_ms)
                if retry and any(x.startswith(STALLS) for x in found):
                    first[f"{size} {name}"] = (name, size, found)   # stands if the deadline cuts the second try
                    found = await check_one(browser, base, slug, name, size, wait_ms)
                report(name, size, found)
        try:
            tasks = {asyncio.create_task(one(n, s)): f"{s} {n}" for n in pages for s in SIZES}
            done, late = await asyncio.wait(tasks, timeout=max(0, end - time.monotonic())) if tasks else ((), ())
            for t, what in tasks.items():
                if t in late:
                    t.cancel()
                    if what in first:
                        report(*first[what])
                        continue
                    unchecked.append(what)
                    print(f"not checked: {what} (over the {deadline_s} s deadline)", flush=True)
            await asyncio.gather(*late, return_exceptions=True)
            for t in done:
                t.result()
        finally:
            await browser.close()
    return fails, unchecked


def fetch(url: str, timeout: float) -> bytes:
    with urllib.request.urlopen(url, timeout=timeout) as r:
        body = r.read()
    return gzip.decompress(body) if body[:2] == b"\x1f\x8b" else body


def local_code() -> str:
    """The site code a build of this checkout stamps on its pages."""
    sys.path.insert(0, str(ROOT))
    import build_site
    return build_site.site_code()


def wait_for_version(base: str, want: str, limit: float = VERSION_WAIT_S, pause: float = 3) -> str | None:
    """None once the front page carries site code `want`; else what it last carried, after `limit` seconds."""
    end = time.monotonic() + limit
    while True:
        try:
            m = re.search(rb'name="site-code" content="([0-9a-f]+)"', fetch(base + "/", max(1, min(5, end - time.monotonic()))))
            served = m.group(1).decode() if m else "no site code"
        except OSError as e:
            served = f"no answer ({type(e).__name__})"
        if served == want:
            return None
        if time.monotonic() + pause >= end:
            return served
        time.sleep(pause)


def profile_slug(base: str, live: bool) -> str:
    """The pinned profile; on live, another one if it is gone (structure is all that is read)."""
    if not live:
        return OVERFLOW_PROFILE
    slugs = [p["slug"] for p in json.loads(fetch(base + "/users/_index.json.gz", 10))["players"]]
    return OVERFLOW_PROFILE if OVERFLOW_PROFILE in slugs else slugs[0]


def local_server(build: bool):
    if not (ROOT / "local_data" / "users").is_dir():
        os.environ.setdefault("SMS_LOCAL_USERS", str(main_checkout() / "local_data" / "users"))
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
        cut = []
        if args.pages:
            pages = args.pages.split(",")
        else:
            wanted = pages_for(changed_files(args.range), None)
            pages, cut = wanted[:MAX_PAGES], wanted[MAX_PAGES:]
        unknown = [p for p in pages if p not in PROFILE and p not in SITE]
        if unknown:
            print(f"page check: unknown page(s) {', '.join(unknown)}")
            return 2
        if cut:
            print(f"touched but not checked: {', '.join(cut)}", flush=True)
        base = args.base or (LIVE if args.live else None)
        if not base:
            proc, base = local_server(build=not args.no_build)
        built = time.monotonic() - start
        if args.live and args.range:
            want = local_code()
            served = wait_for_version(base, want)
            if served:
                print(f"page check: the new version could not be checked: live serves {served}, not {want}")
                return 2
        slug, skipped = "", []
        if any(p in PROFILE for p in pages):
            try:
                slug = profile_slug(base, args.live)
            except Exception as e:  # noqa: BLE001 -- the site pages need no player
                skipped = [p for p in pages if p in PROFILE]
                pages = [p for p in pages if p not in PROFILE]
                print(f"not checked: {', '.join(skipped)} (the player index could not be read: "
                      f"{type(e).__name__}: {str(e)[:200]})", flush=True)
        fails, late = asyncio.run(check(base, slug, pages, 20000 if args.live else 10000, retry=args.live))
    except (Exception, SystemExit) as e:  # noqa: BLE001 -- preview_server exits; no verdict is not a pass
        print(f"page check could not run: {type(e).__name__}: {str(e)[:600]}")
        return 2
    finally:
        stop_server(proc)
    missed = len(late) + len(skipped) * len(SIZES)
    print(f"page check: {', '.join(pages) or 'no pages'} at phone and desktop width, {len(fails)} failure(s), "
          f"{missed} not checked ({time.monotonic() - start:.0f} s, of which build and server {built:.0f} s)")
    return 1 if fails else 2 if missed else 0


if __name__ == "__main__":
    sys.exit(main())
