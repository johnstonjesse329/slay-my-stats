VERDICT: sign off (round 1, commit e516a81, code only; findings 1 and 2 are corrections to the proof packet, not the code)

Opus reviewer, 2026-12-08. Independent pass, written before reading op-runs-size-r1-sol.md.

What I ran (Playwright, `infra/.venv` python, against the local preview at http://localhost:8144 built from e516a81; one load on prod for the before figures):

| viewport | player board /u/splitswigs | /op-runs | home showcase |
|---|---|---|---|
| prod 1920 (before) | 5 cols, 352px tiles, 51px cards | - | - |
| prod 2560 (before) | 7 cols, 339px tiles, 48px cards | - | - |
| 1920 | 3 cols, 595px tiles, 91px cards, 12 tiles = 4 full rows | 2 cols, 146px cards | 3 cols, 94px cards |
| 2560 | 4 cols, 603px tiles, 93px cards, 3 full rows | 2 cols, 199px cards | 3 cols, 129px cards |
| 1366 | 2 cols, 96px cards | 2 cols, 99px | 1 col, 209px |
| 1000 | 1 col, 141px cards | 1 col, 148px | 1 col, 148px |
| iPhone 16 portrait (WebKit) | 1 col, 6 tiles, 48px cards, 6 per row | 1 col, 111px, 3 per row | 1 tile, 111px |
| iPhone 16 landscape (WebKit) | 1 col, 105px cards | 1 col, 110px | 1 col, 110px |

Root font 16px everywhere. No sideways scroll on any player or /op-runs page; no tile overflows its box. The OP badge still shows on the player board, relics stay under the cards. /op-runs and showcase grids are not inside `#op-board` (`closest('#op-board')` is null on both), so the new rule can't reach them; their hidden dashboard copy's `#op-board` is a separate, hidden div. `python tools/check_styles.py`: OK. The commit touches only dashboard.css (+4 lines).

The owner's complaint is fixed by these numbers: cards go from 51px to 91px at 1920 and from 48px to 93px at 2560 (about 1.8x and 1.9x), and the board now fills whole rows (12 tiles in 3 or 4 columns; prod left 5+5+2 at 1920 and 7+5 at 2560). Whether 91px is "big enough" is for the owner at the gamma review (finding 3).

1. **Packet, "Board height at 1920: 777px" is wrong. Should fix.**
   - File: docs/review/op-runs-size-proof.md, "After Terra", line under the table.
   - Evidence: the card images are `loading="lazy"` (72 of 72 on the first page). Measured right after load, before scrolling, my run also gave 777px, with tiles 184px tall and no card art drawn. After scrolling the board into view and waiting for the 72 images, the grid is **1276px** at 1920 (tiles 308px, card 91x125px) and 959px at 2560. The packet's own shot (shots/op-after-1920.png) shows the loaded board, which is about 1,350px tall including the pager, not 777.
   - Fix: replace 777 with the loaded figure (1276px grid at 1920, 959px at 2560) and note in the packet that heights were taken after the lazy images loaded. Any other height in the packet should be rechecked the same way.

2. **Packet, Terra finding 5 not closed: no 2-column measurement. Should fix.**
   - File: docs/review/op-runs-size-proof.md, "After Terra"; op-runs-size-terra.md finding 5.
   - Evidence: the planned change was the /op-runs layout (2 columns); the built change is a 36rem minimum (3 columns at 1920, 4 at 2560). Terra asked for card width and board height at 1920 for both 2 and 3 columns before choosing. The packet gives only the 3-column figures. For reference, /op-runs at 1920 with 2 columns has 146px cards and a 2267px grid (no-art figure, so the loaded one is taller).
   - Fix: add one line with the 2-column alternative at 1920 (card width, loaded board height) and why 3 was picked (I read it as: half the board height for cards the same size as the home showcase's 94px). That gives the owner the choice in one place at the gamma review.

3. **Card size still well below /op-runs on desktop. Nit (owner's call, not a defect).**
   - File: dashboard.css:3914.
   - Evidence: player board 91px at 1920 vs /op-runs 146px; it now matches the home showcase (94px). The card text inside a 91px card is not readable at 100% zoom (shots/op-after-1920.png), the same as the showcase.
   - Fix: none required. If the owner says it's still too small at the gamma review, raising the minimum to about 46rem (736px) gives 2 columns at 1920 and 3 at 2560, with 12 still dividing evenly.

4. **The 1000px row has no "before". Nit.**
   - File: docs/review/op-runs-size-proof.md, table row "1000".
   - Evidence: by the 21rem rule, a 894px grid held 2 columns before (2x336+14 = 686 <= 894), about 70px cards; now 1 column with 141px cards, and the board is about twice as tall (same as /op-runs at that width). The change applies from about 700px to 1180px viewports (tablets), which the packet doesn't call out.
   - Fix: write "2 cols -> 1 col, 141px" in that row so the tablet change is visible.

5. **Comment says "about 95px". Nit.**
   - File: dashboard.css:3911.
   - Evidence: measured 91px at 1920, 93px at 2560, 96px at 1366.
   - Fix: "about 90px", or drop the number.

6. **Standalone dashboard covered by construction, not by a render. Nit.**
   - File: run.py:2606 reads dashboard.css and inlines it, so the standalone Overview gets the same rule (Terra 2). I did not render a standalone build, and the packet doesn't show one either.
   - Fix: none needed for sign-off. Say "by construction" in the packet rather than implying it was checked.

Known issues the packet raises (phone portrait 48px cards on the player board; 25px sideways scroll on the home page in iPhone 16 landscape, which I also measured: scrollWidth 759 at 734): both are raised with a proposal and are outside this change. I agree they go to the owner as separate items. I did not check prod for the landscape scroll (one prod load only, at desktop).

## Reconcile (Opus reviewer, 2026-12-08)

op-runs-size-r1-sol.md exists but is empty (0 bytes, 17:59), so there is nothing to reconcile yet. Codex Sol's pass is likely still being written. Reconcile is pending: rerun once the file has content.
