# partners-extras: design (Requester, 2026-12-08), for Terra plan review

## Request (owner, on gamma Partners team page)
"Looks good but we're missing ascension information. Also would like to see most lethal enemies for the group. If we can find this, also who won the most rock-paper-scissors contesting for relic picks." Then: "And win rates on final bosses too." Then: "Also how many times a player 'saved' the run by surviving a fight by themselves." Then: "Build to gamma for my review once aligned and implemented" (gamma pre-approved after alignment; prod needs the owner's OK).

Binding: owner's hard rule fun over competition (no marks ranking players; per-player counts shown side by side, neutrally); only symbols/controls the site already uses; data stays; AGENTS.md Styling; copy has no em dashes and new public text needs the owner's OK.

## What the data has (research, 3408 local multiplayer runs)
- Ascension: `run.asc` on every run (0-10); `runAsc`/`ascHtml` in js/data.js. All seats share it.
- Every seat's timeline from one copy: `run.timeline` (owner) plus `partySeats[slot].timeline` (others), with `enc`, `type` (monster/elite/boss), `act`, `floor`, `hpBefore`, `hpAfter`, `dmg`. On all 3408 runs.
- Who ended the run: no `killedBy` in parsed output; the last combat node of a lost run (all seats hpAfter 0) is it, as tools/run_db.py derives `killed_by`.
- Final boss: last `type=="boss"` node with act 3 (A10 has two act 3 bosses; take the last). `run.won` for the outcome. Site has `aggregateFinalBossWins` (js/render-helpers.js ~549, ACT3_BOSS_IDS) for per-player rates; no per-boss or per-group version.
- Rock-paper-scissors: NOT recorded. The game's history keeps only each player's final relic. The game raises `TreasureRoomRelicSynchronizer.RelicsAwarded(List<RelicPickingResult>, bool)`; each result has relic, player, and `fight` (players involved, rounds of moves Rock/Paper/Scissors).
- Saves: NOT recoverable from history. A player who dies mid-fight is revived after a won fight, so history never shows a 0-HP seat after a won fight (0 qualifying cases in 3408 runs). The mod logs `die` events but with the creature's name only, no slot, and they aren't uploaded.

## Plan
### Part A: site only (js/partners.js), all runs, ships first
1. Ascension: the A-level (`ascHtml(runAsc(run))`) in each Lineups row, and in the summary tiles the ascension range of the shown runs (e.g. "A3 to A10"; one value when all equal). If copies disagree on ascension, partnersDisagree flags it.
2. Final bosses: a "Final bosses" table for the group: each act 3 final boss the group reached, with W-L and win % (`.osyn-bar` like Synergies), from the owner copy's last act 3 boss node and `run.won`. Group-level, not per player (all seats share the outcome).
3. Toughest fights: a "Toughest fights" table (title draft; avoids "lethal" ranking players): encounters ranked by how often they ended the group's run (deaths), then by total damage the group took there (sum of `dmg` across all seats' timeline nodes for that encounter), with times fought. Top 5 with "Show all" (existing pill). Encounter names from the existing encounter label helper.
   Per-player damage per encounter is available but not shown, to avoid ranking players.
### Part B: mod + ingest + site, counts only games played with the updated mod
4. Relic rock-paper-scissors: the mod subscribes to `RelicsAwarded` and logs, per treasure, each contested relic: winner seat, players involved, moves per round. The owner's mod sees the whole contest, so one player with the mod covers the group. Upload it with the run (mod ingest), carry it into the parsed run's treasure timeline entry (`relicFight`), and show on the Partners page a plain per-player count of contests played and won, side by side, no marks. Caption: from games played with the mod (approved caption reused).
5. Saves: the mod adds the dead creature's slot to its `die` event (players only) and the ingest records per fight which seats died. A save = a won fight where every other seat died during that fight and this seat survived. Per-player count, side by side, no marks. Same mod-only caption.
   Until data exists, rows 4 and 5 are hidden (data-stays rule: nothing to hide yet).

### Process
- Part A: one doer on js/partners.js + tests; reviewers Sol + Opus; deploy to gamma (pre-approved).
- Part B: mod change (new mod branch off gamma 53f1551 lineage, after mod-nobars lands or on top of it), ingest/run.py change (infra), site rows; Terra reviews this design for both code and infra together; each piece reviewed by Sol + Opus; mod installed in the owner's game only with the owner's OK; site part deploys to gamma.

## Questions for Terra
- Anything else that could make history-based saves possible?
- Is the last-node "killer" right for multiplayer (does a run end on the encounter that killed everyone)?
- Final boss from the owner copy only: risk if copies disagree?
- Ingest/schema: where should relic fights and per-fight deaths live so old runs stay valid?
- Copy and framing against the fun-over-competition rule.

---
## Revision 2 after Terra r1 (Requester, 2026-12-08). Disposition of partners-extras-terra.md
1. A1 accepted. Lineup rows aggregate runs, so each row shows the range of ascensions it covers ("A3 to A10", one value when all equal, Dread shown with the site's existing Dread mark via ascHtml/runAsc, unknown left out of the range and never shown as A0). Summary tile is the same range over the shown runs. partnersDisagree adds ascension: a run whose copies disagree on ascension uses the owner copy and is listed in the existing disagreement note.
2. A2 accepted. The table counts every act 3 boss encounter the group reached (A10's two stages are separate rows, as aggregateFinalBossWins does). Outcome per encounter: won if any copy's fight entry says won, or any copy's timeline has a later floor, or the run was won; lost if it is the run's terminal combat death (point 4); otherwise unknown and left out of the rate, with the count of unknowns shown. Tests: A10 win at stage 1 then loss at stage 2, both won, incomplete history.
3. A2 accepted. Encounters are aligned across copies by act and floor; a copy that disagrees on the boss at that floor puts the run in the disagreement note and out of the table.
4. A3 accepted. A loss is charged to a fight only when the run's terminal room is that combat (the game's last-room data, not just the last timeline node) and all seats are at 0 there. Abandoned runs, deaths outside combat and unknown endings are not charged. If the parsed record lacks the terminal fields, run.py adds them (`end: {room, enc, abandoned}`), with a DuckDB builder update, a parser-version bump and a rebuild; event fights use their fight id.
5. A3 accepted. "Most lethal fights" (owner's words; it ranks enemies, never players) counts each fight once per game: times the group fought it, times it ended the run, and that as a rate. Sorted by times it ended the run, then rate. No damage totals (incomplete seats would understate them). Top 5 with the existing Show all pill.
6-9. B4/B5 accepted. Part B is split into its own change (partners-mpstats) with its own design and Terra review: versioned optional per-treasure and per-fight summaries from the mod through the existing telemetry upload (Uploader.cs:111, handler.py:727), keyed by floor and seat via the copy's player frame, dedup across copies by run + floor + selection round + relic index, explicit completeness (missing = unknown, captured empty = 0), a real multiplayer capture test, and an audit of already-uploaded `die` telemetry for any provable backfill. The save definition is the owner's (asked). Nothing from Part B ships in this change.
10. Accepted. Gamma only after this design is signed off by Terra, the copy is owner-approved, and the proof packet, Sol and Opus reviews, reconcile and all three signatures are on the board. Gamma smoke check plus a direct link for the owner. Prod is the owner's separate call.

---
## Revision 3 after Terra r2 (Requester, 2026-12-08). Disposition of partners-extras-terra-r2.md
1. Accepted, mandatory. run.py publishes `end: {abandoned, room_type, room_id, killed_by_encounter, killed_by_event}` from the raw history (missing stays null, never false/""), parser version bump, DuckDB builder and tests updated, rebuild of raw-backed profiles; profiles without raw copies stay unknown. This is the infra part; it gets Sol + Opus review with the site part.
2. Accepted. Boss outcome comes from aligned timeline entries (act + floor across copies): won = a later floor exists in any copy, or `run.won`; lost = `end` says the run ended in that room, not abandoned, with every seat's HP explicitly present and 0; else unknown. `fights[].won` is not used. Copies that disagree (one shows later progress, another ends there) go to the disagreement note and count as unknown. Tests: missing HP, conflicting copies, A10 both stages.
3. Accepted. Most lethal fights shows Fought, Ended the run (confirmed), Not known, and Rate = ended / (fought minus not known), with the denominator named in the caption. All-zero check needs explicit HP for every actual seat.
4. Accepted. Missing ascension stays unknown (run.py stops defaulting it to 0, as part of item 1's parser bump; old records with 0 from a missing field are indistinguishable and are noted as a known limit). A lineup row shows the numeric range plus the Dread mark when it also covers Dread runs; mode is compared across copies too.

---
## Revision 4 after Terra r3 (Requester, 2026-12-08)
1. Accepted. run.py records HP presence per seat in new records (`hpKnown` per timeline seat, or null HP instead of 0 when missing). Records parsed before the bump treat a 0 HP as unknown for the all-zero death rule unless the `end` block confirms the room and `killed_by_encounter`. Test: missing local-seat HP.
2. Accepted. Unknown ascension stays null end to end: run.py's ascension sort (2497) and filters treat null as unknown and sort it last; tools/run_db.py keeps NULL instead of 0; dashboard filters skip unknown for numeric ranges. Test: a profile with known and missing ascensions builds, filters and loads into DuckDB.

## Revision 5 after Terra r4
1. Accepted. Unknown ascension is never a numeric choice or bucket: data.js leaves null out of DATA.ascensions; update.js and page-nav.js skip it (no "Anull", no A0 coercion); such runs count only under "All" ascensions and in run lists show no A-level. Test: a profile with known and missing ascensions renders the filter, the ascension aggregates and the tracker without an A0 or Anull entry.

## Revision 6 after Terra r5: ascension stays an integer
Evidence: the game writes `ascension` as a non-nullable int (RunHistory.cs:37-38 `public int Ascension`), so a game-written history always has it; the 0 default in run.py:1364 only fires on a malformed file. Revisions 4-5's nullable ascension would touch every consumer (run_db.py:324, run-detail.js:747/4220, render-helpers.js:468, filters) for a case the game never produces. Replaced with a fail-loud guard for the class: run.py raises (strict parse) or rejects the run with a logged reason when `ascension` is missing or not an int, in place of the silent 0; the ingest does the same; a test feeds a history without `ascension` and expects the rejection. No consumer changes. Partners shows the ascension range from `runAsc` as before (Dread via the site's mark).

## Revision 7 after Terra r6
1. Accepted. A run whose raw copy fails the ascension guard during a rebuild keeps its existing published record unchanged and is logged by run id with the reason (data stays); only new uploads are rejected. Test: rebuild a profile with an existing run whose raw copy lacks `ascension`: the published run is unchanged and the log names it.
