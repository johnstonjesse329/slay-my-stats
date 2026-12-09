VERDICT: don't sign off

# partners-extras, round 1: Opus reviewer (2026-12-08)

Code: `E:/GitHub repos/smst-wt-extras`, branch partners-extras at 5def1d4 (worktree clean; read-only, nothing committed). Independent pass: I did not read partners-extras-r1-sol.md.

tl;dr: the numbers are right on real data. Both tables match my hand count on the 4-player group, on today's v16 data and on a v17 rebuild of one copy. Nothing ranks players. Tests and check_styles pass. Two things block sign-off. First, the page ignores the new `hpKnown` flag, so a missing HP is still read as 0, which the design said must not happen. Second, the two tables give different "Fought" counts for the same boss whenever a result is not known, and that is the case on all of prod's data until the rebuild. Both fixes are small. Two new lines of public copy also still need the owner's OK.

## What I ran (evidence)

- Tests:
  - `tools/test_partners.py`: 46 OK.
  - `tools/test_run_db.py`: 12 OK.
  - `infra/tests` (unittest discover; pytest is not in the venv): 572 OK, 5 skipped.
  - `tools/check_styles.py`: OK (3 stylesheets, 27 inline sources).
- Build and serve:
  - `python build_site.py` built OK.
  - `tools/serve_site.py --port 8148` with `SMS_LOCAL_USERS` set to the repo folder's `local_data/users`. The worktree has no `local_data/`, so without this the server has no data.
- Second server, port 8149, with v17 data. I copied local_data into the scratchpad and rebuilt splitswigs's profile from its 93 local raw uploads with this branch's `handler.rebuild_profile` (864 runs, all with `end`). I put back splitswigs's `_coop.json.gz`, because the local `coop/` copy is partial. This is the only way to see v17 records on the page today.
- Playwright: desktop in Chromium at 1920x1080, then the `iPhone 16` and `iPhone 16 landscape` presets in WebKit.
  - Group page `/u/milworkz#partners/atkins+beerozz+splitswigs` and the list page, on both servers.
  - No page errors. The only 404s are the local `/auth/feedback` endpoints, which are not part of this change.
  - Page overflow is 0 at all three sizes.
  - Screenshots: [v17 1920](shots/extras-opus-r1-g4-v17-desk.png), [v17 portrait](shots/extras-opus-r1-g4-v17-port.png), [v17 landscape](shots/extras-opus-r1-g4-v17-land.png), [v16 1920](shots/extras-opus-r1-g4-v16-desk.png), [v16 portrait](shots/extras-opus-r1-g4-v16-port.png), [list 1920](shots/extras-opus-r1-list16-desk.png).
- Hype/OP for milworkz+atkins+beerozz+splitswigs: 1 3 0 1 / 0 0 0 1. This matches the packet.
- Controls:
  - "Show all 52 fights" switches to 52 rows and the pill reads "Show fewer".
  - The choice holds across the Played together / Only this group toggle.
  - It resets to 5 rows on another team (atkins+splitswigs).
- Real-data checks of the v17 parser, run on splitswigs's 879 raw runs:
  - None rejected by the ascension guard.
  - `end.room_type` values are lowercase `monster/elite/boss/event/...`, which matches what partners.js expects.
  - No lost, not-abandoned run where `end` disagrees with the last timeline node.
  - In all 7 A10 runs with two act 3 bosses, the two stages are on separate floors (47 and 48), so they never collapse into one act:floor key.
  - On all 52 multiplayer combat deaths, every seat is at 0 HP in the last node. The "every seat at 0" rule therefore holds in real multiplayer data.
  - `hpKnown` is true on all 27,449 nodes.

### Hand count: milworkz + atkins + beerozz + splitswigs, only this group (7 runs, 4-3)

I took these from the raw copies, not from the page code. All 4 copies of each run list the same encounters, and the losses are at 0 HP in every copy.

| Run ts | Won | Last fight | Act 3 boss |
|---|---|---|---|
| 1774322231 | yes | Queen (3:44) | Queen |
| 1775440313 | no | Mytes (2:28), all at 0 | none |
| 1775443838 | yes | Queen | Queen |
| 1775511801 | no | Slumbering Beetle (2:24), all at 0 | none |
| 1777429285 | yes | Test Subject | Test Subject |
| 1778388951 | no | Queen (3:44), all at 0 | Queen |
| 1795363989 | yes | Queen | Queen |

- **Final bosses**, expected Queen 4 fought / 3 won (75%) and Test Subject 1/1.
  - v17 page: Queen 4 / 3 / 75%, Test Subject 1 / 1 / 100%. Matches.
  - v16 page: Queen 3 / 3 / 100%, Test Subject 1/1, plus "Not counted: 1 fight...". This matches the design's rule (the Queen loss has no `end`), but see finding 2.
- **Most lethal fights**, expected from my count:
  - Queen 4 fought, 1 ended (25%).
  - Mytes 2 / 1 (50%).
  - Slumbering Beetle 2 / 1 (50%).
  - Seapunk 6 / 0.
  - Sludge Spinner 6 / 0.
  - The v17 page shows exactly these. The v16 page shows the 3 losses as Not known (Queen 4/0/1, Mytes 2/0/1, Beetle 2/0/1) with rate 0%, as designed.
- **Ascension**: tile "A0 to A2". Lineup rows A0, A1 and A2. These agree.

### Fun over competition

- The new tables are about encounters only: Final bosses, Most lethal fights, and the ascension tile and column.
- No per-player figure was added.
- No marks, stars, highlight colours or player order was added.
- The summary figures override the global `.card .value` gold to `--text`, so gold is not used.
- Dread uses the site's existing mark via `ascHtml`.
- The bars are the existing `.osyn-bar`, and the pills are the existing `.pill`.
- Nothing ranks players.

### Known open questions, answered from the code

1. **Rebuild after the parser bump: automatic on deploy.**
   - `tools/deploy.py:1024` calls `rebuild_held_runs(stage)` after `deploy_site` and `smoke_test_site` in every deploy.
   - It compares `PARSER_VERSION` (read from run.py, deploy.py:514), the stats layout and the known-ID hash with the marker `analytics/deploy/profile-rebuild.json` in the stage's bucket (deploy.py:132, 546-557).
   - v17 is not equal to the stored 16, so it runs `tools/rebuild_profiles.py --all --strict --bucket <stage bucket>` and then `rebuild_stats.py`, and writes the marker.
   - A failure only prints a warning and leaves the marker alone, so the next deploy retries (deploy.py:568-570).
   - For a short time after the site upload and before the rebuild finishes, the new page reads old records. They show as Not known, which is harmless.
   - Runs with no raw copy keep their record, with no `end`. The local copy lists none (`noRaw` totals 0 across 13,885 local runs), so after the rebuild nearly every run gets `end`.
2. **Gamma does not share prod's data.**
   - Each stack makes its own bucket, `{name_prefix}-data` (infra/slay_my_stats/slay_my_stats_stack.py:411-413).
   - deploy.py:131 maps gamma to `slay-my-stats-gamma-data` and prod to `slay-my-stats-data`.
   - The gamma deploy rebuild writes only gamma's bucket.
   - Gamma gets prod data only as a copy, through `tools/seed_gamma.py`, which copies prod into gamma and never writes prod.
   - A gamma deploy is therefore safe for prod. It re-parses gamma's copy of prod's raw/ with v17.

## Findings

1. **Blocker: the page ignores `hpKnown`, so a v17 seat with no recorded HP is read as dead.**
   - Where: js/partners.js:450-455 (`partnersSeatHp`).
   - The function accepts any numeric `hpAfter`. In v17 the parser still writes `hpAfter: 0` when the save has no `current_hp`: run.py:616 (`ps.get("current_hp", 0)`), and `_plain_number` for non-numbers. The parser marks these nodes `hpKnown: false`, and the parser's own test checks exactly that (test_ingest `test_a_missing_local_seat_hp_is_marked_not_zero_filled`: `hpAfter` 0 with `hpKnown` False).
   - The comment at :448 says "a missing value is never read as 0", but here it is.
   - Effect: such a seat counts as "zero", so a fight can be charged as "Ended the run" (or a boss as lost) on a guessed HP. That breaks burden item 1 and design rev 4 item 1, which says "`hpKnown` ... or null HP instead of 0".
   - Real data has 0 such nodes today (27,449 checked), but this is the guard the design added for exactly this class.
   - The unit test `test_missing_hp_is_unknown_never_zero` only covers a node with no `hpAfter` key, so it cannot catch this.
   - Fix: in `partnersSeatHp`, skip a node when `n.hpKnown === false`. Records before v17 have no key and keep today's behaviour. Add a test where one seat has `hpAfter: 0, hpKnown: false` with an `end` that names the fight, and expect `unknown`.
2. **Should fix: the two tables disagree on how often the group fought a boss.**
   - Where: js/partners.js:536-545 (`partnersBosses`, `r.fought++` only for passed or ended).
   - Evidence: on today's data (all v16, which is prod until the rebuild), Final bosses shows "Queen Boss, Fought 3, Won 3, 100%". The panel next to it shows "Queen Boss, Fought 4, Not known 1". See the [v16 1920 shot](shots/extras-opus-r1-g4-v16-desk.png).
   - The same thing will stay true for any run whose copies conflict or that has no raw copy.
   - "Fought" is in the owner-approved columns, so it should mean what the Lethal table's "Fought" means.
   - Fix: count every reached act 3 boss in `fought`. Leave unknowns out of the rate only: `rate = won / (fought - unknown)`. The table then reads 4 / 3 with the rate taken over the 3 known.
   - Then either keep the "Not counted" line, or (simpler, and in line with "show, don't explain") add the same "Not known" column the Lethal table has. Adding the column needs the owner's OK, since the approved columns are Boss · Fought · Won · Win rate.
   - Also: `unknown` lumps in "other" outcomes (abandoned at the boss, js/partners.js:546), which the line then calls "the result isn't recorded". That is not true for an abandoned run.
3. **Should fix: two lines of new public copy without the owner's OK.**
   - Where: js/partners.js:67 and :74.
   - The board's approved copy (review-board.md, settled 2026-12-08) covers the column names, "Fights that ended the group's runs." and the ascension range. It does not cover:
     - `notCounted`: "Not counted: 1 fight where the result isn't recorded."
     - `showAllFights`: "Show all 52 fights". The code itself marks this one `// draft`.
   - CLAUDE.md and the user-facing-text rule say new copy is a draft until the owner OKs it.
   - Fix: put both, verbatim, to the owner for approval in the round-2 packet. For `notCounted`, consider dropping the line in favour of finding 2's column (the owner cut the captions as "They already explain themselves").
4. **Should fix: on iPhone 16 portrait, Most lethal fights hides its Rate column.**
   - Where: js/partners.js:694 (`width: max-content` in the phone block).
   - Evidence: in the [portrait shot](shots/extras-opus-r1-g4-v17-port.png) the table scrolls sideways by 71px. "Not known" is cut to "Not kn" and Rate is off screen.
   - Rate is the figure the table is sorted by and named for, and it is the one a phone user cannot see without scrolling.
   - Landscape and 1920 are fine.
   - Fix, either of:
     - Hide the Not known column in the phone block, as `.partners-lu-pct` is hidden for Lineups. Its count is already folded into the rate's denominator.
     - Let the header cells wrap (`white-space: normal` is already set for thead) and drop `max-content` for this table, so its 5 short columns fit 393px.
5. **Nit: dead space beside Final bosses at 1920.**
   - Where: js/partners.js:944.
   - The two-row Final bosses panel is stretched to the height of the Lethal panel in the same `grid-2`, which leaves about 200px of empty panel. See the [v17 1920 shot](shots/extras-opus-r1-g4-v17-desk.png). The owner has flagged dead space on this page before.
   - Fix: `align-self: start` on that panel, or let it size to its content.
6. **Nit: two dashes for "no value" in one view.**
   - Lethal's null rate uses "-" (:937, like `partnersPct`). The new lineup ascension cell (:842) and Player records use "—".
   - Pick one, preferably the "—" that Player records already show.
7. **Nit (process, not code): the worktree preview needs `SMS_LOCAL_USERS`.**
   - The packet says the worktree "has the needed gitignored data files copied in", but there is no `local_data/` and no `relic_data.json` there.
   - Without `SMS_LOCAL_USERS` the preview has no profiles.
   - Without `relic_data.json`, a local `rebuild_profiles.py` from this worktree finds no known IDs and stops before rebuilding. My first rebuild here called the handler directly and printed known_ids None, which means held runs would not be held.
   - Note this in the packet for round 2.

## Items I checked and found sound

- **Ascension guard.**
  - `RunRejected` is caught before the generic `ValueError` (handler.py:714).
  - `guarded` is keyed by `start_time`, which equals the published `ts` (run.py:1395).
  - `keep = no_raw | (guarded - spool.ts)` keeps the published record only when no other raw copy of that run parsed.
  - Early-ending runs are still dropped.
  - `--strict` does not treat a guarded run as a failure.
  - The local build (run.py:2727), `build_user_blob.py` and benchmark.py:159 all catch the new exception.
- **`end` block.** Missing values become None, never False or "". run_db's `killed_by` prefers `end`, with the old guess only for older records. The run_db schema, docstring and test are updated, as AGENTS.md "When the run record changes" requires.
- **Combat alignment.** The act:floor key holds on real data. An event fight is matched by its fight id. A boss in dispute between copies is left out and listed.
- **Ascension disagreement between copies** feeds the existing disagreement note.

## Fixes to sign off

To sign off: fix finding 1 with its test, fix finding 2, and get the owner's verdict on finding 3's copy. Finding 4 is wanted in the same round. I recommend a re-check of the new numbers on gamma after the deploy rebuild, using the same hand-count group.
