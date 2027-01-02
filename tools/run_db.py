"""A local DuckDB of every published run record, so questions about winning runs become SQL.

Reads the repo folder's local_data/users/<profile>/<YYYY-MM>.json.gz (`{"runs": [...]}`),
local_data/ids/, card_data.json, fight_demand.json (run ratings) and, when present, the per-turn
telemetry DuckDB, and writes one file. Analysis only: nothing here ships to the site and nothing in the sources is changed.

Build (incremental by default; a full build takes a couple of minutes, a no-change rerun seconds):

    infra/.venv/Scripts/python.exe tools/run_db.py
    infra/.venv/Scripts/python.exe tools/run_db.py --full           (drop the file, rebuild everything)
    infra/.venv/Scripts/python.exe tools/run_db.py --db other.duckdb --telemetry none
    infra/.venv/Scripts/python.exe tools/run_db.py --fetch-notes    (download the patch notes first)

Incremental: the `files` table keeps, per profile-month file, its size, mtime, the file's parser version
(`v`), the derivation key (TOOL_VERSION + a hash of SCHEMA), built_at, runs seen, skips and rows per
table; `run_files` maps run_id to its file. A build loads only files that are new or whose size / mtime
changed, deleting a changed or vanished file's rows from every table first (via run_files). A missing
`files` table, a schema / TOOL_VERSION change, or --full rebuilds everything, and says why. After every
build a guard checks each table's row count against the sum of the per-file counts and raises on a
mismatch (then run --full). The cards, notes, jobs, telemetry tables, views and meta are always rebuilt
(they depend on the whole database or on other inputs). The result equals a full build, row for row.

Telemetry: tel_* come from a stable DuckDB, local_data/telemetry/telemetry.duckdb (tables runs, fights,
turns, plays, draws, deck_at_fight, card_play_rate; override with --telemetry). Its builder is not in
this repo, so the file is made from a good build: `run_db.py --db <good>.duckdb --save-telemetry FILE`.
Each build adds the file's run_keys that are new, replaces those whose n_fights / n_turns changed, and
keeps the rest; if the file is missing the tel_* tables of the previous build stay, with a warning.

Telemetry logs: the mod's raw event logs (prod's telemetry/ prefix) are synced with
`aws s3 sync s3://slay-my-stats-data/telemetry/ local_data/telemetry/` (AWS_PROFILE=sms-claude; only changed
files copy) and read from local_data/telemetry/<steam id>/<start ts>.json.gz (--telemetry-logs). Each log goes
through tools/power_curve/derive_telemetry.py (solo fights as they ended: measured.final_log leaves out turns taken
back; a fight it cannot settle, or one the run's logHealth lists as incomplete, stays as logged) into tel_runs, tel_fights, tel_turns, tel_plays, tel_draws and
tel_deck_at_fight; new or changed logs only (`tel_files` keeps size and mtime). fight_idx is the fight's position
in the log. Card flow rules (hand model, draw fates, play source, damage/block attribution) are in run_db_tel.py.
Match to runs: by the player's Steam id (ids/) at the log's start time ('steam_id'), else exactly one solo run
at that time ('ts_unique'); otherwise 'ambiguous', 'mp_unmatched' (only other players' multiplayer records then) or 'unmatched'. Multiplayer logs match the run of
the log player's own profile (each player uploads their own record of a party run), solo_multi says 'multi'.
No log is dropped; the counts are in meta telemetry_matches. Fights are aligned to the run's timeline
(derive_telemetry.align_fights) for floor/act/room_type; tel_deck_at_fight is the run's deck going into that
floor (upgrade level is the final one, NULL for a card lost later: the record keeps no level over time).
tel_turns.intent is the damage the enemies were aiming at the turn's start, from the enemy move tables (the same ones
telemetry_report builds), at the tier (one of telemetry_report.TIERS) telemetry_report.run_tier gives the matched run's
mode and ascension; a log matching no run has none, so its intent stays 0 and the build says how many. A log is read
again when its tier or the tables change. The build prints
the move lookups per tier and fails when every intent is 0 or a tier knows under half its moves.
Every build ends with a column health check: a numeric or text column of a table with 100+ rows that is all
zero / NULL / empty fails the build, unless tools/run_db_column_allowlist.json lists it with a reason.
NULL stays where a log cannot say: tel_runs p_* / clean_turns. Checked against the old snapshot on its 748 runs:
most columns 95-100 % equal; the differences are in the build's own rules (restart handling, matching, alignment).
`--telemetry` (an old telemetry.duckdb) is optional now and only seeds runs without a log.

Every build, full or incremental, loads in one transaction: a failed build commits no rows. A new database
is left with its empty tables (the next run rebuilds it in full), and a full rebuild has already removed the old file.

Guard: before it commits, an incremental build compares with the table
list and row counts it started from. A table gone, or any table with fewer rows (file-derived tables
excepted when a file was removed or changed; meta and tel_card_play_rate are rebuilt), raises
RuntimeError naming it and rolls everything back. `--full` accepts a loss on purpose.

Patch notes are the game's public Steam announcements, kept in local_data/patch_notes/steam_news.json.
`--fetch-notes` replaces that file before building; without it the build reads the copy on disk, and
with no copy (or `--notes none`) `changes` is empty and `builds` holds only the Steam-dated versions.

`run_id` = "<profile>-<ts>" is the key of every per-run table. A run that cannot be parsed is
counted in `meta` under skipped:<reason> and left out; the build never stops on one bad run.

FLOOR CONVENTION (follows the reference extract that was checked against the site):
  * timeline.floor, fights.floor, floor_items.floor, card_choices.floor, deck_at_fight.floor
    are the timeline's own floor numbers (the floor of the room entered).
  * final_deck.added_floor (the run's `deckAdded`) and cards_lost.added_floor / lost_floor
    (`cardsLost`) are timeline floor + 1: a card taken or bought in room F is added at F+1.
  * So the deck going into the fight in room T holds every card with added_floor <= T that
    has not been lost by then (lost_floor > T). A removal at the shop / event in room F is
    in cards_lost with lost_floor F+1, and `removed` is set by matching a timeline
    `cardsRemoved` entry at floor F (each entry used once, in cardsLost order).
  * deck_at_fight.upgrade_final is the card's upgrade level in the FINAL deck (NULL for a
    card that was lost before the end: the record keeps no level for it). A card upgraded
    after the fight therefore already shows its final level.

Tables (all keyed by run_id; idx is list order, 0-based):
  runs             one row per run (profile, ts, character, ascension, tier, won, mode,
                   multiplayer, modded / has_modifiers / has_party, solo_standard, beta (the build is a
                   beta patch, tools/game_builds_policy.json: information only, a beta build's runs are
                   solo_standard like any other), installed_game_version
                   (what the mod said was installed at upload, else the run's own build; never replaces build),
                   deck_aligned, seed, build, floors, last_act, final_deck_size, killed_by,
                   tel_run_key, ...). solo_standard = mode standard, not multiplayer, no
                   modifiers or party; mods do not rule a run out, except an auto-play mod
                   (run.ASSISTED_MOD_IDS): `assisted` is true for a run whose mod list names one
                   (derived at load from the same list the site uses; NULL counts as false), and
                   such a run is not solo_standard, so every study that reads solo_standard, the
                   *_v views and act3_boss_runs leave it out. Raw tables still hold its rows
                   (a study that wants them says WHERE assisted). Our own mod (id SlayMyStats) is still a mod, so modded is
                   true for any mod list, ours included; but it does not rule a run out of
                   solo_standard. own_mod is true when ours was loaded; n_mods / mods cover
                   the other mods, gameplay_mods those of them that say they change gameplay.
                   Only runs our mod sent carry a mod list, so a run without one is not known to
                   be unmodded. killed_by is the record's `end` block (killed_by_encounter, else
                   killed_by_event); a record from before parser v17 has no `end`, so there it is
                   derived: on a lost run whose last timeline entry ends at 0 HP, that entry's
                   encounter. `end` also fills abandoned, end_room_type, end_room_id,
                   killed_by_encounter and killed_by_event (NULL where the save lacks them).
                   deck_aligned = len(finalDeck) == len(deckAdded) (deck rebuilds need it).
                   rating = the site's run rating: 'OP', 'Hype', 'Mid' or 'Rough' (what the page draws as
                   bars), NULL when the site leaves the run unrated (mode dread, or no act with 3 fights
                   that winners have a line for). The site computes it in the browser (js/run-detail.js
                   actReadings / runReading over fight_demand.json); rate_run here is that code, and
                   test_run_db runs the site's functions under node to check they agree. It is recomputed
                   each build from fight_demand.json (--demand), since a new baseline moves every run.
  timeline         one row per floor entered (act, floor, type, encounter, hp, damage, healed,
                   turns, gold, picks, rest choice, `fight` for an event that started a fight,
                   hp_known = the save recorded the seat's HP there; NULL on records before v17)
  fights           one row per fights[] entry. The record only lists elite and boss fights, so
                   kind is 'elite' or 'boss'. floor/act come from aligning fights to timeline
                   combat entries in order (NULL when a fight cannot be aligned).
                   deck_rebuilt = size of deck_at_fight for it; `cards` is the game's own count.
  final_deck       finalDeck: pos, card, upgrade, enchantment, added_floor
  cards_lost       cardsLost: card, added_floor, lost_floor, removed (strict removal; else the
                   card left another way: transform, event, ...)
  deck_at_fight    run_id, floor, card, upgrade_final, copies: the deck going into each fight
  card_choices     cardsOffered: one row per card offered at a floor (source = room type,
                   encounter, picked, reward_skipped = nothing was picked from that room's
                   offers, void, reward). The record has no upgrade level for offers.
                   void (parser v35) marks a shop shelf card that was never a choice: 'gold' (could not
                   afford it, or nothing was for sale) or 'price_unknown' (the price is not known closely
                   enough to say whether it was affordable). A void row has picked = false, reward_skipped =
                   false and was NOT skipped: never count it as skipped or offered. Skipped is: NOT picked
                   AND void IS NULL. reward (parser v35) marks a card reward screen opened in a shop
                   (Orrery and the like): offered, picked or skipped like any reward, but never a buy.
                   A shop's shelf and its reward screens are judged apart for reward_skipped. Free copies
                   are not rows here.
  relics           finalRelics + relicsAdded + relicsLost: relic, obtained_floor (+1
                   convention), lost_floor, kept
  relic_choices    relicsOffered: floor, source, encounter, relic, picked, granted, void. void (parser v34) marks a
                   row that was never a choice: 'gold' (on a shelf, could not afford it) or 'vote' (clicked it first at a
                   multiplayer chest and did not get it: a lost roll or a changed vote) or 'price_unknown' (a shop price not known closely enough to say
                   whether it was affordable). A void row has picked = false and was NOT skipped: never count it as
                   skipped or offered. Skipped is: NOT picked AND void IS NULL. granted rows (picked) are relics
                   obtained with no recorded choice: leave them out of pick rates. At an ancient (Neow, Orobas...)
                   it also lists what the pick handed over (Large / Small Capsule's relics, Touch of Orobas'
                   upgraded starter relic) as picked rows (granted = 1 for them from parser v19 on): never count
                   ancient picks from it, use ancient_choices.
  ancient_choices  one row per relic an ancient's screen showed: floor, act, encounter, relic, chosen,
                   source_field. Exactly one chosen row per screen (a guard fails the build otherwise), except a screen the run
                   ended on (last timeline node, abandoned there): none chosen, counted in meta ancient_unchosen_last.
                   source_field 'ancient_choice' = the record's ancientScreens, copied from the run file's own
                   ancient_choice list (what the screen showed); 'relic_choices' = records parsed before that field
                   existed: relicsOffered rows of an ancient with the granted rows and the Touch of Orobas starter
                   upgrade (run.ancient_handed_over) dropped. A malformed ancient_choice (a relic with no readable id) is stored with
                   relic '' and fails the build naming the run; it never falls back. Guard failures list run ids.
                   meta ancient_screens / ancient_missing_neow count screens by source and runs past floor 0
                   with no screen at floor 0 (see check_ancient_screens).
  floor_items      narrow per-floor lists from the timeline: kind (card_skipped, card_bought,
                   card_rewarded, card_upgraded, card_removed, relic_for_sale, relic_bought,
                   relic_rewarded, potion_for_sale, potion_bought, potion_rewarded), item. At a shop,
                   card_skipped lists every card not taken, void ones included (count skips from
                   card_choices); card_bought is purchases only and card_rewarded the reward screen picks
                   and free copies (runs parsed before v35 list both under card_bought).
  events           one row per `events` entry: event, option, outcomes (JSON), text_keys (JSON)
  rest_choices     restChoices: act, choice, n
  badges           badges: badge, rarity
  cards            card_data.json reference: name, pool (character / colour), type, rarity,
                   energy, costs_x, description, damage, block, hit_count, cards_drawn,
                   energy_gain, vars (JSON) and the upgraded energy / damage / block
  card_defs / relic_defs / potion_defs
                   one row per (build, id) from every game-build snapshot (game_builds/, via
                   tools/game_data_resolver.py), with `version` = hash of the analysis payload (cost,
                   type, rarity, pool, target, keywords, upgrade vars). `cards` above is the CURRENT
                   top-level data only; never join a run's cards to it.
  data_build       per run build: outcome exact / mapped / unknown_build, resolved_build, mapping
  *_v views        card_choices_v, final_deck_v, deck_at_fight_v, cards_lost_v, relics_v, relic_choices_v:
                   the table plus run_build, data_outcome (exact / mapped / unknown_build / missing_id)
                   and card_version / relic_version. Unresolved observations stay as rows. Pool by
                   (card, card_version), never by card alone: the same id can mean something else per build.
  data_coverage    per build: observations, resolved, resolved_pct, unknown_build, missing_id;
                   data_missing_ids lists the ids behind missing_id
  card_jobs        what each card does, read from the game's decompiled code (local_data/
                   sim_learn/card_jobs.json, written by card_jobs.py, not yet in this repo):
                   card, job, kind, target, evidence. job is the full tag ('damage',
                   'damage-all', 'block', 'draw', 'energy', 'scaling', 'makes:Strength',
                   'pays-off:Discard', ...); kind / target split it at ':'; evidence is the
                   source file:line it came from. One row per job; a card with none has no rows.
  relic_jobs       the same for relics (relic_jobs.json): relic, job, kind, target, evidence.
  deck_jobs_at_fight view: per run_id, floor, the deck going into that fight counted by job,
                   copies included: size, basics (Basic rarity), damage_all, single_target (damage
                   but not damage-all, Basic excluded), block (block or damage-reduction, Basic
                   excluded), draw, energy, scaling, powers. Counts only what card_jobs knows, so
                   poison to all, Shiv spread and orbs are not damage_all.
  tel_*            the telemetry tables as the telemetry builder wrote them (tel_runs, tel_fights,
                   tel_turns, tel_plays, tel_draws, tel_deck_at_fight, tel_card_play_rate), with
                   two changes made here: tel_fights gains attempt (default 1) and abandoned
                   (default false) when the source lacks them, and tel_card_play_rate is rebuilt
                   from tel_draws through the fights that are not abandoned. A fight the player
                   quit and replayed stays in every other tel_* table, with its turns, plays and
                   draws, for private study: sum tel rows over `NOT abandoned` fights;
                   runs.tel_run_key = tel_runs.run_key. Linked like the telemetry builder:
                   ids/<steam id> gives the profile for a 'steam_id' match, and a 'ts_unique'
                   match is the one non-multiplayer run at that ts with that character.
  builds           one row per game version with patch notes or a Steam build date: build, build_key,
                   released (date of its first notes; NULL for a version with no notes), channel ('beta'
                   or 'main'; for a version without notes, 'main' when a public Steam build exists),
                   title, url (both NULL without notes), steam_build_id (BIGINT) and uploaded (TIMESTAMP,
                   exact UTC of the version's first Steam upload; both from its earliest Steam build,
                   NULL when tools/game_build_dates.json has no row for it) and public_build (BOOLEAN:
                   true when some public Steam build exists for the version, NULL without a row). runs.build_key is the
                   same sortable number (v0.113.1 -> 113001), so `runs.build_key >= x` means
                   "played on that version or a later one". The main branch runs behind the beta
                   one, so compare versions, never dates: a v0.111.1 run played after v0.113.0
                   came out still has the v0.111 cards.
  steam_builds     one row per Steam build in tools/game_build_dates.json (SteamDB, all rows, also
                   those with no version): steam_build_id, uploaded (UTC TIMESTAMP), version (NULL when
                   Steam gave none), public (BOOLEAN, false = beta branch only). `builds` is derived
                   from it. Missing file under --game-root: empty. Rebuilt with the other reference tables.
  changes          one row per patch-note line that names something in bold: build, build_key,
                   released, channel, verb (Buffed, Nerfed, Reworked, Changed, Added, Fixed, ...),
                   kind (card, relic, potion, event, ...), name, card (the id, when the name is a
                   card's), text (the line). A Major Update's notes list again what the betas
                   before it changed. Notes only say what the studio wrote down.
  card_last_change view: for each card, its newest change that is not a Fixed line (card, build,
                   build_key, released, verb, text). Runs older than that build played a
                   different card.
  measured_removed run_id, floor, removed: the record's `measured` rows that say HP removed in a fight
                   (the evidence the site uses to spot Fur Coat-marked fights; only that field).
  advice_asked     one row per click of the mod's question mark (the record's "help" list): run_id,
                   event_order, kind (card, shop, grid, map, and the bot-pick kinds event, map_pick, rest, reward, treasure), floor, act, options (JSON as logged),
                   suggested (card id, 'SKIP', NULL without a call), skip_flag, bars, conf, take
                   (JSON), skip_chance, margin, model_built, rules, mod_version (the SlayMyStats
                   entry in the run's mods, NULL if absent), taken (JSON), resolution ('chosen' when
                   taken is logged, else 'unknown': never read unknown as Skip), followed (the ingest's
                   followedCall: took the call's pick), taken_from ('run' or 'mod'), took_marks
                   (JSON), took_red, followed_marks (the ingest's "followed": took a marked
                   recommendation), mod_taken (JSON), and for map rows map_tip_elites / map_tip_safe /
                   map_tip_shop / map_warned / map_taken (JSON). Every other field of the help log (the
                   mod's HelpLog.cs) has a column too, NULL where the entry lacks it: asked (false = made
                   at screen open, never clicked; NULL = an older mod, or a map_pick without "clicks"; a map_pick's
                   value is derived from its clicks count, which has no column of its own), asked_differs / error (JSON / text),
                   party, pick1, build, commit_sha, the call's call_path ('model', 'owner-rule',
                   'barred-fallback'), model_pick / model_bars (the model's own call before barring),
                   barred (JSON [[option index, reason code]]), call_rule ('size-skip', 'late-bar',
                   'owner-rule'), call_trigger, call_src ('bot' or 'ours': whose call was shown; those calls have no bars) with call_ours (JSON: our own call when the bot's was shown) and call_bot (JSON: the bot's action identity, net, ms; both sit at the entry's top level, call_ours / call_bot read them there), select_kind (a card_select entry's prompt kind), call_raw (a call the ingest could not read, as sent), a shop's
                   or grid's values_model / values_need / values_take / values_bars (the model's chance and
                   0-2 bars per option), repeats (JSON: the other entries of a shop visit the ingest folded into this one, whole), asks (JSON: a shop entry's purchase counts at each showing press), a map's hp / max_hp / band / elite_checks, and extra: a JSON object
                   of any field with no column (empty or NULL when none), so a field the mod adds is never lost.
  advice_ancient   one row per Neow / Ancient relic screen the mod logged (the help list's kind "ancient"):
                   run_id, event_order (same numbering as advice_asked), floor, act, encounter, options
                   (JSON ids), suggestion (relic id, NULL when none), reason ('unknown'), missing (JSON),
                   weight (the top option's weight), weights (JSON per option), bars, source, below_cut, asked,
                   taken (the relic the game confirmed; NULL = unknown, never "none": older mods never
                   logged it), rules, build, commit_sha, mod_version, extra (as in advice_asked).
  shop_price_rules the game's base shop prices, one row per kind / rarity (card, colorless card, potion,
                   relic, removal): base_price, roll_low / roll_high (the random multiplier), note. From the
                   decompile (Entities/Merchant, RelicModel.MerchantCost); colorless cards are the rounded
                   x1.15 price (Mathf.RoundToInt, halves to even). Relic rarities with no merchant price
                   (Ancient, Starter, Event, None) have no row, so such an item gets no price.
  shop_discounts   relic, percent: the relics that cut shop prices (shop_prices.json discountRelics).
  shop_card_prices card, price, n, rarity: the median paid_price of undiscounted card purchases in
                   the logged visits (n of them), beside the card's rarity. A discount relic held on
                   entry leaves the visit out; so does a price under 0.82 of the row's own base_price
                   (the sale card), and a row with no base_price. The site does not read it.
  shop_items       one row per item seen in a shop visit (floors whose timeline type is 'shop'): kind
                   (card / relic / potion), item, rarity, base_price (shop_price_rules), discount_percent
                   (the cut from the discount relics held on ENTERING the shop; the cuts multiply, as the
                   game runs every price hook in turn: both relics = 60 %; a relic bought in the same shop
                   is never counted, its order against the other items is unknown),
                   est_price = round(base_price x (1 - discount)), the price at the middle of the roll,
                   max_price = base_price x roll_high x (1 - discount) rounded UP (top of the roll: cards
                   x1.05, relics x1.15, potions x1.05), paid_price (the exact price, only where it can be
                   solved, else NULL), entry_gold, affordable, bought. The roll itself is not recorded and
                   neither is a card put on sale (half price, one card per shop), so est_price is a midpoint
                   and max_price a ceiling, never the price shown. affordable = coalesce(paid_price,
                   max_price) <= entry_gold: it is never true for something the player could not pay for,
                   but each item is judged alone against the gold on arriving, before anything was bought.
                   A card only on a reward screen opened there (card_choices.reward) is not an item.
                   Cards are the floor's card_skipped + card_bought, relics and potions the *_for_sale +
                   *_bought lists. Prices are NULL when the item has no rarity or no merchant price.
                   paid_price: the published record has no gold_spent, so a visit's spend is entry_gold -
                   gold_after (relics.obtained_floor = room + 1 and a room's timeline gold is the gold after
                   it, so the previous row is the gold on arriving). When exactly one item was bought, no
                   gold was gained on the floor and there was no removal (or one removal, whose price the
                   rules fix: 75 + 25 per earlier removal, 100 + 50 from ascension 6, times the discount,
                   truncated) the item's price is that spend minus the removal. Other visits stay NULL.
  shop_visits      one row per shop floor: act, entry_gold, gold_after, spent (entry - after), gold_gained
                   (the floor's own), counts of relics / potions seen and bought, cards_bought, removed (a
                   card removed there), removal_price (the removal's price after discounts; NULL when nothing
                   was removed).
  meta             key / value: build time, rows per table, skipped runs by reason, files
  act3_boss_runs   view: solo_standard runs with one act 3 boss entry (Aeonglass, Doormaker,
                   Queen, Test Subject), a deck that rebuilds, and one fight with that
                   encounter: boss, beat, strict removals before act 3 and in act 3 before it.

Profiles in EXCLUDE_PROFILES (case-insensitive; "rightneow", a local copy of the "splitswigs" profile)
are skipped when files are found and listed in meta as `excluded_profiles`.

Not loaded: partySeats, maps, measured (beyond measured_removed), records, mods / modifiers detail (only the flags and
counts), eventCardsGained (cards an event or Ancient added with no offer on record; cardsOffered leaves
them out, so they are not in card_choices or anywhere else here), per-floor timeline
fields `cardPicked` / `relicPicked` beyond the card / relic id kept in timeline. relicRolls (the mod's
multiplayer chest log: votes and rock paper scissors throws) is only drawn on the Partners page.

Example queries:

    -- boss win rate by strict removals before act 3
    SELECT removals_pre_act3 > 0 AS removed_any, count(*), avg(beat::INT)
    FROM act3_boss_runs GROUP BY 1;

    -- the cards most often in the deck of winning A8+ Ironclad runs
    SELECT card, count(DISTINCT run_id) runs FROM final_deck
    JOIN runs USING (run_id) WHERE won AND tier = 'A8+' AND character = 'IRONCLAD'
    GROUP BY card ORDER BY runs DESC LIMIT 10;

    -- every recorded change to one card, oldest first
    SELECT build, released, channel, verb, text FROM changes
    WHERE card = 'CARD.EXPECT_A_FIGHT' ORDER BY build_key;

    -- runs that held a card as it is today (on or after its last change)
    SELECT count(*), avg(won::INT) FROM runs r JOIN card_last_change l ON l.card = 'CARD.EXPECT_A_FIGHT'
    WHERE r.build_key >= l.build_key
      AND EXISTS (SELECT 1 FROM final_deck f WHERE f.run_id = r.run_id AND f.card = l.card);

    -- how often an elite fight was won, by deck size going in
    SELECT cards, count(*), avg(won::INT) FROM fights WHERE kind = 'elite' GROUP BY 1 ORDER BY 1;
"""
import argparse
import collections
import csv
import datetime
import functools
import gzip
import hashlib
import json
import math
import multiprocessing
import os
import re
import shutil
import sys
import time
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(1, str(Path(__file__).resolve().parent.parent))   # run.py, for ancient_screens()
import game_data_resolver as gdr  # noqa: E402  (per-build card / relic data; see its docstring)

REPO = Path(r"E:\GitHub repos\slay-my-stats")
DEFAULT_DATA = REPO / "local_data"
DEFAULT_CARDS = REPO / "card_data.json"
DEFAULT_TEL = REPO / "local_data" / "telemetry" / "telemetry.duckdb"
DEFAULT_TEL_LOGS = REPO / "local_data" / "telemetry"
DEFAULT_DEMAND = REPO / "fight_demand.json"
DEFAULT_MEASURED = REPO / "measured_runs.json"
DEFAULT_DB = REPO / "local_data" / "run_db" / "runs.duckdb"
DEFAULT_NOTES = REPO / "local_data" / "patch_notes" / "steam_news.json"
DEFAULT_JOBS = REPO / "local_data" / "sim_learn"
DEFAULT_SHOP = Path(__file__).resolve().parent.parent / "shop_prices.json"
DEFAULT_RELICS = REPO / "relic_data.json"
DEFAULT_POTIONS = REPO / "potion_data.json"
GAME_ROOT = Path(__file__).resolve().parent.parent  # where game_builds/ and the policy live
INFLATION_ASCENSION = 6  # AscensionLevel.Inflation
NOTES_URL = ("https://api.steampowered.com/ISteamNews/GetNewsForApp/v2/?appid=2868840&count=500&maxlength=0"
             "&feeds=steam_community_announcements")
NOTE_KINDS = ("card", "relic", "potion", "event", "power", "encounter", "enchantment", "tarot")
NULL = r"\N"

BOSS3 = {"ENCOUNTER.AEONGLASS_BOSS": "AEONGLASS", "ENCOUNTER.DOORMAKER_BOSS": "DOORMAKER",
         "ENCOUNTER.QUEEN_BOSS": "QUEEN", "ENCOUNTER.TEST_SUBJECT_BOSS": "TEST_SUBJECT"}
FLOOR_LISTS = (("cardsSkipped", "card_skipped"), ("cardsBought", "card_bought"),
               ("cardsRewarded", "card_rewarded"), ("upgradedCards", "card_upgraded"),
               ("cardsRemoved", "card_removed"), ("relicsForSale", "relic_for_sale"),
               ("relicsBought", "relic_bought"), ("relicsRewarded", "relic_rewarded"),
               ("potionsForSale", "potion_for_sale"), ("potionsBought", "potion_bought"),
               ("potionsRewarded", "potion_rewarded"), ("potionsUntold", "potion_untold"))

# Bump when parse_run / the tables change what a given input file produces: every database built before is
# then rebuilt in full (the schema is hashed in as well, so a column change needs no bump).
TOOL_VERSION = 5  # 5: runs.assisted (auto-play mods) and solo_standard leaves them out; 4: advice_asked.asked of a map_pick comes from its clicks; 3: card version hash is of the normalised payload; 2: per-run joins go through the run's own build's game data (card_defs / relic_defs)

# Our own mod is a mod, but it does not rule a run out of the standard-run population.
OWN_MOD = "SlayMyStats"


def is_beta(build) -> bool:  # beta-info-ok: the runs.beta column
    return build in _beta_builds()  # beta-info-ok: the runs.beta column


@functools.lru_cache(maxsize=1)
def _beta_builds() -> frozenset:  # beta-info-ok: the runs.beta column
    p = Path(__file__).with_name("game_builds_policy.json")
    return frozenset(json.loads(p.read_text(encoding="utf-8")).get("beta") or []) if p.exists() else frozenset()  # beta-info-ok: the runs.beta column
# Local screenshot copy of the profile "splitswigs": loading it counts every run twice.
# (from branch run-db-shop-prices: 4148324)
EXCLUDE_PROFILES = {"rightneow"}

SCHEMA = {
    "runs": """run_id VARCHAR PRIMARY KEY, profile VARCHAR, ts BIGINT, started TIMESTAMP, character VARCHAR,
        ascension INTEGER, tier VARCHAR, won BOOLEAN, mode VARCHAR, multiplayer BOOLEAN, modded BOOLEAN,
        n_mods INTEGER, has_modifiers BOOLEAN, has_party BOOLEAN, solo_standard BOOLEAN, deck_aligned BOOLEAN,
        seed VARCHAR, build VARCHAR, floors INTEGER, last_act INTEGER, minutes DOUBLE, gold_gained INTEGER,
        final_deck_size INTEGER, final_relics INTEGER, strikes INTEGER, defends INTEGER, killed_by VARCHAR, own_mod BOOLEAN, mods VARCHAR, gameplay_mods INTEGER,
        tel_run_key VARCHAR, abandoned BOOLEAN, end_room_type VARCHAR, end_room_id VARCHAR,
        killed_by_encounter VARCHAR, killed_by_event VARCHAR, beta BOOLEAN, installed_game_version VARCHAR,
        assisted BOOLEAN""",
    "timeline": """run_id VARCHAR, idx INTEGER, act INTEGER, floor INTEGER, type VARCHAR, encounter VARCHAR,
        fight VARCHAR, hp_before INTEGER, hp_after INTEGER, max_hp INTEGER, damage_taken INTEGER, healed INTEGER,
        turns INTEGER, gold INTEGER, gold_gained INTEGER, card_picked VARCHAR, relic_picked VARCHAR,
        rest_choice VARCHAR, hp_known BOOLEAN""",
    "fights": """run_id VARCHAR, idx INTEGER, floor INTEGER, act INTEGER, timeline_idx INTEGER, encounter VARCHAR,
        kind VARCHAR, won BOOLEAN, turns INTEGER, damage_taken INTEGER, hp INTEGER, max_hp INTEGER, cards INTEGER,
        deck_rebuilt INTEGER, relics INTEGER, potions INTEGER, strikes INTEGER, defends INTEGER""",
    "final_deck": "run_id VARCHAR, pos INTEGER, card VARCHAR, upgrade INTEGER, enchantment VARCHAR, added_floor INTEGER",
    "cards_lost": """run_id VARCHAR, idx INTEGER, card VARCHAR, added_floor INTEGER, lost_floor INTEGER,
        removed BOOLEAN""",
    "deck_at_fight": "run_id VARCHAR, floor INTEGER, card VARCHAR, upgrade_final INTEGER, copies INTEGER",
    "card_choices": """run_id VARCHAR, floor INTEGER, source VARCHAR, encounter VARCHAR, card VARCHAR,
        picked BOOLEAN, reward_skipped BOOLEAN, void VARCHAR, reward BOOLEAN""",
    "relics": """run_id VARCHAR, relic VARCHAR, obtained_floor INTEGER, lost_floor INTEGER, kept BOOLEAN""",
    "relic_choices": """run_id VARCHAR, floor INTEGER, source VARCHAR, encounter VARCHAR, relic VARCHAR,
        picked BOOLEAN, granted BOOLEAN, void VARCHAR""",
    "ancient_choices": """run_id VARCHAR, floor INTEGER, act INTEGER, encounter VARCHAR, relic VARCHAR,
        chosen BOOLEAN, source_field VARCHAR""",
    "floor_items": "run_id VARCHAR, floor INTEGER, kind VARCHAR, item VARCHAR",
    "events": "run_id VARCHAR, idx INTEGER, event VARCHAR, option VARCHAR, outcomes VARCHAR, text_keys VARCHAR",
    "rest_choices": "run_id VARCHAR, act INTEGER, choice VARCHAR, n INTEGER",
    "badges": "run_id VARCHAR, badge VARCHAR, rarity VARCHAR",
    "advice_asked": """run_id VARCHAR, event_order INTEGER, kind VARCHAR, floor INTEGER, act INTEGER, options VARCHAR,
        suggested VARCHAR, skip_flag BOOLEAN, bars INTEGER, conf DOUBLE, take VARCHAR, skip_chance DOUBLE,
        margin DOUBLE, model_built BIGINT, rules VARCHAR, mod_version VARCHAR, taken VARCHAR, resolution VARCHAR,
        followed BOOLEAN, taken_from VARCHAR, took_marks VARCHAR, took_red BOOLEAN,
        followed_marks BOOLEAN, mod_taken VARCHAR, map_tip_elites VARCHAR, map_tip_safe VARCHAR, map_tip_shop VARCHAR, map_warned VARCHAR,
        map_taken VARCHAR, asked BOOLEAN, asked_differs VARCHAR, error VARCHAR, party INTEGER, pick1 BOOLEAN,
        build VARCHAR, commit_sha VARCHAR, call_path VARCHAR, model_pick INTEGER, model_bars INTEGER, barred VARCHAR,
        call_rule VARCHAR, call_trigger VARCHAR, call_raw VARCHAR, values_model BIGINT, values_need INTEGER,
        values_take VARCHAR, values_bars VARCHAR, hp INTEGER, max_hp INTEGER, band VARCHAR, elite_checks VARCHAR,
        repeats VARCHAR, call_src VARCHAR, call_ours VARCHAR, call_bot VARCHAR, select_kind VARCHAR, asks VARCHAR, extra VARCHAR""",
    "advice_ancient": """run_id VARCHAR, event_order INTEGER, floor INTEGER, act INTEGER, encounter VARCHAR, options VARCHAR,
        suggestion VARCHAR, reason VARCHAR, missing VARCHAR, weight DOUBLE, weights VARCHAR, bars INTEGER, source VARCHAR,
        below_cut BOOLEAN, asked BOOLEAN, taken VARCHAR, rules VARCHAR, build VARCHAR, commit_sha VARCHAR,
        mod_version VARCHAR, extra VARCHAR""",
    "measured_removed": "run_id VARCHAR, floor INTEGER, removed DOUBLE",
}
CARDS_SCHEMA = """card VARCHAR PRIMARY KEY, name VARCHAR, pool VARCHAR, type VARCHAR, rarity VARCHAR,
    energy INTEGER, energy_upgraded INTEGER, costs_x BOOLEAN, stars INTEGER, max_upgrade_level INTEGER,
    multiplayer_only BOOLEAN, keywords VARCHAR, description VARCHAR, description_upgraded VARCHAR,
    damage DOUBLE, damage_upgraded DOUBLE, block DOUBLE, block_upgraded DOUBLE, hit_count DOUBLE,
    cards_drawn DOUBLE, energy_gain DOUBLE, vars VARCHAR"""
TEL_TABLES = ("runs", "fights", "turns", "plays", "draws", "deck_at_fight", "card_play_rate")

TEL_ABANDONED_MISSING = ("tel_fights has no `abandoned` column: the telemetry file was built before restarted "
                         "fights were marked, so every fight is taken as played once")


def prepare_telemetry(con):
    """Make the copied tel_* tables safe to aggregate; True when the source marked abandoned fights.

    tel_fights always ends up with `attempt` (default 1) and `abandoned` (default false). The
    abandoned rows stay, with their turns, plays and draws. tel_card_play_rate is rebuilt here
    from tel_draws joined through the fights that are not abandoned, so a replayed fight's
    first attempt never counts toward a card's rates (same definition as the telemetry
    builder's view: matched runs, generated cards left out)."""
    have = {r[0] for r in con.execute("DESCRIBE tel_fights").fetchall()}
    if "attempt" not in have:
        con.execute("ALTER TABLE tel_fights ADD COLUMN attempt INTEGER DEFAULT 1")
    if "abandoned" not in have:
        con.execute("ALTER TABLE tel_fights ADD COLUMN abandoned BOOLEAN DEFAULT false")
    con.execute("DROP TABLE IF EXISTS tel_card_play_rate")
    con.execute("""CREATE TABLE tel_card_play_rate AS
        SELECT d.card, r.character, r.tier, r.solo_multi, count(*) AS draws,
               avg(d.played::INT) AS share_same_turn, avg(d.played_in_fight::INT) AS share_in_fight
        FROM tel_draws d JOIN tel_runs r USING (run_key)
        JOIN tel_fights f ON f.run_key = d.run_key AND f.fight_idx = d.fight_idx
        WHERE NOT d.generated AND r.matched AND NOT coalesce(f.abandoned, false) GROUP BY ALL""")
    return "abandoned" in have


VIEW = """
CREATE VIEW act3_boss_runs AS
WITH t0 AS (SELECT run_id, min(floor) AS t0 FROM timeline WHERE act = 3 GROUP BY run_id),
boss AS (SELECT run_id, count(*) AS n, any_value(floor) AS fb, any_value(encounter) AS enc
         FROM timeline WHERE act = 3 AND type = 'boss' GROUP BY run_id),
bf AS (SELECT b.run_id, count(*) AS n, bool_or(f.won) AS beat
       FROM boss b JOIN fights f ON f.run_id = b.run_id AND f.encounter = b.enc GROUP BY b.run_id),
rem AS (SELECT l.run_id,
          count(*) FILTER (WHERE l.removed AND l.lost_floor <= t0.t0) AS pre,
          count(*) FILTER (WHERE l.removed AND l.lost_floor > t0.t0 AND l.lost_floor <= boss.fb) AS a3
        FROM cards_lost l JOIN t0 USING (run_id) JOIN boss USING (run_id) GROUP BY l.run_id)
SELECT r.run_id, r.profile, r.character, r.ascension,
       CASE boss.enc WHEN 'ENCOUNTER.AEONGLASS_BOSS' THEN 'AEONGLASS' WHEN 'ENCOUNTER.DOORMAKER_BOSS' THEN 'DOORMAKER'
            WHEN 'ENCOUNTER.QUEEN_BOSS' THEN 'QUEEN' ELSE 'TEST_SUBJECT' END AS boss,
       bf.beat AS beat,
       coalesce(rem.pre, 0) AS removals_pre_act3, coalesce(rem.a3, 0) AS removals_act3_before_boss
FROM runs r JOIN boss USING (run_id) JOIN bf USING (run_id) JOIN t0 USING (run_id)
LEFT JOIN rem USING (run_id)
WHERE r.solo_standard AND r.deck_aligned AND boss.n = 1 AND bf.n = 1
  AND boss.enc IN ('ENCOUNTER.AEONGLASS_BOSS', 'ENCOUNTER.DOORMAKER_BOSS', 'ENCOUNTER.QUEEN_BOSS',
                   'ENCOUNTER.TEST_SUBJECT_BOSS')
"""


# ---------------------------------------------------------------- parsing
def deck_at(final_deck, deck_added, cards_lost, floor):
    """Card ids in the deck going into the room at timeline `floor` (see FLOOR CONVENTION).
    Returns [(card, upgrade_final or None)]."""
    out = [(c.get("id"), c.get("upgrade")) for c, a in zip(final_deck, deck_added) if a <= floor]
    out += [(x[0], None) for x in cards_lost if x[1] <= floor < x[2]]
    return out


def mark_removed(cards_lost, timeline):
    """[bool] per cardsLost entry: matches a timeline cardsRemoved at floor lost_floor - 1,
    each timeline entry used once, in cardsLost order."""
    rem = collections.Counter()
    for t in timeline:
        for cid in t.get("cardsRemoved") or []:
            rem[(_item(cid), t["floor"] + 1)] += 1
    flags = []
    for cid, _added, lost, *_ in cards_lost:
        ok = rem[(cid, lost)] > 0
        if ok:
            rem[(cid, lost)] -= 1
        flags.append(ok)
    return flags


def align_fights(fights, timeline):
    """[(fight idx, timeline idx)] matching fights to combat entries in order by encounter id,
    maximising the number matched (same idea as derive_telemetry.align_fights)."""
    combats = [(i, n) for i, n in enumerate(timeline)
               if n.get("turns") or str(n.get("enc") or "").startswith("ENCOUNTER.") or n.get("fight")]
    fid = [f.get("enc") for f in fights]
    nid = [n.get("fight") or n.get("enc") for _, n in combats]
    n, m = len(fid), len(nid)
    table = [[0] * (m + 1) for _ in range(n + 1)]
    for i in range(n - 1, -1, -1):
        for j in range(m - 1, -1, -1):
            best = max(table[i + 1][j], table[i][j + 1])
            if fid[i] and fid[i] == nid[j]:
                best = max(best, table[i + 1][j + 1] + 1)
            table[i][j] = best
    pairs, i, j = [], 0, 0
    while i < n and j < m:
        if fid[i] and fid[i] == nid[j] and table[i][j] == table[i + 1][j + 1] + 1:
            pairs.append((i, combats[j][0]))
            i += 1
            j += 1
        elif table[i + 1][j] >= table[i][j + 1]:
            i += 1
        else:
            j += 1
    return pairs


def _item(x):
    if isinstance(x, str):
        return x
    if isinstance(x, dict):
        return x.get("id") or json.dumps(x, sort_keys=True)
    return json.dumps(x)


def _int(x):
    return int(x) if isinstance(x, (int, float)) and not isinstance(x, bool) else None


def _j(x):
    return json.dumps(x, separators=(",", ":"), ensure_ascii=False) if x is not None else None


def _opt_id(o):
    return o.get("id") if isinstance(o, dict) else o


# Every top-level field of a help entry that has a column in advice_asked / advice_ancient, and of a call / values
# object (the same names, so a new field fails the check in advice_extra() loudly, not silently). What the ingest
# derives from the run file ("takenFrom", "tookMarks", ...) is listed here too: it is the reading, not the log.
ADVICE_ENTRY_FIELDS = {"kind", "floor", "act", "options", "skip", "call", "callRaw", "taken", "rules", "build", "commit",
                       "asked", "askedDiffers", "error", "party", "pick1", "values", "elites", "safe", "shop", "warned",
                       "hp", "maxHp", "band", "eliteChecks", "followed", "followedCall", "takenFrom", "tookMarks",
                       "tookRed", "modTaken", "repeats", "bot", "ours", "select", "clicks", "asks"}
ADVICE_ANCIENT_FIELDS = {"kind", "floor", "encounter", "options", "suggestion", "reason", "missing", "weight", "weights",
                         "bars", "source", "belowCut", "asked", "taken", "rules", "build", "commit"}
ADVICE_CALL_FIELDS = {"model", "pick", "bars", "conf", "take", "skip", "margin", "path", "model_pick", "model_bars",
                      "barred", "rule", "trigger", "src", "ours", "bot", "slot", "net", "ms"}
ADVICE_VALUES_FIELDS = {"model", "need", "take", "bars"}


def advice_extra(entry, known, call=None, values=None):
    """JSON of every field of a help entry (and its call / values objects) that has no column, or None when all do.
    Keeps the row complete: a field the mod starts writing lands here until it gets a column."""
    left = {k: v for k, v in entry.items() if k not in known}
    if isinstance(call, dict):
        left.update({f"call.{k}": v for k, v in call.items() if k not in ADVICE_CALL_FIELDS})
    if isinstance(values, dict):
        left.update({f"values.{k}": v for k, v in values.items() if k not in ADVICE_VALUES_FIELDS})
    return _j(left) if left else None


def _b(v):
    return v if isinstance(v, bool) else None


def _asked(e):
    """The advice_asked.asked value: what the player did, from the same rule as the site (js/run-help.js helpState).
    A map_pick is told by its "clicks" (above 0 true, 0 false, absent NULL: an older build set "asked" when the screen
    merely opened, so that flag is no click); every other kind keeps the logged flag."""
    if e.get("kind") == "map_pick":
        c = e.get("clicks")
        return None if not isinstance(c, int) or isinstance(c, bool) else c > 0
    return _b(e.get("asked"))


def ancient_advice_rows(run_id, r, tl, all_mods):
    """advice_ancient rows: one per "ancient" entry of the record's "help" list; event_order is the entry's place
    in the whole list, as in advice_asked."""
    acts = {}
    for t in tl:
        acts.setdefault(t.get("floor"), t.get("act"))
    ver = next((m.get("version") for m in all_mods
                if isinstance(m, dict) and m.get("id") == OWN_MOD and m.get("version") is not None), None)
    rows = []
    for i, e in enumerate(r.get("help") or []):
        if not isinstance(e, dict) or e.get("kind") != "ancient":
            continue
        floor = _int(e.get("floor"))
        taken = e.get("taken")
        rows.append((
            run_id, i, floor, acts.get(floor), e.get("encounter") if isinstance(e.get("encounter"), str) else None,
            _j(e.get("options")), e.get("suggestion") if isinstance(e.get("suggestion"), str) else None,
            e.get("reason") if isinstance(e.get("reason"), str) else None, _j(e.get("missing")),
            e.get("weight") if isinstance(e.get("weight"), (int, float)) and not isinstance(e.get("weight"), bool) else None,
            _j(e.get("weights")), _int(e.get("bars")), e.get("source") if isinstance(e.get("source"), str) else None,
            _b(e.get("belowCut")), _b(e.get("asked")), taken if isinstance(taken, str) else None,
            e.get("rules"), e.get("build"), e.get("commit"), str(ver) if ver is not None else None,
            advice_extra(e, ADVICE_ANCIENT_FIELDS)))
    return rows


def advice_rows(run_id, r, tl, all_mods):
    """advice_asked rows: one per card / shop / grid / map entry of the record's "help" list (the mod's question-mark
    clicks, and the screens it judged without one: see asked). "ancient" entries go to advice_ancient."""
    acts = {}
    for t in tl:
        acts.setdefault(t.get("floor"), t.get("act"))
    ver = next((m.get("version") for m in all_mods
                if isinstance(m, dict) and m.get("id") == OWN_MOD and m.get("version") is not None), None)
    rows = []
    for i, e in enumerate(r.get("help") or []):
        if not isinstance(e, dict) or e.get("kind") == "ancient":
            continue
        is_map = e.get("kind") == "map"
        opts, call, taken = e.get("options"), e.get("call"), e.get("taken")
        call = call if isinstance(call, dict) else None
        vals = e.get("values") if isinstance(e.get("values"), dict) else {}
        suggested = None
        if call is not None and _int(call.get("pick")) is not None:
            pick = _int(call["pick"])
            if pick < 0:
                bot_id = (e.get("bot") or {}).get("id") if isinstance(e.get("bot"), dict) else None
                # a card_select's -1 is "nothing marked"; a shop's -1 with a bot id is that pick (the removal, a relic, a potion)
                suggested = None if e.get("kind") == "card_select" else bot_id if e.get("kind") == "shop" and isinstance(bot_id, str) else "SKIP"
            elif isinstance(opts, list) and pick < len(opts):
                suggested = str(_opt_id(opts[pick]))
        floor = _int(e.get("floor"))
        act = _int(e.get("act")) if e.get("act") is not None else acts.get(floor)
        c = call or {}
        rows.append((
            run_id, i, e.get("kind"), floor, act, _j(opts), suggested, "skip" in e, _int(c.get("bars")),
            c.get("conf"), _j(c.get("take")), c.get("skip"), c.get("margin"), _int(c.get("model")),
            e.get("rules"), str(ver) if ver is not None else None, None if is_map else _j(taken),
            "chosen" if taken is not None else "unknown",
            e.get("followedCall") if isinstance(e.get("followedCall"), bool) else None,
            e.get("takenFrom"), _j(e.get("tookMarks")),
            e.get("tookRed") if isinstance(e.get("tookRed"), bool) else None,
            e.get("followed") if isinstance(e.get("followed"), bool) else None, _j(e.get("modTaken")),
            _j(e.get("elites")) if is_map else None, _j(e.get("safe")) if is_map else None,
            _j(e.get("shop")) if is_map else None, _j(e.get("warned")) if is_map else None,
            _j(taken) if is_map else None,
            _asked(e), _j(e.get("askedDiffers")), e.get("error") if isinstance(e.get("error"), str) else None,
            _int(e.get("party")), _b(e.get("pick1")), e.get("build"), e.get("commit"),
            c.get("path") if isinstance(c.get("path"), str) else None, _int(c.get("model_pick")), _int(c.get("model_bars")),
            _j(c.get("barred")), c.get("rule") if isinstance(c.get("rule"), str) else None,
            c.get("trigger") if isinstance(c.get("trigger"), str) else None, _j(e.get("callRaw")),
            _int(vals.get("model")), _int(vals.get("need")), _j(vals.get("take")), _j(vals.get("bars")),
            _int(e.get("hp")), _int(e.get("maxHp")), e.get("band") if isinstance(e.get("band"), str) else None,
            _j(e.get("eliteChecks")), _j(e.get("repeats")),
            c.get("src") if isinstance(c.get("src"), str) else None, _j(e.get("ours", c.get("ours"))), _j(e.get("bot", c.get("bot"))),
            e.get("select") if isinstance(e.get("select"), str) else None, _j(e.get("asks")),
            advice_extra(e, ADVICE_ENTRY_FIELDS, call, vals)))
    return rows


def ancient_screens(run_id, r, tl):
    """[(run_id, floor, act, encounter, relic, chosen, source_field)] for every ancient screen of one record.

    The record's `ancientScreens` (run.py: the run file's own ancient_choice list, i.e. exactly what the screen showed)
    wins. A record without it (parsed before that field) falls back to its relicsOffered rows of type 'ancient',
    minus the rows the pick itself handed over: granted rows (Capsule contents, and Touch of Orobas' starter upgrade, read
    by run.ancient_handed_over: the one place that rule lives). A record that has ancientScreens is never read through
    the fallback."""
    act_at = {t.get("floor"): t.get("act") for t in tl}
    rows = []
    screens = r.get("ancientScreens")
    if screens is not None:
        for sc in screens:
            for relic, chosen in sc.get("offers") or []:
                rows.append((run_id, sc.get("floor"), sc.get("act"), sc.get("enc"), relic or "", bool(chosen), "ancient_choice"))
        return rows
    import run  # the parser: ancient_handed_over is its rule
    seen = collections.defaultdict(list)
    for relic, lst in run.ancient_handed_over(r.get("relicsOffered") or {}, r.get("char")).items():
        for o in lst:
            if o.get("type") == "ancient":
                seen[(o.get("floor"), o.get("enc"))].append((relic, o))
    for (floor, enc), items in sorted(seen.items(), key=lambda kv: (kv[0][0] is None, kv[0][0] or 0, str(kv[0][1]))):
        for relic, o in items:
            if o.get("granted"):
                continue
            rows.append((run_id, floor, act_at.get(floor), enc, relic, bool(o.get("picked")), "relic_choices"))
    return rows


def parse_run(profile, r):
    """One run record -> {table: [row tuples]} in SCHEMA column order. Raises on a bad run."""
    ts = int(r["ts"])
    run_id = f"{profile}-{ts}"
    tl = r.get("timeline") or []
    fd = r.get("finalDeck") or []
    da = r.get("deckAdded") or []
    lost = [tuple(x) for x in r.get("cardsLost") or []]
    all_mods, modifiers, party = r.get("mods") or [], r.get("modifiers") or [], r.get("party")
    mods = [m for m in all_mods if not (isinstance(m, dict) and m.get("id") == OWN_MOD)]
    mod_ids = [str(m.get("id")) if isinstance(m, dict) else str(m) for m in mods]
    mp = bool(r.get("mp"))
    asc = _int(r.get("asc")) or 0
    # Other mods do not rule a run out: ingestion already parks runs whose mods change characters, cards,
    # relics or potions, so every run that reaches this data is in scope.
    import run as site_run  # the site's list of auto-play mods (run.ASSISTED_MOD_IDS)
    assisted = site_run.run_is_assisted(r)
    solo_std = r.get("mode") == "standard" and not mp and not modifiers and not party and not assisted
    # The beta flag (tools/game_builds_policy.json) is information only: a beta build's runs stay in
    # solo_standard and every study (tools/check_beta_not_filtering.py).
    beta = is_beta(r.get("build"))  # beta-info-ok: fills the runs.beta column only
    end = r.get("end") if isinstance(r.get("end"), dict) else None
    killed = None
    if end is not None:
        killed = end.get("killed_by_encounter") or end.get("killed_by_event")
    elif not r.get("won") and tl and _int(tl[-1].get("hpAfter")) == 0:
        killed = tl[-1].get("fight") or tl[-1].get("enc")
    end = end or {}
    aligned_deck = len(fd) == len(da)
    out = {k: [] for k in SCHEMA}
    out["runs"].append((
        run_id, profile, ts, datetime.datetime.fromtimestamp(ts, datetime.timezone.utc).strftime("%Y-%m-%d %H:%M:%S"),
        r.get("char"), asc, "A0-7" if asc < 8 else "A8+", bool(r.get("won")), r.get("mode"), mp, bool(all_mods),
        len(mods), bool(modifiers), bool(party), solo_std, aligned_deck, r.get("seed"), r.get("build"),
        _int(r.get("floor")), max((t.get("act") or 0 for t in tl), default=None), r.get("mins"),
        _int(r.get("goldGained")), len(fd), len(r.get("finalRelics") or []), _int(r.get("strikes")),
        _int(r.get("defends")), killed, len(mods) < len(all_mods), ",".join(mod_ids) or None,
        sum(1 for m in mods if isinstance(m, dict) and m.get("gameplay")), None,
        end.get("abandoned"), end.get("room_type"), end.get("room_id"),
        end.get("killed_by_encounter"), end.get("killed_by_event"), beta, r.get("installedGameVersion") or r.get("build"), assisted))
    for i, t in enumerate(tl):
        out["timeline"].append((
            run_id, i, t.get("act"), t.get("floor"), t.get("type"), t.get("enc"), t.get("fight"),
            t.get("hpBefore"), t.get("hpAfter"), t.get("maxHp"), t.get("dmg"), t.get("healed"), t.get("turns"),
            t.get("gold"), t.get("goldGained"), t.get("cardPicked"), t.get("relicPicked"), t.get("restChoice"),
            t.get("hpKnown")))
        for key, kind in FLOOR_LISTS:
            for it in t.get(key) or []:
                out["floor_items"].append((run_id, t.get("floor"), kind, _item(it)))
    # fights and the deck going into each
    pairs = align_fights(r.get("fights") or [], tl)
    where = {fi: ti for fi, ti in pairs}
    deck_rows = {}
    for i, f in enumerate(r.get("fights") or []):
        ti = where.get(i)
        node = tl[ti] if ti is not None else None
        floor = node.get("floor") if node else None
        rebuilt = None
        if node is not None and aligned_deck and floor is not None:
            if floor not in deck_rows:
                deck_rows[floor] = collections.Counter(deck_at(fd, da, lost, floor))
            rebuilt = sum(deck_rows[floor].values())
        out["fights"].append((
            run_id, i, floor, node.get("act") if node else None, ti, f.get("enc"),
            "boss" if f.get("type") == "boss" else "elite" if f.get("type") == "elite" else "normal",
            bool(f.get("won")), f.get("turns"), f.get("dmg"), f.get("hp"), f.get("maxHp"), f.get("cards"),
            rebuilt, f.get("relics"), f.get("potions"), f.get("strikes"), f.get("defends")))
    for floor, cnt in deck_rows.items():
        for (card, up), n in cnt.items():
            out["deck_at_fight"].append((run_id, floor, card, up, n))
    for i, c in enumerate(fd):
        out["final_deck"].append((run_id, i, c.get("id"), c.get("upgrade"), c.get("enchantment") if not isinstance(
            c.get("enchantment"), (dict, list)) else _j(c.get("enchantment")), da[i] if i < len(da) else None))
    for i, (x, flag) in enumerate(zip(lost, mark_removed(lost, tl))):
        out["cards_lost"].append((run_id, i, x[0], x[1], x[2], flag))
    # card offers
    offers = []
    for card, lst in (r.get("cardsOffered") or {}).items():
        for o in lst:
            offers.append((o.get("floor"), o.get("type"), o.get("enc"), card, bool(o.get("picked")),
                           o.get("void"), bool(o.get("reward"))))
    # a shop's shelf and a reward screen opened there are separate choices; a void card was never skipped
    got = {(f, s, e, rw) for f, s, e, _c, p, _v, rw in offers if p}
    for f, s, e, card, p, void, rw in offers:
        out["card_choices"].append((run_id, f, s, e, card, p, not void and (f, s, e, rw) not in got, void, rw))
    for card, lst in (r.get("relicsOffered") or {}).items():
        for o in lst:
            out["relic_choices"].append((run_id, o.get("floor"), o.get("type"), o.get("enc"), card,
                                         bool(o.get("picked")), o.get("granted"), o.get("void")))
    out["ancient_choices"].extend(ancient_screens(run_id, r, tl))
    # relics: the final set plus those lost, with the floor they were added
    added = list(r.get("relicsAdded") or [])
    final_ids = [x.get("id") for x in r.get("finalRelics") or []]
    rl = [tuple(x) for x in r.get("relicsLost") or []]
    for i, rid in enumerate(final_ids):
        out["relics"].append((run_id, rid, added[i] if i < len(added) and len(added) == len(final_ids) else None,
                              None, True))
    for x in rl:
        out["relics"].append((run_id, x[0], x[1], x[2], False))
    for i, e in enumerate(r.get("events") or []):
        out["events"].append((run_id, i, e[0], e[1] if len(e) > 1 else None, _j(e[2]) if len(e) > 2 else None,
                              _j(e[3]) if len(e) > 3 else None))
    for act, ch in (r.get("restChoices") or {}).items():
        for choice, n in ch.items():
            out["rest_choices"].append((run_id, int(act) if str(act).isdigit() else None, choice, n))  # the act is a JSON key, a string
    for b in r.get("badges") or []:
        out["badges"].append((run_id, b.get("id"), b.get("rarity")))
    out["advice_asked"].extend(advice_rows(run_id, r, tl, all_mods))
    out["advice_ancient"].extend(ancient_advice_rows(run_id, r, tl, all_mods))
    for m in r.get("measured") or []:
        if isinstance(m, dict) and m.get("removed") is not None:
            out["measured_removed"].append((run_id, _int(m.get("floor")), m.get("removed")))
    return out


def do_file(path):
    """(rows by table, skipped reasons Counter, runs seen) for one profile-month file."""
    profile = Path(path).parent.name
    rows = {k: [] for k in SCHEMA}
    skips = collections.Counter()
    try:
        with gzip.open(path, "rt", encoding="utf-8") as fh:
            runs = json.load(fh)["runs"]
    except Exception as exc:  # unreadable file: counted, never fatal
        skips[f"file:{type(exc).__name__}"] += 1
        return rows, skips, 0
    for r in runs:
        try:
            got = parse_run(profile, r)
        except Exception as exc:
            skips[f"run:{type(exc).__name__}"] += 1
            continue
        for k, v in got.items():
            rows[k].extend(v)
    return rows, skips, len(runs)


# ---------------------------------------------------------------- loading
def cell(v):
    if v is None:
        return NULL
    if isinstance(v, bool):
        return "true" if v else "false"
    return v


class Sink:
    """Appends rows of one table to a CSV in the scratch folder."""

    def __init__(self, folder, name):
        self.path = Path(folder) / f"{name}.csv"
        self.fh = open(self.path, "w", newline="", encoding="utf-8")
        self.w = csv.writer(self.fh, lineterminator="\n")

    def add(self, rows):
        self.w.writerows([[cell(v) for v in row] for row in rows])

    def close(self):
        self.fh.close()


def card_rows(path):
    data = json.load(open(path, encoding="utf-8"))
    rows = []
    for cid, c in data.items():
        v, vu = c.get("vars") or {}, c.get("varsUpgraded") or {}
        rows.append((cid, c.get("title"), c.get("pool"), c.get("type"), c.get("rarity"), _int(c.get("energy")),
                     _int(c.get("energyUpgraded")), c.get("costsX"), _int(c.get("stars")),
                     _int(c.get("maxUpgradeLevel")), c.get("multiplayerOnly"), _j(c.get("keywords")),
                     c.get("desc"), c.get("descUpgraded"), v.get("Damage"), vu.get("Damage"), v.get("Block"),
                     vu.get("Block"), v.get("HitCount"), v.get("Cards"), v.get("Energy"), _j(v)))
    return rows


DATA_VIEWS = ("card_last_change", "deck_jobs_at_fight", "card_choices_v", "final_deck_v", "deck_at_fight_v",
              "cards_lost_v", "relics_v", "relic_choices_v", "data_coverage", "data_missing_ids")


def insert_rows(con, table, rows, chunk=500, columns=""):
    """What executemany does, much faster in DuckDB: one statement per `chunk` rows, one bound list per column.
    Lists are bound only when every column's non-None values share one type and it is str, int, bool or float.
    Anything else (datetime, date, Decimal, dict, list, mixed) binds each value on its own: a list takes one type,
    so 1 beside 1.5 would reach a VARCHAR column as '1.0', and a naive beside an aware datetime, Decimals of
    different scale or dicts with different keys would be cast too. `columns`: "(a, b)" when the rows fill only
    those. No rows, no statement."""
    for i in range(0, len(rows), chunk):
        part = rows[i:i + chunk]
        cols = [list(c) for c in zip(*part, strict=True)]
        kinds = (set(map(type, c)) - {type(None)} for c in cols)
        if all(len(k) <= 1 and k <= {str, int, bool, float} for k in kinds):
            con.execute(f"INSERT INTO {table} {columns} SELECT " + ", ".join(["unnest(?)"] * len(cols)), cols)
        else:
            one = "(" + ", ".join("?" * len(cols)) + ")"
            con.execute(f"INSERT INTO {table} {columns} VALUES " + ", ".join([one] * len(part)),
                        [v for r in part for v in r])


def load_defs(con, rs):
    """card_defs / relic_defs / potion_defs: one row per (build, id) for every game-build snapshot, with the
    payload hash `version` (tools/game_data_resolver.py). The `cards` table is the CURRENT top-level data
    only; a per-run join must go through these (see the *_v views)."""
    con.execute("""CREATE TABLE card_defs (build VARCHAR, card VARCHAR, version VARCHAR, name VARCHAR, pool VARCHAR,
        type VARCHAR, rarity VARCHAR, energy INTEGER, energy_upgraded INTEGER, costs_x BOOLEAN, stars INTEGER,
        max_upgrade_level INTEGER, keywords VARCHAR, vars VARCHAR, target VARCHAR)""")
    con.execute("CREATE TABLE relic_defs (build VARCHAR, relic VARCHAR, version VARCHAR, name VARCHAR, rarity VARCHAR, vars VARCHAR)")
    con.execute("CREATE TABLE potion_defs (build VARCHAR, potion VARCHAR, version VARCHAR, name VARCHAR, rarity VARCHAR, vars VARCHAR)")
    cards, relics, potions = [], [], []
    # The snapshots carry no card targets, so the fallback is power_data.json (extract_power_data.py reads
    # TargetType off the decompiled card constructors): one value per card, the same for every build.
    pd_path = Path(rs.root) / "power_data.json"
    pd_targets = {k: v.get("target") for k, v in (json.loads(pd_path.read_text(encoding="utf-8")).get("cards") or {}).items()} if pd_path.exists() else {}
    for b in sorted(rs.builds):
        for kind, out in (("card", cards), ("relic", relics), ("potion", potions)):
            names = rs.titles(b, kind)
            for i in rs.ids(b, kind):
                p = rs.payload(b, kind, i)
                v = gdr.payload_version(p)
                if kind == "card":
                    out.append((b, i, v, names.get(i), p["pool"], p["type"], p["rarity"], _int(p["energy"]),
                                _int(p["energyUpgraded"]), p["costsX"], _int(p["stars"]), _int(p["maxUpgradeLevel"]),
                                _j(p["keywords"]), _j(p["vars"]),
                                _j(p["target"]) if p.get("target") else pd_targets.get(i)))
                else:
                    out.append((b, i, v, names.get(i), p["rarity"], _j(p["vars"])))
    for t, rows in (("card_defs", cards), ("relic_defs", relics), ("potion_defs", potions)):
        if rows:
            insert_rows(con, t, rows)


def refresh_data_build(con, rs):
    """data_build: for every build a run was played on (NULL included), which snapshot its data comes from:
    outcome exact / mapped / unknown_build, resolved_build, mapping. Rebuilt on every build (cheap)."""
    con.execute("""CREATE TABLE IF NOT EXISTS data_build (build VARCHAR, outcome VARCHAR, resolved_build VARCHAR,
        mapping VARCHAR, beta BOOLEAN, is_latest BOOLEAN)""")
    con.execute("DELETE FROM data_build")
    steady = [b for b in rs.builds if not gdr.gb.is_beta(b, rs.policy)]  # beta-info-ok: which snapshot is the latest, not which runs count
    latest = max(steady or rs.builds, key=lambda b: gdr.gb.build_key(b) or 0, default=None)
    rows = []
    for (b,) in con.execute("SELECT DISTINCT build FROM runs").fetchall():
        outcome, resolved, mapping = rs.build_data(b)
        rows.append((b, outcome, resolved, mapping, gdr.gb.is_beta(b, rs.policy), False))  # beta-info-ok: builds.beta column
    for b in rs.builds:  # the snapshot builds themselves, so card_defs always has a row to join to
        if not any(r[0] == b for r in rows):
            rows.append((b, "exact", b, None, gdr.gb.is_beta(b, rs.policy), False))  # beta-info-ok: builds.beta column
    rows = [(*r[:5], r[0] == latest) for r in rows]
    if rows:
        insert_rows(con, "data_build", rows)


def create_data_views(con):
    """*_v: the per-run tables with the run's game-data outcome and the card / relic `version` (payload hash) of
    its own build. Pool by (card, card_version), never by card alone. data_outcome is exact / mapped /
    unknown_build / missing_id: unresolved observations stay as rows. data_coverage: resolved % per build."""
    for t, key, defs, col in (("card_choices", "card", "card_defs", "card"), ("final_deck", "card", "card_defs", "card"),
                              ("deck_at_fight", "card", "card_defs", "card"), ("cards_lost", "card", "card_defs", "card"),
                              ("relics", "relic", "relic_defs", "relic"), ("relic_choices", "relic", "relic_defs", "relic")):
        ver = "card_version" if defs == "card_defs" else "relic_version"
        con.execute(f"""CREATE VIEW {t}_v AS SELECT t.*, r.build AS run_build,
            CASE WHEN b.resolved_build IS NULL THEN 'unknown_build' WHEN d.{col} IS NULL THEN 'missing_id' ELSE b.outcome END AS data_outcome,
            d.version AS {ver}
            FROM {t} t JOIN runs r ON r.run_id = t.run_id AND NOT coalesce(r.assisted, false)
            LEFT JOIN data_build b ON b.build IS NOT DISTINCT FROM r.build
            LEFT JOIN {defs} d ON d.build = b.resolved_build AND d.{col} = t.{key}""")
    obs = " UNION ALL ".join(f"SELECT run_build, data_outcome, '{k}' AS kind, {c} AS item FROM {t}_v" for t, k, c in (
        ("card_choices", "card", "card"), ("final_deck", "card", "card"), ("deck_at_fight", "card", "card"),
        ("relics", "relic", "relic"), ("relic_choices", "relic", "relic")))
    con.execute(f"""CREATE VIEW data_coverage AS
        WITH o AS ({obs})
        SELECT run_build AS build, count(*) AS observations,
               count(*) FILTER (WHERE data_outcome IN ('exact', 'mapped')) AS resolved,
               round(100.0 * count(*) FILTER (WHERE data_outcome IN ('exact', 'mapped')) / count(*), 1) AS resolved_pct,
               count(*) FILTER (WHERE data_outcome = 'unknown_build') AS unknown_build,
               count(*) FILTER (WHERE data_outcome = 'missing_id') AS missing_id,
               count(DISTINCT item) FILTER (WHERE data_outcome = 'missing_id') AS missing_ids
        FROM o GROUP BY run_build""")
    con.execute(f"""CREATE VIEW data_missing_ids AS
        WITH o AS ({obs})
        SELECT run_build AS build, kind, item, count(*) AS n FROM o WHERE data_outcome = 'missing_id' GROUP BY ALL""")


def job_rows(path, key):
    """(id, job, kind, target, evidence) rows from a card_jobs.json / relic_jobs.json file."""
    rows = []
    for item, v in json.load(open(path, encoding="utf-8")).items():
        ev = v.get("evidence") or {}
        for job in v.get("jobs") or []:
            kind, _, target = job.partition(":")
            rows.append((item, job, kind, target or None, ev.get(job)))
    return rows


DECK_JOBS_VIEW = """CREATE VIEW deck_jobs_at_fight AS
    WITH j AS (SELECT card, bool_or(job = 'damage-all') aoe, bool_or(job = 'damage') dmg,
                      bool_or(job IN ('block', 'damage-reduction')) blk, bool_or(job = 'draw') drw,
                      bool_or(job = 'energy') nrg, bool_or(job = 'scaling') scl
               FROM card_jobs GROUP BY card)
    SELECT d.run_id, d.floor, sum(d.copies) size,
           sum(CASE WHEN c.rarity = 'Basic' THEN d.copies ELSE 0 END) basics,
           sum(CASE WHEN j.aoe THEN d.copies ELSE 0 END) damage_all,
           sum(CASE WHEN j.dmg AND NOT j.aoe AND coalesce(c.rarity, '') <> 'Basic' THEN d.copies ELSE 0 END) single_target,
           sum(CASE WHEN j.blk AND coalesce(c.rarity, '') <> 'Basic' THEN d.copies ELSE 0 END) block,
           sum(CASE WHEN j.drw THEN d.copies ELSE 0 END) draw,
           sum(CASE WHEN j.nrg THEN d.copies ELSE 0 END) energy,
           sum(CASE WHEN j.scl THEN d.copies ELSE 0 END) scaling,
           sum(CASE WHEN c.type = 'Power' THEN d.copies ELSE 0 END) powers
    FROM deck_at_fight d JOIN runs r USING (run_id) LEFT JOIN data_build b ON b.build IS NOT DISTINCT FROM r.build
    LEFT JOIN j ON j.card = d.card
    LEFT JOIN card_defs c ON c.build = b.resolved_build AND c.card = d.card
    GROUP BY d.run_id, d.floor"""


def load_jobs(con, folder):
    """card_jobs / relic_jobs tables and the deck_jobs_at_fight view; empty tables when the files are missing."""
    for t, key in (("card_jobs", "card"), ("relic_jobs", "relic")):
        con.execute(f"CREATE TABLE {t} ({key} VARCHAR, job VARCHAR, kind VARCHAR, target VARCHAR, evidence VARCHAR)")
    con.execute(DECK_JOBS_VIEW)
    folder = Path(folder) if folder and str(folder).lower() != "none" else None
    if not folder:
        return "jobs skipped"
    found = []
    for t, key in (("card_jobs", "card"), ("relic_jobs", "relic")):
        f = folder / f"{t}.json"
        if f.exists():
            rows = job_rows(f, key)
            if rows:
                insert_rows(con, t, rows)
            stamp = datetime.datetime.fromtimestamp(f.stat().st_mtime, datetime.timezone.utc)
            found.append(f"{f.name} {stamp:%Y-%m-%d}")
    if not found:
        note = f"jobs skipped: no card_jobs.json / relic_jobs.json in {folder}"
        print("WARNING:", note, file=sys.stderr)
        return note
    return f"{folder}: " + ", ".join(found)


# ---------------------------------------------------------------- shop prices
# kind, rarity, base price, roll low, roll high, note (game decompile, Entities/Merchant + RelicModel.MerchantCost)
SHOP_RULES = (
    ("card", "Common", 50, 0.95, 1.05, "MerchantCardEntry.GetCost; Basic and other rarities count as Common"),
    ("card", "Uncommon", 75, 0.95, 1.05, "MerchantCardEntry.GetCost"),
    ("card", "Rare", 150, 0.95, 1.05, "MerchantCardEntry.GetCost"),
    ("colorless card", "Common", 58, 0.95, 1.05, "50 x 1.15, RoundToInt"),
    ("colorless card", "Uncommon", 86, 0.95, 1.05, "75 x 1.15, RoundToInt"),
    ("colorless card", "Rare", 172, 0.95, 1.05, "150 x 1.15, RoundToInt"),
    ("potion", "Common", 50, 0.95, 1.05, "MerchantPotionEntry.GetCost; any rarity below Uncommon costs 50"),
    ("potion", "Uncommon", 75, 0.95, 1.05, "MerchantPotionEntry.GetCost"),
    ("potion", "Rare", 100, 0.95, 1.05, "MerchantPotionEntry.GetCost"),
    ("relic", "Common", 175, 0.85, 1.15, "RelicModel.MerchantCost"),
    ("relic", "Uncommon", 225, 0.85, 1.15, "RelicModel.MerchantCost"),
    ("relic", "Rare", 275, 0.85, 1.15, "RelicModel.MerchantCost"),
    ("relic", "Shop", 200, 0.85, 1.15, "RelicModel.MerchantCost"),
    ("relic", "Fake", 50, 0.85, 1.15, "FAKE_* relics override MerchantCost"),
    ("removal", "base", 75, 1.0, 1.0, "MerchantCardRemovalEntry: +25 per removal used at earlier shops"),
    ("removal", "base (Inflation)", 100, 1.0, 1.0, "ascension 6 and up: +50 per removal used"),
)
RULE_PRICE = {(k, r): b for k, r, b, *_ in SHOP_RULES}


def shop_base(kind, rarity, item="", colorless=False):
    """Base price of a shop item from SHOP_RULES, or None when it has no merchant price."""
    if kind == "relic":
        rarity = "Fake" if item.startswith("RELIC.FAKE_") else rarity
        return RULE_PRICE.get(("relic", rarity))
    if rarity is None:
        return None
    if kind == "potion":
        return RULE_PRICE.get(("potion", rarity if rarity in ("Uncommon", "Rare") else "Common"))
    return RULE_PRICE.get(("colorless card" if colorless else "card", rarity if rarity in ("Uncommon", "Rare") else "Common"))


def removal_price(asc, used):
    """List price of a card removal at a shop after `used` removals at earlier shops."""
    inflated = (asc or 0) >= INFLATION_ASCENSION
    return (100 if inflated else 75) + (50 if inflated else 25) * used


def load_shop(con, args, only=None):
    """shop_price_rules, shop_discounts, shop_card_prices, shop_items, shop_visits (see the module docstring).
    Returns a note for meta. Rarity files or shop_prices.json missing -> those parts stay empty."""
    for t in ("shop_price_rules", "shop_discounts", "shop_card_prices", "_only"):
        con.execute(f"DROP TABLE IF EXISTS {t}")
    # `only`: the run_ids to (re)compute (new or changed files); None = every run. Other runs' rows stay.
    con.execute("CREATE TEMP TABLE _only (run_id VARCHAR)")
    if only is None:
        con.execute("INSERT INTO _only SELECT run_id FROM runs")
    elif only:
        insert_rows(con, "_only", [(r,) for r in only])
    con.execute("CREATE TABLE shop_price_rules (kind VARCHAR, rarity VARCHAR, base_price INTEGER, roll_low DOUBLE, "
                "roll_high DOUBLE, note VARCHAR)")
    insert_rows(con, "shop_price_rules", SHOP_RULES)
    con.execute("CREATE TABLE shop_discounts (relic VARCHAR, percent INTEGER)")
    notes = []
    shop = Path(getattr(args, "shop", None) or DEFAULT_SHOP)
    data = json.load(open(shop, encoding="utf-8")) if shop.exists() else {}
    if not data:
        notes.append(f"{shop} not found")
        print("WARNING: shop discounts / card prices skipped:", notes[-1], file=sys.stderr)
    discounts = data.get("discountRelics") or {}
    if discounts:
        insert_rows(con, "shop_discounts", list(discounts.items()))
    # one price per shop item: _base(kind, item, rarity, base_price, roll_high)
    # rarity (hence the base price) comes from the game data of the run's own build: _base is keyed by the
    # run's build; a build with no usable snapshot has card rows only, so its relics and potions keep NULL.
    con.execute("CREATE TEMP TABLE _base (build VARCHAR, kind VARCHAR, item VARCHAR, rarity VARCHAR, base_price INTEGER, roll_high DOUBLE)")
    rows = []
    for b, rb in con.execute("SELECT build, resolved_build FROM data_build WHERE resolved_build IS NOT NULL").fetchall():
        for c, r, pool in con.execute("SELECT card, rarity, pool FROM card_defs WHERE build = ?", [rb]).fetchall():
            rows.append((b, "card", c, r, shop_base("card", r, c, pool == "colorless"), 1.05))
        for kind, table, roll in (("relic", "relic_defs", 1.15), ("potion", "potion_defs", 1.05)):
            for item, r in con.execute(f"SELECT {kind}, rarity FROM {table} WHERE build = ?", [rb]).fetchall():
                rows.append((b, kind, item, r, shop_base(kind, r, item), roll))
    # A build with no usable snapshot still has card prices: the latest data's rarity, or the one the card had
    # before a later change (shop_prices.json "earlier"), the same rule the run page uses.
    nums = lambda v: [int(n) for n in re.findall(r"\d+", v)]
    latest = con.execute("SELECT card, rarity, pool FROM card_defs WHERE build = "
                         "(SELECT any_value(resolved_build) FROM data_build WHERE is_latest)").fetchall()
    earlier = data.get("earlier") or {}
    for (b,) in con.execute("SELECT build FROM data_build WHERE resolved_build IS NULL").fetchall():
        if not b or not nums(b):
            continue
        for c, r, pool in latest:
            r = next((e["rarity"] for e in earlier.get(c, ()) if nums(b) < nums(e["before"])), r)
            rows.append((b, "card", c, r, shop_base("card", r, c, pool == "colorless"), 1.05))
    if rows:
        insert_rows(con, "_base", rows)
    con.execute("""CREATE TEMP TABLE _shop AS
        SELECT t.run_id, t.floor, t.act, t.gold AS gold_after, r.ascension, t.entry_gold, coalesce(t.gold_gained, 0) AS gg
        FROM (SELECT *, lag(gold) OVER (PARTITION BY run_id ORDER BY idx) AS entry_gold FROM timeline WHERE run_id IN (SELECT run_id FROM _only)) t
        JOIN runs r USING (run_id) WHERE t.type = 'shop'""")
    # What the discount relics held on entering the shop leave of a price: the cuts multiply (the game runs
    # every Hook.ModifyMerchantPrice listener in turn). A relic bought in this very shop has obtained_floor =
    # floor + 1 (checked on 14,466 bought relics: always +1), so `<= floor` keeps the room before and drops
    # the same-shop purchase, whose order against the other items is unknown.
    con.execute("""CREATE TEMP TABLE _disc AS
        SELECT s.run_id, s.floor, coalesce(exp(sum(ln(1 - d.percent / 100.0))), 1) AS factor,
               count(d.relic) AS n_relics
        FROM _shop s LEFT JOIN relics x ON x.run_id = s.run_id AND x.obtained_floor <= s.floor
             AND (x.lost_floor IS NULL OR x.lost_floor > s.floor)
        LEFT JOIN shop_discounts d ON d.relic = x.relic
        GROUP BY s.run_id, s.floor""")
    con.execute("""CREATE TABLE IF NOT EXISTS shop_items (run_id VARCHAR, floor INTEGER, kind VARCHAR, item VARCHAR, rarity VARCHAR,
        base_price INTEGER, discount_percent DOUBLE, est_price INTEGER, max_price INTEGER, paid_price INTEGER,
        entry_gold INTEGER, affordable BOOLEAN, bought BOOLEAN)""")
    con.execute("DELETE FROM shop_items WHERE run_id IN (SELECT run_id FROM _only)")
    con.execute("""INSERT INTO shop_items
        WITH reward_only AS (  -- on a reward screen opened in the shop and not on its shelf: not merchandise
          SELECT run_id, floor, card FROM card_choices WHERE run_id IN (SELECT run_id FROM _only)
          GROUP BY run_id, floor, card HAVING bool_and(coalesce(reward, false))),
        seen AS (
          SELECT f.run_id, f.floor, CASE split_part(f.kind, '_', 1) WHEN 'card' THEN 'card' WHEN 'relic' THEN 'relic'
                 ELSE 'potion' END AS kind, f.item, f.kind IN ('card_bought', 'relic_bought', 'potion_bought') AS bought
          FROM floor_items f JOIN _shop s ON s.run_id = f.run_id AND s.floor = f.floor
          WHERE f.kind IN ('card_skipped', 'card_bought', 'relic_for_sale', 'relic_bought', 'potion_for_sale',
                           'potion_bought')
            AND NOT (f.kind = 'card_skipped' AND EXISTS (SELECT 1 FROM reward_only w
                     WHERE w.run_id = f.run_id AND w.floor = f.floor AND w.card = f.item))),
        dedup AS (SELECT * FROM seen a WHERE a.bought OR NOT EXISTS (
                    SELECT 1 FROM seen b WHERE b.bought AND b.run_id = a.run_id AND b.floor = a.floor
                    AND b.kind = a.kind AND b.item = a.item))
        SELECT d.run_id, d.floor, d.kind, d.item, b.rarity, b.base_price, round(100 * (1 - c.factor), 1),
               CAST(round(b.base_price * c.factor) AS INTEGER),
               CAST(ceil(b.base_price * b.roll_high * c.factor - 1e-9) AS INTEGER), NULL, s.entry_gold, NULL, d.bought
        FROM dedup d JOIN _shop s ON s.run_id = d.run_id AND s.floor = d.floor
        JOIN _disc c ON c.run_id = d.run_id AND c.floor = d.floor
        JOIN runs rr ON rr.run_id = d.run_id
        LEFT JOIN _base b ON b.build IS NOT DISTINCT FROM rr.build AND b.kind = d.kind AND b.item = d.item""")
    # paid_price: gold_spent is not in the published record, so the visit's spend is entry gold - gold after.
    # It is the exact price when one item was bought and nothing else paid for: no removal (or one removal
    # whose price the rules fix), and no gold gained on the floor.
    rem = {(r, f): n for r, f, n in con.execute(
        "SELECT run_id, floor, count(*) FROM floor_items WHERE kind = 'card_removed' "
        "AND run_id IN (SELECT run_id FROM _only) GROUP BY 1, 2").fetchall()}
    fac = {(r, f): (x, n) for r, f, x, n in con.execute("SELECT run_id, floor, factor, n_relics FROM _disc").fetchall()}
    seen = {(r, f): (rs, rb, ps, pb, cb) for r, f, rs, rb, ps, pb, cb in con.execute(
        """SELECT run_id, floor, count(*) FILTER (WHERE kind = 'relic'), count(*) FILTER (WHERE kind = 'relic' AND bought),
                  count(*) FILTER (WHERE kind = 'potion'), count(*) FILTER (WHERE kind = 'potion' AND bought),
                  count(*) FILTER (WHERE kind = 'card' AND bought) FROM shop_items WHERE run_id IN (SELECT run_id FROM _only) GROUP BY 1, 2""").fetchall()}
    visits, paid = [], []
    used = collections.Counter()
    for run_id, floor, act, after, asc, entry, gg in con.execute(
            "SELECT run_id, floor, act, gold_after, ascension, entry_gold, gg FROM _shop ORDER BY run_id, floor").fetchall():
        n = rem.get((run_id, floor), 0)
        factor = fac[(run_id, floor)][0]
        price = None
        if n:
            price = int(removal_price(asc, used[run_id]) * factor + 1e-9)  # the game truncates
            used[run_id] += n
        rs, rb, ps, pb, cb = seen.get((run_id, floor), (0, 0, 0, 0, 0))
        spent = entry - after if entry is not None and after is not None else None
        if spent is not None and not gg and rb + pb + cb == 1 and n <= 1:
            exact = spent - (price or 0)
            if exact > 0:
                paid.append((run_id, floor, exact))
        visits.append((run_id, floor, act, entry, after, spent, gg, rs, rb, ps, pb, cb, bool(n), price))
    con.execute("CREATE TEMP TABLE _paid (run_id VARCHAR, floor INTEGER, paid INTEGER)")
    if paid:
        insert_rows(con, "_paid", paid)
    con.execute("""UPDATE shop_items SET paid_price = _paid.paid FROM _paid
        WHERE shop_items.run_id = _paid.run_id AND shop_items.floor = _paid.floor AND shop_items.bought""")
    # affordable: the exact price when known, else the top of the roll, against the gold on arriving
    con.execute("""UPDATE shop_items SET affordable = coalesce(paid_price, max_price) <= entry_gold
        WHERE entry_gold IS NOT NULL AND coalesce(paid_price, max_price) IS NOT NULL
        AND run_id IN (SELECT run_id FROM _only)""")
    con.execute("""CREATE TABLE IF NOT EXISTS shop_visits (run_id VARCHAR, floor INTEGER, act INTEGER, entry_gold INTEGER,
        gold_after INTEGER, spent INTEGER, gold_gained INTEGER, relics_seen INTEGER, relics_bought INTEGER,
        potions_seen INTEGER, potions_bought INTEGER, cards_bought INTEGER, removed BOOLEAN, removal_price INTEGER)""")
    con.execute("DELETE FROM shop_visits WHERE run_id IN (SELECT run_id FROM _only)")
    if visits:
        insert_rows(con, "shop_visits", visits)
    # what players paid per card, from every visit whose price is exact (the site prices from the rule)
    # A full price is round(base x 0.95..1.05); the sale card (not recorded as one) is half of that, so at most
    # about 0.53 of base (MerchantCardEntry.CalcCost). 0.82 of the row's own base, which follows the run's
    # version, parts the two. A row with no base_price cannot be judged: left out, and counted.
    unpriced = con.execute("SELECT count(*) FROM shop_items WHERE kind = 'card' AND bought AND paid_price IS NOT NULL "
                           "AND discount_percent = 0 AND base_price IS NULL").fetchone()[0]
    if unpriced:
        print(f"run_db: shop_card_prices: {unpriced} purchase(s) with no base price left out", file=sys.stderr)
    con.execute("""CREATE TABLE shop_card_prices AS
        SELECT item AS card, CAST(round(median(paid_price)) AS INTEGER) AS price, CAST(count(*) AS INTEGER) AS n,
               CAST(NULL AS VARCHAR) AS rarity
        FROM shop_items WHERE kind = 'card' AND bought AND paid_price IS NOT NULL AND discount_percent = 0
             AND paid_price >= 0.82 * base_price GROUP BY item""")
    # one price per card id across all runs (an aggregate): the rarity is the newest stable build's
    con.execute("UPDATE shop_card_prices SET rarity = c.rarity FROM card_defs c "
                "WHERE c.card = shop_card_prices.card AND c.build = (SELECT any_value(build) FROM data_build WHERE is_latest)")
    for t in ("_base", "_shop", "_disc", "_paid", "_only"):
        con.execute(f"DROP TABLE {t}")
    return "shop prices: " + ("; ".join(notes) if notes else f"{shop.name}, rarity per run build (card_defs / relic_defs / potion_defs)")




def pseudonym(value):
    return hashlib.sha256(value.encode()).hexdigest()[:12]


def link_telemetry(con, data):
    """Fill runs.tel_run_key; returns (linked, telemetry matched, by method {method: (linked, total)})."""
    slug_of = {}
    ids = Path(data) / "ids"
    for f in ids.glob("*.json.gz") if ids.is_dir() else []:
        if f.name.startswith("_"):
            continue
        try:
            with gzip.open(f, "rt", encoding="utf-8") as fh:
                slug = json.load(fh).get("slug")
        except (OSError, ValueError):
            continue
        if slug:
            slug_of[pseudonym(f.name[:-len(".json.gz")])] = slug
    by_ts = collections.defaultdict(list)
    for run_id, profile, ts, char in con.execute(
            "SELECT run_id, profile, ts, character FROM runs").fetchall():
        by_ts[ts].append((run_id, profile, char))
    links, stat = {}, collections.defaultdict(lambda: [0, 0])
    for key, player, ts, method, char in con.execute(
            "SELECT run_key, player, ts, match_method, character FROM tel_runs WHERE matched").fetchall():
        stat[method][1] += 1
        cands = by_ts.get(ts, [])
        if method == "steam_id" and player in slug_of:
            hit = [c for c in cands if c[1] == slug_of[player]]
        else:
            hit = [c for c in cands if c[2] == char]
        if len(hit) == 1:
            links[hit[0][0]] = key
            stat[method][0] += 1
    con.execute("UPDATE runs SET tel_run_key = NULL WHERE tel_run_key IS NOT NULL")
    con.execute("CREATE TEMP TABLE _link(run_id VARCHAR, tel_run_key VARCHAR)")
    if links:
        insert_rows(con, "_link", list(links.items()))
    con.execute("UPDATE runs SET tel_run_key = _link.tel_run_key FROM _link WHERE runs.run_id = _link.run_id")
    con.execute("DROP TABLE _link")
    matched = con.execute("SELECT count(*) FROM tel_runs WHERE matched").fetchone()[0]
    return len(links), matched, dict(stat)


def build_key(build):
    """'v0.113.1' -> 113001: a number that sorts game versions (None when it is not a version)."""
    m = re.match(r"v?(\d+)\.(\d+)\.(\d+)", build or "")
    return int(m[1]) * 1_000_000 + int(m[2]) * 1000 + int(m[3]) if m else None


def fetch_notes(path):
    """Downloads the game's Steam announcements (public, no sign-in) to `path`."""
    with urllib.request.urlopen(NOTES_URL, timeout=60) as r:
        raw = r.read()
    json.loads(raw)["appnews"]["newsitems"]  # a broken download must not replace a good copy
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(raw)


def steam_build_rows(path):
    """steam_builds rows (steam_build_id, uploaded, version, public) from tools/game_build_dates.json; none if absent."""
    path = Path(path)
    if not path.exists():
        return []
    rows = json.load(open(path, encoding="utf-8")).get("builds") or []
    return [(int(r["buildId"]), datetime.datetime.strptime(r["date"], "%Y-%m-%dT%H:%MZ"), r.get("version"), bool(r.get("public")))
            for r in rows]


def merge_builds(note_builds, steam_rows):
    """builds rows: patch-note rows (unchanged) plus one per Steam-dated version, with the Steam columns added.
    A version's Steam columns come from its earliest Steam build; public_build is true if any of its rows is public."""
    first, public = {}, {}
    for sid, up, ver, pub in sorted(steam_rows, key=lambda r: r[1]):
        if ver:
            first.setdefault(ver, (sid, up))
            public[ver] = public.get(ver, False) or pub
    out = []
    for b, key, day, channel, title, url in note_builds:
        sid, up = first.get(b, (None, None))
        out.append((b, key, day, channel, title, url, sid, up, public.get(b)))
    have = {r[0] for r in out}
    for v, (sid, up) in first.items():
        if v not in have:
            out.append((v, build_key(v), None, "main" if public[v] else "beta", None, None, sid, up, public[v]))
    return out


def note_rows(news, card_ids):
    """(builds, changes) from Steam news items. `card_ids` maps a lower-case card name to its id."""
    builds, changes = {}, []
    for it in sorted(news, key=lambda i: i.get("date") or 0):
        m = re.search(r"v\d+\.\d+\.\d+", it.get("title") or "")
        if not m:
            continue
        b, key = m[0], build_key(m[0])
        day = datetime.datetime.fromtimestamp(it["date"], datetime.timezone.utc).date().isoformat()
        channel = "beta" if "beta" in it["title"].lower() else "main"
        builds.setdefault(b, (b, key, day, channel, it["title"], it.get("url")))
        for line in (it.get("contents") or "").split("\n"):
            if "[*]" not in line:
                continue
            line = line.split("[*]", 1)[1].strip()
            bold = re.search(r"\[b\](.+?)\[/b\]", line)
            if not bold:
                continue
            before, after = line[:bold.start()], line[bold.end():]
            verb = re.match(r"([A-Za-z]+)\b", before)
            kind = re.match(r"\s*([a-z]+)\b", after)
            kind = kind[1] if kind and kind[1] in NOTE_KINDS else next(
                (k for k in NOTE_KINDS if re.search(rf"\b{k}\b", before.lower())), None)
            name = bold[1].strip()
            card = card_ids.get(name.lower()) if kind in ("card", None) else None
            changes.append((b, key, day, channel, verb[1] if verb else None, "card" if card else kind, name, card,
                            re.sub(r"\[/?[a-zA-Z]+\]", "", line)))
    return list(builds.values()), changes


# ---------------------------------------------------------------- run ratings
# The site draws a run's rating (OP / Hype / Mid / Rough) in the browser: js/run-detail.js actReadings and
# runReading, over fight_demand.json (what winners did on each encounter and the quarters of winning acts).
# This is that code, line for line, for runs.rating; tools/test_run_db.py runs the site's own functions under
# node and compares. Keep them together. A run the site leaves unrated (mode dread, or no act with
# KEEP_ACT_MIN fights that winners have a line for) has rating NULL.
KEEP_ACT_MIN = 3
KEEP_OP_ACTS = (2, 3)
KEEP_WORDS = {"ahead": "Hype", "meeting": "Mid", "behind": "Rough"}
FUR_COAT_ID = "RELIC.FUR_COAT"


CUT_SCALE = 1e9


def at_cut(value):
    """A pace or guard as it is compared with a cut, to 9 decimals: atCut in js/run-detail.js."""
    return math.floor(value * CUT_SCALE + 0.5) / CUT_SCALE


def keep_mark(value, edges):
    value = at_cut(value)
    return "behind" if value < edges[0] else "ahead" if value > edges[1] else "meeting"


def keep_verdict(pace, guard, cut):
    held = keep_mark(guard, cut["guard"])
    return "ahead" if held == "meeting" and at_cut(pace) > cut["pace"][1] and at_cut(guard) >= 1 else held


def fur_coat_pickup(added, lost, picked_floor):
    """js furCoatPickupFloor: relicsAdded entry, else relicsLost's, else the pick's floor + 1, else infinity."""
    for v in (added, lost, None if picked_floor is None else picked_floor + 1):
        if v is not None:
            return v
    return float("inf")


def rate_run(run, nodes, demand, cuts, pickup=float("inf"), removed_by_floor=None):
    """The site's rating word for one run, or None. run = {won, mp, asc, abandoned, maw (holds Maw Bank)}; nodes = timeline dicts with
    act, floor, turns, dmg, healed, enc, fight (act counted from 1), and on the last one hp_after, gold and
    offered (a card or relic offer on that floor). The fight the player died in (js keepEndingFight) counts its
    damage and no turns."""
    removed_by_floor = removed_by_floor or {}
    keep_fight = lambda n: (n.get("fight") or n.get("enc")) if n.get("turns") else ""
    end = nodes[-1] if nodes else {}
    gold = end.get("gold") or 0
    # Gold on an abandoned run's last floor is the fight's reward, except the 12 Maw Bank pays on entering the room.
    reward = run.get("abandoned") and gold > 0 and not (run.get("maw") and gold == 12)
    ending = len(nodes) - 1 if (not run["won"] and keep_fight(end) and not (end.get("hp_after") or 0) > 0
                                and not end.get("offered") and not reward) else -1
    acts = {}
    for i, n in enumerate(nodes):
        d = demand.get(keep_fight(n))
        how = None
        if d:
            line = d["tiers"][int(run["asc"] >= 8)]
            how = (run["mp"] and line.get("coop")) or line
            how = how if how.get("turns") else None
        if not how:
            continue
        rem = removed_by_floor.get(n["floor"] + 1) if math.isfinite(pickup) else None
        if (i != ending and n["floor"] + 1 > pickup and n.get("turns") == 1 and (d.get("count") or 0) > 0
                and rem is not None and rem > 0 and rem <= d["count"]):
            continue
        a = acts.setdefault(n["act"], {"act": n["act"], "fights": 0, "turns": 0, "winTurns": 0, "taken": 0, "winTaken": 0})
        a["fights"] += 1
        if i != ending:
            a["turns"] += n["turns"]
            a["winTurns"] += how["turns"]
        a["taken"] += max(0, (n.get("dmg") or 0) - (n.get("healed") or 0))
        a["winTaken"] += how["taken"]
    rated = []
    for a in acts.values():
        if a["fights"] < KEEP_ACT_MIN:
            continue
        pace, guard = a["winTurns"] / a["turns"], (a["winTaken"] + 1) / (a["taken"] + 1)
        cut = cuts["acts"][a["act"] - 1] if 0 <= a["act"] - 1 < len(cuts["acts"]) else cuts["run"]
        rated.append({**a, "verdict": keep_verdict(pace, guard, cut)})
    if not rated:
        return None
    turns, win_turns = sum(a["turns"] for a in rated), sum(a["winTurns"] for a in rated)
    taken, win_taken = sum(a["taken"] for a in rated), sum(a["winTaken"] for a in rated)
    pace, guard = win_turns / turns, (win_taken + 1) / (taken + 1)
    if all(any(a["act"] == act and a["verdict"] == "ahead" for a in rated) for act in KEEP_OP_ACTS):
        return "OP"
    return KEEP_WORDS[keep_verdict(pace, guard, cuts["run"])]


def rate_runs(con, demand_path, measured_path, only=None):
    """Fills runs.rating from the whole database; returns a note for meta. NULL everywhere (and a warning)
    when fight_demand.json is missing: never a guessed rating."""
    cols = {r[0] for r in con.execute("DESCRIBE runs").fetchall()}
    if "rating" not in cols:
        con.execute("ALTER TABLE runs ADD COLUMN rating VARCHAR")
    # `only`: run_ids to rate (new or changed files, when the baseline is unchanged); None = every run.
    con.execute("DROP TABLE IF EXISTS _rate_only")
    con.execute("CREATE TEMP TABLE _rate_only (run_id VARCHAR)")
    if only is None:
        con.execute("INSERT INTO _rate_only SELECT run_id FROM runs")
    elif only:
        insert_rows(con, "_rate_only", [(r,) for r in only])
    mine = "run_id IN (SELECT run_id FROM _rate_only)"
    con.execute(f"UPDATE runs SET rating = NULL WHERE {mine} AND rating IS NOT NULL")
    demand_path = Path(demand_path) if demand_path and str(demand_path).lower() != "none" else None
    if not demand_path or not demand_path.exists():
        note = f"ratings skipped: {demand_path} not found"
        print("WARNING:", note, file=sys.stderr)
        return note
    fd = json.load(open(demand_path, encoding="utf-8"))
    demand, cuts = fd["encounters"], fd["cuts"]
    side = {}
    if measured_path and Path(measured_path).exists():
        side = json.load(open(measured_path, encoding="utf-8"))
    removed = collections.defaultdict(dict)
    for rid, fl, rem in con.execute("SELECT run_id, floor, removed FROM measured_removed WHERE " + mine).fetchall():
        removed[rid][fl] = rem
    coat = collections.defaultdict(lambda: [None, None])  # kept row's obtained, lost row's obtained
    for rid, kept, got in con.execute(
            f"SELECT run_id, kept, obtained_floor FROM relics WHERE relic = ? AND {mine}", [FUR_COAT_ID]).fetchall():
        coat[rid][0 if kept else 1] = got
    runs = {rid: (ts, bool(won), bool(mp), asc or 0, mode, bool(quit_)) for rid, ts, won, mp, asc, mode, quit_
            in con.execute("SELECT run_id, ts, won, multiplayer, ascension, mode, abandoned "
                           f"FROM runs WHERE {mine}").fetchall()}
    nodes_of = collections.defaultdict(list)
    for rid, act, floor, enc, fight, dmg, healed, turns, picked, hp_after, gold in con.execute(
            "SELECT run_id, act, floor, encounter, fight, damage_taken, healed, turns, relic_picked, hp_after, "
            f"gold_gained FROM timeline WHERE {mine} ORDER BY run_id, idx").fetchall():
        nodes_of[rid].append({"act": act, "floor": floor, "enc": enc, "fight": fight, "dmg": dmg, "healed": healed,
                              "turns": turns, "relic_picked": picked, "hp_after": hp_after, "gold": gold})
    # A card or relic offer on a run's final floor: the fight there was won.
    for (rid,) in con.execute(
            f"""SELECT DISTINCT f.run_id FROM floor_items f
                JOIN (SELECT run_id, max(floor) AS floor FROM timeline WHERE {mine} GROUP BY run_id) l
                  USING (run_id, floor)
                WHERE f.kind IN ('card_rewarded', 'card_skipped', 'relic_rewarded', 'relic_for_sale')""").fetchall():
        nodes_of[rid][-1]["offered"] = True
    maw = {r[0] for r in con.execute(
        f"SELECT run_id FROM relics WHERE relic = 'RELIC.MAW_BANK' AND kept AND {mine}").fetchall()}
    out = []
    for rid, (ts, won, mp, asc, mode, quit_) in runs.items():
        if mode == "dread" or not nodes_of.get(rid):
            continue
        nodes = nodes_of[rid]
        picked = next((n["floor"] for n in nodes if n["relic_picked"] == FUR_COAT_ID), None)
        pickup = fur_coat_pickup(coat[rid][0] if rid in coat else None, coat[rid][1] if rid in coat else None, picked)
        rem = removed.get(rid)
        if rem is None and math.isfinite(pickup):  # the site's DATA.measuredRuns, keyed by ts
            rem = {m["floor"]: m.get("removed") for m in side.get(str(ts), []) if m.get("removed") is not None}
        word = rate_run({"won": won, "mp": mp, "asc": asc, "abandoned": quit_, "maw": rid in maw},
                        nodes, demand, cuts, pickup, rem)
        if word:
            out.append((word, rid))
    if out:
        con.execute("CREATE TEMP TABLE _rating (rating VARCHAR, run_id VARCHAR)")
        insert_rows(con, "_rating", out)
        # run_id is the primary key of runs and `out` has one row per run, so each row matches once
        con.execute("UPDATE runs SET rating = _rating.rating FROM _rating WHERE runs.run_id = _rating.run_id")
        con.execute("DROP TABLE _rating")
    con.execute("DROP TABLE _rate_only")
    return ratings_note(con, demand_path)


def ratings_note(con, demand_path):
    mix = dict(con.execute("SELECT rating, count(*) FROM runs WHERE rating IS NOT NULL GROUP BY 1").fetchall())
    total = con.execute("SELECT count(*) FROM runs").fetchone()[0]
    return (f"{Path(demand_path).name}: rated {sum(mix.values())} of {total} runs "
            f"({', '.join(f'{k} {v}' for k, v in sorted(mix.items()))})")


def pool_processes():
    """Parse pool size: RUN_DB_PROCESSES, or None (one per CPU) when unset or empty."""
    value = os.environ.get("RUN_DB_PROCESSES")
    return int(value) if value else None


class _InProcess:
    """Stands in for a pool of one: same calls, no process to spawn."""

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def imap(self, fn, items, chunksize=1):
        return map(fn, items)

    imap_unordered = imap


def worker_pool():
    n = pool_processes()
    return _InProcess() if n == 1 else multiprocessing.Pool(n)


def load_file(path):
    """do_file plus what the incremental bookkeeping needs: (path, rows, skips, runs seen, parser version)."""
    try:
        with gzip.open(path, "rt", encoding="utf-8") as fh:
            parser = str(json.load(fh).get("v"))
    except Exception:
        parser = None
    rows, skips, n = do_file(path)
    return path, rows, skips, n, parser


def derivation_key():
    """Changes whenever this tool's output for the same input file could change (schema or TOOL_VERSION)."""
    return hashlib.sha256(json.dumps([TOOL_VERSION, SCHEMA, sorted(_beta_builds())],  # beta-info-ok: the column's value is part of the cache key
                                     sort_keys=True).encode()).hexdigest()[:16]


FILES_DDL = """CREATE TABLE files (path VARCHAR PRIMARY KEY, size BIGINT, mtime_ns BIGINT, parser VARCHAR,
    derivation VARCHAR, built_at TIMESTAMP, runs_seen INTEGER, skips VARCHAR, counts VARCHAR)"""
DERIVED_COLUMNS = ("build_key", "rating")
DERIVED_VIEWS = ("act3_boss_runs", "deck_jobs_at_fight", "card_last_change")
DERIVED_TABLES = ("meta",)
INPUT_TABLES = ("cards", "builds", "steam_builds", "changes", "card_jobs", "relic_jobs", "card_defs", "relic_defs", "potion_defs")  # rebuilt when their input files change
# Not file-derived and not rebuilt from nothing: kept across incremental builds, topped up from the telemetry file.
KEPT_TEL = tuple(f"tel_{t}" for t in TEL_TABLES if t != "card_play_rate")  # all rebuilt from logs or kept
SHRINK_EXEMPT = ("meta", "tel_card_play_rate")  # rebuilt from other tables each build


def plan_files(data, files, db, full):
    """-> (mode, reason, con or None, existing {path: (size, mtime_ns, parser)}). Opens the DB when incremental."""
    import duckdb
    if full:
        return "full", "--full", None, {}
    if not db.exists():
        return "full", "no database yet", None, {}
    con = duckdb.connect(str(db))
    try:
        tables = {r[0] for r in con.execute("SELECT table_name FROM information_schema.tables").fetchall()}
        if not ({"files", "run_files"} <= tables and set(SCHEMA) <= tables):
            raise ValueError("the file has no files / run_files bookkeeping (built by an older run_db)")
        keys = {r[0] for r in con.execute("SELECT DISTINCT derivation FROM files").fetchall()}
        if not keys:  # a failed first build leaves empty tables of the SCHEMA it had, with no key to compare
            raise ValueError("no data file was ever recorded (an earlier build did not finish)")
        if keys - {derivation_key()}:
            raise ValueError(f"schema or tool version changed (was {sorted(keys)}, now {derivation_key()})")
        existing = {r[0]: tuple(r[1:]) for r in con.execute("SELECT path, size, mtime_ns, parser FROM files").fetchall()}
        return "incremental", None, con, existing
    except Exception as exc:
        con.close()
        return "full", f"{type(exc).__name__}: {exc}", None, {}


def check_counts(con):
    """Guard: each table's rows must equal the sum of the per-file counts in `files`. Raises on a mismatch."""
    want = collections.Counter()
    for (c,) in con.execute("SELECT counts FROM files").fetchall():
        want.update(json.loads(c))
    bad = []
    for k in list(SCHEMA) + ["run_files"]:
        have = con.execute(f"SELECT count(*) FROM {k}").fetchone()[0]
        if have != want.get(k, 0):
            bad.append(f"{k}: table has {have}, files say {want.get(k, 0)}")
    if bad:
        raise RuntimeError("run_db: incremental guard failed, rebuild with --full. " + "; ".join(bad))


def check_ancient_screens(con):
    """Guard: every ancient screen shows its offers with exactly one chosen, every offer has a relic id.
    The one exception: a screen with none chosen that is the run's last timeline node, because the run ended
    (abandoned or quit) while the player was still on it; that is normal use, stored with every row unchosen
    and counted. Any other screen with 0 or 2+ chosen raises RuntimeError naming the run ids (and floors).
    Returns the numbers for meta: (screens read from ancient_choice, screens from the relicsOffered fallback,
    runs past floor 0 with no screen at floor 0, unchosen screens the run ended on). The third is reported, not
    enforced: runs that predate the Neow screen's save, or whose first node is not an ancient, are a known kind
    of gap (see AGENTS.md run DB section)."""
    last = """(SELECT max(floor) FROM timeline t WHERE t.run_id = a.run_id)"""
    screens = con.execute(f"""SELECT run_id, floor, count(*) FILTER (WHERE chosen) AS chosen,
        count(*) FILTER (WHERE relic = '') AS blank, floor = any_value({last}) AS ended_here
        FROM ancient_choices a GROUP BY run_id, floor ORDER BY run_id, floor""").fetchall()
    bad = [x for x in screens if x[3] > 0 or not (x[2] == 1 or (x[2] == 0 and x[4]))]
    unchosen_last = sum(1 for x in screens if x[2] == 0 and x[4] and x[3] == 0)
    if bad:
        shown = "; ".join(f"{rid} floor {fl}: {c} chosen, {b} unreadable" for rid, fl, c, b, _ in bad[:50])
        raise RuntimeError(f"run_db: ancient screen guard failed for {len(bad)} screen(s) in {len({b[0] for b in bad})} run(s) "
                           f"(run ids: {', '.join(sorted({b[0] for b in bad})[:50])}): {shown}")
    by = dict(con.execute("""SELECT source_field, count(*) FROM (SELECT DISTINCT run_id, floor, source_field FROM ancient_choices)
        GROUP BY 1""").fetchall())
    missing = con.execute("""SELECT count(*) FROM runs r WHERE coalesce(r.floors, 0) > 1 AND NOT EXISTS (
        SELECT 1 FROM ancient_choices a WHERE a.run_id = r.run_id AND a.floor = 0)""").fetchone()[0]
    return by.get("ancient_choice", 0), by.get("relic_choices", 0), missing, unchosen_last


def table_names(con):
    """The base tables of the main schema."""
    return {r[0] for r in con.execute(
        "SELECT table_name FROM information_schema.tables WHERE table_schema = 'main' AND table_type = 'BASE TABLE'"
    ).fetchall()}


def table_counts(con):
    """{table: rows} for every base table of the main schema."""
    return {n: con.execute(f"SELECT count(*) FROM {n}").fetchone()[0] for n in table_names(con)}


def check_not_smaller(before, after, explained):
    """Guard: a build that ends with fewer tables, or a table with fewer rows than the last build, fails.
    `explained` names tables allowed to shrink (file-derived ones, when a file was removed or changed).
    Run with --full to accept a loss on purpose."""
    bad = [f"table {t} is gone" for t in sorted(before) if t not in after]
    bad += [f"table {t} has {after[t]} rows, was {n}" for t, n in sorted(before.items())
            if t in after and after[t] < n and t not in explained and t not in SHRINK_EXEMPT]
    if bad:
        raise RuntimeError("run_db: the build would lose data, nothing was written (--full accepts it): " + "; ".join(bad))


def load_telemetry(con, tel, data, have):
    """tel_* tables: topped up from the telemetry file, kept from the last build when it is missing.

    The file is a DuckDB with runs / fights / turns / plays / draws / deck_at_fight tables keyed by run_key,
    by default local_data/telemetry/telemetry.duckdb (write one from a good build with --save-telemetry).
    A run_key already in tel_runs is left alone unless its n_fights / n_turns differ from the file's, in
    which case its rows are replaced everywhere; new keys are added; keys gone from the file are kept.
    Returns (note, link)."""
    if tel and tel.exists():
        con.execute(f"ATTACH '{tel.as_posix()}' AS tel (READ_ONLY)")
        try:
            if not set(KEPT_TEL) <= have:
                for t in KEPT_TEL:
                    con.execute(f"DROP TABLE IF EXISTS {t}")
                    con.execute(f"CREATE TABLE {t} AS SELECT * FROM tel.{t[4:]}")
                added = con.execute("SELECT count(*) FROM tel_runs").fetchone()[0]
                note = f"{tel}: loaded {added} runs"
            else:
                con.execute("""CREATE TEMP TABLE _stale AS SELECT s.run_key FROM tel.runs s
                    LEFT JOIN tel_runs d USING (run_key)
                    WHERE d.run_key IS NULL OR d.n_fights IS DISTINCT FROM s.n_fights OR d.n_turns IS DISTINCT FROM s.n_turns""")
                n = con.execute("SELECT count(*) FROM _stale").fetchone()[0]
                for t in KEPT_TEL:
                    con.execute(f"DELETE FROM {t} WHERE run_key IN (SELECT run_key FROM _stale)")
                    con.execute(f"INSERT INTO {t} BY NAME SELECT * FROM tel.{t[4:]} WHERE run_key IN (SELECT run_key FROM _stale)")
                con.execute("DROP TABLE _stale")
                note = f"{tel}: {n} runs new or changed"
        finally:
            con.execute("DETACH tel")
    elif set(KEPT_TEL) <= have:
        note = f"telemetry file {tel} not found: kept the tel_* tables of the previous build"
        print("WARNING:", note, file=sys.stderr)
    else:
        note = f"telemetry skipped: {tel} not found" if tel else "telemetry skipped"
        print("WARNING:", note, file=sys.stderr)
        return note, None
    if not prepare_telemetry(con):
        note += "; " + TEL_ABANDONED_MISSING
        print("WARNING:", TEL_ABANDONED_MISSING, file=sys.stderr)
    return note, None


# ---------------------------------------------------------------- telemetry logs
# The mod's raw event logs (prod's telemetry/ prefix, synced to local_data/telemetry/<steam id>/<start ts>.json.gz
# with `aws s3 sync s3://slay-my-stats-data/telemetry/ local_data/telemetry/`, which only copies what changed)
# are turned into tel_runs / tel_fights / tel_turns rows by tools/power_curve/derive_telemetry.py, the same code
# the site's ingest reads logs with. Raw-log rows carry what derive() gives; columns it cannot give are NULL (see
# the module docstring), never guessed. A log whose run_key is already in tel_runs without a tel_files
# row belongs to the earlier telemetry file (the snapshot) and is left alone, so the two sources never mix on one run.
# bump when tel_log_rows maps differently: every raw-log run is then rebuilt (6: solo fights as they ended, undone turns out)
TEL_LOG_VERSION = 6
TEL_FILES_DDL = """CREATE TABLE tel_files (path VARCHAR PRIMARY KEY, size BIGINT, mtime_ns BIGINT, run_key VARCHAR,
    derivation VARCHAR, built_at TIMESTAMP)"""


# The tel_* tables as the telemetry builder left them (read from the 2026-12-06 build), plus the attempt /
# abandoned columns fights have had since restarts were marked. Used when a build starts with no snapshot.
TEL_DDL = {
    "runs": """run_key VARCHAR, player VARCHAR, ts BIGINT, log_version INTEGER, truncated BOOLEAN, matched BOOLEAN,
        match_method VARCHAR, match_note VARCHAR, character VARCHAR, char_log VARCHAR, ascension INTEGER, tier VARCHAR,
        win BOOLEAN, solo_multi VARCHAR, build VARCHAR, n_fights INTEGER, n_turns INTEGER, n_check_problems INTEGER,
        p_turn_rounds INTEGER, p_hp INTEGER, p_pool INTEGER, p_played_unseen INTEGER, clean_turns BOOLEAN""",
    "fights": """run_key VARCHAR, fight_idx INTEGER, floor INTEGER, act INTEGER, room_type VARCHAR, encounter VARCHAR,
        enemy_count INTEGER, is_elite BOOLEAN, is_boss BOOLEAN, fight_kind VARCHAR, hp_start INTEGER, hp_end INTEGER,
        hp_lost INTEGER, hp_gained INTEGER, damage_taken INTEGER, blocked INTEGER, dmg INTEGER, block_gained INTEGER,
        won BOOLEAN, closed BOOLEAN, turn_count INTEGER, deck_size_log INTEGER, deck_size_record INTEGER, aligned BOOLEAN,
        attempt INTEGER DEFAULT 1, abandoned BOOLEAN DEFAULT false""",
    "turns": """run_key VARCHAR, fight_idx INTEGER, turn_idx INTEGER, turn_n INTEGER, energy_start INTEGER, energy_end INTEGER,
        energy_spent INTEGER, energy_gained INTEGER, dmg INTEGER, dmg_other INTEGER, taken INTEGER, blocked INTEGER,
        block_gained INTEGER, hand_open INTEGER, hand_end INTEGER, drawn INTEGER, opening_draws INTEGER, played INTEGER,
        exhausted INTEGER, discarded INTEGER, generated INTEGER, intent INTEGER, alive INTEGER, dmg_attributed INTEGER,
        dmg_unattributed INTEGER, block_attributed INTEGER, block_unattributed INTEGER""",
    "plays": """run_key VARCHAR, fight_idx INTEGER, turn_idx INTEGER, play_order INTEGER, card VARCHAR, upgrade INTEGER,
        energy_paid INTEGER, source VARCHAR, auto BOOLEAN, dmg INTEGER, block INTEGER, ovk INTEGER, dmg_blocked INTEGER,
        attrib VARCHAR""",
    "draws": """run_key VARCHAR, fight_idx INTEGER, turn_idx INTEGER, draw_order INTEGER, card VARCHAR, opening BOOLEAN,
        generated BOOLEAN, fate VARCHAR, played BOOLEAN, played_in_fight BOOLEAN""",
    "deck_at_fight": "run_key VARCHAR, fight_idx INTEGER, card VARCHAR, upgrade INTEGER, copies INTEGER",
}


def ensure_tel_tables(con):
    for t, ddl in TEL_DDL.items():
        con.execute(f"CREATE TABLE IF NOT EXISTS tel_{t} ({ddl})")


_INTENT = {}  # per process: {tier: table}, filled once by intent_tables()


def intent_tables():
    """{tier: the enemy move table} the log reading needs for tel_turns.intent, one per telemetry_report.TIERS,
    built once per process with the SAME builder telemetry_report uses."""
    if not _INTENT:
        sys.path.insert(0, str(Path(__file__).resolve().parent / "power_curve"))
        import telemetry_report as tr
        _INTENT.update({tier: tr.move_table(tier) for tier in tr.TIERS})
    return _INTENT


def intent_tier(mode, ascension):
    """telemetry_report.run_tier: None when the ascension is not known (never guessed as base)."""
    intent_tables()  # puts power_curve on the path
    import telemetry_report as tr
    return tr.run_tier(mode, ascension)


def tel_derivation():
    """The part of tel_files.derivation all logs share: TEL_LOG_VERSION and the move tables' content (a corrected
    power_data.json). load_telemetry_logs adds each log's tier; a log is rebuilt when either changes."""
    tables = intent_tables()
    content = repr([sorted(tables[tier].items(), key=repr) for tier in tables])
    return f"{TEL_LOG_VERSION}-{hashlib.sha256(content.encode('utf-8')).hexdigest()[:12]}"


class CountingMoves:
    """A move table that tallies what derive() asks of it: 'known' (a move with damage), 'known_zero' (a move
    in the table that deals none), 'unknown' (a move the table has no entry for), 'no_move' (the creature
    named none). One lookup is a chain of up to three get() calls (encounter+HP, encounter, plain id); the
    plain-id call ends the chain, a hit on a longer key ends it early."""

    def __init__(self, table):
        self.table, self.counts = table, collections.Counter()

    def __bool__(self):
        return True

    def get(self, key, default=None):
        hit = self.table.get(key)
        if isinstance(key, tuple):
            if hit is not None:
                self.counts["known" if hit[0] else "known_zero"] += 1
            return default if hit is None else hit
        if hit is None:
            self.counts["unknown" if key else "no_move"] += 1
            return default
        self.counts["known" if hit[0] else "known_zero"] += 1
        return hit


def tel_log_rows(arg):
    """(run_key, rows by table) for one raw log, or (run_key, None) when it is not an event log (the older mod's
    summary format) or cannot be derived. `arg` is the path, or (path, intent tier) with the tier from
    intent_tier(); rows["lookups"] carries the move-table tally. Top level so the worker pool can use it.

    A third and fourth item are the matched run's timeline and logHealth. Solo fights are read as they ended
    (measured.final_log: turns a player took back are left out, so studies count what stood). A fight it cannot
    settle, or one logHealth lists as incomplete (a missing event can look like an undo), is not left out: it
    stays in tel_* as logged, undone turns included."""
    path, tier, timeline, log_health = (*arg, None, None)[:4] if isinstance(arg, tuple) else (arg, None, None, None)
    sys.path.insert(0, str(Path(__file__).resolve().parent / "power_curve"))
    import derive_telemetry as dt
    sys.path.append(str(Path(__file__).resolve().parent.parent / "infra" / "lambda" / "ingest"))
    import measured
    path = Path(path)
    key = f"{pseudonym(path.parent.name)}-{path.name.split('.')[0]}"
    try:
        log = dt.load(path)
        if "log" not in log:
            return key, None
        moves = CountingMoves(intent_tables()[tier]) if tier else {}  # no tier: {} on purpose, intent stays 0, counted by the caller
        events = sorted((e for e in log["log"] if isinstance(e, dict)), key=lambda e: e.get("q", 0))
        x = dt.derive({**log, "log": measured.final_log(
            events, timeline, measured.incomplete_fights(events, log_health))[0]}, moves)
        problems = len(dt.check(x))
    except Exception as exc:
        return key, {"error": f"{type(exc).__name__}: {exc}"}
    fights, turns, draws, plays = [], [], [], []
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import run_db_tel
    for fi, f in enumerate(x["fights"]):  # fight_idx = position in the log's fight list (the log's own counter has gaps)
        enc = f.get("enc") or ""
        snaps = f.get("snaps") or []
        enemies = [c for c in ((snaps[0].get("creatures") or []) if snaps else []) if not c.get("you") and c.get("c") not in dt.PETS]
        fights.append((key, fi, None, None, None, enc, len(enemies) if snaps else None, enc.endswith("_ELITE"), enc.endswith("_BOSS"),
                       "elite" if enc.endswith("_ELITE") else "boss" if enc.endswith("_BOSS") else "normal",
                       f["hp0"], f["hp1"], f["hp_in"], f["hp_out"], f["taken"], f["blocked"], f["dmg"], f["bgn"],
                       f["won"], bool(f.get("closed")), f["turns_n"], f["deck0"], None, None, f.get("attempt", 1),
                       bool(f.get("abandoned"))))
        d_rows, p_rows = run_db_tel.card_flow(key, fi, f["turns"])
        draws += d_rows
        plays += p_rows
        got = collections.defaultdict(lambda: [0, 0])  # turn_idx -> damage, block the plays account for
        for pr in p_rows:
            got[pr[2]][0] += pr[9]
            got[pr[2]][1] += pr[10]
        for ti, t in enumerate(f["turns"]):
            n = lambda k: len(t.get(k) or [])
            hand_end = None if t.get("hand_at_end") is None else len(t["hand_at_end"])
            att = got[ti + 1]
            turns.append((key, fi, ti + 1, t["n"], t["e0"], t["e1"], t["spent"], t["gained"], t["dmg"], t["dmg_other"],
                          t["taken"], t["blocked"], t["bgn"], n("hand_at_open"), hand_end, n("hand") + n("drawn"),
                          n("hand"), n("played"), n("exhausted"), n("discarded"), n("generated"), t["intent"], t["alive"],
                          att[0], t["dmg"] + t["dmg_other"] - att[0], att[1], t["bgn"] - att[1]))
    run = (key, pseudonym(path.parent.name), int(path.name.split(".")[0]), x["v"], bool(x["truncated"]), None, None, None,
           None, None, None, None, None, None, None, len(x["fights"]), sum(f["turns_n"] for f in x["fights"]), problems,
           None, None, None, None, None)
    return key, {"runs": [run], "fights": fights, "turns": turns, "draws": draws, "plays": plays,
                 "tier": tier, "lookups": dict(moves.counts) if tier else {}}


def load_telemetry_logs(con, folder, data, scratch, rematch_all=False):
    """Adds the raw logs under `folder` to tel_runs / fights / turns / plays / draws / deck_at_fight, incrementally
    (tel_files keeps size and mtime like `files`). Returns (note, logs loaded, match counts)."""
    folder = Path(folder) if folder and str(folder).lower() != "none" else None
    if not folder or not folder.is_dir():
        note = f"telemetry logs skipped: {folder} not found"
        print("WARNING:", note, file=sys.stderr)
        return note, 0, None
    con.execute(TEL_FILES_DDL.replace("CREATE TABLE", "CREATE TABLE IF NOT EXISTS"))
    stored = con.execute("SELECT path, size, mtime_ns, derivation, run_key FROM tel_files").fetchall()
    mine = {r[0]: tuple(r[1:4]) for r in stored}
    key_of = {r[0]: r[4] for r in stored}
    have = {r[0] for r in con.execute("SELECT run_key FROM tel_runs").fetchall()}
    own = {r[0] for r in con.execute("SELECT run_key FROM tel_files").fetchall()}
    want, todo, stale, snapshot = {}, [], [], 0
    logs = [f for f in sorted(folder.glob("*/*.json.gz")) if f.parent.name.isdigit() and f.name.split(".")[0].isdigit()]
    faced = log_ascensions(con, data, logs)  # every log's tier is part of what its stored rows were made with
    tiers = {f: intent_tier(*faced[f][:2]) for f in logs}
    shared = tel_derivation() if logs else None  # it needs the move tables
    for f in logs:
        rel = f.relative_to(folder).as_posix()
        st = f.stat()
        unsure = (faced[f][3] or {}).get("incompleteFights")  # a record that gains or loses one is read again
        want[rel] = (st.st_size, st.st_mtime_ns, f"{shared}-{tiers[f]}" + (f"-{unsure}" if unsure else ""))
        key = f"{pseudonym(f.parent.name)}-{f.name.split('.')[0]}"
        if rel in mine and mine[rel] == want[rel]:
            continue
        if key in have and key not in own:
            snapshot += 1  # a run the telemetry file (--telemetry) supplied: its rows stay
            continue
        todo.append(f)
        if rel in mine:
            stale.append(rel)
    gone = [r for r in mine if r not in want]  # logs removed from disk keep their rows (like tel_* always do)
    if stale:  # one statement a table: a changed move table makes every log stale
        keys = [key_of[rel] for rel in stale]
        for t in KEPT_TEL:
            con.execute(f"DELETE FROM {t} WHERE run_key IN (SELECT unnest(?))", [keys])
        con.execute("DELETE FROM tel_files WHERE path IN (SELECT unnest(?))", [stale])
    loaded, bad, summaries = [], [], 0
    coverage = collections.defaultdict(collections.Counter)  # tier -> lookups; None = ascension unknown
    runs_in = collections.Counter()
    sinks = {t: Sink(scratch, f"tel_{t}") for t in TEL_TABLES if t != "card_play_rate"}
    try:
        if todo:
            with worker_pool() as pool:
                for f, (key, rows) in zip(todo, pool.imap(tel_log_rows, [(str(f), tiers[f], *faced[f][2:]) for f in todo], chunksize=4)):
                    if rows is None:
                        summaries += 1
                        continue
                    if "error" in rows:
                        bad.append(f"{f.parent.name[:4]}../{f.name}: {rows['error']}")
                        continue
                    for t, sink in sinks.items():
                        sink.add(rows.get(t, []))
                    coverage[rows["tier"]].update(rows["lookups"])
                    runs_in[rows["tier"]] += 1
                    if rows["tier"] is None:
                        coverage[None]["turns"] += len(rows["turns"])
                    loaded.append((f, key))
    finally:
        for sink in sinks.values():
            sink.close()
    if loaded:
        for t in sinks:
            tab = f"tel_{t}"
            names = [r[0] for r in con.execute(f"DESCRIBE {tab}").fetchall()]
            width = {"runs": 23, "fights": 26, "turns": 27, "plays": 14, "draws": 10, "deck_at_fight": 5}[t]
            con.execute(f"COPY {tab} ({', '.join(names[:width])}) FROM '{(Path(scratch) / (tab + '.csv')).as_posix()}' "
                        f"(FORMAT csv, DELIMITER ',', QUOTE '\"', ESCAPE '\"', NULL '\\N', HEADER false, AUTO_DETECT false)")
        now = datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)
        insert_rows(con, "tel_files",
                    [[rel, *want[rel][:2], key, want[rel][2], now]
                     for rel, key in ((f.relative_to(folder).as_posix(), key) for f, key in loaded)])
    if loaded:
        check_intent(con, coverage, runs_in)
    keys = [r[0] for r in con.execute("SELECT run_key FROM tel_files").fetchall()] if rematch_all else [k for _, k in loaded]
    counts = match_log_runs(con, keys, data, scratch) if (loaded or rematch_all) else None
    note = (f"{folder}: {len(loaded)} logs loaded, {len(want) - len(todo) - snapshot} unchanged, {snapshot} from the "
            f"telemetry file, {summaries} old-format summaries skipped, {len(gone)} gone from disk (rows kept)")
    if bad:
        note += f"; {len(bad)} could not be derived: " + "; ".join(bad[:5])
        print("WARNING: telemetry logs that could not be derived:", "; ".join(bad[:5]), file=sys.stderr)
    return note, len(loaded), counts


def log_ascensions(con, data, files):
    """{log path: (mode, ascension, timeline, logHealth) of the matched run, all None when the log matches no
    run}, by the rule log_matches uses. logHealth comes from the run record (the stored log holds none), and only
    one that lists incomplete fights is read."""
    slug_of, by_ts = _log_slugs(data), _runs_by_ts(con)
    faced = {rid: (mode, asc) for rid, mode, asc in con.execute("SELECT run_id, mode, ascension FROM runs").fetchall()}
    matched = {f: _match_log(pseudonym(f.parent.name), int(f.name.split(".")[0]), by_ts, slug_of)[1] for f in files}
    timelines = collections.defaultdict(list)
    for rid, act, floor, kind, enc, turns in con.execute(
            "SELECT run_id, act, floor, type, encounter, turns FROM timeline "
            "WHERE run_id IN (SELECT unnest(?)) ORDER BY run_id, idx",
            [sorted({r for r in matched.values() if r is not None})]).fetchall():
        timelines[rid].append({"act": act, "floor": floor, "type": kind, "enc": enc, "turns": turns})
    health = _incomplete_health(data, set(matched.values()) - {None})
    return {f: (*faced[rid], timelines[rid], health.get(rid)) if rid in faced else (None,) * 4
            for f, rid in matched.items()}


def _incomplete_health(data, run_ids):
    """{run_id: logHealth} for those of `run_ids` whose record lists incomplete fights."""
    health = {}
    for profile in {rid.rsplit("-", 1)[0] for rid in run_ids}:
        for path in Path(data).glob(f"users/{profile}/20[0-9][0-9]-[0-9][0-9].json.gz"):
            try:
                raw = gzip.decompress(path.read_bytes())
                if b'"incompleteFights"' not in raw:  # most months: not worth parsing
                    continue
                runs = json.loads(raw)["runs"]
            except (OSError, EOFError, ValueError, KeyError):
                continue  # an unreadable month has no runs in this build either
            for r in runs:
                rid = f"{profile}-{r.get('ts')}"
                if rid in run_ids and (r.get("logHealth") or {}).get("incompleteFights"):
                    health[rid] = r["logHealth"]
    return health


MIN_KNOWN_COVERAGE = 0.5  # of the moves enemies showed, the share the move table must know (known + known zero-damage)
MIN_TURNS_FOR_COVERAGE = 100


def check_intent(con, coverage, runs_in):
    """Prints the move-table coverage per ascension tier and fails the build loudly when intent was not derived:
    every intent of the raw-log runs 0, or fewer than half the moves known in a tier with over 100 lookups.
    A run's damage from sources that are not moves (Poison, Doom, ...) is not a failure of any single run."""
    problems = []
    tiers = list(intent_tables())
    for tier in tiers:
        c = coverage[tier]
        known, zero, unknown = c["known"], c["known_zero"], c["unknown"]
        seen = known + zero + unknown
        share = (known + zero) / seen if seen else None
        print(f"run_db: intent move lookups, tier {tier}: {runs_in[tier]} logs, {seen} enemy turns looked up; "
              f"known with damage {known}, known zero-damage {zero}, unknown {unknown}, no move named {c['no_move']}"
              + (f"; coverage {share:.1%}" if share is not None else ""))
        if seen > MIN_TURNS_FOR_COVERAGE and share < MIN_KNOWN_COVERAGE:
            problems.append(f"tier {tier}: only {share:.1%} of {seen} enemy moves are in the move table (need {MIN_KNOWN_COVERAGE:.0%})")
    if runs_in[None]:
        print(f"run_db: intent not derived for {runs_in[None]} logs ({coverage[None]['turns']} turns): the log matches no run, so its ascension is unknown")
    if any(runs_in[t] for t in tiers):
        turns = con.execute("SELECT count(*) FROM tel_turns WHERE run_key IN (SELECT run_key FROM tel_files)").fetchone()[0]
        nonzero = con.execute("SELECT count(*) FROM tel_turns WHERE intent > 0 AND run_key IN (SELECT run_key FROM tel_files)").fetchone()[0]
        if turns and not nonzero:
            problems.append(f"every tel_turns.intent of the raw-log runs is 0 ({turns} turns): the move tables did not reach derive()")
    if problems:
        raise SystemExit("run_db: telemetry intent is broken: " + "; ".join(problems))


def log_matches(con, data):
    """{run_key: (method, run_id or None, note)} for every tel_runs row that came from a raw log, with the counts.

    By the player's Steam id when the id is known (ids/ gives the profile): the run of that profile that
    started at the log's time. Otherwise by the start time alone: exactly one solo run then ('ts_unique').
    Nothing is dropped: a log with no run at its time is 'unmatched' (or 'mp_unmatched' when only a
    multiplayer run started then), one with several candidates is 'ambiguous'; all stay in tel_runs and are
    counted in meta."""
    slug_of, by_ts = _log_slugs(data), _runs_by_ts(con)
    out = {}
    for key, player, ts in con.execute(
            "SELECT run_key, player, ts FROM tel_runs WHERE run_key IN (SELECT run_key FROM tel_files)").fetchall():
        out[key] = _match_log(player, ts, by_ts, slug_of)
    return out


def _log_slugs(data):
    """{player pseudonym: profile slug} from ids/."""
    slug_of = {}
    ids = Path(data) / "ids"
    for f in ids.glob("*.json.gz") if ids.is_dir() else []:
        if f.name.startswith("_"):
            continue
        try:
            with gzip.open(f, "rt", encoding="utf-8") as fh:
                slug = json.load(fh).get("slug")
        except (OSError, ValueError):
            continue
        if slug:
            slug_of[pseudonym(f.name[:-len(".json.gz")])] = slug
    return slug_of


def _runs_by_ts(con):
    by_ts = collections.defaultdict(list)
    for rid, profile, ts, mp in con.execute("SELECT run_id, profile, ts, multiplayer FROM runs").fetchall():
        by_ts[ts].append((rid, profile, bool(mp)))
    return by_ts


def _match_log(player, ts, by_ts, slug_of):
    """(method, run_id or None, note) for one log: the rule log_matches documents."""
    cands = by_ts.get(ts, [])
    solo = [c for c in cands if not c[2]]
    if player in slug_of:
        # every player uploads their own record of a multiplayer run, so the log belongs to the run of the
        # player's own profile at that time (their seat), solo or multiplayer
        hit = [c for c in cands if c[1] == slug_of[player]]
        if len(hit) == 1:
            return ("steam_id", hit[0][0], None)
    if len(solo) == 1:
        return ("ts_unique", solo[0][0], None)
    if len(solo) > 1:
        return ("ambiguous", None, f"{len(solo)} solo runs started at this time")
    if cands:
        return ("mp_unmatched", None, "only other players' multiplayer records exist at this time "
                                      "(the player's own profile has no run then)")
    return ("unmatched", None, "no run started at this time")


def match_log_runs(con, keys, data, scratch):
    """Fills the match, character and run-derived columns of the raw-log tel_runs rows named in `keys` and aligns
    their fights to the run's timeline; returns {method: count} over every raw-log run."""
    matches = log_matches(con, data)
    want = set(keys)
    for key in want:
        con.execute("DELETE FROM tel_deck_at_fight WHERE run_key = ?", [key])  # realigned below
    runs = {rid: (char, asc, tier, won, build, mp) for rid, char, asc, tier, won, build, mp in con.execute(
        "SELECT run_id, character, ascension, tier, won, build, multiplayer FROM runs").fetchall()}
    for key in want:
        method, rid, note = matches[key]
        if rid is not None:
            char, asc, tier, won, build, mp = runs[rid]
            con.execute("""UPDATE tel_runs SET matched = true, match_method = ?, character = ?, char_log = ?, ascension = ?,
                tier = ?, win = ?, solo_multi = ?, build = ? WHERE run_key = ?""",
                        [method, char, char, asc, tier, won, "multi" if mp else "solo", build, key])
        else:
            con.execute("UPDATE tel_runs SET matched = false, match_method = ?, match_note = ?, solo_multi = ? WHERE run_key = ?",
                        [method, note, None, key])
    align_tel(con, {k: matches[k][1] for k in want if matches[k][1]}, scratch)
    return dict(collections.Counter(m for m, _, _ in matches.values()))


def align_tel(con, run_of, scratch):
    """For raw-log runs matched to a run: aligns each fight to the run's timeline (derive_telemetry.align_fights)
    and fills tel_fights floor / act / room_type / aligned / deck_size_record, and tel_deck_at_fight with the run's
    deck going into that floor (cards added by then and not yet lost; upgrade is the card's level in the final
    deck, NULL for a card lost before the end, since the record keeps no level over time). Fights that align to
    no combat get aligned = false and no floor."""
    if not run_of:
        return
    sys.path.insert(0, str(Path(__file__).resolve().parent / "power_curve"))
    import derive_telemetry as dt
    deck_rows, fight_rows = [], []
    for key, rid in run_of.items():
        nodes = [{"act": a, "floor": f, "type": t, "enc": e, "fight": fi, "turns": tu} for a, f, t, e, fi, tu in con.execute(
            "SELECT act, floor, type, encounter, fight, turns FROM timeline WHERE run_id = ? ORDER BY idx", [rid]).fetchall()]
        fights = [{"i": i, "enc": e, "closed": bool(c), "turns": [0] * (n or 0), "rounds": n} for i, e, c, n in con.execute(
            "SELECT fight_idx, encounter, closed, turn_count FROM tel_fights WHERE run_key = ? ORDER BY fight_idx",
            [key]).fetchall()]
        final = con.execute("SELECT card, upgrade, added_floor FROM final_deck WHERE run_id = ?", [rid]).fetchall()
        lost = con.execute("SELECT card, added_floor, lost_floor FROM cards_lost WHERE run_id = ?", [rid]).fetchall()
        paired = {f["i"]: n for f, n in dt.align_fights(fights, nodes)}
        for f in fights:
            node = paired.get(f["i"])
            if node is None:
                fight_rows.append((False, None, None, None, None, key, f["i"]))
                continue
            floor = node["floor"]
            deck = collections.Counter()
            for card, up, added in final:
                if added is None or added <= floor:
                    deck[(card, up)] += 1
            for card, added, gone in lost:
                if (added is None or added <= floor) and (gone is None or gone > floor):
                    deck[(card, None)] += 1
            fight_rows.append((True, floor, node["act"], node["type"], sum(deck.values()), key, f["i"]))
            deck_rows += [(key, f["i"], c, u, n) for (c, u), n in sorted(deck.items(), key=lambda kv: (kv[0][0], kv[0][1] or 0))]
    for name, rows in (("_fa", fight_rows), ("_deck", deck_rows)):
        sink = Sink(scratch, name)
        sink.add(rows)
        sink.close()
    con.execute("CREATE TEMP TABLE _fa (aligned BOOLEAN, floor INTEGER, act INTEGER, room_type VARCHAR, "
                "deck_size_record INTEGER, run_key VARCHAR, fight_idx INTEGER)")
    opts = "(FORMAT csv, DELIMITER ',', QUOTE '\"', ESCAPE '\"', NULL '" + NULL + "', HEADER false, AUTO_DETECT false)"
    con.execute(f"COPY _fa FROM '{(Path(scratch) / '_fa.csv').as_posix()}' {opts}")
    con.execute("""UPDATE tel_fights SET aligned = _fa.aligned, floor = _fa.floor, act = _fa.act, room_type = _fa.room_type,
        deck_size_record = _fa.deck_size_record FROM _fa
        WHERE tel_fights.run_key = _fa.run_key AND tel_fights.fight_idx = _fa.fight_idx""")
    con.execute("DROP TABLE _fa")
    con.execute(f"COPY tel_deck_at_fight FROM '{(Path(scratch) / '_deck.csv').as_posix()}' {opts}")


def save_telemetry(db, out):
    """Writes the tel_* tables of a built database to `out`, the stable telemetry file load_telemetry reads."""
    import duckdb
    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    if out.exists():
        raise SystemExit(f"{out} exists; not overwriting it")
    con = duckdb.connect(str(out))
    con.execute(f"ATTACH '{Path(db).as_posix()}' AS src (READ_ONLY)")
    for t in TEL_TABLES:
        con.execute(f"CREATE TABLE {t} AS SELECT * FROM src.tel_{t}")
    con.execute("DETACH src")
    con.close()
    print(f"run_db: telemetry tables written to {out}")


def build(args):
    """Builds or updates the database in one transaction; on any failure, full or incremental, it is rolled back
    and no rows are written."""
    holder = {}
    try:
        return _build(args, holder)
    except BaseException:
        con = holder.get("con")
        if con is not None:
            try:
                con.rollback()
            except Exception:
                pass
            con.close()
        raise


def state_get(con, key):
    r = con.execute("SELECT value FROM build_state WHERE key = ?", [key]).fetchone()
    return r[0] if r else None


def state_set(con, key, value):
    con.execute("DELETE FROM build_state WHERE key = ?", [key])
    con.execute("INSERT INTO build_state VALUES (?, ?)", [key, value])


def stat_fp(*paths):
    """A string that changes when any of these files (or files directly in a folder) is added, removed or edited."""
    out = []
    for p in paths:
        p = Path(p) if p and str(p).lower() != "none" else None
        if p is None:
            out.append("none")
        elif p.is_dir():
            out.append(";".join(f"{f.name}:{f.stat().st_size}:{f.stat().st_mtime_ns}" for f in sorted(p.glob("*.json"))))
        elif p.exists():
            out.append(f"{p.name}:{p.stat().st_size}:{p.stat().st_mtime_ns}")
        else:
            out.append(f"{p.name}:missing")
    return "|".join(out)


class Steps:
    """Seconds per build step, printed at the end and kept in meta as seconds:<step>."""

    def __init__(self):
        self.last = self.t0 = time.time()
        self.rows = []

    def mark(self, name):
        now = time.time()
        self.rows.append((name, now - self.last))
        self.last = now

    def report(self):
        return "; ".join(f"{n} {s:.1f}" for n, s in self.rows if s >= 0.05)


def _build(args, holder):
    import duckdb
    t0 = time.time()
    steps = Steps()
    data = Path(args.data)
    files = sorted(f for f in data.glob("users/*/20[0-9][0-9]-[0-9][0-9].json.gz")
                   if f.parent.name.lower() not in EXCLUDE_PROFILES)
    db = Path(args.db)
    db.parent.mkdir(parents=True, exist_ok=True)
    stat = {}
    for f in files:
        st = f.stat()
        stat[f.relative_to(data).as_posix()] = (f, st.st_size, st.st_mtime_ns)
    mode, reason, con, existing = plan_files(data, files, db, getattr(args, "full", False))
    if mode == "full":
        print(f"run_db: FULL REBUILD ({reason})", file=sys.stderr if reason not in ("--full", "no database yet") else sys.stdout)
        if con is None:
            for p in (db, Path(str(db) + ".wal")):
                if p.exists():
                    p.unlink()
        existing = {}
    added = [k for k in stat if k not in existing]
    changed = [k for k in stat if k in existing and existing[k][:2] != stat[k][1:]]
    removed = [k for k in existing if k not in stat]
    unchanged = len(stat) - len(added) - len(changed)
    to_load = sorted(added + changed)
    steps.mark("plan")
    scratch = db.parent / "_build_tmp"
    shutil.rmtree(scratch, ignore_errors=True)
    scratch.mkdir()
    sinks = {k: Sink(scratch, k) for k in list(SCHEMA) + ["run_files"]}
    loaded = []  # (key, size, mtime_ns, parser, runs seen, skips, counts)
    try:
        with worker_pool() as pool:
            for path, rows, sk, n, parser in pool.imap_unordered(load_file, [str(stat[k][0]) for k in to_load], chunksize=2):
                key = Path(path).relative_to(data).as_posix()
                rows["run_files"] = [(r[0], key) for r in rows["runs"]]
                for k, v in rows.items():
                    sinks[k].add(v)
                loaded.append((key, stat[key][1], stat[key][2], parser, n, dict(sk), {k: len(v) for k, v in rows.items()}))
    finally:
        for s in sinks.values():
            s.close()
    steps.mark("parse files")
    before = table_counts(con) if con is not None else None
    steps.mark("guard snapshot")
    if con is None:
        con = duckdb.connect(str(db))
        for k, ddl in SCHEMA.items():
            con.execute(f"CREATE TABLE {k} ({ddl})")
        con.execute("CREATE TABLE run_files (run_id VARCHAR, src VARCHAR)")
        con.execute(FILES_DDL)
    holder["con"] = con
    full_build = mode == "full"
    con.execute("CREATE TABLE IF NOT EXISTS build_state (key VARCHAR PRIMARY KEY, value VARCHAR)")
    have = table_names(con)
    tel = Path(args.telemetry) if args.telemetry and args.telemetry.lower() != "none" else None
    # One transaction for the whole build, full or incremental: a failed build writes no rows, and DuckDB
    # does not commit every INSERT to disk on its own. build() rolls it back.
    con.begin()
    cols = {k: [r[0] for r in con.execute(f"DESCRIBE {k}").fetchall() if r[0] not in DERIVED_COLUMNS]
            for k in list(SCHEMA) + ["run_files"]}
    # Changed or vanished files: drop every row their runs left behind.
    gone = changed + removed
    if gone:
        ph = ", ".join("?" * len(gone))
        for k in SCHEMA:
            con.execute(f"DELETE FROM {k} WHERE run_id IN (SELECT run_id FROM run_files WHERE src IN ({ph}))", gone)
        for k in ("shop_items", "shop_visits"):
            if k in have:
                con.execute(f"DELETE FROM {k} WHERE run_id IN (SELECT run_id FROM run_files WHERE src IN ({ph}))", gone)
        con.execute(f"DELETE FROM run_files WHERE src IN ({ph})", gone)
        con.execute(f"DELETE FROM files WHERE path IN ({ph})", gone)
    for k in list(SCHEMA) + ["run_files"]:
        if loaded:
            con.execute(f"COPY {k} ({', '.join(cols[k])}) FROM '{(scratch / (k + '.csv')).as_posix()}' (FORMAT csv, "
                        f"DELIMITER ',', QUOTE '\"', ESCAPE '\"', NULL '\\N', HEADER false, AUTO_DETECT false)")
    steps.mark("copy rows")
    now = datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)
    if loaded:
        insert_rows(con, "files",
                    [(key, size, mt, parser, derivation_key(), now, n, json.dumps(sk), json.dumps(counts))
                     for key, size, mt, parser, n, sk, counts in loaded])
    if "build_key" not in {r[0] for r in con.execute("DESCRIBE runs").fetchall()}:
        con.execute("ALTER TABLE runs ADD COLUMN build_key INTEGER")
    if loaded or full_build:
        keys = [(build_key(b), b) for (b,) in con.execute("SELECT DISTINCT build FROM runs").fetchall()]
        keys = [k for k in keys if k[0] is not None]
        if keys:
            con.executemany("UPDATE runs SET build_key = ? WHERE build = ? AND build_key IS DISTINCT FROM ?",
                            [(a, b, a) for a, b in keys])
    # runs of the files loaded now: what the incremental steps below recompute
    new_runs = set()
    if loaded and not full_build:
        ph = ", ".join("?" * len(loaded))
        new_runs = {r[0] for r in con.execute(f"SELECT run_id FROM run_files WHERE src IN ({ph})",
                                              [k for k, *_ in loaded]).fetchall()}
    steps.mark("build_key")
    check_counts(con)
    steps.mark("file guard")
    anc_new, anc_old, anc_missing, anc_unchosen = check_ancient_screens(con)
    steps.mark("ancient guard")
    demand_arg, measured_arg = getattr(args, "demand", None), getattr(args, "measured", None)
    fp = stat_fp(demand_arg, measured_arg, __file__) + "|" + derivation_key()  # __file__: the rating rules
    if not full_build and "rating" in {r[0] for r in con.execute("DESCRIBE runs").fetchall()} \
            and state_get(con, "ratings_inputs") == fp:
        # same baseline: only the runs just loaded need a rating; nothing loaded means nothing to do
        rating_note = rate_runs(con, demand_arg, measured_arg, only=new_runs) if new_runs else state_get(con, "ratings_note")
    else:
        rating_note = rate_runs(con, demand_arg, measured_arg)
    state_set(con, "ratings_inputs", fp)
    state_set(con, "ratings_note", rating_note)
    steps.mark("ratings")
    epoch = con.execute("SELECT coalesce(md5(string_agg(path || ':' || size || ':' || mtime_ns, ',' ORDER BY path)), '') "
                        "FROM files").fetchone()[0]
    runs_changed = full_build or bool(loaded) or bool(removed)
    # ---- reference tables (cards, patch notes, jobs): rebuilt only when their input files change
    notes = getattr(args, "notes", None)
    notes = Path(notes) if notes and notes.lower() != "none" else None
    jobs_arg = getattr(args, "jobs", None)
    job_files = [Path(jobs_arg) / n for n in ("card_jobs.json", "relic_jobs.json")] \
        if jobs_arg and str(jobs_arg).lower() != "none" else []
    game_root = Path(getattr(args, "game_root", None) or GAME_ROOT)
    snap_files = [*gdr.gb.snapshots(game_root).values(), game_root / "tools" / "game_builds_policy.json"]
    dates_file = game_root / "tools" / "game_build_dates.json"
    fp_ref = stat_fp(args.cards, notes, dates_file, *job_files, *snap_files) + f"|fetch={bool(getattr(args, 'fetch_notes', False))}"
    rs = gdr.Resolver(game_root)
    refresh_data_build(con, rs)
    ref_same = (not full_build and not getattr(args, "fetch_notes", False) and state_get(con, "reference_inputs") == fp_ref
                and set(INPUT_TABLES) <= have)
    if ref_same:
        notes_note, jobs_note = state_get(con, "notes_note"), state_get(con, "jobs_note")
        steps.mark("reference tables (unchanged)")
    else:
        for v in DATA_VIEWS:
            con.execute(f"DROP VIEW IF EXISTS {v}")
        for t in INPUT_TABLES:
            con.execute(f"DROP TABLE IF EXISTS {t}")
        load_defs(con, gdr.Resolver(game_root))
        con.execute(f"CREATE TABLE cards ({CARDS_SCHEMA})")
        cards = card_rows(args.cards)
        if not cards:
            raise SystemExit(f"run_db: no cards in {args.cards}")
        insert_rows(con, "cards", cards)
        con.execute("CREATE TABLE builds (build VARCHAR PRIMARY KEY, build_key INTEGER, released DATE, channel VARCHAR, "
                    "title VARCHAR, url VARCHAR, steam_build_id BIGINT, uploaded TIMESTAMP, public_build BOOLEAN)")
        con.execute("CREATE TABLE steam_builds (steam_build_id BIGINT, uploaded TIMESTAMP, version VARCHAR, public BOOLEAN)")
        con.execute("CREATE TABLE changes (build VARCHAR, build_key INTEGER, released DATE, channel VARCHAR, "
                    "verb VARCHAR, kind VARCHAR, name VARCHAR, card VARCHAR, text VARCHAR)")
        notes_note = "patch notes skipped"
        steam_rows = steam_build_rows(dates_file)
        if steam_rows:
            insert_rows(con, "steam_builds", steam_rows)
        b_rows, c_rows = [], []
        if notes and getattr(args, "fetch_notes", False):
            fetch_notes(notes)
        if notes and notes.exists():
            news = json.load(open(notes, encoding="utf-8"))["appnews"]["newsitems"]
            names = collections.Counter(n.lower() for (n,) in con.execute("SELECT name FROM cards").fetchall() if n)
            ids = {n.lower(): c for c, n in con.execute("SELECT card, name FROM cards").fetchall()
                   if n and names[n.lower()] == 1}
            b_rows, c_rows = note_rows(news, ids)
            if c_rows:
                insert_rows(con, "changes", c_rows)
            stamp = datetime.datetime.fromtimestamp(notes.stat().st_mtime, datetime.timezone.utc)
            notes_note = f"{notes} fetched {stamp:%Y-%m-%d}, newest {max((b[0] for b in b_rows), key=build_key, default=None)}"
        merged = merge_builds(b_rows, steam_rows)
        if merged:
            insert_rows(con, "builds", merged)
        if notes and not notes.exists():
            notes_note = f"patch notes skipped: {notes} not found (run with --fetch-notes)"
            print("WARNING:", notes_note, file=sys.stderr)
        con.execute("""CREATE VIEW card_last_change AS
            SELECT card, build, build_key, released, verb, text FROM changes
            WHERE card IS NOT NULL AND coalesce(verb, '') <> 'Fixed'
            QUALIFY row_number() OVER (PARTITION BY card ORDER BY build_key DESC) = 1""")
        jobs_note = load_jobs(con, jobs_arg)
        create_data_views(con)
        state_set(con, "reference_inputs", fp_ref)
        state_set(con, "notes_note", notes_note)
        state_set(con, "jobs_note", jobs_note)
        steps.mark("reference tables")
    # ---- telemetry: the optional telemetry file, then the raw logs, then the match to runs
    ensure_tel_tables(con)
    tel_dirty = False
    snap_fp = stat_fp(tel)
    if tel is not None and (full_build or state_get(con, "tel_snapshot") != snap_fp):
        tel_note, _ = load_telemetry(con, tel, data, have)
        state_set(con, "tel_snapshot", snap_fp)
        state_set(con, "tel_note", tel_note)
        tel_dirty = True
    else:
        tel_note = state_get(con, "tel_note") or "no telemetry file (--telemetry); tel_* come from the raw logs"
    steps.mark("telemetry file")
    tel_logs_note, n_logs, match_counts = "telemetry logs skipped", 0, None
    if getattr(args, "telemetry_logs", None):
        tel_logs_note, n_logs, match_counts = load_telemetry_logs(con, args.telemetry_logs, data, scratch,
                                                                  rematch_all=bool(removed or loaded) and not full_build)
        tel_dirty = tel_dirty or bool(n_logs)
    steps.mark("telemetry logs")
    if tel_dirty or full_build or "tel_card_play_rate" not in table_names(con):
        prepare_telemetry(con)
    steps.mark("play rate")
    tel_epoch = con.execute("SELECT coalesce(md5(string_agg(run_key || coalesce(match_method, '') || coalesce(character, ''), ',' "
                            "ORDER BY run_key)), '') FROM tel_runs").fetchone()[0]
    fp_link = f"{epoch}|{tel_epoch}"
    if full_build or state_get(con, "link_inputs") != fp_link:
        link = link_telemetry(con, data)
        state_set(con, "link_inputs", fp_link)
        state_set(con, "link_note", json.dumps(link))
    else:
        link = json.loads(state_get(con, "link_note") or "null")
        link = tuple(link) if link else None
    if match_counts is not None:
        state_set(con, "tel_matches", json.dumps(match_counts))
    steps.mark("tel link")
    # ---- shop prices: only the runs just loaded, unless an input of the prices changed
    fp_shop = fp_ref + "|" + stat_fp(getattr(args, "shop", None) or DEFAULT_SHOP, getattr(args, "relics", None) or DEFAULT_RELICS,
                                     getattr(args, "potions", None) or DEFAULT_POTIONS)
    shop_ok = not full_build and state_get(con, "shop_inputs") == fp_shop and {"shop_items", "shop_visits"} <= have
    if shop_ok and not new_runs:
        shop_note = state_get(con, "shop_note")
    else:
        shop_note = load_shop(con, args, only=new_runs if shop_ok else None)
        state_set(con, "shop_inputs", fp_shop)
        state_set(con, "shop_note", shop_note)
    steps.mark("shop")
    con.execute("DROP VIEW IF EXISTS act3_boss_runs")
    con.execute(VIEW)
    shutil.rmtree(scratch, ignore_errors=True)
    con.execute("DROP TABLE IF EXISTS meta")
    con.execute("CREATE TABLE meta (key VARCHAR, value VARCHAR)")
    meta = [("built_utc", datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%d %H:%M:%S")),
            ("source_files", str(len(files))), ("runs_seen", "0"), ("telemetry", tel_note), ("telemetry_logs", tel_logs_note), ("telemetry_matches", state_get(con, "tel_matches") or "none"),
            ("telemetry_unmatched", "none" if "tel_files" not in table_names(con) else "; ".join(f"{k} ({m}): {n}" for k, m, n in con.execute("SELECT run_key, match_method, match_note FROM tel_runs WHERE run_key IN (SELECT run_key FROM tel_files) AND NOT coalesce(matched, false) ORDER BY run_key").fetchall()) or "none"), ("ratings", rating_note),
            ("build_mode", mode + (f" ({reason})" if reason else "")),
            ("files", f"unchanged {unchanged}, added {len(added)}, changed {len(changed)}, removed {len(removed)}"),
            ("patch_notes", notes_note), ("jobs", jobs_note), ("shop", shop_note),
            ("excluded_profiles", ",".join(sorted(EXCLUDE_PROFILES)))]
    skips = collections.Counter()
    n_runs = 0
    for sk, n in con.execute("SELECT skips, runs_seen FROM files").fetchall():
        skips.update(json.loads(sk))
        n_runs += n
    meta[2] = ("runs_seen", str(n_runs))
    meta += [(f"skipped:{k}", str(v)) for k, v in sorted(skips.items())] or [("skipped", "0")]
    if link:
        meta.append(("tel_linked", f"{link[0]} of {link[1]} matched; by method {link[2]}"))
    names = [r[0] for r in con.execute(
        "SELECT table_name FROM information_schema.tables WHERE table_schema = 'main' AND table_name <> 'meta' "
        "ORDER BY 1").fetchall()]
    for n in names:
        meta.append((f"rows:{n}", str(con.execute(f"SELECT count(*) FROM {n}").fetchone()[0])))
    meta.append(("ancient_screens", f"from ancient_choice {anc_new}, from relic_choices fallback {anc_old}"))
    meta.append(("ancient_unchosen_last", f"{anc_unchosen} ancient screens with nothing chosen, the run ending on them"))
    meta.append(("ancient_missing_neow", f"{anc_missing} runs past floor 0 with no ancient screen at floor 0"))
    meta.append(("build_seconds", f"{time.time() - t0:.1f}"))
    steps.mark("meta")
    meta.append(("step_seconds", steps.report()))
    insert_rows(con, "meta", meta)
    check_column_health(con)
    if before is not None:
        file_tables = set(SCHEMA) | {"run_files", "files"} if (changed or removed) else set()
        check_not_smaller(before, table_counts(con), file_tables)
    con.commit()
    con.close()
    print(f"run_db: {mode}: files unchanged {unchanged}, added {len(added)}, changed {len(changed)}, "
          f"removed {len(removed)}; {time.time() - t0:.1f} s")
    print("run_db: seconds per step:", steps.report())
    return meta, link


COLUMN_ALLOWLIST = Path(__file__).resolve().parent / "run_db_column_allowlist.json"
MIN_ROWS_FOR_COLUMN_CHECK = 100
_CHECKED_TYPES = ("TINYINT", "SMALLINT", "INTEGER", "BIGINT", "HUGEINT", "UTINYINT", "USMALLINT", "UINTEGER",
                  "UBIGINT", "FLOAT", "DOUBLE", "VARCHAR")


def _scan_columns(con, min_rows):
    """(dead columns, {base table: rows}) from one catalog query, one query counting every table, and one
    aggregate per table with at least `min_rows` rows. `meta` is left out of both."""
    checked = {}
    for t, c, ty in con.execute(
            "SELECT table_name, c.column_name, c.data_type FROM information_schema.tables t "
            "JOIN information_schema.columns c USING (table_catalog, table_schema, table_name) "
            "WHERE table_schema = 'main' AND t.table_type = 'BASE TABLE' AND table_name <> 'meta' "
            "ORDER BY table_name, c.ordinal_position").fetchall():
        cols = checked.setdefault(t, [])
        if ty.upper().split("(")[0] in _CHECKED_TYPES or ty.upper().startswith("DECIMAL"):
            cols.append((c, ty))
    names = list(checked)
    counts = {}
    if names:
        counts = {names[i]: n for i, n in con.execute(
            " UNION ALL ".join(f'SELECT {i}, count(*) FROM "{t}"' for i, t in enumerate(names))).fetchall()}
    dead = []
    for t, cols in checked.items():
        if not cols or counts[t] < min_rows:
            continue
        exprs = ", ".join(
            f'count(*) FILTER (WHERE "{c}" IS NOT NULL AND "{c}" <> ' + ("''" if ty.upper() == "VARCHAR" else "0") + ")"
            for c, ty in cols)
        live = con.execute(f'SELECT {exprs} FROM "{t}"').fetchone()
        dead += [f"{t}.{c}" for (c, _), k in zip(cols, live) if not k]
    return dead, counts


def dead_columns(con, min_rows=MIN_ROWS_FOR_COLUMN_CHECK):
    """['table.column'] for every numeric or text column of a table with at least `min_rows` rows that holds
    only NULL, zero or the empty string. A column like that is almost always a value that never got computed."""
    return _scan_columns(con, min_rows)[0]


def _allow_entry(path, key, value):
    """(reason, until_ingested_after or None) of one allowlist entry: a reason string, or
    {"reason": "...", "until_ingested_after": "YYYY-MM-DD"}."""
    why, until = (value.get("reason"), value.get("until_ingested_after")) if isinstance(value, dict) else (value, None)
    if not isinstance(why, str) or not why.strip():
        raise SystemExit(f"run_db: {path.name}: {key} needs a one-line reason")
    if until is not None:
        try:
            datetime.date.fromisoformat(str(until))
        except ValueError:
            raise SystemExit(f"run_db: {path.name}: {key}: until_ingested_after must be a YYYY-MM-DD date")
    return why, until


def _latest_start(con):
    """The start of the newest run in the DB; None when there is none or `runs.started` cannot be read."""
    try:
        return con.execute("SELECT max(started) FROM runs").fetchone()[0]
    except Exception:
        return None


def _ingested_after(latest, date):
    """True when a run in the DB started after `date` (so it was ingested after it too: a run cannot reach the
    database before it was played). `runs.started` is the only run time the database holds; `latest` is its
    maximum (_latest_start). A day of margin: started more than a day after `date` began."""
    try:
        return latest > datetime.datetime.fromisoformat(str(date)) + datetime.timedelta(days=1)
    except Exception:
        return False


def check_column_health(con, allowlist=None, min_rows=MIN_ROWS_FOR_COLUMN_CHECK):
    """Fails the build loudly when a column of a table with >= `min_rows` rows is 100% zero / NULL / empty and
    is not in the allowlist (tools/run_db_column_allowlist.json: {"table.column": "why it is constant"}).
    A dated entry {"reason": "...", "until_ingested_after": "YYYY-MM-DD"} exempts a column only until a run
    played after that day is in the database: for a column the ingest started filling on that day, which
    older local runs lack until they are re-ingested. From then on an all-blank column fails like any other.
    An allowlisted column that is alive again, or no longer exists, is reported too: the list must stay true."""
    path = Path(allowlist) if allowlist else COLUMN_ALLOWLIST
    raw = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    entries = {k: _allow_entry(path, k, v) for k, v in raw.items()}
    latest = _latest_start(con) if any(until for _, until in entries.values()) else None
    allowed = {k for k, (_, until) in entries.items() if until is None or not _ingested_after(latest, until)}
    dead, counts = _scan_columns(con, min_rows)
    new = [d for d in dead if d not in allowed]
    if new:
        raise SystemExit("run_db: columns that are 100% zero/NULL/empty (a value never computed?); fix the build, or "
                         f"add a reason to {path.name} if constant on purpose: " + ", ".join(new))
    # an entry can also name a view or `meta`, which the scan does not count
    other = {k.split(".")[0] for k in entries} - set(counts)
    if other:
        for (t,) in con.execute("SELECT table_name FROM information_schema.tables WHERE table_schema = 'main'").fetchall():
            if t in other:
                counts[t] = con.execute(f'SELECT count(*) FROM "{t}"').fetchone()[0]
    big = {t for t, n in counts.items() if n >= min_rows}
    stale = [k for k, (_, until) in entries.items() if until is None and k not in dead and k.split(".")[0] in big]
    if stale:
        print(f"run_db: WARNING: {path.name} lists columns that are not constant any more or are gone "
              f"(remove them): {', '.join(stale)}", file=sys.stderr)
    return dead


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--data", default=str(DEFAULT_DATA), help="local_data folder holding users/ and ids/")
    ap.add_argument("--cards", default=str(DEFAULT_CARDS), help="card_data.json")
    ap.add_argument("--telemetry", default="none", help="optional telemetry.duckdb to start tel_* from (the raw logs are the source now), or 'none'")
    ap.add_argument("--notes", default=str(DEFAULT_NOTES), help="Steam news JSON with the patch notes, or 'none'")
    ap.add_argument("--jobs", default=str(DEFAULT_JOBS), help="folder holding card_jobs.json / relic_jobs.json, or 'none'")
    ap.add_argument("--fetch-notes", action="store_true", help="download the patch notes before building")
    ap.add_argument("--demand", default=str(DEFAULT_DEMAND), help="fight_demand.json the site rates runs from, or 'none'")
    ap.add_argument("--measured", default=str(DEFAULT_MEASURED), help="measured_runs.json (Fur Coat evidence), or 'none'")
    ap.add_argument("--telemetry-logs", default=str(DEFAULT_TEL_LOGS), help="folder of raw telemetry logs (synced from S3), or 'none'")
    ap.add_argument("--save-telemetry", metavar="FILE", help="write the tel_* tables of --db to FILE (the stable "
                    "telemetry source) and exit")
    ap.add_argument("--shop", default=str(DEFAULT_SHOP), help="shop_prices.json")
    ap.add_argument("--game-root", dest="game_root", default=str(GAME_ROOT), help="folder holding game_builds/ and tools/game_builds_policy.json (the per-run game data)")
    ap.add_argument("--relics", default=str(DEFAULT_RELICS), help="relic_data.json (not read for prices any more: rarity comes from the build snapshots)")
    ap.add_argument("--potions", default=str(DEFAULT_POTIONS), help="potion_data.json (not read for prices any more: rarity comes from the build snapshots)")
    ap.add_argument("--full", action="store_true", help="drop the database and rebuild every file")
    ap.add_argument("--include-beta", action="store_true",
                    help="no effect: beta builds' runs always count (kept so old command lines still work; see the beta column)")
    ap.add_argument("--db", default=str(DEFAULT_DB), help="output DuckDB (updated in place)")
    args = ap.parse_args(argv)
    if args.save_telemetry:
        save_telemetry(args.db, args.save_telemetry)
        return
    meta, _ = build(args)
    for k, v in meta:
        print(f"{k}: {v}")


if __name__ == "__main__":
    main()
