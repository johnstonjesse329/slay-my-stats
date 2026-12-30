"""Why each enemy lost HP: the one reading of what counts as damage the players dealt.

derive_telemetry.py, and the Lambda's measured.py, records.py and showcase.py, all ask
here, so their numbers can't disagree. An event log says what happened to every creature's
HP, not all of which is damage: allies are listed beside the enemies, a dead body can be
set to a billion HP and still be hit, and the game can remove HP on its own.

    causes(events) -> {q: cause}     one fight's events, in order
    read(events)   -> Reading(causes, is_ally(key, name), undone, touched)
    owners(events, reading, slots, by_event=None, concoct_count=None, build=None) -> (HP per seat, [(ref, HP, reason)])

Every HP loss of a creature that isn't the player and every hit on one gets a cause.
Those in COUNTED are damage the players dealt:

    hit        a hit (or its receipt) accounts for it
    doom       a `doom` event names the creature right after
    judgement  the Judgement card is played right after
    unknown    nothing explains it: counted, because nothing proves it shouldn't be

The rest are not:

    undone a turn a player took back (some mods allow it): the log keeps both versions
    ally   the creature fights on the players' side
    dead   its HP has gone to the game's "infinite" value: the body stays, the enemy doesn't
    left   a minion (the Minion power, or a Fabricator bot) went to 0 untouched right after another
           enemy died
    bomb   Living Fog's bomb blowing itself up
    coat   set to exactly 1 HP with no hit (the Fur Coat relic)

Undone turns are found from HP alone: a creature or player is seen higher than its last value, no
event moved it there, and it held exactly that value earlier in the fight. Its losses since the latest
time it held it are taken back. `undone` holds those events (for a player, the hit and receipt too) and
`touched` the turn numbers from the oldest loss taken back to the turn where the undo is seen.

owners() splits the co-op damage no seat is named for (poison, Demise, Haunt, Strangle, Doom,
Judgement, a hit the log missed) where the log shows whose it was: by each player's share of the
stack that dealt it, or by the card being played. What it can't prove is credited to nobody.
Poison that Concoct adds joins the stack as the Concoct player's, not the attacker's (whom the game
names), where the log proves it was Concoct's and the run's game version has had that code checked
(concoct_checked.json, tools/concoct_fingerprint.py).

Stdlib only: this ships in the Lambda beside derive_telemetry.py.
"""

import json
from bisect import bisect_left, bisect_right
from fractions import Fraction
from pathlib import Path
from typing import NamedTuple

# The game versions whose code behind the Concoct credit has been checked.
CHECKED_FILE = Path(__file__).with_name("concoct_checked.json")
CONCOCT_CHECKED = frozenset(json.loads(CHECKED_FILE.read_text(encoding="utf-8"))["versions"])

PLAYER = "P"
# The player's own pets, which the log lists beside the enemies (`you` is only the player).
# Osty is an HP buffer in front of you; Byrdpip and Paels' Legion carry a placeholder 9999 HP
# in the game data (fight_demand.PETS). Names are translated and can be renamed, so these two
# rules only decide for a creature the log says nothing better about (see _allies).
PETS = {"Osty", "Byrdpip", "Paels Legion"}
PET_HP = 9999

# A single HP delta this large is the game saying "infinite", not damage. Waterfall
# Giant's HP is set to a billion when it dies, for the turn it stays up before it
# explodes; averaging that into a fight's damage would bury every real number in it.
HP_SENTINEL = 1_000_000

COUNTED = frozenset(("hit", "doom", "judgement", "unknown"))

_NO_MOVE = "UNSET_MOVE"  # what an ally's snapshot shows: it never picks a move
# The events a cause is read from. "Right after" below counts positions among these.
_KINDS = frozenset(("hp", "hit", "die", "play1", "play0", "action0", "doom", "atk", "snap", "recv"))
_RECEIPT, _DOOMED, _JUDGED, _LEADER = 4, 25, 12, 5


def ref(event):
    """What a cause is keyed by: the event's `q`, or its identity for an event with none (the upload
    cleaner writes a missing `q` as 0, which several events would share)."""
    return event.get("q") or id(event)


class Reading(NamedTuple):
    causes: dict       # ref(event) -> cause, for every HP loss of and hit on a creature
    is_ally: object    # is_ally(key, name)
    undone: set        # ref(event) of every loss taken back, and of the hits on players behind them
    touched: set       # turn numbers an undo reaches


# A log can hold anything under a name: a value of the wrong type reads as absent.
def _number(value):
    return value if type(value) is int or type(value) is float else 0


def _key(a, name):
    """The creature an event is about: its id when it has one, else its name."""
    i = a.get("targetId")
    return i if type(i) is int or type(i) is str else name


def _slot_of(a):
    slot = a.get("targetSlot")
    return slot if type(slot) is int else 0


def _hp_runs(events):
    """(run, last): each creature's hp events fall into runs, each event starting where the one before
    ended. run[key][n] is the run of its nth event, last[key][run, hp] the last event reaching hp in it."""
    run, last, after = {}, {}, {}
    for e in events:
        a = e.get("a")
        if e.get("k") != "hp" or type(a) is not dict:
            continue
        name = a.get("c")
        if name is not None and type(name) is not str:
            continue
        key = (PLAYER, _slot_of(a)) if name == PLAYER else _key(a, name)
        d, hp = _number(a.get("d")), _number(a.get("hp"))
        if abs(d) >= HP_SENTINEL or hp >= HP_SENTINEL:
            continue
        runs = run.setdefault(key, [])
        number = runs[-1] + (after[key] != hp - d) if runs else 0
        last.setdefault(key, {})[number, hp] = len(runs)
        runs.append(number)
        after[key] = hp
    return run, last


class _History:
    """The values each creature's (and player's) HP has held, to tell a turn taken back."""

    def __init__(self, events):
        self.events = events
        self.runs = None    # _hp_runs, read only if a snapshot value has to be settled
        self.count = {}     # key -> its hp events so far
        self.places = {}    # key -> [{value: its indexes into values}, how many are indexed]
        self.values = {}    # key -> HP values in order, undone ones removed
        self.losses = {}    # key -> [(index into values, turn, ref)]
        self.waiting = {}   # key -> snapshot values not yet settled against its next hp event
        self.undos = []     # (key, turn seen, [(turn, ref) of each loss taken back])

    def event(self, key, d, hp, turn, event):
        held = self.values.get(key)
        if abs(d) >= HP_SENTINEL or hp >= HP_SENTINEL:
            if held is None:
                self.values[key] = [hp]
            else:
                held.append(hp)
            return
        n = self.count.get(key, 0)
        self.count[key] = n + 1
        if key in self.waiting:
            self._settle(key, hp - d, n)
        held = self.values.get(key)
        if held is None:
            held = self.values[key] = [hp - d]
        elif held[-1] != hp - d:
            self._see(key, hp - d, turn)
        held.append(hp)
        if d < 0:
            self.losses.setdefault(key, []).append((len(held) - 1, turn, ref(event)))

    def _settle(self, key, before=None, n=None):
        held = self.values[key]
        for hp, turn in self.waiting.pop(key):
            # A snapshot can be logged ahead of its own hp events: no undo if the run of events
            # starting here reaches what it shows.
            if n is not None and before == held[-1]:
                if self.runs is None:
                    self.runs = _hp_runs(self.events)
                run, last = self.runs
                if last[key].get((run[key][n], hp), -1) >= n:
                    continue
            self._see(key, hp, turn)

    def _see(self, key, hp, turn):
        """`key` is seen at `hp` with no event having moved it there."""
        held = self.values[key]
        now = held[-1]
        if hp == now:
            return
        # From 0 by name alone it is a new creature in the same place.
        if now < hp < HP_SENTINEL and (now > 0 or type(key) is int or type(key) is tuple):
            index = self.places.setdefault(key, [{}, 0])
            places = index[0]
            for i in range(index[1], len(held)):
                places.setdefault(held[i], []).append(i)
            index[1] = len(held)
            if places.get(hp):
                k = places[hp][-1]
                for i in range(len(held) - 1, k, -1):
                    places[held[i]].pop()
                del held[k + 1:]
                index[1] = k + 1
                losses, taken = self.losses.get(key, []), []
                while losses and losses[-1][0] > k:
                    taken.append(losses.pop()[1:])
                self.undos.append((key, turn, taken))
                return
        held.append(hp)

    def finish(self):
        for key in list(self.waiting):
            self._settle(key)
        return self.undos


def _player_events(seq, lost):
    """The hits and receipts behind the player losses in `lost`: each follows its hp event."""
    out, waiting = set(), {"hit": {}, "recv": {}}
    for e in seq:
        kind, a = e.get("k"), e.get("a") or {}
        if kind == "hp" and a.get("c") == PLAYER and _number(a.get("d")) < 0:
            for unmatched in waiting.values():
                unmatched.setdefault((_slot_of(a), -a["d"]), []).append(ref(e))
        elif kind in waiting and a.get("t") == PLAYER and _number(a.get("unb")) > 0:
            stack = waiting[kind].get((_slot_of(a), a["unb"]))  # newest of that size first
            if stack and stack.pop() in lost:
                out.add(ref(e))
    return out


def _allies(friends, foes, moves, placeholder):
    """is_ally(key, name) for one fight, `key` being the creature id when the log has one, else the name.

    A hit marked `enemy: false` makes an ally (`friends`), and one marked `enemy: true` an enemy
    (`foes`). An unmarked creature whose every snapshot shows no move chosen (`moves`) is an ally.
    With neither marks nor moves to go on, the pet names and the placeholder HP decide."""

    def is_ally(key, name):
        if key in friends:
            return True
        if key in foes:
            return False
        seen = moves.get(key)
        if seen is not None and seen != {None}:
            return seen == {_NO_MOVE}
        return name in PETS or key in placeholder

    return is_ally


def _unexplained(seq, i, name, size, hp, minion, is_ally_name):
    """The cause of the loss at seq[i], which no hit matched."""
    for x in seq[i:i + _RECEIPT]:
        if x.get("k") == "recv":
            a = x.get("a") or {}
            if a.get("t") == name and a.get("unb") == size:
                return "hit"
    if hp == 1:
        return "coat"
    if hp != 0:
        return "unknown"
    for x in seq[i:i + _DOOMED]:
        doomed = (x.get("a") or {}).get("c") if x.get("k") == "doom" else None
        if type(doomed) is list and name in doomed:
            return "doom"
    for x in seq[i:i + _JUDGED]:
        if x.get("k") == "play1":
            if (x.get("a") or {}).get("card") == "CARD.JUDGEMENT":
                return "judgement"
            break
    for x in seq[max(0, i - _LEADER):i] if minion else ():
        if x.get("k") == "die":
            other = (x.get("a") or {}).get("c")
            if type(other) is str and other != name and other != PLAYER and not is_ally_name(other):
                return "left"
    return "bomb" if str(name).startswith("bomb") else "unknown"


def read(events, receipts=None):
    """The Reading of one fight's events in order, up to its `fight1`. `receipts`, when given, also gets
    ref(event) of every loss counted as a hit that only a receipt shows: the log has no `hit` for it."""
    seq = []       # the events a cause is read from: "right after" counts positions here
    work = []      # (position, kind, event, args) of what bears on a creature other than the player
    friends, foes, moves, placeholder = set(), set(), {}, set()
    history, names, minions, twins = _History(events), {}, set(), set()
    # A snapshot's HP values are compared here, not in a call: nearly all equal the last one.
    values, waiting = history.values, history.waiting
    party = seated = False
    for e in events:
        kind = e.get("k")
        if kind not in _KINDS:
            if kind == "fight1":
                break
            continue
        a = e.get("a")
        if type(a) is not dict:
            if a:
                continue
            a = {}
        turn = e.get("t")
        if type(turn) is not int:
            turn = 0
        if kind == "hp":
            name = a.get("c")
            if name is not None and type(name) is not str:
                continue
            if name != PLAYER:
                work.append((len(seq), kind, e, a))
                key = _key(a, name)
                names[key] = name
            else:
                key = (PLAYER, _slot_of(a))
                seated = seated or "targetSlot" in a
            history.event(key, _number(a.get("d")), _number(a.get("hp")), turn, e)
        elif kind == "hit":
            name = a.get("t")
            if name is not None and type(name) is not str:
                continue
            if name != PLAYER:
                work.append((len(seq), kind, e, a))
                side = a.get("enemy")
                if side is True:
                    foes.add(_key(a, name))
                elif side is False:
                    friends.add(_key(a, name))
        elif kind == "snap":
            work.append((len(seq), kind, e, a))
            players, here = 0, None
            creatures = a.get("creatures")
            for c in creatures if type(creatures) is list else ():
                if type(c) is not dict:
                    continue
                get = c.get
                if get("you"):
                    slot = get("slot")
                    key, name = (PLAYER, slot if type(slot) is int else players), None
                    players += 1
                    party = party or players > 1
                else:
                    name = get("c")
                    if type(name) is not str:
                        name = None
                    key = get("combatId")
                    if type(key) is not int and type(key) is not str:
                        key = name
                        here = here or set()
                        if name in here:
                            twins.add(name)  # two the log can't tell apart
                        here.add(name)
                hp = get("hp")
                if type(hp) is int or type(hp) is float:
                    held = values.get(key)
                    if held is None:
                        values[key] = [hp]
                    elif held[-1] != hp:
                        waiting.setdefault(key, []).append((hp, turn))
                if name is None:
                    continue
                if key not in names:
                    names[key] = name
                power = get("pow")
                if power and type(power) is dict:
                    for one in power:
                        if "MINION" in one:
                            minions.update((key, name))
                move, seen = get("move"), moves.get(key)
                if type(move) is not str:
                    move = None
                if seen is None:
                    moves[key] = {move}
                else:
                    seen.add(move)
                if PET_HP <= _number(get("max")) < HP_SENTINEL:
                    placeholder.add(key)
        seq.append(e)
    is_ally = _allies(friends, foes, moves, placeholder)
    undone, touched, spans = set(), set(), []
    for key, turn, taken in history.finish():
        if type(key) is tuple:
            if party and not seated:
                continue  # whose HP is whose can't be told
        elif key in twins or is_ally(key, names.get(key, key)):
            continue
        undone.update(r for _, r in taken)
        spans.append((min([turn, *(t for t, _ in taken)]), turn))
    if spans:  # only turns the events name: a bad turn number must not build a huge range
        spans.sort()
        reach, j = spans[0][1], 0
        for t in sorted({e.get("t") for e in events if type(e.get("t")) is int}):
            while j < len(spans) and spans[j][0] <= t:
                reach = max(reach, spans[j][1])
                j += 1
            if j and t <= reach:
                touched.add(t)
    if undone:
        undone |= _player_events(seq, undone)
    out = {}
    losses = []    # [size, position in seq, event, cause or None, HP left, name, creature key]
    waiting = {}   # (creature key, size) -> losses no hit has been matched to yet, newest last
    dead = set()
    for i, kind, e, a in work:
        if kind == "hp":
            name = a.get("c")
            key = _key(a, name)
            delta, hp = _number(a.get("d")), _number(a.get("hp"))
            if hp >= HP_SENTINEL:
                dead.add(key)
            if delta >= 0 or delta <= -HP_SENTINEL:
                continue
            cause = ("ally" if is_ally(key, name) else "undone" if undone and ref(e) in undone
                     else "dead" if key in dead else None)
            loss = [-delta, i, e, cause, hp, name, key]
            losses.append(loss)
            waiting.setdefault((key, -delta), []).append(loss)
        elif kind == "hit":
            name = a.get("t")
            key = _key(a, name)
            took = _number(a.get("unb"))
            stack = waiting.get((key, took)) if took > 0 else None
            match = stack.pop() if stack else None  # the newest loss of the same size
            if match:
                match[3] = match[3] or "hit"
                out[ref(e)] = match[3]
            else:
                out[ref(e)] = "ally" if is_ally(key, name) else "dead" if key in dead else "hit"
        else:
            creatures = a.get("creatures")
            for c in creatures if type(creatures) is list else ():
                if (type(c) is dict and not c.get("you")
                        and (_number(c.get("hp")) >= HP_SENTINEL or _number(c.get("max")) >= HP_SENTINEL)):
                    i = c.get("combatId")
                    i = i if type(i) is int or type(i) is str else c.get("c")
                    if type(i) is int or type(i) is str:
                        dead.add(i)
    ally_names = None

    def is_ally_name(name):
        nonlocal ally_names
        if ally_names is None:  # a death carries a name only
            ally_names = set()
            for x in seq:
                a = x.get("a") or {}
                if x.get("k") in ("hp", "hit"):
                    n = a.get("c" if x.get("k") == "hp" else "t")
                    if (n is None or type(n) is str) and is_ally(_key(a, n), n):
                        ally_names.add(n)
                elif x.get("k") == "snap" and type(a.get("creatures")) is list:
                    for c in a["creatures"]:
                        if type(c) is dict and not c.get("you") and type(c.get("c")) is str:
                            i = c.get("combatId")
                            if is_ally(i if type(i) is int or type(i) is str else c["c"], c["c"]):
                                ally_names.add(c["c"])
        return name in ally_names

    for size, i, e, cause, hp, name, key in losses:
        if not cause:
            minion = key in minions or name in minions or str(name).startswith("bot")
            cause = _unexplained(seq, i, name, size, hp, minion, is_ally_name)
            if receipts is not None and cause == "hit":
                receipts.add(ref(e))
        out[ref(e)] = cause
    return Reading(out, is_ally, undone, touched)


def causes(events):
    """{q: cause} for one fight's events in order: every non-player HP loss and every hit on one."""
    return read(events).causes


# Who dealt what no seat is named for. A "stack" is {seat: share} of one enemy's power, the shares
# adding up to the logged amount; the seat None holds what nobody can be named for.
_STACKS = {"poison": "POWER.POISON_POWER", "doom": "POWER.DOOM_POWER", "demise": "POWER.DEMISE_POWER"}
_STACK_OF = {power: kind for kind, power in _STACKS.items()}
_STRANGLE, _HAUNT = "POWER.STRANGLE_POWER", "POWER.HAUNT_POWER"
_MISERY, _JUDGEMENT, _SOUL = "CARD.MISERY", "CARD.JUDGEMENT", "CARD.SOUL"
# Concoct's power on an ally, and the holder's other sources of a Poison no card is named for.
_CONCOCT, _ENVENOM = "POWER.CONCOCT_POWER", "POWER.ENVENOM_POWER"
_WAVE, _SKULL = "POWER.CORROSIVE_WAVE_POWER", "RELIC.SNECKO_SKULL"
_NEAR, _RESOLVED = 40, 40  # how far a card without action ids, and an unlogged hit's receipt, are looked for


def _args(e):
    a = e.get("a")
    return a if type(a) is dict else {}


def _amount(value):
    return value if type(value) is int and -HP_SENTINEL < value < HP_SENTINEL else 0


def _id(value):
    return value if type(value) is int or type(value) is str else None


def _text(value):
    return value if type(value) is str else ""


def _creature(a, field):
    name = a.get(field)
    return _key(a, name if type(name) is str else None)


def _seat(value, slots):
    return value if type(value) is int and 0 <= value < slots else None


def _dealer_seat(a, slots):
    return _seat(a.get("sourceSlot", a.get("petOwnerSlot")), slots)


def _after(indexes, i):
    """The first of the sorted `indexes` past i, else None."""
    n = bisect_right(indexes, i)
    return indexes[n] if n < len(indexes) else None


class _Ahead:
    """What the rules look up beside or after an event, read once."""

    def __init__(self, seq, slots):
        self.plays = {}      # action -> (seat, card, index its effects began, target)
        self.play1 = []      # indexes of every play1
        self.sides = []      # indexes of side0 / side1
        self.enders = []     # what shows the fight went on, and what ends it
        self.turn_end = []   # an enemy side1, and what would come first if this were not the turn's end
        self.hits = {}       # creature -> indexes of its hits
        self.attacks = {}    # (action, creature, seat) -> card hits of that player that got through Block
        self.ticks = {}      # creature -> indexes of a poison stack losing 1 by itself
        self.miseries = []   # (index, target) of each Misery play1
        self.logged = set()  # damageIds a hit carries
        self.resolved = {}   # (creature, HP) -> [(index, damageId, seat)]
        self.actions = {}    # damageId -> action
        self.repeats = {}    # action -> indexes of its play1s, one for each time the card was played
        began, played = {}, []
        for i, e in enumerate(seq):
            kind, a = e.get("k"), _args(e)
            if kind == "action0":
                action = _id(a.get("id"))
                if action is not None:
                    began[action] = i
                self.enders.append(i)
                self.turn_end.append(i)
            elif kind == "play1":
                played.append((i, a))
                self.turn_end.append(i)
            elif kind in ("side0", "side1"):
                self.sides.append(i)
                self.enders.append(i)
                if kind == "side1" and a.get("side") == "Enemy":
                    self.turn_end.append(i)
            elif kind in ("turn0", "win", "fight1"):
                self.enders.append(i)
            elif kind == "hit":
                self.enders.append(i)
                self.turn_end.append(i)
                self.hits.setdefault(_creature(a, "t"), []).append(i)
                damage = _id(a.get("damageId"))
                if damage is not None:
                    self.logged.add(damage)
                action = _id(a.get("action"))
                if action is not None and _amount(a.get("unb")) > 0 and _text(a.get("card")):
                    attack = (action, _creature(a, "t"), _seat(a.get("sourceSlot"), slots))
                    self.attacks[attack] = self.attacks.get(attack, 0) + 1
            elif kind == "pow":
                if a.get("p") == _STACKS["poison"] and a.get("d") == -1 and a.get("sourceSlot") is None:
                    self.ticks.setdefault(_creature(a, "c"), []).append(i)
            elif kind == "damageResolved":
                damage, action = _id(a.get("damageId")), _id(a.get("action"))
                if damage is not None and action is not None:
                    self.actions[damage] = action
                key = (_creature(a, "t"), _amount(a.get("hpLost")))
                self.resolved.setdefault(key, []).append((i, damage, _dealer_seat(a, slots)))
        for i, a in played:
            n = len(self.play1)
            start = self.play1[n - 1] + 1 if n else 0
            self.play1.append(i)
            card, action = _text(a.get("card")), _id(a.get("action"))
            if action is not None:
                earlier = self.plays.get(action)
                start = began.get(action, earlier[2] if earlier else start)
                self.repeats.setdefault(action, []).append(i)
                self.plays[action] = (_seat(a.get("sourceSlot"), slots), card, start, _id(a.get("targetId")))
            if card == _MISERY:
                self.miseries.append((i, _id(a.get("targetId"))))

    def card(self, seq, i, a, slots):
        """(seat, card, index its effects began, action) of the card the hit at i is part of, else None."""
        if self.plays:
            action = _id(a.get("action"))
            if action is None:
                action = self.actions.get(_id(a.get("damageId")))
            play = self.plays.get(action) if action is not None else None
            return play and (*play[:3], action)
        # A log with no action ids: the nearest card, in the same side's turn.
        n = bisect_left(self.play1, i)
        near = [j for j in self.play1[max(0, n - 1):n + 1]
                if abs(j - i) <= _NEAR
                and bisect_left(self.sides, min(i, j)) == bisect_left(self.sides, max(i, j))]
        if not near:
            return None
        j = min(near, key=lambda j: abs(j - i))
        k = bisect_left(self.play1, j)
        play = _args(seq[j])
        return (_seat(play.get("sourceSlot"), slots), _text(play.get("card")),
                self.play1[k - 1] + 1 if k else 0, None)


def _restack(stack, d, n, gain):
    """Move a stack to the logged amount n after a change of d; `gain` is {seat: share} of a rise."""
    if d > 0 and n == d:
        stack.clear()  # a fresh stack: the one held went with nothing logged
    held = sum(stack.values())
    if n <= 0:
        stack.clear()
    elif d > 0 and held + d == n:
        for seat, share in gain.items():
            stack[seat] = stack.get(seat, 0) + share
    elif d < 0 and held + d == n:
        for seat in stack:
            stack[seat] = stack[seat] * Fraction(n) / held
    elif d or held != n:
        stack.clear()  # a change went unlogged
        stack[None] = Fraction(n)


def _copied(source, d, applier):
    """The shares of a Misery copy of size d, from the source's stack as it was."""
    total = sum(source.values()) if source else 0
    if total <= 0:
        return {None: Fraction(d)}
    if d < total:
        return {seat: share * d / total for seat, share in source.items()}
    out = dict(source)
    if d > total:
        out[applier] = out.get(applier, 0) + d - total
    return out


def concoct_checked(build):
    """Whether Concoct's Poison may be credited to who played Concoct in a run of `build`."""
    return type(build) is str and build in CONCOCT_CHECKED


def owners(events, reading, slots, by_event=None, concoct_count=None, build=None):
    """(whole HP per seat to add to damageBySlot, [(ref, HP, reason) credited to nobody]) for one
    fight's events in order, up to its `fight1`: the counted HP losses no seat is named for.
    `by_event`, when given, also gets each such loss's exact split, unrounded:
    by_event[ref] = ({seat: Fraction}, Fraction nobody gets, whether a poison stack dealt it).
    `concoct_count`, a Counter when given, counts the Poison with no card applied by a player holding
    Concoct: "proven" (credited to who played Concoct), "amount_only" (the amount is Concoct's but the
    rest of the proof is missing), "not_tied" (another amount) and "unchecked_version" (`build`, the run's game
    version, is not one concoct_checked.json lists). Only "proven" changes who is credited."""
    checked = concoct_checked(build)
    seq = []
    for e in events:
        seq.append(e)
        if e.get("k") == "fight1":
            break
    ahead = _Ahead(seq, slots)
    stacks = {}     # (creature, kind) -> stack
    strangle = {}   # creature -> {seat: ([index], [amount])}
    haunt = {}      # seat -> amount
    frozen = {}     # action of a Misery -> (target, {kind: stack as it was})
    hp_left = {}    # creature -> HP after its last hp event
    spent = set()   # unlogged hits' receipts already used
    concoct = {}    # holder's seat -> {who played Concoct: amount}
    envenom = {}    # seat -> Envenom amount
    wave = set()    # seats with Corrosive Wave
    skulls = set()  # seats a snapshot shows holding Snecko Skull
    attacked = {}   # (action, creature, seat) -> hits already given their Concoct Poison
    side, play = None, -1  # the last side event (index, kind, side) and card event
    total = [Fraction(0)] * slots
    nobody = []
    poisoned = None  # the poison stack of the creature the hit being read is on

    def credit(e, hp, shares, reason):
        """Split `hp` by `shares` ({seat: weight}); with none, or the seat None, it is nobody's."""
        whole = sum(shares.values()) if shares else 0
        if by_event is not None:
            exact = {seat: Fraction(hp) * share / whole
                     for seat, share in shares.items() if seat is not None and share} if whole > 0 else {}
            by_event[ref(e)] = exact, Fraction(hp) - sum(exact.values()), bool(poisoned) and shares is poisoned
        if whole <= 0:
            nobody.append((ref(e), hp, reason))
            return
        for seat, share in shares.items():
            if seat is None:
                if share:
                    nobody.append((ref(e), Fraction(hp) * share / whole, "unknown applier"))
            else:
                total[seat] += Fraction(hp) * share / whole

    def concocted(a, key, holder, d):
        """{seat: share} of a Poison of `d` from `holder` that the log proves was Concoct's, else None."""
        stack = concoct.get(holder)
        amount = sum(stack.values()) if stack else 0
        if amount <= 0:
            return None
        if not checked:
            if concoct_count is not None:
                concoct_count["unchecked_version"] += 1
            return None
        attack = (_id(a.get("action")), key, holder)
        if d != amount + (holder in skulls):
            outcome = "not_tied"
        elif (None in stack or holder in wave or envenom.get(holder) == amount
                or attacked.get(attack, 0) >= ahead.attacks.get(attack, 0)):
            outcome = "amount_only"
        else:
            outcome = "proven"
            attacked[attack] = attacked.get(attack, 0) + 1
        if concoct_count is not None:
            concoct_count[outcome] += 1
        if outcome != "proven":
            return None
        return {seat: share * d / amount for seat, share in stack.items()}

    def before(key, seat, index):
        indexes, amounts = strangle.get(key, {}).get(seat, ((), ()))
        n = bisect_left(indexes, index)
        return amounts[n - 1] if n else 0

    def saved(key, seat, began, action, i):
        """The amounts Strangle may have saved for the hit at i. The game saves one each time the card
        is played, and a repeated card logs one action0, then a play1 per repeat, effects maybe first."""
        out = [before(key, seat, began)]
        repeats = ahead.repeats.get(action, ())
        if len(repeats) > 1:
            out += [before(key, seat, j) for j in repeats[:-1] if j < i]  # as the previous repeat ended
            indexes, amounts = strangle.get(key, {}).get(seat, ((), ()))
            gains = amounts[bisect_left(indexes, began):bisect_left(indexes, i)]
            out += gains[:-1]  # as an earlier repeat's gain left it; the last may be this repeat's own
        return out

    def set_strangle(key, seat, i, n):
        indexes, amounts = strangle.setdefault(key, {}).setdefault(seat, ([], []))
        indexes.append(i)
        amounts.append(n)

    def hit(i, e, a):
        nonlocal poisoned
        key = _creature(a, "t")
        took = _amount(a.get("unb"))
        size = took + max(0, _amount(a.get("ovk")))
        poisoned = None
        if a.get("by"):
            return credit(e, took, None, "dealer without a seat")
        poison, demise = stacks.get((key, "poison")), stacks.get((key, "demise"))
        poisoned = poison
        in_poison = sum(poison.values()) if poison else 0
        tick = _after(ahead.ticks.get(key, []), i)
        if tick is not None:
            following = _after(ahead.hits.get(key, []), i)
            if in_poison and (following is None or tick < following):
                return credit(e, took, poison, "no poison stack")
        in_demise = sum(demise.values()) if demise else 0
        over = _after(ahead.enders, i)
        dies = (_amount(a.get("ovk")) > 0 or hp_left.get(key) == 0
                or over is not None and seq[over].get("k") in ("win", "fight1"))
        card = ahead.card(seq, i, a, slots)
        if not dies:
            in_poison = 0  # a survivor's Poison tick loses 1: with none logged this hit is not one
        fits, larger = [], []  # {seat: share} of each source that equals the hit, or could be capped to it

        def consider(amount, shares, exact=True):
            if amount == size and exact:
                fits.append(shares)
            elif amount > size:
                larger.append(shares)

        if card:
            seat, name, began, action = card
            if seat is not None:
                if name == _SOUL or name.startswith(_SOUL + "+"):
                    consider(haunt.get(seat, 0), {seat: 1})
                amounts = saved(key, seat, began, action, i)
                consider(size if size in amounts else max(amounts), {seat: 1})
            consider(in_poison, poison)
        else:
            following = _after(ahead.turn_end, i)
            ended = (side is not None and side[1:] == ("side1", "Enemy") and play < side[0]
                     or following is not None and seq[following].get("k") == "side1")
            if in_demise == size and ended:
                return credit(e, took, demise, "no source fits")
            if in_poison == size:
                return credit(e, took, poison, "no source fits")
            if in_demise == size:
                return credit(e, took, demise, "no source fits")
            consider(in_demise, demise)
            consider(in_poison, poison)
        if fits:
            only = {tuple(seat for seat, share in shares.items() if share) for shares in fits}
            if len(fits) == 1:
                return credit(e, took, fits[0], "no source fits")
            if len(only) == 1:
                seats = only.pop()
                if len(seats) == 1 and seats[0] is not None:
                    return credit(e, took, {seats[0]: 1}, "")
            return credit(e, took, None, "more than one source fits")
        if len(larger) == 1:
            return credit(e, took, larger[0], "no source fits")
        credit(e, took, None, "more than one source fits" if larger else "no source fits")

    for i, e in enumerate(seq):
        kind = e.get("k")
        a = _args(e)
        if kind == "pow":
            power = a.get("p")
            d, n = _amount(a.get("d")), _amount(a.get("n"))
            seat = _seat(a.get("sourceSlot"), slots)
            if a.get("c") == PLAYER:
                target = _seat(a.get("targetSlot"), slots)
                if target is None:
                    continue
                if power == _HAUNT:
                    haunt[target] = n
                elif power == _ENVENOM:
                    envenom[target] = n
                elif power == _WAVE:
                    (wave.add if n > 0 else wave.discard)(target)
                elif power == _CONCOCT and slots > 1:
                    _restack(concoct.setdefault(target, {}), d, n, {seat: Fraction(d)})
                continue
            key = _creature(a, "c")
            if power == _STRANGLE:
                if seat is not None:
                    set_strangle(key, seat, i, n)
                continue
            power = _STACK_OF.get(_text(power))
            if power is None:
                continue
            gain = {seat: Fraction(d)}
            if power == "poison" and d > 0 and seat is not None and not a.get("card"):
                gain = concocted(a, key, seat, d) or gain
            if d > 0 and a.get("card") == _MISERY:
                action = _id(a.get("action"))
                if action is not None:
                    if action not in frozen:
                        gain = {None: Fraction(d)}
                    elif frozen[action][0] != key:
                        gain = _copied(frozen[action][1][power], d, seat)
                else:
                    n_play = bisect_left(ahead.miseries, (i,))
                    source = ahead.miseries[n_play][1] if n_play < len(ahead.miseries) else None
                    if source is None:
                        gain = {None: Fraction(d)}
                    elif source != key:
                        gain = _copied(stacks.get((source, power)), d, seat)
            _restack(stacks.setdefault((key, power), {}), d, n, gain)
        elif kind == "action0":
            play = i
            action, target = _id(a.get("id")), _id(a.get("targetId"))
            if target is not None and ahead.plays.get(action, (None, None))[1] == _MISERY:
                frozen[action] = (target, {k: dict(stacks.get((target, k), {})) for k in _STACKS})
        elif kind == "play1":
            play = i
        elif kind in ("side0", "side1"):
            side = (i, kind, a.get("side"))
            if kind == "side1" and a.get("side") == "Enemy":
                concoct.clear()  # Concoct ends with the enemies' turn, and nothing logs it going
                for key, seats in strangle.items():
                    for seat in seats:
                        set_strangle(key, seat, i, 0)
            elif kind == "side1" and a.get("side") == "Player":
                wave.clear()  # Corrosive Wave ends with its owner's turn, extra turns too; not logged either
        elif kind == "snap":
            players = a.get("you")
            for p in players if type(players) is list else ():
                relics = p.get("relics") if type(p) is dict else None
                if type(relics) is list and any(type(r) is dict and r.get("id") == _SKULL for r in relics):
                    skulls.add(_seat(p.get("slot"), slots))
            creatures = a.get("creatures")
            for c in creatures if type(creatures) is list else ():
                if type(c) is not dict or c.get("you") or type(c.get("pow")) is not dict:
                    continue
                key = _id(c.get("combatId"))
                if key is None:
                    key = _text(c.get("c"))
                for name, power in _STACKS.items():
                    shown = _amount(c["pow"].get(power))
                    stack = stacks.get((key, name))
                    if stack is None and not shown:
                        continue
                    stack = stacks.setdefault((key, name), {})
                    if not shown:
                        stack.clear()
                    elif sum(stack.values()) != shown:
                        stack.clear()
                        stack[None] = Fraction(shown)
                if not c["pow"].get(_STRANGLE):
                    for seat in strangle.get(key, {}):
                        set_strangle(key, seat, i, 0)
        elif kind == "hit":
            if (a.get("t") != PLAYER and _amount(a.get("unb")) > 0 and _dealer_seat(a, slots) is None
                    and reading.causes.get(ref(e)) in COUNTED):
                hit(i, e, a)
        elif kind == "hp" and a.get("c") != PLAYER:
            poisoned = None
            key = _creature(a, "c")
            hp_left[key] = a.get("hp")
            cause = reading.causes.get(ref(e))
            lost = -_amount(a.get("d"))
            if lost <= 0 or cause not in ("doom", "judgement", "unknown"):
                continue
            if cause == "doom":
                credit(e, lost, stacks.get((key, "doom")), "no doom stack")
            elif cause == "judgement":
                played = ahead.plays.get(_id(a.get("action")))
                if not played or played[1] != _JUDGEMENT:
                    j = _after(ahead.play1, i)
                    later = _args(seq[j]) if j is not None else {}
                    played = ((_seat(later.get("sourceSlot"), slots),)
                              if later.get("card") == _JUDGEMENT else (None,))
                credit(e, lost, None if played[0] is None else {played[0]: 1}, "no Judgement play")
            else:
                found = ahead.resolved.get((key, lost), [])
                near = []
                for n in range(bisect_left(found, (i,)) - 1, -1, -1):
                    j, damage, seat = found[n]
                    if j < i - _RESOLVED:
                        break
                    if damage not in ahead.logged and j not in spent:
                        near.append((j, seat))
                seats = {seat for _, seat in near}
                seat = seats.pop() if len(seats) == 1 else None
                if seat is not None:
                    spent.add(near[0][0])
                credit(e, lost, None if seat is None else {seat: 1}, "no recorded cause")

    out = [int(share) for share in total]
    for seat in sorted(range(slots), key=lambda s: (out[s] - total[s], s))[:int(sum(total)) - sum(out)]:
        out[seat] += 1
    return out, nobody
