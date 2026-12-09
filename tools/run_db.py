"""A local DuckDB of every published run record, so questions about winning runs become SQL.

Reads the repo folder's local_data/users/<profile>/<YYYY-MM>.json.gz (`{"runs": [...]}`),
local_data/ids/, card_data.json and, when present, the per-turn telemetry DuckDB, and writes
one file. Analysis only: nothing here ships to the site and nothing in the sources is changed.

Rebuild (drops and recreates the file, so it is idempotent; a couple of minutes):

    infra/.venv/Scripts/python.exe tools/run_db.py
    infra/.venv/Scripts/python.exe tools/run_db.py --db other.duckdb --telemetry none
    infra/.venv/Scripts/python.exe tools/run_db.py --fetch-notes    (download the patch notes first)

Patch notes are the game's public Steam announcements, kept in local_data/patch_notes/steam_news.json.
`--fetch-notes` replaces that file before building; without it the build reads the copy on disk, and
with no copy (or `--notes none`) `builds` and `changes` are empty.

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
                   multiplayer, modded / has_modifiers / has_party, solo_standard,
                   deck_aligned, seed, build, floors, last_act, final_deck_size, killed_by,
                   tel_run_key, ...). solo_standard = mode standard, not multiplayer, no mods,
                   modifiers or party. Our own mod (id SlayMyStats) is still a mod, so modded is
                   true for any mod list, ours included; but it does not rule a run out of
                   solo_standard (owner, 2026-12-01: "the point is our mod doesn't invalidate
                   standard game runs"). own_mod is true when ours was loaded; n_mods / mods cover
                   the other mods, gameplay_mods those of them that say they change gameplay.
                   Only runs our mod sent carry a mod list, so a run without one is not known to
                   be unmodded. killed_by is the record's `end` block (killed_by_encounter, else
                   killed_by_event); a record from before parser v17 has no `end`, so there it is
                   derived: on a lost run whose last timeline entry ends at 0 HP, that entry's
                   encounter. `end` also fills abandoned, end_room_type, end_room_id,
                   killed_by_encounter and killed_by_event (NULL where the save lacks them).
                   deck_aligned = len(finalDeck) == len(deckAdded) (deck rebuilds need it).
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
                   offers). The record has no upgrade level for offers.
  relics           finalRelics + relicsAdded + relicsLost: relic, obtained_floor (+1
                   convention), lost_floor, kept
  relic_choices    relicsOffered: floor, source, encounter, relic, picked, granted
  floor_items      narrow per-floor lists from the timeline: kind (card_skipped, card_bought,
                   card_rewarded, card_upgraded, card_removed, relic_for_sale, relic_bought,
                   relic_rewarded, potion_for_sale, potion_bought, potion_rewarded), item
  events           one row per `events` entry: event, option, outcomes (JSON), text_keys (JSON)
  rest_choices     restChoices: act, choice, n
  badges           badges: badge, rarity
  cards            card_data.json reference: name, pool (character / colour), type, rarity,
                   energy, costs_x, description, damage, block, hit_count, cards_drawn,
                   energy_gain, vars (JSON) and the upgraded energy / damage / block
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
  builds           one row per game version with patch notes: build, build_key, released (date of
                   its first notes), channel ('beta' or 'main'), title, url. runs.build_key is the
                   same sortable number (v0.113.1 -> 113001), so `runs.build_key >= x` means
                   "played on that version or a later one". The main branch runs behind the beta
                   one, so compare versions, never dates: a v0.111.1 run played after v0.113.0
                   came out still has the v0.111 cards.
  changes          one row per patch-note line that names something in bold: build, build_key,
                   released, channel, verb (Buffed, Nerfed, Reworked, Changed, Added, Fixed, ...),
                   kind (card, relic, potion, event, ...), name, card (the id, when the name is a
                   card's), text (the line). A Major Update's notes list again what the betas
                   before it changed. Notes only say what the studio wrote down.
  card_last_change view: for each card, its newest change that is not a Fixed line (card, build,
                   build_key, released, verb, text). Runs older than that build played a
                   different card.
  meta             key / value: build time, rows per table, skipped runs by reason, files
  act3_boss_runs   view: solo_standard runs with one act 3 boss entry (Aeonglass, Doormaker,
                   Queen, Test Subject), a deck that rebuilds, and one fight with that
                   encounter: boss, beat, strict removals before act 3 and in act 3 before it.

Not loaded: partySeats, maps, measured, records, mods / modifiers detail (only the flags and
counts), eventCardsGained (already in card_choices via cardsOffered), per-floor timeline
fields `cardPicked` / `relicPicked` beyond the card / relic id kept in timeline.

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
import gzip
import hashlib
import json
import multiprocessing
import os
import re
import shutil
import sys
import time
import urllib.request
from pathlib import Path

REPO = Path(r"E:\GitHub repos\slay-my-stats")
DEFAULT_DATA = REPO / "local_data"
DEFAULT_CARDS = REPO / "card_data.json"
DEFAULT_TEL = Path(r"E:\GitHub repos\smst-wt-deck-diagnostics\local_data\deck_diagnostics\telemetry.duckdb")
DEFAULT_DB = REPO / "local_data" / "run_db" / "runs.duckdb"
DEFAULT_NOTES = REPO / "local_data" / "patch_notes" / "steam_news.json"
DEFAULT_JOBS = REPO / "local_data" / "sim_learn"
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
               ("potionsRewarded", "potion_rewarded"))

# Our own mod is a mod, but it does not rule a run out of the standard-run population.
OWN_MOD = "SlayMyStats"

SCHEMA = {
    "runs": """run_id VARCHAR PRIMARY KEY, profile VARCHAR, ts BIGINT, started TIMESTAMP, character VARCHAR,
        ascension INTEGER, tier VARCHAR, won BOOLEAN, mode VARCHAR, multiplayer BOOLEAN, modded BOOLEAN,
        n_mods INTEGER, has_modifiers BOOLEAN, has_party BOOLEAN, solo_standard BOOLEAN, deck_aligned BOOLEAN,
        seed VARCHAR, build VARCHAR, floors INTEGER, last_act INTEGER, minutes DOUBLE, gold_gained INTEGER,
        final_deck_size INTEGER, final_relics INTEGER, strikes INTEGER, defends INTEGER, killed_by VARCHAR, own_mod BOOLEAN, mods VARCHAR, gameplay_mods INTEGER,
        tel_run_key VARCHAR, abandoned BOOLEAN, end_room_type VARCHAR, end_room_id VARCHAR,
        killed_by_encounter VARCHAR, killed_by_event VARCHAR""",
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
        picked BOOLEAN, reward_skipped BOOLEAN""",
    "relics": """run_id VARCHAR, relic VARCHAR, obtained_floor INTEGER, lost_floor INTEGER, kept BOOLEAN""",
    "relic_choices": """run_id VARCHAR, floor INTEGER, source VARCHAR, encounter VARCHAR, relic VARCHAR,
        picked BOOLEAN, granted BOOLEAN""",
    "floor_items": "run_id VARCHAR, floor INTEGER, kind VARCHAR, item VARCHAR",
    "events": "run_id VARCHAR, idx INTEGER, event VARCHAR, option VARCHAR, outcomes VARCHAR, text_keys VARCHAR",
    "rest_choices": "run_id VARCHAR, act INTEGER, choice VARCHAR, n INTEGER",
    "badges": "run_id VARCHAR, badge VARCHAR, rarity VARCHAR",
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
    for cid, _added, lost in cards_lost:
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
    solo_std = r.get("mode") == "standard" and not mp and not mods and not modifiers and not party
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
        end.get("killed_by_encounter"), end.get("killed_by_event")))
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
            offers.append((o.get("floor"), o.get("type"), o.get("enc"), card, bool(o.get("picked"))))
    got = {(f, s, e) for f, s, e, _c, p in offers if p}
    for f, s, e, card, p in offers:
        out["card_choices"].append((run_id, f, s, e, card, p, (f, s, e) not in got))
    for card, lst in (r.get("relicsOffered") or {}).items():
        for o in lst:
            out["relic_choices"].append((run_id, o.get("floor"), o.get("type"), o.get("enc"), card,
                                         bool(o.get("picked")), o.get("granted")))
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
            out["rest_choices"].append((run_id, _int(act), choice, n))
    for b in r.get("badges") or []:
        out["badges"].append((run_id, b.get("id"), b.get("rarity")))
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
    FROM deck_at_fight d LEFT JOIN j USING (card) LEFT JOIN cards c USING (card)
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
                con.executemany(f"INSERT INTO {t} VALUES (?, ?, ?, ?, ?)", rows)
            stamp = datetime.datetime.fromtimestamp(f.stat().st_mtime, datetime.timezone.utc)
            found.append(f"{f.name} {stamp:%Y-%m-%d}")
    if not found:
        note = f"jobs skipped: no card_jobs.json / relic_jobs.json in {folder}"
        print("WARNING:", note, file=sys.stderr)
        return note
    return f"{folder}: " + ", ".join(found)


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
            "SELECT run_id, profile, ts, character FROM runs WHERE NOT multiplayer").fetchall():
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
    con.execute("CREATE TEMP TABLE _link(run_id VARCHAR, tel_run_key VARCHAR)")
    con.executemany("INSERT INTO _link VALUES (?, ?)", list(links.items()))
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


def build(args):
    import duckdb
    t0 = time.time()
    data = Path(args.data)
    files = sorted(data.glob("users/*/20[0-9][0-9]-[0-9][0-9].json.gz"))
    db = Path(args.db)
    db.parent.mkdir(parents=True, exist_ok=True)
    for p in (db, Path(str(db) + ".wal")):
        if p.exists():
            p.unlink()
    scratch = db.parent / "_build_tmp"
    shutil.rmtree(scratch, ignore_errors=True)
    scratch.mkdir()
    sinks = {k: Sink(scratch, k) for k in SCHEMA}
    skips, n_runs = collections.Counter(), 0
    try:
        with multiprocessing.Pool() as pool:
            for rows, sk, n in pool.imap_unordered(do_file, [str(f) for f in files], chunksize=2):
                skips.update(sk)
                n_runs += n
                for k, v in rows.items():
                    sinks[k].add(v)
    finally:
        for s in sinks.values():
            s.close()
    con = duckdb.connect(str(db))
    for k, ddl in SCHEMA.items():
        con.execute(f"CREATE TABLE {k} ({ddl})")
        con.execute(f"COPY {k} FROM '{(scratch / (k + '.csv')).as_posix()}' (FORMAT csv, DELIMITER ',', QUOTE '\"', ESCAPE '\"', "
                    f"NULL '\\N', HEADER false, AUTO_DETECT false)")
    con.execute(f"CREATE TABLE cards ({CARDS_SCHEMA})")
    con.executemany(f"INSERT INTO cards VALUES ({', '.join('?' * 22)})", card_rows(args.cards))
    con.execute("ALTER TABLE runs ADD COLUMN build_key INTEGER")
    keys = [(build_key(b), b) for (b,) in con.execute("SELECT DISTINCT build FROM runs").fetchall()]
    keys = [k for k in keys if k[0] is not None]
    if keys:
        con.executemany("UPDATE runs SET build_key = ? WHERE build = ?", keys)
    con.execute("CREATE TABLE builds (build VARCHAR PRIMARY KEY, build_key INTEGER, released DATE, channel VARCHAR, "
                "title VARCHAR, url VARCHAR)")
    con.execute("CREATE TABLE changes (build VARCHAR, build_key INTEGER, released DATE, channel VARCHAR, "
                "verb VARCHAR, kind VARCHAR, name VARCHAR, card VARCHAR, text VARCHAR)")
    notes = getattr(args, "notes", None)
    notes = Path(notes) if notes and notes.lower() != "none" else None
    notes_note = "patch notes skipped"
    if notes and getattr(args, "fetch_notes", False):
        fetch_notes(notes)
    if notes and notes.exists():
        news = json.load(open(notes, encoding="utf-8"))["appnews"]["newsitems"]
        names = collections.Counter(n.lower() for (n,) in con.execute("SELECT name FROM cards").fetchall() if n)
        ids = {n.lower(): c for c, n in con.execute("SELECT card, name FROM cards").fetchall()
               if n and names[n.lower()] == 1}
        b_rows, c_rows = note_rows(news, ids)
        if b_rows:
            con.executemany("INSERT INTO builds VALUES (?, ?, ?, ?, ?, ?)", b_rows)
        if c_rows:
            con.executemany("INSERT INTO changes VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)", c_rows)
        stamp = datetime.datetime.fromtimestamp(notes.stat().st_mtime, datetime.timezone.utc)
        notes_note = f"{notes} fetched {stamp:%Y-%m-%d}, newest {max((b[0] for b in b_rows), key=build_key, default=None)}"
    elif notes:
        notes_note = f"patch notes skipped: {notes} not found (run with --fetch-notes)"
        print("WARNING:", notes_note, file=sys.stderr)
    con.execute("""CREATE VIEW card_last_change AS
        SELECT card, build, build_key, released, verb, text FROM changes
        WHERE card IS NOT NULL AND coalesce(verb, '') <> 'Fixed'
        QUALIFY row_number() OVER (PARTITION BY card ORDER BY build_key DESC) = 1""")
    tel_note = None
    tel = Path(args.telemetry) if args.telemetry and args.telemetry.lower() != "none" else None
    link = None
    if tel and tel.exists():
        con.execute(f"ATTACH '{tel.as_posix()}' AS tel (READ_ONLY)")
        for t in TEL_TABLES:
            con.execute(f"CREATE TABLE tel_{t} AS SELECT * FROM tel.{t}")
        con.execute("DETACH tel")
        if not prepare_telemetry(con):
            tel_note = TEL_ABANDONED_MISSING
            print("WARNING:", tel_note, file=sys.stderr)
        link = link_telemetry(con, data)
    else:
        tel_note = f"telemetry skipped: {tel} not found" if tel else "telemetry skipped"
        print("WARNING:", tel_note, file=sys.stderr)
    jobs_note = load_jobs(con, getattr(args, "jobs", None))
    con.execute(VIEW)
    shutil.rmtree(scratch, ignore_errors=True)
    con.execute("CREATE TABLE meta (key VARCHAR, value VARCHAR)")
    if tel_note and tel and tel.exists():
        telemetry_meta = f"{tel}; {tel_note}"  # used, with a warning about what it lacks
    else:
        telemetry_meta = tel_note or str(tel)
    meta = [("built_utc", datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%d %H:%M:%S")),
            ("source_files", str(len(files))), ("runs_seen", str(n_runs)), ("telemetry", telemetry_meta),
            ("patch_notes", notes_note), ("jobs", jobs_note)]
    meta += [(f"skipped:{k}", str(v)) for k, v in sorted(skips.items())] or [("skipped", "0")]
    if link:
        meta.append(("tel_linked", f"{link[0]} of {link[1]} matched; by method {link[2]}"))
    names = [r[0] for r in con.execute(
        "SELECT table_name FROM information_schema.tables WHERE table_schema = 'main' AND table_name <> 'meta' "
        "ORDER BY 1").fetchall()]
    for n in names:
        meta.append((f"rows:{n}", str(con.execute(f"SELECT count(*) FROM {n}").fetchone()[0])))
    meta.append(("build_seconds", f"{time.time() - t0:.1f}"))
    con.executemany("INSERT INTO meta VALUES (?, ?)", meta)
    con.close()
    return meta, link


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--data", default=str(DEFAULT_DATA), help="local_data folder holding users/ and ids/")
    ap.add_argument("--cards", default=str(DEFAULT_CARDS), help="card_data.json")
    ap.add_argument("--telemetry", default=str(DEFAULT_TEL), help="telemetry.duckdb, or 'none'")
    ap.add_argument("--notes", default=str(DEFAULT_NOTES), help="Steam news JSON with the patch notes, or 'none'")
    ap.add_argument("--jobs", default=str(DEFAULT_JOBS), help="folder holding card_jobs.json / relic_jobs.json, or 'none'")
    ap.add_argument("--fetch-notes", action="store_true", help="download the patch notes before building")
    ap.add_argument("--db", default=str(DEFAULT_DB), help="output DuckDB (recreated)")
    meta, _ = build(ap.parse_args(argv))
    for k, v in meta:
        print(f"{k}: {v}")


if __name__ == "__main__":
    main()
