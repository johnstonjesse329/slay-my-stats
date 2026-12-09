# op-runs-size: OP runs board too small on player pages (desktop)

## Request (owner, 2026-12-08)
Screenshot of a player page's "OP runs" board at ~2000 px: 7 tiles per row, cards ~40 px wide. "OP runs is way too damn tiny on the player pages on desktop right now."

## Diagnosis
- The player-page board (js/op-board.js, Overview/profile) uses the base grid: dashboard.css:3910 `.opb-grid { grid-template-columns: repeat(auto-fill, minmax(min(100%, 21rem), 1fr)) }`, unchanged since 18300bd "Add OP runs board to the Overview". At 1920-2000 px that is 6-7 columns, so each tile is ~270 px and its 6-card row (`.opb-cards` repeat(6)) gives ~40 px cards.
- The all-players OP runs page overrides it: site/players.css:458 `#op-runs .opb-grid { repeat(2, minmax(0,1fr)) }`, 1 column under 1100 px, plus a header layout with relics beside the meta (:463-468). The home showcase uses 3 columns (:367), 1 under 1400 px.
- So the same tiles are big on /op-runs and tiny on player pages.

## Planned change
Player-page board uses the /op-runs layout: 2 columns on desktop, 1 column under 1100 px, and the same side-by-side header (`.opb-top`/`.opb-head`/`.opb-relics` rules), by extending the `#op-runs` selectors to the profile board's container rather than adding new rules. Page size stays 12 (6 rows of 2). Phone layout unchanged.

## Evidence plan
Screenshots before/after at 1920x1080 and iPhone 16 portrait/landscape (WebKit) of a player page with 12+ OP runs and of /op-runs (must be unchanged); measure card width before/after; check_styles; no page overflow.

---
## After Terra (Requester, 2026-12-08)
Terra (op-runs-size-terra.md) was right that my numbers were wrong. Measured on prod (/u/splitswigs, root 16px): 1920 -> 5 columns, 352px tiles, 51px cards; 2560 -> 7 columns, 339px tiles, 48px cards. The owner's screenshot (7 columns) matches a 2560-wide window. Cause stands: #op-board uses the base 21rem grid.

Change (commit below, branch op-runs-size): one rule in dashboard.css (shared by the site and the standalone dashboard, Terra 2): `#op-board .opb-grid { minmax(min(100%, 36rem), 1fr) }`. Nothing else: header, badge, relic order and phone rules untouched (Terra 3, 4). /op-runs (#op-runs) and showcase (.showcase-op) keep their own rules.

Measured on a local build (op-runs-size-r1.diff; shots/op-after-1920.png):
| viewport | player board before -> after | /op-runs | home showcase |
|---|---|---|---|
| 1920 | 5 cols, 51px cards -> 3 cols, 91px | 2 cols, 146px (unchanged rule) | 3 cols, 94px |
| 2560 | 7 cols, 48px -> 4 cols, 93px | 2 cols | 3 cols |
| 1000 | -> 1 col, 141px | 1 col | 1 col |
| iPhone 16 portrait (WebKit) | 1 col, 48px cards (unchanged) | 1 col, 111px | 111px |
| iPhone 16 landscape | 1 col, 105px | 110px | 110px |
Badge still shown on the player board. Board height at 1920: 777px (4 rows of 3). Page sizes 12/6 unchanged. No page overflow from this change.

Known issues raised, not part of this change:
- Phone portrait: the player board's cards stay 48px (six per row) while /op-runs shows three per row at 111px. Proposal: use the /op-runs phone card grid on the player board. Owner call (they asked about desktop).
- Home page, iPhone 16 landscape: page scrolls sideways by ~25px from `.fl-value` spans; same on prod today, unrelated to OP runs. Proposal: separate fix.

## Corrections after Opus r1 (Requester, 2026-12-08)
- Board height: 777px was measured before lazy art loaded. With art: 1276px at 1920, 959px at 2560 (Opus r1-1).
- 2-column option (Terra 5, Opus r1-2/3): a 46rem minimum gives 2 columns at 1920 and 3 at 2560 (cards ~146px, like /op-runs). Left as the owner's choice at the gamma review; shipped value is 36rem (3/4 columns, ~92px, like the home showcase).
- 1000px before: 2 columns, ~70px cards. The change makes widths from about 700 to 1180px one column (Opus r1-4).
- Comment now says 91-96px (Opus r1-5), commit on op-runs-size.
- Standalone dashboard: gets the rule by construction (run.py inlines dashboard.css); not rendered (Opus r1-6).
