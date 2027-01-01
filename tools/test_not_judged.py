"""A jump in the not-judged share fails the daily data check (tools/not_judged.py)."""
import json
from collections import Counter
from dataclasses import replace
from pathlib import Path

import pytest

import check_published as cp
import not_judged as nj
from test_check_published import made_up_key  # noqa: F401
from test_daily_data_check import bucket, quiet, run  # noqa: F401


def found(rule, n):
    return [{"rule": rule, "run": "a", "ts": i, "unjudged": "undone turn"} for i in range(n)]


def judged(rule, ok, not_judged):
    return nj.counts({rule}, Counter({rule: ok}), found(rule, not_judged))


def test_counts_runs_not_rows():
    assert nj.counts({"r"}, Counter(r=3), found("r", 2) * 4) == {"r": [3, 2]}


def test_a_jump_fails_and_stays_until_back_within_the_limit():
    base = nj.compare({}, judged("r", 80, 20), {"r"}, {}, "d1")
    assert base["shares"] == {"r": [80, 20]} and not base["share_jumps"]
    bad = nj.compare(base, judged("r", 5, 95), {"r"}, {}, "d2")
    assert "r" in bad["share_jumps"] and bad["shares"] == base["shares"] and nj.lines(bad["share_jumps"])
    assert "r" in nj.compare(bad, {}, set(), {}, "d3")["share_jumps"]
    assert not nj.compare(bad, judged("r", 75, 25), {"r"}, {}, "d4")["share_jumps"]


def test_the_limit():
    base = {"shares": {"r": [80, 20]}}
    assert not nj.compare(base, judged("r", 60, 40), {"r"}, {}, "d")["share_jumps"]
    assert nj.compare(base, judged("r", 59, 41), {"r"}, {}, "d")["share_jumps"]


def test_a_batch_never_clears_or_replaces_a_jump():
    base = {"shares": {"r": [80, 20]}}
    bad = nj.compare(base, judged("r", 5, 95), {"r"}, {}, "d1")
    for batch in (judged("r", 30, 0), judged("r", 0, 30)):
        assert nj.compare(bad, batch, set(), {}, "d2")["share_jumps"] == bad["share_jumps"]


def test_a_rule_mostly_unjudged_fails_when_its_judged_share_halves():
    base = {"shares": {"r": [12, 88]}}
    assert nj.compare(base, judged("r", 5, 95), {"r"}, {}, "d")["share_jumps"]
    assert not nj.compare(base, judged("r", 7, 93), {"r"}, {}, "d")["share_jumps"]


def test_runs_without_a_log_are_in_neither_count():
    assert nj.NO_LOG in Path(cp.__file__).read_text(encoding="utf-8")
    unlogged = [{"rule": "r", "run": "b", "ts": i, "unjudged": nj.NO_LOG} for i in range(20)]
    base = {"shares": {"r": [7, 93]}}
    for ok, not_judged in ((0, 0), (2, 18)):
        batch = nj.counts({"r"}, Counter(r=ok), found("r", not_judged) + unlogged)
        assert batch == ({"r": [ok, not_judged]} if ok else {})
        assert not nj.compare(base, batch, set(), {}, "d")["share_jumps"]
    drop = nj.counts({"r"}, Counter(r=1), found("r", 39) + unlogged)
    assert "r" in nj.compare(base, drop, set(), {}, "d")["share_jumps"]
    both = unlogged + [{**f, "unjudged": "undone turn"} for f in unlogged]
    assert nj.counts({"r"}, Counter(), both) == {"r": [0, 20]}


def test_only_a_run_over_every_run_sets_a_share():
    from daily_data_check import NO_SHARES, why_full
    state = nj.compare({}, judged("r", 0, 30), set(), {}, "d")
    assert state["shares"] == {} and why_full(state) == NO_SHARES
    assert why_full({**state, "shares": {"r": [1, 0]}}) == NO_SHARES
    assert why_full(nj.compare({"shares_complete": True}, {}, set(), {}, "d")) == ""


def test_small_batches_add_up():
    state = {"shares": {"r": [80, 20]}}
    for _ in range(3):
        state = nj.compare(state, judged("r", 0, 6), set(), {}, "d")
        assert not state["share_jumps"]
    assert "r" in nj.compare(state, judged("r", 0, 2), set(), {}, "d")["share_jumps"]


def test_a_written_exception_allows_it(tmp_path):
    path = tmp_path / "e.json"
    path.write_text(json.dumps({"accepted": [{"rule": "r", "share": 0.9, "reason": "new mod"}]}))
    base = {"shares": {"r": [80, 20]}}
    jumped = nj.compare(base, judged("r", 20, 80), {"r"}, {}, "d")
    allowed = nj.load_exceptions(path)
    assert not nj.compare(jumped, {}, set(), allowed, "d")["share_jumps"]
    assert not nj.compare(base, judged("r", 20, 80), {"r"}, allowed, "d")["share_jumps"]
    path.write_text(json.dumps({"accepted": [{"rule": "r", "share": 1, "reason": " "}]}))
    with pytest.raises(ValueError):
        nj.load_exceptions(path)


def test_the_committed_exceptions_load():
    assert nj.load_exceptions() == {}


def test_the_daily_check_fails_on_a_jump(tmp_path, monkeypatch, made_up_key, quiet):
    """The whole check: a rule that stops judging fails it by name, against the stored share."""
    monkeypatch.setattr(nj, "MIN_ROWS", 1)
    rc, _, last, _ = run(tmp_path, bucket())
    assert (rc, last["verdict"]) == (0, "passed")

    def blind(run_):
        raise cp.NotJudged("every fight has an undone turn")
    rule = replace(cp.BY_NAME["hp_entering"], fn=blind)
    monkeypatch.setitem(cp.BY_NAME, "hp_entering", rule)
    monkeypatch.setattr(cp, "RULES", [rule if r.name == rule.name else r for r in cp.RULES])
    rc, _, last, _ = run(tmp_path, bucket())
    assert (rc, last["verdict"]) == (1, "failed")
    assert "not judged jumped, hp_entering: 0% to 100%" in last["reason"]
