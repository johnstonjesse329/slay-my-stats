# partners-extras, round 2: Opus reviewer (2026-12-08)

## Round 2 (commit 19aa1ef)

VERDICT: don't sign off

tl;dr: every round 1 finding from me and from Sol is fixed, and my hand count still matches on v17 and v16 data. The one blocker is new in this round. The new per-copy check (Sol 3) matches a fight by its encounter ID without checking which floor it was on. So when a run ends in an encounter the group had already beaten earlier in the same run, the earlier win becomes "Not known" and the run is wrongly counted in "copies disagree". The fix is one condition plus a test. Nothing needs the owner.

Code: `E:/GitHub repos/smst-wt-extras` at 19aa1ef (worktree clean, nothing committed). Diff: partners-extras-r2.diff. I read partners-extras-r1-sol.md for this round as the coordinator asked. I have not read partners-extras-r2-sol.md.

### What I ran

- Tests:
  - `test_partners`: 49 OK.
  - `test_run_db`: 12 OK.
  - `infra/tests` (unittest): 573 OK, 5 skipped.
  - `check_styles`: OK.
  - `build_site.py`: OK.
- v17 data: I rebuilt the scratch v17 copy of splitswigs's profile with this commit's `handler.rebuild_profile`. Result: 864 runs, 0 dropped, all with `end`. I put back `_coop.json.gz` as before.
- Preview servers:
  - Port 8149 served the v17 scratch data.
  - Port 8148 served the repo folder's `local_data/users` (v16).
  - Both servers are stopped.
- Playwright: Chromium at 1920; iPhone 16 portrait and landscape in WebKit. No page errors; the only 404s are the local `/auth/feedback` calls. Page overflow is 0 at all three sizes.
- Screenshots:
  - [v17 iPhone 16 portrait](shots/extras-opus-r2-v17-port.png)
  - [its fights panels, cropped](shots/extras-opus-r2-v17-port-fights.png)
  - [v17 1920](shots/extras-opus-r2-v17-desk.png)
  - [v16 1920](shots/extras-opus-r2-v16-desk.png)

### Hand count, milworkz + atkins + beerozz + splitswigs (7 runs, 4–3)

I re-derived the counts from the raw copies. They are the same 7 runs as in round 1.

- **v17 Final bosses:** Queen Boss 4 / 3 / 75%, Test Subject Boss 1 / 1 / 100%. Matches.
- **v17 Most lethal fights:** Mytes 2/1/0/50%, Slumbering Beetle 2/1/0/50%, Queen Boss 4/1/0/25%, Seapunk 6/0/0/0%, Sludge Spinner 6/0/0/0%. The counts match. The order now follows the signed sort: most ended, then rate.
- **v16 Final bosses:** Queen 4 / 3 / 100% (over the 3 known results), plus "Not counted: 1 fight...". Queen now reads "Fought 4" in both tables, so my round 1 finding 2 is fixed.
- Ascension "A0 to A2" and Hype/OP 1 3 0 1 / 0 0 0 1 are unchanged.

### Round 1 findings

| Finding | Status | Evidence |
|---|---|---|
| Opus 1, Sol 1: `hpKnown` ignored | Fixed | js/partners.js:456 skips `hpKnown === false`. The new test feeds real parser output (`test_hp_known_false_from_the_real_parser_is_never_a_death`). |
| Sol 2: missing seat borrows seat 0's HP | Fixed | run.py:340-346 returns False when the seat is missing. Covered by the new test in test_ingest. |
| Sol 3: conflicting end blocks give a confirmed win | Fixed, but adds a regression | See finding R2-1 below. |
| Sol 4: lethal sort ignores rate | Fixed | js/partners.js:575. The page shows 50% rows above the 25% row when ended counts tie. |
| Sol 5: caption about the denominator | Set aside by the owner (no extra copy) | Accepted. |
| Opus 2: two different "Fought" counts | Fixed | js/partners.js:550-556. The rate leaves unknowns out. A run abandoned at the boss is now left out of the table, not called "result isn't recorded". |
| Opus 3: new copy not approved | Resolved | The owner approved "Show all N fights", and the coordinator says "Not counted" was approved earlier. |
| Opus 4: phone hides Rate | Fixed | `.partners-fit`, js/partners.js:707-709. The Lethal table no longer scrolls on iPhone 16 portrait (0px, was 71px) and every column shows. Final bosses also fits. |
| Opus 5: dead space at 1920 | Fixed | `.partners-fights { align-items: start }`. The Final bosses panel now sizes to its content. |
| Opus 6: two kinds of dash | Fixed | A single `PARTNERS_NONE` "—" is used everywhere. |
| Opus 7: preview setup | Process note | Still applies to the packet. |

### Findings

R2-1. **Blocker (regression from 5def1d4): a run that ends in an encounter it already beat earlier marks the earlier win as a conflict.**

- **Where:** js/partners.js:523-528 (`claimed`) and :531.
- **The bug:** `claimed` is true for any fight whose encounter or fight ID is named by a lost copy's `end` block. It never checks that the matched node is the one the run ended on. An earlier node with the same ID has `passed` set, so `passed && claimed` makes it a conflict with outcome "unknown".
- **Probe:** an elite `ENC.EEL` fought and beaten at floor 6, then the run ends at the same elite at floor 14, with both copies' `end` agreeing. The script is [partners-extras-r2-opus-probe.py](partners-extras-r2-opus-probe.py).
  - 19aa1ef gives `conflict [True]` and Lethal EEL 2 fought / 1 ended / **1 Not known** / **100%**.
  - 5def1d4 gives `conflict [False]` and 2 / 1 / 0 / 50%, which is correct.
  - The page then adds the run to "copies disagree" even though no copy disagrees.
- **Real data:** in splitswigs's 879 raw runs, 3 of 577 lost runs end in an elite fought earlier in the same run:
  - 1779751266, Terror Eel at 1:6
  - 1786158485, Decimillipede at 2:24
  - 1789513958, Bygone Effigy at 1:8

  These 3 are solo runs. In a group, the same elite can come back the same way.
- **Fix:** count a copy's claim only at the latest node in that copy's own timeline whose `enc`/`fight` matches the end block's ID. Add `&& n.key === <that node's key>` to the `some` check.
  - Sol's case still works with this fix, because there bob's copy holds that boss only at floor 40.
  - Add the repeat-elite probe above as a test: expect 2/1/0/50% and no conflict.

No other regressions found:

- The ascension guard, `end` block, run_db and deploy rebuild paths are unchanged apart from `_hp_known`.
- The tables use only existing classes, the `.osyn-bar` bar and the `.pill` control.
- Nothing ranks players.

### Sign-off

I will sign off once R2-1 is fixed with its test, and the hand-count group above still reads the same.
