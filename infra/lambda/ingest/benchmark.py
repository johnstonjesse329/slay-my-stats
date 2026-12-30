"""Publish a daily fight benchmark, the home page showcase, the OP runs and Hall of Fame pages' files and the mod's
snapshot from the production run uploads. Invoked with `{"only": "mod_pack"}` it republishes just the mod's snapshot.

Reading and parsing the raw uploads is the part that grows with history, and a raw upload never
changes (its key carries a timestamp and a random id). So the parsed result of each upload is kept
in a private cache object, UPLOAD_CACHE_KEY, and a night's refresh reads only the uploads that are
not in it yet. It is one gzip blob of JSON lines, written and read a line at a time, so the whole
document is never in memory as one string: a header, then one line per upload.

    {"v": <code version>, "n": <upload lines>}
    [<raw key>, null | {"runs": {<start_time>: {"fights": [...], "facts": {...}}}}]

A blob that is cut off, corrupt or short of `n` lines is rejected whole.

The showcase also reads every recent win's event log (showcase.turn_peaks). Each reading is kept in
PEAKS_KEY, {"v": 1, "runs": {"<steam id>/<start>": [[log etag, inputs hash, code version], peaks]}}, and
used again only while all three match; anything else, and a missing or unreadable file, is read from the
log. Runs that leave the showcase are dropped from it.

In memory a fight is a Fight, a read-only mapping that is much smaller than the dict it is written
as; the cache holds the dict form.

A rebuild that would not fit in one invocation is resumed: the missing uploads are read in chunks of
READ_CHUNK, and when less than RESERVE_S of the time limit is left the cache read so far is saved and
the function invokes itself with {"resume": n, "cached": <entries saved>}, publishing nothing.
Uploads are fetched by READ_WORKERS threads and parsed one at a time (parsing holds the GIL, so
parsing on every thread only cost memory and time).

`null` is an upload that can't be read (skipped, as before). An upload's entry holds every run in it
that passes the shape checks, whoever has published it: which runs count is decided each night from
the players' profiles, so a run unpublished later drops out and one published later returns without
a re-read. `facts` (the showcase's) exist for a winning run that started within the showcase window
before its upload was stored (the time in its raw key). The window only moves forward, so no run that
could be shown lacks them, and an entry does not depend on the day it was read.
`tile` (the OP runs page's) exists for every won run that is not Dread, whenever it was played:
what the profile's OP board tile draws (character, ascension, final deck and relics, turn
records) and the uploader's seat. A run of another mode than standard (daily, custom, Blitz) has
no fights in the benchmark, so its tile also carries its own `fights`, which only its OP rating reads.
A run of a Fur Coat holder whose fights include one the Fur Coat may have marked (`possible_fur_coat`) also carries `coat`,
{floor: HP the log says came off the enemies}, so the OP rating omits only a fight the log shows was
marked, as the page's furCoatFight does (the benchmark itself omits every possible one). Whether the run is OP is decided each night, with the showcase's
rating, so the file users/_op-runs.json.gz is rebuilt from the cache with no re-read:

    {"v": 1, "built": <seconds>, "runs": [{"slug", "name", "ts", "char", "asc", "mode", "build"?, "mp"?,
        "deck": [[card id, upgrade level, props?], ...], "relics": [relic id, ...],
        "rec": {"damageInTurn": ..., "blockInTurn": ..., "energyInTurn": ...}?}, ...]}  # newest first

`hall` (the Hall of Fame's, hall.py) exists for every won run that page counts, and becomes
users/_hall.json.gz, also from the cache alone. A run's event log is read once, for `tile` and `hall`.

The version is a hash of the sources that decide an entry (see _code_version), so a deploy that
changes the parsing starts the next run from an empty cache."""

from collections.abc import Mapping
from concurrent.futures import ThreadPoolExecutor
from functools import cache, partial
from datetime import datetime, timezone
import gzip
import hashlib
import inspect
import io
import json
import os
from pathlib import Path
import sys
import threading

import time

import hall
import handler as handler_module
import run as run_module
from run import local_player_index
from handler import (ACTS_KEY, RAW_KEY_RE, STATS_KEY, IngestError, StoreConflict, _get_store, _norm_steam_id,
                     _final_log, _measured_rows, _pack, _run_records, _unpack, blob_key, clean_telemetry, id_key, iter_upload_lines,
                     telemetry_key)
import measured
import mod_pack
import pick_screens
import records as run_records
import showcase
from tools.power_curve import fight_demand
from tools.power_curve.fight_demand import act_readings, cuts_of, rating_mix, run_fights, run_reading, table


BENCHMARK_KEY = "users/_fight-demand.json.gz"
SHOWCASE_KEY = "users/_showcase.json.gz"
OP_RUNS_KEY = "users/_op-runs.json.gz"
HALL_KEY = "users/_hall.json.gz"
TILE_RECORDS = ("damageInTurn", "blockInTurn", "energyInTurn")  # what the OP board tile shows
UPLOAD_CACHE_KEY = "cache/benchmark-uploads.json.gz"
PICK_SCREENS_KEY = "cache/pick-screens.json.gz"
PEAKS_KEY = "cache/showcase-peaks.json.gz"
PICK_CARDS_FILE = Path(__file__).with_name("pick_cards.json")  # tools/pick_model/cards.py, bundled with the Lambda
PICK_MAX_DECK = 70
READ_WORKERS = 8
READ_CHUNK = 50     # missing uploads read between two looks at the clock
RESERVE_S = 300     # time kept back to save the cache and publish; an event's "reserve_s" overrides it
# Lambda's recursive loop detection stops a chain of self-invocations at about 16; stay well under.
MAX_RESUMES = 8
_PARSE_LOCK = threading.Lock()
# A beta build is a normal build: its runs count in the benchmark, the showcase, the OP runs page, the mod
# pack and the pick model's screens like any other (tools/check_beta_not_filtering.py guards this).


# The handler functions that decide a cached entry: which lines of an upload are read, whose seat is the
# uploader's, how the event log is cleaned and how its records are read. The rest of handler.py does not.
ENTRY_FUNCTIONS = ("iter_upload_lines", "_norm_steam_id", "clean_telemetry", "clean_telemetry_summary",
                   "clean_event_log", "_sanitize", "_whole", "_run_records", "_slot_records", "_measured_rows", "_final_log")


def _code_version():
    """A hash of the files whose logic decides a cached upload: this module, the fight parser, the
    showcase facts (and the synergy table they read), the Hall of Fame's entry, run.py, and how an
    event log is read (handler's ENTRY_FUNCTIONS and telemetry limits, derive_telemetry, fight_hp, kept, measured, records: a tile's and the Hall of Fame's
    turn records come from the log). Each is found through its module's
    `__file__`, so it is the file in the Lambda bundle; one that can't be read counts as empty
    rather than breaking the import. power_data.json is not here: only `table` reads it, and
    `run_fights` doesn't."""
    h = hashlib.sha256(b"upload-cache-1")
    for path in (__file__, fight_demand.__file__, showcase.__file__, run_module.__file__, showcase._SYNERGY_FILE,
                 pick_screens.__file__, PICK_CARDS_FILE, measured.dt.__file__, measured.dt.fight_hp.__file__, measured.dt.fight_hp.CHECKED_FILE, measured.kept_log.__file__, measured.__file__, run_records.__file__,
                 hall.__file__):
        try:
            h.update(Path(path).read_bytes())
        except Exception:  # noqa: BLE001 -- a missing file must never stop the job
            h.update(b"?")
    for name in ENTRY_FUNCTIONS:
        try:
            h.update(inspect.getsource(getattr(handler_module, name)).encode())
        except Exception:  # noqa: BLE001 -- as above
            h.update(b"?")
    # the limits the cleaning reads, which are not part of any function's source
    h.update(repr(sorted((k, v) for k, v in vars(handler_module).items()
                         if k.startswith("TELEMETRY_MAX_") or k == "MAX_SAFE_INT")).encode())
    return h.hexdigest()[:16]


CACHE_VERSION = _code_version()


_pick_cards = []


def _pick_bundle():
    if not _pick_cards:
        try:
            _pick_cards.append(json.loads(PICK_CARDS_FILE.read_text(encoding="utf-8")))
        except Exception as e:  # noqa: BLE001 -- no table, no pick entries; never a failure
            print(json.dumps({"pick_cards_unreadable": f"{type(e).__name__}: {e}"}))
            _pick_cards.append({})
    return _pick_cards[0]


def pick_cards(build=None):
    """The card table's `cards` map for pick_screens, for the run's own game build; {} when the bundle has
    no pick_cards.json (the runs then carry no pick screens) or no table for that build (no game data and
    no approved mapping: the run is an "unknown_build" and carries no screens, never the current data's).
    With no build given, the current data's table."""
    data = _pick_bundle()
    if build is None:
        return data.get("cards") or {}
    key = (data.get("builds") or {}).get(build) if isinstance(build, str) else None
    return (data.get("tables") or {}).get(key) or {}


def published_starts(store, steam_id, names=None):
    """The start times of a player's published runs. `names`, when given, gets the player's
    (slug, display name), which the same two objects hold (see profile_name)."""
    player = store.get(id_key(steam_id))
    if player is None:
        return set()
    profile = store.get(blob_key(_unpack(player[0])["slug"]))
    if profile is None:
        return set()
    doc = _unpack(profile[0])
    if names is not None:
        names[steam_id] = (_unpack(player[0])["slug"], doc.get("name") or "")
    if "months" in doc:
        return {ts for month in doc["months"].values() for ts in month}
    return {run["ts"] for run in doc.get("runs", [])}


def profile_name(store, steam_id):
    """(slug, display name) of a player's published profile, or None."""
    player = store.get(id_key(steam_id))
    profile = player and store.get(blob_key(_unpack(player[0])["slug"]))
    return profile and (_unpack(player[0])["slug"], _unpack(profile[0]).get("name") or "")


def _intern(value):
    return sys.intern(value) if type(value) is str else value


# the keys of a fight as fight_demand.run_fights builds it, in its order
FIGHT_FIELDS = ("enc", "floor", "ids", "t", "taken", "gross_taken", "each", "asc", "char", "build", "kind", "act",
                "coop", "share", "possible_fur_coat", "died")
_FIGHT_FIELD_SET = frozenset(FIGHT_FIELDS)
_FIGHT_KEYS = dict.fromkeys(FIGHT_FIELDS).keys()
_UNPACKED = "unpacked"  # the pool's count of fights left as dicts; every other key of the pool is a tuple


class Fight(Mapping):
    """One fight, read like the dict it replaces and several times smaller: hundreds of thousands
    are held at once. Read-only; `{**fight}` is a plain dict."""
    __slots__ = FIGHT_FIELDS

    def __init__(self, fight):
        for name in FIGHT_FIELDS:
            setattr(self, name, fight[name])

    def __getitem__(self, key):
        if key in _FIGHT_FIELD_SET:
            return getattr(self, key)
        raise KeyError(key)

    def get(self, key, default=None):
        return getattr(self, key) if key in _FIGHT_FIELD_SET else default

    def __contains__(self, key):
        return key in _FIGHT_FIELD_SET

    def __iter__(self):
        return iter(FIGHT_FIELDS)

    def __len__(self):
        return len(FIGHT_FIELDS)

    def keys(self):
        return _FIGHT_KEYS


def _fight_json(value):
    """json.dumps' `default`: a Fight as the dict it was made from, keys in the same order."""
    if type(value) is Fight:
        return {name: getattr(value, name) for name in FIGHT_FIELDS}
    raise TypeError(f"{type(value).__name__} is not JSON serializable")


def _pooled(values, kind, shared):
    """The pool's one tuple of `values`, or None unless every one is exactly a `kind`: 1, 1.0 and
    True are equal, so a pool holding any of them would hand one out for another."""
    for value in values:
        if type(value) is not kind:
            return None
    found = tuple(map(sys.intern, values) if kind is str else values)
    return shared.setdefault(found, found)


def _restore_fight(fight, shared):
    """One fight as the fight code wants it, a Fight: `build`, which JSON turns into a list, a tuple
    again. Equal builds, `ids` and `each` are one tuple (`shared`, the refresh's pool) and the
    repeated names one string each, which is most of what a large cache holds. Fights, dicts and
    lists are never shared. A fight that does not have exactly FIGHT_FIELDS, with lists for `ids`
    and `each`, stays a dict and is counted in the pool."""
    build = _pooled(fight["build"], int, shared)
    fight["build"] = tuple(fight["build"]) if build is None else build
    for name in ("enc", "char", "kind"):
        if name in fight:
            fight[name] = _intern(fight[name])
    ids, each = fight.get("ids"), fight.get("each")
    packed = type(ids) is list and type(each) is list and tuple(fight) == FIGHT_FIELDS
    if type(ids) is list:
        pooled = _pooled(ids, str, shared) if packed else None
        if pooled is None:
            ids[:] = map(_intern, ids)
        else:
            fight["ids"] = pooled
    if not packed:
        shared[_UNPACKED] = shared.get(_UNPACKED, 0) + 1
        return fight
    pooled = _pooled(each, int, shared)
    if pooled is not None:
        fight["each"] = pooled
    return Fight(fight)


def _restore(entry, shared):
    """A run's cache entry with its fights restored (_restore_fight)."""
    fights = entry.get("fights", [])  # a run kept only for its streak record has none
    for i, fight in enumerate(fights):
        fights[i] = _restore_fight(fight, shared)
    return entry


def peak_inputs(raw):
    """What showcase.turn_peaks needs from a solo run file to read its log as the run page does: each
    combat floor's encounter and turn count, and the mod's logHealth."""
    try:
        nodes = run_module.extract_timeline(raw, 0, shop_cards=False)
        return {"timeline": [{k: n[k] for k in ("floor", "enc", "fight", "turns") if k in n}
                             for n in nodes if n.get("turns")],
                "logHealth": run_module._log_health(raw)}
    except Exception as e:  # noqa: BLE001 -- extra; ties then stay unsettled
        print(json.dumps({"showcase_timeline_failed": f"{type(e).__name__}: {e}"}))
        return {}


def read_log(raw, steam_id):
    """(cleaned event log, the uploader's turn records, the log's final version) of one run, each None
    when there is none. The last is read once here for both the records and a Fur Coat fight's rows.
    Records that can't be read still leave the cleaned log: a Fur Coat fight's evidence comes from it."""
    cleaned = found = final = None
    try:
        cleaned = clean_telemetry(raw.get("telemetry"))
        if cleaned:
            slot = local_player_index(raw, steam_id)
            final = _final_log(cleaned, {"timeline": run_module.extract_timeline(raw, slot, shop_cards=False),
                                         "logHealth": run_module._log_health(raw)})
            found = _run_records(cleaned, raw, steam_id, final=final)
    except Exception as e:  # noqa: BLE001 -- the records are extra; never cost the refresh
        print(json.dumps({"op_runs_records_failed": f"{type(e).__name__}: {e}"}))
    return cleaned, found, final


def tile_facts(raw, steam_id, slot, player, fights=None, rated=(), log=None):
    """What the OP runs page draws for one won run: the uploader's character, ascension, final
    deck and relics, and the three turn records the profile's OP board tile shows. Compact: a card
    is [id, upgrade] (a third item when it carries props), a relic is its id. `slot` is the
    uploader's seat in a multiplayer run (None for solo). `fights` are those of a run in a mode the
    benchmark leaves out, kept here so the OP rating can read them. `rated` are the fights the rating
    reads, which say whether a Fur Coat fight needs the log's evidence. `log` is read_log's result
    when the caller already has it."""
    deck = []
    for card in player.get("deck") or []:
        if isinstance(card, dict) and card.get("id"):
            item = [card["id"], card.get("current_upgrade_level", 0)]
            props = run_module._card_props(card)
            if props:
                item.append(props)
            deck.append(item)
    tile = {"slot": slot, "char": run_module.strip_prefix(player.get("character") or "", "CHARACTER."),
            "asc": raw.get("ascension") or 0, "mode": raw.get("game_mode", "standard"),
            "deck": deck, "relics": [r["id"] for r in player.get("relics") or [] if isinstance(r, dict) and r.get("id")]}
    if raw.get("build_id"):
        tile["build"] = raw["build_id"]
    cleaned, found, final = read_log(raw, steam_id) if log is None else log
    if fights:
        tile["fights"] = fights
    # The page looks only at the uploader's own relics: a partner's Fur Coat marks no fight of theirs.
    has_coat = any(isinstance(r, dict) and r.get("id") == "RELIC.FUR_COAT" for r in player.get("relics") or [])
    if has_coat and any(f.get("possible_fur_coat") for f in rated):
        try:
            parsed = run_module.parse_run_data({k: v for k, v in raw.items() if k != "telemetry"}, steam_id=steam_id)
            rows = _measured_rows(cleaned, parsed, final=final) if cleaned else []
            tile["coat"] = {str(row["floor"]): row["removed"] for row in rows
                            if isinstance(row.get("removed"), (int, float))}
        except Exception as e:  # noqa: BLE001 -- extra; the fights then count as unmarked
            print(json.dumps({"op_runs_coat_failed": f"{type(e).__name__}: {e}"}))
    rec = {k: found[k] for k in TILE_RECORDS if found and found.get(k)}
    if rec:
        tile["rec"] = rec
    return tile


def _restore_tile(entry, shared):
    """`_restore` for the fights a tile carries."""
    fights = entry.get("tile", {}).get("fights", [])
    for i, fight in enumerate(fights):
        fights[i] = _restore_fight(fight, shared)
    return entry


def upload_fights(store, key, shared=None):
    """The runs of one upload, `{start_time: {"fights": [...], "facts": {...}}}`, or None when the
    upload can't be read (logged, counted by refresh). A run whose fights can't be parsed is
    logged (`benchmark_skipped_run`) and left out; the rest of the upload is kept. Every run that passes the shape checks is
    here whether or not it is published. `facts` is the run's showcase facts, only for a win that
    started within the showcase window before the upload was stored. `tile` is the OP runs page's facts (tile_facts) for every win that
    is not Dread, `hall` the Hall of Fame's for every win it counts. `streak` (hall.streak_record)
    is on every run with a start time; a run left out of everything else has no `fights`. The entries are passed through JSON and back, so a first read and a
    later read from the cache give the benchmark identical values. The fetch runs on the caller's
    thread; the parsing, one upload at a time (_PARSE_LOCK). `shared` is _restore_fight's pool."""
    body = store.get(key)
    if body is None:
        raise RuntimeError("An upload disappeared during the benchmark refresh")
    with _PARSE_LOCK:
        return _parse_upload(key, body[0], {} if shared is None else shared)


def _facts_since(key):
    """The earliest run start an upload can put in the showcase: the window before the time it was
    stored, which its raw key carries."""
    try:
        stored = datetime.strptime(RAW_KEY_RE.fullmatch(key)[2], "%Y%m%dT%H%M%SZ").replace(tzinfo=timezone.utc)
    except ValueError:  # a stamp that is no date: keep the facts, publishing applies the window anyway
        return 0
    return stored.timestamp() - showcase.WINDOW_DAYS * 86400


def _parse_upload(key, body, shared):
    """upload_fights' parsing of a fetched body."""
    steam_id = RAW_KEY_RE.fullmatch(key)[1]
    facts_since = _facts_since(key)
    runs = {}
    try:
        for line in iter_upload_lines(body):
            try:
                raw = json.loads(line)
            except (ValueError, RecursionError):
                continue
            if not (isinstance(raw, dict) and isinstance(raw.get("start_time"), int)):
                continue
            # The Hall of Fame's streaks read every standard and Dread run, losses included, and
            # one the gates below leave out, since the profile still counts it.
            streak = hall.streak_record(raw)
            # Profile ingestion refuses a history without an integer ascension (run.RunRejected), so such
            # a copy leaves the streak record of an earlier good copy alone.
            refused = type(raw.get("ascension")) is not int
            if not (raw.get("map_point_history") and raw.get("players")):
                entry = runs.setdefault(raw["start_time"], {})
                if not refused:
                    entry["streak"] = streak
                if run_module.is_assisted_upload(raw):
                    entry["assisted"] = True
            else:
                # A game with an auto-play mod loaded feeds no benchmark, showcase, OP page or pick data.
                # The entry stays, with no fights, so a newer assisted copy replaces an older clean one,
                # and the mark stays whichever copy of the run comes later (refresh drops it everywhere).
                if run_module.is_assisted_upload(raw) or runs.get(raw["start_time"], {}).get("assisted"):
                    runs[raw["start_time"]] = {"fights": [], "assisted": True}
                    continue
                entry = runs.setdefault(raw["start_time"], {})
                if not refused:
                    entry["streak"] = streak
                try:
                    parsed = run_fights({(steam_id, raw["start_time"]): raw})
                except Exception as e:  # noqa: BLE001 -- one odd run must not cost the whole refresh
                    print(json.dumps({"benchmark_skipped_run": key, "start_time": raw["start_time"],
                                      "error": f"{type(e).__name__}: {e}"}))
                    continue
                entry = runs[raw["start_time"]]
                entry.pop("hall", None)  # a later copy that no longer counts takes the earlier one's place
                entry["fights"] = parsed[0] if parsed else []
                if raw.get("build_id"):
                    entry["build"] = raw["build_id"]
                if raw.get("win") and pick_cards():
                    cards = pick_cards(raw.get("build_id"))
                    if not cards:
                        entry["pickData"] = "unknown_build"   # counted, never read from the current data
                    try:
                        pick = pick_screens.run_screens(raw, cards) if cards else None
                        if pick:
                            entry["pick"] = pick
                    except Exception as e:  # noqa: BLE001 -- the screens are extra; never cost the run
                        print(json.dumps({"pick_screens_failed": key, "start_time": raw["start_time"],
                                          "error": f"{type(e).__name__}: {e}"}))
                if raw.get("win"):
                    multiplayer = len(raw["players"]) > 1
                    slot = local_player_index(raw, steam_id) if multiplayer else None
                    player = raw["players"][slot or 0]
                    # The normal co-op profile can fall back to seat 0 if the uploader ID
                    # is absent. A player-specific achievement requires a confirmed seat.
                    confirmed = not multiplayer or (isinstance(player, dict)
                                                    and _norm_steam_id(player.get("id")) == _norm_steam_id(steam_id))
                    tiled = raw.get("game_mode", "standard") != "dread" and isinstance(player, dict)
                    famed = hall.eligible(raw) and isinstance(player, dict)
                    log = read_log(raw, steam_id) if tiled or famed else None
                    # worked out once, for the Hall of Fame and the showcase facts
                    no_damage = cache(partial(showcase.final_boss_no_damage, raw,
                                              (slot or 0) if confirmed else None))
                    if famed:
                        try:
                            entry["hall"] = hall.entry(raw, slot, player, confirmed, log[1], no_damage)
                        except Exception as e:  # noqa: BLE001 -- extra; never cost the refresh
                            print(json.dumps({"hall_entry_failed": f"{type(e).__name__}: {e}"}))
                    if tiled:
                        try:
                            own = None
                            if raw.get("game_mode", "standard") != "standard":
                                own = run_fights({(steam_id, raw["start_time"]): raw}, any_mode=True)
                            rated = own[0] if own else entry["fights"]
                            entry["tile"] = tile_facts(raw, steam_id, slot, player, own[0] if own else None, rated, log)
                        except Exception as e:  # noqa: BLE001 -- extra; never cost the refresh
                            print(json.dumps({"op_runs_tile_failed": f"{type(e).__name__}: {e}"}))
                entry.pop("facts", None)  # as `hall`: the later copy decides
                if raw.get("win") and raw["start_time"] >= facts_since:
                    try:
                        # `slot`, `player` and `confirmed` are those just read
                        facts = {
                            "ts": raw["start_time"], "char": player.get("character"),
                            "asc": raw.get("ascension") or 0, "deck": sum(1 for c in player.get("deck") or [] if c.get("id")),
                            "slot": slot,
                            "build": raw.get("build_id"),
                            "mode": raw.get("game_mode", "standard"),
                            "standard": raw.get("game_mode", "standard") == "standard"}
                        facts["boss_no_damage"] = no_damage()
                        if slot is None:
                            facts.update(peak_inputs(raw))
                        try:
                            facts["syn"] = showcase.deck_synergies(
                                player.get("character"), player.get("deck"), player.get("relics"))
                        except Exception as e:  # noqa: BLE001 -- the names are extra; never cost the refresh
                            print(json.dumps({"showcase_synergy_failed": f"{type(e).__name__}: {e}"}))
                        entry["facts"] = facts
                    except Exception as e:  # noqa: BLE001 -- extra; never cost the refresh
                        print(json.dumps({"showcase_facts_failed": f"{type(e).__name__}: {e}"}))
    except IngestError as e:
        print(json.dumps({"benchmark_skipped_upload": key, "error": f"{e.code}: {e}"}))
        return None
    return {int(start): _restore_tile(_restore(entry, shared), shared)
            for start, entry in json.loads(json.dumps(runs)).items()}


def _log_memory(stage, context=None, resume=0):
    """Log the process's peak memory so far (`benchmark_memory`), so a run that dies of memory
    shows in the log which stage it had reached, and `benchmark_memory_high_failed` (which the digest
    reports) when it is past 75% of the function's memory. Lambda only: Windows has no `resource`."""
    try:
        import resource
        peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss // 1024
        print(json.dumps({"benchmark_memory": stage, "peak_mb": peak, "resume": resume}))
        limit = int(getattr(context, "memory_limit_in_mb", 0) or 0)
        if limit and peak > limit * 0.75:
            print(json.dumps({"benchmark_memory_high_failed": stage, "peak_mb": peak, "limit_mb": limit,
                              "resume": resume}))
    except Exception:  # noqa: BLE001 -- a reading is extra; never cost the refresh
        pass


def load_upload_cache(store, shared=None):
    """(uploads, etag, usable): the cached `{raw key: runs or None}` and the cache object's etag.
    A cache that is missing, unreadable or of another version is empty; `usable` is False for the
    last two, so the refresh writes a fresh one even when it has nothing to read. The version is
    read from the object's metadata first, so a cache of another version (every deploy that
    touches a hashed file leaves one) is dropped without being unpacked: unpacking it took
    410 MB on 2026-12-06, on top of re-reading every upload, and the job ran out of memory.
    One of this version that can't be read is logged as a failure: it costs a full rebuild."""
    got = store.get(UPLOAD_CACHE_KEY)
    if got is None:
        return {}, None, True
    meta = got[3] if len(got) > 3 and isinstance(got[3], dict) else {}
    if meta.get("v") != CACHE_VERSION:
        return {}, got[2], False
    shared = {} if shared is None else shared
    try:
        uploads = {}
        with gzip.GzipFile(fileobj=io.BytesIO(got[0])) as lines:
            head = json.loads(lines.readline())
            if head["v"] != CACHE_VERSION:
                raise ValueError("the header names another version")
            for line in lines:  # reading to the end also checks gzip's length and CRC
                key, upload = json.loads(line)
                uploads[key] = None if upload is None else {
                    int(start): _restore_tile(_restore(entry, shared), shared)
                    for start, entry in upload["runs"].items()}
        if len(uploads) != head["n"]:
            raise ValueError(f"{len(uploads)} uploads where the header says {head['n']}")
        return uploads, got[2], True
    except Exception as e:  # noqa: BLE001 -- a bad cache is a cold start, never a failure
        print(json.dumps({"benchmark_cache_unreadable_failed": f"{type(e).__name__}: {e}"}))
        return {}, got[2], False


def _put_cache(store, uploads, etag):
    """Write the cache, a line at a time into the gzip stream; raises what the store raises."""
    out = io.BytesIO()
    with gzip.GzipFile(fileobj=out, mode="wb", compresslevel=6, mtime=0) as z:
        def line(obj):
            z.write(json.dumps(obj, separators=(",", ":"), default=_fight_json).encode("utf-8") + b"\n")
        line({"v": CACHE_VERSION, "n": len(uploads)})
        for key, runs in uploads.items():
            line([key, None if runs is None else {"runs": runs}])
    store.put(UPLOAD_CACHE_KEY, out.getvalue(), {"v": CACHE_VERSION}, etag)


def save_upload_cache(store, uploads, etag):
    """Write the cache. A failure (a StoreConflict included) is logged and the refresh goes on."""
    try:
        _put_cache(store, uploads, etag)
    except Exception as e:  # noqa: BLE001
        print(json.dumps({"benchmark_cache_save_failed": f"{type(e).__name__}: {e}"}))


def resume_number(value):
    """The event's "resume" held to 0..MAX_RESUMES, so a hand-typed one can't buy extra restarts. Anything
    that isn't a finite number counts as the cap: the run still does its work but starts no other."""
    if type(value) not in (int, float) or value != value:  # a bool is no number; NaN is the only value unequal to itself
        return MAX_RESUMES
    return int(min(max(value, 0), MAX_RESUMES))


def hand_off(store, uploads, etag, context, resume):
    """Save what has been read and invoke this function again to carry on; `resume` is this
    invocation's number. Anything that would lose the rest of the rebuild raises (the LambdaErrors
    alarm). A StoreConflict means another invocation has saved since and is ahead: leave it to that one."""
    if resume >= MAX_RESUMES:  # before the save: a run that may not hand off writes nothing
        raise RuntimeError(f"benchmark rebuild is not done after {resume} resumes")
    try:
        _put_cache(store, uploads, etag)
    except StoreConflict:
        print(json.dumps({"benchmark_handoff_conflict": resume}))
        return
    except Exception as e:
        raise RuntimeError(f"benchmark hand-off could not save the cache: {type(e).__name__}: {e}") from e
    import boto3
    # reserve_s is not passed on, so a hand-run test's forced hand-off happens once
    boto3.client("lambda").invoke(FunctionName=context.invoked_function_arn, InvocationType="Event",
                                  Payload=json.dumps({"resume": resume + 1, "cached": len(uploads)}).encode())
    print(json.dumps({"benchmark_handed_off": resume + 1, "cached": len(uploads)}))


def refresh(event, context):
    """The daily refresh. The event `{"only": "mod_pack"}` skips the fights, the benchmark and the
    showcase and republishes only the mod's snapshot from the benchmark already saved at
    BENCHMARK_KEY and the stored totals. Any other event does the full refresh: it reads the
    uploads of players with published runs that the upload cache (UPLOAD_CACHE_KEY) doesn't hold,
    saves the cache, then builds the benchmark from the published runs of every cached upload and,
    from the same runs, the showcase, the OP runs file and the mod's snapshot.

    Short of time, it saves what it has read and hands off to a new invocation instead (hand_off),
    publishing nothing. `context` None means no time limit."""
    store = _get_store()
    event = event if isinstance(event, dict) else {}
    if event.get("only") == "mod_pack":
        saved = store.get(BENCHMARK_KEY)
        if saved is None:
            raise RuntimeError("no saved benchmark to publish the mod pack from")
        publish_mod_pack(store, _unpack(saved[0]), time.time())
        return
    resume = resume_number(event.get("resume", 0))
    reserve_ms = event.get("reserve_s", RESERVE_S) * 1000

    def short_of_time():
        return context is not None and context.get_remaining_time_in_millis() < reserve_ms

    def report_unpacked():
        if shared.get(_UNPACKED):
            print(json.dumps({"benchmark_fight_unpacked_failed": shared[_UNPACKED]}))

    seconds, mark = {}, time.monotonic()

    def lap(stage):
        """The time since the last lap, as `stage`'s."""
        nonlocal mark
        now = time.monotonic()
        seconds[stage] = round(seconds.get(stage, 0) + now - mark, 2)
        mark = now

    def report_seconds():
        print(json.dumps({"benchmark_seconds": seconds, "resume": resume}))

    previous = store.get(BENCHMARK_KEY)
    shared = {}  # _restore_fight's pool: equal tuples, one of each
    cache, cache_etag, cache_usable = load_upload_cache(store, shared)
    if "resume" in event and (cache_etag is None or not cache_usable or len(cache) < event.get("cached", 0)):
        # carrying on from nothing would hand off again and again
        raise RuntimeError(f"benchmark resume {resume} found {len(cache)} cached uploads, "
                           f"expected {event.get('cached', 0)}")
    _log_memory("cache loaded", context, resume)
    lap("cache_load")
    keys = sorted(key for key in store.list("raw/") if RAW_KEY_RE.fullmatch(key))
    by_run, facts, tiles, picks, fame, streaks = {}, {}, {}, {}, {}, {}
    assisted_runs = set()  # (steam id, start) of a run any copy of which had an auto-play mod
    skipped = 0

    # Read the uploads the cache lacks concurrently; they are applied below in key order so
    # newer copies win.
    with ThreadPoolExecutor(max_workers=READ_WORKERS) as pool:
        players = sorted({RAW_KEY_RE.fullmatch(key)[1] for key in keys})
        names = {}  # steam id -> profile_name, for the OP runs and Hall of Fame files
        published = dict(zip(players, pool.map(partial(published_starts, store, names=names), players)))
        active_keys = [key for key in keys if published[RAW_KEY_RE.fullmatch(key)[1]]]
        missing = [key for key in active_keys if key not in cache]
        listed = set(keys)
        lap("player_reads")
        read = partial(upload_fights, store, shared=shared)
        # a look at the clock before each chunk after the first, and once after the last
        for start in [*range(0, len(missing), READ_CHUNK), len(missing)] if missing else []:
            chunk = missing[start:start + READ_CHUNK]
            if start and short_of_time():
                report_unpacked()
                _log_memory("handing off", context, resume)
                lap("upload_reads")
                hand_off(store, {key: runs for key, runs in cache.items() if key in listed}, cache_etag,
                         context, resume)
                lap("cache_save")
                report_seconds()
                return
            for key, runs in zip(chunk, pool.map(read, chunk)):
                cache[key] = runs
    report_unpacked()
    _log_memory("uploads read", context, resume)
    lap("upload_reads")
    kept = {key: runs for key, runs in cache.items() if key in listed}
    if missing or len(kept) != len(cache) or not cache_usable:
        save_upload_cache(store, kept, cache_etag)
        _log_memory("cache saved", context, resume)
        lap("cache_save")
    for key in active_keys:
        runs = kept[key]
        if runs is None:
            skipped += 1
            continue
        steam_id = RAW_KEY_RE.fullmatch(key)[1]
        fights = {(steam_id, start): entry["fights"] for start, entry in runs.items()
                  if start in published[steam_id] and "fights" in entry}
        for start, entry in runs.items():
            if start in published[steam_id] and "streak" in entry:
                streaks[(steam_id, start)] = entry["streak"]  # None: a later copy's mode doesn't count
        upload_facts = {(steam_id, start): entry["facts"] for start, entry in runs.items()
                        if start in published[steam_id] and "facts" in entry}
        upload_tiles = {(steam_id, start): entry["tile"] for start, entry in runs.items()
                        if start in published[steam_id] and "tile" in entry}
        assisted_runs.update((steam_id, start) for start, entry in runs.items() if entry.get("assisted"))
        by_run.update(fights)
        upload_picks = {(steam_id, start): entry["pick"] for start, entry in runs.items()
                        if start in published[steam_id] and "pick" in entry}
        for run_id in fights.keys() - upload_picks.keys():
            picks.pop(run_id, None)
        picks.update(upload_picks)
        for run_id in fights.keys() - upload_facts.keys():
            facts.pop(run_id, None)
        facts.update(upload_facts)
        for run_id in fights.keys() - upload_tiles.keys():
            tiles.pop(run_id, None)
        tiles.update(upload_tiles)
        upload_fame = {(steam_id, start): entry["hall"] for start, entry in runs.items()
                       if start in published[steam_id] and "hall" in entry}
        for run_id in fights.keys() - upload_fame.keys():
            fame.pop(run_id, None)
        fame.update(upload_fame)
    for run_id in assisted_runs:  # sticky: a later copy without the mod list cannot bring the run back
        for kept_by_run in (by_run, facts, tiles, picks, fame, streaks):
            kept_by_run.pop(run_id, None)
    runs = [fights for fights in by_run.values() if fights]
    encounters = table(runs)
    cuts = cuts_of(runs, encounters)
    benchmark = {"encounters": encounters, "cuts": cuts, "ratings": rating_mix(runs, encounters, cuts)}
    store.put(BENCHMARK_KEY, _pack(benchmark), {}, previous[2] if previous else None)
    lap("recount")
    publish_showcase(store, by_run, facts, benchmark, time.time())
    lap("publish_showcase")
    publish_op_runs(store, by_run, tiles, benchmark, time.time(), names)
    lap("publish_op_runs")
    publish_hall(store, fame, streaks, time.time(), names)
    lap("publish_hall")
    publish_mod_pack(store, benchmark, time.time())
    lap("publish_mod_pack")
    publish_pick_screens(store, by_run, picks, benchmark, time.time())
    lap("publish_pick_screens")
    report_seconds()
    _log_memory("published", context, resume)
    print(json.dumps({"benchmark_runs": len(runs), "encounters": len(encounters),
                      "skipped_uploads": skipped, "uploads_read": len(missing),
                      "uploads_cached": len(active_keys) - len(missing)}))


def rated_fights(fights, coat, encounters):
    """The fights an OP rating reads: a fight the benchmark treats as possibly Fur Coat-marked stays
    omitted only when the log says it was, as js/run-detail.js's furCoatFight does: a one-turn fight
    whose enemies lost no more than their count in HP. With no log (`coat` empty) none are omitted."""
    out = []
    for f in fights:
        if f.get("possible_fur_coat"):
            count = (encounters.get(f["enc"]) or {}).get("count") or 0
            removed = (coat or {}).get(str(f.get("floor")))
            f = {**f, "possible_fur_coat": bool(count > 0 and removed and 0 < removed <= count)}
        out.append(f)
    return out


def profile_names(store, steam_ids, known):
    """`known`, {steam id: profile_name}, with every one of `steam_ids` it lacked read into it."""
    missing = [s for s in dict.fromkeys(steam_ids) if s not in known]
    with ThreadPoolExecutor(max_workers=READ_WORKERS) as pool:
        known.update(zip(missing, pool.map(partial(profile_name, store), missing)))
    return known


def publish_op_runs(store, by_run, tiles, benchmark, now, names=None):
    """users/_op-runs.json.gz: every OP win of every published profile, all time, newest first, for
    the OP runs page. OP is the showcase's rating (showcase.is_op) of a won run that is not Dread.
    Best effort, like the showcase: a failure is logged and never costs the benchmark."""
    try:
        encounters, cuts = benchmark["encounters"], benchmark["cuts"]
        found = [(run_id, tile) for run_id, tile in tiles.items()
                 if showcase.is_op(rated_fights(tile.get("fights") or by_run[run_id], tile.get("coat"), encounters),
                                   encounters, cuts, tile["slot"])]
        names = profile_names(store, [run_id[0] for run_id, _ in found], {} if names is None else names)
        rows = []
        for (steam_id, ts), tile in found:
            if not names[steam_id]:
                continue
            row = {"slug": names[steam_id][0], "name": names[steam_id][1], "ts": ts, "char": tile["char"],
                   "asc": tile["asc"], "mode": tile["mode"], "deck": tile["deck"], "relics": tile["relics"]}
            if tile.get("build"):
                row["build"] = tile["build"]  # so the page draws the run with its own build's cards
            if tile["slot"] is not None:
                row["mp"] = True
            if tile.get("rec"):
                row["rec"] = tile["rec"]
            rows.append(row)
        rows.sort(key=lambda row: -row["ts"])
        previous = store.get(OP_RUNS_KEY)
        store.put(OP_RUNS_KEY, _pack({"v": 1, "built": int(now), "runs": rows}), {}, previous[2] if previous else None)
        print(json.dumps({"op_runs": len(rows)}))
    except Exception as e:  # noqa: BLE001
        print(json.dumps({"op_runs_failed": f"{type(e).__name__}: {e}"}))


def publish_hall(store, fame, streaks, now, names):
    """users/_hall.json.gz (hall.py), the Hall of Fame page's file, from every published run it
    counts. Best effort, like the OP runs file."""
    try:
        streaks = {run_id: record for run_id, record in streaks.items() if record}
        names = profile_names(store, [steam_id for steam_id, _ in [*fame, *streaks]], names)
        rows, runs = ([({"slug": names[steam_id][0], "name": names[steam_id][1], "ts": ts}, entry)
                       for (steam_id, ts), entry in kept.items() if names[steam_id]]
                      for kept in (fame, streaks))
        previous = store.get(HALL_KEY)
        store.put(HALL_KEY, _pack(hall.build(rows, now, runs)), {}, previous[2] if previous else None)
        print(json.dumps({"hall_runs": len(rows)}))
    except Exception as e:  # noqa: BLE001
        print(json.dumps({"hall_failed": f"{type(e).__name__}: {e}"}))


def publish_pick_screens(store, by_run, picks, benchmark, now):
    """The strong winning runs' card reward screens, for the pick model's training
    (PICK_SCREENS_KEY), then the training function is started when PICK_MODEL_FUNCTION names it.
    A run counts when it is rated OP (weight 2), Hype, "ahead" (weight 1), or Mid, "meeting" (weight 1),
    is not past PICK_MAX_DECK cards and is of a build since its character's last big card change. The runs
    carry an index, never a Steam id, and "top" for OP and Hype: the model is trained on all of them and
    checked only against top runs it has not seen (adding Mid wins raised that check, 2026-12-04). Best effort: a failure is logged and costs nothing else."""
    try:
        runs = []
        for run_id, pick in picks.items():
            fights = by_run.get(run_id)
            if not fights or pick["deck_size"] > PICK_MAX_DECK or not pick_screens.current(pick["character"], pick["build"]):
                continue
            reading = run_reading(act_readings(fights, benchmark["encounters"], benchmark["cuts"]), benchmark["cuts"])
            if not reading or not (reading["op"] or reading["verdict"] in ("ahead", "meeting")):
                continue
            runs.append({"run": str(len(runs)), "character": pick["character"], "ascension": pick["ascension"],
                         "build": pick["build"], "wt": 2 if reading["op"] else 1,
                         "top": bool(reading["op"] or reading["verdict"] == "ahead"), "screens": pick["screens"]})
        previous = store.get(PICK_SCREENS_KEY)
        store.put(PICK_SCREENS_KEY, _pack({"v": 1, "built": int(now), "runs": runs}), {}, previous[2] if previous else None)
        started = False
        function = os.environ.get("PICK_MODEL_FUNCTION")
        if function:
            try:
                import boto3
                boto3.client("lambda").invoke(FunctionName=function, InvocationType="Event", Payload=b"{}")
                started = True
            except Exception as e:  # noqa: BLE001
                print(json.dumps({"pick_model_start_failed": f"{type(e).__name__}: {e}"}))
        print(json.dumps({"pick_screens_candidates": len(picks), "pick_screens_runs": len(runs),
                          "pick_model_started": started}))
    except Exception as e:  # noqa: BLE001
        print(json.dumps({"pick_screens_failed": f"{type(e).__name__}: {e}"}))


def publish_mod_pack(store, benchmark, now):
    """The mod's snapshot (mod_pack.py). Best effort, like the showcase."""
    try:
        stats = store.get(STATS_KEY)
        if stats is None:
            raise RuntimeError("no totals to publish")
        acts = store.get(ACTS_KEY)  # absent until a recount: the pack then carries no per-act picks
        mod_pack.publish(store, benchmark, _unpack(stats[0]), now, acts=_unpack(acts[0]) if acts else None)
    except Exception as e:  # noqa: BLE001
        print(json.dumps({"mod_pack_failed": f"{type(e).__name__}: {e}"}))


def load_peaks(store):
    """(saved readings, etag) of PEAKS_KEY. A missing file is empty; so is an unreadable one, which is
    logged and written over."""
    etag = None
    try:
        got = store.get(PEAKS_KEY)
        if got is None:
            return {}, None
        etag = got[2]
        doc = _unpack(got[0])
        if doc["v"] != 1 or not isinstance(doc["runs"], dict):
            raise ValueError("not a file of saved readings")
        return doc["runs"], etag
    except Exception as e:  # noqa: BLE001 -- the logs are read again
        print(json.dumps({"showcase_peaks_unreadable_failed": f"{type(e).__name__}: {e}"}))
        return {}, etag


def peaks_of(store, saved, item):
    """(peaks, entry to save) of one (run id, fights, facts): {} and None for a run with no event log.
    For a run with a saved reading, the log's version tag is asked for without its body, which is
    fetched only when the reading is of another log, other inputs or other reading code."""
    (steam_id, _), _, f = item
    key = telemetry_key(steam_id, f["ts"])
    entry = saved.get(f"{steam_id}/{f['ts']}")
    tag = None
    if entry is not None:  # with nothing saved there is nothing to compare the tag with
        tag = store.etag(key)
        if tag is None:
            return {}, None
    inputs = (f["slot"], f.get("timeline"), f.get("logHealth"), f.get("build"))
    hashed = hashlib.sha256(json.dumps(inputs, sort_keys=True).encode()).hexdigest()[:16]
    if (isinstance(entry, list) and len(entry) == 2 and entry[0] == [tag, hashed, CACHE_VERSION]
            and isinstance(entry[1], dict)
            and all(k in ("blocked", "held", "hit") and type(n) in (int, float) for k, n in entry[1].items())):
        return entry[1], entry
    got = store.get(key)
    if got is None:
        return {}, None
    with _PARSE_LOCK:  # one unpacked log at a time; only the downloads overlap
        peaks = showcase.turn_peaks(_unpack(got[0]), *inputs)
    return peaks, [[got[2], hashed, CACHE_VERSION], peaks]  # the tag of the body that was read


def publish_showcase(store, by_run, facts, benchmark, now):
    """The home page's showcase from the same runs. Best effort: a failure here is logged and
    never costs the benchmark above. The profile names and the event logs' readings (peaks_of) are
    fetched by a pool of READ_WORKERS threads; the candidates keep the order of `by_run`."""
    try:
        since = now - showcase.WINDOW_DAYS * 86400
        wanted = [(run_id, fights, facts[run_id]) for run_id, fights in by_run.items()
                  if facts.get(run_id) and facts[run_id]["ts"] >= since]
        with ThreadPoolExecutor(max_workers=READ_WORKERS) as pool:
            steam_ids = list(dict.fromkeys(run_id[0] for run_id, _, _ in wanted))
            names = dict(zip(steam_ids, pool.map(partial(profile_name, store), steam_ids)))
            named = [item for item in wanted if names[item[0][0]]]
            saved, saved_etag = load_peaks(store)
            readings = list(pool.map(partial(peaks_of, store, saved), named))
        candidates, keep = [], {}
        for (run_id, fights, f), (peaks, entry) in zip(named, readings):
            slot = f["slot"]
            name = names[run_id[0]]
            c = {"slug": name[0], "name": name[1], "ts": f["ts"], "char": f["char"],
                 "asc": f["asc"], "deck": f["deck"], "syn": f.get("syn"), "multiplayer": slot is not None,
                 "mode": f.get("mode", "standard"),
                 "op": f["standard"] and showcase.is_op(fights, benchmark["encounters"], benchmark["cuts"], slot),
                 "boss_no_damage": f["boss_no_damage"]}
            c.update(peaks)
            if entry:
                keep[f"{run_id[0]}/{f['ts']}"] = entry
            candidates.append(c)
        previous = store.get(SHOWCASE_KEY)
        store.put(SHOWCASE_KEY, _pack(showcase.build(candidates, now)), {}, previous[2] if previous else None)
        print(json.dumps({"showcase_candidates": len(candidates)}))
        if keep != saved:
            try:
                store.put(PEAKS_KEY, _pack({"v": 1, "runs": keep}), {}, saved_etag)
            except Exception as e:  # noqa: BLE001 -- the next night reads the logs again
                print(json.dumps({"showcase_peaks_save_failed": f"{type(e).__name__}: {e}"}))
    except Exception as e:  # noqa: BLE001
        print(json.dumps({"showcase_failed": f"{type(e).__name__}: {e}"}))
