"""Whole-site rules on the published site-wide files.

Every rule recounts its figures from the run files (and, where a figure is one of the mod log's, from the
log or from the run's own published record) and compares them with the published file once. A list is
compared as a whole: its rows, their order, and who is left out. The one thing taken from the published
runs is what each run was offered and which event options it took, which the per-run rules check against
the run file.

The nightly files are older than the newest runs, and are judged against the uploads that existed when they
were built. A build takes at most WINDOW from listing the uploads to publishing. A run first uploaded after the
build cannot be in the file and excuses nothing. One first uploaded inside that window may or may not be in it:
it is neither required nor refused. A list row or a record figure of a run that any upload since the window
opened holds is kept as published, as that upload may have replaced the record; the fight averages, which read
run files only, go by the first upload. A published run whose run file is gone excuses only the figures that
adding it (as its published record has it) could explain. Left-out figures are always listed with their count.

A nightly file built before the data was rebuilt holds the old data's figures: what does not match in it is
not proven either way. It is reported row by row as "could not judge" and the check does not pass. A file is
taken as older than a rebuild when most profile summaries with no upload since it was written were rewritten
after that.

listing.json sits in the data folder, and the rules of the nightly files fail without it: file times are never
guessed. The daily tool writes it from the store's LastModified of every key under users/, raw/ and mod/, and
it never leaves the machine:
{"users/<slug>.json.gz": epoch seconds, "users/<slug>/<month>.json.gz": epoch seconds,
 "users/_fight-demand.json.gz": epoch seconds, "raw/<account>/<file>": epoch seconds}
aside.json, beside it, names the runs of each upload the tool set aside:
{"raw/<account>/<file>": [start_time, ...]}
"""
import datetime
import functools
import gzip
import hashlib
import json
import math
import operator
import re
import statistics
import sys
from collections import Counter, defaultdict
from pathlib import Path

from game_builds import build_key
from game_data_resolver import Resolver
from number_checks.base import Rows, Rule, Skipped, differs

ROOT = Path(__file__).resolve().parents[2]
WINDOW = 15 * 60  # the longest a nightly build takes from listing the uploads to publishing (Lambda's limit)
NIGHTLY = {"hall": ("users/_hall.json.gz", "built"), "op": ("users/_op-runs.json.gz", "built"),
           "showcase": ("users/_showcase.json.gz", "at"), "pack": ("mod/v1/pack.json.gz", "built"),
           "fight": ("users/_fight-demand.json.gz", None)}
ASSISTED = {"spireadvisor", "speedx"}  # auto-play mods: their runs feed no site-wide figure
UNCOUNTED_MODES = ("daily", "blitz", "custom")  # the site totals count these in allRuns only
OWN_LIST_MODES = UNCOUNTED_MODES  # the showcase lists these apart
RECORD_MODES = ("standard", "dread")  # the modes the Hall of Fame counts
CHARS = {"DEFECT", "FOOL", "IRONCLAD", "NECROBINDER", "REGENT", "SILENT"}
TOP, SHOWCASE_TOP, STREAK_MIN, LAST_ACT = 10, 30, 2, 3
SLOTS = 10  # [picked, wins, bought, wins, offers, wins skipped, granted, wins, shop offers, shop wins skipped]
# The players' own pets, listed beside the enemies in a room's monster_ids (game source: Models/Monsters).
PETS = {"MONSTER.OSTY", "MONSTER.PAELS_LEGION", "MONSTER.BYRDPIP"}
# Revives through forms of 100, 200 and 300, or 111, 212 and 313 with Tough Enemies (Models/Monsters/TestSubject.cs).
PHASES = {"MONSTER.TEST_SUBJECT": (600, 636)}
TOUGH = 8  # the ascension from which enemies are tuned differently (Tough Enemies)
SPAWNS_LISTED = (0, 106)  # from this version monster_ids also lists enemies that join mid-fight
ACT_MIN, OP_ACTS = 3, {1, 2}
FUR_COAT = "RELIC.FUR_COAT"
MAP_OK = {"Monster": {"monster"}, "Elite": {"elite"}, "Shop": {"shop"}, "Treasure": {"treasure"},
          "RestSite": {"rest_site"}, "Unknown": {"unknown", "monster", "elite", "shop", "treasure"}}
RAW_STAMP = re.compile(r"(\d{8}T\d{6})Z-")


# -- Reading ------------------------------------------------------------------

@functools.lru_cache(maxsize=32)
def _parse(path, stamp):
    opener = gzip.open if path.endswith(".gz") else open
    with opener(path, "rt", encoding="utf-8") as f:
        return json.load(f)


def load(data, name):
    """A file of the data folder, parsed once per process, or None when it is not there."""
    path = Path(data) / name
    if not path.is_file():
        return None
    stat = path.stat()
    return _parse(str(path), (stat.st_mtime_ns, stat.st_size))


def listing(data):
    """{key: last modified, unix seconds} as the daily tool wrote it, {} without one."""
    return load(data, "listing.json") or {}


class NoListing(Exception):
    """The data folder does not say when its files changed."""


def need_listing(data, name):
    """Fails a rule of a nightly file that is here while the folder cannot say when its files changed."""
    path, key = NIGHTLY[name]
    if load(data, path) is not None and (not listing(data) or not key and path not in listing(data)):
        raise NoListing(f"listing.json does not give the file times {name} needs")


def built(data, name):
    """When a nightly file was built, or None when it is not there or nothing says."""
    path, key = NIGHTLY[name]
    doc = load(data, path)
    if doc is None:
        return None
    return doc.get(key) if key else listing(data).get(path)


@functools.lru_cache(maxsize=1024)
def _late_starts(folder, cutoff):
    """start_time of every run in an account's upload files stamped after `cutoff`."""
    return frozenset(ts for path in Path(folder).glob("*.gz") if stamped(path) > max(cutoff, 0)
                     for ts in _starts_in(path))


def _starts_in(path):
    with gzip.open(path, "rt", encoding="utf-8") as f:
        for line in f:
            try:
                yield json.loads(line).get("start_time")
            except (ValueError, AttributeError):
                continue


@functools.lru_cache(maxsize=64)
def _first_stamps(folder):
    """{start_time: stamp of the first upload holding it}. Read only for an account that uploaded after a build."""
    out = {}
    for path in sorted(Path(folder).glob("*.gz"), key=stamped):
        for ts in _starts_in(path):
            out.setdefault(ts, stamped(path))
    return out


def _absent_uploads(player):
    """Stamps of the uploads listed for a player's account that the data folder does not hold (set aside)."""
    cached = player.__dict__.get("_absent")
    if cached is None:
        prefix = f"raw/{player.account}/"
        cached = player.__dict__["_absent"] = tuple(
            (key, stamp) for key in listing(player.data) if key.startswith(prefix)
            and (stamp := stamped(Path(key))) and not (player.data / key).is_file())
    return cached


def _replaced_unseen(player, ts, at):
    """Whether an upload set aside, stamped since the build's window opened, holds the run: it may have replaced
    the published record. Only the runs aside.json names for it; nothing else is guessed."""
    prefix = f"raw/{player.account}/"
    return any(key.startswith(prefix) and stamped(Path(key)) > at - WINDOW and ts in starts
               for key, starts in (load(player.data, "aside.json") or {}).items())


def first_uploaded_since(player, ts, at):
    """Whether the run's first upload is inside the window of a build at `at`, or after it."""
    if not player.account:
        return False
    folder = str(player.data / "raw" / player.account)
    return ts in _late_starts(folder, at - WINDOW) and _first_stamps(folder)[ts] > at - WINDOW


def fight_view(run):
    """What the fight averages read of one uploaded copy of a run."""
    mod = run.get("slay_my_stats_mod") or {}
    return {**{k: run.get(k) for k in ("map_point_history", "win", "was_abandoned", "game_mode", "ascension",
                                       "build_id")},
            "players": [[p.get("character"), p.get("relics")] for p in run.get("players") or []],
            "debug": mod.get("used_debug_command"), "maps": mod.get("maps")}


@functools.lru_cache(maxsize=64)
def _rewritten(folder, cutoff):
    """{start_time: encounters of both copies} of the runs uploaded again after `cutoff` with other fights
    than the last copy from before it: the file holds that copy's, and the run file read here is the newer."""
    late = _late_starts(folder, cutoff)
    before, out = {}, {}
    for path in sorted(Path(folder).glob("*.gz"), key=stamped) if late else ():
        with gzip.open(path, "rt", encoding="utf-8") as f:
            for line in f:
                try:
                    run = json.loads(line)
                    ts = run.get("start_time")
                except (ValueError, AttributeError):
                    continue
                if ts not in late:
                    continue
                view = fight_view(run)
                if stamped(path) <= cutoff:
                    before[ts] = view
                elif ts in before and view != before[ts]:
                    out.setdefault(ts, set()).update(
                        room["model_id"] for copy in (before[ts], view) for node in nodes_of(copy)
                        for room in node.get("rooms") or [] if room.get("model_id"))
    return out


def left_out(player, ts, at):
    """Whether a run, or its published record, may be newer than a file built at `at`."""
    return bool(player.account) and (ts in _late_starts(str(player.data / "raw" / player.account), at - WINDOW)
                                     or _replaced_unseen(player, ts, at))


def too_new(player, ts, at, gone):
    """Whether a file built at `at` cannot hold the run at all. `gone`: its run file is not here."""
    if ts > at:
        return True
    if not player.account:
        return False
    if gone:
        # an upload aside.json names the runs of can make only those newer
        named = load(player.data, "aside.json") or {}
        stamps = [stamp for key, stamp in _absent_uploads(player) if key not in named or ts in named[key]]
        return bool(stamps) and min(stamps) > at
    folder = str(player.data / "raw" / player.account)
    return ts in _late_starts(folder, at) and _first_stamps(folder)[ts] > at


def stamped(path):
    """The upload time a raw file's name carries, or 0."""
    stamp = RAW_STAMP.match(path.name)
    return 0 if not stamp else datetime.datetime.strptime(stamp[1], "%Y%m%dT%H%M%S").replace(
        tzinfo=datetime.timezone.utc).timestamp()


def built_before_data(data, name):
    """Whether the data was rebuilt after a nightly file was built."""
    at = built(data, name)
    if at is None:
        return False
    # Rewrites before `at` do not count: a file built minutes after a rebuild holds the new data. A rebuild that
    # overlapped the build leaves mismatches, and those fail like any other.
    cutoff, modified = at, listing(data)
    # An upload rewrites its own profile. A rebuild also rewrites the profiles nothing was uploaded to.
    summaries = [t for key, t in modified.items() if re.fullmatch(r"users/[^/_][^/]*\.json\.gz", key)]
    uploaders = len({key.split("/")[1] for key, t in modified.items() if key.startswith("raw/") and t > cutoff})
    quiet = max(len(summaries) - uploaders, 0)
    return sum(t > cutoff for t in summaries) - uploaders > quiet / 2


def as_of_build(name, finish):
    """`finish`, where what does not match a file built before a rebuild is returned apart, as a fourth value:
    rows that could not be judged."""
    def judged(data, partials):
        need_listing(data, name)
        n, bad, unjudged = finish(data, partials)
        if bad and built_before_data(data, name):
            return max(n - len(bad), 0), [], unjudged, bad
        return n, bad, unjudged
    return judged


def assisted_mods(mods):
    return any(str((m.get("id") if isinstance(m, dict) else m) or "").strip().lower() in ASSISTED
               for m in mods or [])


def nodes_of(doc):
    return [n for act in doc.get("map_point_history") or [] if isinstance(act, list) for n in act]


def facts(player):
    """{ts: what the rules read off one published run}, worked out once for all of them. `doc` is None
    where the run file is gone, or is a multiplayer one that does not name the uploader: that file is
    then `unseated`, for the rules that need no seat."""
    cached = player.__dict__.get("_site_facts")
    if cached is not None:
        return cached
    ats = {name: built(player.data, name) for name in NIGHTLY} if listing(player.data) else {}
    out = player.__dict__["_site_facts"] = {}
    for ts, pub in player.pubs.items():
        doc, seat = player.docs.get(ts), player.seats.get(ts)
        unseated = None
        if doc is not None and (seat is None or seat >= len(doc.get("players") or [])):
            unseated, doc = doc, None  # a multiplayer run that does not name the uploader
        assisted = pub.get("assisted") is True or assisted_mods(pub.get("mods")) or any(
            assisted_mods((c.get("slay_my_stats_mod") or {}).get("mods")) for c in player.copies.get(ts) or [])
        # the fight averages read run files only: a later copy matters only where its fights differ (_rewritten)
        left = {name for name, at in ats.items() if at is not None and (
            doc is None and not (name == "fight" and unseated) or
            (first_uploaded_since if name == "fight" else left_out)(player, ts, at))}
        newer = {name for name in left
                 if too_new(player, ts, ats[name], doc is None and not (name == "fight" and unseated))}
        f = out[ts] = {"ts": ts, "pub": pub, "doc": doc, "assisted": assisted, "left": left, "newer": newer,
                       "unseated": unseated}
        if doc is None:
            continue
        players = doc["players"]
        me = players[seat]
        f.update(seat=seat, player=me, won=bool(doc.get("win")) and not doc.get("was_abandoned"),
                 mode=doc.get("game_mode") or "standard", asc=doc.get("ascension"),
                 char=str(me.get("character") or "").replace("CHARACTER.", ""), mp=len(players) > 1,
                 nodes=nodes_of(doc), build=doc.get("build_id"))
    return out


def deck_ids(f):
    return [c["id"] for c in f["player"].get("deck") or [] if isinstance(c, dict) and c.get("id")]


def relic_ids(f):
    return [r["id"] for r in f["player"].get("relics") or [] if isinstance(r, dict) and r.get("id")]


def counted(f):
    """Whether a run is in the site-wide totals at all."""
    return not f["assisted"] and f["pub"].get("floor") not in (0, 1, 2)


def cohort(f):
    asc = f["asc"]
    return "dread" if f["mode"] == "dread" else str(asc) if type(asc) is int and asc >= 0 else "unknown"


def lane(mp):
    return "multi" if mp else "solo"


def positive(value):
    return type(value) in (int, float) and value > 0


def record(pub, name):
    return (pub.get("records") or {}).get(name) or {}


# -- Lists ---------------------------------------------------------------------

def list_check(field, published, expected):
    """A published list against the recounted one, as one finding at the first row that differs."""
    if published == expected:
        return []
    at = next((i for i, (a, b) in enumerate(zip(published, expected)) if a != b),
              min(len(published), len(expected)))
    row = lambda rows: rows[at] if at < len(rows) else "no row"
    return [(f"{field}[{at}]", row(published), row(expected))]


GONE_NOTE = "figures a missing run file could explain"


def unsure_note(count, what="figures a left-out run or a missing run file could explain"):
    return [Rows(f"{what} ({count})", count)] if count else []


def counted_rows(found, kept):
    """The rows of a list that were judged: those kept as published never count as passed."""
    return len(found) - kept if kept else max(len(found), 1)


# -- Player list ----------------------------------------------------------------

def player_list_partial(player):
    rows, gone = [], []
    for ts, f in facts(player).items():
        if f["doc"] is None:
            pub = f["pub"]
            if not f["assisted"]:
                gone.append((ts, bool(pub.get("won")), pub.get("asc"), pub.get("mode") or "standard",
                             pub.get("char")))
        elif not f["assisted"]:
            rows.append((ts, f["won"], f["asc"], f["mode"], f["char"]))
    return {"rows": rows, "gone": gone}


def roster(rows):
    out = {"runs": len(rows), "wins": 0, "a10": 0, "low": 0, "dread": 0, "last": 0, "chars": {}}
    for ts, won, asc, mode, char in rows:
        out["last"] = max(out["last"], ts)
        cell = out["chars"].setdefault(char, [None, 0])
        if not won:
            continue
        number = type(asc) is int
        out["wins"] += 1
        out["a10"] += asc == 10 and mode in RECORD_MODES
        out["low"] += mode == "standard" and number and asc < 10
        if mode == "dread":
            out["dread"] += 1
            cell[1] = 1
        elif mode == "standard" and number and (cell[0] is None or asc > cell[0]):
            cell[0] = asc
    return out


def roster_fits(key, got, base, full):
    """Whether a player list figure lies between the count without the runs that have no file and with them."""
    if key == "last":
        return got in (base["last"], full["last"])
    return type(got) is int and base[key] <= got <= full[key]


def cell_fits(got, char, base, gone):
    """The same for a character's [highest standard ascension won, won on dread]."""
    cells = [roster([*base, row])["chars"].get(char) for row in gone if row[4] == char]
    if not cells:
        return False
    have = roster(base)["chars"].get(char)
    if got is None:
        return have is None
    full = roster([*base, *gone])["chars"][char]
    ascensions = {c[0] for c in (have or [None, 0], *cells)}
    return got[0] in ascensions and got[1] in ((have or [None, 0])[1], full[1])


def player_list_finish(data, partials):
    doc = load(data, "users/_index.json.gz")
    if doc is None:
        return 0, [], []
    listed = {p["slug"]: p for p in doc.get("players") or []}
    n, bad, unjudged, unsure = 0, [], [], 0
    for slug in sorted(set(listed) | set(partials)):
        mine = partials.get(slug)
        if mine is None:
            n += 1
            bad.append((f"players[{slug}]", "listed", "no published profile"))
            continue
        rows, gone = mine["rows"], mine["gone"]
        entry, want, full = listed.get(slug), roster(rows), roster([*rows, *gone])
        if gone and not want["runs"] and full["runs"] and (entry is None or entry.get("runs", 0) <= full["runs"]):
            unsure += 1
            continue
        if entry is None or not want["runs"]:
            n += 1
            if bool(entry) != bool(want["runs"]):
                bad.append((f"players[{slug}]", "listed" if entry else "not listed",
                            "listed" if want["runs"] else "not listed"))
            continue
        for key in ("runs", "wins", "a10", "low", "dread", "last"):
            if entry.get(key) != want[key] and gone and roster_fits(key, entry.get(key), want, full):
                unsure += 1
                continue
            n += 1
            bad += differs(f"players[{slug}].{key}", entry.get(key), want[key])
        for char in sorted(set(want["chars"]) | set(entry.get("chars") or {}), key=str):
            got = (entry.get("chars") or {}).get(char)
            if got != want["chars"].get(char) and cell_fits(got, char, rows, gone):
                unsure += 1
                continue
            n += 1
            bad += differs(f"players[{slug}].chars.{char}", got, want["chars"].get(char))
    return n, bad, unjudged + unsure_note(unsure, GONE_NOTE)


# -- Pick and event totals --------------------------------------------------------

def offer_slots(pub, kind, won):
    """(item, floor index, the slot counts) of each offer row of a published run that counts."""
    offered = pub.get("cardsOffered" if kind == "cards" else "relicsOffered") or {}
    # An Ancient offers at least three relics: a node listing one that was not handed over is an old
    # record that kept only the relic taken, which counts as handed over.
    alone = Counter((o.get("floor"), o.get("enc")) for rows in offered.values() for o in rows
                    if o.get("type") == "ancient" and not o.get("granted")) if kind == "relics" else {}
    for item, rows in offered.items():
        for o in rows:
            partial = bool(alone) and o.get("type") == "ancient" and alone[o.get("floor"), o.get("enc")] == 1
            granted, picked = bool(o.get("granted")) or partial, bool(o.get("picked"))
            if o.get("void") or (partial and not picked):
                continue
            # A shop row is a shelf card or relic with a price: a reward screen's row there is not for sale.
            shelf = o.get("type") == "shop" and not granted and not o.get("reward")
            bought = picked and shelf
            yield item, o.get("floor"), (int(picked), int(picked and won), int(bought), int(bought and won),
                                         int(not granted), int(won and not picked), int(granted),
                                         int(granted and won), int(shelf), int(shelf and won and not picked))


@functools.lru_cache(maxsize=4)
def _version_data(root):
    """(card: build of its last change, the builds with game data, the first of them)."""
    versions = json.loads((Path(root) / "card_versions.json").read_text(encoding="utf-8"))
    resolver = Resolver(Path(root))
    builds = set(resolver.builds)
    builds |= {b for b, target in resolver.policy["mappings"].items() if target in resolver.builds}
    first = min(map(build_key, resolver.builds)) if resolver.builds else None
    return versions, frozenset(builds), first


@functools.lru_cache(maxsize=4096)
def counts_since(build, since):
    """Whether a run of `build` counts toward a card last changed in `since`: not older than the change,
    and placeable (its build has game data, or is older than the first build that has)."""
    _, builds, first = _version_data(str(ROOT))
    key, floor = build_key(build or ""), build_key(since or "")
    if key is None or floor is None or key < floor:
        return False
    return build in builds or first is None or key < first


def add_slots(total, key, slots):
    have = total.get(key)
    total[key] = list(slots) if have is None else list(map(operator.add, have, slots))


def add_picks(picks, f, late, group):
    """One run's offers into {(late, mode, act, cohort, char, kind, item): the slot counts}, act "x"
    for a floor in no act. A card also counts under "cardsSince" when the run is since its change."""
    versions = _version_data(str(ROOT))[0]
    acts = [str(a + (node.get("map_point_type") == "boss"))  # a boss's reward counts toward the next act
            for a, floors in enumerate(f["doc"].get("map_point_history") or [], 1) for node in floors or []]
    acts = [a if int(a) <= LAST_ACT else "x" for a in acts]
    mode, char, won = lane(f["mp"]), f["char"], f["won"]
    for kind in ("cards", "relics"):
        for item, floor, slots in offer_slots(f["pub"], kind, won):
            act = acts[floor] if type(floor) is int and 0 <= floor < len(acts) else "x"
            add_slots(picks, (late, mode, act, group, char, kind, item), slots)
            if kind == "cards" and item in versions and counts_since(f["build"], versions[item]):
                add_slots(picks, (late, mode, act, group, char, "cardsSince", item), slots)


def add_events(events, f, late, group):
    """One run's event visits into {(late, mode, cohort, char, event, ...): n}."""
    key, won = (late, lane(f["mp"]), group, f["char"]), f["won"]
    for event, option, grants, *history in f["pub"].get("events") or []:
        def taken(*at, given=()):
            events[(*key, event, *at, "taken")] += 1
            events[(*key, event, *at, "wins")] += won
            for g in given:
                events[(*key, event, *at, "grant", g)] += 1

        events[(*key, event, "v")] += 1
        taken("o", option, given=grants)
        if history:
            events[(*key, event, "h")] += 1
            first = True
            for _, stage, choice in history[0]:
                if stage:
                    taken("s", stage, choice, given=grants if first else ())
                    first = False


def add_held(held, f, late, decks, relics):
    """One run's character, cards and relics into {(late, mode, kind, item, 0 runs or 1 wins): n}."""
    mode = lane(f["mp"])
    for kind, items in (("chars", [f["char"]]), ("cards", set(decks)), ("relics", set(relics))):
        for item in items:
            held[late, mode, kind, item, 0] += 1
            held[late, mode, kind, item, 1] += f["won"]


def walked(player):
    """The counts of every run in the totals, walked once for the rules that read them. "late" is 1 for a
    run the mod pack may be too old to hold and 2 for one it cannot hold. "gone" lists the published
    records of counted runs without a run file, "missing" those of them the pack could hold."""
    cached = player.__dict__.get("_site_walk")
    if cached is not None:
        return cached
    picks, events, held, gone, missing = {}, Counter(), Counter(), [], []
    for f in facts(player).values():
        if not counted(f):
            continue
        if f["pub"].get("mode") in UNCOUNTED_MODES:
            continue
        if f["doc"] is None:
            gone.append(f["pub"])
            if "pack" not in f["newer"]:
                missing.append(f["pub"])
        elif f["mode"] not in UNCOUNTED_MODES:
            late, group = 2 if "pack" in f["newer"] else int("pack" in f["left"]), cohort(f)
            add_picks(picks, f, late, group)
            add_events(events, f, late, group)
            add_held(held, f, late, deck_ids(f), relic_ids(f))
    out = player.__dict__["_site_walk"] = {"picks": picks, "events": events, "held": held, "gone": gone,
                                           "missing": missing}
    return out


def published_picks(stats, acts, kinds):
    """The same flat count read from _stats.json.gz and _stats_acts.json.gz for the kinds named, and
    which slots each of the two files holds completely ({per act: slots})."""
    out, given = Counter(), {}

    def table(mode, act, group, by_char, slots):
        for char, tables in (by_char or {}).items():
            for kind in kinds:
                for item, q in (tables.get(kind) or {}).items():
                    for slot, n in enumerate(q):
                        if slot in slots:
                            out[mode, act, group, char, kind, item, slot] += n

    for doc, per_act in ((stats, False), (acts, True)):
        # Without givenVersion the granted wins are not complete, without shopVersion the two shop slots.
        slots = given[per_act] = {i for i in range(SLOTS)
                                  if (i != 7 or doc.get("givenVersion")) and (i < 8 or doc.get("shopVersion"))}
        for mode in ("solo", "multi"):
            m = doc.get(mode) or {}
            if per_act:
                for act, grouped in (m.get("actPicks") or {}).items():
                    table(mode, act, "", grouped.get("picks"), slots)
                    for group, by_char in (grouped.get("asc") or {}).items():
                        table(mode, act, group, by_char, slots)
            else:
                table(mode, "", "", m.get("picks"), slots)
                for group, grouped in (m.get("ascPicks") or {}).items():
                    table(mode, "", group, grouped.get("picks"), slots)
    return out, given


def published_events(stats):
    out = Counter()
    for mode in ("solo", "multi"):
        m = stats.get(mode) or {}
        tables = [("", m.get("picks"))] + [(g, v.get("picks")) for g, v in (m.get("ascPicks") or {}).items()]
        for group, by_char in tables:
            for char, kinds in (by_char or {}).items():
                for event, ev in (kinds.get("events") or {}).items():
                    key = (mode, group, char, event)

                    def row(at, value):
                        taken, wins, *given = value
                        out[(*key, *at, "taken")] += taken
                        out[(*key, *at, "wins")] += wins
                        for g, count in (given[0] if given else {}).items():
                            out[(*key, *at, "grant", g)] += count

                    out[(*key, "v")] += ev.get("v", 0)
                    out[(*key, "h")] += ev.get("h", 0)
                    for option, value in (ev.get("o") or {}).items():
                        row(("o", option), value)
                    for stage, choices in (ev.get("s") or {}).items():
                        for choice, value in choices.items():
                            row(("s", stage, choice), value)
    return out


def field_name(key):
    return ".".join(str(k) for k in key if k != "")


def flat_check(published, wants, touched):
    """Flat counts against one or more recounts of them: a figure passes when it equals any, is not
    judged when `touched(key, got)` says a left-out run could explain it, and fails otherwise. A figure that
    is zero everywhere is no figure."""
    n, bad, unsure = 0, [], 0
    for key in set(published).union(*wants):
        got = published.get(key, 0)
        if any(math.isclose(got, want.get(key, 0), abs_tol=0.05) for want in wants):
            if got:
                n += 1
        elif touched(key, got):
            unsure += 1
        else:
            n += 1
            bad.append((field_name(key), got, wants[0].get(key, 0)))
    bad.sort(key=lambda b: b[0])
    return n, bad, unsure


def gone_walk(pubs):
    """The most that runs without a run file could have added, as `walked` counts, from their published
    records. Their acts are unknown, so their offers are all under act "x"."""
    walk = {"picks": {}, "events": Counter(), "held": Counter()}
    for pub in pubs:
        f = {"doc": {}, "pub": pub, "mp": bool(pub.get("mp")), "char": pub.get("char"),
             "won": bool(pub.get("won")), "build": pub.get("build")}
        group = cohort({"asc": pub.get("asc"), "mode": pub.get("mode")})
        add_picks(walk["picks"], f, 0, group)
        add_events(walk["events"], f, 0, group)
        add_held(walk["held"], f, 0, [c.get("id") for c in pub.get("finalDeck") or []],
                 [r.get("id") for r in pub.get("finalRelics") or []])
    return walk


def merged(partials):
    """(recounted totals, the most the runs without a file could add to each)."""
    totals, gone = {}, {}
    for part in partials.values():
        for into, counts in ((totals, part["totals"]), (gone, part["gone"])):
            for key, n in counts.items():
                if type(n) is list:
                    add_slots(into, key, n)
                else:
                    into[key] = into.get(key, 0) + n
    return totals, gone


def flat_slots(totals):
    return {(*key, slot): n for key, slots in totals.items() for slot, n in enumerate(slots)}


def act_rows(picks):
    out = {}
    for (_, mode, act, group, char, kind, item), slots in picks.items():
        if kind != "cardsSince":
            add_slots(out, (mode, act, "", char, kind, item), slots)
            add_slots(out, (mode, act, group, char, kind, item), slots)
    return out


def since_rows(picks):
    out = {}
    for (_, mode, act, group, char, kind, item), slots in picks.items():
        if kind == "cardsSince":
            for a in ("",) if act == "x" else ("", act):
                add_slots(out, (mode, a, "", char, kind, item), slots)
                add_slots(out, (mode, a, group, char, kind, item), slots)
    return out


def event_rows(events):
    out = Counter()
    for (_, mode, group, *rest), n in events.items():
        out[(mode, "", *rest)] += n
        out[(mode, group, *rest)] += n
    return out


def act_totals_partial(player):
    walk = walked(player)
    totals = {k: v for k, v in act_rows(walk["picks"]).items() if k[1] != "x"}
    return {"totals": totals, "gone": act_rows(gone_walk(walk["gone"])["picks"])}


def card_since_partial(player):
    walk = walked(player)
    return {"totals": since_rows(walk["picks"]), "gone": since_rows(gone_walk(walk["gone"])["picks"])}


def event_totals_partial(player):
    walk = walked(player)
    return {"totals": event_rows(walk["events"]), "gone": event_rows(gone_walk(walk["gone"])["events"])}


def within(want, share, bound):
    """Whether a published figure could be the recount plus some of what the runs without a file hold."""
    return lambda key, got: want.get(key, 0) - 0.05 <= got <= want.get(key, 0) + share.get(bound(key), 0) + 0.05


def _picks_finish(data, partials, keep, kinds):
    stats, acts = load(data, "users/_stats.json.gz"), load(data, "users/_stats_acts.json.gz")
    if stats is None or acts is None:
        return 0, [], []
    published, slots = published_picks(stats, acts, kinds)
    want, gone = merged(partials)
    published = {k: v for k, v in published.items() if keep(k)}
    want = {k: v for k, v in flat_slots(want).items() if k[6] in slots[bool(k[1])]}
    share = flat_slots(gone)
    # A run without its file has no known act (its rows are under "x" or ""), so its whole count bounds
    # what it could add to any one act.
    whole = Counter()
    for (mode, _, *rest), n in share.items():
        whole[(mode, *rest)] += n
    n, bad, unsure = flat_check(published, [want], within(want, whole, lambda k: (k[0], *k[2:])))
    return n, bad, unsure_note(unsure, GONE_NOTE)


def act_totals_finish(data, partials):
    return _picks_finish(data, partials, lambda k: k[1] != "", ("cards", "relics"))


def card_since_finish(data, partials):
    return _picks_finish(data, partials, lambda k: True, ("cardsSince",))


def event_totals_finish(data, partials):
    stats = load(data, "users/_stats.json.gz")
    if stats is None:
        return 0, [], []
    want, gone = merged(partials)
    n, bad, unsure = flat_check(published_events(stats), [want], within(want, gone, lambda k: k))
    return n, bad, unsure_note(unsure, GONE_NOTE)


# -- Fights ---------------------------------------------------------------------

def off_map(doc):
    """Whether the history has a room off the path the mod recorded on its map: what the debug console's
    room commands leave."""
    maps = (doc.get("slay_my_stats_mod") or {}).get("maps")
    history = doc.get("map_point_history") or []
    for m in maps if isinstance(maps, list) else []:
        try:
            act = m["act"]
            if type(act) is not int or not 0 <= act < len(history):
                continue
            types = {(p[0], p[1]): p[2] for p in m["points"]}
            path = [types[c[0], c[1]] for c in m["path"] if (c[0], c[1]) in types]
            path = [t for t in path if isinstance(t, str)]
            i = 0
            for point in history[act]:
                kind = point.get("map_point_type")
                if kind in ("ancient", "boss"):
                    continue
                if i >= len(path):
                    break
                if kind not in MAP_OK.get(path[i], ()):
                    return True
                i += 1
        except (TypeError, KeyError, IndexError, AttributeError):
            continue
    return False


ENC, FLOOR, IDS, TURNS, TAKEN, GROSS, EACH, ACT, COAT, DIED_IN = range(10)


def fights_of(f):
    """The fights of one run that the averages and ratings read, or [] for a run they leave out whole:
    abandoned, auto-played, or with a sign of a debug console command. One fight is (encounter, floor,
    monsters, turns, mean taken less healed, mean taken, each seat's taken less healed, act, could be a
    Fur Coat fight, the player died in it)."""
    cached = f.get("_fights")
    if cached is not None:
        return cached
    out = f["_fights"] = []
    doc = f["doc"]
    mod = doc.get("slay_my_stats_mod") or {}
    rooms = [room for n in f["nodes"] for room in n.get("rooms") or []]
    if (doc.get("was_abandoned") or f["assisted"] or mod.get("used_debug_command") is True
            or any(r.get("monster_ids") and r.get("turns_taken") and not r.get("model_id") for r in rooms)
            or off_map(doc)):
        return out
    coat = min((r["floor_added_to_deck"] for p in doc["players"] for r in p.get("relics") or []
                if r.get("id") == FUR_COAT and type(r.get("floor_added_to_deck")) is int), default=math.inf)
    floor = 0
    for act, points in enumerate(doc.get("map_point_history") or []):
        for point in points:
            floor += 1
            stats = point.get("player_stats") or [{}]
            if any(c.get("choice") == FUR_COAT and c.get("was_picked")
                   for s in stats for c in s.get("relic_choices") or []):
                coat = min(coat, floor)
            for room in point.get("rooms") or []:
                if not (room.get("monster_ids") and room.get("turns_taken")):
                    continue
                each = tuple(max(0, (s.get("damage_taken") or 0) - (s.get("hp_healed") or 0)) for s in stats)
                gross = [s.get("damage_taken") or 0 for s in stats]
                out.append((room["model_id"], floor, tuple(m for m in room["monster_ids"] if m not in PETS),
                            room["turns_taken"], statistics.mean(each), statistics.mean(gross), each, act,
                            floor > coat and room["turns_taken"] == 1, False))
    # `stats` and `floor` are still the final floor's.
    if out and not doc.get("win") and out[-1][FLOOR] == floor and not any(
            (s.get("current_hp") or 0) > 0 or s.get("card_choices") or s.get("relic_choices") for s in stats):
        out[-1] = (*out[-1][:COAT], False, True)
    return out


def bench_run(f):
    """One run as the fight averages and ratings read it, or None."""
    fights = fights_of(f)
    if not fights:
        return None
    version = tuple(int(n) for n in re.findall(r"\d+", f["build"] or ""))
    first = f["doc"]["players"][0]
    return {"fights": fights, "asc": f["asc"] or 0, "coop": f["mp"], "won": bool(f["doc"].get("win")),
            "build": version, "char": str(first.get("character") or "").replace("CHARACTER.", "")}


@functools.lru_cache(maxsize=4)
def _monsters(root):
    return json.loads((Path(root) / "power_data.json").read_text(encoding="utf-8"))["monsters"]


def body_pool(monster):
    """(base, Tough Enemies) HP of one enemy from the game data, mid-range."""
    if monster in PHASES:
        return PHASES[monster]
    row = _monsters(str(ROOT)).get(monster) or {}
    lo, hi = row.get("hpMin") or (0, 0), row.get("hpMax") or (0, 0)
    return (lo[0] + hi[0]) / 2, (lo[1] + hi[1]) / 2


def quarter(values, worst=False):
    ordered = sorted(values)
    size = max(1, math.ceil(len(ordered) / 4))
    return statistics.median(ordered[-size:] if worst else ordered[:size])


def winners(rows):
    """What winning fights did: rows are (turns, taken, mean taken before healing)."""
    turns = [t for t, _, _ in rows]
    swings = [t - 1 for t in turns]  # a fight won gave the enemies one turn less
    out = {"turns": round(statistics.mean(turns), 2),
           "taken": round(statistics.mean(taken for _, taken, _ in rows), 2),
           "rate": round(sum(taken for _, taken, _ in rows) / sum(swings), 2) if sum(swings) else 0,
           "n": len(rows), "fast": round(quarter(turns), 2), "slow": round(quarter(turns, True), 2)}
    light = [taken / s for (_, taken, _), s in zip(rows, swings) if s]
    if light:
        out["light"], out["heavy"] = round(quarter(light), 2), round(quarter(light, True), 2)
    gross = [g / t for t, _, g in rows]
    out["gross"] = {"total": round(statistics.mean(g for _, _, g in rows), 2),
                    "rate": round(statistics.mean(gross), 2), "light": round(quarter(gross), 2),
                    "heavy": round(quarter(gross, True), 2)}
    return out


def encounter_table(runs):
    """{encounter: {pool, many, count, tiers}} from every run's fights."""
    rooms, wins = defaultdict(list), defaultdict(list)
    for r in runs:
        for x in r["fights"]:
            rooms[x[ENC]].append((r["build"], x[IDS]))
            if r["won"] and not x[COAT]:
                wins[x[ENC]].append((int(r["asc"] >= TOUGH), r["coop"], (x[TURNS], x[TAKEN], x[GROSS])))
    out = {}
    for enc, found in rooms.items():
        sizes = [len(ids) for build, ids in found if build >= SPAWNS_LISTED] or [len(ids) for _, ids in found]
        seen = Counter(sizes)
        line = []
        for tier in (0, 1):
            solo = [row for t, coop, row in wins[enc] if t == tier and not coop]
            party = [row for t, coop, row in wins[enc] if t == tier and coop]
            one = winners(solo or party) if len(solo or party) >= 3 else {}
            if len(party) >= 5:
                one["coop"] = winners(party)
            line.append(one)
        out[enc] = {"pool": [round(statistics.mean(sum(body_pool(m)[i] for m in ids) for _, ids in found))
                             for i in (0, 1)],
                    "many": max(sizes) > 1, "count": max(seen, key=lambda n: (seen[n], n)), "tiers": line}
    return out


def line_for(run, x, encounters):
    """The winners' line a fight reads against, or None."""
    d = encounters.get(x[ENC])
    if not d:
        return None
    line = d["tiers"][int(run["asc"] >= TOUGH)]
    how = line.get("coop", line) if run["coop"] else line
    return how if "turns" in how else None


def act_sums(run, encounters, seat=None, fights=None):
    """One row per act with enough fights to read: each fight against its own winners, the act summed.
    The fight the player died in counts its damage and no turns. `seat` reads that player's damage, else the
    mean."""
    fights = run["fights"] if fights is None else fights
    acts = defaultdict(list)
    for x in fights:
        if not x[COAT] and (how := line_for(run, x, encounters)):
            acts[x[ACT]].append((x, how))
    out = []
    for act in sorted(acts):
        part = acts[act]
        if len(part) < ACT_MIN:
            continue
        timed = [(x, how) for x, how in part if not x[DIED_IN]]
        turns = sum(x[TURNS] for x, _ in timed)
        won_turns = sum(how["turns"] for _, how in timed)
        taken = sum(x[TAKEN] if seat is None else x[EACH][seat] for x, _ in part)
        won_taken = sum(how["taken"] for _, how in part)
        out.append((act, turns, won_turns, taken, won_taken))
    return out


def ratio(turns, won_turns, taken, won_taken):
    return won_turns / turns, (won_taken + 1) / (taken + 1)


CUT_SCALE = 1e9


def at_cut(value):
    """A pace or guard as it is compared with a cut, to 9 decimals: atCut in js/run-detail.js."""
    return math.floor(value * CUT_SCALE + 0.5) / CUT_SCALE


def band(value, edges):
    value = at_cut(value)
    return "behind" if value < edges[0] else "ahead" if value > edges[1] else "meeting"


def verdict(pace, guard, cut):
    """By damage taken, unless it killed faster than 3 in 4 winners without taking more than the average."""
    held = band(guard, cut["guard"])
    return "ahead" if held == "meeting" and at_cut(pace) > cut["pace"][1] and at_cut(guard) >= 1 else held


def whole_run(rows):
    return ratio(*(sum(row[i] for row in rows) for i in (1, 2, 3, 4)))


def cuts_of(runs, encounters):
    """The quarters of winning players' acts, act by act, and of their runs as a whole. None when too
    few have won to have quarters."""
    by_act, totals = defaultdict(list), []
    for r in runs:
        if not r["won"]:
            continue
        for seat in range(len(r["fights"][0][EACH])):
            rows = act_sums(r, encounters, seat)
            if rows:
                totals.append(whole_run(rows))
            for row in rows:
                by_act[row[0]].append(ratio(*row[1:]))

    def quarters(pairs):
        return {name: [round(q, 3) for q in statistics.quantiles([p[i] for p in pairs], n=4)[::2]]
                for i, name in ((1, "guard"), (0, "pace"))}

    if len(totals) < 2 or any(len(v) < 2 for v in by_act.values()):
        return None
    return {"acts": [quarters(by_act[act]) for act in sorted(by_act)], "run": quarters(totals)}


def reading(run, encounters, cuts, seat=None, fights=None):
    """"op", "behind", "meeting" or "ahead", or None for a run with no act to read."""
    rows = act_sums(run, encounters, seat, fights)
    if not rows:
        return None
    cut = lambda act: cuts["acts"][act] if act < len(cuts["acts"]) else cuts["run"]
    ahead = {row[0] for row in rows if verdict(*ratio(*row[1:]), cut(row[0])) == "ahead"}
    return "op" if OP_ACTS <= ahead else verdict(*whole_run(rows), cuts["run"])


def is_op(run, encounters, cuts, seat=None, fights=None):
    if run is None:
        return False
    fights = run["fights"] if fights is None else fights
    if seat is not None:
        fights = [x for x in fights if seat < len(x[EACH])]
    return reading(run, encounters, cuts, seat, fights) == "op"


def demand_lines(runs):
    """The whole of _fight-demand.json.gz from the runs."""
    encounters = encounter_table(runs)
    cuts = cuts_of(runs, encounters)
    ratings = {}
    for r in runs if cuts else ():
        if r["coop"] or not r["char"]:
            continue
        how = reading(r, encounters, cuts)
        if how:
            row = ratings.setdefault(r["char"], {}).setdefault(str(int(r["asc"] >= TOUGH)), [0] * 4)
            row[("behind", "meeting", "ahead", "op").index(how)] += 1
    return {"encounters": encounters, "cuts": cuts, "ratings": ratings}


def leaves(doc, at=()):
    """{path: value} of a nested document. A list of plain values stays one value."""
    if isinstance(doc, dict):
        return {k: v for name, value in doc.items() for k, v in leaves(value, (*at, str(name))).items()}
    if isinstance(doc, list) and any(isinstance(v, (dict, list)) for v in doc):
        return {k: v for i, value in enumerate(doc) for k, v in leaves(value, (*at, str(i))).items()}
    return {at: doc}


def gone_fights(f):
    """A published run without its run file, as the fight averages would read it, from its own record. The
    record names no monsters: they are filled in from the other runs' fights of the same encounter."""
    pub = f["pub"]
    if (pub.get("mode") != "standard" or pub.get("floor") in (0, 1, 2) or f["assisted"]
            or (pub.get("end") or {}).get("abandoned")):
        return None
    fights = []
    for row in pub.get("timeline") or []:
        enc = row.get("fight") or row.get("enc")  # a fight inside an event: `enc` names the event
        if str(enc).startswith("ENCOUNTER.") and row.get("turns"):
            gross = row.get("dmg") or 0
            taken = max(0, gross - (row.get("healed") or 0))
            fights.append((enc, row["floor"] + 1, None, row["turns"], taken, gross, (taken,),
                           row["act"] - 1, False, False))
            last = row
    if not fights:
        return None
    if (not pub.get("won") and last is pub["timeline"][-1] and not (last.get("hpAfter") or 0) > 0
            and not any(last.get(k) for k in ("cardsRewarded", "cardsSkipped", "relicsRewarded", "relicsForSale"))):
        fights[-1] = (*fights[-1][:DIED_IN], True)
    return {"fights": fights, "asc": pub.get("asc") or 0, "coop": bool(pub.get("mp")), "won": bool(pub.get("won")),
            "build": tuple(int(n) for n in re.findall(r"\d+", pub.get("build") or "")), "char": pub.get("char")}


def fight_lines_partial(player):
    need_listing(player.data, "fight")
    out, missing, rewritten = [], [], set()
    at = built(player.data, "fight")
    again = _rewritten(str(player.data / "raw" / player.account), at - WINDOW) if at and player.account else {}
    for f in facts(player).values():
        if "fight" in f["newer"]:
            continue
        rewritten |= again.get(f["ts"], set())
        if doc := f["unseated"]:  # the averages take the party's mean, so no seat is needed
            f = {**f, "doc": doc, "mode": doc.get("game_mode") or "standard", "asc": doc.get("ascension"),
                 "mp": True, "nodes": nodes_of(doc), "build": doc.get("build_id")}
        if f["doc"] is None:
            run = gone_fights(f)
            if run:
                missing.append(run)
        elif f["mode"] == "standard" and f["pub"].get("floor") not in (0, 1, 2):
            run = bench_run(f)
            if run:
                out.append({**run, "left": "fight" in f["left"]})
    return {"runs": out, "missing": missing, "rewritten": rewritten}


def between(got, low, high):
    """Whether a figure, or each number of a list of them, lies between two others, in either order."""
    if isinstance(got, list):
        return (isinstance(low, list) and isinstance(high, list) and len(got) == len(low) == len(high)
                and all(map(between, got, low, high)))
    return all(type(v) in (int, float) for v in (got, low, high)) and min(low, high) <= got <= max(low, high)


def fight_lines_finish(data, partials):
    doc = load(data, "users/_fight-demand.json.gz")
    if doc is None:
        return 0, [], []
    runs = [r for slug in sorted(partials) for r in partials[slug]["runs"]]
    older = [r for r in runs if not r["left"]]
    maybe = [r for r in runs if r["left"]]
    listed = defaultdict(Counter)
    for r in runs:
        for x in r["fights"]:
            listed[x[ENC]][x[IDS]] += 1
    # A run without its file is rebuilt where its record allows: solo, on encounters other runs fought.
    # Else what it could have added to is its own encounters' figures.
    rebuilt, unknown = [], set()
    for r in (r for slug in sorted(partials) for r in partials[slug]["missing"]):
        if r["coop"] or any(x[ENC] not in listed for x in r["fights"]):
            unknown |= {x[ENC] for x in r["fights"]}
        else:
            rebuilt.append({**r, "fights": [(*x[:IDS], listed[x[ENC]].most_common(1)[0][0], *x[IDS + 1:])
                                            for x in r["fights"]]})

    def recounts(optional, base):
        """`base` with the optional runs: all together, and one by one where they are few."""
        groups = [optional] if optional else []
        if 1 < len(optional) <= 6:
            groups += [[r] for r in optional]
        return [leaves(demand_lines(base + group)) for group in groups]

    wants = [leaves(demand_lines(older)), *recounts(maybe, older)]
    with_gone = recounts(rebuilt, older) + (recounts(rebuilt, runs) if maybe else [])
    published = leaves(doc)
    # Mixes of two or more late runs are not tried: their encounters' figures may sit anywhere between.
    touched = {x[ENC] for r in maybe for x in r["fights"]} if len(maybe) > 1 else set()
    rewritten = {enc for part in partials.values() for enc in part.get("rewritten", ())}
    n, bad, unsure, unfed, mixed, replaced = 0, [], 0, 0, 0, 0
    for key in sorted(set(published).union(*wants)):
        got = published.get(key)
        if any(got == want.get(key) for want in wants):
            n += 1
        elif (any(got == want.get(key) for want in with_gone)
              or (key[0] == "encounters" and key[1] in unknown)):
            unsure += 1
        elif rewritten and (key[0] in ("cuts", "ratings") or key[0] == "encounters" and key[1] in rewritten):
            replaced += 1
        elif unknown and key[0] in ("cuts", "ratings"):
            unfed += 1
        elif key[0] == "encounters" and key[1] in touched and between(got, wants[0].get(key), wants[1].get(key)):
            mixed += 1
        else:
            n += 1
            bad.append((".".join(key), got, wants[0].get(key)))
    return n, bad, (unsure_note(unsure)
                    + unsure_note(replaced, "figures a run uploaded again with other fights since the build "
                                            "also feeds")
                    + unsure_note(unfed, "cuts and ratings that a run without its file also feeds, "
                                         "and it cannot be rebuilt")
                    + unsure_note(mixed, "encounter figures between leaving the late runs out and counting "
                                         "them all, as mixes of them are not tried"))


# -- OP runs --------------------------------------------------------------------

def card_row(card):
    props = card.get("props")
    values = {p["name"]: p.get("value") for g in (props.values() if isinstance(props, dict) else ())
              if isinstance(g, list) for p in g if isinstance(p, dict) and "name" in p}
    return [card["id"], card.get("current_upgrade_level", 0)] + ([values] if values else [])


TILE_RECORDS = ("damageInTurn", "blockInTurn", "energyInTurn")


def op_partial(player):
    need_listing(player.data, "op")
    tiles, gone = {}, []
    for ts, f in facts(player).items():
        if f["doc"] is None:
            if "op" not in f["newer"]:
                gone.append(ts)
            continue
        if "op" in f["newer"] or not f["doc"].get("win") or f["mode"] == "dread" or f["assisted"] or f["pub"].get("floor") in (0, 1, 2):
            continue
        run = bench_run(f)
        # The log's removed HP per floor tells a real Fur Coat fight from a quick one.
        removed = {row.get("floor"): row.get("removed") for row in f["pub"].get("measured") or []}
        coat = FUR_COAT in relic_ids(f)
        tiles[ts] = {
            "tile": {"char": f["char"], "asc": f["asc"] or 0, "mode": f["mode"],
                     "deck": [card_row(c) for c in f["player"].get("deck") or []
                              if isinstance(c, dict) and c.get("id")],
                     "relics": relic_ids(f), "build": f["build"] or None, "mp": f["mp"] or None},
            "records": {k: record(f["pub"], k).get("n") for k in TILE_RECORDS},
            "run": run, "seat": f["seat"] if f["mp"] else None,
            "removed": [removed.get(x[FLOOR]) if coat else None for x in (run["fights"] if run else ())],
            "left": "op" in f["left"]}
    return {"tiles": tiles, "gone": gone}


def rated(found, encounters):
    """The fights an OP rating reads: a possible Fur Coat fight drops out only when the log says it was
    one (a one-turn fight whose enemies lost no more HP than there are of them)."""
    out = []
    for x, removed in zip(found["run"]["fights"], found["removed"]):
        if x[COAT]:
            count = (encounters.get(x[ENC]) or {}).get("count") or 0
            x = (*x[:COAT], bool(count > 0 and removed and 0 < removed <= count), *x[COAT + 1:])
        out.append(x)
    return out


def op_finish(data, partials):
    doc, demand = load(data, "users/_op-runs.json.gz"), load(data, "users/_fight-demand.json.gz")
    if doc is None or demand is None:
        return 0, [], []
    encounters, cuts = demand["encounters"], demand["cuts"]
    mine = {(slug, ts): found for slug, part in partials.items() for ts, found in part["tiles"].items()}
    gone = {(slug, ts) for slug, part in partials.items() for ts in part["gone"]}
    n, bad, unsure, unproven = 0, [], 0, 0
    shown = {}
    for row in doc.get("runs") or []:
        key = (row.get("slug"), row.get("ts"))
        name = f"runs[{key[0]} {key[1]}]"
        if key in shown:
            bad.append((name, "listed twice", "once"))
        shown[key] = row
        found = mine.get(key)
        if key in gone or (found and found["left"]):
            unsure += 1
            continue
        n += 1
        if found is None:
            bad.append((name, "listed", "no published won run here"))
            continue
        for field, want in found["tile"].items():
            n += 1
            bad += differs(f"{name}.{field}", row.get(field), want)
        for field in TILE_RECORDS:
            got = ((row.get("rec") or {}).get(field) or {}).get("n")
            proven = found["records"][field]
            if got is not None and proven is None:
                unproven += 1
            elif got is not None or proven is not None:
                n += 1
                bad += differs(f"{name}.rec.{field}", got, proven)
    for key, found in mine.items():
        if found["left"]:
            continue
        op = found["run"] is not None and is_op(found["run"], encounters, cuts, found["seat"],
                                                rated(found, encounters))
        n += 1
        if op and key not in shown:
            bad.append((f"runs[{key[0]} {key[1]}]", "not listed", "an OP win"))
        elif not op and key in shown:
            bad.append((f"runs[{key[0]} {key[1]}]", "listed", "not an OP win"))
    order = [r.get("ts") for r in doc.get("runs") or []]
    n += 1
    bad += list_check("runs order", order, sorted(order, reverse=True))
    return n, bad, (unsure_note(unsure, "tiles of left-out runs")
                    + unsure_note(unproven, "tile records the run page publishes none of"))


# -- Hall of Fame ---------------------------------------------------------------

# (published list, largest wins, the figure of a row it ranks)
FEATS = (("deck_big", True, "deck"), ("deck_small", False, "deck"), ("fastest", False, "time"),
         ("damage", True, "damage"), ("hit", True, "hit"), ("block", True, "block"), ("cards", True, "cards"),
         ("energy", True, "energy"))
HALL_RECORDS = {"damage": "damageInTurn", "hit": "largestHit", "block": "blockInTurn",
                "cards": "cardsInTurn", "energy": "energyInTurn"}


def final_boss_no_damage(f):
    """A win whose last boss the uploader took no damage from. At ascension 10 a standard run fights two
    bosses (game source: AscensionLevel.DoubleBoss), so a history with one cannot say."""
    history = f["doc"].get("map_point_history") or []
    if not f["won"] or len(history) < 3:
        return False
    bosses = [node for node in history[-1] if node.get("map_point_type") == "boss"]
    if len(bosses) < (2 if f["asc"] == 10 and f["mode"] == "standard" else 1):
        return False
    rooms = [r for r in bosses[-1].get("rooms") or [] if str(r.get("model_id")).startswith("ENCOUNTER.")]
    stats = bosses[-1].get("player_stats") or []
    if len(rooms) != 1 or len(stats) != len(f["doc"]["players"]):
        return False
    taken = stats[f["seat"]].get("damage_taken") if isinstance(stats[f["seat"]], dict) else None
    return type(taken) in (int, float) and taken == 0


def hall_row(f):
    """What the Hall of Fame may show of one run, or None when the run counts for nothing there."""
    doc = f["doc"]
    if not f["won"] or f["mode"] not in RECORD_MODES or doc.get("modifiers") or f["assisted"]:
        return None
    line = {"asc": f["asc"] or 0, "char": f["char"]}
    if f["mp"]:
        line["mp"] = True
    if f["mode"] == "dread":
        line["mode"] = "dread"
    figures = {}
    if positive(doc.get("run_time")):
        figures["time"] = doc["run_time"]
    if deck_ids(f):
        figures["deck"] = len(deck_ids(f))
    for key, name in HALL_RECORDS.items():
        found = record(f["pub"], name)
        if positive(found.get("n")):
            figures[key] = found["n"]
            if key == "hit" and found.get("card"):
                figures["card"] = found["card"]
    return {"line": line, "figures": figures, "flawless": final_boss_no_damage(f)}


def hall_partial(player):
    need_listing(player.data, "hall")
    rows, streaks, gone = {}, [], []
    for ts, f in facts(player).items():
        if f["doc"] is None:
            if "hall" not in f["newer"]:
                gone.append(ts)
            continue
        if "hall" in f["newer"]:
            continue
        left = "hall" in f["left"]
        row = hall_row(f)
        if row:
            rows[ts] = {**row, "left": left}
        if f["mode"] in RECORD_MODES and not f["assisted"]:
            asc = f["asc"] if type(f["asc"]) is int else 0
            streaks.append((ts, f["mode"], asc, bool(f["doc"].get("win")), f["mp"], left))
    return {"rows": rows, "streaks": streaks, "gone": gone, "pubs": list(facts(player))}


def best_streaks(runs):
    """{(kind, players): (wins in a row, ts of the last)} of one player's (ts, mode, asc, won, mp) in play
    order: "a10" over standard runs at ascension 10 or above, "dread" over Dread runs."""
    current, best = Counter(), {}
    for ts, mode, asc, won, mp in sorted(runs):
        if mode == "standard" and asc < 10:
            continue
        key = ("dread" if mode == "dread" else "a10", lane(mp))
        current[key] = current[key] + 1 if won else 0
        if current[key] > best.get(key, (0, 0))[0]:
            best[key] = (current[key], ts)
    return best


def views(published):
    """(field, players, game mode, the published lists) of every split of the feats."""
    yield "feats", "all", "all", published.get("feats") or {}
    for players in ("all", "solo", "multi"):
        for mode in ("all", *RECORD_MODES):
            if (players, mode) != ("all", "all"):
                yield (f"views.{players}.{mode}", players, mode,
                       ((published.get("views") or {}).get(players) or {}).get(mode) or {})


def hall_finish(data, partials):
    doc = load(data, "users/_hall.json.gz")
    if doc is None:
        return 0, [], []
    index = load(data, "users/_index.json.gz") or {}
    names = {p["slug"]: p.get("name") or p["slug"] for p in index.get("players") or []}
    rows = sorted(((ts, slug, r) for slug, part in partials.items() for ts, r in part["rows"].items()),
                  key=lambda x: x[:2])
    gone = {(slug, ts) for slug, part in partials.items() for ts in part["gone"]}
    left = gone | {(slug, ts) for ts, slug, r in rows if r["left"]}
    published_runs = {(slug, ts) for slug, part in partials.items() for ts in part["pubs"]}
    n, bad, unsure = 0, [], 0

    def keep(listed):
        """The published rows of left-out runs, which stand as they are."""
        nonlocal unsure
        kept = [x for x in listed if (x.get("slug"), x.get("ts")) in left]
        unsure += len(kept)
        return kept

    def plain(row, extra=()):
        return {k: row[k] for k in ("slug", "ts", "asc", "char", "mp", "mode", *extra) if k in row}

    every = [doc.get("flawless") or []] + [v for _, _, _, lists in views(doc) for v in lists.values()]
    dead = {(x.get("slug"), x.get("ts")) for listed in every for x in listed} - published_runs
    n += 1
    if dead:
        bad.append(("rows of runs no longer published", len(dead), 0))

    for field, players, mode, lists in views(doc):
        for key, largest, figure in FEATS:
            listed = [plain(x, ("n", "card")) for x in lists.get(key) or []]
            kept = [plain(x, ("n", "card")) for x in keep(lists.get(key) or [])]
            found = []
            for ts, slug, r in rows:
                line = r["line"]
                if (not r["left"] and figure in r["figures"]
                        and (players == "all" or line.get("mp", False) == (players == "multi"))
                        and (mode == "all" or line.get("mode", "standard") == mode)):
                    extra = {"card": r["figures"]["card"]} if key == "hit" and "card" in r["figures"] else {}
                    found.append({"slug": slug, "ts": ts, **line, "n": r["figures"][figure], **extra})
            found = sorted(found + kept, key=lambda x: (-x["n"] if largest else x["n"], x["ts"], x["slug"]))[:TOP]
            n += counted_rows(found, sum((x["slug"], x["ts"]) in left for x in found))
            bad += list_check(f"{field}.{key}", listed, found)

    listed = [plain(x) for x in doc.get("flawless") or []]
    found = [{"slug": slug, "ts": ts, **r["line"]} for ts, slug, r in rows if r["flawless"] and not r["left"]]
    found = sorted(found + [plain(x) for x in keep(doc.get("flawless") or [])],
                   key=lambda x: (x["ts"], x["slug"]), reverse=True)
    n += counted_rows(found, sum((x["slug"], x["ts"]) in left for x in found))
    bad += list_check("flawless", listed, found)

    # A player with a left-out run has two possible streaks: without it, and with it.
    options = {}
    for slug, part in partials.items():
        runs = part["streaks"]
        options[slug] = [best_streaks([r[:5] for r in runs if not r[5]])]
        if any(r[5] for r in runs):
            options[slug].append(best_streaks([r[:5] for r in runs]))
    for kind in ("a10", "dread"):
        for players in ("solo", "multi"):
            listed = [{k: x[k] for k in ("slug", "ts", "n", "mp") if k in x}
                      for x in ((doc.get("streaks") or {}).get(kind) or {}).get(players) or []]
            shown = {x["slug"]: x for x in listed}
            found, stood = [], 0
            for slug, choices in options.items():
                row = shown.get(slug)
                # Which streak a removed run made or broke cannot be said, and a row ending on a left-out
                # run stands as it is.
                if partials[slug]["gone"] or (row and (slug, row["ts"]) in left):
                    unsure += 1
                    if row:
                        found.append(row)
                        stood += 1
                    continue
                made = [{"slug": slug, "ts": best[kind, players][1], "n": best[kind, players][0],
                         **({"mp": True} if players == "multi" else {})}
                        for best in choices if (kind, players) in best]
                sure = best_streaks([r[:5] for r in partials[slug]["streaks"] if not r[5]])
                row = next((m for m in made if m == row), made[0] if made and (kind, players) in sure else None)
                if row and row["n"] >= STREAK_MIN:
                    found.append(row)
            found = sorted(found, key=lambda x: (-x["n"], x["ts"], x["slug"]))[:TOP]
            n += counted_rows(found, min(stood, len(found)))
            bad += list_check(f"streaks.{kind}.{players}", listed, found)

    for field, players, published in (("a10", None, doc.get("a10")),
                                      ("a10_by.solo", False, (doc.get("a10_by") or {}).get("solo")),
                                      ("a10_by.multi", True, (doc.get("a10_by") or {}).get("multi"))):
        sure, maybe = defaultdict(set), defaultdict(set)  # without the left-out runs, and with them
        for ts, slug, r in rows:
            if r["line"]["asc"] == 10 and players in (None, r["line"].get("mp", False)):
                maybe[slug].add(r["line"]["char"])
                if not r["left"]:
                    sure[slug].add(r["line"]["char"])
        listed = [x.get("slug") for x in published or []]
        have = {s for s, chars in sure.items() if chars >= CHARS}
        kept = {s for s in listed if s not in have
                and (maybe.get(s, set()) >= CHARS or partials.get(s, {}).get("gone"))}
        unsure += len(kept)
        have |= kept
        found = sorted(have, key=lambda s: (str(names.get(s, s)).casefold(), s))
        n += counted_rows(found, len(kept))
        bad += list_check(field, listed, found)
    return n, bad, unsure_note(unsure, "rows of left-out runs, kept as published")


# -- Showcase -------------------------------------------------------------------

def log_peak_damage(run):
    """The run page's largest damage in one turn (records.damageInTurn) from the check's own walk of the log,
    which peak_damage and log_records read too: 0 where the page records none, None where the log cannot say."""
    if not any(e.get("k") == "hit" and "ovk" in (e.get("a") or {}) for e in run.events or []):
        return 0
    if run.peak_unjudged():
        return None
    from number_checks import mod_log
    lacks = mod_log.fights_the_file_lacks(run)  # a replayed fight is in the log and in no published number
    if lacks is None:
        return None
    best, unowned, undone_top = 0, 0, 0
    for f, _, _, undone, turns, doubt, *_ in run.peaks():
        if f in lacks:
            continue
        for turn in set(turns) | set(doubt):
            parts = turns.get(turn) or {}
            could = run.peak_value({"other": sum(parts.values()) + max(doubt.get(turn, 0), 0)})[0]
            if undone:  # the log holds both versions of a turn taken back, so this is only a ceiling
                undone_top = max(undone_top, could)
                continue
            best = max(best, run.peak_value(parts)[0])
            if doubt.get(turn, 0) > 0:
                unowned = max(unowned, could)
    run.__dict__.pop("_nc_peaks", None)  # or every run's events would be held until the rule ends
    if undone_top > best:
        return None
    return 0 if unowned > best else best  # damage nobody can be named for could be the peak: not recorded


def log_peaks(run, mp):
    """(most Block the uploader held at a turn's start or end, the run page's largest damage in one turn) from
    the mod's log, with None for what the log cannot judge."""
    if run is None or run.log is None:
        return 0, 0
    if run.log["unjudged"] or run.log["undone"]:
        return None, None
    from number_checks.mod_log import crowded
    if crowded(run):  # the site drops the attempts no floor took, which this walk does not tell apart
        return None, None
    held = 0
    for e in run.events or []:
        a = e.get("a") or {}
        if e.get("k") == "snap" and a.get("why") in ("turn0", "side1"):
            held = max([held] + [c.get("blk") or 0 for c in a.get("creatures") or []
                                 if c.get("c") == "P" and (not mp or c.get("slot") == run.seat)])
    return held, log_peak_damage(run)


def showcase_partial(player):
    need_listing(player.data, "showcase")
    at = built(player.data, "showcase")
    out, gone = {}, []
    for ts, f in facts(player).items():
        if at is None or ts < at - 31 * 86400:
            continue
        if f["doc"] is None:
            if "showcase" not in f["newer"]:
                gone.append(ts)
            continue
        if "showcase" in f["newer"] or not f["doc"].get("win") or f["assisted"] or f["pub"].get("floor") in (0, 1, 2):
            continue
        held, hit = log_peaks(player.runs.get(ts), f["mp"])
        out[ts] = {"char": f["player"].get("character"), "asc": f["asc"] or 0, "mp": f["mp"],
                   "seat": f["seat"] if f["mp"] else None, "mode": f["mode"], "deck": len(deck_ids(f)),
                   "flawless": final_boss_no_damage(f),
                   "run": bench_run(f) if f["mode"] == "standard" else None, "held": held, "hit": hit,
                   "left": "showcase" in f["left"]}
    return {"runs": out, "gone": gone}


def tabs_of(doc):
    """(field prefix, which runs, the published tabs) of every group of tabs."""
    groups = [("", lambda c: c["mode"] not in OWN_LIST_MODES, doc)]
    groups += [(f"other.{mode}.", lambda c, mode=mode: c["mode"] == mode, tabs)
               for mode, tabs in (doc.get("other") or {}).items()]
    for prefix, keep, tabs in groups:
        yield prefix, keep, tabs
        for party, mp in (("solo", False), ("multiplayer", True)):
            yield (f"{prefix}modes.{party}.", lambda c, keep=keep, mp=mp: keep(c) and c["mp"] == mp,
                   (tabs.get("modes") or {}).get(party) or {})


def showcase_finish(data, partials):
    doc, demand = load(data, "users/_showcase.json.gz"), load(data, "users/_fight-demand.json.gz")
    if doc is None or demand is None:
        return 0, [], []
    since = doc["at"] - doc["days"] * 86400
    runs = {(slug, ts): c for slug, part in partials.items() for ts, c in part["runs"].items() if ts >= since}
    gone = {(slug, ts) for slug, part in partials.items() for ts in part["gone"]}
    for c in runs.values():
        c["op"] = is_op(c["run"], demand["encounters"], demand["cuts"], c["seat"])
    n, bad, unsure = 0, [], 0
    modes = {c["mode"] for c in runs.values() if c["mode"] in OWN_LIST_MODES and not c["left"]}
    for mode in sorted(modes - set(doc.get("other") or {})):
        n += 1
        bad.append((f"other.{mode}", "no list", "has wins"))
    flag = {"op": "op", "boss_no_damage": "flawless"}
    for prefix, keep, tabs in tabs_of(doc):
        for tab in ("op", "boss_no_damage", "held", "hit", "deck"):
            figure = tab not in flag
            listed, unknown = [], set()
            for row in tabs.get(tab) or []:
                key = (row.get("slug"), row.get("ts"))
                c = runs.get(key)
                if key in gone or (c and (c["left"] or (figure and c[tab] is None))):
                    unknown.add(key)
                listed.append((row.get("n") if figure else None, row.get("ts"), row.get("slug"),
                               row.get("char"), row.get("asc"), bool(row.get("multiplayer"))))
            unsure += len(unknown)
            found = [x for x in listed if (x[2], x[1]) in unknown]
            for (slug, ts), c in runs.items():
                if (slug, ts) not in unknown and not c["left"] and keep(c) and c[flag.get(tab, tab)]:
                    found.append((c[tab] if figure else None, ts, slug, c["char"], c["asc"], c["mp"]))
            rank = lambda x: (-(x[0] or 0), -x[1], x[2])
            found = sorted(found, key=rank)[:SHOWCASE_TOP if figure else None]
            n += counted_rows(found, sum((x[2], x[1]) in unknown for x in found))
            # Rows with the same figure and start (one multiplayer game) may stand in either order.
            if [x[:2] for x in listed] != sorted((x[:2] for x in listed), key=lambda x: (-(x[0] or 0), -x[1])):
                bad.append((f"{prefix}{tab} order", "out of order", "largest, then newest, first"))
            bad += list_check(f"{prefix}{tab}", sorted(listed, key=rank), found)
    blind = sum(not c["left"] and (c["held"] is None or c["hit"] is None) for c in runs.values())
    return n, bad, (unsure_note(unsure, "rows of left-out runs or unjudgeable logs, kept as published")
                    + unsure_note(blind, "runs whose held or hit the log cannot judge, not required in the list"))


# -- Mod pack -------------------------------------------------------------------

@functools.lru_cache(maxsize=4)
def _fixed_events(root):
    """Events that offer every option on every visit, so a visit count is a pick rate base."""
    events = json.loads((Path(root) / "event_catalog.json").read_text(encoding="utf-8"))
    return frozenset(k for k, e in events.items() if not (e["conditional"] or e["random_offer"]))


# the pack's [picks (not handed over), wins picked, offers, wins skipped] from the total's eight slots
PACK_SLOTS = {0: (0, 1), 6: (0, -1), 1: (1, 1), 7: (1, -1), 4: (2, 1), 5: (3, 1)}


def pack_figures(walk):
    """One player's share of the mod pack's lanes as (in the file, maybe too new for it), each {path: n}.
    What the file cannot hold (late 2) is in neither."""
    older, newer = Counter(), Counter()
    both = (older, newer)
    for (late, *key), n in walk["held"].items():
        if late < 2:
            both[late][tuple(key)] += n
    for (late, mode, act, _, char, kind, item), slots in walk["picks"].items():
        if kind == "cardsSince" or late == 2:
            continue
        out = both[late]
        for where in (("picks",),) if act == "x" else (("picks",), ("actPicks", act)):
            for slot, (at, sign) in PACK_SLOTS.items():
                out[(mode, *where, char, kind, item, at)] += sign * slots[slot]
    fixed = _fixed_events(str(ROOT))
    for (late, mode, _, _, event, *rest), n in walk["events"].items():
        if late == 2 or "grant" in rest:
            continue
        out = both[late]
        if rest == ["v"]:
            if event in fixed:
                out[mode, "events", event, "v"] += n
        elif rest == ["h"]:
            out[mode, "events", event, "h"] += n
        elif rest[0] == "s" or "." not in rest[1]:  # a later page's choice is under "s" only
            out[(mode, "events", event, *rest[:-1], int(rest[-1] == "wins"))] += n
    return older, newer


def published_pack(pack):
    out = Counter()
    for mode, block in (pack.get("lanes") or {}).items():
        for kind in ("chars", "cards", "relics"):
            for item, pair in (block.get(kind) or {}).items():
                for i, n in enumerate(pair):
                    out[mode, kind, item, i] = n

        def picks(prefix, by_char):
            for char, kinds in (by_char or {}).items():
                for kind, items in kinds.items():
                    for item, q in items.items():
                        for i, n in enumerate(q):
                            out[(mode, *prefix, char, kind, item, i)] = n

        picks(("picks",), block.get("picks"))
        for act, by_char in (block.get("actPicks") or {}).items():
            picks(("actPicks", act), by_char)
        for event, ev in (block.get("events") or {}).items():
            for key in ("v", "h"):
                if key in ev:
                    out[mode, "events", event, key] = ev[key]
            rows = [(("o", option), pair) for option, pair in (ev.get("o") or {}).items()]
            rows += [(("s", stage, choice), pair) for stage, choices in (ev.get("s") or {}).items()
                     for choice, pair in choices.items()]
            for at, pair in rows:
                for i, n in enumerate(pair):
                    out[(mode, "events", event, *at, i)] = n
    return out


def pack_partial(player):
    need_listing(player.data, "pack")
    walk = walked(player)
    older, newer = pack_figures(walk)
    return {"older": older, "newer": newer, "gone": pack_figures(gone_walk(walk["missing"]))[0]}


def pack_ruler(demand):
    line = lambda t: {k: t[k] for k in ("turns", "taken", "n") if k in t}
    return {"encounters": {enc: {"pool": d["pool"], "tiers": [
        {**line(t), **({"coop": line(t["coop"])} if "coop" in t else {})} for t in d["tiers"]]}
        for enc, d in demand["encounters"].items()}, "cuts": demand["cuts"]}


def pack_finish(data, partials):
    pack, demand = load(data, "mod/v1/pack.json.gz"), load(data, "users/_fight-demand.json.gz")
    if pack is None or demand is None:
        return 0, [], []
    older, newer, gone = Counter(), Counter(), Counter()
    for part in partials.values():
        older.update(part["older"])
        newer.update(part["newer"])
        gone.update(part["gone"])
    wants = [older]
    if newer:
        every = Counter(older)
        every.update(newer)
        wants.append(every)

    def explained(key, got):
        """Whether left-out runs and runs without a file could add this many."""
        bound = (key[0], "picks", *key[3:]) if key[1] == "actPicks" else key
        most = older[key] + newer[key] + gone[bound]
        return older[key] - 0.05 <= got <= most + 0.05

    n, bad, unsure = flat_check(published_pack(pack), wants, explained)
    want, got = leaves(pack_ruler(demand)), leaves(pack.get("ruler") or {})
    for key in sorted(set(want) | set(got)):
        n += 1
        bad += differs("ruler." + ".".join(key), got.get(key), want.get(key))
    return n, bad, unsure_note(unsure)


# -- Seed files -----------------------------------------------------------------

def seed_locs(offered):
    return {item: [[o.get("floor"), o.get("type"), o.get("enc"), int(bool(o.get("picked")))]
                   + ([1] if o.get("granted") else [0, 1] if o.get("void") else []) for o in rows]
            for item, rows in (offered or {}).items()}


def seeds_partial(player):
    doc = load(player.data, f"users/{player.slug}/_seeds.json.gz")
    entries = {}
    bad, n, unsure = [], 0, 0
    for e in (doc or {}).get("runs") or []:
        if e.get("t") in entries:
            bad.append((f"{player.slug}.{e.get('t')}", "listed twice", "once"))
        entries[e.get("t")] = e
    for ts, f in facts(player).items():
        pub = f["pub"]
        entry = entries.pop(ts, None)
        if not pub.get("seed") or not counted(f):
            if entry:
                n += 1
                bad.append((f"{player.slug}.{ts}", "listed", "not a counted seeded run"))
            continue
        if f["doc"] is None:
            unsure += 1
            continue
        at = f"{player.slug}.{ts}"
        if entry is None:
            n += 1
            bad.append((at, "no entry", "a seeded run"))
            continue
        d = f["doc"]
        want = {"s": d.get("seed"), "c": f["char"], "w": int(f["won"]), "a": f["asc"], "b": f["build"],
                "p": f["mp"] or None, "m": d.get("game_mode") or None,
                "x": [m.get("id") for m in pub.get("mods") or []] or None,  # mod names as the upload cleaned them
                "o": seed_locs(pub.get("cardsOffered")), "r": seed_locs(pub.get("relicsOffered")),
                "g": seed_locs(pub.get("eventCardsGained")) or None}
        got = dict(entry)
        if got.get("x"):
            got["x"] = [m.get("id") for m in got["x"]]
        for key, value in want.items():
            n += 1
            bad += differs(f"{at}.{key}", got.get(key), value)
    for ts in entries:
        n += 1
        bad.append((f"{player.slug}.{ts}", "listed", "not a published run"))
    return n, bad, unsure


def seeds_finish(data, partials):
    n, bad, unsure = 0, [], 0
    for slug in sorted(partials):
        count, found, skipped = partials[slug]
        n, unsure = n + count, unsure + skipped
        bad += found
    return n, bad, unsure_note(unsure, "seed entries of runs whose run file is gone")


# -- Co-op links ------------------------------------------------------------------

LINK_HOURS = 5  # inside the six the site pairs copies within, whatever the clocks


def norm_id(value):
    """A Steam ID as copies of one game compare it: some builds write it as a float."""
    try:
        return None if isinstance(value, bool) else int(float(value)) or None
    except (TypeError, ValueError, OverflowError):
        return None


def coop_partial(player):
    links = load(player.data, f"users/{player.slug}/_coop.json.gz")
    runs = {}
    for ts, f in facts(player).items():
        if f["doc"] is None:
            runs[ts] = None
            continue
        if not f["mp"]:
            continue
        d = f["doc"]
        ids = [norm_id(p.get("id")) for p in d["players"]]
        match = None
        if None not in ids and norm_id(player.account) in ids and d.get("seed"):
            party = (sorted(set(ids)), [p.get("character") for p in d["players"]], f["asc"], f["mode"],
                     f["won"], len(f["nodes"]), d["seed"])
            match = hashlib.sha256(json.dumps(party).encode()).hexdigest()  # holds Steam IDs: only compared
        runs[ts] = {"seat": f["seat"], "match": match, "assisted": f["assisted"]}
    return {"runs": runs, "links": (links or {}).get("runs") or {}}


def coop_finish(data, partials):
    n, bad, unsure = 0, [], 0
    games = defaultdict(lambda: defaultdict(list))  # match: {slug: [ts]}
    for slug, part in sorted(partials.items()):
        for ts, run in part["runs"].items():
            if run and run["match"] and not run["assisted"]:
                games[run["match"]][slug].append(ts)
        for text, link in part["links"].items():
            ts = int(text)
            at = f"{slug}.{ts}"
            if ts in part["runs"] and part["runs"][ts] is None:
                unsure += 1
                continue
            run = part["runs"].get(ts)
            n += 1
            if run is None or run["assisted"]:
                bad.append((at, "linked", "not a multiplayer run that may be linked"))
                continue
            n += 1
            bad += differs(f"{at}.i", link.get("i"), run["seat"])
            for other in link.get("with") or []:
                partner = partials.get(other.get("slug"), {"runs": {}, "links": {}})
                theirs = partner["runs"].get(other.get("ts"), False)
                if theirs is None:
                    unsure += 1
                    continue
                n += 1
                name = f"{at}.with[{other.get('slug')} {other.get('ts')}]"
                if not theirs or not run["match"] or theirs["match"] != run["match"]:
                    bad.append((name, "linked", "not a copy of the same game"))
                    continue
                n += 2
                bad += differs(f"{name}.i", other.get("i"), theirs["seat"])
                back = (partner["links"].get(str(other.get("ts"))) or {}).get("with") or []
                if not any(w.get("slug") == slug and w.get("ts") == ts for w in back):
                    bad.append((name, "one way", "linked both ways"))
    # One copy each of the same game, started close together, must be linked.
    for found in games.values():
        ones = sorted((slug, runs[0]) for slug, runs in found.items() if len(runs) == 1)
        for slug, ts in ones:
            linked = {w.get("slug") for w in (partials[slug]["links"].get(str(ts)) or {}).get("with") or []}
            for other, theirs in ones:
                if other != slug and abs(theirs - ts) <= LINK_HOURS * 3600:
                    n += 1
                    if other not in linked:
                        bad.append((f"{slug}.{ts}.with[{other} {theirs}]", "not linked", "a copy of the same game"))
    return n, bad, unsure_note(unsure, "links to runs whose run file is gone")


# -- Votes --------------------------------------------------------------------

def votes_finish(data, partials):
    """The stored counters against the stored rows, as the daily tool counted them."""
    doc = load(data, "votes.json")
    if doc is None:
        return Skipped("no votes.json: only the daily tool counts the stored rows")
    n, bad = 0, []
    for note in doc.get("feedback") or []:
        for counter, rows in (("plus_count", "votes"), ("reply_count", "replies")):
            n += 1
            bad += differs(f"{note.get('note')}.{counter}", note.get(counter), note.get(rows))
    for row in doc.get("reactions") or []:
        n += 1
        bad += differs(f"reactions.{row.get('post')}.{row.get('kind')}", row.get("count"), row.get("rows"))
    return n, bad, []


# -- The rules ------------------------------------------------------------------

# run.py and the Lambda make these figures, and between them import most of the Python here.
_SHARED = ("*.py", "infra/lambda/ingest/*.py", "tools/*.py", "tools/number_checks/*.py", "tools/power_curve/*.py")
_NIGHTLY = ("infra/lambda/ingest/benchmark.py", "tools/power_curve/fight_demand.py")
# What counts_since opens; walked() calls it for every rule built on the walk.
_VERSIONS = ("card_versions.json", "game_builds/*.json", "tools/game_builds_policy.json")


# About 80% of what each rule looks at on full data. votes has none: its rows exist only where the daily tool runs.
_LEAST = {"player_list": 750, "act_totals": 408000, "card_since": 72000, "event_totals": 176000, "hall": 930,
          "op_runs": 11600, "showcase": 590, "fight_lines": 3600, "mod_pack": 70000, "seed_file": 194000,
          "coop_links": 5100}


# -- Content the game does not have ------------------------------------------------

_FULL_ID = re.compile(r"(?:CHARACTER|CARD|RELIC|EVENT|ENCOUNTER|MONSTER|POTION|ENCHANTMENT|MODIFIER|ACT|"
                      r"AFFLICTION)\.(?!NONE$|DEPRECATED).*", re.S)
_CONTENT_INPUTS = ("game_ids.json", "card_data.json", "relic_data.json", "potion_data.json",
                   "enchantments_data.json", "power_data.json", "event_catalog.json", "encounter_slots.json",
                   "game_builds/*.json", "tools/game_builds_policy.json", "tools/retired_ids.json",
                   "tools/unsettled_ids.json")


@functools.lru_cache(maxsize=1)
def _real_content():
    """(the IDs and builds of the known-ID table, the IDs of the run-ID table)."""
    import build_known_ids
    import build_run_ids
    return frozenset(build_known_ids.load(with_builds=True)), frozenset(build_run_ids.load())


def _not_a_relic(choice):
    """Whether an ancient_choice entry offers no relic: Neow's modifier options and Blitz (title table),
    Orobas's locked third option."""
    title = choice.get("title")
    table = title.get("table") if isinstance(title, dict) else None
    return table in ("modifiers", "ascension") or choice.get("TextKey") == "OPTION_POOL_3_LOCKED"


# What a published record names for Blitz and the locked option, though no relic exists by that name.
_NO_SUCH_RELIC = frozenset({"RELIC.BLITZ", "RELIC.OROBAS"})


def _named(value, out):
    """Every ID a record or run file names, the mod's own report aside, added to `out`."""
    if isinstance(value, str):
        if _FULL_ID.fullmatch(value):
            out.add(value)
    elif isinstance(value, dict):
        for key, item in value.items():
            if key == "ancient_choice" and isinstance(item, list):  # the offered relic, named without "RELIC."
                for a in filter(lambda a: isinstance(a, dict) and not _not_a_relic(a), item):
                    title = a.get("title")
                    key_, text = title.get("key") if isinstance(title, dict) else None, a.get("TextKey")
                    key_, text = key_ if isinstance(key_, str) else "", text if isinstance(text, str) else ""
                    # Sea Glass: the TextKey is a character; a relic option's own title has ".options."
                    relic = key_.split(".")[0] if "." in key_ and ".options." not in key_ else text
                    if relic:
                        out.add(relic if relic.startswith("RELIC.") else f"RELIC.{relic}")
            if not key.startswith("slay_my_stats_") and key != "telemetry":
                _named(key, out)
                _named(item, out)
    elif isinstance(value, list):
        for item in value:
            _named(item, out)


def modded_partial(player):
    """Every counted run names only real content, in its stored record and in the uploaded copy the
    record was made from (a later held duplicate made nothing). A build with no game data and no
    gameplay mod has no coverage: counted apart, never a failure."""
    ingest = str(Path(__file__).resolve().parents[2] / "infra" / "lambda" / "ingest")
    if ingest not in sys.path:
        sys.path.append(ingest)
    import builds
    known, extra = _real_content()
    n, bad, uncovered = 0, [], 0
    for ts, f in facts(player).items():
        if not counted(f):
            continue
        copies = [player.docs[ts]] if player.docs.get(ts) is not None else []
        found, recorded = set(), set()
        for doc in copies:
            _named(doc, found)
        _named(f["pub"], recorded)
        modifiers = {f"RELIC.{i.split('.', 1)[1]}" for i in found | recorded if i.startswith("MODIFIER.")}
        found |= recorded - _NO_SUCH_RELIC - modifiers
        found = {i for i in found if i not in known and i not in extra}
        if found:
            gameplay = any(isinstance(m, dict) and m.get("affects_gameplay") is True
                           for c in copies for m in (c.get("slay_my_stats_mod") or {}).get("mods") or [])
            build = f["pub"].get("build") or next((c.get("build_id") for c in copies), None)
            if not gameplay and builds.has_no_snapshot(build, known):
                uncovered += 1
                continue
            bad.append((f"{player.slug}.{ts}", " ".join(sorted(found)[:5]), "only the game's own content"))
        n += 1
    return n, bad, uncovered


def modded_finish(data, partials):
    n, bad, uncovered = 0, [], 0
    for slug in sorted(partials):
        count, found, skipped = partials[slug]
        n, uncovered = n + count, uncovered + skipped
        bad += found
    return n, bad, unsure_note(uncovered, "runs of a build with no game data and no gameplay mod (no coverage)")


def _rule(name, field, truth, partial, finish, needs=(), log=False):
    return Rule(name, field, truth, partial=partial, finish=finish, needs=(*_SHARED, *needs),
                least=_LEAST.get(name, 0), log=log)


RULES = [
    _rule("player_list", "users/_index", "run files", player_list_partial, player_list_finish),
    _rule("modded_content", "users/<slug>/<month>", "the game source and data's ids against records and run files",
          modded_partial, modded_finish, _CONTENT_INPUTS),
    _rule("act_totals", "users/_stats_acts.actPicks",
          "offers of the published runs (checked per run), act, result and ascension from the run file",
          act_totals_partial, act_totals_finish, _VERSIONS),
    _rule("card_since", "users/_stats.cardsSince",
          "offers of the published runs, build from the run file, card_versions.json",
          card_since_partial, card_since_finish, _VERSIONS),
    _rule("event_totals", "users/_stats.events",
          "event choices of the published runs (checked per run), result and ascension from the run file",
          event_totals_partial, event_totals_finish, _VERSIONS),
    _rule("hall", "users/_hall",
          "run files; damage, hit, block, cards and energy are the run's published record, proven only where "
          "the log rules judge it", hall_partial, as_of_build("hall", hall_finish), (*_NIGHTLY, "infra/lambda/ingest/hall.py")),
    _rule("op_runs", "users/_op-runs",
          "run files; tile records are the run's published record, proven only where the log rules judge it",
          op_partial, as_of_build("op", op_finish), (*_NIGHTLY, "infra/lambda/ingest/showcase.py")),
    _rule("showcase", "users/_showcase", "run files; held and hit from the mod log",
          showcase_partial, as_of_build("showcase", showcase_finish), (*_NIGHTLY, "infra/lambda/ingest/showcase.py"), log=True),
    _rule("fight_lines", "users/_fight-demand", "run files, enemy HP from the game data",
          fight_lines_partial, as_of_build("fight", fight_lines_finish), (*_NIGHTLY, "power_data.json")),
    _rule("mod_pack", "mod/v1/pack", "run files and published offers; the ruler is _fight-demand's",
          pack_partial, as_of_build("pack", pack_finish), (*_NIGHTLY, *_VERSIONS, "infra/lambda/ingest/mod_pack.py", "event_catalog.json")),
    _rule("seed_file", "users/<slug>/_seeds", "run files; offers from the published run", seeds_partial,
          seeds_finish),
    _rule("coop_links", "users/<slug>/_coop", "run files of every member", coop_partial, coop_finish),
    _rule("votes", "feedback and reaction counts", "the stored vote, reply and reaction rows", None,
          votes_finish, ("infra/lambda/ingest/feedback.py", "infra/lambda/ingest/reactions.py")),
]
