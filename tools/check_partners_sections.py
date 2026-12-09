"""
Browser check for the Partners team page (local only: it starts its own preview server).

    python tools/check_partners_sections.py [--teams 2,3,4] [-v]

Needs a built dist/ (python build_site.py; exit 2 without one), Playwright (infra/.venv) and synced local
profiles (local_data/users, or SMS_LOCAL_USERS). Opens the local team of 2, 3 and 4 players with the most
linked runs (tools/partners_pages.py) and checks:

  1. Sections: every panel in PARTNERS_PANELS (js/partners.js) has its heading on the page, and no panel
     is drawn that the list does not name. A panel is never left out for lack of data.
  2. Controls: every button / pill that is not a link (and every select, input or segmented-control
     button) in the Partners view, "Show all" included, changes the rendered text of its panel when
     clicked. A control with no visible effect fails, named by its label.

Output: one line per failure,
  FAIL <N>-player <team>: panel "<heading>" is missing
  FAIL <N>-player <team>: control "<label>" in "<panel>" changed nothing
then `check_partners_sections: ...`; exit 1 on a failure, 2 when it cannot run.
"""
import argparse
import sys
import time

import partners_pages as pp

CONTROLS = ("#partners-box button, #partners-box [role=button], #partners-box select, #partners-box input, "
            "#partners-box .pill:not(a), #partners-box .roster-seg > *:not(a)")

PANEL_JS = """() => [...document.querySelectorAll('#partners-box h2:not(.partners-head)')].map(h => h.textContent.trim())"""

# Controls in document order: label, the panel's heading and its text; the index is stable until a click re-renders.
CONTROL_JS = """([sel, i]) => {
  const els = [...document.querySelectorAll(sel)].filter(e => !e.disabled && e.getClientRects().length);
  if (i === null) return els.length;
  const el = els[i];
  if (!el) return null;
  const panel = el.closest('section') || document.getElementById('partners-box');
  const h = panel.querySelector('h2');
  return { label: (el.textContent || el.getAttribute('aria-label') || el.value || el.tagName).trim(),
           panel: h ? h.textContent.trim() : '(page)' };
}"""

PANEL_TEXT_JS = """title => {
  const secs = [...document.querySelectorAll('#partners-box section')];
  const s = secs.find(x => (x.querySelector('h2')?.textContent.trim() || '(page)') === title);
  return s ? s.innerText : '';
}"""


def main():
    ap = argparse.ArgumentParser(description="Partners team page: every panel present, every control does something.")
    ap.add_argument("--teams", default="2,3,4", help="team sizes to open (default 2,3,4)")
    ap.add_argument("-v", "--verbose", action="store_true")
    args = ap.parse_args()
    if not (pp.ROOT / "dist" / "index.html").exists():
        print("check_partners_sections: no dist/ here; run python build_site.py first", file=sys.stderr)
        return 2
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        print("check_partners_sections: Playwright is missing (use infra/.venv/Scripts/python)", file=sys.stderr)
        return 2
    sizes = {int(s) for s in args.teams.split(",")}
    teams = [t for t in pp.team_pages() if t["size"] in sizes]
    panels = pp.canonical_panels()
    started = time.time()
    fails, controls_seen = [], 0
    proc = None
    try:
        proc, base = pp.start_server()
        with sync_playwright() as p:
            browser = p.chromium.launch()
            try:
                page = browser.new_context(viewport={"width": 1600, "height": 900}).new_page()
                for t in teams:
                    who = f"{t['size']}-player {t['owner']}+{t['key']}"
                    if not pp.open_team(page, base, t, timeout=30000):
                        fails.append(f"FAIL {who}: the page did not draw (no header within 30 s)")
                        continue
                    headings = page.evaluate(PANEL_JS)
                    for key, title in panels.items():
                        if title not in headings:
                            fails.append(f'FAIL {who}: panel "{title}" is missing')
                    for h in headings:
                        if h not in panels.values():
                            fails.append(f'FAIL {who}: panel "{h}" is not in PARTNERS_PANELS')
                    n = page.evaluate(CONTROL_JS, [CONTROLS, None])
                    for i in range(n):
                        info = page.evaluate(CONTROL_JS, [CONTROLS, i])
                        if not info:
                            continue
                        controls_seen += 1
                        before = page.evaluate(PANEL_TEXT_JS, info["panel"])
                        page.locator(CONTROLS).filter(visible=True).nth(i).click()
                        page.wait_for_timeout(250)
                        after = page.evaluate(PANEL_TEXT_JS, info["panel"])
                        if after == before:
                            fails.append(f'FAIL {who}: control "{info["label"]}" in "{info["panel"]}" changed nothing')
                        elif args.verbose:
                            print(f'ok {who}: control "{info["label"]}" changed "{info["panel"]}"')
                    if args.verbose:
                        print(f"ok {who}: {len(headings)} panels, {n} controls")
            finally:
                browser.close()
    finally:
        pp.stop_server(proc)
    if not controls_seen:
        fails.append("FAIL no control found on any team page (expected at least a Show all pill)")
    print("\n".join(fails))
    print(f"check_partners_sections: {len(teams)} teams, {controls_seen} controls, {len(fails)} failed, {time.time() - started:.0f} s")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
