"""Why each enemy lost HP: the one reading of what counts as damage the players dealt.

derive_telemetry.py, and the Lambda's measured.py, records.py and showcase.py, all ask
here, so their numbers can't disagree. An event log says what happened to every creature's
HP, not all of which is damage: allies are listed beside the enemies, a dead body can be
set to a billion HP and still be hit, and the game can remove HP on its own.

    causes(events) -> {q: cause}     one fight's events, in order
    read(events)   -> Reading(causes, is_ally(key, name), undone, touched)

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

Stdlib only: this ships in the Lambda beside derive_telemetry.py.
"""

from typing import NamedTuple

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


def read(events):
    """The Reading of one fight's events in order, up to its `fight1`."""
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
        out[ref(e)] = cause
    return Reading(out, is_ally, undone, touched)


def causes(events):
    """{q: cause} for one fight's events in order: every non-player HP loss and every hit on one."""
    return read(events).causes
