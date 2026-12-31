"""
The morning digest as an HTML email: the same numbers the plain-text part carries
(handler.build_digest, feedback.report_data, views.format_views, speed.summary), laid
out as tables.

Mail clients ignore <style> blocks and most CSS, so everything is inline styles on
nested tables, which every client draws the same. Only the site owner gets it.
"""
import json
from html import escape
from datetime import datetime, timezone

import views

INK, MUTED, LINK, RULE, SOFT_RULE = "#222", "#888", "#1a5fb4", "#ddd", "#eee"
# The one colour for anything that needs attention (_warn), and its background for boxes.
WARN, WARN_BG = "#b35c00", "#fbeedd"
BADGES = {"new": ("#e3f1e3", "#2a7a2a"), "Bug": ("#fbe3e3", "#a12a2a"),
          "Feature request": ("#e3ecfb", "#2a4fa1"), "Improvement idea": ("#f1ecdf", "#7a6630"),
          "Kudos": ("#efe3fb", "#6a2aa1")}
SHORT = {"Feature request": "Feature", "Improvement idea": "Idea"}
# Held IDs are TYPE.MODNAME-ID for modded content, TYPE.ID for anything else.
HELD_SHOWN = 15
NOTE_CHARS = 140


def _n(v) -> str:
    return f"{v:,}"


def _warn(html: str) -> str:
    return f'<span style="color:{WARN}">{html}</span>'


def _a(url: str, text: str) -> str:
    return f'<a href="{escape(url)}" style="color:{LINK};text-decoration:none">{escape(text)}</a>'


def _badge(label: str) -> str:
    bg, fg = BADGES.get(label, ("#eee", "#555"))
    return (f'<span style="background:{bg};color:{fg};padding:1px 6px;border-radius:8px;'
            f'font-size:10px;white-space:nowrap">{escape(SHORT.get(label, label))}</span>')


def _table(head, rows, right=(), size=13, side=6) -> str:
    """A ruled table. `head` names the columns, `rows` are lists of cell HTML (already
    escaped), `right` the column numbers to right-align (numbers), `side` each cell's side padding."""
    def cell(tag, i, body, rule, extra=""):
        align = "right" if i in right else "left"
        return (f'<{tag} style="padding:5px {side}px;border-bottom:1px solid {rule};text-align:{align};'
                f'vertical-align:top{extra}">{body}</{tag}>')
    th = "".join(cell("th", i, escape(h), RULE, f";color:{MUTED};font-size:11px;font-weight:600")
                 for i, h in enumerate(head))
    trs = "".join("<tr>" + "".join(cell("td", i, c, SOFT_RULE) for i, c in enumerate(r)) + "</tr>"
                  for r in rows)
    return (f'<table width="100%" cellpadding="0" cellspacing="0" style="border-collapse:collapse;'
            f'font-size:{size}px">{"<tr>" + th + "</tr>" if head else ""}{trs}</table>')


def _section(title: str, sub: str = "") -> str:
    sub = f'<div style="font-size:12px;color:{MUTED};margin-top:2px">{sub}</div>' if sub else ""
    return (f'<tr><td style="padding:22px 24px 6px"><div style="font-size:16px;font-weight:600">'
            f'{title}</div>{sub}</td></tr>')


def _block(html: str, bottom: int = 0) -> str:
    return f'<tr><td style="padding:0 24px {bottom}px">{html}</td></tr>'


def _tiles(tiles) -> str:
    """The headline numbers, three to a row and the rest on a second: five across don't fit a
    phone, and mail clients can't be told to rearrange them there."""
    out = []
    for row in (tiles[:3], tiles[3:]):
        cells = []
        for label, value, note, color in row:
            note = f'<div style="font-size:12px;color:{MUTED}">{escape(note)}</div>' if note else ""
            cells.append(f'<td width="{100 // len(row)}%" style="padding:8px 10px;background:#f7f5f0;'
                         f'border-radius:6px;vertical-align:top"><div style="font-size:11px;color:{MUTED}">'
                         f'{escape(label)}</div><div style="font-size:20px;font-weight:600;color:{color}">'
                         f'{escape(value)}</div>{note}</td>')
        if cells:
            out.append('<table role="presentation" data-tiles width="100%" cellpadding="0" cellspacing="0"><tr>'
                       + '<td width="8"><div style="width:8px"></div></td>'.join(cells) + "</tr></table>")
    return '<div style="height:8px;line-height:8px">&nbsp;</div>'.join(out)


def held_groups(ids: list[str]) -> list[tuple[str, str]]:
    """Held IDs (most held first) grouped by the mod in their name, as (source, IDs) rows:
    a mod with two or more IDs gets its own row with the prefix dropped from each; mods
    named once share "Other mods"; IDs naming no mod (a newer patch) go under "No mod
    prefix". Each row keeps the order of its first ID."""
    by_mod = {}  # insertion order: each mod where its first ID came
    for full in ids:
        name = full.split(".", 1)[-1]
        mod, _, rest = name.partition("-") if "-" in name else ("", "", name)
        by_mod.setdefault(mod, []).append((rest, name))
    rows, others = [], []
    for mod in by_mod:
        if mod and len(by_mod[mod]) == 1:
            others.append(by_mod[mod][0][1])
        elif mod:
            rows.append((mod, ", ".join(r for r, _ in by_mod[mod])))
    if others:
        rows.append(("Other mods", ", ".join(others)))
    if "" in by_mod:
        rows.append(("No mod prefix", ", ".join(r for r, _ in by_mod[""])))
    return rows


def _uploads(up: dict, domain: str) -> str:
    out = []
    if up["players"]:
        rows = []
        for p in up["players"]:
            name = _a(f"https://{domain}/u/{p['slug']}", p["name"]) + (" " + _badge("new") if p["new"] else "")
            held = (_warn(_n(p["held"])) if p["held"]
                    else f'<span style="color:#bbb">–</span>')
            rejected = (_warn(_n(p["rejected"])) if p["rejected"]
                        else f'<span style="color:#bbb">–</span>')
            rows.append([name, _n(p["added"]), _n(p["uploads"]), held, rejected, escape(p["via"])])
        out.append(_section("Uploads") + _block(_table(["Player", "New runs", "Uploads", "Held", "Rejected", "Via"],
                                                       rows, right=(1, 2, 3, 4))))
    extra = []
    if up["held_unnamed"]:
        extra.append(_warn(f"Players with no profile yet: {_n(up['held_unnamed'])} run(s), all held."))
    if up["rejected_unnamed"]:
        extra.append(_warn(f"Players with no profile yet: {_n(up['rejected_unnamed'])} run(s) rejected."))
    if up["rejected_why"]:
        extra.append(_warn("Rejected because of: " + escape(", ".join(up["rejected_why"]))))
    if up["failed"]:
        extra.append(_warn(f'Failed uploads: {len(up["failed"])} '
                           f'({escape(", ".join(sorted(set(up["failed"]))))})'))
    if extra:
        out.append(_block(f'<div style="font-size:12px;padding-top:8px">{"<br>".join(extra)}</div>'))
    if up["held_ids"]:
        rows = [[escape(src), f'<span style="font-family:Consolas,Menlo,monospace">{escape(ids)}</span>']
                for src, ids in held_groups(up["held_ids"][:HELD_SHOWN])]
        more = len(up["held_ids"]) - HELD_SHOWN
        sub = "A mod, or a newer patch. Most held first." + (f" {more} more not shown." if more > 0 else "")
        out.append(_section(_warn("Held: content the game data doesn't have"), sub)
                   + _block(_table(["Source", "IDs"], rows, size=12)))
    ours = up.get("card_data_version")
    if ours:
        newest = up.get("newest_snapshot")
        where = f"stable {ours}" + (f", newest snapshot {newest}" if newest and newest != ours else "")
        if up.get("newer_builds"):
            rows = [[escape(b), _n(n)] for b, n in up["newer_builds"]]
            out.append(_section(_warn("Card data NOT current"),
                                _warn(f"These builds have no snapshot ({escape(where)})."))
                       + _block(_table(["Build", "Runs"], rows, right=(1,), size=12)))
        else:
            out.append(_block(f'<div style="font-size:12px;padding-top:8px">'
                              f'Card data: current ({escape(where)})</div>'))
    return "".join(out)


def _feedback(sites: list[dict]) -> str:
    if not sites:
        return ""
    weekly = sites[0]["period"] == "weekly"
    came = "Came in this week" if weekly else "New today"
    rows = [[escape(s["label"]), f"<b>{_n(s['open'])}</b>", _n(s["new"]), _n(s["resolved"]), _n(s["backlog"])]
            for s in sites]
    out = [_section("Feedback this week" if weekly else "New feedback"),
           _block(_table(["Site", "Open", came, "Resolved", "Backlog"], rows, right=(1, 2, 3, 4)))]
    for s in sites:
        if not s["rows"]:
            continue
        title = {"new": f"{s['label']}, new", "open": f"{s['label']}, still open",
                 "recent": f"{s['label']}, open, most recently touched"}[s["listed"]]
        more = f" · {s['more']} more open" if s["more"] else ""
        rows = []
        for r in s["rows"]:
            text = r["text"] if len(r["text"]) <= NOTE_CHARS else r["text"][:NOTE_CHARS - 1] + "…"
            fb = f"FB-{r['seq']}" if r["seq"] is not None else "note"
            rows.append([f'<span style="white-space:nowrap">{_a(r["url"], fb)}</span>',
                         _badge(r["kind"]) if r["kind"] else "", escape(text),
                         _n(r["plus"]) if r["plus"] else '<span style="color:#bbb">–</span>',
                         escape(r["who"])])
        out.append(f'<tr><td style="padding:14px 24px 4px;font-size:13px;font-weight:600">{escape(title)}'
                   f'<span style="font-weight:400;color:{MUTED}">{escape(more)}</span></td></tr>')
        out.append(_block(_table(["ID", "Type", "Note", "+1", "From"], rows, right=(3,), size=12)))
    return "".join(out)


TAB_NAMES = {"detail": "Runs"}


def _views(today: dict, earlier: list[dict], domain: str) -> str:
    days = [today] + earlier
    span = f"{len(days)} days" if len(days) > 1 else "1 day"

    def total(key, name=None):
        return sum((d.get(key, {}).get(name, 0) if name else d.get(key, 0)) for d in days)

    def names(key):
        return sorted({n for d in days for n in d.get(key, {})},
                      key=lambda n: (-today.get(key, {}).get(n, 0), -total(key, n), n))

    rows = []
    for page in names("pages"):
        rows.append([escape(page), _n(today["pages"].get(page, 0)), _n(total("pages", page))])
        if page == "/u/<player>":
            for tab in names("tabs"):
                label = TAB_NAMES.get(tab, tab.capitalize())
                rows.append([f'<span style="color:#666">&nbsp;&nbsp;&nbsp;{escape(label)}</span>',
                             f'<span style="color:#666">{_n(today.get("tabs", {}).get(tab, 0))}</span>',
                             f'<span style="color:#666">{_n(total("tabs", tab))}</span>'])
    left = _table(["Page / tab", "Yesterday", span], rows, right=(1, 2), size=12)
    sources = sorted(today.get("sources", {}).items(), key=lambda kv: (-kv[1], kv[0]))[:10]
    if sources:
        left += (f'<div style="font-size:11px;color:{MUTED};margin-top:8px">Loads from: '
                 + escape(" · ".join(f"{name} {_n(n)}" for name, n in sources)) + "</div>")
    right = ""
    players = sorted(today.get("players", {}).items(), key=lambda kv: (-kv[1], kv[0]))[:10]
    if players:
        right += _table(["Top player pages", "Views"],
                        [[_a(f"https://{domain}/u/{s}", s), _n(n)] for s, n in players], right=(1,), size=12)
    runs = sorted(today.get("runs", {}).items(), key=lambda kv: (-kv[1], kv[0]))[:10]
    if runs:
        right += '<div style="height:12px"></div>' + _table(
            ["Top runs", "Views"],
            [[_a(f"https://{domain}/u/{k.replace('#', '#detail/')}", k.replace("#", " · ")), _n(n)]
             for k, n in runs], right=(1,), size=12)
    sub = escape(f"{_n(today['views'])} yesterday · {_n(total('views'))} in {span} · "
                 f"{_n(today['visitors'])} visitors · {_n(today['loads'])} page loads")
    sub += "".join(f" · {_warn(escape(note))}" for note in views.partial_notes(days))
    return (_section("Page views", sub) + _block(
        '<table role="presentation" width="100%" cellpadding="0" cellspacing="0"><tr>'
        f'<td width="50%" style="vertical-align:top;padding-right:12px">{left}</td>'
        f'<td width="50%" style="vertical-align:top;padding-left:12px">{right}</td></tr></table>'))


def speed_section(report: dict | None) -> str:
    """The Page speed section (speed.short_lines), every line escaped: they come from the
    access logs. A failure drops only this section."""
    if not report:
        return ""
    try:
        import speed
        styles = {"": "", "warn": f"color:{WARN}", "muted": f"color:{MUTED};font-size:12px"}
        lines = "".join(f'<div style="padding-top:4px;{styles[style]}">{escape(text)}</div>'
                        for text, style in speed.short_lines(report))
        return (_section("Page speed", escape(speed.SHORT_SUB) if report["received"] else "")
                + _block(f'<div style="font-size:13px">{lines}</div>'))
    except Exception as e:  # noqa: BLE001
        print(json.dumps({"speed_failed": type(e).__name__}))
        return ""


def _snapshots(data: dict, domain: str) -> str:
    """The mod snapshot check (snapshots.report_data): counts per mod version, then each
    stale, bad or override run. Trouble is coloured only in a version that alerts."""
    import snapshots

    def count(version, k, n):
        if not n:
            return '<span style="color:#bbb">–</span>'
        return _warn(_n(n)) if k in snapshots.TROUBLE and snapshots.version_alerts(data, version) else _n(n)

    rows = [[escape(v)] + [count(v, k, c.get(k)) for k in snapshots.CLASSES]
            for v, c in snapshots.ordered_versions(data)]
    out = _section("Mod snapshot check", "Runs the mod rated, by the stats snapshot it used.") + _block(
        _table(["Mod"] + list(snapshots.CLASSES), rows, right=tuple(range(1, len(snapshots.CLASSES) + 1)), size=12,
               side=3))  # seven columns: wider padding overflows a phone
    if data["cases"]:
        lines = []
        shown = snapshots.shown_cases(data)
        for c in shown:
            line = f'{escape(c["class"])} ' + _a(f"https://{domain}/u/{c['slug']}", c["slug"]) + f' run {c["run"]}'
            lines.append(_warn(line) if snapshots.version_alerts(data, c.get("v")) else line)
        more = data["casesTotal"] - len(shown)
        if more > 0:
            lines.append(f"... and {more} more")
        out += _block(f'<div style="font-size:12px;padding-top:8px">{"<br>".join(lines)}</div>')
    return out


def _health(health: dict) -> str:
    """The Health section (health.py): "All clear" or how many rows to check, then a row
    for each check, the ones needing attention in the warning colour."""
    flagged = health["flagged"]
    sub = f'<span style="color:#2a7a2a">All clear</span>' if not flagged else _warn(f"{flagged} to check")
    rows = []
    for r in health["rows"]:
        paint = _warn if r.get("warn") else str
        text = escape(r["text"]) + (f' {_badge_check()}' if r["flag"] and "check this" not in r["text"] else "")
        rows.append([f'<span style="white-space:nowrap">{paint(escape(r["label"]))}</span>', paint(text)])
    return _section("Health", sub) + _block(_table([], rows, size=12))


def _workshop(report: dict) -> str:
    """The Workshop section (workshop.py). Names, titles and comment text are players' own:
    escaped here, and never made into links."""
    import workshop as ws
    date_text = report["date_text"]
    out = [_section("Workshop", escape(ws.summary(report)))]
    if ws.metrics_line(report):
        out.append(_block(f'<div style="font-size:13px;padding-top:2px">{escape(ws.metrics_line(report))}</div>'))
    if ws.warnings(report):
        out.append(_block("".join(f'<div style="font-size:13px;color:{WARN};padding-top:4px">{escape(w)}</div>'
                                  for w in ws.warnings(report))))
    rows = []
    for item in report["items"][:ws.SHOWN]:
        bold, word = ws.heading(item)
        meta = " \u00b7 ".join(p for p in (word, ws.when_line(item, date_text)) if p)
        text = f'<div style="margin-top:2px">{escape(item["text"])}</div>' if item["text"] else ""
        rows.append([f'<b>{escape(bold)}</b> <span style="color:{MUTED};font-size:12px">{escape(meta)}</span>{text}'])
    if rows:
        out.append(_block(_table([], rows)))
    more = len(report["items"]) - ws.SHOWN
    links = (f'and {more} more<br>' if more > 0 else "") + (
        _a(ws.COMMENTS_PAGE_URL, "View comments on Steam") + " &nbsp;\u00b7&nbsp; "
        + _a(ws.DISCUSSIONS_URL, "View discussions on Steam"))
    out.append(_block(f'<div style="font-size:12px;padding-top:8px">{links}</div>'))
    return "".join(out)


def _workshop_parts(report: dict | None) -> tuple[str, str]:
    """(below the tiles, below Health): the section when there is news or a failure, else one
    quiet line with the item's numbers. An error here never drops the rest of the email."""
    if not report:
        return "", ""
    try:
        import workshop as ws
        if ws.has_news(report):
            return _workshop(report), ""
        lines = "<br>".join(escape(line) for line in (ws.QUIET, ws.metrics_line(report)) if line)
        return "", _block(f'<div style="font-size:12px;color:{MUTED};padding-top:12px">{lines}</div>')
    except Exception as e:  # noqa: BLE001
        print(json.dumps({"digest_workshop_failed": type(e).__name__, "detail": str(e)[:200]}))
        return _workshop_broken(), ""


def _workshop_broken() -> str:
    """Stands in for a section that could not be drawn. Nothing from the report goes in it."""
    import workshop as ws
    return _block(f'<div style="font-size:13px;color:{WARN};padding-top:16px">The Workshop section could not be drawn<br>'
                  + _a(ws.COMMENTS_PAGE_URL, "View comments on Steam") + " &nbsp;\u00b7&nbsp; "
                  + _a(ws.DISCUSSIONS_URL, "View discussions on Steam") + "</div>")


def _badge_check() -> str:
    return (f'<span style="background:{WARN_BG};color:{WARN};padding:1px 6px;border-radius:8px;'
            'font-size:10px;white-space:nowrap">check this</span>')


def render(up: dict, feedback: list[dict], views: tuple | None, domain: str,
           snapshots: dict | None = None, alerts: list[str] | None = None,
           health: dict | None = None, workshop: dict | None = None) -> str:
    """The whole email. `up` is build_digest's data, `feedback` each site's report_data,
    `views` (today, earlier[, page speed figures]) as views_section counted them, or None when that failed,
    `snapshots` snapshots.report_data's counts (or None), `health` health.summary's rows (or None), `workshop` handler.workshop_report's
    data (or None), `alerts` further owner-only lines (each in the
    same banner as the snapshot one). snapshots.alert_line's line, when there is one, is a
    banner above the tiles."""
    day = datetime.strptime(up["day"], "%Y-%m-%d").replace(tzinfo=timezone.utc)
    when = f"{day:%A} {day.day} {day:%b %Y}"
    if feedback and feedback[0]["period"] == "weekly":
        when += " · weekly feedback"
    if up["players"] or up["held_unnamed"] or up["rejected_unnamed"] or up["failed"]:
        title = f"{_n(up['added'])} new run(s) from {_n(len(up['players']))} player(s)"
    else:
        title = "No uploads yesterday"
    held = sum(p["held"] for p in up["players"]) + up["held_unnamed"]
    rejected = sum(p["rejected"] for p in up["players"]) + up["rejected_unnamed"]
    tiles = [("New players", _n(sum(p["new"] for p in up["players"])), "", INK),
             ("Runs held", _n(held), "", WARN if held else INK),
             ("Runs rejected", _n(rejected), "", WARN if rejected else INK),
             ("Site total", _n(up["total_runs"]), f"runs · {_n(up['total_players'])} players", INK)]
    if views:
        tiles.append(("Page views", _n(views[0]["views"]), f"{_n(views[0]['visitors'])} visitors", INK))
    import snapshots as snap_mod
    alert = snap_mod.alert_line(snapshots)
    banner = "".join(_block(f'<div style="background:{WARN_BG};color:{WARN};padding:8px 10px;border-radius:6px;'
                            f'font-size:13px;margin-top:16px">{escape(line)}</div>')
                     for line in ([alert] if alert else []) + list(alerts or []))
    news, quiet = _workshop_parts(workshop)
    body = (banner + f'<tr><td style="padding:20px 24px 10px"><div style="font-size:12px;color:{MUTED}">'
            f'<a href="https://{domain}/" style="color:{MUTED};text-decoration:none">{escape(domain)}</a>'
            f' · {escape(when)}</div><div style="font-size:22px;font-weight:600;margin-top:4px">'
            f'{escape(title)}</div></td></tr>' + _block(_tiles(tiles)) + news
            + _uploads(up, domain) + (_snapshots(snapshots, domain) if snapshots else "")
            + (_health(health) if health else "") + quiet
            + _feedback(feedback)
            + (_views(views[0], views[1], domain) + speed_section(views[2] if len(views) > 2 else None)
               if views else "")
            + '<tr><td style="height:24px"></td></tr>')
    return ('<!doctype html><html><head><meta charset="utf-8">'
            '<meta name="viewport" content="width=device-width"></head>'
            f'<body style="margin:0;background:#f3f1ec;font-family:Segoe UI,Helvetica,Arial,sans-serif;'
            f'color:{INK};font-size:14px"><table role="presentation" width="100%" cellpadding="0" '
            'cellspacing="0" style="background:#f3f1ec"><tr><td align="center" style="padding:16px 8px">'
            '<table role="presentation" width="100%" cellpadding="0" cellspacing="0" '
            f'style="max-width:780px;background:#fff;border-radius:8px">{body}</table>'
            '</td></tr></table></body></html>')
