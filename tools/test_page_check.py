"""tools/page_check.py: which pages it picks, and that each kind of planted fault fails it (a small local server
stands in for the site)."""
import asyncio
import contextlib
import io
import sys
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

import page_check

GOOD = '<div class="about-sec">about</div>'
NAMES = ["Anchor", "Lead Paperweight"]


def name_box(css):
    return GOOD + f'<div class="roster-card" style="width:300px"><div class="rs-name" style="{css}">Lead Paperweight</div></div>'


def relics(width, body_id="relics-tbody"):
    return ('<div id="page-relics" data-ready>The relics table of this player'
            f'<table style="table-layout:fixed;width:{width}px"><tbody id="{body_id}">'
            '<tr><td><span class="relics-name" style="display:flex;white-space:nowrap">Anchor</span></td></tr></tbody></table></div>')
# planted fault -> (body, the words it must fail with)
FAULTS = {
    "the page answers 500": (None, "request answered 500"),
    "script error": (GOOD + "<script>nothing()</script>", "script error"),
    "console error": (GOOD + "<script>console.error('boom')</script>", "console error: boom"),
    "missing file": (GOOD + '<script src="/gone.js"></script>', "request answered 404: /gone.js"),
    "dropped request": (GOOD + "<script>fetch('/drop').catch(() => {})</script>", "request failed: /drop"),
    "no main content": ('<div class="site-links">bar only</div>', "main content never showed"),
    "sideways overflow": (GOOD + '<div style="width:2500px">wide</div>', "scrolls sideways"),
    "waits for another host": ('<script src="http://localhost:1/x.js"></script>' + GOOD, "main content never showed"),
}


class Out(io.StringIO):
    def reconfigure(self, **kwargs):   # main() sets the console streams up
        pass


class Handler(BaseHTTPRequestHandler):
    body = GOOD
    stalls = 0   # this many requests for a page are held past the check's wait

    def log_message(self, *args):
        pass

    def do_GET(self):
        if self.path == "/drop":
            self.close_connection = True
            return
        page = self.path in ("/", "/about", "/feedback") or self.path.startswith("/u/")
        if page and Handler.stalls:
            Handler.stalls -= 1
            time.sleep(4)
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

    def run_page(self, body, page="about"):
        Handler.body = body
        with contextlib.redirect_stdout(io.StringIO()):
            return asyncio.run(page_check.check(self.base, "", [page], 2000))[0]

    def run_main(self, *argv):
        out = Out()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(Out()):
            return page_check.main(["--base", self.base, *argv]), out.getvalue()

    def test_a_stalled_page_is_tried_once_more_only_when_asked(self):
        Handler.body = GOOD
        for retry, count in ((False, 1), (True, 0)):
            Handler.stalls = 1
            with contextlib.redirect_stdout(io.StringIO()):
                fails, late = asyncio.run(page_check.check(self.base, "", ["about"], 2000, retry=retry))
            self.assertEqual((len(fails), late), (count, []), fails)

    def test_a_retry_cut_by_the_deadline_keeps_the_first_failure(self):
        tries = []

        async def stall_then_hang(browser, base, slug, name, size, wait_ms):
            tries.append(size)
            if tries.count(size) == 1:
                return ["main content never showed"]
            await asyncio.sleep(60)
        with mock.patch.object(page_check, "check_one", stall_then_hang), contextlib.redirect_stdout(io.StringIO()):
            fails, late = asyncio.run(page_check.check(self.base, "", ["about"], 2000, 3, retry=True))
        self.assertEqual((len(fails), late), (2, []), fails)

    def test_a_held_deferred_script_does_not_fail_a_page_that_shows(self):
        self.assertEqual(self.run_page('<script defer src="http://localhost:1/x.js"></script>' + GOOD), [])

    def test_content_that_never_arrives_after_the_page_fails(self):
        hero = '<div class="hero-copy">hero</div>'
        board = '<div id="feedback-board"><div id="feedback-board-host">empty</div></div>'
        for page, body in (("home", hero), ("feedback", board)):
            with self.subTest(page):
                self.assertTrue(any("never showed" in f for f in self.run_page(body, page)))

    def test_the_old_version_is_not_checked_as_the_new_one(self):
        Handler.body = '<meta name="site-code" content="01d00000">' + GOOD
        self.assertIsNone(page_check.wait_for_version(self.base, "01d00000", 2, 0.2))
        self.assertEqual(page_check.wait_for_version(self.base, "abcd1234", 1, 0.2), "01d00000")
        with mock.patch.object(page_check, "local_code", return_value="abcd1234"), \
                mock.patch.object(page_check, "wait_for_version", return_value="01d00000"):
            rc, out = self.run_main("--live", "--range", "a..b", "--pages", "about")
        self.assertEqual(rc, 2, out)
        self.assertIn("new version could not be checked", out)

    def test_the_deadline_leaves_the_rest_not_checked_after_printing_what_failed(self):
        Handler.body = GOOD + "<script>console.error('boom')</script>"
        real = page_check.check_one

        async def slow_on_desktop(browser, base, slug, name, size, wait_ms):
            if size == "desktop":
                await asyncio.sleep(60)
            return await real(browser, base, slug, name, size, wait_ms)
        out = io.StringIO()
        with mock.patch.object(page_check, "check_one", slow_on_desktop), contextlib.redirect_stdout(out):
            fails, late = asyncio.run(page_check.check(self.base, "", ["about"], 2000, 8))
        self.assertEqual(late, ["desktop about"])
        self.assertEqual(len(fails), 1, fails)
        self.assertLess(out.getvalue().index("FAIL phone about"), out.getvalue().index("not checked: desktop about"))

    def test_no_player_index_still_checks_the_site_pages(self):
        Handler.body = GOOD
        for broken in (OSError("down"), IndexError("empty")):
            with mock.patch.object(page_check, "profile_slug", side_effect=broken):
                rc, out = self.run_main("--pages", "about,cards")
            self.assertEqual(rc, 2, out)
            self.assertIn("not checked: cards", out)
            self.assertIn("page check: about at", out)

    def assert_fails_both_widths(self, fails, page, words):
        for size in page_check.SIZES:
            self.assertTrue(any(f.startswith(f"FAIL {size} {page}:") and words in f for f in fails), fails)

    def run_relics(self, body, **names):
        with mock.patch.object(page_check.check_overflow if hasattr(page_check, "check_overflow") else page_check,
                               "relic_names", create=True, **(names or {"return_value": NAMES})):
            return self.run_page(body, "relics")

    def test_a_cut_off_name_fails(self):
        fails = self.run_page(name_box("width:40px;overflow:hidden;white-space:nowrap"))
        self.assert_fails_both_widths(fails, "about", "cut off")

    def test_a_name_that_fits_or_a_page_without_targets_passes(self):
        self.assertEqual(self.run_page(name_box("white-space:nowrap")), [])

    def test_a_cell_without_a_box_of_its_own_is_measured_by_what_holds_it(self):
        def cell(width):
            return GOOD + (f'<table class="showcase-runs"><tr style="display:block;width:{width}px">'
                           '<td style="display:contents"><a class="site-row-name" style="display:block;width:200px">'
                           'Lead Paperweight</a></td></tr></table>')
        self.assertEqual(self.run_page(cell(300)), [])
        self.assert_fails_both_widths(self.run_page(cell(100)), "about", "spills out of tr")

    def test_a_relic_name_column_too_narrow_for_a_name_fails(self):
        self.assert_fails_both_widths(self.run_relics(relics(80)), "relics", "'Lead Paperweight' by")

    def test_a_relic_name_column_wide_enough_passes(self):
        self.assertEqual(self.run_relics(relics(300)), [])

    def test_no_relic_name_to_measure_fails(self):
        fails = self.run_relics(relics(300, "elsewhere"))
        self.assert_fails_both_widths(fails, "relics", "no relic name to measure")

    def test_without_relic_names_the_scan_is_not_checked_rather_than_failed(self):
        Handler.body = relics(300)
        for names in ({"return_value": []}, {"side_effect": FileNotFoundError("relic_data.json")}):
            with self.subTest(names=names), mock.patch.object(page_check.check_overflow, "relic_names", **names), \
                    mock.patch.object(page_check, "profile_slug", return_value=""):
                rc, out = self.run_main("--pages", "relics")
                self.assertEqual(rc, 2, out)
                self.assertIn("not checked: relic names", out)
                self.assertNotIn("FAIL", out)

    def test_the_main_checkouts_relic_names_come_first_then_this_ones(self):
        main = Path("main-checkout")

        def both(root):
            return ["from main"] if root == main else ["from here"]

        def only_here(root):
            if root == main:
                raise FileNotFoundError("relic_data.json")
            return ["from here"]
        with mock.patch.object(page_check, "main_checkout", return_value=main, create=True):
            for reader, want in ((both, ["from main"]), (only_here, ["from here"])):
                with mock.patch.object(page_check.check_overflow, "relic_names", reader):
                    self.assertEqual(page_check.relics_to_try(), want)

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
        self.assertEqual(page_check.pages_for(["site/players.css"]), list(page_check.FALLBACK))

    def test_a_handful_at_most_and_the_narrow_file_first(self):
        pages = page_check.pages_for(["js/run-detail.js", "js/partners.js", "dashboard.css"])
        self.assertEqual(len(pages), page_check.MAX_PAGES)
        self.assertIn("partners", pages)

    def test_every_page_it_can_pick_is_one_it_can_open(self):
        known = set(page_check.PROFILE) | set(page_check.SITE)
        self.assertEqual(known, set(page_check.ui_checks.PAGES))


if __name__ == "__main__":
    unittest.main()
