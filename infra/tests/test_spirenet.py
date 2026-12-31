"""The digest's Spirenet row (spirenet.py). No network: urlopen is a fake."""
import contextlib
import io
import json
import os
import sys
import unittest
import urllib.error
from pathlib import Path
from unittest.mock import patch

TESTS = Path(__file__).resolve().parent
sys.path.insert(0, str(TESTS.parent / "lambda" / "ingest"))
sys.path.insert(0, str(TESTS.parents[1]))

import digest_html  # noqa: E402
import handler  # noqa: E402
import health  # noqa: E402
import spirenet  # noqa: E402
from test_ingest import colour_of  # noqa: E402

TAG = "https://github.com/YuuLuo/spirenet/releases/tag/"


class Reply:
    def __init__(self, url, body=b""):
        self.url, self.body = url, body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def geturl(self):
        return self.url

    def read(self, n=-1):
        return self.body


def web(newest="v2.2", shipped="v2.1", *, release=None, manifest=None):
    """A fake urlopen. `release` is the final address (or an exception to raise), `manifest`
    the manifest's bytes (or an exception)."""
    release = TAG + newest if release is None else release
    manifest = json.dumps({"network": f"spirenet {shipped}"}).encode() if manifest is None else manifest

    def urlopen(req, timeout):
        assert timeout == spirenet.TIMEOUT_S
        assert req.get_header("User-agent") == "slay-my-stats"
        got = {spirenet.LATEST_URL: release, spirenet.MANIFEST_URL: manifest}[req.full_url]
        if isinstance(got, Exception):
            raise got
        return Reply(got) if req.full_url == spirenet.LATEST_URL else Reply(req.full_url, got)
    return urlopen


def check(**over):
    return health.run_check("Spirenet", lambda: spirenet.rows(web(**over)))


class Rows(unittest.TestCase):
    def test_a_newer_release(self):
        self.assertEqual(check(), [health.row("Spirenet", "the mod ships v2.1, v2.2 is out", warn=True)])
        self.assertEqual(health.summary(check())["flagged"], 0)

    def test_no_change(self):
        self.assertEqual(check(shipped="v2.2"), [health.row("Spirenet", "up to date (v2.2)")])

    def test_shipped_newer_than_the_newest_release(self):
        self.assertEqual(check(shipped="v2.3"),
                         [health.row("Spirenet", "the mod ships v2.3, newest release is v2.2")])

    def test_versions_compare_as_numbers(self):
        self.assertEqual(check(newest="v2.10", shipped="v2.9")[0]["text"], "the mod ships v2.9, v2.10 is out")
        self.assertEqual(check(newest="v2.0", shipped="v2")[0]["text"], "up to date (v2.0)")

    def assert_not_run(self, error, **over):
        self.assertEqual(check(**over), [health.row("Spirenet", f"could not run: {error}", True)])

    def test_a_failed_release_request(self):
        self.assert_not_run("HTTPError", release=urllib.error.HTTPError(spirenet.LATEST_URL, 503, "x", {}, None))
        self.assert_not_run("TimeoutError", release=TimeoutError())

    def test_a_failed_manifest_request(self):
        self.assert_not_run("URLError", manifest=urllib.error.URLError("x"))
        self.assert_not_run("TimeoutError", manifest=TimeoutError())

    def test_an_unreadable_answer(self):
        self.assert_not_run("SpirenetError", release="https://github.com/YuuLuo/spirenet/releases")
        self.assert_not_run("SpirenetError", release=TAG + "v2.2-beta")
        self.assert_not_run("SpirenetError", release=TAG + "2.2")
        self.assert_not_run("SpirenetError", manifest=b'{"network": "othernet v2.1"}')
        self.assert_not_run("SpirenetError", manifest=b'{"network": "spirenet latest"}')
        self.assert_not_run("KeyError", manifest=b"{}")
        self.assert_not_run("TypeError", manifest=b'{"network": 2}')
        self.assert_not_run("JSONDecodeError", manifest=b"<html>")


class Digest(unittest.TestCase):
    def run_digest(self, urlopen):
        from test_views import MemStore
        sent = []
        with patch.object(handler, "_get_store", return_value=MemStore()), \
                patch.object(handler, "record_adoption"), \
                patch.object(handler, "feedback_sections", return_value=[]), \
                patch.object(handler, "workshop_report",
                             return_value={"items": [], "failed": [], "found": {}, "state": None}), \
                patch.object(handler, "_send_digest", lambda s, t, h: sent.append((s, t, h))), \
                patch.object(spirenet.urllib.request, "urlopen", urlopen), \
                patch.dict(os.environ, {}, clear=False), contextlib.redirect_stdout(io.StringIO()):
            for k in ("ACCESS_LOG_BUCKET", "ADOPTION_TABLE", "HEALTH_LOG_GROUPS",
                      "KILL_SWITCH_BUDGET_NAME", "HEALTH_PICKS_FRESHNESS"):
                os.environ.pop(k, None)
            handler.digest_handler({}, None)
        [mail] = sent
        return mail

    def test_the_row_reaches_both_forms_of_the_email(self):
        _, text, html = self.run_digest(web())
        self.assertIn("- Spirenet: the mod ships v2.1, v2.2 is out", text)
        self.assertIn(">Spirenet</span>", html)
        self.assertIn("the mod ships v2.1, v2.2 is out", html)
        for words in ("Spirenet", "the mod ships v2.1, v2.2 is out"):
            self.assertEqual(colour_of(html, words), digest_html.WARN)

    def test_a_newer_release_warns_without_flagging_and_up_to_date_is_plain(self):
        subject, _, _ = self.run_digest(web())
        self.assertNotIn("health: check this", subject)
        _, _, html = self.run_digest(web(shipped="v2.2"))
        self.assertNotEqual(colour_of(html, "up to date (v2.2)"), digest_html.WARN)
        self.assertNotEqual(colour_of(html, "Spirenet"), digest_html.WARN)

    def test_a_failed_check_is_flagged_in_the_email(self):
        subject, text, html = self.run_digest(web(release=TimeoutError()))
        self.assertIn("- Spirenet could not run: TimeoutError", text)
        self.assertIn("could not run: TimeoutError", html)
        self.assertIn("health: check this", subject)

    def test_every_test_file_that_runs_the_digest_fakes_spirenet(self):
        # run_check would swallow a real request's failure, so an unpatched test would pass silently.
        missing = [p.name for p in sorted(TESTS.glob("test_*.py"))
                   if "handler.digest_handler(" in (source := p.read_text(encoding="utf-8"))
                   and "spirenet" not in source]
        self.assertEqual(missing, [])


if __name__ == "__main__":
    unittest.main()
