"""Guard: a profile opened with clean browser storage and no link state shows every run the server serves.

The class of bug: a default (a build left unticked, a hold, a filter) that hides runs the page was given.
Beta builds once started unticked, so a player on the Steam beta branch uploaded and saw nothing new. A beta
build is a normal build: the Runs list holds every run in DATA.runsData, and Overview counts every run of
the modes it covers.

This opens the newest month of a profile with extra fixture runs added in the browser's request (nothing on
disk or in a bucket changes): runs on a build flagged beta in builds.json, solo and multiplayer, modded and
vanilla, standard / dread / daily, on several dates. It then checks, with empty localStorage and no
#filters link:
  1. every build box is ticked,
  2. the Runs list, read page by page, holds exactly the run ids (ts) in DATA.runsData,
  3. Overview's run count equals the standard and Dread runs in DATA.runsData (the modes it opens on),
  4. a run tagged unverified (versionStatus) is listed and counted, and its page shows the "Unverified" tag until its version is in the published confirmed list,
  5. a saved filter from before the fix (every build but the beta ones, no version stamp) opens on all builds,
     and an explicit choice saved by the current version stays as chosen.

    infra/.venv/Scripts/python tools/browser_checks/test_default_view_shows_all_runs.py
Needs tools/serve_site.py on 8000 (or SMS_SITE) and a profile in local_data/users (SMS_LOCAL_USERS, SLUG).
"""
import copy
import gzip
import json
import os
import re
import sys
from pathlib import Path

from playwright.sync_api import sync_playwright

BASE = os.environ.get("SMS_SITE", "http://127.0.0.1:8000")
SLUG = os.environ.get("SLUG", "splitswigs")
BETA = "v0.999.0"
UNVERIFIED = "v0.998.0"
DAY = 86400


def fixture_runs(runs):
    """Extra runs copied from real ones: beta build x (solo, multi) x (vanilla, modded) x modes, on distinct days."""
    out = []
    base = max(r["ts"] for r in runs)
    n = 0
    for mp in (False, True):
        for modded in (False, True):
            for mode in ("standard", "dread", "daily"):
                n += 1
                r = copy.deepcopy(runs[n % len(runs)])
                r.update(ts=base + n * DAY * 3, build=BETA, mp=mp, mode=mode, won=bool(n % 2))
                r["mods"] = [{"id": "OtherMod", "version": "1"}] if modded else []
                r.pop("party", None)
                r["versionStatus"] = "unverified"  # a run is never hidden for an unconfirmed version
                out.append(r)
    # One more, on a build the index does not list and no snapshot covers: stored as unverified.
    r = copy.deepcopy(runs[0])
    r.update(ts=base + (n + 1) * DAY * 3, build=UNVERIFIED, mp=False, mode="standard", won=True, versionStatus="unverified")
    r["mods"] = []
    r.pop("party", None)
    out.append(r)
    return out


def main():
    errors = []
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_context(viewport={"width": 1440, "height": 1100}).new_page()
        page.on("pageerror", lambda e: errors.append(str(e)))

        def add_runs(route):
            if route.request.method == "HEAD":
                return route.fallback()
            resp = route.fetch()
            body = resp.json()
            body["runs"] = body["runs"] + fixture_runs(body["runs"])
            route.fulfill(status=200, content_type="application/json", body=json.dumps(body))

        def flag_beta(route):
            resp = route.fetch()
            body = resp.json()
            body.setdefault("builds", {})[BETA] = {**body["builds"]["v0.115.0"], "beta": True}
            route.fulfill(status=200, content_type="application/json", body=json.dumps(body))

        users = Path(os.environ.get("SMS_LOCAL_USERS", "local_data/users")) / SLUG
        newest = sorted(p.name[:7] for p in users.glob("????-??.json.gz"))[-1]
        page.route(re.compile(rf"/users/{SLUG}/{newest}\.json\.gz"), add_runs)
        page.route(re.compile(r"/builds(\.[0-9a-f]+)?\.json"), flag_beta)
        versions_list = {"confirmed": []}
        page.route(re.compile(r"/users/_versions\.json\.gz"), lambda route: route.fulfill(
            status=200, content_type="application/json", body=json.dumps(versions_list)))

        def load(clean=True):
            page.goto("about:blank")
            if clean:
                page.goto(BASE + "/")
                page.evaluate("localStorage.clear(); sessionStorage.clear()")
            page.goto(f"{BASE}/u/{SLUG}#overview")
            page.wait_for_selector(".pb-table", timeout=30000)
            page.wait_for_timeout(800)

        def runs_list_ts():
            page.evaluate("showPage('detail')")
            page.wait_for_selector(".detail-run-item", timeout=15000)
            seen = []
            for _ in range(200):
                seen += [int(x) for x in page.eval_on_selector_all(".detail-run-item", "els => els.map(e => e.dataset.ts)")]
                nxt = page.locator("#detail-runs-next")
                if not nxt.is_visible() or nxt.is_disabled():
                    break
                nxt.click()
            return seen

        load()
        assert page.evaluate("DATA.builds.includes('%s')" % BETA), "fixture beta build missing from DATA.builds"
        assert page.evaluate("(DATA.gameBuilds?.builds || {})['%s']?.beta === true" % BETA), "builds.json did not flag the fixture build as beta"
        unticked = page.evaluate("DATA.builds.filter(b => !sharedActiveBuilds.has(b))")
        assert not unticked, f"builds start unticked: {unticked}"
        boxes = page.evaluate("[...document.querySelectorAll('#shared-build-box input[type=checkbox], .build-box input[type=checkbox]')].filter(i => !i.checked).map(i => i.value)")
        assert not boxes, f"build boxes start unticked: {boxes}"

        served = page.evaluate("DATA.runsData.map(r => r.ts)")
        assert len(set(served)) == len(served), "two runs share a ts: the check cannot tell them apart"
        wanted_overview = page.evaluate("DATA.runsData.filter(r => ['standard','dread'].includes(r.mode || 'standard')).length")
        got_overview = page.evaluate("overviewRuns().length")
        assert got_overview == wanted_overview, f"Overview counts {got_overview} runs, the profile has {wanted_overview} standard/Dread runs"
        # the fixture's beta runs are in that count, not just the real ones
        beta_in_overview = page.evaluate("overviewRuns().filter(r => r.build === '%s').length" % BETA)
        assert beta_in_overview == 8, f"Overview holds {beta_in_overview} of the 8 standard/Dread beta fixture runs"

        listed = runs_list_ts()
        assert len(listed) == len(set(listed)), "a run is listed twice"
        missing, extra = sorted(set(served) - set(listed)), sorted(set(listed) - set(served))
        assert not missing and not extra, f"Runs list differs from DATA.runsData: hidden {missing[:5]}, not served {extra[:5]}"

        # An unverified run is listed (above) and its page carries the "Unverified" tag; a confirmed one does not.
        bad = page.evaluate("DATA.runsData.find(r => r.build === '%s').ts" % UNVERIFIED)
        good = page.evaluate("DATA.runsData.find(r => r.versionStatus !== 'unverified' && r.mode === 'standard' && !r.mp).ts")
        for ts, want, confirmed in ((bad, 1, []), (good, 0, []), (bad, 0, [UNVERIFIED])):
            versions_list["confirmed"] = confirmed   # the published list of confirmed versions
            page.goto("about:blank")
            page.goto(f"{BASE}/u/{SLUG}#detail/{ts}")
            page.wait_for_selector(".detail-run-header-bar", timeout=30000)
            page.wait_for_timeout(800)
            tags = page.eval_on_selector_all(".detail-run-header-bar .run-mode-tag", "els => els.map(e => e.textContent.trim())")
            assert tags.count("Unverified") == want, f"run {ts}: tags {tags}, wanted {want} Unverified (confirmed list {confirmed})"

        # A save from before the fix: every build but the beta ones, no version stamp.
        old = page.evaluate("({...currentSharedFilterState(), fv: undefined, allBuilds: false, builds: DATA.builds.filter(b => b !== '%s')})" % BETA)
        page.evaluate("s => localStorage.setItem('sts2_filter_prefs', JSON.stringify(s))", old)
        load(clean=False)
        page.evaluate("showPage('detail')")   # Overview keeps its own build ticks; the saved ones apply on the other pages
        assert page.evaluate("sharedActiveBuilds.has('%s')" % BETA), "an old saved default still unticks the beta build"
        # A choice made now (stamped) is kept: only the first build ticked.
        mine = page.evaluate("({...currentSharedFilterState(), allBuilds: false, builds: [DATA.builds[0]]})")
        page.evaluate("s => localStorage.setItem('sts2_filter_prefs', JSON.stringify(s))", mine)
        load(clean=False)
        page.evaluate("showPage('detail')")
        kept = page.evaluate("[[...sharedActiveBuilds].join(), DATA.builds[0], localStorage.getItem('sts2_filter_prefs')]")
        assert kept[0] == kept[1], f"an explicit build choice was not kept: {kept}"
        assert not errors, errors
        browser.close()
    print(f"PASS: clean storage shows all {len(served)} runs in the Runs list and {got_overview} in Overview, beta build included.")


if __name__ == "__main__":
    sys.exit(main())
