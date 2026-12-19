"""site/upload.js reports a page that stopped by itself (POST /auth/upload-report), invisibly.

    infra\\.venv\\Scripts\\python.exe tools/test_upload_stall_report.py   (without Playwright the tests skip)

No network, no AWS. A tiny harness page loads the real site/upload.js in Chromium; the sign-in check, the upload
URL, S3 and the result poll are stubbed in the browser, and the outgoing /auth/upload-report requests are captured.
"""
import http.server
import json
import tempfile
import threading
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
try:
    from playwright.sync_api import sync_playwright
    HAVE_PW = True
except ImportError:
    HAVE_PW = False

PAGE = """<!doctype html><meta charset=utf-8><title>harness</title>
<main id="main-content"><div data-upload-slot></div></main>
<script>
  window.fmtInt = n => String(n);
  window.__skew = 0;
  const realNow = Date.now.bind(Date);
  Date.now = () => realNow() + window.__skew;
</script>
<script src="/upload.js"></script>"""

RUN = {"name": "1.run", "mimeType": "text/plain", "buffer": b'{"start_time": 1}'}
TEXT = {"name": "a.txt", "mimeType": "text/plain", "buffer": b"x"}
AUTH = {"url": "http://upload-stub.test/up", "fields": {"k": "v"}, "uploadId": "U1", "maxBytes": 10**6, "slug": "stub"}


class Quiet(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path == "/upload":
            body, kind = PAGE.encode(), "text/html"
        elif self.path == "/upload.js":
            body, kind = (ROOT / "site" / "upload.js").read_bytes(), "text/javascript"
        else:
            self.send_error(404)
            return
        self.send_response(200)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):
        pass


@unittest.skipUnless(HAVE_PW, "Playwright is not installed")
class StallReports(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Quiet)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.pw = sync_playwright().start()
        cls.browser = cls.pw.chromium.launch()

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.pw.stop()
        cls.server.shutdown()

    def open(self, auth="ok", send="ok", report="ok", poll="404"):
        """The harness page with its network stubbed; returns (page, reports). `report`: ok | hang | abort."""
        page = self.browser.new_page()
        self.addCleanup(page.close)
        page.add_init_script("window.__skew = 0; const n = Date.now.bind(Date); Date.now = () => n() + (window.__skew || 0);")
        reports, polls = [], []
        self.polls = polls

        def json_ok(route, obj, code=200):
            route.fulfill(status=code, content_type="application/json", body=json.dumps(obj))

        def answer(route):
            url = route.request.url
            path = "/" + url.split("//", 1)[-1].split("/", 1)[-1].split("?")[0]
            if path == "/auth/me":
                return json_ok(route, {"steamId": "7656"})
            if path == "/auth/upload":
                return route.abort() if auth == "abort" else json_ok(route, AUTH)
            if path == "/auth/upload-report":
                reports.append({"method": route.request.method, "body": route.request.post_data,
                                "type": route.request.headers.get("content-type")})
                if report == "hang":
                    return  # never answered
                return route.abort() if report == "abort" else route.fulfill(status=204, body="")
            if path == "/users/stub.json.gz":
                return json_ok(route, {}, 404)
            if path.startswith("/users/_uploads/"):
                polls.append(1)
                return json_ok(route, {}, 404)
            if "upload-stub.test" in url:
                return route.abort() if send == "abort" else route.fulfill(status=204, body="")
            route.fallback()
        page.route("**/auth/**", answer)
        page.route("**/users/**", answer)
        page.route("http://upload-stub.test/**", answer)
        page.goto(f"http://127.0.0.1:{self.server.server_port}/upload")
        page.locator("#upload-folder").wait_for(state="attached")
        return page, reports

    def pick(self, page, *files):
        """Choose a history folder holding these files (the input only takes a directory)."""
        folder = Path(tempfile.mkdtemp(prefix="smst-stall-test-"))
        self.addCleanup(lambda: [f.unlink() for f in folder.iterdir()] and None or folder.rmdir())
        for f in files:
            (folder / f["name"]).write_bytes(f["buffer"])
        page.locator("#upload-folder").set_input_files(str(folder))

    def note(self, page):
        page.locator(".upload-progress-note").wait_for(state="visible", timeout=10000)
        return page.locator(".upload-progress-note")

    def reasons(self, reports):
        return [json.loads(r["body"])["reason"] for r in reports]

    def test_no_files(self):
        page, reports = self.open()
        self.pick(page, TEXT)
        note = self.note(page)
        self.assertIn("No .run files found", note.inner_text())
        self.assertEqual(note.get_attribute("data-stall-reported"), "no_files")
        page.wait_for_timeout(300)
        self.assertEqual(reports, [{"method": "POST", "body": '{"reason":"no_files"}', "type": "application/json"}])

    def test_unreachable(self):
        page, reports = self.open(auth="abort")
        self.pick(page, RUN)
        self.assertIn("couldn't reach the server", self.note(page).inner_text())
        page.wait_for_timeout(300)
        self.assertEqual(self.reasons(reports), ["unreachable"])

    def test_send_failed(self):
        page, reports = self.open(send="abort")
        self.pick(page, RUN)
        self.assertIn("couldn't send the file", self.note(page).inner_text())
        page.wait_for_timeout(300)
        self.assertEqual(self.reasons(reports), ["send_failed"])

    def test_no_answer(self):
        page, reports = self.open()
        self.pick(page, RUN)
        for _ in range(100):  # the first poll has gone out: move the clock past the 6-minute wait
            if self.polls:
                break
            page.wait_for_timeout(100)
        self.assertTrue(self.polls)
        page.evaluate("window.__skew = 7 * 60 * 1000")
        note = page.locator(".upload-progress-note[data-stall-reported]")
        note.wait_for(state="visible", timeout=15000)
        self.assertIn("still being added", note.inner_text())
        self.assertEqual(note.get_attribute("data-stall-reported"), "no_answer")
        self.assertEqual(self.reasons(reports), ["no_answer"])

    def test_a_report_that_never_answers_or_fails_changes_nothing(self):
        for mode in ("hang", "abort"):
            with self.subTest(mode):
                page, reports = self.open(report=mode)
                self.pick(page, TEXT)
                text = self.note(page).inner_text()
                self.assertIn("No .run files found", text)
                page.wait_for_timeout(300)
                self.assertEqual(self.note(page).inner_text(), text)
                self.assertEqual(len(reports), 1)
                # the page still works: pick again and it answers again, with no error raised
                errors = []
                page.on("pageerror", lambda e: errors.append(e))
                self.pick(page, TEXT)
                page.wait_for_timeout(300)
                self.assertIn("No .run files found", self.note(page).inner_text())
                self.assertEqual(errors, [])

    def test_a_throwing_fetch_never_blocks_the_return(self):
        page, reports = self.open()
        page.evaluate("""() => { const f = window.fetch; window.fetch = (u, o) => {
            if (String(u).includes('upload-report')) throw new Error('boom'); return f(u, o); }; }""")
        self.pick(page, TEXT)
        self.assertIn("No .run files found", self.note(page).inner_text())
        self.assertEqual(reports, [])

    def test_at_most_three_reports_per_page_load(self):
        page, reports = self.open()
        for _ in range(5):
            self.pick(page, TEXT)
            page.wait_for_timeout(250)
        self.assertEqual(self.reasons(reports), ["no_files"] * 3)


if __name__ == "__main__":
    unittest.main()
