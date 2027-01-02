"""The digest's Workshop section (workshop.py). Every fixture is made up, in the shape of Steam's
markup; nothing here touches the network."""
import contextlib
import gzip
import io
import json
import os
import sys
import unittest
import urllib.error
from pathlib import Path
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(REPO / "infra" / "tests"), str(REPO), str(REPO / "infra" / "lambda" / "ingest"),
                str(REPO / "tools"), str(REPO / "tools" / "power_curve")]

import digest_html  # noqa: E402
import handler  # noqa: E402
import workshop  # noqa: E402
from test_ingest import MemStore  # noqa: E402

NOW = 1_800_000_000
DAY = 86400
OWNER_ACCOUNT = 111
CREATOR = str(workshop.ACCOUNT_BASE + OWNER_ACCOUNT)


def comment(ident, account=222, when=NOW - 3600, name="Test Player", text="Nice mod"):
    return f'''
<div data-panel="{{}}" class="commentthread_comment responsive_body_text   " id="comment_{ident}">
  <div class="commentthread_comment_avatar playerAvatar offline">
    <a href="https://example.invalid/p" data-miniprofile="{account}"><img src="a.jpg"></a>
  </div>
  <div class="commentthread_comment_content">
    <div class="commentthread_comment_author">
      <a class="hoverunderline commentthread_author_link" href="https://example.invalid/p" data-miniprofile="{account}">
        <bdi>{name}</bdi></a>
      <span class="commentthread_comment_timestamp" title="x" data-timestamp="{when}">Jan 1&nbsp;</span>
    </div>
    <div class="commentthread_comment_text" id="comment_content_{ident}">
      {text}
    </div>
  </div>
</div>'''


def reply(*blocks, total=None):
    return json.dumps({"success": True, "total_count": len(blocks) if total is None else total,
                       "comments_html": "".join(blocks)})


def topic(ident, title="A question", replies=0, when=NOW - 3600, pinned=False):
    return f'''
<div data-miniprofile="222" class="forum_topic unread{' locked sticky' if pinned else ''}" id="forum_General_1_{ident}" data-gidforumtopic="{ident}">
  <div class="forum_topic_reply_count"><img src="c.png"> {replies:,}</div>
  <div class="forum_topic_lastpost" data-timestamp="{when}">just now</div>
  <a class="forum_topic_overlay" href="https://example.invalid/t"></a>
  <div class="forum_topic_name ">{title}</div>
  <div class="forum_topic_op">Test Player</div>
</div>'''


def forum(*rows, listed=None):
    n = len(rows) if listed is None else listed
    return f'''<div class="forum_paging_summary">Showing <span id="forum_General_1_pagestart">{min(n, 1)}</span>-
<span id="forum_General_1_pageend">{n}</span> of <span id="forum_General_1_pagetotal">{n}</span></div>
<div class="forum_topics">{"".join(rows)}</div>'''


NUMBERS = {"subscriptions": 37, "lifetime_subscriptions": 52, "views": 1200, "favorited": 3}


def details(**over):
    item = {"publishedfileid": workshop.ITEM_ID, "result": 1, "creator": CREATOR, **NUMBERS, **over}
    return json.dumps({"response": {"result": 1, "publishedfiledetails": [item]}})


def steam(comments=None, discussions=None, metrics=None):
    """A fetch() over made-up pages; a source given as an exception raises it."""
    pages = {workshop.DETAILS_URL: details() if metrics is None else metrics,
             workshop.RENDER_URL.format(creator=CREATOR, count=workshop.COMMENT_COUNT):
                 reply() if comments is None else comments,
             workshop.DISCUSSIONS_URL: forum() if discussions is None else discussions}

    def fetch(url, data=None):
        assert (data is not None) == (url == workshop.DETAILS_URL)
        if isinstance(pages[url], Exception):
            raise pages[url]
        return pages[url]
    return fetch


def collect(state=None, now=NOW, **pages):
    with contextlib.redirect_stdout(io.StringIO()):
        return workshop.collect(state or {}, now, steam(**pages))


class ParseTests(unittest.TestCase):
    def test_first_run_window_is_seven_days(self):
        report = collect(comments=reply(comment(2, when=NOW - 6 * DAY), comment(1, when=NOW - 8 * DAY)))
        self.assertEqual([i["time"] for i in report["items"]], [NOW - 6 * DAY])
        self.assertEqual(report["failed"], [])
        self.assertEqual(report["state"]["comments"], {"last_ok": NOW, "seen": ["1", "2"]})
        self.assertEqual(report["state"]["creator"], CREATOR)

    def test_new_means_unseen_and_after_last_ok_less_a_day(self):
        state = {"creator": CREATOR, "comments": {"last_ok": NOW - DAY, "seen": ["1"]}}
        report = collect(state, comments=reply(comment(1), comment(2, when=NOW - DAY - 3600, text="late"),
                                               comment(3, when=NOW - 3 * DAY)))
        self.assertEqual([i["text"] for i in report["items"]], ["late"])

    def test_owner_is_left_out_and_an_all_owner_page_is_not_a_failure(self):
        report = collect(comments=reply(comment(1, account=OWNER_ACCOUNT), comment(2, account=OWNER_ACCOUNT)))
        self.assertEqual((report["items"], report["failed"]), ([], []))
        self.assertEqual(report["found"]["comments"], 2)

    def test_partial_parse_shows_what_parsed_and_keeps_the_state(self):
        before = {"creator": CREATOR, "comments": {"last_ok": NOW - DAY, "seen": ["9"]}}
        report = collect(before, comments=reply(comment(1), total=2))
        self.assertEqual((len(report["items"]), report["failed"]), (1, ["comments"]))
        self.assertEqual(report["state"]["comments"], before["comments"])
        self.assertIn("discussions", report["state"])  # the sources are independent

    def test_fetch_failure_keeps_that_sources_state(self):
        before = {"creator": CREATOR, "discussions": {"last_ok": NOW - DAY, "topics": {"5": 1}}}
        report = collect(before, discussions=OSError("429"), comments=reply(comment(1)))
        self.assertEqual(report["failed"], ["discussions"])
        self.assertEqual(report["state"]["discussions"], before["discussions"])
        self.assertEqual(report["state"]["comments"]["last_ok"], NOW)

    def test_new_topic_and_new_replies(self):
        state = {"discussions": {"last_ok": NOW - DAY, "topics": {"5": 1, "6": 4}}}
        report = collect(state, discussions=forum(topic(5, "Old one", 3), topic(6, replies=4),
                                                  topic(7, "Fresh", 1_200)))
        self.assertEqual({(i["kind"], i["name"], i["text"]) for i in report["items"]},
                         {("new_replies", "Old one", ""), ("new_topic", "Fresh", "")})
        self.assertEqual(report["state"]["discussions"]["topics"], {"5": 3, "6": 4, "7": 1200})
        self.assertEqual(workshop.summary(report), "1 new discussion, 1 updated discussion")
        self.assertEqual(workshop.subject_piece(report), "Workshop discussion activity")

    def test_empty_forum_is_fine_and_another_page_is_not(self):
        self.assertEqual(collect()["failed"], [])
        self.assertEqual(collect(discussions="<title>Error</title>")["failed"], ["discussions"])
        self.assertEqual(collect(discussions=forum(topic(1), listed=2))["failed"], ["discussions"])

    def test_a_full_page_may_carry_pinned_topics_on_top(self):
        rows = [topic(n) for n in range(1, 16)] + [topic(99, pinned=True)]
        self.assertEqual(collect(discussions=forum(*rows, listed=15))["failed"], [])
        broken = rows[:-1] + [rows[-1].replace("forum_topic_reply_count", "other")]
        self.assertEqual(collect(discussions=forum(*broken, listed=15))["failed"], ["discussions"])

    def test_a_pinned_topic_loses_steams_label(self):
        [t] = workshop.parse_topics(topic(1, '<span class="forum_topic_label sticky_label">PINNED:</span>\n Read me'))
        self.assertEqual(t["title"], "Read me")

    def test_text_is_stripped_unescaped_and_cut(self):
        report = collect(comments=reply(comment(
            1, text='A &amp; B<br><a href="https://example.invalid/x">link</a> <blockquote><div>q</div>'
                    '</blockquote> &lt;script&gt;alert(1)&lt;/script&gt;')))
        self.assertEqual(report["items"][0]["text"], "A & B link q <script>alert(1)</script>")
        long = collect(comments=reply(comment(1, text="x" * 500)))["items"][0]["text"]
        self.assertEqual((len(long), long[-1]), (workshop.TEXT_CHARS, "\u2026"))

    def test_the_html_escapes_and_links_nothing_from_players(self):
        report = collect(comments=reply(comment(1, name="&lt;b&gt;N", text=(
            "&lt;script&gt;x&lt;/script&gt; &amp;amp; https://example.invalid/bad"))),
            discussions=forum(topic(2, "&lt;i&gt;T")))
        report["date_text"] = handler._workshop_date
        out = digest_html._workshop(report)
        self.assertIn("&lt;script&gt;x&lt;/script&gt; &amp;amp; https://example.invalid/bad", out)
        self.assertNotIn("<script>", out)
        self.assertNotIn("<b><b>", out)
        self.assertNotIn("<i>T", out)
        self.assertEqual(out.count("<a "), 2)  # the two section links only

    def test_five_rows_and_the_rest_counted(self):
        report = collect(comments=reply(*(comment(n, when=NOW - n, text=f"text{n}") for n in range(1, 8))))
        text = workshop.text_section(report, handler._workshop_date)
        self.assertIn("text5", text)
        self.assertNotIn("text6", text)
        self.assertIn("and 2 more", text)
        self.assertIn("7 new comments", text)

    def test_the_date_is_chicagos(self):
        self.assertEqual(handler._workshop_date(1_798_693_200), "Dec 30")  # 2026-12-31 05:00 UTC


class MetricsTests(unittest.TestCase):
    def test_no_change_on_the_first_run_then_the_change_since_the_saved_one(self):
        first = collect()
        self.assertEqual(workshop.metrics_line(first),
                         "37 subscribers \u00b7 52 lifetime subscribers \u00b7 1,200 unique visitors \u00b7 3 favorites")
        second = collect(first["state"], metrics=details(subscriptions=39, favorited=2))
        self.assertIn("39 subscribers (+2)", workshop.metrics_line(second))
        self.assertIn("52 lifetime subscribers (+0)", workshop.metrics_line(second))
        self.assertIn("2 favorites (-1)", workshop.metrics_line(second))

    def test_a_missing_or_non_numeric_field_fails_the_source_and_keeps_its_state(self):
        state = collect()["state"]
        for bad in (details(views="many"), details(views=None), details(views=True), details(result=9)):
            report = collect(state, now=NOW + DAY, metrics=bad)
            self.assertEqual(report["failed"], ["metrics"])
            self.assertEqual(report["state"]["metrics"], state["metrics"])
        self.assertIn("37 subscribers (+0)", workshop.metrics_line(collect(state, metrics=details(views="many"))))

    def test_comments_use_the_saved_creator_and_fail_without_one(self):
        down = OSError("no")
        self.assertEqual(collect(metrics=down)["failed"], ["metrics", "comments"])
        self.assertEqual(collect({"creator": CREATOR}, metrics=down)["failed"], ["metrics"])


class FetcherTests(unittest.TestCase):
    class Reply(io.BytesIO):
        def __init__(self, body, encoding=None):
            super().__init__(body)
            self.headers = {"Content-Encoding": encoding} if encoding else {}

    def fetcher(self, body, encoding=None, clock=lambda: 0.0):
        return workshop.Fetcher(lambda req, timeout: self.Reply(body, encoding), clock)

    def test_gzip_is_read_and_the_size_is_capped(self):
        self.assertEqual(self.fetcher(gzip.compress(b"hi"), "gzip")("https://x"), "hi")
        big = b"x" * (workshop.MAX_BYTES + 1)
        for f in (self.fetcher(big), self.fetcher(gzip.compress(big), "gzip")):
            with self.assertRaises(workshop.WorkshopError):
                f("https://x")

    def test_the_budget_is_shared(self):
        now = [0.0]
        f = self.fetcher(b"ok", clock=lambda: now[0])
        self.assertEqual(f("https://x"), "ok")
        now[0] = workshop.TOTAL_BUDGET_S + 1
        with self.assertRaises(workshop.WorkshopError):
            f("https://x")


class RetryTests(unittest.TestCase):
    """A 429 gets one more try, only when the wait is short and inside the budget."""

    def fetcher(self, *answers):
        """A Fetcher whose requests get `answers` in turn: bytes, or (status, Retry-After)."""
        self.now, self.slept, self.asked = [0.0], [], 0
        queue = list(answers)

        def urlopen(req, timeout):
            got = queue[min(self.asked, len(queue) - 1)]
            self.asked += 1
            if isinstance(got, bytes):
                return FetcherTests.Reply(got)
            code, after = got
            headers = {} if after is None else {"Retry-After": after}
            raise urllib.error.HTTPError(req.full_url, code, "no", headers, None)

        def sleep(s):
            self.slept.append(s)
            self.now[0] += s
        return workshop.Fetcher(urlopen, lambda: self.now[0], sleep)

    def refused(self, f, code=429):
        with self.assertRaises(urllib.error.HTTPError) as got:
            f("https://x")
        self.assertEqual(got.exception.code, code)

    def test_a_429_is_retried_after_the_wait_asked_for_or_5_s(self):
        for after, wait in ((None, 5), ("2", 2), ("5", 5)):
            with self.subTest(after=after):
                self.assertEqual(self.fetcher((429, after), b"ok")("https://x"), "ok")
                self.assertEqual((self.asked, self.slept), (2, [wait]))

    def test_429_twice_fails_the_source_after_two_requests(self):
        f = self.fetcher((429, None))
        out = {"items": [], "metrics": [], "failed": [], "notes": [], "found": {}}
        with contextlib.redirect_stdout(io.StringIO()), \
                patch.object(workshop, "_metrics", lambda *a: None), \
                patch.object(workshop, "_comments", lambda *a: None):
            out = workshop.collect({}, NOW, f)
        self.assertEqual(out["failed"], ["discussions"])
        self.assertEqual((self.asked, self.slept), (2, [5]))
        self.assertNotIn("discussions", out["state"])

    def test_a_long_retry_after_is_not_waited_for(self):
        self.refused(self.fetcher((429, "6"), b"ok"))
        self.assertEqual((self.asked, self.slept), (1, []))

    def test_a_retry_after_that_is_not_a_whole_number_is_not_retried(self):
        for after in ("Wed, 21 Oct 2026 07:28:00 GMT", "soon", "1.5", ""):
            with self.subTest(after=after):
                self.refused(self.fetcher((429, after), b"ok"))
                self.assertEqual((self.asked, self.slept), (1, []))

    def test_no_retry_when_the_wait_does_not_fit_the_budget(self):
        f = self.fetcher((429, None), b"ok")
        self.now[0] = workshop.TOTAL_BUDGET_S - 5
        self.refused(f)
        self.assertEqual((self.asked, self.slept), (1, []))

    def test_other_http_errors_are_not_retried(self):
        for code in (403, 500, 503):
            with self.subTest(code=code):
                self.refused(self.fetcher((code, "1"), b"ok"), code)
                self.assertEqual((self.asked, self.slept), (1, []))


class HandlerTests(unittest.TestCase):
    def setUp(self):
        self.store = MemStore()
        self.store.clock = NOW

    def run_digest(self, event=None, send=True, real_send=False, **pages):
        sent = []

        def deliver(subject, text, html):
            sent.append((subject, text, html))
            if isinstance(send, Exception):
                raise send
            return send
        with patch.object(handler, "_get_store", return_value=self.store), \
                patch.object(handler.time, "time", return_value=NOW), \
                patch.object(handler, "record_adoption"), \
                patch.object(handler, "feedback_sections", return_value=[("Feedback " * 8, "f")]), \
                patch.object(handler, "_send_digest", handler._send_digest if real_send else deliver), \
                patch.object(workshop, "Fetcher", lambda: steam(**pages)), \
                patch.object(handler.spirenet, "rows", return_value=[]), \
                patch.object(handler, "_live_deployed", side_effect=OSError), \
                patch.dict(os.environ, {}, clear=False), contextlib.redirect_stdout(io.StringIO()) as out:
            os.environ.pop("ACCESS_LOG_BUCKET", None)
            os.environ.pop("ADOPTION_TABLE", None)
            result = handler.digest_handler(event or {}, None)
        return sent, result, out.getvalue()

    def saved(self):
        got = self.store.get(workshop.STATE_KEY)
        return json.loads(gzip.decompress(got[0])) if got else None

    def test_news_leads_the_email_and_the_subject_and_is_saved(self):
        [(subject, text, html)], _, _ = self.run_digest(comments=reply(comment(1), comment(2)))
        self.assertTrue(text.index("Workshop\n") < text.index("Site total"))
        piece = "2 new Workshop comments"
        self.assertTrue(0 <= subject.index(piece) <= 99 - len(piece), subject)
        self.assertLess(subject.index(piece), subject.index("Feedback"))
        self.assertNotIn("Nice mod", subject)
        self.assertLess(html.index("Site total"), html.index(">Workshop<"))
        self.assertLess(html.index(">Workshop<"), html.index(">Health<"))
        self.assertLess(html.index(">Workshop<"), html.index("37 subscribers"))
        self.assertIn("37 subscribers", text)
        self.assertEqual(self.saved()["comments"]["seen"], ["1", "2"])

    def test_a_quiet_day_is_a_line_and_the_numbers_below_health(self):
        [(subject, text, html)], _, _ = self.run_digest()
        self.assertNotIn("orkshop", subject)
        self.assertLess(text.index("Health"), text.index(workshop.QUIET))
        self.assertLess(html.index(">Health<"), html.index(workshop.QUIET))
        for part in (text, html):
            self.assertLess(part.index(workshop.QUIET), part.index("37 subscribers"))
        self.assertEqual(self.saved()["metrics"]["values"], NUMBERS)

    def test_a_failure_is_named(self):
        [(subject, text, html)], _, _ = self.run_digest(comments=OSError("no"))
        self.assertIn(" | workshop: check", subject)
        for part in (text, html):
            self.assertIn("Could not read the Workshop comments from Steam", part)

    def test_an_error_in_the_workshop_code_never_stops_the_email(self):
        with patch.object(workshop, "collect", side_effect=RuntimeError("x")):
            [(subject, text, _)], _, _ = self.run_digest()
        self.assertIn("workshop: check", subject)
        self.assertIn("Could not read the Workshop discussions from Steam", text)
        self.assertIsNone(self.saved())

    def test_an_error_in_the_html_block_keeps_the_html_email(self):
        with patch.object(digest_html, "_workshop", side_effect=RuntimeError("x")):
            [(_, _, html)], _, _ = self.run_digest(comments=reply(comment(1)))
        self.assertIn("Site total", html)
        self.assertIn("The Workshop section could not be drawn", html)
        for url in (workshop.COMMENTS_PAGE_URL, workshop.DISCUSSIONS_URL):
            self.assertIn(url, html)

    def test_send_failure_keeps_the_state(self):
        self.run_digest(send=False, comments=reply(comment(1)))
        self.assertIsNone(self.saved())
        with self.assertRaises(RuntimeError):
            self.run_digest(send=RuntimeError("sns"), comments=reply(comment(1)))
        self.assertIsNone(self.saved())

    def test_the_sns_fallback_saves_the_state_only_with_a_topic(self):
        for topic_arn, expected in (("", None), ("arn:test", ["1"])):
            with patch.object(handler, "_alert") as alert, \
                    patch.dict(os.environ, {"ALERT_TOPIC_ARN": topic_arn, "DIGEST_FROM": ""}):
                self.run_digest(real_send=True, comments=reply(comment(1)))
            alert.assert_called_once()
            self.assertEqual(self.saved() and self.saved()["comments"]["seen"], expected)

    def test_a_dry_run_with_a_backfill_writes_nothing(self):
        with patch.object(handler, "build_digest", side_effect=AssertionError):
            sent, result, _ = self.run_digest({"workshopDryRun": True, "adoptionBackfill": 1})
        self.assertEqual((sent, self.saved(), result["new"]), ([], None, 0))

    def test_more_new_comments_than_a_page_is_said(self):
        note = "More new Workshop comments than shown here: see Steam"
        page = [comment(i) for i in range(1, workshop.COMMENT_COUNT + 1)]
        [(_, text, html)], _, _ = self.run_digest(comments=reply(*page, total=workshop.COMMENT_COUNT + 1))
        for part in (text, html):
            self.assertIn(note, part)
        self.assertEqual(len(self.saved()["comments"]["seen"]), workshop.COMMENT_COUNT)
        [(_, text, _)], _, _ = self.run_digest(comments=reply(*page, total=workshop.COMMENT_COUNT + 1))
        self.assertNotIn(note, text)

    def test_more_new_discussions_than_a_page_is_said(self):
        note = "More new Workshop discussions than shown here: see Steam"
        rows = [topic(i) for i in range(1, workshop.TOPICS_PER_PAGE + 1)]
        page = forum(*rows).replace('pagetotal">15<', 'pagetotal">16<')
        [(_, text, html)], _, _ = self.run_digest(discussions=page)
        for part in (text, html):
            self.assertIn(note, part)
        self.assertEqual(len(self.saved()["discussions"]["topics"]), workshop.TOPICS_PER_PAGE)
        [(_, text, _)], _, _ = self.run_digest(discussions=page)
        self.assertNotIn(note, text)

    def test_a_failed_state_save_is_logged_not_raised(self):
        real = self.store.put

        def put(key, *a):
            if key == workshop.STATE_KEY:
                raise OSError("denied")
            return real(key, *a)
        with patch.object(self.store, "put", put):
            _, _, log = self.run_digest()
        self.assertIn("workshop_state_save_failed", log)

    def test_backfill_leaves_the_workshop_alone(self):
        with patch.object(workshop, "collect", side_effect=AssertionError) as called, \
                patch.object(handler, "build_digest", side_effect=lambda s, n, t: t.update(
                    TotalPlayers=0, TotalRuns=0)):
            sent, _, _ = self.run_digest({"adoptionBackfill": 1})
        called.assert_not_called()
        self.assertEqual((sent, self.saved()), ([], None))

    def test_dry_run_prints_counts_only(self):
        sent, result, log = self.run_digest({"workshopDryRun": True}, comments=reply(comment(1)))
        self.assertEqual(result, {"found": {"metrics": 4, "comments": 1, "discussions": 0}, "new": 1,
                                  "failed": []})
        self.assertNotIn("Nice mod", log)
        self.assertNotIn("Test Player", log)
        self.assertEqual((sent, self.saved()), ([], None))


if __name__ == "__main__":
    unittest.main()
