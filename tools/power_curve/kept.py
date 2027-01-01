"""The final version of a fight a player took turns back in.

Some players use an undo mod. The log keeps both the undone plays and the replacement, so anything
added up over the fight counts plays that never happened in the end. This follows a solo player's own
state event by event (energy level, the card piles by name and instance, HP, turn resets, checked
against the game's turn-start and turn-end snapshots). When an event contradicts that state the player
went back, and the history with the fewest undos that explains every later event is searched for: an
undo leaves from a boundary between two actions and returns to an earlier one on the same path.

    kept(fight_events, turns=None, gap=False) -> (events, why)

`events` are the final version's, the same objects in their original order (never changed). `why` is
None when the answer is certain, "none" when no undo sign (or a card sign with nothing to drop), else
why the fight is unsettled, in which case `events` is the list given. A rewrite is only returned when it
is certain:
  "gap"        the recorder failed in the fight (an `err` event, or `gap` given): a missing event can
               look like an undo;
  "fits"       HP or the turn numbers show an undo, yet the log fits as it stands;
  "turns"      no shortest history has the run file's number of turns;
  "block"      every shortest history gains more block in a turn than the game shows at its end;
  "ambiguous"  what would be published differs between the histories left;
  "unsolved"   no history explains the log within the search's bounds.

A sign is an HP take-back (fight_hp), a turn taken back as the turn numbers and energy levels show it
(records.seat_turns), or a card leaving a pile it is not in. A fight with none costs one walk of each.
Energy that only drops with nothing logged is no sign. Multiplayer fights are left alone.

`turns` is the run file's turns_taken: among equally short histories only the ones with that many turns
are kept (with no number, histories that differ in turns are "ambiguous"), then those the block
snapshots contradict are dropped, and all that are left must publish the same.

Stdlib only: this ships in the Lambda beside derive_telemetry.py.
"""
from collections import Counter

import fight_hp

PILES = ("Hand", "Play", "Discard", "Exhaust")
MAX_UNDOS = 12
MAX_HYPOTHESES = 4000
MAX_STEPS = 3_000_000  # events replayed over one fight's whole search


class _State:
    __slots__ = ("ent", "ghost", "level", "pending", "pile", "at", "hp", "reset")

    def __init__(self):
        self.ent, self.ghost = Counter(), Counter()
        self.level, self.pending, self.reset = None, 0, 0
        self.pile = {p: Counter() for p in PILES}
        self.at, self.hp = {}, {}

    def copy(self):
        new = _State.__new__(_State)
        new.ent, new.ghost = self.ent.copy(), self.ghost.copy()
        new.level, new.pending, new.reset = self.level, self.pending, self.reset
        new.pile = {k: v.copy() for k, v in self.pile.items()}
        new.at, new.hp = dict(self.at), dict(self.hp)
        return new


def _pile_move(s, a):
    """Apply a `pile` event; a reason when a card leaves a pile it is not in."""
    name, instance, source, to = a.get("card"), a.get("instance"), a.get("from"), a.get("to")
    if s.ent[name] > 0:
        s.ent[name] -= 1
        s.ghost[source] += source == to
        source = "None"
    if source in PILES:
        if s.pile[source][name] <= 0:
            return "pile"
        s.pile[source][name] -= 1
    if instance is not None:
        if s.at.get(instance) is not None and source != "None" and s.at[instance] != source:
            return "instance"
        s.at[instance] = to or "gone"
    if to in PILES:
        s.pile[to][name] += 1


def _snapshot_hand(you):
    hand = you.get("hand")
    if hand is None:
        return None
    return Counter(x if isinstance(x, str) else (x.get("id") or x.get("card")) for x in hand)


def _moving(events, i):
    """(cards on their way to hand, {(card, pile): cards on their way out of it}) in the events just
    after the snapshot at i. A snapshot may be logged ahead of them and already show their result."""
    ahead, behind = Counter(), Counter()
    for q in events[i + 1:i + 8]:
        a = q.get("a") or {}
        if q.get("k") != "pile":
            continue
        if a.get("to") == "Hand":
            ahead[a.get("card")] += 1
        elif a.get("from") == "Hand" and a.get("to") in ("Discard", "Exhaust"):
            behind[a.get("card"), a.get("to")] += 1
    return ahead, behind


def _hand_at(hand, tracked, ahead, behind):
    """A snapshot's hand as it stands before the events around it: a card not yet drawn here is taken
    out, and one that already left is put back, each only where the followed hand disagrees."""
    leaving = Counter()
    for (card, _), n in behind.items():
        leaving[card] += n
    return hand - ((hand - tracked) & ahead) + ((tracked - hand) & leaving)


def _step(s, i, e, look):
    """Apply one event; a reason when the state contradicts it. `look[i]` is what a snapshot at i may
    already show ahead of its own events: (cards to hand, cards out of hand, (creature, hp) to come)."""
    a, k = e.get("a") or {}, e.get("k")
    if k == "pile":
        return _pile_move(s, a)
    # In an open turn (after turn0, before a side ends it) the player's own events name that turn.
    # Between turns they may already name the next one, so those are not checked.
    if (s.level is not None and s.reset and a.get("playerTurn") and a["playerTurn"] != s.reset
            and (k in ("play1", "energy+", "draw1") or k == "blk" and a.get("c") == "P")):
        return "turn"
    if k == "enter":
        s.ent[a.get("card")] += 1
    elif k == "draw1":
        if a.get("card") == "CARD.VOID" and s.level:
            s.level -= 1
        elif a.get("instance") is not None:
            s.at[a["instance"]] = "Hand" if a.get("hand") else s.at.get(a["instance"])
    elif k == "erese":
        if a.get("turn") and s.reset and a["turn"] != s.reset + 1:
            return "reset"
        s.reset = a.get("turn") or s.reset
        s.level, s.pending = None, 0
    elif k == "turn0":
        s.level, s.pending = a.get("energy"), 0
    elif k in ("side1", "side0", "fight1"):
        if (k == "side1" and a.get("side") == "Player" and s.level is not None
                and a.get("energy") is not None and a["energy"] != s.level):
            return "energy"
        s.level = None
    elif k in ("eps", "energy+") and s.level is not None:
        n, now = a.get("n") or 0, a.get("energy")
        if now is None:
            s.level = None
        elif k == "energy+":
            d = now - (s.level + n)
            if d > 0:
                return "energy"
            s.pending += d  # some gains are logged before the payment that triggers them
            s.level = now
        else:
            d = now - (s.level - n)
            if d and d != -s.pending:
                return "energy"
            s.level, s.pending = now, 0
    elif k == "hp":
        t = a.get("targetId")
        if t is None:
            t = a.get("c")
        if (t in s.hp and type(a.get("d")) is int and a["hp"] - a["d"] != s.hp[t]
                and not (a["d"] > 0 and s.hp[t] <= a["hp"] <= s.hp[t] + a["d"])):
            return "hp"
        s.hp[t] = a["hp"]
    elif k == "maxhp":
        s.hp.pop(a.get("targetId"), None)
    elif k == "snap" and a.get("why") in ("turn0", "side1"):
        you = (a.get("you") or [{}])[0]
        ahead, behind, coming = look.get(i, (Counter(), Counter(), ()))
        hand, discarded = _snapshot_hand(you), 0  # discarded: already in the snapshot's discard count
        if hand is not None:
            missing = s.pile["Hand"] - hand
            discarded = sum(min(n, missing[card]) for (card, to), n in behind.items() if to == "Discard")
            hand = _hand_at(hand, s.pile["Hand"], ahead, behind)
            if hand - s.pile["Hand"] or sum((s.pile["Hand"] - hand).values()) > s.ghost["Hand"]:
                return "hand"
            s.pile["Hand"] = hand
            s.ghost["Hand"] = 0
        if type(you.get("disc")) is int and not 0 <= you["disc"] - sum(s.pile["Discard"].values()) <= discarded:
            return "discard"
        for c in a.get("creatures") or []:
            key = c.get("combatId")
            if (key, c.get("hp")) in coming:
                continue
            if key in s.hp and c.get("hp") != s.hp[key]:
                return "hp"
            if key is not None:
                s.hp[key] = c.get("hp")


def _lookahead(events):
    look = {}
    for i, e in enumerate(events):
        if e.get("k") == "snap":
            look[i] = (*_moving(events, i),
                       {(q["a"].get("targetId"), q["a"].get("hp")) for q in events[i + 1:i + 8] if q["k"] == "hp"})
    return look


def _card_out_of_place(events):
    """Whether a card ever leaves a pile it is not in. Only the piles are followed; each snapshot's
    hand is taken as it stands, so an unrelated gap in the log doesn't read as a sign later."""
    # An older mod's pile events name no destination: its piles can't be followed, so they show no sign.
    if not any(e.get("k") == "pile" and (e.get("a") or {}).get("to") == "Hand" for e in events):
        return False
    s = _State()
    for i, e in enumerate(events):
        k, a = e.get("k"), e.get("a") or {}
        if k == "pile":
            if _pile_move(s, a):
                return True
        elif k == "enter" or k == "draw1":
            _step(s, i, e, {})
        elif k == "snap" and a.get("why") in ("turn0", "side1"):
            hand = _snapshot_hand((a.get("you") or [{}])[0])
            if hand is not None:
                s.pile["Hand"] = _hand_at(hand, s.pile["Hand"], *_moving(events, i))
                s.ghost["Hand"] = 0
        elif k == "fight1":
            break
    return False


def _signed(events):
    from records import seat_turns  # records imports measured, which imports this module
    """"turns" when HP or the turn numbers show an undo, "cards" when only a card out of place does,
    else None."""
    if fight_hp.read(events).touched or seat_turns(events, 0)[1]:
        return "turns"
    return "cards" if _card_out_of_place(events) else None


def _over_block(events):
    """Whether a turn gains more block after its block clear than the player holds when it ends, with
    no hit taking any in between: two versions of the turn are both counted."""
    gained = None
    for e in events:
        a, k = e.get("a") or {}, e.get("k")
        if k == "blkc" and a.get("c") == "P":
            gained = 0
        elif k == "blk" and a.get("c") == "P" and gained is not None:
            gained += a.get("n") or 0
        elif k in ("hit", "recv") and a.get("t") == "P" and a.get("blk"):
            gained = None
        elif k == "snap" and a.get("why") == "side1":
            you = [c for c in a.get("creatures") or [] if c.get("you")]
            if you and gained is not None and type(you[0].get("blk")) is int and gained > you[0]["blk"]:
                return True
            gained = None
    return False


def _solo(events):
    from records import _solo as one_player
    return one_player(events)


def _boundaries(events):
    """Where a player stands between two actions: an undo leaves from and returns to one of these."""
    out = set()
    for i, e in enumerate(events):
        a, k = e.get("a") or {}, e.get("k")
        if k == "eps" or k == "action0" and a.get("kind") == "potion" or k in ("side0", "side1"):
            out.add(i)
        elif k == "side2" and a.get("side") == "Player":
            # The player can act once turn0 is logged: going back to between the two would leave a
            # turn that opens with no turn0, counted by one reader and not another.
            out.add(i + 2 if i + 1 < len(events) and events[i + 1]["k"] == "turn0" else i + 1)
        elif k == "pile" and a.get("from") == "Play" or k == "potion":
            out.add(i + 1)
    return sorted(out)


def _search(events):
    """Every span list with the fewest undos that explains the fight, or None."""
    look, n, bounds = _lookahead(events), len(events), _boundaries(events)
    is_bound = set(bounds)
    steps = 0
    layer = [(0, _State(), (), {})]  # where a path resumes, its state, spans kept before, saved states
    for _ in range(MAX_UNDOS + 1):
        ends, failed = set(), []
        for start, state, spans, saved in layer:
            s, saves, i = state.copy(), dict(saved), start
            while i < n:
                if i in is_bound:
                    saves[i] = (s.copy(), spans + ((start, i),))
                if events[i].get("k") == "fight1":
                    i = n
                    break
                steps += 1
                if _step(s, i, events[i], look):
                    break
                i += 1
            if i >= n:
                ends.add(spans + ((start, n),))
            else:
                failed.append((start, i, saves))
            if steps > MAX_STEPS:
                return None
        if ends:
            return sorted(ends)
        layer, seen = [], set()
        for start, i, saves in failed:
            for leave in bounds:
                if not start < leave <= i:
                    continue
                for back, (state, spans) in saves.items():
                    if back >= leave or (leave, back, spans) in seen:
                        continue
                    seen.add((leave, back, spans))
                    # the new path has to get past the event this one failed on
                    trial, x = state.copy(), leave
                    while x <= i and not _step(trial, x, events[x], look):
                        x += 1
                    steps += x - leave + 1
                    if x > i:
                        layer.append((leave, state.copy(), spans, {k: v for k, v in saves.items() if k <= back}))
                        if len(layer) > MAX_HYPOTHESES:
                            return None
                    if steps > MAX_STEPS:
                        return None
        if not layer:
            return None
    return None


def _turn_count(events):
    return sum(e.get("k") == "turn0" for e in events)


def _published(events):
    """What a fight's figures are read from, turn by turn: two histories that agree on this publish
    the same numbers."""
    turns, turn = [], []
    for e in events:
        a, k = e.get("a") or {}, e.get("k")
        if k == "turn0":
            turns.append(sorted(turn, key=repr))
            turn = [("turn0", a.get("energy"))]
        elif k in ("energy+", "eps", "star"):
            turn.append((k, a.get("n")))
        elif k == "play1":
            turn.append((k, a.get("card"), a.get("auto"), a.get("playIndex")))
        elif k == "draw1":
            turn.append((k, a.get("card")))
        elif k == "blk" and a.get("c") == "P":
            turn.append((k, a.get("n")))
        elif k == "hit":
            turn.append((k, a.get("t"), a.get("card"), a.get("total"), a.get("ovk")))
        elif k == "hp":
            turn.append((k, a.get("c"), a.get("d")))
        elif k in ("side0", "side1"):
            turn.append((k, a.get("side")))
        elif k == "potion":
            turn.append((k, repr(a.get("p"))))
    turns.append(sorted(turn, key=repr))  # by repr: a missing field is None beside a str or int
    return repr(turns)


def kept(fight_events, turns=None, gap=False, candidates=None):
    """See the module docstring. An "ambiguous" fight adds every version it could be to `candidates`."""
    events = fight_events
    try:
        sign = _solo(events) and _signed(events)
    except (AttributeError, KeyError, TypeError, ValueError):  # a malformed log shows no sign we can read
        return events, "none"
    if not sign:
        return events, "none"
    try:
        if gap or any(e.get("k") == "err" for e in events):
            return events, "gap"
        found = _search(events)
        if found is None:
            return events, "unsolved"
        if found == [((0, len(events)),)]:  # the log fits as it stands
            return events, "fits" if sign == "turns" else "none"
        versions = [[e for a, b in spans for e in events[a:b]] for spans in found]
        if type(turns) is int and turns > 0:
            versions = [v for v in versions if _turn_count(v) == turns]
            if not versions:
                return events, "turns"
        elif len({_turn_count(v) for v in versions}) > 1:
            if candidates is not None:
                candidates.extend(versions)
            return events, "ambiguous"
        versions = [v for v in versions if not _over_block(v)]
        if not versions:
            return events, "block"
        if len(versions) > 1 and len({_published(v) for v in versions}) > 1:
            if candidates is not None:
                candidates.extend(versions)
            return events, "ambiguous"
    except (AttributeError, KeyError, TypeError, ValueError):
        return events, "unsolved"
    return max(versions, key=len), None
