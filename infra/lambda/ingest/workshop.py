"""The Steam Workshop page of the in-game mod, checked for the morning digest: item numbers, new
comments and discussion activity. Anonymous requests, stdlib only, and everything read from Steam is
untrusted.

The three sources are read and judged on their own. A source that cannot be fetched, or whose page
does not parse to exactly what it says it holds, is "failed": whatever did parse is still shown
with a warning, and its saved state is left alone, so nothing is lost to a bad read.

State (handler saves it to STATE_KEY only after the email has been sent):

    {"creator": <item creator's steamid64, from the item details>,
     "metrics": {"last_ok": <request start time>, "values": {<METRICS field>: <number>}},
     "comments": {"last_ok": <request start time>, "seen": [<comment id>, ...]},
     "discussions": {"last_ok": <request start time>, "topics": {<topic id>: <reply count>}}}
"""
import gzip
import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
import zlib
from html.parser import HTMLParser

ITEM_ID = "3838251909"
DETAILS_URL = "https://api.steampowered.com/ISteamRemoteStorage/GetPublishedFileDetails/v1/"
DETAILS_BODY = urllib.parse.urlencode({"itemcount": 1, "publishedfileids[0]": ITEM_ID}).encode()
# (field of the item details, the word shown after its number)
METRICS = (("subscriptions", "subscribers"), ("lifetime_subscriptions", "lifetime subscribers"),
           ("views", "unique visitors"), ("favorited", "favorites"))
COMMENTS_PAGE_URL = f"https://steamcommunity.com/sharedfiles/filedetails/comments/{ITEM_ID}"
DISCUSSIONS_URL = f"https://steamcommunity.com/sharedfiles/filedetails/discussions/{ITEM_ID}"
RENDER_URL = ("https://steamcommunity.com/comment/PublishedFile_Public/render/{creator}/"
              f"{ITEM_ID}/?start=0&count={{count}}")
STATE_KEY = "analytics/health/workshop.json.gz"
SOURCES = ("metrics", "comments", "discussions")

USER_AGENT = "slay-my-stats"
SOCKET_TIMEOUT_S = 8
TOTAL_BUDGET_S = 20
RETRY_WAIT_S = 5  # after a 429 without Retry-After, and the longest wait worth a retry
MAX_BYTES = 2 * 1024 * 1024
COMMENT_COUNT = 50
TOPICS_PER_PAGE = 15
MAX_SEEN = 500
FIRST_WINDOW_S = 7 * 86400
OVERLAP_S = 86400
TEXT_CHARS = 300
SHOWN = 5
ACCOUNT_BASE = 76561197960265728  # Steam-wide constant, nobody's ID: steamid64 = this + data-miniprofile  secrets-ok


class WorkshopError(Exception):
    pass


# ---------------------------------------------------------------------------
# Fetching
# ---------------------------------------------------------------------------

class Fetcher:
    """GET (POST with `data`) within one total time budget shared by every request. A request
    answered 429 (Too Many Requests) is tried once more, when the wait is short and fits."""

    def __init__(self, urlopen=None, clock=time.monotonic, sleep=time.sleep):
        self._urlopen = urlopen or urllib.request.urlopen
        self._clock = clock
        self._sleep = sleep
        self._deadline = clock() + TOTAL_BUDGET_S

    def _left(self) -> float:
        left = self._deadline - self._clock()
        if left <= 0:
            raise WorkshopError("time budget spent")
        return left

    def __call__(self, url: str, data: bytes | None = None) -> str:
        try:
            return self._request(url, data)
        except urllib.error.HTTPError as e:
            if e.code != 429:
                raise
            after = e.headers.get("Retry-After") if e.headers else None
            wait = RETRY_WAIT_S if after is None else _whole(after)  # None: a date or other text
            if wait is None or wait > RETRY_WAIT_S or wait >= self._deadline - self._clock():
                raise
        self._sleep(wait)
        return self._request(url, data)

    def _request(self, url: str, data: bytes | None) -> str:
        req = urllib.request.Request(url, data=data,
                                     headers={"User-Agent": USER_AGENT, "Accept-Encoding": "gzip"})
        with self._urlopen(req, timeout=min(SOCKET_TIMEOUT_S, self._left())) as resp:
            chunks, size = [], 0
            read = getattr(resp, "read1", resp.read)  # read1 returns what has arrived, so the budget is checked
            while True:
                self._left()
                chunk = read(65536)
                if not chunk:
                    break
                size += len(chunk)
                if size > MAX_BYTES:
                    raise WorkshopError("response too large")
                chunks.append(chunk)
            encoding = (resp.headers.get("Content-Encoding") or "").lower()
        raw = b"".join(chunks)
        if encoding == "gzip" or raw[:2] == b"\x1f\x8b":
            unzip = zlib.decompressobj(16 + zlib.MAX_WBITS)
            raw = unzip.decompress(raw, MAX_BYTES + 1)
            if len(raw) > MAX_BYTES or not unzip.eof:
                raise WorkshopError("compressed response too large or cut short")
        return raw.decode("utf-8", "replace")


# ---------------------------------------------------------------------------
# Parsing
# ---------------------------------------------------------------------------

_VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "source", "track", "wbr"}


def _squash(parts) -> str:
    return " ".join("".join(parts).split())


def _whole(text) -> int | None:
    digits = (text or "").replace(",", "").strip()
    return int(digits) if digits.isascii() and digits.isdigit() else None


class _Blocks(HTMLParser):
    """Collects records: each element with the class `record` starts one, and the text inside each
    element with a class in `fields` is gathered under that field. Markup typed by a player arrives
    escaped, so it can't open a record; only Steam's own tags have classes."""

    def __init__(self, record: str, fields: dict):
        super().__init__(convert_charrefs=True)  # also html.unescape()s text and attributes
        self.record, self.fields = record, fields
        self.records = []
        self._field, self._tag, self._depth = None, None, 0

    def handle_starttag(self, tag, attrs):
        attrs = {k: v or "" for k, v in attrs}
        classes = attrs.get("class", "").split()
        if self._field:
            if tag == "br":
                self.records[-1][self._field].append(" ")
            elif tag == "img":
                self.records[-1][self._field].append(attrs.get("alt", ""))  # Steam's emoticons
            elif tag == self._tag:
                self._depth += 1
            if tag in ("div", "blockquote", "li", "p"):
                self.records[-1][self._field].append(" ")
            return
        if self.record in classes:
            self.records.append({"attrs": attrs, **{name: [] for name in self.fields.values()}})
        if not self.records:
            return
        self.on_tag(self.records[-1], classes, attrs)
        for cls, name in self.fields.items():
            if cls in classes and tag not in _VOID:
                self._field, self._tag, self._depth = name, tag, 1
                self.records[-1]["has_" + name] = True

    def on_tag(self, record, classes, attrs):
        pass

    def handle_endtag(self, tag):
        if self._field and tag == self._tag:
            self._depth -= 1
            if not self._depth:
                self._field = None

    def handle_data(self, data):
        if self._field:
            self.records[-1][self._field].append(data)


class _Comments(_Blocks):
    def __init__(self):
        super().__init__("commentthread_comment", {"commentthread_author_link": "name",
                                                    "commentthread_comment_text": "text"})

    def on_tag(self, record, classes, attrs):
        if "commentthread_author_link" in classes:
            record["account"] = _whole(attrs.get("data-miniprofile"))
        if "commentthread_comment_timestamp" in classes:
            record["time"] = _whole(attrs.get("data-timestamp"))


def parse_comments(comments_html: str) -> list[dict]:
    """[{"id", "account", "time", "name", "text"}] for every comment that parsed completely."""
    parser = _Comments()
    parser.feed(comments_html)
    parser.close()
    out = []
    for r in parser.records:
        got = re.fullmatch(r"comment_(\d{1,24})", r["attrs"].get("id", ""))
        if got and r.get("account") is not None and r.get("time") and r.get("has_text"):
            out.append({"id": got[1], "account": r["account"], "time": r["time"],
                        "name": _squash(r["name"]), "text": _squash(r["text"])})
    return out


class _Topics(_Blocks):
    def __init__(self):
        super().__init__("forum_topic", {"forum_topic_name": "title", "forum_topic_reply_count": "replies"})

    def on_tag(self, record, classes, attrs):
        if "forum_topic_lastpost" in classes:
            record["time"] = _whole(attrs.get("data-timestamp"))


def parse_topics(page: str) -> list[dict]:
    """[{"id", "title", "replies", "time", "pinned"}] for every topic row that parsed completely."""
    parser = _Topics()
    parser.feed(page)
    parser.close()
    out = []
    for r in parser.records:
        ident = r["attrs"].get("data-gidforumtopic", "")
        replies = _whole(_squash(r["replies"]))
        title = _squash(r["title"]).removeprefix("PINNED:").strip()  # Steam's label on pinned topics
        if ident.isdigit() and title and replies is not None and r.get("time"):
            out.append({"id": ident, "title": title, "replies": replies, "time": r["time"],
                        "pinned": "sticky" in r["attrs"].get("class", "").split()})
    return out


def listed_topics(page: str) -> int:
    """How many topics the forum page says it shows; raises when this isn't the forum page."""
    total = re.search(r'id="forum_[A-Za-z0-9_]+_pagetotal"[^>]*>\s*([\d,]+)\s*<', page)
    start = re.search(r'id="forum_[A-Za-z0-9_]+_pagestart"[^>]*>\s*([\d,]+)\s*<', page)
    end = re.search(r'id="forum_[A-Za-z0-9_]+_pageend"[^>]*>\s*([\d,]+)\s*<', page)
    if not (total and start and end):
        raise WorkshopError("not the forum page")
    n = _whole(total[1])
    return 0 if n == 0 else _whole(end[1]) - _whole(start[1]) + 1


# ---------------------------------------------------------------------------
# The three sources
# ---------------------------------------------------------------------------

def _is_new(when: int, last_ok, now: float) -> bool:
    return when > (now - FIRST_WINDOW_S if last_ok is None else last_ok - OVERLAP_S)


def _metrics(fetch, state: dict, now: float, out: dict) -> None:
    """Fills out["metrics"] with [(number, change or None, word)], keeps the creator's ID, and
    sets state["metrics"] when every number was there."""
    reply = json.loads(fetch(DETAILS_URL, DETAILS_BODY))
    item = reply["response"]["publishedfiledetails"][0]
    if not (isinstance(item, dict) and str(item.get("publishedfileid")) == ITEM_ID and item.get("result") == 1):
        raise WorkshopError("item details not as expected")
    creator = str(item.get("creator"))
    if re.fullmatch(r"\d{17}", creator):
        state["creator"] = creator
    before = (state.get("metrics") or {}).get("values") or {}
    values, missing = {}, []
    for field, word in METRICS:
        n = item.get(field)
        n = _whole(n) if isinstance(n, str) else n
        if type(n) is not int or n < 0:  # bool is an int to isinstance
            missing.append(field)
            continue
        values[field] = n
        out["metrics"].append((n, n - before[field] if field in before else None, word))
    out["found"]["metrics"] = len(values)
    if missing:
        raise WorkshopError("missing " + ", ".join(missing))
    state["metrics"] = {"last_ok": now, "values": values}


def _comments(fetch, state: dict, now: float, out: dict) -> None:
    """Fills out["items"] with the new comments and sets state["comments"] on success."""
    creator = state.get("creator")
    if not creator:
        raise WorkshopError("creator unknown: the item details have not been read")
    reply = json.loads(fetch(RENDER_URL.format(creator=creator, count=COMMENT_COUNT)))
    if not (isinstance(reply, dict) and reply.get("success") is True and isinstance(reply.get("comments_html"), str)
            and isinstance(reply.get("total_count"), int)):
        raise WorkshopError("comments reply not as expected")
    parsed = parse_comments(reply["comments_html"])
    have = state.get("comments") or {}
    seen = set(have.get("seen") or ())
    owner = int(creator) - ACCOUNT_BASE
    for c in parsed:
        if c["account"] != owner and c["id"] not in seen and _is_new(c["time"], have.get("last_ok"), now):
            out["items"].append({"kind": "comment", "name": c["name"], "text": _shorten(c["text"]),
                                 "time": c["time"]})
    out["found"]["comments"] = len(parsed)
    others = [c for c in parsed if c["account"] != owner]
    if reply["total_count"] > COMMENT_COUNT and others and len(out["items"]) == len(others):
        out["notes"].append("comments")  # the whole page is new, so there may be more behind it
    want = min(reply["total_count"], COMMENT_COUNT)
    if len(parsed) != want:
        raise WorkshopError(f"parsed {len(parsed)} of {want} comments")
    seen.update(c["id"] for c in parsed)
    state["comments"] = {"last_ok": now, "seen": sorted(seen, key=int)[-MAX_SEEN:]}


def _discussions(fetch, state: dict, now: float, out: dict) -> None:
    """Fills out["items"] with new topics and new replies and sets state["discussions"] on success."""
    page = fetch(DISCUSSIONS_URL)
    parsed = parse_topics(page)
    have = state.get("discussions") or {}
    known = dict(have.get("topics") or {})
    fresh = set()
    for t in parsed:
        if t["id"] not in known:
            kind = "new_topic" if _is_new(t["time"], have.get("last_ok"), now) else None
        else:
            kind = "new_replies" if t["replies"] > known[t["id"]] else None
        if kind:
            fresh.add(t["id"])
            out["items"].append({"kind": kind, "name": _shorten(t["title"]), "text": "", "time": t["time"]})
    out["found"]["discussions"] = len(parsed)
    want = listed_topics(page)
    total = _whole(re.search(r'_pagetotal"[^>]*>\s*([\d,]+)\s*<', page)[1])  # listed_topics found it
    others = [t for t in parsed if not t["pinned"]]
    if total > want and others and all(t["id"] in fresh for t in others):
        out["notes"].append("discussions")
    rows = page.count('data-gidforumtopic="')
    # On a full page the pinned topics may sit on top of the 15 the page counts.
    unpinned = sum(not t["pinned"] for t in parsed)
    if len(parsed) != rows or not (len(parsed) == want or unpinned == want == TOPICS_PER_PAGE):
        raise WorkshopError(f"parsed {len(parsed)} of {rows} rows, the page lists {want}")
    for t in parsed:
        known.pop(t["id"], None)
        known[t["id"]] = t["replies"]  # most recently seen last, so the bound drops the oldest
    state["discussions"] = {"last_ok": now, "topics": dict(list(known.items())[-MAX_SEEN:])}


def _shorten(text: str) -> str:
    return text if len(text) <= TEXT_CHARS else text[:TEXT_CHARS - 1] + "\u2026"


def collect(state: dict, now: float, fetch=None) -> dict:
    """The digest's Workshop report: {"items": newest first, "metrics": [(number, change, word)],
    "failed": [source names], "notes": [sources with more new than shown], "found": {source: number parsed}, "state": the state to save once the email has gone}.
    `now` is when the requests start, which becomes a source's last_ok."""
    fetch = fetch or Fetcher()
    state = dict(state)
    out = {"items": [], "metrics": [], "failed": [], "notes": [], "found": {}}
    for name, read in (("metrics", _metrics), ("comments", _comments), ("discussions", _discussions)):
        try:
            read(fetch, state, now, out)
        except Exception as e:  # noqa: BLE001  one source never stops the other
            out["failed"].append(name)
            print(json.dumps({"workshop_source_failed": name, "error": type(e).__name__, "detail": str(e)[:200]}))
    out["items"].sort(key=lambda i: -i["time"])
    out["state"] = state
    return out


def failed_report() -> dict:
    return {"items": [], "metrics": [], "failed": list(SOURCES), "notes": [], "found": {}, "state": None}


def read_state(store) -> dict:
    """The saved state, or {} on a first run or when the file can't be read back."""
    got = store.get(STATE_KEY)
    if not got:
        return {}
    try:
        state = json.loads(gzip.decompress(got[0]))
    except (OSError, ValueError, EOFError) as e:
        print(json.dumps({"workshop_state_unreadable": type(e).__name__}))
        return {}
    return state if isinstance(state, dict) else {}


def pack_state(state: dict) -> bytes:
    return gzip.compress(json.dumps(state).encode(), mtime=0)


# ---------------------------------------------------------------------------
# Words (the HTML layout is digest_html's)
# ---------------------------------------------------------------------------

def _plural(n: int, word: str) -> str:
    return f"{n} {word}" + ("" if n == 1 else "s")


def _counts(report: dict) -> tuple[int, int, int]:
    kinds = [i["kind"] for i in report["items"]]
    return kinds.count("comment"), kinds.count("new_topic"), kinds.count("new_replies")


def has_news(report: dict) -> bool:
    return bool(report["items"] or report["failed"] or report["notes"])


def subject_piece(report: dict) -> str | None:
    """A few words for the subject, with no player text."""
    comments, topics, replied = _counts(report)
    if comments:
        return _plural(comments, "new Workshop comment")
    if topics or replied:
        return "Workshop discussion activity"
    return "workshop: check" if report["failed"] else None


def summary(report: dict) -> str:
    """The section's sub line, "2 new comments, 1 updated discussion"; "" when nothing is new."""
    comments, topics, replied = _counts(report)
    parts = [_plural(n, word) for n, word in ((comments, "new comment"), (topics, "new discussion"),
                                              (replied, "updated discussion")) if n]
    return ", ".join(parts)


def heading(item: dict) -> tuple[str, str]:
    """(bold part, the word after it) of an item's row."""
    if item["kind"] == "comment":
        return item["name"], "Comment"
    label = "New topic" if item["kind"] == "new_topic" else "New replies"
    return f"{label} \u00b7 {item['name']}", ""


def when_line(item: dict, date_text) -> str:
    return date_text(item["time"]) if item["kind"] == "comment" else f"Last activity {date_text(item['time'])}"


def warnings(report: dict) -> list[str]:
    return ([f"Could not read the Workshop {name} from Steam" for name in report["failed"]]
            + [f"More new Workshop {name} than shown here: see Steam" for name in report["notes"]])


QUIET = "Workshop: no new comments or discussions"


def metrics_line(report: dict) -> str:
    """"37 subscribers (+2) \u00b7 ...", each change since the last digest that was sent; "" without numbers."""
    return " \u00b7 ".join(f"{n:,} {word}" + ("" if change is None else f" ({change:+,})")
                           for n, change, word in report.get("metrics") or [])


def text_section(report: dict, date_text) -> str:
    """The plain-text part: the whole section, or the quiet line with the numbers."""
    numbers = metrics_line(report)
    if not has_news(report):
        return f"{QUIET}\n{numbers}" if numbers else QUIET
    lines = ["Workshop", "-" * len("Workshop")]
    if numbers:
        lines.append(numbers)
    if summary(report):
        lines.append(summary(report))
    lines += warnings(report)
    for item in report["items"][:SHOWN]:
        bold, word = heading(item)
        lines.append("")
        lines.append(" \u00b7 ".join(p for p in (bold, word, when_line(item, date_text)) if p))
        if item["text"]:
            lines.append(item["text"])
    if len(report["items"]) > SHOWN:
        lines.append(f"\nand {len(report['items']) - SHOWN} more")
    lines.append(f"\nView comments on Steam: {COMMENTS_PAGE_URL}")
    lines.append(f"View discussions on Steam: {DISCUSSIONS_URL}")
    return "\n".join(lines)
