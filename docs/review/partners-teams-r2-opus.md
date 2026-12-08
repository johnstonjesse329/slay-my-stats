VERDICT: don't sign off

Opus reviewer, round 2, 2026-12-08. Code `smst-wt-groups` at `9484401`, read-only. File refs are `js/partners.js` unless named.

How I checked:
- `tools/test_partners.py`: 26 pass. `tools/check_styles.py`: OK.
- Local build of 9484401, served on :8143. Playwright went through every tile on MiLwOrkZ's and Atkins' pages (7 + 7 teams), both toggle positions each, at 1920x1080 in Chromium. I read the table text, raw `partnersRecords` cells, party sizes, headings and computed font sizes.
- WebKit iPhone 16 portrait and landscape on the list page and 3 team pages: no page overflow, no table scroll.
- I did not check gamma.

## Round-1 findings (mine)

| # | Finding | Status |
|---|---|---|
| 1 | Tile counts include bigger parties (blocker) | Fixed for uploaders. Tiles and the team page agree: the trio tile shows 7 and the page opens on 7. Non-uploader extras still count (Atkins partner tile: 4 of 29 games had 3-4 players; Splitswigs: 15 of 59). That matches the brief ("exact group of uploaders"), but the requester made the call. See Owner calls. |
| 2 | Hype count differs between local and gamma (blocker) | Not closed. The OP double count is fixed (`partnersRateCount`). The local-vs-gamma gap is still unexplained. See finding 7. |
| 3 | Member listed under "Others" when their seat is unknown | Fixed (code and test). No real run has a null seat (0 in every team I probed), so only the test covers it. |
| 4 | Member's own-copy records read with the owner's seat | Fixed (`back.i` / `back.with` frame, with a test). |
| 5 | Phone lineups clipped | Fixed: nothing is clipped, and Win % is dropped. New problem on phone: see finding 4. |
| 6 | Favourites sorted alphabetically at n = 1 | Fixed. This created R3 (finding 5). |
| 7 | 18 "Not recorded" cells | Partly fixed. 3 mod rows are still empty for every player on every page that has mod data. See finding 3. |
| 8 | "Most elites killed" is a team stat | Fixed. It is now in the summary, from the owner's copy. |
| 9 | Toggle and "Show all" untested | Fixed in unit tests. I also used the toggle both ways in a browser on all 14 teams. It works, and `aria-pressed` follows. |
| 10 | Toggle state carries over between groups | Fixed. |
| 11 | Unencoded slugs in tile links | Fixed. It is a no-op anyway, because slugs are `[a-z0-9-]` (`js/page-nav.js:15`). |
| 12 | Lineup noise at small samples | Not in the fix list and still open: 1-run lineups show 0% / 100% bars. Nit, no action unless the owner wants it. |
| 13 | Phone summary link wraps | Fixed. |

## Findings

1. **Recorded zeros are shown as missing data, and an all-zero total reads "Not recorded" (blocker: wrong data on the page).** `js/partners.js:582`, `:574`. This is R2, and it is worse than R2 says.
   - Evidence, MiLwOrkZ + BeeRozz + Splitswigs, "Only this group" (1 run): the copies list their fights (the summary shows "4 Elites killed"), yet the Flawless boss kills row renders `Not recorded` across 3 columns. The raw cells are `[0, 0, 0]`. `partnersRecordCell` turns each 0 into null, so `partnersRowHtml` treats the row as having no data.
   - Same cause elsewhere: MiLwOrkZ's Flawless total of 0 shows "—" on the 4-player page. Atkins' "Most debuffs in a fight" peak is a recorded 0 (raw `[15, 0]` on MiLwOrkZ + Atkins) and also shows "—".
   - The requester's own rule is that a dash means no data. Here a dash means 0 and "Not recorded" means 0.
   - Fix: a recorded 0 renders as `0` for sum records (`def.sum`). For peak records, either show 0 or use one explicit "none" form that is not the no-data form. Only a row whose cells are all `null` (raw, before zero handling) may say "Not recorded". Add a test with cells `[0, 0, 0]` for flawless.

2. **Dead space is moved, not removed (should fix; it is the owner's own item).** `:417` (`width: auto`), `:404`, R1.
   - Evidence: r2-desk-team.png. Player records is about 596 px and Lineups about 517 px, each inside a full-width panel at 1920. Two-thirds of each panel is empty.
   - The site already has `.grid-2` (`dashboard.css:711`, used at `run.py:2107`/`:2123`, collapsing to one column at `dashboard.css:3458`).
   - Fix: put the Player records and Lineups panels in a `.grid-2` row on desktop, one column on phone. Re-shoot at 1920.

3. **Three mod rows are empty for every player on every page (should fix).** `PARTNERS_RECORDS` `enabledDamage`, `enabledBlock`, `cardsGiven` (`:233-237`).
   - Evidence: no `measured` row in the local data carries `turnPeakBySlot` or `cardsGivenBySlot`. I counted the key frequency over all 958 measured rows on MiLwOrkZ's page and both keys are absent. Those fields come from ingest v16 (`run.py:735`, `infra/lambda/ingest/measured.py:392-397`), so stored runs predate them.
   - Result: on every pair and trio page where 2+ players have mod data, 3 rows read "Not recorded" in a full colspan (for example Atkins + BeeRozz: 3 of 6 mod rows). That is the "broken grid" from round 1, smaller but still there.
   - Fix: skip a record row whose cells are all null, the same way the mod rows are already skipped. Separately, confirm whether gamma or prod runs have been re-ingested at v16. If not, these rows stay empty until a re-ingest, and that needs saying in the packet.

4. **Phone: player names in the table headers break mid-word (should fix).** `:419` `.partners-table thead th { overflow-wrap: anywhere }`.
   - Evidence: WebKit iPhone 16 portrait, MiLwOrkZ + Atkins + Splitswigs lineups. The headers render "MiLwOrk / Z", "Atkin / s", "Splitswig / s" and "W– / L".
   - In the same table, each "Also in the run" entry wraps "Unknown" under its icon and doubles the row height (see finding 6).
   - Fix: `overflow-wrap: normal` (or `break-word`) on header cells, so a name wraps only at spaces and the column grows instead. Recheck at iPhone 16 portrait with a 3-member team that has extras.

5. **A whole section of "Not enough runs yet" (should fix).** `:684`, R3.
   - Evidence: on the 4-player group (7 runs), all 4 players show "Not enough runs yet". On BeeRozz + Splitswigs all 3 do. The section heading then sits over nothing but empty lines.
   - Fix: drop the Favorite multiplayer cards panel when no player qualifies. When only some qualify, leave the others' blocks empty or omit them rather than repeating the line. This also follows the owner's "show, don't explain" ruling.

6. **"Also in the run" labels a known character "Unknown" (should fix).** `:593-594`.
   - Evidence: MiLwOrkZ + Atkins + Splitswigs, "Only this group". 3 lineups show a character icon followed by the word "Unknown", because the person is not an uploader.
   - The character is known, so the word reads as if the character were not. It shows under a toggle labelled "Only this group". The extras icons are also smaller (1.3rem, `:430`) than the team's icons (2rem). On phone it wraps (finding 4).
   - Fix: for a non-uploader, show only the character icon, at the same size as the team icons. Keep the `.pill` name only when the player is on the site.

7. **Round-1 Hype gap (local 2 vs gamma 0) is still unexplained (should fix before sign-off).** `site/boot.js:1344-1352`.
   - Likely cause from the code, not verified: `loadFightBenchmark` replaces the built-in `catalog.fightDemand` with the live `/users/_fight-demand.json.gz`, but only on slay-my-stats.com and gamma. On local builds, or if that fetch exceeds 1500 ms, the built-in benchmark is used. So local and gamma read runs against different cuts.
   - If that is the cause, it is by design and not a Partners bug. It still has to be shown, because the Overview uses the same readings and should agree with Partners.
   - Fix: on gamma, for one team, compare each player's Hype/OP count with the same runs' readings on that player's Overview / run pages, and record it in the packet.

8. **Section and page headings don't match the Overview (should fix).** `:404`, `:518`, R4 + R5.
   - Evidence (computed styles):
     - Overview `.chart-box h2` renders 24px (`--fs-lg`, `dashboard.css:741`, `color: var(--text)`).
     - Partners overrides it to 22px (`--fs-sec`) and `#fff` with `#partners-box h2`.
     - The list page renders three h2s at the same 22px: "Partners", "Groups", "Partners". The page title and a section share both a name and a level.
   - Fix: delete the `#partners-box h2` size and colour override so panels inherit the Overview's heading. Drop the list page's own "Partners" h2 (the nav tab already names the page), or rename the 2-player section. Keep "Groups" and the 2-player section as the panel-level headings.

9. **Tile names are smaller than a Players card name (nit).** `:410` `.partners-names` uses `--fs-fig` (18px). The Players page `.rs-name` on the same `.roster-card` uses `--fs-lead` (20px, `site/players.css:512`). AGENTS.md lists `--fs-lead` as "a player card's name". Fix: use `--fs-lead`, or reuse `.rs-name`.

10. **"1 Runs" (nit).** The BeeRozz + Splitswigs tile reads "1 Runs", and the summary reads "1 Runs together". Fix: singular label at n = 1. The draft copy needs the owner's OK anyway.

11. **The Feedback tab covers "Only this group" on iPhone 16 portrait (nit; site-wide element).** Evidence: r2-iphone-portrait-team.png, where the floating "Feedback" tab sits over the right end of the segmented control. Fix: margin below or beside the control, or note it as an existing site issue.

## Hard rules

- Fun over competition: no leader marks are left (`partners-lead` and "★" are gone). Nothing ranks one player above another, and tile order is by runs played. OK.
- Site symbols and controls only: `.pill pill-sm`, `.roster-seg` / `.roster-seg-btn` (`aria-pressed` styled at `site/players.css:492`), `keepBarsHtml` bars, `.osyn-bar`, `.chart-box`, `.roster-card`, `.rs-*`, `.pivot`. No gold selection. OK.
- `check_styles` passes. Phone text floors hold (`--fs-xs`).

## Owner calls

- A. Uploader-based "exact group" (round-1 #1): non-uploaders don't break a group, so 2-player "Partners" tiles count 3-4 player games. The requester decided this (fix list item 13). It matches the brief's "exact group of uploaders", but it changes what a tile counts, so the owner should confirm it.
- B. Fix-list item 8 hides the mod rows when only one player has mod data. On the 4-player page that removes Splitswigs' Biggest damage turn 345, Biggest block turn 140 and debuffs 5, which round 1 displayed. The owner's "data stays" ruling (redesigns keep every displayed stat) conflicts with this. Either keep the rows, with only that player's value and the dash shown once, or confirm the one-line summary.
- C. New public copy is still in draft and needs the owner's OK, word for word:
  - "Not enough runs yet"
  - "Only {name} has the mod ({k} of {n} runs)"
  - "Nobody has the mod in these runs"
  - "No runs with exactly this group yet"
  - "Also in the run"
  - "Elites killed"
  - "Runs together"
  - "Won"
  - "Fastest win"

## Reconcile with Codex Sol (Opus reviewer, 2026-12-08, after writing the findings above)

`partners-teams-r2-sol.md` existed when I started. I read it only after writing the findings above.

- **Sol 1 (display name inserted as HTML, blocker): agree, new to me.**
  - Confirmed at `js/partners.js:666`: `names[...]` goes into `onlyModOne` unescaped.
  - `names` is raw `nameOf` (`:621`). Every other place escapes it (`th`, `h4`, chips).
  - `clean_name` (`infra/lambda/ingest/handler.py:377`) strips only control characters. Its docstring assumes the page uses `textContent`, which is no longer true here.
  - This is a blocker. Escape it and add a test with `<em>` in a name.
- **Sol 2 (Elites killed counts the owner's survival): agree.**
  - `run.py:443` sets `fight_won = hp_after > 0` per player, so an elite the team won after the owner died counts 0.
  - The round-1 per-player row had the same flaw, so this is not a regression, but the number is now labelled as a team figure. Should fix.
  - A simple fix: an elite counts if any matched copy marks that floor's fight won, deduped by floor.
- **Sol 3 (zero totals become missing): agree.** Same as my finding 1. I rate it a blocker because real data hits the all-zero case: MiLwOrkZ + BeeRozz + Splitswigs shows "Not recorded" for a recorded `[0, 0, 0]`. The test at `tools/test_partners.py:243` must change with the fix.
- **Sol 4 (mod cleanup deletes records; coverage uses `Math.max`): agree.**
  - The deletion is my owner call B.
  - The coverage miscount is new to me and correct: `modK` (`:655`) takes the largest single-metric `k`, not the number of distinct runs with any mod data. Should fix.
  - I also agree with Sol's wording point: "has the mod" asserts something the data only implies.
- **Sol 5 (Hype reconciliation incomplete): agree.**
  - Same as my finding 7. I add the likely cause: `site/boot.js:1344` swaps in the live benchmark only on prod and gamma.
  - On rated coverage: agree that a count with unrated runs hidden can mislead. Reuse the existing "in k of N" small line that the record cells already use, rather than a new pattern.
- **Sol 6 (dead space): agree.** Same as my finding 2.
- **Sol 7 (typography): agree.** Same as my findings 8 (heading size) and 9 (tile name size).
- **Sol 8 (reordered copies give a false "Copies disagree"): agree in code, unproven in data.**
  - `:138` compares raw party arrays while the seat frames now allow other orders. Should fix.
  - On real data no team page showed a "Copies disagree" line: I read every caption on all 28 team-and-toggle views. So no live instance is shown yet.
- **Sol 9 (empty favourites; unlabeled count): agree.**
  - The empty section is my finding 5. I rate it should fix rather than nit, because it is the owner-visible R3.
  - The unlabeled count with no denominator is new to me. Agree as a nit.
- **Sol 10 (duplicate "Partners" heading): agree.** It is part of my finding 8.

Mine that Sol does not have:
- 3: three mod rows can never fill from current stored runs (ingest v16 fields absent).
- 4: phone header names break mid-word.
- 6: a known character labelled "Unknown" in "Also in the run".
- 10: "1 Runs".
- 11: the Feedback tab covers the toggle on phone.
- Owner calls A (uploader-based exact group) and C (draft copy list).

Combined blockers: Sol 1 (unescaped name) and my finding 1 / Sol 3 (zeros shown as missing or "Not recorded").
