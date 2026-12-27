"""No sticky header is painted over by what scrolls under it, on a phone and a desktop.

Scrolls each header a step at a time and hit-tests points across it: every point must land on the header or a
descendant. Starts its own preview of the built dist/ (run build_site.py first):

    SMS_LOCAL_USERS=<local_data/users> python tools/browser_checks/test_sticky_headers.py [slug]
"""
import sys
from pathlib import Path
from playwright.sync_api import sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from preview_server import start_server, stop_server

SLUG = sys.argv[1] if len(sys.argv) > 1 else "splitswigs"
PROFILE = f"/u/{SLUG}"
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
VIEWPORTS = {"phone": {"viewport": {"width": 390, "height": 844}, "has_touch": True, "is_mobile": True},
             "desktop": {"viewport": {"width": 1920, "height": 1080}}}

# Scrolls the header's own scroll box if it has one, else the page, and hit-tests after each step.
PROBE = """async sel => {
  const head = [...document.querySelectorAll(sel)].find(e => e.getClientRects().length);
  if (!head) return {state: 'hidden'};
  let box = head.parentElement;
  while (box && box !== document.body && !(/auto|scroll/.test(getComputedStyle(box).overflowY) && box.scrollHeight > box.clientHeight + 4)) box = box.parentElement;
  const own = box && box !== document.body && box !== document.documentElement;
  const stuck = head.matches('thead') && getComputedStyle(head).position !== 'sticky' ? head.querySelector('th') : head;
  if (getComputedStyle(stuck).position !== 'sticky') return {state: 'not sticky here'};
  const frame = () => new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)));
  if (own) box.scrollIntoView({block: 'center', behavior: 'instant'}); else { head.scrollIntoView({block: 'start', behavior: 'instant'}); }
  await frame();
  const start = own ? 0 : scrollY;
  let points = 0;
  for (let d = 0; d <= 400; d += 9) {
    if (own) box.scrollTop = d; else scrollTo({top: start + d, behavior: 'instant'});
    await frame();
    let r = stuck.getBoundingClientRect();
    // Only a header held away from its natural place has content scrolling under it.
    stuck.style.position = 'static';
    const natural = stuck.getBoundingClientRect().top;
    stuck.style.position = '';
    r = stuck.getBoundingClientRect();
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


def main():
    proc, base = start_server()
    failed = []
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch()
            for device, opts in VIEWPORTS.items():
                for name, path, sel in HEADERS:
                    page = browser.new_page(**opts)
                    page.goto(base + path, wait_until="networkidle")
                    try:
                        page.wait_for_selector(sel, state="attached", timeout=10000)
                        page.wait_for_timeout(500)
                        if path.endswith("#detail") and name != "run list":
                            page.locator(".detail-run-item").first.click()
                            page.wait_for_timeout(1500)
                        result = page.evaluate(PROBE, sel)
                    except Exception as exc:
                        result = {"state": "error", "why": str(exc).splitlines()[0]}
                    print(f"{device:8}{name:16}{result}", flush=True)
                    if result["state"] in ("covered", "error"):
                        failed.append(f"{device} {name}")
                    page.close()
            browser.close()
    finally:
        stop_server(proc)
    if failed:
        sys.exit("FAILED: " + ", ".join(failed))
    print("ok")


if __name__ == "__main__":
    main()
