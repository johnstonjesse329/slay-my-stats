# Partners round 2 fixes (from Opus reviewer + Codex Sol; owner rulings applied)

Owner rules that override reviewers: NO leader marks of any kind (fun over competition; ignore Sol #4). Only symbols/controls the site already uses.

1. Tiles and default (Opus #1, blocker): group and partner tiles count only games whose party is exactly that group (partnersExact). A group page opens on "Only this group". "Played together" stays as the other option.
2. Hype vs OP (Sol #1): a reading with op:true counts as OP only, never Hype too. Use the same classification the Overview uses (js/render-helpers.js:462). Test: an op+ahead run counts 1 OP, 0 Hype.
3. Empty exact result (Sol #2): with 0 matched runs, keep the player columns (pass the player count separately) or show one deliberate empty line; never colspan="0". Test it.
4. Unknown seats (Opus #3, Sol #3): if any group member's seat is null in a run, no character from that run goes under "Also in the run"; show the member's character as unknown. Fix the test at tools/test_partners.py ~1080 that enshrines the bug.
5. Seat frames (Opus #4): read each member's own-copy records with that copy's own seat (back.i), and map teammates' seats into that copy's frame. Test with two copies that order the party differently.
6. Phone lineups (Opus #5): at 390 px the Lineups table must fit without hidden columns. Stack the character icons into one cell on phone, or drop the Win % column on phone; keep W–L readable.
7. Favourites (Opus #6, Sol #8): a card needs 2+ runs to show; otherwise show the site's muted "not enough runs" style line. Sort by count, not alphabet. Don't print "Pick -" when the card was never offered.
8. Mod rows (Opus #7, Sol #7): when only one player has mod data, collapse the mod rows into one muted line naming who has the mod and in how many runs, and show the mod rows only when 2+ players have data. Never show a record whose value is 0.
9. Elites (Opus #8): drop "Most elites killed" per player (it's shared); put total elites in the summary line if easy.
10. State (Opus #10): reset the toggle and "Show all" when a different team opens; the "Not matched" note respects the toggle.
11. Encode each slug in tile hrefs (Opus #11).
12. Phone summary: white-space: nowrap on the fastest-win link (Opus #13).
13. Tests for: group discovery (partnersGroupSets), exact filter incl. a 3-uploader game with a non-uploader 4th (decide: counts as this group's exact game, since all uploaders are the group; document it), toggle both ways, Show all with 9+ lineups.

---
## Outcomes (Requester, 2026-12-08): commit 9484401 on partners-groups (on b458a98, which did the no-ranking/site-symbol pass and "Also in the run")
Diff against gamma d4682c7: partners-teams-r2.diff. Screenshots (local build, MiLwOrkZ's page, 1920x1080 and iPhone 16 WebKit): shots/r2-*.png.

1 fixed: tiles exact-group; team page opens on "Only this group". partnersExact = no other uploader in the game (a non-uploader 4th counts as this group's game).
2 fixed: OP reading counts OP only (partnersRateCount).
3 fixed: partnersRecords(matched, players) keeps columns.
4 fixed: unknown member seat -> no extras for that run.
5 fixed: each copy's own seat/frame from back.i / back.with.
6 fixed: phone drops Win %, keeps W-L.
7 fixed: favourites need 2+ runs, sorted by count then wins; "Pick" hidden when never offered; draft text "Not enough runs yet".
8 fixed: mod rows only when 2+ players have data, else one line (draft text "Only X has the mod (k of N runs)"); a 0 record shows a dash.
9 fixed: elites removed per player, "Elites killed" in the summary.
10-12 fixed: state reset per team; slugs encoded; nowrap on fastest win.
13 fixed: 26 tests (9 new).
14 fixed: all chips .pill pill-sm; owner chip not gold; list tiles are the Players page's .roster-card.
15 fixed: tables width:auto (.pivot/.pivot-wrap); Player records 1334 -> 596 px, Lineups 1334 -> 517 px at 1440.
16 fixed: sections are .chart-box/.grid-1 panels; .rs-tiles summary; no gold on the page; check_styles passes.

## Requester's own findings on round 2 (from the screenshots)
R1. Dead space moved, not removed: narrow tables sit at the left of full-width panels (r2-desk-team.png). Proposal: Player records and Lineups side by side on desktop, using the site's existing two-column grid if there is one.
R2. "Flawless boss kills" is a TOTAL; MiLwOrkZ's 0 shows "—". A total of 0 should read 0 (a dash is for no data).
R3. Favorite multiplayer cards: every player shows "Not enough runs yet" on the 7-run group; a whole section of empty lines. Hide the section when nobody qualifies.
R4. List page has a "Partners" page heading and a "Partners" section heading (r2-desk-list.png).
R5. Section headings use --fs-sec while .chart-box h2 elsewhere uses --fs-lg: the brief asked for --fs-sec, but matching the site wins. Check what Overview panels actually render.
Known gaps: checked on local data, not gamma; draft texts need the owner's OK (public copy).
