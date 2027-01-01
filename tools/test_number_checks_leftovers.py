"""The leftover rules on made-up data: it passes, and one changed figure fails its rule."""
import copy
import gzip
import json
from types import SimpleNamespace as NS

import pytest

import check_published  # noqa: F401
from number_checks import leftovers as lo

ENTRY = {"kind": "map", "floor": 2, "act": 0, "options": [[1, 1], [1, 2]], "warned": [[3, 3, "red"]], "taken": [1, 1]}
CARD = {"kind": "card", "floor": 1, "asked": True, "options": [{"id": "CARD.A", "upgrade": 1}], "taken": ["CARD.A"],
        "askedDiffers": {"pick": 1}, "call": {"pick": 9}}


def marks_run():
    nodes = [{"map_point_type": "monster"}, {"map_point_type": "elite"}, {"map_point_type": "shop"}]
    doc = {"players": [{}], "slay_my_stats_mod": {"mods": [{"id": "A", "affects_gameplay": True}]}}
    pub = {"mods": [{"id": "A", "gameplay": True}], "measured": [{"floor": 1}], "logCut": {"floor": 2},
           "relicsOffered": {"RELIC.X": [{"floor": 1, "picked": True, "granted": True}]}}
    return NS(doc=doc, pub=pub, nodes=nodes, stats=[{}, {}, {}])


def upload_run():
    mod = {"help": [ENTRY, CARD], "maps": [{"act": 0, "path": [[1, 1]]}],
           "logHealth": {"v": 1, "events": 4, "fightsStarted": 1, "fightsEnded": 1, "lastFloor": 2,
                         "truncated": False, "ignoredPreview": {"x": 2}}}
    pub = {"multiplayerIdsShared": False, "helpEvery": True, "logHealth": copy.deepcopy(mod["logHealth"]),
           "records": {"attributed": True, "events": 2},
           "help": [{**copy.deepcopy(ENTRY), "modTaken": [1, 1], "tookRed": False},
                    {"kind": "card", "floor": 1, "options": copy.deepcopy(CARD["options"]), "modTaken": ["CARD.A"],
                     "askedDiffers": {"pick": 1}, "callRaw": {"pick": 9},
                     "repeats": [{"options": [{"id": "CARD.A", "upgrade": 1}]}]}]}
    events = [{"k": "action0", "a": {}}, {"k": "hit", "a": {"card": "c"}}]
    doc = {"multiplayerIdsShared": False, "slay_my_stats_mod": mod}
    run = object.__new__(check_published.Run)
    run.__dict__.update(doc=doc, copies=[doc], pub=pub, log={}, events=events)
    return run


def test_clean():
    assert lo.rule_run_marks(marks_run())[1] == []
    assert lo.rule_upload_copy(upload_run())[1] == []


@pytest.mark.parametrize("path, value", [
    (("mods", 0, "gameplay"), False), (("measured", 0, "floor"), 3), (("logCut", "floor"), 1),
    (("relicsOffered", "RELIC.X", 0, "granted"), None)])
def test_marks_mistake(path, value):
    run = marks_run()
    at = run.pub
    for key in path[:-1]:
        at = at[key]
    at[path[-1]] = value
    assert lo.rule_run_marks(run)[1]


def test_a_room_screens_mod_taken_is_compared_whole():
    run = upload_run()
    entry = {"kind": "rest", "floor": 3, "options": ["HEAL", "SMITH"], "taken": "SMITH"}
    run.doc["slay_my_stats_mod"]["help"] = [entry]
    run.pub = {"help": [{**entry, "taken": "HEAL", "modTaken": "SMITH"}]}
    assert lo.rule_upload_copy(run)[1] == []
    run.pub["help"][0]["modTaken"] = "SMI"
    assert lo.rule_upload_copy(run)[1]


@pytest.mark.parametrize("path, value", [
    (("multiplayerIdsShared",), True), (("helpEvery",), False), (("records", "attributed"), False),
    *[(("logHealth", k), 7) for k in ("events", "fightsStarted", "fightsEnded", "lastFloor", "truncated", "v")],
    (("logHealth", "ignoredPreview", "x"), 3), (("help", 0, "taken"), [1, 2]), (("help", 0, "tookRed"), True),
    (("help", 0, "modTaken"), [1, 2]), (("help", 0, "warned"), [[3, 4, "red"]]),
    (("help", 1, "askedDiffers", "pick"), 2), (("help", 1, "callRaw", "pick"), 8),
    (("help", 1, "repeats", 0, "options", 0, "upgrade"), 2)])
def test_upload_mistake(path, value):
    run = upload_run()
    at = run.pub
    for key in path[:-1]:
        at = at[key]
    at[path[-1]] = value
    assert lo.rule_upload_copy(run)[1]


@pytest.mark.parametrize("path, value", [
    (None, None), (("help", 0, "modTaken"), [1, 2]), (("help", 0, "taken"), [1, 2]), (("help", 0, "warned"), []),
    (("help", 1, "callRaw", "pick"), 8), (("help", 1, "askedDiffers", "pick"), 2), (("helpEvery",), False)])
def test_upload_rows_carried_from_an_earlier_upload(path, value, monkeypatch):
    monkeypatch.setattr(check_published, "why_unpublishable", lambda d: None)
    run = upload_run()
    later = copy.deepcopy(run.doc)
    del later["slay_my_stats_mod"]["help"], later["slay_my_stats_mod"]["maps"]
    run.copies, run.doc = [run.doc, later], later
    if path:
        at = run.pub
        for key in path[:-1]:
            at = at[key]
        at[path[-1]] = value
    assert bool(lo.rule_upload_copy(run)[1]) is bool(path)


def test_help_every_is_not_kept_when_no_row_is():
    run = upload_run()
    old, new = run.doc, copy.deepcopy(run.doc)
    for e in new["slay_my_stats_mod"]["help"]:
        e.pop("asked", None)
    run.copies, run.doc = [old, new], new
    check = lambda d: lo._every(d["slay_my_stats_mod"])
    assert run.help_every(check) is False


def player():
    doc = {"win": True, "ascension": 10, "players": [{"character": "CHARACTER.X"}], "map_point_history": [],
           "slay_my_stats_mod": {"mods": [{"id": "A", "affects_gameplay": True}]}}
    record = {"n": 5, "fight": 1, "turn": 2}
    return NS(slug="p", data=None, pubs={100: {"records": {"damageInTurn": record}}}, docs={100: doc},
              seats={100: 0}, copies={100: [doc]})


def files(tmp_path, change=None):
    profile = {"months": {"1970-01": [100]}, "tally": {"1970-01": {
        "n": 1, "wins": 1, "a10": 1, "low": 0, "dread": 0, "last": 100, "chars": {"X": [10, 0]}}}}
    seeds = {"runs": [{"s": "7GSEED", "t": 100, "x": [{"id": "A", "gameplay": True}]}]}
    op = {"runs": [{"slug": "p", "ts": 100, "rec": {"damageInTurn": {"n": 5, "fight": 1, "turn": 2}}}]}
    docs = {"profile": profile, "seeds": seeds, "op": op}
    if change:
        change(docs)
    (tmp_path / "users" / "p").mkdir(parents=True, exist_ok=True)
    for name, doc in (("p.json.gz", docs["profile"]), ("p/_seeds.json.gz", docs["seeds"]),
                      ("_op-runs.json.gz", docs["op"])):
        (tmp_path / "users" / name).write_bytes(gzip.compress(json.dumps(doc).encode()))
    p = player()
    p.data = tmp_path
    return lo.player_files_finish(tmp_path, {"p": lo.player_files_partial(p)})[1]


def test_files_clean(tmp_path):
    assert files(tmp_path) == []


def month(key, value):
    return lambda d: d["profile"]["tally"]["1970-01"].__setitem__(key, value)


@pytest.mark.parametrize("change", [
    lambda d: d["profile"]["months"].__setitem__("1970-01", [101]),
    month("n", 2), month("wins", 0), month("a10", 0), month("low", 1), month("dread", 1), month("last", 99),
    month("chars", {"X": [9, 0]}),
    lambda d: d["seeds"]["runs"][0]["x"][0].pop("gameplay"),
    lambda d: d["op"]["runs"][0]["rec"]["damageInTurn"].__setitem__("turn", 3)])
def test_files_mistake(tmp_path, change):
    assert files(tmp_path, change)


@pytest.mark.parametrize("fight,ties", [(2, True), (3, False)])
def test_a_tile_naming_another_turn_that_ties_is_the_same_record(monkeypatch, fight, ties):
    place = lambda f: {"fight": f, "turn": 1, "enc": "E"}
    record = lambda f: {**place(f), "n": 4, "start": 3, "fromCards": 1, "mostFromCards": {**place(f), "n": 1}}
    start, gains = {(1, 1): 3, (2, 1): 3, (3, 1): 3}, {(1, 1): 1, (2, 1): 1, (3, 1): 0}
    monkeypatch.setattr(lo, "page_run", lambda run: run)
    monkeypatch.setattr(lo, "record_table", lambda run: (start, gains, None, None,
                                                         {1: "E", 2: "E", 3: "E"}))
    run = NS(pub={"records": {"events": 0}}, events=[], log={})
    assert lo._ties(run, record(fight), record(1)) is ties
    assert not lo._ties(run, {**record(fight), "n": 5}, record(1))
