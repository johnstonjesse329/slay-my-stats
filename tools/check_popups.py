"""
Browser check for every pop-up box on the site: each one must be fully on screen, scroll only
when the window really is too small for it, stay off the thing it describes, and not be clipped.
Local only: it starts its own preview server and never touches a live site.

    python tools/check_popups.py                       # three window sizes + the 1.25-scale and phone-width cases
    python tools/check_popups.py --sizes 1600x790 --only floor -v --shots output/popups

Needs a built dist/ (python build_site.py; exit 2 without one), Playwright (infra/.venv) and
synced local profiles (local_data/users). It starts tools/serve_site.py on a port the server picks itself (--port 0) from this
checkout and always stops it. --base URL uses a server you already run instead; only
localhost / 127.0.0.1 is accepted.

For each window size it opens a solo run and a multiplayer run of one profile (--profile, else
the first profile in the local index that has both; the runs are picked by their data: the
longest run with a boss) and hovers (or clicks) a sample of every trigger below: the first and
last, the middle and the leftmost/rightmost one, each at a few scroll positions. For every
pop-up that appears it asserts
  a. it lies fully inside the window and below any sticky bar at the top (.site-nav,
     #shared-filter-bar, .detail-section-nav, the same bars the floor box steers clear of);
  b. no scrollbar (or cut-off content) on the box or a scrolling element in it while the box's
     content would fit the free window height / width;
  c. it does not cover what it describes: the hovered chart column or the hovered element's
     centre point;
  d. it is not clipped or covered: the topmost element at each of its four corners is the
     box (pointer-events are forced on for the look, so click-through boxes are tested too);
  e. INVENTORY (below) says how each box is placed: a box listed as `helper` must carry the stamp
     placePopup leaves (data-placed), and a floating box that opens and is not listed fails as
     "unlisted floating box" (found by name: tip, pop, dropdown, preview, overlay, modal, lightbox,
     menu, dialog/tooltip/listbox roles, positioned out of the flow);
  f. it has a size when measured: a box with no content size (or under twice the corner inset) fails
     as "popup not sized" / "too small" instead of a misleading corner report, and a box that is an
     <img> must have loaded. A trigger group may pass `expect` (a selector its next sibling must
     match): that box must become visible within 5 s, else the case FAILS naming why (still
     loading, failed to load, loaded but hidden) rather than skipping as "no pop-up".
Rule c is waived only when no spot in the window leaves the whole box clear of the hovered column
(the window is smaller than the box needs): then it is as unobtrusive as the window allows.
The default run adds two cases: a 1600x790 window at device scale 1.25 (the owner's 125% zoom) with the
floor, relic, chart, card and node kinds, and the pb-pop alone in a 780x800 window. --sizes runs only
the sizes it names (WxH, comma separated).

Pop-up kinds (the inventory, INVENTORY below; keep it in step with POPUP_ROOTS in tools/check_styles.py):
  floor-tip       .floor-tip, the run page's floor box, on every floor chart (first, middle and
                  last floor, an elite and a boss floor when the chart is per floor), solo + multi
                  (the multiplayer box has the per-player tables)
  map-node        .node-tooltip in the Act maps (first, last, an elite, a boss, left/right-most)
  deck-card       .card-tooltip-wrap / .card-pop on the run's deck tiles and the Cards table
  favorites       Favorites tiles (.fav-item) on the Cards and Relics pages: card/relic tooltips
  relic           .relic-tooltip-wrap on relic tiles and the ancient boons
  item-tip        js/item-tips.js: .card-pop (enlarged card, [data-card-pop]) and the rich
                  card/relic/encounter tips (.chart-tooltip.chart-tooltip-rich)
  data-tip        .chart-tooltip text tips on [data-tip] cells (Overview, Events, Seeds, run)
  chart-tooltip   .chart-tooltip hover readouts on the Overview charts
  filter-dropdown #shared-build-panel (the filter bar's Build dropdown)
  seeds-dropdown  .seeds-dropdown, the seed search suggestions
  event-art       .event-art-preview, js/events-page.js: the Events page's uncropped illustration
  pb-pop          .pb-pop, js/render-helpers.js: the personal-bests tap pop-over; the triggers
                  exist at phone widths only (a window of 800px or less), so it runs in its own
                  780x800 window
  details         <details>/tag-filter expanders: reported SKIPPED, they open in the page's
                  flow (the script checks that none of their contents is absolutely/fixed
                  positioned) so there is no floating box to test
  act-map-large   the enlarged Act map is a modal overlay, not a hover pop-up: SKIPPED

Output: one line per failing case,
  FAIL <size> <solo|multi|profile> <kind> <where>: <what, with numbers>
then `check_popups: N cases, F failed, S skipped`; exit 1 when F > 0, 2 when it cannot run.
Quiet on passes (-v lists them). A kind whose trigger shows no pop-up in any sample is SKIPPED
with that reason rather than passed.
"""
import argparse
import concurrent.futures
import gzip
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_SIZES = "1600x790,1920x1080,1280x720"   # plus EXTRA_CASES, unless --sizes is given

# THE INVENTORY of floating pop-up roots: kind -> (selector of the box, how it is placed). Mirrors
# POPUP_ROOTS in tools/check_styles.py. "helper" = placed by placePopup (js/popup-place.js), which stamps
# box.dataset.placed: the check fails when such a box is shown without the stamp. "exception: <reason>" =
# placed some other way on purpose; "exception: scrolls by design ..." also skips the rule that a box may
# only scroll when the window is too small. A new floating box gets a line here; one the check finds open
# that is not listed fails as "unlisted floating box".
INVENTORY = {
    "floor-tip": (".floor-tip", "helper"),            # the run page's floor box (a docked touch sheet is CSS-placed, not tested here)
    "chart-tooltip": (".chart-tooltip", "helper"),    # shared chart / table / rich card tip (js/tooltip.js)
    "node-tooltip": (".node-tooltip", "helper"),      # the Act maps' node tooltips (fitNodeTooltip)
    "card-tooltip": (".card-tooltip-wrap", "helper"), # CSS-hover wrap on card tiles (fitHoverTip)
    "relic-tooltip": (".relic-tooltip-wrap", "helper"),  # CSS-hover wrap on relic tiles and ancient boons (fitHoverTip)
    "card-pop": (".card-pop", "helper"),              # the enlarged card
    "event-art": (".event-art-preview", "helper"),    # the Events page's uncropped illustration
    "pb-pop": (".pb-pop", "helper"),                  # personal-bests tap pop-over (phone widths)
    "filter-dropdown": (".filter-dropdown-panel",
                        "exception: scrolls by design: the Build list is a capped scrolling list under its toggle; page-nav.js caps it to the room below"),
    "seeds-dropdown": (".seeds-dropdown",
                       "exception: scrolls by design: the seed search suggestions are a capped scrolling list under their input"),
}
POPUPS = {kind: sel for kind, (sel, _) in INVENTORY.items()}
# Window cases beyond --sizes: (width, height, deviceScaleFactor, only these kinds). The owner browses at 125%
# zoom (a 1600x790 window); the pb-pop exists at phone widths only (800px or less, see the @media block above .pb-win-tap in dashboard.css).
EXTRA_CASES = [(1600, 790, 1.25, ["floor", "relic", "chart", "card", "node"]), (780, 800, 1, ["pb-pop"])]

HELPERS = r"""
(() => {
  const INV = %INVENTORY%;
  const POP = Object.fromEntries(Object.entries(INV).map(([k, [sel]]) => [k, sel]));
  const viewport = () => ({ vw: document.documentElement.clientWidth, vh: document.documentElement.clientHeight });
  const vis = el => {
    const cs = getComputedStyle(el);
    if (cs.display === "none" || cs.visibility === "hidden" || +cs.opacity < 0.05) return false;
    const r = el.getBoundingClientRect();
    return r.width > 1 && r.height > 1;
  };
  // The bottom of the sticky bars the page keeps on top (the same ones showFloorTip steers clear of).
  const stickyBottom = () => {
    let bottom = 0;
    for (const el of document.querySelectorAll(".site-nav, #shared-filter-bar, .detail-section-nav")) {
      const css = getComputedStyle(el);
      if (css.position !== "sticky") continue;
      const r = el.getBoundingClientRect();
      if (r.height && r.top <= (parseFloat(css.top) || 0) + 1) bottom = Math.max(bottom, r.bottom);
    }
    return bottom;
  };
  const visible = () => {
    const out = [];
    for (const [kind, sel] of Object.entries(POP))
      for (const el of document.querySelectorAll(sel)) if (vis(el)) out.push([kind, el]);
    return out;
  };
  const f = n => Math.round(n * 10) / 10;
  const rs = r => `[${f(r.left)},${f(r.top)} ${f(r.width)}x${f(r.height)}]`;
  const name = e => e.tagName.toLowerCase() + (e.id ? "#" + e.id : "") +
    (typeof e.className === "string" && e.className ? "." + e.className.trim().split(/\s+/).slice(0, 2).join(".") : "");

  // Elements that look like a floating box (named like one, positioned out of the flow) and are on screen.
  // Looking at every element on every case is too slow; the name filter is the price. The inventory's own roots
  // (and what is inside or around them) are the known ones.
  const LOOKS = '[class*="tip" i], [class*="pop" i], [class*="dropdown" i], [class*="preview" i], [class*="overlay" i], ' +
    '[class*="modal" i], [class*="lightbox" i], [class*="menu" i], [role="dialog"], [role="tooltip"], [role="listbox"], [role="menu"]';
  const roots = () => Object.values(POP).join(",");
  const floaters = () => [...document.querySelectorAll(LOOKS)].filter(e => {
    const cs = getComputedStyle(e);
    return (cs.position === "fixed" || cs.position === "absolute") && vis(e) && !e.matches(roots()) && !e.closest(roots()) && !e.querySelector(roots());
  });
  window.__pcSeen = new Set();
  const snap = () => { window.__pcSeen = new Set(floaters()); };
  const unlisted = () => floaters().filter(e => !window.__pcSeen.has(e));
  function inspect(subject) {
    const { vw, vh } = viewport(), sticky = stickyBottom(), res = [];
    for (const e of unlisted()) res.push({ kind: "unlisted", rect: rs(e.getBoundingClientRect()), probs: [`unlisted floating box ${name(e)} appeared: add it to INVENTORY in tools/check_popups.py (and POPUP_ROOTS in tools/check_styles.py)`] });
    const freeH = vh - Math.max(8, sticky + 6) - 8, freeW = vw - 16;
    for (const [kind, el] of visible()) {
      const r = el.getBoundingClientRect(), probs = [];
      // a. on screen, below the sticky bars
      if (r.left < -1 || r.top < -1 || r.right > vw + 1 || r.bottom > vh + 1)
        probs.push(`outside the window: box ${rs(r)} in ${vw}x${vh}`);
      else if (r.top < sticky - 1 && !el.closest(".site-nav, #shared-filter-bar, .detail-section-nav")) probs.push(`under the sticky bar: top ${f(r.top)} < bar bottom ${f(sticky)}`);
      // The inventory's word on how this box is placed: stamped by placePopup, or an exception.
      const how = INV[kind][1], scrollsByDesign = how.startsWith("exception: scrolls by design");
      // The stamp placePopup leaves: a box of the helper kind shown without it was placed by something else.
      if (how === "helper" && !el.dataset.placed) probs.push(`shown without placePopup's stamp (data-placed): this box is listed as helper-placed in the inventory but something else placed it`);
      // b. scrolling although it would fit
      if (!scrollsByDesign) for (const e of [el, ...el.querySelectorAll("*")]) {
        const cs = getComputedStyle(e);
        const scrollY = /auto|scroll/.test(cs.overflowY), scrollX = /auto|scroll/.test(cs.overflowX);
        const own = e === el, cutY = own && cs.overflowY === "hidden", cutX = own && cs.overflowX === "hidden";
        if (!(scrollY || scrollX || cutY || cutX)) continue;
        // A hover bridge (::before/::after strip hanging off the box) adds a few px of scrollable
        // overflow to a box that clips: not content.
        const bridge = own && ["::before", "::after"].some(p => { const c = getComputedStyle(e, p); return c.content !== "none" && /absolute|fixed/.test(c.position); });
        const slack = bridge && !scrollY && !scrollX ? 16 : 1;
        if ((scrollY || cutY) && e.scrollHeight > e.clientHeight + slack) {
          const content = own ? e.scrollHeight + (e.offsetHeight - e.clientHeight) : e.scrollHeight;
          if (content <= freeH) probs.push(`${scrollY ? "scrolls" : "cuts off"} (${name(e)}) scrollHeight ${e.scrollHeight} > clientHeight ${e.clientHeight} though ${content}px fits the free ${f(freeH)}px; overflow-y ${cs.overflowY}, max-height ${cs.maxHeight}`);
        }
        if ((scrollX || cutX) && e.scrollWidth > e.clientWidth + slack) {
          const content = own ? e.scrollWidth + (e.offsetWidth - e.clientWidth) : e.scrollWidth;
          if (content <= freeW) probs.push(`${scrollX ? "scrolls sideways" : "cuts off sideways"} (${name(e)}) scrollWidth ${e.scrollWidth} > clientWidth ${e.clientWidth} though ${content}px fits ${freeW}px; overflow-x ${cs.overflowX}, max-width ${cs.maxWidth}`);
        }
      }
      // c. covering what it describes
      for (const s of subject.rects || [])
        if (r.left < s[2] - 0.5 && r.right > s[0] + 0.5 && r.top < s[3] - 0.5 && r.bottom > s[1] + 0.5) {
          // Unavoidable when the window has no spot for the whole box clear of the column: not left of it,
          // not right of it, not above it, not below it (the box is then as unobtrusive as the window allows).
          const w = r.width, h = r.height, top0 = Math.max(8, sticky + 6);
          const clear = (h <= freeH && (s[0] - 12 >= w || vw - 12 - s[2] >= w)) ||
            (w <= freeW && (s[1] - top0 - 12 >= h || vh - 20 - s[3] >= h));
          if (clear) probs.push(`covers the hovered column/element: box ${rs(r)} over [${s.map(f).join(",")}]`);
        }
      for (const [x, y] of subject.pts || [])
        if (x >= r.left && x <= r.right && y >= r.top && y <= r.bottom)
          probs.push(`covers the hovered point (${f(x)},${f(y)}): box ${rs(r)}`);
      // d. clipped or covered: what is on top at the corners
      const prev = el.style.getPropertyValue("pointer-events"), prio = el.style.getPropertyPriority("pointer-events");
      el.style.setProperty("pointer-events", "auto", "important");
      const m = 5, corners = { "top-left": [r.left + m, r.top + m], "top-right": [r.right - m, r.top + m],
        "bottom-left": [r.left + m, r.bottom - m], "bottom-right": [r.right - m, r.bottom - m] };
      // A box measured before it got its size (a picture still loading) has inverted corners: say so, do not blame what is on top.
      let sized = true;
      if (el.tagName === "IMG") {
        const src = el.currentSrc || el.src;
        if (src && el.complete && el.naturalWidth === 0) probs.push(`image failed to load: ${src}`);
      }
      if (el.clientWidth <= 0 || el.clientHeight <= 0) {
        sized = false;
        probs.push(`popup not sized: box ${rs(r)} has no content size (content ${el.clientWidth}x${el.clientHeight}), measured before it got its size (image not loaded or not opened yet)`);
      } else if (r.width <= 2 * m || r.height <= 2 * m) {
        sized = false;
        probs.push(`popup too small to inspect: box ${rs(r)} is under 2x the corner inset`);
      }
      for (const [cn, [x, y]] of Object.entries(sized ? corners : {})) {
        if (x < 0 || y < 0 || x > vw || y > vh) continue;   // off screen: rule a has it
        const top = document.elementsFromPoint(x, y)[0];
        const another = top && [...visible()].some(([, o]) => o !== el && o.contains(top));   // one box over another: both are pop-ups
        if (top && top !== el && !el.contains(top) && !another) probs.push(`${cn} corner (${f(x)},${f(y)}) is under ${name(top)}, not the box (clipped or covered)`);
      }
      if (prev) el.style.setProperty("pointer-events", prev, prio); else el.style.removeProperty("pointer-events");
      res.push({ kind, rect: rs(r), probs });
    }
    return res;
  }
  // Settled: two frames, and the pictures in the boxes loaded (they resize the card tips).
  async function settle() {
    const t0 = performance.now();
    for (;;) {
      await new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)));
      // The box itself may be the picture (the Events page's art preview).
      const pending = visible().flatMap(([, e]) => [e, ...e.querySelectorAll("img")]).filter(i => i.tagName === "IMG" && !i.complete);
      if (!pending.length || performance.now() - t0 > 500) return;
    }
  }
  // Visible trigger elements for a selector: first, last, middle, leftmost, rightmost (deduped).
  function sample(sel, within) {
    const root = within ? document.querySelector(within) : document;
    const els = [...(root?.querySelectorAll(sel) || [])].filter(e => e.getClientRects().length &&
      e.getBoundingClientRect().width > 4 && e.getBoundingClientRect().height > 4 && getComputedStyle(e).visibility !== "hidden");
    if (!els.length) return [];
    const all = [...document.querySelectorAll(sel)];
    const lefts = els.map(e => e.getBoundingClientRect().left + scrollX), picks = new Set([0, els.length - 1, els.length >> 1,
      lefts.indexOf(Math.min(...lefts)), lefts.indexOf(Math.max(...lefts))]);
    return [...picks].sort((a, b) => a - b).map(i => ({ idx: all.indexOf(els[i]), n: els.length, rank: i }));
  }
  // Scrolls element idx of sel to a place in the window (center | top: just under the sticky bars | bottom)
  // and returns its centre and rect.
  function place(sel, idx, mode) {
    const el = document.querySelectorAll(sel)[idx];
    const { vh } = viewport();
    const h = el.getBoundingClientRect().height;
    const want = mode === "top" ? stickyBottom() + 10 : mode === "bottom" ? Math.max(vh - h - 10, 0) : (vh - h) / 2;
    window.scrollBy(0, el.getBoundingClientRect().top - want);
    const r = el.getBoundingClientRect();
    return { x: r.left + r.width / 2, y: r.top + r.height / 2, rect: [r.left, r.top, r.right, r.bottom], h, label: (el.textContent || el.getAttribute("alt") || "").trim().replace(/\s+/g, " ").slice(0, 28) };
  }
  // The state of the box a trigger should open (its next sibling, matching expSel): ok when it is shown and, if it is a picture, loaded.
  function expectState(sel, idx, expSel) {
    const box = document.querySelectorAll(sel)[idx]?.nextElementSibling;
    if (!box || !box.matches(expSel)) return { ok: false, why: "no expected box next to the trigger" };
    const img = box.tagName === "IMG";
    if (img && !box.complete) return { ok: false, why: "popup never shown: image still loading after 5 s" };
    if (img && box.naturalWidth === 0 && (box.currentSrc || box.src)) return { ok: false, why: `image failed to load: ${box.currentSrc || box.src}` };
    if (!vis(box)) { const cs = getComputedStyle(box); return { ok: false, why: `image loaded but box stays hidden (display ${cs.display}, visibility ${cs.visibility})` }; }
    return { ok: true, why: "" };
  }
  window.__pc = { expectState, inspect, settle, sample, place, visible, vis, viewport, stickyBottom, snap, unlisted };
})()
"""


# The groups check_run_view runs (a window that wants none of them skips the run page altogether).
RUN_VIEW_KINDS = ("floor-tip", "floor-tip-scrub", "map-node", "map-node-slide", "map-node-box","deck-card", "relic", "item-tip", "data-tip", "party-tip", "details")


def parse_sizes(text):
    out = []
    for part in text.split(","):
        m = re.fullmatch(r"\s*(\d+)x(\d+)(?:@([\d.]+))?\s*", part)
        if not m:
            sys.exit(f"check_popups: bad size {part!r}; use WIDTHxHEIGHT[@scale]")
        out.append((int(m.group(1)), int(m.group(2)), float(m.group(3) or 1)))
    return out


def start_server(env=None):
    """Start tools/serve_site.py on a port it picks and binds itself (--port 0, read back from a port file), so
    checks running side by side never share or take over a port. Returns (process, base URL)."""
    portdir = tempfile.mkdtemp(prefix="smst-port-")
    portfile = Path(portdir) / "port"
    errlog = tempfile.TemporaryFile()   # a pipe nobody drains would stall the server on its request log
    proc = subprocess.Popen([sys.executable, str(ROOT / "tools" / "serve_site.py"), "--port", "0",
                             "--port-file", str(portfile)],
                            cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=errlog)
    deadline = time.time() + 60
    base = None
    while time.time() < deadline:
        if proc.poll() is not None:
            sys.exit(f"check_popups: the preview server stopped at start: {(errlog.seek(0), errlog.read().decode(errors="replace"))[1][-600:]}")
        if base is None and portfile.exists():
            base = f"http://127.0.0.1:{int(portfile.read_text(encoding='utf-8'))}"
        if base:
            try:
                urllib.request.urlopen(base + "/", timeout=1).close()
                shutil.rmtree(portdir, ignore_errors=True)
                return proc, base
            except Exception:
                pass
        time.sleep(0.25)
    proc.terminate()
    sys.exit("check_popups: the preview server did not answer within 60 s")


def stop_server(proc):
    if proc and proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(10)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(10)


def local_slugs():
    path = Path(os.environ.get("SMS_LOCAL_USERS") or ROOT / "local_data" / "users") / "_index.json.gz"
    try:
        return [p["slug"] for p in json.load(gzip.open(path))["players"]]
    except Exception as exc:
        sys.exit(f"check_popups: cannot read the local profile index {path}: {exc}")


class Report:
    def __init__(self, shots, verbose, only):
        self.cases = self.failed = 0
        self.skipped = {}
        self.groups_run = set()
        self.fails, self.passes, self.notes = [], [], []
        self.shots, self.verbose, self.only = shots, verbose, only

    def wants(self, group):
        return not self.only or any(o in group for o in self.only)

    def wants_any(self, groups):
        return any(self.wants(g) for g in groups)

    def skip(self, group, why):
        self.skipped.setdefault(group, why)

    def case(self, page, size, who, group, where, results):
        """results: [(kind, rect, [problems])] for the pop-ups seen after one trigger."""
        self.cases += 1
        self.groups_run.add(group)
        label = f"{size[0]}x{size[1]}{f'@{size[2]}' if len(size) > 2 and size[2] != 1 else ''} {who} {group}"
        if self.verbose:
            print(f"  ... {label} {where}", file=sys.stderr, flush=True)
        bad = [(k, p) for k, _, probs in results for p in probs]
        if not bad:
            self.passes.append(f"pass {label} {where} ({', '.join(k for k, _, _ in results)})")
            return
        self.failed += 1
        what = "; ".join(f"[{k}] {p}" for k, p in bad)
        line = f"FAIL {label} {where}: {what}"
        self.fails.append(line)
        if self.shots:
            self.shots.mkdir(parents=True, exist_ok=True)
            slug = re.sub(r"[^a-z0-9]+", "-", f"{label}-{where}".lower()).strip("-")[:110]
            try:
                page.screenshot(path=str(self.shots / f"{slug}.png"))
            except Exception:
                pass


def hover_at(page, x, y):
    # Straight onto the spot, then one pixel along the same column: an approach from the side can
    # look like heading for the floor box (showFloorTip keeps its floor then), and a pointer that
    # lands without moving does not lift the page's hover guard (body.suppress-hover-tooltips).
    page.mouse.move(x, y - 1)
    page.mouse.move(x, y)


def appear(page, timeout=350):
    try:
        page.wait_for_function("window.__pc.visible().length > 0 || window.__pc.unlisted().length > 0", timeout=timeout)
        return True
    except Exception:
        return False


def park(page):
    page.keyboard.press("Escape")
    page.mouse.move(2, 2)
    # No stamp left over from the last box, and the floating things already open are not news.
    page.evaluate("() => { document.querySelectorAll('[data-placed]').forEach(e => delete e.dataset.placed); window.__pc.snap(); }")


def inspect(page, subject):
    return page.evaluate("async s => { await window.__pc.settle(); return window.__pc.inspect(s); }", subject)


def run_element_group(page, rep, size, who, group, sel, within=None, modes=("center",), edge_modes=("center", "top", "bottom"), limit=6, expect=None):
    """Hover a sample of the elements matching sel; returns how many showed a pop-up.

    expect: a selector the trigger's next sibling must match. Then the box must become visible (and
    loaded) within 5 s; if not, the pick is a FAILED case naming its state, not a silent "no pop-up"."""
    if not rep.wants(group):
        return
    picks = page.evaluate("([s, w]) => window.__pc.sample(s, w)", [sel, within])
    if not picks:
        rep.skip(group, f"no visible trigger ({sel}) in this view")
        return
    shown = 0
    for k, pick in enumerate(picks[:limit]):
        edge = pick["rank"] == 0
        for mode in (edge_modes if edge else modes):
            park(page)
            pos = page.evaluate("([s, i, m]) => window.__pc.place(s, i, m)", [sel, pick["idx"], mode])
            # place() scrolls, and some boxes shut on scroll: let that scroll event land before the
            # hover, or it shuts the box just opened and the case passes as "no pop-up".
            page.evaluate("() => new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)))")
            hover_at(page, pos["x"], pos["y"])
            where = f"{sel} #{pick['rank'] + 1}/{pick['n']} '{pos['label']}' at {mode}"
            if expect:
                try:
                    page.wait_for_function("([s, i, e]) => window.__pc.expectState(s, i, e).ok", arg=[sel, pick["idx"], expect], timeout=5000)
                except Exception:
                    why = page.evaluate("([s, i, e]) => window.__pc.expectState(s, i, e).why", [sel, pick["idx"], expect])
                    rep.case(page, size, who, group, where, [("expect", "", [why])])
                    continue
            elif not appear(page):
                if rep.verbose:
                    print(f"  --- no pop-up: {size[0]}x{size[1]} {who} {group} {sel} #{pick['rank'] + 1}/{pick['n']} at {mode}", file=sys.stderr, flush=True)
                continue
            shown += 1
            subject = {"pts": [[pos["x"], pos["y"]]], "rects": []}
            res = inspect(page, subject)
            rep.case(page, size, who, group, where, [(r["kind"], r["rect"], r["probs"]) for r in res])
    park(page)
    if not shown:
        rep.skip(group, f"{sel} showed no pop-up on hover")


CHART_JS = r"""
([idx, mode]) => {
  const cvs = [...document.querySelectorAll(%SCOPE% + "canvas")].filter(c => c.getClientRects().length && c.getBoundingClientRect().width > 50);
  return cvs.map(c => {
    const ch = Chart.getChart(c);
    if (!ch) return null;
    const n = Math.max(0, ...ch.data.datasets.map((d, i) => ch.getDatasetMeta(i).data.length));
    const head = (c.closest(".chart-box")?.querySelector("h2, h3")?.textContent || c.id || "chart").trim().replace(/\s+/g, " ").slice(0, 40);
    return { id: cvs.indexOf(c), n, head: head + (c.id ? " [" + c.id + "]" : " [chart " + (cvs.indexOf(c) + 1) + "]") };
  }).filter(Boolean);
}
"""

POINT_JS = r"""
([ci, i, mode, scope, where]) => {
  const cvs = [...document.querySelectorAll(scope + "canvas")].filter(c => c.getClientRects().length && c.getBoundingClientRect().width > 50);
  const c = cvs[ci], ch = Chart.getChart(c);
  const { vh } = window.__pc.viewport();
  const cr0 = c.getBoundingClientRect();
  const want = where === "top" ? window.__pc.stickyBottom() + 10 : where === "bottom" ? Math.max(vh - cr0.height - 10, 0) : (vh - cr0.height) / 2;
  window.scrollBy(0, cr0.top - want);
  const cr = c.getBoundingClientRect();
  let best = null;
  ch.data.datasets.forEach((d, di) => {
    if (ch.getDatasetMeta(di).hidden) return;
    const el = ch.getDatasetMeta(di).data[i];
    // A floor this dataset has no value for is no place to hover: the readout would be for the
    // nearest floor that has one.
    const v = d.data[i], real = v != null && !(typeof v === "number" && isNaN(v)) && !(el && el.skip);
    if (el && real && !best) best = el.tooltipPosition ? el.tooltipPosition(true) : { x: el.x, y: el.y };
  });
  if (!best) return null;
  const a = ch.chartArea;
  const x = cr.left + best.x;
  let y = mode === "column" ? cr.top + (a.top + a.bottom) / 2 : cr.top + best.y;
  if (mode === "column") {
    // Mid-plot, unless something else sits there (the Feedback launcher at the window's edge):
    // then another height in the same column.
    for (const f of [0.5, 0.2, 0.8, 0.35, 0.65]) {
      const yy = cr.top + a.top + (a.bottom - a.top) * f;
      if (document.elementFromPoint(x, yy) === c) { y = yy; break; }
    }
  }
  if (document.elementFromPoint(x, y) !== c) return null;   // covered by something else: not a place a pointer can reach the chart
  return { x, y, col: [x - 3, cr.top + a.top, x + 3, cr.top + a.bottom] };
}
"""


def run_chart_group(page, rep, size, who, group, scope, columns, extra=None):
    """Hover floors of every visible chart under scope. columns: pointer mid-plot (floor charts)
    and subject = the hovered column; otherwise pointer on the data point."""
    if not rep.wants(group):
        return
    charts = page.evaluate(CHART_JS.replace("%SCOPE%", json.dumps(scope)), [0, "x"])
    if not charts:
        rep.skip(group, "no chart on this view")
        return
    shown = 0
    for ci, ch in enumerate(charts):
        n = ch["n"]
        if not n:
            continue
        marks = {0: "first", n // 2: "middle", n - 1: "last"}
        if extra and extra["n"] == n:
            for i, label in ((int(k), v) for k, v in extra["marks"].items()):
                marks.setdefault(i, label)
        for i, label in sorted(marks.items()):
            for where in (("center", "top", "bottom") if label == "middle" and ci == 0 else ("center",)):
                park(page)
                pt = page.evaluate(POINT_JS, [ch["id"], i, "column" if columns else "point", scope, where])
                if not pt:
                    continue
                hover_at(page, pt["x"], pt["y"])
                if not appear(page):
                    if rep.verbose:
                        print(f"  --- no pop-up: {size[0]}x{size[1]} {who} {group} {ch['head']} floor {i + 1}/{n} ({label}) at {where}", file=sys.stderr, flush=True)
                    continue
                shown += 1
                subject = {"pts": [[pt["x"], pt["y"]]], "rects": [pt["col"]] if columns else []}
                res = inspect(page, subject)
                rep.case(page, size, who, group, f"'{ch['head']}' floor {i + 1}/{n} ({label}) at {where}",
                         [(r["kind"], r["rect"], r["probs"]) for r in res])
    park(page)
    if not shown:
        rep.skip(group, "no chart hover showed a pop-up")


def goto_hash(page, h, wait=450):
    page.evaluate("h => { location.hash = h; }", h)
    page.wait_for_timeout(wait)
    page.evaluate("window.scrollTo(0, 0)")


def pick_runs(page):
    """Solo and multiplayer run to test, by data: the longest with a boss, then the longest."""
    return page.evaluate("""() => {
      const score = r => (r.timeline || []).length + ((r.timeline || []).some(n => n.type === "boss") ? 1000 : 0);
      const best = list => list.sort((a, b) => score(b) - score(a))[0];
      const solo = best(DATA.runsData.filter(r => !r.mp && (r.timeline || []).length > 10));
      const multi = best(DATA.runsData.filter(r => r.mp && (r.timeline || []).length > 10));
      const info = r => r && { ts: r.ts, n: r.timeline.length, marks: Object.fromEntries(
        [["elite", n => n.type === "elite"], ["boss", n => n.type === "boss"]].flatMap(([label, test]) => {
          const i = r.timeline.findIndex(test); return i < 0 ? [] : [[i, label]]; })) };
      return { solo: info(solo), multi: info(multi) };
    }""")


def load_profile(page, base, slug, wait=90000):
    page.goto(f"{base}/u/{slug}", wait_until="domcontentloaded")
    page.wait_for_function("window.DATA && DATA.runsData && DATA.runsData.length", timeout=wait)
    page.evaluate(HELPERS.replace("%INVENTORY%", json.dumps(INVENTORY)))
    page.wait_for_timeout(300)


def new_context(browser, width, height, dpr=1):
    """A fresh window; anything that is not this machine (fonts, analytics, a live site) is refused."""
    ctx = browser.new_context(viewport={"width": width, "height": height}, device_scale_factor=dpr)
    ctx.route("**/*", lambda route: route.continue_() if urlsplit(route.request.url).hostname in
              ("127.0.0.1", "localhost", None) or route.request.url.startswith(("data:", "blob:", "about:"))
              else route.abort())
    return ctx


def choose_profile(browser, base, wanted):
    """The profile to test and its two runs."""
    slugs = [wanted] if wanted else local_slugs()
    for slug in slugs:
        page = browser.new_page(viewport={"width": 1600, "height": 790})
        try:
            load_profile(page, base, slug)
            runs = pick_runs(page)
        except Exception as exc:
            if wanted:
                sys.exit(f"check_popups: cannot load profile {slug}: {exc}")
            continue
        finally:
            page.close()
        if runs["solo"] and runs["multi"]:
            return slug, runs
    sys.exit("check_popups: no local profile has both a solo and a multiplayer run" + (f" ({wanted})" if wanted else ""))


NODE_PAIR_JS = r"""
() => {
  // A timeline node whose box has cards (so it is wide and tall) and the node right beside it in its row.
  const nodes = [...document.querySelectorAll("#page-detail .node-card")].filter(n => n.getClientRects().length);
  const rects = nodes.map(n => n.getBoundingClientRect());
  for (let i = 0; i < nodes.length; i++) {
    if (!nodes[i].querySelector(".node-tooltip .nt-cardrow")) continue;
    const a = rects[i];
    if (a.top < 120 || a.bottom > innerHeight - 20) nodes[i].scrollIntoView({ block: "center" });
    const ra = nodes[i].getBoundingClientRect();
    const j = nodes.findIndex((n, k) => { if (k === i) return false; const r = n.getBoundingClientRect();
      return Math.abs(r.top - ra.top) < 6 && r.left >= ra.right && r.left - ra.right < 30; });
    if (j >= 0) {
      nodes[i].dataset.pcA = "1"; nodes[j].dataset.pcB = "1";
      // The neighbour on the other side, if the row has one (the box may open over either).
      const k = nodes.findIndex((n, m) => { if (m === i) return false; const r = n.getBoundingClientRect();
        return Math.abs(r.top - ra.top) < 6 && r.right <= ra.left && ra.left - r.right < 30; });
      if (k >= 0) nodes[k].dataset.pcC = "1";
      return true;
    }
  }
  return false;
}
"""

NODE_STATE_JS = r"""
() => {
  const shown = sel => { const n = document.querySelector(sel), t = n && n.querySelector(".node-tooltip");
    return !!t && getComputedStyle(t).display !== "none"; };
  const r = sel => { const x = document.querySelector(sel).getBoundingClientRect(); return [x.left, x.top, x.right, x.bottom]; };
  const nodes = [...document.querySelectorAll("#page-detail .node-card")].filter(n => n.getClientRects().length);
  const tip = document.querySelector("[data-pc-a] .node-tooltip");
  const t = tip && tip.getBoundingClientRect();
  // A spot in A's open box that no node lies under (a node's rect widened by 12 px, so the gaps count as the row).
  let free = null;
  if (t && getComputedStyle(tip).display !== "none") {
    const wide = nodes.map(n => { const x = n.getBoundingClientRect(); return { left: x.left - 12, right: x.right + 12, top: x.top - 12, bottom: x.bottom + 12 }; });
    for (let y = t.top + 12; y < t.bottom - 12 && !free; y += 12)
      for (let x = t.left + 12; x < t.right - 12; x += 12)
        if (y >= 8 && y <= innerHeight - 8 && !wide.some(w => x >= w.left && x <= w.right && y >= w.top && y <= w.bottom)) { free = [x, y]; break; }
  }
  const c = document.querySelector("[data-pc-c]");
  return { a: shown("[data-pc-a]"), b: shown("[data-pc-b]"), c: c ? shown("[data-pc-c]") : false,
    ra: r("[data-pc-a]"), rb: r("[data-pc-b]"), rc: c ? r("[data-pc-c]") : null, tip: t && [t.left, t.top, t.right, t.bottom], free };
}
"""


def check_node_hover(page, rep, size, who):
    """Timeline nodes: a node's box opens beside it and covers the neighbours on its side. The pointer
    moving straight on along the row, slow or fast, must stay in the box (it is what it is on), and the
    neighbour on the other side opens its own box as the pointer slides onto it."""
    groups = ("map-node-slide", "map-node-box")
    if not rep.wants_any(groups):
        return
    park(page)
    if not page.evaluate(NODE_PAIR_JS):
        for g in groups:
            rep.skip(g, "no timeline node with a card box has a neighbour beside it in its row")
        return
    page.wait_for_timeout(150)

    def centre(r):
        return (r[0] + r[2]) / 2, (r[1] + r[3]) / 2

    def covers(tip, r):
        x, y = centre(r)
        return tip[0] <= x <= tip[2] and tip[1] <= y <= tip[3]

    def reset():
        park(page)
        page.wait_for_timeout(200)
    st = page.evaluate(NODE_STATE_JS)
    ax, ay = centre(st["ra"])
    page.mouse.move(ax, ay - 1)
    page.mouse.move(ax, ay)
    page.wait_for_timeout(250)
    st = page.evaluate(NODE_STATE_JS)
    # The neighbour the box covers (the pointer enters the box on the way to it) and the free one.
    covered = free = None
    if st["a"] and st["tip"]:
        if covers(st["tip"], st["rb"]):
            covered, free = "b", ("c" if st["rc"] else None)
        elif st["rc"] and covers(st["tip"], st["rc"]):
            covered, free = "c", "b"
    if not covered:
        for g in groups:
            rep.skip(g, "the node's box does not open over its neighbour here")
        park(page)
        return
    # 1. Slide along the row onto the neighbour the box does not cover.
    if rep.wants("map-node-slide"):
        if not free:
            rep.skip("map-node-slide", "the node has no neighbour on the side its box leaves free")
        else:
            fx, fy = centre(st["r" + free])
            page.mouse.move(fx, fy, steps=8)
            page.wait_for_timeout(300)
            st = page.evaluate(NODE_STATE_JS)
            probs = []
            if st["a"]:
                probs.append("the first node's box is still open after the pointer slid onto the next node")
            if not st[free]:
                probs.append("the next node's box did not open")
            rep.case(page, size, who, "map-node-slide", "node -> neighbour in the same row", [("node-tooltip", "", probs)])
    # 2. Back onto the node, then straight on along its row into the box over the neighbour: slow and fast.
    if rep.wants("map-node-box"):
        probs = []
        for label, steps in (("slowly", 60), ("fast", 3)):
            reset()
            st = page.evaluate(NODE_STATE_JS)
            page.mouse.move(ax, ay - 1)
            page.mouse.move(ax, ay)
            page.wait_for_timeout(300)
            st = page.evaluate(NODE_STATE_JS)
            if not st["a"] or not st["tip"]:
                probs.append(f"the first node's box did not reopen ({label})")
                continue
            tx, ty = centre(st["r" + covered])
            page.mouse.move(tx, ty, steps=steps)
            page.wait_for_timeout(300)
            st = page.evaluate(NODE_STATE_JS)
            if not st["a"]:
                probs.append(f"the pointer moved {label} from the node into its box along the row and the box closed")
        rep.case(page, size, who, "map-node-box", "pointer travels into the open box", [("node-tooltip", "", probs)])
    page.evaluate("() => document.querySelectorAll('[data-pc-a],[data-pc-b],[data-pc-c]').forEach(n => { delete n.dataset.pcA; delete n.dataset.pcB; delete n.dataset.pcC; })")
    park(page)


def check_floor_scrub(page, rep, size, who, scope, floors=10):
    """Scrub the pointer across `floors` floors of the first floor chart: the box keeps its side (count the
    changes), stays near the pointer and never leaves the chart's panel to sit over the run list."""
    group = "floor-tip-scrub"
    if not rep.wants(group):
        return
    charts = page.evaluate(CHART_JS.replace("%SCOPE%", json.dumps(scope)), [0, "x"])
    if not charts:
        rep.skip(group, "no chart on this view")
        return
    chart = max(charts, key=lambda c: c["n"])
    floors = min(floors, chart["n"] - 2)
    if floors < 4:
        rep.skip(group, "the run is too short to scrub across")
        return
    park(page)
    # The floor box can sit over the next column on its side (it is hoverable when it shows an
    # encounter), so a pointer cannot scrub toward it: learn the side from the middle floor, then
    # scrub away from the box.
    mid = chart["n"] // 2
    pt = page.evaluate(POINT_JS, [chart["id"], mid, "column", scope, "center"])
    away = 1
    if pt:
        hover_at(page, pt["x"], pt["y"])
        appear(page, 600)
        page.wait_for_timeout(250)
        side = page.evaluate("() => document.querySelector('.floor-tip')?.dataset.placed || ''")
        away = 1 if side == "left" else -1 if side == "right" else 1
        park(page)
    order = [mid + away * k for k in range(floors)]
    seen = []
    for k, fl in enumerate(order):
        pt = page.evaluate(POINT_JS, [chart["id"], fl, "column", scope, "center"])
        if not pt:
            continue
        if not seen:
            hover_at(page, pt["x"], pt["y"])
        else:
            page.mouse.move(pt["x"], pt["y"], steps=3)
        page.wait_for_timeout(90)
        info = page.evaluate("""([x, y]) => { const t = document.querySelector('.floor-tip');
          if (!t || t.style.display !== 'block') return null;
          const b = t.getBoundingClientRect();
          const cv = [...document.querySelectorAll('#page-detail canvas')].find(c => c.getBoundingClientRect().width > 50 && c.getBoundingClientRect().top <= y && c.getBoundingClientRect().bottom >= y);
          const panel = cv && (cv.closest('.chart-box') || cv).getBoundingClientRect();
          return { side: t.dataset.placed || '', left: b.left, right: b.right, top: b.top, bottom: b.bottom,
                   dx: Math.max(b.left - x, x - b.right, 0), dy: Math.max(b.top - y, y - b.bottom, 0),
                   outside: !!panel && (b.right < panel.left || b.left > panel.right) }; }""", [pt["x"], pt["y"]])
        if info:
            seen.append(info)
    park(page)
    if len(seen) < floors // 2:
        rep.case(page, size, who, group, f"{len(seen)} of {floors} floors showed the box", [("floor-tip", "", ["the box did not follow a scrub across the floors"])])
        return
    probs = []
    changes = sum(1 for a, b in zip(seen, seen[1:]) if a["side"] != b["side"])
    # A floor whose box is too wide or tall for the kept side legitimately takes another one for that
    # floor (and the next goes back), so a single change, or at most half the floors off the first side, passes;
    # hopping between places every floor does not.
    off = sum(1 for s in seen if s["side"] != seen[0]["side"])
    if changes > 1 and off > len(seen) // 2:
        probs.append(f"the box changed side {changes} times over {len(seen)} floors ({' '.join(s['side'] for s in seen)})")
    far = max(max(s["dx"], s["dy"]) for s in seen)
    if far > 420:
        probs.append(f"the box sat {far:.0f} px from the pointer")
    if any(s["outside"] for s in seen):
        probs.append("the box sat beside the chart's panel, over the page next to it")
    rep.case(page, size, who, group, f"{len(seen)}-floor scrub, {changes} side changes", [("floor-tip", "", probs)])


def check_run_view(page, rep, size, who, run, ts):
    goto_hash(page, f"detail/{ts}", 1800)
    page.wait_for_selector("#page-detail .node-card", timeout=15000)
    page.wait_for_timeout(900)
    scope = "#page-detail "
    run_chart_group(page, rep, size, who, "floor-tip", scope, True, extra=run)
    check_floor_scrub(page, rep, size, who, scope)
    check_node_hover(page, rep, size, who)
    run_element_group(page, rep, size, who, "map-node", ".node-card", "#page-detail")
    run_element_group(page, rep, size, who, "deck-card", ".card-tile", "#page-detail")
    run_element_group(page, rep, size, who, "relic", ".relic-tile, .run-boon-wrap", "#page-detail")
    run_element_group(page, rep, size, who, "item-tip", "[data-card-pop], [data-encounter-tip], [data-pick]", "#page-detail")
    run_element_group(page, rep, size, who, "data-tip", "[data-tip]", "#page-detail")
    run_element_group(page, rep, size, who, "party-tip", ".party-support-example, .ft-party-table [data-tip]", "#page-detail")
    open_details_check(page, rep, who, "#page-detail")


def open_details_check(page, rep, who, within):
    """<details> expanders: confirm their contents flow in the page (none floats)."""
    if not rep.wants("details"):
        return
    floating = page.evaluate("""(w) => {
      const out = [];
      for (const d of document.querySelectorAll(w + " details")) {
        const wasOpen = d.open; d.open = true;
        for (const c of d.children) if (c.tagName !== "SUMMARY" && /absolute|fixed/.test(getComputedStyle(c).position)) out.push(c.className || c.tagName);
        d.open = wasOpen;
      }
      return out;
    }""", within)
    if floating:
        rep.cases += 1
        rep.failed += 1
        rep.fails.append(f"FAIL details {who}: a <details> panel floats ({', '.join(sorted(set(floating)))}); add it to the pop-up checks")
    else:
        rep.skip("details", "expanders open in the page's flow; none of their contents is absolute/fixed (checked)")


def check_profile_pages(page, rep, size):
    who = "profile"
    goto_hash(page, "overview", 1200)
    run_chart_group(page, rep, size, who, "chart-tooltip", "#page-overview ", False)
    run_element_group(page, rep, size, who, "item-tip", "#page-overview [data-card-pop], #page-overview [data-encounter-tip]")
    run_element_group(page, rep, size, who, "data-tip", "[data-tip]", "#page-overview")
    check_filter_dropdown(page, rep, size, who)
    goto_hash(page, "cards", 1000)
    run_element_group(page, rep, size, who, "deck-card", "[data-card-pop]", "#page-cards")
    run_element_group(page, rep, size, who, "favorites", ".fav-item", "#page-cards")
    goto_hash(page, "relics", 1000)
    run_element_group(page, rep, size, who, "favorites", ".fav-item", "#page-relics")
    goto_hash(page, "events", 1000)
    run_element_group(page, rep, size, who, "event-art", ".event-art-thumbnail", "#page-events", expect=".event-art-preview")
    run_element_group(page, rep, size, who, "data-tip", "[data-tip]", "#page-events")
    open_details_check(page, rep, who, "#page-events")
    goto_hash(page, "seeds", 1000)
    run_element_group(page, rep, size, who, "deck-card", ".card-tile", "#page-seeds")
    run_element_group(page, rep, size, who, "relic", ".relic-tile", "#page-seeds")
    run_element_group(page, rep, size, who, "data-tip", "[data-tip]", "#page-seeds")
    check_seeds_dropdown(page, rep, size, who)
    check_pb_pop(page, rep, size, who)


def check_filter_dropdown(page, rep, size, who):
    group = "filter-dropdown"
    if not rep.wants(group):
        return
    for scroll in (0, 900):
        page.evaluate("s => window.scrollTo(0, s)", scroll)
        page.wait_for_timeout(100)
        if page.evaluate("!document.getElementById('shared-filter-bar').classList.contains('expanded')"):
            page.click("#shared-filter-summary")
            page.wait_for_timeout(100)
        btn = page.locator("#shared-build-toggle")
        if not btn.is_visible():
            rep.skip(group, "the Build dropdown is not shown on this view")
            return
        btn.click()
        page.wait_for_timeout(150)
        r = page.evaluate("(() => { const r = document.getElementById('shared-build-toggle').getBoundingClientRect(); return [r.left, r.top, r.right, r.bottom]; })()")
        res = inspect(page, {"rects": [r], "pts": []})
        res = [x for x in res if x["kind"] == "filter-dropdown"]
        if not res:
            rep.skip(group, "the Build dropdown did not open")
        else:
            rep.case(page, size, who, group, f"Build dropdown, page scrolled {scroll}px", [(x["kind"], x["rect"], x["probs"]) for x in res])
        page.keyboard.press("Escape")
        if page.locator("#shared-build-panel").is_visible():
            btn.click()
    page.evaluate("window.scrollTo(0, 0)")
    if page.evaluate("document.getElementById('shared-filter-bar').classList.contains('expanded')"):
        page.click("#shared-filter-summary")


def check_seeds_dropdown(page, rep, size, who):
    group = "seeds-dropdown"
    if not rep.wants(group):
        return
    inp = page.locator("#seeds-card-input")
    if not inp.is_visible():
        rep.skip(group, "the seed search box is not shown")
        return
    inp.click()
    inp.fill("a")
    page.wait_for_timeout(250)
    r = page.evaluate("(() => { const r = document.getElementById('seeds-card-input').getBoundingClientRect(); return [r.left, r.top, r.right, r.bottom]; })()")
    res = [x for x in inspect(page, {"rects": [r], "pts": []}) if x["kind"] == "seeds-dropdown"]
    if res:
        rep.case(page, size, who, group, "card search suggestions", [(x["kind"], x["rect"], x["probs"]) for x in res])
    else:
        rep.skip(group, "typing in the seed search showed no suggestions")
    inp.fill("")
    page.keyboard.press("Escape")


def check_pb_pop(page, rep, size, who):
    group = "pb-pop"
    if not rep.wants(group):
        return
    goto_hash(page, "overview", 800)
    trig = page.locator("#personal-bests-cards .pb-pop-trigger:visible")
    if not trig.count():
        rep.skip(group, "tap pop-over, its triggers exist at phone widths only (window of 800px or less)")
        return
    for k in sorted({0, trig.count() - 1}):
        trig.nth(k).scroll_into_view_if_needed()
        trig.nth(k).click()
        page.wait_for_timeout(150)
        r = trig.nth(k).evaluate("e => { const r = e.getBoundingClientRect(); return [r.left, r.top, r.right, r.bottom]; }")
        res = [x for x in inspect(page, {"rects": [r], "pts": []}) if x["kind"] == "pb-pop"]
        rep.case(page, size, who, group, f"personal best cell #{k + 1}", [(x["kind"], x["rect"], x["probs"]) for x in res] or [("pb-pop", "", [])])
        page.keyboard.press("Escape")


def run_size(base, slug, runs, size, shots, verbose, only, dpr=1):
    """One window size, in its own browser (sizes run side by side, one process each)."""
    from playwright.sync_api import sync_playwright
    # Browsers started together now and then stall (a profile that never finishes loading, a page that
    # crashes): such a window is thrown away and checked again from the start in a fresh browser.
    with sync_playwright() as p:
        for attempt in range(1, 4):
            rep = Report(shots, verbose, only)
            browser = p.chromium.launch()
            try:
                errors = []
                ctx = new_context(browser, size[0], size[1], dpr)
                page = ctx.new_page()
                page.on("pageerror", lambda e: errors.append(str(e)))
                page.set_default_timeout(20000)
                load_profile(page, base, slug, 25000)
                if rep.wants_any(RUN_VIEW_KINDS):
                    for who in ("solo", "multi"):
                        check_run_view(page, rep, size, who, runs[who], runs[who]["ts"])
                check_profile_pages(page, rep, size)
                ctx.close()
                if errors:   # the site's own script errors: worth a look, but not a pop-up case
                    rep.notes.append(f"NOTE {size[0]}x{size[1]} script error while checking: {errors[0][:200]}")
                break
            except Exception:
                if attempt == 3:
                    raise
            finally:
                browser.close()
    return {"cases": rep.cases, "failed": rep.failed, "fails": rep.fails, "passes": rep.passes, "notes": rep.notes,
            "skipped": rep.skipped, "groups_run": sorted(rep.groups_run)}


def main():
    ap = argparse.ArgumentParser(description="Check every pop-up box of the site in a real browser (local only).")
    ap.add_argument("--base", help="use this already running local server (localhost / 127.0.0.1 only)")
    ap.add_argument("--profile", help="profile slug (default: first local profile with a solo and a multiplayer run)")
    ap.add_argument("--sizes", help=f"window sizes, WxH[@scale] (default {DEFAULT_SIZES}, the 1.25-scale 1600x790 case and 780x800 for the pb-pop)")
    ap.add_argument("--only", action="append", help="only kinds whose name contains this (repeatable)")
    ap.add_argument("--shots", type=Path, help="folder for a screenshot of each failing case")
    ap.add_argument("-v", "--verbose", action="store_true", help="list passing cases too")
    args = ap.parse_args()

    sizes = parse_sizes(args.sizes or DEFAULT_SIZES)
    if args.base:
        host = urlsplit(args.base).hostname
        if host not in ("localhost", "127.0.0.1"):
            sys.exit(f"check_popups: refusing {args.base}: only localhost / 127.0.0.1 is allowed")
    if not (ROOT / "dist" / "index.html").exists():
        print("check_popups: no dist/ here; run python build_site.py first", file=sys.stderr)
        return 2
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        print("check_popups: Playwright is missing (use infra/.venv/Scripts/python)", file=sys.stderr)
        return 2

    started = time.time()
    proc = None
    results = []
    try:
        if args.base:
            base = args.base.rstrip("/")
        else:
            proc, base = start_server()
        with sync_playwright() as p:
            browser = p.chromium.launch()
            try:
                slug, runs = choose_profile(browser, base, args.profile)
            finally:
                browser.close()
        print(f"check_popups: profile {slug}, solo run {runs['solo']['ts']} ({runs['solo']['n']} floors), "
              f"multiplayer run {runs['multi']['ts']} ({runs['multi']['n']} floors)", file=sys.stderr)
        jobs = [((w, h, d), args.only) for w, h, d in sizes]
        if not args.sizes:   # the default run adds the 125% case and the phone-width pop-over
            for w, h, dpr, kinds in EXTRA_CASES:
                if not args.only:
                    jobs.append(((w, h, dpr), kinds))
                elif any(u in k or k in u for u in args.only for k in kinds):
                    jobs.append(((w, h, dpr), args.only))
        # Three browsers at a time: five loading the profile together starved each other (timeouts, crashed pages).
        with concurrent.futures.ProcessPoolExecutor(max_workers=min(len(jobs), 3)) as pool:
            futures = [pool.submit(run_size, base, slug, runs, size, args.shots, args.verbose, only, size[2]) for size, only in jobs]
            results = [f.result() for f in futures]
    except Exception as exc:   # the browser or the server failed: no verdict, so not a pass
        print(f"check_popups: could not finish ({type(exc).__name__}): {str(exc).splitlines()[0][:300]}", file=sys.stderr)
        return 2
    finally:
        stop_server(proc)

    cases = sum(r["cases"] for r in results)
    failed = sum(r["failed"] for r in results)
    groups_run = {g for r in results for g in r["groups_run"]}
    skipped = {}
    for r in results:
        for g, why in r["skipped"].items():
            skipped.setdefault(g, why)
    skipped["act-map-large"] = "the enlarged Act map is a modal overlay, not a hover pop-up"
    skipped = {g: w for g, w in skipped.items() if g not in groups_run or g == "details"}
    for r in results:
        for line in r["fails"]:
            print(line)
    if args.verbose:
        for r in results:
            for line in r["passes"]:
                print(line)
    for r in results:
        for line in r["notes"]:
            print(line)
    for group, why in sorted(skipped.items()):
        print(f"SKIPPED {group}: {why}")
    print(f"check_popups: {cases} cases, {failed} failed, {len(skipped)} skipped ({time.time() - started:.0f} s)")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
