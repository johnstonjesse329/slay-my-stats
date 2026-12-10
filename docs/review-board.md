# Review board

A change is done when everyone on the board has signed it off here.
Everyone on the board reads and writes this file and the per-change files in
`docs/review/`. Nobody relays another member's findings: you write your own.

## Members

- **Requester**: the Claude session that asked for and built the change. It writes the proof packet and the fix rounds.
- **Codex Sol**: the Codex CLI, model `gpt-6.1-sol`, medium effort.
- **Opus reviewer**: a standalone Claude agent on Opus, medium effort. It is never the session that built the change.
- **Owner**: makes the product calls and settles any disagreement the reviewers can't. Reviewers never settle a disagreement among themselves by picking the requester's side.

## Read first (standing steering, not copied here)

1. `C:\Users\johns\.claude\CLAUDE.md`: the owner's global steering.
2. `CLAUDE.md` and `AGENTS.md` in this repo. For UI, the "Styling" and "Visual review baseline" sections are binding.
3. `C:\Users\johns\.claude\projects\e--GitHub-repos-slay-my-stats\memory\MEMORY.md` and the `feedback_*.md` files it lists. These are the owner's rulings. The hard rules include fun over competition (never mark a player as better than another) and using only the symbols and controls the site already uses.
4. For mod changes, the mod repo's own CLAUDE.md, AGENTS.md and TUNING.md.

When a rule here and a steering file disagree, the steering file wins. Flag the conflict in the change's log.

## How a change goes through

0. **Plan review (bug fixes and infra).** Per this repo's CLAUDE.md, the diagnosis and planned change go to Codex Terra (`gpt-6.1-terra`) before building. Record its review as `docs/review/<change>-terra.md` and what it changed in the log.
1. **Kickoff.** The requester adds a change entry below. It holds the owner's request in the owner's words, a project-specific brief (anything the steering files don't already cover), and a link to the proof packet `docs/review/<change>-proof.md`. The packet states what changed, the claim, the evidence (real output, screenshots, tests) and the known gaps.
2. **Independent pass.** Each reviewer writes `docs/review/<change>-r<N>-<member>.md` without reading the other reviewer's file for that round. Start with `VERDICT: sign off` or `VERDICT: don't sign off`, then numbered findings, each with file:line, severity (blocker, should fix, nit), evidence and the fix.
3. **Reconcile.** After both files exist, each reviewer reads the other's file and appends to the change's log: agree, disagree (with the reason), or new. Anything still disputed goes under "Owner calls".
4. **Fix round.** The requester lists each finding with its outcome (fixed, with the commit, or declined, with the reason) in `docs/review/<change>-r<N+1>-fixes.md`. Then the round repeats.
5. **Sign-off.** The change is done when every member line in its entry reads `signed (round N, commit <sha>)`. A deploy past gamma needs all three signatures plus the owner's OK.

Writing rules: append-only, except for your own sign-off line. Put a date and your member name on every log line. Never paste secrets.

## Owner calls (open)

(none)

## Owner calls (settled)

- 2026-12-08, mod-nobars: red stays on pick-one screens with no bars. Owner: "Red stands for hell no like green should mean strong yes". `RedOnNoBarRewards` stays true.

- 2026-12-08, partners-teams (exact group): a game counts as a group's own game when no other site player is in it. Players not on the site are fine; a group needs at least 2 known players. Owner: "outliers are fine - at least 2 players known." This matches the round 2/3 behaviour (partnersExact).
- 2026-12-08, partners-teams (copy): approved as written: "Mod stats are from runs played with the mod." and "Not enough runs yet".

- 2026-12-08, partners-extras: the owner pre-approves a gamma deploy once it is aligned (Terra design review plus both reviewer sign-offs) and implemented. Owner: "Build to gamma for my review once aligned and implemented". Prod still needs the owner's OK.

- 2026-12-08, partners-extras and partners-look, the owner said "Yes" to:
  - Captions: "Runs with two or more of these players together." (Groups) and "Everyone you've played with." (Partners).
  - The ascension range ("A3 to A10").
  - **Final bosses** (Boss · Fought · Won · Win rate).
  - **Most lethal fights**, with the line "Fights that ended the group's runs." (Fight · Fought · Ended the run · Not known · Death rate; owner 2026-12-08 "Sure", with a red bar like Final bosses).
  - Save: the group won the fight and this player was the only one standing after everyone else went down in that same fight (applies to partners-mpstats).

- 2026-12-08, partners-look: the owner dropped the Groups and Partners captions ("They already explain themselves..."). No captions there; this replaces the earlier caption approval.

- 2026-12-08, partners-look: the owner removed the most-played character heads beside names ("Remove."). Nothing on the page explained them, and they read as each player's own character.

- 2026-12-08, partners-extras: the owner approved "Show all N fights" for the Most lethal fights button ("Ok").

- 2026-12-08, partners-extras (Requester): "Not counted: N fights where the result isn't recorded." is owner-approved. It was shown verbatim in the copy request ("Line under the table, shown only when some fights' results can't be told from the runs"), and the owner's "Yes" covered "the earlier copy". (Sol r2-3.)

## Loop rules (owner agreed 2026-12-08: "Agreed otherwise." after setting 5 minutes; Terra-reviewed: docs/review/board-tuning-*.md)
**Levels (owner 2026-12-09: "Yes, add them"; Sol-reviewed).** Every finding gets an ID, a level and evidence; duplicates from the two reviewers merge, keeping both sources.
- **Critical:** wrong or leaked public data, privacy breach, data loss, crash in a real flow, broken deploy, or a hard owner rule broken. Blocks the ship until fixed and the fix is shown working (a test or probe that failed before and passes after).
- **High:** a severe outcome with a concrete path that isn't proven yet. Blocks until fixed, shown impossible, or contained by a guard that fails loudly without breaking uploads or the site. "Not in today's data" alone doesn't clear it.
- **Medium:** real, not blocking. Fixed in this change if it fits the change's single 15-minute budget for optional fixes; otherwise it goes on the running list.
- **Low:** nice to have. Running list only.

Rigor follows the level: probes and repro work go to Critical and High; Medium and Low get one line each. Later rounds review the fixes, what they touch, and open Critical/High findings. A settled finding reopens only with a named reason (a fix changed the assumption it rested on). A disputed level goes to the owner. After round 3, a change with an open Critical or High either waits or drops the affected part, and the slimmer diff gets one more check before it ships.

**Running list:** [`docs/followups.md`](followups.md), shared by every session. Each item has an ID, level, source (change and finding), date, evidence, status and next-look date. Items close with a reason (fixed in a commit, duplicate of another item, disproven, or declined), never by deletion. An overdue item goes to the owner once to be scheduled, deferred or closed. Read it before starting work in that area.

0. **Tier first (owner, 2026-12-08: "I didn't mean to take literally HOURS to fix a single page [and] a few feedback items").**
   - **Small change:** a UI tweak, copy, layout, removing a control, a single owner feedback item, no data/parser/infra/deploy logic.
     - One Codex Sol review plus the requester's own browser check, about 15 minutes in all, then to gamma.
     - No Opus reviewer rounds and no Terra.
   - **Full board:** data, parser, infra, deploy, money/privacy, or anything that changes numbers. These follow the rules below.
   - Extras a reviewer finds beyond what the owner asked for never hold up a ship. They go into a later change.
1. **Rounds.**
   - Every review request states the threat model: guards and safety tools stop accidents, not a deliberate attacker. Only findings an honest mistake or normal use could hit block a ship.
   - One review round. The doer fixes what blocks, then it ships. A second round only when that fix itself broke something. Terra gets one round.
   - Everything else (deliberate-evasion paths, hardening, nits) goes on a known-gaps list in the report, not into another round.
2. **Scope.** After round 1, reviewers check only the new diff and earlier findings.
   - A new finding blocks only if it is material, wherever it is found: a wrong or guessed number, a rule break (fun over competition, styling, copy), data loss, a crash, a broken flow, or an accessibility failure.
   - A minor issue can be deferred, with a note.
3. **Nits never block.**
4. **Stalls.** Repeated churn of the same kind goes to the owner: continue, narrow the scope, or stop.
5. **Time.**
   - Every job runs with a completion notice.
   - A job not finished in **5 minutes** is checked, then retried or replaced (owner: "None of this should take 20 minutes").
   - The owner is told when a review can't be completed.
   - Round start and end times go on the board.
6. **Requester gate.** The requester checks screenshots and numbers before the reviewers see a build.
7. **Copy.**
   - All new public text goes to the owner in one request, before building.
   - Reviewers check against the approved-copy entries here.
8. **Parallel.** Sol and Opus review at the same time. The builder fixes both reviewers' findings in one round.
9. **Gamma.** Per-change owner approval, unless the owner grants a standing approval. Before a deploy, record the commit and any open follow-ups.

## Changes

### partners-teams: Partners page, teams of 2 to 4 players

- **Request (owner):**
  - "Party's in multiplayer to up to 4 per game. We need these combos."
  - "I still don't see up to 4 player support which I have done with a group in my runs all uploaded."
  - Later rulings:
    - "FUN over competition."
    - "using symbols nowhere else on the site"
    - "Lots of dead space in player records on desktop"
    - "Page styling for partners feels flat and doesn't match the rest of the site."
- **Brief:**
  - A combo is the exact group of uploaders who played a run together (2 to 4 players).
  - Tiles count exact-group games, and a group page opens on "Only this group".
  - The page must look like the Overview and profile pages, using their surfaces, type tokens and controls.
  - Teammates usually don't run the mod, so mod-only records must not read as a broken grid.
- **Code:** site repo, branch `partners-groups`, worktree `smst-wt-groups`.
  - Gamma runs `d4682c7` (round 1).
  - Round 2 is being built on top of `b458a98`.
- **Packet:** [partners-teams-proof.md](review/partners-teams-proof.md)
- **Log:**
  - 2026-12-08, Requester: round 1 deployed to gamma `d4682c7`, smoke test passed. Checked on gamma with the 4-player group: no page errors, no page overflow.
  - 2026-12-08, Codex Sol, round 1: don't sign off. See [partners-teams-r1-sol.md](review/partners-teams-r1-sol.md). Its finding 4 (mark tied leaders) is overruled by the owner's fun-over-competition rule.
  - 2026-12-08, Opus reviewer, round 1 (relayed by the requester, because the board didn't exist yet): don't sign off.
    - Blockers: tile counts include bigger parties; the Hype count doesn't match between local and gamma.
    - Should fix:
      - a member listed under "Others" when their seat is unknown
      - a member's own-copy records read with the owner's seat
      - phone lineups clipped
      - favourites sorted alphabetically at n = 1
      - 18 "Not recorded" cells
      - "Most elites killed" is a team stat
      - toggle and "Show all" untested
    - Nits:
      - toggle state carries over between groups
      - unencoded slugs in tile links
      - lineup noise at small samples
      - phone summary link wraps
  - 2026-12-08, Requester: round 2 fix list at [partners-teams-r2-fixes.md](review/partners-teams-r2-fixes.md). It adds the owner's items: dead space, flat styling, AGENTS.md styling, the `.pill` chips and "Others" renamed to "Also in the run".
- **Sign-off:**
  - Requester: open
  - Codex Sol: open
  - Opus reviewer: open

  - 2026-12-08, Requester: rounds 3 to 5 reviewed (files r3/r4/r5 -sol and -opus). Round 5 is 56079f3. Deployed to gamma aa2f396 with op-runs-size, with the owner's OK. Smoke test passed.
  - 2026-12-08, Opus reviewer: the gamma Hype check passes. Gamma's live benchmark gives 0 2 0 0 / 0 0 0 0, matching the page, so the local gap was the benchmark alone (see partners-teams-r5-opus.md).
  - 2026-12-08, Owner on gamma: "Looks good". Asked for ascension info, most lethal enemies for the group, and relic rock-paper-scissors wins. This is a follow-up change, partners-extras.
- **Sign-off (round 5, 56079f3):**
  - Requester: signed
  - Codex Sol: signed
  - Opus reviewer: signed

### restart-private: abandoned fight attempts stay out of everything public

- **Request (owner):** 2026-12-07 "fight restarts ... recorded for study, never on public profiles/pages/files"; 2026-12-09 "Yes, ship it".
- **Tier:** full board (privacy, data, parser).
- **Code:** site branch `restart-attempts-private` merged onto gamma in `ship-restart-private` (worktree `smst-wt-ship-restart`).
- **Packet:** [restart-private-proof.md](review/restart-private-proof.md)
- **Log:**
  - 2026-12-09, Requester: Terra plan review done 2026-12-07 (logbook). Round 1 sent to Sol and Opus in parallel.
- **Sign-off:**
  - Requester: open
  - Codex Sol: open
  - Opus reviewer: open

### mod-nobars: no outlines on pick-one card screens without bars

- **Request (owner):** screenshot of the Crystal Sphere "Choose a Card" with all three cards outlined and no bars. "Why are these highlighted in a rewards screen? No bars, no highlighting for sure."
- **Brief:**
  - The rule covers every pick-one card screen with no suggestion: event and relic rewards, Neow, Blitz packs, combat rewards when the model is silent, and the Brain Leech pick-one grid.
  - Shop inventory and grids that pick 2 or more keep the rules' white outlines (owner, 2026-12-05).
  - Red is an open owner call (see above).
- **Code:** mod repo, branch `reward-nobars`, worktree `smst-mod-wt-rewardnobars`, off gamma `53f1551`.
  - Round 1 is `a063469`.
  - Round 2 is being built.
- **Packet:** [mod-nobars-proof.md](review/mod-nobars-proof.md)
- **Log:**
  - 2026-12-08, Codex Sol, round 1: don't sign off. See [mod-nobars-r1-sol.md](review/mod-nobars-r1-sol.md). Its caller audit found every screen that opens the reward picker.
  - 2026-12-08, Requester: the Terra plan review required for bug fixes was skipped before round 1. It runs before round 2 lands.
  - 2026-12-08, Opus reviewer, round 1 (relayed by the requester): don't sign off.
    - Brain Leech pick-one grid still outlined.
    - Red outline left open for the owner to decide.
    - Doc comment spliced into another.
    - "passed" printed before the new checks run.
    - Wiring untested.
    - Packet understates the scope (combat rewards with no suggestion are affected too).
    - TUNING.md unreleased block missing.
    - Replay wording.
  - 2026-12-08, Terra, Codex Sol and Opus round 2: all don't sign off. Their files are mod-nobars-terra.md, -r2-sol.md and -r2-opus.md (the last with a reconcile section). Shared blockers: the red call (since settled: red stays), and the wiring isn't proven in the game.
  - 2026-12-08, Requester: round 3 is 55166df.
    - Red is a parameter, tested both ways.
    - The grid read fails loudly.
    - pickOne has no defaults.
    - The help log records pick1, and a probe check guards it.
    - Release build OK; probe advice, adviceid, help and shop: 0 FAIL.
    - Installed in the game with the owner's OK (dll md5 c8f82096; previous dll backed up). The built-in advice rev 19 beats the loose rev 18 file.
    - Waiting for the owner's in-game check.
- **Sign-off:**
  - Requester: open
  - Codex Sol: open
  - Opus reviewer: open

- 2026-12-08, Codex Sol, partners-teams round 4 at 16e8852: don't sign off, including when the Gamma Hype check is deferred. Last elite still undercounts when an outsider finishes it and the run ends later without another elite/boss. All other actionable r3 code findings verified fixed; 32 Partners tests and check_styles pass. See [partners-teams-r4-sol.md](review/partners-teams-r4-sol.md).

- 2026-12-08, Codex Sol, partners-teams round 5 at 56079f3: sign off except the gamma Hype check. R4 elite undercount fixed; no regression found. 33 Partners tests, check_styles and five targeted timeline probes pass. See [partners-teams-r5-sol.md](review/partners-teams-r5-sol.md).

- 2026-12-08, Codex Sol, op-runs-size round 1 at e516a81: sign off. No blocking code findings; one nit corrects the proof packet's settled board height (about 1476px, not 777px). check_styles passes; local WebKit desktop and named iPhone 16 orientations preserve /op-runs and showcase behavior. See [op-runs-size-r1-sol.md](review/op-runs-size-r1-sol.md). Independent pass only; no reconcile performed.

- 2026-12-08, Codex Sol, partners-extras round 1 at 5def1d4: don't sign off. Three blockers: ignored HP presence, fallback HP falsely marked known, and conflicting endings counted as boss wins. Two should-fix table issues. Requested suites pass (Partners 46; run_db 12; infra 572 run, 5 skipped; styles OK). Automatic rebuild and independent Gamma data paths verified from code. See [partners-extras-r1-sol.md](review/partners-extras-r1-sol.md). Independent pass only; no reconcile performed.

- 2026-12-08, Codex Sol, partners-notoggle round 1 at c1cf82f: sign off. No findings; 54 Partners tests and check_styles pass. See [partners-notoggle-r1-sol.md](review/partners-notoggle-r1-sol.md). Independent pass only; no reconcile performed. End 20:55 CST, elapsed under five minutes (exact start not captured).

- 2026-12-08 20:56:19 -06:00, Codex Sol, deploy-timing round 1 at fafd80b: don't sign off. Independent review completed; 17 tests pass. Blocker: conditional-PUT body equality can accept another player's same-name slug reservation. Should fix: timing warning can escape and override the deploy result. See [deploy-timing-r1-sol.md](review/deploy-timing-r1-sol.md). Round start: this session's review request; end: 2026-12-08 20:56:19 -06:00. No reconcile performed.

- 2026-12-08, Requester (restart/srcgate session): mod-nobars merged into mod gamma as v0.0.14-test.6 (advice rev 20) and installed on the owner's "Yes, merge it"; board sign-offs were still open at that point.

- 2026-12-09, Codex Sol and Opus reviewer, restart-private round 1 at bdf219d: both don't sign off. Sol: 5 blockers (records publish raw fight index that reveals retries; abandoned events decide which supplemental fields a public row gets; restart-marker identity not validated, can leak a fight or hide a final death; private cleaner strips before derivation can recover; deploy doesn't rebuild contaminated months) + 2 should fix. Opus: 1 blocker (fight_demand.py counts abandoned attempts into a public data file) + 1 should fix (stale unreceived hit) + 3 nits. See restart-private-r1-sol.md, -r1-opus.md. Fix round next (requester).

- 2026-12-09, Requester, restart-private round 2 at 2812873: all 11 findings fixed, none declined (Sol 1-7, Opus 8-11; the Opus nits are inside them). infra 689 OK (4 skipped), power_curve 304 OK, run_db and deploy 23 OK, check_docs 0 problems; no-restart logs identical to e6924a0 across 928 local logs. No real deploy or backfill run. See [restart-private-r2-fixes.md](review/restart-private-r2-fixes.md). Sign-offs still open.

- 2026-12-09, Requester, restart-private round 3: Sol 1-5 fixed, none declined (marker matching over the whole log, pending-hit reset, loader eligibility, conditional private telemetry write, derivation-only backfill that fails loudly). See [restart-private-r3-fixes.md](review/restart-private-r3-fixes.md). Sign-offs still open.

- 2026-12-09, Codex Sol, restart-private round 3 at 157b85a: don't sign off. Critical: abandoned attempt leaks via a late marker in a cut attempt (#1); telemetry 503 after month write leaves the summary short on retry (#4). High: deploy reports success after a failed backfill (#5); reparse can overwrite a concurrent upload (#6, pre-existing, to followups). Medium #7, Low #8. See restart-private-r3-sol.md.
- 2026-12-09, Opus reviewer, round 3 at 157b85a: sign off; 9/12 guards bite, 2 Medium test gaps. See restart-private-r3-opus.md.
- 2026-12-09, Requester, restart-private round 4 (extra, owner-approved): Sol r3 #1, #4, #5 and Opus r3 Medium #1-#2 fixed (whole-log attempt classification, telemetry written before public state, failed backfill fails the deploy, guard tests; one redundant reset removed). #6 and #7 left to followups. See [restart-private-r4-fixes.md](review/restart-private-r4-fixes.md). Sign-offs still open.
- 2026-12-09, Owner: "Ok" to one bounded extra round for Sol #1, #4, #5 plus Opus's two Medium test gaps; #6, #7 to docs/followups.md.
- 2026-12-09, Codex Sol and Opus reviewer, extra round at 248ed92: both don't sign off. Shared Critical: abandoned/unfinished attempt events reach derive() before filtering and leak cross-fight state into later public fights (Sol probe: removed 9->0; Opus: 2 real no-restart logs change). Sol High: deploy can certify without the backfill (raw reparse failure, marker read AccessDenied). Sol #4 verified fixed. See restart-private-r4-sol.md, -r4-opus.md.
- 2026-12-09, Owner: "Yes, run it" to one more ~15-min round: cut abandoned attempts from the log before any public derivation; deploy fails unless the backfill provably finished.
- 2026-12-09, Requester, restart-private round 5 (final fix round): Sol r4 #1 and #3, Opus r4 #1 and #3 fixed. Public readers derive from `public_log()` (abandoned/unfinished attempts removed before derive); identity vs e6924a0 over 858 local logs: 0 differences in derived fights, measured, records 0/1, turn_peaks, check. Deploy certifies only when the backfill provably completed (unreadable marker, failed reparse with a log pass pending, unknowable inputs all exit 1, no stamp). See [restart-private-r5-fixes.md](review/restart-private-r5-fixes.md). Sign-offs still open.
- 2026-12-09, Codex Sol, round 5 at f8cb2f5: don't sign off. #1 Critical (requester rates High: no evidence the mod emits it): an event tagged with the abandoned fight's id arriving after the replay's fight0 and before a late marker is still counted (probe removed 10->1010). Deploy guard #3 verified fixed. Low: report lost a restart-before-first-fight warning. See restart-private-r5-sol.md.
- 2026-12-09, Opus reviewer, round 5 at f8cb2f5: sign off; 972-log identity 0 diffs in every category incl. derived fights. See restart-private-r5-opus.md.
- 2026-12-09, Requester: full infra suite at f8cb2f5 704 OK (4 skipped).
- 2026-12-09, Requester, restart-private round 6: Sol r5 #1 (tagged late events dropped from the public log and reported) and Low #3 fixed; both probes are regressions and fail without the tag check; 972-log identity vs e6924a0: 0 differences in every category. See [restart-private-r6-fixes.md](review/restart-private-r6-fixes.md). Sign-offs still open.
- 2026-12-09, Codex Sol, round 6 at 9164124: don't sign off. Critical: a stale fight1 tagged with another fight still affects classification (probe 10->1010). High (regression): cleaner turns a missing f into 0, dropping valid untagged events (removed 10->0). See restart-private-r6-sol.md. Requester: fixing both under the owner's "Yes, fix and ship"; ownership decided once in a first pass.
- 2026-12-09, Requester, restart-private round 7: Sol r6 Critical and High fixed by one ownership pass (`own_events`: foreign-tagged events leave classification and the public log, untagged events belong to the fight they sit in; the cleaner keeps a missing `f` absent). Both probes are regressions and fail with their guard removed; 972-log identity vs e6924a0: 0 differences in every category. See [restart-private-r7-fixes.md](review/restart-private-r7-fixes.md). Sign-offs still open.
- 2026-12-09, Codex Sol, round 7 at 808b12b: don't sign off. Round-6 stale-fight1 fixed; restart-marker exemption endorsed; fixture retag OK (Low: assert the death survives). High #1 (replay whose events omit f) and Medium #2 (second cleaning turns None into 0) both need untagged events. Requester: shown impossible from the writer: the mod tags every entry with the current fight (slay-my-stats-mod SlayMyStatsCode/EventLog.cs:175, Fight = Math.Max(_fight, 0)) and Restore requires f (EventLog.cs:143). Level dropped to Low per the levels rule (TD-9); shipping under the owner's "Yes, fix and ship". Sign-off: Opus signed (round 5 + identity 972/0 at each later round by the fixer); Sol open on TD-9 only.
