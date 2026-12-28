"""The largest-of-the-run numbers and win badges a run page shows (FB-44, FB-51, FB-64).

Worked out once, when a run is ingested, from the mod's event log and the game's own
.run file, and stored on the run record (run.records, run.badges) so the page needs no
second file. tools/export_run_records.py reads the owner's local files with the same
functions for the local preview.

Nothing is guessed: a number the log cannot give stays None and the page says "not recorded".
Badges are never worked out from stats; a run whose file carries none has none.
"""
from collections import defaultdict

from measured import dt, read_fights  # derive_telemetry, loaded the way measured.py loads it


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


def records(log, slot):
    """Largest-of-the-run numbers for one player's slot, from one run's event log (None when
    the log has no event that may be public)."""
    # Attempts the player quit and replayed are for private study: never part of a record.
    ev = dt.public_events(log.get("log") or [])
    if not ev:
        return None  # nothing public to read (a log of only abandoned attempts): no records, like no log
    kinds = {e["k"] for e in ev}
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
    dmg = defaultdict(int)        # (fight, turn) -> dealt + overkill
    dealt = defaultdict(int)
    ovk = defaultdict(int)
    blk = defaultdict(int)
    start = {}                    # (fight, turn) -> energy the turn opened with
    cards = defaultdict(int)      # (fight, turn) -> energy gained by cards and relics
    best_hit = None
    best_over = None              # the most overkill one hit carried past an enemy's last HP
    over_total = 0
    blk_total = 0
    # With no way to tell the seats apart, no seat gets turn records.
    seatless = _seatless_party(ev)
    for e in () if seatless else ev:
        a, k = e["a"], e["k"]
        key = (e["f"], e["t"])
        if k == "play1" and a.get("auto") is False and _slot(a) == slot:
            # `playIndex` 0 is the play made by hand, so one card played twice counts twice.
            # Older logs have no index: each card instance counts once.
            if "playIndex" not in a:
                plays[key].add(a.get("instance") if a.get("instance") is not None
                          else ("q", dt.fight_hp.ref(e)))
            elif a["playIndex"] == 0:
                plays[key].add(("q", dt.fight_hp.ref(e)))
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
            if key in touched:
                over_total += over
                continue
            # A card's hit only: what a power, orb or Osty hits for is not a card. The hit is
            # what the card swung for, overkill included; `dealt` is what it actually took off.
            if a.get("card") and (best_hit is None or n + over > best_hit["n"]):
                best_hit = {"n": n + over, "dealt": n, "overkill": over, "card": a.get("card") or None,
                            "enemy": a.get("t"), "fight": e["f"], "turn": e["t"], "enc": encounters.get(e["f"])}
            over_total += over     # every hit of ours counts toward the run total, card or not
            if a.get("card") and over > (best_over["n"] if best_over else 0):
                best_over = {"n": over, "dealt": n, "card": a.get("card") or None, "enemy": a.get("t"),
                             "fight": e["f"], "turn": e["t"], "enc": encounters.get(e["f"])}
        elif k == "blk" and a.get("c") == "P" and _slot(a) == slot:
            blk[key] += a.get("n") or 0
            blk_total += a.get("n") or 0
        elif k == "turn0" and a.get("targetSlot", 0) == slot:
            start[key] = a.get("energy")
            cards.pop(key, None)   # energy gained before this is already in `energy`
        elif k == "energy+" and a.get("targetSlot", 0) == slot:
            cards[key] += a.get("n") or 0

    def top(table, extra=None):
        table = {k: v for k, v in table.items() if k not in touched}
        if not table:
            return None
        key = max(table, key=lambda x: table[x])
        row = {"n": table[key], "fight": key[0], "turn": key[1], "enc": encounters.get(key[0])}
        if extra:
            row.update(extra(key))
        return row

    energy = None
    keys = (set(start) | set(cards)) - touched
    if new_mod and keys:
        best = max(keys, key=lambda x: (start.get(x) or 0) + cards.get(x, 0))
        energy = {"n": (start.get(best) or 0) + cards.get(best, 0), "start": start.get(best) or 0,
                  "fromCards": cards.get(best, 0), "fight": best[0], "turn": best[1], "enc": encounters.get(best[0])}
        by_cards = max(keys, key=lambda x: cards.get(x, 0))
        energy["mostFromCards"] = {"n": cards.get(by_cards, 0), "fight": by_cards[0], "turn": by_cards[1],
                                   "enc": encounters.get(by_cards[0])}
    return {
        "cardsInTurn": top({k: len(v) for k, v in plays.items()}),
        "damageInTurn": top(dmg, (lambda k: {"dealt": dealt[k], "overkill": ovk[k]}) if has_ovk else None),
        "blockInTurn": top(blk),
        "blockTotal": blk_total if blk else None,
        "largestHit": best_hit if has_card_hits else None,
        # Only logs from a mod that records `ovk` can say; an older one has no overkill to show.
        "mostOverkill": best_over,
        "overkillTotal": over_total if has_ovk and not seatless else None,
        "energyInTurn": energy,
        "events": len(ev), "truncated": bool(log.get("truncated")),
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
