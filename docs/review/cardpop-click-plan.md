# cardpop-click: card pops open on a mouse click, not just hover (bug fix plan for Terra, Requester 2026-12-08)

Owner (screenshot of a run page's "Help" floor list, floor 33 row with a gold focus outline and the Melodic Shot card face popped beside it): "These shouldn't pop out unless you mouse over the pill. Annoying as shit."

## Diagnosis
- The floor rows are `<details class="run-help-floor"><summary>` (js/run-help.js ~160); the taken pill inside the summary carries `data-card-pop` and tabindex=0 (helpPill, run-help.js:104).
- Clicking the summary to open/close the floor focuses it. js/item-tips.js:258 `focusin` runs `ownCardPopTrigger(e.target)` (item-tips.js:249), which pops the first `[data-card-pop]` inside a focused container. So a mouse click on the row pops the card, and it stays until focus leaves (focusout, 262). Clicking a pill also focuses it (tabindex=0) and keeps it open after the pointer leaves.
- Same class elsewhere: every tooltip opened on `focusin` also opens on mouse-click focus and sticks:
  - relic tips (item-tips.js:410)
  - hover-tip fitting (item-tips.js:315)
  - synergy item tips (card-face.js:837)
  - event art preview (events-page.js:337)
  - CSS `:focus-within` tooltips (dashboard.css:326-327, 2463, 2617, 2732, 2810, 3051).
  - The CSS ones are meant for keyboard and touch taps (comment dashboard.css:2806).

## Planned change
1. One helper in item-tips.js: `keyboardFocus(e)`, true when the focused element `matches(":focus-visible")`. Browsers set :focus-visible for keyboard focus, not for mouse-click focus.
2. Every JS `focusin` opener above (item-tips 258, 315, 410; card-face 837; events-page 337) returns early unless `keyboardFocus(e)`. Touch is unaffected: those already open on pointerdown / tap paths (item-tips 268 for card pops; check the others have a tap path, and add the pointerdown pattern where one is missing).
3. CSS: on devices with a mouse (`@media (hover: hover)`), the `:focus-within` tooltip rules become `:has(:focus-visible)` (or `:focus-within:has(:focus-visible)`), so a mouse click doesn't leave them open; on touch-only devices `:focus-within` stays so a tap still opens them.
4. Guard (systemic, fails loudly): a test in infra/tests (or tools/) greps js/ for `addEventListener("focusin"` openers and fails if one doesn't go through `keyboardFocus`; and greps CSS for `:focus-within` tooltip rules outside the touch media block.
5. Check: Playwright at 1920: click a Help floor row and a pill, move the pointer away: no card pop; hover the pill: pop; Tab to the pill: pop. iPhone 16 WebKit: tap a pill: pop; tap elsewhere: closes. Same for a deck tile, a relic tile and an event art thumbnail.

## Questions for Terra
- Is :focus-visible reliable for this across Chromium, Firefox and WebKit (Safari sets it on programmatic focus after keyboard use; does a click on a tabindex=0 span ever match)?
- Anything else that opens on click focus?
- Is `:has(:focus-visible)` the right CSS, or does it break the Jump-to (tabindex=-1, script focus) or the deck tile tap path?

## Revision 2 after Terra r1 and the reproduction (cardpop-click-repro.md)
Reproduced in Chromium and WebKit:
- A mouse click on a Help floor summary focuses it (`:focus-visible` false).
- focusin then runs ownCardPopTrigger, which pops the first pill's card, and the card stays after the pointer leaves.
- The owner's gold outline is the global `:focus-visible` style (dashboard.css:3346), so their row also had keyboard-style focus (Enter/Space toggling). In that state, too, the card pops from the summary.
- The owner's rule is that a card pops only when the pointer is over the pill.

Changes:
1. ownCardPopTrigger never pops from a `<summary>` or `<details>` container. Only the pill itself pops, on hover, on keyboard focus of the pill, or on tap.
2. Other container and CSS openers that stick after a mouse click (repro inventory):
   - **Applies to:** the fav-item focus pop (item-tips.js:258 via ownCardPopTrigger; cards-page.js:632, relics-page.js:223), `.node-card:focus .node-tooltip` (dashboard.css:2341), relicTipOpen (item-tips.js:410), synergy items (card-face.js:837), boon reopen (run-detail.js:932) and range chips (run-detail.js:3598).
   - **Rule:** on focus, these open only when the focused element matches `:focus-visible`. Both engines report it false after a mouse click and true after Tab; tested in the repro.
   - **CSS:** `:focus` becomes `:focus-visible` inside `@media (hover: hover)`. `(hover: none)` keeps `:focus`, so a tap still opens.
   - **Unchanged:** positioning-only handlers (item-tips.js:315, card-face.js:489, events-page.js:337, run-detail.js:1828) keep running on any focus.
3. On a phone, tapping a Help pill opens no card. cardPopShow created no `.card-pop` element in iPhone 13 emulation. This is investigated and fixed in this change, so a tap opens it and a tap elsewhere closes it.
4. Guard: a Playwright behaviour test (tools/test_tooltip_focus.py) walks the inventory.
   - **Chromium and WebKit at 1920:** hover opens; mouse click then leave closes; Tab opens.
   - **iPhone 16 portrait and landscape:** tap opens; tap elsewhere closes.
   - **Inventory check:** the test also lists every `focusin` / `:focus` / `:focus-within` opener it knows, and fails if js/ or the CSS gains one it doesn't list.
