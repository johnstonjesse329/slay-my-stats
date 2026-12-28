"""No sticky header is painted over by what scrolls under it, on a phone, a tablet and a desktop.

Two probes per header, phone, tablet and desktop side by side, Cards and Relics with the All players columns:
  - hit test: scrolls a step at a time and hit-tests points across the header; every point must land on the
    header or a descendant.
  - pixels: paints everything after the header magenta and screenshots from the top of its scroll box (or the
    bottom of the sticky site nav) down to the header's bottom, then again with that content hidden. A pixel
    that differs is a row showing above or through the header. The painted rows must also show in a band under
    the header, or the header is hiding them. Table heads and control rows only.

Starts its own preview of the built dist/ (run build_site.py first) unless --base-url names a running one:

    SMS_LOCAL_USERS=<local_data/users> python tools/browser_checks/test_sticky_headers.py [slug]
        [--engine chromium|webkit] [--base-url http://127.0.0.1:8090]
"""
import argparse
import io
import sys
import threading
from pathlib import Path
from PIL import Image, ImageChops
from playwright.sync_api import sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from preview_server import start_server, stop_server

ARGS = argparse.ArgumentParser()
ARGS.add_argument("slug", nargs="?", default="splitswigs")
ARGS.add_argument("--engine", choices=("chromium", "webkit"), default="chromium")
ARGS.add_argument("--base-url")
ARGS = ARGS.parse_args()
PROFILE = f"/u/{ARGS.slug}"
HEADERS = [  # name, path, selector
    ("run list", PROFILE + "#detail", ".detail-run-header-row"),
    ("personal bests", PROFILE + "#overview", ".pb-table thead"),
    ("favourite cards", PROFILE + "#cards", ".fav-card-table thead"),
    ("cards", PROFILE + "#cards", "#cards-table-main thead"),
    ("seeds", PROFILE + "#seeds", "#seeds-table thead"),
    ("relics", PROFILE + "#relics", "#relics-table thead"),
    ("act picker", PROFILE + "#detail", "#detail-keep-actpick"),
    ("floor controls", PROFILE + "#detail", ".detail-floor-controls"),
    ("roster", "/players", ".roster-controls"),
    ("OP runs filters", "/op-runs", ".roster-controls"),
]
NOT_HEADS = {"act picker", "floor controls"}   # no pixel probe: they are not table heads or control rows
# The headers that have to stick at each viewport; for these, not sticking is a failure. Seeds is not listed
# for the tablet: between 700 and 1000px its head does not stick on origin/main either. Favourite cards is not
# listed for the phone: its headings scroll away with the page there.
TABLES = {"run list", "personal bests", "favourite cards", "cards", "seeds", "relics"}
MUST_STICK = {"phone": TABLES - {"favourite cards"} | {"floor controls"},
              "tablet": TABLES - {"seeds"} | {"roster", "OP runs filters"},
              "desktop": TABLES | {"roster", "OP runs filters"}}
# No is_mobile on the tablet: the run page is wider than 768px, and Chromium then zooms and misplaces screenshots.
VIEWPORTS = {"tablet": {"viewport": {"width": 768, "height": 1024}, "has_touch": True, "device_scale_factor": 2},
             "phone": {"viewport": {"width": 390, "height": 844}, "has_touch": True, "is_mobile": True,
                       "device_scale_factor": 3},
             "desktop": {"viewport": {"width": 1920, "height": 1080}}}

# Scrolls the header's own scroll box if it has one, else the page, and hit-tests after each step.
PROBE = """async sel => {
  const head = [...document.querySelectorAll(sel)].find(e => e.getClientRects().length);
  if (!head) return {state: 'hidden'};
  let box = head.parentElement;
  while (box && box !== document.body && !(/auto|scroll/.test(getComputedStyle(box).overflowY) && box.scrollHeight > box.clientHeight + 4)) box = box.parentElement;
  const own = box && box !== document.body && box !== document.documentElement;
  if (getComputedStyle(head).position !== 'sticky') return {state: 'not sticky here'};
  const frame = () => new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)));
  if (own) box.scrollIntoView({block: 'center', behavior: 'instant'}); else { head.scrollIntoView({block: 'start', behavior: 'instant'}); }
  await frame();
  const start = own ? 0 : scrollY;
  let points = 0;
  for (let d = 0; d <= 400; d += 9) {
    if (own) box.scrollTop = d; else scrollTo({top: start + d, behavior: 'instant'});
    await frame();
    let r = head.getBoundingClientRect();
    // Only a header held away from its natural place has content scrolling under it.
    head.style.position = 'static';
    const natural = head.getBoundingClientRect().top;
    head.style.position = '';
    r = head.getBoundingClientRect();
    if (natural > r.top - 1) continue;
    let left = Math.max(r.left + 6, 1), right = Math.min(r.right - 6, innerWidth - 1);
    for (let a = head.parentElement; a && a !== document.body; a = a.parentElement) {   // a sideways scroll box clips it
      if (getComputedStyle(a).overflowX === 'visible') continue;
      const c = a.getBoundingClientRect();
      left = Math.max(left, c.left + 6);
      right = Math.min(right, c.right - 6);
    }
    for (const f of [0.25, 0.5, 0.75]) {
      const y = r.top + r.height * f;
      if (y < 0 || y >= innerHeight) continue;
      for (let x = left; x <= right; x += 7) {
        const hit = document.elementFromPoint(x, y);
        points++;
        if (!hit || !head.contains(hit)) return {state: 'covered', by: hit ? hit.tagName + '.' + hit.className + ' #' + hit.id : 'nothing', scrolled: d, x: Math.round(x), y: Math.round(y)};
      }
    }
  }
  return points ? {state: 'ok', points} : {state: 'never stuck on screen'};
}"""


# Marks what follows the header and scrolls the header to where it sticks.
SETUP = """sel => {
  const head = [...document.querySelectorAll(sel)].find(e => e.getClientRects().length);
  let box = head.parentElement;
  while (box && box !== document.body && !(/auto|scroll/.test(getComputedStyle(box).overflowY) && box.scrollHeight > box.clientHeight + 4)) box = box.parentElement;
  const own = box && box !== document.body && box !== document.documentElement;
  for (let n = head.nextElementSibling; n; n = n.nextElementSibling) n.setAttribute('data-under', '');
  const style = document.createElement('style');
  style.textContent = `.under-paint [data-under], .under-paint [data-under] * { background: #f0f !important; color: #f0f !important }
    .under-hide [data-under], .under-hide [data-under] * { visibility: hidden !important }
    * { transition: none !important; animation: none !important }`;
  document.head.append(style);
  // From the top: scrollIntoView does not move for a head that an earlier probe left stuck.
  if (own) box.scrollTop = 0;
  scrollTo({top: 0, behavior: 'instant'});
  (own ? box : head).scrollIntoView({block: own ? 'center' : 'start', behavior: 'instant'});
  window.probe = {head, style, box: own ? box : null, start: own ? 0 : scrollY, top: parseFloat(getComputedStyle(head).top)};
}"""

# Scrolls to d with the header nudged, paints or hides what is under it, and returns the strip over the header
# to compare and the band under it where rows must show.
SHOW = """async ([d, nudge, mode]) => {
  const {head, box, start, top} = window.probe, classes = document.documentElement.classList;
  classes.remove('under-paint', 'under-hide');
  classes.add(mode);
  head.style.top = top + nudge + 'px';
  if (box) box.scrollTop = d; else scrollTo({top: start + d, behavior: 'instant'});
  await new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)));
  const h = head.getBoundingClientRect(), b = box && box.getBoundingClientRect();
  const nav = document.querySelector('.site-nav');
  const y0 = b ? b.top : nav && getComputedStyle(nav).position === 'sticky' ? Math.ceil(nav.getBoundingClientRect().bottom) : 0;   // whole pixel: the frosted nav shows rows by design
  const x0 = Math.max(h.left, b ? b.left : 0, 0) + 14, x1 = Math.min(h.right, b ? b.right : innerWidth, innerWidth) - 14;
  const top2 = Math.max(y0, 0), under = Math.max(h.bottom, top2), floor = Math.min(b ? b.bottom : innerHeight, innerHeight);
  return {strip: {x: x0, y: top2, width: x1 - x0, height: Math.min(h.bottom - 1.5, innerHeight) - top2},
          // No band once the header has scrolled off the top (only a head that does not stick can).
          band: {x: x0, y: under, width: x1 - x0, height: h.bottom < top2 ? 0 : Math.min(40, floor - under)}};
}"""

RESTORE = """() => {
  const {head, style} = window.probe;
  head.style.top = '';
  style.remove();
  document.documentElement.classList.remove('under-paint', 'under-hide');
  document.querySelectorAll('[data-under]').forEach(e => e.removeAttribute('data-under'));
}"""


def shot(page, clip):
    return Image.open(io.BytesIO(page.screenshot(clip=clip))).convert("RGB")


def rows_show(page, band):
    """The band under the header has the magenta of the painted rows (little of it where card faces fill it)."""
    image = shot(page, band)
    r, g, b = image.split()
    magenta = ImageChops.multiply(ImageChops.multiply(r.point(lambda v: 255 if v > 200 else 0),
                                                      g.point(lambda v: 255 if v < 60 else 0)),
                                  b.point(lambda v: 255 if v > 200 else 0))
    return magenta.histogram()[255] > image.width * image.height / 50


def pixels(page, sel):
    """Compares the strip over the header with what is under it painted and then hidden."""
    page.evaluate(SETUP, sel)
    shots, bands_seen, hidden_at, leaks = 0, 0, [], []
    # d = 0 is not compared: it proves rows show even under a header that never sticks further down.
    for nudge, d in [(0, 0), (0, 163.35), (0, 190.7), (1, 163.35), (1, 190.7)]:   # 1px down: phone scroll rounding
        where = page.evaluate(SHOW, [d, nudge, "under-paint"])
        clip, band = where["strip"], where["band"]
        if band["width"] > 0 and band["height"] > 0:
            bands_seen += 1
            if not rows_show(page, band):
                hidden_at.append({"nudge": nudge, "scrolled": d})
        if not d or clip["width"] <= 0 or clip["height"] <= 0:
            continue
        # The search row has no strip above it (one would show as a hard block at rest), so nudged 1px down
        # from the very top of the screen it leaves that one row open. Only that row is exempt.
        if nudge and sel == ".roster-controls" and clip["y"] == 0:
            clip = {**clip, "y": 1, "height": clip["height"] - 1}
        painted = shot(page, clip)
        page.evaluate(SHOW, [d, nudge, "under-hide"])
        hidden = shot(page, clip)
        shots += 1
        bands = ImageChops.difference(painted, hidden).split()
        worst = ImageChops.lighter(ImageChops.lighter(bands[0], bands[1]), bands[2])
        box = worst.point(lambda v: 255 if v > 4 else 0).getbbox()
        if box:
            scale = painted.width / clip["width"]
            leaks.append({"nudge": nudge, "scrolled": d, "box": [round(v / scale, 1) for v in box],
                          "strip height": round(clip["height"], 1), "difference": worst.getextrema()[1]})
    page.evaluate(RESTORE)
    if hidden_at or not bands_seen:
        return {"state": "rows hidden", "at": hidden_at[:1], "bands": bands_seen}
    if leaks:
        return {"state": "leak", "shots": f"{len(leaks)}/{shots}", "first": leaks[0]}
    return {"state": "clean", "shots": shots} if shots else {"state": "never stuck on screen"}


def load_all_players(page, path):
    """Cards and Relics carry the All players columns; Cards only counts them with "All card versions"."""
    if path.endswith("#cards"):
        page.wait_for_selector("#cards-since-change", state="attached", timeout=10000)
        page.evaluate("() => { const box = document.getElementById('cards-since-change'); box.checked = false; "
                      "box.dispatchEvent(new Event('change')); }")
    if path.endswith(("#cards", "#relics")):
        page.wait_for_selector(f"#{path.split('#')[1]}-thead .cards-group-all", state="attached", timeout=10000)


def run(device, base, failed):
    """Probes every header at one viewport, on one page per path."""
    try:
        with sync_playwright() as p:
            browser = getattr(p, ARGS.engine).launch()
            pages, clicked = {}, set()
            for name, path, sel in HEADERS:
                try:
                    if path not in pages:
                        pages[path] = browser.new_page(**VIEWPORTS[device])
                        pages[path].goto(base + path, wait_until="networkidle")
                        load_all_players(pages[path], path)
                    page = pages[path]
                    page.wait_for_selector(sel, state="attached", timeout=10000)
                    page.wait_for_timeout(500)
                    if path.endswith("#detail") and name != "run list" and path not in clicked:
                        page.locator(".detail-run-item").first.click()
                        page.wait_for_timeout(1500)
                        clicked.add(path)
                    result = page.evaluate(PROBE, sel)
                    if name in ("cards", "relics"):
                        result["all players"] = page.locator(f"#{name}-thead .cards-group-all").count() == 1
                    if result["state"] == "ok" and name not in NOT_HEADS:
                        result["pixels"] = pixels(page, sel)
                except Exception as exc:
                    result = {"state": "error", "why": str(exc).splitlines()[0]}
                pixel = result.get("pixels", {}).get("state")
                print(f"{ARGS.engine:9}{device:8}{name:16}{result}", flush=True)
                unstuck = result["state"] in ("not sticky here", "hidden", "never stuck on screen")
                if (result["state"] in ("covered", "error") or pixel not in (None, "clean")
                        or (unstuck and name in MUST_STICK[device])):
                    failed.append(f"{device} {name}")
            browser.close()
    except Exception as exc:
        failed.append(f"{device}: {str(exc).splitlines()[0]}")


def main():
    proc, base = (None, ARGS.base_url.rstrip("/")) if ARGS.base_url else start_server()
    failed = []
    try:
        threads = [threading.Thread(target=run, args=(device, base, failed)) for device in VIEWPORTS]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
    finally:
        if proc:
            stop_server(proc)
    if failed:
        sys.exit("FAILED: " + ", ".join(failed))
    print("ok")


if __name__ == "__main__":
    main()
