"""The Hall of Fame page's file: the top runs per record, the flawless final boss wins and the players
with an A10 win on every character.

Built by the daily benchmark refresh (benchmark.py) from every published run and published as
users/_hall.json.gz. The page (site/boot.js, placeHallOfFame) only draws it.

    {"v": 1, "built": <seconds>, "chars": [...],
     "feats": {<record>: [{"slug", "name", "ts", "asc", "char"?, "mp"?, "n", "card"?}, ...]},
     "flawless": [{"slug", "name", "ts", "asc", "char", "mp"?}, ...],   # every one, newest first
     "a10": [{"slug", "name"}, ...]}                                    # by name

A run counts when it is a win in a mode of MODES (a run with no mode is standard), has no custom-run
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
# (record key, True when the largest figure wins)
FEATS = (("deck_big", True), ("deck_small", False), ("fastest", False), ("damage", True), ("hit", True),
         ("block", True), ("cards", True), ("energy", True))
# record key -> the run record (records.records) it reads
TURN_RECORDS = {"damage": "damageInTurn", "hit": "largestHit", "block": "blockInTurn",
                "cards": "cardsInTurn", "energy": "energyInTurn"}


def eligible(raw) -> bool:
    return (bool(raw.get("win")) and raw.get("game_mode", "standard") in MODES
            and not raw.get("modifiers"))


def _positive(value) -> bool:
    return type(value) in (int, float) and value > 0


def entry(raw, slot, player, confirmed, found, no_damage) -> dict:
    """What the Hall of Fame keeps of one eligible run. `slot` is the uploader's seat in a
    multiplayer run (None for solo), `player` that seat's entry, `found` the seat's turn records.
    `confirmed` is False when a multiplayer run does not name the uploader in that seat: the run
    then has no figure that belongs to one player. `no_damage()` is showcase.final_boss_no_damage of that
    seat, which the caller shares with the showcase facts."""
    out = {"asc": raw.get("ascension") or 0}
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


def build(rows, now) -> dict:
    """The file from `rows`, [({"slug", "name", "ts"}, entry), ...] in any order."""
    rows = sorted(rows, key=lambda r: (r[0]["ts"], r[0]["slug"]))  # oldest first: a tie goes to the earliest run

    def line(who, e):
        return {**who, **{k: e[k] for k in ("asc", "char", "mp") if k in e}}

    feats = {}
    for key, largest in FEATS:
        figure = {"deck_big": "deck", "deck_small": "deck", "fastest": "time"}.get(key, key)
        have = [(who, e) for who, e in rows if figure in e]
        have.sort(key=lambda r: -r[1][figure] if largest else r[1][figure])  # stable
        feats[key] = [{**line(who, e), "n": e[figure],
                       **({"card": e["card"]} if key == "hit" and "card" in e else {})}
                      for who, e in have[:TOP]]
    won, names = {}, {}
    for who, e in rows:
        if e["asc"] == 10 and "char" in e:
            won.setdefault(who["slug"], set()).add(e["char"])
            names[who["slug"]] = who["name"]
    every = sorted((slug for slug, chars in won.items() if chars >= set(CHARS)),
                   key=lambda slug: (names[slug].casefold(), slug))
    return {"v": 1, "built": int(now), "chars": list(CHARS), "feats": feats,
            "flawless": [line(who, e) for who, e in reversed(rows) if e.get("flawless")],
            "a10": [{"slug": slug, "name": names[slug]} for slug in every]}
