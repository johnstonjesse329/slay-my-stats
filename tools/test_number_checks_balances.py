"""The gold and HP balance rules on a made-up run: what the floor's record explains passes, anything else
fails with its floor and player slot, and only the exact listed row is excused."""
import copy
import re
from collections import Counter
from dataclasses import replace

import pytest

import check_published as cp
from number_checks import balances as b, registry

RULES = {r.name: r for r in b.RULES}
NAMES = ("gold_balance", "hp_balance")


def record(gold=100, hp=50, max_hp=80, **more):
    return {"current_gold": gold, "current_hp": hp, "max_hp": max_hp, **more}


def steady():
    return [record(),
            record(90, 40, gold_gained=20, gold_spent=15, gold_lost=10, gold_stolen=5, damage_taken=15, hp_healed=5),
            record(90, 45, 85, max_hp_gained=10, max_hp_lost=5, hp_healed=5),
            record(90, 45, 85)]


def run_of(*seats, mine=0, rooms=(), won=False, deck=()):
    """rooms: every floor's rooms; deck: the cards of every seat."""
    history = [{"map_point_type": "monster", "rooms": list(rooms), "player_stats": list(row)} for row in zip(*seats)]
    doc = {"players": [{"id": i + 1, "deck": list(deck)} for i in range(len(seats))], "seed": "SEED",
           "start_time": 1000, "win": won, "map_point_history": [history]}
    return cp.Run({}, copy.deepcopy(doc), mine, None, cp.Game(card_types={}, known=frozenset()))


def judge(*seats, **more):
    """{rule: (rows judged, failures, not-judged entries)}"""
    return {name: RULES[name].fn(run_of(*seats, **more)) for name in NAMES}


def failures(*seats, **more):
    return {name: bad for name, (_, bad, _) in judge(*seats, **more).items() if bad}


def with_floor(floor, **changed):
    out = steady()
    out[floor] = {**out[floor], **changed}
    return out


def test_a_run_that_adds_up_passes():
    assert judge(steady()) == {"gold_balance": (3, [], []), "hp_balance": (6, [], [])}


@pytest.mark.parametrize("key, name, field, shown, want", [
    ("current_gold", "gold_balance", "gold", 91, 90),
    ("current_hp", "hp_balance", "hp", 41, 40),
    ("max_hp", "hp_balance", "max_hp", 81, 80),
])
def test_off_by_one_names_floor_and_slot(key, name, field, shown, want):
    planted = with_floor(1, **{key: shown})
    assert failures(planted)[name][0] == (f"slot 0 floor 1 {field}", shown, want)
    assert set(failures(planted)) == {name}


def two(before, after):
    """Failures of a run of three floors whose middle floor is `after`."""
    return failures([before, after, after_of(after)])


def after_of(s):
    return record(s["current_gold"], s["current_hp"], s["max_hp"])


def test_gold_stops_at_zero_on_a_loss():
    assert two(record(10), record(0, gold_lost=30)) == {}
    assert two(record(10), record(5, gold_lost=30, gold_gained=5)) == {}
    assert two(record(10), record(6, gold_lost=30, gold_gained=5))["gold_balance"]  # more than was gained after


def test_the_clamp_does_not_excuse_a_sum_above_zero():
    assert two(record(10), record(0, gold_lost=3))["gold_balance"] == [("slot 0 floor 1 gold", 0, 7)]
    assert two(record(hp=10), record(hp=0, damage_taken=3))["hp_balance"] == [("slot 0 floor 1 hp", 0, 7)]


def test_a_dead_player_holds_nothing():
    assert failures([record(), record(), record(0, 0, 0)]) == {}


def test_killed_only_on_the_last_floor():
    assert failures([record(), record(), record(hp=0, damage_taken=3)]) == {}
    assert two(record(), record(hp=0, damage_taken=3))["hp_balance"] == [("slot 0 floor 1 hp", 0, 47)]


def test_a_floor_without_a_record_is_skipped():
    assert judge([record(), None, record(5)]) == {"gold_balance": (0, [], []), "hp_balance": (0, [], [])}


@pytest.mark.parametrize("mine", (0, 1))
def test_a_teammates_mismatch_is_not_judged_by_the_row(mine):
    wrong = with_floor(1, current_gold=91, current_hp=39)
    seats = [steady(), steady()]
    seats[1 - mine] = wrong
    n, bad, unjudged = judge(*seats, mine=mine)["gold_balance"]
    assert (n, bad, unjudged) == (4, [], [b.TEAMMATE] * 2)  # of 6 rows: floor 1 and the floor after it
    assert judge(*seats, mine=mine)["hp_balance"][2] == [b.TEAMMATE] * 2
    seats = [steady(), steady()]
    seats[mine] = wrong
    assert failures(*seats, mine=mine)["gold_balance"][0][0] == f"slot {mine} floor 1 gold"


# -- an outright kill and the revive after the fight -----------------------------

FIGHT = {"model_id": "ENCOUNTER.SLUGS", "monster_ids": ["MONSTER.X"]}
SANDPIT = {"model_id": "ENCOUNTER.THE_INSATIABLE_BOSS", "monster_ids": ["MONSTER.X"]}
GAMBIT = {"id": "CARD.THE_GAMBIT", "floor_added_to_deck": 1}


def revive(cur=1, healed=1, party=2, **more):
    """HP failures of the uploader, down from 50 to `cur` on floor 1 with `healed` healed there."""
    mine = [record(), record(hp=cur, hp_healed=healed), record(hp=cur)]
    more.setdefault("rooms", [SANDPIT])
    return judge(mine, *[steady()[:1] * 3] * (party - 1), **more)["hp_balance"][1]


def test_a_teammate_killed_outright_holds_only_what_was_healed():
    assert revive() == [] and revive(cur=7, healed=7) == []
    assert revive(rooms=[FIGHT], deck=[GAMBIT]) == []
    assert revive(rooms=[FIGHT], deck=[{**GAMBIT, "id": "CARD.NEUROSURGE"}]) == []


@pytest.mark.parametrize("planted", [
    dict(cur=2),  # more than was healed
    dict(cur=0),
    dict(party=1),
    dict(rooms=[FIGHT]),  # nothing there kills outright
    dict(rooms=[{"model_id": "EVENT.X"}], deck=[GAMBIT]),  # no fight
    dict(rooms=[FIGHT], deck=[{**GAMBIT, "floor_added_to_deck": 2}]),  # not held yet
], ids=["more", "zero", "solo", "no-killer", "no-fight", "card-later"])
def test_the_revive_is_narrow(planted):
    assert revive(**planted)[0][0] == "slot 0 floor 1 hp"


def test_the_revive_on_the_last_floor_only_of_a_won_run():
    mine = [record(), record(hp=1, hp_healed=1)]
    last = dict(rooms=[SANDPIT])
    assert judge(mine, steady()[:1] * 2, **last)["hp_balance"][1] == [("slot 0 floor 1 hp", 1, 51)]
    assert judge(mine, steady()[:1] * 2, won=True, **last)["hp_balance"][1] == []


def test_max_hp_lost_can_cut_hp_without_record():
    def lost(hp, amount):
        return two(record(hp=80), record(hp=hp, max_hp=80 - amount, max_hp_lost=amount, damage_taken=4))
    assert lost(71, 5) == {} and lost(75, 1) == {}
    assert lost(70, 5)["hp_balance"] == [("slot 0 floor 1 hp", 70, 76)]  # more than the maximum lost
    assert lost(77, 5)["hp_balance"] == [("slot 0 floor 1 hp", 77, 76)]  # above the sum
    assert lost(0, 80)["hp_balance"] == [("slot 0 floor 1 hp", 0, 76)]
    assert two(record(hp=80), record(hp=75, damage_taken=4))["hp_balance"]  # no maximum lost


def test_full_hp_does_not_excuse_a_sum_above_it():
    assert two(record(hp=75), record(hp=80, hp_healed=20))["hp_balance"] == [("slot 0 floor 1 hp", 80, 95)]


def test_a_won_run_has_no_killing_floor():
    died = [record(), record(), record(hp=0, damage_taken=3)]
    assert judge(died)["hp_balance"][1] == []
    assert judge(died, won=True)["hp_balance"][1] == [("slot 0 floor 2 hp", 0, 47)]


def test_the_gold_clamp_needs_a_loss_on_the_floor():
    assert two(record(-5), record(0))["gold_balance"] == [("slot 0 floor 1 gold", 0, -5)]
    for loss in ("gold_lost", "gold_spent", "gold_stolen"):
        assert two(record(10), record(0, **{loss: 30})) == {}


@pytest.mark.parametrize("key, name, rows", [("current_gold", "gold_balance", 1), ("current_hp", "hp_balance", 1),
                                             ("max_hp", "hp_balance", 1)])
def test_a_missing_figure_is_not_judged_and_never_zero(key, name, rows):
    bare = {k: v for k, v in record().items() if k != key}
    n, bad, unjudged = judge([record(), bare])[name]
    assert (bad, unjudged) == ([], [b.unrecorded(key)] * rows)
    assert n == (0 if name == "gold_balance" else 1)  # the other health figure is still judged


def reasons(entries, figures, planted):
    """The reason each gold failure of a planted run is excused by, or None."""
    rule = replace(RULES["gold_balance"], exceptions=b.exceptions_of(entries, figures))
    run = run_of(planted)
    return [cp._why(rule, run, *row)[0] for row in rule.fn(run)[1]], run.tally


def test_an_entry_excuses_only_its_exact_row():
    planted = with_floor(3, current_gold=93)
    good = {"key": b.run_key({"seed": "SEED", "start_time": 1000}), "seat": 0, "floor": 3, "field": "gold", "diff": 3,
            "reason": "r"}
    found, tally = reasons([good], b.GOLD, planted)
    assert found == ["r"] and tally[(b.USED, *b.entry_id(good))] == 1
    for other in ({"diff": 2}, {"seat": 1}, {"floor": 2}, {"field": "hp"}, {"key": "0" * 16}):
        assert reasons([{**good, **other}], b.GOLD, planted)[0] == [None], other


def test_stale_entries_are_reported_on_full_data_only(monkeypatch):
    used = {"key": "a" * 16, "seat": 0, "floor": 1, "field": "gold", "diff": -2, "reason": "r"}
    unused = {**used, "floor": 2, "diff": 4}
    monkeypatch.setattr(b, "load", lambda: [used, unused])
    checked = Counter({(b.USED, *b.entry_id(used)): 1, (b.ROWS, "gold_balance"): 7})
    assert b.report_lines({"gold_balance"}, checked, False) == ["rows judged, gold_balance: 7"]
    stale = [line for line in b.report_lines({"gold_balance"}, checked, True) if line.startswith("stale")]
    assert stale == [f"stale entry in balance_exceptions.json, matches no row: {'a' * 16} slot 0 floor 2 gold +4"]
    assert stale[0] in cp.report({"gold_balance"}, checked, Counter(), [], check_least=True)[0]


def test_the_list_holds_rows_and_nothing_about_players():
    entries = b.load()
    assert len({b.entry_id(e) for e in entries}) == len(entries)
    for e in entries:
        assert set(e) == {"key", "seat", "floor", "field", "diff", "reason"}
        assert re.fullmatch("[0-9a-f]{16}", e["key"])
        assert type(e["seat"]) is int and 0 <= e["seat"] < 16
        assert type(e["floor"]) is int and e["floor"] > 0
        assert e["field"] in ("gold", "hp", "max_hp")
        assert type(e["diff"]) is int and e["diff"]
        assert e["reason"].startswith(("not traced yet: ", "traced: ")) and not re.search(r"\d{6}", e["reason"])


def test_the_rules_are_registered():
    by_name = {r.name: r for r in registry.all_rules()}
    for name in NAMES:
        assert by_name[name].fn and by_name[name].needs
