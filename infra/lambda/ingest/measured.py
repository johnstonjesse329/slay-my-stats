"""What a run's event log says each fight did, one row per floor, for the Keeping Up charts.

The Runs page draws card draw, energy and the damage split from these. They are worked
out once, when a run is ingested, and stored on the run record, so the page needs no
second file and no new route: a run opened on the site already carries them.

The reading itself is tools/power_curve/derive_telemetry.py, copied into the bundle next
to this file. This module adds what the page needs on top: pairing the log's fights with
the run's combat floors, and the per-floor numbers. tools/power_curve/export_measured.py
does the same for the owner's local logs; infra/tests/test_measured.py holds the two
together on real logs, so a change to one that the other doesn't follow fails there.

    measured(log, timeline) -> [{"floor": 3, "draw": 5.0, "taken": 7, ...}, ...]
"""
from collections import Counter, namedtuple
import json
import math
import statistics
import sys
from pathlib import Path

# The repo root when this runs from the repo; None in the Lambda, where the file sits at
# /var/task/measured.py with nothing above it (indexing parents there raised at import).
_parents = Path(__file__).resolve().parents
_REPO = _parents[3] if len(_parents) > 3 else None
try:
    import derive_telemetry as dt  # bundled beside this file in the Lambda
except ImportError:  # the dev server and tests run from the repo
    sys.path.append(str(_REPO / "tools" / "power_curve"))
    import derive_telemetry as dt
import kept as kept_log  # beside derive_telemetry.py, on the path by now

_CARDS = Path(__file__).with_name("measured_cards.json")
_cards = None
_WEAK = "POWER.WEAK_POWER"
_DEBILITATE = "POWER.DEBILITATE_POWER"
_NEXT_TURN_DRAW = "POWER.DRAW_CARDS_NEXT_TURN_POWER"
# Core PowerModel types. Negative applications of Strength, Dexterity and Focus
# are also debuffs under the game's GetTypeForAmount rules.
_DEBUFFS = frozenset(f"POWER.{name}_POWER" for name in """
    AEONGLASS_DOMINION AMNESIA BIASED_COGNITION BORROWED_TIME CHAINS_OF_BINDING
    CONFUSED CONQUEROR CONSTRICT DAMPEN DEBILITATE DEMISE DISINTEGRATION DISLIKE_YOU
    DOOM ENCORE FLANKING FRAIL HANG HEX IMBALANCED INSATIABLE_DOMINION KNOCKDOWN
    LAGAVULIN_MATRIARCH_DOMINION MAGIC_BOMB MIND_ROT NEUROSURGE NO_BLOCK NO_DRAW
    NO_ENERGY_GAIN OBLIVION PLOW POISON RINGING SHRIEK SHRINK SIC_EM SLOTH SLOW
    SMOGGY STRANGLE SURROUNDED TAG_TEAM TAINTED TANGLED TENDER THE_GAMBIT
    VULNERABLE WASTE_AWAY WEAK WRAITH_FORM YOU_ARE_MINE
""".split())
_SIGNED_DEBUFFS = frozenset(f"POWER.{name}_POWER" for name in
                            ("DEXTERITY", "FOCUS", "SHRIEK", "SHRINK", "STRENGTH"))
_OTHER_DAMAGE_REDUCERS = {"POWER.COVERED_POWER", "POWER.SHRINK_POWER", "POWER.STRENGTH_POWER"}


def _bundle() -> dict:
    """measured_cards.json: {"costs", "junk"} (the current data), "builds" {game build: table key} and "tables"
    {key: {"costs": {card id: cost, "X", or None for one that can't be played}, "junk": [ids]}}, one table per
    distinct game build (tools/build_measured_cards.py, from game_builds/ via tools/game_data_resolver.py).
    In the repo it is cut on the spot. With neither it is empty: every run is then an unknown build."""
    global _cards
    if _cards is None:
        try:
            _cards = json.loads(_CARDS.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            try:
                sys.path.append(str(_REPO / "tools"))
                import build_measured_cards
                _cards = build_measured_cards.build(
                    json.loads(build_measured_cards.SOURCE.read_text(encoding="utf-8")))
                _cards.update(build_measured_cards.build_per_build())
            except (OSError, ValueError, ImportError, TypeError, RuntimeError):
                _cards = {"costs": {}, "junk": [], "builds": {}, "tables": {}}
    return _cards


def card_table(build) -> tuple[dict | None, str]:
    """(table, outcome) for the run's own game build: the card costs and junk ids that build had, outcome
    "exact" (its snapshot, or the approved mapping's); (None, "unknown_build") for a build with no snapshot
    and no mapping, or none recorded. It never falls back to the current data: a run of a build we have no
    data for gets no attribute-dependent numbers (see measured())."""
    data = _bundle()
    key = (data.get("builds") or {}).get(build) if isinstance(build, str) else None
    table = (data.get("tables") or {}).get(key) if key else None
    return (table, "exact") if table is not None else (None, "unknown_build")


# What needs the card's own data: list price (cost) and junk (rarity / pool). Left out of a run whose build has no
# game data, with "unknownBuild" set on its rows, so the number is absent rather than a wrong zero.
_NEEDS_DATA = ("junk", "listPrice")
_SUPPORT_NEEDS_DATA = ("generated", "freePlays")


def _strip_unknown(row: dict) -> dict:
    for key in _NEEDS_DATA:
        row.pop(key, None)
    for slot in row.get("playBySlot") or []:
        for key in _NEEDS_DATA:
            (slot or {}).pop(key, None)
    for entry in row.get("supportBySlot") or []:
        for key in _SUPPORT_NEEDS_DATA:
            entry.pop(key, None)
    row["unknownBuild"] = True
    return row


align = dt.align_fights


def throughput(fight, costs):
    """What a fight's turns put out: cards played, what those plays would have cost at
    list price (`equiv`), and the energy actually spent. A card played for free is energy
    the deck did not have to spend, so raw energy under-reads a deck that cheats cards in."""
    turns = fight["turns"]
    if not turns:
        return None
    return {
        "played": statistics.mean(len(t["played"]) for t in turns),
        "equiv": statistics.mean(sum(costs.get(c, 0) for c in t["played"]) for t in turns),
        "spent": statistics.mean(t["spent"] for t in turns),
    }


def floor_numbers(fight, costs):
    """What one fight actually did, for the page's three charts."""
    turns = fight["turns"]
    # Cards drawn, not cards seen: a Shiv, a retained card or a Cascade off the draw pile
    # is played without being drawn, so more can be played than this says.
    drawn = [len(t["hand"]) + len(t["drawn"]) for t in turns]
    # They act after you, so a fight you win on your own turn gives them one turn less.
    swung = [t for t in turns if t["enemy_side"]]
    # An X card lists at 3, as it does in the formula.
    plays = throughput(fight, {c: 3 if v == "X" else v or 0 for c, v in costs.items()})
    return {
        "draw": statistics.mean(drawn) if drawn else 0.0,
        "taken": fight["taken"],
        "arrived": (fight["blocked"] + fight["taken"]) / len(swung) if swung else 0.0,
        "enemyTurns": len(swung),
        "junk": fight["junk"],
        # Everything that came off the enemies, respawns and heals included, by
        # anything at all: the size of the job done.
        "removed": fight["enemy_lost"],
        **({"damageBySlot": fight["damageBySlot"]}
           if (fight.get("closed") or fight.get("lost")) and fight.get("damageBySlot") is not None else {}),
        **({"incomingBySlot": fight["incomingBySlot"]}
           if fight.get("incomingBySlot") is not None else {}),
        # A fun number: what hits carried past an enemy's last HP. Not damage, in no rate.
        **({"overkillDealt": fight["ovk_dealt"], "overkillBest": fight["ovk_best"]}
           if fight.get("ovk_dealt") else {}),
        "played": plays["played"] if plays else 0.0,
        "listPrice": plays["equiv"] if plays else 0.0,
        "spent": plays["spent"] if plays else 0.0,
    }


def read_fights(events):
    """(causes, touched) over a whole log: fight_hp.py's cause of every hit on a creature, and the
    (fight, turn) pairs an undone turn reaches."""
    cause, touched = {}, set()
    for fight_events in party_fights(events):
        read = dt.fight_hp.read(fight_events)
        cause.update(read.causes)
        touched.update((fight_events[0].get("f"), turn) for turn in read.touched)
    return cause, touched


def _segments(events):
    """(events before the first fight0, [each fight0 and everything up to the next]), in log order."""
    before, fights = [], []
    for event in sorted(events, key=lambda event: event.get("q", 0)):
        if event.get("k") == "fight0":
            fights.append([event])
        else:
            (fights[-1] if fights else before).append(event)
    return before, fights


def final_log(events, timeline, incomplete=frozenset(), candidates=None):
    """(events, whys): a solo run's public events with each fight's undone turns left out (kept.py), and
    {index of the fight in log order: why} for the fights that could not be settled. `events` itself is
    returned when nothing was dropped. `timeline` gives the run file's turns_taken, which settles ties;
    `incomplete` holds the fight0 `q` of fights the mod's logHealth lists (incomplete_fights). A `candidates` dict
    receives {index: [versions]} for the "ambiguous" ones."""
    before, fights = _segments(events)
    pseudo = [{"enc": (f[0].get("a") or {}).get("enc"), "closed": any(e.get("k") == "fight1" for e in f),
               "turns": True, "rounds": dt.turns_of(f), "hp_start": dt.entry_hp(f)} for f in fights]
    turns = {id(fight): node.get("turns") for fight, node in align(pseudo, timeline or [])}
    out, whys, changed = list(before), {}, False
    for i, (fight, stand_in) in enumerate(zip(fights, pseudo)):
        versions = []
        final, why = kept_log.kept(fight, turns.get(id(stand_in)), fight[0].get("q") in incomplete, versions)
        if versions and candidates is not None:
            candidates[i] = versions
        out += final
        changed = changed or final is not fight
        if why not in (None, "none"):
            whys[i] = why
    return (out if changed else events), whys


def incomplete_fights(raw_events, log_health):
    """The fight0 `q` of every fight the mod's logHealth lists as incomplete (`incompleteFights`: 0-based,
    the Nth fight0 of the whole log in `q` order, abandoned attempts counted)."""
    listed = log_health.get("incompleteFights") if isinstance(log_health, dict) else None
    if not isinstance(listed, list):
        return frozenset()
    starts = [e.get("q") for e in sorted(raw_events, key=lambda e: e.get("q", 0)) if e.get("k") == "fight0"]
    return frozenset(starts[n] for n in listed if type(n) is int and 0 <= n < len(starts))


# One run's log read once for everything that adds it up: `projected` is dt.public_log's result,
# `events` the final version of its events, `whys` final_log's, and `solved` and `unsure` the fight
# numbers (`f`) with an undo left out and of unsettled fights.
Final = namedtuple("Final", "projected events whys solved unsure discarded doubtful candidates")


def other_attempts(public, timeline, seat=None, incomplete=frozenset()):
    """(q of the events of attempts no floor took, numbers `f` of fights that cannot be placed), for the
    encounters the log holds more fights of than the run file has floors (dt.unproven_fights). `incomplete` is
    incomplete_fights': such a fight's turn count is as unreliable as one with a recorder error."""
    attempts = list(party_fights(public))
    stands = [{"enc": (a[0].get("a") or {}).get("enc"), "closed": a[-1].get("k") == "fight1", "turns": True,
               "rounds": dt.turns_of(a, seat), "hp_start": dt.entry_hp(a, seat),
               "recorderError": a[0].get("q") in incomplete or any(e.get("k") == "err" for e in a)}
              for a in attempts]
    for stand, attempt in zip(stands, attempts):
        key = (stand["enc"], stand["rounds"], stand["hp_start"])
        if sum((s["enc"], s["rounds"], s["hp_start"]) == key for s in stands) > 1:
            stand["alike"] = dt.alike(attempt)
    pairs = align(stands, timeline or [])
    unproven = dt.unproven_fights(stands, pairs, timeline or [])
    floors = Counter(node.get("fight") or node.get("enc") for node in timeline or []
                     if node.get("turns") or str(node.get("enc") or "").startswith("ENCOUNTER."))
    held = Counter(s["enc"] for i, s in enumerate(stands) if s["closed"] or i == len(stands) - 1)
    crowded = {enc for enc, n in held.items() if enc and floors[enc] and n > floors[enc]}
    doubted = {s["enc"] for s in stands if id(s) in unproven}
    placed = {id(s) for s, _ in pairs}
    discarded, doubtful = set(), set()
    for attempt, s in zip(attempts, stands):
        if s["enc"] in doubted:
            doubtful.add(attempt[0].get("f"))
        elif s["enc"] in crowded and id(s) not in placed:
            discarded.update(e.get("q") for e in attempt)
    return discarded, doubtful


def read_final(log, timeline, log_health=None, seat=None):
    """The Final of a log, to be passed to measured() and records() so the search runs once a run."""
    projected = dt.public_log(log)
    public = projected.get("log") or []
    incomplete = incomplete_fights(log.get("log") or [], log_health)
    candidates = {}
    events, whys = final_log(public, timeline, incomplete, candidates)
    solved = set()
    if events is not public:
        solved = set(Counter(e.get("f") for e in public) - Counter(e.get("f") for e in events))
    numbers = [f[0].get("f") for f in _segments(public)[1]] if whys else []
    return Final(projected, events, whys, solved, {numbers[i] for i in whys},
                 *other_attempts(public, timeline, seat, incomplete), candidates)


def party_fights(events):
    """Yield the same attempts, in the same order, as derive() (abandoned ones included:
    callers zip it with derive()'s full fights list and drop abandoned fights afterwards)."""
    fight = None
    for event in sorted(events, key=lambda event: event.get("q", 0)):
        if event.get("k") == "fight0":
            if fight is not None:
                yield fight
            fight = [event]
        elif fight is not None and fight[-1].get("k") != "fight1":
            fight.append(event)
    if fight is not None:
        yield fight


def damage_reduction(calculation, debilitated, debilitate_source):
    """Yield (source slot, damage reduced) for a calculation with an isolated modifier."""
    modifiers = calculation.get("modifiers")
    if not isinstance(modifiers, list) or len(modifiers) != 1 or not isinstance(modifiers[0], dict):
        return
    modifier, = modifiers
    model = modifier.get("model")
    source = modifier.get("sourceSlot")
    before, after = calculation["before"], calculation["after"]
    if isinstance(model, str) and model in _OTHER_DAMAGE_REDUCERS:
        yield source, int(before) - int(after)
    elif model == _WEAK:
        # Debilitate and the target's Paper Krane are folded into Weak's multiplier
        # by the game. Verify the multiplier before attributing their effects.
        for weak_factor in (0.75, 0.60):
            final_factor = 2 * weak_factor - 1 if debilitated else weak_factor
            if math.isclose(after, before * final_factor, rel_tol=0, abs_tol=1e-8):
                yield source, int(before) - int(before * 0.75)
                if debilitated:
                    yield debilitate_source, int(before * weak_factor) - int(after)
                break


def party_numbers(events, costs, junk=frozenset()):
    """Read support and throughput without relying on the recorder's player identity."""
    start = events[0].get("a") or {}
    size = start.get("damageSlots")
    if start.get("support") != 1 or type(size) is not int or not 2 <= size <= 8:
        return {}
    if events[-1].get("k") != "fight1":
        return {}

    def seat(value):
        return value if type(value) is int and 0 <= value < size else None

    def count(value):
        return value if type(value) is int and value >= 0 else 0

    def delta(a):
        before, after = a.get("before"), a.get("after")
        if (type(before) in (int, float) and type(after) in (int, float)
                and math.isfinite(before) and math.isfinite(after)):
            return int(after) - int(before)
        return 0

    def add(source, target, key, amount):
        if source is not None and target is not None and source != target and amount > 0:
            row = support.setdefault((source, target), {})
            row[key] = row.get(key, 0) + amount
            if key in ("damage", "block"):
                spread = in_turn.setdefault((source, target, turn[0]), {})
                spread[key] = spread.get(key, 0) + amount

    def give(source, target, a):
        """One card handed to another seat, whichever event told us. A card is counted once
        per giver: when the log carries the card's instance, a gen and a cardTransfer for the
        same instance from the same seat are one card, not two."""
        if source is None or target is None or source == target:
            return
        instance = a.get("instance")
        if type(instance) is int:
            if (source, instance) in given:
                return
            given.add((source, instance))
        cards_given[source] += 1

    def contributor(a):
        modifiers = a.get("modifiers") or []
        sources = {seat(m.get("sourceSlot")) for m in modifiers if isinstance(m, dict)}
        return next(iter(sources)) if len(sources) == 1 else None

    def hit_key(a):
        return tuple(a.get(k) for k in ("action", "sourceSlot", "targetId", "card"))

    turns = [set() for _ in range(size)]
    plays = [dict(draw=0, played=0, listPrice=0, spent=0, junk=0) for _ in range(size)]
    debuffs = [0] * size
    # The turn number the latest turn0 event carried: both seats of a multiplayer fight emit
    # one per round with the same number, so counting events would read two turns per round.
    # A list so `add` can read it. Turn 0 is everything before the first turn0 event.
    turn = [0]
    in_turn = {}  # (from, to, turn) -> {"damage": n, "block": n}
    given, cards_given = set(), [0] * size
    enemies = set()
    cause, is_ally, _, _ = dt.fight_hp.read(events)
    for event in events:
        a = event.get("a") or {}
        if event.get("k") == "snap":
            creatures = a.get("creatures")
            if isinstance(creatures, list):
                enemies.update(c["combatId"] for c in creatures
                               if isinstance(c, dict) and "move" in c and type(c.get("combatId")) is int
                               and not is_ally(c["combatId"], c.get("c")))
        elif (event.get("k") == "hit" and a.get("enemy") is True and type(a.get("targetId")) is int
              and not is_ally(a["targetId"], a.get("t"))):
            enemies.add(a["targetId"])
    enemy_attacks, debilitate, reduced_hits, redirected_hits = [], {}, set(), set()
    plot_grants, hand_draws = {}, {}
    support, actions, parents, discounts, extra_plays, resolved = {}, {}, {}, {}, {}, {}
    previous_kind, previous = None, {}
    for event in events:
        kind, a = event.get("k"), event.get("a") or {}
        if kind == "turn0" and count(a.get("turn")):
            turn[0] = a["turn"]
        source, target = seat(a.get("sourceSlot")), seat(a.get("targetSlot"))
        action, instance = count(a.get("action")), count(a.get("instance"))
        actor = actions.get(action)
        if kind == "action0" and count(a.get("id")):
            actions[a["id"]] = source
            parents[a["id"]] = count(a.get("parent"))
        elif kind == "atk" and a.get("side") == "Player" and isinstance(a.get("by"), str):
            if a.get("done") is False:
                enemy_attacks.append(a["by"])
            elif enemy_attacks and enemy_attacks[-1] == a["by"]:
                enemy_attacks.pop()
        elif kind == "pow" and target is not None and a.get("p") == _NEXT_TURN_DRAW:
            amount = count(a.get("n"))
            if not amount:
                plot_grants.pop(target, None)
            elif a.get("card") == "CARD.PLOT" and source is not None and count(a.get("d")):
                prior = plot_grants.get(target)
                # The game stacks several grants into one power. Keep credit only
                # when the entire stack is accounted for by the same player.
                if (prior is None and amount == a["d"]) or (
                        prior is not None and prior == (source, amount - a["d"])):
                    plot_grants[target] = (source, amount)
                else:
                    plot_grants.pop(target, None)
            else:
                plot_grants.pop(target, None)
        elif kind == "pow" and target is None and type(a.get("targetId")) is int and a["targetId"] in enemies:
            power, amount = a.get("p"), a.get("d")
            if isinstance(power, str) and type(amount) is int:
                if source is not None and ((amount > 0 and power in _DEBUFFS)
                                           or (amount < 0 and power in _SIGNED_DEBUFFS)):
                    debuffs[source] += 1
                if power == _DEBILITATE and isinstance(a.get("c"), str):
                    name = a["c"]
                    if not count(a.get("n")):
                        debilitate.pop(name, None)
                    elif amount > 0:
                        debilitate[name] = source if debilitate.get(name, source) == source else None
        elif kind == "turn0" and target is not None and count(a.get("turn")):
            turns[target].add(a["turn"])
            hand_draws.pop(target, None)
        elif kind == "handDraw" and target is not None:
            hand_draws.pop(target, None)
            if a.get("nextTurnDraw") is True:
                grant = plot_grants.pop(target, None)
                before, after = a.get("before"), a.get("after")
                if (grant and a.get("nextTurnOnly") is True and type(before) is int and type(after) is int
                        and before >= 0 and after - before == grant[1]):
                    hand_draws[target] = (grant[0], before, after)
        elif kind == "draw1" and target is not None:
            plays[target]["draw"] += 1
            plays[target]["junk"] += a.get("card") in junk
            if a.get("hand") is False:
                add(actor, target, "draw", 1)
            elif a.get("hand") is True and target in hand_draws:
                helper, before, after = hand_draws[target]
                add(helper, target, "draw", int(before <= 0))
                if after > 1:
                    hand_draws[target] = (helper, before - 1, after - 1)
                else:
                    del hand_draws[target]
        elif kind == "eps" and source is not None:
            plays[source]["spent"] += count(a.get("n"))
        elif kind == "play1" and source is not None:
            cost = costs.get(a.get("card"), 0)
            plays[source]["played"] += 1
            plays[source]["listPrice"] += 3 if cost == "X" else (cost or 0)
            if instance and a.get("playIndex") == 0 and a.get("auto") is False:
                discount = discounts.pop((source, instance), None)
                if discount and a.get("energySpent") == discount.get("after"):
                    helper = seat(discount.get("sourceSlot"))
                    add(helper, source, "energySaved", -delta(discount))
                    if discount["after"] == 0 and not a.get("starsSpent"):
                        add(helper, source, "freePlays", 1)
            if (a.get("auto") is True and a.get("playIndex") == 0 and a.get("energySpent") == 0
                    and not a.get("starsSpent") and a.get("card") not in junk):
                add(actions.get(parents.get(action)), source, "freePlays", 1)
            extra = extra_plays.get(action)
            if (extra and extra.get("targetSlot") == source and extra.get("card") == a.get("card")
                    and extra["before"] <= count(a.get("playIndex")) < extra["after"]):
                add(contributor(extra), source, "extraPlays", 1)
        elif kind == "costReduction" and target is not None and instance and delta(a) < 0:
            discounts[target, instance] = a
        elif kind == "playCount" and action and type(a.get("before")) is int and delta(a) > 0:
            extra_plays[action] = a
        elif kind == "energy+":
            add(actor, target, "energy", count(a.get("n")))
        elif kind == "blk":
            add(source if source is not None else actor, target, "block", count(a.get("n")))
        elif kind == "gen" and a.get("card") not in junk:
            add(source, target, "generated", 1)
            give(source, target, a)
        elif kind == "cardTransfer":
            add(source, target, "transferred", 1)
            give(source, target, a)
        elif (kind == "damageResolved" and source is None
              and seat(a.get("petOwnerSlot")) is None and target is not None):
            damage_id = count(a.get("damageId"))
            original = seat(a.get("originalTargetSlot"))
            if (enemy_attacks and damage_id and damage_id not in redirected_hits
                    and original is not None and original != target
                    and a.get("targetId") is not None and a.get("originalTargetId") is not None
                    and a["targetId"] != a["originalTargetId"]):
                add(target, original, "damageRedirected", count(a.get("blocked")) + count(a.get("intendedHpLoss")))
                redirected_hits.add(damage_id)
            # Enemy attacks need not have an action id. The immediately preceding
            # calculation must match the resolved hit and its pre-block damage.
            if (previous_kind == "damageCalc" and damage_id and damage_id not in reduced_hits
                    and hit_key(previous) == hit_key(a)
                    and previous.get("targetSlot") == target
                    and a.get("targetId") is not None and a["targetId"] == a.get("originalTargetId")
                    and delta(previous) < 0 and previous["after"] >= 0
                    and int(previous["after"]) == count(a.get("blocked")) + count(a.get("intendedHpLoss"))):
                reduced_hits.add(damage_id)
                attacker = enemy_attacks[-1] if enemy_attacks else None
                if attacker is not None or not debilitate:
                    for helper, amount in damage_reduction(previous, attacker in debilitate, debilitate.get(attacker)):
                        add(seat(helper), target, "damageReduced", amount)
        elif (kind == "damageResolved" and previous_kind == "damageCalc" and action
              and (source is not None or seat(a.get("petOwnerSlot")) is not None)):
            # In one action, the calculation immediately preceding resolution must match
            # the exact unredirected hit. Mixed or unknown modifiers cannot be split.
            blocked, intended = count(a.get("blocked")), count(a.get("intendedHpLoss"))
            if (count(a.get("damageId")) and hit_key(previous) == hit_key(a)
                    and a.get("targetId") is not None and a["targetId"] == a.get("originalTargetId")
                    and delta(previous) > 0
                    and int(previous["after"]) == blocked + intended):
                hp = count(a.get("hpLost"))
                base_hp = max(0, intended - delta(previous))
                dealer = source if source is not None else seat(a.get("petOwnerSlot"))
                resolved[a["damageId"]] = (contributor(previous), dealer, max(0, hp - base_hp))
        elif kind == "hit" and a.get("enemy") is True:
            credit = resolved.pop(count(a.get("damageId")), None)
            if credit and cause.get(dt.fight_hp.ref(event)) in dt.COUNTED:
                helper, dealer, hp = credit
                add(helper, dealer, "damage", hp)
        previous_kind, previous = kind, a

    by_slot = [{key: round(value / len(played_turns), 2) for key, value in totals.items()}
               if played_turns else None for totals, played_turns in zip(plays, turns)]
    best = {}  # (from, to) -> {"damage": most in a turn, "damageTurn": its turn, ...}
    for (source, target, when), spread in sorted(in_turn.items()):
        row = best.setdefault((source, target), dict(damage=0, block=0, damageTurn=0, blockTurn=0))
        for key in ("damage", "block"):
            if spread.get(key, 0) > row[key]:  # the earliest turn keeps a tie
                row[key], row[key + "Turn"] = spread[key], when
    return {
        "playBySlot": by_slot,
        "debuffsBySlot": debuffs,
        "supportBySlot": [{"from": source, "to": target, **row}
                          for (source, target), row in sorted(support.items())],
        # The most one seat gave another within one turn (turn = the number turn0 carries),
        # for the partner pages' "enabled" records. One row per pair with any support;
        # 0 means none of that kind. Absent from fights logged before these keys.
        "turnPeakBySlot": [{"from": source, "to": target,
                            **best.get((source, target),
                                       dict(damage=0, block=0, damageTurn=0, blockTurn=0))}
                           for (source, target) in sorted(support)],
        # Cards a seat generated into or handed to any other seat, each card once.
        "cardsGivenBySlot": cards_given,
    }


def turn_edge(kind, a):
    """What an event does to the players' open turns: (opens, seat), seat None for everybody, or None
    for nothing. A turn is open from the player's turn0 until it ends. Energy gained outside it is
    already in the next turn0's figure or wiped by the reset, so it must not be added again."""
    if kind in ("turn0", "erese"):
        return kind == "turn0", a.get("targetSlot", 0)
    if kind in ("side1", "fight1") or kind == "side0" and a.get("side") == "Enemy":
        return False, None
    return None


def resource_numbers(events, run, solo_turns, energy_recorded):
    """Gross gains in a complete fight, with the observed turns for each recipient.

    Energy is what each turn started with plus what was granted during it (turn_edge): the log
    has no event for the base income, so a run that only took its three a turn would
    otherwise read as gaining none.
    """
    if events[-1].get("k") != "fight1":
        return {}
    if not run.get("mp"):
        gains = {}
        if energy_recorded:
            total, opened, whole = 0, False, True
            for e in events:
                kind, a = e.get("k"), e.get("a") or {}
                edge = turn_edge(kind, a)
                if edge:
                    opened = edge[0]
                if kind == "turn0":
                    n = a.get("energy")
                    total += n if type(n) is int and n > 0 else 0
                elif kind == "energy+":
                    n = a.get("n")
                    if type(n) is not int:
                        whole = False
                    elif opened and n > 0:
                        total += n
            # All-or-nothing: a gain with no amount leaves the fight without a
            # figure rather than one that quietly ignores it.
            if whole:
                gains["gained"] = total
        if run.get("char") == "REGENT":
            amounts = [(e.get("a") or {}).get("n") for e in events if e.get("k") == "star"]
            if all(type(n) is int for n in amounts):
                gains["stars"] = sum(n for n in amounts if n > 0)
        return {**gains, "resourceTurns": solo_turns} if gains else {}

    size = len(run.get("party") or [])
    if not energy_recorded or not 2 <= size <= 8:
        return {}
    turns = [set() for _ in range(size)]
    energy = [0] * size
    opened = set()
    for e in events:
        kind, a = e.get("k"), e.get("a") or {}
        slot = a.get("targetSlot")
        seated = type(slot) is int and 0 <= slot < size
        edge = turn_edge(kind, a)
        if edge:
            if edge[1] is None:
                opened.clear()
            elif edge[0]:
                opened.add(edge[1])
            else:
                opened.discard(edge[1])
        if kind == "turn0" and seated and type(a.get("turn")) is int and a["turn"] > 0:
            seq = e.get("q")
            # A turn number only repeats after a take-back; each turn0 has its own event ID,
            # so only a copy of the same event is skipped.
            if type(seq) is int and seq >= 0 and seq not in turns[slot]:
                turns[slot].add(seq)
                start = a.get("energy")
                if type(start) is int and start >= 0:
                    energy[slot] += start
        elif kind == "energy+":
            n = a.get("n")
            if not seated or type(n) is not int or n < 0:
                return {}
            if slot in opened:
                energy[slot] += n
    return {"resourcesBySlot": [{"gained": n, "resourceTurns": len(t)} if t else None
                                for n, t in zip(energy, turns)]} if any(turns) else {}


def withheld_fights(raw_events, fights, log_health, last_is_final):
    """Which fights of a log cannot be trusted, as {q of the fight's fight0: "incomplete" | "err" | "open"}.

    A fight is withheld (it gets no row) when, in this order of reasons:
      "incomplete"  the mod's own logHealth lists it (`incompleteFights`: 0-based, the Nth fight0 of the whole
                    log in `q` order, abandoned attempts counted);
      "err"         it holds an `err` event: a recorder hook failed inside it, so its numbers have holes;
      "open"        its events do not end with `fight1` and the log was cut off there. An open fight is
                    legitimate only when it is the LAST fight of the public log and `last_is_final` says the run
                    has no later combat floor (the player died or quit in it). An open fight with any later
                    fight, or an open last fight while the run went on to a later combat, was cut off.

    `raw_events` is the whole log; `fights` is the public fights' events (party_fights of the projected log), in
    order; `last_is_final` is whether the last of them sits on the timeline's final combat floor (the caller
    knows the alignment). Old mods send no logHealth, so only "err" and "open" can fire for them."""
    flagged = incomplete_fights(raw_events, log_health)
    out = {}
    for i, events in enumerate(fights):
        q = events[0].get("q")
        if q in flagged:
            out[q] = "incomplete"
        elif any(e.get("k") == "err" for e in events):
            out[q] = "err"
        elif events[-1].get("k") != "fight1" and not (i == len(fights) - 1 and last_is_final):
            out[q] = "open"
    return out


def damage_short(fight, events, node, before=(), cap=None):
    """Whether the log misses damage the run file counts for this floor, so what arrived and was blocked
    would come out too low. The game adds every HP the player loses to the floor's damage_taken, self-inflicted
    included and overkill left out (CreatureCmd.Damage: DamageTaken += UnblockedDamage). Damage that the log does
    hold, or that was lost outside the fight, is not a miss. `before` is what was logged since the last fight ended,
    ahead of this one's fight0; `cap` is the max HP the floor was entered with."""
    want = node.get("dmg")
    if want is None:
        return False
    base = want - (fight["taken"] - fight["overkill"] + fight["self_taken"])
    if base <= 0:
        return False
    args = [(e.get("k"), e.get("a") or {}) for e in events]
    received = sum(a.get("unb") or 0 for k, a in args if k == "recv" and a.get("t") == "P")
    if want in (received, received - fight["overkill"]):  # every receipt, some outside the fight's turns
        return False
    # HP lost on the floor before the fight began
    entry = 0
    if fight["hp0"] is not None and node.get("hpBefore") is not None:
        entry = max(node["hpBefore"] - fight["hp0"], 0)
        base -= entry
    # HP drops logged after the fight closed
    closed = next((i for i, (k, _) in enumerate(args) if k == "fight1"), len(args))
    base += sum(min(a.get("d") or 0, 0) for k, a in args[closed:] if k == "hp" and a.get("c") == "P")
    # A self-inflicted killing blow has no receipt, so it is in neither sum: the HP it removed is held.
    # (a revive lets the player die again, so each death is looked at, up to the next hit on the player)
    blow, answered = None, False
    for k, a in args:
        if k == "hit" and a.get("t") == "P":
            blow, answered = a, False
        elif k == "recv" and a.get("t") == "P":
            answered = True
        elif k == "die" and a.get("c") == "P" and blow is not None:
            if blow.get("by") == "P" and not answered:
                base -= blow.get("unb") or 0
            blow = None
    # A max HP cut as the room opens (Terminal) is logged ahead of fight0, under the floor before, and a heal beside
    # it can hide it from the HP. The last HP change there counts when it is such a cut: it leaves the player exactly
    # that far under the max HP the floor was entered with, and it is not the HP the floor before ended on (that
    # was the room before). What the HP already showed is not excused twice.
    opening = next((e for e in reversed(before)
                    if e.get("k") == "hp" and (e.get("a") or {}).get("c") == "P"), None)
    if base > 0 and opening and cap is not None and events[0].get("f", 0) - opening.get("f", 0) in (0, 1):
        cut, hp = -(opening["a"].get("d") or 0), opening["a"].get("hp")
        if hp == cap - cut and hp != node.get("hpBefore") and base == cut - entry:
            return False
    return base > 0


# What a fight's row may still show when its undone turns could not be settled: a figure every version of the
# fight agrees on.
_PROVABLE = ("taken", "arrived", "enemyTurns", "removed", "overkillDealt", "overkillBest")


def agreed_numbers(projected, before, versions, costs, **derive_args):
    """(figures, read): the _PROVABLE figures that are the same in every version an ambiguous fight could be,
    and each version's (fight, events). No figure when a version has no turn to read."""
    found, read = [], []
    for version in versions:
        fight = dt.derive({**projected, "log": before + version}, {}, **derive_args)["fights"][-1]
        if not fight["turns"]:
            return {}, read
        read.append((fight, version))
        numbers = floor_numbers(fight, costs)
        found.append({k: round(v, 2) if isinstance(v, float) else v for k, v in numbers.items() if k in _PROVABLE})
    same = {k: v for k, v in found[0].items() if all(k in other and other[k] == v for other in found)}
    return same, read


def measured(log, timeline, *, run=None, build=None, log_health=None, cut=None, final=None,
             withheld_floors=None, unsettled_floors=None) -> list[dict]:
    """One row per fight the log and the run's timeline both have, with a turn to read.
    Empty for a log in an older shape, or one nothing could be read from. Card costs and junk come from the
    run's own game build (`build`, else the run's, else the log's); for a build with no game data the rows
    leave out what needs them (listPrice, junk, ...) and carry "unknownBuild": true.
    A fight whose log was cut off gets no row (withheld_fights), and neither does one whose floor cannot be
    told from another attempt's (dt.unproven_fights). `log_health` is the mod's logHealth for the run
    (default: the run's own); a `withheld_floors` set receives every floor withheld that way; when `cut` is a dict
    and a fight was withheld it gets {"floor", "reason"} of the first (lowest-floor) one. `final` is read_final's
    result for this log, when the caller has it.
    A fight whose undone turns could not be settled publishes only what every version of it agrees on
    (agreed_numbers), and nothing where the versions aren't known; `unsettled_floors`, a list, receives the floors
    left without a row that way, and those whose fight can't be told from another attempt's."""
    if not isinstance(log, dict) or log.get("v") != 3 or not log.get("log"):
        return []
    build = build or (run or {}).get("build") or log.get("build")
    table, outcome = card_table(build)
    costs = table["costs"] if table else {}
    junk = frozenset(table["junk"]) if table else frozenset()
    # The log as public readers see it: attempts the player quit and replayed are for private
    # study. They are derived (so the fights line up) but never read for a number, and what the
    # log can say (support, energy gain) is decided from the events that may be public only.
    # derive() reads the projected log only: an attempt left in its input could change a later
    # fight (pets, debuffs, snapshots), so none is ever derived and filtered after.
    if log_health is None:
        log_health = (run or {}).get("logHealth")
    unsettled = {}
    if (run or {}).get("mp"):
        projected = dt.public_log(log)
        public = events = projected["log"]
    else:
        final_read = final or read_final(log, timeline, log_health)
        final = final_read
        public, events, unsettled = final.projected["log"], final.events, final.whys
        projected = {**final.projected, "log": events}
    # `{}` on purpose: published numbers never read the move table (it feeds `intent`, what an enemy was about to do).
    # A Waterfall Giant's explosion turn still gets intent, from the log itself; intent is never published either way.
    derived = dt.derive(projected, {}, build=build, junk=junk,
                        seat=(run or {}).get("partySlot"))  # the file writer's turns
    support_recorded = any(e.get("k") == "fight0" and (e.get("a") or {}).get("support") == 1 for e in public)
    if support_recorded or run is not None:
        # `action0` and `energy+` shipped together. It also distinguishes a
        # measured zero from an older log with no Energy gain events.
        energy_recorded = any(e.get("k") in ("action0", "energy+") for e in public)
        for fight, fight_events in zip(derived["fights"], party_fights(events)):
            if fight["abandoned"]:  # guard: the projection leaves none
                continue
            if support_recorded:
                fight["partyNumbers"] = party_numbers(fight_events, costs, junk)
            if run is not None and fight["turns"]:
                fight["resources"] = resource_numbers(fight_events, run, len(fight["turns"]), energy_recorded)
    rows = []
    public_fights = list(party_fights(public))  # as logged: an error in an undone turn still counts
    head, logged = _segments(events)
    segments = dict(zip(map(id, derived["fights"]), logged))
    earlier = {}  # what each fight's floor logged ahead of its fight0, since the fight before ended
    for f, previous in zip(derived["fights"], [head, *logged]):
        end = next((i + 1 for i, e in enumerate(previous) if e.get("k") == "fight1"), 0)
        earlier[id(f)] = previous[end:]
    caps = {n["floor"] + 1: n.get("maxHp") for n in timeline or []}  # by the floor entered next
    aligned = align(dt.eligible_fights(derived["fights"]), timeline or [])
    combats = [n["floor"] for n in timeline or [] if n.get("turns") or str(n.get("enc") or "").startswith("ENCOUNTER.")]
    final = dt.eligible_fights(derived["fights"])[-1:]
    last = aligned[-1] if aligned and final and aligned[-1][0] is final[0] else None
    # The last public fight is the run's own end when no combat comes after the floor it sits on. A last
    # fight the timeline has no node for makes no row anyway.
    last_is_final = last is None or last[1]["floor"] >= max(combats, default=-1)
    withheld = withheld_fights(log["log"], public_fights, log_health, last_is_final)
    by_fight = {id(f): withheld.get(fe[0].get("q"))
                for f, fe in zip(derived["fights"], public_fights) if not f["abandoned"]}
    unsure = {id(derived["fights"][i]): i for i in unsettled if i < len(derived["fights"])}
    # An attempt the player quit and replayed is never public, and goes before alignment so
    # it cannot take the floor the finished attempt belongs to.
    # Two finished fights for one floor that the turn count cannot tell apart: no row for either.
    incomplete = incomplete_fights(log["log"], log_health)
    for f, fe in zip(derived["fights"], public_fights):
        f["recorderError"] = fe[0].get("q") in incomplete or any(e.get("k") == "err" for e in fe)
    unproven = dt.unproven_fights(dt.eligible_fights(derived["fights"]), aligned, timeline or [])
    for fight, node in aligned:
        if withheld_floors is not None and (by_fight.get(id(fight)) or id(fight) in unproven):
            withheld_floors.add(node["floor"] + 1)
        if not fight["turns"]:
            continue
        why = by_fight.get(id(fight)) or ("unproven" if id(fight) in unproven else None)
        if why:
            # "unproven" is one floor without a row: later floors have theirs, so the run is not cut there
            if cut is not None and "floor" not in cut and why != "unproven":
                cut.update(floor=node["floor"] + 1, reason=why)
            if why == "unproven" and unsettled_floors is not None:
                unsettled_floors.append(node["floor"] + 1)  # dropped on purpose: not where the log stops
            continue
        row = {"floor": node["floor"] + 1}
        if id(fight) in unsure:
            i = unsure[id(fight)]
            versions = final_read.candidates.get(i) if unsettled[i] == "ambiguous" else None
            if not versions:
                if unsettled_floors is not None:
                    unsettled_floors.append(row["floor"])
                continue
            logged = _segments(events)
            before = logged[0] + [e for f in logged[1][:i] for e in f]
            same, read = agreed_numbers(projected, before, versions, costs, build=build, junk=junk,
                                                seat=(run or {}).get("partySlot"))
            if "arrived" in same and any(damage_short(one, version, node, earlier[id(fight)],
                                                      caps.get(node["floor"])) for one, version in read):
                same.pop("arrived")
            if not same:
                if unsettled_floors is not None:
                    unsettled_floors.append(row["floor"])
                continue
            row.update(same)
            rows.append(row if table else {**row, "unknownBuild": True})
            continue
        row.update({k: round(v, 2) if isinstance(v, float) else v
                    for k, v in floor_numbers(fight, costs).items()})
        row.update(fight.get("partyNumbers", {}))
        row.update(fight.get("resources", {}))
        if not (run or {}).get("mp") and damage_short(
                fight, segments[id(fight)], node, earlier[id(fight)], caps.get(node["floor"])):
            row.pop("arrived")
        rows.append(row if table else _strip_unknown(row))
    return rows
