"""The readers of another player's month file see a rewrite that left its run list alone."""
import gzip
import hashlib
import json
import re
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

sync_api = pytest.importorskip("playwright.sync_api")

JS = Path(__file__).resolve().parents[2] / "js"
TS = 1767225600  # 2026-01-01
MONTH = "/users/pal/2026-01.json.gz"


def cut(name, start, end):
    """The source of js/<name> from the line starting `start` up to and including `end`."""
    src = (JS / name).read_text(encoding="utf-8")
    return re.search(rf"^{re.escape(start)}.*?{end}", src, re.S | re.M)[0]


# Each reader as (its code, a call that resolves to the seed of the run it read).
READERS = {
    "loadPartnerCopy": (
        cut("run-detail.js", "const partnerDocs", r"^  return partnerCopies\.get\(key\);\n}"),
        f"loadPartnerCopy('pal', {TS}).then(run => run.seed)"),
    "partnersMonth": (
        "const PARTNERS_MAX_FETCHES = 4;\n"
        + cut("partners.js", "const partnersCache", r"(?=^// The team's matched runs)"),
        f"partnersCopies('pal', [{TS}]).then(copies => copies.get({TS}).seed)"),
    "loadOtherRunDeck": (
        cut("seeds.js", "const seedMonthDocs", r"^function loadOtherRunDeck.*?^}"),
        f"(run => loadOtherRunDeck(run).then(() => run.finalDeck[0]))({{ slug: 'pal', ts: {TS} }})"),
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
