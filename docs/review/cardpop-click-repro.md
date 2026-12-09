# cardpop-click: reproduction and inventory (worktree smst-wt-cardpop, site at aa2f396)

Run used: beerozz, ts 1796580199 (SILENT, 27 help entries, 24 floor rows). URL `/u/beerozz#detail/1796580199`.
Port 8247 used, not 8147: the dev server on 8147 kept getting replaced or exiting (serve_site.py takes over a port on start). Server is stopped.
Playwright 1920x1080 real-mouse input. Firefox is NOT installed (Chromium and WebKit only).

## 1. Reproduction (Chromium and WebKit give identical results)

| Step | Focused element | :focus-visible | .card-pop.open | After pointer moves to the nav |
|---|---|---|---|---|
| Mouse-click "Floor 2" label in a floor row's summary | SUMMARY | false | **yes** | **stays open** (pointer target NAV) |
| Click the summary again (close the floor) | SUMMARY | false | no | closed |
| Hover the pill | (SUMMARY still focused) | - | yes (pointerover) | - |
| Click the pill, then move away | SPAN.run-help-opt (tabindex 0) | false | open at click | **closed by pointerout**; the pill keeps focus but no pop |
| Keyboard: Tab to the pill | SPAN.run-help-opt | true | yes (focusin) | - |

- Path that opens the pop on a summary click: `focusin` (item-tips.js:258) -> `ownCardPopTrigger(summary)` -> first `[data-card-pop]` inside the summary. Event order logged: pointerover(span), pointerdown, focusout, **focusin SUMMARY fv=false**, class `card-pop open`, click. No pointerover on a pill is involved, because the pointer was on the "Floor n" label. It stays because focus stays on the summary; `focusout` is the only closer (and `pointerdown` elsewhere).
- Pill click does not stick: pointerover opens it, pointerout closes it. It is only the summary's focus that sticks.
- :focus-visible after a mouse click: false on SUMMARY and on the pill, in both browsers. A key press (Shift) before the click does not change that.

**Important mismatch with the owner's screenshot.** The gold outline is the global `:focus-visible { outline: 2px solid var(--gold) }` (dashboard.css:3346). A mouse click does NOT produce it. So the owner's row was focused by keyboard (Tab, or Space/Enter on the summary). Tested, both browsers:
- Focus the summary + Enter, mouse parked away: fv=true, gold outline, pop open.
- Mouse-click the summary, then press Space to toggle: fv becomes **true** (gold outline) and pop open.
- Tab Tab from the Help summary: fv=true, pop open (Chromium; WebKit Tab landed without a pop).

So the planned `keyboardFocus(e)` (`:focus-visible`) gate fixes the plain mouse-click case but would NOT hide the pop in the case the screenshot shows (gold outline). For that case the pop opens on keyboard focus of the summary because ownCardPopTrigger pops the *first card inside a focused container*; the pill itself is not focused. The decision for the owner: should a focused summary (keyboard) pop at all? ("unless you mouse over the pill" says no.) Fix would be to drop the container branch for `<summary>` / `details` (keep it only for tiles that are the card), not the :focus-visible gate.

## 2. Inventory of focus-driven openers (tested in Chromium, mouse click then pointer away to a blank point; phone path from code and iPhone 13 touch emulation in WebKit)

"Sticks" = still visible after the pointer left, following a mouse click.

| Place | What it does | Role | Mouse click today | Touch path on a phone |
|---|---|---|---|---|
| item-tips.js:258 focusin -> ownCardPopTrigger (also 262 focusout) | card pop (`.card-pop`) beside a `[data-card-pop]`, or the first one inside a focused container | **Opener** | **Sticks** for a container click: Help summary (yes, repro above), Cards page `.fav-item` (yes). A click on the `[data-card-pop]` element itself (pill, tile-upgrade-note): not stuck (pointerout closes) | pointerdown with non-mouse pointer calls cardPopShow (item-tips.js:265-268). Cards page `.fav-item` tap: opens; tap elsewhere closes. Help pill tap: nothing opened in iPhone 13 emulation (see note) |
| item-tips.js:148 focusin -> loadTooltipArtNear | loads deferred art | Loads only | n/a | n/a |
| item-tips.js:315 focusin -> fitHoverTipSoon | positions `.card-tooltip-wrap` / `.relic-tooltip-wrap` (fixed) for `.card-tile, .relic-tile, .run-boon-wrap, .fav-item` | Positions only; the opener is CSS `:hover`/`:focus-within` (dashboard.css 326, 2463, 2617, 2732, 2810, 3051, 3128) | Deck face tile (`.card-tile` w/o tabindex): hover shows, click does **not** stick. Relic tile (tabindex 0, phone width): no tooltip in this run's data, not exercised. `.run-boon-wrap`/offers-tip/tile-upgrade-note: not in local data in default view, not exercised | `:focus-within` on tabindex=0 tiles, or `:hover` emulation. Deck tile tap (iOS emulation) opened nothing for the no-tabindex face tile |
| item-tips.js:410 focusin relicTipOpen (+ pointerover mouse-only 408) | floating relic tooltip for `[data-relic-tip]` (op-board relics) | **Opener** | Not exercised: no op-board/players data locally; by code it sticks on click-focus (tabindex 0) | focus from tap only (pointer branch is mouse-only) |
| card-face.js:489 focusin -> fitDeckOffersTipOf | positions `.deck-offers-tip` (CSS `.card-tile:focus-within`, dashboard.css:2617 opens) | Positions only | not exercised (deck tiles hidden in default view in that run) | tap focus / hover emulation |
| card-face.js:837 focusin (synergy item) | `showSynergyItemTooltip` floating tooltip on `[data-synergy-item]` buttons | **Opener** | Not exercised (no synergy explorer in local data); by code a click on a button focuses it, opens and also runs the click handler (lightbox) | pointerover is mouse-only; tap: focus, click opens the lightbox |
| events-page.js:337 focusin | positions `.event-art-preview` | Positions only; opener is CSS (dashboard.css:3834 `:focus-visible` on hover:hover, 3839 `:focus` on hover:none) | **Does not stick** on mouse click (preview gone after the pointer left, :focus-visible false). Already correct | Tap: `:focus` rule under `(hover:none)` opens it; tap elsewhere closes (tested) |
| tooltip.js:200 focusin (`[data-tip]`) | `showTableTooltip` floating text tip for any focusable `[data-tip]` | **Opener** | Click on `.run-modded-tag` (tabindex 0): shown while hovered, gone after the pointer left (hover close wins; no stick). Clicking leaves focus on the tag; an element with no mouseout (focus moved by click while pointer stays) is the risk | pointerup touch/pen branch (tooltip.js:209) for `[data-encounter-tip]`, `.event-share`, `.party-support-example`; tag tap opens it (tested) |
| run-detail.js:1828 focusin (node-card) | positions `.node-tooltip` | Positions only | see CSS row below | - |
| run-detail.js:932 focusin on `.run-boon-wrap` | adds `.boon-reopened` (reveals the boon tooltip while `body.suppress-hover-tooltips`) | **Opener** (via CSS 3128) | not exercised (no boon tooltip in this data); by code it sticks until focusout | pointerdown also adds it (run-detail.js:931) |
| run-detail.js:3598 focusin (range chips `[data-range-tip]`) | floating card/relic tooltip | **Opener** | Not exercised (needs a dragged floor range); by code sticks after a click-focus (closeTip is on pointerout/focusout) | pointerover/out include touch pointers (closeTip skips touch); tap focuses a tabindex 0 chip |
| cards-page.js:632, relics-page.js:223 `el.addEventListener("focus", show)` | floating card/relic tooltip for `.fav-item` | **Opener** | Relics page `.fav-item`: no tooltip appeared after hover or click in this run (not conclusive); Cards page: card pop sticks via row above | focus on tap |
| dashboard.css:2341 `.node-card:focus .node-tooltip { display:block }` | the map node tooltip | **Opener (CSS, `:focus`)** | **Sticks.** Click a map node: tooltip stays after the pointer leaves (focus remains, fv=false) | Tap opens (tested in WebKit touch); tap elsewhere closes |
| dashboard.css:326-327 `.fav-item:focus-within` | card/relic tooltip wrap | Opener (CSS) | not exercised (this tile type's tooltip is the floating one) | focus on tap |
| dashboard.css:2463 `.run-boon-wrap:focus-within` | boon relic tooltip | Opener (CSS) | not exercised | tap focus |
| dashboard.css:2617 `.card-tile:focus-within > .deck-offers-tip`; 2732 z-index; 2810 `.card-tile:focus-within .card-tooltip-wrap` | deck tile tooltips | Opener (CSS) | Face tiles carry no tabindex so a click does not focus them: **does not stick** (tested). A tile with tabindex=0 (card-face.js:194 list variant) would stick | tap |
| dashboard.css:3049-3051 `#detail-deck-relics .relic-tile:focus` outline + `:focus-within` tooltip (phone width) | relic tile tooltip | Opener (CSS) | not exercised (no tooltip element in this run) | tap focus |
| dashboard.css:3834/3839 events preview | see events row | CSS, already `:focus-visible` on mouse devices | no stick | `:focus` under hover:none |
| js/run-help.js | no focus handlers of its own | - | - | - |
| site/players.css:503 `.roster-card:focus-within` | background only | style | - | - |

Not found anywhere else: no other `focusin`/`:focus-within` opener in js/ or CSS (site/*.css only styles). op-board.js `.opb-card`, `.opb-relic`, whatif.js `.whatif-name`, partners.js cards use `cardPopAttrs` with tabindex=0, so they go through the same card-pop paths as the Help pill.

## Side observation (unresolved)
On an iPhone 13 emulation (390 px), tapping a Help pill (in an open floor body or in a summary) logged pointerdown(touch) and focusin but no `.card-pop` appeared, and `cardPopShow(pill)` called directly also created no `.card-pop` element. Desktop works. Not investigated further; worth one check before relying on "touch is unaffected" in the plan.

## Method notes
Test scripts are in the session scratchpad only (nothing tracked changed; asset junctions and copied data JSONs in the worktree are git-ignored, `git status` is clean).
