VERDICT: don't sign off

Opus reviewer, round 3, 2026-12-08. Code `smst-wt-groups` at `877d10f`, read-only. File refs are `js/partners.js` unless named.

How I checked:
- `tools/test_partners.py`: 31 pass. `tools/check_styles.py`: OK. `build_site.py`: OK.
- Local build served on :8143. Chromium at 1920x1080 went through every tile on MiLwOrkZ's and Atkins' pages (7 + 7 teams), both toggle positions each. I read the summary figures, every record row, captions, heading sizes, the `.grid-2` panel and table widths, page overflow, and page errors (none).
- For every matched run on those 14 teams (134 distinct runs), I compared each copy's elite-and-boss list. All copies list the same sequence, so the index alignment in `partnersElites` holds on real data.
- WebKit iPhone 16 portrait and landscape on 4 team pages (3- and 4-player, pair, the 1-run group), both toggles. I measured the toggle buttons, table overflow and "Also in the run" cells, and took a full-panel screenshot in portrait (MiLwOrkZ + Atkins + Splitswigs, "Played together").
- Compared with the Overview (`.chart-box h2`, `.group-head`) and the Players page (`.roster-seg-btn`, `.rs-name`).
- I did not check gamma.

## Round-2 findings

Mine:

| # | Finding | Status |
|---|---|---|
| 1 | Recorded zeros shown as missing (blocker) | Fixed. MiLwOrkZ's Flawless 0 shows `0`. The 1-run trio shows `0 0 0`, not "Not recorded". Atkins' recorded debuff peak shows `0 in 1 of 29`. The test now covers both. |
| 2 | Dead space | Fixed. Records and Lineups sit side by side in `.grid-2` (916 px each at 1920) and stack on phone. See finding 5 for what is left. |
| 3 | Three mod rows empty everywhere | Fixed. Rows nobody has data for are dropped (`partnersShowRow`, `:223`); no "Not recorded" mod row is left on any of the 28 views. |
| 4 | Phone headers break mid-word | Fixed for names. W–L still breaks in the lineups table: see finding 2. |
| 5 | Section of "Not enough runs yet" | Fixed. The 4-player group has no Favourites panel. When only some players qualify, the others still show the line (Atkins + Splitswigs, 2 runs). That is acceptable. |
| 6 | Known character labelled "Unknown" | Fixed. A non-uploader is the icon at team size; on-site players get a pill. |
| 7 | Hype gap, local vs gamma | Not closed. See finding 3. |
| 8 | Headings don't match the Overview | Fixed for panels: every panel h2 is 24px, the same as the Overview's `.chart-box h2`. The list page section headings have a new problem: see finding 4. |
| 9 | Tile names smaller than Players | Fixed: `.rs-name`. |
| 10 | "1 Runs" | Fixed: "1 Run", "1 Run together". |
| 11 | Feedback tab over the toggle | Made worse, not fixed. See finding 1. |
| 12 (r1) | Lineup noise at small samples | Still a nit with no action, as before. |

Sol's:

| # | Finding | Status |
|---|---|---|
| 1 | Names inserted as HTML | Fixed. The one-player line is gone; the test stubs a real `escapeHtml` and checks `<em>` in lineups. |
| 2 | Elites from the owner's survival | Fixed. Counted once per elite if any copy marks it won. Real data: every copy has the same elite/boss sequence, so the positional match is sound. |
| 3 | Zero totals as missing | Fixed (my 1). |
| 4 | Mod cleanup deletes records; `Math.max` coverage | Fixed. Splitswigs' 345 / 140 / 5 are back on the 4-player page; coverage is per row and per player. |
| 5 | Hype reconciliation; rated coverage | Rated coverage fixed ("in 19 of 20" on Hype and OP when a run is unrated). Reconciliation still open: finding 3. |
| 6 | Dead space | Fixed (my 2). |
| 7 | Typography | Fixed (my 8, 9). |
| 8 | Reordered copies flagged as disagreeing | Fixed, with tests. No "Copies disagree" caption on any of the 28 views. See nit 7. |
| 9 | Empty favourites; unlabeled count | Fixed. Counts read "in 3 of 27 runs". |
| 10 | Duplicate "Partners" heading | Half fixed: the levels now differ, but the word is still repeated. See finding 4. |

## Findings

1. **Phone toggle: the text wraps to two lines and is clipped, and the Feedback tab still covers the page (should fix; a regression from fix 12).** `js/partners.js:491-492`.
   - Evidence: WebKit iPhone 16 portrait. Each button is 119 x 38 px with `white-space: normal`. "Played / together" and "Only this / group" each take two lines, and the bottom of "together" and "group" is cut off (my screenshot of the partners box, MiLwOrkZ + Atkins + Splitswigs). The Players page's `.roster-seg-btn` on the same phone stays on one line (`nowrap`). The requester's own r3-iphone-portrait-team.png shows the same two-line buttons.
   - The gutter does not keep the Feedback tab off the page. The tab is fixed to the window, so it covers whatever scrolls under it: in my screenshot it sits on Splitswigs' "in 26 of 27" OP cell, and in r3-iphone-portrait-list.png it sits on the Atkins + Splitswigs tile. That is the site-wide tab, not a Partners problem.
   - AGENTS.md "Styling": one control system, shared `.roster-seg`. Partners now restyles it on phone (`height: auto`, wrapping, own padding).
   - Fix: remove both rules at `:491-492`, so the toggle renders as on the Players page, on one line. Leave the Feedback tab as a site-wide item (for the owner, or a separate change).

2. **Phone lineups: W–L breaks at the dash when "Also in the run" is shown (should fix; my round-2 finding 4 for this table).** `:639`, `:467`.
   - Evidence: WebKit iPhone 16 portrait, MiLwOrkZ + Atkins + Splitswigs, "Played together". The header reads "W– / L" and every value breaks: "2– / 4", "2– / 2", "1– / 0". Each extra's pill wraps under its icon, so those rows are twice as tall.
   - Cause: the W–L cell is a bare `<td>` with no `nowrap` (`:458` covers only `td > a`, `td > b` and `.partners-side`), and `.partners-lineups .partners-side` is set to wrap (`:467`).
   - Fix: `white-space: nowrap` on the lineups W–L header and cells. Recheck at iPhone 16 portrait with a 3-member team in "Played together". If the extras column still squeezes the table, let `.partners-wrap` scroll rather than break numbers.

3. **The round-1 Hype gap (local 2 vs gamma 0) is still not reconciled (should fix before sign-off).** Fix list item 13 says "To be checked on gamma"; no result is recorded.
   - This has been open since round 1, where it was a blocker. The likely cause is the same as I gave in round 2 (`site/boot.js` swaps in the live benchmark only on prod and gamma hostnames). It is still unverified.
   - Fix: on gamma, for one team, compare each player's Hype/OP count with the readings of the same runs on that player's Overview or run pages. Record the numbers in the packet.

4. **List page: the section headings are smaller than the tile names they group, and "Partners" is still used twice (nit).** `:445`, `:568`.
   - Evidence: computed sizes on MiLwOrkZ's list at 1920: the page h2 "Partners" is 24px, the section h3s "Groups" and "Partners" are 16px (`--fs-md`), and the tile names inside them are 20px (`--fs-lead`). The section label reads below its own content (r3-desk-list.png). AGENTS.md lists `--fs-sec` (22px) for "section headings".
   - Fix: give `.partners-list-section > h3` `--fs-sec`, and rename the 2-player section (for example "Pairs" or "Duos", owner's wording) so the page title and a section don't share a name.

5. **Lineups panel has a block of empty space under its table on desktop (nit, no action unless the owner flags it).** The requester raised this. At 1920 on the 4-player group, both panels are 916 x 706 and the lineup table ends around two-thirds down. `.grid-2` stretches both panels to the same height, as on the Overview, so I would keep it.

6. **"Played together" on the 4-player group says "Includes games with other players." when there are none (nit).** `:681`.
   - Evidence: MiLwOrkZ + Atkins + BeeRozz + Splitswigs: both toggle positions show the same 7 runs and the same numbers. A party is at most 4, so the caption's claim can't be true here.
   - Fix: show the caption only when the "together" set has more runs than the exact set; or hide the toggle when the group is already 4 players.

7. **`partnersDisagree` flags a copy with no party list as disagreeing (nit, no live case).** `:158` returns true when one copy has `party` and the other doesn't. A missing field is not a disagreement. No real run hit it (no "Copies disagree" caption on any view). Fix: return false when either copy lacks a party.

8. **"Needs the mod" under each mod row plus the caption below the table say the same thing (nit).** `:703`, `:706`. The requester raised this too. On the 4-player page that is three "Needs the mod" notes and one caption. Fix: keep one. The per-row note is closer to the data; the caption is new copy that needs the owner's OK anyway.

## Hard rules

- Fun over competition: no leader marks and no ranking. Tiles sort by runs played. OK.
- Site symbols and controls only: `.chart-box`, `.grid-2`, `.group-head`, `.roster-card`, `.rs-*`, `.pill pill-sm`, `.roster-seg`, `.pivot`, `keepBarsHtml`, `.osyn-bar`. The one departure is the phone restyle of `.roster-seg-btn` (finding 1).
- Data stays: the mod records hidden in round 2 are back. No stat shown in round 1 is missing on the views I read.
- `check_styles` passes; no text under `--fs-xs`.

## Owner calls (still open)

- A: whether "exact group" means uploaders only (current) or the whole party.
- C: new public copy, word for word: "Mod stats are from runs played with the mod.", "in {k} of {n} runs", "Run together" / "Runs together", "Run" / "Runs", "Not enough runs yet", "No runs with exactly this group yet", "Also in the run", "Elites killed", "Won", "Fastest win", "Needs the mod", "Includes games with other players.".

## Reconcile with Codex Sol (Opus reviewer, 2026-12-08, after writing the findings above)

`partners-teams-r3-sol.md` existed when I started. I read it only after writing the findings above.

- **Sol 1 (phone toggle labels clipped): agree.** Same as my finding 1. Sol adds the cause: the parent `.roster-seg` keeps `height: 40px; overflow: hidden` (`site/players.css:485`) while only the buttons get `height: auto`. My screenshot shows the clipping. Our fixes differ: Sol would let the parent grow; I would remove the phone override so the labels stay on one line like the Players page, and treat the Feedback tab as a site-wide item. Either closes the clipping. I prefer mine because it keeps the shared control unchanged (AGENTS.md "one control system").
- **Sol 2 (elites a non-uploader finished count 0): agree, new to me.** `m.players` holds only uploaders, so an elite where every selected player died and a teammate who isn't on the site (or, under "Played together", an uploader outside the group) finished it counts 0. My real-data check only showed that the copies line up. It can't see this case, because no copy exists for the player who finished the fight. Should fix. A possible fix from data the copies already carry: an elite counts as won when the run continues past it (any copy lists a later fight) or the run was won. That doesn't depend on who survived.
- **Sol 3 (Hype gap unverified): agree.** Same as my finding 3.
- **Sol's round-2 table, Sol 10 marked fixed: partly disagree.** The levels now differ (h2 vs h3), but the list page still says "Partners" twice, and the section h3s (16px) are smaller than the tile names under them (20px). My finding 4, a nit.
- **Sol's note on Opus 4 ("trio-with-extras case is not pictured"):** I pictured it. W–L breaks at the dash in that case: my finding 2.

Mine that Sol does not have: 2 (W–L breaks in phone lineups), 4 (list section heading size and the repeated name), 5 (Lineups empty space, no action), 6 (wrong "Includes games with other players." caption on the 4-player group), 7 (missing party counted as disagreement), 8 (duplicate mod note and caption).

Combined, nothing blocks on correctness or safety. Before sign-off: the toggle clipping (both of us), elites finished by a player outside the group (Sol 2), W–L wrapping on phone (my 2), and the Hype reconciliation on gamma (both of us).
