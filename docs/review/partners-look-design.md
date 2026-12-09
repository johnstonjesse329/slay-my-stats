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

## Revision 2 after Terra r1
1. Accepted. Tiles inside a chart-box use --panel-2 (as .asc-card does) so they read as a layer. Groups caption: the approved draft is wrong (tiles count exactly that group); the owner is asked to approve "Runs with exactly these players." instead. Partners caption stays as approved.
2. Accepted. auto-fit, so existing tiles stretch; checked with 1, 3 and 7 tiles and on phone.
3. Accepted. A player's head is the character they played most in the runs the view shows (exact or played together, recomputed on the toggle); a tie goes to the most recent; no runs or unknown character shows no head; names always shown. Column colouring dropped (characters can repeat).
4. Accepted. No win bars on tiles; the W-L stays as is.
5. Accepted. Summary uses the Overview summary card's real scale (--fs-lg) and responsive rules; tables 100% on desktop, horizontal scroll kept on phones.
6. Accepted. Checks add ties, unknown character, repeated characters, the exact/together toggle, long names, neutral player order and all existing stats intact. After the gamma smoke check, the owner drives the visual review.

## Revision 3 after Terra r2
1. Accepted. Partners tiles count only runs with exactly that pair, so the caption becomes "Runs with just the two of you." pending the owner's OK (asked together with the corrected Groups caption).
