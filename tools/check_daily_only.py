"""Guard for the profile default mode filter (UI/UX D2): a profile with no Standard or Dread run opens on
the modes it does have, not on "0 of N runs" and an Overview of dashes.

    infra/.venv/Scripts/python tools/check_daily_only.py [--port 8406]

Builds two throwaway profiles from one month of the first local profile: the same runs all set to
`daily` (must open with every run counted), and the unchanged runs (must keep the Standard + Dread
default). Starts tools/serve_site.py on the port against the throwaway folder, so it needs no network and
touches nothing in local_data. Needs dist built (python build_site.py). Exits 1 on any failure.
"""
import argparse
import gzip
import json
import os
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(Path(__file__).resolve().parent))
from preview_server import start_server   # noqa: E402  (a server on a port it binds itself)


def write(path, doc):
    path.parent.mkdir(parents=True, exist_ok=True)
    with gzip.open(path, "wt", encoding="utf-8") as f:
        json.dump(doc, f)


def source_month():
    users = Path(os.environ.get("SMS_LOCAL_USERS") or ROOT / "local_data" / "users")
    for summary in sorted(users.glob("*.json.gz")):
        if summary.name.startswith("_"):
            continue
        folder = users / summary.name[:-len(".json.gz")]
        for month in sorted(folder.glob("????-??.json.gz"), reverse=True):
            with gzip.open(month, "rt", encoding="utf-8") as f:
                doc = json.load(f)
            runs = [r for r in doc.get("runs", []) if isinstance(r, dict) and r.get("mode", "standard") == "standard"]
            if len(runs) >= 5:
                with gzip.open(summary, "rt", encoding="utf-8") as f:
                    head = json.load(f)
                return head, month.name[:-len(".json.gz")], doc, runs[:40]
    print(f"check_daily_only: cannot run: no profile month with 5 standard runs in {users}", file=sys.stderr)
    sys.exit(2)


def make_profile(root, slug, head, month, doc, runs, mode):
    out = [dict(r, mode=mode) if mode else dict(r) for r in runs]
    write(root / slug / f"{month}.json.gz", {**doc, "runs": out})
    summary = {**head, "name": slug, "months": {month: head["months"].get(month, {})},
               "tally": {month: head.get("tally", {}).get(month, {})}}
    write(root / f"{slug}.json.gz", summary)
    return len(out)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=0, help="preview port (default: the server picks a free one)")
    args = parser.parse_args()
    head, month, doc, runs = source_month()
    failures = []
    with tempfile.TemporaryDirectory() as tmp:
        users = Path(tmp) / "users"
        n = make_profile(users, "dailyonly", head, month, doc, runs, "daily")
        make_profile(users, "standardmix", head, month, doc, runs, None)
        env = dict(os.environ, SMS_LOCAL_USERS=str(users))
        if args.port:   # a port typed by a person: serve_site takes it over as it always did
            server = subprocess.Popen([sys.executable, str(ROOT / "tools" / "serve_site.py"), "--port", str(args.port)],
                                      cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            base = f"http://127.0.0.1:{args.port}"
            for _ in range(60):
                try:
                    urllib.request.urlopen(base + "/", timeout=2)
                    break
                except Exception:
                    time.sleep(0.5)
        else:
            server, base = start_server(env)
        try:
            with sync_playwright() as pw:
                browser = pw.chromium.launch()
                page = browser.new_page(viewport={"width": 1280, "height": 900})
                errors = []
                page.on("pageerror", lambda e: errors.append(str(e)))

                def open_profile(slug):
                    page.goto(f"{base}/u/{slug}#overview")
                    page.wait_for_function("typeof sharedFiltersLoaded !== 'undefined' && sharedFiltersLoaded", timeout=30000)
                    return page.evaluate("""() => ({
                        modes: [...sharedActiveModes].sort(),
                        summary: document.querySelector('#shared-filter-summary .filter-summary-text').textContent,
                        overview: overviewRuns().length })""")

                daily = open_profile("dailyonly")
                if daily["modes"] != ["daily"] or daily["overview"] != n or " of " in daily["summary"]:
                    failures.append(f"daily-only profile: expected modes ['daily'] and all {n} runs, got {daily}")
                mixed = open_profile("standardmix")
                if mixed["modes"] != ["dread", "standard"] or mixed["overview"] != n:
                    failures.append(f"standard profile: expected the Standard + Dread default, got {mixed}")
                failures += [f"page error: {e}" for e in errors]
                browser.close()
        finally:
            server.terminate()
            server.wait(10)
    if failures:
        print("check_daily_only: FAILED", file=sys.stderr)
        for f in failures:
            print("  " + f, file=sys.stderr)
        return 1
    print("check_daily_only: OK (daily-only profile opens on its own mode; a Standard profile keeps the default)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
