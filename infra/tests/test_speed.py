"""Tests for the page speed reports (speed.py), their part of the morning digest, and
the read limits they share with the page views.

    infra\\.venv\\Scripts\\python.exe -m unittest discover infra/tests
"""
import collections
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


_IOS = "Mozilla/5.0 (iPhone; CPU iPhone OS 18_1 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) "
_PAD = "Mozilla/5.0 (iPad; CPU OS 18_1 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) "
_MAC = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko) "
_DROID = "Mozilla/5.0 (Linux; Android 10; K) AppleWebKit/537.36 (KHTML, like Gecko) "
_WIN = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
AGENTS = (
    (_IOS + "Version/18.1 Mobile/15E148 Safari/604.1", "iPhone Safari"),
    (_IOS + "CriOS/131.0.6778.73 Mobile/15E148 Safari/604.1", "iPhone Chrome"),
    (_IOS + "FxiOS/133.0 Mobile/15E148 Safari/605.1.15", "iPhone Firefox"),
    (_IOS + "Version/18.0 EdgiOS/131.2903.68 Mobile/15E148 Safari/604.1", "iPhone Edge"),
    (_IOS + "Mobile/15E148 Instagram 361.0.0.35.82 (iPhone15,2; iOS 18_1; en_US; en; scale=3.00; 1179x2556; 674117118)",
     "iPhone in-app"),
    (_PAD + "Version/18.1 Mobile/15E148 Safari/604.1", "iPad Safari"),
    (_MAC + "Version/18.1 Safari/605.1.15", "Mac Safari"),  # also what an iPad in desktop mode sends
    (_DROID + "Chrome/131.0.6778.86 Mobile Safari/537.36", "Android Chrome"),
    ("Mozilla/5.0 (Linux; Android 13; SM-S918B) AppleWebKit/537.36 (KHTML, like Gecko) SamsungBrowser/27.0 "
     "Chrome/125.0.6422.60 Mobile Safari/537.36", "Android Samsung Internet"),
    ("Mozilla/5.0 (Android 14; Mobile; rv:133.0) Gecko/133.0 Firefox/133.0", "Android Firefox"),
    ("Mozilla/5.0 (Linux; Android 14; Pixel 8 Build/UD1A.230803.041; wv) AppleWebKit/537.36 (KHTML, like Gecko) "
     "Version/4.0 Chrome/131.0.6778.81 Mobile Safari/537.36", "Android in-app"),
    (_WIN + "Chrome/131.0.6778.86 Safari/537.36", "Windows Chrome"),
    (_WIN + "Chrome/131.0.6778.86 Safari/537.36 Edg/131.0.6778.86", "Windows Edge"),
    ("Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:133.0) Gecko/20100101 Firefox/133.0", "Windows Firefox"),
    (_WIN + "Valve Steam Client/default/1733265492 Chrome/126.0.6478.183 Safari/537.36", "Windows Steam"),
    ("Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.6778.86 Safari/537.36",
     "Linux Chrome"),
    (_IOS + "GSA/345.0.694611289 Mobile/15E148 Safari/604.1", "iPhone in-app"),
    ("Mozilla/5.0 (X11; CrOS x86_64 14541.0.0) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.6778.86 Safari/537.36",
     "ChromeOS Chrome"),
    ("", "Other"),
    ("qwerty 12345 %$#", "Other"),
)


def encoded(agent):
    """A user agent as CloudFront logs it ("-" when there is none)."""
    return urllib.parse.quote(agent, safe="/();:,.") or "-"


def device_of(name):
    """What the site says (d) for one of AGENTS."""
    return "phone" if name.startswith(("iPhone", "Android")) else "desktop"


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

    def test_times_up_to_two_minutes(self):
        for q in (report(ms="120000"), report(dl="120000"),
                  report(TAPS, ms="120000", ev="120000", m="1", mm="120000", mx="0")):
            self.assertIsNotNone(parse(q))
        for q in (report(ms="120001"), report(dl="120001"), report(TAPS, ev="120001"),
                  report(TAPS, m="1", mm="120001", mx="0")):
            self.assertIsNone(parse(q))

    def test_bad_requests(self):
        self.assertIsNone(parse(status="403"))
        self.assertIsNone(parse(method="POST"))
        self.assertIsNone(parse(method="HEAD"))
        self.assertIsNone(parse(ua="Mozilla/5.0%20HeadlessChrome/126.0"))
        self.assertIsNone(parse(ua="Googlebot/2.1"))
        self.assertIsNone(speed.parse(next(rows([ping("/u/jesse")]))))

    def test_a_report_counts_when_the_visitor_left_before_the_reply(self):
        self.assertEqual(parse(status="000")["ms"], 1200)
        for status in ("403", "404"):
            with self.subTest(status):
                self.assertIsNone(parse(status=status))

    def test_automated_browsers_are_not_page_views_either(self):
        agent = "Mozilla/5.0%20HeadlessChrome/126.0"
        c = views.count_views(rows([ping("/", ua=agent), line("/about", ua=agent)]), DAY)
        self.assertEqual((c["views"], c["visitors"], c["loads"]), (0, 0, 0))


class Collect(unittest.TestCase):
    def test_limits_per_address_and_per_day_balance(self):
        lines = [perf(report(ms=str(i)), ip="10.0.0.1") for i in range(7)] + [perf(ip=f"10.0.1.{i}") for i in range(6)]
        with patch.object(speed, "MAX_PER_ADDRESS", 3), patch.object(speed, "MAX_PER_DAY", 5):
            got = speed.collect(rows(lines), DAY)
        self.assertEqual(len(got["view"]), 5)  # 3 from the first address, 2 others
        self.assertEqual(got["dropped"], 8)
        parsed = sum(speed.parse(r) is not None for r in rows(lines))
        self.assertEqual(parsed, len(got["view"]) + got["dropped"])

    def test_other_days_and_unreadable_reports(self):
        got = speed.collect(rows([perf(day="2026-11-16"), perf(report(ms="x")), perf()]), DAY)
        self.assertEqual((len(got["view"]), got["rejected"]), (1, 1))


RUN = dict(su="300", qd="900", js="200", ly="50")


class NewFields(unittest.TestCase):
    def test_accepted(self):
        got = parse(report(q="1", x="a", **RUN))
        self.assertEqual((got["su"], got["qd"], got["js"], got["ly"], got["q"], got["x"]), (300, 900, 200, 50, 1, "a"))
        self.assertEqual(parse(report(k="move", a="1", q="63"))["a"], "1")
        self.assertEqual(parse(report(s="hidden", ms="0", pr="1"))["pr"], "1")
        self.assertEqual(parse(report(TAPS, q="2", x="b"))["x"], "b")
        self.assertEqual(parse(report(ERR, q="3", x="c"))["x"], "c")
        self.assertNotIn("q", parse())  # a page still open from before

    def test_refused(self):
        bad = {
            "hidden on a move": report(s="hidden", k="move"),
            "drawing figure on another page": report(p="cards", su="10"),
            "a on another page": report(p="cards", a="1"),
            "drawing figure on a view that was left": report(s="left", js="10"),
            "ly on a hidden view": report(s="hidden", ly="1"),
            "prerendered but shown": report(pr="1"),
            "summary after the view ended": report(su="1201"),
            "queue done after the view ended": report(qd="1201"),
            "q of 0": report(q="0"),
            "q over 63": report(q="64"),
            "a of 0": report(a="0"),
            "bad letter": report(x="d"),
            "two letters": report(x="ab"),
            "drawing figure on a tap": report(TAPS, js="1"),
        }
        for name, q in bad.items():
            with self.subTest(name):
                self.assertIsNone(parse(q))

    def test_row_columns_are_appended(self):
        self.assertEqual(speed.VIEW_COLS[:7], ("b", "p", "d", "k", "s", "ms", "dl"))
        self.assertEqual(speed.TAPS_COLS[:11], ("b", "p", "d", "n", "ms", "c", "ev", "m", "mm", "mx", "ox"))
        self.assertEqual(speed.ERR_COLS[:7], ("b", "p", "d", "e", "f", "l", "c"))

    def test_only_the_client_name_is_kept(self):
        got = speed.collect(rows([perf(report(d=device_of(name)), ua=encoded(agent), ip=f"9.9.9.{i}")
                                  for i, (agent, name) in enumerate(AGENTS)]), DAY)
        self.assertEqual(collections.Counter(r[speed.VIEW_COLS.index("dev")] for r in got["view"]),
                         collections.Counter(name for _, name in AGENTS))
        for part in ("Mozilla", "AppleWebKit", "537.36", "SM-S918B"):
            self.assertNotIn(part, json.dumps(got))

    def test_each_user_agent_gets_its_name(self):
        self.assertGreaterEqual(len(AGENTS), 14)
        for agent, name in AGENTS:
            with self.subTest(name, agent=agent):
                got = speed.collect(rows([perf(report(d=device_of(name)), ua=encoded(agent))]), DAY)
                self.assertEqual(got["view"][0][speed.VIEW_COLS.index("dev")], name)

    def test_a_phone_asking_for_the_desktop_site(self):
        agents = dict((name, agent) for agent, name in AGENTS)
        for sent, name in (("Mac Safari", "iPhone Safari"), ("Linux Chrome", "Android Chrome")):
            with self.subTest(name):
                self.assertEqual(speed.client(agents[sent], "phone"), name)
                self.assertEqual(speed.client(agents[sent], "desktop"), sent)

    def test_an_old_day_file_still_reads(self):
        old = {"day": DAY, "speed": {"view": [["0a1b2c3d", "run", "phone", "load", "shown", 1200, None]],
                                     "taps": [["0a1b2c3d", "cards", "desktop", 4, 300, "filter", None, None,
                                               None, None, None]],
                                     "err": [["0a1b2c3d", "run", "phone", "TypeError", "app.js", 1, 2]],
                                     "dropped": 0, "rejected": 0}}
        got = speed.summary([old], DAY)
        self.assertEqual((got["received"], got["twice"], got["run_pages"], got["test_visits"], got["hidden"]),
                         (3, 0, [], [], []))
        self.assertEqual((got["main"][0]["page"], got["taps"]["count"]), ("Run from a link", 4))


def at(clock, query=None, **kw):
    return perf(query, **kw).replace("12:00:00", clock)


class Twice(unittest.TestCase):
    def collect(self, *lines):
        got = speed.collect(rows(lines), DAY)
        return len(got["view"]), got["twice"]

    def test_within_ten_seconds_from_one_address(self):
        self.assertEqual(self.collect(at("12:00:00"), at("12:00:10")), (1, 1))
        self.assertEqual(self.collect(at("12:00:00"), at("12:00:11")), (2, 0))
        self.assertEqual(self.collect(at("12:00:00"), at("12:00:01", ip="203.0.113.9")), (2, 0))
        self.assertEqual(self.collect(at("12:00:00"), at("12:00:01", report(q="2"))), (2, 0))

    def test_hidden_openings_are_all_kept(self):
        hidden = report(s="hidden", ms="0", q="1")
        self.assertEqual(self.collect(at("12:00:00", hidden), at("12:00:01", hidden)), (2, 0))

    def test_across_two_files_out_of_order(self):
        collector = speed.Collector(DAY)
        for name in (["12:00:30", "12:00:05"], ["12:00:00", "12:00:33"]):
            for row in rows([at(t) for t in name]):
                collector.add(row)
        got = collector.result()
        self.assertEqual((len(got["view"]), got["twice"]), (2, 2))
        self.assertEqual(speed.summary([{"day": DAY, "speed": got}], DAY)["twice"], 2)


class Tables(unittest.TestCase):
    def test_back_to_a_run_has_its_own_row(self):
        got = speed.summary([day_doc(DAY, report(k="move", ms="500"), report(k="move", ms="20", a="1"))], DAY)
        self.assertEqual({r["page"]: r["visits"] for r in got["main"]}, {"Switching runs": 1, "Back to a run": 1})

    def test_run_pages_work_each_view_out_before_the_median(self):
        views_ = [report(ms="1000", pw="100", **RUN), report(ms="2000", su="100", qd="1900", js="100", ly="10", pw="100"),
                  report(ms="900", su="500", qd="600", js="200", ly="50", pw="300"),  # parts past qd: other is 0
                  report(ms="5000"),  # no summary: not in this table
                  report(k="move", ms="400", su="100", qd="300", js="100", ly="20")]  # waited for nothing
        got = speed.summary([day_doc(DAY, *views_)], DAY)
        # su 300 100 500; pw 100 100 300; other 350 1690 0
        self.assertEqual(got["run_pages"], [("Link", "Windows other", 3, 300, 1000, 200, 50, 100, 350),
                                            ("Switching", "Windows other", 1, 100, 400, 100, 20, None, 80)])
        text = speed.format_text(got)
        self.assertIn("Run pages (typical times)", text)
        self.assertNotIn("Test visits", text)

    def test_background_openings(self):
        hidden = dict(s="hidden", ms="0")
        got = speed.summary([day_doc(DAY, report(**hidden), report(pr="1", **hidden),
                                     report(p="cards", **hidden))], DAY)
        self.assertEqual(got["hidden"], [("Run", 2, 1), ("Cards", 1, 0)])
        self.assertEqual(got["main"], [])
        self.assertIn("Opened in the background, not timed", speed.format_text(got))

    def test_a_marked_visit_changes_no_other_table(self):
        plain = [report(**RUN), report(TAPS), report(ERR)]
        marked = [report(x="a", dl="100", **RUN), report(x="b", ms="9000"), report(x="c", s="left"),
                  report(x="a", p="cards", s="failed"), report(x="a", s="hidden", ms="0"),
                  report(TAPS, x="a", ms="9000"), report(ERR, x="b", e="RangeError")]
        base = speed.summary([day_doc(DAY, *plain)], DAY)
        got = speed.summary([day_doc(DAY, *plain, *marked)], DAY)
        for key in base:
            if key not in ("received", "test_visits"):
                self.assertEqual(got[key], base[key], key)
        self.assertEqual(got["received"], base["received"] + len(marked))
        self.assertEqual(got["test_visits"], [("a", "Run from a link", "Windows other", 1, 300, 1200, 200, 50, 350, 100),
                                              ("b", "Run from a link", "Windows other", 1, None, 9000, None, None, None, None)])
        self.assertIn("Test visits", speed.format_text(got))

    def test_the_test_table_reads_in_words_and_seconds_in_test_order(self):
        # C has the most views and still comes last; B's two pages come in page order.
        views_ = [report(x="c", ms="100"), report(x="c", ms="100", q="2"), report(x="c", ms="100", q="3"),
                  report(x="b", ms="3600"), report(x="b", p="cards", ms="240"), report(x="a", ms="3600")]
        got = speed.summary([day_doc(DAY, *views_)], DAY)
        _, head, table = next(t for t in speed.tables(got) if t[0] == "Test visits")
        self.assertEqual(head, ("Test", "Page", "Browser", "Visits", "Summary shown", "Whole run", "Drawing code",
                                "Layout", "Other time", "Data arrived"))
        self.assertEqual([(r[0], r[1], r[3], r[5]) for r in table],
                         [("A: as it is", "Run from a link", "1", "3.60 s"),
                          ("B: no shadows", "Cards, first load", "1", "0.24 s"),
                          ("B: no shadows", "Run from a link", "1", "3.60 s"),
                          ("C: no maps or charts", "Run from a link", "3", "0.10 s")])


class PartyWait(unittest.TestCase):
    def test_only_a_shown_run_view_carries_it(self):
        self.assertEqual(parse(report(pw="700", **RUN))["pw"], 700)
        for q in (report(s="left", pw="1"), report(p="cards", pw="1"), report(TAPS, pw="1")):
            self.assertIsNone(parse(q))

    def test_the_column_is_the_median_of_the_views_that_have_it(self):
        waits = [{"pw": "100"}, {"pw": "300"}, {"pw": "900"}, {}, {}]
        got = speed.summary([day_doc(DAY, *(report(ms=str(2000 + i), **RUN, **w) for i, w in enumerate(waits)))], DAY)
        at = speed.RUN_HEAD.index("Waiting for party")
        self.assertEqual(speed.tables(got)[1][2][0][at], "0.30 s")
        solo = speed.summary([day_doc(DAY, report(**RUN))], DAY)
        self.assertEqual(speed.tables(solo)[1][2][0][at], "-")

    def test_a_view_drawn_twice_shows_no_other_time(self):
        got = speed.summary([day_doc(DAY, report(su="300"))], DAY)
        row = dict(zip(speed.RUN_HEAD, speed.tables(got)[1][2][0]))
        self.assertEqual((row["Summary shown"], row["Drawing code"], row["Layout"], row["Other time"]),
                         ("0.30 s", "-", "-", "-"))


class Repeats(unittest.TestCase):
    def test_error_reports_are_never_taken_for_repeats(self):
        got = speed.collect(rows([perf(report(ERR)), perf(report(ERR)), perf(), perf(), perf(report(TAPS)),
                                  perf(report(TAPS))]), DAY)
        self.assertEqual((len(got["err"]), len(got["view"]), len(got["taps"]), got["twice"]), (2, 1, 1, 2))

    def test_test_reports_have_their_own_limit_and_are_not_counted(self):
        marked = [perf(report(ms=str(i), x="a")) for i in range(5)] + [perf(report(ms="0", x="a"))]
        ordinary = [perf(report(ms=str(i))) for i in range(3)]
        with patch.object(speed, "MAX_PER_ADDRESS", 3):
            got = speed.collect(rows(marked + ordinary), DAY)
        self.assertEqual(len(got["view"]), 6)
        self.assertEqual((got["dropped"], got["twice"]), (0, 0))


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


def mixed_doc(day, views_):
    """A day file of (client name or None for an older row, report) pairs."""
    doc = day_doc(day, *(q for _, q in views_))
    names = {}
    for name, q in views_:
        got = dict(urllib.parse.parse_qsl(q))
        names[got["t"], got["ms"], got.get("x")] = name
    for t, stored in ((t, doc["speed"][t]) for t in ("view", "taps")):
        at_ = speed.COLS[t].index
        for row in stored:
            row[at_("dev")] = names[t, str(row[at_("ms")]), row[at_("x")]]
    return doc


class Clients(unittest.TestCase):
    # By rising ms within each table, which is the order mixed_doc hands out names in.
    PHONE = ["iPhone Safari"] * 21 + ["iPhone Chrome"] * 3 + [None] * 2
    RUNS = dict(su="100", qd="300", js="100", ly="20", dl="50")

    def views_(self, names=None, **extra):
        return [(name, report(ms=str(1000 + i), **self.RUNS, **extra))
                for i, name in enumerate(self.PHONE if names is None else names)]

    def test_the_combined_rows_are_the_figures_without_clients(self):
        def docs(names):
            return [mixed_doc(DAY, self.views_(names) + self.views_(names, x="a")),
                    mixed_doc("2026-11-10", self.views_(names))]
        got = speed.summary(docs(self.PHONE), DAY)
        plain = speed.summary(docs([None] * len(self.PHONE)), DAY)
        self.assertEqual(plain["main"][0]["browser"], "phone")
        self.assertEqual({**got["main"][0], "browser": "phone"}, plain["main"][0])
        self.assertEqual(got["main"][0]["browser"], "All phones")
        for key in ("run_pages", "test_visits"):
            self.assertEqual([r[:-7] for r in plain[key]][0][-1], "phone")
            browser = 1 if key == "run_pages" else 2
            combined = list(got[key][0])
            self.assertEqual(combined[browser], "All phones")
            combined[browser] = "phone"
            self.assertEqual([tuple(combined)], plain[key])

    def test_client_rows_add_up_and_have_their_own_figures(self):
        docs = [mixed_doc(DAY, self.views_()), mixed_doc("2026-11-10", self.views_())]
        got = speed.summary(docs, DAY)
        self.assertEqual([(r["browser"], r["visits"]) for r in got["main"]],
                         [("All phones", 26), ("iPhone Safari", 21), ("iPhone Chrome", 3), ("not recorded", 2)])
        self.assertEqual(sum(r["visits"] for r in got["main"][1:]), got["main"][0]["visits"])
        self.assertEqual(sum(r[2] for r in got["run_pages"][1:]), got["run_pages"][0][2])
        safari, chrome = got["main"][1:3]
        self.assertEqual((safari["slow"], safari["before"]), ("1.0 s", "1.0 s"))
        self.assertEqual((chrome["slow"], chrome["before"]), ("max 1.0 s", "too few (3)"))

    def test_one_client_is_one_row_under_its_name(self):
        got = speed.summary([mixed_doc(DAY, self.views_(["Mac Safari"] * 3))], DAY)
        self.assertEqual([r["browser"] for r in got["main"]], ["Mac Safari"])
        self.assertEqual([r[1] for r in got["run_pages"]], ["Mac Safari"])

    def test_one_client_compares_with_the_same_client_the_week_before(self):
        before = self.views_(["iPhone Safari"] * 5 + ["Android Chrome"] * 20)
        got = speed.summary([mixed_doc(DAY, self.views_(["iPhone Safari"] * 3)),
                             mixed_doc("2026-11-10", before)], DAY)
        self.assertEqual([(r["browser"], r["before"]) for r in got["main"]], [("iPhone Safari", "too few (5)")])

    def test_slowest_controls_split_the_same_way(self):
        taps = [("iPhone Safari", report(TAPS, ms="300")), ("iPhone Chrome", report(TAPS, ms="900"))]
        got = speed.summary([mixed_doc(DAY, taps)], DAY)
        self.assertEqual([(r[2], r[3]) for r in got["taps"]["controls"]],
                         [("All desktops", "0.9 s"), ("iPhone Chrome", "0.9 s"), ("iPhone Safari", "0.3 s")])
        _, head, _ = next(t for t in speed.tables(got) if t[0] == "Slowest controls")
        self.assertEqual(head[2], "Browser")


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
        self.assertEqual(first, {"page": "Run from a link", "browser": "Windows other", "visits": 21, "typical": "1.1 s",
                                 "slow": "1.6 s", "before": "3.0 s", "download": "0.1 s"})
        self.assertEqual(second, {"page": "Switching runs", "browser": "Windows other", "visits": 2, "typical": "0.5 s",
                                  "slow": "max 0.9 s", "before": "too few (1)", "download": "-"})

    def test_the_rest(self):
        got = self.got
        self.assertEqual(got["left"], [("Run", 1)])
        self.assertEqual(got["failed"], [("Cards", 2)])
        self.assertEqual((got["taps"]["count"], got["taps"]["median_slowest"], got["taps"]["modded"],
                          got["taps"]["modded_slowest"], got["taps"]["modded_closed"],
                          got["taps"]["other_closed"], got["taps"]["ev"]),
                         (8, "0.3 s", 2, "2.5 s", 1, 2, "1.8 s"))
        self.assertEqual(got["taps"]["controls"][0], ("modded", "Cards", "Windows other", "2.5 s"))
        self.assertEqual(got["errors"], [("TypeError", "app.js:1", 2), ("RangeError", "app.js:9", 1)])
        self.assertEqual(got["versions"], [("0a1b2c3d", DAY, 31, "1.1 s", 21)])
        self.assertEqual((got["received"], got["dropped"]), (31, 0))

    def test_the_text_and_html(self):
        text = speed.format_text(self.got)
        for piece in ("Run from a link", "max 0.9 s", "too few (1)", "Left before it was drawn", "Failed to load",
                      "app.js:1", "Reports received: 31, dropped by limit: 0, sent twice: 0. Automated browsers are left out."):
            self.assertIn(piece, text)
        self.assertIn("Median of each view's slowest tap", text)
        self.assertRegex(text, r"Modded pop-ups closed by themselves +1 of 2 taps")
        self.assertNotIn("Modded taps", text)
        html = digest_html.speed_section(self.got)
        self.assertIn("Page speed", html)
        self.assertIn("3-act run, from a link", html)
        self.assertNotIn("slowest tap", html)

    def test_the_html_escapes_what_it_is_given(self):
        self.got["partial"] = ["<script>"]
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

    def assert_partial(self, reason, views_count, files_fetched=None):
        with patch.object(self.logs, "get", wraps=self.logs.get) as gets:
            headline, text, counted, _ = self.run_section()
        if files_fetched is not None:
            self.assertEqual(gets.call_count, files_fetched)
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
            self.assert_partial("", 2, files_fetched=2)

    def test_the_file_limit(self):
        for hour in range(3):
            self.log(hour, [ping("/"), perf()])
        for hour in range(3, 9):
            self.log(hour, [ping("/")])
        with patch.object(handler, "VIEWS_MAX_FILES", 2), \
                patch.object(self.logs, "list_sizes", wraps=self.logs.list_sizes) as listed:
            self.assert_partial("2 files (2 of at least 3 log files read)", 2, files_fetched=2)
        self.assertEqual(listed.call_args.args[1], 3)

    def test_listing_stops_once_enough_files_are_known(self):
        asked = []

        class Paginator:
            def paginate(self, **kw):
                for n in range(10):
                    asked.append(n)
                    yield {"Contents": [{"Key": f"k{n}-{i}", "Size": 7} for i in range(1000)]}

        s3 = handler.S3Store.__new__(handler.S3Store)
        s3._bucket, s3._s3 = "logs", type("Client", (), {"get_paginator": lambda self, name: Paginator()})()
        found = s3.list_sizes("k", 4001)
        self.assertEqual((len(found), found[0], len(asked)), (4001, ("k0-0", 7), 5))

    def test_the_local_store_lists_sizes(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = handler.DirStore(tmp)
            for name, data in (("b", b"22"), ("a", b"1"), ("c", b"333")):
                store.put(f"site/{name}.gz", data, {}, None)
            self.assertEqual(store.list_sizes("site/", 2), [("site/a.gz", 1), ("site/b.gz", 2)])

    def test_an_earlier_partial_day_is_named_while_in_the_window(self):
        for day, speed_part in (("2026-11-15", True), ("2026-11-06", False), ("2026-11-03", True)):
            doc = {"day": day, "views": 1, "partial": "partial: stopped at 60 s (1 of 2 log files read)"}
            if speed_part:
                doc["speed"] = day_doc(day, report())["speed"]
            self.store.objects[f"analytics/views/{day}.json.gz"] = (handler._pack(doc), 0.0, "e", {})
        self.log(0, [ping("/")])
        _, text, counted, _ = self.run_section()
        page_views, page_speed = text.split("Page speed")
        html = digest_html._views(counted[0], counted[1])
        for part in (page_views, html):
            self.assertIn("2026-11-15 partial: stopped at 60 s", part)
            self.assertNotIn("2026-11-06", part)  # past Page views' 7 days
        for part in (page_speed, digest_html.speed_section(counted[2])):
            self.assertIn("2026-11-15 partial", part)
            self.assertIn("2026-11-06 partial", part)
            self.assertNotIn("2026-11-03", part)  # past the two weeks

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
            html = out.read_text(encoding="utf-8")
            self.assertIn("Page speed", html)
            self.assertIn("search page_speed_full", html)


def figures(groups=(), failed=(), errors=0, dropped=0, partial=()):
    return {"received": 1, "partial": list(partial), "dropped": dropped, "groups": list(groups),
            "error_reports": errors, "failed": list(failed)}


def group(page="Overview, first load", device="phone", n=5, ms=1000, before_n=5, before_ms=1000):
    return page, device, n, ms, before_n, before_ms


FULL = ("Full tables: digest function log, search page_speed_full.", "muted")
STEADY = ("Nothing clearly slower than the week before.", "")
NO_WEEK = ("Too few visits to compare with the week before.", "")


class ShortLines(unittest.TestCase):
    def test_the_table_shows_every_figure_with_its_visits_and_a_dash_for_none(self):
        got = speed.short_table(figures([
            group("3-act run, from a link", ms=4000, n=1), group("Cards, moving to it", n=13, ms=200),
            group("Cards, first load", n=1, ms=1700), group("Overview, first load", "desktop", n=4, ms=2300),
            group("Home, first load", n=50, ms=1400)]))
        self.assertEqual(got[:4], [
            ("3-act run, from a link", "4.0 s (1)", "\u2013"), ("3-act run, switching", "\u2013", "\u2013"),
            ("Overview (first load)", "\u2013", "2.3 s (4)"), ("Cards (moving to it)", "0.2 s (13)", "\u2013")])
        self.assertEqual([r[0] for r in got[4:]], ["Relics", "Events", "Hall of Fame", "OP runs"])

    def test_only_won_three_act_runs_count_in_the_run_rows(self):
        docs = [day_doc(DAY, report(p="run", ms="4000", fa="1"), report(p="run", ms="100", b="00000001"),
                        report(p="run", k="move", ms="900", fa="1"), report(p="run", k="move", ms="50", fa="1", a="1"))]
        got = speed.short_table(speed.summary(docs, DAY))
        self.assertEqual(got[:2], [("3-act run, from a link", "4.0 s (1)", "\u2013"),
                                   ("3-act run, switching", "0.9 s (1)", "\u2013")])

    def test_slower_needs_both_a_quarter_and_half_a_second_and_five_visits_both_weeks(self):
        def line_for(**kw):
            return speed.short_lines(figures([group(**kw)]))[2]
        slower = ("Slower than the week before: Overview on phones, 1.6 s to 2.4 s", "warn")
        self.assertEqual(line_for(ms=2400, before_ms=1600), slower)
        self.assertEqual(line_for(ms=2000, before_ms=1500)[1], "warn")   # 500 ms and 33%
        self.assertEqual(line_for(ms=2500, before_ms=2000)[1], "warn")   # exactly 25% and 500 ms
        self.assertEqual(line_for(ms=1499, before_ms=1000), STEADY)      # 49%, 499 ms
        self.assertEqual(line_for(ms=2400, before_ms=2000), STEADY)      # 400 ms, 20%
        self.assertEqual(line_for(ms=2499, before_ms=2000), STEADY)      # under 25%
        self.assertEqual(line_for(ms=2400, before_ms=1000, before_n=4), NO_WEEK)
        self.assertEqual(line_for(ms=2400, before_ms=1000, n=4), NO_WEEK)
        moved = line_for(page="Switching runs", device="desktop", ms=1500, before_ms=500)
        self.assertEqual(moved[0], "Slower than the week before: Switching runs on computers, 0.5 s to 1.5 s")

    def test_a_part_comparison_does_not_claim_everything_is_fine(self):
        got = speed.short_lines(figures([group(), group("Cards, first load", "desktop", before_n=4)]))
        self.assertIn(("Nothing clearly slower on pages with enough visits.", ""), got)
        self.assertNotIn(STEADY, got)
        # A page with too few visits this week is not shown, so it does not count.
        self.assertIn(STEADY, speed.short_lines(figures([group(), group("Cards, first load", n=4, before_n=0)])))

    def test_slow_pages_errors_partial_reads_and_dropped_reports_are_warnings(self):
        got = speed.short_lines(figures(
            [group(ms=3100, before_ms=3100), group("Cards, first load", "desktop", ms=2500, before_ms=2500),
             group("Tips, first load", "desktop", n=4, ms=9000)],
            failed=[("Run", 2), ("Cards", 1)], errors=1, dropped=7, partial=["2026-11-15 partial"]))
        self.assertEqual([line for line in got if line[1] == "warn"], [
            ("Slow: Overview on phones 3.1 s (over 2.5 s)", "warn"),
            ("1 error report, 3 failed loads.", "warn"),
            ("2026-11-15 partial", "warn"), ("Reports dropped by limit: 7.", "warn")])

    def test_the_figures_behind_the_lines_come_from_both_weeks_of_reports(self):
        docs = [day_doc(DAY, *(report(p="overview", ms=str(3000 + i)) for i in range(5)), report(ERR)),
                day_doc("2026-11-10", *(report(p="overview", ms=str(1000 + i)) for i in range(5)))]
        got = speed.format_short(speed.summary(docs, DAY)).split("\n")
        self.assertIn("Overview (first load)   3.0 s (5)  \u2013", got)
        self.assertEqual(got[-4:], ["Slower than the week before: Overview on phones, 1.0 s to 3.0 s",
                                    "Slow: Overview on phones 3.0 s (over 2.5 s)", "1 error report.", FULL[0]])

    def test_the_email_carries_the_short_lines_and_the_log_the_full_tables(self):
        store, logs = MemStore(), MemStore()
        logs.objects[f"site/EDIST.{DAY}-12.abc.gz"] = (log_file([perf()]), 0.0, "e", {})
        with contextlib.redirect_stdout(io.StringIO()) as out:
            _, text = handler.views_section(store, DAY, logs, "site/EDIST.")
        section = text.split("Page speed\n----------\n")[1]
        self.assertRegex(text, r"^Visitors: \d+\. Page loads: \d+\.")
        self.assertIn("search page_speed_full.", section)
        self.assertNotIn("Reports received", section)
        event = next(line for line in out.getvalue().split("\n") if line.startswith("page_speed_full\r"))
        logged = event.split("page_speed_full\r")[1].replace("\r", "\n")
        self.assertTrue(logged.startswith("Last 7 days. Reports received: 1,"), logged)
        self.assertRegex(logged, r"\n  Run from a link +")


if __name__ == "__main__":
    unittest.main()
