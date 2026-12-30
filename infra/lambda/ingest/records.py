"""The largest-of-the-run numbers and win badges a run page shows (FB-44, FB-51, FB-64).

Worked out once, when a run is ingested, from the mod's event log and the game's own
.run file, and stored on the run record (run.records, run.badges) so the page needs no
second file. tools/export_run_records.py reads the owner's local files with the same
functions for the local preview.

The log's own turn number `t` is one number for the whole table, so turn records are grouped by each
player's own turn (seat_turns): extra turns, an opening block logged before turn 1 and energy logged
between turns would otherwise land in the wrong one.

A turn's damage is everything the player caused: own hits and pet hits (HP + Block + overkill),
and the HP removed by Poison, Doom, Demise, Haunt, Strangle, Judgement and other losses no dealer
is named for (a hit the log shows only by its receipt is one of those). In a solo run all of those are the player's; in multiplayer fight_hp.owners() says
whose each one was, in exact shares that are added up per turn and rounded once.

Nothing is guessed: a number the log cannot give stays None and the page says "not recorded".
Badges are never worked out from stats; a run whose file carries none has none.
"""
from collections import Counter, defaultdict
from fractions import Fraction
from math import floor

from measured import dt, party_fights, read_final, turn_edge  # derive_telemetry, loaded the way measured.py loads it

# Events about the player in `targetSlot` (the rest name their player first in `sourceSlot`).
_TARGETED = frozenset(("erese", "turn0", "extra", "energy+", "draw1"))


def _slot(a):
    """The player a logged event belongs to. Older logs carry no slot: one player."""
    for key in ("sourceSlot", "targetSlot"):
        if a.get(key) is not None:
            return a[key]
    return 0


def _seatless_party(events):
    """Several players in the snapshots and no seat on any event: whose turn is whose can't be told."""
    party = False
    for e in events:
        a = e.get("a") or {}
        if a.get("sourceSlot") is not None or a.get("targetSlot") is not None:
            return False
        if not party and e["k"] == "snap":
            party = sum(1 for c in a.get("creatures") or [] if c.get("you")) > 1
    return party


def _solo(events):
    """One player at the table: no second seat on any event or snapshot."""
    for e in events:
        a = e.get("a") or {}
        if a.get("sourceSlot") or a.get("targetSlot"):
            return False
        if e["k"] == "snap" and sum(1 for c in a.get("creatures") or [] if c.get("you")) > 1:
            return False
    return True


def seat_turns(events, slot):
    """One walk of the log for one player: (view, back).

    view[i] is (fight, turn, open) for events[i]: the player's own turn number, and whether that turn is
    open (turn_edge), which is when gained energy can be used. A block gained between two fights belongs
    to turn 1 of the next one. back is the set of (fight, turn) a player took back, as far as the turn
    numbers and energy levels show it (fight_hp.py reads the rest from HP)."""
    solo = _solo(events)
    gains = any(e["k"] == "action0" for e in events)  # older logs record no energy gains
    view, back, held = [], set(), []
    turn, seen, reset = 1, 0, 0  # the turn now, the highest so far, the last energy reset's
    reset_q = None               # the last reset's event number: a copy of that event is no second reset
    over = opened = False
    level = None                 # energy left, while it is known
    pending = 0                  # how far energy+ levels ran below level + gain: a payment not logged yet
    for i, e in enumerate(events):
        a, k, fight = e["a"], e["k"], e["f"]
        if k == "fight0":
            for j in held:
                view[j] = (fight, 1, False)
            held.clear()
            turn, seen, reset, over, opened, level = 1, 0, 0, False, False, None
            reset_q = None
        elif k == "fight1":
            over = True
        if over and k == "blk" and a.get("c") == "P" and a.get("playerTurn") in (None, 1):
            held.append(i)  # stays in this fight if no other one starts
            view.append((fight, turn, False))
            continue
        mine = (a.get("targetSlot", 0) if k in _TARGETED else _slot(a)) == slot
        if k == "erese" and mine and e.get("q") is not None:
            if e["q"] == reset_q:
                view.append((fight, turn, opened))
                continue
            reset_q = e["q"]
        number = None
        if k == "side1":
            if a.get("side") == "Player":
                # Solo only: in a party this event carries everybody's energy added up.
                if solo and opened and level is not None and (a.get("energy") or 0) > level:
                    back.add((fight, turn))
            else:
                # The number when nothing below says. An ally's extra turn brings a second enemy side
                # before this player's next reset, so it counts from the highest number seen.
                turn = seen + 1 if seen else turn + 1
        elif not over:
            if k == "side0":
                if solo and a.get("side") != "Enemy":
                    number = a.get("turn") or e["t"]
            elif mine:
                if k in ("erese", "turn0", "extra"):
                    number = a.get("turn")
                elif k in ("play1", "energy+", "draw1") \
                        or k == "blk" and a.get("c") == "P" and a.get("targetSlot") in (None, slot):
                    # A block's playerTurn is the receiver's turn number, not the giver's.
                    number = a.get("playerTurn")
        if number:
            # Extra turns count up too, so a lower number or a second reset of a turn is a take-back.
            if number < seen or (k == "erese" and number <= reset):
                back.update((fight, t) for t in range(number, seen + 1))
                seen = number
            turn, seen = number, max(seen, number)
            if k == "erese":
                reset = number
        edge = turn_edge(k, a)
        if edge and edge[1] in (None, slot):
            opened = edge[0] and not over
        if k == "erese" and mine:
            level = None
        elif opened and mine:
            now = a.get("energy")
            if k == "turn0":
                level, pending = now if gains else None, 0
            elif level is not None and k in ("eps", "energy+"):
                n = a.get("n") or 0
                if now is None:
                    level = None
                elif k == "energy+":
                    # Some gains are logged before the payment that triggers them.
                    pending += now - (level + n)
                    level = now
                    if pending > 0:  # energy came back with nothing logged
                        back.add((fight, turn))
                        pending = 0
                else:
                    if now - (level - n) + min(pending, 0) > 0:  # energy came back with nothing logged
                        back.add((fight, turn))
                    level, pending = now, 0
        view.append((fight, turn, opened))
    return view, back


# What a turn's damage is made of, in the order the page lists it.
PARTS = ("own", "pet", "doom", "poison", "other")


def _party_size(events):
    """Seats at the table, for fight_hp.owners()."""
    size = 1
    for e in events:
        a = e.get("a") or {}
        if e["k"] == "fight0":
            n = a.get("damageSlots")
            size = max(size, n if type(n) is int and 2 <= n <= 8 else 1)
        elif e["k"] == "snap":
            size = max(size, sum(1 for c in a.get("creatures") or [] if c.get("you")))
        for key in ("sourceSlot", "targetSlot", "petOwnerSlot"):
            n = a.get(key)
            if type(n) is int and size <= n < 8:
                size = n + 1
    return size


def read_damage(events):
    """(causes, touched, split, receipts): measured.read_fights plus, for every counted loss no seat is
    named for, fight_hp.owners()'s exact split of it, and the hits only a receipt shows."""
    slots = 1 if _solo(events) else _party_size(events)
    cause, touched, split, receipts = {}, set(), {}, set()
    for fight_events in party_fights(events):
        reading = dt.fight_hp.read(fight_events, receipts)
        cause.update(reading.causes)
        touched.update((fight_events[0].get("f"), turn) for turn in reading.touched)
        dt.fight_hp.owners(fight_events, reading, slots, split)
    return cause, touched, split, receipts


def _poison_ticks(events):
    """Indexes of the hits with no dealer that the log itself shows were Poison ticks, whatever the
    stacks say (creatures of one name share a stack in logs with no ids, so it can be lost). The game
    deals a tick's whole stack, then takes 1 off a survivor: the hit is followed by Poison -1 leaving
    one less than it dealt. A tick that kills takes nothing off: it lands as the enemies' turn starts,
    before any card, for the Poison the log showed on that creature."""
    out, shown, left, pending = set(), {}, {}, {}
    starting = False  # the enemies' turn has begun and no card was played since
    creature = dt.fight_hp._creature
    for i, e in enumerate(events):
        a, k = e.get("a") or {}, e.get("k")
        if k == "fight0":
            shown, left, pending, starting = {}, {}, {}, False
        elif k == "side0":
            starting = a.get("side") == "Enemy"
        elif k == "play1":
            starting = False
        elif k == "snap":
            held = defaultdict(set)
            for c in a.get("creatures") or []:
                if not c.get("you"):
                    key = c.get("combatId")
                    held[c.get("c") if key is None else key].add((c.get("pow") or {}).get("POWER.POISON_POWER"))
            shown.update(held)
        elif k == "hp" and a.get("c") != "P":
            key = creature(a, "c")
            left[key] = a.get("hp")
            pending.pop(key, None)
        elif k == "pow" and a.get("p") == "POWER.POISON_POWER" and a.get("c") != "P":
            key = creature(a, "c")
            hit = pending.pop(key, None)
            if hit and a.get("d") == -1 and a.get("sourceSlot") is None and a.get("n") == hit[1] - 1:
                out.add(hit[0])
            shown.setdefault(key, set()).add(a.get("n"))
        elif k == "hit" and a.get("t") != "P":
            key = creature(a, "t")
            pending.pop(key, None)
            unb = a.get("unb")
            if a.get("by") or a.get("blk") or not unb:
                continue
            pending[key] = i, unb
            over = a.get("ovk") or 0
            if starting and (over or left.get(key) == 0) and unb + over in shown.get(key, ()):
                out.add(i)
    return out


def _passive_turns(events, view, slot):
    """{event index: (fight, turn)} where damage with no dealer belongs to another turn than the view's.
    Between the enemies' turn end and the next side or energy reset it belongs to the player turn that
    just ended (Demise), though the turn number has already moved on. A dead player has no turns of
    their own, so each new round of the table counts as the next one."""
    out, ended = {}, None
    fight_now, last, dead = None, 1, False  # the player's last turn, and whether they are down
    for i, (e, (fight, turn, _)) in enumerate(zip(events, view)):
        k, a = e["k"], e.get("a") or {}
        if fight != fight_now:
            fight_now, last, dead = fight, 1, False
        if k in ("side0", "erese", "fight0"):
            ended = None
        elif k == "side1" and a.get("side") == "Enemy" and i and view[i - 1][0] == fight:
            ended = ended or view[i - 1][:2]
        if k in ("turn0", "erese") and a.get("targetSlot", 0) == slot:
            last, dead = turn, False
        elif k == "hp" and a.get("c") == "P" and a.get("targetSlot", 0) == slot:
            dead = a.get("hp") == 0
        elif k == "side0" and a.get("side") != "Enemy" and dead:
            last += 1
        if dead:
            out[i] = fight, last
        elif ended and ended[0] == fight:
            out[i] = ended
    return out


def _whole(value):
    return floor(value + Fraction(1, 2))


def _parts(amounts, n):
    """The nonzero parts of a turn in whole numbers that add up to `n`, by the largest remainders."""
    out = {name: floor(amounts.get(name, 0)) for name in PARTS}
    order = sorted(PARTS, key=lambda name: (out[name] - amounts.get(name, 0), PARTS.index(name)))
    for name in order[:n - sum(out.values())]:
        out[name] += 1
    return {name: out[name] for name in PARTS if out[name]}


def _own_turns(events, view, touched):
    """fight_hp's taken-back turns, keyed by the logged (fight, turn), as the player's own turns."""
    windows = any(opened for _, _, opened in view)  # a log with no turn0 has none: map every event
    return {(f, t) for e, (f, t, opened) in zip(events, view)
            if (opened or not windows) and (e["f"], e["t"]) in touched}


def records(log, slot, timeline=None, *, log_health=None, final=None, reading=None):
    """Largest-of-the-run numbers for one player's slot, from one run's event log (None when
    the log has no event that may be public). In a solo run, turns a player took back are left out
    of the log first (measured.read_final, which `timeline`'s turn counts settle ties for), so the
    turns that replaced them count like any other. A fight that can't be settled gives no turn record,
    largest hit or most overkill, and the run totals it could overstate are None. A record is left
    out (None) when such a fight could beat it: any of its turns or hits, as logged with the undone
    plays included (an upper bound on what stood), is higher than the best settled one. A tie keeps
    the record. `final` is read_final's result for this log, when the caller has it, and `reading`
    is (events, read_damage(events)), used when those are the very events read here."""
    # Attempts the player quit and replayed are for private study: never part of a record.
    final = final or read_final(log, timeline, log_health)
    ev = final.projected.get("log") or []
    if not ev:
        return None  # nothing public to read (a log of only abandoned attempts): no records, like no log
    kinds = {e["k"] for e in ev}
    count = len(ev)
    solved, unsure = set(), set()   # fight numbers with an undo left out, and of fights not settled
    solo = _solo(ev)
    if solo:
        ev, solved, unsure = final.events, final.solved, final.unsure
    # What this log can say. `action0` and `damageCalc` arrived with the card-attributed hits,
    # `energy+` events and sourceSlot; a log without them cannot name the card or count gained energy.
    new_mod = "action0" in kinds
    has_ovk = any(e["k"] == "hit" and "ovk" in e["a"] for e in ev)
    has_card_hits = any(e["k"] == "hit" and "card" in e["a"] for e in ev)
    encounters = {}
    for e in ev:
        if e["k"] == "fight0":
            encounters[e["f"]] = (e["a"].get("enc") or "").replace("ENCOUNTER.", "")

    # fight_hp.py's reading of every hit on a creature, and the turns a player took back: those
    # give no turn records, since the log holds both versions of them.
    cause, touched, split, receipts = reading[1] if reading and reading[0] is ev else read_damage(ev)
    raw_touched = set(touched)

    plays = defaultdict(set)      # (fight, turn) -> cards played by hand
    played = set()                # ((fight, turn), card instance) of every play logged
    paid = []                     # (((fight, turn), card instance), event) of every payment for a card
    indexed = False               # whether this log's plays carry playIndex
    dmg = defaultdict(Counter)    # (fight, turn) -> {part: damage, overkill included}
    ovk = defaultdict(int)
    unowned = defaultdict(int)    # (fight, turn) -> damage that may be this player's: nobody can be named
    blk = defaultdict(int)
    start = {}                    # (fight, turn) -> energy the turn opened with
    cards = defaultdict(int)      # (fight, turn) -> energy gained by cards and relics
    held = defaultdict(int)       # (fight, turn) -> the most energy it reached, undone gains included
    hit_bound = over_bound = 0    # the largest card hit and overkill logged in an unsettled fight
    best_hit = None
    best_over = None              # the most overkill one hit carried past an enemy's last HP
    over_total = 0
    blk_total = 0
    # With no way to tell the seats apart, no seat gets turn records.
    seatless = _seatless_party(ev)
    view, ended = (), {}
    if not seatless:
        view, back = seat_turns(ev, slot)
        touched = back | _own_turns(ev, view, touched)
        # A settled fight's log holds one version of every turn: none is left out.
        touched = {key for key in touched if key[0] not in solved}
        ended = _passive_turns(ev, view, slot)
        # An undone Doom turn has no open event to map it by.
        touched |= {key for i, key in ended.items()
                    if key[0] not in solved and (ev[i]["f"], ev[i]["t"]) in raw_touched}
    # An unsettled fight's undone turns can't be told from the rest: none of its turns is a record.
    touched = set(touched) | {(e["f"], turn) for e, (_, turn, _) in zip(ev, view) if e["f"] in unsure} \
        | {(e["f"], e["t"]) for e in ev if e["f"] in unsure}
    pet_over_unsure = False
    ticks = _poison_ticks(ev)
    for i, (e, (fight, turn, opened)) in enumerate(zip(ev, view)):
        a, k = e["a"], e["k"]
        key = (fight, turn)
        # A pet's hit, and damage no dealer is named for. A hit is read off its `hit` event; `hp`
        # only for a loss with no hit (Doom, Judgement, unexplained), so a Poison tick counts once.
        by = a.get("by") if k == "hit" else None
        if k == "hit" and by != "P" and a.get("t") != "P" or k == "hp" and a.get("c") != "P":
            ref = dt.fight_hp.ref(e)
            why = cause.get(ref)
            if k == "hit" and why in dt.COUNTED:
                amount = a.get("unb") or 0
            elif k == "hp" and (why in ("doom", "judgement", "unknown") or ref in receipts):
                amount = max(0, -(a.get("d") or 0))
            else:
                continue
            seat = a.get("sourceSlot")
            seat = a.get("petOwnerSlot") if seat is None else seat
            at = key
            if by:  # a pet: HP, Block and overkill, like the player's own hit
                over = a.get("ovk") or 0
                amount = (a.get("total") or 0) + over
                part = "pet"
                mine = amount if solo or seat == slot else 0
                lost = 0 if solo or seat is not None else amount
                if mine:
                    ovk[at] += over
                    over_total += over  # like an own hit's: an unsettled fight's drops the total below
                pet_over_unsure = pet_over_unsure or bool(over and (lost or mine and fight in unsure))
            else:
                at = ended.get(i, key)
                shares, lost, poisoned = split.get(ref, ({}, amount, False))
                part = "doom" if why == "doom" else "poison" if poisoned or i in ticks else "other"
                if seat is not None:
                    mine, lost = amount if seat == slot else 0, 0
                elif solo:
                    mine, lost = amount, 0
                else:
                    mine = shares.get(slot, 0)
            if mine:
                dmg[at][part] += mine
            if lost:
                unowned[at] += lost
        elif k == "play1" and _slot(a) == slot:
            indexed = indexed or "playIndex" in a
            if a.get("instance") is not None:
                played.add((key, a["instance"]))
            if a.get("auto") is not False:
                continue
            # `playIndex` 0 is the play made by hand, so one card played twice counts twice.
            # Older logs have no index: each card instance counts once.
            if "playIndex" not in a:
                plays[key].add(a.get("instance") if a.get("instance") is not None
                          else ("q", dt.fight_hp.ref(e)))
            elif a["playIndex"] == 0:
                plays[key].add(("q", dt.fight_hp.ref(e)))
        elif k == "eps" and a.get("card") and a.get("instance") is not None and _slot(a) == slot:
            paid.append(((key, a["instance"]), e))
        elif k == "hit" and a.get("by") == "P" and a.get("t") != "P" \
                and cause.get(dt.fight_hp.ref(e), "hit") in dt.COUNTED and _slot(a) == slot:
            n = a.get("total") or 0
            over = a.get("ovk") or 0
            # A turn's damage is what its hits swung for: dealt (capped by an enemy's HP left) plus
            # overkill, the same way the largest hit counts. Without overkill a one-shot turn would
            # be capped by the enemies' HP.
            dmg[key]["own"] += n + over
            ovk[key] += over
            if fight in unsure and a.get("card"):
                hit_bound, over_bound = max(hit_bound, n + over), max(over_bound, over)
            if key in touched or fight in unsure:
                over_total += over
                continue
            # A card's hit only: what a power, orb or Osty hits for is not a card. The hit is
            # what the card swung for, overkill included; `dealt` is what it actually took off.
            if a.get("card") and (best_hit is None or n + over > best_hit["n"]):
                best_hit = {"n": n + over, "dealt": n, "overkill": over, "card": a.get("card") or None,
                            "enemy": a.get("t"), "fight": fight, "turn": turn, "enc": encounters.get(fight)}
            over_total += over     # every hit of ours counts toward the run total, card or not
            if a.get("card") and over > (best_over["n"] if best_over else 0):
                best_over = {"n": over, "dealt": n, "card": a.get("card") or None, "enemy": a.get("t"),
                             "fight": fight, "turn": turn, "enc": encounters.get(fight)}
        elif k == "blk" and a.get("c") == "P" and _slot(a) == slot:
            blk[key] += a.get("n") or 0
            blk_total += a.get("n") or 0
        elif k == "turn0" and a.get("targetSlot", 0) == slot:
            start[key] = a.get("energy")
            cards.pop(key, None)   # energy gained before this is already in `energy`
            held[key] = max(held[key], start[key] or 0)
        elif k == "energy+" and opened and a.get("targetSlot", 0) == slot:
            cards[key] += a.get("n") or 0
            held[key] = max(held[key], (start.get(key) or 0) + cards[key])

    if indexed:
        # A card paid for whose play never reached the log was still played by hand.
        for card, e in paid:
            if card not in played:
                plays[card[0]].add(("q", dt.fight_hp.ref(e)))

    def reach(table):
        """The highest value a turn of an unsettled fight has in `table`."""
        return max((v for k, v in table.items() if k[0] in unsure), default=0)

    def top(table, extra=None, bound=0):
        bound = max(bound, reach(table))
        table = {k: v for k, v in table.items() if k not in touched}
        if not table:
            return None
        key = max(table, key=lambda x: table[x])
        if bound > table[key]:
            return None
        row = {"n": table[key], "fight": key[0], "turn": key[1], "enc": encounters.get(key[0])}
        if extra:
            row.update(extra(key))
        return row

    energy = None
    keys = (set(start) | set(cards)) - touched
    if new_mod and keys:
        best = max(keys, key=lambda x: (start.get(x) or 0) + cards.get(x, 0))
        n = (start.get(best) or 0) + cards.get(best, 0)
        if reach(held) <= n:
            energy = {"n": n, "start": start.get(best) or 0, "fromCards": cards.get(best, 0),
                      "fight": best[0], "turn": best[1], "enc": encounters.get(best[0])}
            by_cards = max(keys, key=lambda x: cards.get(x, 0))
            if reach(cards) <= cards.get(by_cards, 0):
                energy["mostFromCards"] = {"n": cards.get(by_cards, 0), "fight": by_cards[0], "turn": by_cards[1],
                                           "enc": encounters.get(by_cards[0])}
    if best_hit and hit_bound > best_hit["n"]:
        best_hit = None
    if best_over and over_bound > best_over["n"]:
        best_over = None
    damage = {k: _whole(sum(v.values())) for k, v in dmg.items()}
    # Damage nobody can be named for could be this player's: a turn it could lift past the best one
    # leaves the peak, and its size, unknown.
    doubt = max((_whole(sum(dmg.get(k, {}).values()) + v) for k, v in unowned.items()
                 if k not in touched or k[0] in unsure), default=0)

    def made_of(key):
        found = {"parts": _parts(dmg[key], damage[key])}
        if has_ovk:
            found.update(dealt=damage[key] - ovk[key], overkill=ovk[key])
        return found

    # A total over a fight that could not be settled might count block or overkill that was undone.
    left = [e for e in ev if e["f"] in unsure]
    block_unsure = any(e["k"] == "blk" and e["a"].get("c") == "P" and _slot(e["a"]) == slot for e in left)
    over_unsure = pet_over_unsure or any(
        e["k"] == "hit" and e["a"].get("by") == "P" and e["a"].get("t") != "P" and e["a"].get("ovk") for e in left)
    return {
        "cardsInTurn": top({k: len(v) for k, v in plays.items()}),
        "damageInTurn": top(damage, made_of, doubt),
        "blockInTurn": top(blk),
        "blockTotal": blk_total if blk and not block_unsure else None,
        "largestHit": best_hit if has_card_hits else None,
        # Only logs from a mod that records `ovk` can say; an older one has no overkill to show.
        "mostOverkill": best_over,
        "overkillTotal": over_total if has_ovk and not seatless and not over_unsure else None,
        "energyInTurn": energy,
        "events": count, "truncated": bool(log.get("truncated")),
        "attributed": bool(new_mod and has_card_hits),
    }


def badges(player: dict) -> list | None:
    """The badges the game posted for this player: id and rarity only (the names, text
    and art are the game's, held in the site's catalog). None when the .run file has no
    badge list at all, which is different from an empty one."""
    if not isinstance(player, dict) or not isinstance(player.get("badges"), list):
        return None
    return [{"id": b["id"], "rarity": b["rarity"]} for b in player["badges"]
            if isinstance(b, dict) and isinstance(b.get("id"), str) and isinstance(b.get("rarity"), str)]
