"""tools/uploads_audit.py on fixed in-memory uploads: no AWS."""
import json

import uploads_audit as ua

KNOWN = frozenset({"CARD.STRIKE", "CHARACTER.IRONCLAD"})
STEAM = "7" * 17
AT = 1_800_000_000.0


def run_of(ts, log=True):
    d = {"start_time": ts, "players": [{"character": "CHARACTER.IRONCLAD"}],
         "map_point_history": [[{}, {}, {}, {}]]}
    if log:
        d["telemetry"] = {"v": 3, "log": [{"k": "turn0"}]}
        d["slay_my_stats_mod"] = {"version": "0.0.23"}
    return d


def upload(uid, runs, route="mod"):
    return {"id": uid * 16, "steam": STEAM, "route": route, "at": AT, "runs": runs, "unreadable": 0}


def report(uploads, results, served, stored):
    lines, flags = ua.audit(uploads, results, [], served, stored, [(AT - 60, "abc1234")], known=KNOWN,
                            derive_fn=lambda *a: (True, False, False))
    return "\n".join(lines), flags


def case():
    uploads = [upload("a", [run_of(100)]), upload("b", [run_of(200, log=False)], "site"),
               upload("c", [run_of(300, log=False)], "site")]
    done = {"status": "done", "slug": "tester", "added": 1}
    results = {"a" * 16: done,
               "b" * 16: {"status": "failed", "slug": "tester", "error": "no_runs"},
               "c" * 16: {"status": "done", "slug": "tester", "held": 1, "heldIds": ["CARD.STRIKE"]}}
    return uploads, results, {("tester", 100): {"ts": 100}, ("tester", 300): {"ts": 300}}, {}


def test_planted_faults_are_flagged():
    text, flags = report(*case())
    assert "REFUSED/FAILED" in text and "no_runs" in text
    assert "WRONGLY HELD" in text
    assert "run 100: fight log (not stored)" in text
    assert flags == 3
    assert STEAM not in text


def test_complete_run_has_no_flag():
    uploads, results, served, _ = case()
    served[("tester", 100)]["measured"] = [1]
    stored = {(STEAM, 100): ua.handler.clean_telemetry({"v": 3, "log": [{"k": "turn0"}]})}
    text, flags = report(uploads[:1], results, served, stored)
    assert flags == 0, text


def test_stored_log_without_turn_figures_is_flagged():
    uploads, results, served, _ = case()
    text, _ = report(uploads[:1], results, served, {(STEAM, 100): {"log": [{}, {}]}})
    assert "turn figures" in text


def test_same_input_same_text():
    first, second = report(*case()), report(*json.loads(json.dumps(case()[:2])), *case()[2:])
    assert first == second
