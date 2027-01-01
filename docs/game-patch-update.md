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

## A new build needs no action to show

Runs from a build we have no snapshot for are published and counted straight away, tagged "Unverified"
until the version is confirmed: by the snapshot (or an approved mapping) shipping, by a mod upload that
reports the version with a Steam build id Steam lists as the current build of `public` or `public-beta`
(one lookup per new build id, made by the ingest Lambda; a failed lookup is retried after an hour at the
earliest), or by the deploy sealing it from the real game files. Those confirmations are kept in the data
bucket's `builds/registry.json` (grow-only). A deploy seals every snapshot whose Steam build id build_watch
recorded (`tools/deploy.py seal_builds`) and prints a loud `WARNING` line when the registry paired that
version with other build ids. A Steam build id already paired with another version is a conflict: it
confirms nothing and the daily digest lists it, with the versions still unverified and their run counts.
The daily digest also carries a "Card data" line: current when every run build newer than the stable
card data has a snapshot (it names the newest snapshot), or NOT current with the uncovered builds and
their run counts. The deploy writes the snapshot list into the bundle's `game_version.json`.
Shipping the snapshot recounts the since-change card tallies (the known-IDs hash changes, so the deploy
rebuilds the profiles).

## Checklist

### 1. Detect and back up

**Automatic:** the hourly build watch (`tools/build_watch.py`, registered by `tools/install_build_watch.ps1` as the
task "SlayMyStats build watch") does the first two items below. When the installed build has no game-data
snapshot it copies the .pck, `sts2.dll` and its assemblies to `D:\SlayMyStats\build_archive\<version>-<commit>\`
(`--archive-root` / `SMS_BUILD_ARCHIVE`; complete only with `manifest.json`), compiles the mod's `gamma`
against it, runs `check_patches.py`, and writes one alert line (`local_data/build_watch/alerts.log`) with the
data-only snapshot commands. The hourly pass is a cheap local read; heavy work starts only for a new build with no
snapshot. Then the watch takes the data-only snapshot itself (`tools/auto_snapshot.py`): it runs
`refresh_game_data.py --worktree refresh-<v>` (own worktree, 40 min limit) and `data_only_snapshot.py <v>
<worktree>\local_data\game_data\<v> <data root>` (5 min limit; it calls `game_builds.snapshot_data_only`) and logs both to
`local_data/build_watch/auto_snapshot_<v>.log`. It starts only when the game is not running, Steam is not mid-update
(appmanifest `StateFlags` exactly 4 and `TargetBuildID` 0 or equal to `buildid`; `BytesToDownload` is ignored because Steam leaves stale values there) and no other auto-snapshot runs; the build (version, commit,
sha256 of the .pck and `sts2.dll`) must be identical before and after, or the result is discarded. A skipped hour
is quiet (reason in `state.json`) and retried the next hour, so a closed game or a PC that was off only delays it
(the task has "run as soon as possible after a missed start" and a 4-hour limit; start `install_build_watch.ps1`
again to re-register after changing it). A failed attempt waits 6 hours; after 3 failures one alert is raised and
it stops until the build changes or `build_watch.py --retry-snapshot` is passed. The snapshot only adds
`game_builds/<v>.json` in the repo folder (an existing file is never replaced) and is checked afterwards; success
raises one `SNAPSHOT TAKEN` alert. Nothing is shipped, deployed or sent to AWS, and the top-level data files are
never written: promoting a stable build to the top level and shipping stay manual. `--no-auto-snapshot` turns it off
(the alert then carries the commands, as before). It never writes the top-level data files.
The watch also opens the data branch and pushes it (`tools/auto_queue.py`), every run once a snapshot the watch itself
took exists (recorded as `taken` in the state; a build that was already covered when the task was installed is never
prepared), so a failed git step is retried without redoing the extraction. In a temporary worktree
`../smst-wt-data-<v>` off a freshly fetched `origin/main` it copies the snapshots (read only), regenerates
`card_versions.json` and `card_versions_changes.json`, stages only those two files, commits on the branch `data-<v>`
(the message lists the changed and new cards by the game's names) and pushes it (never forced). Releasing it is
`tools/golive.py data-<v>`, by hand.
With no tracked change there is no branch, only the alert line "snapshot <v> taken; card_versions unchanged, so no data
branch was needed". A branch already on origin is left alone; 3 failures raise one alert and the build is
marked given up (no more hourly fetches) until `--retry-snapshot`; a missing snapshot file fails before any git call;
every command it runs (the 40-minute refresh, the 5-minute snapshot, git) starts in its own process group
and a timeout kills the whole process tree; the worktree is removed afterwards, also on failure (the same cleanup removes the refresh
worktree and branch of a failed snapshot). `--no-auto-queue` turns it off. Merging, shipping and promoting a stable build
to the top level stay manual; the daily digest line is the status report.
To look without touching anything: `python tools/build_watch.py --dry-run` classifies the installed build and prints
what the run would do (no state, alert, popup, archive, branch or git change). To run the snapshot path once for real
without touching the repo folder's `game_builds/`, state or alerts:
`python tools/auto_snapshot.py --out-root <scratch dir outside the repo>` (the snapshot lands in
`<dir>\game_builds\<v>.json`, state in `<dir>\state`; nothing is queued).
The hourly task is local-only and never calls AWS (the deploy already warns about unmatched builds with run counts). `--prod` is a manual check: it also reads the process Lambda's log for held `BUILD.*` runs (the ingest no longer holds runs for their build, so this finds only holds from before that change) (players by last 4 of the Steam ID, runs per
build); a build held on prod with no snapshot or mapping is an alert until you clear it with `--resolved <build>`.
Exit 0 = nothing to do, 2 = action needed, 1 = a check failed (a failed prod scan is never read as zero held).
Each run's new alert lines (same once-per-build rule as `alerts.log`: a new build with its mod-check result, a collision,
an archive that keeps failing, a held build) and each distinct failed check (exit 1) also raise one popup window on the
desktop, titled "Slay My Stats build watch" (several alerts in one run share one window). It is a standard Windows message
box (ctypes, no packages), topmost, and stays until dismissed; a detached process shows it, so the watch exits at once.
A popup that cannot be launched is logged to `local_data/build_watch/popup_errors.log` and never changes the exit code.
`--no-popup` turns popups off; `--test-popup` shows one sample and exits (the old `--no-toast`/`--test-toast` still work).
An old build from a Steam depot download (`download_depot 2868840 2868841 <manifest>`, then move the folder to
`D:\SlayMyStats\depots\`) is archived with `python tools/build_watch.py --from <folder>`, which prints the
snapshot commands with `--game <folder>` and never touches the real install. The same version with another
commit than its snapshot is flagged as a collision for the owner.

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
- [ ] `python tools/derive_relic_prices.py --write` (shop list prices from the new decompile). A changed
      `relic_prices.json` needs a `PARSER_VERSION` bump, since stored runs are only re-read then
      (`tools/test_derive_relic_prices.py` fails until both are done).
- [ ] `python tools/derive_card_shop.py --write` (the cards a shop sells, with rarity and type). A changed
      `card_shop.json` needs a `PARSER_VERSION` bump too (`tools/test_derive_card_shop.py` fails until
      both are done).
- [ ] When a character is added or a starting deck changes, update `STARTING_DECKS` in `js/run-detail.js`
      and `STARTING_CARDS` in `tools/check_published.py` from `Models/Characters/*.cs`.
- [ ] Check `shop_prices_seed.py` against the new decompile's merchant and random code, then raise its
      `NEWEST`. Once the build has shop visits, `python tools/check_published.py --data <pulled data>
      --rule shop_replay` shows whether its prices still match.
- [ ] Read `local_data/game_data/changes_<old>_to_<new>.txt` (`tools/diff_game_data.py`) for
      reworked cards: card stats count only runs since a card's last change.
- [ ] `game_ids.json` is from the new build (`tools/refresh_game_data.py` writes it; on its own,
      `python tools/extract_game_ids.py`). The Lambda bundle fails if it is older than the newest snapshot.
- [ ] Redeploy so the Lambda's `known_ids.json` is rebuilt, or new IDs are held as unknown (lesson
      from the Fool patch, 2026-11-13).
- [ ] Runs keep their own build's data: per-build catalogs and art; a build with no saved data is
      drawn with the nearest one and labelled **Approximate**.

### 4. Beta builds

- [ ] A beta build is a normal build: its runs count everywhere (profile, filters, benchmark,
      showcase, OP runs, pick screens, run_db). The beta list in `tools/game_builds_policy.json` is a
      label only and never leaves runs out; `tools/check_beta_not_filtering.py` guards this.
- [ ] **Do not copy beta data into the repo folder's top-level ignored files** (`card_data.json`,
      `card_final/`, thumbnails). Deploys borrow those from the repo folder, so every session's next
      deploy would ship beta data to everyone. Only the additive, per-build folders (`game_art/`,
      `game_builds/`) are safe to copy in.

### 5. Ship

- [ ] Mod: version push to gamma, install locally, play a run on the new build, then ask the owner
      about a Workshop release (with the change note in the same message).
- [ ] Site: check a local preview (`python build_site.py`, then `python tools/serve_site.py`) in a browser,
      then release with `tools/golive.py`.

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
- Gap closed 2026-12-12: the hourly build watch flags a new build (step 1).
