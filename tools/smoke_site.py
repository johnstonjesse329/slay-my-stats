"""
Smoke test for a deployed site: fetch the pages the way a first-time visitor's browser
would and fail on what leaves it blank or broken.

    python tools/smoke_site.py                       # https://slay-my-stats.com
    python tools/smoke_site.py gamma.slay-my-stats.com [--player SLUG]

tools/deploy.py runs it (without --player) after every site deploy. CloudFront takes a minute or two to finish
the invalidation, so a failing check is retried until --wait seconds pass (default 240)
before it counts.

What it checks, and why each one exists:
  - The home page and a player's page (any /u/ path serves index.html) answer 200.
  - Nothing in <head> that blocks rendering comes from another origin. A hung CDN request
    (Chart.js from jsdelivr, once) leaves the page blank until it times out, and a plain
    fetch can't see that, so this reads the markup instead.
  - Every script and stylesheet the page names answers 200 with a matching content type.
  - catalog.json parses. With --player SLUG, that player's page, summary and newest month
    file load too.

  - With Playwright installed (pip install playwright, then playwright install chromium), the
    home page and the player's page must show content within BROWSER_BUDGET seconds in a real
    browser while every request to another host is left hanging. That is the check that
    matters: it catches any third-party thing that can stop the page painting, not just the
    pattern above. Without Playwright it is skipped with a note (--browser makes that an error).

Set SMS_SMOKE_COOKIE to a signed gamma session for authenticated checks; this also checks that
unauthenticated pages, scripts and profile data redirect to sign-in.
With that cookie it also asks POST /auth/upload for one upload slot and requires a presigned POST back
(never used, so no run data is stored). That writes the rate-limit keys and a private analytics note.
When SMS_SMOKE_BUCKET names the data bucket (deploy sets it for gamma), the note's viewer address must
be a real address, not empty and not one of CloudFront's own: that is how a broken origin check shows
(every visitor then looks like one edge server and the per-address limit refuses them all).
A check that could not run is a problem too, starting "COULD NOT CHECK:": a 429 rate_limited answer (the
per-address hourly cap, IP_UPLOADS_PER_HOUR), a 429 cooldown that is still there after one retry, or
SMS_SMOKE_BUCKET set without boto3. When those are the only problems, it fails at once instead of retrying
for --wait. Any other non-200 fails as usual.
No Steam logins.
"""
from __future__ import annotations

import argparse
import gzip
import ipaddress
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from html.parser import HTMLParser

TYPES = {".js": "javascript", ".css": "text/css", ".json": "json", ".html": "text/html"}


SESSION_COOKIE = os.environ.get("SMS_SMOKE_COOKIE", "")


class SmokeError(Exception):
    pass


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def get(url: str, timeout: int = 30) -> tuple[int, dict, bytes]:
    headers = {"Accept-Encoding": "gzip", "User-Agent": "slay-my-stats-smoke/1"}
    if SESSION_COOKIE and urllib.parse.urlsplit(url).hostname == "gamma.slay-my-stats.com":
        headers["Cookie"] = "__Host-gamma=" + SESSION_COOKIE
    req = urllib.request.Request(url, headers=headers)
    try:
        opener = urllib.request.build_opener(NoRedirect()) if SESSION_COOKIE else urllib.request.build_opener()
        with opener.open(req, timeout=timeout) as r:
            status, headers, body = r.status, dict(r.headers), r.read()
    except urllib.error.HTTPError as e:
        status, headers, body = e.code, dict(e.headers), b""
    except OSError as e:
        raise SmokeError(f"{url}: no answer ({e})")
    if headers.get("Content-Encoding") == "gzip":
        body = gzip.decompress(body)
    return status, headers, body


class Head(HTMLParser):
    """Collects what the page loads: (tag, url, blocking_in_head)."""

    def __init__(self):
        super().__init__()
        self.in_head = False
        self.refs: list[tuple[str, str, bool]] = []

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "head":
            self.in_head = True
        elif tag == "script" and a.get("src"):
            blocking = "async" not in a and "defer" not in a and a.get("type") != "module"
            self.refs.append(("script", a["src"], blocking))
        elif tag == "link" and a.get("rel") == "stylesheet" and a.get("href"):
            self.refs.append(("css", a["href"], True))

    def handle_endtag(self, tag):
        if tag == "head":
            self.in_head = False


def check_page(base: str, path: str) -> list[str]:
    """Fetch one page and every asset it names; return the problems."""
    problems = []
    status, _, body = get(base + path)
    if status != 200:
        return [f"{path}: HTTP {status}"]
    head = Head()
    head.feed(body.decode("utf-8", "replace"))
    host = urllib.parse.urlparse(base).netloc
    for kind, ref, blocking in head.refs:
        url = urllib.parse.urljoin(base + path, ref)
        if urllib.parse.urlparse(url).netloc != host and blocking:
            problems.append(f"{path}: blocking {kind} from another origin ({url}); if that host hangs, the page stays blank")
            continue
        s, h, b = get(url)
        want = TYPES.get("." + urllib.parse.urlparse(url).path.rsplit(".", 1)[-1], "")
        if s != 200:
            problems.append(f"{path}: {url} answered {s}")
        elif want and want not in h.get("Content-Type", ""):
            problems.append(f"{path}: {url} served as {h.get('Content-Type')!r}, expected {want}")
        elif not b:
            problems.append(f"{path}: {url} is empty")
    if not head.refs:
        problems.append(f"{path}: names no scripts or stylesheets")
    return problems


def check_data(base: str, player: str | None) -> list[str]:
    problems = []
    # The catalog is served under a name carrying its content hash; the manifest maps it.
    s, _, b = get(base + "/asset-manifest.json")
    try:
        catalog = "/" + json.loads(b)["catalog.json"] if s == 200 else "/catalog.json"
    except (ValueError, KeyError):
        problems.append("/asset-manifest.json: not the manifest")
        catalog = "/catalog.json"
    s, _, b = get(base + catalog)
    try:
        if s != 200 or not json.loads(b):
            problems.append(f"{catalog}: HTTP {s} or empty")
    except ValueError:
        problems.append(f"{catalog}: not JSON")
    if not player:
        return problems
    s, _, b = get(f"{base}/users/{player}.json.gz")
    if s != 200:
        return problems + [f"/users/{player}.json.gz: HTTP {s}"]
    try:
        summary = json.loads(b)
    except ValueError:
        return problems + [f"/users/{player}.json.gz: not JSON"]
    months = sorted(set(re.findall(r"\d{4}-\d{2}", json.dumps(summary))))
    if months:
        s, _, b = get(f"{base}/users/{player}/{months[-1]}.json.gz")
        if s != 200:
            problems.append(f"/users/{player}/{months[-1]}.json.gz: HTTP {s}")
    return problems


BROWSER_BUDGET = 2.0  # seconds to first content, third parties hanging


def check_browser(host: str, player: str | None, required: bool) -> list[str]:
    """Open each page in Chromium with every other host's requests left unanswered; it must paint fast."""
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        if required:
            return ["--browser needs Playwright: pip install playwright && playwright install chromium"]
        print("Note: Playwright isn't installed, so the in-browser render check was skipped.")
        return []
    problems = []
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        for path in ["/"] + ([f"/u/{player}"] if player else []):
            context = browser.new_context()
            if SESSION_COOKIE:
                context.add_cookies([{"name": "__Host-gamma", "value": SESSION_COOKIE,
                                      "url": f"https://{host}", "secure": True, "httpOnly": True, "sameSite": "Lax"}])
            page = context.new_page()
            page.route(lambda u: urllib.parse.urlparse(u).netloc != host, lambda route: None)  # never answered
            t0 = time.time()
            page.goto(f"https://{host}{path}", wait_until="commit", timeout=30000)
            try:
                page.wait_for_function("document.body && document.body.innerText.length > 200",
                                       timeout=BROWSER_BUDGET * 1000, polling=50)
            except Exception:
                problems.append(f"{path}: nothing on screen after {BROWSER_BUDGET:g}s with other hosts hanging")
            page.context.close()
        browser.close()
    return problems


def check_gamma_gate(host: str) -> list[str]:
    """Check the unauthenticated boundary without following redirects to Steam."""
    opener = urllib.request.build_opener(NoRedirect())
    problems = []
    # Signed out, a page goes to sign-in and a file gets a 404 from the gate itself.
    for path, page in [("/", True), ("/u/smoke", True), ("/app.js", False),
                       ("/users/_index.json.gz", False), ("/.git/config", False)]:
        try:
            response = opener.open(f"https://{host}{path}", timeout=30)
        except urllib.error.HTTPError as e:
            response = e
        with response:
            if page and (response.code != 302 or response.headers.get("Location") != "/auth/login"):
                problems.append(f"{path}: gamma did not require sign-in")
            if not page and (response.code != 404 or response.headers.get("Location")):
                problems.append(f"{path}: gamma did not refuse a signed-out file request")
            if response.headers.get("Cache-Control") != "no-store":
                problems.append(f"{path}: gamma's signed-out answer can be cached")
    return problems


UPLOAD_NOTE_RETRIES = 5
COULD_NOT_CHECK = "COULD NOT CHECK:"
COOLDOWN_WAIT = 61  # past the per-account upload cooldown (handler.COOLDOWN_SECONDS)


def only_unchecked(problems: list[str]) -> bool:
    return all(p.startswith(COULD_NOT_CHECK) for p in problems)
CLOUDFRONT_SERVICES = ("CLOUDFRONT", "CLOUDFRONT_ORIGIN_FACING")


def cloudfront_networks() -> list:
    """CloudFront's published address ranges (v4 and v6)."""
    with urllib.request.urlopen("https://ip-ranges.amazonaws.com/ip-ranges.json", timeout=30) as r:
        data = json.load(r)
    nets = []
    for p in data.get("prefixes", []):
        if p.get("service") in CLOUDFRONT_SERVICES:
            nets.append(ipaddress.ip_network(p["ip_prefix"]))
    for p in data.get("ipv6_prefixes", []):
        if p.get("service") in CLOUDFRONT_SERVICES:
            nets.append(ipaddress.ip_network(p["ipv6_prefix"]))
    return nets


def read_upload_note(bucket: str, upload_id: str, now: float | None = None, sleep=time.sleep) -> dict | None:
    """The private analytics note for one handed-out upload (written just after the response)."""
    import boto3
    s3 = boto3.client("s3")
    now = time.time() if now is None else now
    this = time.gmtime(now)
    previous = time.gmtime(now - 31 * 86400)
    keys = [f"analytics/{t.tm_year:04d}-{t.tm_mon:02d}/{upload_id}.json.gz" for t in (this, previous)]
    for attempt in range(UPLOAD_NOTE_RETRIES):
        for key in keys:
            try:
                return json.loads(gzip.decompress(s3.get_object(Bucket=bucket, Key=key)["Body"].read()))
            except s3.exceptions.NoSuchKey:
                continue
        if attempt < UPLOAD_NOTE_RETRIES - 1:
            sleep(2)
    return None


def check_viewer_address(note: dict | None, networks: list) -> list[str]:
    """The note must hold the visitor's address: not empty, not a CloudFront edge address."""
    if note is None:
        return ["/auth/upload: no analytics note was written for the upload"]
    ip = note.get("ip", "")
    if not ip:
        return ["/auth/upload: the upload note has no viewer address"]
    try:
        address = ipaddress.ip_address(ip)
    except ValueError:
        return ["/auth/upload: the upload note's viewer address is not an address"]
    if any(address in net for net in networks):
        return ["/auth/upload: the viewer address is a CloudFront edge address, so every visitor shares one "
                "per-address limit (check the origin-verify header against ORIGIN_VERIFY_SHA256)"]
    return []


def check_upload(host: str, scheme: str = "https", sleep=time.sleep, retry_cooldown: bool = True) -> list[str]:
    """POST /auth/upload as the smoke session: expect a presigned POST (not used), then check the viewer address."""
    url = f"{scheme}://{host}/auth/upload"
    req = urllib.request.Request(url, data=b"", method="POST", headers={
        "Cookie": "__Host-gamma=" + SESSION_COOKIE, "Origin": f"{scheme}://{host}",
        "User-Agent": "slay-my-stats-smoke/1"})
    try:
        with urllib.request.build_opener(NoRedirect()).open(req, timeout=30) as r:
            status, body = r.status, r.read()
    except urllib.error.HTTPError as e:
        status, body = e.code, e.read()
    except OSError as e:
        raise SmokeError(f"/auth/upload: no answer ({e})")
    try:
        data = json.loads(body)
    except ValueError:
        data = None
    if not isinstance(data, dict):
        return [f"/auth/upload: HTTP {status}, not JSON"]
    if status == 429 and data.get("error") == "rate_limited":
        return [f"{COULD_NOT_CHECK} /auth/upload hit the per-address hourly limit, so the viewer-address check did NOT run "
                "(nor did the other signed-in upload checks). The cause may be a broken origin-verify setting (every "
                "visitor sharing one CloudFront address): check ORIGIN_VERIFY_SHA256."]
    if status == 429 and data.get("error") == "cooldown":
        if retry_cooldown:  # an earlier run or attempt used the same account under a minute ago
            sleep(COOLDOWN_WAIT)
            return check_upload(host, scheme, sleep, retry_cooldown=False)
        return [f"{COULD_NOT_CHECK} /auth/upload answered 429 cooldown twice, so the upload checks did NOT run"]
    if status != 200:
        return [f"/auth/upload: HTTP {status} {data.get('error', '?')}"]
    missing = [k for k in ("uploadId", "maxBytes", "url", "fields") if not data.get(k)]
    if missing:
        return [f"/auth/upload: HTTP 200 without {', '.join(missing)}"]
    bucket = os.environ.get("SMS_SMOKE_BUCKET", "")
    if not bucket:
        print("Note: SMS_SMOKE_BUCKET is not set, so the upload's viewer-address check was skipped.")
        return []
    try:
        import boto3  # noqa: F401
    except ImportError:
        return [f"{COULD_NOT_CHECK} /auth/upload viewer address: SMS_SMOKE_BUCKET is set but boto3 is missing"]
    try:
        note = read_upload_note(bucket, data["uploadId"])
        networks = cloudfront_networks()
    except Exception as e:  # noqa: BLE001  (S3 or the ranges file unreachable: say so, don't crash the run)
        return [f"/auth/upload: could not check the viewer address ({type(e).__name__})"]
    return check_viewer_address(note, networks)


def run_once(host: str, player: str | None, browser: bool = False) -> list[str]:
    base = f"https://{host}"
    problems = check_gamma_gate(host) if SESSION_COOKIE else []
    problems += check_page(base, "/") + (check_page(base, f"/u/{player}") if player else [])
    problems += check_data(base, player)
    if SESSION_COOKIE:
        problems += check_upload(host)
    return problems + check_browser(host, player, browser) if only_unchecked(problems) else problems


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("host", nargs="?", default="slay-my-stats.com")
    ap.add_argument("--player", default=None, help="a player slug to load (their summary and newest month)")
    ap.add_argument("--browser", action="store_true", help="fail, rather than skip, when Playwright isn't installed")
    ap.add_argument("--wait", type=int, default=240, help="seconds to keep retrying while CloudFront catches up")
    args = ap.parse_args()
    deadline = time.time() + args.wait
    while True:
        try:
            problems = run_once(args.host, args.player, args.browser)
        except SmokeError as e:
            problems = [str(e)]
        if not problems:
            print(f"Smoke test passed: {args.host}")
            return 0
        if only_unchecked(problems) or time.time() >= deadline:  # an hourly cap won't clear in --wait
            print(f"Smoke test FAILED: {args.host}", file=sys.stderr)
            for p in problems:
                print(f"  - {p}", file=sys.stderr)
            return 1
        time.sleep(15)


if __name__ == "__main__":
    sys.exit(main())
