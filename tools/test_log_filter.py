"""The checks' own log filter (number_checks/log_filter.py), and that no check imports the site's."""
import ast
import subprocess
import sys
from pathlib import Path

from number_checks.log_filter import kept_events, unreliable

TOOLS = Path(__file__).resolve().parent


def fight(q, f, enc="E.A", attempt=None, end=True):
    a = {"enc": enc, **({"attempt": attempt} if attempt else {})}
    out = [{"q": q, "k": "fight0", "f": f, "a": a}, {"q": q + 1, "k": "turn0", "f": f, "a": {"turn": 1}}]
    return out + ([{"q": q + 2, "k": "fight1", "f": f}] if end else [])


def qs(events):
    return [e["q"] for e in kept_events(events)]


def test_nothing_is_lost_from_a_run_with_no_replay():
    log = fight(0, 0) + [{"q": 3, "k": "gold", "f": 0}] + fight(10, 1, "E.B") + fight(20, 2, end=False)
    assert qs(log) == [e["q"] for e in log]


def test_restarted_and_replayed_attempts_are_dropped():
    restart = fight(0, 0, end=False) + [{"q": 5, "k": "restart", "f": 0, "a": {"attempt": 1}}]
    assert qs(restart + fight(10, 1, attempt=2)) == [10, 11, 12]
    assert qs(fight(0, 0) + fight(10, 1, attempt=2)) == [10, 11, 12]
    assert qs(fight(0, 0, end=False) + fight(10, 1)) == [10, 11, 12]
    assert [e["f"] for e in kept_events(restart + fight(10, 1, attempt=2))] == [0, 0, 0]
    late = {"q": 13, "k": "hp", "f": 0}
    assert qs(restart + fight(10, 1, attempt=2) + [late]) == [10, 11, 12]


def test_a_late_event_of_a_finished_fight_is_not_counted_in_the_next():
    late = {"q": 12, "k": "hit", "f": 0}
    assert qs(fight(0, 0) + fight(10, 1, "E.B") + [late]) == [0, 1, 2, 10, 11, 12]
    assert late not in kept_events(fight(0, 0) + fight(10, 1, "E.B") + [late])


def test_the_mods_own_holes():
    log = fight(0, 0) + [{"q": 3, "k": "err", "f": 0}] + fight(10, 1) + fight(20, 2)
    assert unreliable(log, {"incompleteFights": [2]}) == {0, 20}


def imported(path):
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8-sig"))):
        if isinstance(node, ast.Import):
            yield from (a.name for a in node.names)
        elif isinstance(node, ast.ImportFrom):
            yield from (f"{node.module}.{a.name}" for a in node.names)


def test_no_check_imports_the_site_filter():
    files = [TOOLS / "check_published.py", *(TOOLS / "number_checks").glob("*.py")]
    found = [(p.name, n) for p in files for n in imported(p)
             if "derive_telemetry" in n or n.rsplit(".", 1)[-1] in ("public_events", "public_log")]
    assert not found
    # and nothing the checker imports brings it in
    code = "import sys, check_published; sys.exit('derive_telemetry' in sys.modules)"
    assert subprocess.run([sys.executable, "-B", "-c", code], cwd=TOOLS).returncode == 0


def test_a_finished_fight_with_no_row_fails():
    import types
    import check_published as cp
    log = fight(0, 0)
    nodes = [{"rooms": [{"model_id": "ENCOUNTER.A"}]}]
    log[0]["a"]["enc"] = "ENCOUNTER.A"

    def run(**pub):
        return types.SimpleNamespace(events=kept_events(log), raw_log=log, log=None, doc={}, pub=pub,
                                     nodes=nodes)

    assert cp.rule_fight_missing(run())[1]
    for shown in ({"measured": [{"floor": 1}]}, {"logUnsettled": [1]}):
        assert cp.rule_fight_missing(run(**shown)) == (1, [])


def test_a_finished_fight_is_matched_to_its_own_floor_and_needs_a_turn():
    import types
    import check_published as cp
    log = fight(0, 0, end=True) + fight(10, 1)
    nodes = [{"rooms": [{"model_id": "ENCOUNTER.A"}]}] * 2
    for e in log:
        if e["k"] == "fight0":
            e["a"]["enc"] = "ENCOUNTER.A"

    def bad(events, **pub):
        return cp.rule_fight_missing(types.SimpleNamespace(
            events=kept_events(events), raw_log=events, log=None, doc={}, pub=pub, nodes=nodes))[1]

    no_turns = [e for e in log if not (e["k"] == "turn0" and e["f"] == 1)]
    assert not bad(no_turns, measured=[{"floor": 1}])
    assert bad(no_turns, measured=[{"floor": 2}])
    assert bad(log, measured=[{"floor": 1}])
    assert not bad(log, measured=[{"floor": 1}, {"floor": 2}])
