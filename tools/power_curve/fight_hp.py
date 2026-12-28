"""Why each enemy lost HP: the one reading of what counts as damage the players dealt.

derive_telemetry.py, and the Lambda's measured.py, records.py and showcase.py, all ask
here, so their numbers can't disagree. An event log says what happened to every creature's
HP, not all of which is damage: allies are listed beside the enemies, a dead body can be
set to a billion HP and still be hit, and the game can remove HP on its own.

    causes(events) -> {q: cause}     one fight's events, in order
    read(events)   -> (causes, is_ally(key, name))

Every HP loss of a creature that isn't the player and every hit on one gets a cause.
Those in COUNTED are damage the players dealt:

    hit        a hit (or its receipt) accounts for it
    doom       a `doom` event names the creature right after
    judgement  the Judgement card is played right after
    unknown    nothing explains it: counted, because nothing proves it shouldn't be

The rest are not:

    ally   the creature fights on the players' side
    dead   its HP has gone to the game's "infinite" value: the body stays, the enemy doesn't
    left   it went to 0 untouched right after another enemy died (a minion leaving with its leader)
    bomb   Living Fog's bomb blowing itself up
    coat   set to exactly 1 HP with no hit (the Fur Coat relic)

Stdlib only: this ships in the Lambda beside derive_telemetry.py.
"""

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


def _unexplained(seq, i, name, size, hp, is_ally_name):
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
        if x.get("k") == "doom" and name in ((x.get("a") or {}).get("c") or []):
            return "doom"
    for x in seq[i:i + _JUDGED]:
        if x.get("k") == "play1":
            if (x.get("a") or {}).get("card") == "CARD.JUDGEMENT":
                return "judgement"
            break
    for x in seq[max(0, i - _LEADER):i]:
        if x.get("k") == "die":
            other = (x.get("a") or {}).get("c")
            if other != name and other != PLAYER and not is_ally_name(other):
                return "left"
    return "bomb" if str(name).startswith("bomb") else "unknown"


def read(events):
    """(causes, is_ally) for one fight's events in order, up to its `fight1`."""
    seq = []       # the events a cause is read from: "right after" counts positions here
    work = []      # (position, kind, event, args) of what bears on a creature other than the player
    friends, foes, moves, placeholder = set(), set(), {}, set()
    for e in events:
        kind = e.get("k")
        if kind not in _KINDS:
            if kind == "fight1":
                break
            continue
        if kind == "hp":
            a = e.get("a") or {}
            if a.get("c") != PLAYER:
                work.append((len(seq), kind, e, a))
        elif kind == "hit":
            a = e.get("a") or {}
            if a.get("t") != PLAYER:
                work.append((len(seq), kind, e, a))
                side = a.get("enemy")
                if side is True:
                    foes.add(a.get("targetId", a.get("t")))
                elif side is False:
                    friends.add(a.get("targetId", a.get("t")))
        elif kind == "snap":
            a = e.get("a") or {}
            work.append((len(seq), kind, e, a))
            for c in a.get("creatures") or []:
                if c.get("you"):
                    continue
                key = c.get("combatId", c.get("c"))
                moves.setdefault(key, set()).add(c.get("move"))
                if PET_HP <= (c.get("max") or 0) < HP_SENTINEL:
                    placeholder.add(key)
        seq.append(e)
    is_ally = _allies(friends, foes, moves, placeholder)
    out = {}
    losses = []    # [size, position in seq, event, cause or None, HP left, name]
    waiting = {}   # creature key -> its losses no hit has been matched to yet
    dead = set()
    for i, kind, e, a in work:
        if kind == "hp":
            name = a.get("c")
            key = a.get("targetId", name)
            delta, hp = a.get("d") or 0, a.get("hp") or 0
            if hp >= HP_SENTINEL:
                dead.add(key)
            if delta >= 0 or delta <= -HP_SENTINEL:
                continue
            cause = "ally" if is_ally(key, name) else "dead" if key in dead else None
            loss = [-delta, i, e, cause, hp, name]
            losses.append(loss)
            waiting.setdefault(key, []).append(loss)
        elif kind == "hit":
            name = a.get("t")
            key = a.get("targetId", name)
            took, match = a.get("unb") or 0, None
            unmatched = waiting.get(key)
            if took > 0 and unmatched:
                for j in range(len(unmatched) - 1, -1, -1):  # the newest loss of the same size
                    if unmatched[j][0] == took:
                        match = unmatched.pop(j)
                        break
            if match:
                match[3] = match[3] or "hit"
                out[ref(e)] = match[3]
            else:
                out[ref(e)] = "ally" if is_ally(key, name) else "dead" if key in dead else "hit"
        else:
            for c in a.get("creatures") or []:
                if not c.get("you") and ((c.get("hp") or 0) >= HP_SENTINEL or (c.get("max") or 0) >= HP_SENTINEL):
                    dead.add(c.get("combatId", c.get("c")))
    ally_names = None

    def is_ally_name(name):
        nonlocal ally_names
        if ally_names is None:  # a death carries a name only
            ally_names = set()
            for x in seq:
                a = x.get("a") or {}
                if x.get("k") in ("hp", "hit"):
                    n = a.get("c" if x.get("k") == "hp" else "t")
                    if is_ally(a.get("targetId", n), n):
                        ally_names.add(n)
                elif x.get("k") == "snap":
                    ally_names.update(c.get("c") for c in a.get("creatures") or []
                                      if not c.get("you") and is_ally(c.get("combatId", c.get("c")), c.get("c")))
        return name in ally_names

    for size, i, e, cause, hp, name in losses:
        out[ref(e)] = cause or _unexplained(seq, i, name, size, hp, is_ally_name)
    return out, is_ally


def causes(events):
    """{q: cause} for one fight's events in order: every non-player HP loss and every hit on one."""
    return read(events)[0]
