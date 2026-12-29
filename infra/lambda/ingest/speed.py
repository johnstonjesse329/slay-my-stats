"""
Page speed reports, counted from the same access logs as the page views (views.py).

The site asks for /perf.txt once for each report, its query holding only fixed words,
numbers and our own file names. parse() accepts exactly those, so nothing else in a
query can reach the stored day file or the email. A day's reports are kept under "speed"
in analytics/views/<day>.json.gz: compact rows with no address, user agent or time of
day. The morning digest and tools/speed_section.py both read them through summary().

Percentiles here are nearest-rank: the value at 1-based position ceil(q/100 * n) of the
sorted list, so it is always a number that was actually reported.
"""
import collections
import re
import urllib.parse
from datetime import date, timedelta

import views

PING = "/perf.txt"
MAX_PER_DAY = 5000
MAX_PER_ADDRESS = 500
MAX_QUERY_CHARS = 600
MAX_MS = 120_000
MAX_COUNT = 1000
MAX_SOURCE_POS = 10_000_000  # line and column: a minified file is one very long line
MIN_FOR_P75 = 20
WEEK = 7
DAYS_READ = 2 * WEEK

PAGE_NAMES = {
    "home": "Home", "players": "Players", "op-runs": "OP runs", "hall-of-fame": "Hall of Fame",
    "tips": "Tips", "feedback": "Feedback", "whats-new": "What's new", "about": "About",
    "upload": "Upload", "other": "Other", "overview": "Overview", "run": "Run", "cards": "Cards",
    "relics": "Relics", "events": "Events", "seeds": "Seeds", "partners": "Partners",
}
CONTROLS = ("modded", "run-row", "tab", "filter", "link", "card", "relic", "chart", "button", "other")

# The columns of each stored row, in order.
VIEW_COLS = ("b", "p", "d", "k", "s", "ms", "dl")
TAPS_COLS = ("b", "p", "d", "n", "ms", "c", "ev", "m", "mm", "mx", "ox")
ERR_COLS = ("b", "p", "d", "e", "f", "l", "c")
COLS = {"view": VIEW_COLS, "taps": TAPS_COLS, "err": ERR_COLS}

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
_COMMON = {"v": _one_of(("1",)), "b": _like(_BUILD), "p": _one_of(PAGE_NAMES),
           "d": _one_of(("phone", "desktop")), "t": _one_of(("view", "taps", "err"))}
# For each t: (required fields, optional fields).
_FIELDS = {
    "view": ({"k": _one_of(("load", "move")), "s": _one_of(("shown", "left", "failed")), "ms": _MS},
             {"dl": _MS}),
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
        checks = {**_COMMON, **required, **optional}
        if not set(got) <= set(checks) or not (set(_COMMON) | set(required)) <= set(got):
            return None
        out = {k: checks[k](v) for k, v in got.items()}
    except (KeyError, ValueError):
        return None
    if out["t"] == "view" and "dl" in out and out["k"] != "load":
        return None
    if out["t"] == "taps" and len({"m", "mm", "mx"} & set(out)) not in (0, 3):
        return None  # the Modded figures come together
    return out


class Collector:
    """One day's reports, gathered row by row. Addresses are only held here, to cap how
    many one can send, and are never part of the result. A failure is remembered in
    `failed` instead of raised, so the page view count over the same rows carries on."""

    def __init__(self, day: str | None = None):
        self.day, self.failed, self.dropped, self.rejected = day, None, 0, 0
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
            elif self._stored >= MAX_PER_DAY or self._per_address[row.get("c-ip")] >= MAX_PER_ADDRESS:
                self.dropped += 1
            else:
                self._per_address[row.get("c-ip")] += 1
                self._stored += 1
                self._rows[report["t"]].append([report.get(c) for c in COLS[report["t"]]])
        except Exception as e:  # noqa: BLE001
            self.failed = type(e).__name__

    def result(self) -> dict:
        """What the day file keeps. Rows are sorted, so their order says nothing about
        when each came in."""
        return {**{t: sorted(rows, key=repr) for t, rows in self._rows.items()},
                "dropped": self.dropped, "rejected": self.rejected}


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


def page_label(p: str, k: str) -> str:
    if p == "run":
        return "Run from a link" if k == "load" else "Switching runs"
    return f"{PAGE_NAMES[p]}, {'first load' if k == 'load' else 'moving to it'}"


def _named(speed: dict, t: str) -> list[dict]:
    return [dict(zip(COLS[t], row)) for row in speed.get(t, [])]


def summary(day_docs: list[dict], day: str) -> dict:
    """The section's figures for the week ending on `day`, beside the week before. `day_docs`
    are the kept day files (any order; ones without "speed" count as no reports). Any of them
    in those two weeks that was only partly read is named."""
    today = date.fromisoformat(day)
    week_start = (today - timedelta(days=WEEK - 1)).isoformat()
    first_day_read = (today - timedelta(days=DAYS_READ - 1)).isoformat()
    now = {t: [] for t in COLS}
    before_views, dropped, first_seen = [], 0, {}
    for doc in sorted(day_docs, key=lambda d: d.get("day") or ""):
        when, speed = doc.get("day") or "", doc.get("speed")
        if not speed or not first_day_read <= when <= day:
            continue
        rows = {t: _named(speed, t) for t in COLS}
        for t in COLS:
            for r in rows[t]:
                first_seen.setdefault(r["b"], when)
        if when >= week_start:
            dropped += speed.get("dropped", 0)
            for t in COLS:
                now[t] += rows[t]
        else:
            before_views += rows["view"]

    partial = views.partial_notes([d for d in day_docs if first_day_read <= (d.get("day") or "") <= day])
    out = {"received": sum(map(len, now.values())) + dropped, "dropped": dropped, "partial": partial}
    if not out["received"]:
        return out

    def times(rows):
        grouped = collections.defaultdict(list)
        for r in rows:
            if r["s"] == "shown":
                grouped[page_label(r["p"], r["k"]), r["d"]].append(r)
        return grouped

    before = times(before_views)
    main = []
    for (label, device), rows in sorted(times(now["view"]).items(), key=lambda kv: (-len(kv[1]), kv[0])):
        ms = [r["ms"] for r in rows]
        dl = [r["dl"] for r in rows if r["dl"] is not None]
        old = [r["ms"] for r in before.get((label, device), [])]
        main.append({
            "page": label, "device": device, "visits": len(ms), "typical": seconds(percentile(ms, 50)),
            "slow": seconds(percentile(ms, 75)) if len(ms) >= MIN_FOR_P75 else f"max {seconds(max(ms))}",
            "before": seconds(percentile(old, 75)) if len(old) >= MIN_FOR_P75 else f"too few ({len(old)})",
            "download": seconds(percentile(dl, 50))})
    out["main"] = main

    for status in ("left", "failed"):
        counts = collections.Counter(PAGE_NAMES[r["p"]] for r in now["view"] if r["s"] == status)
        out[status] = sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))

    taps = now["taps"]
    tapped = [r for r in taps if r["n"]]
    worst = {}
    for r in tapped:
        key = r["c"], PAGE_NAMES[r["p"]], r["d"]
        worst[key] = max(worst.get(key, 0), r["ms"])
    modded = [r for r in taps if r["m"]]
    ev = [r["ev"] for r in taps if r["ev"] is not None]
    out["taps"] = {
        "count": sum(r["n"] for r in taps),
        "median_slowest": seconds(percentile([r["ms"] for r in tapped], 50)),
        "controls": [(*key, seconds(ms)) for key, ms in
                     sorted(worst.items(), key=lambda kv: (-kv[1], kv[0]))[:5]],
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


# The section's tables, shared by the text and HTML forms (digest_html.speed_section).
MAIN_HEAD = ("Page", "Device", "Visits", "Typical", "Slowest quarter over", "Week before", "of which player data")


def footer(report: dict) -> str:
    return (f"Reports received: {report['received']:,}, dropped by limit: {report['dropped']:,}. "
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
        ("", MAIN_HEAD, [(r["page"], r["device"], f"{r['visits']:,}", r["typical"], r["slow"], r["before"],
                          r["download"]) for r in report["main"]]),
        ("Left before it was drawn", ("Page", "Count"), [(p, f"{n:,}") for p, n in report["left"]]),
        ("Failed to load", ("Page", "Count"), [(p, f"{n:,}") for p, n in report["failed"]]),
        ("Taps", ("Figure", "Value"), tap_rows),
        ("Slowest controls", ("Control", "Page", "Device", "Slowest"), taps["controls"]),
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
