"""The event log rules, on made-up logs: a right page passes, and each published figure changed alone
fails exactly its rule."""
import copy
from collections import Counter
from fractions import Fraction

import pytest

import check_published as cp
from number_checks import base, coverage, mod_log

BUILD = "v0.115.0"
STRIKE, BASH, ANGER = "CARD.STRIKE_IRONCLAD", "CARD.BASH", "CARD.ANGER"  # costs 1, 2
SLIMED = "CARD.SLIMED"  # junk
ENC = "ENCOUNTER.NIBBIT"


def numbered(events):
    return [{"q": q, "t": 1, "f": f, "k": k, "a": a} for q, (f, k, a) in enumerate(events)]


def doc(party):
    stats = {"card_choices": [{"card": {"id": BASH}, "was_picked": True}, {"card": {"id": ANGER}}],
             "rest_site_choices": ["SMITH"]}
    lost = [4, 2][:party]
    node = {"map_point_type": "monster", "rooms": [{"model_id": ENC}],
            "player_stats": [{**stats, "damage_taken": n} for n in lost]}
    screen = [{"id": BASH, "mark": "green"}, {"id": ANGER}]
    mod = {"bot_health": {"errors": 0},
           "help": [{"kind": "card", "floor": 1, "options": screen, "call": {"pick": 0}},
                    {"kind": "rest", "floor": 1, "options": ["SMITH", "HEAL"], "call": {"pick": 0}}]}
    return {"build_id": BUILD, "players": [{"id": str(i + 1)} for i in range(party)],
            "map_point_history": [[node]], "slay_my_stats_mod": mod}


def help_rows():
    return [{"kind": "card", "floor": 1, "options": [{"id": BASH, "mark": "green"}, {"id": ANGER}],
             "call": {"pick": 0}, "asked": True, "repeats": [{"call": {"pick": 0}}], "taken": [BASH],
             "takenFrom": "run", "followed": True, "followedCall": True},
            {"kind": "rest", "floor": 1, "options": ["SMITH", "HEAL"], "call": {"pick": 0}, "taken": "SMITH",
             "followedCall": True}]


def solo_events():
    enemy = {"t": "Nibbit", "targetId": 5, "by": "P", "enemy": True}
    return numbered([(0, k, a) for k, a in [
        ("fight0", {"enc": ENC}),
        ("turn0", {"turn": 1, "energy": 3}),
        ("action0", {"id": 1}),
        ("draw1", {"card": STRIKE, "hand": True}),
        ("draw1", {"card": BASH, "hand": True}),
        ("energy+", {"n": 1}),
        ("eps", {"n": 1}),
        ("play1", {"card": STRIKE}),
        ("enter", {"card": SLIMED}),
        ("star", {"n": 2}),
        ("hp", {"c": "Nibbit", "targetId": 5, "d": -8, "hp": 6}),
        ("hit", {**enemy, "total": 10, "unb": 8, "card": STRIKE}),
        ("blk", {"c": "P", "n": 5}),
        ("side0", {"side": "Enemy"}),
        ("hit", {"t": "P", "by": "Nibbit", "unb": 4, "blk": 3}),
        ("hp", {"c": "P", "d": -4, "hp": 70}),
        ("side0", {"side": "Player", "turn": 2}),
        ("turn0", {"turn": 2, "energy": 3}),
        ("eps", {"n": 2}),
        ("play1", {"card": BASH}),
        ("hp", {"c": "Nibbit", "targetId": 5, "d": -6, "hp": 0}),
        ("hit", {**enemy, "total": 6, "unb": 6, "ovk": 7, "card": BASH}),
        ("fight1", {}),
    ]])


def solo_page():
    at = {"fight": 0, "enc": "NIBBIT"}
    hit = {**at, "turn": 2, "dealt": 6, "card": BASH, "enemy": "Nibbit"}
    row = {"floor": 1, "taken": 4, "enemyTurns": 1, "arrived": 7.0, "incomingBySlot": [{"taken": 4, "blocked": 3}],
           "removed": 14, "overkillDealt": 7, "overkillBest": 7,
           "draw": 1.0, "played": 1.0, "spent": 1.5, "listPrice": 1.5, "junk": 1, "stars": 2}
    records = {"events": 23, "attributed": True,
               "damageInTurn": {**at, "turn": 2, "n": 13, "parts": {"own": 13}, "dealt": 6, "overkill": 7},
               "largestHit": {**hit, "n": 13, "overkill": 7}, "mostOverkill": {**hit, "n": 7},
               "overkillTotal": 7, "blockTotal": 5,
               "energyInTurn": {**at, "turn": 1, "n": 4, "start": 3, "fromCards": 1,
                                "mostFromCards": {**at, "turn": 1, "n": 1}}}
    return {"build": BUILD, "measured": [row], "records": records, "help": help_rows(),
            "botHealth": {"errors": 0}}


def two_events():
    """Seat 0 gives seat 1 one of every kind of support in turn 1."""
    hand = {"sourceSlot": 0, "targetSlot": 1}
    calc = {"action": 8, "targetSlot": 1, "targetId": 101, "card": STRIKE}
    boost = {"action": 9, "sourceSlot": 1, "targetId": 5, "card": STRIKE}
    enemy = {"t": "Nibbit", "targetId": 5, "by": "P", "enemy": True}
    return numbered([(0, k, a) for k, a in [
        ("fight0", {"enc": ENC}),
        ("turn0", {"turn": 1, "energy": 3, "targetSlot": 0}),
        ("turn0", {"turn": 1, "energy": 3, "targetSlot": 1}),
        ("action0", {"id": 1, "sourceSlot": 0}),
        ("draw1", {"card": STRIKE, "hand": True, "targetSlot": 0}),
        ("energy+", {"n": 1, "targetSlot": 0}),
        ("eps", {"n": 1, "sourceSlot": 0}),
        ("play1", {"card": STRIKE, "sourceSlot": 0}),
        ("hp", {"c": "Nibbit", "targetId": 5, "d": -8, "hp": 20}),
        ("hit", {**enemy, "sourceSlot": 0, "total": 10, "unb": 8, "ovk": 7, "card": STRIKE}),
        ("blk", {"c": "P", "n": 5, "sourceSlot": 0, "targetSlot": 0}),
        ("blk", {"c": "P", "n": 6, **hand}),
        ("energy+", {"n": 2, "targetSlot": 1, "action": 1}),
        ("draw1", {"card": SLIMED, "hand": False, "targetSlot": 1, "action": 1}),
        ("gen", {**hand, "card": STRIKE, "instance": 11}),
        ("cardTransfer", {**hand, "card": BASH, "instance": 12}),
        ("pow", {"sourceSlot": 0, "targetId": 5, "p": "POWER.VULNERABLE_POWER", "d": 2, "n": 2}),
        ("costReduction", {**hand, "instance": 21, "before": 2, "after": 0}),
        ("play1", {"card": BASH, "sourceSlot": 1, "instance": 21, "playIndex": 0, "auto": False,
                   "energySpent": 0}),
        ("playCount", {"action": 7, "targetSlot": 1, "card": STRIKE, "before": 1, "after": 2,
                       "modifiers": [{"sourceSlot": 0}]}),
        ("play1", {"card": STRIKE, "sourceSlot": 1, "action": 7, "playIndex": 1}),
        ("damageCalc", {**calc, "before": 10, "after": 7,
                        "modifiers": [{"model": "POWER.COVERED_POWER", "sourceSlot": 0}]}),
        ("damageResolved", {**calc, "originalTargetId": 101, "damageId": "a", "blocked": 0, "intendedHpLoss": 7}),
        ("atk", {"side": "Player", "done": False, "by": "x"}),
        ("damageResolved", {"targetSlot": 0, "originalTargetSlot": 1, "targetId": 100, "originalTargetId": 101,
                            "damageId": "b", "blocked": 2, "intendedHpLoss": 3}),
        ("atk", {"side": "Player", "done": True, "by": "x"}),
        ("damageCalc", {**boost, "before": 10, "after": 15, "modifiers": [{"sourceSlot": 0}]}),
        ("damageResolved", {**boost, "originalTargetId": 5, "damageId": "c", "blocked": 0, "intendedHpLoss": 15,
                            "hpLost": 15}),
        ("hp", {"c": "Nibbit", "targetId": 5, "d": -6, "hp": 14}),
        ("hit", {**enemy, "sourceSlot": 1, "total": 6, "unb": 6, "damageId": "c", "card": STRIKE}),
        ("side0", {"side": "Enemy"}),
        ("hit", {"t": "P", "by": "Nibbit", "unb": 4, "blk": 3, "targetSlot": 0}),
        ("hp", {"c": "P", "d": -4, "hp": 70, "targetSlot": 0}),
        ("hit", {"t": "P", "by": "Nibbit", "unb": 2, "blk": 1, "targetSlot": 1}),
        ("hp", {"c": "P", "d": -2, "hp": 60, "targetSlot": 1}),
        ("side1", {"side": "Enemy"}),
        ("turn0", {"turn": 2, "energy": 3, "targetSlot": 0}),
        ("turn0", {"turn": 2, "energy": 3, "targetSlot": 1}),
        ("fight1", {}),
    ]])


def two_page():
    at = {"fight": 0, "enc": "NIBBIT", "turn": 1}
    hit = {**at, "dealt": 10, "card": STRIKE, "enemy": "Nibbit"}
    support = {"from": 0, "to": 1, "block": 6, "damage": 5, "damageReduced": 3, "damageRedirected": 5, "draw": 1,
               "energy": 2, "energySaved": 2, "extraPlays": 1, "freePlays": 1, "generated": 1, "transferred": 1}
    row = {"floor": 1, "taken": 6, "enemyTurns": 1, "arrived": 10.0,
           "incomingBySlot": [{"taken": 4, "blocked": 3}, {"taken": 2, "blocked": 1}],
           "removed": 14, "overkillDealt": 7, "overkillBest": 7,
           "playBySlot": [{"draw": 0.5, "played": 0.5, "spent": 0.5, "listPrice": 0.5, "junk": 0.0},
                          {"draw": 0.5, "played": 1.0, "spent": 0.0, "listPrice": 1.5, "junk": 0.5}],
           "resourcesBySlot": [{"resourceTurns": 2}, {"resourceTurns": 2}],
           "supportBySlot": [support],
           "turnPeakBySlot": [{"from": 0, "to": 1, "damage": 5, "damageTurn": 1, "block": 6, "blockTurn": 1}],
           "cardsGivenBySlot": [2, 0], "debuffsBySlot": [1, 0]}
    records = {"events": 39, "attributed": True,
               "damageInTurn": {**at, "n": 17, "parts": {"own": 17}, "dealt": 10, "overkill": 7},
               "largestHit": {**hit, "n": 17, "overkill": 7}, "mostOverkill": {**hit, "n": 7},
               "overkillTotal": 7, "blockTotal": 11,
               "energyInTurn": {**at, "n": 4, "start": 3, "fromCards": 1, "mostFromCards": {**at, "n": 1}}}
    return {"build": BUILD, "measured": [row], "records": records, "help": help_rows(),
            "botHealth": {"errors": 0}}


MADE = {1: (solo_events, solo_page), 2: (two_events, two_page)}


def judge(party, pub=None, source=None, events=None, other_logs=(), parser=cp.PEAK_PARSER):
    """{rule: (checked, failures, unjudged reasons)} of all six rules."""
    make_events, make_page = MADE[party]
    events = events or make_events()
    source = source or doc(party)
    run = cp.Run(pub or make_page(), source, 0, cp.facts_of(events, 0, source, source), None,
                 other_logs=other_logs, parser=parser, raw_log=events)
    out = {}
    for rule in mod_log.RULES:
        try:
            n, bad, *unjudged = rule.fn(run)
            out[rule.name] = n, bad, unjudged[0] if unjudged else []
        except base.NotJudged as why:
            out[rule.name] = 0, [], [str(why)]
    return out


def failing(results):
    return {name for name, (_, bad, _) in results.items() if bad}


@pytest.mark.parametrize("party", [1, 2])
def test_a_right_page_passes_every_rule(party):
    results = judge(party)
    assert {name: (bad, unjudged) for name, (_, bad, unjudged) in results.items() if bad or unjudged} == {}
    nothing = {name for name, (n, _, _) in results.items() if not n}
    assert nothing == {"log_unsettled"} | ({"log_support"} if party == 1 else set())


ROW, REC = ("measured", 0), ("records",)


def cases():
    taken = [ROW + (k,) for k in ("taken", "enemyTurns", "arrived")]
    damage = [ROW + (k,) for k in ("removed", "overkillDealt", "overkillBest")]
    plays = ("draw", "played", "spent", "listPrice", "junk")
    records = []
    for name, keys in (("damageInTurn", ("n", "turn", "enc", "dealt", "overkill")),
                       ("largestHit", ("n", "turn", "enc", "dealt", "card", "enemy", "overkill")),
                       ("mostOverkill", ("n", "turn", "enc", "dealt", "card", "enemy")),
                       ("energyInTurn", ("n", "turn", "enc", "start", "fromCards"))):
        records += [REC + (name, k) for k in keys]
    records += [REC + ("energyInTurn", "mostFromCards", k) for k in ("n", "turn", "enc")]
    records += [REC + ("overkillTotal",), REC + ("blockTotal",), REC + ("damageInTurn", "parts", "own")]
    helps = [("botHealth", "errors"), ("help", 0, "options", 1, "id"), ("help", 0, "call", "pick"),
             ("help", 0, "asked"), ("help", 0, "repeats", 0, "call", "pick"), ("help", 0, "taken", 0),
             ("help", 0, "followed"), ("help", 0, "followedCall"), ("help", 1, "taken"),
             ("help", 1, "followedCall")]
    for party in (1, 2):
        slots = range(party)
        for path in taken + [ROW + ("incomingBySlot", s, k) for s in slots for k in ("taken", "blocked")]:
            yield party, "log_taken", path
        for path in damage:
            yield party, "log_damage", path
        for path in records:
            yield party, "log_records", path
        for path in helps:
            yield party, "help_taken", path
    for k in plays + ("stars",):
        yield 1, "log_plays", ROW + (k,)
    for s in (0, 1):
        for k in plays:
            yield 2, "log_plays", ROW + ("playBySlot", s, k)
        yield 2, "log_plays", ROW + ("resourcesBySlot", s, "resourceTurns")
        for name in ("cardsGivenBySlot", "debuffsBySlot"):
            yield 2, "log_support", ROW + (name, s)
    for k in mod_log.SUPPORT_KEYS:
        yield 2, "log_support", ROW + ("supportBySlot", 0, k)
    for k in ("damage", "damageTurn", "block", "blockTurn"):
        yield 2, "log_support", ROW + ("turnPeakBySlot", 0, k)


def wrong(value):
    if isinstance(value, bool):
        return not value
    if isinstance(value, (int, float)):
        return value + 1
    return value + "_X"


def change(page, path):
    at = page
    for key in path[:-1]:
        at = at[key]
    at[path[-1]] = wrong(at[path[-1]])
    return page


@pytest.mark.parametrize("party,rule,path", list(cases()),
                         ids=lambda v: ".".join(map(str, v)) if isinstance(v, tuple) else str(v))
def test_a_changed_figure_fails_only_its_rule(party, rule, path):
    assert failing(judge(party, change(MADE[party][1](), path))) == {rule}


@pytest.mark.parametrize("party,seat", [(1, 0), (2, 0), (2, 1)])
def test_hp_lost_that_the_run_file_does_not_show_fails(party, seat):
    source = doc(party)
    source["map_point_history"][0][0]["player_stats"][seat]["damage_taken"] += 1
    assert failing(judge(party, source=source)) == {"log_taken"}


FIGHT_RULES = ("log_taken", "log_damage", "log_plays", "log_support")


@pytest.mark.parametrize("party", [1, 2])
def test_a_fight_with_a_turn_taken_back_is_not_judged(party):
    events = [(e["f"], e["k"], e["a"]) for e in two_events() if party == 2] or \
             [(e["f"], e["k"], e["a"]) for e in solo_events()]
    slot = {} if party == 1 else {"targetSlot": 0}
    events.insert(-1, (0, "turn0", {"turn": 1, "energy": 3, **slot}))  # the turn number goes down
    results = judge(party, events=numbered(events))
    for name in FIGHT_RULES[:3 if party == 1 else 4]:
        assert results[name] == (0, [], ["a turn of the fight was taken back"]), name


def test_a_log_that_names_no_seats_is_not_judged():
    events = two_events()
    for e in events:
        for key in ("sourceSlot", "targetSlot"):
            e["a"].pop(key, None)
    results = judge(2, events=events)
    for name in ("log_taken", "log_plays", "log_support"):
        assert results[name] == (0, [], ["the log names no seats"]), name
    assert results["log_records"] == (0, [], ["no seats"])


@pytest.mark.parametrize("party", [1, 2])
def test_a_fight_cut_off_in_the_log_is_not_judged(party):
    # An unfinished fight with another after it is dropped from the public events, so the row has no fight.
    events = [(e["f"], e["k"], e["a"]) for e in MADE[party][0]() if e["k"] != "fight1"]
    events += [(1, "fight0", {"enc": "ENCOUNTER.OTHER"}), (1, "fight1", {})]
    results = judge(party, events=numbered(events))
    for name in FIGHT_RULES[:3 if party == 1 else 4]:
        assert results[name] == (0, [], ["the row's fight cannot be found in the log"]), name


@pytest.mark.parametrize("party", [1, 2])
def test_each_figure_is_compared_with_the_copy_of_the_log_the_page_was_read_from(party):
    shorter = MADE[party][0]()
    extra = [(e["f"], e["k"], e["a"]) for e in shorter]
    extra.insert(-1, ("fight0", "draw1", {"card": STRIKE, "hand": True, "targetSlot": 0}))
    longer = numbered([(0, k, a) for _, k, a in extra])
    # the kept (longer) log draws one card more than the upload the page was read from
    results = judge(party, events=longer, other_logs=[(doc(party), shorter)])
    assert failing(results) == set()
    assert results["log_plays"][0] and results["log_records"][0]


@pytest.mark.parametrize("party", [1, 2])
def test_a_fight_the_page_lost_to_a_shorter_log_fails(party):
    shorter = MADE[party][0]()
    earlier = [("fight0", {"enc": "ENCOUNTER.SLIME"}), ("fight1", {})]
    longer = numbered([(0, k, a) for k, a in earlier] + [(1, e["k"], e["a"]) for e in shorter])
    source = doc(party)
    source["map_point_history"][0].insert(0, {**copy.deepcopy(source["map_point_history"][0][0]),
                                              "rooms": [{"model_id": "ENCOUNTER.SLIME"}]})
    page = MADE[party][1]()
    page["measured"][0]["floor"] = 2
    bad = judge(party, page, source, events=longer, other_logs=[(source, shorter)])["log_taken"][1]
    assert ("measured rows (a later, shorter log replaced the fuller one)", 1, 2) in bad


def test_a_translated_pet_is_not_taken_for_the_enemy_it_hits():
    fight = mod_log.Fight(numbered([(0, k, a) for k, a in [
        ("fight0", {"enc": ENC}),
        ("snap", {"creatures": [{"c": "Pet", "pow": {"POWER.DIE_FOR_YOU_POWER": 1}}, {"c": "Slime", "pow": {}}]}),
        ("hit", {"by": "Pet", "t": "Slime", "unb": 5}),
        ("hit", {"by": "Slime", "t": "Pet", "unb": 1}),
    ]]), [])
    pets = mod_log.pets_of(fight)
    assert "Pet" in pets and "Slime" not in pets


@pytest.mark.parametrize("party", [1, 2])
def test_an_offered_card_the_page_left_off_is_named(party):
    source = doc(party)
    source["slay_my_stats_mod"]["help"][0]["options"].append("CARD.SOMEMOD-CARD")
    bad = judge(party, source=source)["help_taken"][1]
    assert [field for field, _, _ in bad] == ["help floor 1 card options (cards left off)"]


@pytest.mark.parametrize("party", [1, 2])
def test_records_no_copy_of_the_log_explains_fail(party):
    page = MADE[party][1]()
    page["records"]["events"] += 1
    n, bad, unjudged = judge(party, page)["log_records"]
    assert (n, [field for field, _, _ in bad], unjudged) == (1, ["records.events"], [])


@pytest.mark.parametrize("party", [1, 2])
def test_a_fight_with_no_hp_events_leaves_hp_lost_unjudged(party):
    events = [e for e in MADE[party][0]() if e["k"] != "hp"]
    page = MADE[party][1]()
    page["records"]["events"] = len(events)
    n, bad, unjudged = judge(party, page, events=events)["log_taken"]
    assert not bad and unjudged == ["the fight's log holds no HP events"] * party


@pytest.mark.parametrize("logged", [("hit",), ("recv",), ("hit", "recv")])
def test_a_blow_logged_as_hit_recv_or_both_counts_once(logged):
    blow = {"t": "P", "by": "Nibbit", "unb": 4, "blk": 3, "damageId": 7}
    events = numbered([(0, "fight0", {}), *[(0, k, blow) for k in logged], (0, "fight1", {})])
    run = cp.Run(solo_page(), doc(1), 0, None, None, raw_log=events)
    s = mod_log.sums(run, mod_log.Fight(events, []))
    assert (s["taken"], s["blocked"]) == ([4], [3])


@pytest.mark.parametrize("party", [1, 2])
def test_a_log_that_stops_before_the_fight_ended_is_not_judged(party):
    events = numbered([(e["f"], e["k"], e["a"]) for e in MADE[party][0]() if e["k"] != "fight1"])
    last = {e["a"].get("targetSlot", 0): e["a"]["hp"] for e in events if e["k"] == "hp" and e["a"]["c"] == "P"}
    page = MADE[party][1]()
    page["records"]["events"] = len(events)
    source = doc(party)
    stats = source["map_point_history"][0][0]["player_stats"]
    for seat in range(party):
        stats[seat]["current_hp"] = last[seat]
    assert judge(party, page, source, events)["log_taken"][0] > 0
    stats[0]["current_hp"] = 0  # the run went on to lose HP the log does not hold
    assert judge(party, page, source, events)["log_taken"] == (0, [], ["the log stops before the fight ended"] * 1)


@pytest.mark.parametrize("party", [1, 2])
def test_hp_lost_on_the_floor_before_the_fight_opens_counts(party):
    slot = {} if party == 1 else {"targetSlot": 0}
    events = [(e["f"], e["k"], e["a"]) for e in MADE[party][0]()]
    events.insert(0, (0, "hp", {"c": "P", "d": -1, "hp": 74, **slot}))
    events = numbered(events)
    page = MADE[party][1]()
    page["records"]["events"] = len(events)
    source = doc(party)
    stats = source["map_point_history"][0][0]["player_stats"][0]
    stats["damage_taken"] += 1
    assert failing(judge(party, page, source, events)) == {"log_taken"}  # no max HP lost: not this floor's
    stats["max_hp_lost"] = 1
    assert not judge(party, page, source, events)["log_taken"][1]


# -- known mistakes --------------------------------------------------------------

def labels(name, pub, source, events, other_logs=()):
    """[(field, published, expected, label)] of one rule's failures, as the check reports them."""
    run = cp.Run(pub, source, 0, cp.facts_of(events, 0, source, source), None, other_logs=other_logs,
                 raw_log=events)
    rule = next(r for r in mod_log.RULES if r.name == name)
    return run, rule, [(*row, cp._why(rule, run, *row)[1]) for row in rule.fn(run)[1]]


def still_new(run, rule, field, published, expected):
    other = published + 1 if type(published) is int or type(published) is float else ["SOMETHING_ELSE"]
    assert cp._why(rule, run, field, other, expected) == (None, None)


def left_out_case(killing, version="v0.0.19"):
    """A solo page that counts 4 of the 9 HP two hits took: the second hit has no recv."""
    blow = {"t": "P", "by": "Nibbit", "unb": 5, "blk": 0}
    events = [(e["f"], e["k"], e["a"]) for e in solo_events()]
    first = next(i for i, e in enumerate(events) if e[1] == "hp" and e[2]["c"] == "P")
    events.insert(first + 1, (0, "recv", {"t": "P", "by": "Nibbit", "unb": 4, "blk": 3}))
    events[first + 2:first + 2] = [(0, "hp", {"c": "P", "d": -5, "hp": 0 if killing else 65}), (0, "hit", blow)]
    page = solo_page()
    page["measured"][0]["incomingBySlot"] = [{"taken": 9, "blocked": 3}]
    source = doc(1)
    source["slay_my_stats_mod"]["version"] = version
    source["map_point_history"][0][0]["player_stats"][0]["damage_taken"] = 9
    events = numbered(events)
    page["records"]["events"] = len(events)
    return page, source, events


@pytest.mark.parametrize("killing,label", [(True, "killing blow lost"), (False, "missing recv events")])
def test_a_hit_the_parser_left_out_is_labelled_and_another_wrong_value_is_not(killing, label):
    run, rule, rows = labels("log_taken", *left_out_case(killing))
    assert [field for field, *_ in rows] == ["measured floor 1 taken", "measured floor 1 arrived"]
    for field, published, expected, known in rows:
        assert known.startswith(label)
        still_new(run, rule, field, published, expected)


def test_a_missing_recv_in_another_mod_version_is_new():
    _, _, rows = labels("log_taken", *left_out_case(False, "v0.0.20"))
    assert rows and {known for *_, known in rows} == {None}


def test_rows_a_shorter_log_replaced_are_labelled():
    shorter = solo_events()
    longer = numbered([(0, "fight0", {"enc": "ENCOUNTER.SLIME"}), (0, "fight1", {})]
                      + [(1, e["k"], e["a"]) for e in shorter])
    source = doc(1)
    source["map_point_history"][0].insert(0, {**copy.deepcopy(source["map_point_history"][0][0]),
                                              "rooms": [{"model_id": "ENCOUNTER.SLIME"}]})
    page = solo_page()
    page["measured"][0]["floor"] = 2
    run, rule, rows = labels("log_taken", page, source, longer, [(source, shorter)])
    (field, published, expected, known), = [r for r in rows if r[0].startswith("measured rows")]
    assert known.startswith("a later, shorter log")
    still_new(run, rule, field, published, expected)


def _events_happened(*names):
    return {"event_choices": [{"title": {"key": f"E.pages.A.options.{n}.title"}} for n in names]}


EVENT_OPTIONS = [f"E.pages.A.options.{n}" for n in ("ONE", "TWO", "THREE")]


@pytest.mark.parametrize("kind,options,shown,happened,excused", [
    ("rest", ["SMITH", "HEAL", "DIG"], "SMITH", {"rest_site_choices": ["HEAL", "DIG"]}, True),
    ("event", EVENT_OPTIONS, EVENT_OPTIONS[0], _events_happened("TWO", "THREE"), True),
    # one other option: the site takes it, so a row still showing the click is stale
    ("rest", ["SMITH", "HEAL"], "SMITH", {"rest_site_choices": ["HEAL"]}, False),
    ("event", EVENT_OPTIONS, EVENT_OPTIONS[0], _events_happened("TWO"), False),
    ("event", ["BIG_MUSHROOM", "FRAGRANT_MUSHROOM"], "BIG_MUSHROOM", _events_happened("FRAGRANT_MUSHROOM"), False),
    ("ancient", ["PRISMATIC_GEM", "SEA_GLASS"], "PRISMATIC_GEM", {"ancient_choice": [
        {"TextKey": "NECROBINDER", "title": {"key": "SEA_GLASS.NECROBINDER.title"}, "was_chosen": True}]}, False)])
def test_a_first_click_the_run_file_contradicts_is_labelled(kind, options, shown, happened, excused):
    source = doc(1)
    source["map_point_history"][0][0]["player_stats"][0].update(happened)
    source["slay_my_stats_mod"]["help"] = [{"kind": kind, "floor": 1, "options": options, "taken": shown}]
    pub = {**solo_page(), "help": [{"kind": kind, "floor": 1, "options": options, "taken": shown}]}
    run, rule, rows = labels("help_taken", pub, source, solo_events())
    (field, published, expected, known), = rows
    assert known.startswith("the mod keeps the first option") if excused else known is None
    still_new(run, rule, field, published, expected)


def test_a_shop_whose_log_lists_no_buy_is_labelled():
    source = doc(1)
    screen = [{"id": BASH, "mark": "green"}]
    source["slay_my_stats_mod"]["help"] = [{"kind": "shop", "floor": 1, "options": screen, "taken": []}]
    row = {"kind": "shop", "floor": 1, "options": screen, "taken": [BASH], "takenFrom": "run", "followed": False}
    run, rule, rows = labels("help_taken", {**solo_page(), "help": [row]}, source, solo_events())
    (field, published, expected, known), = rows
    assert known == "the mod's log lists nothing bought"
    assert cp._why(rule, run, field, True, False) == (None, None)


def test_a_hyphen_card_left_off_is_labelled():
    source = doc(1)
    source["slay_my_stats_mod"]["help"][0]["options"].append("CARD.SOMEMOD-CARD")
    run, rule, rows = labels("help_taken", solo_page(), source, solo_events())
    (field, published, expected, known), = rows
    assert known.startswith("the site drops card ids with a hyphen")
    still_new(run, rule, field, published, expected)
    assert cp._why(rule, run, field, published, expected + [ANGER + " X"]) == (None, None)


def test_extra_damage_on_a_body_left_standing_is_not_support():
    events = [(e["f"], e["k"], e["a"]) for e in two_events()]
    boosted = next(i for i, e in enumerate(events) if e[1] == "damageCalc" and e[2].get("action") == 9)
    events.insert(boosted, (0, "hp", {"c": "Nibbit", "targetId": 5, "d": mod_log.SENTINEL,
                                       "hp": mod_log.SENTINEL}))
    run = cp.Run(two_page(), doc(2), 0, None, None, raw_log=numbered(events))
    support = mod_log.support_of(run, mod_log.fights_of(run)[0])
    assert support.total[0, 1]["damage"] == 0 and support.total[0, 1]["block"] == 6


def test_hp_the_terminal_modifier_cut_on_entering_counts():
    events = [(e["f"], e["k"], e["a"]) for e in solo_events()]
    events[0] = (0, "fight0", {"enc": ENC, "hp": 74})
    events = numbered(events)
    source = doc(1)
    node = source["map_point_history"][0][0]
    node["player_stats"][0].update(damage_taken=5, max_hp_lost=1)
    source["map_point_history"][0].insert(0, {"map_point_type": "rest_site", "rooms": [],
                                              "player_stats": [{"current_hp": 75}]})
    page = solo_page()
    page["measured"][0]["floor"] = 2
    page["help"] = []

    def bad():
        run = cp.Run(page, source, 0, cp.facts_of(events, 0, source, source), None, raw_log=events)
        return [field for field, _, _ in mod_log.rule_taken(run)[1]]

    missed = ["measured floor 2 seat 0 HP lost in log", "measured floor 2 arrived over a log that misses damage"]
    assert bad() == missed  # no modifier: nothing explains the 1
    source["modifiers"] = [{"id": "MODIFIER.TERMINAL"}]
    assert bad() == []
    node["player_stats"][0]["damage_taken"] = 6
    assert bad() == missed


def test_a_log_with_no_hp_change_of_the_player_is_judged_by_the_hp_it_opens_and_closes_on():
    events = [(e["f"], e["k"], e["a"]) for e in solo_events() if not (e["k"] == "hp" and e["a"]["c"] == "P")]
    events[0] = (0, "fight0", {"enc": ENC, "hp": 66})
    events[-1] = (0, "fight1", {"hp": 41})
    events = numbered(events)
    source = doc(1)
    for lost, failed in ((25, False), (24, True)):
        source["map_point_history"][0][0]["player_stats"][0]["damage_taken"] = lost
        run = cp.Run(solo_page(), source, 0, cp.facts_of(events, 0, source, source), None, raw_log=events)
        assert any("HP lost" in field for field, _, _ in mod_log.rule_taken(run)[1]) is failed


def test_the_hp_a_fight_opens_and_closes_on_does_not_vouch_for_the_breakdown():
    events = [(e["f"], e["k"], e["a"]) for e in solo_events() if not (e["k"] == "hp" and e["a"]["c"] == "P")
              and not (e["k"] == "recv" and e["a"].get("t") == "P")]
    events[0] = (0, "fight0", {"enc": ENC, "hp": 66})
    events[-1] = (0, "fight1", {"hp": 41})
    events = numbered(events)
    source = doc(1)
    source["map_point_history"][0][0]["player_stats"][0]["damage_taken"] = 25
    page = solo_page()
    run = cp.Run(page, source, 0, cp.facts_of(events, 0, source, source), None, raw_log=events)
    assert any("misses damage" in field for field, _, _ in mod_log.rule_taken(run)[1])


def test_a_breakdown_published_over_a_log_that_misses_damage_fails():
    events = numbered([(e["f"], e["k"], e["a"]) for e in solo_events()])
    source = doc(1)
    stats = source["map_point_history"][0][0]["player_stats"][0]
    stats["damage_taken"] = stats.get("damage_taken", 0) + 20

    def bad():
        run = cp.Run(page, source, 0, cp.facts_of(events, 0, source, source), None, raw_log=events)
        return [field for field, _, _ in mod_log.rule_taken(run)[1] if "misses damage" in field]

    page = solo_page()
    assert bad() == ["measured floor 1 arrived over a log that misses damage"]
    del page["measured"][0]["arrived"]
    assert bad() == []


def test_what_was_lost_outside_the_fight_excuses_only_that_much():
    def short(taken, before=0, closed=True, after=(), blow=False, file_damage=0, row=None, cut=0):
        events = [("fight0", {"enc": ENC, "hp": 50}),
                  ("snap", {"creatures": [{"you": True, "hp": 50}]}),
                  ("recv", {"by": "Nibbit", "t": "P", "unb": taken, "blk": 0})]
        if blow:
            events += [("hit", {"by": "P", "t": "P", "unb": 4, "ovk": 2}), ("die", {"c": "P"})]
        events = numbered([(0, k, a) for k, a in [*events, *([("fight1", {})] if closed else []), *after]])
        end = next((i + 1 for i, e in enumerate(events) if e["k"] == "fight1"), len(events))
        fight = mod_log.Fight(events[:end], events[end:])
        source = doc(1)
        source["map_point_history"][0].insert(0, {"player_stats": [{"current_hp": 50 + before, "max_hp": 80}]})
        source["map_point_history"][0][1]["player_stats"][0]["damage_taken"] = file_damage
        run = cp.Run(solo_page(), source, 0, cp.facts_of(events, 0, source, source), None, raw_log=events)
        return mod_log.breakdown_short(run, fight, 2, row or taken, cut)

    assert not short(6, before=5, closed=False, file_damage=11)
    assert short(6, before=1, file_damage=16)
    # the cut as the room opened and the HP the fight opened short of are one loss
    assert not short(6, cut=5, file_damage=11)
    assert short(6, before=5, cut=5, file_damage=16)
    assert not short(6, after=[("hp", {"c": "P", "d": -4, "hp": 40})], file_damage=10)
    assert not short(6, closed=False, blow=True, file_damage=10)
    assert short(6, closed=False, blow=True, file_damage=19)
    # a second death's overkill counts too, or it would cover for damage the log lacks
    again = [("hit", {"by": "Nibbit", "t": "P", "unb": 5, "ovk": 8}), ("die", {"c": "P"})]
    assert not short(6, closed=False, after=again, blow=True, file_damage=15, row=19)
    assert short(6, closed=False, after=again, blow=True, file_damage=17, row=19)


def test_the_hp_taken_as_the_room_opened_excuses_only_itself():
    events = [(e["f"], e["k"], e["a"]) for e in solo_events()]
    del events[next(i for i, (_, k, a) in enumerate(events) if k == "hit" and a.get("t") == "P")]  # the log misses a hit, though its HP changes still add up
    events.insert(0, (0, "hp", {"c": "P", "d": -1, "hp": 65}))
    events = numbered(events)
    source = doc(1)
    stats = source["map_point_history"][0][0]["player_stats"][0]
    stats.update(damage_taken=stats["damage_taken"] + 1, max_hp_lost=1)
    page = solo_page()
    page["measured"][0].update(taken=0, arrived=0.0, incomingBySlot=[{"taken": 0, "blocked": 0}])
    run = cp.Run(page, source, 0, cp.facts_of(events, 0, source, source), None, raw_log=events)
    assert any("misses damage" in field for field, _, _ in mod_log.rule_taken(run)[1])


def test_a_floor_listed_as_unsettled_must_be_one_the_log_cannot_settle():
    source = doc(1)
    source["map_point_history"][0][0]["rooms"][0]["turns_taken"] = 2

    def bad(events, floor=1, row=False):
        page = {**solo_page(), "logUnsettled": [floor]}
        if not row:
            page["measured"] = []
        events = numbered(events)
        run = cp.Run(page, source, 0, cp.facts_of(events, 0, source, source), None, raw_log=events)
        return [expected for _, _, expected in mod_log.rule_unsettled(run)[1]]

    clean = [(e["f"], e["k"], e["a"]) for e in solo_events()]
    clean[-1] = (0, "fight1", {"round": 2})
    assert bad(clean) == ["the log settles this fight"]
    assert bad(clean, row=True) == ["has a measured row"]
    assert bad(clean, floor=9) == ["not a fight floor"]
    assert bad(clean[:-1]) == []  # cut off
    assert bad(clean + clean) == []  # logged twice, met once


def test_a_power_played_again_without_returning_to_hand_was_taken_back():
    play = (0, "play1", {"card": "CARD.P", "instance": 3, "auto": False, "playIndex": 0})
    pile = lambda a, b: (0, "pile", {"card": "CARD.P", "from": a, "to": b})
    plays = [play, pile("Play", ""), play]
    for events, taken in ((plays, True), (plays[:2] + [pile("", "Hand")] + plays[2:], False)):
        fight = mod_log.Fight(numbered([(0, "fight0", {}), *events]), [])
        assert mod_log.replayed_card(fight) is taken


def test_junk_added_before_the_first_turn_is_labelled():
    events = [(e["f"], e["k"], e["a"]) for e in solo_events()]
    events.insert(1, (0, "enter", {"card": SLIMED}))
    events = numbered(events)
    page = solo_page()
    page["records"]["events"] = len(events)
    run, rule, rows = labels("log_plays", page, doc(1), events)
    (field, published, expected, known), = rows
    assert (field, published, expected) == ("measured floor 1 junk", 1, 2)
    assert known.startswith("cards added before the first turn")
    still_new(run, rule, field, published, expected)


# -- damageInTurn since parser 36: pet and no-dealer damage, its parts, and pet overkill --------------

def pet_events():
    """solo_events with a pet hit and a Poison tick in turn 2."""
    events = solo_events()
    at = next(i for i, e in enumerate(events) if e["k"] == "fight1")
    pet = {"t": "Nibbit", "targetId": 5, "by": "Osty", "enemy": True, "total": 3, "unb": 3, "ovk": 2}
    events.insert(at, {"q": 0, "t": 1, "f": 0, "k": "hit", "a": pet})
    return numbered([(e["f"], e["k"], e["a"]) for e in events])


def pet_page(**peak):
    page = solo_page()
    page["records"]["events"] += 1
    page["records"]["damageInTurn"].update({"n": 18, "parts": {"own": 13, "pet": 5}, "dealt": 9, "overkill": 9, **peak})
    page["records"]["overkillTotal"] = 9
    return page


def both(page, events=None, parser=cp.PEAK_PARSER):
    """{rule: failing fields} of the two rules that compare the peak."""
    events = events or pet_events()
    source = doc(1)
    run = cp.Run(page, source, 0, cp.facts_of(events, 0, source, source), None, parser=parser, raw_log=events)
    return {name: [field for field, _, _ in cp.BY_NAME[name].fn(run)[1]] for name in ("log_records", "peak_damage")}


def test_a_peak_with_pet_damage_passes_both_rules():
    assert both(pet_page()) == {"log_records": [], "peak_damage": []}


@pytest.mark.parametrize("planted,field", [
    ({"n": 13, "parts": {"own": 13}, "dealt": 6, "overkill": 7}, "records.damageInTurn.n"),  # own hits only
    ({"turn": 1}, "records.damageInTurn.turn"),
    ({"parts": {"own": 12, "pet": 6}}, "records.damageInTurn.parts"),
    ({"parts": {"own": 13, "pet": 4}}, "records.damageInTurn.parts add up"),
])
def test_a_planted_peak_mistake_fails_both_rules(planted, field):
    assert all(field in fields for fields in both(pet_page(**planted)).values())


def test_an_overkill_total_without_the_pet_fails_both_rules():
    page = pet_page()
    page["records"]["overkillTotal"] = 7
    assert both(page) == {"log_records": ["records.overkillTotal", "records.overkillTotal (own hits)"],
                          "peak_damage": ["records.overkillTotal"]}


def test_a_peak_that_unowned_damage_could_change_is_not_recorded():
    events = two_events()
    at = next(i for i, e in enumerate(events) if e["k"] == "side0")
    events.insert(at, {"q": 0, "t": 1, "f": 0, "k": "hit", "a": {"t": "Nibbit", "by": "Osty", "total": 30, "unb": 30}})
    events = numbered([(e["f"], e["k"], e["a"]) for e in events])
    page = two_page()
    page["records"]["events"] = 40
    assert "records.damageInTurn.n" in failing_fields(page, events)
    del page["records"]["damageInTurn"]
    assert not any(f.startswith("records.damageInTurn") for f in failing_fields(page, events))


def failing_fields(page, events):
    return [field for field, _, _ in judge(2, page, events=events)["log_records"][1]]


def test_a_profile_from_before_the_new_peak_leaves_the_two_figures_unjudged():
    page = pet_page(n=999)
    page["records"]["overkillTotal"] = 999
    _, bad, unjudged = judge(1, page, events=pet_events(), parser=35)["log_records"]
    assert bad == [] and [u.split(":")[0] for u in unjudged] == ["damageInTurn", "overkillTotal"]


def test_an_unregistered_part_field_fails_the_coverage_check():
    registry = coverage.load_registry()
    names = coverage.rule_names()
    parts = [f"run:records.damageInTurn.parts.{p}" for p in cp.PEAK_PARTS]
    found = dict.fromkeys(parts + ["run:records.damageInTurn.parts.thorns"], "made up")
    _, bad, _ = coverage.judge(found, registry, names, False)
    assert [field for field, _, _ in bad] == ["run:records.damageInTurn.parts.thorns"]


def test_unowned_damage_in_a_fight_with_an_undone_turn_leaves_a_missing_peak_unjudged(monkeypatch):
    events = two_events()
    at = next(i for i, e in enumerate(events) if e["k"] == "side0")
    events.insert(at, {"q": 0, "t": 1, "f": 0, "k": "hit", "a": {"t": "Nibbit", "by": "Osty", "total": 30, "unb": 30}})
    events = numbered([(e["f"], e["k"], e["a"]) for e in events])
    monkeypatch.setattr(mod_log, "replayed_card", lambda fight: True)
    page = two_page()
    page["records"]["events"] = len(events)
    del page["records"]["damageInTurn"]
    _, bad, unjudged = judge(2, page, events=events)["log_records"]
    assert not [f for f, _, _ in bad if f.startswith("records.damageInTurn")] and unjudged


def test_an_own_hit_a_wrong_cause_drops_is_found(monkeypatch):
    real = mod_log.fight_hp.read
    events = solo_events()
    dropped = mod_log.fight_hp.ref(next(e for e in events if e["a"].get("card") == BASH and e["k"] == "hit"))

    def wrong(events, *args):
        reading = real(events, *args)
        if dropped in reading.causes:
            reading.causes[dropped] = "ally"
        return reading

    monkeypatch.setattr(mod_log.fight_hp, "read", wrong)
    page = solo_page()  # what the parser would publish without the hit: turn 1's peak and no overkill
    peak = page["records"]["damageInTurn"]
    peak.update({"turn": 1, "n": 10, "parts": {"own": 10}, "dealt": 10, "overkill": 0})
    page["records"]["overkillTotal"] = 0
    fields = failing_fields_of(1, page, events)
    assert "records.damageInTurn.n (own hits)" in fields and "records.overkillTotal (own hits)" in fields


def failing_fields_of(party, page, events):
    return [field for field, _, _ in judge(party, page, events=events)["log_records"][1]]


def second_fight(*more):
    """solo_events, then a fight holding a pet turn of 40 that the recorder failed in."""
    events = [(e["f"], e["k"], e["a"]) for e in solo_events()]
    enemy = {"t": "Nibbit", "targetId": 9, "enemy": True}
    events += [(1, "fight0", {"enc": "ENCOUNTER.OTHER", "hp": 70}), (1, "turn0", {"turn": 1, "energy": 3}), *more,
               (1, "hit", {**enemy, "by": "Osty", "total": 37, "unb": 37, "ovk": 3}), (1, "err", {}),
               (1, "fight1", {})]
    return numbered(events)


def test_a_peak_below_a_pet_turn_of_an_incomplete_fight_fails():
    events = second_fight()
    page = solo_page()
    page["records"].update({"events": len(events), "overkillTotal": 10})
    assert failing_fields_of(1, page, events) == ["records.damageInTurn.n"]
    del page["records"]["damageInTurn"]
    assert failing_fields_of(1, page, events) == []


def test_a_total_over_overkill_of_an_unsettled_fight_fails():
    ally = {"c": "Nibbit", "targetId": 9}
    events = second_fight((1, "hp", {**ally, "d": 0, "hp": 50}), (1, "hp", {**ally, "d": -6, "hp": 44}),
                          (1, "hp", {**ally, "d": 0, "hp": 50}))  # back up with no event: an undo
    assert mod_log.fight_hp.read([e for e in events if e["f"] == 1]).touched
    page = solo_page()
    page["records"].update({"events": len(events), "overkillTotal": 10})
    del page["records"]["damageInTurn"]
    assert "records.overkillTotal" in failing_fields_of(1, page, events)
    del page["records"]["overkillTotal"]
    assert "records.overkillTotal" not in failing_fields_of(1, page, events)


def test_a_peak_that_rounds_to_zero_is_accepted(monkeypatch):
    events = numbered([(0, "fight0", {"enc": "ENCOUNTER.NIBBITS_WEAK", "damageSlots": 2}),
                       (0, "turn0", {"turn": 1, "energy": 3, "targetSlot": 0}), (0, "fight1", {})])
    zero = ({1: Counter(other=Fraction(1, 3))}, Counter(), 0, 0, Counter(), False)
    monkeypatch.setattr(cp, "_peak_fight", lambda *args: zero)
    page = two_page()
    page["records"] = {"events": len(events), "damageInTurn": {
        "n": 0, "fight": 0, "turn": 1, "enc": "NIBBITS_WEAK", "parts": {}, "dealt": None, "overkill": None}}
    assert not [f for f in failing_fields_of(2, page, events) if f.startswith("records.damageInTurn")]


def given_back(party, removed=True):
    """The fight's thief gives ANGER back: gained again with its old floor_added_to_deck."""
    source = doc(party)
    card = {"id": ANGER, "floor_added_to_deck": 0}
    for stats in source["map_point_history"][0][0]["player_stats"]:
        stats["cards_gained"] = [{"id": BASH}, dict(card)]
        if removed:
            stats["cards_removed"] = [dict(card)]
    return source


@pytest.mark.parametrize("party", [1, 2])
def test_a_stolen_card_given_back_is_not_a_pick(party):
    assert not judge(party, source=given_back(party))["help_taken"][1]
    page = MADE[party][1]()
    page["help"][0]["taken"] = [BASH, ANGER]  # the given back card published as picked
    bad = judge(party, pub=page, source=given_back(party))["help_taken"][1]
    assert any(field.endswith("card taken") for field, _, _ in bad)


def test_a_card_gained_and_not_removed_is_still_a_pick():
    bad = judge(1, source=given_back(1, removed=False))["help_taken"][1]
    assert any(field.endswith("taken (missing)") for field, _, _ in bad)


@pytest.mark.parametrize("party", [1, 2])
def test_help_an_earlier_upload_of_the_same_floors_holds_is_right(party, monkeypatch):
    monkeypatch.setattr(cp, "why_unpublishable", lambda d: None)  # the made-up run is under 3 floors
    full = doc(party)
    later = copy.deepcopy(full)
    del later["slay_my_stats_mod"]["help"]
    events = MADE[party][0]()

    def help_failures(copies, page):
        run = cp.Run(page, later, 0, cp.facts_of(events, 0, later, later), None, raw_log=events)
        run.copies = [*copies, later]
        return [field for field, _, _ in mod_log.rule_help(run)[1] if field.startswith("help")]

    assert help_failures([full], MADE[party][1]()) == []
    assert help_failures([], MADE[party][1]())  # no upload holds the screens
    wrong = MADE[party][1]()
    wrong["help"][0]["options"] = [{"id": "CARD.NOT_OFFERED"}]
    assert help_failures([full], wrong)


def test_a_taken_the_run_file_overrode_keeps_the_mods_own_and_is_still_checked():
    source = doc(1)
    source["slay_my_stats_mod"]["help"][1]["taken"] = "HEAL"  # clicked, but the run file shows SMITH
    events, make_page = MADE[1]

    def failures(**row):
        page = make_page()
        page["help"] = [page["help"][0], {**page["help"][1], "taken": "SMITH", "takenFrom": "run",
                                          "modTaken": "HEAL", "followedCall": True, **row}]
        return [field for field, _, _ in judge(1, pub=page, source=source)["help_taken"][1]]

    assert failures() == []
    assert any(f.endswith("rest modTaken") for f in failures(modTaken="SMITH"))
    assert any(f.endswith("rest taken") for f in failures(taken="HEAL", followedCall=False))


@pytest.mark.parametrize("options,taken,happened", [
    (["DIG", "SMITH"], "HEAL", {"rest_site_choices": ["HEAL"]}),  # another screen's choice on the floor
])
def test_a_rest_row_showing_a_choice_it_did_not_offer_fails(options, taken, happened):
    source = doc(1)
    source["map_point_history"][0][0]["player_stats"][0].update(happened)
    row = {"kind": "rest", "floor": 1, "options": options, "taken": taken, "takenFrom": "run", "modTaken": "DIG"}
    source["slay_my_stats_mod"]["help"] = [{"kind": "rest", "floor": 1, "options": options, "taken": "DIG"}]
    _, _, rows = labels("help_taken", {**solo_page(), "help": [row]}, source, solo_events())
    assert [(field, known) for field, _, _, known in rows] == [("help floor 1 rest taken", None)]


def test_a_relic_option_the_run_file_shows_is_right():
    source = doc(1)
    source["map_point_history"][0][0]["player_stats"][0].update(
        ancient_choice=[{"TextKey": "NECROBINDER", "title": {"key": "SEA_GLASS.NECROBINDER.title"},
                         "was_chosen": True}])
    row = {"kind": "ancient", "floor": 1, "options": ["PRISMATIC_GEM", "SEA_GLASS"], "taken": "SEA_GLASS"}
    source["slay_my_stats_mod"]["help"] = [dict(row)]
    assert judge(1, pub={**solo_page(), "help": [row]}, source=source)["help_taken"][1] == []


def test_a_shop_visit_is_counted_in_published_rows(monkeypatch):
    monkeypatch.setattr(cp, "why_unpublishable", lambda d: None)
    shop = lambda mark, **more: {"kind": "shop", "floor": 3, "options": [{"id": "CARD.A", "mark": mark}], **more}
    docs = [{"slay_my_stats_mod": {"help": entries}} for entries in
            ([shop("green"), shop("green", asked=False)], [shop("red")])]
    run = object.__new__(cp.Run)
    run.__dict__.update(doc=docs[1], copies=docs)
    assert run.carried("help", ("kind", "floor"))[("shop", 3)] == [shop("red")]  # a tie: the later upload
    docs[0]["slay_my_stats_mod"]["help"][1]["asked"] = True  # two rows beat one
    assert len(run.carried("help", ("kind", "floor"))[("shop", 3)]) == 2



def help_compared(page):
    """The counts rule_help adds for the solo page, and what the full check says of 800 runs like it.
    The fewest of each count are the solo page's own, times 800."""
    # Two screens with nothing taken: neither compares a card or a room, so neither may be counted as one.
    empty = [{"kind": "shop", "floor": 1, "options": [{"id": BASH}], "taken": []},
             {"kind": "card_select", "floor": 1, "options": [BASH], "taken": []}]
    source = doc(1)
    source["slay_my_stats_mod"]["help"] += empty
    if page["help"]:
        page = {**page, "help": [*page["help"], {**empty[0], "takenFrom": "run"}, empty[1]]}
    run = cp.Run(page, source, 0, cp.facts_of(solo_events(), 0, source, source), None, raw_log=solo_events())
    assert not [f for f, _, _ in mod_log.rule_help(run)[1] if " shop" in f or " card_select" in f]  # both rows are in the log and right
    checked = Counter({key: n * 800 for key, n in run.counts.items()})
    checked["help_taken"] = 61  # the fully judged runs, which no longer need to reach a fixed number
    return run.counts, checked


def help_page():
    """The solo page plus a card screen whose choice is the mod's own, which the run file holds."""
    page = solo_page()
    page["help"].append({k: v for k, v in page["help"][0].items() if k != "takenFrom"})
    return page


ROOMS, RUN_CARDS, MOD_CARDS = "room screens compared", "run file card screens compared", "mod card choices compared"


@pytest.mark.parametrize("plant,short", [
    (None, []),
    ("no rows judged", ["runs with help values compared", ROOMS, RUN_CARDS, MOD_CARDS]),
    ("room_agrees always None", [ROOMS]),
    ("run_picks lacks the mod's cards", [MOD_CARDS])])
def test_help_taken_fails_when_it_stops_comparing(monkeypatch, plant, short):
    rule = cp.BY_NAME["help_taken"]
    monkeypatch.setitem(rule.__dict__, "compared", tuple((what, label, 800) for what, label, _ in rule.compared))
    page = help_page()
    if plant == "no rows judged":
        page["help"] = []
    elif plant == "room_agrees always None":
        monkeypatch.setattr(mod_log, "room_agrees", lambda *a, **k: None)
    elif plant == "run_picks lacks the mod's cards":
        monkeypatch.setattr(mod_log, "run_picks", lambda *a: set())
    counts, checked = help_compared(page)
    if plant is None:
        assert [counts[base.COMPARED, "help_taken", what] for what, _, _ in rule.compared] == [1, 1, 1, 1]
    assert [label for label, _, _ in cp.short_compared(rule, checked)] == short
    assert cp.unchecked(["help_taken"], checked, True) == (["help_taken"] if short else [])
    assert cp.unchecked(["help_taken"], Counter(), True) == ["help_taken"]
