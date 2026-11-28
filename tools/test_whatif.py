"""Check the What if panel on desktop and mobile.

Run with infra/.venv/Scripts/python tools/test_whatif.py
Requires tools/serve_site.py on port 8123 and synced local profiles.
"""
from pathlib import Path
from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[1]
BASE = "http://127.0.0.1:8123"
PROFILE = "splitswigs"

# A run whose deepest branch both swaps a reward and buys at a shop, so the
# panel's two row shapes and its prices are exercised. Chosen from the loaded
# profile rather than pinned, so the test follows the synced fixtures.
PICK_RUN = """() => {
  for (const run of DATA.runsData) {
    if (!run.timeline) continue;
    let branches;
    try { branches = whatIfBranches(run); } catch (err) { continue; }
    if (branches.length < 2) continue;
    const top = branches[0];
    if (!top.log.some(e => e.kind === 'shop') || !top.log.some(e => e.kind === 'reward')) continue;
    return { ts: run.ts, names: branches.map(b => b.name) };
  }
  return null;
}"""


def main():
    with sync_playwright() as p:
        cases = [("desktop-1920", "chromium", {"viewport": {"width": 1920, "height": 1080}}),
                 ("iphone-16-portrait", "webkit", p.devices.get("iPhone 16") or {"viewport": {"width": 393, "height": 852}, "has_touch": True}),
                 ("iphone-16-landscape", "webkit", p.devices.get("iPhone 16 landscape") or {"viewport": {"width": 852, "height": 393}, "has_touch": True})]
        for name, engine, device in cases:
            browser = getattr(p, engine).launch()
            page = browser.new_page(**device)
            page.set_default_timeout(120000)
            errors = []
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.goto(f"{BASE}/u/{PROFILE}")
            page.wait_for_function("() => typeof whatIfBranches === 'function' && !!DATA.archetypes")

            run = page.evaluate(PICK_RUN)
            assert run, "no run with a shop-and-reward branch in the local fixtures"
            page.evaluate(f"jumpToRun({run['ts']})")
            page.wait_for_selector("#detail-whatif .whatif-box")

            nav = page.locator('[data-section="detail-whatif"]')
            assert nav.is_visible()
            assert "What if" in page.locator("#detail-whatif .whatif-box > h2").inner_text()

            # Every path starts closed: one summary line each, three at most before "more".
            paths = page.locator("#detail-whatif .whatif-paths > .whatif-path")
            assert 1 <= paths.count() <= 3, paths.count()
            assert page.locator("#detail-whatif .whatif-path[open]").count() == 0
            assert page.locator("#detail-whatif .whatif-path-body > *").count() == 0
            first = paths.first
            assert run["names"][0] in first.locator(":scope > summary").inner_text()
            assert "changed" in first.locator(":scope > summary").inner_text()
            closed_height = page.locator("#detail-whatif .whatif-box").bounding_box()["height"]
            assert closed_height < 400, closed_height

            # Opening a path shows the deck it ends with first; the floors stay under How.
            first.locator(":scope > summary").click()
            body = first.locator(".whatif-path-body")
            # The body is filled on the toggle event, which fires just after the click.
            body.locator(".synergy-explorer").wait_for()
            assert body.locator(".whatif-diff").count() == 1
            assert body.locator(".synergy-explorer").count() == 1
            # Only the path's own synergy: the others have their own paths.
            path_name = first.locator(".whatif-path-name").inner_text()
            groups = body.locator(".synergy-group-title").evaluate_all("els => els.map(e => e.firstChild.textContent.trim())")
            assert groups == [path_name], (path_name, groups)
            how = body.locator(".whatif-how")
            assert how.evaluate("el => !el.open")
            order = body.evaluate("el => ['whatif-diff','synergy-explorer','whatif-how'].map(c => [...el.querySelectorAll('*')].findIndex(n => n.classList.contains(c)))")
            assert order == sorted(order) and min(order) >= 0, order

            # The diff: your deck (dimmed) beside the path's (not), copies grouped as xN.
            lanes = body.evaluate("""el => [...el.querySelectorAll('.whatif-lane')].map(l => ({
              label: l.querySelector('.synergy-lane-label').textContent,
              names: [...l.querySelectorAll('.whatif-face')].map(f => f.dataset.cardPop + (f.dataset.cardPopUp || '')),
              dim: [...l.querySelectorAll('.whatif-face')].map(f => f.classList.contains('whatif-face-dim')),
              top: l.getBoundingClientRect().top }))""")
            assert lanes, "diff has no lanes"
            for lane in lanes:
                assert len(lane["names"]) == len(set(lane["names"])), lane
                want_dim = lane["label"].startswith("What you took")
                assert all(d == want_dim for d in lane["dim"]), lane
            if len(lanes) == 2 and page.evaluate("innerWidth") > 600:
                assert abs(lanes[0]["top"] - lanes[1]["top"]) < 2, "lanes should sit side by side"

            # How lists one line per changed floor: what the run did, then this path.
            how.locator(":scope > summary").click()
            lines = how.locator(".whatif-line")
            assert lines.count() >= 1
            assert lines.filter(has=page.locator(".whatif-kind", has_text="Reward")).count() >= 1
            shop = lines.filter(has=page.locator(".whatif-kind", has_text="Shop")).first
            prices = shop.locator(".whatif-gold").evaluate_all("els => els.map(e => parseInt(e.textContent, 10))")
            assert prices and all(p > 0 for p in prices), prices
            assert how.locator(".whatif-name").count() >= 1
            # Column headers line up over their columns on every viewport.
            lefts = how.evaluate("""el => {
              const x = n => Math.round(n.getBoundingClientRect().left);
              const head = el.querySelector('.whatif-line-head').children;
              const row = el.querySelector('.whatif-line:not(.whatif-line-head)');
              return [[x(head[0]), x(row.querySelector('.whatif-floor'))], [x(head[1]), x(row.querySelector('.whatif-was'))], [x(head[3]), x(row.querySelector('.whatif-now'))]];
            }""")
            assert all(a == b for a, b in lefts), lefts

            # Faces are real art, not the missing-art placeholder.
            body.locator("img").evaluate_all("imgs => imgs.forEach(img => img.loading = 'eager')")
            page.wait_for_function("Array.from(document.querySelectorAll('#detail-whatif .whatif-path-body img')).every(img => img.complete && img.naturalWidth > 0)")

            # A second path opens on its own and fills its body; closing keeps the other.
            if paths.count() >= 2:
                paths.nth(1).locator(":scope > summary").click()
                paths.nth(1).locator(".whatif-diff").wait_for()
                assert paths.nth(1).locator(".whatif-diff").count() == 1
                assert page.locator("#detail-whatif .whatif-path[open]").count() == 2

            # Paths past the third sit under a closed "more" list.
            more = page.locator("#detail-whatif .whatif-more")
            if more.count():
                assert more.evaluate("el => !el.open")
                more.locator(":scope > summary").click()
                extra = more.locator(".whatif-path").first
                extra.locator(":scope > summary").click()
                extra.locator(".synergy-explorer").wait_for()
                assert extra.locator(".synergy-explorer").count() == 1

            # Open paths survive a re-render (as the party toggle does).
            open_names = page.locator("#detail-whatif .whatif-path[open]").evaluate_all("els => els.map(e => e.dataset.whatif)")
            page.evaluate("renderDetailWhatIf(detailShownRun)")
            assert page.locator("#detail-whatif .whatif-path[open]").evaluate_all("els => els.map(e => e.dataset.whatif)") == open_names

            # Nothing here pushes the page sideways on a phone.
            assert page.locator("#detail-whatif *").evaluate_all(
                "els => els.every(el => el.getBoundingClientRect().right <= window.innerWidth + 1)")

            # A run with no recorded choices offers no paths at all.
            assert page.evaluate("whatIfBranches({ ts: 0, char: 'IRONCLAD', timeline: [], finalDeck: [] }).length") == 0
            assert not errors, errors
            print(f"{name}: closed paths, deck change first, floors under How, prices and re-render passed.")
            page.close()
            browser.close()


if __name__ == "__main__":
    main()
