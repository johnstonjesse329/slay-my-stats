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
# What boot.js hands the app.js readers; LOAD_RUNS already holds it.
FETCH_MONTH = cut("site/boot.js", "  async function fetchMonth(", r"^  }") + "\n"

# Each reader as (its code, a call that resolves to the seed of the run it read).
READERS = {
    "loadPartnerCopy": (
        FETCH_MONTH + cut("js/run-detail.js", "const partnerDocs", r"^  return partnerCopies\.get\(key\);\n}"),
        f"loadPartnerCopy('pal', {TS}).then(run => run.seed)"),
    "partnersMonth": (
        FETCH_MONTH + "const PARTNERS_MAX_FETCHES = 4;\n"
        + cut("js/partners.js", "const partnersCache", r"(?=^// The team's matched runs)"),
        f"partnersCopies('pal', [{TS}]).then(copies => copies.get({TS}).seed)"),
    "loadOtherRunDeck": (
        FETCH_MONTH + cut("js/seeds.js", "const seedMonthDocs", r"^function loadOtherRunDeck.*?^}"),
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

    def do_HEAD(self):
        self.do_GET()

    def do_GET(self):
        if self.path == "/":
            return self.answer(200, b"<!doctype html>", {"Content-Type": "text/html"})
        path = self.path.partition("?")[0]
        files = self.server.files
        if path == SUMMARY and self.server.summaries:
            queue = self.server.summaries
            summary = queue.pop(0) if len(queue) > 1 else queue[0]
            if summary == "stall":  # headers and part of the body, then nothing
                self.server.log.append((self.command, self.path, 200))
                self.answer(200, b"{", {"Content-Type": "application/json"}, length=100)
                self.wfile.flush()
                self.server.release.wait(30)
                return
            files = {} if summary is None else {SUMMARY: summary}
        if path not in files:
            self.server.log.append((self.command, self.path, 404))
            return self.answer(404, b"", {})
        body = gzip.compress(json.dumps(files[path]).encode(), mtime=0)
        headers = {"Content-Type": "application/json", "Content-Encoding": "gzip",
                   "Cache-Control": "public, max-age=31536000",
                   "ETag": f'"{hashlib.md5(body).hexdigest()}"'}
        status = 304 if self.headers.get("If-None-Match") == headers["ETag"] else 200
        self.server.log.append((self.command, self.path, status))
        self.answer(status, body if status == 200 else b"", headers)

    def answer(self, status, body, headers, length=None):
        self.send_response(status)
        for name, value in headers.items():
            self.send_header(name, value)
        if status != 304:
            self.send_header("Content-Length", str(length or len(body)))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def log_message(self, *args):
        pass


@pytest.fixture(scope="module")
def playwright():
    with sync_api.sync_playwright() as p:
        yield p


@pytest.fixture(scope="module")
def browser(playwright):
    try:
        chromium = playwright.chromium.launch()
    except sync_api.Error as e:
        pytest.skip(f"Chromium is not installed: {e}")
    yield chromium
    chromium.close()


@pytest.fixture
def server():
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Site)
    httpd.files = {"/users/pal.json.gz": {"v": 2, "months": {"2026-01": [TS]}}}
    httpd.log = []
    httpd.summaries = []
    httpd.release = threading.Event()
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    yield httpd
    httpd.release.set()
    httpd.shutdown()
    httpd.server_close()


@pytest.fixture(scope="module", params=["chromium", "webkit"])
def engine(playwright, request):
    kind = getattr(playwright, request.param)
    if not Path(kind.executable_path).exists():
        pytest.skip(f"{request.param} is not installed")
    return kind


@pytest.mark.parametrize("name", READERS)
def test_a_rewritten_month_is_seen_and_an_unchanged_one_is_not_downloaded(engine, server, tmp_path, name):
    code, call = READERS[name]
    # A persistent context: WebKit keeps no HTTP cache in a normal one. No page.route here: it turns
    # the browser's HTTP cache off.
    context = engine.launch_persistent_context(str(tmp_path))
    page = context.new_page()

    def visit(seed):
        """A new document in the same browser: what the reader got, and the month requests."""
        server.files[MONTH] = month_file(seed)
        server.log.clear()
        page.goto("about:blank")  # WebKit drops its cache on repeated reloads (tools/check_run_link.py)
        page.goto(f"http://127.0.0.1:{server.server_port}/")
        page.add_script_tag(content=code)
        got = page.evaluate(call)
        return got, [(method, status) for method, path, status in server.log if path.partition("?")[0] == MONTH]

    try:
        downloaded = [("HEAD", 200), ("GET", 200)]
        assert visit("OLD") == ("OLD", downloaded)
        assert visit("NEW") == ("NEW", downloaded)
        assert visit("NEW") == ("NEW", [("HEAD", 200)])
    finally:
        context.close()


SUMMARY = "/users/pal.json.gz"
# The page's waits, without the waiting: the 2 s before a recheck runs at once, and the recheck's 15 s limit is 300 ms.
FAST = """(() => {
  window.waited = [];
  const wait = window.setTimeout, limit = AbortSignal.timeout.bind(AbortSignal);
  window.setTimeout = (fn, ms) => { if (ms === 2000) { waited.push(ms); ms = 0; } return wait(fn, ms); };
  AbortSignal.timeout = ms => { waited.push(ms); return limit(300); };
})();"""


def listing(*months):
    return {"v": 2, "months": {f"2026-{m}": [TS] for m in months}}


def recheck(browser, server, months, summaries):
    """loadRuns for a page that read a summary listing `months`; each later read of it gets the next of
    `summaries` (the last one again after that). Returns (seeds or "error", summary reads, the waits)."""
    server.summaries = list(summaries)
    server.log.clear()
    context = browser.new_context()
    try:
        page = context.new_page()
        page.goto(f"http://127.0.0.1:{server.server_port}/")
        page.add_script_tag(content=FAST)
        page.add_script_tag(content=LOAD_RUNS)
        got = page.evaluate("doc => loadRuns('pal', doc).then(runs => runs.map(r => r.seed), () => 'error')",
                            listing(*months))
        return got, [path for _, path, _ in server.log].count(SUMMARY), page.evaluate("waited")
    finally:
        context.close()


def serve_months(server, *months):
    server.files = {f"/users/pal/2026-{m}.json.gz": month_file(m) for m in months}


def test_a_month_still_listed_on_the_first_recheck_only_loads_the_rest(browser, server):
    serve_months(server, "02")
    assert recheck(browser, server, ["01", "02"], [listing("01", "02"), listing("02")]) == (
        ["02"], 2, [2000, 15000, 2000, 15000])


def test_the_refreshed_months_are_the_ones_loaded(browser, server):
    serve_months(server, "02", "03")
    assert recheck(browser, server, ["01", "02"], [listing("02", "03")])[:2] == (["02", "03"], 1)


def test_a_month_still_listed_after_two_rechecks_is_an_error(browser, server):
    serve_months(server, "02")
    assert recheck(browser, server, ["01", "02"], [listing("01", "02")])[:2] == ("error", 2)
    assert [path for _, path, _ in server.log].count(MONTH) == 3


@pytest.mark.parametrize("summary", [{}, None], ids=["empty", "unreadable"])
def test_a_recheck_that_names_no_runs_is_an_error(browser, server, summary):
    serve_months(server, "02")
    assert recheck(browser, server, ["01", "02"], [summary])[:2] == ("error", 1)


def test_a_recheck_in_the_older_form_returns_its_runs(browser, server):
    serve_months(server, "02")
    assert recheck(browser, server, ["01", "02"], [month_file("OLD")])[:2] == (["OLD"], 1)


def test_a_recheck_that_stalls_mid_body_is_an_error(browser, server):
    serve_months(server, "02")
    assert recheck(browser, server, ["01", "02"], ["stall"])[:2] == ("error", 1)


def test_the_summary_is_not_fetched_again_when_every_month_arrives(browser, server):
    server.files[MONTH] = month_file("OLD")
    context = browser.new_context()
    try:
        page = context.new_page()
        page.goto(f"http://127.0.0.1:{server.server_port}/")
        page.add_script_tag(content=LOAD_RUNS)
        page.evaluate(f"loadRuns('pal', {{ months: {{ '2026-01': [{TS}] }} }})")
        requests = [(method, path.partition("?")[0]) for method, path, _ in server.log if path != "/favicon.ico"]
        assert requests == [("HEAD", MONTH), ("GET", MONTH)]
    finally:
        context.close()
