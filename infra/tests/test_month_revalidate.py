"""The readers of month files see a rewrite that left the run list alone."""
import gzip
import hashlib
import json
import re
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

sync_api = pytest.importorskip("playwright.sync_api")

REPO = Path(__file__).resolve().parents[2]
TS = 1767225600  # 2026-01-01
MONTH = "/users/pal/2026-01.json.gz"


def cut(name, start, end):
    """The source of <name> from the line starting `start` up to and including `end`."""
    src = (REPO / name).read_text(encoding="utf-8")
    return re.search(rf"^{re.escape(start)}.*?{end}", src, re.S | re.M)[0]


LOAD_RUNS = cut("site/boot.js", "  async function loadRuns(", r"(?=^  main\(\);)")

# Each reader as (its code, a call that resolves to the seed of the run it read).
READERS = {
    "loadPartnerCopy": (
        cut("js/run-detail.js", "const partnerDocs", r"^  return partnerCopies\.get\(key\);\n}"),
        f"loadPartnerCopy('pal', {TS}).then(run => run.seed)"),
    "partnersMonth": (
        "const PARTNERS_MAX_FETCHES = 4;\n"
        + cut("js/partners.js", "const partnersCache", r"(?=^// The team's matched runs)"),
        f"partnersCopies('pal', [{TS}]).then(copies => copies.get({TS}).seed)"),
    "loadOtherRunDeck": (
        cut("js/seeds.js", "const seedMonthDocs", r"^function loadOtherRunDeck.*?^}"),
        f"(run => loadOtherRunDeck(run).then(() => run.finalDeck[0]))({{ slug: 'pal', ts: {TS} }})"),
    "loadRuns": (
        LOAD_RUNS,
        f"loadRuns('pal', {{ months: {{ '2026-01': [{TS}] }} }}).then(runs => runs[0].seed)"),
}


def month_file(seed):
    return {"v": 2, "runs": [{"ts": TS, "seed": seed, "finalDeck": [seed], "finalRelics": []}]}


class Site(BaseHTTPRequestHandler):
    """Serves server.files as the data bucket does: gzip, a year of max-age, an ETag and 304."""

    protocol_version = "HTTP/1.1"  # Chromium ignores an ETag on an HTTP/1.0 response

    def do_GET(self):
        if self.path == "/":
            return self.answer(200, b"<!doctype html>", {"Content-Type": "text/html"})
        path = self.path.partition("?")[0]
        if path not in self.server.files:
            self.server.log.append((self.path, 404))
            return self.answer(404, b"", {})
        body = gzip.compress(json.dumps(self.server.files[path]).encode(), mtime=0)
        headers = {"Content-Type": "application/json", "Content-Encoding": "gzip",
                   "Cache-Control": "public, max-age=31536000",
                   "ETag": f'"{hashlib.md5(body).hexdigest()}"'}
        status = 304 if self.headers.get("If-None-Match") == headers["ETag"] else 200
        self.server.log.append((self.path, status))
        self.answer(status, body if status == 200 else b"", headers)

    def answer(self, status, body, headers):
        self.send_response(status)
        for name, value in headers.items():
            self.send_header(name, value)
        if status != 304:
            self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


@pytest.fixture(scope="module")
def browser():
    with sync_api.sync_playwright() as p:
        try:
            chromium = p.chromium.launch()
        except sync_api.Error as e:
            pytest.skip(f"Chromium is not installed: {e}")
        yield chromium
        chromium.close()


@pytest.fixture
def server():
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Site)
    httpd.files = {"/users/pal.json.gz": {"v": 2, "months": {"2026-01": [TS]}}}
    httpd.log = []
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    yield httpd
    httpd.shutdown()
    httpd.server_close()


@pytest.mark.parametrize("name", READERS)
def test_a_rewritten_month_is_seen_and_an_unchanged_one_is_a_304(browser, server, name):
    code, call = READERS[name]
    # No page.route here: it turns the browser's HTTP cache off.
    context = browser.new_context()

    def visit(seed):
        """A fresh page load in the same browser: what the reader got, and the month requests."""
        server.files[MONTH] = month_file(seed)
        server.log.clear()
        page = context.new_page()
        page.goto(f"http://127.0.0.1:{server.server_port}/")
        page.add_script_tag(content=code)
        got = page.evaluate(call)
        page.close()
        return got, [entry for entry in server.log if entry[0].startswith(MONTH)]

    try:
        assert visit("OLD") == ("OLD", [(MONTH, 200)])
        assert visit("NEW") == ("NEW", [(MONTH, 200)])
        assert visit("NEW") == ("NEW", [(MONTH, 304)])
    finally:
        context.close()


SUMMARY = "/users/pal.json.gz"


@pytest.mark.parametrize("listed, expected", [
    (["2026-01", "2026-02"], "error"),  # still listed: the month is lost
    (None, "error"),                    # the summary can't be read
    (["2026-01"], ["OLD"]),             # deleted meanwhile: empty
])
def test_a_missing_month_is_an_error_only_while_the_summary_lists_it(browser, server, listed, expected):
    server.files = {MONTH: month_file("OLD")}
    if listed:
        server.files[SUMMARY] = {"v": 2, "months": {month: [TS] for month in listed}}
    context = browser.new_context()
    try:
        page = context.new_page()
        page.goto(f"http://127.0.0.1:{server.server_port}/")
        page.add_script_tag(content=LOAD_RUNS)
        got = page.evaluate(
            "loadRuns('pal', { months: { '2026-01': [1], '2026-02': [1] } })"
            ".then(runs => runs.map(r => r.seed), () => 'error')")
        assert got == expected
        assert [path for path, _ in server.log].count(SUMMARY) == 1
    finally:
        context.close()


def test_the_summary_is_not_fetched_again_when_every_month_arrives(browser, server):
    server.files[MONTH] = month_file("OLD")
    context = browser.new_context()
    try:
        page = context.new_page()
        page.goto(f"http://127.0.0.1:{server.server_port}/")
        page.add_script_tag(content=LOAD_RUNS)
        page.evaluate(f"loadRuns('pal', {{ months: {{ '2026-01': [{TS}] }} }})")
        assert [entry for entry in server.log if entry[0] != "/favicon.ico"] == [(MONTH, 200)]
    finally:
        context.close()
