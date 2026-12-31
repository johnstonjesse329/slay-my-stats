"""Turn the mod's raw event log into per-fight and per-turn numbers.

The log holds events and nothing else (see the mod's EventLog.cs); every
judgement about what an event means lives here, where it can be changed and
re-run over logs already in the data bucket instead of costing another played
run.

    from derive_telemetry import derive, check
    d = derive(log, moves)           # {"fights": [...], "turns": [...], "checks": [...]}
    problems = check(d)              # [] when the numbers agree with themselves

The turn model is the part that was wrong in the first version: a turn opens at
the first sign that a new one began and closes only when the *next* one opens, so
the enemy phase belongs to the player's turn. Anything else loses the damage a
fight actually cost.

    python derive_telemetry.py telemetry_raw/<steamid>/<start time>.json.gz
"""
import gzip
import json
import sys
from collections import Counter
from pathlib import Path

# Who was damaged, and whether it counts, is read in fight_hp.py (allies, dead bodies and the
# HP the game removes by itself).
try:
    import fight_hp  # beside this file, in the repo and in the Lambda bundle
except ImportError:  # loaded by path, with this folder not on sys.path
    sys.path.append(str(Path(__file__).resolve().parent))
    import fight_hp
from fight_hp import COUNTED, HP_SENTINEL, PETS, PET_HP, PLAYER

ERUPTION = "POWER.STEAM_ERUPTION_POWER"
EXPLODE = "EXPLODE_MOVE"
STRENGTH = "POWER.STRENGTH_POWER"
# On you, from each Skill you play against an Infested Prism: added to every hit you
# take, until the enemies' side ends.
TAINTED = "POWER.TAINTED_POWER"
# Moves that grow each time they land, and by what: (damage a hit, hits). The move
# list has the first use; a Test Subject's Claw is 3 hits, then 4, then 5.
GROWS = {"PRESSURE_GUN_MOVE": (5, 0), "MULTI_CLAW_MOVE": (0, 1)}


# Bump when the derivation's output for the same log changes: run_db's TEL_LOG_VERSION follows it.
# 2: junk comes from the run's own build's game data (tools/game_data_resolver.py)
# 3: a dead Waterfall Giant's explosion counts in intent, expected and alive
# 4: enemy HP and hits count only by their cause (fight_hp.py)
DERIVE_VERSION = 4


def _resolver():
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    import game_data_resolver
    return game_data_resolver.default_resolver()


def _junk_ids():
    """Status and Curse cards: what an enemy puts in your deck to cost you a draw.

    The set for a log whose game build is NOT known: the ids that are junk in every build snapshot
    holding them (game_builds/, via tools/game_data_resolver.py), never guessed from card names. With no
    snapshots it is empty and junk is simply not counted. A log that names its build (derive(log, build=...)
    or a "build" key in the log) uses that build's own set instead; `derive` says which it used.
    """
    try:
        return _resolver().junk_ids(None)[0]
    except (ImportError, OSError, ValueError):
        return frozenset()


JUNK = _junk_ids()


def junk_for(build):
    """(junk card ids, outcome) for a run's build: exact / mapped from its snapshot, else JUNK with the
    outcome "unknown_build" (no build recorded, or one with no snapshot and no approved mapping)."""
    if build:
        try:
            ids, outcome = _resolver().junk_ids(build)
        except (ImportError, OSError, ValueError):
            return JUNK, "unknown_build"
        if outcome != "unknown_build":
            return ids, outcome
    return JUNK, "unknown_build"

# Events that can only happen inside a turn, used to open one when the game has
# given us no turn boundary yet.
TURN_SCOPED = {"hit", "recv", "blk", "eps", "play1", "draw1", "pow", "orb", "evoke", "star",
               "atk", "potion", "blkc", "pile"}

# Events kept on each turn for the card-flow tables (see run_db.py's telemetry section).
FLOW_KINDS = {"pile", "draw1", "play1", "eps", "disc", "exh", "gen", "atk", "hit", "blk", "side1"}

# Openers. A repeat of one of these within a turn means a new turn began -- which
# is also how an extra turn shows up, since it reuses the turn number.
OPENERS = {"draw0", "erese", "turn0", "side0"}


def _new_turn(number, reason):
    return {
        "n": number, "why": reason, "e0": None, "e1": None, "spent": 0,
        "dmg": 0, "dmg_other": 0, "junk": 0, "taken": 0, "blocked": 0, "bgn": 0,
        "orbs": 0, "evokes": 0,
        "attacks": 0, "hits": 0, "potions": [], "hand": [], "drawn": [], "played": [],
        "discarded": [], "exhausted": [], "generated": [], "powers": {}, "stars": 0,
        "events": 0, "snap0": None, "snap1": None,
        "hand_by_pile": [], "hand_left": [], "hand_at_open": None, "hand_at_end": None,
        "from_draw": [], "targets": [],
        "enemy_powers": [], "vuln": 0, "weak": 0, "vuln_dmg": 0,
        "intent": 0, "expected": 0, "alive": 0, "enemy_lost": 0,
        "self_taken": 0, "self_blocked": 0, "enemy_side": False,
        # The card-flow events that landed in this turn, as logged (references, not copies): run_db's
        # tel_draws / tel_plays walk them in order.
        "flow": [],
    }


def _new_fight(fight, first):
    slots = first.get("damageSlots")
    return {
        "i": fight, "enc": first.get("enc", ""), "hp0": first.get("hp"), "hp1": None,
        "rounds0": first.get("round"), "rounds1": None, "deck0": first.get("deck"),
        "won": False, "turns": [], "hp_in": 0, "hp_out": 0, "killed": [],
        # The demand side: what there was to kill, and what killing it cost.
        # `pool` is the enemies' HP when the fight opened; `enemy_lost` and
        # `enemy_healed` are read off the HP deltas themselves, because those are
        # the ground truth -- an enemy can lose HP with no hit at all (Living Fog's
        # bomb dies with the Fog) and a delta can be a sentinel when the game means
        # "infinite" (Waterfall Giant logged a billion).
        "pool": None, "enemy_lost": 0, "enemy_healed": 0, "enemy_sentinel": 0,
        # HP that left an enemy without being damage (it left, blew up or was set to 1).
        "enemy_uncounted": 0,
        # Damage to enemies that did not come from one of our attacks: poison and
        # other damage over time log with an empty attacker.
        "dmg_other": 0, "dmg_hit": 0, "junk": 0,
        "damageBySlot": [0] * slots if type(slots) is int and 2 <= slots <= 8 else None,
        "incomingBySlot": [{"blocked": 0, "taken": 0} for _ in range(slots)]
        if type(slots) is int and 2 <= slots <= 8 else None,
        "hpLostBySlot": [0] * slots if type(slots) is int and 2 <= slots <= 8 else None,
        # Where each player slot's HP last stood, and how many deaths were not
        # prevented: together they say whether the whole party fell (`lost`).
        "hpNowBySlot": {}, "deaths": 0,
        "playerHits": Counter(),
        "playerReceipts": Counter(),
        # What the killing blow carried past 0 HP. It is part of `taken`, because the
        # damage that killed you is the damage you took, not the 6 HP you had left.
        "overkill": 0,
        # The other direction, for a fun number only: what our hits carried past an enemy's
        # last HP (`ovk`), summed, and the most on one hit. Never part of any damage figure.
        "ovk_dealt": 0, "ovk_best": 0,
    }


def _player_seat(a):
    slot = a.get("targetSlot")
    return slot if type(slot) is int else None


_NOBODY = object()


def _dying_seat(unreceived, fight):
    """Whose unanswered hit a player's `die` is the end of, else _NOBODY."""
    hp = fight["hpNowBySlot"]
    down = [seat for seat, left in hp.items() if left == 0]
    if down:
        return next((seat for seat in unreceived if seat in down), _NOBODY)
    # A seat last seen with HP left is not the one dying.
    can = [seat for seat in unreceived if not (type(hp.get(seat)) in (int, float) and hp[seat] > 0)]
    over = next((seat for seat in can if unreceived[seat].get("ovk")), _NOBODY)
    if over is _NOBODY and len(can) == 1:
        return can[0]
    return over


def turns_of(events, seat=None):
    """How many of the player's turns a fight's events hold, by the game's turn number. The run file's
    turns_taken is the file writer's TurnNumber when the combat ended (CombatManager.cs), and a seat
    with extra turns counts further than the others, so pass the writer's `seat` (turn0's targetSlot)."""
    return len({n for e in events if e.get("k") == "turn0"
                and (seat is None or (e.get("a") or {}).get("targetSlot", seat) == seat)
                for n in [(e.get("a") or {}).get("turn")] if type(n) is int})


def entry_hp(events, seat=None):
    """The writer's HP in a fight's first snapshot, else None. Every player is in a snapshot, in the run
    file's player order; `slot`, where the mod knows it, is that player's index."""
    for e in events:
        if e.get("k") == "snap":
            players = [c for c in (e.get("a") or {}).get("creatures") or [] if c.get("you")]
            if len(players) > 1:
                if seat is None:
                    return None
                if any(c.get("slot") is not None for c in players):
                    players = [c for c in players if c.get("slot") == seat]
                else:
                    if seat >= len(players):
                        return -1  # the fight has no player in the writer's seat, so it is not the file's
                    players = players[seat:seat + 1] if seat >= 0 else []
            hp = players[0].get("hp") if players else None
            return hp if type(hp) is int else None
    return None


# Numbers the mod hands out to tell one object or action from another; two tellings of the same fight differ in them.
# `id`, `action` and `parent` all name an action, from one running count.
_COUNTERS = {"instance": "instance", "damageId": "damageId", "action": "action", "id": "action", "parent": "action"}


def alike(events):
    """A fight's events up to its end with those numbers renumbered in order of appearance, so which events
    name the same object still shows: fights that agree here give the same figures everywhere."""
    ends = next((i + 1 for i, e in enumerate(events) if e.get("k") == "fight1"), len(events))
    ranks = {}

    def plain(v):
        if isinstance(v, dict):
            out = {}
            for k, x in v.items():
                if k in ("q", "f"):
                    continue
                if k in _COUNTERS and type(x) is int:
                    seen = ranks.setdefault(_COUNTERS[k], {})
                    out[k] = seen.setdefault(x, len(seen))
                else:
                    out[k] = plain(x)
            return out
        return [plain(x) for x in v] if isinstance(v, list) else v
    return json.dumps([plain(e) for e in events[:ends]], sort_keys=True)


def unproven_fights(fights, pairs, timeline):
    """id() of the paired fights whose floor cannot be shown to be theirs: the log holds more fights of
    the encounter (finished ones, and an open last fight) than the run file has floors, and the turn
    count does not single one out (none, or more than the floors, have the file's turns_taken) and neither
    does the HP the player went in with (the file's HP on entering the floor). Fights that are alike() in
    everything are not doubted: whichever is taken, the figures are the same."""
    enc_of = lambda node: node.get("fight") or node.get("enc")
    nodes = [n for n in timeline
             if n.get("turns") or str(n.get("enc") or "").startswith("ENCOUNTER.")]
    out = set()
    for fight, node in pairs:
        enc, turns = enc_of(node), node.get("turns")
        # an open last fight is a candidate too: the run may have ended in it, replaying a finished one
        finished = [f for f in fights if f.get("enc") == enc and (f.get("closed") or f is fights[-1])]
        floors = [n for n in nodes if enc_of(n) == enc]
        if len(finished) <= len(floors):
            continue
        same = [f for f in finished if f.get("rounds") == turns]
        twins = [n for n in floors if n.get("turns") == turns]
        if len(same) > len(twins):
            hp = node.get("hpBefore")
            # a fight whose HP the log does not give cannot be ruled out
            if hp and fight.get("hp_start") == hp and all(f.get("hp_start") is not None for f in same):
                same = [f for f in same if f["hp_start"] == hp]
                twins = [n for n in twins if n.get("hpBefore") == hp]
        if len(same) > len(twins) and fight in same and len({f.get("alike") for f in same}) == 1 and fight.get("alike"):
            twins = same
        # a recorder error on any of them leaves its turn count unreliable
        if (any(f.get("recorderError") for f in finished)
                or not turns or not fight.get("closed") or fight.get("rounds") != turns
                or len(same) > len(twins)):
            out.add(id(fight))
    return out


def align_fights(fights, timeline):
    """Match encounters in order, favoring completed attempts when a floor was retried, then the
    attempt whose turn count is the run file's turns_taken, then the one that started at the file's HP."""
    combats = [n for n in timeline if n.get("turns") or str(n.get("enc") or "").startswith("ENCOUNTER.")]
    fight_ids = [f.get("enc") for f in fights]
    node_ids = [n.get("fight") or n.get("enc") for n in combats]

    # An extra matched floor outweighs any number of completed attempts. Matching
    # a readable, completed attempt breaks ties between alignments of equal length.
    n, m = len(fights), len(combats)
    weights = [(m + 1) * (m + 1 + bool(f.get("closed") and f.get("turns"))) for f in fights]

    def match_weight(i, j):
        # If repeated encounters leave a tie, keep the unfinished final fight
        # on the final combat floor instead of using an earlier abandoned attempt.
        turns = combats[j].get("turns")
        same_turns = bool(turns) and fights[i].get("rounds") == turns
        same_hp = same_turns and fights[i].get("hp_start") == combats[j].get("hpBefore") is not None
        # each tier outweighs every floor's worth of the tiers under it
        return (3 * m + 3) * (weights[i] + same_turns) + 2 * same_hp + (
            i == n - 1 and j == m - 1 and not fights[i].get("closed"))

    table = [[0] * (m + 1) for _ in range(n + 1)]
    for i in range(n - 1, -1, -1):
        for j in range(m - 1, -1, -1):
            best = max(table[i + 1][j], table[i][j + 1])
            if fight_ids[i] and fight_ids[i] == node_ids[j]:
                best = max(best, table[i + 1][j + 1] + match_weight(i, j))
            table[i][j] = best

    pairs, i, j = [], 0, 0
    while i < n and j < m:
        if (fight_ids[i] and fight_ids[i] == node_ids[j]
                and table[i][j] == table[i + 1][j + 1] + match_weight(i, j)):
            pairs.append((fights[i], combats[j]))
            i += 1
            j += 1
        elif table[i + 1][j] >= table[i][j + 1]:
            i += 1
        else:
            j += 1
    return pairs


def _attempt(a):
    """The attempt number a fight0 carries: 1 when the field is absent or not a count."""
    n = (a or {}).get("attempt")
    return n if type(n) is int and n >= 1 else 1


def _mark(info, turn=None, hp=None, closed_by=None, unsure=False, unfinished=False):
    return {"attempt": info["attempt"], "turn": turn if type(turn) is int else None,
            "hp": hp if type(hp) is int else None, "closed_by": closed_by, "unsure": unsure,
            "unfinished": unfinished}


def own_events(events):
    """Decide once which events belong where they sit. Returns (kept, problems) for events
    sorted by `q`. An event with an explicit fight tag (`f`, an int) that differs from the tag
    of the fight0 it sits in is foreign: a late event of another attempt. It is left out of
    `kept` and reported. An event with no tag is owned by the fight it sits in. `restart`
    markers are exempt: they name their own target and are matched by it wherever they sit.
    Every public consumer (attempt classification, the public log) reads this result."""
    kept, problems, tag = [], [], None
    for e in events:
        if e.get("k") == "fight0":
            tag = e.get("f") if type(e.get("f")) is int else None
        else:
            t = e.get("f")
            if e.get("k") != "restart" and tag is not None and type(t) is int and t != tag:
                problems.append(f"event {e.get('q')} is tagged fight {t} but sits in fight {tag}; dropped from the public log")
                continue
        kept.append(e)
    return kept, problems


def attempt_marks(events, owned=False):
    """Which fights the player abandoned, read off the events (sorted by `q`) alone.

    Returns ({fight ordinal: {"attempt", "turn", "hp", "closed_by", "unsure"}}, [problems]).
    The ordinal counts the `fight0` events in log order, so it lines up with derive()'s fights
    list and with the attempts party_fights() yields. Two kinds of evidence, both from the mod:

    * a `restart` event names the attempt it closed by its fight id (`f`) and attempt number.
      It is matched to the fight0 with that identity, wherever it sits in the log, so a late
      marker marks the fight it names and never the fight that happens to be open. `closed_by`
      is the id() of that event: derive() closes the open fight only at its own marker.
    * a fight0 with `attempt` n > 1 is a replay of the fight0 right before it, finished or not
      (the mod only counts up on a replay). When that earlier fight0 is not the same encounter
      at attempt n - 1 the log contradicts itself: the earlier fight is withheld (`unsure`),
      like a marker that names no fight in the log (it withholds the latest fight0), because
      guessing could publish an abandoned attempt or hide a final one.

    A last attempt that is merely unclosed, or that ended in the player's death, is never
    marked on its own. Odd logs never raise: a duplicate `restart`, or one with no fight0
    before it, is ignored and reported; a `restart` with no retry leaves its fight abandoned
    and promotes nothing; attempt numbers out of order are read as they come.
    """
    marks, problems = {}, []
    if not owned:
        events, problems = own_events(events)
    fights = []          # per ordinal: the fight id, encounter and attempt its fight0 carries
    finished = set()     # ordinals that logged a `fight1`
    for e in events:
        kind = e.get("k")
        a = e.get("a") if isinstance(e.get("a"), dict) else {}
        if kind == "fight1" and fights:
            finished.add(len(fights) - 1)
        if kind == "fight0":
            info = {"f": e.get("f"), "enc": a.get("enc", ""), "attempt": _attempt(a)}
            n, prev = info["attempt"], len(fights) - 1
            if n > 1:
                if prev >= 0 and fights[prev]["enc"] == info["enc"] and fights[prev]["attempt"] == n - 1:
                    marks.setdefault(prev, _mark(fights[prev]))
                else:
                    problems.append(f"fight at event {e.get('q')} is attempt {n} but the fight before it is not attempt {n - 1} of the same encounter")
                    if prev >= 0:
                        marks.setdefault(prev, _mark(fights[prev], unsure=True))
            fights.append(info)
        elif kind == "restart":
            n, target = a.get("attempt"), None
            for o in range(len(fights) - 1, -1, -1):
                if fights[o]["f"] == e.get("f") and fights[o]["attempt"] == n:
                    target = o
                    break
            if target is None:
                if not fights:
                    problems.append(f"restart at event {e.get('q')} has no open fight to abandon")
                    continue
                problems.append(f"restart at event {e.get('q')} names no fight in the log")
                marks.setdefault(len(fights) - 1, _mark(fights[-1], unsure=True))
                continue
            if marks.get(target, {}).get("closed_by") is not None:
                problems.append(f"restart at event {e.get('q')} has no open fight to abandon")
                continue
            marks[target] = _mark(fights[target], a.get("turn"), a.get("hp"), id(e))
    # A fight that was quit partway and started again by a mod that left no trace (it has a
    # successor, no `fight1`, and nothing above marked it) is abandoned too. It is classified
    # here, on the whole log, and never cut out of it: a cut attempt can carry the only signal
    # (a late marker, an attempt number) that marks an earlier one.
    for ordinal in range(len(fights) - 1):
        if ordinal not in marks and ordinal not in finished:
            marks[ordinal] = _mark(fights[ordinal], unfinished=True)
    return marks, problems


def eligible_fights(fights):
    """The fights that may reach anything public: every one except an abandoned attempt.
    Abandoned attempts stay in derive()'s output for private study. Anything that adds up
    turns, plays or draws takes them through a fight from here, not from a loose list."""
    return [f for f in fights if not f.get("abandoned")]


def public_events(events, problems=None):
    """The log's events as anything public may read them, for a reader that works on raw events
    instead of derive()'s fights: no abandoned attempt (marked, or quit unfinished and replayed:
    attempt_marks() classifies them all on the whole ordered log, once, and derive() reads the
    same marks), no `restart` events, and the fight index of every later event lowered by the
    attempts dropped before it, so the run reads as it would have without the retry.

    Ownership comes first (own_events): an event tagged with another fight's id is dropped
    and, when `problems` is a list, reported there, and it takes no part in classification.
    Events with no tag are owned by the fight they sit in."""
    events = sorted((e for e in events if isinstance(e, dict)), key=lambda e: e.get("q", 0))
    events, found = own_events(events)  # ownership is decided here, once, before anything else
    more = attempt_marks(events, owned=True)
    marks = more[0]
    found += more[1]
    if problems is not None:
        problems += found  # the classification pass sees the restarts the projection removes
    out, current, count, shift = [], None, 0, 0
    for e in events:
        if e.get("k") == "restart":
            continue
        if e.get("k") == "fight0":
            if current is not None and current in marks and not marks[current]["unfinished"]:
                shift += 1  # an unmarked legacy retry keeps the raw index Gamma gave its successors
            current = count
            count += 1
        if current is not None and current in marks:
            continue
        if shift and type(e.get("f")) is int:
            e = {**e, "f": e["f"] - shift}
        if e.get("k") == "fight0" and isinstance(e.get("a"), dict) and "attempt" in e["a"]:
            # the attempt counter says the fight was replayed
            e = {**e, "a": {k: v for k, v in e["a"].items() if k != "attempt"}}
        out.append(e)
    return out


def public_log(log):
    """The log object as every public number may derive it: the run's events with every
    abandoned attempt (marked, or quit unfinished and replayed) removed from fight0 to its
    end/restart marker, by public_events(). Public readers call derive() on this, never on the
    raw log and filter after: derive() carries state from one fight to the next (pets, debuffs,
    snapshots), so an attempt left in the input can change a later fight's numbers. Private study
    derives the raw log. For a log with no restart events it keeps what Gamma's old ingest
    cleaner kept."""
    if not isinstance(log, dict):
        return log
    problems = []
    out = {**log, "log": public_events(log.get("log") or [], problems)}
    if problems:
        out["projection_problems"] = problems  # derive() reports them with the restart problems
    return out


def derive(log, moves, build=None, junk=None, seat=None):
    """{"fights": [...], "restart_problems": [...]} for one run's log object.

    A fight the player quit and replayed is kept, marked `abandoned` and closed by its
    `restart` event; every fight carries `attempt` (default 1) and `abandoned` (default
    False). Public readers take `eligible_fights()` of the result.

    `moves` maps (encounter, move id) to (hits, cycle): the hits it will land as
    [(damage per hit, hits)], and what the monster that owns the move averages a turn
    across its whole move list. The plain move id is the fallback, for a summoned
    monster the encounter does not list. The demand side -- what the enemies were
    about to do, and what the encounter could do given enough turns. It is game data,
    passed in by the caller, and required: a caller with no table passes `{}` on purpose
    (intent then stays zero rather than being guessed), never by leaving it out.
    """
    writer = seat  # `seat` is reused below for whoever a hit or death is about
    seen = {}  # (encounter, turns, HP in): the first fight with them, and its events
    if moves is None:
        raise TypeError("derive() needs the enemy move table: pass {} to read a log without one")
    if junk is not None:   # the caller (the ingest Lambda) already resolved the run's own build's junk
        junk, data_outcome = frozenset(junk), "given"
    else:
        junk, data_outcome = junk_for(build or log.get("build"))
    events = log.get("log") or []
    events = sorted((e for e in events if isinstance(e, dict)), key=lambda e: e.get("q", 0))
    marks, restart_problems = attempt_marks(events)
    restart_problems += [p for p in (log.get("projection_problems") or []) if isinstance(p, str)]
    starts = [i for i, e in enumerate(events) if e.get("k") == "fight0"]
    fights = []
    fight = None
    cause, is_ally, undone = {}, None, set()  # the open fight's, from fight_hp.read
    turn = None
    seen_openers = set()
    # The last enemy hit on each player that no `recv` has followed yet, by seat (None in a
    # log with no seats), oldest first. Every hit has a `recv` behind it except the one that
    # kills: that logs `hit`, `hp` to 0, `die`, and the `die` names no seat.
    unreceived = {}
    # Who is Vulnerable right now. It decides which hits were boosted, which is the
    # number the formula's Vulnerable term is standing in for: how much of the damage
    # actually landed at +50%. Counting turns where it happened to be up at turn start
    # missed every debuff applied during a turn -- exactly the turns it pays on.
    vuln = {}
    # What a Waterfall Giant has built so far, by creature.
    eruption = {}
    # The turns each GROWS move landed on, by (creature, move).
    fired = {}
    # This turn's enemies and what they're aiming, kept apart from `intent` because
    # the opening state is too early to be the final word: Brimstone, Tainted and
    # Enrage all land on your turn, before the enemies swing.
    aiming = []
    tainted = 0
    vulnerable = 1
    # The hand, followed card by card. It has to survive the turn boundary: a
    # retained card (SNAKEBITE among them) is never re-drawn, so the opening hand
    # of a turn is the arrivals of this turn plus whatever the last one left.
    hand_now = []

    def close_turn():
        nonlocal turn
        if turn is not None and fight is not None:
            fight["turns"].append(turn)
        turn = None
        aiming.clear()

    def aim():
        turn["intent"] = sum(int((dmg + enemy["strength"] + tainted) * vulnerable) * count
                             for enemy in aiming for dmg, count in enemy["hits"])

    def open_turn(number, reason):
        nonlocal turn, seen_openers
        close_turn()
        turn = _new_turn(number, reason)
        seen_openers = {reason}

    for e in events:
        kind = e.get("k") or ""
        a = e.get("a") or {}
        ts_turn = e.get("t") or 0

        if kind == "fight0":
            close_turn()
            fight = _new_fight(e.get("f", 0), a)
            n = len(fights)
            own = events[starts[n]:starts[n + 1] if n + 1 < len(starts) else len(events)]
            reading = fight_hp.read(own)
            cause, is_ally, undone, _ = reading
            if fight["damageBySlot"] is not None:
                # What no seat is named for, where the log shows whose it was; seated hits are added below.
                fight["damageBySlot"], _ = fight_hp.owners(own, reading, len(fight["damageBySlot"]),
                                                           build=build or log.get("build"))
            fight["attempt"] = _attempt(a)
            fight["rounds"] = turns_of(own, writer)
            fight["hp_start"] = entry_hp(own, writer)
            key = (fight["enc"], fight["rounds"], fight["hp_start"])
            if key in seen:
                # hashed only for fights that nothing else tells apart
                twin, its_events = seen[key]
                twin["alike"], fight["alike"] = twin.get("alike") or alike(its_events), alike(own)
            seen.setdefault(key, (fight, own))
            fight["abandoned"] = False
            fights.append(fight)
            unreceived.clear()  # a hit left unanswered by another attempt is not this fight's killing blow
            hand_now.clear()
            eruption.clear()
            fired.clear()
            continue
        if kind == "restart":
            # The player quit this attempt and replayed it: it stays, but nothing that
            # follows belongs to it (fight is None until the next fight0, which clears any pending
            # hit). Only the marker that names this fight closes it.
            mark = marks.get(len(fights) - 1)
            if fight is not None and not fight["abandoned"] and mark is not None and mark["closed_by"] == id(e):
                fight["abandoned"] = True
                fight["left_turn"], fight["left_hp"] = mark["turn"], mark["hp"]
                close_turn()
                fight = None
            continue
        if fight is None:
            continue
        if kind in ("win", "fight1"):
            if kind == "win":
                fight["won"] = True
                # Not the end state: a victory can be followed by healing before the
                # fight is really closed, and `hp1` must be what the fight ended on.
                continue
            fight["hp1"] = a.get("hp", fight["hp1"])
            fight["rounds1"] = a.get("round", fight["rounds1"])
            # The fight is over. What follows -- post-combat healing, rewards -- is
            # not part of it, and counting it made healed HP look like damage the
            # fight never cost.
            close_turn()
            fight["closed"] = True
            continue
        if fight.get("closed"):
            continue

        # Player HP lost on a turn that was then taken back (fight_hp.py): its HP doesn't count.
        took_back = bool(undone) and fight_hp.ref(e) in undone

        if kind == "hp" and a.get("c") == PLAYER and type(a.get("targetSlot")) is int:
            fight["hpNowBySlot"][a["targetSlot"]] = a.get("hp")
        elif kind == "die" and a.get("c") == PLAYER and a.get("stop") is False:
            fight["deaths"] += 1

        incoming = fight["incomingBySlot"]
        if incoming is not None and kind in ("hit", "recv", "hp"):
            target = a.get("c" if kind == "hp" else "t")
            slot = a.get("targetSlot")
            if target == PLAYER or slot is not None:
                if type(slot) is not int or not 0 <= slot < len(incoming):
                    fight["incomingBySlot"] = None
                elif kind == "hp":
                    delta = a.get("d")
                    if type(delta) is int:
                        fight["hpLostBySlot"][slot] += 0 if took_back else max(0, -delta)
                    else:
                        fight["incomingBySlot"] = None
                else:
                    # The same damage result can also appear as recv. Count hit
                    # once, including lethal hits that have no recv event.
                    blocked, taken = a.get("blk"), a.get("unb")
                    if all(type(value) is int and 0 <= value < HP_SENTINEL for value in (blocked, taken)):
                        result = (slot, blocked, taken)
                        if kind == "hit":
                            fight["playerHits"][result] += 1
                            incoming[slot]["blocked"] += blocked
                            incoming[slot]["taken"] += 0 if took_back else taken
                        else:
                            fight["playerReceipts"][result] += 1
                    else:
                        fight["incomingBySlot"] = None

        # A hit on something other than the player that is no damage to a living enemy.
        uncounted = kind == "hit" and a.get("t") != PLAYER and cause.get(fight_hp.ref(e), "hit") not in COUNTED

        if kind == "hit" and a.get("enemy") is True and fight["damageBySlot"] is not None and not uncounted:
            slot, damage = a.get("sourceSlot", a.get("petOwnerSlot")), a.get("unb")
            if (type(slot) is int and 0 <= slot < len(fight["damageBySlot"])
                    and type(damage) is int and 0 <= damage < HP_SENTINEL):
                fight["damageBySlot"][slot] += damage

        # Snapshots are state, not turn-scoped events: one arrives before any turn
        # exists (the fight's opening state). They hang off the fight, and off the
        # open turn when there is one.
        if kind == "snap":
            fight.setdefault("snaps", []).append(a)
            enemies = [c for c in a.get("creatures") or []
                       if not c.get("you") and not is_ally(c.get("combatId", c.get("c")), c.get("c"))]
            if fight["pool"] is None:
                # The opening state of the fight: what stood in front of us.
                fight["pool"] = sum((c.get("max") or 0) for c in enemies
                                    if (c.get("max") or 0) < HP_SENTINEL)
            if turn is not None:
                why = a.get("why") or ""
                if why == "side1":
                    turn["snap1"] = a
                    turn["hand_at_end"] = list(hand_now)
                else:
                    turn["snap0"] = a
                    turn["hand_at_open"] = list(hand_now)
                    # The demand: what the enemies alive at this boundary are about
                    # to do. This is the half of the comparison that does not depend
                    # on our play -- the encounter decides it, and killing an enemy
                    # before it acts is how the demand gets cancelled.
                    #
                    # Strength counts here: a Knowledge Demon that buffs to +4 hits
                    # harder than its move list says, and reading the base numbers
                    # alone made 175 damage of hits look like 121 of intent. So does
                    # Vulnerable on you, which is the enemy's doing: a 16 lands as 24.
                    # Weak on them does not: that is your deck stopping the damage.
                    you = next((c for c in a.get("creatures") or [] if c.get("you")), {})
                    vulnerable = 1.5 if any(name.endswith("VULNERABLE_POWER")
                                            for name in you.get("pow") or {}) else 1
                    tainted = (you.get("pow") or {}).get(TAINTED, 0) or 0
                    aiming.clear()
                    for c in enemies:
                        # An ally aims nothing at you. A body at the sentinel HP does: it is
                        # dead to your hits and its explosion is still coming.
                        if not c.get("hp"):
                            continue
                        turn["alive"] += 1
                        # Keyed by encounter because a move id is not unique: 21
                        # of them mean different damage on different monsters. Two
                        # in one encounter are told apart by their max HP.
                        move = c.get("move") or ""
                        hits, cycle = (moves.get((fight["enc"], move, c.get("max")))
                                       or moves.get((fight["enc"], move)) or moves.get(move, ((), 0)))
                        # Waterfall Giant builds this every turn and deals it the turn
                        # after it dies. No move list has a number for that, and by
                        # then the power is gone, so it's what the last turn showed.
                        built = (c.get("pow") or {}).get(ERUPTION)
                        if built:
                            eruption[c.get("c")] = built
                        elif move == EXPLODE and c.get("c") in eruption:
                            hits = ((eruption[c.get("c")], 1),)
                        more, extra = GROWS.get(move, (0, 0))
                        landed = len(fired.get((c.get("c"), move), ()))
                        aiming.append({"c": c.get("c"), "move": move,
                                       "strength": (c.get("pow") or {}).get(STRENGTH, 0) or 0,
                                       "hits": [(dmg + more * landed, count + extra * landed)
                                                for dmg, count in hits]})
                        # And what this monster would average a turn if the fight ran
                        # long enough for its whole move list to come round. The
                        # recorded moves stop when the fight does: kill it on turn 3
                        # and turns 4 to 6 never happen.
                        turn["expected"] += cycle
                    aim()
                    # The debuffs standing on the enemies at the turn's start. Called
                    # out because it is the number the formula guesses at and telemetry
                    # is supposed to replace.
                    live = set()
                    # Rebuilt from the snapshot, not added to: an enemy that died or
                    # whose debuff ran out is absent from it, and stale entries would
                    # credit hits that were never boosted.
                    vuln.clear()
                    for c in enemies:
                        if not c.get("hp") or (c.get("max") or 0) >= HP_SENTINEL:
                            continue
                        for name, amount in (c.get("pow") or {}).items():
                            if name.endswith("VULNERABLE_POWER") or name == "POWER.VULNERABLE":
                                turn["vuln"] += 1
                                live.add("vuln")
                                vuln[c.get("c")] = amount
                            elif name.endswith("WEAK_POWER") or name == "POWER.WEAK":
                                turn["weak"] += 1
                                live.add("weak")
            continue

        if kind in OPENERS:
            side = a.get("side")
            if kind == "side0" and side not in (None, "Player"):
                # Not the player's turn beginning, but it is what says the enemies
                # got to act: a fight you win on your own turn never reaches here,
                # one won during theirs does (Waterfall Giant explodes as it dies).
                if turn is not None:
                    turn["enemy_side"] = True
                continue
            number = a.get("turn") or ts_turn
            if kind not in seen_openers:
                if turn is None:
                    turn = _new_turn(number, kind)
                    seen_openers = {kind}
                else:
                    seen_openers.add(kind)
            else:
                open_turn(number, kind)
            if kind == "erese" and turn is not None:
                turn["e0"] = a.get("energy")
            if kind == "turn0" and turn is not None:
                turn["e0"] = a.get("energy")
            continue

        if kind == "side1" and a.get("side") == "Player":
            # The player's turn is over but the round is not: the enemies act next
            # and their damage belongs to this turn, so nothing closes here.
            if turn is not None:
                turn["e1"] = a.get("energy")
            continue

        if turn is None:
            if kind in TURN_SCOPED:
                turn = _new_turn(ts_turn, f"lazy:{kind}")
                seen_openers = set()
            else:
                continue
        turn["events"] += 1
        if kind in FLOW_KINDS:
            turn["flow"].append(e)

        if kind == "hit" and turn["enemy_side"]:
            for enemy in aiming:
                if enemy["c"] == a.get("by") and enemy["move"] in GROWS:
                    fired.setdefault((enemy["c"], enemy["move"]), set()).add(turn["n"])

        if uncounted:
            # An ally soaking a blow (or the deck sacrificing Osty), or a hit on a dead body:
            # neither side's damage.
            pass
        elif kind == "hit" and a.get("by") == PLAYER and (a.get("t") or "") != PLAYER:
            turn["dmg"] += a.get("total") or 0
            # `unb` is the HP the hit really took, overkill already left out: it equals
            # the HP delta beside it on every hit of both logged runs.
            fight["dmg_hit"] += a.get("unb") or 0
            over_dealt = a.get("ovk") or 0
            fight["ovk_dealt"] += over_dealt
            fight["ovk_best"] = max(fight["ovk_best"], over_dealt)
            target = a.get("t") or ""
            if target and target not in turn["targets"]:
                turn["targets"].append(target)
            # Was the thing it landed on Vulnerable at that moment, whatever the turn
            # looked like when it started?
            if target and vuln.get(target):
                turn["vuln_dmg"] += a.get("total") or 0
        elif kind == "hit" and (a.get("t") or "") not in ("", PLAYER):
            # Damage that reached an enemy without one of our attacks behind it:
            # poison and other damage over time log with no attacker. It is damage
            # the deck caused, so it counts -- but it is not a card being played,
            # and calling it one is how a poison deck reads as a Withering deck.
            amount = a.get("unb") or 0
            turn["dmg_other"] += amount
            fight["dmg_other"] += amount
        elif kind == "hit" and a.get("t") == PLAYER and a.get("by") != PLAYER:
            seat = _player_seat(a)
            unreceived.pop(seat, None)  # to the back of the line
            unreceived[seat] = {**a, "unb": 0, "ovk": 0} if took_back else a
        elif kind == "die" and a.get("c") == PLAYER and (seat := _dying_seat(unreceived, fight)) is not _NOBODY:
            # The killing blow, counted from its `hit`: `unb` is what took the HP that
            # was left, `ovk` what was left over after that.
            blow = unreceived.pop(seat)
            over = blow.get("ovk") or 0
            turn["taken"] += (blow.get("unb") or 0) + over
            turn["blocked"] += blow.get("blk") or 0
            fight["overkill"] += over
        elif kind == "recv" and a.get("t") == PLAYER:
            if _player_seat(a) is None:
                unreceived.clear()  # no seat says whose it answers
            else:
                unreceived.pop(_player_seat(a), None)
            # Damage that comes at us attributed to ourselves is a curse or a status
            # doing its work, not the enemy: Knowledge Demon's curse deals 6 a turn.
            # Counting it as enemy demand made 133 points of hits look like 175, and
            # counting the matching hit as ours inflated the damage we dealt.
            self_inflicted = a.get("by") == PLAYER
            lost = 0 if took_back else a.get("unb") or 0
            if self_inflicted:
                turn["self_taken"] += lost
                turn["self_blocked"] += a.get("blk") or 0
            else:
                turn["taken"] += lost
                turn["blocked"] += a.get("blk") or 0
        elif kind == "hp":
            delta = a.get("d") or 0
            if a.get("c") == PLAYER:
                if delta < 0:
                    fight["hp_in"] += 0 if took_back else -delta
                else:
                    fight["hp_out"] += delta
            elif is_ally(a.get("targetId", a.get("c")), a.get("c")):
                pass  # an ally's HP is not the player's and not an enemy's
            elif abs(delta) >= HP_SENTINEL:
                # The game saying "infinite", not damage. Waterfall Giant logs a
                # billion; averaging that in would bury every real number.
                fight["enemy_sentinel"] += 1
            elif delta < 0 and (why := cause.get(fight_hp.ref(e))) not in COUNTED:
                if why not in ("dead", "undone"):
                    fight["enemy_uncounted"] += -delta
            elif delta < 0:
                # Includes the blow that killed it: the killing blow is the most
                # important delta of the fight, and an earlier version skipped it
                # by catching "hp is now 0" first, which made every fight look
                # like it removed ~10% less HP than the enemies had.
                fight["enemy_lost"] += -delta
                turn["enemy_lost"] += -delta
                if a.get("hp") == 0:
                    fight["killed"].append(a.get("c"))
            else:
                fight["enemy_healed"] += delta
        elif kind == "blk" and a.get("c") == PLAYER:
            turn["bgn"] += a.get("n") or 0
        elif kind == "eps":
            turn["spent"] += a.get("n") or 0
        elif kind == "enter":
            # A card joining the fight, into any pile. Only the statuses and curses are
            # counted: a card the enemy slipped into the deck is a draw you did not get,
            # and counting it separately keeps "the deck was weak" apart from "the deck
            # was full of junk this fight".
            if (a.get("card") or "") in junk:
                turn["junk"] += 1
                fight["junk"] += 1
        elif kind == "draw1":
            (turn["hand"] if a.get("hand") else turn["drawn"]).append(a.get("card"))
        elif kind == "pile":
            # The authoritative record of where a card is. `draw1` only fires for
            # cards that were drawn; a card can leave the draw pile straight into
            # play (Cascade, Mayhem) and never be "drawn" at all.
            to = a.get("to") or ""
            if to:
                fight["has_pile_to"] = True
            if (a.get("from") or "") == "Draw":
                turn["from_draw"].append(a.get("card"))
            if to == "Hand":
                turn["hand_by_pile"].append(a.get("card"))
                hand_now.append(a.get("card"))
            elif (a.get("from") or "") == "Hand":
                turn["hand_left"].append(a.get("card"))
                if a.get("card") in hand_now:
                    hand_now.remove(a.get("card"))
        elif kind == "play1":
            turn["played"].append(a.get("card"))
        elif kind == "disc":
            turn["discarded"].append(a.get("card"))
        elif kind == "exh":
            turn["exhausted"].append(a.get("card"))
        elif kind == "gen":
            turn["generated"].append(a.get("card"))
        elif kind == "pow":
            power = a.get("p") or ""
            # What lifts the enemies' hits before they swing counts as aimed. What your
            # deck takes off them does not, like Weak: that's damage it stopped. A cut
            # given back comes after they've swung, so it never shows as a rise here.
            if not turn["enemy_side"]:
                if power == STRENGTH and (a.get("d") or 0) > 0:
                    for enemy in aiming:
                        if enemy["c"] == a.get("c"):
                            enemy["strength"] += a.get("d")
                    aim()
                elif power == TAINTED and a.get("c") == PLAYER:
                    tainted = a.get("n") or 0
                    aim()
            if a.get("c") == PLAYER:
                turn["powers"][power] = a.get("n")
            else:
                # Debuffs on the enemy are half of what the damage line guesses at:
                # Vulnerable on a target lifts every hit against it. This was missing,
                # and it made a deck that applied Vulnerable 66 times look like it
                # never did.
                turn["enemy_powers"].append({"c": a.get("c"), "p": power, "n": a.get("n")})
                if power.endswith("VULNERABLE_POWER") or power == "POWER.VULNERABLE":
                    if a.get("n"):
                        vuln[a.get("c")] = a.get("n")
                    else:
                        vuln.pop(a.get("c"), None)
        elif kind == "orb":
            turn["orbs"] += 1
        elif kind == "evoke":
            turn["evokes"] += 1
        elif kind == "star":
            turn["stars"] += a.get("n") or 0
        elif kind == "atk" and a.get("by") == PLAYER:
            if a.get("done"):
                turn["hits"] += a.get("hits") or 0
            else:
                turn["attacks"] += 1
        elif kind == "potion":
            turn["potions"].append({"p": a.get("p"), "t": a.get("t")})
        elif kind == "extra":
            fight["extra_turns"] = fight.get("extra_turns", 0) + 1

    close_turn()

    # An abandoned attempt a lost `restart` never closed is found by the pre-pass.
    for ordinal, mark in marks.items():
        f = fights[ordinal]
        if not f["abandoned"]:
            f["abandoned"] = True
            f["left_turn"], f["left_hp"] = mark["turn"], mark["hp"]
        if mark["unsure"]:
            f["withheld"] = True  # the log cannot say whether this one counts: kept out of public readers
    live = eligible_fights(fights)

    for f in fights:
        incoming = f["incomingBySlot"]
        hits = f.pop("playerHits")
        receipts = f.pop("playerReceipts")
        hp_lost = f.pop("hpLostBySlot")
        hp_now, deaths = f.pop("hpNowBySlot"), f.pop("deaths")
        # The party was wiped out: the log runs to the last player's death, so it is
        # complete. Every slot's last HP must be 0 (a revive or a prevented death leaves
        # it above 0), a death must have gone through, and it must be the log's last
        # fight: a run ends on a wipe, so an earlier one is a retried or resumed attempt.
        # A fight that merely stops (quit, crash, abandoned) is not `lost`.
        slots = len(f["damageBySlot"]) if f["damageBySlot"] is not None else 0
        f["lost"] = bool(
            not f["abandoned"] and not f.get("closed") and slots and deaths >= 1 and f is live[-1]
            and all(hp_now.get(i) == 0 for i in range(slots))
        )
        if incoming is not None and (
            not (f.get("closed") or f["lost"]) or not receipts <= hits or [row["taken"] for row in incoming] != hp_lost
        ):
            f["incomingBySlot"] = None
        f.setdefault("extra_turns", 0)
        for t in f["turns"]:
            # Energy a turn did not start with but did have: cards and relics.
            t["gained"] = None if t["e0"] is None or t["e1"] is None else t["e1"] + t["spent"] - t["e0"]
            # What the turn could actually spend: what it spent, plus what it left.
            # Comparing the deck's energy projection against turn *start* energy
            # under-counts every turn that gained any, which is most of them.
            t["available"] = None if t["e1"] is None else t["e1"] + t["spent"]
            # The projection is per target; a turn that hit three enemies dealt
            # three times its per-target damage, so the total is not comparable.
            t["dmg_each"] = t["dmg"] / len(t["targets"]) if t["targets"] else 0.0
        f["taken"] = sum(t["taken"] for t in f["turns"])
        f["blocked"] = sum(t["blocked"] for t in f["turns"])
        f["self_taken"] = sum(t["self_taken"] for t in f["turns"])
        f["self_blocked"] = sum(t["self_blocked"] for t in f["turns"])
        f["dmg"] = sum(t["dmg"] for t in f["turns"])
        f["bgn"] = sum(t["bgn"] for t in f["turns"])
        f["spent"] = sum(t["spent"] for t in f["turns"])
        f["turns_n"] = len(f["turns"])
        # The share of damage that landed at +50%: what the formula's Vulnerable
        # term should equal, and a fairer number than "was it up at turn start".
        dealt = sum(t["dmg"] for t in f["turns"])
        f["vuln_share"] = (sum(t["vuln_dmg"] for t in f["turns"]) / dealt) if dealt else 0.0
        # What the enemies cost, read from their HP deltas rather than from our hit
        # events. `spawned` is what the pool cannot explain: an enemy that appeared
        # mid-fight (Axebots respawn, Ovicopter hatches eggs) or healed itself.
        f["enemy_net"] = f["enemy_lost"] - f["enemy_healed"]
        f["dealt_removed"] = f["dmg_hit"] + f["dmg_other"]
        # Everything else that took HP off an enemy: HP gone with no hit behind it at
        # all. Poison and Burn still log a hit with an empty attacker; this is the
        # bucket for what does not (Doom, say, and anything fight_hp.py calls unknown).
        # It is off the gross figure, because a healing
        # boss's healing would hide it in the net one. It is not "damage the deck
        # dealt" and must not be counted as such, which is why it is named rather
        # than folded in.
        f["enemy_unexplained"] = max(0, f["enemy_lost"] - f["dealt_removed"])
        # Off the gross figure: a boss that revives (Test Subject heals 500) has more to
        # chew through than stood there, however much of it was healing.
        f["spawned"] = max(0, f["enemy_lost"] - (f["pool"] or 0))
        # HP paid that no incoming hit explains: the deck's own costs (Bloodletting,
        # Offering, potions). A fact about the deck, not a hole in the log.
        f["self_dmg"] = max(0, f["hp_in"] - (f["taken"] - f["overkill"]))
        # The demand side, from what the enemies were about to do each turn, and the
        # cost of not killing them: an enemy-turn is one enemy standing when a turn
        # began. A turn's damage is a distribution, not an average -- a fight that
        # goes 63, 2, 2, 2 and one that goes 17, 17, 17, 18 average the same and mean
        # completely different things -- so the spread is kept.
        f["intent_total"] = sum(t["intent"] for t in f["turns"])
        # What the encounter averages a turn, over the turns it actually took: the
        # smooth version of the intent, for fights that ended before the move list
        # came round, and for comparing one floor against another.
        f["expected_total"] = sum(t["expected"] for t in f["turns"])
        f["attacker_turns"] = sum(t["alive"] for t in f["turns"])
        f["lost_per_turn"] = [t["enemy_lost"] for t in f["turns"]]
        if f["lost_per_turn"]:
            ordered = sorted(f["lost_per_turn"])
            f["lost_median"] = ordered[len(ordered) // 2]
            f["lost_peak"] = ordered[-1]
            f["idle_turns"] = sum(1 for v in f["lost_per_turn"] if v == 0)

    return {"v": log.get("v"), "truncated": bool(log.get("truncated")), "fights": fights,
            "restart_problems": restart_problems, "data_outcome": data_outcome}


def check(derived):
    """Every way the derived numbers can contradict the log, as text.

    These are the checks the first version had no equivalent of: it was wrong and
    looked fine. A failure here names the fight and what disagreed.
    """
    problems = list(derived.get("restart_problems") or [])
    # Abandoned attempts are cut off by design; their numbers need not balance.
    for f in eligible_fights(derived.get("fights") or []):
        tag = f"fight {f['i']} {f['enc']}"
        if f["hp0"] is not None and f["hp1"] is not None:
            lost = f["hp_in"] - f["hp_out"]
            if lost != f["hp0"] - f["hp1"]:
                problems.append(
                    f"{tag}: HP moved {lost} ({f['hp_in']} in, {f['hp_out']} out) but reads "
                    f"{f['hp0']}->{f['hp1']}; {f['hp0'] - f['hp1']}")
        # Damage taken is incoming damage only. More HP lost than the hits explain is
        # the deck paying its own costs -- Ironclad spending HP for tempo -- and that
        # is a fact about the deck, recorded as `self_dmg`, not a contradiction. Fewer
        # HP lost than the hits say is a hole: something dealt damage that never
        # happened.
        if f["taken"] - f.get("overkill", 0) > f["hp_in"]:
            problems.append(
                f"{tag}: {f['taken'] - f.get('overkill', 0)} counted as damage taken but only "
                f"{f['hp_in']} HP lost")
        # What there was to kill against what was killed. More than the pool means
        # enemies appeared or healed, which the fight records as `spawned`. Less, in a
        # fight that was won, means damage the log missed.
        pool = f.get("pool")
        if f.get("won") and pool and f["enemy_net"] + f["enemy_uncounted"] < pool:
            problems.append(
                f"{tag}: {f['enemy_net']} enemy HP removed against a pool of {pool}")
        for i, t in enumerate(f["turns"]):
            if t["gained"] is not None and t["gained"] < 0:
                problems.append(
                    f"{tag} turn {i + 1} (n{t['n']}): spent {t['spent']} with only "
                    f"{t['e0']} start and {t['e1']} end energy")
            # The snapshot is the state at the boundary; the events are the deltas.
            # They have to agree, or one of the two is lying.
            end = t.get("snap1") or {}
            you = (end.get("you") or [{}])[0]
            if t["e1"] is not None and you.get("en") is not None and t["e1"] != you["en"]:
                problems.append(
                    f"{tag} turn {i + 1} (n{t['n']}): energy {t['e1']} at the side's end "
                    f"but {you['en']} in the snapshot")
        snaps = f.get("snaps") or []
        if snaps:
            missing = [i for i, t in enumerate(f["turns"]) if t.get("snap0") is None]
            if missing:
                problems.append(f"{tag}: no turn-start snapshot for turn(s) {[i + 1 for i in missing]}")
        if f["rounds1"] is not None and f["turns_n"] != f["rounds1"] + f.get("extra_turns", 0):
            problems.append(
                f"{tag}: {f['turns_n']} turns against {f['rounds1']} rounds "
                f"and {f.get('extra_turns', 0)} extra")
        # Card movement can only be followed where the log records a pile's
        # destination. Logs from before that are checked on their totals instead,
        # and said so -- a weaker check that claims to be strong is worse than none.
        if f.get("has_pile_to"):
            have = []
            for t in f["turns"]:
                have += (t["hand"] + t["drawn"] + t["generated"] + t["hand_by_pile"]
                         + t["from_draw"])
            for card in (c for t in f["turns"] for c in t["played"]):
                if card in have:
                    have.remove(card)
                else:
                    problems.append(f"{tag}: played {card} which never left the draw pile or the hand")
                    break
        # The hand is also stated twice: by the card movement events and by the
        # snapshot taken at each boundary. They must agree. Both boundaries are
        # compared, because a card can appear or vanish at either -- and the
        # boundary comparison only works against a hand carried across turns, since
        # a retained card is never drawn again. Logs without pile destinations have
        # no movements to compare, so they are skipped rather than failed.
        for i, t in enumerate(f["turns"] if f.get("has_pile_to") else []):
            for field, snap_field, where in (("hand_at_open", "snap0", "opens"),
                                             ("hand_at_end", "snap1", "ends")):
                snapped = t.get(snap_field) or {}
                you = (snapped.get("you") or [{}])[0]
                tracked = t.get(field)
                if "hand" in you and tracked is not None:
                    recorded, moved = sorted(you["hand"]), sorted(tracked)
                    if recorded != moved:
                        problems.append(
                            f"{tag} turn {i + 1} (n{t['n']}): hand {where} {recorded} "
                            f"in the snapshot but {moved} by the card-movement events")
    return problems


def load(path):
    p = Path(path)
    if p.suffix == ".gz":
        with gzip.open(p, "rt", encoding="utf-8") as fh:
            return json.load(fh)
    return json.loads(p.read_text(encoding="utf-8"))


def main(argv):
    if len(argv) < 2:
        print(__doc__)
        return 2
    log = load(argv[1])
    if "log" not in log:
        print(f"{argv[1]} is not an event log (v{log.get('v')}); it is a summary from the older mod.")
        return 2
    d = derive(log, {})
    print(f"{len(d['fights'])} fights, {sum(f['turns_n'] for f in d['fights'])} turns"
          + (", TRUNCATED" if d["truncated"] else ""))
    print(f"\n{'floor':>5}  {'encounter':<34} {'hp':>11} {'turns':>5} {'dmg':>5}"
          f" {'taken':>5} {'blk':>5} {'bgn':>5} {'spent':>5}")
    for f in d["fights"]:
        print(f"{f['i']:>5}  {f['enc'][:34]:<34} {str(f['hp0']) + '->' + str(f['hp1']):>11}"
              f" {f['turns_n']:>5} {f['dmg']:>5} {f['taken']:>5} {f['blocked']:>5}"
              f" {f['bgn']:>5} {f['spent']:>5}")
    problems = check(d)
    if problems:
        print(f"\n{len(problems)} problem(s):")
        for p in problems:
            print(f"   {p}")
    else:
        print("\nEvery check passes: HP agrees with the damage events, energy balances,"
              "\nturn counts match the rounds, and no card was played that was never drawn.")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
