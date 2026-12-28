"""A desktop window under 500px tall keeps the desktop header and Feedback button; phones get the compact ones.

    python build_site.py
    python tools/browser_checks/test_short_window.py

Set SHORT_WINDOW_BASE to the URL of a preview of an older build to also require the 1280x450 header and
Feedback button to match it exactly. SMS_LOCAL_USERS points at synced profiles; SHORT_WINDOW_PLAYER picks one.
"""
import os
import sys
from pathlib import Path

from playwright.sync_api import sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from preview_server import start_server, stop_server   # noqa: E402

PLAYER = os.environ.get("SHORT_WINDOW_PLAYER", "splitswigs")
MEASURE = """() => {
  const root = document.getElementById('gamma-feedback').shadowRoot;
  const one = (e) => {
    const r = e.getBoundingClientRect(), s = getComputedStyle(e);
    return {box: [r.x, r.y, r.width, r.height].map(Math.round), display: s.display, position: s.position,
            padding: s.padding, margin: s.margin, areas: s.gridTemplateAreas, clip: s.clipPath, radius: s.borderRadius};
  };
  const q = s => document.querySelector(s) && one(document.querySelector(s));
  return {nav: q('.site-nav'), brand: q('.site-brand'), browse: q('.site-browse'), links: q('.site-links'),
          more: q('.site-more-btn'), copy: q('.site-more-menu .site-link-browse'), tabs: q('.site-nav .page-tabs'),
          head: q('#player-head'), launcher: one(root.getElementById('launcher')),
          label: one(root.getElementById('launcher-label')),
          coarse: matchMedia('(pointer: coarse)').matches};
}"""


def measure(browser, base, width, height, **options):
    context = browser.new_context(viewport={"width": width, "height": height}, reduced_motion="reduce", **options)
    page = context.new_page()
    page.goto(f"{base}/u/{PLAYER}")
    page.wait_for_selector("#player-head.band-profile h1", timeout=60000)
    page.wait_for_function("document.getElementById('gamma-feedback')?.shadowRoot?.getElementById('launcher')")
    page.wait_for_load_state("networkidle")
    result = page.evaluate(MEASURE)
    # With the menu open: which copies of the browse links a visitor can see in it.
    page.click(".site-more-btn")
    page.wait_for_selector(".site-more-btn[aria-expanded='true']")
    copies = page.locator(".site-more-menu .site-link-browse:visible")
    result["open_copies"] = sorted(copies.evaluate_all("es => es.map(e => e.getAttribute('href'))"))
    context.close()
    return result


def assert_phone(m):
    assert m["browse"]["display"] == "none", m["browse"]
    assert m["open_copies"] == ["/hall-of-fame", "/op-runs", "/players"], m["open_copies"]
    assert '"brand brand right" "tabs tabs tabs"' == m["nav"]["areas"], m["nav"]
    assert m["launcher"]["box"][2:] == [26, 44], m["launcher"]
    assert m["label"]["box"][2:] == [1, 1], m["label"]


def menu_fits(browser, base, width, height):
    """A sideways phone shorter than the menu: the open menu ends inside the window, and scrolled to its end the
    GitHub link is wholly on screen and is what a tap there hits."""
    context = browser.new_context(viewport={"width": width, "height": height}, reduced_motion="reduce",
                                  has_touch=True, is_mobile=True)
    page = context.new_page()
    page.goto(f"{base}/u/{PLAYER}")
    page.wait_for_selector("#player-head.band-profile h1", timeout=60000)
    page.wait_for_selector(".site-nav.has-tabs")
    page.wait_for_load_state("networkidle")
    page.click(".site-more-btn")
    page.wait_for_selector(".site-more-btn[aria-expanded='true']")
    got = page.evaluate("""() => {
      const menu = document.querySelector('.site-more-menu'), link = menu.querySelector('.site-link-github');
      menu.scrollTop = menu.scrollHeight;
      const m = menu.getBoundingClientRect(), r = link.getBoundingClientRect();
      const hit = document.elementFromPoint(r.x + r.width / 2, r.y + r.height / 2);
      return {menu: [m.top, m.bottom], link: [r.top, r.bottom], height: r.height, tap: link.contains(hit),
              window: innerHeight};
    }""")
    assert got["menu"][1] <= got["window"], got
    assert got["link"][0] >= got["menu"][0] and got["link"][1] <= got["window"], got
    assert got["height"] >= 44 and got["tap"], got
    context.close()


def main():
    server, base = start_server()
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch()
            desk = measure(browser, base, 1280, 450)
            assert not desk["coarse"]
            assert desk["browse"]["display"] != "none" and "browse" in desk["nav"]["areas"], desk["nav"]
            assert desk["copy"]["display"] == "none", desk["copy"]
            assert desk["open_copies"] == [], desk["open_copies"]
            assert desk["launcher"]["box"][2] > 44 and desk["label"]["box"][2] > 1, desk["launcher"]
            older = os.environ.get("SHORT_WINDOW_BASE")
            if older:
                was = measure(browser, older.rstrip("/"), 1280, 450)
                # The menu's browse copies are new (hidden here, asserted above), so an older build has none. A short
                # window uses the narrow layout, whose Menu button and the links beside it differ from "More".
                same = [k for k in desk if k not in ("copy", "open_copies", "more", "links")]
                assert all(desk[k] == was[k] for k in same), {k: (was[k], desk[k]) for k in same if desk[k] != was[k]}
                print("1280x450 matches", older)
            print("ok: 1280x450 mouse keeps the desktop header and Feedback")
            phone = measure(browser, base, 844, 390, has_touch=True, is_mobile=True)
            assert phone["coarse"]
            assert_phone(phone)
            print("ok: 844x390 touch gets the phone header and pencil")
            for height in (390, 340):
                menu_fits(browser, base, 844, height)
                print(f"ok: 844x{height} the open menu fits and its GitHub link can be tapped")
            narrow = measure(browser, base, 650, 800)
            assert not narrow["coarse"]
            assert_phone(narrow)
            print("ok: 650x800 mouse gets the phone versions")
            browser.close()
    finally:
        stop_server(server)


if __name__ == "__main__":
    main()
