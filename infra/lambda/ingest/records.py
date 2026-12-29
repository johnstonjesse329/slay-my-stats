"""The largest-of-the-run numbers and win badges a run page shows (FB-44, FB-51, FB-64).

Worked out once, when a run is ingested, from the mod's event log and the game's own
.run file, and stored on the run record (run.records, run.badges) so the page needs no
second file. tools/export_run_records.py reads the owner's local files with the same
functions for the local preview.

The log's own turn number `t` is one number for the whole table, so turn records are grouped by each
player's own turn (seat_turns): extra turns, an opening block logged before turn 1 and energy logged
between turns would otherwise land in the wrong one.

Nothing is guessed: a number the log cannot give stays None and the page says "not recorded".
Badges are never worked out from stats; a run whose file carries none has none.
"""
from collections import defaultdict

from measured import dt, read_final, read_fights, turn_edge  # derive_telemetry, loaded the way measured.py loads it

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


def _own_turns(events, view, touched):
    """fight_hp's taken-back turns, keyed by the logged (fight, turn), as the player's own turns."""
    windows = any(opened for _, _, opened in view)  # a log with no turn0 has none: map every event
    return {(f, t) for e, (f, t, opened) in zip(events, view)
            if (opened or not windows) and (e["f"], e["t"]) in touched}


def records(log, slot, timeline=None, *, log_health=None, final=None):
    """Largest-of-the-run numbers for one player's slot, from one run's event log (None when
    the log has no event that may be public). In a solo run, turns a player took back are left out
    of the log first (measured.read_final, which `timeline`'s turn counts settle ties for), so the
    turns that replaced them count like any other. A fight that can't be settled gives no turn record,
    largest hit or most overkill, and the run totals it could overstate are None. A record is left
    out (None) when such a fight could beat it: any of its turns or hits, as logged with the undone
    plays included (an upper bound on what stood), is higher than the best settled one. A tie keeps
    the record. `final` is read_final's result for this log, when the caller has it."""
    # Attempts the player quit and replayed are for private study: never part of a record.
    final = final or read_final(log, timeline, log_health)
    ev = final.projected.get("log") or []
    if not ev:
        return None  # nothing public to read (a log of only abandoned attempts): no records, like no log
    kinds = {e["k"] for e in ev}
    count = len(ev)
    solved, unsure = set(), set()   # fight numbers with an undo left out, and of fights not settled
    if _solo(ev):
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
    cause, touched = read_fights(ev)

    plays = defaultdict(set)      # (fight, turn) -> cards played by hand
    played = set()                # ((fight, turn), card instance) of every play logged
    paid = []                     # (((fight, turn), card instance), event) of every payment for a card
    indexed = False               # whether this log's plays carry playIndex
    dmg = defaultdict(int)        # (fight, turn) -> dealt + overkill
    dealt = defaultdict(int)
    ovk = defaultdict(int)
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
    view = ()
    if not seatless:
        view, back = seat_turns(ev, slot)
        touched = back | _own_turns(ev, view, touched)
        # A settled fight's log holds one version of every turn: none is left out.
        touched = {key for key in touched if key[0] not in solved}
    # An unsettled fight's undone turns can't be told from the rest: none of its turns is a record.
    touched = set(touched) | {(e["f"], turn) for e, (_, turn, _) in zip(ev, view) if e["f"] in unsure} \
        | {(e["f"], e["t"]) for e in ev if e["f"] in unsure}
    for e, (fight, turn, opened) in zip(ev, view):
        a, k = e["a"], e["k"]
        key = (fight, turn)
        if k == "play1" and _slot(a) == slot:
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
            dmg[key] += n + over
            dealt[key] += n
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

    def top(table, extra=None):
        bound = reach(table)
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
    # A total over a fight that could not be settled might count block or overkill that was undone.
    left = [e for e in ev if e["f"] in unsure]
    block_unsure = any(e["k"] == "blk" and e["a"].get("c") == "P" and _slot(e["a"]) == slot for e in left)
    over_unsure = any(e["k"] == "hit" and e["a"].get("by") == "P" and e["a"].get("t") != "P"
                      and e["a"].get("ovk") for e in left)
    return {
        "cardsInTurn": top({k: len(v) for k, v in plays.items()}),
        "damageInTurn": top(dmg, (lambda k: {"dealt": dealt[k], "overkill": ovk[k]}) if has_ovk else None),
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
