"""Planted rows for number_checks/conditions.py: a run that has a log, and the uploader's own row, must never be
excepted from the unjudged ceilings."""
from collections import Counter
from types import SimpleNamespace

import check_published as cp
import daily_data_check as ddc
import release_data_check as ceilings
import test_check_published as made
import test_daily_data_check as daily
from number_checks import conditions as c

ME, MATE, TS = "111", "222", 5
NO_LOG = ("log_fight_turns", c.NO_LOG)


def a_run(log=None, others=(), players=(ME, MATE), account=ME):
    return SimpleNamespace(log=None if log is None else {}, raw_log=log, other_logs=list(others), account=account,
                           pub={"ts": TS}, doc={"players": [{"id": p} for p in players]})


def test_no_log_holds_only_for_a_run_with_no_log_anywhere():
    for rule, why in (NO_LOG, ("damage_leader", c.NO_EVENT_LOG)):
        assert c.holds(rule, why, a_run(), set())
        assert not c.holds(rule, why, a_run(log=[{"k": "fight0"}]), set())
        assert not c.holds(rule, why, a_run(), {TS}), "a log is stored"
        assert not c.holds(rule, why, a_run(), None), "stored logs not listed"
    assert not c.holds("log_coverage", c.NO_EVENT_LOG, a_run(), set()), "a rule not named here"


def test_no_seats_holds_only_when_no_event_of_any_copy_names_one():
    bare, seated = [{"k": "play1", "a": {}}], [{"k": "play1", "a": {"sourceSlot": 0}}]
    assert c.holds("damage_leader", c.NO_SEATS, a_run(log=bare), set())
    for run in (a_run(), a_run(log=seated), a_run(log=bare, others=[({}, seated)]), a_run(log=bare, players=(ME,))):
        assert not c.holds("damage_leader", c.NO_SEATS, run, set())


def test_the_uploaders_own_balance_row_is_never_excepted():
    row = lambda seat: c.Row(c.TEAMMATE, seat, 3, "gold")
    for rule in ("gold_balance", "hp_balance"):
        assert c.holds(rule, row(1), a_run(), None)
        assert not c.holds(rule, row(0), a_run(), None), "own row"
        assert not c.holds(rule, c.TEAMMATE, a_run(), None), "no seat said"
        assert not c.holds(rule, row(0), a_run(players=(ME,)), None), "solo"
        assert not c.holds(rule, row(1), a_run(players=("333", MATE)), None), "uploader not named"


def test_only_the_rows_the_condition_holds_for_pass_the_ceilings():
    row = {"rule": "log_fight_turns", "unjudged": c.NO_LOG}
    said = []
    assert ceilings.judge_unjudged([{**row, "proven": True}], Counter(), [], True, said.append) == Counter()
    over = ceilings.judge_unjudged([{**row, "proven": True}, row], Counter(), [], True, said.append)
    assert over == Counter(log_fight_turns=1), said


def judged(tmp_path, objects):
    ddc.cp = cp
    data = tmp_path / "data"
    ddc.download(ddc.Counted(daily.FakeS3(objects)), tmp_path / "cache", data, ddc.now())
    checked, _, found = cp.check(data, None, {"log_fight_turns"}, None, 0, None)
    return ceilings.judge_unjudged(found, checked, [], True, lambda line: None)


def test_a_planted_stored_log_fails_the_check(tmp_path, monkeypatch):
    monkeypatch.setattr(cp, "_GAME", daily.GAME)
    objects = daily.bucket(daily.page())
    objects[daily.RAW] = daily.packed(made.run_file())   # the made-up upload, without its log
    assert judged(tmp_path / "without", objects) == Counter()
    stored = f"telemetry/{made.ACCOUNT}/{made.TS}.json.gz"
    assert judged(tmp_path / "with", {**objects, stored: daily.packed({"log": []})}) == Counter(log_fight_turns=1)


def test_a_rounded_id_is_still_the_uploaders_own_row():
    account, rounded = "10000000000000001", 10000000000000000  # as a build that stores ids as doubles writes it
    run = a_run(players=(rounded, MATE), account=account)
    row = lambda seat: c.Row(c.TEAMMATE, seat, 3, "gold")
    assert c.holds("gold_balance", row(1), run, None)
    assert not c.holds("gold_balance", row(0), run, None)


def test_two_players_within_rounding_except_nothing():
    close = str(int(ME) + c.ROUNDING)
    row = c.Row(c.TEAMMATE, 1, 3, "gold")
    assert not c.holds("gold_balance", row, a_run(players=(ME, MATE, str(int(MATE) + c.ROUNDING))), set())
    assert not c.holds(*NO_LOG, a_run(players=(ME, close)), set())
    assert c.holds(*NO_LOG, a_run(players=(ME, str(int(close) + 1))), set()), "just outside"


def test_two_players_within_rounding_fail_the_check(tmp_path, monkeypatch):
    monkeypatch.setattr(cp, "_GAME", daily.GAME)
    doc = made.run_file()
    doc["players"].append({**doc["players"][0], "id": str(int(made.ACCOUNT) + c.ROUNDING)})
    objects = daily.bucket(daily.page())
    objects[daily.RAW] = daily.packed(doc)
    ddc.cp = cp
    data = tmp_path / "data"
    ddc.download(ddc.Counted(daily.FakeS3(objects)), tmp_path / "cache", data, ddc.now())
    _, _, found = cp.check(data, None, {"log_fight_turns"}, None, 0, None)
    assert c.CLASH in [f["expected"] for f in cp.failures(found)]
    assert not any(f.get("proven") for f in found)
