"""
Browser check for sideways overflow and clipped text. It opens the pages below at four window sizes
and fails when the page scrolls sideways, or when a name, a stat, the seed, a relic tile name or
a site bar link is cut off, spills out of its box or sits outside the window. Local only: it starts
its own preview server (tools/serve_site.py, like tools/check_popups.py) and never touches a live site.

    python tools/check_overflow.py                     # every page at every size
    python tools/check_overflow.py --sizes 1280x720 --pages seeds,relics --shots output/overflow -v

Needs a built dist/ (python build_site.py; exit 2 without one), Playwright (infra/.venv) and synced
local profiles (local_data/users). It opens the pinned profile (preview_server.OVERFLOW_PROFILE) unless
--profile names another, and fails if that one is missing or lacks a solo or a linked multiplayer run.

The Hall of Fame is also checked at 1101x800 and 1701x900 (with --sizes, only the sizes given).

Pages: a profile's Overview, Runs, a solo run, a multiplayer run, Seeds, Relics, and the site's
Players and OP runs. Sizes: 1100x800, 1280x720, 1600x790 at device scale 1.25 (the owner's 125% zoom),
1920x1080 and 390x844 (phone: touch, mobile). --sizes WxH[@scale][,...] (add "m" after the size
for a phone: 390x844m).

Two fixtures are injected with page.route, so the check does not depend on what the data happens
to hold: every other player on the index gets a 64-character name without a space (it shows in
the multiplayer run's party, Deck by Floor, and on Players), and the newest month of the profile
gets two extra runs, one with an empty character and one with no character key at all (the
Overview must still render, and must not add a nameless tracker card). On Seeds every character
label is set to "Necrobinder", the longest name, and every relic tile name to a 27-letter word without
a space, so a narrow cell or tile is tested whatever the data holds.

Also: every page must show what it is expected to (EXPECT: a selector that matches nothing fails as
"expected element missing"), script errors are collected on every page, an icon or swatch inside a checked
element must not be squeezed below its own size, and table cells must not run into their neighbours.

What fails (one line each, "FAIL <size> <page> <what>: <numbers>"):
  page scrolls sideways      documentElement.scrollWidth > clientWidth
  script error               an uncaught error while the page loaded (a blanked Overview shows here)
  nameless tracker card      an Overview tracker card with no character name
  blank page                 the page's section shows (almost) no text
  outside the window         a TARGETS element lies right of / left of the window
  cut off                    a TARGETS element's scrollWidth > clientWidth + 1 (clipped or spilling)
  relic name clipped         a name from relic_data.json does not fit the Relics table's name column (every name is
                             tried; a phone size also tries 320x700 and 844x390)
  spills                     something inside a TARGETS element, or the element itself, lies outside
                             its container box (the rarity tag off its relic tile, a name over its neighbour)
Exit 1 on any failure, 2 when it cannot run, 0 when clean.
"""
import argparse
import json
import os
import re
import sys
import time
from pathlib import Path
from urllib.parse import urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parent))
from preview_server import ROOT, start_server, stop_server, pinned_slug, OVERFLOW_PROFILE   # noqa: E402  (the same local-server startup)

DEFAULT_SIZES = "1100x800,1280x720,1600x790@1.25,1920x1080,390x844m"
# Widths where a page's own grid is at its tightest, added to the default sizes for that page only:
# the Hall of Fame's records stand two to a row just above 1100px and three to a row just above 1700px.
EXTRA_SIZES = {"hall-of-fame": "1101x800,1701x900"}
PAGES = ["overview", "runs", "solo", "multi", "seeds", "relics", "players", "op-runs", "hall-of-fame"]
PHONE_WIDTH = 700      # PHONE_BP in js/data.js
LONG_NAME = "W" * 64   # unbreakable, wider than any box

# What is looked at: (label, selector, container selector or None). An element must lie inside the
# window, show all its content (scrollWidth <= clientWidth) and, when a container is named, inside
# the container's box; whatever is inside it (its children) must not stick out of it either.
TARGETS = [
    ("run banner stats", ".rh-stats-wide, .rh-stats-wide .run-stat-group, .rh-stats-phone", "#detail-run-header"),
    ("run banner seed", ".rh-seed", ".detail-run-header-bar"),
    ("run banner meta", ".rh-meta, .rh-date", ".detail-run-header-bar"),
    ("party name", ".party-name", ".party-chip, .party-support"),
    ("deck-by-floor name", ".act-count-who", ".act-count"),
    ("deck-by-floor count", ".act-count", ".act-counts-act"),
    ("relic tile name", ".relic-tile-name", ".relic-tile"),
    ("site bar link", ".site-links .site-link, .site-links a", ".site-nav"),
    ("site bar", ".site-nav, .site-links", None),
    ("seeds cell", "#seeds-table tr.seed-row > td", "#seeds-table tr.seed-row"),
    ("relics table name", ".relics-name", "td"),
    ("roster name", ".rs-name", ".roster-card"),
    ("op run name", ".opb-player", ".opb-tile"),
    ("hall of fame name", ".showcase-runs .site-row-name", "td"),
    ("hall of fame chip", ".hof-chips .pill span:first-child", ".pill"),
    ("hall of fame table", ".hof-item .showcase-runs", ".hof-item"),
    ("hall of fame cell", ".hof-item .showcase-runs td", ".showcase-runs"),
    ("hall of fame heading", ".hof-top > h2, .hof-item h3", ".hof-top"),
]

# What a page must show (at least one visible match each), or the check fails: a selector that
# quietly matches nothing would pass every test.
EXPECT = {
    "overview": [".asc-card", ".site-links .site-link"],
    "runs": [".rh-date", ".site-links .site-link"],
    "solo": [".rh-stats-wide, .rh-stats-phone", ".rh-seed", ".rh-date", ".relic-tile", ".site-links .site-link"],
    "multi": [".rh-stats-wide, .rh-stats-phone", ".party-name", ".act-count-who", ".act-count", ".site-links .site-link"],
    "seeds": ["#seeds-table tr.seed-row > td", ".site-links .site-link"],
    "relics": [".relics-name", ".site-links .site-link"],
    "players": [".rs-name", ".site-links .site-link"],
    "op-runs": [".opb-player", ".opb-tile", ".site-links .site-link"],
    "hall-of-fame": [".hof-top > h2", ".hof-feat h3", ".hof-controls .roster-seg-btn", ".hof-streak .showcase-runs th", ".hof-flawless .showcase-runs th", "#hof-a10 .pill", ".site-links .site-link"],
}
# Icons and swatches inside a checked element keep their own size: one that a long name squeezes (a flex item
# that may shrink) is wrong even when nothing overflows.
ICONS = "img, svg, .fl-swatch, .char-icon"
# Names that are cut with an ellipsis on purpose (the OP tile's player name; finding B12 in the UI review asks for a
# way to read it): they must still stay inside their tile and the window, but a cut is not a failure.
ELLIPSIS_OK = ".opb-player"

PAGE_JS = r"""
([targets, cfg]) => {
  const vw = document.documentElement.clientWidth;
  const f = n => Math.round(n * 10) / 10;
  const vis = el => {
    const cs = getComputedStyle(el);
    if (cs.display === "none" || cs.visibility === "hidden") return false;
    const r = el.getBoundingClientRect();
    if (!(r.width > 0 && r.height > 0)) return false;
    for (let p = el; p && p !== document.body; p = p.parentElement)
      if (getComputedStyle(p).display === "none" || getComputedStyle(p).visibility === "hidden") return false;
    return true;
  };
  const name = e => e.tagName.toLowerCase() + (typeof e.className === "string" && e.className ? "." + e.className.trim().split(/\s+/).slice(0, 2).join(".") : "");
  const text = e => (e.textContent || "").trim().replace(/\s+/g, " ").slice(0, 24);
  const out = [];
  const de = document.documentElement;
  if (de.scrollWidth > vw + 1) {
    // Who sticks out: the widest few elements past the right edge.
    const inBox = e => { for (let p = e.parentElement; p && p !== document.body; p = p.parentElement) if (/auto|scroll/.test(getComputedStyle(p).overflowX)) return true; return false; };
    const wide = [...document.body.querySelectorAll("*")].filter(e => vis(e) && !inBox(e) && e.getBoundingClientRect().right > vw + 1)
      .sort((a, b) => b.getBoundingClientRect().right - a.getBoundingClientRect().right).slice(0, 3)
      .map(e => `${name(e)} '${text(e)}' right ${f(e.getBoundingClientRect().right)}`);
    out.push(["page scrolls sideways", `scrollWidth ${de.scrollWidth} > clientWidth ${vw}; widest: ${wide.join("; ")}`]);
  }
  for (const sel of cfg.expect || []) {
    if (![...document.querySelectorAll(sel)].some(vis)) out.push(["expected element missing", `${sel} matches no visible element on this page`]);
  }
  if (cfg.section) {
    const sec = document.querySelector(cfg.section);
    const len = sec && vis(sec) ? sec.innerText.trim().length : 0;
    if (len < cfg.minText) out.push(["blank page", `${cfg.section} shows ${len} characters of text (needs ${cfg.minText})`]);
  }
  for (const c of document.querySelectorAll(".asc-card")) {
    const n = c.querySelector(".asc-name");
    if (vis(c) && !(n && n.textContent.trim())) out.push(["nameless tracker card", "an .asc-card with no character name"]);
  }
  const seen = new Set();
  for (const [label, sel, cont] of targets) {
    for (const el of document.querySelectorAll(sel)) {
      if (!vis(el)) continue;
      const r = el.getBoundingClientRect(), probs = [];
      // Inside a box that scrolls or clips on purpose (a table wrapper, the phone's tab row) what lies
      // beyond the box is reached by scrolling it; the box itself is checked as its own target.
      const inScroller = (() => { for (let p = el.parentElement; p && p !== document.body; p = p.parentElement) if (/auto|scroll/.test(getComputedStyle(p).overflowX)) return true; return false; })();
      if (!inScroller && (r.right > vw + 1 || r.left < -1)) probs.push(`outside the window: [${f(r.left)}..${f(r.right)}] in ${vw}`);
      if (el.clientWidth > 0 && el.scrollWidth > el.clientWidth + 1 && !el.matches(cfg.ellipsis)) probs.push(`cut off: scrollWidth ${el.scrollWidth} > clientWidth ${el.clientWidth}`);
      let box = cont && el.parentElement ? el.parentElement.closest(cont) : null;
      while (box && getComputedStyle(box).display === "contents") box = box.parentElement;   // it has no box of its own
      if (box) {
        const b = box.getBoundingClientRect();
        // On a phone a long name in the pick tables runs into the room left of the Offered figures.
        const room = vw <= 700 && el.matches(".relics-name") ? 20 : 1;
        if (r.right > b.right + room || r.left < b.left - 1) probs.push(`spills out of ${name(box)}: [${f(r.left)}..${f(r.right)}] vs box [${f(b.left)}..${f(b.right)}]`);
      }
      const scrolls = k => { for (let p = k.parentElement; p && p !== el; p = p.parentElement) if (/auto|scroll/.test(getComputedStyle(p).overflowX)) return true; return false; };
      for (const k of el.querySelectorAll("*")) {
        if (!vis(k) || scrolls(k)) continue;
        const kr = k.getBoundingClientRect();
        if (kr.right > r.right + 1 || kr.left < r.left - 1) { probs.push(`spills: ${name(k)} '${text(k)}' [${f(kr.left)}..${f(kr.right)}] sticks out of [${f(r.left)}..${f(r.right)}]`); break; }
      }
      // Neighbouring table cells on one line must not run into each other (also inside the sideways-scrolling table).
      if (el.matches("td") && el.nextElementSibling && vis(el.nextElementSibling)) {
        const n = el.nextElementSibling.getBoundingClientRect();
        const reach = Math.max(r.right, ...[...el.querySelectorAll("*")].filter(vis).map(k => k.getBoundingClientRect().right));
        if (n.top < r.bottom - 1 && n.bottom > r.top + 1 && reach > n.left + 1) probs.push(`runs into the next cell: content reaches ${f(reach)}, next cell starts ${f(n.left)}`);
      }
      // Icons and swatches: the size they would have unsqueezed is the size they must have.
      for (const ic of el.querySelectorAll(cfg.icons)) {
        if (!vis(ic)) continue;
        const w0 = ic.getBoundingClientRect().width, old = ic.style.flexShrink;
        ic.style.flexShrink = "0";
        const w1 = ic.getBoundingClientRect().width;
        ic.style.flexShrink = old;
        if (w1 - w0 > 1) { probs.push(`${name(ic)} squeezed from ${f(w1)} to ${f(w0)} wide`); break; }
      }
      if (!probs.length) continue;
      const key = label + "|" + probs[0].split(":")[0];
      if (seen.has(key)) continue;   // one line per kind of problem, not one per tile
      seen.add(key);
      out.push([label, `${name(el)} '${text(el)}' ${probs.join("; ")}`]);
    }
  }
  return out;
}
"""

PICK_JS = r"""
() => {
  const score = r => (r.timeline || []).length + ((r.timeline || []).some(n => n.type === "boss") ? 1000 : 0);
  const best = list => list.sort((a, b) => score(b) - score(a))[0];
  const solo = best(DATA.runsData.filter(r => !r.mp && r.char && (r.timeline || []).length > 10 && !(r.coop)));
  const multi = best(DATA.runsData.filter(r => r.mp && r.char && r.coop && r.coop.with.length && (r.timeline || []).length > 10));
  return { solo: solo && solo.ts, multi: multi && multi.ts };
}
"""


def users_dir():
    return Path(os.environ.get("SMS_LOCAL_USERS") or ROOT / "local_data" / "users")


def parse_sizes(text):
    out = []
    for part in text.split(","):
        m = re.fullmatch(r"\s*(\d+)x(\d+)(?:@([\d.]+))?(m?)\s*", part)
        if not m:
            sys.exit(f"check_overflow: bad size {part!r}; use WIDTHxHEIGHT[@scale][m]")
        out.append((int(m.group(1)), int(m.group(2)), float(m.group(3) or (3 if m.group(4) else 1)), bool(m.group(4))))
    return out


def size_label(size):
    w, h, dpr, mobile = size
    return f"{w}x{h}" + (f"@{dpr:g}" if dpr != 1 and not mobile else "") + ("m" if mobile else "")


def candidate_slugs():
    """The profiles a check opens without --profile: the pinned one only."""
    return [pinned_slug(OVERFLOW_PROFILE)]


def newest_month(slug):
    months = sorted(p.name.split(".")[0] for p in (users_dir() / slug).glob("????-??.json.gz"))
    return months[-1] if months else None


def install_fixtures(page, slug, month, empty_char=True):
    """The long-name and empty-character fixtures, served in place of the real files."""
    def index(route):
        resp = route.fetch()
        doc = resp.json()
        for p in doc.get("players", []):
            if p.get("slug") != slug:
                p["name"] = LONG_NAME
        route.fulfill(status=200, content_type="application/json", body=json.dumps(doc))

    def newest(route):
        if route.request.method == "HEAD":
            return route.fallback()
        resp = route.fetch()
        doc = resp.json()
        runs = doc.get("runs") or []
        base = next((r for r in runs if r.get("char")), None)
        if base and empty_char:
            top = max(r.get("ts", 0) for r in runs)
            empty = dict(base, ts=top + 1, char="")
            missing = {k: v for k, v in base.items() if k != "char"}
            missing["ts"] = top + 2
            doc["runs"] = runs + [empty, missing]
        route.fulfill(status=200, content_type="application/json", body=json.dumps(doc))

    def ops(route):
        doc = route.fetch().json()
        for r in doc.get("runs", []):
            r["name"] = LONG_NAME
        route.fulfill(status=200, content_type="application/json", body=json.dumps(doc))

    def hall(route):
        # The nightly job writes this file, so the local data may have none (or an empty one): seed it either way.
        resp = route.fetch()
        doc = resp.json() if resp.ok and resp.body() else {}
        for r in [r for rows in doc.get("feats", {}).values() for r in rows] + doc.get("flawless", []) + doc.get("a10", []):
            r["name"] = LONG_NAME
        # Every record table gets a row, whatever the local data holds.
        feats = doc.setdefault("feats", {})
        for key in ("deck_big", "deck_small", "fastest", "damage", "hit", "block", "cards", "energy"):
            if not feats.get(key):
                feats[key] = [{"name": LONG_NAME, "slug": slug, "ts": 1760000000}]
        if not doc.get("a10"):
            doc["a10"] = [{"name": LONG_NAME, "slug": slug}]
        if not doc.get("flawless"):
            doc["flawless"] = [{"name": LONG_NAME, "slug": slug, "ts": 1760000000}]
        doc["chars"] = doc.get("chars") or ["DEFECT", "FOOL", "IRONCLAD", "NECROBINDER", "REGENT", "SILENT"]
        # The widest row a record can draw: the longest character, a multiplayer run, long figures and a card name.
        for key, rows in doc.get("feats", {}).items():
            for r in rows:
                r.update(char="NECROBINDER", mp=True, asc=10, n=359999 if key == "fastest" else 9999999)
                if key == "hit":
                    r["card"] = "CARD.SOVEREIGN_BLADE"
        for r in doc.get("flawless", []):
            r.update(char="NECROBINDER", mp=True, asc=10)
        # The filters and streaks show only when the file has both keys.
        doc.setdefault("views", {})
        row = {"name": LONG_NAME, "slug": slug, "ts": 1760000000, "n": 9999999, "mp": True}
        doc["streaks"] = {kind: {"solo": [], "multi": [row]} for kind in ("a10", "dread")}
        route.fulfill(status=200, content_type="application/json", body=json.dumps(doc))

    page.route(re.compile(r"/users/_hall\.json\.gz"), hall)
    page.route(re.compile(r"/users/_index\.json\.gz"), index)
    page.route(re.compile(r"/users/_op-runs\.json\.gz"), ops)
    if month:
        page.route(re.compile(rf"/users/{re.escape(slug)}/{month}\.json\.gz"), newest)


def new_context(browser, size):
    w, h, dpr, mobile = size
    kw = dict(viewport={"width": w, "height": h}, device_scale_factor=dpr)
    if mobile:
        kw.update(is_mobile=True, has_touch=True)
    ctx = browser.new_context(**kw)
    ctx.route("**/*", lambda route: route.continue_() if urlsplit(route.request.url).hostname in
              ("127.0.0.1", "localhost", None) or route.request.url.startswith(("data:", "blob:", "about:"))
              else route.abort())
    return ctx


def open_profile(browser, base, slug, size, hash_="", empty_char=True, on_page=None):
    ctx = new_context(browser, size)
    page = ctx.new_page()
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e).splitlines()[0][:160]))
    page.set_default_timeout(30000)
    if on_page:
        on_page(page)   # before the first navigation, so errors during the load are seen
    install_fixtures(page, slug, newest_month(slug), empty_char)
    page.goto(f"{base}/u/{slug}{hash_}", wait_until="domcontentloaded")
    page.wait_for_function("window.DATA && DATA.runsData && DATA.runsData.length", timeout=60000)
    page.wait_for_timeout(800)
    return ctx, page, errors


def scan(page, section, min_text, expect=()):
    return page.evaluate(PAGE_JS, [[list(t) for t in TARGETS], {"section": section, "minText": min_text, "expect": list(expect), "icons": ICONS, "ellipsis": ELLIPSIS_OK}])


# Every relic name, not just the ones this profile's rows happen to hold: each is put into the first row's name cell
# and fails if it is wider than the cell. A phone run also tries the narrowest and the sideways phone.
RELIC_NAMES_JS = r"""
(names) => {
  const el = document.querySelector("#relics-tbody .relics-name");
  const node = el && [...el.childNodes].find(n => n.nodeType === 3 && n.nodeValue.trim());
  if (!node) return [["(no relic name to measure)", 0]];
  const old = node.nodeValue, bad = [], cell = el.closest("td");
  for (const name of names) {
    node.nodeValue = name;
    const range = document.createRange();
    range.selectNodeContents(node);
    // On a phone the name box itself reaches past the cell, into the room left of the next figures.
    const over = Math.max(el.scrollWidth - el.clientWidth, range.getBoundingClientRect().right - Math.max(cell.getBoundingClientRect().right, el.getBoundingClientRect().right));
    if (over > 1) bad.push([name, Math.round(over)]);
  }
  node.nodeValue = old;
  return bad;
}
"""
PHONE_WIDTHS = ((320, 700), (844, 390))


def relic_names(root=ROOT):
    data = json.loads((root / "relic_data.json").read_text(encoding="utf-8"))
    return sorted({v["title"] for v in data.values() if v.get("title")})


def scan_relic_names(page, size):
    w, h, _, mobile = size
    names, fails = relic_names(), []
    if not names:
        return [("relic name clipped", "relic_data.json gave no relic names to check")]
    for vw, vh in ((w, h), *(PHONE_WIDTHS if mobile else ())):
        page.set_viewport_size({"width": vw, "height": vh})
        page.wait_for_timeout(300)
        bad = page.evaluate(RELIC_NAMES_JS, names)
        if bad:
            worst = ", ".join(f"{n!r} by {px}px" for n, px in sorted(bad, key=lambda b: -b[1])[:3])
            fails.append(("relic name clipped", f"at {vw}x{vh}, {len(bad)} of {len(names)} relic names do not fit: {worst}"))
    page.set_viewport_size({"width": w, "height": h})
    return fails


def settle(page, ms=1500):
    page.wait_for_timeout(ms)
    page.evaluate("() => Promise.all([...document.images].filter(i => !i.complete).map(i => new Promise(r => { i.onload = i.onerror = r; setTimeout(r, 1500); })))")


def choose_runs(browser, base, wanted):
    """The profile to test (`wanted`, else the pinned one), and its solo and multiplayer run (by data)."""
    slug = wanted or candidate_slugs()[0]
    ctx, page, _ = open_profile(browser, base, slug, (1600, 790, 1, False))
    try:
        runs = page.evaluate(PICK_JS)
    finally:
        ctx.close()
    if not (runs["solo"] and runs["multi"]):
        sys.exit(f"check_overflow: profile {slug} lacks a solo or a linked multiplayer run")
    return slug, runs


def expand_folds(page, required=False):
    """Phones fold sections and event cards: open them, so what is inside is checked too. With `required`
    (a page that folds), returns what is wrong when a phone-width window has no Expand all button."""
    if required and page.viewport_size["width"] <= PHONE_WIDTH and not page.locator(".fold-all:visible").count():
        return "no Expand all button at phone width, so the folded content was not checked"
    button = page.locator(".fold-all[aria-expanded='false']:visible")
    if button.count():
        button.first.click()
        settle(page)


def run_size(base, slug, runs, size, pages, shots, verbose, empty_char=True):
    from playwright.sync_api import sync_playwright
    fails, passes, shot_jobs = [], [], []
    label = size_label(size)
    with sync_playwright() as p:
        browser = p.chromium.launch()
        try:
            ctx, page, errors = open_profile(browser, base, slug, size, "#overview", empty_char)
            views = [("overview", "#overview", "overview", "#page-overview", 400, None),
                     ("runs", "#detail", "detail", "#page-detail", 100, None),
                     ("solo", f"#detail/{runs['solo']}", "detail", "#page-detail", 300, ".rh-stats-wide, .rh-stats-phone"),
                     ("multi", f"#detail/{runs['multi']}", "detail", "#page-detail", 300, ".act-count"),
                     ("seeds", "#seeds", "seeds", "#page-seeds", 100, "#seeds-table tr.seed-row"),
                     ("relics", "#relics", "relics", "#page-relics", 100, ".relics-name")]
            seen_errors = 0
            for name, hash_, _, section, min_text, wait_for in views:
                if name not in pages:
                    continue
                page.evaluate("h => { location.hash = h; window.scrollTo(0, 0); }", hash_)
                if wait_for:
                    try:
                        page.wait_for_selector(wait_for, state="attached", timeout=20000)
                    except Exception:
                        fails.append((name, "blank page", f"nothing matching {wait_for} appeared"))
                settle(page)
                missing = expand_folds(page, required=name == "overview")
                if missing:
                    fails.append((name, "expected element missing", missing))
                # A long relic name without a space (a translated or modded one), whatever the data holds.
                page.evaluate("() => document.querySelectorAll('.relic-tile-name').forEach(n => { const t = [...n.childNodes].find(c => c.nodeType === 3); if (t) t.nodeValue = 'Wiederbelebungstrankflasche'; })")
                if name == "seeds":   # the longest character name, whatever the profile's seeds hold
                    page.evaluate("() => document.querySelectorAll('#seeds-table .char-label').forEach(l => { if (l.lastChild && l.lastChild.nodeType === 3) l.lastChild.nodeValue = 'Necrobinder'; })")
                for e in errors[seen_errors:][:3]:   # every page, not just the first
                    fails.append((name, "script error", e))
                seen_errors = len(errors)
                for what, detail in scan(page, section, min_text, EXPECT[name]):
                    fails.append((name, what, detail))
                if name == "relics":
                    fails.extend((name, what, detail) for what, detail in scan_relic_names(page, size))
                if not any(f[0] == name for f in fails):
                    passes.append(name)
                else:
                    shot_jobs.append(name)
                    if shots:
                        shots.mkdir(parents=True, exist_ok=True)
                        page.screenshot(path=str(shots / f"{label}-{name}.png"))
            ctx.close()
            for name, url, section in (("players", "/players", "#main-content"), ("op-runs", "/op-runs", "#main-content"),
                                       ("hall-of-fame", "/hall-of-fame", "#main-content")):
                if name not in pages:
                    continue
                ctx, page, errors = open_profile(browser, base, slug, size, "", empty_char)   # carries the fixtures; the page itself is the site's
                page.goto(f"{base}{url}", wait_until="domcontentloaded")
                page.wait_for_timeout(2500)
                settle(page, 1000)
                found = [("script error", e) for e in errors[:3]] + scan(page, section, 100, EXPECT[name])
                for what, detail in found:
                    fails.append((name, what, detail))
                if found:
                    shot_jobs.append(name)
                    if shots:
                        shots.mkdir(parents=True, exist_ok=True)
                        page.screenshot(path=str(shots / f"{label}-{name}.png"))
                else:
                    passes.append(name)
                ctx.close()
        finally:
            browser.close()
    return label, fails, passes


def main():
    ap = argparse.ArgumentParser(description="Check the site for sideways overflow and clipped text in a real browser (local only).")
    ap.add_argument("--base", help="use this already running local server (localhost / 127.0.0.1 only)")
    ap.add_argument("--profile", help="profile slug (default: the pinned profile)")
    ap.add_argument("--sizes", default=DEFAULT_SIZES, help=f"WxH[@scale][m] list (default {DEFAULT_SIZES}; m = phone)")
    ap.add_argument("--pages", help=f"comma list of {','.join(PAGES)} (default all)")
    ap.add_argument("--no-empty-char", action="store_true",
                    help="leave out the empty-character fixture (to see the layout failures on code where it blanks the pages)")
    ap.add_argument("--shots", type=Path, help="folder for a screenshot of each failing page")
    ap.add_argument("-v", "--verbose", action="store_true", help="list passing pages too")
    args = ap.parse_args()

    sizes = parse_sizes(args.sizes)
    pages = args.pages.split(",") if args.pages else PAGES
    bad = [p for p in pages if p not in PAGES]
    if bad:
        sys.exit(f"check_overflow: unknown page {bad[0]!r}; choose from {', '.join(PAGES)}")
    if args.base and urlsplit(args.base).hostname not in ("localhost", "127.0.0.1"):
        sys.exit(f"check_overflow: refusing {args.base}: only localhost / 127.0.0.1 is allowed")
    if not (ROOT / "dist" / "index.html").exists():
        print("check_overflow: no dist/ here; run python build_site.py first", file=sys.stderr)
        return 2
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        print("check_overflow: Playwright is missing (use infra/.venv/Scripts/python)", file=sys.stderr)
        return 2

    started, proc, results = time.time(), None, []
    try:
        if args.base:
            base = args.base.rstrip("/")
        else:
            proc, base = start_server()
        with sync_playwright() as p:
            browser = p.chromium.launch()
            try:
                slug, runs = choose_runs(browser, base, args.profile)
            finally:
                browser.close()
        print(f"check_overflow: profile {slug}, solo run {runs['solo']}, multiplayer run {runs['multi']}", file=sys.stderr)
        jobs = [(size, pages) for size in sizes]
        if args.sizes == DEFAULT_SIZES:
            jobs += [(size, [name]) for name, extra in EXTRA_SIZES.items() if name in pages for size in parse_sizes(extra)]
        for size, wanted in jobs:
            results.append(run_size(base, slug, runs, size, wanted, args.shots, args.verbose, not args.no_empty_char))
    except Exception as exc:   # no verdict: not a pass
        print(f"check_overflow: could not finish ({type(exc).__name__}): {str(exc).splitlines()[0][:300]}", file=sys.stderr)
        return 2
    finally:
        stop_server(proc)

    failed = 0
    for label, fails, passes in results:
        for name, what, detail in fails:
            failed += 1
            print(f"FAIL {label} {name} {what}: {detail}")
        if args.verbose:
            for name in passes:
                print(f"pass {label} {name}")
    print(f"check_overflow: {len(results)} sizes, {failed} failed ({time.time() - started:.0f} s)")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
