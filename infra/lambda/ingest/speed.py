"""
Page speed reports, counted from the same access logs as the page views (views.py).

The site asks for /perf.txt once for each report, its query holding only fixed words,
numbers and our own file names. parse() accepts exactly those, so nothing else in a
query can reach the stored day file or the email. A day's reports are kept under "speed"
in analytics/views/<day>.json.gz: compact rows with no address, user agent or time of
day. The morning digest and tools/speed_section.py both read them through summary().
Reports of a marked test visit (x) are tabled by themselves and left out of every other
figure but the number received.

Percentiles here are nearest-rank: the value at 1-based position ceil(q/100 * n) of the
sorted list, so it is always a number that was actually reported.
"""
import collections
import re
import urllib.parse
from datetime import date, datetime, timedelta

import views

PING = "/perf.txt"
MAX_PER_DAY = 5000
MAX_PER_ADDRESS = 500
MAX_QUERY_CHARS = 600
MAX_MS = 120_000
MAX_COUNT = 1000
MAX_SOURCE_POS = 10_000_000  # line and column: a minified file is one very long line
MAX_SEQ = 63                 # q: the report's number in its page load
TWICE_SECONDS = 10           # the same report from one address within this is counted once
MIN_FOR_P75 = 20
WEEK = 7
DAYS_READ = 2 * WEEK
# The email's few lines (short_lines); the full tables go to the log.
MIN_VISITS = 5               # a page on phones or computers needs this many visits to be judged
SLOWER_MS = 500              # slower than the week before: at least this much, and a quarter more
SLOW_MS = 2500               # a typical time over this is named

PAGE_NAMES = {
    "home": "Home", "players": "Players", "op-runs": "OP runs", "hall-of-fame": "Hall of Fame",
    "tips": "Tips", "feedback": "Feedback", "whats-new": "What's new", "about": "About",
    "upload": "Upload", "other": "Other", "overview": "Overview", "run": "Run", "cards": "Cards",
    "relics": "Relics", "events": "Events", "seeds": "Seeds", "partners": "Partners",
}
CONTROLS = ("modded", "run-row", "tab", "filter", "link", "card", "relic", "chart", "button", "other")

# The columns of each stored row, in order. New ones go at the end: day files already kept have
# shorter rows. dev is the name client() gives the user agent, which itself is not kept.
VIEW_COLS = ("b", "p", "d", "k", "s", "ms", "dl", "su", "qd", "js", "ly", "a", "pr", "q", "dev", "x",
             "pw", "fa")
TAPS_COLS = ("b", "p", "d", "n", "ms", "c", "ev", "m", "mm", "mx", "ox", "q", "dev", "x")
ERR_COLS = ("b", "p", "d", "e", "f", "l", "c", "q", "dev", "x")
COLS = {"view": VIEW_COLS, "taps": TAPS_COLS, "err": ERR_COLS}

NOT_RECORDED = "not recorded"  # a view from a day file with no client name
# The first pattern found in the user agent wins: most browsers also name Chrome or Safari.
_DEVICES = (("iPad", "iPad"), ("iPhone", "iPhone"), ("Android", "Android"), ("Windows", "Windows"),
            ("Mac", "Macintosh"), ("ChromeOS", "CrOS"),
            ("Linux", "Linux"))
_BROWSERS = tuple((name, re.compile(pattern)) for name, pattern in (
    ("Edge", r"Edg(?:e|A|iOS)?/"), ("Samsung Internet", r"SamsungBrowser/"), ("Opera", r"OPR/|OPiOS/|OPT/|Opera"),
    ("Firefox", r"FxiOS/|Firefox/"), ("Chrome", r"CriOS/|Chrome/|Chromium/"), ("Safari", r"Version/.*Safari/")))


def client(agent: str, d: str) -> str:
    """"<device> <browser>" for a user agent, always from the names above (or "Steam",
    "in-app", "other"), so no version or other part of the string gets through. An unknown
    device is "Other". A phone asking for the desktop site names a Mac or Linux, so with
    d=phone (site/speed.js) those are an iPhone and an Android. An iPad doing the same says
    d=desktop, as a Mac does, so it stays "Mac ..."."""
    device = next((name for name, mark in _DEVICES if mark in agent), None)
    if device is None:
        return "Other"
    if d == "phone":
        device = {"Mac": "iPhone", "Linux": "Android"}.get(device, device)
    if "Valve Steam" in agent:
        browser = "Steam"
    elif (device in ("iPhone", "iPad") and ("Safari/" not in agent or "GSA/" in agent)) or (device == "Android" and "; wv)" in agent):
        browser = "in-app"
    else:
        browser = next((name for name, pattern in _BROWSERS if pattern.search(agent)), "other")
    return f"{device} {browser}"


_BUILD = re.compile(r"[0-9a-f]{8}")
_ERROR = re.compile(r"[A-Za-z]{1,40}")
_FILE = re.compile(r"(?=.{1,60}$)[a-z0-9]+(?:[-_.][a-z0-9]+){0,6}\.(?:js|html)")
_DIGITS = re.compile(r"[0-9]{1,8}")


def _int(top: int, low: int = 0):
    def check(text):
        if not _DIGITS.fullmatch(text) or not low <= int(text) <= top:
            raise ValueError
        return int(text)
    return check


def _one_of(words):
    def check(text):
        if text not in words:
            raise ValueError
        return text
    return check


def _like(pattern):
    def check(text):
        if not pattern.fullmatch(text):
            raise ValueError
        return text
    return check


_MS, _COUNT, _POS = _int(MAX_MS), _int(MAX_COUNT), _int(MAX_SOURCE_POS)
_DRAWING = ("su", "qd", "js", "ly", "a", "pw", "fa")  # only a shown run view has these
# Any report may carry these.
_ALL = {"q": _int(MAX_SEQ, 1), "x": _one_of(("a", "b", "c"))}
_COMMON = {"v": _one_of(("1",)), "b": _like(_BUILD), "p": _one_of(PAGE_NAMES),
           "d": _one_of(("phone", "desktop")), "t": _one_of(("view", "taps", "err"))}
# For each t: (required fields, optional fields).
_FIELDS = {
    "view": ({"k": _one_of(("load", "move")), "s": _one_of(("shown", "left", "failed", "hidden")), "ms": _MS},
             {"dl": _MS, "su": _MS, "qd": _MS, "js": _MS, "ly": _MS, "pw": _MS, "a": _one_of(("1",)),
              "pr": _one_of(("1",)), "fa": _one_of(("1",))}),
    "taps": ({"n": _COUNT, "ms": _MS, "c": _one_of(CONTROLS)},
             {"ev": _MS, "m": _int(MAX_COUNT, 1), "mm": _MS, "mx": _COUNT, "ox": _COUNT}),
    "err": ({"e": _like(_ERROR), "f": _like(_FILE), "l": _POS, "c": _POS}, {}),
}


def is_report(row: dict) -> bool:
    """A /perf.txt request that should hold a report: a GET the gate didn't refuse that isn't a bot's."""
    # CloudFront logs status "000" when the visitor closed the connection before the reply.
    # The query is still logged whole, so dropping it would lose the visitors who leave.
    status = row.get("sc-status", "")
    return (row.get("cs-uri-stem") == PING and row.get("cs-method") == "GET"
            and (status[:1] in ("2", "3") or status == "000") and not views.is_bot(row))


def parse(row: dict) -> dict | None:
    """The report in a log row, or None for any other request or anything off the list:
    an unknown or repeated key, a missing one, or a value out of range."""
    if not is_report(row):
        return None
    raw = row.get("cs-uri-query", "-")
    if len(raw) > MAX_QUERY_CHARS:
        return None
    try:
        pairs = urllib.parse.parse_qsl(raw, keep_blank_values=True, strict_parsing=True)
        got = {k: views._decode(v) for k, v in pairs}
        if len(got) != len(pairs):
            return None
        required, optional = _FIELDS[got.get("t")]
        checks = {**_COMMON, **_ALL, **required, **optional}
        if not set(got) <= set(checks) or not (set(_COMMON) | set(required)) <= set(got):
            return None
        out = {k: checks[k](v) for k, v in got.items()}
    except (KeyError, ValueError):
        return None
    if out["t"] == "view":
        if ("dl" in out or out["s"] == "hidden") and out["k"] != "load":
            return None
        if set(_DRAWING) & set(out) and (out["p"], out["s"]) != ("run", "shown"):
            return None
        if "pr" in out and out["s"] != "hidden":
            return None
        if any(out.get(k, 0) > out["ms"] for k in ("su", "qd")):
            return None
    if out["t"] == "taps" and len({"m", "mm", "mx"} & set(out)) not in (0, 3):
        return None  # the Modded figures come together
    return out


class Collector:
    """One day's reports, gathered row by row. Addresses are only held here, to cap how
    many one can send, and are never part of the result. A failure is remembered in
    `failed` instead of raised, so the page view count over the same rows carries on."""

    def __init__(self, day: str | None = None):
        self.day, self.failed, self.dropped, self.rejected, self.twice = day, None, 0, 0, 0
        self._seen = collections.defaultdict(list)  # (address, query) -> times of the ones counted
        self._rows = {t: [] for t in COLS}
        self._stored, self._per_address = 0, collections.Counter()

    def add(self, row: dict) -> None:
        if self.failed or row.get("cs-uri-stem") != PING:
            return
        try:
            if self.day and row.get("date") != self.day:
                return
            report = parse(row)
            if report is None:
                self.rejected += is_report(row)
                return
            # Background openings are all alike, so two of them are two, and an error report carries no
            # time. Log files overlap in time, so it is the rows' own times that are compared.
            key = at = None
            marked = "x" in report   # a test visit: its own limit, and not in `twice` or `dropped`
            if report.get("s") != "hidden" and report["t"] != "err":
                key = row.get("c-ip"), row.get("cs-uri-query")
                at = datetime.fromisoformat(f"{row['date']}T{row['time']}")
                if any(abs((at - t).total_seconds()) <= TWICE_SECONDS for t in self._seen.get(key, ())):
                    self.twice += not marked
                    return
            address = row.get("c-ip"), marked
            if self._stored >= MAX_PER_DAY or self._per_address[address] >= MAX_PER_ADDRESS:
                self.dropped += not marked
                return
            if key:
                self._seen[key].append(at)
            self._per_address[address] += 1
            self._stored += 1
            report["dev"] = client(views._decode(row.get("cs(User-Agent)", "")), report["d"])
            self._rows[report["t"]].append([report.get(c) for c in COLS[report["t"]]])
        except Exception as e:  # noqa: BLE001
            self.failed = type(e).__name__

    def result(self) -> dict:
        """What the day file keeps. Rows are sorted, so their order says nothing about
        when each came in."""
        return {**{t: sorted(rows, key=repr) for t, rows in self._rows.items()},
                "dropped": self.dropped, "rejected": self.rejected, "twice": self.twice}


def collect(rows, day: str | None = None) -> dict:
    collector = Collector(day)
    for row in rows:
        collector.add(row)
    if collector.failed:
        raise RuntimeError(collector.failed)
    return collector.result()


def percentile(values, q: int):
    """Nearest-rank percentile (see the module docstring); None for an empty list."""
    ordered = sorted(values)
    if not ordered:
        return None
    return ordered[max(1, -(-q * len(ordered) // 100)) - 1]


def seconds(ms) -> str:
    return "-" if ms is None else f"{ms / 1000:.1f} s"


def page_label(p: str, k: str, again=None) -> str:
    if p == "run" and again:
        return "Back to a run"
    if p == "run":
        return "Run from a link" if k == "load" else "Switching runs"
    return f"{PAGE_NAMES[p]}, {'first load' if k == 'load' else 'moving to it'}"


def _named(speed: dict, t: str) -> list[dict]:
    cols = COLS[t]  # a row from an older day file is short: its missing columns are None
    return [dict(zip(cols, row + [None] * (len(cols) - len(row)))) for row in speed.get(t, [])]


def summary(day_docs: list[dict], day: str) -> dict:
    """The section's figures for the week ending on `day`, beside the week before. `day_docs`
    are the kept day files (any order; ones without "speed" count as no reports). Any of them
    in those two weeks that was only partly read is named."""
    today = date.fromisoformat(day)
    week_start = (today - timedelta(days=WEEK - 1)).isoformat()
    first_day_read = (today - timedelta(days=DAYS_READ - 1)).isoformat()
    now = {t: [] for t in COLS}
    before_views, tests, dropped, twice, first_seen = [], [], 0, 0, {}
    for doc in sorted(day_docs, key=lambda d: d.get("day") or ""):
        when, speed = doc.get("day") or "", doc.get("speed")
        if not speed or not first_day_read <= when <= day:
            continue
        rows = {t: _named(speed, t) for t in COLS}
        if when >= week_start:
            tests += [(t, r) for t in COLS for r in rows[t] if r["x"]]
        rows = {t: [r for r in rows[t] if not r["x"]] for t in COLS}
        for t in COLS:
            for r in rows[t]:
                first_seen.setdefault(r["b"], when)
        if when >= week_start:
            dropped += speed.get("dropped", 0)
            twice += speed.get("twice", 0)
            for t in COLS:
                now[t] += rows[t]
        else:
            before_views += rows["view"]

    partial = views.partial_notes([d for d in day_docs if first_day_read <= (d.get("day") or "") <= day])
    out = {"received": sum(map(len, now.values())) + len(tests) + dropped, "dropped": dropped, "twice": twice,
           "partial": partial}
    if not out["received"]:
        return out

    def times(rows):
        grouped = collections.defaultdict(list)
        for r in rows:
            if r["s"] == "shown":
                grouped[page_label(r["p"], r["k"], r["a"]), r["d"]].append(r)
        return grouped

    before = times(before_views)
    current = times(now["view"])
    # (page, phone or desktop, visits, typical ms, visits the week before, typical ms then)
    judged, earlier = ({**found, **_full_runs(found)} for found in (current, before))
    out["groups"] = [(label, device, len(rows), percentile([r["ms"] for r in rows], 50),
                      len(earlier.get((label, device), [])),
                      percentile([r["ms"] for r in earlier.get((label, device), [])], 50))
                     for (label, device), rows in sorted(judged.items())]
    out["error_reports"] = len(now["err"])
    main = []
    for (label, device), group in sorted(current.items(), key=lambda kv: (-len(kv[1]), kv[0])):
        for browser, only, rows in _by_client(device, group):
            ms = [r["ms"] for r in rows]
            dl = [r["dl"] for r in rows if r["dl"] is not None]
            old = [r["ms"] for r in before.get((label, device), []) if only is None or _client(r) == only]
            main.append({
                "page": label, "browser": browser, "visits": len(ms), "typical": seconds(percentile(ms, 50)),
                "slow": seconds(percentile(ms, 75)) if len(ms) >= MIN_FOR_P75 else f"max {seconds(max(ms))}",
                "before": seconds(percentile(old, 75)) if len(old) >= MIN_FOR_P75 else f"too few ({len(old)})",
                "download": seconds(percentile(dl, 50))})
    out["main"] = main

    out["run_pages"] = _run_pages(now["view"])
    out["test_visits"] = _test_visits([r for t, r in tests if t == "view" and r["s"] == "shown"])
    hidden = [r for r in now["view"] if r["s"] == "hidden"]
    counts = collections.Counter(PAGE_NAMES[r["p"]] for r in hidden)
    prerendered = collections.Counter(PAGE_NAMES[r["p"]] for r in hidden if r["pr"])
    out["hidden"] = [(p, n, prerendered[p]) for p, n in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))]

    for status in ("left", "failed"):
        counts = collections.Counter(PAGE_NAMES[r["p"]] for r in now["view"] if r["s"] == status)
        out[status] = sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))

    taps = now["taps"]
    tapped = [r for r in taps if r["n"]]
    worst = collections.defaultdict(list)
    for r in tapped:
        worst[r["c"], PAGE_NAMES[r["p"]], r["d"]].append(r)
    modded = [r for r in taps if r["m"]]
    ev = [r["ev"] for r in taps if r["ev"] is not None]
    out["taps"] = {
        "count": sum(r["n"] for r in taps),
        "median_slowest": seconds(percentile([r["ms"] for r in tapped], 50)),
        "controls": [(*key[:2], browser, seconds(max(r["ms"] for r in rows))) for key, group in
                     sorted(worst.items(), key=lambda kv: (-max(r["ms"] for r in kv[1]), kv[0]))[:5]
                     for browser, _, rows in _by_client(key[2], group)],
        "modded": sum(r["m"] for r in modded),
        "modded_slowest": seconds(max((r["mm"] for r in modded), default=None)),
        "modded_closed": sum(r["mx"] for r in modded),
        "other_closed": sum(r["ox"] or 0 for r in taps),
        "ev": seconds(max(ev, default=None)), "ev_reports": len(ev)}

    errors = collections.Counter((r["e"], f"{r['f']}:{r['l']}") for r in now["err"])
    out["errors"] = [(*key, n) for key, n in sorted(errors.items(), key=lambda kv: (-kv[1], kv[0]))[:10]]

    reports = collections.Counter(r["b"] for t in COLS for r in now[t])
    newest = sorted(reports, key=lambda b: (first_seen[b], reports[b], b), reverse=True)[:5]
    out["versions"] = []
    for b in newest:
        ms = [r["ms"] for r in now["view"]
              if r["b"] == b and r["p"] == "run" and r["k"] == "load" and r["s"] == "shown"]
        out["versions"].append((b, first_seen[b], reports[b], seconds(percentile(ms, 50)), len(ms)))
    return out


# The groups of runs that were won with all three acts (fa=1), by the page_label they come from.
# "Back to a run" has its own label, so it is in neither.
_FULL_RUNS = (("Run from a link", "3-act run, from a link"), ("Switching runs", "3-act run, switching"))


def _full_runs(grouped: dict) -> dict:
    out = {}
    for (label, device), rows in grouped.items():
        name = dict(_FULL_RUNS).get(label)
        full = [r for r in rows if r["fa"]]
        if name and full:
            out[name, device] = full
    return out


def _client(r: dict) -> str:
    return r["dev"] or NOT_RECORDED


def _by_client(device: str, rows: list[dict]) -> list[tuple]:
    """The table rows for one phone or desktop group, as (name in the Browser column, the
    client it is limited to or None for the whole group, its views). One client: one row
    under its name (the device when not recorded). More: the whole group first, then each
    client, most views first and not recorded last. A row for one known client is limited
    to it, so it is compared with that client's week before."""
    found = collections.defaultdict(list)
    for r in rows:
        found[_client(r)].append(r)
    if len(found) == 1:
        name = next(iter(found))
        return [(device, None, rows) if name == NOT_RECORDED else (name, name, rows)]
    order = sorted(found, key=lambda n: (n == NOT_RECORDED, -len(found[n]), n))
    return [(f"All {device}s", None, rows)] + [(n, n, found[n]) for n in order]


def _parts(r: dict) -> dict:
    """One view's split of its drawing time. A part is None when the view did not time it."""
    drawn = None not in (r["su"], r["qd"], r["js"], r["ly"])
    return {"su": r["su"], "ms": r["ms"], "js": r["js"], "ly": r["ly"], "dl": r["dl"],
            "party": r["pw"],
            "other": max(0, r["qd"] - r["su"] - r["js"] - r["ly"]) if drawn else None}


def _grouped_medians(rows: list[dict], key, names: tuple, order) -> list[tuple]:
    """(*key without its last item, browser, views, the median of each of `names` over the
    views that have it). `key` ends with phone or desktop, `order` sorts the (key, views)
    groups, and _by_client splits each. Each part is worked out view by view before the
    median is taken."""
    grouped = collections.defaultdict(list)
    for r in rows:
        grouped[key(r)].append(r)
    out = []
    for group, views_ in sorted(grouped.items(), key=order):
        for browser, _, found in _by_client(group[-1], views_):
            parts = [_parts(r) for r in found]
            out.append((*group[:-1], browser, len(found),
                        *(percentile([f[n] for f in parts if f[n] is not None], 50) for n in names)))
    return out


def _run_pages(rows: list[dict]) -> list[tuple]:
    """By kind and device, the shown run views that timed their summary, most views first."""
    return _grouped_medians([r for r in rows if r["p"] == "run" and r["s"] == "shown" and r["su"] is not None],
                            lambda r: ("Link" if r["k"] == "load" else "Switching", r["d"]),
                            ("su", "ms", "js", "ly", "party", "other"), lambda kv: (-len(kv[1]), kv[0]))


def _test_visits(rows: list[dict]) -> list[tuple]:
    """By test, page and device, in that order."""
    return _grouped_medians(rows, lambda r: (r["x"], page_label(r["p"], r["k"], r["a"]), r["d"]),
                            ("su", "ms", "js", "ly", "other", "dl"), lambda kv: kv[0])


def _second_cells(times) -> list[str]:
    return ["-" if v is None else f"{v / 1000:.2f} s" for v in times]


# The full tables: the digest's log and tools/speed_section.py (format_text).
MAIN_HEAD = ("Page", "Browser", "Visits", "Typical", "Slowest quarter over", "Week before", "of which player data")
RUN_HEAD = ("Kind", "Browser", "Visits", "Summary shown", "Whole run", "Drawing code", "Layout",
            "Waiting for party", "Other time")
TEST_NAMES = {"a": "A: as it is", "b": "B: no shadows", "c": "C: no maps or charts"}
TEST_HEAD = ("Test", "Page", "Browser", "Visits", "Summary shown", "Whole run", "Drawing code", "Layout",
             "Other time", "Data arrived")


def footer(report: dict) -> str:
    return (f"Reports received: {report['received']:,}, dropped by limit: {report['dropped']:,}, "
            f"sent twice: {report['twice']:,}. "
            "Automated browsers are left out.")


def tables(report: dict) -> list[tuple[str, tuple, list]]:
    """(title, column names, rows of strings) for each table that has anything in it."""
    taps = report["taps"]
    tap_rows = [("Taps counted", f"{taps['count']:,}"),
                ("Median of each view's slowest tap", taps["median_slowest"]),
                ("Slowest Modded tap", taps["modded_slowest"]),
                ("Modded pop-ups closed by themselves", f"{taps['modded_closed']:,} of {taps['modded']:,} taps"),
                ("Other pop-ups closed by themselves", f"{taps['other_closed']:,}"),
                (f"Slowest Event Timing duration ({taps['ev_reports']:,} reports)", taps["ev"])]
    out = [
        ("", MAIN_HEAD, [(r["page"], r["browser"], f"{r['visits']:,}", r["typical"], r["slow"], r["before"],
                          r["download"]) for r in report["main"]]),
        ("Run pages (typical times)", RUN_HEAD,
         [(kind, browser, f"{n:,}", *_second_cells(times)) for kind, browser, n, *times in report["run_pages"]]),
        ("Test visits", TEST_HEAD,
         [(TEST_NAMES[x], page, browser, f"{n:,}", *_second_cells(times)) for x, page, browser, n, *times in report["test_visits"]]),
        ("Opened in the background, not timed", ("Page", "Count", "Prerendered"),
         [(p, f"{n:,}", f"{pre:,}") for p, n, pre in report["hidden"]]),
        ("Left before it was drawn", ("Page", "Count"), [(p, f"{n:,}") for p, n in report["left"]]),
        ("Failed to load", ("Page", "Count"), [(p, f"{n:,}") for p, n in report["failed"]]),
        ("Taps", ("Figure", "Value"), tap_rows),
        ("Slowest controls", ("Control", "Page", "Browser", "Slowest"), taps["controls"]),
        ("Errors", ("Type", "File and line", "Reports"), [(e, at, f"{n:,}") for e, at, n in report["errors"]]),
        ("By site version, last 7 days (times are Run from a link)",
         ("Version", "First seen", "Reports", "Typical", "Visits"),
         [(b, day, f"{n:,}", typical, f"{visits:,}") for b, day, n, typical, visits in report["versions"]]),
    ]
    return [t for t in out if t[2]]


def format_text(report: dict) -> str:
    """The section's plain text, under its "Page speed" heading."""
    if not report["received"]:
        return "\n".join(["No reports yet."] + report["partial"])
    parts = [f"Last 7 days. {footer(report)}"] + report["partial"]
    for title, head, rows in tables(report):
        cells = [head] + rows
        widths = [max(len(str(r[i])) for r in cells) for i in range(len(head))]
        lines = ["  " + "  ".join(str(c).ljust(w) for c, w in zip(r, widths)).rstrip() for r in cells]
        parts.append("\n" + "\n".join(([title] if title else []) + lines))
    return "\n".join(parts)


SHORT_SUB = "Last 7 days, typical load time."
TABLE_HEAD = ("Page", "Phones", "Computers")
# The table's pages after the 3-act runs: the busy, involved ones.
_TABLE_PAGES = ("overview", "cards", "relics", "events", "hall-of-fame", "op-runs")
_KINDS = (("first load", "first load"), ("moving to it", "moving to it"))  # ties: first load
_DEVICES_SHOWN = (("phone", "phones"), ("desktop", "computers"))


def short_table(report: dict) -> list[tuple[str, str, str]]:
    """The email's Page speed table, under TABLE_HEAD: the typical time and, in brackets, the visits.
    Every figure is shown however few the visits. A page has one row, for whichever of a first load
    or moving to it had more visits."""
    groups = {(page, device): (n, ms) for page, device, n, ms, _, _ in report["groups"]}

    def cells(page):
        found = (groups.get((page, device)) for device, _ in _DEVICES_SHOWN)
        return tuple(f"{seconds(g[1])} ({g[0]:,})" if g else "\u2013" for g in found)

    def visits(page):
        return sum(groups.get((page, device), (0,))[0] for device, _ in _DEVICES_SHOWN)

    out = [(name, *cells(name)) for _, name in _FULL_RUNS]
    for p in _TABLE_PAGES:
        name = PAGE_NAMES[p]
        kind, shown = max(_KINDS, key=lambda k: visits(f"{name}, {k[0]}"))  # max keeps the first of equals
        page = f"{name}, {kind}"
        out.append((f"{name} ({shown})" if visits(page) else name, *cells(page)))
    return out


def short_lines(report: dict) -> list[tuple[str, str]]:
    """The email's Page speed lines under the table, in both its forms, as (text, style): "" plain,
    "warn" needs attention, "muted" a note. Every page is judged, not only the table's, from
    MIN_VISITS visits."""
    partial = [(note, "warn") for note in report["partial"]]
    if not report["received"]:
        return [("No reports yet.", "")] + partial
    plural = dict(_DEVICES_SHOWN)
    typical = {(page, device): ms for page, device, n, ms, _, _ in report["groups"] if n >= MIN_VISITS}
    lines = [("The number in brackets is visits.", "muted"),
             ("3-act runs are counted only since the site began marking them.", "muted")]

    def where(page, device):
        return f"{page.removesuffix(', first load')} on {plural[device]}"

    compared = [(page, device, ms, old) for page, device, n, ms, old_n, old in report["groups"]
                if n >= MIN_VISITS and old_n >= MIN_VISITS]
    slower = [(f"Slower than the week before: {where(page, device)}, {seconds(old)} to {seconds(ms)}", "warn")
              for page, device, ms, old in compared if ms - old >= SLOWER_MS and 4 * ms >= 5 * old]
    if slower:
        lines += slower
    elif not compared:
        lines.append(("Too few visits to compare with the week before.", ""))
    elif len(compared) < len(typical):
        lines.append(("Nothing clearly slower on pages with enough visits.", ""))
    else:
        lines.append(("Nothing clearly slower than the week before.", ""))
    lines += [(f"Slow: {where(page, device)} {seconds(ms)} (over {seconds(SLOW_MS)})", "warn")
              for (page, device), ms in typical.items() if ms > SLOW_MS]
    counts = [f"{n:,} {word}{'' if n == 1 else 's'}" for n, word in
              ((report["error_reports"], "error report"), (sum(n for _, n in report["failed"]), "failed load")) if n]
    if counts:
        lines.append((", ".join(counts) + ".", "warn"))
    lines += partial
    if report["dropped"]:
        lines.append((f"Reports dropped by limit: {report['dropped']:,}.", "warn"))
    lines.append(("Full tables: digest function log, search page_speed_full.", "muted"))
    return lines


def format_short(report: dict) -> str:
    """The email's plain text, under its "Page speed" heading."""
    head = []
    if report["received"]:
        rows = [TABLE_HEAD] + short_table(report)
        widths = [max(len(row[i]) for row in rows) for i in range(len(TABLE_HEAD))]
        head = [SHORT_SUB, ""] + ["  ".join(c.ljust(w) for c, w in zip(row, widths)).rstrip() for row in rows] + [""]
    return "\n".join(head + [text for text, _ in short_lines(report)])
