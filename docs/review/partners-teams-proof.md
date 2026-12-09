# Burden of proof: Partners page, teams of 2 to 4 players (gamma d4682c7)

## Request (owner's words)
"Party's in multiplayer to up to 4 per game. We need these combos." Then, after a character-pair version shipped: "This looks like shit and I still don't see up to 4 player support which I have done with a group in my runs all uploaded."
Meaning: show the groups of players (2 to 4 uploaders) the owner played multiplayer runs with, and a page per group.

## What changed (diff 4287531..d4682c7, js/partners.js, js/page-nav.js, tools/test_partners.py, README.md)
- Teams matched from each run's `_coop` links; a teammate counts only if their own copy of the run exists and links back.
- Team key: sorted, deduped member slugs joined by "+", owner excluded. URL #partners/a+b+c (page-nav accepts 1 to 3 slugs).
- List page: "Groups" (3-4 players) and "Partners" (2 players) tiles with runs and W-L.
- Team page: player chips, summary line (runs, W-L, win %, fastest win), toggle "Played together" vs "Only this group" (exact party), Player records table (one column per player, leader star when the top value beats the lowest and 2+ players have data), Totals, Lineups (characters per player per run, top 8 then "Show all"), favourite multiplayer cards and top 5 synergies per player.
- Phone: each record row gets a label row above it; bars hidden.

## Evidence
- tools/test_partners.py: 17 tests pass after rebase onto gamma.
- Gamma deploy d4682c7: smoke test passed.
- Real data on gamma, owner page, team atkins+beerozz+milworkz: 4 chips, "7 runs together, 4-3, 57% won, fastest win 1h 9m", 7 lineup rows, records filled. No page errors; no horizontal overflow at 1440 px and 390 px.
- Screenshot: gg-four-desk.png / gg-four-phone.png (scratchpad).

## Known gaps I found myself
1. 18 "Not recorded" cells: the 6 mod-only rows have data only for the owner (teammates don't run the mod). Reads as a broken grid.
2. Hype runs differ between my local copy (owner 2) and gamma (owner 0) for the same team. Not explained yet.
3. Favourite cards show counts of 1 with "Pick -" for some: tiny samples shown as favourites.
4. The "Only this group" toggle and "Show all" were not exercised on gamma in this check.
