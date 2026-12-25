"""
tools/audit_ui.py -- a repeatable audit of the built site: which UI pieces are built more than one way, and what
phones lack, hide or handle badly. It changes nothing; it reads a local preview and writes output/ui-audit/.

    python build_site.py
    python tools/audit_ui.py                       # every page at desktop, phone portrait and phone landscape
    python tools/audit_ui.py --pages cards,seeds   # a subset (the report then covers only those)
    python tools/audit_ui.py --report-only         # rebuild REPORT.md from inventory.json (and visual_notes.md)

Pages are tools/ui_checks.PAGES, plus "partners-team" (the Partners tab with one partner picked). Desktop is
Chromium 1920x1080; phones are WebKit with Playwright's "iPhone 16" presets. Needs Playwright with both
browsers and local profiles (local_data/users here or in the main checkout, or $SMS_LOCAL_USERS).

Writes  shots/<page>-<device>.png   full page, collapsed sections opened
        variants/*.png              one example of each style variant
        inventory.json              stable ordering: two runs on the same build and data give the same file
        REPORT.md                   the short version (visual_notes.md, if present, is added to it)

The clock is fixed to a day after the profile's newest run, Math.random is seeded, motion is off and every
request outside the local server is blocked, so that the output does not depend on when it is run.
"""
import argparse
import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import time
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from preview_server import ROOT, art_fallback_args, start_server, stop_server   # noqa: E402,F401
import ui_checks                                                                # noqa: E402
from check_overflow import PICK_JS                                              # noqa: E402

OUT = ROOT / "output" / "ui-audit"
DEVICES = ("desktop", "phone", "phone-landscape")
PRESETS = {"phone": "iPhone 16", "phone-landscape": "iPhone 16 landscape"}
PAGES = tuple(ui_checks.PAGES[:5]) + ("partners-team",) + tuple(ui_checks.PAGES[5:])
MIN_TAP, MIN_TEXT = 44, 14
CHUNKS = 3
KINDS = ("table", "panel", "heading", "button", "filter", "popup", "stat", "chip")

# Runs before the page's own scripts.
INIT_JS = r"""
(() => {
  let s = 1234567;
  Math.random = () => (s = (s * 48271) % 2147483647) / 2147483647;
  const add = EventTarget.prototype.addEventListener;
  EventTarget.prototype.addEventListener = function (type, fn, opts) {
    if (/^(mouseenter|mouseover|pointerenter|pointerover)$/.test(type) && this instanceof Element && this !== document.body && this !== document.documentElement)
      this.setAttribute("data-au-hover", "");
    return add.call(this, type, fn, opts);
  };
  add.call(document, "DOMContentLoaded", () => {
    const st = document.createElement("style");
    st.textContent = "*,*::before,*::after{transition:none!important;animation:none!important;caret-color:transparent!important;scroll-behavior:auto!important}";
    document.head.appendChild(st);
    if (window.Chart) Chart.defaults.animation = false;
  });
})();
"""

# Helpers shared by every scan: walk the DOM including shadow roots, and say whether an element can be seen.
LIB_JS = r"""
window.__au = (() => {
  const all = (root = document.body, out = []) => {
    for (const e of root.querySelectorAll("*")) { out.push(e); if (e.shadowRoot) all(e.shadowRoot, out); }
    return out;
  };
  const up = e => e.parentElement || (e.getRootNode && e.getRootNode().host) || null;
  // "" when the element can be seen, else why not. A box beyond the edge of a sideways scroller can be reached.
  const hiddenWhy = el => {
    const r = el.getBoundingClientRect();
    for (let p = el; p; p = up(p)) {
      const c = getComputedStyle(p);
      if (c.display === "none") return "display:none";
      if (p === el && c.visibility === "hidden") return "visibility:hidden";
      if (+c.opacity === 0) return "opacity:0";
    }
    if (r.width < 2 || r.height < 2) return "zero size";
    let scroller = false;
    for (let p = up(el); p && p !== document.body && p !== document.documentElement; p = up(p)) {
      const c = getComputedStyle(p), b = p.getBoundingClientRect();
      if (/auto|scroll/.test(c.overflowX + c.overflowY)) { scroller = true; continue; }
      if (!scroller && /hidden|clip/.test(c.overflowX) && (r.left >= b.right - 1 || r.right <= b.left + 1)) return "clipped";
      if (!scroller && /hidden|clip/.test(c.overflowY) && (r.top >= b.bottom - 1 || r.bottom <= b.top + 1)) return "clipped";
    }
    if (!scroller && (r.right <= 1 || r.left >= document.documentElement.clientWidth - 1 || r.bottom + scrollY <= 0)) return "off-screen";
    return "";
  };
  const vis = el => !hiddenWhy(el);
  const cls = e => (typeof e.className === "string" ? e.className : (e.getAttribute("class") || "")).trim().split(/\s+/).filter(Boolean)
    .filter(c => !/^(active|is-active|expanded|open|selected|on|filters-active|tip-live|scrolling|dragging)$/.test(c)).sort();
  const name = e => e.tagName.toLowerCase() + cls(e).slice(0, 3).map(c => "." + c).join("");
  const norm = t => (t || "").replace(/[▾▴▸▶▼▲↕+−]/g, " ").replace(/\s+/g, " ").trim();
  return { all, up, vis, hiddenWhy, cls, name, norm };
})();
"""

SCAN_JS = r"""
(popupOnly) => {
  const { all, up, vis, cls, name, norm } = window.__au;
  const px = v => Math.round(parseFloat(v) || 0);
  const pad = c => [c.paddingTop, c.paddingRight, c.paddingBottom, c.paddingLeft].map(px).join(" ");
  const col = v => v.replace(/\s/g, "").replace("rgba(0,0,0,0)", "none");
  const bg = c => c.backgroundImage !== "none" ? "gradient/image" : col(c.backgroundColor);
  const border = c => ["Top", "Right", "Bottom", "Left"].map(s => c["border" + s + "Style"] === "none" ? 0 : px(c["border" + s + "Width"])).join(" ");
  // [shape, colour]: variants are told apart by both, and counted a second time by shape alone.
  const style = c => [`font ${px(c.fontSize)}/${c.fontWeight}${c.textTransform !== "none" ? " " + c.textTransform : ""}; pad ${pad(c)}; radius ${px(c.borderTopLeftRadius)}; border ${border(c)}`,
                      `bg ${bg(c)}; border-colour ${border(c) === "0 0 0 0" ? "-" : col(c.borderTopColor)}; text ${col(c.color)}`];
  const tableStyle = t => {
    const th = t.querySelector("thead th, th"), td = t.querySelector("tbody td, td");
    const sortable = !!t.querySelector("th[data-sort], th[aria-sort], th[class*=sort], th button");
    const h = th ? style(getComputedStyle(th)) : ["no header", ""], d = td ? style(getComputedStyle(td)) : ["no cells", ""];
    const border = th ? px(getComputedStyle(th).borderBottomWidth) : 0;
    return [`header: ${h[0]}, rule ${border} | cell: ${d[0]} | ${sortable ? "sortable" : "not sortable"}`, `header: ${h[1]} | cell: ${d[1]}`];
  };
  const kindsOf = (e, c, r) => {
    const out = [], k = cls(e).join(" "), tag = e.tagName, role = e.getAttribute("role");
    if (tag === "TABLE") out.push("table");
    const control = tag === "BUTTON" || role === "button" || role === "tab" || /(^| )(toggle-btn|btn)( |$)/.test(k) || (tag === "INPUT" && /button|submit/.test(e.type));
    if (control) out.push("button");
    const chip = /(^|[ -])(chip|tag|pill|badge)( |$)|(^| )(card-tile|relic-tile|card-tile-face)( |$)/.test(k);
    if (chip && !control) out.push("chip");
    if (/^H[1-6]$/.test(tag) || /(^|[ -])(group-head|section-title|panel-label|pop-title|cap)( |$)/.test(k)) out.push("heading");
    if (tag === "SELECT" || (tag === "INPUT" && /search|text|date/.test(e.type)) || role === "tablist" || role === "group"
        || /(^|[ -])(filter|filters|filter-group|filter-bar|filter-row|tabs|toggle-group|party-toggle|seg|segmented)( |$)/.test(k)) out.push("filter");
    if (!chip && !control && /(^|[ -])(stat|tile|fig|metric)( |$)/.test(k)) out.push("stat");
    const boxed = border(c).split(" ").every(v => +v > 0) || (bg(c) !== "none" && px(c.borderTopLeftRadius) > 0);
    if (boxed && !control && !chip && !/^(TABLE|INPUT|SELECT|IMG|CANVAS|TEXTAREA)$/.test(tag) && r.width >= 180 && r.height >= 60) out.push("panel");
    return out;
  };
  const found = [];
  let id = +(document.body.dataset.auNext || 0);
  const list = popupOnly ? [...document.querySelectorAll("[data-au-popup]")] : all();
  for (const e of list) {
    if (!vis(e)) continue;
    const c = getComputedStyle(e), r = e.getBoundingClientRect();
    const kinds = popupOnly ? ["popup"] : kindsOf(e, c, r);
    if (!kinds.length) continue;
    if (!e.dataset.au) e.dataset.au = ++id;
    for (const kind of kinds) {
      let [shape, colour] = kind === "table" ? tableStyle(e) : style(c);
      if (kind === "chip" && /card-tile|relic-tile/.test(cls(e).join(" "))) colour = "coloured by card or relic type";
      let box = { x: r.left + scrollX, y: r.top + scrollY, w: r.width, h: r.height };
      found.push({ kind, shape, colour, el: name(e) + (e.id && kind === "table" ? "#" + e.id : ""), au: e.dataset.au, box });
    }
  }
  document.body.dataset.auNext = id;
  return found;
}
"""

# What a player can read or use: headings, column headers, stat labels and controls, seen or not.
PARITY_JS = r"""
() => {
  const { all, up, hiddenWhy, cls, name, norm } = window.__au;
  const out = [];
  for (const e of all()) {
    const k = cls(e).join(" "), tag = e.tagName;
    let kind = null;
    if (/^H[1-6]$/.test(tag) || /(^| )group-head( |$)/.test(k)) kind = "heading";
    else if (tag === "TH" && e.closest("thead, tr:first-child")) kind = "column";
    else if (/(^|[ -])(label|lbl)( |$)/.test(k) && tag !== "LABEL") kind = "stat label";
    else if (/^(BUTTON|SELECT|SUMMARY|INPUT)$/.test(tag) || (tag === "A" && e.hasAttribute("href")) || /^(button|tab)$/.test(e.getAttribute("role") || "")) kind = "control";
    if (!kind) continue;
    let text = norm(tag === "SELECT" || tag === "INPUT" ? (e.getAttribute("aria-label") || e.placeholder || e.id) : e.textContent)
      || norm(e.getAttribute("aria-label") || e.getAttribute("title") || "");
    if (!text || text.length > 60) continue;
    let why = hiddenWhy(e);
    // A menu that opens on a tap is reachable, not missing.
    if (why && e.closest(".site-more-menu, #shared-build-panel")) why = "";
    if (why && tag === "INPUT" && e.closest("label") && !hiddenWhy(e.closest("label"))) why = "";
    const table = kind === "column" ? e.closest("table") : null;
    const where = table ? (table.id || cls(table).join(".") || "table") : "";
    out.push({ kind, text: (where ? where + ": " : "") + text, why, el: name(e) });
  }
  return out;
}
"""

METRICS_JS = r"""
([minTap, minText]) => {
  const { all, up, vis, cls, name, norm } = window.__au;
  const de = document.documentElement, vw = de.clientWidth, vh = innerHeight;
  const tap = {}, small = {}, scrollers = [], bars = [];
  let chars = 0, smallChars = 0;
  for (const e of all()) {
    if (!vis(e)) continue;
    const c = getComputedStyle(e), r = e.getBoundingClientRect();
    const own = [...e.childNodes].filter(n => n.nodeType === 3).map(n => n.nodeValue.trim()).join("");
    if (own && !e.closest("svg, option")) {
      chars += own.length;
      const f = parseFloat(c.fontSize);
      if (f < minText) {
        smallChars += own.length;
        const s = small[name(e)] || (small[name(e)] = { el: name(e), count: 0, px: f, example: own.slice(0, 40) });
        s.count++; s.px = Math.min(s.px, Math.round(f * 10) / 10);
      }
    }
    if (e.matches("a[href], button, input:not([type=hidden]), select, summary, [role=button], [role=tab], [tabindex='0'], th[data-sort]")) {
      const t = e.matches("input") && e.closest("label") ? e.closest("label") : e, b = t.getBoundingClientRect();
      const inline = e.tagName === "A" && c.display === "inline" && e.closest("p, li");   // links in running text are exempt
      if (!inline && Math.min(b.width, b.height) < minTap - 0.5) {
        const s = tap[name(e)] || (tap[name(e)] = { el: name(e), count: 0, w: 9999, h: 9999, example: norm(e.textContent || e.getAttribute("aria-label")).slice(0, 40) });
        s.count++; if (Math.min(b.width, b.height) < Math.min(s.w, s.h)) { s.w = Math.round(b.width); s.h = Math.round(b.height); }
      }
    }
    if (/auto|scroll/.test(c.overflowX) && e.scrollWidth > e.clientWidth + 1 && e.clientWidth > 0) {
      const ths = [...e.querySelectorAll("thead th, tr:first-child th")].filter(t => t.getBoundingClientRect().right > r.right + 1).map(t => norm(t.textContent) || "(no text)");
      scrollers.push({ el: name(e) + (e.querySelector("table[id]") ? "#" + e.querySelector("table[id]").id : ""), shown: e.clientWidth, content: e.scrollWidth, columnsOff: ths });
    }
    if (/fixed|sticky/.test(c.position) && r.width > vw * 0.5 && r.height > 8 && r.height < vh * 0.9) bars.push(e);
  }
  // What the pinned bars cover once the page is scrolled to its middle.
  const y = Math.max(0, (de.scrollHeight - vh) / 2);
  scrollTo(0, y);
  const spans = [], pinned = [];
  for (const e of bars) {
    const r = e.getBoundingClientRect(), pos = getComputedStyle(e).position;
    const stuck = pos === "fixed" || r.top < 120 || r.bottom > vh - 120;
    const a = Math.max(0, r.top), b = Math.min(vh, r.bottom);
    if (stuck && b > a && vis(e) && !e.closest("thead")) { spans.push([a, b]); pinned.push({ el: name(e), position: pos, height: Math.round(r.height) }); }
  }
  spans.sort((p, q) => p[0] - q[0]);
  let covered = 0, end = 0;
  for (const [a, b] of spans) { covered += Math.max(0, b - Math.max(a, end)); end = Math.max(end, b); }
  scrollTo(0, 0);
  const sorted = o => Object.values(o).sort((a, b) => b.count - a.count || a.el.localeCompare(b.el));
  return {
    viewport: [vw, vh], sidewaysScroll: Math.max(0, de.scrollWidth - vw),
    tapUnder: sorted(tap), smallText: sorted(small), smallTextShare: chars ? Math.round(100 * smallChars / chars) : 0,
    scrollers: scrollers.sort((a, b) => a.el.localeCompare(b.el) || a.content - b.content),
    pinned: pinned.sort((a, b) => a.el.localeCompare(b.el)), pinnedShare: Math.round(100 * covered / vh),
  };
}
"""

# Things that answer to hover: title attributes, data-tip, hover listeners, and CSS that reveals on :hover.
TRIGGERS_JS = r"""
() => {
  const { all, vis, cls, name, norm } = window.__au;
  const reveal = [];
  const walk = rules => { for (const r of rules) {
    if (r.media && /hover:\s*hover/.test(r.media.mediaText)) continue;
    if (r.cssRules && !r.selectorText) { walk(r.cssRules); continue; }
    for (const sel of (r.selectorText || "").split(",")) {
      const m = sel.match(/^(.*?):hover[^ >+~]*[ >+~]+(.+)$/);
      if (m && /(display|visibility|opacity)/.test(r.style.cssText) && !/display:\s*none|visibility:\s*hidden|opacity:\s*0(;|$)/.test(r.style.cssText)) reveal.push(m[1].trim());
    }
  } };
  for (const s of document.styleSheets) { try { walk(s.cssRules); } catch (e) {} }
  const groups = {};
  for (const e of all()) {
    let source = null, text = "";
    if (e.hasAttribute("data-tip")) { source = "data-tip"; text = e.getAttribute("data-tip"); }
    else if (e.hasAttribute("title") && e.getAttribute("title")) { source = "title"; text = e.getAttribute("title"); }
    else if (e.hasAttribute("data-encounter-tip") || e.matches(".card-tile, .relic-tile")) source = "item tip";
    else if (e.hasAttribute("data-au-hover")) source = "hover listener";
    else if (reveal.some(s => { try { return e.matches(s); } catch (x) { return false; } })) source = "css :hover";
    if (!source || !vis(e)) continue;
    const key = source + " " + name(e);
    const g = groups[key] || (groups[key] = { key, source, el: name(e), count: 0, redundant: true });
    g.count++;
    const shown = norm(e.textContent).toLowerCase(), t = norm(text.replace(/<[^>]*>/g, " ")).toLowerCase();
    if (!(t && shown.includes(t))) g.redundant = false;
    if (g.count === 1) { if (!e.dataset.au) e.dataset.au = "t" + Object.keys(groups).length; g.au = e.dataset.au; g.want = (text || "").replace(/<[^>]*>/g, " ").trim().slice(0, 40); g.example = norm(text.replace(/<[^>]*>/g, " ") || e.textContent).slice(0, 60); }
  }
  return Object.values(groups).sort((a, b) => a.key.localeCompare(b.key));
}
"""

POINT_JS = r"""
(au) => {
  const { up, vis, name } = window.__au;
  const e = document.querySelector(`[data-au="${au}"]`);
  if (!e || !vis(e)) return { gone: true };
  e.scrollIntoView({ block: "center", inline: "center" });
  const r = e.getClientRects()[0] || e.getBoundingClientRect();
  const x = Math.min(Math.max(r.left + r.width / 2, 1), innerWidth - 2), y = Math.min(Math.max(r.top + r.height / 2, 1), innerHeight - 2);
  const hit = document.elementFromPoint(x, y);
  let inside = false;
  for (let p = hit; p; p = up(p)) if (p === e) inside = true;
  return inside || (hit && e.shadowRoot) ? { x, y } : { covered: hit ? name(hit) : "nothing" };
}
"""

# Mark the floating boxes showing now; afterwards, any other floating box (or a changed one) is what opened.
BEFORE_JS = r"""
() => {
  const { all, vis } = window.__au;
  window.__auBefore = new Map();
  window.__auExpanded = all().filter(e => e.getAttribute("aria-expanded") === "true").length;
  for (const e of all()) {
    e.removeAttribute("data-au-popup");
    if (/absolute|fixed/.test(getComputedStyle(e).position) && vis(e)) window.__auBefore.set(e, e.textContent);
  }
}
"""
AFTER_JS = r"""
(want) => {
  const { all, up, vis } = window.__au;
  const fresh = all().filter(e => /absolute|fixed/.test(getComputedStyle(e).position) && vis(e)
    && window.__auBefore.get(e) !== e.textContent && e.getBoundingClientRect().width > 40 && e.getBoundingClientRect().height > 15);
  for (const e of all()) e.removeAttribute("data-au-popup");
  const top = fresh.filter(e => { for (let p = up(e); p; p = up(p)) if (fresh.includes(p)) return false; return true; })
    .sort((a, b) => b.getBoundingClientRect().width * b.getBoundingClientRect().height - a.getBoundingClientRect().width * a.getBoundingClientRect().height);
  if (top[0]) top[0].setAttribute("data-au-popup", "");
  const opened = !!top[0] || all().filter(e => e.getAttribute("aria-expanded") === "true").length > window.__auExpanded;
  if (!opened) return "nothing";
  const flat = t => (t || "").replace(/<[^>]*>/g, "").replace(/\s+/g, "").toLowerCase();
  if (!want) return "opens";
  return fresh.some(e => flat(e.textContent).includes(flat(want).slice(0, 12))) ? "opens" : "opens something else";
}
"""

EXPAND_JS = r"""
() => {
  const { all, vis, norm } = window.__au;
  let n = 0;
  for (const e of all()) {
    if (e.tagName === "DETAILS" && !e.open) { e.removeAttribute("name"); e.open = true; n++; }
    else if (e.getAttribute("aria-expanded") === "false" && !e.matches(".site-more-btn, [aria-haspopup], .pb-pop-trigger, #launcher") && vis(e) && !e.dataset.auExp) { e.dataset.auExp = 1; e.click(); n++; }
  }
  // Seeds shows the picked run's deck beside the table on a wide window; a narrow one opens it under the tapped row.
  const row = document.querySelector("#seeds-tbody tr.seed-row");
  const pane = document.getElementById("seeds-preview");
  if (row && vis(row) && !(pane && vis(pane)) && !row.dataset.auExp) { row.dataset.auExp = 1; row.querySelector("td:nth-child(2)").click(); n++; }
  return n;
}
"""


def parity(page):
    calm(page)
    return page.evaluate(PARITY_JS)


def settle(page, limit=25.0):
    """Wait until the page stops changing (progressive tables, lazy art, late renders)."""
    last, same, end = None, 0, time.time() + limit
    while time.time() < end and same < 4:
        page.wait_for_timeout(300)
        now = page.evaluate("() => [document.querySelectorAll('*').length, document.documentElement.scrollHeight,"
                            " [...document.images].filter(i => !i.complete && i.loading !== 'lazy').length]")
        same, last = (same + 1 if now == last and not now[2] else 0), now


def open_page(context, base, name, slug, runs, partner):
    page = context.new_page()
    page.set_default_timeout(30000)
    page.clock.set_fixed_time(runs["now"])
    profile = {"overview": "#overview", "runs": "#detail", "solo-run": f"#detail/{runs['solo']}",
               "multi-run": f"#detail/{runs['multi']}", "partners": "#partners", "partners-team": f"#partners/{partner}",
               "cards": "#cards", "relics": "#relics", "events": "#events", "seeds": "#seeds"}
    if name in profile:
        page.goto(f"{base}/u/{slug}{profile[name]}", wait_until="load")
        page.wait_for_function("window.DATA && DATA.runsData && DATA.runsData.length", timeout=60000)
    else:
        page.goto(base + ("/" if name == "home" else f"/{name}"), wait_until="load")
    page.evaluate("() => document.fonts.ready.then(() => 1)")
    page.evaluate(LIB_JS)
    settle(page)
    return page


def new_context(playwright, browser, device):
    if device == "desktop":
        kw = {"viewport": {"width": 1920, "height": 1080}}
    else:
        kw = {k: v for k, v in playwright.devices[PRESETS[device]].items() if k != "default_browser_type"}
    ctx = browser.new_context(reduced_motion="reduce", locale="en-US", timezone_id="America/New_York", **kw)
    ctx.add_init_script(INIT_JS)
    ctx.route(re.compile(r"^https?://(?!127\.0\.0\.1|localhost)"), lambda route: route.abort())
    return ctx


def vid(item):
    return hashlib.sha1(f"{item['kind']}|{item['shape']}|{item['colour']}".encode()).hexdigest()[:8]


def crop(page, box, path):
    if path.exists():
        return
    size = page.evaluate("() => [document.documentElement.clientWidth, document.documentElement.scrollHeight]")
    x, y = max(0, box["x"] - 4), max(0, box["y"] - 4)
    w, h = min(box["w"] + 8, size[0] - x, 1200), min(box["h"] + 8, size[1] - y, 420)
    if w < 4 or h < 4:
        return
    try:
        page.screenshot(path=str(path), full_page=True, clip={"x": x, "y": y, "width": w, "height": h}, scale="css")
    except Exception:
        pass   # an example picture is optional; the report says when a variant has none


# The site fades its floating Feedback button while the page scrolls, and any later scroll brings the fade back, so
# whether it showed depended on timing. It returns once scrolling stops, so it is reachable: cancel the fade with a
# style inside its shadow root (out of reach of the motion-off style). cls() leaves the class out of names.
CALM_JS = r"""
() => {
  for (const e of window.__au.all()) {
    if (e.shadowRoot && !e.shadowRoot.querySelector("[data-au-still]")) {
      const s = document.createElement("style");
      s.dataset.auStill = "";
      s.textContent = "*{transition:none!important;animation:none!important}.scrolling{opacity:1!important;pointer-events:auto!important}";
      e.shadowRoot.appendChild(s);
    }
  }
}
"""


def calm(page):
    page.evaluate(CALM_JS)
    page.wait_for_timeout(100)


def inventory(page, device, variants, counts, popup_only=False):
    """Scan the page in its current state; keep the highest count of each (variant, element name) seen."""
    calm(page)
    now = defaultdict(int)
    for item in page.evaluate(SCAN_JS, popup_only):
        key = (item["kind"], vid(item))
        now[key, item["el"]] += 1
        if key not in variants:
            variants[key] = {"shape": item["shape"], "colour": item["colour"]}
            crop(page, item["box"], OUT / "variants" / f"{item['kind']}-{key[1]}-{device}.png")
    for k, n in now.items():
        counts[k] = max(counts.get(k, 0), n)


def screenshot(page, path):
    try:
        page.screenshot(path=str(path), full_page=True)
        return "device"
    except Exception:
        pass
    try:   # too tall for the engine at the device's pixel ratio
        page.screenshot(path=str(path), full_page=True, scale="css")
        return "css"
    except Exception:
        pass
    try:   # still too tall: take it in slices and join them
        from PIL import Image
        width, height = page.evaluate("() => [document.documentElement.clientWidth, document.documentElement.scrollHeight]")
        sheet = Image.new("RGB", (width, height))
        for y in range(0, height, 8000):
            part = page.screenshot(full_page=True, scale="css", clip={"x": 0, "y": y, "width": width, "height": min(8000, height - y)})
            sheet.paste(Image.open(io.BytesIO(part)), (0, y))
        sheet.save(path)
        return "css, joined"
    except Exception as exc:
        return f"failed ({type(exc).__name__})"


def hover_probe(page, device, reopen, variants, counts):
    """Hover (desktop) or tap (phone) one of each kind of hover trigger and record what opens. A native title
    tooltip is drawn by the desktop browser, so it is not tried there."""
    out = []
    triggers = page.evaluate(TRIGGERS_JS)
    for g in triggers:
        g.pop("au", None)
        g["want"] = g.get("want", "")
    for n, g in enumerate(triggers):
        out.append(g)
        if device == "desktop" and g["source"] == "title":
            g["result"] = "native tooltip"
            continue
        try:
            for attempt in (1, 2):
                au = next((t.get("au") for t in page.evaluate(TRIGGERS_JS) if t["key"] == g["key"]), None)
                point = page.evaluate(POINT_JS, au) if au is not None else {"gone": True}
                if "x" in point or attempt == 2:
                    break
                page.close()   # an earlier tap may have changed or covered the page: start it afresh
                page = reopen()
            if "x" not in point:
                g["result"] = "not on the page" if point.get("gone") else f"covered by {point['covered']}"
                continue
            page.wait_for_timeout(150)
            page.evaluate(BEFORE_JS)
            url = page.url
            if device == "desktop":
                # the site shuts hover boxes after a scroll until the mouse moves again, so move twice
                page.mouse.move(point["x"] - 2, point["y"])
                page.wait_for_timeout(100)
                page.mouse.move(point["x"], point["y"])
            else:
                page.touchscreen.tap(point["x"], point["y"])
            page.wait_for_timeout(450)
            want = g["want"] if g["source"] in ("title", "data-tip") else ""
            for _ in range(6):   # a box that waits for its art gets up to 1.5 s more before the verdict
                if page.url != url or page.evaluate(AFTER_JS, want) == "opens":
                    break
                page.wait_for_timeout(250)
            if page.url != url:
                g["result"] = "navigates"
                page.close()
                page = reopen()
                continue
            g["result"] = page.evaluate(AFTER_JS, want)
            if g["result"] != "nothing":
                inventory(page, device, variants, counts, popup_only=True)
            page.keyboard.press("Escape")
            page.mouse.move(1, 1)
            page.evaluate("() => { document.body.dispatchEvent(new PointerEvent('pointerdown', {bubbles: true, pointerType: 'touch'})); }")
            page.wait_for_timeout(250)
        except Exception as exc:
            g["result"] = f"could not try ({type(exc).__name__})"
    for g in out:
        g.pop("want")
    return out, page


def run_device(device, base, slug, pages, runs, partner):
    from playwright.sync_api import sync_playwright
    data = {"pages": {}}
    variants = {}
    with sync_playwright() as p:
        browser = (p.chromium if device == "desktop" else p.webkit).launch()
        for name in pages:
            started = time.time()
            context = new_context(p, browser, device)
            try:
                def expand(page):
                    for _ in range(3):
                        if not page.evaluate(EXPAND_JS):
                            break
                        settle(page)
                    return page

                load = lambda: open_page(context, base, name, slug, runs, partner)
                page = load()
                rec = {}
                height = lambda: round(page.evaluate("() => document.documentElement.scrollHeight / innerHeight"), 1)
                rec["screensDefault"] = height()
                rec["visibleByDefault"] = sorted({f"{i['kind']}|{i['text']}" for i in parity(page) if not i["why"]})
                expand(page)
                rec["screensExpanded"] = height()
                rec["shot"] = screenshot(page, OUT / "shots" / f"{name}-{device}.png")
                calm(page)
                rec["metrics"] = page.evaluate(METRICS_JS, [MIN_TAP, MIN_TEXT])
                counts, items = {}, parity(page)
                inventory(page, device, variants, counts)
                tabs = page.locator(".deck-view-tabs button, #detail-party-toggle button, [role=tablist] [role=tab]")
                for i in range(min(tabs.count(), 8)):
                    try:
                        tabs.nth(i).click(timeout=2000)
                    except Exception:
                        continue
                    settle(page, 8)
                    items += parity(page)
                    inventory(page, device, variants, counts)
                page.close()
                page = expand(load())
                rec["hover"], page = hover_probe(page, device, lambda: expand(load()), variants, counts)
                best = {}
                for i in items:   # seen in any tab state is seen
                    k = (i["kind"], i["text"])
                    if k not in best or (best[k]["why"] and not i["why"]):
                        best[k] = i
                rec["items"] = [best[k] for k in sorted(best)]
                rec["components"] = sorted(
                    ({"kind": kind, "variant": v, "el": el, "count": n} for ((kind, v), el), n in counts.items()),
                    key=lambda c: (c["kind"], c["variant"], c["el"]))
            except Exception as exc:
                rec = {"error": f"{type(exc).__name__}: {str(exc).splitlines()[0][:200]}".replace(base, "<local>")}
            finally:
                context.close()
            data["pages"][name] = rec
            print(f"audit_ui: {device} {name} {time.time() - started:.0f} s {rec.get('error', '')}", file=sys.stderr, flush=True)
        browser.close()
    data["variants"] = {f"{k}|{v}": s for (k, v), s in variants.items()}
    return data


# ---------------------------------------------------------------------------
# Static pass: each separate piece of code that builds a kind of component
# ---------------------------------------------------------------------------

STATIC = {
    "table": r"<table\b|createElement\([\"']table[\"']\)",
    "sortable header": r"data-sort=|aria-sort|detail-run-sort\$|detail-run-sort\b.*data-col|setAttribute\([\"']data-sort",
    "tooltip or popup": r"className\s*=\s*[\"'`][^\"'`]*(tooltip|tip-pop|-pop\b|overlay|lightbox|expand-overlay)|role=[\"']dialog|createElement\([\"']dialog[\"']\)|class=\"[a-z-]*(node-tooltip|card-tooltip|relic-tooltip|potion-tooltip)\b|function (bind\w*Tips?|show\w*Tooltip|attach\w*Pop)\b",
    "native title tooltip": r"\stitle=\"(?!\$\{TEXT)|\.title\s*=(?!=)",
    "filter or segmented bar": r"class=\"[^\"]*\b(filter-bar|filter-group|party-toggle|opb-tabs|events-filter|tag-filter-group|toggle-group)\b|function segmented\b|segmented\(|role=\"(tablist|group)\"",
    "panel": r"class=\\?\"[^\"]*\b(chart-box|fav-panel|multiple-panel|chart-expand-panel|seed-detail-panel|keep-act|synergy-archetype)\b",
    "section heading": r"<h[1-4]\b|createElement\([\"']h[1-4][\"']\)",
    "stat tile": r"class=\"[a-z -]*\b(rs-tile|opb-tile|run-headline-stat|relic-tile|partners-fig|asc-card|stat-card|run-stat-group|keep-meter|pb-card)\b",
    "card or relic chip": r"class=\"(card-tile|relic-tile|strength-chip|seeds-chip|tips-chip)\b",
}


def static_pass():
    files = sorted([*(ROOT / "js").glob("*.js"), *(ROOT / "site").glob("*.js"), *(ROOT / "site" / "pages").glob("*.html"),
                    ROOT / "run.py", ROOT / "build_site.py"])
    fn = re.compile(r"^\s*(?:export\s+)?(?:async\s+)?(?:function\s+(\w+)|def\s+(\w+)|(?:const|let)\s+(\w+)\s*=\s*(?:async\s*)?(?:\([^)]*\)|\w+)\s*=>)")
    out = {kind: {} for kind in STATIC}
    for path in files:
        rel, scope = path.relative_to(ROOT).as_posix(), "(top level)"
        for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            m = fn.match(line)
            if m and len(line) - len(line.lstrip()) <= 2:
                scope = next(g for g in m.groups() if g)
            elif path.suffix in (".js", ".py") and line.startswith(("}", "})")):
                scope = "(top level)"
            if line.lstrip().startswith(("//", "*", "#")):
                continue
            for kind, rx in STATIC.items():
                if re.search(rx, line):
                    where = scope if scope != "(top level)" else f"markup line {n}" if path.name in ("run.py",) else scope
                    out[kind].setdefault(f"{rel} {where}", []).append(n)
    return {kind: [{"where": w, "lines": [f"{w.split(' ')[0]}:{n}" for n in lines]} for w, lines in sorted(v.items())]
            for kind, v in out.items()}


# ---------------------------------------------------------------------------
# Merge and report
# ---------------------------------------------------------------------------

def merge(parts, meta):
    inv = {"meta": meta, "static": static_pass(), "pages": {}, "variants": {}, "parity": {}}
    styles = {}
    for device in DEVICES:
        styles.update(parts[device]["variants"])
    for name in meta["pages"]:
        inv["pages"][name] = {d: parts[d]["pages"][name] for d in DEVICES}
    agg = defaultdict(lambda: {"count": defaultdict(int), "pages": set(), "els": set()})
    for name, per in inv["pages"].items():
        for device, rec in per.items():
            for c in rec.get("components", []):
                a = agg[c["kind"], c["variant"]]
                a["count"][device] += c["count"]
                a["pages"].add(name)
                a["els"].add(c["el"])
    for kind in KINDS:
        rows = []
        for (k, v), a in agg.items():
            if k != kind:
                continue
            shot = next((f"variants/{kind}-{v}-{d}.png" for d in DEVICES if (OUT / "variants" / f"{kind}-{v}-{d}.png").exists()), None)
            rows.append({"variant": v, **styles[f"{kind}|{v}"], "classes": sorted(a["els"]), "pages": sorted(a["pages"]),
                         "count": {d: a["count"].get(d, 0) for d in DEVICES}, "example": shot})
        inv["variants"][kind] = sorted(rows, key=lambda r: (-r["count"]["desktop"], -r["count"]["phone"], r["variant"]))
    for name, per in inv["pages"].items():
        desk = {(i["kind"], i["text"]): i for i in per["desktop"].get("items", []) if not i["why"]}
        for device in DEVICES[1:]:
            phone = {(i["kind"], i["text"]): i for i in per[device].get("items", [])}
            default = set(per[device].get("visibleByDefault", []))
            missing, behind = [], []
            for key, item in sorted(desk.items()):
                got = phone.get(key)
                if "error" in per[device]:
                    break
                if got is None or got["why"]:
                    missing.append({"kind": key[0], "text": key[1], "why": got["why"] if got else "not in the page", "desktopElement": item["el"]})
                elif default and f"{key[0]}|{key[1]}" not in default and f"{key[0]}|{key[1]}" in set(per["desktop"].get("visibleByDefault", [])):
                    behind.append({"kind": key[0], "text": key[1]})
            inv["parity"].setdefault(name, {})[device] = {"missing": missing, "behindATap": behind}
    for per in inv["pages"].values():
        for rec in per.values():
            rec.pop("visibleByDefault", None)
    return inv


def cell(values, limit=4):
    values = list(values)
    return ", ".join(values[:limit]) + (f" +{len(values) - limit}" if len(values) > limit else "")


def report(inv):
    pages, L = inv["meta"]["pages"], []
    recs = {d: {n: inv["pages"][n][d] for n in pages if "error" not in inv["pages"][n][d]} for d in DEVICES}
    errors = [f"{d} {n}: {inv['pages'][n][d]['error']}" for n in pages for d in DEVICES if "error" in inv["pages"][n][d]]
    L += ["# UI audit", "", f"Profile `{inv['meta']['profile']}`, {len(pages)} pages x {len(DEVICES)} devices "
          "(desktop 1920x1080 Chromium; iPhone 16 portrait and landscape, WebKit). Full data: `inventory.json`; pictures: `shots/`, `variants/`."]
    lost = [f"{n} {d}" for d in DEVICES for n, r in recs[d].items() if str(r["shot"]).startswith("failed")]
    if lost:
        L += ["", "**No screenshot:** " + ", ".join(lost)]
    if errors:
        L += ["", "**Not audited (errors):** " + "; ".join(errors)]
    notes = OUT / "visual_notes.md"
    if notes.exists():
        L += ["", "## Seen in the screenshots (visual judgement)", "", notes.read_text(encoding="utf-8").strip()]

    L += ["", "## 1. Phone: page length, sideways scroll, pinned bars", "",
          "| Page | Screens tall (desktop / phone / landscape) | Sideways scroll px (phone / land) | Pinned bars cover (phone / land) |", "|---|---|---|---|"]
    order = sorted(pages, key=lambda n: (-recs["phone"].get(n, {}).get("screensDefault", 0), n))
    for n in order:
        r = [recs[d].get(n) for d in DEVICES]
        if not all(r):
            continue
        L.append(f"| {n} | {r[0]['screensDefault']} / {r[1]['screensDefault']} / {r[2]['screensDefault']}"
                 f" (opened: {r[0]['screensExpanded']} / {r[1]['screensExpanded']} / {r[2]['screensExpanded']})"
                 f" | {r[1]['metrics']['sidewaysScroll']} / {r[2]['metrics']['sidewaysScroll']}"
                 f" | {r[1]['metrics']['pinnedShare']}% / {r[2]['metrics']['pinnedShare']}% |")

    L += ["", "## 2. Seen on desktop, not on the phone", "",
          "A renamed or shortened phone label also shows up here.", "", "| Page | Device | Missing | Examples (why) |", "|---|---|---|---|"]
    for n in pages:
        for d in DEVICES[1:]:
            m = inv["parity"].get(n, {}).get(d, {}).get("missing", [])
            if m:
                by = defaultdict(int)
                for i in m:
                    by[i["kind"]] += 1
                ex = sorted(m, key=lambda i: (("heading", "column", "stat label", "control").index(i["kind"]), i["text"]))
                L.append(f"| {n} | {d} | {', '.join(f'{v} {k}' for k, v in sorted(by.items()))} | "
                         + cell((f"{i['text'].replace('|', '/')} ({i['why']})" for i in ex)) + " |")

    L += ["", "## 3. Columns off to the side (inner sideways scrollers, phone portrait)", "", "| Page | Scroller | Shown / content px | Columns off screen |", "|---|---|---|---|"]
    for n in pages:
        for s in recs["phone"].get(n, {}).get("metrics", {}).get("scrollers", []):
            L.append(f"| {n} | `{s['el']}` | {s['shown']} / {s['content']} | {cell((c.replace('|', '/') for c in s['columnsOff']), 6) or '-'} |")

    L += ["", "## 4. Hover-only information (phone portrait, one of each kind tapped)", ""]
    dead = defaultdict(lambda: {"pages": [], "count": 0, "example": "", "desk": ""})
    for n, r in recs["phone"].items():
        desk = {g["key"]: g["result"] for g in recs["desktop"].get(n, {}).get("hover", [])}
        for g in r.get("hover", []):
            if g["result"] in ("nothing", "opens something else") and not g["redundant"]:
                e = dead[g["key"]]
                e["pages"].append(n); e["count"] += g["count"]; e["example"] = e["example"] or g["example"]; e["desk"] = desk.get(g["key"], "not there")
    L += ["Tapping showed nothing with that text. `native tooltip`: a `title`, which the desktop browser draws on hover.", "",
          "| Trigger | Elements | Pages | Desktop hover | Example |", "|---|---|---|---|---|"]
    for k, e in sorted(dead.items(), key=lambda kv: (-kv[1]["count"], kv[0])):
        L.append(f"| `{k}` | {e['count']} | {cell(e['pages'], 3)} | {e['desk']} | {e['example'].replace('|', '/')[:45]} |")
    fails = sorted({f"{g['key']} ({n}: {g['result']})" for n, r in recs["phone"].items() for g in r.get("hover", []) if g["result"].startswith(("could not", "covered", "not on"))})
    if fails:
        L += ["", f"Not judged, {len(fails)}: {cell(fails, 5)}"]

    for title, key, fmt in ((f"5. Tap targets under {MIN_TAP}px (phone portrait)", "tapUnder", lambda s: f"{s['w']}x{s['h']}"),
                            (f"6. Text under {MIN_TEXT}px (phone portrait)", "smallText", lambda s: f"{s['px']}px")):
        agg = {}
        for n, r in recs["phone"].items():
            for s in r["metrics"][key]:
                a = agg.setdefault(s["el"], {"count": 0, "pages": [], "size": fmt(s), "example": s["example"]})
                a["count"] += s["count"]; a["pages"].append(n)
        total = sum(a["count"] for a in agg.values())
        L += ["", f"## {title}", "", f"{total} elements, {len(agg)} element types. Top 12:", "", "| Element | Count | Size | Pages | Example |", "|---|---|---|---|---|"]
        for el, a in sorted(agg.items(), key=lambda kv: (-kv[1]["count"], kv[0]))[:12]:
            L.append(f"| `{el}` | {a['count']} | {a['size']} | {cell(a['pages'], 3)} | {a['example'].replace('|', '/')} |")

    L += ["", "## 7. Built more than one way", "",
          "Style variants: told apart by computed style. Shapes: the same ignoring colour. Code: separate functions (or markup lines) that build it.", "",
          "| Kind | Style variants | Shapes | Code implementations |", "|---|---|---|---|"]
    static_key = {"table": "table", "panel": "panel", "heading": "section heading", "filter": "filter or segmented bar",
                  "popup": "tooltip or popup", "stat": "stat tile", "chip": "card or relic chip"}
    for kind in KINDS:
        rows = inv["variants"][kind]
        L.append(f"| {kind} | {len(rows)} | {len({r['shape'] for r in rows})} | {len(inv['static'].get(static_key.get(kind), [])) or '-'} |")
    for kind in ("table", "popup", "heading", "panel", "button", "filter", "stat", "chip"):
        rows = inv["variants"][kind]
        L += ["", f"### {kind}: most used variants", "", "| Classes | Desktop / phone count | Pages | Shape | Example |", "|---|---|---|---|---|"]
        for r in rows[:6]:
            L.append(f"| {cell((f'`{c}`' for c in r['classes']), 3)} | {r['count']['desktop']} / {r['count']['phone']} | {cell(r['pages'], 3)} | "
                     f"{r['shape'].replace('|', ';')} | {'[png](' + r['example'] + ')' if r['example'] else '-'} |")

    L += ["", "## 8. Code implementations (file:line)", ""]
    for kind, rows in inv["static"].items():
        L += [f"**{kind}** ({len(rows)}): " + "; ".join(f"{r['where'].split(' ', 1)[1]} {r['lines'][0]}" for r in rows), ""]

    L += ["## Not measured", "",
          "- Real Safari: WebKit here has no browser toolbars, safe areas or momentum scrolling.",
          "- Hover: one element of each kind per page is tried; canvas chart points and map nodes without a title are not.",
          "- Signed-in states (upload, feedback board, reactions) and empty or error states.",
          "- Contrast, reading order, keyboard and screen reader use, speed.",
          "- Parity is by text: the same information shown under another label, or as a picture, is not matched.",
          "- Only this profile's data and the two picked runs; filters stay at their defaults."]
    (OUT / "REPORT.md").write_text("\n".join(L) + "\n", encoding="utf-8", newline="\n")


def users_dir():
    if os.environ.get("SMS_LOCAL_USERS"):
        return Path(os.environ["SMS_LOCAL_USERS"])
    here = ROOT / "local_data" / "users"
    if here.is_dir():
        return here
    r = subprocess.run(["git", "-C", str(ROOT), "rev-parse", "--path-format=absolute", "--git-common-dir"], capture_output=True, text=True)
    return Path(r.stdout.strip()).parent / "local_data" / "users"


def main():
    ap = argparse.ArgumentParser(description="Audit the built site's UI consistency and phone parity (local only).")
    ap.add_argument("--profile", default="splitswigs")
    ap.add_argument("--pages", help=f"comma list of {','.join(PAGES)} (default all)")
    ap.add_argument("--report-only", action="store_true", help="rewrite REPORT.md from inventory.json")
    ap.add_argument("--device", choices=DEVICES, help=argparse.SUPPRESS)   # one device's process
    ap.add_argument("--job", help=argparse.SUPPRESS)
    ap.add_argument("--chunk", type=int, default=0, help=argparse.SUPPRESS)
    args = ap.parse_args()

    if args.device:
        job = json.loads(Path(args.job).read_text(encoding="utf-8"))
        data = run_device(args.device, job["base"], job["slug"], job["pages"][args.chunk::CHUNKS], job["runs"], job["partner"])
        Path(args.job).with_name(f"{args.device}-{args.chunk}.json").write_text(json.dumps(data), encoding="utf-8")
        return 0
    if args.report_only:
        report(json.loads((OUT / "inventory.json").read_text(encoding="utf-8")))
        return 0

    pages = args.pages.split(",") if args.pages else list(PAGES)
    if any(p not in PAGES for p in pages):
        ap.error(f"unknown page; choose from {', '.join(PAGES)}")
    if not (ROOT / "dist" / "index.html").exists():
        print("audit_ui: no dist/ here; run python build_site.py first", file=sys.stderr)
        return 2
    users = users_dir()
    if not (users / args.profile).is_dir():
        print(f"audit_ui: no local profile {args.profile} under {users}", file=sys.stderr)
        return 2
    os.environ["SMS_LOCAL_USERS"] = str(users)
    for sub in ("shots", "variants", "tmp"):
        shutil.rmtree(OUT / sub, ignore_errors=True)
        (OUT / sub).mkdir(parents=True, exist_ok=True)
    tmp = OUT / "tmp"
    os.environ.update(TEMP=str(tmp), TMP=str(tmp), TMPDIR=str(tmp))   # browsers and the server write here
    import tempfile
    tempfile.tempdir = str(tmp)

    from playwright.sync_api import sync_playwright
    proc = None
    try:
        proc, base = start_server()
        newest = 0
        with sync_playwright() as p:
            browser = p.chromium.launch()
            page = browser.new_page()
            page.goto(f"{base}/u/{args.profile}", wait_until="load")
            page.wait_for_function("window.DATA && DATA.runsData && DATA.runsData.length", timeout=60000)
            page.wait_for_timeout(1000)
            runs = page.evaluate(PICK_JS)
            newest = page.evaluate("() => Math.max(...DATA.runsData.map(r => r.ts))")
            page.goto(f"{base}/u/{args.profile}#partners")
            page.wait_for_timeout(3000)
            partner = page.evaluate("() => { const a = [...document.querySelectorAll('a[href*=\"#partners/\"]')][0]; return a ? a.getAttribute('href').split('#partners/')[1] : ''; }")
            browser.close()
        if not (runs["solo"] and runs["multi"]):
            print("audit_ui: the profile needs both a solo and a multiplayer run", file=sys.stderr)
            return 2
        runs["now"] = (newest + 86400) * 1000
        if not partner and "partners-team" in pages:
            pages.remove("partners-team")
        job = tmp / "job.json"
        job.write_text(json.dumps({"base": base, "slug": args.profile, "pages": pages, "runs": runs, "partner": partner}), encoding="utf-8")
        workers = []
        for d in DEVICES:   # several processes per device, so a full run fits in a few minutes
            for chunk in range(CHUNKS):
                workers.append(subprocess.Popen([sys.executable, __file__, "--device", d, "--job", str(job), "--chunk", str(chunk)], cwd=ROOT))
        if any([w.wait() for w in workers]):
            print("audit_ui: a device process failed", file=sys.stderr)
            return 2
        parts = {d: {"pages": {}, "variants": {}} for d in DEVICES}
        for d in DEVICES:
            for chunk in range(CHUNKS):
                got = json.loads((tmp / f"{d}-{chunk}.json").read_text(encoding="utf-8"))
                parts[d]["pages"].update(got["pages"])
                parts[d]["variants"].update(got["variants"])
    finally:
        stop_server(proc)

    meta = {"profile": args.profile, "pages": pages, "soloRun": runs["solo"], "multiRun": runs["multi"], "newestRun": newest}
    inv = merge(parts, meta)
    (OUT / "inventory.json").write_text(json.dumps(inv, indent=1, sort_keys=True, ensure_ascii=False) + "\n", encoding="utf-8", newline="\n")
    report(inv)
    shutil.rmtree(tmp, ignore_errors=True)
    print(f"audit_ui: wrote {OUT / 'REPORT.md'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
