"""Card-flow tables from the mod's raw fight log: tel_draws and tel_plays rows for one derived fight.

run_db.py calls card_flow() with the turns tools/power_curve/derive_telemetry.derive() returns. Each turn there
carries `flow`, the card-movement events of that turn as the game logged them (kinds pile, draw1, play1, eps,
disc, exh, gen, atk, hit, blk, side1). The rules below are the whole definition; nothing is read from the run
record, so the tables exist for every log. They are written down because the earlier builder's rules were not.

Hand model. Per fight, in turn order, the cards in hand, each remembering the draw row that put it there. A
copy is found by the `instance` id the newer logs carry (draw1, eps, play1), else by card id, oldest copy first
(so a retained copy is used before a fresh one).

tel_draws, one row per card that entered the hand from the Draw pile or was created into it:
  turn_idx       the 1-based position of the turn in derive()'s turn list for that fight
  draw_order     1-based order of entry within the turn
  opening        the draw1 event after the pile move has hand = true (the turn-start hand)
  generated      the card was created straight into the hand (pile move from None / '')
  fate           how that copy left the hand: played_same_turn / played_later_turn (it went to Play in the turn
                 it arrived / a later turn, i.e. it was retained), discarded (to Discard), exhausted (to
                 Exhaust), fight_ended (still in hand when the fight ended), other (any other destination)
  played         fate = played_same_turn
  played_in_fight  the copy was played at any time in the fight (same as played_same_turn or played_later_turn)
A card that comes back into the hand from Discard / Exhaust / Play is tracked (so its exit is matched) but has no
draw row; its plays have source 'returned'.

tel_plays, one row per play1 event (a card played; a card that plays twice has two rows):
  play_order     1-based within the turn
  upgrade, auto  the play1 event's up and auto
  energy_paid    the play1 event's energySpent when the log has it, else NULL
  source         where the copy came from: drawn (drawn this turn), carried (drawn in an earlier turn),
                 generated, returned, or unmatched (no copy was waiting in Play: created straight into Play, or
                 a second play of one copy)
  dmg, ovk, dmg_blocked  sums of unb, ovk and blk of the player's own hit events (by 'P', not a pet's)
  block          sum of the player's blk events (c 'P')
  attrib         'action_id' when the play1 carries the game's action id: the events with that same action id are
                 the play's. Otherwise 'window': the events from the card's move into Play up to the play1 (when
                 no move was logged, since the previous play1). Newer logs carry action ids, older ones do not.
"""


def card_flow(run_key, fight_idx, turns):
    """(draw rows, play rows) for one derived fight; rows are tuples in the tel_draws / tel_plays column order."""
    draws, plays = [], []
    hand = []      # {"card", "row", "turn", "src", "id"}
    for ti, t in enumerate(turns):
        turn_idx = ti + 1
        flow = t.get("flow") or []
        by_action = {}
        for e in flow:
            act = (e.get("a") or {}).get("action")
            if act is not None:
                by_action.setdefault(act, []).append(e)
        draw_order = play_order = 0
        in_play = []   # copies moved Hand -> Play whose play1 has not come yet
        marks = []     # every move into Play whose play1 has not come yet, with where its window starts
        since = []     # events since the previous play1, for plays without an action id
        pending_id = {}
        for i, e in enumerate(flow):
            k, a = e.get("k"), e.get("a") or {}
            if k == "draw1":
                pending_id[a.get("card")] = a.get("instance")
            if k == "pile":
                frm, to, card = a.get("from") or "", a.get("to") or "", a.get("card")
                if to == "Play":
                    marks.append({"card": card, "mark": len(since) + 1})
                if to == "Hand" and frm != "Hand":
                    row, src = None, "returned"
                    if frm == "Draw":
                        draw_order += 1
                        opening, inst_id = False, None
                        for nxt in flow[i + 1:i + 3]:
                            if nxt.get("k") == "draw1" and (nxt.get("a") or {}).get("card") == card:
                                opening = bool((nxt.get("a") or {}).get("hand"))
                                inst_id = (nxt.get("a") or {}).get("instance")
                                break
                        row = [run_key, fight_idx, turn_idx, draw_order, card, opening, False, None, False, False]
                        draws.append(row)
                        src = "drawn"
                    elif frm in ("None", ""):
                        draw_order += 1
                        inst_id = None
                        row = [run_key, fight_idx, turn_idx, draw_order, card, False, True, None, False, False]
                        draws.append(row)
                        src = "generated"
                    else:
                        inst_id = a.get("instance")
                    hand.append({"card": card, "row": row, "turn": turn_idx, "src": src, "id": inst_id})
                elif frm == "Hand":
                    inst = _take(hand, card, a.get("instance"))
                    row = inst["row"] if inst else None
                    if to == "Play":
                        if inst is not None:
                            in_play.append(inst)
                        if row is not None:
                            row[7] = "played_same_turn" if inst["turn"] == turn_idx else "played_later_turn"
                            row[8] = inst["turn"] == turn_idx
                            row[9] = True
                    elif row is not None:
                        row[7] = {"Discard": "discarded", "Exhaust": "exhausted"}.get(to, "other")
            elif k == "play1":
                play_order += 1
                inst = _take(in_play, a.get("card"), a.get("instance"))
                src = "unmatched" if inst is None else (
                    "carried" if inst["turn"] != turn_idx and inst["src"] == "drawn" else inst["src"])
                action = a.get("action")
                mark = next((m for m in marks if m["card"] == a.get("card")), None)
                if mark is not None:
                    marks.remove(mark)
                if action is not None and action in by_action:
                    window, attrib = by_action[action], "action_id"
                else:
                    window, attrib = since[mark["mark"] if mark else 0:], "window"
                dmg = ovk = blocked = block = 0
                for w in window:
                    wk, wa = w.get("k"), w.get("a") or {}
                    if wk == "hit" and wa.get("by") == "P":
                        dmg += wa.get("unb") or 0
                        ovk += wa.get("ovk") or 0
                        blocked += wa.get("blk") or 0
                    elif wk == "blk" and wa.get("c") == "P":
                        block += wa.get("n") or 0
                plays.append((run_key, fight_idx, turn_idx, play_order, a.get("card"), a.get("up"), a.get("energySpent"),
                              src, a.get("auto"), dmg, block, ovk, blocked, attrib))
                since = []
                for m in marks:
                    m["mark"] = 0
                continue
            since.append(e)
    for h in hand:
        if h["row"] is not None and h["row"][7] is None:
            h["row"][7] = "fight_ended"
    return [tuple(r) for r in draws], plays


def _take(pool, card, instance):
    """Removes and returns the copy of `card` (by instance id when both sides have one, else the oldest)."""
    pick = None
    if instance is not None:
        pick = next((h for h in pool if h.get("id") == instance), None)
    if pick is None:
        pick = next((h for h in pool if h["card"] == card), None)
    if pick is not None:
        pool.remove(pick)
    return pick
