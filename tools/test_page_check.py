"""tools/page_check.py: which pages it picks, and that each kind of planted fault fails it (a small local server
stands in for the site)."""
import asyncio
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import page_check

GOOD = '<div class="about-sec">about</div>'
# planted fault -> (body, the words it must fail with)
FAULTS = {
    "the page answers 500": (None, "request answered 500"),
    "script error": (GOOD + "<script>nothing()</script>", "script error"),
    "console error": (GOOD + "<script>console.error('boom')</script>", "console error: boom"),
    "missing file": (GOOD + '<script src="/gone.js"></script>', "request answered 404: /gone.js"),
    "dropped request": (GOOD + "<script>fetch('/drop').catch(() => {})</script>", "request failed: /drop"),
    "no main content": ('<div class="site-links">bar only</div>', "main content never showed"),
    "sideways overflow": (GOOD + '<div style="width:2500px">wide</div>', "scrolls sideways"),
    "waits for another host": ('<script src="http://localhost:1/x.js"></script>' + GOOD, "did not load"),
}


class Handler(BaseHTTPRequestHandler):
    body = GOOD

    def log_message(self, *args):
        pass

    def do_GET(self):
        if self.path == "/drop":
            self.close_connection = True
            return
        page = self.path == "/about"
        status = (500 if type(self).body is None else 200) if page else 404 if self.path == "/gone.js" else 204
        self.send_response(status)
        self.send_header("Content-Type", "text/html")
        self.end_headers()
        if page:
            self.wfile.write(("<!doctype html><meta name=viewport content='width=device-width'>" +
                              (type(self).body or "")).encode())


class Faults(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.addClassCleanup(cls.server.shutdown)
        cls.base = f"http://127.0.0.1:{cls.server.server_address[1]}"

    def run_page(self, body):
        Handler.body = body
        return asyncio.run(page_check.check(self.base, "", ["about"], 2000))

    def test_a_good_page_passes(self):
        self.assertEqual(self.run_page(GOOD), [])

    def test_each_planted_fault_fails_at_both_widths(self):
        for name, (body, words) in FAULTS.items():
            with self.subTest(name):
                fails = self.run_page(body)
                for size in page_check.SIZES:
                    self.assertTrue(any(f.startswith(f"FAIL {size} about:") and words in f for f in fails), fails)


class Pages(unittest.TestCase):
    def test_the_touched_pages(self):
        self.assertEqual(page_check.pages_for(["js/relics-page.js"]), ["home", "relics"])
        self.assertEqual(page_check.pages_for(["site/pages/about.html", "docs/x.md"]), ["home", "about"])

    def test_the_fallback_when_it_cannot_be_told(self):
        for changed in (None, [], ["dashboard.css"], ["infra/lambda/ingest/handler.py"]):
            self.assertEqual(page_check.pages_for(changed), list(page_check.FALLBACK), changed)

    def test_a_handful_at_most_and_the_narrow_file_first(self):
        pages = page_check.pages_for(["js/run-detail.js", "js/partners.js", "dashboard.css"])
        self.assertEqual(len(pages), page_check.MAX_PAGES)
        self.assertIn("partners", pages)

    def test_every_page_it_can_pick_is_one_it_can_open(self):
        known = set(page_check.PROFILE) | set(page_check.SITE)
        self.assertEqual(known, set(page_check.ui_checks.PAGES))


if __name__ == "__main__":
    unittest.main()
