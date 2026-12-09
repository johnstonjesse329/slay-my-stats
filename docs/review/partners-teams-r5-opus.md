VERDICT: sign off (round 5, commit 56079f3), on everything except the gamma Hype check, which stays open until it is run after deploy

Opus reviewer, round 5, 2026-12-08. Code `smst-wt-groups` at `56079f3`, read-only. File refs are `js/partners.js` unless named.

How I checked:
- Read `partners-teams-r5-fixes.md` and `partners-teams-r5.diff`, and `run.py` `extract_fights` (`:347-464`) and `extract_timeline` (`:467`) to confirm what the new code relies on.
- `python tools/test_partners.py`: 33 pass. `tools/check_styles.py`: OK.
- Real local data (`local_data/users`): a Node harness loads `partners.js` at `16e8852` (round 4) and at `56079f3`, attaches `_coop.json.gz` links the way `site/boot.js` `attachCoopLinks` does, and runs `partnersLoadTeam` plus `partnersElites` on every group and partner, on both toggles ("Played together" and exact group).
- An alignment probe over every run in `local_data/users` that has fights (16,850 runs).

## Round-4 finding

| # | Finding | Status |
|---|---|---|
| Opus r4 nit 1 / Sol r4-1 | An elite only an outsider survived, followed by a loss in a normal fight, counted 0 | Fixed (`:206-216`). The rule now also counts an elite when any copy's timeline has a later floor of any type. The position match still uses the elite/boss list. The new test (`tools/test_partners.py:298-307`) covers: a later monster fight gives 1, a later rest site gives 1, and nothing after it gives 0. |
| Opus r4 nit 2 | Proof shot taken before lazy card art loaded | Evidence only, no code change needed. |
| Opus 3 / Sol 3 | Hype local vs gamma | Open. It can only be checked on gamma after deploy. |

## Regression checks

- **The new code assumes timeline elite and boss nodes match fights one to one. They do.** `extract_fights` and `extract_timeline` walk the same `map_point_history` nodes. Fights keeps only `elite`/`boss` nodes, in the same order. `floor` is a global node index across acts, not reset per act (`run.py:475`, `:491`), so `floor < lastFloor` is a valid "later" test across acts. In the probe, all 16,850 runs with fights also have a timeline. The k-th elite/boss timeline node has the same type as the k-th elite/boss fight in every one (0 mismatches).
- **Fallback when a copy has no timeline:** `floors` is empty for that copy, so `floor` stays `undefined` and the round-4 rule applies. This never happens on real data (0 runs without a timeline).
- **Elite totals on real data are unchanged.** Owner MiLwOrkZ, all 7 teams × 2 toggles, round 4 → round 5:

  | Team | Played together (runs / elites) | Exact group (runs / elites) |
  |---|---|---|
  | Atkins + Beerozz | 31 / 80 → 80 | 24 / 66 → 66 |
  | Atkins + Beerozz + Splitswigs | 7 / 14 → 14 | 7 / 14 → 14 |
  | Atkins + Splitswigs | 27 / 82 → 82 | 20 / 68 → 68 |
  | Beerozz + Splitswigs | 8 / 18 → 18 | 1 / 4 → 4 |
  | Atkins | 80 / 213 → 213 | 29 / 65 → 65 |
  | Beerozz | 42 / 100 → 100 | 10 / 16 → 16 |
  | Splitswigs | 87 / 289 → 289 | 59 / 203 → 203 |

  The output is byte-identical. Atkins + Splitswigs 68 / 82 matches what I recorded in round 4. I also ran the same comparison for all 12 owners in `local_data` that have co-op links: 0 differences. That is expected: the new path counts only an elite that every copy marks lost and that is last in the elite/boss list, with the run continuing afterwards, and no local run has that case. The unit test covers it.
- Nothing else in the diff changed. The rest of `partnersElites` (the `owner.run.won` rule, `k < longest - 1`, any copy `won`, null when no copy lists fights) is as in round 4.

## Findings

None.

## Notes (not findings)

- The site-wide Feedback tab overlap on phone is unchanged and stays out of scope, as agreed in round 3.
- Hard rules: no ranking or leader marks were added. No styles changed (`check_styles` OK). Every shown number on real data is the same as in round 4.

## Sign-off

I sign off on round 5 at `56079f3` for everything except the gamma Hype check. That check stays open until it is run on gamma after deploy and the numbers are recorded in the packet.

## Reconcile with Codex Sol (after writing the above)

`partners-teams-r5-sol.md` gives the same verdict ("sign off except the gamma Hype check"). It says the r4 finding is fixed, finds no regression and reports 33 tests passing. We agree, and there is nothing to reconcile.

## Addendum: the gamma Hype check (Opus reviewer, 2026-12-08)

FINAL VERDICT (whole change, partners-teams through round 5, `56079f3`, on gamma as `aa2f396`): sign off. Nothing is open.

The coordinator read this from gamma: Splitswigs' page, team atkins+beerozz+milworkz, "Only this group", 7 runs, columns Splitswigs, Atkins, BeeRozz, MiLwOrkZ. Hype `0 2 0 0`, OP `0 0 0 0`.

How I checked:
- A Node harness loads the app's own JS: `run.read_dashboard_js()` at `56079f3`, plus `build_site.build_catalog()`, with DOM stubs. It builds the team the page's way (`partnersLoadTeam`, then `partnersExact`), with owner Splitswigs and `local_data/users`.
- It counts Hype and OP with the page's own `partnersReading` and `partnersRateCount`, twice. First with the local built-in `fight_demand.json`, then with gamma's live `DATA.fightDemand`, saved by the coordinator to `scratchpad/r5/gamma-fightDemand.json`.
- Each reading uses a fresh copy of the run, so `runReadingOf`'s per-object cache can't carry a reading from one benchmark to the other.
- The matched runs agree with gamma: 7 together and 7 exact. The column order is splitswigs, atkins, beerozz, milworkz.
- All 7 runs are rated under both benchmarks, so no "k of N" caption.

Totals (Splitswigs, Atkins, BeeRozz, MiLwOrkZ):

| Benchmark | Hype | OP |
|---|---|---|
| Local built-in `fight_demand.json` | 1 3 0 1 | 1 0 0 0 |
| Gamma live benchmark | **0 2 0 0** | **0 0 0 0** |

**Pass.** The gamma-benchmark totals match what gamma shows exactly. The local/gamma gap comes from the benchmark alone. The two benchmarks differ in their cuts (act 1 guard is `[0.778, 1.386]` locally and `[0.759, 1.552]` on gamma; run guard is `[0.812, 1.313]` locally and `[0.767, 1.487]` on gamma). They also differ in the winners' encounter averages (90 vs 91 encounters), so each run's pace and guard move too, not only the cut lines.

Each run, as verdict with run pace `p` and guard `g`. "ahead" is Hype; "OP" counts as OP only.

| Run ts | Won | Benchmark | Splitswigs | Atkins | BeeRozz | MiLwOrkZ |
|---|---|---|---|---|---|---|
| 1774322233 | yes | local | **OP** p0.946 g1.661 | behind p0.946 g0.801 | meeting p0.946 g1.035 | meeting p0.946 g0.888 |
| | | gamma | meeting p0.863 g1.396 | behind p0.863 g0.673 | meeting p0.863 g0.870 | behind p0.863 g0.746 |
| 1775440314 | no | local | behind p0.792 g0.481 | behind p0.792 g0.513 | behind p0.792 g0.601 | behind p0.792 g0.532 |
| | | gamma | behind p0.809 g0.433 | behind p0.809 g0.462 | behind p0.809 g0.541 | behind p0.809 g0.479 |
| 1775443838 | yes | local | meeting p0.878 g0.819 | **ahead** p0.878 g1.755 | meeting p0.878 g1.199 | meeting p0.878 g0.920 |
| | | gamma | behind p0.841 g0.727 | **ahead** p0.841 g1.559 | meeting p0.841 g1.065 | meeting p0.841 g0.817 |
| 1775511801 | no | local | behind p0.905 g0.660 | **ahead** p0.905 g4.154 | behind p0.905 g0.625 | behind p0.905 g0.589 |
| | | gamma | behind p0.956 g0.756 | **ahead** p0.956 g4.758 | behind p0.956 g0.716 | behind p0.956 g0.674 |
| 1777429286 | yes | local | behind p1.104 g0.735 | meeting p1.104 g1.279 | meeting p1.104 g0.877 | meeting p1.104 g1.020 |
| | | gamma | behind p1.051 g0.622 | meeting p1.051 g1.082 | behind p1.051 g0.742 | meeting p1.051 g0.863 |
| 1778388951 | no | local | meeting p0.996 g0.837 | behind p0.996 g0.607 | meeting p0.996 g1.025 | meeting p0.996 g1.186 |
| | | gamma | behind p0.976 g0.718 | behind p0.976 g0.520 | meeting p0.976 g0.878 | meeting p0.976 g1.017 |
| 1795363991 | yes | local | **ahead** p1.136 g1.376 | **ahead** p1.136 g1.155 | meeting p1.136 g0.819 | **ahead** p1.136 g1.161 |
| | | gamma | meeting p1.073 g1.138 | meeting p1.073 g0.956 | behind p1.073 g0.677 | meeting p1.073 g0.960 |

What moved between the benchmarks:
- Splitswigs' OP run (1774322233) falls to meeting on gamma.
- Run 1795363991 falls from ahead to meeting for Splitswigs, Atkins and MiLwOrkZ. That accounts for the local extra Hype of 1, 1 and 1.
- Atkins' two Hype runs (1775443838 and 1775511801) stay ahead under both benchmarks: gamma's 2.

The round-1 gap is now explained too. `partners-teams-proof.md` gap 2 recorded "local 2, gamma 0" for this owner. Locally, Splitswigs has 1 Hype run and 1 OP run. Round 1 counted the OP run as Hype as well (Sol r1-1, fixed in round 2), which gives 2. Gamma's benchmark gives 0.

Harness and data: `C:\Users\johns\AppData\Local\Temp\claude\s\804000766246\scratchpad\r5\hype.js` (run: `node hype.js <local_data> splitswigs atkins+beerozz+milworkz <fight_demand.json> gamma-fightDemand.json`).

FINAL VERDICT: sign off on partners-teams (round 5, `56079f3`), with the gamma Hype check passed. No open items from this reviewer.
