"""Tests for the page speed reports (speed.py), their part of the morning digest, and
the read limits they share with the page views.

    infra\\.venv\\Scripts\\python.exe -m unittest discover infra/tests
"""
import contextlib
import gzip
import io
import json
import math
import random
import statistics
import sys
import tempfile
import unittest
import urllib.parse
from datetime import date, timedelta
from pathlib import Path
from unittest.mock import patch

from test_views import REPO, line, log_file, ping  # puts the Lambda and repo folders on sys.path

import digest_html  # noqa: E402
import handler  # noqa: E402
import speed  # noqa: E402
import views  # noqa: E402
from test_ingest import MemStore  # noqa: E402

sys.path.insert(0, str(REPO / "tools"))
import speed_section  # noqa: E402

DAY = "2026-11-17"
VIEW = dict(v="1", b="0a1b2c3d", p="run", d="phone", t="view", k="load", s="shown", ms="1200")
TAPS = dict(v="1", b="0a1b2c3d", p="cards", d="desktop", t="taps", n="4", ms="300", c="filter")
ERR = dict(v="1", b="0a1b2c3d", p="run", d="phone", t="err", e="TypeError", f="app.js", l="1", c="52000")


def report(base=VIEW, drop=(), extra="", **changes):
    q = {k: v for k, v in {**base, **changes}.items() if k not in drop}
    return urllib.parse.urlencode(q) + extra


def perf(query=None, **kw):
    return line(speed.PING, report() if query is None else query, **kw)


def rows(lines):
    return views.read_log(log_file(lines))


def parse(query=None, **kw):
    return speed.parse(next(rows([perf(query, **kw)])))


class Parse(unittest.TestCase):
    def test_good_reports(self):
        self.assertEqual(parse()["ms"], 1200)
        self.assertEqual(parse(report(dl="700"))["dl"], 700)
        self.assertEqual(parse(report(k="move", s="left"))["s"], "left")
        self.assertEqual(parse(report(TAPS))["n"], 4)
        self.assertEqual(parse(report(TAPS, ev="90", m="2", mm="800", mx="1", ox="3"))["mm"], 800)
        self.assertEqual(parse(report(ERR))["f"], "app.js")
        self.assertIsNotNone(parse(status="304"))

    def test_bad_reports(self):
        bad = {
            "unknown key": report(extra="&slug=jesse"),
            "repeated key": report(extra="&ms=1"),
            "slug as the page": report(p="/u/jesse"),
            "run number": report(extra="&r=1731000000"),
            "HTML in the error name": report(ERR, e="<script>"),
            "address in the file": report(ERR, f="https://x.test/app.js"),
            "negative": report(ms="-1"),
            "huge": report(ms="120001"),
            "huge count": report(TAPS, n="1001"),
            "very long number": report(ms="9" * 500),
            "not a number": report(ms="1.5"),
            "other version": report(v="2"),
            "bad build": report(b="XYZ"),
            "bad device": report(d="tablet"),
            "bad control": report(TAPS, c="secret"),
            "missing ms": report(drop=("ms",)),
            "download on a move": report(k="move", dl="5"),
            "half the Modded figures": report(TAPS, m="1"),
            "no Modded taps but figures": report(TAPS, m="0", mm="1", mx="0"),
            "a view field on a tap": report(TAPS, k="load"),
            "no query": "-",
            "junk": "&&&",
        }
        for name, q in bad.items():
            with self.subTest(name):
                self.assertIsNone(parse(q))

    def test_bad_requests(self):
        self.assertIsNone(parse(status="403"))
        self.assertIsNone(parse(method="POST"))
        self.assertIsNone(parse(method="HEAD"))
        self.assertIsNone(parse(ua="Mozilla/5.0%20HeadlessChrome/126.0"))
        self.assertIsNone(parse(ua="Googlebot/2.1"))
        self.assertIsNone(speed.parse(next(rows([ping("/u/jesse")]))))

    def test_automated_browsers_are_not_page_views_either(self):
        agent = "Mozilla/5.0%20HeadlessChrome/126.0"
        c = views.count_views(rows([ping("/", ua=agent), line("/about", ua=agent)]), DAY)
        self.assertEqual((c["views"], c["visitors"], c["loads"]), (0, 0, 0))


class Collect(unittest.TestCase):
    def test_limits_per_address_and_per_day_balance(self):
        lines = [perf(ip="10.0.0.1") for _ in range(7)] + [perf(ip=f"10.0.1.{i}") for i in range(6)]
        with patch.object(speed, "MAX_PER_ADDRESS", 3), patch.object(speed, "MAX_PER_DAY", 5):
            got = speed.collect(rows(lines), DAY)
        self.assertEqual(len(got["view"]), 5)  # 3 from the first address, 2 others
        self.assertEqual(got["dropped"], 8)
        parsed = sum(speed.parse(r) is not None for r in rows(lines))
        self.assertEqual(parsed, len(got["view"]) + got["dropped"])

    def test_other_days_and_unreadable_reports(self):
        got = speed.collect(rows([perf(day="2026-11-16"), perf(report(ms="x")), perf()]), DAY)
        self.assertEqual((len(got["view"]), got["rejected"]), (1, 1))


class Percentile(unittest.TestCase):
    def test_against_a_list_worked_by_hand(self):
        values = [50, 10, 40, 20, 30, 80, 70, 60]  # sorted: 10..80, n=8
        self.assertEqual(speed.percentile(values, 50), 40)  # rank ceil(4) = 4
        self.assertEqual(speed.percentile(values, 75), 60)  # rank ceil(6) = 6
        self.assertEqual(speed.percentile(values[:5], 75), 40)  # 10 20 30 40 50: rank ceil(3.75) = 4
        self.assertEqual(speed.percentile([7], 75), 7)
        self.assertIsNone(speed.percentile([], 50))

    def test_against_statistics_and_sorted(self):
        rng = random.Random(1)
        for n in range(1, 200):
            values = [rng.randrange(120_000) for _ in range(n)]
            self.assertEqual(speed.percentile(values, 50), statistics.median_low(values))
            for q in (25, 75, 90):
                smallest = next(v for v in sorted(values) if 100 * sum(x <= v for x in values) >= q * n)
                self.assertEqual(speed.percentile(values, q), smallest)


def day_doc(day, *queries):
    return {"day": day, "speed": speed.collect(rows([perf(q, day=day, ip=f"10.1.{i // 200}.{i % 200}")
                                                     for i, q in enumerate(queries)]), day)}


class Summary(unittest.TestCase):
    def setUp(self):
        this_week = [report(ms=str(100 * i), dl=str(10 * i)) for i in range(1, 22)]  # 21 views, 0.1..2.1 s
        this_week += [report(k="move", ms="500"), report(k="move", ms="900"),
                      report(s="left"), report(s="failed", p="cards"), report(s="failed", p="cards"),
                      report(TAPS), report(TAPS, ms="2500", c="modded", m="2", mm="2500", mx="1", ox="2",
                                           ev="1800"),
                      report(ERR), report(ERR), report(ERR, e="RangeError", l="9")]
        old = [report(b="ffffffff", ms="3000") for _ in range(20)] + [report(b="ffffffff", k="move")]
        self.docs = [day_doc(DAY, *this_week), day_doc("2026-11-10", *old),
                     {"day": "2026-11-11"},  # a file from before the reports existed
                     day_doc("2026-11-03", report(ms="99000"))]  # 14 days back: not read
        self.got = speed.summary(self.docs, DAY)

    def test_the_main_table(self):
        first, second = self.got["main"]
        self.assertEqual(first, {"page": "Run from a link", "device": "phone", "visits": 21, "typical": "1.1 s",
                                 "slow": "1.6 s", "before": "3.0 s", "download": "0.1 s"})
        self.assertEqual(second, {"page": "Switching runs", "device": "phone", "visits": 2, "typical": "0.5 s",
                                  "slow": "max 0.9 s", "before": "too few (1)", "download": "-"})

    def test_the_rest(self):
        got = self.got
        self.assertEqual(got["left"], [("Run", 1)])
        self.assertEqual(got["failed"], [("Cards", 2)])
        self.assertEqual((got["taps"]["count"], got["taps"]["median_slowest"], got["taps"]["modded"],
                          got["taps"]["modded_slowest"], got["taps"]["modded_closed"],
                          got["taps"]["other_closed"], got["taps"]["ev"]),
                         (8, "0.3 s", 2, "2.5 s", 1, 2, "1.8 s"))
        self.assertEqual(got["taps"]["controls"][0], ("modded", "Cards", "desktop", "2.5 s"))
        self.assertEqual(got["errors"], [("TypeError", "app.js:1", 2), ("RangeError", "app.js:9", 1)])
        self.assertEqual(got["versions"], [("0a1b2c3d", DAY, 31, "1.1 s", 21)])
        self.assertEqual((got["received"], got["dropped"]), (31, 0))

    def test_the_text_and_html(self):
        text = speed.format_text(self.got)
        for piece in ("Run from a link", "max 0.9 s", "too few (1)", "Left before it was drawn", "Failed to load",
                      "app.js:1", "Reports received: 31, dropped by limit: 0. Automated browsers are left out."):
            self.assertIn(piece, text)
        html = digest_html.speed_section(self.got)
        self.assertIn("Page speed", html)
        self.assertIn("Run from a link", html)
        self.assertIn("Median of each view&#x27;s slowest tap", html)

    def test_the_html_escapes_what_it_is_given(self):
        self.got["errors"] = [("<script>", "a&b:1", 1)]
        html = digest_html.speed_section(self.got)
        self.assertNotIn("<script>", html)
        self.assertIn("&lt;script&gt;", html)

    def test_five_newest_versions(self):
        docs = [day_doc(f"2026-11-1{i}", report(b=f"0000000{i}")) for i in range(1, 8)]
        self.assertEqual([v[0] for v in speed.summary(docs, DAY)["versions"]],
                         [f"0000000{i}" for i in (7, 6, 5, 4, 3)])

    def test_no_reports(self):
        got = speed.summary([{"day": DAY}], DAY)
        self.assertEqual(speed.format_text(got), "No reports yet.")
        self.assertIn("No reports yet.", digest_html.speed_section(got))


class Section(unittest.TestCase):
    def setUp(self):
        self.store, self.logs = MemStore(), MemStore()

    def log(self, hour, lines):
        key = f"site/EDIST.{DAY}-{hour:02}.abc.gz"
        self.logs.objects[key] = (log_file(lines), 0.0, "e", {})

    def run_section(self, **kw):
        out, counted = io.StringIO(), []
        with contextlib.redirect_stdout(out):
            headline, text = handler.views_section(self.store, DAY, self.logs, "site/EDIST.",
                                                   counted=counted, **kw)
        return headline, text, counted, out.getvalue()

    def kept(self):
        return self.store.json(f"analytics/views/{DAY}.json.gz")

    def test_both_sections_from_one_read_and_thirteen_earlier_files(self):
        self.log(12, [ping("/"), perf()])
        for back in range(1, 15):
            day = (date.fromisoformat(DAY) - timedelta(days=back)).isoformat()
            self.store.objects[f"analytics/views/{day}.json.gz"] = (
                handler._pack({"day": day, "views": 1, "pages": {"/": 1}}), 0.0, "e", {})
        with patch.object(self.logs, "get", wraps=self.logs.get) as log_gets, \
                patch.object(self.store, "get", wraps=self.store.get) as gets:
            headline, text, counted, _ = self.run_section()
        self.assertEqual(log_gets.call_count, 1)
        read = [c.args[0] for c in gets.call_args_list]
        earlier = [k for k in read if k != f"analytics/views/{DAY}.json.gz"]
        self.assertEqual((len(earlier), len(set(earlier))), (13, 13))
        self.assertEqual(headline, "Page views: 1 yesterday, 7 in 7 days")
        self.assertIn("\n\nPage speed\n----------\n", text)
        self.assertEqual(len(counted[1]), 6)
        self.assertEqual(counted[2]["received"], 1)

    def test_the_day_file_holds_nothing_identifying(self):
        self.log(12, [ping("/u/jesse", "detail", "1731000000", ip="192.0.2.9"),
                      perf(ip="192.0.2.9", ua="SecretAgent/1.0"), perf(report(ERR), ip="192.0.2.9"),
                      perf(report(extra="&slug=jesse"), ip="192.0.2.9")])
        _, _, _, printed = self.run_section()
        kept = json.dumps(self.kept()["speed"])
        for secret in ("192.0.2.9", "SecretAgent", "jesse", "1731000000", "12:00"):
            self.assertNotIn(secret, kept)
        self.assertIn('{"speed_rejected": 1}', printed)

    def assert_partial(self, reason, views_count):
        headline, text, counted, _ = self.run_section()
        self.assertTrue(headline.startswith(f"Page views: {views_count:,} yesterday"), headline)
        self.assertIn(f"partial: stopped at {reason}", text)
        self.assertEqual(self.kept()["views"], views_count)
        html = digest_html.render(
            {"day": DAY, "players": [], "held_unnamed": 0, "rejected_unnamed": 0, "failed": [], "added": 0,
             "rejected_why": [], "held_ids": [], "total_runs": 0, "total_players": 0},
            [], tuple(counted), "slay.test")
        self.assertIn(f"partial: stopped at {reason}", html)
        self.assertIn("Page speed", html)

    def test_the_byte_limit(self):
        for hour in range(3):
            self.log(hour, [ping("/"), perf()])
        size = len(next(iter(self.logs.objects.values()))[0])
        with patch.object(handler, "VIEWS_MAX_BYTES", 2 * size + 10):
            self.assert_partial("", 2)

    def test_the_file_limit(self):
        for hour in range(3):
            self.log(hour, [ping("/"), perf()])
        with patch.object(handler, "VIEWS_MAX_FILES", 2):
            self.assert_partial("2 files (2 of 3 log files read)", 2)

    def test_the_time_limit_inside_one_big_file(self):
        self.log(0, [ping("/")] * 25_000)
        ticks = iter([0, 0, 0])  # start, before the file, the first look inside it
        clock = lambda: next(ticks, 61)
        _, text, _, _ = self.run_section(clock=clock)
        self.assertIn("partial: stopped at 60 s", text)
        self.assertEqual(self.kept()["views"], 19_999)

    def test_a_flood_of_bad_rows_stops_at_the_byte_limit_and_stores_nothing(self):
        rng = random.Random(2)
        for hour in range(20):
            self.log(hour, [perf(f"junk={rng.getrandbits(64):x}") for _ in range(500)])
        total = sum(len(v[0]) for v in self.logs.objects.values())
        with patch.object(handler, "VIEWS_MAX_BYTES", total // 4), \
                patch.object(views, "read_log", wraps=views.read_log) as reads:
            _, text, _, _ = self.run_section()
        self.assertLessEqual(reads.call_count, 5)
        self.assertIn("partial: stopped at", text)
        kept = self.kept()["speed"]
        self.assertEqual(kept["view"] + kept["taps"] + kept["err"], [])

    def test_no_note_within_the_limits(self):
        self.log(0, [ping("/")])
        _, text, _, _ = self.run_section()
        self.assertNotIn("partial", text)
        self.assertIn("No reports yet.", text)

    def test_a_failure_while_reading_reports_keeps_the_views(self):
        self.log(0, [ping("/"), perf()])
        with patch.object(speed, "parse", side_effect=KeyError("x")):
            headline, text, counted, printed = self.run_section()
        self.assertEqual(self.kept()["views"], 1)
        self.assertNotIn("speed", self.kept())
        self.assertNotIn("Page speed", text)
        self.assertIsNone(counted[2])
        self.assertIn('{"speed_failed": "KeyError"}', printed)

    def test_a_failure_while_summing_up_keeps_the_views(self):
        self.log(0, [ping("/"), perf()])
        with patch.object(speed, "summary", side_effect=ValueError):
            headline, text, counted, printed = self.run_section()
        self.assertEqual(headline, "Page views: 1 yesterday, 1 in 1 day")
        self.assertNotIn("Page speed", text)
        self.assertIn('{"speed_failed": "ValueError"}', printed)

    def test_a_broken_file_only_page_speed_reads_keeps_the_views(self):
        self.log(0, [ping("/")])
        self.store.objects["analytics/views/2026-11-08.json.gz"] = (b"not gzip", 0.0, "e", {})
        headline, text, counted, printed = self.run_section()
        self.assertEqual(headline, "Page views: 1 yesterday, 1 in 1 day")
        self.assertIsNone(counted[2])
        self.assertIn("speed_failed", printed)

    def test_a_failure_drawing_the_html_drops_only_that_section(self):
        with contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(digest_html.speed_section({"received": 1}), "")
        self.assertIn("speed_failed", out.getvalue())


class ByHand(unittest.TestCase):
    def test_the_tool_prints_text_and_writes_html(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder, out = Path(tmp) / "logs", Path(tmp) / "speed.html"
            folder.mkdir()
            (folder / "a.gz").write_bytes(log_file([perf(), perf(day="2026-11-09"), ping("/")]))
            with contextlib.redirect_stdout(io.StringIO()) as printed:
                speed_section.main([str(folder), "2026-11-09", DAY, "--out", str(out)])
            self.assertIn("Run from a link", printed.getvalue())
            self.assertIn("Reports received: 1,", printed.getvalue())
            self.assertIn("Run from a link", out.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
