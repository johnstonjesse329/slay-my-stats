# partners-look: why the Partners page reads flat, and the fix (Requester, 2026-12-08), for Terra plan review

Owner on gamma (/u/milworkz#partners): "Why is this page so flat?" Earlier: "Page styling for partners feels flat and doesn't match the rest of the site. I thought we had guidance for that." (AGENTS.md Styling.)

## Diagnosis (gamma screenshots at 1920, compared with the Overview tab of the same player)
1. No panels. Overview puts every section in a `.chart-box` with an h2 and a `.chart-caption` line (run.py:2066-2078). The Partners list puts bare h2s ("Groups", "Partners") straight over tiles, with no caption.
2. No character colour or art. The rest of the site gets its colour from characters: `.asc-card` fades the character's colour from the top with an inset top bar (dashboard.css:524-531), portraits, coloured figures. Every Partners tile is the same panel colour with white text. The team page shows players as plain chips.
3. Dead space. The list's tiles are fixed at ~360px (4 tiles fill ~3/4 of 1920, partners row 3/5). The team page's Player records and Lineups tables are ~460-490px wide inside ~900px panels.
4. Small figures. The team summary uses small numbers, where Overview's headline figures use --fs-asc / --fs-xl.

## Fix (existing classes and tokens only)
- List page: Groups and Partners each in a `.chart-box` with h2 and a `.chart-caption`; tile grid `repeat(auto-fill, minmax(min(100%, 20rem), 1fr))` so tiles fill the row.
- Each tile shows, per player, the character they played most in that group's runs as the existing character head icon (charIconUrl) beside the name, and the group's win rate as the existing `.osyn-bar` (as Lineups uses). Tile surface stays panel-2 (a group has no single character colour).
- Team page header: each player's chip gets their most-played character's head; summary figures use the Overview summary-card style (`#summary-cards .card` look) with --fs-xl figures.
- Team tables: width 100% of their panel, columns spread; Player records column heads tinted with each player's most-played character colour via charColor (colour only identifies the column, never ranks).
- Fun over competition: no colour, size or order marks a better player; character colour identifies, never compares.
- Copy needing the owner's OK: two captions (drafts): Groups: "Runs with two or more of these players together." Partners: "Everyone you've played with."

## Checks
check_styles, test_partners, screenshots at 1920 and iPhone 16 portrait/landscape (WebKit), compared side by side with Overview. Sol + Opus review, then gamma (owner pre-approved gamma for the Partners additions; this ships with them).
