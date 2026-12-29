"""The Hall of Fame page's file: the top runs per record, the flawless final boss wins, the longest
win streaks and the players with an A10 win on every character.

Built by the daily benchmark refresh (benchmark.py) from every published run and published as
users/_hall.json.gz. The page (site/boot.js, placeHallOfFame) only draws it.

    {"v": 1, "built": <seconds>, "chars": [...],
     "feats": {<record>: [{"slug", "name", "ts", "asc", "char"?, "mp"?, "mode"?, "n", "card"?}, ...]},
     "views": {<players>: {<game mode>: {<record>: [...]}}},   # as feats, every other combination
     "flawless": [{"slug", "name", "ts", "asc", "char", "mp"?, "mode"?}, ...],   # every one, newest first
     "streaks": {"a10" | "dread": {"solo" | "multi": [{"slug", "name", "ts", "n", "mp"?}, ...]}},
     "a10": [{"slug", "name"}, ...],                                    # by name
     "a10_by": {"solo" | "multi": [{"slug", "name"}, ...]}}             # as a10, those runs only

"a10" is the players whose A10 wins cover every character; "a10_by" asks the same of their solo
wins alone and of their multiplayer wins alone. Neither is split by game mode.

"feats" is every player count and game mode together; "views" holds the rest, by players
("all", "solo", "multi") and game mode ("all", "standard", "dread"). "mode" is only there for Dread.

A streak is a player's longest run of wins in play order, a loss resetting it, counted apart for
their solo and their multiplayer runs: "a10" over standard runs at ascension 10 or above, "dread"
over Dread runs (the profile's ascension tracker, js/render-helpers.js). Losses and runs with
modifiers count; "ts" is the streak's last win, and a streak under STREAK_MIN is left out.

A run counts for a record when it is a win in a mode of MODES (a run with no mode is standard), has no custom-run
modifiers and no copy of it had an auto-play mod (the refresh drops those). Other mods never
drop a run. A row is one player's run, so co-op teammates each have their own. A figure a run
does not have (no run time, no turn log, an older mod's log) keeps it out of that record only.
"""
import run as run_module
import showcase

# The game's characters, as the A10 list asks for them (infra/tests/test_hall.py holds them to run.py's).
CHARS = ("DEFECT", "FOOL", "IRONCLAD", "NECROBINDER", "REGENT", "SILENT")
MODES = ("standard", "dread")  # an allow-list: a mode added by the game stays out
TOP = 10
STREAK_MIN = 2
PLAYERS = ("all", "solo", "multi")
GAME_MODES = ("all", *MODES)
# (record key, True when the largest figure wins)
FEATS = (("deck_big", True), ("deck_small", False), ("fastest", False), ("damage", True), ("hit", True),
         ("block", True), ("cards", True), ("energy", True))
# record key -> the run record (records.records) it reads
TURN_RECORDS = {"damage": "damageInTurn", "hit": "largestHit", "block": "blockInTurn",
                "cards": "cardsInTurn", "energy": "energyInTurn"}


def eligible(raw) -> bool:
    return (bool(raw.get("win")) and raw.get("game_mode", "standard") in MODES
            and not raw.get("modifiers"))


def streak_record(raw):
    """[mode, ascension, won, multiplayer] of a run that can extend or break a streak, or None. Read
    as the profile reads it: no mode is standard, more than one player is multiplayer."""
    mode = raw.get("game_mode", "standard")
    if mode not in MODES:
        return None
    asc = raw.get("ascension")
    players = raw.get("players")
    return [mode, asc if type(asc) is int else 0, bool(raw.get("win")),
            isinstance(players, list) and len(players) > 1]


def _positive(value) -> bool:
    return type(value) in (int, float) and value > 0


def entry(raw, slot, player, confirmed, found, no_damage) -> dict:
    """What the Hall of Fame keeps of one eligible run. `slot` is the uploader's seat in a
    multiplayer run (None for solo), `player` that seat's entry, `found` the seat's turn records.
    `confirmed` is False when a multiplayer run does not name the uploader in that seat: the run
    then has no figure that belongs to one player. `no_damage()` is showcase.final_boss_no_damage of that
    seat, which the caller shares with the showcase facts."""
    out = {"asc": raw.get("ascension") or 0}
    if raw.get("game_mode") == "dread":
        out["mode"] = "dread"
    if slot is not None:
        out["mp"] = True
    if _positive(raw.get("run_time")):
        out["time"] = raw["run_time"]
    if not confirmed:
        return out
    char = run_module.strip_prefix(player.get("character") or "", "CHARACTER.")
    if char:
        out["char"] = char
    deck = sum(1 for c in player.get("deck") or [] if isinstance(c, dict) and c.get("id"))
    if deck:
        out["deck"] = deck
    for key, record in TURN_RECORDS.items():
        row = (found or {}).get(record)
        if row and _positive(row.get("n")):
            out[key] = row["n"]
            if key == "hit" and row.get("card"):
                out["card"] = row["card"]
    if no_damage():
        out["flawless"] = True
    return out


def _line(who, e):
    return {**who, **{k: e[k] for k in ("asc", "char", "mp", "mode") if k in e}}


def _feats(rows):
    """The top TOP of each record among `rows`, which are oldest first."""
    feats = {}
    for key, largest in FEATS:
        figure = {"deck_big": "deck", "deck_small": "deck", "fastest": "time"}.get(key, key)
        have = [(who, e) for who, e in rows if figure in e]
        have.sort(key=lambda r: -r[1][figure] if largest else r[1][figure])  # stable
        feats[key] = [{**_line(who, e), "n": e[figure],
                       **({"card": e["card"]} if key == "hit" and "card" in e else {})}
                      for who, e in have[:TOP]]
    return feats


def _streaks(runs):
    """The "streaks" of the file from `runs`, [({"slug", "name", "ts"}, streak_record), ...]."""
    current, best = {}, {}  # (kind, players, slug) -> wins in a row; -> (length, last win's row)
    for who, (mode, asc, win, mp) in sorted(runs, key=lambda r: (r[0]["ts"], r[0]["slug"])):
        if mode == "standard" and asc < 10:
            continue  # neither extends nor breaks an A10 streak
        key = ("dread" if mode == "dread" else "a10", "multi" if mp else "solo", who["slug"])
        current[key] = current.get(key, 0) + 1 if win else 0
        if current[key] > best.get(key, (0, None))[0]:
            best[key] = (current[key], who)
    out = {kind: {"solo": [], "multi": []} for kind in ("a10", "dread")}
    for (kind, players, _), (n, who) in sorted(best.items(), key=lambda b: (-b[1][0], b[1][1]["ts"], b[0][2])):
        rows = out[kind][players]
        if n >= STREAK_MIN and len(rows) < TOP:
            rows.append({**who, "n": n, **({"mp": True} if players == "multi" else {})})
    return out


def _every_char(rows):
    """The players whose A10 wins among `rows` cover every character, by name."""
    won, names = {}, {}
    for who, e in rows:
        if e["asc"] == 10 and "char" in e:
            won.setdefault(who["slug"], set()).add(e["char"])
            names[who["slug"]] = who["name"]
    every = sorted((slug for slug, chars in won.items() if chars >= set(CHARS)),
                   key=lambda slug: (names[slug].casefold(), slug))
    return [{"slug": slug, "name": names[slug]} for slug in every]


def build(rows, now, runs=()) -> dict:
    """The file from `rows`, [({"slug", "name", "ts"}, entry), ...], and `runs`, the same with each
    run's streak_record, both in any order."""
    rows = sorted(rows, key=lambda r: (r[0]["ts"], r[0]["slug"]))  # oldest first: a tie goes to the earliest run
    views = {}
    for players in PLAYERS:
        for mode in GAME_MODES:
            if (players, mode) != ("all", "all"):
                views.setdefault(players, {})[mode] = _feats([
                    (who, e) for who, e in rows
                    if (players == "all" or e.get("mp", False) == (players == "multi"))
                    and (mode == "all" or e.get("mode", "standard") == mode)])
    return {"v": 1, "built": int(now), "chars": list(CHARS), "feats": _feats(rows), "views": views,
            "flawless": [_line(who, e) for who, e in reversed(rows) if e.get("flawless")],
            "streaks": _streaks(runs),
            "a10": _every_char(rows),
            "a10_by": {players: _every_char([r for r in rows if r[1].get("mp", False) == (players == "multi")])
                       for players in ("solo", "multi")}}
