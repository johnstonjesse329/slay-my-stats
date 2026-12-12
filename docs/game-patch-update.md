# Updating for a new game patch: lessons learned

A living checklist for when Slay the Spire 2 ships a new build. Started 2026-12-10 from the
v0.114 -> v0.115.0 (beta) update. Add a dated lesson at the bottom every time a patch teaches
something new.

## How tonight's patch showed up

Nobody noticed the game had updated. The game patched itself (sts2.dll timestamped 20:23), and we
found out only because the next mod build failed to compile: v0.115 removed
`CharacterStats.TotalWins` / `TotalLosses`. `tools/check_patches.py` reported 40 checked, 0 problems,
because it checks Harmony patch targets, not every game member the mod's code reads.

**Lesson:** the build is the real compatibility check; `check_patches.py` is only part of it. Start
every patch day by detecting the new build on purpose (below), not by tripping over it.

## Checklist

### 1. Detect and back up

- [ ] Compare the installed build with ours: `python tools/refresh_game_data.py --stale` (site repo).
- [ ] Note the build string and whether it is a **beta** branch build.
- [ ] Back up the player's saves before the game runs any mod build against the new version
      (tonight: `local_data/save_backups/before-v115-test-20261210`, 13 files).
- [ ] Back up the installed mod build (tonight: `local_data/mod_backups/v0.0.14-test.10`).

### 2. Mod (slay-my-stats-mod)

- [ ] Rebuild against the new `sts2.dll`. A compile error is a removed or renamed game member.
- [ ] Run `python tools/check_patches.py` (patch targets, including the tiny-IL inlining guard) and
      `python tools/check_mod_rules.py` (Workshop rules: ModStorage, no direct File/Directory).
- [ ] Run every Probe self-test.
- [ ] For a changed save schema, find the game's own migration (tonight: `ProgressSaveV26ToV27`,
      flat totals -> `standard_stats` solo) and follow its mapping exactly. Read both layouts, validate
      a whole entry before copying, never delete, keep backups uniquely named.
- [ ] **Remember the Workshop copy.** The published Workshop version outranks local test builds for
      every subscriber, and tonight's Workshop v0.0.14 hit the same broken code under v0.115. A fix
      on gamma protects nobody until it is released.
- [ ] Before a Workshop release, test in the real game on the new build: launch, read the mod's log,
      and exercise every write path the change touches (tonight: carry-over read path passed; the
      write path, opening an empty modded profile, was still to do).

### 3. Site (slay-my-stats)

- [ ] `python tools/refresh_game_data.py` (GDRE recovery, data extraction, game-rendered cards,
      art bake). It now resumes after an interruption and bakes thumbnails incrementally.
- [ ] Read `local_data/game_data/changes_<old>_to_<new>.txt` (`tools/diff_game_data.py`) for
      reworked cards: card stats count only runs since a card's last change.
- [ ] Redeploy so the Lambda's `known_ids.json` is rebuilt, or new IDs are held as unknown (lesson
      from the Fool patch, 2026-11-13).
- [ ] Runs keep their own build's data: per-build catalogs and art; a build with no saved data is
      drawn with the nearest one and labelled **Approximate**.

### 4. Beta builds

- [ ] Beta-build runs stay out of the benchmark, showcase, OP runs and pick screens
      (`BENCHMARK_INCLUDE_BETA=1` to include them).
- [ ] **Do not copy beta data into the repo folder's top-level ignored files** (`card_data.json`,
      `card_final/`, thumbnails). Deploys borrow those from the repo folder, so every session's next
      deploy would ship beta data to everyone. Only the additive, per-build folders (`game_art/`,
      `game_builds/`) are safe to copy in.

### 5. Ship

- [ ] Mod: version push to gamma, install locally, play a run on the new build, then ask the owner
      about a Workshop release (with the change note in the same message).
- [ ] Site: gamma, check in a browser, then prod.

## Lessons log

- **2026-12-10 (v0.115.0 beta)**
  - The patch was found by a failed build, not by a check. Detect it first (step 1).
  - `check_patches.py` passing did not mean the mod worked; removed members in plain code only
    show up at compile time.
  - A save-schema change breaks the Workshop copy for every player at once; the fix needs a release,
    not just a gamma build.
  - The carry-over had no log of what it read, so its first in-game test could not be judged.
    Logging each character's read and decision (mod v0.0.15-test.3) fixed that blind spot before the
    test. Add logging before testing, not after.
  - Beta data in the repo folder would ship to prod through any session's deploy.
  - The same evening also moved the mod's files into the game's ModStorage per the published mod
    rules, and started sending `installed_game_version` with uploads, so the site can tell which
    build a run was played on.

## Open from tonight

- Mod: carry-over write path untested in game; Workshop v0.0.15 release waiting on that test.
- Site: `versioned-game-data` branch not yet merged; beta-safe handling of top-level files still
  being fixed.
- Gap: nothing flags a new game build automatically. Candidate: a `--stale` check at session start
  or in the mod's `local_check.py`.
