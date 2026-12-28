"""check_published.py on made-up run files: each rule passes a right page and fails a wrong one."""
import copy
import gzip
import json

import pytest

import check_published as cp

ACCOUNT, SLUG, TS = "1001", "made-up-player", 1790000000
GAME = cp.Game(card_types={"CARD.ZAP": "Skill", "CARD.BONK": "Attack"},
               known=frozenset({"CARD.ZAP", "CARD.BONK", "RELIC.ROCK", "RELIC.HEFTY_TABLET", "CHARACTER.TESTER"}))


def node(kind, hp, **stats):
    return {"map_point_type": kind, "rooms": [{"model_id": f"ENCOUNTER.MADE_UP_{kind.upper()}"}],
            "player_stats": [{"current_hp": hp, "max_hp": 80, "gold_gained": 10, **stats}]}


def run_file():
    return {
        "start_time": TS, "ascension": 3, "win": True, "was_abandoned": False, "seed": "SEED", "build_id": "v1",
        "game_mode": "standard", "run_time": 600,
        "players": [{"id": ACCOUNT, "character": "CHARACTER.TESTER",
                     "deck": [{"id": "CARD.BONK"}, {"id": "CARD.ZAP", "current_upgrade_level": 1}],
                     "relics": [{"id": "RELIC.ROCK"}, {"id": "RELIC.HEFTY_TABLET"}]}],
        "map_point_history": [[
            node("ancient", 70, relic_choices=[{"choice": "RELIC.HEFTY_TABLET", "was_picked": True}],
                 cards_gained=[{"id": "CARD.ZAP"}], card_choices=[{"card": {"id": "CARD.BONK"}, "was_picked": False}]),
            node("monster", 60, potion_choices=[{"choice": "POTION.X", "was_picked": True}]),
            node("boss", 50),
        ]],
    }


def log():
    ev = [("fight0", {"enc": "ENCOUNTER.MADE_UP_BOSS"}), ("turn0", {"energy": 3}), ("energy+", {"n": 1}),
          ("play1", {"auto": False, "playIndex": 0, "energySpent": 2}), ("side1", {"side": "Player", "energy": 2})]
    return [{"q": q, "f": 0, "t": 1, "k": k, "a": a} for q, (k, a) in enumerate(ev)]


def page():
    floors = [{"type": "ancient", "hpBefore": 80, "cardsRewarded": ["CARD.ZAP"], "cardsSkipped": ["CARD.BONK"]},
              {"type": "monster", "hpBefore": 70}, {"type": "boss", "hpBefore": 60}]
    return {
        "ts": TS, "won": True, "asc": 3, "char": "TESTER", "seed": "SEED", "build": "v1", "mode": "standard",
        "mp": False, "floor": 3, "mins": 10.0, "goldGained": 30, "timeline": floors,
        "finalDeck": [{"id": "CARD.BONK", "upgrade": 0}, {"id": "CARD.ZAP", "upgrade": 1}],
        "finalRelics": [{"id": "RELIC.ROCK"}, {"id": "RELIC.HEFTY_TABLET"}],
        "fights": [{"enc": "ENCOUNTER.MADE_UP_BOSS", "won": True, "hp": 60, "potions": 1, "relics": 2}],
        "records": {"cardsInTurn": {"n": 1}, "energyInTurn": {"n": 4}},
    }


def totals(pub):
    t = cp.Counter()
    cp.add_to_totals(t, pub)
    stats = {"allRuns": t["allRuns"], "solo": {"runs": 1, "wins": 1, "minutes": 10.0, "chars": {"TESTER": [1, 1]},
             "cards": {"CARD.BONK": [1, 1], "CARD.ZAP": [1, 1]},
             "relics": {"RELIC.ROCK": [1, 1], "RELIC.HEFTY_TABLET": [1, 1]}}, "multi": {}}
    return stats


def write(path, doc):
    path.parent.mkdir(parents=True, exist_ok=True)
    with gzip.open(path, "wt", encoding="utf-8") as f:
        f.write(json.dumps(doc))


def folder(tmp_path, pub=None, stats=None, events=None, raw=None):
    pub = pub or page()
    write(tmp_path / "raw" / ACCOUNT / "a.jsonl.gz", {**(raw or run_file()), "telemetry": {"log": events or log()}})
    write(tmp_path / "ids" / f"{ACCOUNT}.json.gz", {"slug": SLUG})
    write(tmp_path / "users" / SLUG / "2026-09.json.gz", {"runs": [pub]})
    write(tmp_path / "users" / "_stats.json.gz", stats or totals(page()))
    return tmp_path


def failed(data):
    return {f["rule"] for f in cp.failures(cp.check(data, GAME)[2])}


def test_a_right_page_passes_every_rule(tmp_path):
    checked, passed, found = cp.check(folder(tmp_path), GAME)
    assert found == []
    assert set(checked) == set(cp.BY_NAME) and passed == checked


def corrupt(path, value):
    def apply(pub):
        at = pub
        for key in path[:-1]:
            at = at[key]
        at[path[-1]] = value
    return apply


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
    "cards_in_turn": corrupt(["records", "cardsInTurn", "n"], 2),
    "energy_in_turn": corrupt(["records", "energyInTurn", "n"], 3),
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


def test_a_wrong_site_total_fails(tmp_path):
    stats = totals(page())
    stats["solo"]["wins"] = 0
    assert failed(folder(tmp_path, stats=stats)) == {"site_totals"}


def test_an_abandoned_fight_stored_as_lost_is_excepted(tmp_path):
    raw, pub = {**run_file(), "win": False, "was_abandoned": True}, page()
    pub["won"] = pub["fights"][0]["won"] = False
    found = cp.check(folder(tmp_path, pub, raw=raw), GAME, {"fight_result"})[2]
    assert found and cp.failures(found) == []


def test_a_log_whose_energy_does_not_add_up_is_unproven(tmp_path):
    events = log()
    events[-1]["a"]["energy"] = 0
    pub = page()
    pub["records"]["cardsInTurn"]["n"] = 9
    checked, passed, found = cp.check(folder(tmp_path, pub, events=events), GAME, {"cards_in_turn"})
    assert [f["unjudged"] for f in found] == ["unproven"]
    assert not checked and not passed and not cp.failures(found)


def test_a_coop_log_without_seats_is_not_judged():
    assert cp.log_facts(log(), 0, solo=False)["unjudged"] == "no seats"


def test_diff_lists_each_changed_value(tmp_path):
    old, new = folder(tmp_path / "old"), tmp_path / "new"
    pub = copy.deepcopy(page())
    pub["timeline"][1]["hpBefore"] = 71
    folder(new, pub)
    assert cp.diff(old, new) == [{"run": f"{SLUG} {TS}", "field": "timeline[1].hpBefore", "old": 70, "new": 71}]


def test_the_check_shares_no_page_code():
    import re
    source = open(cp.__file__, encoding="utf-8").read()
    assert not re.search(r"^\s*(from|import)\s+(run|handler|records|build_site)\b", source, re.M)
