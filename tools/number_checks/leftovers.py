"""The published fields no other module compares: profile months and tallies, what the run page copies
from the run file and the mod's upload, and the parts of an OP tile's records."""
import time

from number_checks.base import Rule, differs
from number_checks.mod_log import _kept, _same_screen, page_run, record_table
from number_checks.site_files import facts, load

MARKS = ("green", "yellow", "red")
COMBAT = ("monster", "elite", "boss")


def _mod(doc):
    mod = doc.get("slay_my_stats_mod")
    return mod if isinstance(mod, dict) else {}


def _gameplay(mods):
    return sorted(str(m.get("id"))[:64] for m in mods or [] if isinstance(m, dict)
                  and (m.get("gameplay") is True or m.get("affects_gameplay") is True))


# -- run_marks: what the run file itself says -----------------------------------

def _fight_floor(run, floor):
    if type(floor) is not int or not 0 < floor <= len(run.nodes):
        return False
    node = run.nodes[floor - 1]
    return node.get("map_point_type") in COMBAT or any(
        str(r.get("model_id")).startswith("ENCOUNTER.") for r in node.get("rooms") or [])


def rule_run_marks(run):
    n, bad, unjudged = 0, [], []
    mods = run.pub.get("mods")
    if mods:
        n += 1
        bad += differs("mods[].gameplay", _gameplay(mods), _gameplay(_mod(run.doc).get("mods")))
    seen = set()
    for row in run.pub.get("measured") or []:
        floor = row.get("floor")
        n += 1
        if floor in seen or not _fight_floor(run, floor):
            bad.append(("measured[].floor", floor, "one row, on a floor with a fight"))
        seen.add(floor)
    cut = run.pub.get("logCut")
    if cut:
        n += 1
        if cut.get("floor") in seen or not _fight_floor(run, cut.get("floor")):
            bad.append(("logCut.floor", cut.get("floor"), "a fight floor without turn stats"))
    mp = len(run.doc.get("players") or []) > 1
    for relic, rows in (run.pub.get("relicsOffered") or {}).items():
        for row in rows:
            floor = row.get("floor")
            if not row.get("picked") or type(floor) is not int or not 0 <= floor < len(run.stats):  # 0-based here
                continue
            node, stats = run.nodes[floor], run.stats[floor]
            kinds = {node.get("map_point_type")} | {r.get("room_type") for r in node.get("rooms") or []}
            # these rooms record no offer: whatever was obtained there was handed over
            if stats.get("ancient_choice") or kinds & {"shop", "event", "unknown", "ancient"} or (
                    mp and "treasure" in kinds) or not kinds & {*COMBAT, "treasure"}:
                continue
            n += 1
            if row.get("granted") is not True:
                bad.append((f"relicsOffered.{relic}[].granted", row.get("granted"), True))
    return n, bad, unjudged


# -- upload_copy: what the mod's upload says ------------------------------------

def _every(mod):
    return any(isinstance(e, dict) and e.get("kind") in ("card", "shop", "grid") and isinstance(e.get("asked"), bool)
               for e in mod.get("help") or [])


def _health(shown, raw):
    """Published logHealth fields that are not the mod's own (counts are clamped at 0)."""
    raw = raw if isinstance(raw, dict) else {}
    for key in ("v", "events", "fightsStarted", "fightsEnded", "lastFloor", "truncated", "ignoredPreview"):
        if key not in shown:
            continue
        want = raw.get(key)
        if key == "ignoredPreview":
            want = {k: v for k, v in (want or {}).items() if k in shown[key]}
        elif type(want) is int:
            want = max(0, min(want, 10 ** 9))
        yield key, shown[key], want


def _coords(entry):
    return [o for o in entry.get("options") or [] if isinstance(o, list)]


def _map_fields(run, row, entry):
    """(field, published, expected) for one map screen's help row."""
    warned = [w for w in entry.get("warned") or [] if isinstance(w, list) and len(w) == 3 and w[2] in MARKS]
    if "warned" in row:
        yield "warned", row["warned"], warned
    logged = entry.get("taken") if entry.get("taken") in _coords(entry) else None
    if "modTaken" in row:
        yield "modTaken", row["modTaken"], logged
    path = next((m.get("path") for m in run.carried("maps", ("act",)).get((row.get("act"),), [])), None) or []
    walked = next((c for c in path if c in _coords(entry)), None)
    if "taken" in row:
        yield "taken", row["taken"], walked or logged
    if "tookRed" in row:
        yield "tookRed", row["tookRed"], any(w[2] == "red" and w[:2] in path for w in warned)


def _upgrades(options):
    return {(o.get("id"), o.get("upgrade")) for o in options or [] if isinstance(o, dict) and o.get("upgrade")}


def rule_upload_copy(run):
    mod, pub = _mod(run.doc), run.pub
    found = []
    if "multiplayerIdsShared" in pub:
        found.append(("multiplayerIdsShared", pub["multiplayerIdsShared"],
                      run.doc.get("multiplayerIdsShared") is not False))
    if pub.get("help"):
        found.append(("helpEvery", pub.get("helpEvery") is True, run.help_every(lambda d: _every(_mod(d)))))
    if pub.get("logHealth"):
        found += [(f"logHealth.{k}", a, b) for k, a, b in _health(pub["logHealth"], mod.get("logHealth"))]
    records = pub.get("records")
    if records and "attributed" in records and run.log is not None \
            and records.get("events") == len(run.events):
        kinds = {e.get("k") for e in run.events}
        found.append(("records.attributed", records["attributed"],
                      "action0" in kinds and any(e.get("k") == "hit" and "card" in e.get("a", {}) for e in run.events)))
    logged = run.carried("help", ("kind", "floor"))  # an earlier upload of the same floors can hold a screen
    for row in pub.get("help") or []:
        entries = logged.get((row.get("kind"), row.get("floor")), [])
        same = [e for e in entries if _same_screen(row, e)]
        at = f"help floor {row.get('floor')} {row.get('kind')}"
        if not same:
            continue  # help_taken fails a row the mod never logged
        # of several logged entries of one screen, the one that differs least
        if row.get("kind") == "map":
            found += min(([(f"{at} {k}", a, b) for k, a, b in _map_fields(run, row, e)] for e in same),
                         key=lambda rows: sum(a != b for _, a, b in rows))
        elif isinstance(row.get("modTaken"), str):  # a room screen the run file overrode: one id, whole
            sent = any(row["modTaken"] == e.get("taken") for e in entries)
            found.append((f"{at} modTaken", row["modTaken"], row["modTaken"] if sent else None))
        elif row.get("modTaken"):
            offered = [t for e in entries if isinstance(e.get("taken"), list) for t in e["taken"]]
            found.append((f"{at} modTaken", [t for t in row["modTaken"] if t not in offered], []))
        for key, source in (("askedDiffers", "askedDiffers"), ("callRaw", "call")):
            if key in row:
                ok = any(_kept(row[key], e.get(source)) for e in same)
                found.append((f"{at} {key}", row[key], row[key] if ok else same[-1].get(source)))
        for i, repeat in enumerate(row.get("repeats") or []):
            shown = _upgrades(repeat.get("options"))
            if shown:
                raw = set().union(*(_upgrades(e.get("options")) for e in entries))
                found.append((f"{at} repeats[{i}].options.upgrade", sorted(shown - raw), []))
    return len(found), [(f, a, b) for f, a, b in found if a != b]


# -- player_files: profile months and tallies, seed rows, OP tile records -------

TILE_PARTS = ("damageInTurn", "blockInTurn", "energyInTurn")


def _tally(runs):
    out = {"n": 0, "wins": 0, "a10": 0, "low": 0, "dread": 0, "last": 0, "chars": {}}
    for f in runs:
        if f["assisted"]:
            continue
        out["n"] += 1
        out["last"] = max(out["last"], f["ts"])
        cell = out["chars"].setdefault(f["char"], [None, 0])
        if not f["won"]:
            continue
        out["wins"] += 1
        asc, mode = f["asc"], f["mode"]
        out["a10"] += asc == 10 and mode in ("standard", "dread")
        out["low"] += mode == "standard" and asc < 10
        if mode == "dread":
            out["dread"] += 1
            cell[1] = 1
        elif mode == "standard" and (cell[0] is None or asc > cell[0]):
            cell[0] = asc
    return out


def _ties(run, tile, own):
    """Whether a tile's energy record names another turn that the log shows to hold the same figures as
    the run's own record: either turn is then the record."""
    place = ("fight", "turn", "enc")
    most, mine = tile.get("mostFromCards") or {}, own.get("mostFromCards") or {}
    rest = lambda d: {k: v for k, v in d.items() if k not in (*place, "mostFromCards")}
    if run is None or run.log is None or rest(tile) != rest(own) or rest(most) != rest(mine):
        return False
    run = page_run(run)
    if (run.pub.get("records") or {}).get("events") != len(run.events):
        return False
    start, gains, _, _, encs = record_table(run)

    def holds(r, figures):
        key = r.get("fight"), r.get("turn")
        now = start.get(key, 0) + gains[key], start.get(key, 0), gains[key]
        return (key in start or key in gains) and encs.get(key[0]) == r.get("enc") and figures(now)

    return holds(tile, lambda now: now == (tile.get("n"), tile.get("start"), tile.get("fromCards"))) \
        and (not most or holds(most, lambda now: now[2] == most.get("n")))


def player_files_partial(player):
    n, bad, unjudged = 0, [], []
    mine = facts(player)
    doc = load(player.data, f"users/{player.slug}.json.gz") or {}
    months = {}
    for ts in sorted(mine):
        months.setdefault(time.strftime("%Y-%m", time.gmtime(ts)), []).append(ts)
    for month in sorted({*months, *(doc.get("months") or {})}):
        want = months.get(month, [])
        n += 1
        bad += differs(f"{player.slug} months.{month}", (doc.get("months") or {}).get(month, []), want)
        shown = (doc.get("tally") or {}).get(month)
        if shown is None:
            continue
        if any(mine[ts]["doc"] is None for ts in want):
            unjudged.append("a month with a run whose run file is gone")
            continue
        for key, value in _tally([mine[ts] for ts in want]).items():
            n += 1
            bad += differs(f"{player.slug} tally.{month}.{key}", shown.get(key), value)
    # A seed row is this player's run of the same start time ("t"; its "s" is the game seed).
    for row in (load(player.data, f"users/{player.slug}/_seeds.json.gz") or {}).get("runs") or []:
        f = mine.get(row.get("t"))
        if f is None or f["doc"] is None:
            unjudged.append("a seed row whose run file is not here")
            continue
        n += 1
        bad += differs(f"seeds {player.slug} {row.get('t')} x.gameplay", _gameplay(row.get("x")),
                       _gameplay(_mod(f["doc"]).get("mods")))
    tied = set()  # runs whose OP tile shows another turn that ties its energy record
    for row in (load(player.data, "users/_op-runs.json.gz") or {}).get("runs") or []:
        ts, tile = row.get("ts"), (row.get("rec") or {}).get("energyInTurn")
        if row.get("slug") != player.slug or not tile:
            continue
        own = ((player.pubs.get(ts) or {}).get("records") or {}).get("energyInTurn")
        if own and own != tile and _ties(getattr(player, "runs", {}).get(ts), tile, own):
            tied.add(ts)
    return {"n": n, "bad": bad, "unjudged": unjudged, "tied": tied,
            "records": {ts: f["pub"]["records"] for ts, f in mine.items() if f["pub"].get("records")}}


def player_files_finish(data, partials):
    n, bad, unjudged = 0, [], []
    for part in partials.values():
        n += part["n"]
        bad += part["bad"]
        unjudged += part["unjudged"]
    for row in (load(data, "users/_op-runs.json.gz") or {}).get("runs") or []:
        records = (partials.get(row.get("slug")) or {}).get("records", {}).get(row.get("ts")) or {}
        for name in TILE_PARTS:
            tile, own = (row.get("rec") or {}).get(name), records.get(name)
            if not tile:
                continue
            if not own or own.get("n") != tile.get("n"):
                unjudged.append("a tile record the run's own record does not show (op_runs judges the number)")
                continue
            n += 1
            if name == "energyInTurn" and row.get("ts") in partials[row["slug"]]["tied"]:
                continue
            bad += differs(f"_op-runs {row['slug']} {row['ts']} rec.{name}", tile, own)
    return n, bad, unjudged


_NEEDS = ("run.py", "infra/lambda/ingest/handler.py", "tools/number_checks/*.py")
RULES = [
    Rule("run_marks", "mods[].gameplay, measured[].floor, logCut.floor, relicsOffered[].granted", "the run file",
         rule_run_marks, needs=_NEEDS + ("infra/lambda/ingest/measured.py",), least=15700),
    Rule("upload_copy", "helpEvery, logHealth, multiplayerIdsShared, records.attributed, help[] copies",
         "the mod's upload", rule_upload_copy, log=True, needs=_NEEDS, least=4400),
    Rule("player_files", "profile months and tally, seeds x[].gameplay, _op-runs rec parts",
         "run files; each run's own records", partial=player_files_partial, finish=player_files_finish, log=True,
         needs=_NEEDS + ("infra/lambda/ingest/benchmark.py",), least=20900),
]
