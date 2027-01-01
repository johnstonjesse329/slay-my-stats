# Refreshing game data

Part of the [README](../README.md) docs.

After a game update, run `python tools/refresh_game_data.py`. Its requirements are in
`tools/requirements.txt`. `--check` verifies without changing anything, and `--stale` reports whether the
installed game is newer than the committed assets.

A whole patch is two commands, run from the repo folder with the Python that has `pythonnet` (`infra\.venv`):

```powershell
python tools/refresh_game_data.py --worktree refresh-vNNN
python tools/refresh_game_data.py --sync-to-repo ..\smst-wt-refresh-vNNN --apply
```

The first creates `../smst-wt-refresh-vNNN` from a fresh `origin/main` (test knob: `SMS_REFRESH_BASE=<ref>` branches from that ref instead), copies the ignored inputs in (art
folders including `enchantment_images/`, `card_chrome/` and the data JSONs), and runs the refresh there. It
stops early if `pythonnet` is missing, carries cards the game removed forward (their last entry, faces,
portraits and thumbnails) so old runs still render, stops if a field vanished from many entries
(`--allow-vanished` continues), and re-records `tools/art_manifest.json` for the refreshed art folders only.
The second copies the refreshed art and data into the repo folder, saving every replaced or removed file
in a `slay-my-stats-sync-backup-<time>` folder beside it, then checks the art against the manifest. Without
`--apply` it only lists what it would do.

```mermaid
flowchart TB
    pck["game .pck"] -- "GDRE Tools" --> rec[("pck_recover_full/<br/>(ignored)")]
    dll["sts2.dll"]
    rec --> portraits["downscale_portraits.py"]
    rec --> art["downscale_art.py"]
    rec --> chrome["bake_card_chrome.py"]
    rec --> extract["extract_card_data.py<br/>(pythonnet)"]
    dll --> extract
    portraits --> cp["card_portraits/"]
    art --> ra["relic_images/<br/>potion_images/<br/>node_icons/<br/>event_images/"]
    chrome --> cc["card_chrome/"]
    extract --> json["card_data.json<br/>relic_data.json<br/>potion_data.json<br/>(structure + imagePath)"]
    game2["Godot 4.5 .NET<br/>+ pck_recover_full/"] --> export["export_game_data.py"]
    export --> gjson["card_game_data.json<br/>(all of it, as the game renders it)"]
    gjson --> imp["import_game_data.py"]
    json --> imp
    imp --> json2["card_data.json<br/>relic_data.json<br/>potion_data.json<br/>card_variants.json<br/>enchantments_data.json"]
    export --> cf["card_final/ (rendered by the game's own card scene)"]
    json2 -.-> prov["data_provenance.json"]
```

It recovers the game's `.pck` with [GDRE Tools](https://github.com/GDRETools/gdsdecomp/releases), then
re-extracts card, relic and potion data from the game DLL. Next it re-bakes card art and chrome, and checks
that everything came from the same build. The map art of the header band (`ui_icons/map_scroll.webp`) is baked
separately by `tools/bake_map_background.py`. The run page's Act maps art (each act's scroll, path dots,
node icons, visited circle, Ancients and bosses, in `ui_icons/map/`) is baked by `tools/bake_act_map_art.py`.
The page draws the road dots itself, as paths traced from that art (`MAP_DOT_OUTLINE` in `js/run-detail.js`).
The OP board's record icons (attack intents and the Block shield, `ui_icons/stat_*.png`) are baked by `tools/bake_stat_icons.py`.
Three bosses are animated skeletons on the map; `tools/render_spine_bosses.html` renders them to still frames first
and passes them in with `--spine` (steps in its header).

The fight tooltips show the monsters you meet. `tools/render_encounter_art.py` reads every encounter the game
ships out of the extraction (`tools/encounter_manifest.py`: roster, skeleton, scale, skin and slot position),
draws each fight with the game's own Spine skeletons in a small Godot project (`tools/encounter_art_project/`,
run by `tools/godot/`), and writes one trimmed webp per fight to `encounter_art/`. Unlike the other art those
are committed, since the extraction is gitignored and ~3 GB. A fight the game has removed simply has no
picture, and the tooltip drops the image rather than showing a broken one.

If a monster bakes as detached or missing pieces, check its game-side `SetupSkins` and VFX initialization
for a second Spine track. Keep the base idle animation on track 0 and add the combat overlay on track 1 in
`IDLE_OVERLAYS` in `tools/encounter_art_project/render_groups.gd`. Aeonglass needs `_track1/rings_normal`
to assemble its rings around the hourglass. Vantom uses `_tracks/charged_1` and Soul Nexus uses
`tracks/writhe`. Review the WebPs at tooltip size after baking. The `TOOLTIP_FRAMES` in
`tools/render_encounter_art.py` keep the Soul Nexus and Infested Prisms bodies prominent in the preview.
Check combat skin setup too. Skulking Colony needs the `normal` skin that the game applies when Phobia
Mode is off. Record it in `COMBAT_SKINS` so future bakes include the body and limbs.

The other baked art is ignored, and `tools/art_manifest.json` (tracked) lists those served files and their SHA-256 digests. Each bake
script records what it wrote there, so a re-bake shows up in `git diff`; commit it with the change. The bake scripts
refuse to run from a checkout behind `origin/main`, and `tools/deploy.py` and `tools/serve_site.py` refuse to run
when the art on disk differs from the manifest (`python tools/art_manifest.py` lists the differences). Card faces
are 332x454, the size the game's exporter renders.

Each refresh keeps a copy of the card, relic and potion data in `local_data/game_data/<version>/` (and the
per-build snapshot below), and
`tools/diff_game_data.py` writes what changed since the previous version to
`local_data/game_data/changes_<old>_to_<new>.txt`. If a field vanished from most entries (a tooling
regression, not a patch) the report opens with that and the command exits non-zero unless
`--allow-vanished` is passed.

### Game data per build

A run is drawn with the game data of the build it was played on (costs, text, art), not today's.
The data check's `game_values` rule fails when a snapshot differs from its hash in `tools/game_builds_verified.json`
or a recorded snapshot is missing. The one made from the decompiled source's version is also compared with the source. After a snapshot is added
or rightly changed, check its values, run `python tools/record_game_builds.py <build>` and commit the file.

Each refresh also snapshots its build (`tools/game_builds.py`, run by `tools/refresh_game_data.py`):

- `game_art/<hash>.<ext>`: every card face, portrait, relic, potion and enchantment image and their
  thumbnails, named by a hash of the bytes the site serves. Stored once, never changed, never deleted
  (a catalog of any build may name it). `tools/deploy.py` uploads it with the other art, before any catalog.
- `game_builds/<build>.json`: that build's card / relic / potion / enchantment data and art maps, art as
  `/game_art/<hash>` URLs. Both folders are ignored, like the other baked game data; a patch's refresh
  adds to them, and `--sync-to-repo` copies them back without removing anything.

`build_site.py` publishes each snapshot as `catalog-<build>.<hash>.json` and the index `builds.json`
(build -> catalog, which builds are beta). `catalog.json` stays the latest data, for the aggregate pages.
On the Detail tab (`js/game-builds.js`) a run is drawn with, in order: its own build exactly; the
approximate catalog that `tools/game_builds_policy.json` maps its build to (the owner approves each
mapping by writing it there); else the latest catalog. The
last two show an "Approximate" tag on the run (a data-only snapshot has exact data and borrows art with no tag), and an approximate catalog only draws: nothing that
feeds statistics or advice reads it. The first snapshot is v0.114.0; earlier patches' data was only ever
kept as JSON (`local_data/game_data/`), without art.

Beta builds (listed in the policy file) are normal builds: their runs start ticked in the build
filter and count everywhere (profile, aggregates, benchmark, showcase, `solo_standard`). `tools/run_db.py`
marks them `runs.beta` as information only; `tools/check_beta_not_filtering.py` fails when code reads the
beta list to leave runs out. The mod's optional `slay_my_stats_mod.installed_game_version` is stored as
`installedGameVersion` / `runs.installed_game_version`, apart from the run's own `build`, which it never replaces.

A run is never hidden for its game version. A run from a build with no snapshot is published and counted
like any other; a new card, relic or character on it is kept and drawn as a placeholder (only a run that lists
a gameplay-changing mod, or a hand upload naming unknown IDs on a build that does have a snapshot, is still
held for its IDs). Whether the version is real is a label: a run is `versionStatus` "confirmed" when the
bundle has its snapshot or an approved mapping, when a mod upload reported it with a Steam build id that Steam
lists as the current build of a public branch (`public` or `public-beta`; asked once per build id, at ingest, from
`https://api.steamcmd.net/v1/info/2868840`), or when a deploy sealed it from the real game files; otherwise
the run page shows an "Unverified" tag. The registry behind it is `builds/registry.json` in the data bucket
(`infra/lambda/ingest/builds.py`, grow-only; a Steam build id already paired with another version is a
conflict that confirms nothing and shows in the daily digest). Since-change card counts skip a build with no
snapshot until it deploys. `python tools/game_builds.py --check` (run by every deploy, before
the build) fails when an approved mapping points at no snapshot, when a snapshot's art file is missing or changed, or when the build the current game data came
from has no snapshot. It only warns, with run counts, about an ingested build (from the local run database) that has neither a catalog nor a mapping: those builds are left alone and their runs count as `unknown_build`. Draft wording for the "Approximate" tag and its tooltip is in `js/game-builds.js`.

The ingest Lambda bundle carries one compact card table per game build (`measured_cards.json` for costs and junk, `pick_cards.json` for the pick screens; `tools/game_data_resolver.py` `per_build_tables`, deduped by payload version) and resolves each run by its own build. A run of an unmatched build is `unknown_build` there: its rows leave out what needs card data (`listPrice`, `junk`, ...) and carry `unknownBuild`, and its pick screens are skipped (`pickData: unknown_build`); nothing falls back to the current data. `tools/power_curve/power_curve.py` (`use_build`, raises `UnknownBuild`) and `archetypes.py` read the run's own build the same way.

**Shop relic prices** (`relic_prices.json`, committed) come from the decompile: after a game update run `python tools/derive_relic_prices.py --write`. `run.py` reads it to tell whether a shelf relic was affordable, so a changed table needs a `PARSER_VERSION` bump (stored runs are only re-read then).

**Cards a shop sells** (`card_shop.json`, committed): each card's rarity and type as a shop prices it, the base prices, and what earlier game versions had instead. After a game update run `python tools/derive_card_shop.py --write`. `run.py` reads it to tell which cards were on a shop's shelf and whether each one was affordable, so a changed table needs a `PARSER_VERSION` bump.

**Shop price replay** (`shop_prices_seed.py`): on a new game build, run `python tools/check_published.py --data <pulled data> --rule shop_replay`. It fails for a build whose gold paid or shelf rarities stopped matching the replay, or that is newer than `NEWEST` with 20 or more shop visits. Check the merchant code in the decompile (`Entities/Merchant`, `Random`, `Models/Events/FakeMerchant.cs`), update `ERAS` and `NEWEST`, and bump `PARSER_VERSION`.

**The top level is always the newest stable build.** The files every consumer reads as "current" (`card_data.json`, `relic_data.json`, `potion_data.json`, `card_variants.json`, `enchantments_data.json`, `card_game_data.json`, `data_provenance.json`, `card_final/`, `card_portraits/`, `relic_images/`, `potion_images/`, `enchantment_images/`, `thumbs/`) equal the newest non-beta snapshot (version order, beta list in the policy file). Each snapshot stores them byte for byte (its `toplevel` section), so `python tools/game_builds.py --materialise` rebuilds them from it. A refresh on a beta build writes only its snapshot, then materialises the stable build back. The guard (`--check`, and `tools/deploy.py` before the build and again once the export is borrowed) fails when any file there is missing, different or extra, or when the newest stable snapshot is incomplete. Taking a build off the beta list promotes it at the next `--materialise`, only if its snapshot is complete (otherwise it fails and touches nothing). The ingest known-ID list is the union over every snapshot, beta included (`tools/build_known_ids.py`). A snapshot made before this section existed is rebuilt from its own data with `--snapshot <build> --force [--from-root <checkout>]`.

Production's Keeping Up charts refresh their benchmark daily at 4:30 a.m. Central.
EventBridge Scheduler invokes the benchmark Lambda in the production stack. It reads the
production raw uploads for runs currently published on the site and writes aggregate results
to `users/_fight-demand.json.gz`, including how many solo runs of each character got each run rating, by tier,
for the Overview's "Run readings by character" chart. Its Show buttons (You, All players, Both; Both by default) pick which rows are drawn.
It keeps a private cache of each upload's parsed fights (`cache/benchmark-uploads.json.gz`, not served by the site), so a night's run only reads the uploads it hasn't seen.
The cache rebuilds itself after a change to the parsing code.
A rebuild that would not fit in the function's 15 minutes saves what it has read and invokes the function again to carry on, publishing only once everything is read. It does so at most 8 times; after that, or if the cache can't be saved or read back, the run fails and the error alarm fires.
The same refresh publishes `users/_op-runs.json.gz`, every OP win of every published profile with what its tile shows (character, ascension, final deck and relics, turn records; the tile counts the deck's cards beside the records, kept per upload in the same cache), which the OP runs page (`/op-runs`, `site/pages/op-runs.html`) draws with the profile OP board's tiles (`js/op-board.js`). The page shows Standard and Dread runs unless Daily, Blitz or Custom is picked from its mode menu (`?mode=daily`), and the Players page's OP count covers the same two modes. All / Solo / Multi buttons narrow it to solo or multiplayer runs (`?players=solo`). A run tile and its player's name open in the same tab, as do a player's name and OP count on the Players page. The home page's Runs worth a look leads with the three newest of these runs as the same tiles (one on a phone), following its All runs / Solo / Multiplayer switch.
The same refresh publishes the mod's snapshot under `mod/v1/` (`mod_pack.py`), with the synergy file and the advice file it names. A changed `mod_advice.json` rides in the Lambda bundle at deploy and is published by the next refresh (or `{"only":"mod_pack"}`).
Each run the mod uploads names the snapshot it was rated on (`slay_my_stats_mod.health.snapshot`); the process Lambda compares it with `mod/v1/pack.meta.json.gz` and keeps a private note per upload (`snapshots.py`). It is reported for trends. Nothing of it is on a public page, file or profile, and it never delays or refuses an upload.
It also hands the card-reward screens of won runs rated OP, Hype or Mid (solo, standard, on each character's current
card balance, `pick_screens.py`) to the pick model Lambda (`infra/lambda/pick_model/train.py`, with scikit-learn in a
layer), which trains the model and publishes `mod/v1/picks.json.gz` with each character's accuracy on held-out runs, plus the confidence tiers
(`tiers.likely`, and `tierRight`: how often each of the 3, 2 and 1 bar suggestions was right on held-out runs) and a private copy under `cache/pick-models/`.
The mod downloads it daily beside the snapshot; a mod release carries a starter copy.
To rebuild only that snapshot from the saved benchmark and totals, invoke the benchmark Lambda with
`aws lambda invoke --function-name <benchmark fn> --payload '{"only":"mod_pack"}' --cli-binary-format raw-in-base64-out out.json`.
Profile pages use those results when available.
The site build also carries a fallback benchmark (`fight_demand.json`). Pull the live one with `python tools/refresh_fight_demand.py` (read-only S3; `tools/preview.py` and `tools/deploy.py` do it for you, and `build_site.py` refuses a copy older than 3 days unless `SMS_ALLOW_STALE_CUTOFFS=1`). To recompute it from the runs instead, after the game-data refresh:
`python tools/power_curve/fight_demand.py` (writes `fight_demand.json` without the `fetched` stamp, so the build then needs `SMS_ALLOW_STALE_CUTOFFS=1`), which also reads the runs in
`tools/power_curve/gamma_raw/`. Without it the charts are hidden. It also records how many enemies each
encounter fields, from the opening line-up the run files list, which the charts show as a two-icon depth stack (the
icon with a smaller, fainter copy behind it; bosses keep one icon) on a fight's floor, and the hover box names ("3 enemies"). Their energy and cards chart also needs
`python tools/power_curve/export_measured.py` (writes `measured_runs.json`) for logs on this machine. Runs uploaded
through the site carry the same numbers as `measured`, worked out when they were uploaded. It shows only on runs
with an event log. The "Keeping up, fight by fight" chart uses the same `fight_demand.json` and needs nothing else:
it reads each fight's damage taken and turns against the average win on that fight, and ticks the floors that
changed the deck. The offline deck-strength tools need `python tools/extract_power_data.py`, then
`python tools/power_curve/export_strength.py` (writes `deck_strength.json`); nothing on the site reads those.
`power_data.json` also holds every enemy move's damage and hits (base, Tough Enemies, Deadly Enemies, Dread), which the run
database's `tel_turns.intent` is built from. The extractor stops without writing when a move or an attack in the
source was not read. Moves a later game version removed are kept in `RETIRED_MOVES` in
`tools/power_curve/telemetry_report.py`, so older logs still price them.

Text and images are not re-derived, though — that was measurably wrong. Earlier versions re-implemented the
game's text grammar and composited each card in Pillow, which read Tank's 1.5x damage multiplier as an int
(its card said "Take 0% more damage" where the game says 50%) and dropped grammar the game supports.
`tools/export_game_data.py` asks the game instead: it installs the exporter (`tools/ExportCards.cs`, an autoload
that is inert unless `EXPORT_CARDS=1`) into the recovered project in `pck_recover_full/`, builds and runs it,
and it formats every description with the game's own formatters and renders each card through the game's own
card scene. The source lives in this repo because the recovery is rebuilt on every game update. Then
`tools/import_game_data.py` folds the result into the data files above. It needs the **Godot 4.5 .NET** editor
(the non-.NET build cannot run the game's C#) and refuses to copy an export that this run didn't write.
`tools/bake_finished_cards.py` and the hand-ported grammar are kept only as a fallback.

## How the game counts damage taken

Read from game v0.115.0 (commit 5b7e59a8). `CreatureCmd.Damage` adds each hit's unblocked damage to the player's
`DamageTaken` for the floor, whoever dealt it: self-inflicted damage counts, damage carried past 0 HP does not, and
it covers the whole floor, so HP lost outside the fight is in it too. This is the run file's `damage_taken`.

The site's per-fight figures differ on purpose: they count what enemies sent (self-inflicted damage is left out, a
killing blow keeps its overkill). So the run page's arrived-and-blocked breakdown comes from the log, and it is
published only when the log accounts for the run file's figure (`measured.damage_short`). HP lost before the fight,
HP drops logged after it, the HP a self-inflicted killing blow removed and receipts logged outside the fight's turns
are not treated as missing; whatever is left over is.
`tools/number_checks/mod_log.py` (`log_taken`) checks it.

A solo fight whose undone turns can't be settled (`tools/power_curve/kept.py`) publishes only the figures every
possible version of it agrees on (`arrived` only if no version's log misses damage), and no row when the versions
aren't known or agree on nothing. A fight that can't be told from another attempt's gets no row either. The run lists
all these floors in `logUnsettled`, so they are not read as the log stopping.

## How the game credits damage and debuffs

The reference for anything the site says about who did what in multiplayer. Read from game v0.115.0
(commit 5b7e59a8). The game's code is described here, never copied.

The game keeps two per-player counts, `damage_dealt` and `debuffs_applied` (`ExtraPlayerFields`). They pick
the Damage Leader and Debuffer badges. They are saved with a run in progress; a finished run's file keeps
only the badges.

| What | The game's rule | Where in the game | The site |
| --- | --- | --- | --- |
| Damage dealt | HP taken off an enemy by a hit whose dealer is a player. No Block, no overkill. | `CreatureCmd.Damage` | Differs: a fight's split also counts pet, Poison, Doom and other damage. Best turn counts those too, plus Block and overkill on own and pet hits. |
| Osty and other pets | Not counted: the dealer is the pet, not a player. | `CreatureCmd.Damage` | Differs: a pet's hits are its owner's. |
| Poison tick, including extra ones from Accelerant or Outbreak | No dealer is passed, so no one is credited. | `PoisonPower.Trigger` | Differs: shared by whose Poison is on the enemy. |
| Doom kill | A plain kill, not damage: no damage is recorded or credited. | `DoomPower.DoomKill`, `CreatureCmd.Kill` | Differs: shared by whose Doom is on the enemy. |
| Time's Up | An ordinary attack by the player who played it; the enemy's Doom sets its size, then Vulnerable, Weak and the like apply. | `TimesUp`, `CreatureCmd.Damage` | Follows: all to the player who played it. |
| Concoct's Poison | The attacking ally is its applier. Its ticks are Poison: no one. | `ConcoctPower.AfterDamageGiven` | Differs: where the log proves the Poison was Concoct's, it is the Concoct player's (the game names the attacker); otherwise the attacker's. The Concoct player gets it only in game versions whose code for this has been checked (`tools/concoct_fingerprint.py`). Listing a version needs a `PARSER_VERSION` bump with a rebuild scope `line_contains` `"POWER.CONCOCT_POWER"` (`tools/rebuild_scope.py`), so published runs are read again. |
| Debuffs applied | One per time a player puts a debuff on someone else, whatever the amount. A temporary power itself isn't counted, but the Strength loss it applies is. | `DebufferModel.AfterPowerAmountChanged` | Not shown. |
| Damage Leader badge | The highest `damage_dealt` (first player on a tie); multiplayer only, and only if Act 1's history has at least 5 map points. | `Models/Badges/DamageLeader` | Shown as the game awarded it. |

Where the log can't show who applied a stack, that share goes to no one on the site.

Crediting Poison and Doom to the players who applied them, and counting pet hits (Osty) as their owner's, are
deliberate differences from the game: a player built around them should not lose that
damage. Do not "correct" them to match the game.

Checked against stored runs (2026-12-30): of 299 multiplayer runs with a usable log, 18 have a different top
player with and without Poison and Doom. The badge agreed with the count without them in all 18.

The number checks that recompute the site's own split (`damage_owner` and `peak_damage` in
`tools/check_published.py`) differ from this table only where "The site" says so.

**When this is out of date:** the version above is older than `release_info.json` in the game folder. After a
game update, re-read the classes in the third column and repeat the badge comparison on runs from the new build.
