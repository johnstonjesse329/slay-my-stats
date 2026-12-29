"""The daily snapshot the mod's in-game stats read (nothing in the game calls an API).

Built by the benchmark refresh (benchmark.py) from the fight lines and act cuts it just
computed and the public totals (users/_stats.json.gz, and users/_stats_acts.json.gz for actPicks). Three files under mod/v1/:

    pack.json.gz            replaced daily
    synergy.<hash>.json     static game data, named by its content; the pack names it
    pack.meta.json.gz       {"built", "id"}: the pack's build time and the first 10 hex digits of the
                            SHA-256 of pack.json.gz as stored; the ingest compares uploaded runs with it
    advice.<hash>.json      the mod's card-suggestion data (lists, per-card calls, wording, numbers),
                            from mod_advice.json at the repo root; named by its content, the pack names it

    {"v": 1, "built": <seconds>, "synergy": "synergy.0a1b2c3d4e.json" or null,
     "advice": "advice.0a1b2c3d4e.json" or null,
     "ruler": {"encounters": {id: {"pool": [base, tough], "tiers": [line, line]}},
               "cuts": {"acts": [{"guard": [lo, hi], "pace": [lo, hi]}], "run": {...}}},
     "lanes": {"solo" | "multi": {
         "chars" | "cards" | "relics": {id: [runs, wins]},
         "picks": {char: {"cards" | "relics": {id: [picks, wins picked, offers, wins skipped]}}},
         "actPicks": {act: {char: {"cards" | "relics": {id: [picks, wins picked, offers, wins skipped]}}}},
         "events": {event: {"v": visits, "o": {option: [taken, wins]},
                            "h": visits with a recorded history,
                            "s": {stage: {choice: [taken, wins]}}}}}}}

"o" counts the choice made on an event's first page, summed over characters. "v" is there
only where every visit offers every option (the event catalog flags the others), so that
taken / v is a pick rate. "s" is the choices made on every page, as the events page keeps
them (stage and choice names are the page's own, e.g. "ALL.2": {"ALL.CLAM_ROLL": [n, wins]}),
summed over characters without the grants; "h" is the visits that have a recorded history, so
a stage's taken / h is a rate among those. Both are left out where no character has them.

actPicks is picks split by act ("1" to "3"): only the offers made in that act, a boss reward
counting toward the next act and one after the last boss left out. A total counted before the
split has none, and the lane then carries an empty actPicks.

A pick here is one taken from an offer, so picks / offers is the pick rate and wins picked /
picks its win rate; a relic obtained without a recorded choice (handler's "granted") is left
out of both. A total without givenVersion (not yet recounted) can't say which wins were
granted ones: picks and offers are still right and are published, and wins picked keeps the
granted wins until the recount (installed mods read picks and offers). The same holds for
actPicks and the acts file's own givenVersion.

A line is {"turns", "taken", "n"} of the runs that won, with "coop" the same for a party,
or {} when too few have won. Synergies are suggestions only: no win rate is kept for a
combination. No Steam ID, name or seed goes into either file.

The advice file is {"v": 1, "rev": <int >= 0>, "solves": {}, "sets": {}, "cardLines": {},
"lines": {}, "numbers": {}, ...}: advice_problem() is the whole check, the rest is opaque here. Its
hash is the first 10 hex digits of the SHA-256 of the file's bytes as stored, i.e. the
compact, key-sorted JSON before gzip (the synergy file's rule). Files are written once and never
deleted: past suggestions are re-scored against the version they were made with. Nothing reads
mod_advice.json at publish time except the bundle copy, so a changed file goes live at the next
benchmark run after the deploy (or `{"only": "mod_pack"}`). An unusable file publishes the pack
with "advice": null.

A change an older mod can't read goes in mod/v2/ beside v1.
"""
import gzip
import hashlib
import json
from pathlib import Path

import showcase

PREFIX = "mod/v1/"
PACK_KEY = PREFIX + "pack.json.gz"
META_KEY = PREFIX + "pack.meta.json.gz"  # {"built", "id"} of the pack above, for snapshots.py
SIZE_BUDGET = 400 * 1024  # gzipped pack; over it is logged
LINE_FIELDS = ("turns", "taken", "n")
PICK_FIELDS = (0, 1, 4, 5)  # of handler's pick slots: picks, wins picked, offers, wins skipped
HANDED_OVER = 6  # of the same slots: picks that were never offered
HANDED_WINS = 7  # and the wins of those
GIVEN_VERSION = 1  # handler.GIVEN_VERSION (a test pins them): the total's HANDED_WINS slot is complete

_STATIC_FILE = Path(__file__).with_name("mod_synergy.json")
_ADVICE_FILE = Path(__file__).with_name("mod_advice.json")  # copied from the repo root at bundling
ADVICE_SECTIONS = ("solves", "sets", "cardLines", "lines", "numbers")


def static_data() -> dict:
    """{"synergy", "archetypes", "basic", "fixedEvents"} from the bundle (build_site.write_mod_synergy),
    or {} when the bundle has none."""
    try:
        return json.loads(_STATIC_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def advice_problem(doc) -> str | None:
    """Why this isn't a usable advice file, or None when it is."""
    if not isinstance(doc, dict):
        return "not a JSON object"
    if doc.get("v") != 1 or isinstance(doc.get("v"), bool):
        return "v is not 1"
    rev = doc.get("rev")
    if not isinstance(rev, int) or isinstance(rev, bool) or rev < 0:
        return "rev is not a non-negative integer"
    for name in ADVICE_SECTIONS:
        if not isinstance(doc.get(name), dict):
            return f"{name} is not an object"
    return None


def advice_data(path: Path | None = None) -> dict | None:
    """The parsed advice file (mod_advice.json beside this module in the bundle), or None when it is
    missing or unusable; the reason is logged."""
    path = path or _ADVICE_FILE
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        print(json.dumps({"mod_advice_unusable": f"{type(e).__name__}: {e}"}))
        return None
    problem = advice_problem(doc)
    if problem:
        print(json.dumps({"mod_advice_unusable": problem}))
        return None
    return doc


def _line(line: dict) -> dict:
    out = {k: line[k] for k in LINE_FIELDS if k in line}
    if "coop" in line:
        out["coop"] = _line(line["coop"])
    return out


def ruler(benchmark: dict) -> dict:
    return {"encounters": {enc: {"pool": d["pool"], "tiers": [_line(t) for t in d["tiers"]]}
                           for enc, d in benchmark["encounters"].items()},
            "cuts": benchmark["cuts"]}


def _pick(q: list, given: bool) -> list | None:
    """[picks, wins picked, offers, wins skipped] of one id's slots, or None when offers weren't counted.
    Without a complete HANDED_WINS slot (given), wins picked includes the granted wins."""
    if len(q) <= max(PICK_FIELDS):  # shorter totals never counted offers
        return None
    picks, wins, offers, skip_wins = (q[s] for s in PICK_FIELDS)
    handed = sum(q[HANDED_OVER:HANDED_OVER + 1])
    if given and len(q) > HANDED_WINS:
        wins -= q[HANDED_WINS]
    return [picks - handed, wins, offers, skip_wins]


def _picks(picks: dict, given: bool) -> dict:
    return {char: {kind: {i: p for i, q in kinds.get(kind, {}).items() if (p := _pick(q, given))}
                   for kind in ("cards", "relics")}
            for char, kinds in picks.items()}


def _act_picks(acts: dict, given: bool) -> dict:
    return {act: _picks(grouped.get("picks", {}), given) for act, grouped in acts.items()}


def _events(picks: dict, fixed: set) -> dict:
    out = {}
    for kinds in picks.values():
        for event_id, ev in kinds.get("events", {}).items():
            into = out.setdefault(event_id, {"o": {}})
            if event_id in fixed:
                into["v"] = into.get("v", 0) + ev["v"]
            for option, (taken, wins, *_) in ev["o"].items():
                if "." in option:  # a later page of a multi-step event
                    continue
                have = into["o"].setdefault(option, [0, 0])
                have[0] += taken
                have[1] += wins
            if ev.get("h"):
                into["h"] = into.get("h", 0) + ev["h"]
            for stage, choices in (ev.get("s") or {}).items():
                for choice, (taken, wins, *_) in choices.items():
                    have = into.setdefault("s", {}).setdefault(stage, {}).setdefault(choice, [0, 0])
                    have[0] += taken
                    have[1] += wins
    return out


def lanes(stats: dict, fixed_events: set = frozenset(), acts: dict | None = None) -> dict:
    """acts: users/_stats_acts.json.gz, where the per-act picks are kept apart from the totals."""
    given = stats.get("givenVersion") == GIVEN_VERSION
    acts_given = (acts or {}).get("givenVersion") == GIVEN_VERSION
    out = {}
    for lane in ("solo", "multi"):
        totals = stats.get(lane, {})
        out[lane] = {**{k: totals.get(k, {}) for k in ("chars", "cards", "relics")},
                     "picks": _picks(totals.get("picks", {}), given),
                     "actPicks": _act_picks((acts or {}).get(lane, {}).get("actPicks", {}), acts_given),
                     "events": _events(totals.get("picks", {}), fixed_events)}
    return out


def advice_file(advice: dict | None):
    """(name, bytes) of the advice file, or (None, None) when there is no usable one."""
    if advice is None or advice_problem(advice):
        return None, None
    body = json.dumps(advice, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return f"advice.{hashlib.sha256(body).hexdigest()[:10]}.json", body


def build(benchmark: dict, stats: dict, static: dict, now: float, acts: dict | None = None,
          advice: dict | None = None):
    """(pack, synergy file name or None, synergy file bytes or None, advice file name or None,
    advice file bytes or None)."""
    advice_name, advice_body = advice_file(advice)
    name = body = None
    if static.get("synergy"):
        body = json.dumps({"v": 1, "synergy": static["synergy"], "archetypes": static.get("archetypes"),
                           "families": showcase.SYNERGY_FAMILIES, "basic": static["basic"]},
                          sort_keys=True, separators=(",", ":")).encode("utf-8")
        name = f"synergy.{hashlib.sha256(body).hexdigest()[:10]}.json"
    pack = {"v": 1, "built": int(now), "synergy": name, "advice": advice_name, "ruler": ruler(benchmark),
            "lanes": lanes(stats, set(static.get("fixedEvents") or ()), acts)}
    return pack, name, body, advice_name, advice_body


def encode(pack: dict) -> bytes:
    return gzip.compress(json.dumps(pack, separators=(",", ":")).encode("utf-8"), mtime=0)


def publish(store, benchmark: dict, stats: dict, now: float, static: dict | None = None,
            acts: dict | None = None, advice: dict | None = None) -> None:
    """static, advice: the game data and the advice file, when they aren't in the bundle (tools/build_mod_pack.py)."""
    pack, name, body, advice_name, advice_body = build(
        benchmark, stats, static_data() if static is None else static, now, acts,
        advice_data() if advice is None else advice)
    # The static files first, so the pack never names one that isn't there. Never deleted.
    for file_name, file_body in ((name, body), (advice_name, advice_body)):
        if file_name and store.get(PREFIX + file_name) is None:  # the name is the content: written once
            store.put(PREFIX + file_name, gzip.compress(file_body, mtime=0), {}, None)
    data = encode(pack)
    previous = store.get(PACK_KEY)
    store.put(PACK_KEY, data, {}, previous[2] if previous else None)
    # Beside it, what the ingest needs to tell whether a run used this pack (snapshots.py), without
    # downloading it: the build time and id already in the pack and its file name. Best effort.
    try:
        meta = gzip.compress(json.dumps({"built": pack["built"], "id": hashlib.sha256(data).hexdigest()[:10]}).encode(), mtime=0)
        old = store.get(META_KEY)
        store.put(META_KEY, meta, {}, old[2] if old else None)
    except Exception as e:  # noqa: BLE001
        print(json.dumps({"mod_pack_meta_failed": type(e).__name__}))
    print(json.dumps({"mod_pack_bytes": len(data), "over_budget": len(data) > SIZE_BUDGET,
                      "synergy": name, "advice": advice_name}))
