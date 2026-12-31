"""The home page's showcase: cool winning runs from the last 30 days (FB-53).

Built by the daily benchmark refresh (benchmark.py), which already reads every published
run, and published as users/_showcase.json.gz. The page only draws it. Nothing here ranks
players: each tab is a list of runs worth opening. Figure tabs keep the top 30 and
the other tabs keep all matches, newest first.

    {"v": 1, "at": <seconds>, "days": 30,
     "op":       [{"slug", "name", "ts", "char", "asc", "syn"}, ...],
     "held": [{..., "n"}], "hit": [{..., "n"}], "deck": [{..., "n"}],
     "boss_no_damage": [{...}],
     "modes": {"solo": {<tabs>}, "multiplayer": {<tabs>}},
     "other": {"daily": {<tabs>, "modes": {...}}, ...}}

The top-level tabs and `modes` hold every game mode except those in OWN_LIST_MODES, which are
listed under `other`, a key per mode that has runs (no `other` key when none does). Each is
capped on its own.

Multiplayer rows carry "multiplayer": true. Each row describes the uploader's
character, deck and performance, with figure tabs capped separately for each mode.

`syn` is the run's deck synergies, up to SYNERGIES_SHOWN names the Overview's "Win % by
synergy" table also uses (deck_synergies), biggest first; it is left out when the deck has none
or the bundle has no table, and a row without it (an older file) draws without.
"""
import json
from pathlib import Path

import run as run_py
from measured import dt, read_final, read_fights  # derive_telemetry, loaded the way measured.py loads it
from records import read_damage, records
from tools.power_curve.fight_demand import act_readings, run_reading

WINDOW_DAYS = 30
PER_TAB = 30  # the figure tabs
RUN_TABS = ("op", "boss_no_damage")
SYNERGIES_SHOWN = 3
OWN_LIST_MODES = ("daily", "blitz", "custom")  # game modes listed apart from standard and Dread runs

# The names the Overview's synergy table files keys under (SYNERGY_FAMILIES in js/card-face.js,
# kept in step by test_showcase); a key in no family is named by synergy_label.
SYNERGY_FAMILIES = {
    "IRONCLAD": {"Strength": ["power:Strength"], "Exhaust": ["exhaust", "exhaust skills", "exhaust attacks", "Skill Exhaust"], "Block": ["block scaling", "card Block"], "Self-damage": ["HP loss"], "Vulnerable": ["power:Vulnerable"]},
    "SILENT": {"Shiv": ["shiv"], "Poison": ["power:Poison"], "Discard": ["discard"]},
    "DEFECT": {"Lightning": ["lightning", "lightning focus", "lightning slots", "lightning evoke", "lightning passive"], "Frost": ["frost", "frost focus", "frost slots", "frost evoke", "frost passive"], "Dark": ["dark", "dark focus", "dark slots", "dark evoke", "dark passive"], "Plasma": ["plasma slots", "plasma evoke", "plasma passive"], "Zero-cost": ["zero-cost", "zero-cost attacks"], "Status": ["status"]},
    "NECROBINDER": {"Doom": ["power:Doom", "Doom application"], "Osty": ["Osty health", "Osty attacks", "Osty damage"], "Souls": ["souls"], "Ethereal": ["ethereal"]},
    "REGENT": {"Stars": ["stars", "star spending", "star gain", "star-cost cards"], "Forge": ["forge", "blade upgrades"], "Creation": ["creation", "colorless", "minion"]},
    "FOOL": {"Shots": ["aim", "shots", "arrows"], "Impale": ["impale", "dislodge"], "Melodies": ["melodies", "wah melody", "cho melody", "ki melody", "wah cards", "cho cards", "ki cards"], "Sadness": ["sadness"], "Stretch": ["stretch"]},
}

_SYNERGY_FILE = Path(__file__).with_name("showcase_synergy.json")
_table = None


def synergy_table():
    """{"synergy": build_site.build_synergy(), "basic": [Basic card ids]} from the bundle
    (build_site.write_showcase_synergy), or {} when the bundle has none."""
    global _table
    if _table is None:
        try:
            _table = json.loads(_SYNERGY_FILE.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            _table = {}
    return _table


def synergy_label(key) -> str:
    key = key[6:] if key.startswith("power:") else key
    return key[:1].upper() + key[1:]


def deck_synergies(char, deck, relics, table=None, limit=SYNERGIES_SHOWN) -> list:
    """The synergy names a final deck has, the way js/card-face.js's deckLinks and runSynergies
    count them: a key is a link when one card or relic makes it and a different one needs it,
    and a link made only of Basic cards is dropped (every deck starts with those). Biggest
    first (feeders plus users), ties in the order the deck met them; [] with no table."""
    table = synergy_table() if table is None else table
    syn = table.get("synergy")
    if not syn:
        return []
    basic = set(table.get("basic") or [])
    makers, users = {}, {}

    def row_of(card):
        upgrade = 1 if (card.get("current_upgrade_level") or 0) > 0 else 0
        rolls = syn.get("cardRolls", {}).get(card["id"])
        if rolls is not None:
            props = run_py._card_props(card)
            t, r = props.get("TinkerTimeType"), props.get("TinkerTimeRider")
            suffix = f".{t}.{r}" if t is not None and r is not None else ""
            rows = rolls.get(card["id"] + suffix)
            return rows[upgrade] if rows and upgrade < len(rows) else None
        variants = syn.get("cardVariants", {}).get(card["id"])
        return (variants[upgrade] if variants and upgrade < len(variants) else None) or syn["cards"].get(card["id"])

    seen = [(c["id"], row_of(c)) for c in deck or [] if isinstance(c, dict) and c.get("id")]
    seen += [(r["id"], syn["relics"].get(r["id"])) for r in relics or [] if isinstance(r, dict) and r.get("id")]
    for item_id, row in seen:
        if not row:
            continue
        for key in row[0]:
            makers.setdefault(key, {})[item_id] = True
        for key in row[1]:
            users.setdefault(key, {})[item_id] = True
    links = []
    for key in makers:
        m, u = list(makers[key]), list(users.get(key, {}))
        feeders = [x for x in m if any(y != x for y in u)]
        payoffs = [y for y in u if any(x != y for x in feeders)]
        if feeders and payoffs and any(x not in basic for x in feeders + payoffs):
            links.append((len(feeders) + len(payoffs), key))
    families = SYNERGY_FAMILIES.get((char or "").removeprefix("CHARACTER."), {})
    names = []
    for _, key in sorted(links, key=lambda link: -link[0]):
        name = next((n for n, keys in families.items() if key in keys), None) or synergy_label(key)
        if name not in names:
            names.append(name)
    return names[:limit]


def turn_peaks(log, slot=None, timeline=None, log_health=None, build=None) -> dict:
    """The most Block gained, the most Block held at once and the most damage dealt (overkill included) in one
    turn of a run's event log
    (the same reading as tools/export_run_records.py, for a solo run's one player). A key
    is left out when the log has none: a hit total only exists in logs from a mod that records
    `ovk`, and is the run's own records() peak damage in a turn. For multiplayer, only events
    attributed to the uploader's slot count. A solo run's "blocked" is read
    from the same final log as records() (measured.read_final), but summed here by the log's `t`,
    so it can differ from the run's records. With a fight that can't be settled, "blocked" is left
    out when records() leaves that record out,
    and "held" when a snapshot of such a fight is higher than the best settled one. An attempt no floor
    took counts for nothing, and one that cannot be placed is as unsettled as an unsettled fight."""
    block, held, unsure_held = {}, 0, 0
    build = build or (log or {}).get("build")
    final = read_final(log or {}, timeline, log_health, slot)
    events = final.projected.get("log") or []  # not the attempts the player quit
    solved, unsure = set(), set()
    if slot is None:
        events, solved, unsure = final.events, final.solved, final.unsure
    if final.discarded:
        events = [e for e in events if e.get("q") not in final.discarded]
    unsure = unsure | final.doubtful
    # records() below needs the fuller reading of the same events: read them once.
    has_hit = any(e.get("k") == "hit" and "ovk" in (e.get("a") or {}) for e in events)
    reading = (events, read_damage(events, build)) if has_hit or unsure else None
    touched = reading[1][1] if reading else read_fights(events)[1]
    touched = {key for key in touched if key[0] not in solved}
    for e in events:
        a, key = e.get("a") or {}, (e.get("f"), e.get("t"))
        if key[0] in unsure:
            if e.get("k") == "snap" and a.get("why") in ("turn0", "side1"):
                unsure_held = max([unsure_held] + [c.get("blk") or 0 for c in a.get("creatures") or []
                                                   if c.get("c") == "P" and (slot is None or c.get("slot") == slot)])
            continue
        if touched and key in touched:   # hashed only when a turn was undone
            continue   # a turn a player took back: the log holds both versions
        if e.get("k") == "blk" and a.get("c") == "P" and (slot is None or a.get("targetSlot") == slot):
            block[key] = block.get(key, 0) + (a.get("n") or 0)
        elif e.get("k") == "snap" and a.get("why") in ("turn0", "side1"):
            # The player's Block as the turn opens and as it ends (what the enemies attack into),
            # carry-over included: gains alone miss Block kept from earlier turns.
            held = max([held] + [c.get("blk") or 0 for c in a.get("creatures") or []
                                 if c.get("c") == "P" and (slot is None or c.get("slot") == slot)])
    out = {"blocked": max(block.values())} if block else {}
    if held and held >= unsure_held:
        out["held"] = held
    if has_hit or unsure and out:
        page = records(log, slot or 0, timeline, log_health=log_health, final=final, reading=reading,
                       build=build) or {}
        if has_hit and (page.get("damageInTurn") or {}).get("n"):
            out["hit"] = page["damageInTurn"]["n"]
        if not page.get("blockInTurn"):
            out.pop("blocked", None)
    return out


def is_op(fights, encounters, cuts, slot=None) -> bool:
    if slot is None:
        acts = act_readings(fights, encounters, cuts)
    else:
        scored = [f for f in fights if slot < len(f["each"])]
        acts = act_readings(scored, encounters, cuts, taken=lambda f: f["each"][slot], seat=slot)
    reading = run_reading(acts, cuts)
    return bool(reading and reading["op"])


def final_boss_no_damage(raw, damage_slot) -> bool:
    """Check for recorded zero gross damage to the uploader at the last boss of a win."""
    history = raw.get("map_point_history") or []
    if damage_slot is None or not raw.get("win") or raw.get("was_abandoned") or len(history) < 3:
        return False
    bosses = [node for node in history[-1] if node.get("map_point_type") == "boss"]
    # An incomplete A10 history cannot tell us what happened against its second boss.
    double_boss = raw.get("ascension") == 10 and raw.get("game_mode", "standard") == "standard"
    if len(bosses) < (2 if double_boss else 1):
        return False
    boss = bosses[-1]
    encounters = [room for room in boss.get("rooms") or []
                  if str(room.get("model_id")).startswith("ENCOUNTER.")]
    if len(encounters) != 1:
        return False

    stats = boss.get("player_stats") or []
    uploader = stats[damage_slot] if len(stats) == len(raw["players"]) else None
    damage = uploader.get("damage_taken") if isinstance(uploader, dict) else None
    return type(damage) in (int, float) and damage == 0


def build(candidates, now, per_tab=PER_TAB) -> dict:
    """Build tabs from winning runs, with independent results for solo and multiplayer and for
    each game mode of OWN_LIST_MODES. A candidate with no `mode` is a standard run."""
    since = now - WINDOW_DAYS * 86400
    recent = [c for c in candidates if c["ts"] >= since]

    def entry(c, n=None):
        out = {k: c.get(k) for k in ("slug", "name", "ts", "char", "asc")}
        if c.get("multiplayer"):
            out["multiplayer"] = True
        if c.get("syn"):
            out["syn"] = c["syn"]
        return {**out, "n": n} if n is not None else out

    def tabs(runs):
        latest = sorted(runs, key=lambda c: -c["ts"])
        out = {field: [entry(c) for c in latest if c.get(field)] for field in RUN_TABS}
        for field in ("held", "hit", "deck"):
            best = sorted((c for c in runs if c.get(field)), key=lambda c: (-c[field], -c["ts"]))
            out[field] = [entry(c, c[field]) for c in best[:per_tab]]
        return out

    def by_party(runs):
        return {**tabs(runs),
                "modes": {"solo": tabs([c for c in runs if not c.get("multiplayer")]),
                          "multiplayer": tabs([c for c in runs if c.get("multiplayer")])}}

    out = {"v": 1, "at": int(now), "days": WINDOW_DAYS,
           **by_party([c for c in recent if c.get("mode") not in OWN_LIST_MODES])}
    other = {mode: by_party(runs) for mode in OWN_LIST_MODES
             if (runs := [c for c in recent if c.get("mode") == mode])}
    if other:
        out["other"] = other
    return out
