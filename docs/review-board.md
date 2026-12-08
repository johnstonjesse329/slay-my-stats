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
