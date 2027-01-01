"""check_published.py on made-up run files: each rule passes a right page and fails a wrong one."""
import copy
import gzip
import json
import pickle
import re
import time
from collections import Counter
from concurrent.futures import Future
from concurrent.futures.process import BrokenProcessPool

from types import SimpleNamespace

import pytest

import check_published as cp
from number_checks import run_file as number_run_file
from number_checks.registry import all_rules

ACCOUNT, SLUG, TS = "1001", "made-up-player", 1790000000
GAME = cp.Game(card_types={"CARD.ZAP": "Skill", "CARD.BONK": "Attack"},
               known=frozenset({"CARD.ZAP", "CARD.BONK", "RELIC.ROCK", "RELIC.HEFTY_TABLET", "CHARACTER.TESTER"}))
# check_published.py's own rules: those of tools/number_checks have their own tests, and some start node
ORIGINAL = frozenset(cp.BY_NAME) - {r.name for r in all_rules()}


def node(kind, hp, **stats):
    room = {"model_id": f"ENCOUNTER.MADE_UP_{kind.upper()}"}
    if kind == "boss":
        room["room_type"] = kind  # the one fight the made-up log holds
    return {"map_point_type": kind, "rooms": [room],
            "player_stats": [{"current_hp": hp, "max_hp": 80, "gold_gained": 10, **stats}]}


def run_file():
    return {
        "start_time": TS, "ascension": 3, "win": True, "was_abandoned": False, "seed": "SEED", "build_id": "v1",
        "game_mode": "standard", "run_time": 600,
        "players": [{"id": ACCOUNT, "character": "CHARACTER.TESTER",
                     "deck": [{"id": "CARD.BONK"}, {"id": "CARD.ZAP", "current_upgrade_level": 1}],
                     "relics": [{"id": "RELIC.ROCK"}, {"id": "RELIC.HEFTY_TABLET"}]}],
        "map_point_history": [[
            node("ancient", 70, relic_choices=[{"choice": "RELIC.HEFTY_TABLET", "was_picked": True},
                                               {"choice": "RELIC.A", "was_picked": False},
                                               {"choice": "RELIC.B", "was_picked": False}],
                 cards_gained=[{"id": "CARD.ZAP"}], card_choices=[{"card": {"id": "CARD.BONK"}, "was_picked": False}]),
            node("monster", 60, cards_gained=[{"id": "CARD.BONK"}], potion_choices=[{"choice": "POTION.X", "was_picked": True}]),
            node("boss", 50),
        ]],
    }


def log():
    ev = [("fight0", {"enc": "ENCOUNTER.MADE_UP_BOSS"}), ("action0", {}), ("turn0", {"energy": 3}), ("energy+", {"n": 1}),
          ("play1", {"auto": False, "playIndex": 0, "energySpent": 2}), ("blk", {"c": "P", "n": 6}),
          ("hit", {"t": "E", "by": "P", "total": 7, "unb": 7, "ovk": 0}), ("side1", {"side": "Player", "energy": 2})]
    return [{"q": q, "f": 0, "t": 1, "k": k, "a": a} for q, (k, a) in enumerate(ev)]


def page():
    floors = [{"type": "ancient", "hpBefore": 80, "cardsRewarded": ["CARD.ZAP"], "cardsSkipped": ["CARD.BONK"]},
              {"type": "monster", "hpBefore": 70},
              {"type": "boss", "act": 1, "hpBefore": 60, "floor": 2, "turns": 1, "enc": "ENCOUNTER.MADE_UP_BOSS"}]
    return {
        "ts": TS, "won": True, "asc": 3, "char": "TESTER", "seed": "SEED", "build": "v1", "mode": "standard",
        "mp": False, "floor": 3, "mins": 10.0, "goldGained": 30, "timeline": floors,
        "finalDeck": [{"id": "CARD.BONK", "upgrade": 0}, {"id": "CARD.ZAP", "upgrade": 1}],
        "finalRelics": [{"id": "RELIC.ROCK"}, {"id": "RELIC.HEFTY_TABLET"}],
        "deckAdded": [2, 1], "cardsLost": [],
        "fights": [{"type": "boss", "enc": "ENCOUNTER.MADE_UP_BOSS", "won": True, "hp": 60, "potions": 1, "relics": 2}],
        "records": {"cardsInTurn": {"n": 1, "fight": 0, "turn": 1}, "energyInTurn": {"n": 4, "fight": 0, "turn": 1},
                    "blockInTurn": {"n": 6, "fight": 0, "turn": 1}, "overkillTotal": 0,
                    "damageInTurn": {"n": 7, "fight": 0, "turn": 1, "parts": {"own": 7}, "dealt": 7, "overkill": 0}},
        "measured": [{"floor": 3, "gained": 4}],
        "relicsOffered": {relic: [{"floor": 0, "type": "ancient", "enc": "EVENT.NEOW", "picked": picked}]
                          for relic, picked in [("RELIC.HEFTY_TABLET", True), ("RELIC.A", False), ("RELIC.B", False)]},
    }


def relic_picks():
    """The page's one won run: a relic turned down has an offer and no win when skipped."""
    turned_down = [0, 0, 0, 0, 1, 1, 0, 0]
    return {"TESTER": {"relics": {"RELIC.HEFTY_TABLET": [1, 1, 0, 0, 1, 0, 0, 0], "RELIC.A": turned_down,
                                  "RELIC.B": list(turned_down)}}}


def totals():
    return {"allRuns": 1, "givenVersion": 1, "solo": {"runs": 1, "wins": 1, "minutes": 10.0, "chars": {"TESTER": [1, 1]},
            "cards": {"CARD.BONK": [1, 1], "CARD.ZAP": [1, 1]},
            "relics": {"RELIC.ROCK": [1, 1], "RELIC.HEFTY_TABLET": [1, 1]},
            "picks": relic_picks(),
            "ascPicks": {"3": {"chars": {"TESTER": [1, 1]}, "picks": relic_picks()}},
            "records": {"fastestWin": {"slug": SLUG, "char": "TESTER", "mins": 10.0, "ts": TS}}}, "multi": {}}


def key(**changes):
    """The made-up answer key: the one run of page(), as if read by hand from its run file."""
    expected = {"won": True, "ascension": 3, "floors": 3, "final_deck_size": 2, "final_relic_count": 2,
                "gold_gained_total": 30,
                "fights": [{"floor": 3, "kind": "boss", "encounter": "MADE_UP_BOSS", "result": "won",
                            "hp_entering": 60, "potions_held": ["POTION.X"], "relics_held": ["A", "B"]}],
                "choose_a_card_picks": [{"floor": 1, "screen": "HEFTY_TABLET", "picked": ["ZAP+1"],
                                         "turned_down": ["BONK"]}], **changes}
    return {"player": SLUG, "runs": [{"start_time": TS, "version": "v1", "expected": expected}]}


@pytest.fixture(autouse=True)
def made_up_key(tmp_path_factory, monkeypatch):
    path = tmp_path_factory.mktemp("key") / "answer_key.json"
    path.write_text(json.dumps(key()), encoding="utf-8")
    monkeypatch.setattr(cp, "KEY", path)
    monkeypatch.setattr(cp, "CARD_SHOP", path.parent / "card_shop.json")  # none unless a test writes one
    return path


def write(path, doc):
    path.parent.mkdir(parents=True, exist_ok=True)
    with gzip.open(path, "wt", encoding="utf-8") as f:
        f.write(json.dumps(doc))


def folder(tmp_path, pub=None, stats=None, events=None, raw=None):
    pub = pub or page()
    write(tmp_path / "raw" / ACCOUNT / "a.jsonl.gz", {**(raw or run_file()), "telemetry": {"log": events or log()}})
    write(tmp_path / "ids" / f"{ACCOUNT}.json.gz", {"slug": SLUG})
    write(tmp_path / "users" / SLUG / "2026-09.json.gz", {"runs": [pub]})
    write(tmp_path / "users" / f"{SLUG}.json.gz", {"parser": max(cp.PEAK_PARSER, 34)})
    write(tmp_path / "users" / "_stats.json.gz", {"shopVersion": 1, "sinceVersion": 2, **(stats or totals())})
    # the made-up page's offers sit on floors with no act, so no act holds any
    write(tmp_path / "users" / "_stats_acts.json.gz", {"v": 1, "actPickVersion": 1, "givenVersion": 1,
                                                      "shopVersion": 1, "solo": {"actPicks": {}}, "multi": {}})
    return tmp_path


def failed(data):
    return {f["rule"] for f in cp.failures(cp.check(data, GAME, ORIGINAL)[2])}


def test_a_right_page_passes_every_rule(tmp_path):
    checked, passed, found = cp.check(folder(tmp_path), GAME, ORIGINAL)
    assert found == []
    rules = ORIGINAL - {"choice_gain", "relic_rolls", "relics_afford", "relics_vote", "shop_replay", "shop_verdict",
                        "card_replay", "card_rows", "card_verdict", "shop_afford", "shop_bought", "shop_for_sale", "shop_potions", "shop_log",
                        "card_source", "card_table",
                        "damage_owner", "damage_leader",  # no chest or shop log on the made-up run
                        "fight_missing"}  # nor a floor whose room names the logged fight
    ledger = {(cp.LEDGER, "turns balanced"), (cp.LEDGER, "spend missing")}
    counted = {k for k in checked if not (isinstance(k, tuple) and k[0] == cp.SECONDS)}
    assert counted == rules | ledger and passed == {rule: checked[rule] for rule in rules}


def test_released_runs_read_their_logs_again_and_one_at_a_time_keeps_them():
    """The whole-site rules hold every run of a player, so held runs do not all keep a parsed log."""
    runs = [cp.Run(page(), run_file(), 0, cp.log_facts(log(), 0, solo=True), GAME, raw_log=log()) for _ in range(2)]
    events = runs[0].events
    for run in runs:
        run.release(cp.PackedLog(log()))
        assert not {"events", "raw_log"} & set(run.__dict__)
    assert [run.events for run in runs] == [events, events] and runs[0].raw_log == log()
    assert ["events" in run.__dict__ for run in runs] == [False, True]
    assert set(runs[0].log) == {"unjudged", "undone", "gained", "numbers"}  # the last two are for peaks()


LOGGED_CHEST = {"floor": 2, "relics": ["ANCHOR"], "votes": [0, 0], "got": [0],
         "rolls": [{"relic": 0, "who": [0, 1], "rounds": ["PR"]}]}


def chest_folder(tmp_path, logged, published):
    """The made-up run with a second player, a treasure floor and its logged chests."""
    raw = run_file()
    raw["players"].append({**raw["players"][0], "id": "1002"})
    second = node("treasure", 60, relic_choices=[{"choice": "RELIC.ANCHOR", "was_picked": True}])
    second["player_stats"].append({"current_hp": 60})
    raw["map_point_history"][0][1] = second
    raw["slay_my_stats_mod"] = {"chests": logged}
    return folder(tmp_path, pub={**page(), **({} if published is None else {"relicRolls": published})}, raw=raw)


@pytest.mark.parametrize("logged, published, ok", [
    ([LOGGED_CHEST], [LOGGED_CHEST], True),
    ([LOGGED_CHEST], None, False),
    ([LOGGED_CHEST], [], False),
    ([{**LOGGED_CHEST, "got": [1]}], None, False),                                     # dropped by the site
    ([1], None, False),
    ([{**LOGGED_CHEST, "rolls": 1}], None, False),
    ([{**LOGGED_CHEST, "rolls": [1]}], None, False),
    ([{**LOGGED_CHEST, "rolls": "PR"}], None, False),
    ([{**LOGGED_CHEST, "got": [-1], "votes": [-1, -1], "rolls": []}],
     [{**LOGGED_CHEST, "got": [-1], "votes": [-1, -1], "rolls": []}], False),           # the run file gave it to seat 0
    ([{**LOGGED_CHEST, "relics": ["LANTERN"]}], [{**LOGGED_CHEST, "relics": ["LANTERN"]}], False),   # not what the run file gave
])
def test_logged_chests(tmp_path, logged, published, ok):
    checked, passed, found = cp.check(chest_folder(tmp_path, logged, published), GAME, ["relic_rolls"])
    assert (checked["relic_rolls"], passed["relic_rolls"], bool(cp.failures(found))) == (1, int(ok), not ok)


def test_a_dropped_chest_is_reported_by_reason(tmp_path):
    for n, rolls in enumerate((1, [1], "PR")):
        found = cp.check(chest_folder(tmp_path / str(n), [{**LOGGED_CHEST, "rolls": rolls}], None), GAME, ["relic_rolls"])[2]
        assert any(f["field"].startswith("relicRolls dropped: ") for f in cp.failures(found))


@pytest.mark.parametrize("last, picked, unjudged", [(True, False, True), (False, False, False), (True, True, False)])
def test_a_last_floor_chest_the_game_never_saved_is_not_judged(last, picked, unjudged):
    raw = run_file()
    raw["players"].append({**raw["players"][0], "id": "1002"})
    second = node("treasure", 60, relic_choices=[{"choice": "RELIC.OTHER", "was_picked": picked}])
    second["player_stats"].append({"current_hp": 60})
    if last:
        raw["map_point_history"] = [[raw["map_point_history"][0][0], second]]
    else:
        raw["map_point_history"][0][1] = second
    raw["slay_my_stats_mod"] = {"chests": [LOGGED_CHEST]}
    run = cp.Run({"relicRolls": [LOGGED_CHEST]}, raw, 0, None, GAME)
    _, bad, why = cp.rule_relic_rolls(run)
    assert (bool(why), bool(bad)) == (unjudged, not unjudged)


def test_blitz_awards_of_a_floor_are_judged_together():
    first = {**LOGGED_CHEST, "blitz": True, "relics": ["ANCHOR", None], "got": [0, -1]}
    second = {**LOGGED_CHEST, "blitz": True, "round": 1, "relics": ["LANTERN"], "got": [1]}
    picks = [{"relic_choices": [{"choice": f"RELIC.{r}", "was_picked": True}]} for r in ("ANCHOR", "LANTERN")]
    raw = {"players": [{}, {}], "slay_my_stats_mod": {"chests": [first, second]},
           "map_point_history": [[{}, {"map_point_type": "treasure", "player_stats": picks}, {}]]}
    run = cp.Run({"relicRolls": [first, second]}, raw, 0, None, GAME)
    assert [b for b in cp.rule_relic_rolls(run)[1] if "floor" in b[0]] == []
    assert cp.rule_relic_rolls(cp.Run({"relicRolls": [first]}, raw, 0, None, GAME))[1]


def test_no_chest_log_anywhere_is_information_not_a_failure(tmp_path):
    checked, passed, found = cp.check(folder(tmp_path), GAME, ["relic_rolls"])
    text, failed_ = cp.report({"relic_rolls"}, checked, passed, found)
    assert not failed_ and checked["relic_rolls"] == 0
    assert "no run has a chest log: relic_rolls" in text


@pytest.mark.parametrize("room, excused", [("treasure", True), ("monster", False)])
def test_nothing_judged_is_excused_only_for_a_quit_before_the_chest_was_saved(tmp_path, room, excused):
    raw = run_file()
    raw["players"].append({**raw["players"][0], "id": "1002"})
    last = node(room, 60, relic_choices=[{"choice": "RELIC.OTHER", "was_picked": False}])
    last["player_stats"].append({"current_hp": 60})
    raw["map_point_history"][-1].append(last)
    chest = {**LOGGED_CHEST, "floor": sum(len(act) for act in raw["map_point_history"])}
    raw["slay_my_stats_mod"] = {"chests": [chest]}
    data = folder(tmp_path, raw=raw, pub={**page(), "relicRolls": [chest]})
    checked, passed, found = cp.check(data, GAME, ["relic_rolls"])
    text, failed_ = cp.report({"relic_rolls"}, checked, passed, found)
    assert checked["relic_rolls"] == 0 and failed_ is not excused
    assert cp.unchecked(["relic_rolls"], checked) == ([] if excused else ["relic_rolls"])
    assert ("every run with a chest log was quit" in text) is excused


def corrupt(path, value):
    def apply(pub):
        at = pub
        for key in path[:-1]:
            at = at[key]
        at[path[-1]] = value
    return apply


def test_a_wrong_peak_fails(tmp_path):
    pub = page()
    pub["records"]["damageInTurn"].update(n=8, parts={"own": 8}, dealt=8)
    checked, passed, found = cp.check(folder(tmp_path, pub=pub), GAME, ["peak_damage"])
    assert (checked["peak_damage"], passed["peak_damage"]) == (1, 0)
    assert [(f["field"], f["published"], f["expected"]) for f in cp.failures(found)] == [("records.damageInTurn.n", 8, 7)]


def test_an_unowned_pet_overkill_needs_no_total(tmp_path):
    raw = run_file()
    raw["players"].append({**raw["players"][0], "id": "1002"})
    events = [{**e, "a": {**e["a"], "targetSlot": 0}} if e["k"] in ("turn0", "energy+", "play1") else e for e in log()]
    events.insert(-1, {"q": 8, "f": 0, "t": 1, "k": "hit", "a": {"t": "E", "by": "M", "total": 3, "unb": 3, "ovk": 2}})
    events.append({"q": 9, "f": 0, "t": 1, "k": "doom", "a": {"c": 5}})  # a count, not names
    pub = page()
    del pub["records"]["damageInTurn"], pub["records"]["overkillTotal"]
    checked, _, found = cp.check(folder(tmp_path, pub=pub, events=events, raw=raw), GAME, ["peak_damage"])
    assert checked["peak_damage"] == 1 and cp.failures(found) == []


def test_a_wrong_overkill_total_survives_an_undone_peak(tmp_path):
    events = [{"q": q, "f": 0, "t": t, "k": k, "a": a} for q, (t, k, a) in enumerate([
        (1, "fight0", {"enc": "ENCOUNTER.MADE_UP_BOSS"}), (1, "turn0", {"turn": 1}), (2, "turn0", {"turn": 2}),
        (1, "turn0", {"turn": 1}), (1, "hit", {"t": "E", "by": "P", "total": 7, "unb": 7, "ovk": 0})])]
    pub = page()
    del pub["records"]["damageInTurn"]
    pub["records"]["overkillTotal"] = 5
    found = cp.check(folder(tmp_path, pub=pub, events=events), GAME, ["peak_damage"])[2]
    assert [f["field"] for f in cp.failures(found)] == ["records.overkillTotal"]


def tick(n, hp):
    hit = {"by": "", "t": "E", "targetId": 4, "enemy": True, "total": n, "unb": n, "blk": 0, "ovk": 0}
    return [("hp", {"c": "E", "targetId": 4, "d": -n, "hp": hp}), ("hit", hit), ("recv", hit),
            ("pow", {"c": "E", "targetId": 4, "p": "POWER.POISON_POWER", "d": -1, "n": n - 1})]


def gained(power, seat, d, n):
    return "pow", {"c": "E", "targetId": 4, "p": power, "d": d, "n": n, "sourceSlot": seat}


def played(card):
    return "play1", {"sourceSlot": 0, "card": card, "auto": False, "playIndex": 0}


TIMES_UP = {"by": "P", "sourceSlot": 0, "t": "E", "targetId": 4, "enemy": True, "total": 20, "unb": 20,
            "ovk": 0, "card": "CARD.TIMES_UP"}
CARD_PEAKS = {
    # three ticks of 6, 5 and 4 Poison, two thirds of it the uploader's
    "accelerant": ([gained("POWER.POISON_POWER", 0, 4, 4), gained("POWER.POISON_POWER", 1, 2, 6),
                    ("side1", {"side": "Player"}), ("side0", {"side": "Enemy"}),
                    *tick(6, 34), *tick(5, 29), *tick(4, 25)], 10, "poison"),
    "outbreak": ([gained("POWER.POISON_POWER", 1, 3, 3), played("CARD.OUTBREAK"),
                  gained("POWER.POISON_POWER", 0, 9, 12), *tick(12, 28)], 9, "poison"),
    "times_up": ([gained("POWER.DOOM_POWER", 1, 20, 20), played("CARD.TIMES_UP"),
                  ("hp", {"c": "E", "targetId": 4, "d": -20, "hp": 30}), ("hit", TIMES_UP),
                  ("snap", {"creatures": [{"c": "E", "combatId": 4, "you": False,
                                           "pow": {"POWER.DOOM_POWER": 20}}]})], 20, "own"),
}


@pytest.mark.parametrize("card", CARD_PEAKS)
def test_a_planted_wrong_peak_fails_for_cards_with_odd_damage(tmp_path, card):
    items, n, part = CARD_PEAKS[card]
    items = [("fight0", {"enc": "ENCOUNTER.MADE_UP_BOSS", "damageSlots": 2}),
             ("turn0", {"targetSlot": 0, "turn": 1}), ("turn0", {"targetSlot": 1, "turn": 1}),
             *items, ("fight1", {})]
    events = [{"q": q, "f": 0, "t": 1, "k": k, "a": a} for q, (k, a) in enumerate(items)]
    raw = run_file()
    raw["players"].append({**raw["players"][0], "id": "1002"})

    def judged(folder_name, n_, part_):
        pub = page()
        pub["records"]["damageInTurn"] = {"n": n_, "fight": 0, "turn": 1, "parts": {part_: n_}, "dealt": n_,
                                          "overkill": 0}
        data = folder(tmp_path / folder_name, pub=pub, events=events, raw=raw)
        checked, _, found = cp.check(data, GAME, ["peak_damage"])
        assert checked["peak_damage"] == 1
        return [f["field"] for f in cp.failures(found)]

    assert judged("right", n, part) == []
    assert judged("wrong_size", n + 1, part) != []
    assert judged("wrong_part", n, "other") != []


CORRUPTIONS = {
    "identity": corrupt(["seed"], "OTHER"),
    "deck": corrupt(["finalDeck", 0, "upgrade"], 1),
    "relics": corrupt(["finalRelics"], [{"id": "RELIC.ROCK"}]),
    "minutes": corrupt(["mins"], 11.0),
    "gold_gained": corrupt(["goldGained"], 31),
    "hp_entering": corrupt(["timeline", 2, "hpBefore"], 61),
    "choice_pick": corrupt(["timeline", 0, "cardsRewarded"], []),
    "potions_held": corrupt(["fights", 0, "potions"], 0),
    "relics_held": corrupt(["fights", 0, "relics"], 1),
    "fight_result": corrupt(["fights", 0, "won"], False),
    "boss_deaths": corrupt(["timeline", 2, "act"], 2),
    "cards_in_turn": corrupt(["records", "cardsInTurn", "n"], 2),
    "energy_in_turn": corrupt(["records", "energyInTurn", "n"], 3),
    "answer_key": corrupt(["fights", 0, "hp"], 59),
    "relics_obtained": corrupt(["relicsOffered", "RELIC.HEFTY_TABLET", 0, "picked"], False),
    # a fight floor with no measured row, though the log has every fight
    "log_coverage": corrupt(["measured"], []),
}


@pytest.mark.parametrize("rule", sorted(CORRUPTIONS))
def test_a_wrong_value_fails_its_rule(tmp_path, rule):
    pub = page()
    CORRUPTIONS[rule](pub)
    assert rule in failed(folder(tmp_path, pub))


def test_a_run_missing_from_the_page_fails_completeness_unless_held(tmp_path):
    other = {**run_file(), "start_time": TS + 1}
    data = folder(tmp_path)
    write(data / "raw" / ACCOUNT / "b.jsonl.gz", other)
    assert failed(data) == {"completeness"}
    other["players"][0]["deck"].append({"id": "CARD.FROM-A_MOD"})
    write(data / "raw" / ACCOUNT / "b.jsonl.gz", other)
    assert failed(data) == set()


@pytest.mark.parametrize("path, value", [
    (["solo", "wins"], 0),
    (["solo", "records", "fastestWin", "mins"], 9.0),
    (["solo", "records", "fastestWin", "ts"], TS + 1),
    (["solo", "ascPicks", "3", "chars", "TESTER"], [1, 0]),
])
def test_a_wrong_site_total_fails(tmp_path, path, value):
    stats = totals()
    corrupt(path, value)(stats)
    assert failed(folder(tmp_path, stats=stats)) == {"site_totals"}


def add_copy(data, doc, name="b"):
    write(data / "raw" / ACCOUNT / f"{name}.jsonl.gz", doc)


def missing_run(**changes):
    return {**run_file(), "start_time": TS + 1, **changes}


def modded(doc):
    doc = copy.deepcopy(doc)
    doc["players"][0]["deck"].append({"id": "CARD.FROM-A_MOD"})
    return doc


def test_a_missing_run_that_visited_an_event_outside_the_catalog_fails(tmp_path):
    (tmp_path / "game_builds").mkdir()
    (tmp_path / "tools").mkdir()
    (tmp_path / "game_builds" / "v0.1.0.json").write_text(json.dumps({"catalog": {
        "cardData": {"CARD.ZAP": {}, "CARD.BONK": {"pool": "TESTER"}},
        "relicData": {"RELIC.ROCK": {}, "RELIC.HEFTY_TABLET": {}}}}), encoding="utf-8")
    (tmp_path / "tools" / "retired_ids.json").write_text("{}", encoding="utf-8")
    (tmp_path / "event_catalog.json").write_text(json.dumps({"EVENT.LISTED": {}}), encoding="utf-8")
    game = cp.Game.load(tmp_path)
    other = missing_run(build_id="v0.1.0")
    other["map_point_history"][0][0]["rooms"] = [{"model_id": "EVENT.NEOW"}]
    data = folder(tmp_path / "data")
    add_copy(data, other)
    assert [f["rule"] for f in cp.failures(cp.check(data, game, {"completeness"})[2])] == ["completeness"]


def test_one_blocked_copy_and_one_good_copy_of_a_missing_run_fails(tmp_path):
    data = folder(tmp_path)
    add_copy(data, modded(missing_run()), "b")
    assert failed(data) == set()
    add_copy(data, missing_run(), "c")
    assert failed(data) == {"completeness"}


def test_unknown_content_on_a_version_with_no_snapshot_holds_only_with_a_gameplay_mod(tmp_path):
    game = cp.Game(GAME.card_types, GAME.known, frozenset({"v0.1.0"}))
    data = folder(tmp_path)
    other = modded(missing_run(build_id="v0.2.0"))
    add_copy(data, other)
    assert cp.failures(cp.check(data, game, {"completeness"})[2])
    add_copy(data, {**other, "slay_my_stats_mod": {"mods": [{"id": "x", "affects_gameplay": True}]}})
    assert not cp.failures(cp.check(data, game, {"completeness"})[2])


def test_the_last_publishable_copy_is_the_one_compared(tmp_path):
    later = {**run_file(), "seed": "NEWER"}
    data = folder(tmp_path)
    add_copy(data, later, "b")
    add_copy(data, modded({**later, "seed": "HELD"}), "c")
    found = cp.failures(cp.check(data, GAME, {"identity"})[2])
    assert [(f["field"], f["published"], f["expected"]) for f in found] == [("seed", "SEED", "NEWER")]


@pytest.mark.parametrize("rule, key", [("cards_in_turn", "cardsInTurn"), ("energy_in_turn", "energyInTurn")])
@pytest.mark.parametrize("whole", [True, False])
def test_a_record_missing_from_the_page_fails_when_the_log_gives_it(tmp_path, rule, key, whole):
    pub = page()
    del (pub if whole else pub["records"])["records" if whole else key]
    assert rule in failed(folder(tmp_path, pub))


def test_a_log_that_cannot_give_a_figure_is_not_judged(tmp_path):
    events = [e for e in log() if e["k"] != "action0"]
    del events[3]["a"]["playIndex"]
    found = cp.check(folder(tmp_path, events=events), GAME, {"cards_in_turn", "energy_in_turn"})[2]
    assert sorted(f["rule"] for f in found if f["unjudged"]) == ["cards_in_turn", "energy_in_turn"]


def test_a_retried_fight_counts_only_the_attempt_that_stood():
    def play(f):
        return f, "play1", {"auto": False, "playIndex": 0, "energySpent": 1}

    fight = {"enc": "ENCOUNTER.MADE_UP_BOSS"}
    ev = [(0, "fight0", fight), (0, "action0", {}), (0, "turn0", {"energy": 3}), (0, "energy+", {"n": 5}),
          play(0), play(0), play(0), (0, "restart", {"attempt": 1, "turn": 1}),
          (1, "fight0", {**fight, "attempt": 2}), (1, "action0", {}), (1, "turn0", {"energy": 3}),
          play(1), (1, "side1", {"side": "Player", "energy": 2})]
    events = [{"q": q, "f": f, "t": 1, "k": k, "a": a} for q, (f, k, a) in enumerate(ev)]
    facts = cp.log_facts(events, 0, solo=True)
    # by hand: the replay played 1 card on 3 energy; the abandoned attempt's 3 cards and 8 energy do not count
    assert (facts["cards"], facts["energy"], facts["unjudged"]) == (1, 3, None)


def test_gained_cards_at_a_screen_with_nothing_turned_down_are_counted_as_not_judged(tmp_path):
    raw = run_file()
    raw["map_point_history"][0][0]["player_stats"][0]["card_choices"] = []
    found = cp.check(folder(tmp_path, raw=raw), GAME, {"choice_pick"})[2]
    assert [f["unjudged"] for f in found] == [
        "gained card, no turned-down card listed and no option proving a screen, RELIC.HEFTY_TABLET"]
    assert not checked_passed(tmp_path, "choice_pick")


def checked_passed(data, rule):
    checked, passed, _ = cp.check(data, GAME, {rule})
    return checked[rule] or passed[rule]


def cheese():
    raw, pub = run_file(), page()
    first = raw["map_point_history"][0][0]
    first["rooms"] = [{"model_id": "EVENT.ROOM_FULL_OF_CHEESE"}]
    first["player_stats"][0].update(relic_choices=[], card_choices=[], event_choices=[
        {"title": {"key": "ROOM_FULL_OF_CHEESE.pages.INITIAL.options.GORGE.title"}}])
    pub["eventCardsGained"] = {"CARD.ZAP": [{"floor": 0, "picked": True}]}
    return raw, pub


@pytest.mark.parametrize("change, fails", [
    ({}, False),
    ({"eventCardsGained": {}}, True),
    ({"cardsOffered": {"CARD.ZAP": [{"floor": 0, "picked": True}]}}, True),
])
def test_a_card_from_a_proven_screen_is_a_gain_and_no_offer(tmp_path, change, fails):
    raw, pub = cheese()
    checked, passed, found = cp.check(folder(tmp_path, {**pub, **change}, raw=raw), GAME, {"choice_gain"})
    assert checked["choice_gain"] == 1 and bool(cp.failures(found)) is fails


def test_a_published_run_whose_every_copy_is_held_is_not_judged(tmp_path):
    checked, passed, found = cp.check(folder(tmp_path, raw=modded(run_file())), GAME, {"identity"})
    assert not checked and [f["unjudged"] for f in found] == [
        "every copy is now held: content the game data does not have"]


def test_a_log_only_on_a_held_copy_does_not_show_a_record_is_missing(tmp_path):
    pub = page()
    del pub["records"]
    data = folder(tmp_path, pub, raw=modded(run_file()))
    add_copy(data, run_file())
    found = cp.check(data, GAME, {"cards_in_turn"})[2]
    assert [f["unjudged"] for f in found] == ["the only log is on a copy the site holds or refuses"]


def test_a_rule_that_checked_nothing_fails(tmp_path):
    checked, passed, found = cp.check(folder(tmp_path), GAME, {"choice_pick"}, since=TS + 1)
    text, failed_ = cp.report({"choice_pick"}, checked, passed, found)
    assert failed_ and "nothing checked: choice_pick" in text
    assert cp.main(["--data", str(tmp_path), "--rule", "site_totals", "--since", "2026-01-01",
                    "--out", str(tmp_path.parent / "out.json")]) == 1


def test_an_abandoned_fight_stored_as_lost_is_excepted(tmp_path):
    raw, pub = {**run_file(), "win": False, "was_abandoned": True}, page()
    pub["won"] = pub["fights"][0]["won"] = False
    found = cp.check(folder(tmp_path, pub, raw=raw), GAME, {"fight_result"})[2]
    assert found and cp.failures(found) == []


def test_an_abandoned_run_takes_its_outcome_from_the_run_file(tmp_path):
    raw, pub = {**run_file(), "was_abandoned": True}, page()
    raw["map_point_history"][0][2]["player_stats"][0]["current_hp"] = 0
    # the page wrongly says won, which must not make the lost fight look right
    assert "fight_result" in failed(folder(tmp_path, pub, raw=raw))


def tablet(extra_gained=(), relics=(), modifiers=()):
    """A Hefty Tablet floor: CARD.ZAP picked, CARD.BONK turned down, plus what else was added."""
    raw = run_file()
    stats = raw["map_point_history"][0][0]["player_stats"][0]
    stats["relic_choices"] += [{"choice": r, "was_picked": True} for r in relics]
    stats["cards_gained"] += [{"id": c} for c in extra_gained]
    raw["modifiers"] = [{"id": m} for m in modifiers]
    return raw


@pytest.mark.parametrize("extra, relics, modifiers", [
    (["CARD.NEOWS_FURY"], ["RELIC.NEOWS_TORMENT"], []),
    (["CARD.STRIKE_TESTER", "CARD.DEFEND_TESTER"], ["RELIC.LARGE_CAPSULE"], []),
    (["CARD.BIG"], ["RELIC.ARCANE_SCROLL"], []),
    (["CARD.ZAP", "CARD.ZAP"], [], ["MODIFIER.HOARDER"]),
])
def test_a_handed_over_card_is_not_expected_and_fails_as_a_pick(tmp_path, extra, relics, modifiers):
    game = cp.Game(GAME.card_types, GAME.known, card_info={"CARD.BIG": ("Rare", "TESTER")})
    raw = tablet(extra, relics, modifiers)
    assert not cp.failures(cp.check(folder(tmp_path / "a", raw=raw), game, {"choice_pick"})[2])
    pub = page()
    pub["timeline"][0]["cardsRewarded"].append(extra[0])
    assert cp.failures(cp.check(folder(tmp_path / "b", pub, raw=raw), game, {"choice_pick"})[2])


@pytest.mark.parametrize("floor, relics, fails", [(1, 1, False), (3, 0, False), (3, 1, True)])
def test_an_unrecorded_relic_counts_from_the_floor_on_it(tmp_path, floor, relics, fails):
    raw, pub = run_file(), page()
    raw["map_point_history"][0][0]["player_stats"][0]["relic_choices"] = []
    # one relic, no recorded pick; the fight is on floor 3, so a relic added there was not held going in
    raw["players"][0]["relics"] = [{"id": "RELIC.ROCK", "floor_added_to_deck": floor}]
    pub["fights"][0]["relics"] = relics
    assert bool(cp.failures(cp.check(folder(tmp_path, pub, raw=raw), GAME, {"relics_held"})[2])) is fails


@pytest.mark.parametrize("potion, judged", [("POTION.X", True), ("POTION.NEVER_GAINED", False)])
def test_a_potion_used_with_no_recorded_gain_is_not_judged(tmp_path, potion, judged):
    raw, pub = run_file(), page()
    raw["map_point_history"][0][2]["player_stats"][0]["potion_used"] = [potion]
    checked, passed, found = cp.check(folder(tmp_path, pub, raw=raw), GAME, {"potions_held"})
    assert bool(passed) is judged
    assert [f["unjudged"] for f in found] == ([] if judged else ["a potion was used or thrown away with no recorded gain"])


@pytest.mark.parametrize("max_hp, judged", [(80, True), (0, False)])
def test_a_fight_with_a_blank_record_has_no_judged_result(tmp_path, max_hp, judged):
    raw, pub = run_file(), page()
    raw["map_point_history"][0][2]["player_stats"][0].update(max_hp=max_hp, current_hp=50 if max_hp else 0)
    pub["fights"][0]["won"] = False
    found = cp.check(folder(tmp_path, pub, raw=raw), GAME, {"fight_result"})[2]
    assert bool(cp.failures(found)) is judged
    assert bool([f for f in found if f["unjudged"]]) is not judged


def test_an_energy_gap_fails_and_names_the_run_fight_turn_and_gap(tmp_path):
    events = log()
    events[-1]["a"]["energy"] = 0
    found = cp.failures(cp.check(folder(tmp_path, events=events), GAME, {"energy_balance"})[2])
    assert [(f["field"], f["published"], f["expected"]) for f in found] == [("fight 0 turn 1 seat 0 energy gap", -2, 0)]
    assert SLUG in json.dumps(found) and str(TS) in json.dumps(found)


@pytest.mark.parametrize("path, value, rule", [
    (["records", "blockInTurn", "n"], 7, "block_in_turn"),
    (["records", "blockInTurn", "turn"], 2, "block_in_turn"),
    (["records", "energyInTurn", "turn"], 2, "energy_in_turn"),
    (["records", "cardsInTurn", "fight"], 1, "cards_in_turn"),
    (["measured", 0, "gained"], 5, "energy_gained"),
])
def test_a_wrong_turn_figure_fails_its_rule(tmp_path, path, value, rule):
    pub = page()
    corrupt(path, value)(pub)
    assert failed(folder(tmp_path, pub)) == {rule}


def seat_log(*items):
    """items: (fight, kind, a), after the opening of fight 0."""
    ev = [(0, "fight0", {"enc": "ENCOUNTER.ONE"}), (0, "action0", {}), *items]
    return [{"q": q, "f": f, "t": 1, "k": k, "a": a} for q, (f, k, a) in enumerate(ev)]


def turn0(turn=1, energy=3, seat=0, f=0):
    return f, "turn0", {"targetSlot": seat, "turn": turn, "energy": energy}


def eps(n, level, instance=1, f=0):
    return f, "eps", {"sourceSlot": 0, "n": n, "energy": level, "card": "CARD.ZAP", "instance": instance}


def gain(n, level=None, seat=0):
    return 0, "energy+", {"targetSlot": seat, "n": n, **({} if level is None else {"energy": level})}


def blk(n, f=0, **a):
    return f, "blk", {"c": "P", "n": n, **a}


def peak(facts, name):
    return facts[name], facts["turns"][name]


def test_energy_rising_with_nothing_logged_and_no_other_sign_is_a_gap():
    facts = cp.log_facts(seat_log(turn0(), eps(2, 1), eps(1, 2)), 0, solo=True)
    assert facts["gaps"] == [((0, 0, 1), 2)] and facts["energy"] == 3


def second_fight_with_a_sign():
    """Fight 1 shows an undo by its turn number."""
    return [(0, "fight1", {}), (1, "fight0", {"enc": "ENCOUNTER.TWO"}), turn0(2, f=1), turn0(1, f=1)]


@pytest.mark.parametrize("items, gaps, unsigned", [
    ([turn0(), eps(2, 1), eps(1, 2)], [((0, 0, 1), 2)], []),
    ([turn0(), eps(2, 1), eps(1, 2), *second_fight_with_a_sign()], [], [(0, 1, 0)]),
    ([turn0(2), turn0(1), eps(2, 1), turn0(3), eps(2, 1), eps(1, 2)], [], []),
], ids=["no sign in the run", "sign in another fight", "sign in the same fight"])
def test_a_rise_is_judged_by_the_signs_around_it(items, gaps, unsigned):
    facts = cp.log_facts(seat_log(*items), 0, solo=True)
    assert facts["gaps"] == gaps and facts["unsigned"] == unsigned


def test_an_unsigned_rise_is_listed_without_failing(tmp_path):
    events = log()
    events[-1]["a"]["energy"] = 3
    events.append({"f": 0, "t": 1, "k": "fight1", "a": {}})
    events += [{"f": 1, "t": 1, "k": k, "a": a} for k, a in (
        ("fight0", {"enc": "ENCOUNTER.TWO"}), ("turn0", {"turn": 2, "energy": 3}), ("turn0", {"turn": 1, "energy": 3}))]
    checked, passed, found = cp.check(folder(tmp_path, events=numbered(events)), GAME, {"energy_balance"})
    text, bad = cp.report({"energy_balance"}, checked, passed, found)
    assert [(f["field"], f["unjudged"], f["expected"]) for f in found] == [
        ("energy_balance", cp.UNSIGNED_RISE, {"fight": 0, "turn": 1, "seat": 0})]
    assert not bad and f"{cp.UNSIGNED_RISE}: {SLUG} {TS} fight 0 turn 1 seat 0" in text
    assert checked[cp.LEDGER, f"turns taken back, {cp.UNSIGNED_RISE}"] == 1


def test_two_enemy_sides_before_a_reset_advance_the_turn_once():
    enemy = [(0, "side1", {"side": "Player"}), (0, "side0", {"side": "Enemy"}), (0, "side1", {"side": "Enemy"})]
    ev = seat_log(turn0(), turn0(seat=1), *enemy, turn0(2), *enemy, blk(9, targetSlot=1),
                  (0, "erese", {"targetSlot": 1, "turn": 2}), turn0(2, seat=1))
    assert peak(cp.log_facts(ev, 1, solo=False, party=2), "block") == (9, {(0, 2)})


def test_a_copied_reset_is_no_take_back_and_a_reset_of_turn_zero_is_skipped():
    reset = (0, "erese", {"targetSlot": 0, "turn": 1})
    ev = seat_log((0, "erese", {"targetSlot": 0, "turn": 0}), reset, turn0(), blk(9), reset)
    ev[-1]["q"] = ev[-4]["q"]
    assert peak(cp.log_facts(ev, 0, solo=True), "block") == (9, {(0, 1)})


def finished(tmp_path, **row):
    """full page and log with the fight ended, the measured row replaced."""
    events, pub = log(), page()
    events.append({"f": 0, "t": 1, "k": "fight1", "a": {}})
    pub["measured"] = [{"floor": 3, **row}]
    return folder(tmp_path, pub, events=numbered(events))


@pytest.mark.parametrize("row, fails", [({"gained": 4}, False), ({}, True)])
def test_a_row_without_a_figure_the_log_gives_fails(tmp_path, row, fails):
    assert bool(cp.failures(cp.check(finished(tmp_path, **row), GAME, {"energy_gained"})[2])) is fails


@pytest.mark.parametrize("slots, fails", [([4, 3], False), ([4], True), ([], True)])
def test_a_party_row_shorter_than_the_party_fails(slots, fails):
    ev = seat_log(turn0(energy=4), turn0(seat=1), (0, "fight1", {}))
    pub = {"measured": [{"floor": 3, "resourcesBySlot": [{"gained": n} for n in slots]}],
           "timeline": [{"floor": 2, "turns": 1, "enc": "ENCOUNTER.ONE"}]}
    run = cp.Run(pub, {"players": [{}, {}]}, 0, cp.log_facts(ev, 0, solo=False, party=2), GAME)
    assert bool(cp.rule_energy_gained(run)[1]) is fails


def redone():
    """Two turns played, back into the first, then both again. Final version: 6 gained, 1.5 spent a
    turn, 1 then 2 energy left. The raw log holds 12 gained, 7 spent and no play."""
    def end(level):
        return 0, "side1", {"side": "Player", "energy": level}

    return seat_log(turn0(), eps(1, 2), end(2), turn0(2), eps(3, 0), turn0(), eps(2, 1), end(1), turn0(2),
                    eps(1, 2), (0, "fight1", {}))


def fight_row(events, **row):
    pub = {"measured": [{"floor": 1, **row}], "timeline": [{"floor": 0, "turns": 2, "enc": "ENCOUNTER.ONE"}]}
    doc = {"players": [{}], "map_point_history": [[{"rooms": [{"turns_taken": 2}]}]]}
    run = cp.Run(pub, doc, 0, cp.log_facts(events, 0, solo=True), GAME)
    return run, cp.rule_energy_gained(run)


FINAL_ROW = {"gained": 6, "spent": 1.5, "resourceTurns": 2, "played": 0.0}


@pytest.mark.parametrize("change, failed", [
    ({}, []),
    ({"resourceTurns": 3, "spent": 1.0}, ["turns"]),
    ({"gained": 9}, ["closing"]),
    ({"gained": 13, "spent": 5.0}, ["bound", "bound"]),
    ({"gained": 13, "spent": 3.5}, ["closing", "bound"]),
    ({"played": 0.5}, ["bound"]),
], ids=["final version", "turns", "energy left over", "spent over the log", "gained over the log", "played"])
def test_a_fight_with_an_undone_turn_is_judged_on_the_final_facts(change, failed):
    run, (checked, bad, unjudged) = fight_row(redone(), **{**FINAL_ROW, **change})
    assert checked and not unjudged
    if failed == ["bound", "bound"]:
        assert run.counts["bound failed"] == 2
    else:
        assert all(run.counts[f"{fact} failed"] for fact in failed)
    assert bool(bad) is bool(failed)


def test_a_figure_left_out_of_a_fight_with_an_undone_turn_is_listed():
    _, (checked, bad, unjudged) = fight_row(redone())
    assert not checked and not bad and unjudged == [cp.LEFT_OUT]


@pytest.mark.parametrize("gained, spent, fails", [(3, 1.0, False), (4, 1.0, False), (5, 1.0, True)])
def test_energy_lost_unlogged_accounts_for_exactly_its_own_amount(gained, spent, fails):
    """Turn 1: 3 energy, Void takes 1, 1 is left after paying 1."""
    events = seat_log(turn0(2), turn0(), (0, "draw1", {"targetSlot": 0, "card": "CARD.VOID"}), eps(1, 1),
                      (0, "fight1", {}))
    run, (_, bad, _) = fight_row(events, gained=gained, spent=spent, resourceTurns=2)
    assert bool([b for b in bad if "energy left" in b[0]]) is fails
    assert bool(run.notes) is (gained == 4)


def test_a_turn_gone_back_into_can_end_the_fight():
    back = (0, "energy+", {"targetSlot": 0, "n": 1, "playerTurn": 1, "energy": 1})
    events = seat_log(turn0(), eps(2, 1), (0, "side1", {"side": "Player", "energy": 1}), turn0(2), back,
                      eps(1, 0), (0, "fight1", {}))
    final = cp.log_facts(events, 0, solo=True)["finals"][0]
    assert final["end"] == 0 and final["losses"] == []


def undone_blocks():
    """Fight 0 goes back from turn 3 to turn 2; fight 1 has no undo. Raw block 41, 21 without the turn 3
    that was taken back, best clean turn 9."""
    return seat_log(turn0(), blk(5, playerTurn=1), turn0(2), blk(7, playerTurn=2), turn0(3),
                    blk(20, playerTurn=3), turn0(2), (0, "fight1", {}), (1, "fight0", {"enc": "ENCOUNTER.TWO"}),
                    turn0(f=1), blk(9, f=1))


def block_records(**records):
    run = cp.Run({"records": records}, {"players": [{}]}, 0,
                 cp.log_facts(undone_blocks(), 0, solo=True), GAME)
    return cp.rule_block_turn(run)


@pytest.mark.parametrize("n, fight, turn, total, fails", [
    (9, 1, 1, 21, False), (20, 0, 3, 9, False), (8, 1, 1, 21, True), (21, 0, 3, 21, True),
    (9, 1, 1, 22, True), (9, 1, 1, 8, True),
], ids=["clean turn", "redone turn", "under the best clean turn", "over the log", "total over", "total under"])
def test_records_of_a_run_with_an_undone_turn_stay_in_bounds(n, fight, turn, total, fails):
    found = block_records(blockInTurn={"n": n, "fight": fight, "turn": turn}, blockTotal=total)
    assert bool(found[1]) is fails


@pytest.mark.parametrize("n, turn, row, fails", [
    (9, 1, {}, True), (20, 3, {}, False), (9, 1, {"gained": 3}, False),
], ids=["a left-out fight reaches higher", "reaches the left-out fight", "fight not left out"])
def test_a_record_reaches_every_fight_left_without_gained(n, turn, row, fails):
    """Fight 1 gains 9 Block in a turn; fight 0, gone back over, logs 20."""
    pub = {"records": {"blockInTurn": {"n": n, "fight": 1 if turn == 1 else 0, "turn": turn}},
           "measured": [{"floor": 1, **row}, {"floor": 2, "gained": 3}],
           "timeline": [{"floor": 0, "turns": 3, "enc": "ENCOUNTER.ONE"},
                        {"floor": 1, "turns": 1, "enc": "ENCOUNTER.TWO"}]}
    events = undone_blocks()
    run = cp.Run(pub, {"players": [{}]}, 0, cp.log_facts(events, 0, solo=True), GAME)
    assert bool(cp.rule_block_turn(run)[1]) is fails


def test_an_energy_gain_before_the_opening_is_not_reached_twice():
    facts = cp.log_facts(seat_log(gain(3), turn0(energy=7), gain(1), (0, "fight1", {})), 0, solo=True)
    assert facts["reached"]["energy"][0, 1] == 8


@pytest.mark.parametrize("gained, spent, fails", [(6, 1.0, False), (5, 0.5, True)])
def test_a_fight_with_no_sign_is_compared_exactly(gained, spent, fails):
    """Two turns that open with 3 and spend 1: a gained that is wrong never earns the weaker rule."""
    def end(level):
        return 0, "side1", {"side": "Player", "energy": level}

    events = seat_log(turn0(), eps(1, 2), end(2), turn0(2), eps(1, 2), end(2), (0, "fight1", {}))
    _, (_, bad, unjudged) = fight_row(events, gained=gained, spent=spent, resourceTurns=2)
    assert bool(bad) is fails and not unjudged


def move(to, frm):
    return 0, "pile", {"targetSlot": 0, "instance": 5, "from": frm, "to": to}


@pytest.mark.parametrize("source, signed", [("Hand", False), ("Discard", True)])
def test_a_card_out_of_place_counts_its_fight_as_undone(source, signed):
    events = seat_log(turn0(), blk(5), move("Hand", "Draw"), move("Play", source), (0, "fight1", {}))
    facts = cp.log_facts(events, 0, solo=True)
    assert facts["undone"] is signed
    assert facts["gained"][0][3] is signed
    assert facts["block"] == (0 if signed else 5)
    assert facts["block_bounds"] == ((0, 5) if signed else (5, 5))


def turn_with_redo(carried=0, redo=True):
    """One turn: 8 block, taken back and 5 gained instead; the snapshot shows what stood."""
    def snap(why, block):
        return 0, "snap", {"why": why, "creatures": [{"you": True, "blk": block}]}

    again = [turn0(), snap("turn0", carried), blk(5)] if redo else []
    return seat_log(turn0(), snap("turn0", carried), blk(8), *again,
                    snap("side1", carried + (5 if redo else 8)), (0, "fight1", {}))


@pytest.mark.parametrize("carried", [0, 4])
@pytest.mark.parametrize("total, fails", [(5, False), (10, True), (4, True)])
def test_block_total_is_judged_by_the_snapshot_at_the_turns_end(carried, total, fails):
    assert cp.block_bounds(turn_with_redo(carried)) == (5, 5 + carried)
    events = turn_with_redo(carried)
    events.insert(-1, {"q": 0.5, "f": 0, "t": 1, "k": "hp", "a": {}})
    least, most = cp.block_bounds(events)
    assert (least <= total <= most) is not fails


def test_block_hits_took_and_a_turn_with_no_end_snapshot_widen_the_bounds():
    events = turn_with_redo()
    events.insert(-2, {"f": 0, "t": 1, "k": "hit", "a": {"t": "P", "blk": 2, "damageId": 1}})
    assert cp.block_bounds(events) == (5, 7)
    assert cp.block_bounds(seat_log(turn0(), blk(8), turn0(), blk(5))) == (0, 13)


def test_a_record_or_total_left_out_of_a_run_with_an_undone_turn_is_listed():
    with pytest.raises(cp.NotJudged, match=cp.NO_RECORD):
        block_records()
    assert block_records(blockInTurn={"n": 9, "fight": 1, "turn": 1})[2] == [cp.NO_RECORD]


def test_a_card_moved_unlogged_lowers_only_the_lower_bound():
    def move(to, frm):
        return 0, "pile", {"targetSlot": 0, "instance": 5, "from": frm, "to": to}

    play = (0, "play1", {"sourceSlot": 0, "auto": False, "playIndex": 0, "instance": 5})
    events = seat_log(turn0(), play, turn0(2), move("Hand", "Draw"), move("Discard", "Hand"),
                      move("Play", "Hand"), play, play, turn0(3), turn0(), play)
    facts = cp.log_facts(events, 0, solo=True)
    assert facts["undone"] and facts["cards"] == 0


@pytest.mark.parametrize("total, gaps", [(6, []), (5, [((0, 0, 1), -1)])])
def test_the_party_total_has_to_add_up(total, gaps):
    ev = seat_log(turn0(), turn0(seat=1), (0, "side1", {"side": "Player", "energy": total}))
    assert cp.log_facts(ev, 0, solo=False, party=2)["gaps"] == gaps


@pytest.mark.parametrize("items, bread, energy, counted", [
    ([turn0(), (0, "draw1", {"targetSlot": 0, "card": "CARD.VOID"}), eps(1, 1)], (), 3, "Void"),
    ([turn0(energy=4), eps(1, 1)], {0}, 4, "Bread"),
    # Orbit: the gain is written just before the payment that triggers it, its level already lower
    ([turn0(), gain(1, 2), eps(2, 2)], (), 4, None),
    ([turn0(), (0, "side1", {"side": "Player", "energy": 3}), gain(5)], (), 3, None),
], ids=["void", "bread", "orbit", "after the turn ended"])
def test_the_ledger_closes_and_gives_the_energy(items, bread, energy, counted):
    facts = cp.log_facts(seat_log(*items), 0, solo=True, bread=bread)
    assert facts["gaps"] == [] and peak(facts, "energy") == (energy, {(0, 1)})
    assert counted is None or facts["ledger"][counted] == 1


def test_an_extra_turn_leaves_each_seat_its_own_numbers():
    ended = [(0, "side1", {"side": "Player"}), (0, "side0", {"side": "Enemy"}), (0, "side1", {"side": "Enemy"})]
    ev = seat_log(turn0(), turn0(seat=1), *ended, turn0(2), gain(2), *ended,
                  turn0(3), turn0(2, seat=1), gain(5, seat=1), gain(1))
    for seat, energy in ((0, 5), (1, 8)):
        facts = cp.log_facts(ev, seat, solo=False, party=2)
        assert facts["gaps"] == [] and peak(facts, "energy") == (energy, {(0, 2)})


def test_unstamped_block_before_the_next_turns_reset_counts_for_that_turn():
    def erese(seat):
        return 0, "erese", {"targetSlot": seat, "turn": 2}

    ev = seat_log(turn0(), turn0(seat=1), blk(2, targetSlot=1), (0, "side1", {"side": "Player"}),
                  (0, "side0", {"side": "Enemy"}), (0, "side1", {"side": "Enemy"}), blk(9, targetSlot=1),
                  erese(0), erese(1), turn0(2), turn0(2, seat=1), blk(3, targetSlot=1))
    assert peak(cp.log_facts(ev, 1, solo=False, party=2), "block") == (12, {(0, 2)})


@pytest.mark.parametrize("stamp", [{"playerTurn": 1}, {}])
def test_block_between_fights_counts_in_the_next_fights_first_turn(stamp):
    ev = seat_log(turn0(), blk(9), (0, "fight1", {}), blk(10, **stamp), (1, "fight0", {"enc": "ENCOUNTER.TWO"}),
                  turn0(f=1), blk(5, f=1))
    assert peak(cp.log_facts(ev, 0, solo=True), "block") == (15, {(1, 1)})


def test_a_turn_taken_back_is_left_out():
    ev = seat_log(turn0(), blk(40, playerTurn=1), turn0(2), blk(30, playerTurn=2), turn0(), blk(20, playerTurn=1),
                  (0, "fight1", {}), (1, "fight0", {"enc": "ENCOUNTER.TWO"}), turn0(f=1), blk(6, f=1))
    assert peak(cp.log_facts(ev, 0, solo=True), "block") == (6, {(1, 1)})


def test_a_card_paid_twice_without_a_play_counts_twice():
    play = (0, "play1", {"sourceSlot": 0, "auto": False, "playIndex": 0, "instance": 2, "energySpent": 1})
    ev = seat_log(turn0(), eps(1, 2), eps(1, 1), eps(1, 0, instance=2), play)
    facts = cp.log_facts(ev, 0, solo=True)
    assert facts["gaps"] == [] and peak(facts, "cards") == (3, {(0, 1)})


def test_block_given_to_a_teammate_counts_for_the_giver():
    ev = seat_log(turn0(), turn0(seat=1), blk(7, sourceSlot=1, targetSlot=0, playerTurn=3))
    assert peak(cp.log_facts(ev, 1, solo=False, party=2), "block") == (7, {(0, 1)})
    assert cp.log_facts(ev, 0, solo=False, party=2)["block"] == 0


def test_a_coop_log_without_seats_is_not_judged():
    assert cp.log_facts(log(), 0, solo=False)["unjudged"] == "no seats"


def chest(removed=()):
    """A relic picked on floor 2 that the final list does not hold."""
    raw = run_file()
    stats = raw["map_point_history"][0][1]["player_stats"][0]
    stats["relic_choices"] = [{"choice": "RELIC.GONE", "was_picked": True}]
    raw["map_point_history"][0][2]["player_stats"][0]["relics_removed"] = list(removed)
    return raw


@pytest.mark.parametrize("removed, relics", [((), 2), (("RELIC.GONE",), 3)])
def test_a_picked_relic_counts_only_when_it_was_held(tmp_path, removed, relics):
    pub = page()
    pub["fights"][0]["relics"] = relics
    assert not cp.failures(cp.check(folder(tmp_path, pub, raw=chest(removed)), GAME, {"relics_held"})[2])
    pub["fights"][0]["relics"] = 5 - relics
    assert cp.failures(cp.check(folder(tmp_path, pub, raw=chest(removed)), GAME, {"relics_held"})[2])


def key_failures(data):
    return [(f["field"], f["published"], f["expected"]) for f in cp.failures(cp.check(data, GAME, {"answer_key"})[2])]


def test_a_key_run_that_is_not_published_fails(tmp_path):
    pub = {**page(), "ts": TS + 1}
    assert key_failures(folder(tmp_path, pub)) == [("runs", "not published", "published")]


def test_a_pick_with_turned_down_cards_is_expected_in_cards_rewarded(tmp_path):
    pub = page()
    pub["timeline"][0]["cardsRewarded"] = []
    assert key_failures(folder(tmp_path, pub)) == [("timeline[0].cardsRewarded", "missing", ["ZAP"])]


@pytest.mark.parametrize("gained, offered, bad", [(True, False, 0), (False, False, 1), (True, True, 1)])
def test_a_pick_with_no_turned_down_cards_is_a_gain_and_no_offer(tmp_path, made_up_key, gained, offered, bad):
    pick = {"floor": 1, "screen": "BRAIN_LEECH", "picked": ["ZAP"], "turned_down": None}
    made_up_key.write_text(json.dumps(key(choose_a_card_picks=[pick])), encoding="utf-8")
    at = {"CARD.ZAP": [{"floor": 0, "picked": True}]}
    pub = {**page(), "eventCardsGained": at if gained else {}, "cardsOffered": at if offered else {}}
    assert len(key_failures(folder(tmp_path, pub))) == bad
    made_up_key.write_text(json.dumps(key(choose_a_card_picks=[{**pick, "screen": "SEA_GLASS"}])), encoding="utf-8")
    assert len(key_failures(folder(tmp_path, pub))) == bad


def test_the_committed_key_names_one_player_and_no_account():
    import re
    from pathlib import Path
    text = (Path(cp.__file__).parent / "answer_key.json").read_text(encoding="utf-8")
    doc = json.loads(text)
    assert len(doc["runs"]) == 22 and doc["player"] == "splitswigs" and not re.search(r"\d{15,}", text)


def test_diff_lists_each_changed_value(tmp_path):
    old, new = folder(tmp_path / "old"), tmp_path / "new"
    pub = copy.deepcopy(page())
    pub["timeline"][1]["hpBefore"] = 71
    folder(new, pub)
    assert cp.diff(old, new) == [{"run": f"{SLUG} {TS}", "field": "timeline[1].hpBefore", "old": 70, "new": 71}]


def two_acts():
    """A run that beat Act 1's boss and died to Act 2's."""
    raw, pub = run_file(), page()
    raw["map_point_history"].append([node("boss", 0)])
    raw.update(win=False, killed_by_encounter="ENCOUNTER.MADE_UP_BOSS")
    pub.update(won=False, floor=4)
    pub["timeline"].append({"type": "boss", "act": 2, "hpBefore": 50})
    pub["fights"].append({"type": "boss", "enc": "ENCOUNTER.MADE_UP_BOSS", "won": False})
    return raw, pub


def boss_deaths(data):
    return cp.check(data, GAME, {"boss_deaths"})


def test_a_death_at_the_second_acts_boss_passes(tmp_path):
    raw, pub = two_acts()
    checked, passed, found = boss_deaths(folder(tmp_path, pub, raw=raw))
    assert checked["boss_deaths"] == passed["boss_deaths"] == 1 and found == []


def test_a_death_filed_under_the_wrong_act_fails(tmp_path):
    raw, pub = two_acts()
    pub["fights"][0]["won"], pub["fights"][1]["won"] = False, True
    found = cp.failures(boss_deaths(folder(tmp_path, pub, raw=raw))[2])
    assert [(f["field"], f["published"], f["expected"]) for f in found] == [("boss deaths", [1], [2])]


def test_an_abandoned_runs_boss_death_is_excepted_but_its_acts_are_not(tmp_path):
    raw, pub = two_acts()
    raw.update(was_abandoned=True, killed_by_encounter="NONE.NONE")
    found = boss_deaths(folder(tmp_path / "a", pub, raw=raw))[2]
    assert [f["field"] for f in found] == ["boss deaths"] and cp.failures(found) == []
    # the other way round: the file names the boss as the killer and the page stores it as won
    raw["killed_by_encounter"], pub["fights"][1]["won"] = "ENCOUNTER.MADE_UP_BOSS", True
    found = boss_deaths(folder(tmp_path / "c", pub, raw=raw))[2]
    assert [f["expected"] for f in found] == [[2]] and cp.failures(found) == []
    raw["killed_by_encounter"], pub["fights"][1]["won"] = "NONE.NONE", False
    pub["timeline"][3]["act"] = 3
    assert [f["field"] for f in cp.failures(boss_deaths(folder(tmp_path / "b", pub, raw=raw))[2])] == [
        "boss reached", "boss deaths"]


def test_an_earlier_acts_wrong_death_fails_on_an_abandoned_run(tmp_path):
    raw, pub = two_acts()
    raw.update(was_abandoned=True, killed_by_encounter="NONE.NONE")
    pub["fights"][0]["won"] = False  # act 1's boss was beaten; act 2's is the one quit at
    found = cp.failures(boss_deaths(folder(tmp_path, pub, raw=raw))[2])
    assert [(f["field"], f["published"], f["expected"]) for f in found] == [("boss deaths", [1, 2], [])]


def test_the_check_shares_no_page_code():
    import re
    source = open(cp.__file__, encoding="utf-8").read()
    assert not re.search(r"^\s*(from|import)\s+(run|handler|records|build_site)\b", source, re.M)


@pytest.mark.parametrize("seed, passes", [("TWO WORDS", True), ("ONEWORD", False)])
def test_a_missing_run_with_a_seed_the_upload_check_refuses_passes(tmp_path, seed, passes):
    data = folder(tmp_path)
    add_copy(data, missing_run(seed=seed))
    checked, passed, found = cp.check(data, GAME, {"completeness"})
    assert (not cp.failures(found)) is passes and (passed == checked) is passes
    assert [f["exception"] for f in found] == [cp.UNSAFE_SEED if passes else None]


def carded(*props, teammate=False, **changes):
    doc = missing_run(**changes)
    card = {"id": "CARD.ZAP", "props": {"strings": list(props)}}
    if teammate:
        doc["players"].append({"id": "2002", "character": "CHARACTER.TESTER", "deck": [card]})
    else:
        doc["players"][0]["deck"].append(card)
    return doc


FREE_TEXT = {"name": "Note", "value": "some free text"}


@pytest.mark.parametrize("doc, passes", [
    (carded(FREE_TEXT), True),
    (carded({"name": "A Note", "value": 1}), True),
    (carded({"name": "Count", "value": 2 ** 53 + 1}), True),
    (carded({"name": "Notes", "value": ["fine", "not fine"]}), True),
    (carded(FREE_TEXT, teammate=True), False),
    (carded({"name": "Note", "value": "ONEWORD"}, {"name": "Count", "value": 2 ** 53}), False),
], ids=["text", "name", "int", "list", "teammate", "safe"])
def test_a_missing_run_passes_only_when_its_own_card_text_is_refused(tmp_path, doc, passes):
    data = folder(tmp_path)
    add_copy(data, doc)
    checked, passed, found = cp.check(data, GAME, {"completeness"})
    assert (not cp.failures(found)) is passes and (passed == checked) is passes
    assert [f["exception"] for f in found] == [cp.UNSAFE_CARD if passes else None]


def test_a_refused_copy_beside_a_clean_copy_of_a_missing_run_fails(tmp_path):
    data = folder(tmp_path)
    add_copy(data, carded(FREE_TEXT), "b")
    add_copy(data, missing_run(), "c")
    assert failed(data) == {"completeness"}


def test_the_seed_pattern_is_the_upload_checks():
    handler = (cp.ROOT / "infra" / "lambda" / "ingest" / "handler.py").read_text(encoding="utf-8")
    assert f'SAFE_STRING_RE = re.compile(r"{cp.SAFE_SEED.pattern}")' in handler
    assert f"MAX_ABS_INT = 2 ** {cp.MAX_ABS_INT.bit_length() - 1}\n" in handler
    assert "MAX_DEPTH = 12\n" in handler


def test_a_failed_player_check_names_every_rule_it_lost_and_never_the_message(monkeypatch):
    def boom(*a):
        raise KeyError("private")

    monkeypatch.setattr(cp, "check_player", boom)
    checked, passed, found, totals, partials = cp._job((None, None, None, {"deck", "completeness", "answer_key"}, None))
    assert "private" not in str(checked)
    lost = {key[1]: key[2] for key in pickle.loads(pickle.dumps(checked)) if key[0] == cp.CRASHED}
    assert set(lost) == {"deck", "completeness"}
    assert all(re.fullmatch(r"KeyError at test_check_published\.py:\d+", where) for where in lost.values())
    assert not passed and not found and not totals and not partials


EVENT_FIGHT = "ENCOUNTER.MADE_UP_EVENT_FIGHT"


def covered(measured=(3,), event_fight=False, log_cut=False):
    """A boss fight on floor 3 (and, if asked, an event's fight on floor 2); the page measures `measured`."""
    raw, pub = run_file(), page()
    pub["timeline"][2].update(floor=2, turns=3, enc="ENCOUNTER.MADE_UP_BOSS")
    if event_fight:
        raw["map_point_history"][0][1]["rooms"] = [{"model_id": "EVENT.X", "room_type": "event"},
                                                   {"model_id": EVENT_FIGHT, "room_type": "monster"}]
        pub["timeline"][1].update(floor=1, turns=2, enc="EVENT.X", fight=EVENT_FIGHT)
    pub["measured"] = [{"floor": f} for f in measured]
    if log_cut:
        pub["logCut"] = {"floor": 3, "reason": "cut"}
    return raw, pub


def coverage(data):
    return cp.check(data, GAME, {"log_coverage"})


def coverage_failures(found):
    return [(f["published"], f["expected"]) for f in cp.failures(found)]


@pytest.mark.parametrize("measured, event_fight, log_cut, bad", [
    ((3,), False, False, []),
    ((), False, False, [("partial", "whole")]),
    ((), False, True, [("partial", "whole")]),  # logCut alone proves nothing
    ((2, 3), True, False, [("whole", "partial")]),
    ((3,), True, False, []),  # the event's fight is missing from the log, and the page says so
])
def test_the_missing_fights_note_matches_the_log(tmp_path, measured, event_fight, log_cut, bad):
    raw, pub = covered(measured, event_fight, log_cut)
    checked, passed, found = coverage(folder(tmp_path, pub, raw=raw))
    assert checked["log_coverage"] == 1 and coverage_failures(found) == bad


def numbered(events):
    return [{**e, "q": q} for q, e in enumerate(events)]


def cut_case(kind):
    """(log, logHealth) of a run whose one boss fight was, or was not, cut off."""
    events, health = log(), None
    if kind == "err":
        events = numbered(events + [{"f": 0, "t": 1, "k": "err", "a": {}}])
    elif kind == "flagged":
        health = {"v": 1, "incompleteFights": [0]}
    elif kind == "open, not last":
        events = numbered(events + [{"f": 1, "t": 1, "k": "fight0", "a": {"enc": "ENCOUNTER.OTHER"}},
                                    {"f": 1, "t": 1, "k": "fight1", "a": {}}])
    return events, health


@pytest.mark.parametrize("kind", ["err", "flagged", "open, not last", "open, last"])
@pytest.mark.parametrize("has_row", [True, False])
def test_a_cut_fight_is_worked_out_from_the_log(tmp_path, monkeypatch, kind, has_row):
    # an open earlier fight would be an abandoned attempt to the real projection: keep every event
    if kind == "open, not last":
        monkeypatch.setattr(cp, "kept_events", lambda events: events)
    events, health = cut_case(kind)
    raw, pub = covered((3,) if has_row else ())
    if health:
        raw["slay_my_stats_mod"] = {"logHealth": health}
    found = coverage(folder(tmp_path, pub, events=events, raw=raw))[2]
    cut = kind != "open, last"
    assert coverage_failures(found) == ([] if cut != has_row else
                                        [("whole", "partial")] if cut else [("partial", "whole")])


@pytest.mark.parametrize("unsettled, bad", [
    ([3], []),
    ([2], [("partial", "whole")]),  # the floor that has no row is not the unsettled one
])
def test_an_unsettled_fight_is_not_a_missing_fight(tmp_path, unsettled, bad):
    raw, pub = covered(())
    pub["logUnsettled"] = unsettled
    checked, _, found = coverage(folder(tmp_path, pub, raw=raw))
    assert checked["log_coverage"] == 1 and coverage_failures(found) == bad


def test_a_timeline_fight_with_no_floor_has_no_row(tmp_path):
    raw, pub = covered()
    del pub["timeline"][2]["floor"]
    assert coverage_failures(coverage(folder(tmp_path, pub, raw=raw))[2]) == [("partial", "whole")]


def test_the_fights_are_compared_once_per_run(tmp_path, monkeypatch):
    calls, real = [], cp._compare_fights
    monkeypatch.setattr(cp, "_compare_fights", lambda *a: calls.append(a) or real(*a))
    raw, pub = covered(event_fight=True)
    checked, _, _ = coverage(folder(tmp_path, pub, raw=raw))
    assert checked[cp.LACKS_FIGHT, "unknown"] == 1 and len(calls) == 1


def test_the_report_counts_runs_lacking_a_fight_by_mod_version_without_failing(tmp_path):
    raw, pub = covered(event_fight=True)
    raw["slay_my_stats_mod"] = {"version": "9.9"}
    checked, passed, found = coverage(folder(tmp_path, pub, raw=raw))
    text, bad = cp.report({"log_coverage"}, checked, passed, found)
    assert not bad and "lacks a fight, mod 9.9: 1" in text


def test_a_run_with_no_log_is_not_judged_for_coverage(tmp_path):
    data = folder(tmp_path)
    write(data / "raw" / ACCOUNT / "a.jsonl.gz", run_file())
    assert [f["unjudged"] for f in coverage(data)[2]] == ["no event log to compare with"]


def longer_log(cards=2):
    """log() with more plays in its turn, and the energy left to match."""
    events = log()
    play = events[4]
    events[5:5] = [copy.deepcopy(play) for _ in range(cards - 1)]
    for e in events[5:-1]:
        e["a"]["energySpent"] = 0
    for q, e in enumerate(events):
        e["q"] = q
    return events


@pytest.mark.parametrize("first, second, kept", [
    (longer_log(), log(), 2),  # a longer earlier copy is kept
    (log(), longer_log(), 2),
    (log(), longer_log(1), 1),
])
def test_the_compared_log_is_the_one_the_site_keeps(tmp_path, first, second, kept):
    pub = page()
    pub["records"]["cardsInTurn"]["n"] = 7
    data = folder(tmp_path, pub, events=first)
    add_copy(data, {**run_file(), "telemetry": {"log": second}})
    found = cp.failures(cp.check(data, GAME, {"cards_in_turn"})[2])
    assert [f["expected"] for f in found] == [kept]


def test_the_later_copy_is_kept_on_a_tie(tmp_path):
    other = log()
    other[3]["a"]["n"], other[5]["a"]["energy"] = 2, 3
    pub = page()
    pub["records"]["energyInTurn"]["n"] = 7
    data = folder(tmp_path, pub)
    add_copy(data, {**run_file(), "telemetry": {"log": other}})
    assert [f["expected"] for f in cp.failures(cp.check(data, GAME, {"energy_in_turn"})[2])] == [5]


@pytest.mark.parametrize("rule, key, shorter", [("cards_in_turn", "cardsInTurn", 1),
                                                ("energy_in_turn", "energyInTurn", 4)])
def test_a_figure_from_a_shorter_copy_is_excepted_and_one_from_no_copy_fails(tmp_path, rule, key, shorter):
    longer = longer_log()
    longer[3]["a"]["n"], longer[-1]["a"]["energy"] = 2, 3
    pub = page()
    pub["records"]["events"] = len(log())
    data = folder(tmp_path, pub)
    add_copy(data, {**run_file(), "telemetry": {"log": longer}})
    found = cp.check(data, GAME, {rule})[2]
    assert [(f["published"], f["exception"]) for f in found] == [
        (shorter, "published from a shorter copy of the log")]
    pub["records"][key]["n"] = 9
    write(data / "users" / SLUG / "2026-09.json.gz", {"runs": [pub]})
    assert [f["published"] for f in cp.failures(cp.check(data, GAME, {rule})[2])] == [9]


def test_a_coverage_note_from_a_shorter_copy_is_excepted(tmp_path):
    raw, pub = covered(measured=())
    pub["records"]["events"] = len(log()) - 1
    data = folder(tmp_path, pub, raw=raw)
    assert coverage_failures(coverage(data)[2]) == [("partial", "whole")]
    # a shorter copy without the boss fight explains the page's partial
    other = log()[:-1]
    other[0]["a"]["enc"] = "ENCOUNTER.OTHER"
    write(data / "raw" / ACCOUNT / "0.jsonl.gz", {**raw, "telemetry": {"log": other}})
    found = coverage(data)[2]
    assert [f["exception"] for f in found] == ["published from a shorter copy of the log"]


@pytest.mark.parametrize("shown, events, excepted", [
    (None, 5, True),  # the short copy records no turn: nothing shown is what it gives
    (None, 4, False),  # no copy has that many events
    (9, 5, False),  # the event count matches, the figure does not
])
def test_the_shorter_copy_is_the_one_the_records_were_read_from(tmp_path, shown, events, excepted):
    short = [e for e in log() if e["k"] not in ("turn0", "play1", "blk")]
    pub = page()
    pub["records"] = {"events": events, **({} if shown is None else {"cardsInTurn": {"n": shown}})}
    data = folder(tmp_path, pub)
    write(data / "raw" / ACCOUNT / "0.jsonl.gz", {**run_file(), "telemetry": {"log": short}})
    found = cp.check(data, GAME, {"cards_in_turn"})[2]
    assert bool(found) and bool(cp.failures(found)) is not excepted


@pytest.mark.parametrize("model", ["", None])
@pytest.mark.parametrize("extra, lacks", [(0, True), (1, False)])
def test_an_unnamed_fight_is_recorded_when_the_log_has_one_over(tmp_path, model, extra, lacks):
    raw, pub = covered()
    raw["map_point_history"][0][1]["rooms"] = [{"room_type": "monster", "model_id": model}]
    other = [{"q": -2, "f": 0, "t": 1, "k": "fight0", "a": {"enc": "ENCOUNTER.OTHER"}},
             {"q": -1, "f": 0, "t": 1, "k": "fight1", "a": {}}]
    events = other * extra + log()
    found = coverage(folder(tmp_path, pub, events=events, raw=raw))[2]
    assert coverage_failures(found) == ([("whole", "partial")] if lacks else [])


def test_one_copy_has_to_explain_every_figure(tmp_path):
    cards_only, energy_only = log(), log()
    cards_only[3]["a"]["n"] = 3
    del energy_only[4]["a"]["playIndex"]
    longer = longer_log()
    longer[3]["a"]["n"], longer[-1]["a"]["energy"] = 2, 3
    pub = page()
    pub["records"]["events"] = len(log())
    data = folder(tmp_path, pub, events=longer)
    for name, events in (("0", cards_only), ("1", energy_only)):
        write(data / "raw" / ACCOUNT / f"{name}.jsonl.gz", {**run_file(), "telemetry": {"log": events}})
    found = cp.check(data, GAME, {"cards_in_turn", "energy_in_turn"})[2]
    assert sorted(f["rule"] for f in cp.failures(found)) == ["cards_in_turn", "energy_in_turn"] == sorted(
        f["rule"] for f in found)


@pytest.mark.parametrize("dropped, rule", [("turn0", "cards_in_turn"), ("play1", "energy_in_turn")])
def test_a_copy_with_something_to_publish_does_not_explain_a_missing_figure(tmp_path, dropped, rule):
    short = [copy.deepcopy(e) for e in log() if e["k"] != dropped]
    for e in short:
        e["a"].pop("playIndex", None)
    pub = page()
    pub["records"] = {"events": len(short)}
    data = folder(tmp_path, pub)
    write(data / "raw" / ACCOUNT / "0.jsonl.gz", {**run_file(), "telemetry": {"log": short}})
    assert [f["rule"] for f in cp.failures(cp.check(data, GAME, {rule})[2])] == [rule]


def test_a_copy_without_action0_has_no_energy_to_publish(tmp_path):
    short = [e for e in log() if e["k"] != "action0"]
    pub = page()
    pub["records"] = {"events": len(short), "cardsInTurn": {"n": 1}, "blockInTurn": {"n": 6}}
    data = folder(tmp_path, pub)
    write(data / "raw" / ACCOUNT / "0.jsonl.gz", {**run_file(), "telemetry": {"log": short}})
    found = cp.check(data, GAME, {"energy_in_turn"})[2]
    assert found and not cp.failures(found)


# -- damage_owner -------------------------------------------------------------

def pw(power, n, d, seat=None, target=7, **more):
    who = {} if seat is None else {"sourceSlot": seat}
    return "pow", {"c": "Dummy", "p": f"POWER.{power}_POWER", "n": n, "d": d, "targetId": target, **who, **more}


def loss(hp, left, target=7):
    return "hp", {"c": "Dummy", "d": -hp, "hp": left, "targetId": target}


def hit(hp, left, target=7, **more):
    """A hit on the enemy, after its hp event; no dealer unless `more` seats it."""
    return [loss(hp, left, target),
            ("hit", {"by": "", "t": "Dummy", "targetId": target, "enemy": True, "unb": hp, **more})]


TICK = pw("POISON", 0, -1)


def shared(left=30):
    """Seat 0 swings for 10, then 2 and 4 poison (seat 0 and 1) tick for 6."""
    return [*hit(10, 40, sourceSlot=0, by="P"), pw("POISON", 2, 2, 0), pw("POISON", 6, 4, 1),
            *hit(6, left), pw("POISON", 5, -1)]


def owners(events, shown, removed, parser=35, relics=(), later=(), build="v0.115.0"):
    events = [("fight0", {"enc": "ENCOUNTER.MADE_UP_BOSS"}), *events, ("fight1", {})]
    events = [{"q": q, "f": 0, "t": 1, "k": k, "a": a} for q, (k, a) in enumerate(events, 1)]
    doc = {**run_file(), "build_id": build,
           "players": [run_file()["players"][0], {"id": "1002", "relics": list(relics)}]}
    doc["map_point_history"] = [doc["map_point_history"][0] + [{"player_stats": [{}, s]} for s in later]]
    pub = {**page(), "measured": [{"floor": 3, "damageBySlot": shown, "removed": removed}]}
    run = cp.Run(pub, doc, 0, {**cp.facts_of(events, 0, doc, doc), "events_raw": events}, GAME, parser=parser)
    checked, bad, *_ = cp.rule_damage_owner(run)
    assert checked == 1
    return bad, run.tally


def test_owner_shared_poison():
    bad, tally = owners(shared(), [12, 4], 16)
    assert bad == []
    assert tally[cp.OWNER, "owned directly"] == 10 and tally[cp.OWNER, "owned by poison"] == 6


@pytest.mark.parametrize("shown", [[10, 0], [16, 0], [8, 8]])
def test_owner_wrong_poison_credit_fails(shown):
    assert owners(shared(), shown, 16)[0]


def test_owner_negative_and_over_removed_fail():
    assert any("negative" in f for f, *_ in owners(shared(), [-1, 4], 16)[0])
    assert any("more than removed" in f for f, *_ in owners(shared(), [12, 4], 15)[0])


def test_owner_doom_kill():
    events = [pw("DOOM", 30, 30, 1), loss(20, 0), ("doom", {"c": ["Dummy"]})]
    bad, tally = owners(events, [0, 20], 20)
    assert bad == [] and tally[cp.OWNER, "owned by doom"] == 20


def test_owner_demise_beside_equal_poison():
    events = [pw("POISON", 5, 5, 0), pw("DEMISE", 5, 5, 1), *hit(5, 30),
              ("side1", {"side": "Enemy"})]
    bad, tally = owners(events, [0, 5], 5)
    assert bad == [] and tally[cp.OWNER, "owned by demise"] == 5


def test_owner_misery_hands_on_the_first_shares():
    events = [pw("POISON", 2, 2, 0), pw("POISON", 6, 4, 1), ("action0", {"id": 4, "sourceSlot": 0, "targetId": 7}),
              pw("POISON", 6, 6, 0, target=8, card="CARD.MISERY", action=4),
              ("play1", {"card": "CARD.MISERY", "sourceSlot": 0, "targetId": 7, "action": 4}),
              *hit(6, 20, target=8), pw("POISON", 5, -1, target=8)]
    assert owners(events, [2, 4], 6)[0] == []


def test_owner_strangle_uses_the_amount_before_the_card():
    events = [pw("STRANGLE", 3, 3, 1), ("action0", {"id": 4, "sourceSlot": 1, "targetId": 7}),
              pw("STRANGLE", 5, 2, 1, action=4),
              ("play1", {"card": "CARD.BONK", "sourceSlot": 1, "targetId": 7, "action": 4}),
              *hit(3, 30, action=4)]
    bad, tally = owners(events, [0, 3], 3)
    assert bad == [] and tally[cp.OWNER, "owned by strangle"] == 3


def test_owner_pet_hit_with_a_null_source_slot():
    events = [*hit(2, 40, sourceSlot=0, by="P"), *hit(7, 30, sourceSlot=None, petOwnerSlot=1, by="Pet")]
    bad, tally = owners(events, [2, 7], 9)
    assert bad == [] and tally[cp.OWNER, "owned directly"] == 9


def test_owner_capped_demise_hit_on_a_survivor_ignores_larger_poison():
    events = [pw("POISON", 9, 9, 0), pw("DEMISE", 5, 5, 1), *hit(1, 30), ("side1", {"side": "Enemy"})]
    bad, tally = owners(events, [0, 1], 1)
    assert bad == [] and tally[cp.OWNER, "owned by demise"] == 1


def test_owner_capped_strangle_hit_on_a_survivor_ignores_larger_poison():
    events = [pw("POISON", 9, 9, 0), pw("STRANGLE", 3, 3, 1), ("action0", {"id": 4, "sourceSlot": 1, "targetId": 7}),
              ("play1", {"card": "CARD.BONK", "sourceSlot": 1, "targetId": 7, "action": 4}),
              *hit(1, 30, action=4), ("side1", {"side": "Player"})]  # the fight goes on
    bad, tally = owners(events, [0, 1], 1)
    assert bad == [] and tally[cp.OWNER, "owned by strangle"] == 1


def test_owner_null_damage_id_does_not_use_up_a_resolved_loss():
    events = [*hit(2, 40, sourceSlot=0, by="P", damageId=None), ("snap", {"creatures": []}),
              ("damageResolved", {"t": "Dummy", "targetId": 7, "hpLost": 7, "sourceSlot": 1, "damageId": None}),
              loss(7, 30), pw("WEAK", 1, 1, 0)]
    bad, tally = owners(events, [2, 7], 9)
    assert bad == [] and tally[cp.OWNER, "owned by other"] == 7


def test_owner_replayed_strangle_hits_for_the_earlier_repeats_stack():
    play = ("play1", {"card": "CARD.STRANGLE", "sourceSlot": 1, "targetId": 7, "action": 4})
    events = [("action0", {"id": 4, "sourceSlot": 1, "targetId": 7}), play, pw("STRANGLE", 3, 3, 1, action=4),
              play, *hit(3, 30, action=4), pw("STRANGLE", 6, 3, 1, action=4)]
    bad, tally = owners(events, [0, 3], 3)
    assert bad == [] and tally[cp.OWNER, "owned by strangle"] == 3


@pytest.mark.parametrize("plays, shown", [(2, [0, 2]), (1, [0, 0])])
def test_owner_replayed_strangle_with_effects_ahead_of_both_plays(plays, shown):
    play = ("play1", {"card": "CARD.STRANGLE", "sourceSlot": 1, "targetId": 7, "action": 4})
    events = [("action0", {"id": 4, "sourceSlot": 1, "targetId": 7}), pw("STRANGLE", 2, 2, 1, action=4),
              pw("STRANGLE", 4, 2, 1, action=4), *hit(2, 30, action=4), *[play] * plays]
    bad, tally = owners(events, shown, 2)
    assert tally[cp.OWNER, "owned by strangle"] == shown[1]
    assert bool(bad) == (plays == 1)  # one play saves the amount from before the card only


def test_owner_stack_with_an_unlogged_change_is_nobodys():
    events = [pw("POISON", 10, 10, 0), pw("POISON", 13, 5, 1), *hit(13, 30), pw("POISON", 12, -1)]
    bad, tally = owners(events, [0, 0], 13)
    assert bad == [] and tally[cp.OWNER, f"unowned, {cp.UNSEEN}"] == 13


def test_owner_fallback_card_stays_in_its_turn():
    events = [("pow", {"c": "P", "p": cp.HAUNT, "n": 7, "d": 7, "targetSlot": 0}),
              ("play1", {"card": "CARD.SOUL", "sourceSlot": 0}), ("side1", {"side": "Player"}),
              ("side0", {"side": "Enemy"}), pw("POISON", 7, 7, 1), *hit(7, 0)]
    bad, tally = owners(events, [0, 7], 7)
    assert bad == [] and tally[cp.OWNER, "owned by poison"] == 7


def test_owner_unrecognised_hit_fails_naming_fight_kind_and_hp():
    bad, _ = owners([pw("WEAK", 1, 1, 0), *hit(7, 30)], [0, 0], 7)
    assert bad == [("measured floor 3 ENCOUNTER.MADE_UP_BOSS unowned no-dealer hit", 7, "a known reason")]


def test_owner_unexplained_loss_fails():
    bad, _ = owners([("snap", {"creatures": []}), loss(7, 30), pw("WEAK", 1, 1, 0)], [0, 0], 7)
    assert [f for f, *_ in bad] == ["measured floor 3 ENCOUNTER.MADE_UP_BOSS unowned hp loss"]


def test_owner_tie_is_unowned_and_passes():
    events = [pw("STRANGLE", 4, 4, 0), pw("POISON", 4, 4, 1), ("action0", {"id": 4, "sourceSlot": 0}),
              ("play1", {"card": "CARD.BONK", "sourceSlot": 0, "action": 4}), *hit(4, 0, action=4)]
    bad, tally = owners(events, [0, 0], 4)
    assert bad == [] and tally[cp.OWNER, f"unowned, {cp.TIE}"] == 4


def test_owner_older_parser_and_no_seats_are_not_judged(monkeypatch):
    with pytest.raises(cp.NotJudged):
        owners(shared(), [12, 4], 16, parser=34)
    monkeypatch.setenv("CHECK_OWNER_PARSER", "34")
    assert owners(shared(), [12, 4], 16, parser=34)[0] == []
    with pytest.raises(cp.NotJudged):
        owners(hit(6, 30), [0, 0], 6)


def test_owner_with_no_shares_anywhere_is_not_a_failure():
    none = cp.Counter()
    assert cp.unchecked({"damage_owner"}, none) == []
    none[cp.OWNER, "runs with shares"] = 1
    assert cp.unchecked({"damage_owner"}, none) == ["damage_owner"]


def test_owner_rule_runs_over_a_data_folder(tmp_path):
    events = [("fight0", {"enc": "ENCOUNTER.MADE_UP_BOSS"}), *shared(), ("fight1", {})]
    events = [{"q": q, "f": 0, "t": 1, "k": k, "a": a} for q, (k, a) in enumerate(events, 1)]
    raw = run_file()
    raw["players"].append({**raw["players"][0], "id": "1002"})
    pub = {**page(), "measured": [{"floor": 3, "damageBySlot": [16, 0], "removed": 16}]}
    data = folder(tmp_path, pub=pub, events=events, raw=raw)
    write(data / "users" / f"{SLUG}.json.gz", {"parser": 35})
    checked, passed, found = cp.check(data, GAME, rule_names={"damage_owner"})
    assert checked["damage_owner"] == 1 and not passed["damage_owner"] and cp.failures(found)
    text, failed_ = cp.report({"damage_owner"}, checked, passed, found)
    assert failed_ and "damage owner HP, owned by poison: 6" in text


# -- Concoct ------------------------------------------------------------------

def power(name, n, d, holder, giver):
    """A player's own power."""
    return "pow", {"c": "P", "p": f"POWER.{name}_POWER", "n": n, "d": d, "targetSlot": holder, "sourceSlot": giver}


def concocted(*held, poison=3, action=4, hit_by=1):
    """Seat 0 gives seat 1 Concoct 3; seat 1 attacks for 5 and the Poison it adds ticks."""
    added = pw("POISON", poison, poison, 1, action=action)
    struck = hit(5, 40, sourceSlot=hit_by, by="P", card="CARD.BONK", action=4)
    events = [power("CONCOCT", 3, 3, 1, 0), *held]
    events += [added, *struck]  # the log often writes the pow first
    return [*events, *hit(poison, 30), pw("POISON", poison - 1, -1)]


def test_concoct_poison_is_the_givers_from_parser_37():
    bad, tally = owners(concocted(), [3, 5], 8, parser=37)
    assert bad == [] and tally[cp.OWNER, "owned by poison"] == 3
    assert owners(concocted(), [0, 8], 8, parser=36)[0] == []


@pytest.mark.parametrize("build", ["v0.113.1", "v1", None])
def test_concoct_of_an_unchecked_version_stays_with_the_attacker(build):
    """The checker expects what the parser publishes for the same log."""
    events = concocted()
    log = [{"q": q, "t": 1, "k": k, "a": a} for q, (k, a) in enumerate([("fight0", {}), *events], 1)]
    parsed, _ = cp.fight_hp.owners(log, cp.fight_hp.read(log), 2, build=build)
    assert parsed == [0, 3]
    assert owners(events, [0, 8], 8, parser=37, build=build)[0] == []
    assert owners(events, [3, 5], 8, parser=37, build=build)[0]


def test_concoct_planted_mistake_swaps_owners_and_keeps_the_total():
    bad, _ = owners(concocted(), [0, 8], 8, parser=37)
    assert [f.rsplit(" ", 2)[-2:] for f, *_ in bad] == [["seat", "0"], ["seat", "1"]]


@pytest.mark.parametrize("events", [
    concocted(hit_by=0),  # the holder hit nothing
    concocted(action=9),  # another action
    concocted(poison=4),  # not Concoct's amount, and no Snecko Skull
    concocted(power("ENVENOM", 3, 3, 1, 1)),
    concocted(power("CORROSIVE_WAVE", 2, 2, 1, 1)),
    concocted(("side1", {"side": "Enemy"})),  # Concoct has ended
])
def test_concoct_planted_unproven_credit_fails(events):
    poison = events[-1][1]["n"] + 1
    direct = [5, 0] if any(k == "hit" and a.get("sourceSlot") == 0 for k, a in events) else [0, 5]
    theirs, holders = [direct[0] + poison, direct[1]], [direct[0], direct[1] + poison]
    assert owners(events, holders, 5 + poison, parser=37)[0] == []
    assert owners(events, theirs, 5 + poison, parser=37)[0]


def test_concoct_with_a_snecko_skull_and_two_givers():
    events = concocted(poison=4)
    assert owners(events, [4, 5], 9, parser=37, relics=[{"id": cp.SNECKO_SKULL}])[0] == []
    two = concocted(power("CONCOCT", 4, 1, 1, 1), poison=4)  # 3 from seat 0, 1 from seat 1
    assert owners(two, [3, 6], 9, parser=37)[0] == []


def skull_snap(*relics):
    return "snap", {"creatures": [], "you": [{"slot": 1, "relics": [{"id": r} for r in relics]}]}


def test_concoct_snecko_skull_is_the_one_held_at_that_fight():
    traded = [{"relics_removed": [cp.SNECKO_SKULL]}]
    assert owners(concocted(poison=4), [4, 5], 9, parser=37, later=traded)[0] == []
    bought = [{"relic_choices": [{"choice": cp.SNECKO_SKULL, "was_picked": True}]}, *traded]
    assert owners(concocted(poison=4), [0, 9], 9, parser=37, later=bought)[0] == []
    held = [skull_snap(cp.SNECKO_SKULL), *concocted(poison=4)]
    assert owners(held, [4, 5], 9, parser=37)[0] == []
    not_yet = [skull_snap(), *concocted(poison=4)]
    assert owners(not_yet, [0, 9], 9, parser=37, relics=[{"id": cp.SNECKO_SKULL}])[0] == []


@pytest.mark.parametrize("side, kept", [("Player", True), ("Enemy", False)])
def test_concoct_and_corrosive_wave_each_end_at_their_own_side_end(side, kept):
    """In an extra turn Corrosive Wave is gone and Concoct stays."""
    ends = ("side1", {"side": side})
    if kept:
        events = concocted(power("CORROSIVE_WAVE", 2, 2, 1, 1), ends)
    else:
        events = [power("CORROSIVE_WAVE", 2, 2, 1, 1), ends, *concocted()]
    assert owners(events, [3, 5] if kept else [0, 8], 8, parser=37)[0] == []


def test_concoct_peaks_match_a_repeated_fight_by_occurrence():
    enc = "ENCOUNTER.MADE_UP_BOSS"
    events = []
    for f, poison in enumerate((3, 4)):
        fight = [("fight0", {"enc": enc}), *concocted(poison=poison), ("fight1", {})]
        events += [{"q": len(events) + q, "f": f, "t": 1, "k": k, "a": a} for q, (k, a) in enumerate(fight, 1)]
    skull = {"id": cp.SNECKO_SKULL, "floor_added_to_deck": 4}
    doc = {**run_file(), "build_id": "v0.115.0",
           "players": [run_file()["players"][0], {"id": "1002", "relics": [skull]}]}
    pub = {**page(), "timeline": [{"floor": n, "turns": 1, "enc": enc} for n in (2, 4)]}
    run = cp.Run(pub, doc, 0, cp.facts_of(events, 0, doc, doc), GAME, parser=37, raw_log=events)
    assert [found[4][1]["poison"] for found in run.peaks()] == [3, 4]


def test_concoct_gives_one_poison_per_hit():
    second = pw("POISON", 6, 3, 1, action=4)  # one hit, so only the first of the two is Concoct's
    events = [power("CONCOCT", 3, 3, 1, 0), pw("POISON", 3, 3, 1, action=4), second,
              *hit(5, 40, sourceSlot=1, by="P", card="CARD.BONK", action=4), *hit(6, 30), pw("POISON", 5, -1)]
    assert owners(events, [3, 8], 11, parser=37)[0] == []
    assert owners(events, [6, 5], 11, parser=37)[0]


def test_concoct_reaches_peak_damage():
    events = [("fight0", {}), *concocted(), ("fight1", {})]
    events = [{"q": q, "f": 0, "t": 1, "k": k, "a": a} for q, (k, a) in enumerate(events, 1)]
    assert cp._peak_fight(events, 0, 2, frozenset())[0][1]["poison"] == 3
    assert cp._peak_fight(events, 0, 2)[0][1]["poison"] == 0


# -- damage_leader ------------------------------------------------------------

def leader(dealt, badge, floors=5, partial=False, open_last=None, me=0, extra=(), **doc):
    """Judges a two-player run with one finished fight of `dealt` damage per seat."""
    def strikes(amounts):
        return [e for seat, hp in enumerate(amounts) if hp
                for e in hit(hp, 40 - seat, sourceSlot=seat, by="P", card="CARD.BONK", damageId=seat)]
    enc = "ENCOUNTER.MADE_UP_BOSS"
    events = [("fight0", {"enc": enc}), *strikes(dealt),
              # neither a pet's hit nor one nobody dealt counts
              *hit(500, 30, sourceSlot=None, petOwnerSlot=1, by="Pet"), *hit(500, 20), *extra, ("fight1", {})]
    if open_last:
        events += [("fight0", {"enc": enc}), *strikes(open_last)]
    events = [{"q": q, "f": 0, "t": 1, "k": k, "a": a} for q, (k, a) in enumerate(events, 1)]
    rooms = [{"rooms": [{"room_type": "monster", "model_id": enc}]} for _ in range(2 if open_last or partial else 1)]
    doc = {**run_file(), "players": [run_file()["players"][0], {"id": "1002"}],
           "map_point_history": [rooms + [{}] * (floors - len(rooms))], **doc}
    pub = {**page(), "partySlot": me, "badges": [{"id": "DAMAGE_LEADER", "rarity": "bronze"}] if badge else []}
    run = cp.Run(pub, doc, me, {**cp.facts_of(events, me, doc, doc), "events_raw": events}, GAME)
    return run, cp.rule_damage_leader(run)


def test_damage_leader_matches_the_badge():
    assert leader([10, 7], True)[1] == (1, [])
    assert leader([10, 7], False, me=1)[1] == (1, [])
    assert leader([7, 7], True)[1] == (1, [])  # the first player on a tie
    assert leader([10, 7], False, floors=4)[1] == (1, [])


@pytest.mark.parametrize("dealt, badge", [([7, 10], True), ([10, 7], False)])
def test_damage_leader_planted_mistake_fails(dealt, badge):
    assert leader(dealt, badge)[1] == (1, [("badges DAMAGE_LEADER", badge, not badge)])


def test_damage_leader_counts_what_the_game_counts():
    """A Waterfall Giant at 999,999,999 HP is dead to the site's totals, not to the game's counter."""
    giant = [("hp", {"c": "Giant", "d": 999999999, "hp": 999999999, "targetId": 9}),
             *hit(20, 999999979, target=9, sourceSlot=1, by="P", damageId=9)]
    assert leader([10, 7], True, me=1, extra=giant)[1] == (1, [])


def test_damage_leader_reads_the_log_once(monkeypatch):
    run, _ = leader([10, 7], True)

    def again(*_):
        raise AssertionError("the log was read again")
    monkeypatch.setattr(cp, "kept_events", again)
    monkeypatch.setattr(cp.fight_hp, "read", again)
    assert cp.rule_damage_leader(run) == (1, [])


def test_damage_leader_needs_every_fight():
    with pytest.raises(cp.NotJudged):
        leader([10, 7], True, partial=True)
    assert leader([10, 7], True, open_last=[1, 2])[1] == (1, [])
    with pytest.raises(cp.NotJudged):
        leader([10, 7], True, open_last=[0, 20])


@pytest.mark.parametrize("doc", [{"was_abandoned": True}, {"game_mode": "blitz"}])
def test_damage_leader_no_badges_has_a_written_reason(doc):
    run, (_, bad) = leader([10, 7], False, **doc)
    assert cp._why(cp.BY_NAME["damage_leader"], run, *bad[0])[0]


# -- Relic rows ---------------------------------------------------------------

RELIC_GAME = cp.Game({}, frozenset(), relic_rarity={"RELIC.C": "Common", "RELIC.U": "Uncommon", "RELIC.R": "Rare",
                                                   "RELIC.S": "Shop"})


def floor(room, gold, got=(), **stats):
    return {"map_point_type": room, "rooms": [{"room_type": room}], "player_stats": [{
        "current_gold": gold, "relic_choices": [{"choice": c, "was_picked": True} for c in got], **stats}]}


def rows(*entries):
    """relicsOffered from (floor, relic, what)."""
    kinds = {"picked": {"picked": True}, "skipped": {"picked": False}, "granted": {"picked": True, "granted": True},
             "gold": {"picked": False, "void": "gold"}, "vote": {"picked": False, "void": "vote"},
             "price_unknown": {"picked": False, "void": "price_unknown"}}
    out = {}
    for n, relic, what in entries:
        out.setdefault(relic, []).append({"floor": n, **kinds[what]})
    return out


def judged(rule, floors, offered, players=1, parser=34, help_entries=(), **doc):
    """(checked, failures, unjudged) of one relic rule on a made-up run."""
    doc = {"build_id": "v0.114.0", "players": [{}] * players, "map_point_history": [floors],
           "slay_my_stats_mod": {"help": list(help_entries)}, **doc}
    run = cp.Run({"relicsOffered": offered}, doc, 0, None, RELIC_GAME, parser=parser)
    n, bad, *unjudged = rule(run)
    return n, bad, unjudged[0] if unjudged else []


@pytest.mark.parametrize("offered, fails", [
    (rows((0, "RELIC.C", "picked"), (0, "RELIC.U", "granted"), (0, "RELIC.R", "skipped")), False),
    (rows((0, "RELIC.C", "picked")), True),  # an obtained relic with no row
    (rows((0, "RELIC.C", "picked"), (0, "RELIC.U", "granted"), (0, "RELIC.R", "picked")), True),  # never obtained
    (rows((0, "RELIC.C", "picked"), (0, "RELIC.C", "granted"), (0, "RELIC.U", "granted")), True),  # two rows
    (rows((0, "RELIC.C", "picked"), (1, "RELIC.U", "granted")), True),  # wrong floor
    ({"RELIC.C": [{"floor": 0, "picked": True}], "RELIC.U": [{"floor": 0, "picked": False, "granted": True}]}, True),
    ({**rows((0, "RELIC.C", "picked"), (0, "RELIC.U", "granted")),
      "RELIC.R": [{"floor": 0, "picked": True, "void": "gold"}]}, True),
])
def test_every_obtained_relic_is_one_picked_row(offered, fails):
    floors = [floor("elite", 0, ["RELIC.C", "RELIC.U"]), floor("monster", 0)]
    assert bool(judged(cp.rule_relics_obtained, floors, offered)[1]) is fails


def shop(gold, got=(), after=None, spent=0, before=(), **stats):
    """A floor holding `before` with `gold` left on it, then the shop."""
    paid = gold - spent if after is None else after
    return [floor("monster", gold, before), floor("shop", paid, got, gold_spent=spent, **stats)]


def leave(floors, *relics):
    """The same floors with `relics` left unpicked on the last one's shelf."""
    *rest, last = floors
    s = last["player_stats"][0]
    choices = s["relic_choices"] + [{"choice": r, "was_picked": False} for r in relics]
    return [*rest, {**last, "player_stats": [{**s, "relic_choices": choices}]}]


# Uncommon: list 225, lowest 191, highest 259
@pytest.mark.parametrize("floors, what, failure", [
    (shop(300, ["RELIC.U"], spent=220, bought_relics=["RELIC.U"]), "picked", None),
    (shop(300, ["RELIC.U"], spent=220, bought_relics=["RELIC.C"]), "picked", "not in bought_relics"),
    (shop(300, ["RELIC.U"], spent=220, bought_relics=["RELIC.U"]), "granted", "in bought_relics"),
    (shop(300, ["RELIC.U"]), "picked", "no gold paid"),
    (shop(300, ["RELIC.U"], after=80), "picked", None),  # co-op: booked as lost, not spent
    (shop(300, ["RELIC.U"], spent=190), "picked", "below the lowest price"),
    (shop(300, ["RELIC.U"], spent=191), "picked", None),
    (shop(300, ["RELIC.U"], spent=75, after=80), "picked", None),  # card removal in spent, the relic in lost
    (shop(190), "skipped", "under the lowest price"),
    (shop(191), "skipped", None),
    (shop(160, after=200, gold_gained=40), "skipped", None),  # gold gained on the floor counts
    (shop(259), "gold", "highest price covered"),
    (shop(258), "gold", None),
    (shop(190), "gold", None),
    (shop(190), "vote", "no vote"),
    (shop(100, before=["RELIC.MEMBERSHIP_CARD"]), "skipped", None),  # lowest 95
    (shop(94, before=["RELIC.MEMBERSHIP_CARD"]), "skipped", "under the lowest price"),
    (shop(130, before=["RELIC.MEMBERSHIP_CARD"]), "gold", "highest price covered"),  # highest 129
    (shop(160, before=["RELIC.THE_COURIER"]), "skipped", None),  # lowest 152
    (shop(900, before=["RELIC.LORDS_PARASOL"]), "price_unknown", None),
    (shop(900, before=["RELIC.LORDS_PARASOL"]), "gold", "Parasol shop"),
    (shop(900, before=["RELIC.LORDS_PARASOL"]), "skipped", "Parasol shop"),
    (shop(900, ["RELIC.U"], before=["RELIC.LORDS_PARASOL"]), "picked", "Parasol shop"),
    (shop(900, ["RELIC.U"], before=["RELIC.LORDS_PARASOL"], bought_relics=["RELIC.U"]), "granted", None),
])
def test_shop_rows_follow_the_gold(floors, what, failure):
    if what not in ("picked", "granted"):
        floors = leave(floors, "RELIC.U")
    n, bad, unjudged = judged(cp.rule_relics_afford, floors, rows((1, "RELIC.U", what)))
    assert n == 1 and not unjudged
    assert not bad if failure is None else len(bad) >= 1 and failure in str(bad[0])


@pytest.mark.parametrize("bought", [[], None])
def test_a_shop_with_nothing_listed_as_bought_keeps_the_pick(bought):
    floors = shop(300, ["RELIC.U"], spent=220, **({} if bought is None else {"bought_relics": bought}))
    assert not judged(cp.rule_relics_afford, floors, rows((1, "RELIC.U", "picked")))[1]


def bought_run(timeline, offered=None, players=1, parser=39, **stats):
    """shop_bought over one shop node where a relic and a potion were obtained."""
    got = {"relic_choices": [{"choice": "RELIC.U", "was_picked": True}],
           "potion_choices": [{"choice": "POTION.X", "was_picked": True}] * 2}
    doc = {"players": [{}] * players, "map_point_history": [[node("shop", 50, **got, **stats)]]}
    run = cp.Run({"timeline": [timeline], "relicsOffered": offered or {}}, doc, 0, None, RELIC_GAME, parser=parser)
    return cp.rule_shop_bought(run)


@pytest.mark.parametrize("timeline, offered, stats, fails", [
    ({"potionsBought": ["POTION.X"]}, None, {"bought_potions": ["POTION.X"]}, False),
    ({"potionsBought": ["POTION.X"]}, None, {}, True),  # the planted mistake: a given potion published as bought
    ({"potionsBought": ["POTION.X", "POTION.X"]}, None, {"bought_potions": ["POTION.X"]}, True),
    ({"relicsBought": ["RELIC.U"]}, None, {"bought_relics": ["RELIC.U"]}, False),
    ({"relicsBought": ["RELIC.U"]}, None, {"bought_relics": ["RELIC.C"]}, True),
    ({"relicsBought": ["RELIC.U"]}, None, {}, True),
    ({"potionsBought": ["POTION.X"]}, rows((0, "RELIC.U", "picked")), {"bought_potions": ["POTION.X"]}, True),
])
def test_shop_bought_counts_only_listed_purchases(timeline, offered, stats, fails):
    assert bool(bought_run(timeline, offered, **stats)[1]) is fails


def test_shop_bought_leaves_multiplayer_and_old_parsers():
    assert bought_run({"potionsBought": ["POTION.X"]}, players=2) == (0, [])
    with pytest.raises(cp.NotJudged):
        bought_run({"potionsBought": ["POTION.X"]}, parser=36)


@pytest.mark.parametrize("timeline, stats, checked, fails", [
    ({"potionsBought": ["POTION.X"]}, {"bought_potions": ["POTION.X"]}, 1, False),
    ({"potionsBought": ["POTION.X", "POTION.X"]}, {"bought_potions": ["POTION.X"]}, 1, True),  # planted mistake
    ({"relicsBought": ["RELIC.U"]}, {"bought_relics": ["RELIC.C"]}, 1, True),
    ({"relicsBought": ["RELIC.U"]}, {"bought_potions": ["POTION.X"]}, 0, False),  # no relic list: unknown
    ({"potionsBought": ["POTION.X"]}, {"bought_potions": []}, 0, False),
])
def test_shop_bought_judges_a_list_a_multiplayer_node_has(timeline, stats, checked, fails):
    count, bad = bought_run(timeline, players=2, **stats)
    assert (count, bool(bad)) == (checked, fails)


def for_sale_run(published, taken=2, players=1, parser=39, after=True, relics=("RELIC.CAULDRON",), extra=(), **stats):
    """shop_for_sale over a shop where `taken` of Cauldron's five potions were taken, the rest declined, and the
    shelf's three were left."""
    potions = [{"choice": f"POTION.T{i}", "was_picked": True} for i in range(taken)] + [
        {"choice": p, "was_picked": False} for p in
        [f"POTION.D{i}" for i in range(5 - taken)] + ["POTION.S1", "POTION.S2", "POTION.S3", *extra]]
    got = [{"choice": r, "was_picked": True} for r in relics]
    nodes = [node("shop", 50, potion_choices=potions, relic_choices=got, **stats)]
    if after:
        nodes.append(node("monster", 50))
    run = cp.Run({"timeline": [{"potionsForSale": published}]},
                 {"players": [{}] * players, "map_point_history": [nodes]}, 0, None, RELIC_GAME, parser=parser)
    return cp.rule_shop_for_sale(run)


POTION_SHELF = ["POTION.S1", "POTION.S2", "POTION.S3"]


def test_shop_for_sale_takes_declined_offers_off_the_shelf():
    assert for_sale_run(POTION_SHELF)[:2] == (1, [])
    # the planted mistake: the three declined potions published as for sale
    assert for_sale_run(["POTION.D0", "POTION.D1", "POTION.D2", *POTION_SHELF])[1]
    assert for_sale_run(POTION_SHELF[:2])[1]                     # a shelf potion dropped
    assert for_sale_run(POTION_SHELF, taken=1)[:2] == (1, [])


def test_shop_for_sale_lists_what_it_cannot_tell():
    checked, bad, unjudged = for_sale_run(POTION_SHELF, extra=("POTION.S4",))   # another mod's larger shelf
    assert (checked, bad, len(unjudged)) == (0, [], 1)
    assert for_sale_run(POTION_SHELF, players=2) == (0, [])
    with pytest.raises(cp.NotJudged):
        for_sale_run(POTION_SHELF, parser=36)


@pytest.mark.parametrize("build, spent, excepted", [
    ("v0.99.1", 150, True),   # lowest 212 then
    ("v0.100.0", 150, False),
])
def test_a_cheap_purchase_is_a_known_exception_only_before_v0_100(build, spent, excepted):
    rule = cp.BY_NAME["relics_afford"]
    floors = shop(300, ["RELIC.U"], spent=spent, bought_relics=["RELIC.U"])
    doc = {"build_id": build, "players": [{}], "map_point_history": [floors]}
    run = cp.Run({"relicsOffered": rows((1, "RELIC.U", "picked"))}, doc, 0, None, RELIC_GAME, parser=34)
    (bad,) = rule.fn(run)[1]
    assert any(test(run, *bad) for _, test in rule.exceptions) is excepted


def test_other_shop_failures_before_v0_100_are_not_excepted():
    run = cp.Run({}, {"build_id": "v0.99.1"}, 0, None, RELIC_GAME, parser=34)
    assert not cp.cheaper_before_v0_100(run, "floor 1 shop RELIC.U offered under the lowest price", 1, 2)


@pytest.mark.parametrize("picked, want", [(True, [1, 1, 0, 0, 0, 0, 1, 1]), (False, [0] * 8)])
def test_a_lone_ancient_relic_counts_as_granted(picked, want):
    total = cp.Counter()
    offered = {"RELIC.C": [{"floor": 0, "type": "ancient", "enc": "EVENT.PAEL", "picked": picked}]}
    cp.add_to_totals(total, {"floor": 9, "won": True, "char": "TESTER", "asc": 0, "relicsOffered": offered})
    assert cp.unpack(total["solo.picks", "TESTER", "relics", "RELIC.C"]) == want + [0, 0]


def test_a_relic_removed_no_longer_discounts():
    floors = [floor("monster", 100, ["RELIC.MEMBERSHIP_CARD"]),
              floor("monster", 100, relics_removed=["RELIC.MEMBERSHIP_CARD"]), floor("shop", 100)]
    assert judged(cp.rule_relics_afford, leave(floors, "RELIC.U"), rows((2, "RELIC.U", "skipped")))[1]


def test_a_blitz_shop_offers_nothing():
    floors = leave(shop(900), "RELIC.U")
    assert judged(cp.rule_relics_afford, floors, rows((1, "RELIC.U", "skipped")), game_mode="blitz")[1]


def test_a_shelf_relic_with_no_known_price_is_not_judged():
    floors = leave(shop(0), "RELIC.MODDED")
    n, bad, unjudged = judged(cp.rule_relics_afford, floors, rows((1, "RELIC.MODDED", "price_unknown")))
    assert not bad and unjudged == ["shelf relic with no known price"]


@pytest.mark.parametrize("floors, relic", [
    (shop(100, after=10), "RELIC.U"),  # gold that does not add up
    (shop(100, before=["RELIC.MAW_BANK"]), "RELIC.U"),  # Maw Bank's 12 never arrived
    (shop(300, before=["RELIC.LUCKY_FYSH"], cards_gained=[{"id": "CARD.P"}]), "RELIC.U"),
    (shop(900), "RELIC.MODDED"),  # another mod's relic has no price
])
@pytest.mark.parametrize("void", ["price_unknown", "gold", "skipped"])
def test_a_shop_that_proves_nothing_shows_no_verdict(floors, relic, void):
    bad = judged(cp.rule_relics_afford, leave(floors, relic), rows((1, relic, void)))[1]
    assert bool(bad) is (void != "price_unknown"), bad  # the planted mistake: a verdict nothing proves


def test_a_game_relic_on_a_shelf_with_no_price_fails():
    floors = leave(shop(0), "RELIC.E")
    doc = {"build_id": "v0.114.0", "players": [{}], "map_point_history": [floors]}
    game = cp.Game({}, frozenset(), relic_rarity={"RELIC.E": "Event"})
    run = cp.Run({"relicsOffered": rows((1, "RELIC.E", "gold"))}, doc, 0, None, game, parser=34)
    (bad,) = cp.rule_relics_afford(run)[1]
    assert "game relic with no price" in bad[0]


@pytest.mark.parametrize("relic, fails", [("RELIC.E", True), ("RELIC.MODDED", False)])
def test_a_bought_relic_with_no_price_fails_only_for_a_game_relic(relic, fails):
    floors = shop(300, [relic], spent=200, bought_relics=[relic])
    game = cp.Game({}, frozenset(), relic_rarity={"RELIC.E": "Event"})
    run = cp.Run({"relicsOffered": rows((1, relic, "picked"))}, {"build_id": "v0.105.0",
                 "map_point_history": [floors]}, 0, None, game, parser=34)
    _, bad, unjudged = cp.rule_relics_afford(run)
    if fails:
        assert "game relic with no price" in bad[0][0] and not unjudged
    else:
        assert not bad and unjudged == ["bought relic with no known price"]


@pytest.mark.parametrize("left, offered, fails", [
    (["RELIC.U"], rows((1, "RELIC.U", "gold")), False),
    (["RELIC.U"], {}, True),  # a shelf relic left off the page
    ([], rows((1, "RELIC.U", "gold")), True),  # a row the shelf never had
    (["RELIC.U"], rows((1, "RELIC.U", "gold"), (1, "RELIC.U", "gold")), True),  # two rows
    (["RELIC.U"], rows((1, "RELIC.U", "gold"), (1, "RELIC.C", "skipped")), True),
])
def test_the_shop_shelf_is_the_unpicked_rows(left, offered, fails):
    n, bad, _ = judged(cp.rule_relics_afford, leave(shop(0), *left), offered)
    assert n == 1 and bool([b for b in bad if "unpicked rows" in b[0]]) is fails


def vote(taken, options=("C", "U", "R"), at=1):
    return {"kind": "treasure", "floor": at, "options": list(options), "taken": taken}


CHEST = [floor("treasure", 0, ["RELIC.C"])]
WON = rows((0, "RELIC.C", "picked"), (0, "RELIC.U", "skipped"), (0, "RELIC.R", "skipped"))
LOST = rows((0, "RELIC.C", "granted"), (0, "RELIC.U", "vote"), (0, "RELIC.R", "skipped"))
ALONE = rows((0, "RELIC.C", "granted"))


@pytest.mark.parametrize("entries, offered, fails", [
    ([vote("C")], WON, False),
    ([vote("C")], ALONE, True),  # the vote ignored
    ([vote("C")], LOST, True),
    ([vote("U")], LOST, False),
    ([vote("U")], WON, True),  # another option obtained read as a pick
    ([vote("U")], rows((0, "RELIC.C", "granted"), (0, "RELIC.U", "skipped"), (0, "RELIC.R", "skipped")), True),
    ([vote("C")], rows((0, "RELIC.C", "picked"), (0, "RELIC.U", "skipped")), True),  # an option dropped
    ([], ALONE, False),
    ([], WON, True),  # an offer with no logged vote
    ([vote("C", at=2)], WON, True),  # the log's floor read as the node index
    ([vote("C", options=["C"])], ALONE, False),
    ([vote("C", options=["U", "R"])], ALONE, False),  # not this chest's options
    ([vote("U"), vote("C")], WON, False),  # the last entry of a floor
])
def test_a_multiplayer_chest_follows_the_vote(entries, offered, fails):
    assert bool(judged(cp.rule_relics_vote, CHEST, offered, players=2, help_entries=entries)[1]) is fails


@pytest.mark.parametrize("offered, fails", [
    (rows((0, "RELIC.C", "skipped"), (0, "RELIC.U", "skipped"), (0, "RELIC.R", "skipped")), False),
    ({}, True),
])
def test_a_skip_vote_skips_every_option(offered, fails):
    found = judged(cp.rule_relics_vote, [floor("treasure", 0)], offered, players=2, help_entries=[vote("SKIP")])
    assert found[0] == 1 and bool(found[1]) is fails


def test_the_vote_rule_leaves_solo_runs_and_offers_nothing_in_blitz():
    assert judged(cp.rule_relics_vote, CHEST, WON, players=1) == (0, [], [])
    assert judged(cp.rule_relics_vote, CHEST, WON, players=2, help_entries=[vote("C")], game_mode="blitz")[1]


@pytest.mark.parametrize("rule", ["relics_obtained", "relics_afford", "relics_vote"])
@pytest.mark.parametrize("summary", [{"parser": 30}, {}])
def test_an_older_or_unknown_parser_is_not_judged_and_never_passes(tmp_path, rule, summary):
    raw = run_file()
    raw["players"].append({"id": "2"})
    data = folder(tmp_path, raw=raw)
    write(data / "users" / f"{SLUG}.json.gz", summary)
    checked, passed, found = cp.check(data, GAME, {rule})
    assert not checked[rule] and not passed and len(found) == 1 and found[0]["unjudged"]


def test_the_totals_count_every_slot():
    total = cp.Counter()
    offered = {"RELIC.C": [{"floor": 1, "type": "shop", "picked": True}],
               "RELIC.U": [{"floor": 2, "type": "shop", "picked": True, "granted": True}],
               "RELIC.R": [{"floor": 3, "type": "shop", "picked": False, "void": "gold"},
                           {"floor": 4, "type": "shop", "picked": False}]}
    cp.add_to_totals(total, {"floor": 9, "won": True, "char": "TESTER", "asc": 0, "relicsOffered": offered})
    got = {r: cp.unpack(total["solo.picks", "TESTER", "relics", f"RELIC.{r}"]) for r in "CUR"}
    assert got == {"C": [1, 1, 1, 1, 1, 0, 0, 0, 1, 0], "U": [1, 1, 0, 0, 0, 0, 1, 1, 0, 0],
                   "R": [0, 0, 0, 0, 1, 1, 0, 0, 1, 1]}


@pytest.mark.parametrize("slot, value", list(enumerate([2, 0, 1, 1, 0, 1, 1, 1])))
def test_a_wrong_pick_slot_fails_the_site_total(tmp_path, slot, value):
    stats = totals()
    stats["solo"]["picks"]["TESTER"]["relics"]["RELIC.HEFTY_TABLET"][slot] = value
    assert failed(folder(tmp_path, stats=stats)) == {"site_totals"}


@pytest.mark.parametrize("q, broken", [
    ([2, 1, 1, 1, 3, 1, 1, 1], False),
    ([1, 1, 0, 0, 1, 0, 2, 0], True),  # more granted than obtained
    ([2, 0, 0, 0, 1, 0, 0, 0], True),  # more picks than offers
    ([1, 2, 0, 0, 1, 0, 0, 0], True),  # more wins than obtained
    ([2, 0, 1, 2, 2, 0, 0, 0], True),
    ([1, 0, 0, 0, 2, 2, 0, 0], True),  # more wins when skipped than skips
    ([2, 2, 0, 0, 1, 0, 1, 0], True),  # more wins of picks than picks
])
def test_the_slot_identities(q, broken):
    stats = {"givenVersion": 1, "solo": {"picks": {"X": {"relics": {"RELIC.C": q}}}}}
    assert [bool(got) for _, got, _ in cp.slot_identities(stats)] == [broken]


def test_granted_wins_are_not_judged_without_the_given_version(tmp_path):
    stats = totals()
    del stats["givenVersion"]
    found = cp.check(folder(tmp_path, stats=stats), GAME, {"site_totals"})[2]
    assert not cp.failures(found) and [f["field"] for f in found] == ["slot 7"]


def test_relics_cost_25_more_before_v0_100():
    offered = rows((1, "RELIC.U", "skipped"))  # list 250, lowest 212
    low, high = leave(shop(211), "RELIC.U"), leave(shop(212), "RELIC.U")
    assert judged(cp.rule_relics_afford, low, offered, build_id="v0.99.1")[1]
    assert not judged(cp.rule_relics_afford, high, offered, build_id="v0.99.1")[1]
    assert not judged(cp.rule_relics_afford, low, offered, build_id="v0.100.0")[1]


@pytest.mark.parametrize("gained, void, fails", [
    (200, "price_unknown", False),  # the gold left came from what was gained in the shop
    (200, "gold", False),
    (0, "price_unknown", True),
])
def test_gold_gained_in_the_shop_does_not_prove_a_shelf_relic_affordable(gained, void, fails):
    floors = [floor("monster", 300 - gained), floor("shop", 300, gold_gained=gained)]
    offered = {"RELIC.U": [{"floor": 1, "picked": False, "void": void}]}
    bad = judged(cp.rule_relics_afford, leave(floors, "RELIC.U"), offered)[1]
    assert bool(bad) is fails


def test_a_courier_sale_is_judged_on_the_gold_left():
    floors = shop(300, ["RELIC.C"], after=300, spent=100, before=["RELIC.THE_COURIER"], gold_gained=100,
                  bought_relics=["RELIC.C"])
    found = judged(cp.rule_relics_afford, leave(floors, "RELIC.U"),
                   rows((1, "RELIC.C", "picked"), (1, "RELIC.U", "gold")))[1]
    assert any("highest price covered" in str(b) for b in found)


def test_an_older_build_prices_a_relic_by_its_older_rarity(monkeypatch):
    monkeypatch.setattr(cp, "_rarity_before", ((0, 101, 0), {"RELIC.U": "Common"}))
    run = cp.Run({}, {"build_id": "v0.99.1"}, 0, None, RELIC_GAME, parser=34)
    assert cp._price(run, "RELIC.U", 1.0, []) == 200  # Common, with the surcharge
    run = cp.Run({}, {"build_id": "v0.100.0"}, 0, None, RELIC_GAME, parser=34)
    assert cp._price(run, "RELIC.U", 1.0, []) == 175  # still Common, surcharge gone
    run = cp.Run({}, {"build_id": "v0.101.0"}, 0, None, RELIC_GAME, parser=34)
    assert cp._price(run, "RELIC.U", 1.0, []) == 225


# -- The price replay ----------------------------------------------------------

def replay(build="v0.114.0", seed=None, players=1, held=(), bought=("RELIC.C",), spent=None, left=(), **stats):
    """The tallies of one made-up shop whose bought relics cost what its stream asks."""
    seed = seed or rolled_seed()
    stats = {"bought_relics": list(bought), **stats}
    shelf = ["RELIC.C", "RELIC.U", "RELIC.S", *left]
    choices = [{"choice": c, "was_picked": c in bought} for c in sorted(shelf, key=lambda c: c not in bought)]
    version = cp.shop_prices_seed.version_of(build)
    if spent is None:
        era = cp.shop_prices_seed.era_of(version)
        stream = cp.shop_prices_seed.shop_stream(era, seed, 0, 0)
        rolls = [next(stream) for _ in range(era[3])]
        bases = cp.shop_prices_seed.OLD_BASES if version < (0, 100, 0) else cp.shop_prices_seed.BASES
        spent = cp.shop_prices_seed.price(bases["Common"], rolls[era[4]])
    floors = [floor("monster", 999, held), {**floor("shop", 0, gold_spent=spent, **stats)}]
    floors[1]["player_stats"][0]["relic_choices"] = choices
    doc = {"build_id": build, "seed": seed, "players": [{}] * players, "map_point_history": [floors]}
    run = cp.Run({}, doc, 0, None, RELIC_GAME, parser=34)
    cp.rule_shop_replay(run)
    return {(key[2], key[3]): n for key, n in run.tally.items() if len(key) == 4}


def test_a_replayed_shop_is_counted():
    assert replay()[("paid", True)] == 1
    assert replay(spent=1)[("paid", False)] == 1


@pytest.mark.parametrize("case", [
    {"seed": "oldABC"},
    {"players": 2, "build": "v0.107.0"},
    {"bought": ("RELIC.C", cp.shop_prices_seed.MEMBERSHIP)},
    {"held": [cp.shop_prices_seed.COURIER, cp.shop_prices_seed.BING_BONG], "cards_gained": [{"id": "CARD.X"}]},
])
def test_what_the_match_rates_leave_out(case):
    assert replay(**case) == {}


def test_a_seed_starting_with_a_capital_old_is_counted():
    assert replay(seed="OLDABC")


def test_a_courier_visit_with_two_relics_bought_is_counted():
    counts = replay(held=[cp.shop_prices_seed.COURIER], bought=("RELIC.C", "RELIC.U"), spent=1,
                    left=("RELIC.R", "RELIC.R"))
    assert counts[("paid", False)] == 1


@pytest.mark.parametrize("matched, seen, fails", [(17, 20, True), (18, 20, False), (0, 19, False)])
def test_a_build_below_the_share_fails_once_there_are_samples(matched, seen, fails):
    tally = cp.Counter({(cp.REPLAY, "v0.114.0", "paid", True): matched,
                        (cp.REPLAY, "v0.114.0", "paid", False): seen - matched})
    assert bool(cp.replay_findings(tally)) is fails
    assert ("too few" in cp._replay_lines(tally)[0]) is (seen < 20)


def rolls_of(seed, build="v0.114.0"):
    version = cp.shop_prices_seed.version_of(build)
    era = cp.shop_prices_seed.era_of(version)
    stream = cp.shop_prices_seed.shop_stream(era, seed, 0, 0)
    return era, [next(stream) for _ in range(400)]


def rolled_seed():
    """A seed whose first two slots roll Common then Uncommon."""
    for i in range(200):
        _, u = rolls_of(f"S{i}")
        if [cp.shop_prices_seed.rarity_roll(x) for x in u[:2]] == ["Common", "Uncommon"]:
            return f"S{i}"
    raise AssertionError("no seed")


def shelf_prices(seed):
    era, u = rolls_of(seed)
    bases = cp.shop_prices_seed.BASES
    return [cp.shop_prices_seed.price(bases[r], u[era[4] + i])
            for i, r in enumerate(("Common", "Uncommon", "Shop"))]


def verdict(gold, states, seed=None):
    """Failures of shop_verdict on an untouched shelf published as `states`."""
    seed = seed or rolled_seed()
    shelf = ["RELIC.C", "RELIC.U", "RELIC.S"]
    floors = [floor("monster", gold), floor("shop", gold, gold_spent=0)]
    floors[1]["player_stats"][0]["relic_choices"] = [{"choice": c, "was_picked": False} for c in shelf]
    offered = rows(*[(1, relic, what) for relic, what in zip(shelf, states)])
    return judged(cp.rule_shop_verdict, floors, offered, seed=seed)


def right(gold, seed):
    return ["skipped" if gold >= p else "gold" for p in shelf_prices(seed)]


def test_a_shelf_relic_is_judged_at_its_replayed_price():
    seed = rolled_seed()
    for row, cost in enumerate(shelf_prices(seed)):
        for gold in (cost - 1, cost):
            states = right(gold, seed)
            assert verdict(gold, states)[:2] == (1, [])
            states[row] = "skipped" if states[row] == "gold" else "gold"  # one gold short, published as skipped
            assert len(verdict(gold, states)[1]) == 1


def test_a_verdict_read_from_the_wrong_row_fails():
    seed = rolled_seed()
    costs = shelf_prices(seed)
    gold = sorted(costs)[1]
    states = right(gold, seed)
    swapped = states[1:] + states[:1]
    assert swapped != states and verdict(gold, swapped)[1]


def test_a_purchase_only_uses_a_slot_of_its_rolled_rarity():
    seed = rolled_seed()
    era, u = rolls_of(seed)
    wrong = cp.shop_prices_seed.price(cp.shop_prices_seed.BASES["Common"], u[era[4] + 1])  # the Uncommon slot
    assert wrong != shelf_prices(seed)[0]
    assert replay(seed=seed, spent=wrong)[("paid", False)] == 1


def test_one_restock_position_explains_one_purchase():
    places = {("slot", 0): {"Common": 10}, ("start", 50): {"Common": 30}}
    assert cp._adds_up(places, ["Common", "Common"], 40)
    assert not cp._adds_up(places, ["Common", "Common"], 60)


def test_ten_courier_purchases_are_searched_quickly():
    places = {("start", i): {"Common": 100 + i % 7, "Uncommon": 150 + i % 11} for i in range(300)}
    wanted = ["Common"] * 5 + ["Uncommon"] * 5
    began = time.perf_counter()
    assert cp._adds_up(places, wanted, 1265) and not cp._adds_up(places, wanted, 3000)
    counts = replay(held=[cp.shop_prices_seed.COURIER], bought=["RELIC.C"] * 10, spent=1,
                    left=("RELIC.C",) * 9 + ("RELIC.R",))
    assert counts[("paid", False)] == 1 and time.perf_counter() - began < 5


def test_a_missing_player_id_before_v0_107_1_is_not_replayed():
    assert replay(build="v0.105.0", spent=1) == {}


# -- Shop cards -----------------------------------------------------------------

# one card per slot, then a second attack for Dolly and reward screens, and a card no shop sells
SHELF = ["CARD.A1", "CARD.A2", "CARD.S1", "CARD.S2", "CARD.P", "CARD.CU", "CARD.CR"]
CARD_GAME = cp.Game(
    card_types={**dict(zip(SHELF, ["Attack", "Attack", "Skill", "Skill", "Power", "Skill", "Attack"])),
                "CARD.A3": "Attack", "CARD.BASIC": "Attack"},
    known=frozenset(SHELF) | {"CARD.A3", "CARD.BASIC"},
    card_info={**{c: ("Common", "TESTER") for c in SHELF[:5]}, "CARD.A3": ("Common", "TESTER"),
               "CARD.CU": ("Uncommon", "colorless"), "CARD.CR": ("Rare", "colorless"),
               "CARD.BASIC": ("Basic", "TESTER")})
HOARDER = [{"id": "MODIFIER.HOARDER"}]


def card_rolls(build="v0.114.0", seed="SEED1"):
    era, u = rolls_of(seed, build)
    return u[:era[3]], cp.shop_prices_seed.version_of(build)


def prices(cards=SHELF, discount=1.0, build="v0.114.0"):
    """The price of each card in the slot of its place in `cards`."""
    rolls, version = card_rolls(build)
    return [cp.card_price(rolls, version, slot, cp._list_price(cp.card_facts(CARD_GAME, c, version)), discount)
            for slot, c in enumerate(cards)]


def median_gold(discount=1.0):
    """Gold that covers some cards of the shelf and not others."""
    left = sorted(p for i, p in enumerate(prices(discount=discount)) if i != 4)
    return max(left[2], prices(discount=discount)[4])


def visit(bought=("CARD.P",), gained=None, screens=(), shelf=SHELF, gold=None, spent=None, held=(), got=(),
          after=None, **stats):
    """A monster floor holding `held` with `gold`, then a shop where `bought` were paid for."""
    gold = median_gold() if gold is None else gold
    spent = sum(prices()[SHELF.index(c)] for c in bought) if spent is None else spent
    choices = [{"card": {"id": c}, "was_picked": p} for c, p in screens]
    choices += [{"card": {"id": c}, "was_picked": False} for c in shelf if c not in bought]
    floors = [floor("monster", gold, held),
              floor("shop", gold - spent if after is None else after, got, gold_spent=spent, card_choices=choices,
                    cards_gained=[{"id": c} for c in (bought if gained is None else gained)], **stats)]
    return floors


def record(floors, void=(), bought=("CARD.P",), rewards=(), granted=(), reward_rows=0, unknown=()):
    """The page's record of the shop of `floors`: the first reward_rows unpicked rows are reward screens,
    the cards in `void` are void "gold", those in `unknown` void "price_unknown"."""
    choices = floors[-1]["player_stats"][0]["card_choices"]
    unpicked = [c["card"]["id"] for c in choices if not c["was_picked"]]
    offered = {}
    add = lambda card, **row: offered.setdefault(card, []).append({"floor": 1, "type": "shop", **row})
    for card in bought:
        add(card, picked=True)
    for card in rewards:
        add(card, picked=True, reward=True)
    for i, card in enumerate(unpicked):
        row = {"picked": False}
        if i < reward_rows:
            row["reward"] = True
        elif card in void:
            row["void"] = "gold"
        elif card in unknown:
            row["void"] = "price_unknown"
        add(card, **row)
    timeline = [{}, {"cardsBought": list(bought), "cardsRewarded": [*rewards, *granted], "cardsSkipped": unpicked}]
    return {"cardsOffered": offered, "timeline": timeline,
            "eventCardsGained": {c: [{"floor": 1, "picked": True}] * granted.count(c) for c in set(granted)}}


def dear(gold, cards=SHELF, discount=1.0):
    """The cards of the shelf, but the bought power, that gold does not cover."""
    return [c for i, (c, p) in enumerate(zip(cards, prices(cards, discount))) if i != 4 and p > gold]


def card_run(floors, pub, parser=35, seed="SEED1", build="v0.114.0", **doc):
    doc = {"build_id": build, "seed": seed, "players": [{}], "map_point_history": [floors], **doc}
    return cp.Run(pub, doc, 0, None, CARD_GAME, parser=parser)


def card_judged(floors, pub, **kwargs):
    """(rows failures, verdict failures, unjudged reasons) of one made-up shop."""
    rows_ = cp.rule_card_rows(card_run(floors, pub, **kwargs))
    verdicts = cp.rule_card_verdict(card_run(floors, pub, **kwargs))
    return rows_[1], verdicts[1], rows_[2] + verdicts[2]


def right_visit():
    floors = visit()
    return floors, record(floors, void=dear(median_gold()))


def test_a_right_card_record_passes():
    floors, pub = right_visit()
    assert 0 < len(dear(median_gold())) < 6
    assert card_judged(floors, pub) == ([], [], [])


def change_rows(pub, change):
    out = copy.deepcopy(pub)
    for card_rows_ in out["cardsOffered"].values():
        for row in card_rows_:
            if not row["picked"]:
                change(row)
    return out


@pytest.mark.parametrize("change", [
    lambda row: row.pop("void", None),                 # nothing void
    lambda row: row.update(void="gold"),               # everything void
    lambda row: row.update(void="price_unknown"),      # everything unknown
])
def test_a_parser_that_voids_wrongly_fails_the_verdict(change):
    floors, pub = right_visit()
    rows_bad, verdict_bad, _ = card_judged(floors, change_rows(pub, change))
    assert verdict_bad and not rows_bad


def test_one_wrong_certain_verdict_fails():
    floors, pub = right_visit()
    for card in SHELF:
        if card == "CARD.P":
            continue
        out = copy.deepcopy(pub)
        row = out["cardsOffered"][card][0]
        if "void" in row:
            del row["void"]
        else:
            row["void"] = "gold"
        assert len(card_judged(floors, out)[1]) == 1


def test_a_missing_or_extra_shelf_row_fails():
    floors, pub = right_visit()
    for change in (lambda o: o.pop("CARD.CR"), lambda o: o["CARD.CR"].append(dict(o["CARD.CR"][0])),
                   lambda o: o.update({"CARD.A3": [{"floor": 1, "type": "shop", "picked": False}]})):
        out = copy.deepcopy(pub)
        change(out["cardsOffered"])
        assert card_judged(floors, out)[0]


@pytest.mark.parametrize("key", ["cardsBought", "cardsRewarded", "cardsSkipped"])
def test_a_wrong_timeline_list_fails(key):
    floors, pub = right_visit()
    pub["timeline"][1][key] = [*pub["timeline"][1][key], "CARD.A3"]
    assert card_judged(floors, pub)[0]


def test_a_shop_row_on_a_floor_with_no_shop_fails():
    floors, pub = right_visit()
    pub["cardsOffered"]["CARD.A3"] = [{"floor": 0, "type": "shop", "picked": False}]
    assert card_judged(floors, pub)[0]


@pytest.mark.parametrize("held, modifiers, copies", [
    (["RELIC.BING_BONG"], [], 2), ([], HOARDER, 3), (["RELIC.BING_BONG"], HOARDER, 4)])
def test_a_copy_left_as_bought_fails(held, modifiers, copies):
    floors = visit(held=held, gained=["CARD.P"] * copies)
    right = record(floors, void=dear(median_gold()), granted=["CARD.P"] * (copies - 1))
    assert card_judged(floors, right, modifiers=modifiers)[:2] == ([], [])
    wrong = record(floors, void=dear(median_gold()), bought=["CARD.P"] * copies)
    assert card_judged(floors, wrong, modifiers=modifiers)[0]


def test_dollys_copy_is_not_a_purchase():
    floors = visit(gained=["CARD.P", "CARD.BASIC"], got=["RELIC.DOLLYS_MIRROR"])
    right = record(floors, void=dear(median_gold()), granted=["CARD.BASIC"])
    assert card_judged(floors, right)[:2] == ([], [])
    wrong = record(floors, void=dear(median_gold()), bought=["CARD.P", "CARD.BASIC"])
    assert card_judged(floors, wrong)[0]


def test_dollys_copy_in_doubt_counts_no_purchase_that_a_reading_lacks():
    shelf = [c for c in SHELF if c != "CARD.A2"]  # either attack gained can be the second slot's purchase
    floors = visit(bought=(), shelf=shelf, gained=["CARD.A2", "CARD.A3"], got=["RELIC.DOLLYS_MIRROR"], spent=50)
    both = ["CARD.A2", "CARD.A3"]
    right = record(floors, unknown=shelf, bought=(), granted=both)
    assert card_judged(floors, right) == ([], [], [])
    one = record(floors, unknown=shelf, bought=["CARD.A2"], granted=["CARD.A3"])
    assert card_judged(floors, one)[0] and card_judged(floors, record(floors, unknown=shelf, bought=both))[0]
    assert card_judged(floors, record(floors, unknown=shelf, bought=()))[0]  # a gain lost
    assert card_judged(floors, record(floors, void=shelf, bought=(), granted=both))[1]


def marked_visit(*marks):
    """A Dolly's Mirror visit gaining two attacks, either of which fits as the purchase, with these floors."""
    shelf = [c for c in SHELF if c != "CARD.A2"]
    floors = visit(bought=(), shelf=shelf, gained=["CARD.A2", "CARD.A3"], got=["RELIC.DOLLYS_MIRROR"],
                   spent=prices()[1])
    for card, mark in zip(floors[-1]["player_stats"][0]["cards_gained"], marks):
        card["floor_added_to_deck"] = mark
    void = [c for c, p in zip(SHELF, prices()) if c != "CARD.A2" and p > median_gold()]
    return floors, lambda bought, granted: record(floors, void=void, bought=bought, granted=granted)


def test_the_run_files_mark_says_which_card_dolly_copied():
    floors, pub = marked_visit(2, 1)  # the second card is the older one, so the copy
    assert card_judged(floors, pub(["CARD.A2"], ["CARD.A3"])) == ([], [], [])
    assert card_judged(floors, pub([], ["CARD.A2", "CARD.A3"]))[0]  # the purchase dropped
    assert card_judged(floors, pub(["CARD.A3"], ["CARD.A2"]))[0]  # the copy taken as bought


@pytest.mark.parametrize("marks", [(), (2, 2)])
def test_without_a_mark_that_names_one_card_dollys_copy_stays_in_doubt(marks):
    floors, pub = marked_visit(*marks)
    assert card_judged(floors, pub([], ["CARD.A2", "CARD.A3"]))[0] == []
    assert card_judged(floors, pub(["CARD.A2", "CARD.A3"], []))[0]


def test_a_card_bought_under_every_reading_of_dollys_copy_is_bought():
    shelf = [*SHELF[:6], "CARD.A3"]  # no slot pattern fits
    floors = visit(shelf=shelf, gained=["CARD.P", "CARD.P", "CARD.S1"], got=["RELIC.DOLLYS_MIRROR"])
    unknown = [c for c in shelf if c != "CARD.P"]
    right = record(floors, unknown=unknown, granted=["CARD.P", "CARD.S1"])
    assert card_judged(floors, right)[:2] == ([], [])
    assert card_judged(floors, record(floors, unknown=unknown, bought=(), granted=["CARD.P", "CARD.P", "CARD.S1"]))[0]


def test_a_courier_visit_takes_the_card_no_shop_sells_as_dollys_copy():
    floors = visit(bought=(), held=["RELIC.THE_COURIER"], got=["RELIC.DOLLYS_MIRROR"], gold=1000,
                   gained=["CARD.P", "CARD.BASIC"], spent=60, after=940)
    right = record(floors, bought=["CARD.P"], granted=["CARD.BASIC"])
    assert card_judged(floors, right) == ([], [], [])


@pytest.mark.parametrize("screens, gained", [
    ([("CARD.MOD", True)], ["CARD.MOD", "CARD.P"]),                        # picked on a reward screen
    ([("CARD.MOD", False), ("CARD.BASIC", True)], ["CARD.BASIC", "CARD.P"]),  # turned down on one
    ([], ["CARD.P", "CARD.MOD"])])                                         # only among the gains
def test_a_card_the_game_data_lacks_leaves_every_price_unknown(screens, gained):
    floors = visit(screens=screens, gained=gained, gold=500)
    picks = [c for c, picked in screens if picked]
    before = sum(not picked for _, picked in screens)
    rest = [c for c in gained if c != "CARD.P" and c not in picks]
    shelf = [c for c in SHELF if c != "CARD.P"]
    kwargs = {"rewards": picks, "reward_rows": before, "bought": ["CARD.P", *rest]}
    assert card_judged(floors, record(floors, unknown=shelf, **kwargs))[:2] == ([], [])
    assert len(card_judged(floors, record(floors, **kwargs))[1]) == len(shelf)


def test_reward_screens_need_no_shelf():
    floors = visit(bought=(), shelf=(), screens=[("CARD.A3", False), ("CARD.BASIC", True)],
                   gained=["CARD.BASIC"], spent=0)
    right = record(floors, bought=(), rewards=["CARD.BASIC"], reward_rows=1)
    assert card_judged(floors, right) == ([], [], [])
    voided = record(floors, bought=(), rewards=["CARD.BASIC"], unknown=["CARD.A3"])
    assert card_judged(floors, voided)[0] and card_judged(floors, voided)[1]


def test_rows_before_the_last_pick_are_reward_screens_when_no_shelf_fits():
    floors = visit(bought=(), shelf=["CARD.A1"], screens=[("CARD.A3", False), ("CARD.BASIC", True)],
                   gained=["CARD.BASIC"], spent=0)
    right = record(floors, bought=(), rewards=["CARD.BASIC"], reward_rows=1, unknown=["CARD.A1"])
    assert card_judged(floors, right)[:2] == ([], [])
    assert card_judged(floors, record(floors, bought=(), rewards=["CARD.BASIC"], unknown=["CARD.A1", "CARD.A3"]))[1]


@pytest.mark.parametrize("kwargs", [
    dict(held=["RELIC.LORDS_PARASOL"], spent=0, after=900),
    dict(after=1),  # gold that does not add up
    dict(held=["RELIC.MAW_BANK"]),  # Maw Bank's 12 never arrived
])
def test_a_card_left_where_nothing_is_proven_is_price_unknown(kwargs):
    floors = visit(bought=(), gold=900, **{"spent": 0, **kwargs})
    assert cp.rule_card_verdict(card_run(floors, record(floors, bought=(), unknown=SHELF)))[1] == []
    for void in ((), SHELF):  # the planted mistake: "skipped" or void "gold" published
        assert cp.rule_card_verdict(card_run(floors, record(floors, bought=(), void=void)))[1]


def test_lords_parasol_sells_nothing():
    floors = visit(bought=(), gained=SHELF, shelf=(), held=["RELIC.LORDS_PARASOL"], spent=0)
    assert card_judged(floors, record(floors, bought=(), granted=list(SHELF)))[:2] == ([], [])
    assert card_judged(floors, record(floors, bought=list(SHELF)))[0]


def test_reward_screens_come_before_the_shelf():
    screens = [("CARD.A3", False), ("CARD.BASIC", True)]
    floors = visit(screens=screens, gained=["CARD.BASIC", "CARD.P"])
    right = record(floors, void=dear(median_gold()), rewards=["CARD.BASIC"], reward_rows=1)
    assert card_judged(floors, right) == ([], [], [])
    unflagged = record(floors, void=dear(median_gold()), rewards=["CARD.BASIC"])
    assert card_judged(floors, unflagged)[0]
    as_bought = record(floors, void=dear(median_gold()), bought=["CARD.P", "CARD.BASIC"], reward_rows=1)
    assert card_judged(floors, as_bought)[0]
    voided = copy.deepcopy(right)
    voided["cardsOffered"]["CARD.A3"][0]["void"] = "gold"
    assert card_judged(floors, voided)[1]


def test_a_shelf_that_fits_no_slots_has_no_price():
    shelf = [*SHELF[:6], "CARD.A3"]  # three attacks and no rare colourless card
    floors = visit(shelf=shelf)
    unknown = [c for c in shelf if c != "CARD.P"]
    assert card_judged(floors, record(floors, unknown=unknown))[:2] == ([], [])
    assert card_judged(floors, record(floors))[1]
    assert card_judged(floors, record(floors, void=unknown))[1]


@pytest.mark.parametrize("seed", ["oldSEED", None])
def test_without_a_replay_only_the_bounds_judge(seed):
    low, high = cp.card_bounds(("Common", "Attack"))
    assert (low, high) == (24, 52) and cp.card_bounds(("Rare", "Colourless")) == (163, 181)
    floors = visit(gold=1000, spent=50)
    assert card_judged(floors, record(floors), seed=seed)[:2] == ([], [])
    assert len(card_judged(floors, record(floors, void=["CARD.A1"]), seed=seed)[1]) == 1
    floors = visit(gold=10, spent=0, bought=())
    everything = record(floors, void=SHELF, bought=())
    assert card_judged(floors, everything, seed=seed)[:2] == ([], [])
    assert card_judged(floors, record(floors, bought=()), seed=seed)[1]


def test_membership_halves_the_price():
    gold = median_gold(0.5)
    floors = visit(held=["RELIC.MEMBERSHIP_CARD"], gold=gold, spent=prices(discount=0.5)[4])
    right = record(floors, void=dear(gold, discount=0.5))
    assert dear(gold, discount=0.5) and card_judged(floors, right) == ([], [], [])


def test_a_courier_shelf_is_all_seven_slots_and_a_restock_is_judged_on_the_gold_left():
    held = ["RELIC.THE_COURIER"]
    shelf = list(SHELF)  # the power slot was restocked with another power
    floors = visit(bought=(), shelf=shelf, held=held, gold=1000, gained=["CARD.P"], spent=60, after=940)
    right = record(floors, bought=["CARD.P"])
    assert card_judged(floors, right) == ([], [], [])
    assert card_judged(floors, record(floors, void=["CARD.A1"]))[1]     # an original: its price is replayed
    assert card_judged(floors, record(floors, void=["CARD.P"]))[1]      # a restock the gold left covers
    poor = visit(bought=(), shelf=shelf, held=held, gold=100, gained=["CARD.P"], spent=60, after=40)
    for state in ({"void": ["CARD.P"]}, {"unknown": ["CARD.P"]}, {}):   # 40 left: nothing to disprove
        bad = card_judged(poor, record(poor, bought=["CARD.P"], **state))[1]
        assert not [b for b in bad if "CARD.P " in b[0]]


def test_an_older_parser_is_not_judged_and_blitz_is_left_alone():
    floors, pub = right_visit()
    for rule in (cp.rule_card_rows, cp.rule_card_verdict):
        with pytest.raises(cp.NotJudged):
            rule(card_run(floors, pub, parser=34))
        assert rule(card_run(floors, pub, game_mode="blitz"))[:2] == (0, [])


def card_tally(floors, **kwargs):
    run = card_run(floors, {}, **kwargs)
    cp.rule_card_replay(run)
    return {(key[2], key[3]): n for key, n in run.tally.items() if key[0] == cp.CARD_REPLAY}


def test_the_card_replay_counts_a_right_record_and_a_wrong_payment():
    floors = visit()
    assert card_tally(floors) == {("fit", True): 1, ("within", True): 1, ("paid", True): 1, ("single", True): 1}
    assert card_tally(visit(spent=1))[("paid", False)] == 1
    assert card_tally(visit(gold=1, spent=prices()[4], after=0))[("within", False)] == 1
    assert card_tally(visit(shelf=[*SHELF[:6], "CARD.A3"]))[("fit", False)] == 1
    assert ("paid", True) not in card_tally(visit(bought_potions=["POTION.X"]))


@pytest.mark.parametrize("matched, seen, fails", [(48, 50, True), (49, 50, False), (0, 49, False)])
def test_a_card_build_below_the_share_fails_once_there_are_samples(matched, seen, fails):
    tally = cp.Counter({(cp.CARD_REPLAY, "v0.114.0", "paid", True): matched,
                        (cp.CARD_REPLAY, "v0.114.0", "paid", False): seen - matched})
    assert bool(cp.card_replay_findings(tally)) is fails
    assert ("too few" in cp._card_lines({"card_replay"}, tally)[0]) is (seen < 50)


def test_card_prices_and_the_card_on_sale():
    rolls = [0.5] * 42                                  # a roll of 0.5 asks the list price
    new = [cp.card_price(rolls, (0, 113, 0), slot, 50) for slot in range(7)]
    assert new == [50, 50, 25, 50, 50, 50, 50]          # int(0.5 * 5): the third slot is on sale
    rolls[41] = 1.0
    assert cp.card_price(rolls, (0, 113, 0), 2, 50) == 26   # its price is rolled again
    old = [0.0] + [0.5] * 27                            # the first slot is on sale, later draws move up one
    old[5] = 0.0
    assert [cp.card_price(old, (0, 111, 0), slot, 100) for slot in range(3)] == [50, 95, 100]
    assert cp.card_price([0.5] * 42, (0, 113, 0), 0, 75, 0.4) == 30
    assert cp._list_price(("Rare", "Colourless")) == 172


def test_older_cards_have_their_older_facts():
    game = cp.Game.load()
    assert cp.card_facts(game, "CARD.ARCHERY", (0, 113, 1))[0] == "Uncommon"
    assert cp.card_facts(game, "CARD.ARCHERY", (0, 114, 0))[0] == "Rare"
    assert cp.card_facts(game, "CARD.OUTBREAK", (0, 109, 0)) == ("Uncommon", "Power")
    assert cp.card_facts(game, "CARD.OUTBREAK", (0, 110, 0))[1] == "Skill"
    assert cp.card_facts(game, "CARD.GRAPPLE", None) == ("Uncommon", "Attack")
    assert cp.card_facts(game, "CARD.NOT_IN_THE_GAME", None) is None


def card_shop_file(tmp_path, **changes):
    cards = {c: [r, "Colourless" if p == "colorless" else CARD_GAME.card_types[c]]
             for c, (r, p) in CARD_GAME.card_info.items() if r != "Basic"}
    cards.update({c: list(v) for c, v in cp.RETIRED_CARDS.items()})
    doc = {"bases": dict(cp.CARD_BASES), "colourless": 1.15, "cards": cards, "earlier": {}, **changes}
    path = tmp_path / "card_shop.json"
    path.write_text(json.dumps(doc), encoding="utf-8")
    return path, cards


def test_card_shop_json_is_compared_with_the_card_facts(tmp_path):
    path, cards = card_shop_file(tmp_path)
    assert cp.card_table_findings(CARD_GAME, path) == (len(cards), len(cards), [])
    path, _ = card_shop_file(tmp_path, cards={**cards, "CARD.A1": ["Rare", "Attack"]})
    assert [f["field"] for f in cp.card_table_findings(CARD_GAME, path)[2]] == ["CARD.A1 at v999.0.0"]
    path, _ = card_shop_file(tmp_path, cards={c: v for c, v in cards.items() if c != "CARD.A1"})
    assert [f["field"] for f in cp.card_table_findings(CARD_GAME, path)[2]] == ["CARD.A1"]
    path, _ = card_shop_file(tmp_path, earlier={"CARD.A1": [{"before": "v0.100.0", "rarity": "Rare"}]})
    assert cp.card_table_findings(CARD_GAME, path)[2]
    assert cp.card_table_findings(CARD_GAME, tmp_path / "none.json") == (0, 0, [])


def test_the_card_rules_run_over_a_data_folder(tmp_path, monkeypatch):
    floors, pub = right_visit()
    pad = node("monster", 60)
    raw = {**run_file(), "build_id": "v0.114.0", "seed": "SEED1",
           "map_point_history": [[floors[0], floors[1], pad]]}
    data = folder(tmp_path, pub={**page(), **pub, "build": "v0.114.0", "seed": "SEED1"}, raw=raw)
    write(data / "users" / f"{SLUG}.json.gz", {"parser": 35})
    monkeypatch.setattr(cp, "CARD_SHOP", card_shop_file(tmp_path)[0])
    game = cp.Game(CARD_GAME.card_types, CARD_GAME.known | GAME.known, card_info=CARD_GAME.card_info)
    checked, passed, found = cp.check(data, game, ["card_replay", "card_rows", "card_verdict", "card_table"])
    assert found == []
    assert [passed[r] for r in ("card_replay", "card_rows", "card_verdict")] == [1, 1, 1] and passed["card_table"]


def test_a_reward_pick_in_a_shop_is_not_bought():
    total = cp.Counter()
    offered = {"CARD.X": [{"floor": 1, "type": "shop", "picked": True, "reward": True}]}
    cp.add_to_totals(total, {"floor": 9, "won": True, "char": "TESTER", "asc": 0, "cardsOffered": offered})
    assert cp.unpack(total["solo.picks", "TESTER", "cards", "CARD.X"]) == [1, 1, 0, 0, 1, 0, 0, 0, 0, 0]


# -- floor_cards --------------------------------------------------------------

def floor_cards(listed, held, lost=(), char="TESTER", doc=(), pub=(), name=None, stats=()):
    """(bad, the written exception of each) for one run. listed: {floor: run file stats}; held: the
    published [(card, floor)] of the final deck."""
    floors = max([*listed, *(f for _, f in held), 1])
    raw = {"players": [{"id": ACCOUNT, "character": f"CHARACTER.{char}"}], "build_id": "v1",
           "map_point_history": [[{"rooms": [{"model_id": dict(stats).get(f, "ENCOUNTER.X")}],
                                   "player_stats": [listed.get(f, {})]} for f in range(1, floors + 1)]],
           **dict(doc)}
    published = {"ts": TS, "finalDeck": [{"id": c} for c, _ in held], "deckAdded": [f for _, f in held],
                 "cardsLost": [list(x) for x in lost], **dict(pub)}
    run = cp.Run(published, raw, 0, None, None, (), name)
    rule = cp.BY_NAME["floor_cards"]
    n, bad = rule.fn(run)
    assert n == 1
    return bad, [next((why for why, test in rule.exceptions if test(run, *x)), None) for x in bad]


def gained(*cards, **stats):
    return {"cards_gained": [{"id": c} for c in cards], **stats}


def test_floor_cards_match_gains_transforms_and_lost_cards():
    listed = {2: gained("CARD.A"), 3: {"cards_transformed": [{"original_card": {"id": "CARD.A"},
                                                             "final_card": {"id": "CARD.B"}}]}}
    assert floor_cards(listed, [("CARD.B", 3)], [("CARD.A", 2, 3)]) == ([], [])


@pytest.mark.parametrize("listed, held, bad", [
    ({2: gained("CARD.A")}, [], [("floor 2", [], ["CARD.A"])]),
    ({}, [("CARD.A", 2)], [("floor 2", ["CARD.A"], [])]),
    ({2: gained("CARD.A")}, [("CARD.A", 2), ("CARD.A", 2)], [("floor 2", ["CARD.A"], [])]),
])
def test_floor_cards_fails_a_missing_or_extra_card(listed, held, bad):
    assert floor_cards(listed, held) == (bad, [None] * len(bad))


def test_floor_cards_fails_a_deck_with_no_floor_for_every_card():
    assert floor_cards({}, [("CARD.A", 1)], pub={"deckAdded": []})[0] == [("deckAdded", 0, 1)]


def test_floor_cards_allows_no_more_than_the_starting_deck():
    start = [(c, 1) for c, n in cp.STARTING_CARDS["IRONCLAD"].items() for _ in range(n)]
    assert floor_cards({}, start, char="IRONCLAD") == ([], [])
    assert floor_cards({}, start + [("CARD.BASH", 1)], char="IRONCLAD")[0] == [("floor 1", ["CARD.BASH"], [])]
    assert floor_cards({}, [("CARD.BASH", 2)], char="IRONCLAD")[0] == [("floor 2", ["CARD.BASH"], [])]


def refused(card):
    return {"card_choices": [{"card": {"id": card}, "was_picked": False}]}


COOP = {"build_id": "v0.105.0", "players": [{"id": ACCOUNT, "character": "CHARACTER.TESTER"}, {"id": "2"}]}
EXCEPTED = [
    (dict(listed={}, held=[("CARD.DOUBT", 2)], doc={"build_id": "v0.98.3"}, stats={2: "EVENT.CRYSTAL_SPHERE"}),
     [dict(doc={"build_id": "v0.99.0"}), dict(stats={}), dict(held=[("CARD.A", 2)])]),
    (dict(listed={2: refused("CARD.A")}, held=[("CARD.A", 2)], doc=COOP),
     [dict(doc={**COOP, "build_id": "v0.106.0"}), dict(doc={"build_id": "v0.105.0"}), dict(listed={}),
      dict(held=[("CARD.A", 2), ("CARD.A", 2)])]),
    (dict(listed={}, held=[("CARD.LANTERN_KEY", 2)], doc=COOP, stats={2: "EVENT.THE_LANTERN_KEY"}),
     [dict(stats={})]),
    (dict(listed={}, held=[("CARD.A", 1)], doc={"modifiers": [{"id": "MODIFIER.SHOOTING_STAR_MODIFIER"}]}),
     [dict(doc={"modifiers": [{"id": "MODIFIER.HOARDER"}]}), dict(held=[("CARD.A", 2)])]),
    (dict(listed={2: gained("CARD.A"), 3: gained("CARD.A", "CARD.A", cards_removed=[{"id": "CARD.A"}])},
          held=[("CARD.A", 3)], lost=[("CARD.A", 2, 3)], doc={"players": COOP["players"]},
          stats={3: "ENCOUNTER.THIEVING_HOPPER_WEAK"}),
     [dict(held=[]), dict(stats={}), dict(doc={}),
      dict(listed={2: gained("CARD.A"), 3: gained("CARD.A", "CARD.A")})]),
]


@pytest.mark.parametrize("case, near_misses", EXCEPTED)
def test_floor_cards_known_differences_are_narrow(case, near_misses):
    reasons = floor_cards(**case)[1]
    assert reasons and all(reasons)
    for change in near_misses:
        assert None in floor_cards(**{**case, **change})[1], change


def test_floor_cards_swapped_curse_is_one_run_and_floor():
    args = dict(listed={31: gained("CARD.SHAME")}, held=[("CARD.DEBT", 31)], pub={"ts": 1776078145})
    assert floor_cards(**args, name="player-6")[1] != [None]
    assert floor_cards(**args, name="someone-else")[1] == [None]


# -- Shop offers, cards since their last change, acts --------------------------
# Two runs: a won one on a build with ZAP's last change and a lost older one. Act 1 has a shop, then its boss.
# Slots: picked, pickedWins, bought, boughtWins, offers, skipWins, granted, grantedWins, shopOffers, shopSkipWins.

def shop_run(ts, build, won, offered):
    return {"ts": ts, "won": won, "asc": 3, "char": "TESTER", "build": build, "floor": 3, "mode": "standard",
            "timeline": [{"act": 1, "type": "ancient"}, {"act": 1, "type": "shop"}, {"act": 1, "type": "boss"},
                         {"act": 3, "type": "boss"}],
            "cardsOffered": offered}


def shop_row(floor=1, picked=False, **flags):
    return {"floor": floor, "type": "shop", "picked": picked, **flags}


def shop_pages():
    won = shop_run(TS, "v0.2.0", True, {
        "CARD.ZAP": [shop_row(picked=True), shop_row(void="price_unknown")],
        "CARD.BONK": [shop_row(), {"floor": 2, "type": "boss", "picked": False},
                      {"floor": 3, "type": "boss", "picked": False}]})
    lost = shop_run(TS + 1, "v0.1.0", False, {"CARD.ZAP": [shop_row()]})
    return [won, lost]


def shop_stats():
    zap, bonk = [1, 1, 1, 1, 2, 0, 0, 0, 2, 0], [0, 0, 0, 0, 3, 3, 0, 0, 1, 1]
    zap_since = [1, 1, 1, 1, 1, 0, 0, 0, 1, 0]
    picks = {"TESTER": {"cards": {"CARD.ZAP": zap, "CARD.BONK": bonk}, "cardsSince": {"CARD.ZAP": zap_since}}}
    act1 = {"TESTER": {"cards": {"CARD.ZAP": zap, "CARD.BONK": [0, 0, 0, 0, 1, 1, 0, 0, 1, 1]},
                       "cardsSince": {"CARD.ZAP": zap_since}}}
    act2 = {"TESTER": {"cards": {"CARD.BONK": [0, 0, 0, 0, 1, 1, 0, 0, 0, 0]}}}  # act 1's boss reward
    versions = {"v": 1, "givenVersion": 1, "shopVersion": 1}
    chars = {"TESTER": [2, 1]}
    stats = {**versions, "allRuns": 2, "sinceVersion": 2, "multi": {},
             "solo": {"runs": 2, "wins": 1, "minutes": 0, "chars": chars, "picks": picks,
                      "ascPicks": {"3": {"chars": chars, "picks": picks}}}}
    acts = {**versions, "actPickVersion": 1, "multi": {}, "solo": {"actPicks": {
        act: {"picks": table, "asc": {"3": table}} for act, table in (("1", act1), ("2", act2))}}}
    return json.loads(json.dumps((stats, acts)))  # each table its own, so a planted mistake stays where put


@pytest.fixture
def shop_game(monkeypatch):
    monkeypatch.setattr(cp, "card_changes", lambda: {"CARD.ZAP": "v0.2.0"})
    monkeypatch.setattr(cp, "data_builds", lambda: (frozenset({"v0.1.0", "v0.2.0"}), (0, 1, 0), "v0.2.0"))
    cp.counts_since_change.cache_clear()  # it remembers what the builds above say
    yield
    cp.counts_since_change.cache_clear()


def shop_check(tmp_path, stats=None, acts=None, pages=None):
    right = shop_stats()
    write(tmp_path / "users" / SLUG / "2026-09.json.gz", {"runs": pages or shop_pages()})
    write(tmp_path / "users" / "_stats.json.gz", stats or right[0])
    write(tmp_path / "users" / "_stats_acts.json.gz", acts or right[1])
    checked, passed, found = cp.check(tmp_path, GAME, {"site_totals"})
    return {f["field"] for f in cp.failures(found)}, [f for f in found if f["unjudged"]]


def test_right_shop_totals_pass(tmp_path, shop_game):
    assert shop_check(tmp_path) == (set(), [])


def test_a_shop_row_relabelled_as_a_monster_reward_fails_the_totals(tmp_path, shop_game):
    pages = shop_pages()
    pages[0]["cardsOffered"]["CARD.BONK"][0]["type"] = "monster"
    bad, _ = shop_check(tmp_path, pages=pages)
    assert "solo.picks.TESTER.cards.CARD.BONK.shopOffers" in bad


def test_a_shop_offer_dropped_from_the_totals_fails(tmp_path, shop_game):
    stats, _ = shop_stats()
    stats["solo"]["picks"]["TESTER"]["cards"]["CARD.BONK"][8] -= 1
    stats["solo"]["picks"]["TESTER"]["cards"]["CARD.BONK"][9] -= 1
    bad, _ = shop_check(tmp_path, stats=stats)
    assert bad == {f"solo.picks.TESTER.cards.CARD.BONK.{s}" for s in ("shopOffers", "shopSkipWins")}


def test_a_buy_credited_to_another_card_fails(tmp_path, shop_game):
    stats, _ = shop_stats()
    cards = stats["solo"]["picks"]["TESTER"]["cards"]
    for slot in (0, 1, 2, 3):  # the totals across cards still balance
        cards["CARD.ZAP"][slot] -= 1
        cards["CARD.BONK"][slot] += 1
    bad, _ = shop_check(tmp_path, stats=stats)
    assert {"solo.picks.TESTER.cards.CARD.ZAP.bought", "solo.picks.TESTER.cards.CARD.BONK.bought"} <= bad


def test_a_shop_offer_in_the_wrong_act_fails(tmp_path, shop_game):
    _, acts = shop_stats()
    by_act = acts["solo"]["actPicks"]
    by_act["2"]["picks"]["TESTER"]["cards"]["CARD.ZAP"] = by_act["1"]["picks"]["TESTER"]["cards"].pop("CARD.ZAP")
    bad, _ = shop_check(tmp_path, acts=acts)
    assert {f"solo.actPicks.{a}.picks.TESTER.cards.CARD.ZAP.shopOffers" for a in (1, 2)} <= bad
    assert all(".actPicks." in field for field in bad)


def test_an_older_build_counted_since_the_change_fails(tmp_path, shop_game):
    stats, _ = shop_stats()
    since = stats["solo"]["picks"]["TESTER"]["cardsSince"]["CARD.ZAP"]
    since[4] += 1
    since[8] += 1
    bad, _ = shop_check(tmp_path, stats=stats)
    assert bad == {f"solo.picks.TESTER.cardsSince.CARD.ZAP.{s}" for s in ("offers", "shopOffers")}


def test_a_missing_per_act_file_fails(tmp_path, shop_game):
    shop_check(tmp_path)
    (tmp_path / "users" / "_stats_acts.json.gz").unlink()
    found = cp.check(tmp_path, GAME, {"site_totals"})[2]
    assert [f["field"] for f in cp.failures(found)] == ["_stats_acts.json.gz"] and len(found) == 1


def test_more_shop_offers_than_offers_breaks_an_identity(tmp_path, shop_game):
    stats, _ = shop_stats()
    stats["solo"]["picks"]["TESTER"]["cards"]["CARD.ZAP"][8] = 3
    bad, _ = shop_check(tmp_path, stats=stats)
    assert "solo.picks.TESTER.cards.CARD.ZAP identities" in bad


@pytest.mark.parametrize("lacking", [(0,), (1,), (0, 1)])
def test_a_file_without_its_shop_version_fails(tmp_path, shop_game, lacking):
    docs = shop_stats()
    for i in lacking:
        del docs[i]["shopVersion"]
    bad, unjudged = shop_check(tmp_path, *docs)
    assert bad == {("_stats", "_stats_acts")[i] + ".shopVersion" for i in lacking} and unjudged == []


def without_the_newest_build(stats, acts):
    """The totals of a site that does not have v0.2.0's game data yet: its run counts, but not since a change."""
    tables = [stats["solo"]["picks"], stats["solo"]["ascPicks"]["3"]["picks"]]
    for act in acts["solo"]["actPicks"].values():
        tables += [act["picks"], act["asc"]["3"]]
    for table in tables:
        table["TESTER"].pop("cardsSince", None)


@pytest.mark.parametrize("days, excused", [(6, True), (8, False)])
def test_the_newest_build_left_out_since_a_change_is_excused_only_while_new(tmp_path, shop_game, days, excused):
    stats, acts = shop_stats()
    without_the_newest_build(stats, acts)
    pages = shop_pages()
    pages[1]["ts"] = TS + days * 86400  # the newest published run, this long after the build's first
    bad, unjudged = shop_check(tmp_path, stats=stats, acts=acts, pages=pages)
    assert [f["unjudged"] for f in unjudged] == (
        ["game data for v0.2.0 is not deployed or not recounted yet"] if excused else [])
    assert ("solo.picks.TESTER.cardsSince.CARD.ZAP.offers" in bad) is not excused
    assert bad == set() or not excused


def test_the_newest_build_left_out_beside_a_wrong_figure_fails(tmp_path, shop_game):
    stats, acts = shop_stats()
    without_the_newest_build(stats, acts)
    stats["solo"]["picks"]["TESTER"]["cardsSince"] = {"CARD.ZAP": [0, 0, 0, 0, 5, 0, 0, 0, 0, 0]}
    bad, unjudged = shop_check(tmp_path, stats=stats, acts=acts)
    assert "solo.picks.TESTER.cardsSince.CARD.ZAP.offers" in bad and unjudged == []


@pytest.mark.parametrize("kind, row_type, reward, ok", [
    ("shop", "shop", False, True), ("shop", "shop", True, True), ("monster", "monster", False, True),
    ("shop", "monster", False, False), ("monster", "shop", False, False), ("monster", "monster", True, False),
])
def test_a_card_rows_type_is_the_run_files_room(tmp_path, kind, row_type, reward, ok):
    raw, pub = run_file(), page()
    raw["map_point_history"][0][1]["rooms"][0]["room_type"] = kind
    pub["cardsOffered"] = {"CARD.BONK": [{"floor": 1, "type": row_type, "picked": False, "reward": reward}]}
    checked, passed, found = cp.check(folder(tmp_path, pub, raw=raw), GAME, {"card_source"})
    assert (checked["card_source"], not cp.failures(found)) == (1, ok)


# -- A card left in a shop -----------------------------------------------------

LEFT_SHELF = {f"CARD.S{i}": (rarity, pool, kind) for i, (rarity, pool, kind) in enumerate(
    [("Rare", "x", "Attack")] * 2 + [("Rare", "x", "Skill")] * 2 + [("Rare", "x", "Power")]
    + [("Uncommon", "colorless", "Skill"), ("Rare", "colorless", "Skill")])}


@pytest.mark.parametrize("state, ok", [({"void": "gold"}, True), ({}, False)])
def test_a_card_out_of_reach_published_as_a_skip_fails(tmp_path, state, ok):
    """No gold on entering the shop: none of the seven cards could be bought, so none counts as skipped."""
    game = cp.Game(card_types={c: kind for c, (_, _, kind) in LEFT_SHELF.items()}, known=frozenset(LEFT_SHELF),
                   card_info={c: (rarity, pool) for c, (rarity, pool, _) in LEFT_SHELF.items()})
    shop = node("shop", 60, current_gold=0, gold_gained=0, card_choices=[
        {"card": {"id": c}, "was_picked": False} for c in LEFT_SHELF])
    shop["rooms"][0]["room_type"] = "shop"
    before = node("monster", 60, current_gold=0)
    doc = {**run_file(), "map_point_history": [[before, shop]]}
    rows = {c: [shop_row(1, **state)] for c in LEFT_SHELF}
    run = cp.Run({"cardsOffered": rows}, doc, 0, None, game, parser=cp.CARD_VOID_PARSER)
    checked, bad, unjudged = cp.rule_card_verdict(run)
    assert (checked, unjudged, len(bad)) == (1, [], 0 if ok else len(LEFT_SHELF))
def test_a_killed_worker_keeps_the_finished_players_and_does_not_pass(monkeypatch):
    class Pool:
        def __init__(self, *args, **kwargs):
            self.futures = []

        def submit(self, fn, job):
            future = Future()
            if self.futures:
                future.set_exception(BrokenProcessPool())
            else:
                future.set_result((Counter(deck=1), Counter(deck=1), [], Counter(), {}))
            self.futures.append(future)
            return future

        def shutdown(self, **kwargs):
            pass

    monkeypatch.setattr(cp, "ProcessPoolExecutor", Pool)
    jobs = [(None, None, slug, {"deck"}, None) for slug in ("a", "b", "c")]
    results, late = cp._player_results(jobs, GAME, 2, None)
    checked, passed = sum((r[0] for r in results), Counter()), sum((r[1] for r in results), Counter())
    assert not late and passed["deck"] == 1
    assert checked[cp.CRASHED, "deck", "a worker process died"] == 2
    text, failed = cp.report({"deck"}, checked, passed, [])
    assert failed and "could not run: deck: a worker process died: 2" in text


def test_too_many_unproven_card_verdicts_fail_the_full_check():
    for unsure, fails in ((170, False), (180, True)):
        checked = Counter({"card_verdict": max(cp.BY_NAME["card_verdict"].least, 1),
                           (cp.CARD_VERDICT, "unsure"): unsure, (cp.CARD_VERDICT, "replayed"): 10_000 - unsure})
        assert cp.unchecked({"card_verdict"}, checked, check_least=True) == (["card_verdict"] if fails else [])
        text, failed = cp.report({"card_verdict"}, checked, Counter(), [], check_least=True)
        assert failed == fails and ("too many rows unproven" in text) == fails


# shop_afford: a relic left on a shelf, Uncommon, asked between 191 and 259 (bounds; the made-up seed is
# not replayed here because a saved "old" seed has no stream)
def relic_run(floors, offered):
    doc = {"build_id": "v0.114.0", "seed": "old", "players": [{}], "map_point_history": [floors]}
    return cp.Run({"relicsOffered": offered}, doc, 0, None, RELIC_GAME, parser=35)


def afford(state, gold, got=(), before=(), spent=0, gained=0, after=None, lost=0, **stats):
    """The counts and failures of shop_afford for RELIC.U left in a shop entered with `gold`."""
    left = gold + gained - spent - lost if after is None else after
    floors = [floor("monster", gold, before),
              floor("shop", left, got, gold_spent=spent, gold_gained=gained, gold_lost=lost, **stats)]
    floors = leave(floors, "RELIC.U")
    run = relic_run(floors, rows((1, "RELIC.U", state)))
    bad = cp.rule_shop_afford(run)[1]
    result = next(k for k in ("proved", "failed", "unproved") if run.tally[cp.AFFORD, k])
    assert bool(bad) == (result != "proved")
    assert [why.startswith("unproved: ") for _, _, why in bad] == [result == "unproved"] * len(bad)
    return result


THROWN = {"potion_used": ["POTION.FOUL_POTION"]}


@pytest.mark.parametrize("state, visit_, want", [
    # right verdicts
    ("skipped", dict(gold=259), "proved"),
    ("gold", dict(gold=190), "proved"),
    # never affordable, published as a skip; affordable, published as out of reach
    ("skipped", dict(gold=190), "failed"),
    ("gold", dict(gold=259), "failed"),
    # the price range straddles the gold
    ("skipped", dict(gold=220), "unproved"),
    ("gold", dict(gold=220), "unproved"),
    # card removal and other spending: the gold before it counts
    ("skipped", dict(gold=300, spent=200), "proved"),
    ("gold", dict(gold=300, spent=200), "failed"),
    # a thrown Foul Potion, before or after the purchases: the orders disagree, so neither is settled
    ("skipped", dict(gold=180, spent=100, gained=100, **THROWN), "failed"),
    ("gold", dict(gold=180, spent=100, gained=100, **THROWN), "failed"),
    ("gold", dict(gold=100, gained=100, **THROWN), "unproved"),
    ("skipped", dict(gold=180, gained=100, **THROWN), "proved"),  # carried out with 280
    ("skipped", dict(gold=80, gained=100, **THROWN), "failed"),  # 180 at most
    # a gain nothing explains has no known time
    ("skipped", dict(gold=180, spent=100, gained=100), "unproved"),
    ("gold", dict(gold=180, spent=100, gained=100), "unproved"),
    # Maw Bank pays on entering, so it is there for every order
    ("skipped", dict(gold=250, gained=12, spent=200, before=["RELIC.MAW_BANK"]), "proved"),
    ("gold", dict(gold=250, gained=12, spent=200, before=["RELIC.MAW_BANK"]), "failed"),
    # Lucky Fysh pays while the card is being bought: nothing else can be bought with it then
    ("skipped", dict(gold=180, spent=100, gained=15, before=["RELIC.LUCKY_FYSH"],
                     cards_gained=[{"id": "CARD.P"}]), "failed"),
    ("skipped", dict(gold=170, spent=100, gained=15, before=["RELIC.LUCKY_FYSH"],
                     cards_gained=[{"id": "CARD.P"}]), "failed"),
    ("gold", dict(gold=80, spent=50, gained=15, before=["RELIC.LUCKY_FYSH"],
                  cards_gained=[{"id": "CARD.P"}]), "proved"),
    # Bowler Hat: a thrown potion pays 125
    ("gold", dict(gold=140, spent=100, gained=125, before=["RELIC.BOWLER_HAT"], **THROWN), "failed"),
    # Membership Card halves the price from the moment it is held, here bought in the visit
    ("gold", dict(gold=250, spent=100, got=["RELIC.MEMBERSHIP_CARD"]), "failed"),
    ("skipped", dict(gold=250, spent=100, got=["RELIC.MEMBERSHIP_CARD"]), "proved"),  # 150 left, price 129 at most
    ("skipped", dict(gold=100, spent=80, got=["RELIC.MEMBERSHIP_CARD"]), "failed"),
    ("skipped", dict(gold=100, before=["RELIC.MEMBERSHIP_CARD"]), "unproved"),
    ("gold", dict(gold=130, before=["RELIC.MEMBERSHIP_CARD"]), "failed"),
    # The Courier: after a relic was bought the one left may be a restock
    ("gold", dict(gold=300, spent=100, got=["RELIC.C"], before=["RELIC.THE_COURIER"]), "unproved"),
    ("skipped", dict(gold=300, spent=100, got=["RELIC.C"], before=["RELIC.THE_COURIER"]), "unproved"),
    ("gold", dict(gold=400, spent=100, got=["RELIC.C"], before=["RELIC.THE_COURIER"]), "failed"),
    # gold that does not add up proves nothing
    ("skipped", dict(gold=300, after=10), "unproved"),
])
def test_shop_afford_judges_every_order_that_balances(state, visit_, want):
    assert afford(state, **visit_) == want


def test_the_order_walk_buys_nothing_with_gold_held_during_a_purchase(monkeypatch):
    """Every row is left to the walk, on a shelf of cards only. The card asked about is 5 over the gold the
    shop was entered with."""
    monkeypatch.setattr(cp, "_judge_afford", lambda *a: ("unproved", "left to the walk"))
    monkeypatch.setattr(cp, "RELIC_AT", ())
    bought = SHELF[prices().index(min(prices()))]
    asked = max((c for c in SHELF if c != bought), key=lambda c: prices()[SHELF.index(c)])
    gold, paid = prices()[SHELF.index(asked)] - 5, min(prices())
    floors = visit(bought=(bought,), gold=gold, spent=paid, after=gold - paid + 15, held=["RELIC.LUCKY_FYSH"],
                   gold_gained=15)
    void = [c for c in SHELF if c != bought and prices()[SHELF.index(c)] > gold]
    run = card_run(floors, record(floors, bought=(bought,), void=void))
    assert cp.rule_shop_afford(run)[1] == []


def test_the_bound_leaves_out_what_a_card_purchase_paid_back():
    shop = {"s": {"gold_gained": 15, "cards_gained": [{"id": "CARD.P"}], "current_gold": 90}, "gold_before": 100,
            "entering": Counter({"RELIC.LUCKY_FYSH": 1}), "maw": False, "courier": False, "got": []}
    assert cp._arrival_gold(shop, (1, 1)) == (100, 100)


def test_one_purchase_with_copies_cancels_and_raises_by_its_one_price():
    """Hoarder: one card bought, three in the deck, 45 gold from Lucky Fysh against one price."""
    held = Counter({"RELIC.LUCKY_FYSH": 1})
    shop = {"s": {"gold_gained": 45, "cards_gained": [{"id": "CARD.P"}] * 3, "current_gold": 90, "gold_spent": 55},
            "gold_before": 100, "entering": held, "got": [], "maw": False, "courier": False, "n": 1}
    run = cp.Run({}, {"modifiers": HOARDER, "players": [{}], "map_point_history": [[]]}, 0, None, CARD_GAME)
    assert cp._copies(run, shop) == (3, 3)
    assert cp._arrival_gold(shop, (3, 3)) == (100, 100 + 45 - cp.CHEAPEST_CARD)
    gold = cp._visit_gold(run, shop)
    assert (gold["bump"], gold["most"]) == (45 - cp.CHEAPEST_CARD // 2, 100 + 45 - cp.CHEAPEST_CARD // 2)


def test_shop_afford_counts_price_unknown_and_judges_cards():
    unknown = {"RELIC.U": [{"floor": 1, "picked": False, "void": "price_unknown"}]}
    run = relic_run(leave([floor("monster", 500), floor("shop", 500, gold_spent=0)], "RELIC.U"), unknown)
    assert cp.rule_shop_afford(run)[:2] == (0, []) and run.tally[cp.AFFORD, "price_unknown"] == 1
    for gold, void, fails in ((0, (), True), (0, SHELF, False), (900, (), False), (900, SHELF, True)):
        floors = visit(bought=(), gold=gold, spent=0)
        found = cp.rule_shop_afford(card_run(floors, record(floors, bought=(), void=void), seed="old"))[1]
        assert bool(found) is fails, (gold, void, found)


@pytest.mark.parametrize("state, visit_, want", [
    # held Membership Card: at most 129, so 150 at entry covered it though 50 was carried out
    ("skipped", dict(gold=150, spent=100, before=["RELIC.MEMBERSHIP_CARD"]), "proved"),
    # Ectoplasm: Maw Bank pays nothing, so no gain is missing
    ("skipped", dict(gold=259, before=["RELIC.MAW_BANK", "RELIC.ECTOPLASM"]), "proved"),
])
def test_shop_afford_held_relics_change_prices_and_gains(state, visit_, want):
    assert afford(state, **visit_) == want


def test_shop_afford_judges_a_card_at_its_replayed_price():
    gold = median_gold()
    floors = visit(bought=(), gold=gold, spent=0)
    out_of_reach = [c for c, p in zip(SHELF, prices()) if p > gold]
    assert out_of_reach and len(out_of_reach) < len(SHELF)
    assert not cp.rule_shop_afford(card_run(floors, record(floors, bought=(), void=out_of_reach)))[1]
    for void in ((), SHELF):
        assert cp.rule_shop_afford(card_run(floors, record(floors, bought=(), void=void)))[1]


@pytest.mark.parametrize("held, fails", [((), True), (("RELIC.THE_COURIER",), False)])
def test_shop_afford_a_courier_card_of_a_bought_type_may_be_a_restock(held, fails):
    """Entered with enough for any Attack, left with less: out of reach is wrong unless it came later."""
    floors = visit(bought=("CARD.A1",), held=held, gold=200, spent=180)
    bad = cp.rule_shop_afford(card_run(floors, record(floors, bought=("CARD.A1",), void=("CARD.A2",)), seed="old"))[1]
    why = next(why for at, _, why in bad if "CARD.A2" in at)  # a restock is never proved, so it fails as that
    assert why.startswith("unproved: may be a restock") is not fails


def test_shop_afford_one_gold_short_of_the_replayed_price_is_no_skip():
    """The price bounds allow a sale, so only the replayed price disproves this skip."""
    floors = visit(bought=(), gold=prices()[0] - 1, spent=0)
    bad = cp.rule_shop_afford(card_run(floors, record(floors, bought=())))[1]
    assert any("CARD.A1" in at for at, _, _ in bad)


# The page's shop rewards: what was picked up there and not bought (Cauldron's potions, a relic's gift).
def cauldron_items(row, players=1):
    got = {"potion_choices": [{"choice": f"POTION.T{i}", "was_picked": True} for i in range(3)],
           "relic_choices": [{"choice": "RELIC.U", "was_picked": True}, {"choice": "RELIC.C", "was_picked": True}],
           "bought_potions": ["POTION.T0"], "bought_relics": ["RELIC.U"]}
    doc = {"players": [{}] * players, "map_point_history": [[node("shop", 50, **got)]]}
    run = cp.Run({"timeline": [row]}, doc, 0, None, RELIC_GAME, parser=39)
    return [field for field, _, _ in number_run_file.rule_floor_items(run)[1]]


def test_a_multiplayer_list_makes_the_rest_rewards():
    right = {"potionsBought": ["POTION.T0"], "potionsRewarded": ["POTION.T1", "POTION.T2"],
             "relicsBought": ["RELIC.U"], "relicsRewarded": ["RELIC.C"]}
    for kind in ("potions", "relics"):
        assert not [f for f in cauldron_items(right, players=2) if f.endswith((f"{kind}Rewarded", f"{kind}Bought"))]
        planted = {**right, f"{kind}Rewarded": []}  # planted mistake: the given items shown as not rewarded
        assert [f for f in cauldron_items(planted, players=2) if f.endswith(f"{kind}Rewarded")]


@pytest.mark.parametrize("gold, taken, bought, rewarded", [
    (0, 3, 0, 3),     # no gold out: all given
    (200, 3, 0, 0),   # paid for something: which of the three is not told
    (200, 6, 1, 0),   # a sixth copy cannot be the Cauldron's
])
def test_a_multiplayer_cauldron_with_no_potion_list_counts_only_proven_potions(gold, taken, bought, rewarded):
    got = {"potion_choices": [{"choice": "POTION.T", "was_picked": True}] * taken, "gold_spent": gold,
           "relic_choices": [{"choice": "RELIC.CAULDRON", "was_picked": True}]}
    doc = {"players": [{}, {}], "map_point_history": [[node("shop", 50, **got)]]}
    failed = lambda row: [f for f, _, _ in number_run_file.rule_floor_items(
        cp.Run({"timeline": [row]}, doc, 0, None, RELIC_GAME, parser=39))[1] if "potions" in f]
    right = {"potionsBought": ["POTION.T"] * bought, "potionsRewarded": ["POTION.T"] * rewarded,
             "potionsUntold": ["POTION.T"] * (taken - bought - rewarded)}
    assert not failed(right)
    if right["potionsUntold"]:
        assert failed({**right, "potionsUntold": []})                  # planted mistake: untold potions dropped
    assert failed({**right, "potionsBought": ["POTION.T"] * taken})    # planted mistake: all shown as bought


@pytest.mark.parametrize("players", [1, 2])
def test_every_potion_picked_up_at_a_shop_is_published(players):
    got = {"potion_choices": [{"choice": "POTION.T", "was_picked": True}] * 3}
    doc = {"players": [{}] * players, "map_point_history": [[node("shop", 50, **got)]]}
    judge = lambda row: cp.rule_shop_potions(cp.Run({"timeline": [row]}, doc, 0, None, RELIC_GAME, parser=39))
    row = {"potionsBought": ["POTION.T"], "potionsRewarded": ["POTION.T"], "potionsUntold": ["POTION.T"]}
    assert judge(row) == (1, [])
    assert judge({**row, "potionsUntold": []})[1]      # planted mistake: a potion dropped


def test_cauldron_potions_and_given_relics_are_rewards_not_purchases():
    right = {"potionsBought": ["POTION.T0"], "potionsRewarded": ["POTION.T1", "POTION.T2"],
             "relicsBought": ["RELIC.U"], "relicsRewarded": ["RELIC.C"]}
    for kind in ("potions", "relics"):
        assert not [f for f in cauldron_items(right) if f.endswith(f"{kind}Rewarded")]
        planted = {**right, f"{kind}Rewarded": []}
        assert [f for f in cauldron_items(planted) if f.endswith(f"{kind}Rewarded")]


@pytest.mark.parametrize("kind", ["potion", "relic"])
@pytest.mark.parametrize("parser, excused", [(38, True), (39, False)])
def test_given_items_shown_as_bought_are_excused_only_on_old_records(kind, parser, excused):
    got = {f"{kind}_choices": [{"choice": "X", "was_picked": True}]}
    run = cp.Run({}, {"players": [{}], "map_point_history": [[node("shop", 50, **got)]]}, 0, None, RELIC_GAME,
                 parser=parser)
    proven = number_run_file.unpaid_shown_bought(kind)
    assert proven(run, f"timeline[0].{kind}sBought", ["X"], []) is excused


def test_shop_bought_judges_a_logged_multiplayer_visit(monkeypatch):
    monkeypatch.setattr(cp.Run, "logged_buys", lambda self, seat=None: {0: Counter({"POTION.X": 1})})
    assert bought_run({"potionsBought": ["POTION.X"]}, players=2) == (1, [])
    assert bought_run({"potionsBought": ["POTION.X", "POTION.X"]}, players=2)[1]
    assert bought_run({"relicsBought": ["RELIC.U"]}, players=2)[1]


def test_a_blank_floor_record_is_not_judged_and_not_a_refusal(monkeypatch):
    entry = {"seat": 0, "floor": 1}
    monkeypatch.setattr(cp, "_log_visit", lambda e: {"opening": {}, "arrived": 2099, "end": 2099, "gains": 0,
                                                     "bought": [], "left": Counter(), "affordable": Counter()})
    for max_hp, unjudged, refused in ((0, [cp.BLANK_FLOOR], 0), (80, [], 1)):  # planted: a filled record still refuses
        doc = {"players": [{}], "map_point_history": [[node("shop", 0, max_hp=max_hp, gold_gained=0)]],
               "slay_my_stats_mod": {"shops": [entry]}}
        run = cp.Run({"timeline": [{}], "shopLog": {"used": 0, "fallback": 1}}, doc, 0, None, RELIC_GAME, parser=39)
        assert cp.rule_shop_log(run)[2] == unjudged
        assert run.tally[cp.SHOPLOG, "not used"] == refused
        assert bool(cp.shop_log_findings(run.tally)) is bool(refused)
        assert ("shop_log" in cp.unchecked({"shop_log"}, run.tally)) is bool(refused)


def test_too_many_refused_log_entries_fail_with_the_reasons():
    tally = Counter({(cp.SHOPLOG, "used"): 10, (cp.SHOPLOG, "not used"): 5,
                     (cp.SHOPLOG, "refused", "the gold does not add up"): 5})
    assert "the gold does not add up: 5" in cp.shop_log_findings(tally)[0]["published"]
    assert not cp.shop_log_findings(Counter({(cp.SHOPLOG, "used"): 200, (cp.SHOPLOG, "not used"): 3}))
    assert cp.shop_log_findings(Counter({(cp.SHOPLOG, "not used"): 1}))


def test_a_shop_verdict_that_cannot_be_proved_fails_with_its_reason():
    floors = leave([floor("monster", 220), floor("shop", 220, gold_spent=0)], "RELIC.U")
    bad = cp.rule_shop_afford(relic_run(floors, rows((1, "RELIC.U", "skipped"))))[1]
    assert [why for _, _, why in bad] == ["unproved: the price is not one number and the gold falls inside its range; "
                                          "the prices cannot be replayed"]


@pytest.mark.parametrize("gold, could, want", [
    (190, 1, ["contradiction: the shop log says it holds, but never affordable"]),  # the run file disproves the skip
    (259, 0, ["contradiction: the run file proves it, but the shop log says otherwise"]),
    (220, 1, []),  # unproved: the log settles it
    (220, 0, ["the shop log says otherwise"]),
])
def test_the_shop_log_settles_only_unproved_rows(monkeypatch, gold, could, want):
    logged = {1: {"left": Counter({"RELIC.U": 1}), "affordable": Counter({"RELIC.U": could})}}
    monkeypatch.setattr(cp, "_logged", lambda run: (logged,))
    floors = leave([floor("monster", gold), floor("shop", gold, gold_spent=0)], "RELIC.U")
    run = relic_run(floors, rows((1, "RELIC.U", "skipped")))
    assert [why for _, _, why in cp.rule_shop_afford(run)[1]] == want


def test_the_order_walk_gives_no_bought_card_the_gold_of_a_handed_over_one(monkeypatch):
    """Two cards gained, one bought: the other came from a screen (as Orrery's do)."""
    monkeypatch.setattr(cp, "_judge_afford", lambda *a: ("unproved", "left to the walk"))
    floors = visit(gained=["CARD.P", "CARD.A3"], screens=[("CARD.A3", True)], held=["RELIC.LUCKY_FYSH"],
                   gold_gained=30, after=median_gold() - prices()[4] + 30)
    bad = cp.rule_shop_afford(card_run(floors, record(floors, rewards=["CARD.A3"])))[1]
    assert bad and all("times their copies" in why for _, _, why in bad)


def dolly_fysh(monkeypatch, short, state="gold", extra=()):
    """The failures of shop_afford for RELIC.R left in a Lucky Fysh shop that sold Dolly's Mirror (and no card):
    entered with `short` gold less than RELIC.R's price; the mirror's copy then pays 15."""
    monkeypatch.setitem(globals(), "CARD_GAME", cp.Game(
        CARD_GAME.card_types, CARD_GAME.known, card_info=CARD_GAME.card_info,
        relic_rarity={"RELIC.DOLLYS_MIRROR": "Shop", "RELIC.R": "Rare", "RELIC.U": "Uncommon"}))
    monkeypatch.setattr(cp, "_judge_afford", lambda *a: ("unproved", "left to the walk"))
    relics = [{"choice": "RELIC.R", "was_picked": False}, {"choice": "RELIC.U", "was_picked": False},
              {"choice": "RELIC.DOLLYS_MIRROR", "was_picked": True}]

    def judge(gold, paid, state):
        floors = visit(bought=(), gained=["CARD.BASIC", *extra], held=["RELIC.LUCKY_FYSH"], gold=gold, spent=paid,
                       after=gold - paid + 15 * (1 + len(extra)), gold_gained=15 * (1 + len(extra)),
                       relic_choices=relics, bought_relics=["RELIC.DOLLYS_MIRROR"])
        for c in floors[-1]["player_stats"][0]["cards_gained"]:
            c["floor_added_to_deck"] = 1
        pub = record(floors, bought=(), void=SHELF, granted=["CARD.BASIC", *extra])
        pub["relicsOffered"] = rows((1, "RELIC.DOLLYS_MIRROR", "picked"), (1, "RELIC.R", state))
        run = card_run(floors, pub)
        seen.append(run)
        return cp.rule_shop_afford(run)[1]

    seen = []
    shop = next(cp._shop_walk(card_run(*[floors_ := visit(bought=(), held=["RELIC.LUCKY_FYSH"], gold=999, spent=0,
                                                          relic_choices=relics), record(floors_, bought=())])))
    relic_rows, rarity = cp._shelf(card_run(floors_, {}), shop)
    price = {c["choice"]: p for c, p in zip(relic_rows, cp._arranged(shop, relic_rows, rarity)[0])}
    paid = price["RELIC.DOLLYS_MIRROR"]
    assert paid < price["RELIC.R"] - short and paid > 15 + short    # the mirror is affordable, the relic not after it
    bad = judge(price["RELIC.R"] - short, paid, state)
    return [(at, why) for at, _, why in bad if "RELIC.R " in at + " "]


def test_dollys_copy_is_paid_by_lucky_fysh_only_as_the_mirror_is_bought(monkeypatch):
    assert dolly_fysh(monkeypatch, short=1) == []
    assert dolly_fysh(monkeypatch, short=1, state="skipped")    # planted: never affordable
    assert dolly_fysh(monkeypatch, short=0)                     # planted: covered before the mirror was bought


def test_two_unexplained_gains_beside_dollys_copy_stay_unproved(monkeypatch):
    bad = dolly_fysh(monkeypatch, short=1, extra=("CARD.A3", "CARD.A3"))
    assert bad and all("times their copies" in why for _, why in bad)


def test_shop_afford_walks_the_orders_of_a_courier_visit(monkeypatch):
    """The gold bounds cannot tell a restock from the first shelf; walking the purchase can."""
    relics = ("RELIC.R", "RELIC.R2", "RELIC.S")
    monkeypatch.setitem(globals(), "CARD_GAME", cp.Game(
        {**CARD_GAME.card_types, "CARD.P2": "Power"}, CARD_GAME.known | {"CARD.P2"},
        card_info={**CARD_GAME.card_info, "CARD.P2": ("Common", "TESTER")},
        relic_rarity=dict(zip(relics, ("Rare", "Rare", "Shop")))))
    paid = prices(discount=0.8)[4]  # all the gold held, spent on the one Power
    floors = visit(shelf=[*SHELF[:4], "CARD.P2", *SHELF[5:]], held=("RELIC.THE_COURIER",), gold=paid, spent=paid,
                   relic_choices=[{"choice": r, "was_picked": False} for r in relics])
    right = cp.rule_shop_afford(card_run(floors, record(floors, void=["CARD.P2", "CARD.CU", "CARD.CR"])))
    assert right[1] == []
    bad = cp.rule_shop_afford(card_run(floors, record(floors, void=["CARD.CU", "CARD.CR"])))[1]
    assert [why for at, _, why in bad if "CARD.P2" in at] == ["an order of the replayed prices says otherwise"]


def test_shop_afford_buys_in_the_order_the_run_file_lists(monkeypatch):
    """With The Courier each purchase moves the restock draws, so the order of cards_gained is the order walked."""
    monkeypatch.setitem(globals(), "CARD_GAME", cp.Game(
        {**CARD_GAME.card_types, "CARD.C2": "Skill"}, CARD_GAME.known | {"CARD.C2"},
        card_info={**CARD_GAME.card_info, "CARD.C2": ("Uncommon", "colorless")},
        relic_rarity={"RELIC.R": "Rare", "RELIC.R2": "Rare", "RELIC.S": "Shop"}))
    seen, walk = [], cp._settle_visit

    def spy(*args):
        try:
            seen.append(walk(*args))
        except cp._Unsettled as e:
            seen.append(str(e))
            raise
        return seen[-1]

    monkeypatch.setattr(cp, "_settle_visit", spy)
    relics = [{"choice": r, "was_picked": False} for r in ("RELIC.R", "RELIC.R2", "RELIC.S")]

    def walked(order, spent):
        seen.clear()
        floors = visit(bought=order, held=("RELIC.THE_COURIER",), gold=spent, spent=spent, relic_choices=relics)
        cp.rule_shop_afford(card_run(floors, record(floors, bought=order)))
        return seen[-1] if seen else None

    order = ("CARD.A3", "CARD.C2")
    assert any(walked(order, spent) != walked(order[::-1], spent) for spent in range(80, 300))


@pytest.mark.parametrize("turns, row_of, failed", [((4, 6), 6, False), ((4, 6), 4, True), ((6, 6), 6, True),
                                                   ((4, 5), 4, True)],
                         ids=["the file's fight", "planted: the other attempt", "no telling which", "no fight fits"])
def test_a_row_read_from_the_other_attempt_fails(turns, row_of, failed):
    """Two finished fights for one floor (the file says 6 turns): the row must be the 6 turn one's."""
    items = []
    for f, n in enumerate(turns):
        items += [(f, "fight0", {"enc": "ENCOUNTER.TWICE"})] if f else []
        for turn in range(1, n + 1):
            items += [turn0(turn, f=f), (f, "side0", {"side": "Enemy"})]
        items.append((f, "fight1", {}))
    events = seat_log(*items)
    events[0]["a"]["enc"] = "ENCOUNTER.TWICE"
    if turns == (6, 6):    # two tellings that differ: identical ones are no doubt
        events.insert(len(events) - 1, {"k": "play1", "f": 1, "a": {"card": "CARD.P"}})
    pub = {"measured": [{"floor": 1, "enemyTurns": row_of, "removed": 0}], "timeline": []}
    doc = {"players": [{}], "map_point_history": [[{"rooms": [{"model_id": "ENCOUNTER.TWICE", "turns_taken": 6}]}]]}
    run = cp.Run(pub, doc, 0, cp.log_facts(events, 0, solo=True), GAME)
    run.raw_log = events
    from number_checks import mod_log
    assert bool(mod_log.rule_fight_turns(run)[1]) is failed


@pytest.mark.parametrize("hps, turns_of_row, failed", [((60, 52), 1, False), ((52, 60), 2, False), ((52, 60), 1, True),
                                                       ((52, 50), 1, True), ((60, 60), 1, True)],
                         ids=["first fits", "second fits", "planted: the other fight", "neither fits", "both fit"])
def test_two_fights_of_the_files_turns_are_told_apart_by_the_hp_going_in(hps, turns_of_row, failed):
    """Floor 2, entered at 60 HP, two fights of one turn each; the second takes an enemy turn more, so
    a row's enemyTurns says which it was read from."""
    items = []
    for f, hp in enumerate(hps):
        items += [(f, "fight0", {"enc": "ENCOUNTER.TWICE"})] if f else []
        items += [(f, "snap", {"why": "fight0", "creatures": [{"you": True, "hp": hp}]}), turn0(1, f=f)]
        items += [(f, "side0", {"side": "Enemy"})] * (f + 1) + [(f, "fight1", {})]
    events = seat_log(*items)
    events[0]["a"]["enc"] = "ENCOUNTER.TWICE"
    pub = {"measured": [{"floor": 2, "enemyTurns": turns_of_row, "removed": 0}], "timeline": []}
    before = {"player_stats": [{"current_hp": 60, "max_hp": 70}], "rooms": []}
    fought = {"rooms": [{"model_id": "ENCOUNTER.TWICE", "turns_taken": 1}]}
    run = cp.Run(pub, {"players": [{}], "map_point_history": [[before, fought]]}, 0,
                 cp.log_facts(events, 0, solo=True), GAME)
    run.raw_log = events
    from number_checks import mod_log
    assert bool(mod_log.rule_fight_turns(run)[1]) is failed


def test_the_fight_turns_check_reads_entry_hp_from_the_floors_own_stats_where_none_came_before():
    from number_checks import mod_log
    run = SimpleNamespace(seat=0, nodes=[{"player_stats": [{"current_hp": 60, "damage_taken": 12, "hp_healed": 2}]},
                                         {"player_stats": [{}]}])
    assert mod_log._file_hp_entering(run, 1) == 70
    fights = [[{"k": "eps", "a": {"instance": 7}}, {"k": "play1", "a": {"instance": n}}] for n in (7, 8)]
    assert mod_log._told_apart(fights[0]) != mod_log._told_apart(fights[1])

    def told(hit, shift=0):
        return mod_log._told_apart([{"k": "action0", "a": {"id": 1 + shift}},
                                    {"k": "action0", "a": {"id": 2 + shift, "parent": 1 + shift}},
                                    {"k": "hit", "a": {"action": hit + shift}}])
    assert told(1) == told(1, shift=40) and told(1) != told(2)


@pytest.mark.parametrize("hps, turns, lacks", [((52, 60), (1, 1), {0}), ((60, 52), (1, 1), {1}),
                                               ((60, 60), (1, 1), {1}), ((50, 52), (1, 1), None),
                                               ((60, 60), (2, 1), {0})],
                         ids=["hp picks the second", "hp picks the first", "identical", "nothing picks", "turns pick"])
def test_the_fight_a_reload_replayed_is_named(hps, turns, lacks):
    items = []
    for f, (hp, n) in enumerate(zip(hps, turns)):
        items += [(f, "fight0", {"enc": "ENCOUNTER.TWICE"}), (f, "action0", {})] if f else []
        items += [(f, "snap", {"why": "fight0", "creatures": [{"you": True, "hp": hp}]})]
        items += [turn0(turn, f=f) for turn in range(1, n + 1)] + [(f, "fight1", {})]
    events = seat_log(*items)
    events[0]["a"]["enc"] = "ENCOUNTER.TWICE"
    before = {"player_stats": [{"current_hp": 60, "max_hp": 70}], "rooms": []}
    fought = {"rooms": [{"model_id": "ENCOUNTER.TWICE", "turns_taken": 1}]}
    run = cp.Run({"timeline": []}, {"players": [{}], "map_point_history": [[before, fought]]}, 0,
                 cp.log_facts(events, 0, solo=True), GAME)
    run.raw_log = events
    from number_checks import mod_log
    assert mod_log.fights_the_file_lacks(run) == lacks
    erred = [*events[:-1], {**events[-1], "k": "err"}, events[-1]]  # the kept fight's log is not to be trusted
    run.raw_log = erred
    for held in ("events", "_nc_fights", "_nc_state"):
        run.__dict__.pop(held, None)
    assert mod_log.fights_the_file_lacks(run) is None


def test_fight_turns_of_a_run_without_a_log_is_not_judged():
    from number_checks import mod_log
    run = card_run(booked_as_lost(), {"measured": [{"floor": 1}]})
    assert run.log is None
    assert mod_log.rule_fight_turns(run) == (0, [], ["the run has no log"])


@pytest.mark.parametrize("plant", [None, "no gold lost", "card not gained"])
def test_a_shop_card_is_excused_from_skipped_only_where_the_file_records_the_purchase(plant):
    floors = booked_as_lost(lost=1 if plant == "no gold lost" else None)
    if plant == "card not gained":
        floors[-1]["player_stats"][0]["cards_gained"] = []
    from number_checks import run_file
    bad = run_file.rule_offers(card_run(floors, published_as(floors, True)))[1]
    assert bool([f for f, *_ in bad if f.endswith("cardsOffered skipped")]) is bool(plant)


def booked_as_lost(lost=None):
    """A shop as a run file from another player's PC records a purchase: a picked row, its shelf copy
    still listed, the gold in gold_lost."""
    cost = sum(prices()[SHELF.index(c)] for c in ("CARD.P",))
    floors = visit(spent=0, after=median_gold() - cost)
    shop = floors[-1]["player_stats"][0]
    shop["card_choices"] = [{"card": {"id": "CARD.P"}, "was_picked": True}] + [
        {"card": {"id": c}, "was_picked": False} for c in SHELF]
    shop["gold_lost"] = cost if lost is None else lost
    return floors


def published_as(floors, bought):
    """The record of that shop: CARD.P bought, or (the planted mistake) Rewarded."""
    offered = {c: [{"floor": 1, "type": "shop", "picked": False, **({"void": "gold"} if c in dear(median_gold()) else {})}]
               for c in SHELF if c != "CARD.P"}
    offered["CARD.P"] = [{"floor": 1, "type": "shop", "picked": True, **({} if bought else {"reward": True})}]
    timeline = [{}, {"cardsBought": ["CARD.P"] if bought else [], "cardsRewarded": [] if bought else ["CARD.P"],
                     "cardsSkipped": [c for c in SHELF if c != "CARD.P"]}]
    return {"cardsOffered": offered, "timeline": timeline, "eventCardsGained": {}}


def test_a_proven_purchase_booked_as_lost_gold_must_not_show_as_rewarded():
    floors = booked_as_lost()
    assert cp.rule_card_rows(card_run(floors, published_as(floors, True)))[1] == []
    assert any("reward picks" in f for f, *_ in cp.rule_card_rows(card_run(floors, published_as(floors, False)))[1])


@pytest.mark.parametrize("lost, paying", [(None, [True, True, False]), (1, [True, True, True])])
def test_maw_bank_stops_on_a_proven_purchase_only(lost, paying):
    taken = floor("treasure", 100, got=("RELIC.MAW_BANK",))
    other = floor("shop", 40, gold_lost=72, gold_gained=12)    # gold lost to something that is not a purchase
    floors = [taken, other, booked_as_lost(lost)[1], floor("shop", 112)]
    assert [v["maw"] for v in cp._card_nodes(card_run(floors, {}))] == paying


def test_a_proven_purchases_shelf_copy_is_not_counted_as_skipped():
    run_ = card_run(booked_as_lost(), {})
    assert run_.shelf_sold(0) == {1: Counter({"CARD.P": 1})}
    assert run_.shelf_sold(0) is run_.shelf_sold(0)    # cached per seat
    assert card_run(booked_as_lost(lost=1), {}).shelf_sold(0) == {1: Counter()}


def test_lost_gold_that_does_not_cover_the_card_proves_nothing():
    run_ = card_run(booked_as_lost(lost=1), {})
    assert [cp._lost_buys(run_, v) for v, _ in cp._card_shops(run_)] == [[]]


def test_a_row_from_a_won_fight_that_was_replayed_to_death_fails():
    """A won 5 turn fight, then an open last fight of the file's 3 turns: the won fight's row is wrong."""
    items = []
    for f, n in enumerate((5, 3)):
        items += [(f, "fight0", {"enc": "ENCOUNTER.TWICE"})] if f else []
        for turn in range(1, n + 1):
            items += [turn0(turn, f=f), (f, "side0", {"side": "Enemy"})]
        items += [] if f else [(f, "fight1", {})]
    events = seat_log(*items)
    events[0]["a"]["enc"] = "ENCOUNTER.TWICE"
    pub = {"measured": [{"floor": 1, "enemyTurns": 5, "removed": 0}], "timeline": []}
    doc = {"players": [{}], "map_point_history": [[{"rooms": [{"model_id": "ENCOUNTER.TWICE", "turns_taken": 3}]}]]}
    run = cp.Run(pub, doc, 0, cp.log_facts(events, 0, solo=True), GAME)
    run.raw_log = events
    from number_checks import mod_log
    assert mod_log.rule_fight_turns(run)[1]


def test_lost_gold_must_also_cover_a_potion_taken():
    floors = booked_as_lost()
    floors[-1]["player_stats"][0]["potion_choices"] = [{"choice": "POTION.ATTACK_POTION", "was_picked": True}]
    run_ = card_run(floors, {})
    assert [cp._lost_buys(run_, v) for v, _ in cp._card_shops(run_)] == [[]]


def test_records_of_a_floor_with_two_fights_are_not_judged():
    items = [(0, "fight1", {}), (1, "fight0", {"enc": "ENCOUNTER.TWICE"}), (1, "fight1", {})]
    events = seat_log(*items)
    events[0]["a"]["enc"] = "ENCOUNTER.TWICE"
    pub = {"records": {"events": len(events)}, "timeline": []}
    doc = {"players": [{}], "map_point_history": [[{"rooms": [{"model_id": "ENCOUNTER.TWICE", "turns_taken": 1}]}]]}
    run = cp.Run(pub, doc, 0, cp.log_facts(events, 0, solo=True), GAME)
    run.raw_log = events
    from number_checks import mod_log
    with pytest.raises(mod_log.NotJudged, match="more fights"):
        mod_log.rule_records(run)


@pytest.mark.parametrize("taken, bought, proven", [(5, 0, True), (6, 0, False), (1, 1, False)])
def test_a_cauldrons_five_potions_are_free_and_no_more(taken, bought, proven):
    def shop(lost, **potions):
        floors = booked_as_lost(lost)
        stats = floors[-1]["player_stats"][0]
        stats["relic_choices"] = [{"choice": "RELIC.CAULDRON", "was_picked": True}]
        stats.update(potions)
        run_ = card_run(floors, {})
        run_.game = cp.Game(CARD_GAME.card_types, CARD_GAME.known, card_info=CARD_GAME.card_info,
                            relic_rarity={"RELIC.CAULDRON": "Shop"})
        return [p for v, _ in cp._card_shops(run_) for p in cp._lost_buys(run_, v)]

    lost = next(n for n in range(1, 1000) if shop(n))    # covers the card and the Cauldron only
    potion = {"choice": "POTION.ATTACK_POTION", "was_picked": True}
    got = shop(lost, potion_choices=[potion] * taken, bought_potions=[potion["choice"]] * bought)
    assert bool(got) == proven


def test_showcase_peaks_of_a_floor_with_two_fights_are_not_judged():
    events = seat_log((0, "fight1", {}), (1, "fight0", {"enc": "ENCOUNTER.TWICE"}), (1, "fight1", {}))
    events[0]["a"]["enc"] = "ENCOUNTER.TWICE"
    doc = {"players": [{}], "map_point_history": [[{"rooms": [{"model_id": "ENCOUNTER.TWICE", "turns_taken": 1}]}]]}
    run = cp.Run({"timeline": []}, doc, 0, cp.log_facts(events, 0, solo=True), GAME)
    run.raw_log = events
    from number_checks import site_files
    assert site_files.log_peaks(run, False) == (None, None)


# card_verdict and shop_verdict accept a void "price_unknown" only where shop_afford's judgment proves neither verdict
def courier_relics(states, covered=False):
    """The failures of shop_verdict and shop_afford on a Courier shelf entered with the first relic's replayed
    price, or with its highest possible price (covered). The orders cannot be walked (no cards are listed), so only
    the price bounds can prove a verdict, and at the replayed price they straddle the gold."""
    seed = rolled_seed()
    era, u = rolls_of(seed)
    bases = cp.shop_prices_seed.BASES
    gold = cp.shop_prices_seed.price(bases["Common"], u[era[4]], 0.8)
    highest = int(round(bases["Common"] * 1.15) * 0.8 + 1e-9)
    assert gold < highest
    gold = highest if covered else gold
    shelf = ["RELIC.C", "RELIC.U", "RELIC.S"]
    floors = [floor("monster", gold, ["RELIC.THE_COURIER"]),
              floor("shop", gold, gold_spent=0)]
    floors[1]["player_stats"][0]["relic_choices"] = [{"choice": c, "was_picked": False} for c in shelf]
    offered = rows(*[(1, relic, what) for relic, what in zip(shelf, states)])
    return [judged(rule, floors, offered, seed=seed, parser=35)[1]
            for rule in (cp.rule_shop_verdict, cp.rule_shop_afford)]


def test_shop_verdict_accepts_price_unknown_only_where_neither_verdict_can_be_proved():
    unknown = ["price_unknown", "gold", "gold"]
    verdicts, afford_ = courier_relics(unknown)
    assert not [f for f in verdicts if "RELIC.C" in f[0]]
    assert not [f for f in afford_ if "RELIC.C" in f[0]]
    for shown in ("skipped", "gold"):  # a verdict shown that nothing proves still fails
        assert [f for f in courier_relics([shown, "gold", "gold"])[1] if "RELIC.C" in f[0]]
    # planted mistake: gold that covers any price proves the skip, so "price_unknown" is refused
    assert [f for f in courier_relics(unknown, covered=True)[0] if "RELIC.C" in f[0]]


@pytest.mark.parametrize("proves", [False, True])
def test_card_verdict_accepts_price_unknown_only_where_neither_verdict_can_be_proved(monkeypatch, proves):
    floors = visit()
    card = next(c for c in SHELF if c != "CARD.P" and c not in dear(median_gold()))
    pub = record(floors, void=dear(median_gold()), unknown=[card])
    if not proves:
        def stuck(*args):
            raise cp._Unsettled("planted")
        monkeypatch.setattr(cp, "_judge_afford", lambda *args: ("unproved", "planted"))
        monkeypatch.setattr(cp, "_settle_visit", stuck)
    assert bool(cp.rule_card_verdict(card_run(floors, pub))[1]) is proves


# -- copies_kept: a poorer copy of a run removed nothing ----------------------

FINISHED = log() + [{"q": 8, "f": 0, "t": 1, "k": "fight1", "a": {}}]
HELP = [{"kind": "rest", "floor": 1, "options": ["HEAL", "SMITH"], "taken": "HEAL"}]
MAPS = [{"act": 1, "width": 3, "height": 3, "points": [[0, 0, "Monster", []]]}]


def kept_failures(data):
    return [f["field"] for f in cp.failures(cp.check(data, GAME, {"copies_kept"})[2])]


def test_a_run_holding_what_its_copies_give_passes(tmp_path):
    pub = {**page(), "help": HELP, "maps": MAPS}
    data = folder(tmp_path, pub, events=FINISHED, raw={**run_file(), "slay_my_stats_mod": {"help": HELP, "maps": MAPS}})
    add_copy(data, run_file())  # sent again as a bare run file
    checked, passed, found = cp.check(data, GAME, {"copies_kept"})
    assert not cp.failures(found) and passed["copies_kept"] == 1


def test_a_run_lacking_what_an_earlier_copy_gives_fails(tmp_path):
    pub = {k: v for k, v in page().items() if k not in ("records", "measured")}
    data = folder(tmp_path, pub, events=FINISHED, raw={**run_file(), "slay_my_stats_mod": {"help": HELP, "maps": MAPS}})
    add_copy(data, run_file())
    assert kept_failures(data) == ["help", "maps", "measured, records, logCut"]


def test_a_run_holding_only_unsettled_floors_has_log_figures(tmp_path):
    pub = {k: v for k, v in page().items() if k not in ("records", "measured")}
    data = folder(tmp_path, {**pub, "logUnsettled": [2]}, events=FINISHED)
    assert kept_failures(data) == []


def test_a_copy_that_went_another_way_owes_the_page_nothing(tmp_path):
    other = run_file()
    other["map_point_history"][0][1]["player_stats"][0]["current_hp"] = 33
    pub = {k: v for k, v in page().items() if k not in ("records", "measured")}
    data = folder(tmp_path, pub, events=FINISHED, raw={**other, "slay_my_stats_mod": {"help": HELP}})
    add_copy(data, run_file())
    assert kept_failures(data) == []


def test_a_shorter_copy_sent_after_the_published_one_owes_the_page_nothing(tmp_path):
    finished = run_file()
    finished["map_point_history"][0].insert(0, node("monster", 75))  # so the snapshot has three floors
    short = copy.deepcopy(finished)
    short["map_point_history"][0].pop()
    pub = {k: v for k, v in page().items() if k not in ("records", "measured")}
    data = folder(tmp_path, pub, raw=finished)
    add_copy(data, {**short, "slay_my_stats_mod": {"help": HELP, "maps": MAPS}})
    assert kept_failures(data) == []


@pytest.mark.parametrize("result", ["win", "was_abandoned"])
def test_an_equally_long_copy_with_another_result_owes_the_page_nothing(tmp_path, result):
    other = {**run_file(), result: not run_file().get(result), "slay_my_stats_mod": {"help": HELP, "maps": MAPS}}
    pub = {k: v for k, v in page().items() if k not in ("records", "measured")}
    data = folder(tmp_path, pub, events=FINISHED, raw=other)
    add_copy(data, run_file())
    assert kept_failures(data) == []


def test_an_older_snapshot_sent_late_is_not_the_published_copy():
    finished, snapshot = run_file(), run_file()
    snapshot["map_point_history"] = [snapshot["map_point_history"][0][:-1]]
    snapshot["map_point_history"][0].insert(0, node("monster", 75))  # three floors, so publishable
    finished["map_point_history"][0].insert(0, node("monster", 75))
    cp.use_game(GAME)
    assert cp.published_copy([finished, snapshot]) is finished
    assert cp.published_copy([snapshot, finished]) is finished


def test_a_copy_naming_any_id_the_game_lacks_is_held():
    game = cp.Game({}, frozenset({"CARD.A"}), frozenset({"v0.1.0"}), every_id=frozenset({"CARD.A", "POTION.REAL"}))
    doc = lambda potion, **more: {"build_id": "v0.1.0", "players": [{"potions": [{"id": potion}]}], **more}
    assert not game.holds(doc("POTION.REAL"))
    assert game.holds(doc("POTION.MADE_UP"))
    assert not game.holds(doc("POTION.MADE_UP", build_id="v0.2.0"))  # no snapshot, no gameplay mod
    assert game.holds(doc("POTION.MADE_UP", build_id="v0.2.0",
                          slay_my_stats_mod={"mods": [{"affects_gameplay": True}]}))
    assert not game.holds(doc("POTION.REAL", telemetry={"log": ["POTION.MADE_UP"]}))
    assert any(i.startswith("POTION.") for i in cp.Game.load().every_id)
