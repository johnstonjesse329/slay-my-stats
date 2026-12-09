# partners-teams round 3 (Requester, 2026-12-08): commit 877d10f on 9484401
Diff: partners-teams-r3.diff. Screenshots: shots/r3-*.png (MiLwOrkZ's page, 1920x1080 and iPhone 16 WebKit).
Tests: 31 pass (5 new); check_styles passes; build_site OK.

1 Names escaped; regression test with <em> in names. (Sol 1 / Opus blocker)
2 Recorded 0 shows 0; dash / "Not recorded" only for missing data. (Sol 3 / Opus blocker, R2)
3 Mod rows: every row with data for anyone shows, teammates dash; hidden only when nobody has data. Coverage from distinct runs. One caption (draft, owner to approve): "Mod stats are from runs played with the mod." Ruling: owner's standing "data stays" rule (Opus owner call B).
4 Elites: counted once per elite if any copy marks it won (includes owner deaths); null when no copy lists fights. Test included. (Sol 2)
5 Copies disagree: by mapped identity, order ignored. Tests. (Sol 8)
6 Records and Lineups side by side in .grid-2 on desktop, stacked on phone. (R1, Sol 6, Opus)
7 Headings are .chart-box h2 (24px); tile names .rs-name; list page one heading, Groups/Partners as h3. (R4, R5, Sol 7, Sol 10)
8 Favourites panel hidden when nobody qualifies; counts "in k of N runs". (R3, Sol 9)
9 Phone headers: no mid-word breaks. (Opus)
10 Also in the run: non-site player shows icon only, team size; "Unknown" only for an unknown character. (Opus)
11 "1 Run" / "N Runs". (Opus nit)
12 Phone toggle gutter so the Feedback tab doesn't cover it. (Opus nit)
13 Hype gap: boot.js:1343-1355 swaps in the live benchmark only on prod/gamma hostnames, so local reads use built-in cuts. To be checked on gamma. Hype/OP show "in k of N" when some runs weren't rated. (Sol 5, Opus)

Open owner calls: A (exact group = whole party vs uploaders only), C (copy approval).
Requester's own look at r3-desk-team.png: layout OK; Lineups panel has empty space below the table because Records is taller (acceptable, flag if not); "Needs the mod" note per row plus the caption may be redundant.
