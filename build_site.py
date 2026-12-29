"""
build_site.py — Static site builder for slay-my-stats.com

Builds dist/, the folder that gets synced to the S3 site bucket and served
through CloudFront. Unlike run.py's self-contained HTML file, the static
site has no data embedded in it: game art already lives in the bucket at
root-absolute paths mirroring this repo's folders (/card_final/..,
/card_portraits/.., /node_icons/.., /relic_images/.., /potion_images/..,
/ui_icons/..),
reference data (card/relic/potion metadata, encounter groupings, ...) is
published once as /catalog.json, and per-run data comes from each player's
profile: a summary at /users/<slug>.json.gz and their runs by month at
/users/<slug>/<YYYY-MM>.json.gz (see tools/build_user_blob.py). On
/u/<slug>, site/boot.js fetches /catalog.json, the summary and every month,
builds window.DATA from them, then loads /app.js — the same js/*.js bundle run.py inlines, just
fetched instead of embedded. On / it shows a player finder over
/users/_index.json.gz instead.

Usage:
    python build_site.py
        Cleans dist/ and rebuilds it from card_data.json / relic_data.json /
        potion_data.json, dashboard.css, js/*.js, and site/ (boot.js and
        the upload button/panel, the player finder's CSS, the hand-written
        pages in site/pages/, site/home-intro.html and its fonts and pictures).
        The What's new page (site/pages/whats-new.html) gets its posts from
        site/whats-new/, one file each (see posts()).
"""

import datetime
import hashlib
import html
import json
import re
import shutil
import sys
from pathlib import Path

# Make run.py importable regardless of cwd (mirrors tools/build_user_blob.py).
_HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(_HERE))
import run

_DIST = _HERE / "dist"
_SITE_BOOT_JS = _HERE / "site" / "boot.js"
# js/*.js files every page needs, the finder at / included, which never loads
# app.js: popup-place.js, tooltip.js and item-tips.js show
# the card and relic popouts on the site-wide stats, and jump-setup.js runs the
# Hall of Fame's Jump to bar. Each is served on its own,
# ahead of boot.js, and left out of app.js. They keep their place in run.py's
# _JS_MODULES, which its local file still inlines in full.
SHARED_JS = ("popup-place.js", "tooltip.js", "item-tips.js", "jump-setup.js")
# Hand-written pages: site/pages/<name>.html is served at /<name> (see
# site/pages/README.md). infra/slay_my_stats/slay_my_stats_stack.py lists the
# same folder to route those URLs, and tools/serve_site.py reads it live.
PAGES_DIR = _HERE / "site" / "pages"
_RUN_RECORDS = _HERE / "local_data" / "run_records.json"
_BADGE_CATALOG = _HERE / "badge_catalog.json"
# What the shop asks for a card, from the visits that bought exactly one card
# (tools/derive_shop_prices.py). Absent: shop shelves show no prices.
_SHOP_PRICES = _HERE / "shop_prices.json"
HOME_INTRO = _HERE / "site" / "home-intro.html"
# Binary files published as they are, under their own names at the site root
# (dashboard.css asks for the fonts there; site/home-intro.html and the link
# preview tags for the images). site/fonts/OFL.txt is Kreon's licence.
SITE_FILES = (_HERE / "site" / "fonts" / "kreon-400.woff2", _HERE / "site" / "fonts" / "kreon-700.woff2",
              _HERE / "site" / "home-preview.webp", _HERE / "site" / "og-preview.png",
              _HERE / "site" / "advice_help.png")
POST_SCREENSHOTS = _HERE / "site" / "whats-new" / "screenshots"
SITE_URL = "https://slay-my-stats.com"
SITE_DESCRIPTION = ("Slay your stats by uploading and reviewing your run history "
                    "with a focus on you rather than aggregates.")
_PAGE_NAME = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
# First-level paths the site already uses; a page there would shadow them.
_RESERVED_PAGES = {"u", "users", "ids", "api", "index", "card_final", "card_portraits", "node_icons",
                   "relic_images", "potion_images", "event_images", "enchantment_images", "ui_icons", "thumbs",
                   "encounter_art",
                   "card_chrome"}
# <!-- nav: Label --> or <!-- nav: Label; group: browse -->. The browse group sits at the left of the
# site bar, after the player search; every other page goes right.
_NAV_LABEL = re.compile(r"^\s*<!--\s*nav:\s*([^;]+?)\s*(?:;\s*group:\s*([a-z]+)\s*)?-->")
# Order of the browse links in the bar, by page name; any other browse page follows by name.
BROWSE_ORDER = ("players", "op-runs", "hall-of-fame")

# What's new: site/whats-new/<YYYY-MM-DD>-<id>.html is one post, served on the What's new
# page (site/pages/whats-new.html) where that page says <!-- posts -->, newest first, and
# linked on its own at /whats-new/<id>. See site/whats-new/README.md.
POSTS_DIR = _HERE / "site" / "whats-new"
POSTS_PAGE = "whats-new"
POSTS_MARK = "<!-- posts -->"
_POST_FILE = re.compile(r"^(\d{4}-\d{2}-\d{2})-([a-z0-9]+(?:-[a-z0-9]+)*)$")
_POST_HEAD = re.compile(r"^\s*<!--(.*?)-->", re.S)
_POST_FIXES = re.compile(r"^(?:FB-\d+(?:\s*,\s*|\s+|$))+$")
# The longest post id: the reactions endpoint (infra/lambda/ingest/reactions.py) takes the same.
POST_ID_MAX = 60


class PageError(Exception):
    pass


def site_pages() -> list[tuple[str, Path, str | None]]:
    """(name, file, site-bar label or None) for every site/pages/*.html,
    sorted by name. Raises PageError for a file name the site can't serve."""
    pages = []
    for f in sorted(PAGES_DIR.glob("*.html")):
        name = f.stem
        if not _PAGE_NAME.match(name) or name in _RESERVED_PAGES:
            raise PageError(f"site/pages/{f.name}: page names are lowercase letters, digits and dashes, "
                            f"and can't be one of {', '.join(sorted(_RESERVED_PAGES))}")
        first_line = f.read_text(encoding="utf-8").split("\n", 1)[0]
        label = _NAV_LABEL.match(first_line)
        pages.append((name, f, label.group(1) if label else None))
    return pages


def nav_group(f: Path) -> str:
    """The site bar group a page asks for in its nav comment: "browse" or "" (the right side)."""
    label = _NAV_LABEL.match(f.read_text(encoding="utf-8").split("\n", 1)[0])
    return (label.group(2) or "") if label else ""


# Tips page (site/pages/tips.html): the committed tips, validated by tips_data() on every build.
TIPS_FILE = _HERE / "site" / "tips" / "tips.json"
TIPS_TOPICS = ("pathing", "elites", "deckbuilding", "card-picks", "shops", "rest-sites", "relics-potions",
               "combat", "mindset", "character-plan", "co-op")
TIPS_CHARACTERS = ("any", "Ironclad", "Silent", "Defect", "Regent", "Necrobinder", "Fool")
TIPS_ACTS = ("any", "1", "2", "3")
TIPS_STATUSES = ("active", "outdated", "retired")  # a tip with no status is active


def _tips_chain_end(tips_by_id: dict, tip: dict, where: str) -> str:
    """The id of the active tip a superseded tip's supersededBy chain ends at, or PageError: a missing target,
    a self-reference, a cycle, or a chain that ends at a tip that is not active."""
    seen = [tip["id"]]
    cur = tip
    while cur.get("supersededBy") is not None:
        nxt = cur["supersededBy"]
        if not isinstance(nxt, str) or nxt not in tips_by_id:
            raise PageError(f"{where}: supersededBy {nxt!r} is not a tip id")
        if nxt == tip["id"] and len(seen) == 1:
            raise PageError(f"{where}: supersededBy points at the tip itself")
        if nxt in seen:
            raise PageError(f"{where}: supersededBy chain loops ({' -> '.join(seen + [nxt])})")
        seen.append(nxt)
        cur = tips_by_id[nxt]
    if cur.get("status", "active") != "active":
        raise PageError(f"{where}: supersededBy chain ends at {cur['id']!r}, which is not active")
    return cur["id"]


def tips_data(path: Path | None = None) -> dict:
    """site/tips/tips.json as {"topics": [...], "tips": [...]}, or PageError naming the first bad tip:
    empty text, no creator or video, a video without a gameBuild or with a malformed publicBuild, a status that is not active, outdated or
    retired, an outdated or retired tip with no statusReason, a bad supersededBy chain, mechanics that are
    not a list of strings, a time that is not a whole number of seconds >= 0, an unknown
    character, act or topic, a repeated id, or a topic list that is not TIPS_TOPICS in order. Every
    tip has exactly one topic, so it lands in exactly one group."""
    f = path or TIPS_FILE
    doc = json.loads(f.read_text(encoding="utf-8"))
    if tuple(doc.get("topics", ())) != TIPS_TOPICS:
        raise PageError(f"{f.name}: topics must be {list(TIPS_TOPICS)} in that order")
    for vid, info in (doc.get("videos") or {}).items():
        b = info.get("gameBuild") if isinstance(info, dict) else None
        if not isinstance(b, str) or not b.strip():
            raise PageError(f"{f.name}: video {vid!r} has no gameBuild")
        pb = info.get("publicBuild")
        if pb is not None and not (isinstance(pb, str) and re.fullmatch(r"v\d+\.\d+\.\d+", pb)):
            raise PageError(f"{f.name}: video {vid!r} publicBuild must be a string like v0.1.2")
    seen = set()
    for i, tip in enumerate(doc.get("tips", [])):
        where = f"{f.name}: tip {i} ({tip.get('id')!r})"
        if not isinstance(tip.get("text"), str) or not tip["text"].strip() or tip["text"] != tip["text"].strip():
            raise PageError(f"{where}: empty or untrimmed text")
        if "?" in tip["text"]:
            raise PageError(f"{where}: a doubt marker ('?') is still in the text; fix the name or drop the tip")
        for key in ("creator", "video", "id"):
            if not isinstance(tip.get(key), str) or not tip[key].strip():
                raise PageError(f"{where}: missing {key}")
        t = tip.get("t")
        if not isinstance(t, int) or isinstance(t, bool) or t < 0:
            raise PageError(f"{where}: t must be a whole number of seconds, 0 or more")
        if tip.get("character") not in TIPS_CHARACTERS:
            raise PageError(f"{where}: unknown character {tip.get('character')!r}")
        if tip.get("act") not in TIPS_ACTS:
            raise PageError(f"{where}: unknown act {tip.get('act')!r}")
        if tip.get("topic") not in TIPS_TOPICS:
            raise PageError(f"{where}: unknown topic {tip.get('topic')!r}")
        if tip["id"] in seen:
            raise PageError(f"{where}: repeated id")
        seen.add(tip["id"])
        status = tip.get("status", "active")
        if status not in TIPS_STATUSES:
            raise PageError(f"{where}: unknown status {status!r}")
        reason = tip.get("statusReason")
        if status != "active" and (not isinstance(reason, str) or not reason.strip()):
            raise PageError(f"{where}: a {status} tip needs a statusReason")
        if "reviewedBuild" in tip and (not isinstance(tip["reviewedBuild"], str) or not tip["reviewedBuild"].strip()):
            raise PageError(f"{where}: reviewedBuild must be a non-empty string")
        mech = tip.get("mechanics", [])
        if not isinstance(mech, list) or not all(isinstance(m, str) and m.strip() for m in mech):
            raise PageError(f"{where}: mechanics must be a list of strings")
    if not seen:
        raise PageError(f"{f.name}: no tips")
    by_id = {t["id"]: t for t in doc["tips"]}
    for t in doc["tips"]:
        if t.get("supersededBy") is not None:
            _tips_chain_end(by_id, t, f"{f.name}: tip {t['id']!r}")
    groups = {k: [t for t in doc["tips"] if t["topic"] == k] for k in TIPS_TOPICS}
    if sum(len(g) for g in groups.values()) != len(doc["tips"]):
        raise PageError(f"{f.name}: a tip is not in exactly one topic group")
    return doc


def tips_page_doc(doc: dict) -> dict:
    """The tips doc as the page gets it: retired tips are dropped, and no statusReason (private review notes),
    reviewedBuild, mechanics or video publicBuild goes out. An outdated tip keeps its status and supersededBy, resolved to the id
    of the active tip its chain ends at (null when nothing replaces it)."""
    by_id = {t["id"]: t for t in doc["tips"]}
    tips = []
    for t in doc["tips"]:
        status = t.get("status", "active")
        if status == "retired":
            continue
        out = {k: v for k, v in t.items() if k not in ("status", "statusReason", "supersededBy", "reviewedBuild", "mechanics")}
        if status == "outdated":
            out["status"] = "outdated"
            out["supersededBy"] = _tips_chain_end(by_id, t, t["id"]) if t.get("supersededBy") else None
        tips.append(out)
    page = {k: v for k, v in doc.items() if k != "tips"}
    page["tips"] = tips
    if isinstance(page.get("videos"), dict):  # publicBuild is for the review tooling; the page shows gameBuild
        page["videos"] = {v: {k: x for k, x in i.items() if k != "publicBuild"} for v, i in page["videos"].items()}
    return page


def tips_site_data() -> str:
    """What the page fetches: the tips plus each character's colour and head (the OP runs tabs' look),
    so the page does not need the whole catalog."""
    doc = tips_page_doc(tips_data())
    icons = run.build_char_icons(url_for=repo_url)
    doc["chars"] = {c.upper(): {"color": run.CHAR_COLORS.get(c.upper()), "icon": (icons.get(c.upper()) or {}).get("icon")}
                    for c in sorted({t["character"] for t in doc["tips"]} - {"any"})}
    return json.dumps(doc, separators=(",", ":"), ensure_ascii=False)


def posts() -> list[dict]:
    """Every What's new post, newest first: {id, date, title, fixes, body}.

    A post is plain HTML, like a site page, under a comment that names it:

        <!--
        title: Drag across a run's charts to add up a stretch
        fixes: FB-12, FB-31
        -->
        <p>...</p>

    title is required; fixes (optional) lists the feedback notes it closes; players who asked see
    "You asked for this" on the post (the page prints no request count). Credit goes on the item
    itself, `<span class="credit">Inspired by NAME (<a href="/feedback#FB-N">FB-N</a>).</span>`,
    linking only when an FB item exists. Every fixes number must appear in the body as "FB-<n>",
    unless the optional `own: FB-..., FB-...` header lists it as the maintainer's own note.
    The file name gives the
    date and the id: 2026-11-18-span-panel.html is /whats-new/span-panel. Raises PageError for a
    name, header or date the page can't use.
    """
    out, seen = [], set()
    for f in sorted(POSTS_DIR.glob("*.html"), reverse=True):
        where = f"site/whats-new/{f.name}"
        m = _POST_FILE.match(f.stem)
        if not m:
            raise PageError(f"{where}: post files are named <YYYY-MM-DD>-<id>.html, the id in lowercase "
                            "letters, digits and dashes")
        date, post_id = m.groups()
        try:
            datetime.date.fromisoformat(date)
        except ValueError:
            raise PageError(f"{where}: {date} isn't a date") from None
        if len(post_id) > POST_ID_MAX or post_id in seen:
            raise PageError(f"{where}: the id {post_id!r} is used twice or is over {POST_ID_MAX} characters")
        seen.add(post_id)
        text = f.read_text(encoding="utf-8")
        head = _POST_HEAD.match(text)
        fields = {}
        for line in (head.group(1).splitlines() if head else []):
            key, sep, value = line.partition(":")
            if sep:
                fields[key.strip().lower()] = value.strip()
        if not fields.get("title"):
            raise PageError(f"{where}: start the file with a <!-- title: ... --> comment")
        fixes = fields.get("fixes", "")
        if fixes and not _POST_FIXES.match(fixes):
            raise PageError(f"{where}: fixes is a list of feedback numbers, like FB-12, FB-31")
        own = fields.get("own", "")
        if own and not _POST_FIXES.match(own):
            raise PageError(f"{where}: own is a list of feedback numbers, like FB-12, FB-31")
        body = (text[head.end():] if head else text).strip()
        owned = {int(n) for n in re.findall(r"\d+", own)}
        for n in (int(n) for n in re.findall(r"\d+", fixes)):
            if n not in owned and not re.search(rf"FB-{n}(?!\d)", body):
                raise PageError(f"{where}: fixes lists FB-{n} but the post never mentions FB-{n}. Credit "
                                f"the player on the item (Inspired by NAME (FB-{n})), or list it in an "
                                f"`own: FB-{n}` header if it is the maintainer's own note")
        clock = fields.get("time", "")
        if clock and not re.fullmatch(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]", clock):
            raise PageError(f"{where}: time uses 24-hour HH:MM, like 17:45")
        out.append({"id": post_id, "date": date, "title": fields["title"],
                    "time": clock,
                    "fixes": [int(n) for n in re.findall(r"\d+", fixes)],
                    "body": body})
    return sorted(out, key=lambda post: (post["date"], post["time"], post["id"]), reverse=True)


def render_post(post: dict, *, expanded: bool = False) -> str:
    """One post as the What's new page shows it. site/whats-new.js finds the article by its
    data-post and fills .post-reactions (and, for data-fixes, the request line)."""
    day = datetime.date.fromisoformat(post["date"])
    fixes = f' data-fixes="{",".join(map(str, post["fixes"]))}"' if post["fixes"] else ""
    opened = " open" if expanded else ""
    return (f'<article class="post" id="{post["id"]}" data-post="{post["id"]}"{fixes}>\n'
            f'<details{opened}>\n'
            f'<summary class="post-head"><h2>{html.escape(post["title"])}</h2>\n'
            f'<time datetime="{post["date"]}">{day:%B} {day.day}, {day.year}</time></summary>\n'
            f'<div class="post-content">\n'
            f'{post["body"]}\n'
            f'<p><a href="/{POSTS_PAGE}/{post["id"]}">Link to this post</a></p>\n'
            f'<div class="post-reactions"></div>\n'
            f'</div>\n</details>\n'
            f'</article>')


def page_body(name: str, f: Path) -> str:
    """A site page's HTML as published at /page-<name>.html: the file itself, with the What's
    new posts in place of its <!-- posts --> mark."""
    text = f.read_text(encoding="utf-8")
    if name == POSTS_PAGE:
        if POSTS_MARK not in text:
            raise PageError(f"site/pages/{f.name}: the posts go where it says {POSTS_MARK}")
        text = text.replace(POSTS_MARK, "\n".join(render_post(post, expanded=index == 0)
                                                  for index, post in enumerate(posts()))
                            or '<p class="posts-empty">Nothing here yet.</p>')
    return text


def site_link_label(name: str, label: str) -> str:
    """A site bar label as HTML. What's new carries the newest post's date and id, so boot.js
    can mark the link until this browser has seen that post. Feedback carries an empty count
    that site/feedback.js fills with the unread replies and notes."""
    out = html.escape(label)
    if name == POSTS_PAGE:
        newest = posts()[:1]
        if newest:
            out += (f'<span class="new-dot" data-latest="{newest[0]["date"]}-{newest[0]["id"]}" hidden>'
                    f'<span class="new-dot-text"> (new)</span></span>')
    elif name == "feedback":
        # site/feedback.js fills this with the notes you have not read yet, once it knows you are signed in.
        out += ' <span class="fb-unread" hidden></span>'
    return out


def repo_url(p: Path) -> str:
    """
    Turn an absolute path under the repo root into the root-absolute URL the
    live site serves it at, e.g.
        <repo>/card_portraits/ironclad/bash.png -> /card_portraits/ironclad/bash.png
    Passed as the url_for maker to run.py's build_card_images() /
    build_node_icons() / build_card_final_images() / resolve_image_paths(),
    in place of their default Path.as_uri (file:// URIs for the local build).
    """
    return "/" + p.relative_to(run._HERE).as_posix()


def versioned_art_url(path: Path) -> str:
    digest = hashlib.sha256(path.read_bytes()).hexdigest()[:10]
    return f"{repo_url(path)}?v={digest}"


# power_data.json keys that nearly every card has one of (block, draw, exhaust...).
# A link through one of these says nothing about a deck, so only the specific ones
# (Strength, Poison, Osty, Shiv, Stars...) go to the site. Winning didn't track
# links through the broad keys once run length was held fixed, so no score is built.
BROAD_SYNERGY_KEYS = {"block", "draw", "attacks", "skills", "powers", "generated",
                      "strike", "exhaust", "discard", "shuffle", "orbs"}

# Links power_data can't draw, read off the card and relic text instead:
# key -> (what makes it, what pays off on it). power_data's "exhaust" counts every
# card with the Exhaust keyword, so it's broad; exhausting *other* cards ("Exhaust 1
# card", "Exhaust your Hand", Corruption's "Exhaust it") is the build. Souls and
# losing your own HP aren't in power_data at all. power_data marks what *applies* a
# power but seldom what pays off on it (Cruelty, Paper Phrog, Accelerant, Shroud), so
# the power:* keys get their payoffs from the text too; a None side adds nothing.
# Orbs, Forge, discard/Sly, Ethereal, Status and Colorless have no power to hang on.
_N = r"(?:\d+|X|\{\{[\w:]+\}\})"  # a number; relic text has {{Emphasis0}} in its place
_rx = lambda p: re.compile(re.sub(r"\bN\b", lambda _: _N, p)) if p else None  # noqa: E731
TEXT_SYNERGY = {k: (_rx(m), _rx(u)) for k, (m, u) in {
    "exhaust": (r"(?<!you )\bExhaust (?!Pile)[\w{]",
                r"is Exhausted|you Exhaust|Exhausted a card|card Exhausted this combat|"
                r"(cards? in your|more cards in your|this is in your) Exhaust Pile"),
    "souls":   (r"\b([Aa]dd|[Tt]ransform)\b[^.]*\b[Ss]ouls?\b",
                r"(play|create) a Soul|Soul in your Exhaust Pile"),
    "HP loss": (r"\b[Ll]ose N HP",
                r"lost HP|[Yy]ou lose HP"),
    # Strength lands on every hit, so attacks that hit more than once pay off on it.
    "power:Strength":   (r"\b[Gg]ain N Strength",
                         r"for each Strength|you gain Strength each|damage(?: to [^.\n]+)? N times|damage(?: to [^.\n]+)? twice|hits twice"),
    "power:Vigor":      (r"\b[Gg]ain N Vigor", None),
    "power:Vulnerable": (None, r"Vulnerable enemies|[Ee]nemies with Vulnerable|Vulnerable and Weak|"
                               r"apply Vulnerable|Vulnerable on the enemy|enemy is Vulnerable"),
    "power:Weak":       (None, r"Weak enemies|[Ee]nemies with Weak|Vulnerable and Weak"),
    "power:Poison":     (r"\bapply N Poison", r"Poison is triggered|Poison triggers|apply Poison|has Poison|Poison on"),
    "power:Doom":       (r"\bapply N Doom", r"applied Doom|you apply Doom|dies to Doom|much Doom as HP|"
                               r"enemy's Doom|Doom already"),
    "osty":    (None, r"Osty's|Osty attacks|If Osty is alive"),
    "lightning": (r"\bChannels? [^.\n]*\bLightning", r"Lightning deals|Evoke Lightning|all Lightning|Lightning already"),
    "frost":   (r"\bChannels? [^.\n]*\bFrost", r"your Frost|have Frost"),
    "dark":    (r"\bChannels? [^.\n]*\bDark\b", r"Dark Orbs"),
    "forge":   (r"\bForge N", r"Sovereign Blade|Whenever you Forge|Forges an additional"),
    "discard": (r"\b[Dd]iscard (N|your Hand|any number|all cards)",
                r"\bSly\b|cards? discarded|you discard a card"),
    "ethereal": (r"(^|\n)Ethereal\.|gains Ethereal|Add Ethereal|Ethereal cards? into|gain Ethereal|Ethereal copy",
                 r"(each|an|[Tt]he next|ALL) Ethereal card"),
    "status":  (r"\b(Add|shuffle) (a|N) (Dazed|Wounds?|Burns?|Void|Slimed)\b",
                r"create a Status|draw a Status|Status cards"),
    "colorless": (r"random Colorless cards? (into|to|and add)", r"Colorless card in your Hand"),
    "minion":  (r"[Tt]ransform [^.]*\bMinion", r"containing .Minion"),
    # Stacking the top of the Draw Pile feeds the cards that play it blind.
    "top of Draw Pile": (r"(?<!if this is )on top of your Draw Pile",
                         r"top (N )?cards? of your Draw Pile|if this is on top of your Draw Pile"),
    "aim": (r"(?:[Gg]ain|with) N Aim", r"(?:^|\n)Shoot an Arrow"),
    "shots": (r"(?:^|\n)Shoot an Arrow", r"[Ww]henever you Shoot|damage from Shots|next Shot|Arrows deal|cards that Shoot|card that can Shoot"),
    "impale": (r"(?:^|\n)Shoot an Arrow", r"\bImpaled\b|[Ww]henever you Impale|this Dislodges an Arrow"),
    "dislodge": (r"(?:^|\n|, )Dislodge\b|this Dislodges an Arrow",
                  r"(?:Whenever you|time you) Dislodge"),
    "arrows": (r"Gain N additional Arrow|(?:^|\n|, )Dislodge\b|this Dislodges an Arrow",
               r"(?:^|\n)Shoot an Arrow|If you have an Arrow"),
    # Sadness: "Transform this into Sadness" makes one; only text that transforms a Sadness (the
    # Sadness sits before "into") or counts them pays off.
    "sadness": (r"\b[Aa]dd\b[^.\n]*\bSadness\b|Transform this into Sadness",
                r"create a Sadness|Sadness you have created|Transform (?:(?!into)[^.\n])*\bSadness\b|Exhaust ALL Sadness"),
    "stretch": (r"(?:[Gg]ain|with|player) N Stretch|N Vigor and N Stretch|gain Stretch equal|Regain any spent Stretch",
                r"\bGain N Block|Regain any spent Stretch"),
    "stars": (r"[Gg]ain\s*(?:N\s*)?✦+", r"(?:spend|spent|gained)[^.\n]*✦|✦ gained"),
    "creation": (r"\b[Aa]dd\b[^.\n]*(?:into|to) [^.\n]*Hand|Fill your Hand with|Transform [^.\n]*into|create The Shot",
                 r"[Ww]henever you create a card|card you created|cards? created"),
    # power_data's "strike" and "draw" are broad (every Strike, every draw card), so the
    # users are read here: what pays off on cards containing "Strike" (Hellraiser,
    # Perfected Strike, Strike Dummy) and on drawing cards (Speedster, Murder, Automation).
    # The draw makers are read off the text too, since power_data misses the Fool and
    # next-turn or every-turn draw (Predator, Machine Learning); build_synergy adds what
    # power_data marks as drawing and every card with "Strike" in its title.
    "Strike cards": (None, r"containing .Strike."),
    "card draw": (r"\b[Dd]raw (N|that many)( additional)? cards?\b",
                  r"[Ww]henever you draw a card(?! containing)|for each card drawn|cards you draw|cards drawn by"),
    # Block alone is broad; link it only to explicit scaling/retention payoffs.
    "block scaling": (r"\b[Gg]ain N Block",
                      r"equal to your Block|Double your Block|Block is not removed|Whenever you gain Block|Block[^.\n]*double the amount gained"),
}.items()}


def extra_synergy(item_id, item, made, need):
    """Metadata relationships that printed rules text alone cannot identify."""
    if item_id.startswith("CARD."):
        # Vigor is spent by the next Attack. Treat that as a specific payoff for its sources.
        if item.get("type") == "Attack":
            need.add("power:Vigor")
        if item_id == "CARD.SOVEREIGN_BLADE":
            need.add("forge")
        # Song tags are granted by the named card, not by mentioning another song.
        parts = item_id.removeprefix("CARD.").split("_")
        for song in ("WAH", "CHO", "KI"):
            if song in parts:
                made.add("melodies")
                made.add(song.lower() + " melody")
                made.add(song.lower() + " cards")
        if item.get("type") not in ("Curse", "Status"):
            if item.get("energy") == 0 and not item.get("costsX"):
                made.add("zero-cost")
                if item.get("type") == "Attack":
                    made.add("zero-cost attacks")
            if item.get("stars", -1) > 0 or item.get("starsX"):
                need.add("stars")
                made.add("star-cost cards")
    desc = item.get("desc", "")
    if re.search(r"every Melody|each Melody|Melodies|gain a Melody", desc):
        need.add("melodies")
    for song in ("Wah", "Cho", "Ki"):
        if song + " Melody" in desc:
            need.add(song.lower() + " melody")
        if re.search(r'[“"]' + song + r'[”"]', desc):
            need.add(song.lower() + " cards")
    if "0⚡ cards" in desc or "0 ⚡ cards" in desc:
        need.add("zero-cost")
    if re.search(r"0 ?⚡ Attack", desc):
        need.add("zero-cost attacks")
    if re.search(r"(?:cost to 0 ?⚡|0 ?⚡ copy)", desc):
        made.add("zero-cost")
        if item.get("type") == "Attack":
            made.add("zero-cost attacks")
    if "cards that have a ✦ cost" in desc:
        need.add("star-cost cards")


def orb_synergy(export, item, made, need):
    """Separate orb types and operations; Plasma never benefits from Focus.

    Glass gets Focus like Lightning (decompile Models/Orbs/GlassOrb.cs: ModifyOrbValue).
    Cards that count the orbs held (Barrage) want any channel card and more slots.

    Generic Orb text used to connect every channel card to every kind of
    support, including allies' Plasma and unrelated passive effects.
    """
    if export.get("multiplayerOnly"):
        return
    desc = item.get("desc", "")
    ops = export.get("orbOps", [])
    channels = {op.get("orb", "").lower() for op in ops if op.get("op") == "channel"}
    channels |= {h.get("channel", "").lower() for h in export.get("orbHooks", [])}
    channels |= made & {"lightning", "frost", "dark", "glass"}
    if re.search(r"\bChannels? [^.\n]*Plasma", desc):
        channels.add("plasma")
    focus = bool(_rx(r"(?:[Gg]ain|with) N Focus").search(desc))
    slots = any(op.get("op") == "slots" for op in ops) or bool(_rx(r"(?:[Gg]ain N|additional) Orb Slots?").search(desc))
    evoke = any(op.get("op") == "evoke" for op in ops) or bool(re.search(r"(?:^|\n|, )Evoke\b", desc))
    passive = bool(re.search(r"(?:Trigger|trigger)[^.\n]*passive", desc)) and not re.search(r"Dark Orbs", desc)
    if channels or slots:
        made.add("orb count")
    if re.search(r"for each Channeled Orb", desc):
        need.add("orb count")
    for orb in ("lightning", "frost", "dark", "glass", "plasma"):
        if orb in channels:
            made.add(orb + " evoke")
            made.add(orb + " passive")
            need.add(orb + " slots")
            if orb != "plasma":
                need.add(orb + " focus")
        if focus and orb != "plasma":
            made.add(orb + " focus")
        if slots:
            made.add(orb + " slots")
        if evoke:
            need.add(orb + " evoke")
        if passive:
            need.add(orb + " passive")


def build_synergy() -> dict | None:
    """
    {"cards": {id: [produces, consumes]}, "relics": {...}, "cardVariants": {...}, "cardRolls": {...}}:
    cards is the union for catalog consumers; cardVariants supplies separate base
    and upgraded rows for the actual copies in a run. CardRolls separates
    copies whose mechanics depend on recorded instance properties. What each card or relic
    makes and what it needs, from tools/extract_power_data.py's power_data.json
    (gitignored, so None when it hasn't been generated). Only the specific keys,
    plus TEXT_SYNERGY's from the card and relic text; curses and statuses are left out,
    and so is any key nothing else makes or uses, since it can't link two cards.
    """
    f = run._HERE / "power_data.json"
    if not f.exists():
        return None
    data = json.loads(f.read_text(encoding="utf-8"))
    # Curses and statuses only hurt their owner (Doubt's Weak lands on you), so they feed nothing.
    texts = {
        "cards": json.loads((run._HERE / "card_data.json").read_text(encoding="utf-8")),
        "relics": json.loads((run._HERE / "relic_data.json").read_text(encoding="utf-8")),
    }
    junk = {k for k, c in texts["cards"].items() if c.get("type") in ("Curse", "Status")}
    from tools.synergy_precision import refine

    def roles(item_id, variant, export, base_made, base_need):
        made, need = set(base_made), set(base_need)
        desc = variant.get("desc", "")
        for key, (makes, uses) in TEXT_SYNERGY.items():
            if makes and makes.search(desc):
                made.add(key)
            if uses and uses.search(desc):
                need.add(key)
        extra_synergy(item_id, variant, made, need)
        orb_synergy(export, variant, made, need)
        refine(item_id, variant, export, made, need)
        return [made, need]

    mad_science = "CARD.MAD_SCIENCE"
    roll_file = run._CARD_VARIANTS_FILE
    rolls = json.loads(roll_file.read_text(encoding="utf-8")) if roll_file.exists() else {}
    roll_rows = {}
    out = {}
    card_variants = {}
    for section in ("cards", "relics"):
        table = {}
        for item_id in sorted(data.get(section, {}).keys() | texts[section].keys()):
            if item_id in junk:
                continue
            if section == "cards" and item_id == mad_science:
                # The canonical export includes every possible rider. A run
                # gets only the mechanics of the two integers saved on its copy.
                for roll, variant in rolls.items():
                    if not roll.startswith(mad_science + "."):
                        continue
                    roll_rows[roll] = []
                    for desc in (variant["desc"], variant.get("descUpgraded", variant["desc"])):
                        applied = _rx(r"\bApply N (Vulnerable|Weak)\b").findall(desc)
                        roll_rows[roll].append(roles(item_id, {**variant, "desc": desc}, {},
                                                     ("power:" + power for power in applied), ()))
                table[item_id] = [set().union(*(row[side] for rows in roll_rows.values() for row in rows))
                                  for side in (0, 1)]
                continue
            e = data.get(section, {}).get(item_id, {})
            base_made = set(e.get("produces", [])) - BROAD_SYNERGY_KEYS
            base_need = set(e.get("consumes", [])) - BROAD_SYNERGY_KEYS
            if "generated" in e.get("produces", []):
                base_made.add("creation")
            if "block" in e.get("produces", []):
                base_made.add("block scaling")
            item = texts[section].get(item_id, {})
            # The game's Strike tag is exactly the cards titled "... Strike"; the title also
            # covers characters power_data hasn't been generated for.
            if "Strike" in e.get("tags", []) or (
                    section == "cards" and re.search(r"\bStrike\b", item.get("title", ""))):
                base_made.add("Strike cards")
            if "draw" in e.get("produces", []):
                base_made.add("card draw")
            variants = [item]
            if section == "cards" and item.get("maxUpgradeLevel", 0):
                variants.append({**item, "desc": item.get("descUpgraded", item.get("desc", "")),
                                 "energy": item.get("energyUpgraded", item.get("energy")),
                                 "stars": item.get("starsUpgraded", item.get("stars", -1)),
                                 "keywords": item.get("keywordsUpgraded", item.get("keywords", []))})
            made, need = set(), set()
            rows = []
            for variant in variants:
                vm, vn = roles(item_id, variant, e, base_made, base_need)
                rows.append([vm, vn])
                made |= vm
                need |= vn
            if section == "cards":
                card_variants[item_id] = rows
            table[item_id] = [made, need]
        out[section] = table
    # Most power keys belong to the one card that applies them (Inflame's power:Inflame):
    # a key needs a maker and a different user somewhere or it can never link.
    makers, users = {}, {}
    for section, table in out.items():
        for item_id, (made, need) in table.items():
            for k in made:
                makers.setdefault(k, set()).add(item_id)
            for k in need:
                users.setdefault(k, set()).add(item_id)
    live = {k for k in makers if users.get(k, set()) - makers[k] or
            (len(makers[k]) > 1 and users.get(k))}
    for section, table in out.items():
        out[section] = {i: [sorted(m & live), sorted(n & live)]
                        for i, (m, n) in table.items() if (m | n) & live}
    out["cardVariants"] = {cid: [[sorted(m & live), sorted(n & live)] for m, n in rows]
                           for cid, rows in card_variants.items() if any((m | n) & live for m, n in rows)}
    out["cardRolls"] = {mad_science: {roll: [[sorted(m & live), sorted(n & live)] for m, n in rows]
                                     for roll, rows in roll_rows.items()}}
    return out


def write_showcase_synergy(path) -> bool:
    """
    The table the ingest Lambda's showcase (infra/lambda/ingest/showcase.py) names a run's deck
    synergies with: build_synergy() as the page gets it, plus the Basic cards (a link made
    only of starters is dropped). Written when the Lambda is bundled; False (nothing written)
    when power_data.json isn't generated, and the showcase then leaves the synergies out.
    """
    table = build_synergy()
    if table is None:
        return False
    cards = json.loads((run._HERE / "card_data.json").read_text(encoding="utf-8"))
    basic = sorted(k for k, c in cards.items() if c.get("rarity") == "Basic")
    Path(path).write_text(json.dumps({"synergy": table, "basic": basic}, separators=(",", ":")), encoding="utf-8")
    return True


def write_mod_synergy(path) -> bool:
    """
    The static game data the mod's snapshot is built with (infra/lambda/ingest/mod_pack.py):
    the synergy and archetype tables, the Basic cards and the events whose every option is
    offered on every visit. Written when the Lambda is bundled;
    False (nothing
    written) when power_data.json isn't generated, and the snapshot then has neither.
    """
    table = build_synergy()
    if table is None:
        return False
    cards = json.loads((run._HERE / "card_data.json").read_text(encoding="utf-8"))
    basic = sorted(k for k, c in cards.items() if c.get("rarity") == "Basic")
    events = json.loads(run._EVENT_CATALOG_FILE.read_text(encoding="utf-8"))
    fixed = sorted(k for k, e in events.items() if not (e["conditional"] or e["random_offer"]))
    Path(path).write_text(json.dumps({"synergy": table, "archetypes": build_archetypes(), "basic": basic,
                                      "fixedEvents": fixed}, separators=(",", ":")), encoding="utf-8")
    return True


def build_archetypes() -> dict | None:
    """
    {CHARACTER: {archetype: {"cards": [ids], "needs": [ids]}}}: which cards count toward
    each archetype, from the signature tests in tools/power_curve/archetypes.py
    (upgraded or not), and for the few that need a payoff as well (Self-damage,
    Vulnerable, Status, Ethereal, Creation), the cards that pay off. The page tags a run with every archetype its final deck has
    3+ of (and a payoff, if it needs one). Starter cards never count: every deck has
    them. None when power_data.json isn't generated, which hides the tags.
    """
    if not (run._HERE / "power_data.json").exists():
        return None
    sys.path.insert(0, str(run._HERE / "tools" / "power_curve"))
    try:
        import archetypes as arch
        import power_curve as pc
        ids = json.loads((run._HERE / "power_data.json").read_text(encoding="utf-8"))["cards"]
    except Exception as e:  # tools/power_curve needs generated data of its own
        print(f"archetypes skipped: {e}")
        return None
    finally:
        sys.path.pop(0)
    rarity = {k: v.get("rarity") for k, v in json.loads((run._HERE / "card_data.json").read_text(encoding="utf-8")).items()}
    # Newly exported cards can have text signatures before power extraction catches up.
    ids = dict.fromkeys([*ids, *rarity])
    out = {ch: {name: {"cards": [], "needs": []} for name in sigs} for ch, sigs in arch.SIGS.items()}
    tests = [("cards", ch, name, f) for ch, sigs in arch.SIGS.items() for name, f in sigs.items()]
    tests += [("needs", ch, name, f) for ch, p in arch.PAYOFFS.items() for name, f in p.items()]
    for cid in ids:
        if rarity.get(cid) == "Basic":
            continue
        for up in (False, True):
            try:
                c = pc.card(cid, up)
            except Exception:
                continue
            for key, ch, name, test in tests:
                try:
                    hit = test(c)
                except Exception:
                    hit = False
                if hit and cid not in out[ch][name][key]:
                    out[ch][name][key].append(cid)
    return out


def build_catalog() -> dict:
    """
    Everything run.py's build_html() computes that ISN'T per-run: card/relic/
    potion metadata, encounter groupings, and image URL maps. Only the
    committed repo folders count here (card_portraits/, node_icons/,
    relic_images/, potion_images/, card_final/, ui_icons/) — no pck_recover_full
    fallback, since that gitignored extraction never ships to the bucket.
    """
    card_data = (
        json.loads(run._CARD_DATA_FILE.read_text(encoding="utf-8"))
        if run._CARD_DATA_FILE.exists() else {}
    )
    relic_data = (
        json.loads(run._RELIC_DATA_FILE.read_text(encoding="utf-8"))
        if run._RELIC_DATA_FILE.exists() else {}
    )
    relic_data = run.resolve_image_paths(relic_data, url_for=repo_url)
    potion_data = (
        json.loads(run._POTION_DATA_FILE.read_text(encoding="utf-8"))
        if run._POTION_DATA_FILE.exists() else {}
    )
    potion_data = run.resolve_image_paths(potion_data, url_for=repo_url)

    # Cards whose rendered form depends on state saved with the card (see
    # tools/import_game_data.py). The frontend uses this to label a deck entry by
    # what the card actually is, rather than by its canonical model.
    card_variants = (
        json.loads(run._CARD_VARIANTS_FILE.read_text(encoding="utf-8"))
        if run._CARD_VARIANTS_FILE.exists() else {}
    )

    # Enchantments a card can carry (see tools/import_game_data.py). A deck entry
    # records which one it has, so the frontend needs the title and the
    # amount-appropriate text to say what that enchantment does.
    enchantment_data = (
        json.loads(run._ENCHANT_DATA_FILE.read_text(encoding="utf-8"))
        if run._ENCHANT_DATA_FILE.exists() else {}
    )
    enchantment_data = run.resolve_image_paths(enchantment_data, url_for=repo_url)

    event_catalog = (
        json.loads(run._EVENT_CATALOG_FILE.read_text(encoding="utf-8"))
        if run._EVENT_CATALOG_FILE.exists() else {}
    )
    event_catalog = run.resolve_image_paths(event_catalog, url_for=repo_url)

    catalog = {
        "charColorMap":       run.CHAR_COLORS,
        "encGroups":          run.ENCOUNTER_GROUPS,
        "cardImages":         run.build_card_images(url_for=repo_url),
        "cardImageOverrides": run._PORTRAIT_OVERRIDES,
        "cardData":           card_data,
        "cardChar":           run.build_card_char(card_data),
        # Multiplayer-only cards, bucketed apart on the Cards page (run.build_card_coop()).
        "cardCoop":           run.build_card_coop(card_data),
        "cardVariants":       card_variants,
        # The build each card was last changed in (tools/build_card_versions.py): the Cards page counts
        # a card's runs only since then.
        "cardLastChange":     run._read_json_or(_HERE / "card_versions.json", {}),
        # What the runs that carry an event log actually did, floor by floor
        # (tools/power_curve/export_measured.py); null for runs with no telemetry.
        "measuredRuns":       (
            json.loads(run._MEASURED_FILE.read_text(encoding="utf-8"))
            if run._MEASURED_FILE.exists() else None
        ),
        # What winning runs did on each encounter (tools/power_curve/fight_demand.py);
        # null hides the Keeping Up charts.
        "fightDemand":        (
            json.loads(run._FIGHT_DEMAND_FILE.read_text(encoding="utf-8"))
            if run._FIGHT_DEMAND_FILE.exists() else None
        ),
        # The game's win badges: id -> rarity -> title and text (tools/bake_badge_art.py).
        "badgeCatalog":       (json.loads(_BADGE_CATALOG.read_text(encoding="utf-8"))
                               if _BADGE_CATALOG.exists() else {}),
        # Local preview only: records for runs on this machine whose profile has none yet
        # (tools/export_run_records.py). Uploaded runs carry their own (run.records).
        "runRecords":         (
            json.loads(_RUN_RECORDS.read_text(encoding="utf-8")) if _RUN_RECORDS.exists() else None
        ),
        "relicData":          relic_data,
        # What a card costs in a shop (tools/derive_shop_prices.py); null hides
        # the prices on a shop floor's shelf.
        "shopPrices":         (json.loads(_SHOP_PRICES.read_text(encoding="utf-8"))
                               if _SHOP_PRICES.exists() else None),
        # Which cards and relics feed which others (see build_synergy()); null hides
        # the "Deck links" list.
        "synergy":            build_synergy(),
        "archetypes":         build_archetypes(),
        "potionData":         potion_data,
        "enchantmentData":    enchantment_data,
        # Every event's options, for the Events page (tools/build_event_catalog.py).
        "eventCatalog":       event_catalog,
        "nodeIcons":          run.build_node_icons(url_for=repo_url),
        "monsterLabels":      run.build_monster_names()[0],
        "encMonsters":        run.build_monster_names()[1],
        "encSlots":           run.build_encounter_slots(),
        "encounterArt":       run.build_encounter_art(url_for=versioned_art_url),
        "cardFinal":          run.build_card_final_images(url_for=repo_url),
        "energyIcons":        run.build_energy_icons(url_for=repo_url),
        "statIcons":          run.build_stat_icons(url_for=repo_url),
        "charIcons":          run.build_char_icons(url_for=repo_url),
        "mapArt":            run.build_map_art(url_for=repo_url),
        "thumbRoots":         run.build_thumb_roots(url_for=repo_url),
    }
    # The game data the aggregate pages draw comes from the newest non-beta snapshot (builds.json "latest"),
    # not from the top-level files, which hold whatever build was refreshed last (a beta, at times).
    # Same fields js/game-builds.js lays over a run's own build.
    from tools import game_builds
    snaps = game_builds.snapshots(_HERE)
    latest = game_builds.make_index(snaps, game_builds.load_policy(_HERE / "tools" / "game_builds_policy.json"),
                                    data_only=game_builds.data_only_info(_HERE))["latest"]
    if latest:
        snap = json.loads(snaps[latest].read_text(encoding="utf-8"))["catalog"]
        catalog.update({k: snap[k] for k in game_builds.FIELDS if k in snap})
        catalog["gameBuild"] = latest   # the page draws this build's runs without asking for its file
    return catalog


def check_default_catalog(default: dict, versioned: dict) -> None:
    """The page's own catalog stands in for its gameBuild's file (js/game-builds.js): their game data must agree."""
    from tools import game_builds
    differ = [k for k in game_builds.FIELDS if default.get(k) != versioned.get(k)]
    if differ:
        raise SystemExit(f"catalog.json says it holds {default.get('gameBuild')}, but differs in: {', '.join(differ)}")


# Files served under a name that carries a hash of their content, e.g.
# app.3fa91c20.js. The name changes exactly when the content does, so browsers
# and the CDN can keep them for a year and a deploy still reaches everyone at
# once, through the index.html that names them. Maps "app.js" -> "app.3fa91c20.js";
# main() fills it and writes it to dist/asset-manifest.json for serve_site.py,
# which builds index.html per request.
HASHED = {}
MANIFEST = "asset-manifest.json"


def hashed_name(rel_path: str, data) -> str:
    raw = data.encode("utf-8") if isinstance(data, str) else data
    stem, dot, ext = rel_path.rpartition(".")
    return f"{stem}.{hashlib.sha256(raw).hexdigest()[:10]}{dot}{ext}"


def asset(rel_path: str) -> str:
    """The URL for a hashed file, or the plain one when nothing has been built yet."""
    if not HASHED and (_DIST / MANIFEST).exists():
        HASHED.update(json.loads((_DIST / MANIFEST).read_text(encoding="utf-8")))
    return "/" + HASHED.get(rel_path, rel_path)


def site_code() -> str:
    """The version of the site's own code, which page speed reports carry (site/speed.js). Code files only,
    boot.js as written (before the data files' hashed names go into it), so new game data never changes it."""
    h = hashlib.sha256((_HERE / "vendor" / "chart.umd.js").read_bytes())
    files = [*(_HERE / "js" / n for n in SHARED_JS), _HERE / "dashboard.css", _SITE_BOOT_JS,
             *(_HERE / "site" / n for n in ("speed.js", "upload.js", "upload.css", "players.css", "feedback.js",
                                            "whats-new.js", "tips.js"))]
    for text in (run.read_dashboard_js(skip=SHARED_JS), *(f.read_text(encoding="utf-8") for f in files)):
        h.update(text.encode("utf-8"))
    return h.hexdigest()[:8]


def build_index_html() -> str:
    """
    dist/index.html — same head as run.py's HTML (meta, title, Chart.js)
    but with dashboard.css linked instead of inlined, and /boot.js (not an
    embedded DATA blob) driving the page. Chart.js is served from the site
    itself (vendor/chart.umd.js): a blocking script from a CDN that hangs
    leaves the whole page blank.
    """
    # (href, label, group): "browse" at the left after the search, "more" on the right (folded into a
    # Menu button on narrow screens), "primary" the Upload button, last on the right and always shown.
    links = []
    for name, f, label in site_pages():
        if label:
            group = "browse" if nav_group(f) == "browse" else "primary" if name == "upload" else "more"
            links.append((f"/{name}", site_link_label(name, label), group))
    rank = {"browse": 0, "more": 1, "primary": 2}
    links.sort(key=lambda l: (rank[l[2]], BROWSE_ORDER.index(l[0][1:]) if l[0][1:] in BROWSE_ORDER else len(BROWSE_ORDER)))
    body = run.dashboard_body_html(site_links=links)
    # Every script is deferred: they run in document order once the page is parsed (chart.js first, which
    # tooltip.js needs at load), so none of them holds up the first paint.
    shared_scripts = "\n".join(f'<script defer src="{asset(name)}"></script>' for name in SHARED_JS)
    # What a route fetches first, started from the head: the catalog on the pages that read it, and the app
    # bundle on a profile, the one page that always runs it (boot.js loads it elsewhere only for OP tiles).
    # A script, not static links, because one file serves every URL. as=fetch needs crossorigin to match
    # boot.js's fetch(), or the preload goes unused.
    # What's new's dot (site/whats-new.js) is switched on from the head too, so the bar's links are not
    # pushed sideways when that script runs.
    newest = posts()[:1]
    dot = (
        'try{if(!/^[/]whats-new([/]|$)/.test(p)&&localStorage.getItem("smst-whats-new-seen")!=='
        f'"{newest[0]["date"]}-{newest[0]["id"]}")document.documentElement.classList.add("new-unseen")}}catch(e){{}}'
        if newest else ""
    )
    early = (
        '(function(){var p=location.pathname,h=document.head,'
        'l=function(u,as,c){var e=document.createElement("link");e.rel="preload";e.href=u;e.as=as;if(c)e.crossOrigin="";h.appendChild(e)};'
        'if(p.length>1&&p.slice(-1)==="/")p=p.slice(0,-1);'
        'var u=p.indexOf("/u/")===0;'
        # A profile holds its band, tab row and Overview frames at their loaded sizes from the first paint
        # (dashboard.css, .profile-loading); a link to another tab leaves the Overview frames out of it.
        # tabs-joined (boot.js) shows the page once the top bar is final; if boot.js never gets there, a few
        # seconds later the page shows anyway.
        'if(u){var c=document.documentElement.classList;c.add("profile-loading");setTimeout(function(){c.add("tabs-joined")},8000);'
        # The tab the link names is marked from the first paint (data-tab, dashboard.css), not Overview first;
        # showPage (js/page-nav.js) takes the attribute off once it marks the tabs itself.
        'var t=/^#(detail|partners|cards|relics|events|seeds)([/]|$)/.exec(location.hash);'
        'if(t){c.add("profile-elsewhere");document.documentElement.setAttribute("data-tab",t[1])}}'
        + dot +
        f'if(u||p==="/"||p==="/players"||p==="/op-runs"||p==="/hall-of-fame")l("{asset("catalog.json")}","fetch",1);'
        f'if(u)l("{asset("app.js")}","script")}})()'
    )
    # Every URL serves this same file, so a shared link says what the site is
    # rather than whose page it is: link previews don't run boot.js.
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>Slay the Spire 2 — Run History</title>
  <meta name="description" content="{SITE_DESCRIPTION}">
  <meta property="og:title" content="Slay My Stats">
  <meta property="og:description" content="{SITE_DESCRIPTION}">
  <meta property="og:type" content="website">
  <meta property="og:image" content="{SITE_URL}/og-preview.png">
  <meta name="twitter:card" content="summary_large_image">
  <link rel="icon" type="image/png" href="/node_icons/elite.png">
  <script>{early}</script>
  <meta name="site-code" content="{site_code()}">
  <script defer referrerpolicy="no-referrer" src="{asset("speed.js")}"></script>
  <script defer src="{asset("chart.js")}"></script>
  <link rel="stylesheet" href="{asset("dashboard.css")}">
  <link rel="stylesheet" href="{asset("upload.css")}">
  <link rel="stylesheet" href="{asset("players.css")}">
</head>
<body>
{body}
{shared_scripts}
<script defer src="{asset("boot.js")}"></script>
<script defer src="{asset("upload.js")}"></script>
<script defer src="{asset("feedback.js")}"></script>
<script defer src="{asset("whats-new.js")}"></script>
</body>
</html>"""


def check_data() -> None:
    """Stop, naming the files, when a gitignored data file the preview reads is missing."""
    from tools import worktree_setup
    missing = worktree_setup.missing_data(_HERE)
    if missing:
        sys.exit("ERROR: " + worktree_setup.missing_message(missing, _HERE))


def write_build_catalogs(write_hashed) -> dict:
    """One catalog-<build>.<hash>.json per game_builds/<build>.json snapshot (tools/game_builds.py) and
    builds.json, the index js/game-builds.js reads to draw each run with its own build's data. The
    catalogs name art files in /game_art/, which tools/deploy.py uploads before any dist/ file."""
    from tools import game_builds
    snaps = game_builds.snapshots(_HERE)
    catalogs = {}
    data_only = game_builds.data_only_info(_HERE)
    for build, path in snaps.items():
        snap = json.loads(path.read_text(encoding="utf-8"))
        cat = snap["catalog"]
        if build in data_only:   # own data, art of the nearest snapshot that has art
            src = data_only[build]["artFrom"]
            cat = game_builds.compose_catalog(snap, json.loads(snaps[src].read_text(encoding="utf-8")))
        body = json.dumps(cat, separators=(",", ":"))
        write_hashed(f"catalog-{build}.json", body)
        catalogs[build] = HASHED[f"catalog-{build}.json"]
    index = game_builds.make_index(snaps, game_builds.load_policy(_HERE / "tools" / "game_builds_policy.json"),
                                   catalogs, game_builds.id_changes(_HERE), data_only)
    write_hashed("builds.json", json.dumps(index, separators=(",", ":")))
    return index


def check_cutoffs_fresh():
    """Exit 1 unless fight_demand.json is fresh (tools/refresh_fight_demand.py); SMS_ALLOW_STALE_CUTOFFS=1
    builds anyway with a loud warning. Imported here, not at the top: the ingest bundle imports this module
    without tools/."""
    import os
    from tools import refresh_fight_demand
    fresh, message = refresh_fight_demand.freshness(run._FIGHT_DEMAND_FILE)
    if fresh:
        return
    if os.environ.get("SMS_ALLOW_STALE_CUTOFFS") == "1":
        print(f"WARNING: BUILDING WITH STALE OR UNTRUSTED RATING CUTOFFS (SMS_ALLOW_STALE_CUTOFFS=1): {message}",
              file=sys.stderr)
        return
    sys.exit(f"ERROR: {message}\nSet SMS_ALLOW_STALE_CUTOFFS=1 to build anyway (emergency deploys only).")


def main():
    if "--fetch-data" in sys.argv[1:]:
        from tools import worktree_setup
        for line in worktree_setup.setup(_HERE):
            print(line)
    check_data()
    check_cutoffs_fresh()
    try:
        for name, f, _ in site_pages():
            page_body(name, f)
    except PageError as e:
        sys.exit(f"ERROR: {e}")
    if _DIST.exists():
        shutil.rmtree(_DIST)
    _DIST.mkdir(parents=True)

    written = []  # (relative path, byte size), for the summary printout

    def write(rel_path: str, content) -> None:
        out = _DIST / rel_path
        out.parent.mkdir(parents=True, exist_ok=True)
        data = content.encode("utf-8") if isinstance(content, str) else content
        out.write_bytes(data)
        written.append((rel_path, len(data)))

    def write_hashed(rel_path: str, content) -> None:
        name = hashed_name(rel_path, content)
        HASHED[rel_path] = name
        write(name, content)

    # Order matters: a file that names another (boot.js names app.js and
    # catalog.json) is hashed after them, so its own hash covers those names.
    HASHED.clear()
    write_hashed("speed.js", (_HERE / "site" / "speed.js").read_text(encoding="utf-8"))
    write_hashed("chart.js", (_HERE / "vendor" / "chart.umd.js").read_bytes())
    write_hashed("app.js", run.read_dashboard_js(skip=SHARED_JS))
    for name in SHARED_JS:
        write_hashed(name, (_HERE / "js" / name).read_text(encoding="utf-8"))
    write_hashed("dashboard.css", (_HERE / "dashboard.css").read_text(encoding="utf-8"))
    write_hashed("catalog.json", json.dumps(build_catalog(), separators=(",", ":")))
    write_hashed("tips.json", tips_site_data())
    write_hashed("tips.js", (_HERE / "site" / "tips.js").read_text(encoding="utf-8"))
    write_build_catalogs(write_hashed)
    default = json.loads((_DIST / HASHED["catalog.json"]).read_text(encoding="utf-8"))
    if default.get("gameBuild"):
        own = HASHED[f"catalog-{default['gameBuild']}.json"]
        check_default_catalog(default, json.loads((_DIST / own).read_text(encoding="utf-8")))

    if _SITE_BOOT_JS.exists():
        boot = _SITE_BOOT_JS.read_text(encoding="utf-8")
        for plain in ("app.js", "catalog.json", "builds.json", "tips.js", "tips.json"):
            assert f'"/{plain}"' in boot, plain
            boot = boot.replace(f'"/{plain}"', f'"/{HASHED[plain]}"')
        write_hashed("boot.js", boot)
    else:
        print(f"WARNING: {_SITE_BOOT_JS} does not exist yet — dist/boot.js not written.")
    for name in ("upload.js", "upload.css", "players.css", "feedback.js", "whats-new.js"):
        write_hashed(name, (_HERE / "site" / name).read_text(encoding="utf-8"))
    for f in (*SITE_FILES, *sorted(POST_SCREENSHOTS.glob("*.webp"))):
        write(f.name, f.read_bytes())
    # Page bodies, fetched by boot.js. Flat names (not a pages/ folder) so
    # tools/deploy.py's top-level ETag check covers them.
    write("home-intro.html", HOME_INTRO.read_text(encoding="utf-8"))
    # What site/boot.js requests for each page view, so CloudFront logs it (see
    # infra/lambda/ingest/views.py). Its content is never read.
    write("seen.txt", "ok\n")
    # The same for site/speed.js's page speed reports.
    write("perf.txt", "ok\n")
    for name, f, _ in site_pages():
        write(f"page-{name}.html", page_body(name, f))

    write(MANIFEST, json.dumps(HASHED))
    write("index.html", build_index_html())

    print("Wrote dist/:")
    for rel_path, size in written:
        print(f"  {rel_path:<24} {size:>12,} bytes")
    print(f"Total: {sum(size for _, size in written):,} bytes across {len(written)} files")


if __name__ == "__main__":
    main()
