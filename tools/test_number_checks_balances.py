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


def run_of(*seats, mine=0):
    history = [{"map_point_type": "monster", "rooms": [], "player_stats": list(row)} for row in zip(*seats)]
    doc = {"players": [{"id": i + 1} for i in range(len(seats))], "seed": "SEED", "start_time": 1000,
           "map_point_history": [history]}
    return cp.Run({}, copy.deepcopy(doc), mine, None, cp.Game(card_types={}, known=frozenset()))


def judge(*seats, mine=0):
    """{rule: (rows judged, failures, not-judged entries)}"""
    return {name: RULES[name].fn(run_of(*seats, mine=mine)) for name in NAMES}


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


def test_healing_stops_at_max_hp():
    assert two(record(hp=75), record(hp=80, hp_healed=20)) == {}
    assert two(record(hp=75), record(hp=79, hp_healed=20))["hp_balance"]


def test_a_floor_without_a_record_is_skipped():
    assert judge([record(), None, record(5)]) == {"gold_balance": (0, [], []), "hp_balance": (0, [], [])}


@pytest.mark.parametrize("mine", (0, 1))
def test_a_teammates_mismatch_is_not_judged_by_the_row(mine):
    wrong = with_floor(1, current_gold=91, current_hp=41)
    seats = [steady(), steady()]
    seats[1 - mine] = wrong
    n, bad, unjudged = judge(*seats, mine=mine)["gold_balance"]
    assert (n, bad, unjudged) == (4, [], [b.TEAMMATE] * 2)  # of 6 rows: floor 1 and the floor after it
    assert judge(*seats, mine=mine)["hp_balance"][2] == [b.TEAMMATE] * 2
    seats = [steady(), steady()]
    seats[mine] = wrong
    assert failures(*seats, mine=mine)["gold_balance"][0][0] == f"slot {mine} floor 1 gold"


def reasons(entries, figures, planted):
    """The reason each gold failure of a planted run is excused by, or None."""
    rule = replace(RULES["gold_balance"], exceptions=b.exceptions_of(entries, figures))
    run = run_of(planted)
    return [cp._why(rule, run, *row)[0] for row in rule.fn(run)[1]], run.tally


def test_an_entry_excuses_only_its_exact_row():
    planted = with_floor(3, current_gold=93)
    good = {"key": b.run_key({"seed": "SEED", "start_time": 1000}), "floor": 3, "field": "gold", "diff": 3,
            "reason": "r"}
    found, tally = reasons([good], b.GOLD, planted)
    assert found == ["r"] and tally[(b.USED, *b.entry_id(good))] == 1
    for other in ({"diff": 2}, {"floor": 2}, {"field": "hp"}, {"key": "0" * 16}):
        assert reasons([{**good, **other}], b.GOLD, planted)[0] == [None], other


def test_stale_entries_are_reported_on_full_data_only(monkeypatch):
    used = {"key": "a" * 16, "floor": 1, "field": "gold", "diff": -2, "reason": "r"}
    unused = {**used, "floor": 2, "diff": 4}
    monkeypatch.setattr(b, "load", lambda: [used, unused])
    checked = Counter({(b.USED, *b.entry_id(used)): 1, (b.ROWS, "gold_balance"): 7})
    assert b.report_lines({"gold_balance"}, checked, False) == ["rows judged, gold_balance: 7"]
    stale = [line for line in b.report_lines({"gold_balance"}, checked, True) if line.startswith("stale")]
    assert stale == [f"stale entry in balance_exceptions.json, matches no row: {'a' * 16} floor 2 gold +4"]
    assert stale[0] in cp.report({"gold_balance"}, checked, Counter(), [], check_least=True)[0]


def test_the_list_holds_rows_and_nothing_about_players():
    entries = b.load()
    assert len({b.entry_id(e) for e in entries}) == len(entries)
    for e in entries:
        assert set(e) == {"key", "floor", "field", "diff", "reason"}
        assert re.fullmatch("[0-9a-f]{16}", e["key"])
        assert type(e["floor"]) is int and e["floor"] > 0
        assert e["field"] in ("gold", "hp", "max_hp")
        assert type(e["diff"]) is int and e["diff"]
        assert e["reason"].startswith("not traced yet: ") and not re.search(r"\d{6}", e["reason"])


def test_the_rules_are_registered():
    by_name = {r.name: r for r in registry.all_rules()}
    for name in NAMES:
        assert by_name[name].fn and by_name[name].needs
