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
