"""
Browser check for repeat visits to a run link (/u/<slug>#detail/<ts>) at phone size: a month file the browser kept
must not be downloaded again, and a changed one must. Local only: it starts its own preview server with
tools/stall_server.mjs (TLS HTTP/2, as production serves the files) in front of it, on a copy of one profile.

    python tools/check_run_link.py                       # about 20 s
    python tools/check_run_link.py --dist DIR --report   # measure another build, no pass/fail

Needs dist/ (python build_site.py), node, cryptography, and Playwright with Chromium and WebKit (infra/.venv). The
profiles are those of tools/check_month_stall.py. The run is the newest solo run of the newest month that has one.

In Chromium and in WebKit (iPhone 14), each with a persistent context on a temp folder (WebKit keeps no HTTP cache
in a normal one): visit 1 downloads each month once; visit 2 (the tab leaves to about:blank and opens the link again)
sends one HEAD per month and downloads none; then the run's month changes behind the same address, and visit 3
downloads that month only and shows the new contents. A download is a GET that reaches the server, and its bytes are
the file's.

Visits are fresh navigations because of what was measured in Playwright's WebKit: with page.reload(), the second
reload downloaded the catalog again (a file kept for good) in 12 of 12 runs, and in 6 of 6 after waiting for network
idle and 3 s more. Opening the link again (same tab, new tab or restarted browser) did so in 0 of 39.

Should an engine still download the catalog on a repeat visit, it starts over in a new folder, up to three times. If
WebKit's third try does too, what its cache kept on a visit that did says nothing, so that visit's download counts
and bytes are not judged, only what the page controls, and the output says so: one HEAD per month, every month GET at
the ?v=<ETag of the current file> address, unchanged months at the same address as on visit 1, and on visit 3 the new
contents. A repeat visit that did not download the catalog again is judged in full. Both engines take the
throwaway certificate and keep what they fetch over it (WebKit with its certificate errors ignored).

Chromium runs on a shaped link (10000 kbit/s, 100 ms latency) with the CPU slowed 4x and each visit is timed. The
counts and bytes are the test; the time limits (first 20 s, repeat 12 s) are a wide backstop that a busy machine
stays inside. Exit 1 on any failure, 2 when it cannot run, 0 when clean.
"""
import argparse
import asyncio
import collections
import gzip
import hashlib
import json
import os
import shutil
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from check_month_stall import (ERROR_TEXT, choose_profile, make_certificate, start_stall,   # noqa: E402
                               stop_stall, users_dir, wait_done)
from preview_server import ROOT, start_server, stop_server   # noqa: E402

ENGINES = ("chromium", "webkit")
DEVICE = "iPhone 14"
SHAPED = {"kbps": 10000, "latencyMs": 100}   # Chromium only: the timed engine
CPU_SLOWDOWN = 4
CAP_S = 45
ATTEMPTS = 3   # for an engine that drops its cache
FIRST_MAX_MS, REPEAT_MAX_MS = 20_000, 12_000
NEW_SEED = "MONTH_B"

# When the run is really drawn: its header has height, the address names it and its map nodes exist. data-ready is
# no use here, being set while an older game build's data is still loading.
WATCH_JS = """
window.__done = null;
setInterval(() => {
  if (window.__done) return;
  const head = document.querySelector('#detail-content #detail-run-header');
  if ((document.body && document.body.textContent || '').includes(%s))
    window.__done = { kind: 'error', ms: Math.round(performance.now()) };
  else if (head && head.getBoundingClientRect().height > 0 && location.hash.split('/')[1] === '%d'
      && document.querySelector('#detail-content .node-card'))
    window.__done = { kind: 'run', ms: Math.round(performance.now()) };
}, 50);
"""
SEED_JS = """() => (document.querySelector('#detail-run-header .rh-seed') || {}).textContent || ''"""


def month_path(users, slug, month):
    return users / slug / f"{month}.json.gz"


def pick_run(users, profile):
    """(month, run) of the newest solo run in the profile's newest month that has one."""
    for month in sorted(profile["months"], reverse=True):
        runs = json.load(gzip.open(month_path(users, profile["slug"], month)))["runs"]
        solo = [r for r in runs if not r.get("mp") and r.get("seed") and r.get("timeline")]
        if solo:
            return month, max(solo, key=lambda r: r["ts"])
    raise RuntimeError(f"{profile['slug']} has no solo run with a seed and timeline in any month; "
                       "pick another with --profile")


def copy_profile(users, slug, to):
    """A copy of the local profiles holding one player's months, so a month can be changed."""
    to.mkdir()
    for path in [*users.glob("_*.json.gz"), users / f"{slug}.json.gz"]:
        shutil.copy2(path, to / path.name)
    shutil.copytree(users / slug, to / slug)


def change_month(path, ts):
    doc = json.load(gzip.open(path))
    for run in doc["runs"]:
        if run["ts"] == ts:
            run["seed"] = NEW_SEED
    path.write_bytes(gzip.compress(json.dumps(doc).encode()))


def month_sizes(users, profile):
    return {m: month_path(users, profile["slug"], m).stat().st_size for m in profile["months"]}


def month_etags(users, profile):
    """The ETag stall_server.mjs gives each month file as it is now."""
    return {m: hashlib.md5(month_path(users, profile["slug"], m).read_bytes()).hexdigest() for m in profile["months"]}


async def run_engine(p, engine, users, profile, month, ts, common, work):
    log, control = work / "months.jsonl", work / "catalog.txt"
    log.write_text("")
    control.write_text("")
    original = month_path(users, profile["slug"], month).read_bytes()
    options = {**common, "log": str(log), "controlLog": str(control), **(SHAPED if engine == "chromium" else {})}
    proc, port = start_stall(options)
    ctx = None
    try:
        device = dict(p.devices[DEVICE])
        device.pop("default_browser_type", None)
        if engine == "chromium":
            # The pinned key makes the certificate count as good, so Chromium caches what it fetches. No host
            # but this machine resolves.
            device["args"] = [f"--ignore-certificate-errors-spki-list={common['spki']}",
                              "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1"]
        else:
            device["ignore_https_errors"] = True
        ctx = await getattr(p, engine).launch_persistent_context(str(work / "profile"), **device)
        await ctx.add_init_script(WATCH_JS % (json.dumps(ERROR_TEXT), ts))
        page = ctx.pages[0] if ctx.pages else await ctx.new_page()
        if engine == "chromium":
            cdp = await ctx.new_cdp_session(page)
            await cdp.send("Emulation.setCPUThrottlingRate", {"rate": CPU_SLOWDOWN})
        visits, logged, kept = [], 0, 0
        for n in range(3):
            if n == 2:
                change_month(month_path(users, profile["slug"], month), ts)
            if n:   # a fresh visit: the link alone would only move within the same document
                await page.goto("about:blank")
            await page.goto(f"https://127.0.0.1:{port}/u/{profile['slug']}#detail/{ts}",
                            wait_until="commit", timeout=CAP_S * 1000)
            done = await wait_done(page, CAP_S)
            await asyncio.sleep(0.5)   # answered requests reach the server's log
            lines = [json.loads(x) for x in log.read_text().splitlines()]
            new, logged = lines[logged:], len(lines)
            asked = len(control.read_text().splitlines())
            catalog, kept = asked - kept, asked
            gets = [x for x in new if x["method"] == "GET"]
            visits.append({**done,
                           "seed": await page.evaluate(SEED_JS),
                           "gets": dict(sorted(collections.Counter(x["month"] for x in gets).items())),
                           "heads": dict(sorted(collections.Counter(x["month"] for x in new
                                                                    if x["method"] == "HEAD").items())),
                           "answers": dict(collections.Counter(f"{x['method']} {x['outcome']}" for x in new)),
                           "bytes": sum(x["bytes"] for x in gets),
                           "catalog": catalog,
                           "urls": [(x["month"], x["url"]) for x in gets],
                           "sizes": month_sizes(users, profile),
                           "etags": month_etags(users, profile)})
        return visits
    finally:
        try:
            if ctx:
                await ctx.close()
        finally:
            stop_stall(proc)
            month_path(users, profile["slug"], month).write_bytes(original)


def cache_dropped(visits):
    """A repeat visit downloaded the catalog, a file kept for good."""
    return any(v["catalog"] for v in visits[1:])


def judge(engine, visits, month, seed):
    """The failures of one engine's three visits."""
    first = dict(visits[0]["urls"])
    fails = []
    once = dict.fromkeys(sorted(visits[0]["sizes"]), 1)
    want_gets = (once, {}, {month: 1})
    for n, (v, gets) in enumerate(zip(visits, want_gets), 1):
        where = f"{engine} visit {n}"
        # See the module docstring. A visit that lost its cache stored the files again, so the next is judged anew.
        by_page = engine == "webkit" and n > 1 and v["catalog"] > 0
        if v["kind"] != "run":
            fails.append(f"{where}: the run was not drawn ({v['kind']})")
            continue
        if by_page:
            for m, url in v["urls"]:
                if not url.endswith(f".json.gz?v={v['etags'][m]}"):
                    fails.append(f"{where}: {m} downloaded from {url}, not the ?v=<ETag> of the current file")
                elif (n == 2 or m != month) and url != first.get(m):
                    fails.append(f"{where}: {m} is unchanged but its address differs from visit 1: {url}")
        if not by_page:
            if v["gets"] != gets:
                fails.append(f"{where}: should download {gets or 'nothing'}, downloaded {v['gets'] or 'nothing'}")
            size = sum(v["sizes"][m] * count for m, count in gets.items())
            if v["bytes"] != size:
                fails.append(f"{where}: {v['bytes']} bytes of month files, expected {size}")
        if n > 1 and v["heads"] != once:
            fails.append(f"{where}: should send one HEAD per month, sent {v['heads'] or 'none'}")
        shown = NEW_SEED if n == 3 else seed
        if not v["seed"].endswith(shown):
            fails.append(f"{where}: the header shows '{v['seed']}', expected seed {shown}")
        limit = FIRST_MAX_MS if n == 1 else REPEAT_MAX_MS
        if engine == "chromium" and v["ms"] > limit:
            fails.append(f"{where}: took {v['ms']} ms, limit {limit}")
    return fails


async def run_all(users, profile, month, ts, common, work):
    from playwright.async_api import async_playwright
    async with async_playwright() as p:
        results = {}
        for engine in ENGINES:   # one after the other: both change the same file, and Chromium is timed
            for attempt in range(1, ATTEMPTS + 1):
                folder = work / f"{engine}-{attempt}"
                folder.mkdir()
                results[engine] = await run_engine(p, engine, users, profile, month, ts, common, folder)
                if attempt == ATTEMPTS or not cache_dropped(results[engine]):
                    break
                print(f"check_run_link: {engine} downloaded the catalog again on a repeat visit (its cache was "
                      f"dropped), starting over ({attempt + 1} of {ATTEMPTS})", flush=True)
        return results


def main():
    ap = argparse.ArgumentParser(description="Check repeat visits to a run link (local only).")
    ap.add_argument("--dist", type=Path, help="serve this build's files instead of dist/")
    ap.add_argument("--profile", help="profile slug (default: as tools/check_month_stall.py)")
    ap.add_argument("--report", action="store_true", help="measure only, no pass/fail")
    args = ap.parse_args()
    if args.dist and not (args.dist / "index.html").is_file():
        print(f"check_run_link: no build in {args.dist}", file=sys.stderr)
        return 2
    if not (ROOT / "dist" / "index.html").is_file():
        print("check_run_link: no dist/ here; run python build_site.py first", file=sys.stderr)
        return 2
    if not shutil.which("node"):
        print("check_run_link: node is not on PATH", file=sys.stderr)
        return 2
    try:
        import cryptography   # noqa: F401
        import playwright     # noqa: F401
    except ImportError:
        print("check_run_link: Playwright or cryptography is missing (use infra/.venv/Scripts/python)", file=sys.stderr)
        return 2

    started, proc, work = time.time(), None, Path(tempfile.mkdtemp(prefix="smst-runlink-"))
    try:
        source = users_dir()
        os.environ["SMS_LOCAL_USERS"] = str(source)
        profile = choose_profile(source, args.profile)
        users = work / "users"
        copy_profile(source, profile["slug"], users)
        os.environ["SMS_LOCAL_USERS"] = str(users)   # the preview server serves the copy
        month, run = pick_run(users, profile)
        cert, key, spki = make_certificate(work)
        proc, base = start_server()
        common = {"upstream": base, "cert": str(cert), "key": str(key), "spki": spki,
                  "overlay": str(args.dist.resolve()) if args.dist else None}
        results = asyncio.run(run_all(users, profile, month, run["ts"], common, work))
    except (Exception, SystemExit) as exc:   # no verdict: not a pass
        print(f"check_run_link: could not finish ({type(exc).__name__}): {str(exc)[:400]}", file=sys.stderr)
        return 2
    finally:
        stop_server(proc)
        shutil.rmtree(work, ignore_errors=True)

    print(f"profile {profile['slug']}: {len(profile['months'])} months, {profile['bytes']} bytes; "
          f"run {run['ts']} in {month}")
    failed = 0
    for engine, visits in results.items():
        for n, v in enumerate(visits, 1):
            took = f"{v['ms']} ms" if v["ms"] is not None else "never"
            print(f"{engine:8} visit {n}: {v['kind']} {took:>9}  HEAD {sum(v['heads'].values())}  "
                  f"GET {sum(v['gets'].values())}  {v['bytes']:>7} bytes  catalog {v['catalog']}  "
                  + ", ".join(f"{k} x{c}" for k, c in sorted(v["answers"].items())))
        if not args.report and engine == "webkit" and cache_dropped(visits):
            print(f"check_run_link: FALLBACK for {engine}: its cache was dropped on every try, so it is judged on "
                  "HEADs, download addresses and contents on those visits, not on what they downloaded again")
        for why in [] if args.report else judge(engine, visits, month, run["seed"]):
            failed += 1
            print(f"FAIL {why}")
    if not args.report:
        print(f"time limits in Chromium: first {FIRST_MAX_MS} ms, repeat {REPEAT_MAX_MS} ms")
    print(f"check_run_link: {'measured' if args.report else f'{failed} failed'} ({time.time() - started:.0f} s)")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
