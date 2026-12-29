"""Multiplayer chest awards the mod logged, with their rock paper scissors rolls. Stdlib only; run.py and the
ingest Lambda import it.

The mod sends "slay_my_stats_mod"."chests", at most MAX_CHESTS entries, one per award of a chest:

    {"floor": 9,                  1-based TotalFloor (the run file's node index + 1)
     "round": 1,                  only on Blitz's second award of the chest
     "blitz": true,               only in Blitz
     "relics": ["ANCHOR", null],  relic id by shelf place in this award; null = a place with no result
     "votes": [0, 0, -1],         per seat: the shelf place voted for, -1 = skipped
     "got": [1, -1],              per shelf place: the seat that got it, -1 = nobody
     "rolls": [{"relic": 0, "who": [0, 1], "rounds": ["SS", "RS"]}]}
                                  who in the game's order; R/P/S per player of "who", "-" = already out

A seat is the index in the run's player list. An entry is kept whole or dropped with a reason, never repaired.
A later entry for the same floor and round replaces the earlier one.
"""
import re

MAX_CHESTS = 40
MAX_FLOOR = 200
MAX_RELICS = 12
MIN_SEATS, MAX_SEATS = 2, 6
MAX_ROUNDS = 60
BEATS = {"R": "S", "P": "R", "S": "P"}  # what each throw knocks out
_RELIC_ID = re.compile(r"[A-Za-z0-9_.\-]{1,80}")


def _int(value, low, high) -> bool:
    return type(value) is int and low <= value <= high


def replay_throws(rounds, players: int):
    """The index into "who" of the one player left after the logged rounds, or None when they do not follow
    the game's rule: a round with exactly two different throws knocks out every loser, any other round is a
    tie, a player who is out shows "-" from then on, and the last round is the first that leaves one player."""
    if players < 2 or not isinstance(rounds, list) or not 1 <= len(rounds) <= MAX_ROUNDS:
        return None
    alive = set(range(players))
    for throws in rounds:
        if len(alive) == 1 or not isinstance(throws, str) or len(throws) != players:
            return None
        if any((t not in BEATS) if i in alive else t != "-" for i, t in enumerate(throws)):
            return None
        shown = {throws[i] for i in alive}
        if len(shown) == 2:
            a, b = shown
            loser = b if BEATS[a] == b else a
            alive = {i for i in alive if throws[i] != loser}
    return alive.pop() if len(alive) == 1 else None


def _rolls(raw, votes, got):
    """(the rolls, None) or (None, reason)."""
    if not isinstance(raw, list) or len(raw) > len(got):
        return None, "rolls"
    voters = {}
    for seat, place in enumerate(votes):
        if place >= 0:
            voters.setdefault(place, []).append(seat)
    out, rolled = [], set()
    for roll in raw:
        if not isinstance(roll, dict):
            return None, "rolls"
        place, who = roll.get("relic"), roll.get("who")
        if not _int(place, 0, len(got) - 1) or place in rolled:
            return None, "roll_relic"
        if (not isinstance(who, list) or not all(_int(s, 0, len(votes) - 1) for s in who)
                or len(who) < 2 or sorted(who) != voters.get(place)):
            return None, "roll_who"
        winner = replay_throws(roll.get("rounds"), len(who))
        if winner is None:
            return None, "throws"
        if got[place] != who[winner]:
            return None, "winner"
        rolled.add(place)
        out.append({"relic": place, "who": list(who), "rounds": list(roll["rounds"])})
    if rolled != {place for place, seats in voters.items() if len(seats) > 1}:
        return None, "roll_missing"
    return out, None


def _chest(raw, seats):
    """(the chest reduced to the known keys, None) or (None, reason)."""
    if not isinstance(raw, dict):
        return None, "not_object"
    if not _int(seats, MIN_SEATS, MAX_SEATS):
        return None, "seats"
    floor, blitz, again = raw.get("floor"), "blitz" in raw, "round" in raw
    if not _int(floor, 1, MAX_FLOOR):
        return None, "floor"
    if blitz and raw["blitz"] is not True:
        return None, "blitz"
    if again and not (blitz and _int(raw["round"], 1, 1)):
        return None, "round"
    relics = raw.get("relics")
    if not (isinstance(relics, list) and 1 <= len(relics) <= MAX_RELICS
            and all(r is None or isinstance(r, str) and _RELIC_ID.fullmatch(r) for r in relics)):
        return None, "relics"
    votes, got = raw.get("votes"), raw.get("got")
    if not (isinstance(votes, list) and len(votes) == seats and all(_int(v, -1, len(relics) - 1) for v in votes)):
        return None, "votes"
    if not (isinstance(got, list) and len(got) == len(relics) and all(_int(s, -1, seats - 1) for s in got)):
        return None, "got"
    owners = [s for s in got if s >= 0]
    if len(owners) != len(set(owners)):
        return None, "two_relics"
    if any(votes[s] == -1 for s in owners):
        return None, "skipper_owns"
    for place, relic in enumerate(relics):
        voted = [seat for seat, v in enumerate(votes) if v == place]
        if relic is None and (not blitz or again or voted or got[place] != -1):
            return None, "no_result"
        if voted and got[place] == -1:
            return None, "no_owner"
        if len(voted) == 1 and got[place] != voted[0]:
            return None, "one_vote"
    rolls, why = _rolls(raw.get("rolls"), votes, got)
    if why:
        return None, why
    out = {"floor": floor, **({"round": 1} if again else {}), **({"blitz": True} if blitz else {}),
           "relics": list(relics), "votes": list(votes), "got": list(got), "rolls": rolls}
    return out, None


def clean(raw, seats: int):
    """(kept chests, reasons of the dropped ones) for the mod's "chests" value and the run's player count.
    Never raises; a value that is not a list has neither."""
    if not isinstance(raw, list):
        return [], []
    dropped = ["too_many"] * max(0, len(raw) - MAX_CHESTS)
    kept = {}
    for entry in raw[:MAX_CHESTS]:
        chest, why = _chest(entry, seats)
        if why:
            dropped.append(why)
            continue
        key = (chest["floor"], chest.get("round", 0))
        if kept.pop(key, None) is not None:
            dropped.append("replaced")
        kept[key] = chest
    return list(kept.values()), dropped
