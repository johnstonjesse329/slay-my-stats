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

            chips = page.locator("#detail-whatif .whatif-pathbar > .whatif-chip")
            assert 1 <= chips.count() <= 3, chips.count()
            pressed = page.locator('#detail-whatif .whatif-chip[aria-pressed="true"]')
            assert pressed.count() == 1
            head = page.locator("#detail-whatif .whatif-head").inner_text()
            assert run["names"][0] in head

            # A reward row shows all three faces and what each side took.
            rows = page.locator("#detail-whatif .whatif-row")
            assert rows.count() >= 1
            reward = rows.filter(has=page.locator(".whatif-kind", has_text="REWARD")).first
            assert reward.locator(".whatif-face").count() == 3
            assert "this path" in reward.inner_text()
            # The path's own pick is ringed, apart from the one the run took.
            assert page.locator("#detail-whatif .whatif-face-plan").count() >= 1
            # A shop row prices the shelf, and the run's gold is on the row.
            shop = rows.filter(has=page.locator(".whatif-kind", has_text="SHOP")).first
            assert shop.count() == 1 or shop.is_visible()
            assert shop.locator(".deck-shop-price").count() >= 2
            assert "gold in" in shop.inner_text()
            prices = shop.locator(".deck-shop-price").evaluate_all("els => els.map(e => parseInt(e.textContent, 10))")
            assert all(isinstance(p, int) and p > 0 for p in prices), prices

            # Faces are real art, not the missing-art placeholder.
            page.locator("#detail-whatif img").evaluate_all("imgs => imgs.forEach(img => img.loading = 'eager')")
            page.wait_for_function("Array.from(document.querySelectorAll('#detail-whatif img')).every(img => img.complete && img.naturalWidth > 0)")

            # The projected deck's connections use the same explorer as Final deck.
            assert page.locator("#detail-whatif .synergy-explorer").count() == 1
            assert page.locator("#detail-whatif .synergy-archetype").count() >= 1
            diff = page.locator("#detail-whatif .whatif-diff")
            assert diff.count() == 1

            # Switching paths rewrites the panel and leaves exactly one chip pressed.
            if len(run["names"]) >= 2:
                chips.nth(1).click()
                assert page.locator("#detail-whatif .whatif-head").inner_text().startswith(run["names"][1])
                assert page.locator('#detail-whatif .whatif-chip[aria-pressed="true"]').count() == 1
                assert page.locator("#detail-whatif .whatif-row").count() >= 1

            # A path picked from the collapsed "more" list stays visible in the chip row.
            more = page.locator("#detail-whatif .whatif-more")
            if more.count():
                more.locator(":scope > summary").click()
                pick = more.locator(".whatif-chip").first
                label = pick.evaluate("el => el.dataset.whatif")
                pick.click()
                top_pressed = page.locator('#detail-whatif .whatif-pathbar > .whatif-chip[aria-pressed="true"]')
                assert top_pressed.count() == 1
                assert top_pressed.evaluate("el => el.dataset.whatif") == label

            # Nothing here pushes the page sideways on a phone (the run header's own
            # 1px overflow elsewhere on the page is not this panel's doing).
            assert page.locator("#detail-whatif *").evaluate_all(
                "els => els.every(el => el.getBoundingClientRect().right <= window.innerWidth + 1)")
            assert page.locator("#detail-whatif .whatif-offer").evaluate_all(
                "els => els.every(el => el.getBoundingClientRect().right <= el.closest('.whatif-box').getBoundingClientRect().right + 1)")

            # A run with no recorded choices offers no paths at all.
            assert page.evaluate("whatIfBranches({ ts: 0, char: 'IRONCLAD', timeline: [], finalDeck: [] }).length") == 0
            assert not errors, errors
            print(f"{name}: paths, prices, deck change, explorer and path switching passed.")
            page.close()
            browser.close()


if __name__ == "__main__":
    main()
