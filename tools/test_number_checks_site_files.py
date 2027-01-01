"""The whole-site file rules over a tiny made-up site, each with planted mistakes.

Two players, two solo ascension 10 wins each and one lost multiplayer game between them. The first win is
much faster and takes no damage, so it is the one OP run.
"""
import copy
import gzip
import json
import os
import types

import pytest

import check_published as cp
from number_checks import base, site_files as sf

T = 1_700_000_000  # 2023-11-14 22:13:20 UTC
AT = T + 10_000  # when the nightly files were built
BUILD = "v0.107.1"
CHAR = "IRONCLAD"
A, B, C, D, E_ANN, E_BOB = T + 1, T + 2, T + 3, T + 4, T + 100, T + 101
ACCOUNTS = {"ann": 111, "bob": 222}
WINS = [("ann", A, 2, 0, 40), ("ann", B, 4, 10, 30), ("bob", C, 5, 20, 20), ("bob", D, 6, 30, 10)]
NIGHTLY = ("hall", "op_runs", "showcase", "fight_lines", "mod_pack")
RULES = {r.name: r for r in sf.RULES}


@pytest.fixture(autouse=True)
def made_up_game_data(monkeypatch):
    version = sf.build_key(BUILD)
    monkeypatch.setattr(sf, "_version_data",
                        lambda root: ({"CARD.X": "v0.100.0"}, frozenset({BUILD}), version))
    monkeypatch.setattr(sf, "_fixed_events", lambda root: frozenset({"EVENT.E"}))
    monkeypatch.setattr(sf, "_monsters", lambda root: {})
    monkeypatch.setattr(sf, "CHARS", {CHAR})
    sf.counts_since.cache_clear()
    yield
    sf.counts_since.cache_clear()


def write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    opener = gzip.open if path.name.endswith(".gz") else open
    with opener(path, "wt", encoding="utf-8") as f:
        json.dump(value, f)


def read(path):
    opener = gzip.open if path.name.endswith(".gz") else open
    with opener(path, "rt", encoding="utf-8") as f:
        return json.load(f)


# -- The made-up runs ----------------------------------------------------------

def solo_doc(slug, ts, turns, taken):
    def fight(i):
        return {"map_point_type": "monster", "player_stats": [{"damage_taken": taken, "hp_healed": 0}],
                "rooms": [{"model_id": f"ENCOUNTER.E{i}", "monster_ids": ["MONSTER.M"], "turns_taken": turns}]}

    boss = {"map_point_type": "boss", "player_stats": [{"damage_taken": 0}],
            "rooms": [{"model_id": "ENCOUNTER.BOSS"}]}
    return {"players": [{"id": ACCOUNTS[slug], "character": f"CHARACTER.{CHAR}", "deck": [{"id": "CARD.X"}],
                         "relics": [{"id": "RELIC.R0"}]}],
            "win": True, "was_abandoned": False, "game_mode": "standard", "ascension": 10, "build_id": BUILD,
            "seed": f"SEED{ts}", "run_time": (ts - T) * 100,
            "map_point_history": [[], [fight(0), fight(1), fight(2)],
                                  [fight(3), fight(4), fight(5), *([boss, boss] if ts == A else [])]]}


def solo_pub(ts, record):
    records = {name: {"n": record} for name in sf.HALL_RECORDS.values()}
    records["largestHit"]["card"] = "CARD.X"
    turns, taken = next((w[2], w[3]) for w in WINS if w[1] == ts) if any(w[1] == ts for w in WINS) else (2, 0)
    timeline = [{"act": 2 + i // 3, "floor": i, "enc": f"ENCOUNTER.E{i}", "turns": turns, "dmg": taken}
                for i in range(6)]
    return {"ts": ts, "floor": 6, "char": CHAR, "seed": f"SEED{ts}", "records": records, "asc": 10, "won": True,
            "mode": "standard", "build": BUILD, "finalDeck": [{"id": "CARD.X"}],
            "finalRelics": [{"id": "RELIC.R0"}], "timeline": timeline,
            "cardsOffered": {"CARD.X": [{"floor": 0, "picked": True, "type": "monster"}]},
            "relicsOffered": {"RELIC.R": [{"floor": 3, "picked": False, "type": "elite"}]},
            "events": [["EVENT.E", "OPT", ["CARD.G"]]]}


def mp_doc():
    players = [{"id": i, "character": f"CHARACTER.{CHAR}", "deck": [], "relics": []} for i in ACCOUNTS.values()]
    return {"players": players, "win": False, "game_mode": "standard", "ascension": 10, "build_id": BUILD,
            "seed": "PARTY", "map_point_history": [[{}, {}, {}]]}


def log_events():
    """Seven Block held, and a turn of 9 on the run page: 6 to a Nibbit, 2 of it into its Block, and 3 by a
    pet. The uploader's own HP damage alone is 4."""
    hit = {"t": "Nibbit", "targetId": 5, "enemy": True, "ovk": 0}
    events = [("fight0", {"enc": "ENCOUNTER.E0"}), ("turn0", {"turn": 1, "energy": 3}),
              ("snap", {"why": "turn0", "creatures": [{"c": "P", "blk": 7}]}),
              ("hit", {**hit, "by": "P", "total": 6, "unb": 4, "blk": 2}),
              ("hit", {**hit, "by": "Osty", "petOwnerSlot": 0, "total": 3, "unb": 3}),
              ("fight1", {})]
    return [{"q": q, "t": 1, "f": 0, "k": k, "a": a} for q, (k, a) in enumerate(events)]


def log_of_a():
    events = log_events()
    doc = solo_doc("ann", A, 2, 0)
    return cp.Run({}, doc, 0, cp.facts_of(events, 0, doc, doc), None, parser=cp.PEAK_PARSER, raw_log=events)


def players(data):
    out = {}
    for seat, (slug, account) in enumerate(ACCOUNTS.items()):
        out[slug] = base.Player(slug, str(account), slug, data)
        ts = E_ANN if slug == "ann" else E_BOB
        out[slug].pubs[ts] = {"ts": ts, "floor": 3, "char": CHAR, "seed": "PARTY", "mp": True}
        out[slug].docs[ts], out[slug].seats[ts] = mp_doc(), seat
    for slug, ts, turns, taken, record in WINS:
        out[slug].pubs[ts] = solo_pub(ts, record)
        out[slug].docs[ts], out[slug].seats[ts] = solo_doc(slug, ts, turns, taken), 0
    out["ann"].runs[A] = log_of_a()
    return out


# -- The published files ---------------------------------------------------------

CARD = {"CARD.X": [4, 4, 0, 0, 4, 0, 0, 0]}
RELIC = {"RELIC.R": [0, 0, 0, 0, 4, 4, 0, 0]}


def stats_files():
    events = {"EVENT.E": {"v": 4, "h": 0, "o": {"OPT": [4, 4, {"CARD.G": 4}]}}}
    picks = {CHAR: {"cards": CARD, "cardsSince": CARD, "relics": RELIC, "events": events}}
    stats = {"givenVersion": 1, "shopVersion": 1, "solo": {"picks": picks, "ascPicks": {"10": {"picks": picks}}}}
    one, two = {CHAR: {"cards": CARD, "cardsSince": CARD}}, {CHAR: {"relics": RELIC}}
    acts = {"givenVersion": 1, "shopVersion": 1, "solo": {"actPicks": {"2": {"picks": one, "asc": {"10": one}},
                                                     "3": {"picks": two, "asc": {"10": two}}}}}
    return copy.deepcopy(stats), copy.deepcopy(acts)


def index_file():
    def row(slug, last):
        return {"slug": slug, "name": slug.title(), "runs": 3, "wins": 2, "a10": 2, "low": 0, "dread": 0,
                "last": last, "chars": {CHAR: [10, 0]}}

    return {"players": [row("ann", E_ANN), row("bob", E_BOB)]}


def who(slug, ts, **more):
    return {"slug": slug, "ts": ts, "asc": 10, "char": CHAR, **more}


def hall_file():
    def rows(order, figure, card=False):
        return [who(slug, ts, n=figure(ts, record), **({"card": "CARD.X"} if card else {}))
                for slug, ts, record in order]

    wins = [(slug, ts, record) for slug, ts, _, _, record in WINS]  # oldest first, records falling
    feats = {"deck_big": rows(wins, lambda ts, r: 1), "deck_small": rows(wins, lambda ts, r: 1),
             "fastest": rows(wins, lambda ts, r: (ts - T) * 100)}
    for key in sf.HALL_RECORDS:
        feats[key] = rows(wins, lambda ts, r: r, card=key == "hit")
    streaks = [{"slug": "ann", "ts": B, "n": 2}, {"slug": "bob", "ts": D, "n": 2}]
    return copy.deepcopy({
        "built": AT, "feats": feats,
        "views": {"all": {"standard": feats}, "solo": {"all": feats, "standard": feats}},
        "flawless": [who("ann", A)], "streaks": {"a10": {"solo": streaks}},
        "a10": [{"slug": "ann"}, {"slug": "bob"}], "a10_by": {"solo": [{"slug": "ann"}, {"slug": "bob"}]}})


def op_file():
    return {"built": AT, "runs": [{
        "slug": "ann", "ts": A, "char": CHAR, "asc": 10, "mode": "standard", "deck": [["CARD.X", 0]],
        "relics": ["RELIC.R0"], "build": BUILD, "mp": None,
        "rec": {name: {"n": 40} for name in sf.TILE_RECORDS}}]}


def showcase_file():
    def row(slug, ts, n=None):
        return {"slug": slug, "ts": ts, "n": n, "char": f"CHARACTER.{CHAR}", "asc": 10, "multiplayer": False}

    tabs = {"op": [row("ann", A)], "boss_no_damage": [row("ann", A)], "held": [row("ann", A, 7)],
            "hit": [row("ann", A, 9)],
            "deck": [row(slug, ts, 1) for slug, ts, *_ in reversed(WINS)]}
    return copy.deepcopy({"at": AT, "days": 30, **tabs, "modes": {"solo": tabs}})


def demand_file(data):
    runs = [run for p in players(data).values() for f in sf.facts(p).values() if (run := sf.bench_run(f))]
    return sf.demand_lines(sorted(runs, key=lambda r: r["fights"][0][sf.TURNS]))


def pack_file(demand):
    cards, relics = {"CARD.X": [4, 4, 4, 0]}, {"RELIC.R": [0, 0, 4, 4]}
    solo = {"chars": {CHAR: [4, 4]}, "cards": {"CARD.X": [4, 4]}, "relics": {"RELIC.R0": [4, 4]},
            "picks": {CHAR: {"cards": cards, "relics": relics}},
            "actPicks": {"2": {CHAR: {"cards": cards}}, "3": {CHAR: {"relics": relics}}},
            "events": {"EVENT.E": {"v": 4, "o": {"OPT": [4, 4]}}}}
    return {"built": AT, "lanes": {"solo": solo, "multi": {"chars": {CHAR: [2, 0]}}},
            "ruler": sf.pack_ruler(demand)}


def seeds_file(slug):
    def solo(ts):
        return {"t": ts, "s": f"SEED{ts}", "c": CHAR, "w": 1, "a": 10, "b": BUILD, "p": None, "m": "standard",
                "x": None, "o": {"CARD.X": [[0, "monster", None, 1]]}, "r": {"RELIC.R": [[3, "elite", None, 0]]},
                "g": None}

    party = {"t": E_ANN if slug == "ann" else E_BOB, "s": "PARTY", "c": CHAR, "w": 0, "a": 10, "b": BUILD,
             "p": True, "m": "standard", "x": None, "o": {}, "r": {}, "g": None}
    return {"runs": [solo(ts) for s, ts, *_ in WINS if s == slug] + [party]}


def coop_file(slug):
    mine, theirs = ((E_ANN, 0), (E_BOB, 1)) if slug == "ann" else ((E_BOB, 1), (E_ANN, 0))
    other = "bob" if slug == "ann" else "ann"
    return {"runs": {str(mine[0]): {"i": mine[1], "with": [{"slug": other, "ts": theirs[0], "i": theirs[1]}]}}}


VOTES = {"feedback": [{"note": "n1", "plus_count": 2, "votes": 2, "reply_count": 1, "replies": 1}],
         "reactions": [{"post": "p", "kind": "like", "count": 3, "rows": 3}]}


def raw_file(data, account, stamp, runs=()):
    path = data / "raw" / str(account) / f"{stamp}Z-upload.json.gz"
    path.parent.mkdir(parents=True, exist_ok=True)
    with gzip.open(path, "wt", encoding="utf-8") as f:
        f.writelines(json.dumps({"start_time": ts}) + "\n" for ts in runs)


@pytest.fixture
def site(tmp_path):
    demand = demand_file(tmp_path)
    stats, acts = stats_files()
    files = {"users/_stats.json.gz": stats, "users/_stats_acts.json.gz": acts,
             "users/_index.json.gz": index_file(), "users/_hall.json.gz": hall_file(),
             "users/_op-runs.json.gz": op_file(), "users/_showcase.json.gz": showcase_file(),
             "users/_fight-demand.json.gz": demand, "mod/v1/pack.json.gz": pack_file(demand),
             "votes.json": VOTES}
    for slug, account in ACCOUNTS.items():
        files[f"users/{slug}/_seeds.json.gz"] = seeds_file(slug)
        files[f"users/{slug}/_coop.json.gz"] = coop_file(slug)
        raw_file(tmp_path, account, "20231101T000000")
    for name, value in files.items():
        write(tmp_path / name, value)
    listing(tmp_path)
    os.utime(tmp_path / "users" / "_stats.json.gz", (T, T))
    return tmp_path


def check(data, name, who_=None):
    """(n, bad, unjudged) of one rule, each call with players nothing is cached on."""
    rule = RULES[name]
    made = who_ or players(data)
    partials = {slug: rule.partial(p) for slug, p in made.items()} if rule.partial else {}
    return rule.finish(data, partials)


def failing(data, names=RULES, who_=players):
    return {name for name in names if check(data, name, who_(data))[1]}


# -- Tests ---------------------------------------------------------------------

# modded_content reads the players' records and uploads, not a published file: infra/tests/test_modded.py plants it.
def test_the_made_up_site_passes_all_thirteen_rules(site):
    assert len(RULES) == 13
    for name in RULES:
        n, bad, unjudged = check(site, name)
        assert (name, bad, unjudged) == (name, [], []) and n > 0


def test_the_made_up_ruler_is_what_the_runs_say(site):
    demand = read(site / "users" / "_fight-demand.json.gz")
    tier = demand["encounters"]["ENCOUNTER.E0"]["tiers"][1]
    assert (tier["turns"], tier["taken"], tier["n"]) == (4.25, 15, 4)
    assert demand["ratings"][CHAR]["1"][3] == 1  # one OP run


def at(*path):
    def find(doc):
        for key in path:
            doc = doc[key]
        return doc
    return find


def put(path, key, value):
    return lambda doc: at(*path)(doc).__setitem__(key, value)


def drop(path, key):
    return lambda doc: at(*path)(doc).__delitem__(key)


def add(path, value):
    return lambda doc: at(*path)(doc).append(value)


def swap(*path):
    def change(doc):
        rows = at(*path)(doc)
        rows[0], rows[1] = rows[1], rows[0]
    return change


STATS, ACTS = "users/_stats.json.gz", "users/_stats_acts.json.gz"
INDEX, HALL, OP = "users/_index.json.gz", "users/_hall.json.gz", "users/_op-runs.json.gz"
SHOW, DEMAND, PACK = "users/_showcase.json.gz", "users/_fight-demand.json.gz", "mod/v1/pack.json.gz"
SEEDS, COOP, VOTE = "users/ann/_seeds.json.gz", "users/ann/_coop.json.gz", "votes.json"
ACT = ("solo", "actPicks", "2", "picks", CHAR)
EVENT = ("solo", "picks", CHAR, "events", "EVENT.E")
LINK = ("runs", str(E_ANN))

MISTAKES = [
    *[("player_list", f"wrong {key}", INDEX, put(("players", 0), key, 7))
      for key in ("runs", "wins", "a10", "low", "dread", "last")],
    ("player_list", "wrong character", INDEX, put(("players", 0, "chars"), CHAR, [9, 0])),
    ("player_list", "missing entry", INDEX, drop(("players",), 1)),
    ("player_list", "extra entry", INDEX, add(("players",), {"slug": "nobody", "runs": 1})),
    ("act_totals", "wrong number", ACTS, put((*ACT, "cards"), "CARD.X", [3, 4, 0, 0, 4, 0, 0, 0])),
    ("act_totals", "missing entry", ACTS, drop(ACT, "cards")),
    ("act_totals", "wrong shop offers", ACTS, put((*ACT, "cards"), "CARD.X", [4, 4, 0, 0, 4, 0, 0, 0, 1, 0])),
    ("act_totals", "extra entry", ACTS, put((*ACT, "cards"), "CARD.Y", [1, 0, 0, 0, 1])),
    ("card_since", "wrong number", STATS, put(("solo", "picks", CHAR), "cardsSince", {"CARD.X": [4, 3, 0, 0, 4]})),
    ("card_since", "missing entry", STATS, drop(("solo", "picks", CHAR), "cardsSince")),
    ("card_since", "extra entry", ACTS, put((*ACT, "cardsSince"), "CARD.Y", [1, 0, 0, 0, 1])),
    ("event_totals", "wrong number", STATS, put(EVENT, "v", 5)),
    ("event_totals", "missing entry", STATS, drop((*EVENT, "o"), "OPT")),
    ("event_totals", "extra entry", STATS, put((*EVENT, "o"), "OTHER", [1, 0])),
    *[("hall", f"wrong {key}", HALL, put(("feats", key, 0), "n", 999)) for key, _, _ in sf.FEATS],
    ("hall", "order", HALL, swap("feats", "damage")),
    ("hall", "missing entry", HALL, drop(("feats", "damage"), 0)),
    ("hall", "extra entry", HALL, add(("feats", "damage"), who("ann", E_ANN, n=1))),
    ("hall", "split view", HALL, drop(("views", "solo", "standard", "fastest"), 0)),
    ("hall", "flawless", HALL, add(("flawless",), who("ann", B))),
    ("hall", "streak", HALL, put(("streaks", "a10", "solo", 0), "n", 3)),
    ("hall", "streak order", HALL, swap("streaks", "a10", "solo")),
    ("hall", "multiplayer streak", HALL, put(("streaks", "a10"), "multi", [who("ann", E_ANN, n=2)])),
    ("hall", "dread streak", HALL, put(("streaks",), "dread", {"solo": [{"slug": "ann", "ts": A, "n": 2}]})),
    ("hall", "all characters multi", HALL, put(("a10_by",), "multi", [{"slug": "ann"}])),
    ("hall", "all characters", HALL, drop(("a10",), 0)),
    ("hall", "all characters solo", HALL, drop(("a10_by", "solo"), 0)),
    ("op_runs", "wrong deck", OP, put(("runs", 0), "deck", [["CARD.X", 1]])),
    ("op_runs", "wrong record", OP, put(("runs", 0, "rec", "blockInTurn"), "n", 41)),
    ("op_runs", "missing entry", OP, drop(("runs",), 0)),
    ("op_runs", "extra entry", OP, add(("runs",), {**op_file()["runs"][0], "ts": B})),
    ("op_runs", "listed twice", OP, add(("runs",), op_file()["runs"][0])),
    *[("showcase", f"missing {tab}", SHOW, drop((tab,), 0)) for tab in ("op", "boss_no_damage", "held", "hit", "deck")],
    ("showcase", "wrong number", SHOW, put(("held", 0), "n", 8)),
    ("showcase", "order", SHOW, swap("deck")),
    ("showcase", "extra entry", SHOW, add(("op",), showcase_file()["deck"][0])),
    ("showcase", "split", SHOW, drop(("modes", "solo", "hit"), 0)),
    ("fight_lines", "wrong rating", DEMAND, put(("ratings", CHAR, "1"), 3, 2)),
    ("fight_lines", "missing entry", DEMAND, drop(("ratings",), CHAR)),
    ("fight_lines", "extra entry", DEMAND, put(("ratings",), "SILENT", {"1": [0, 1, 0, 0]})),
    ("mod_pack", "wrong lane count", PACK, put(("lanes", "solo", "chars"), CHAR, [4, 3])),
    ("mod_pack", "missing entry", PACK, drop(("lanes", "solo", "picks", CHAR), "relics")),
    ("mod_pack", "extra entry", PACK, put(("lanes", "solo", "cards"), "CARD.Y", [1, 0])),
    ("mod_pack", "wrong event", PACK, put(("lanes", "solo", "events", "EVENT.E"), "v", 3)),
    ("mod_pack", "wrong ruler", PACK, put(("ruler", "encounters", "ENCOUNTER.E0", "tiers", 1), "turns", 4)),
    *[("seed_file", f"wrong {key}", SEEDS, put(("runs", 0), key, value)) for key, value in
      (("s", "OTHER"), ("c", "SILENT"), ("w", 0), ("a", 9), ("b", "v0.1.0"), ("p", True), ("m", "daily"),
       ("x", [{"id": "mod"}]), ("o", {}), ("r", {}), ("g", {"CARD.G": []}))],
    ("seed_file", "missing entry", SEEDS, drop(("runs",), 0)),
    ("seed_file", "extra entry", SEEDS, add(("runs",), {"t": T + 50})),
    ("seed_file", "listed twice", SEEDS, add(("runs",), seeds_file("ann")["runs"][0])),
    ("coop_links", "wrong seat", COOP, put(LINK, "i", 1)),
    ("coop_links", "wrong partner seat", COOP, put((*LINK, "with", 0), "i", 0)),
    ("coop_links", "missing partner", COOP, drop((*LINK, "with"), 0)),
    ("coop_links", "missing entry", COOP, drop(("runs",), str(E_ANN))),
    ("coop_links", "extra entry", COOP, put(("runs",), str(A), {"i": 0, "with": []})),
    ("votes", "drifted plus count", VOTE, put(("feedback", 0), "plus_count", 3)),
    ("votes", "drifted reply count", VOTE, put(("feedback", 0), "reply_count", 0)),
    ("votes", "drifted reaction", VOTE, put(("reactions", 0), "count", 4)),
]


class Any(frozenset):
    """Every ID and build: the made-up site's IDs are all "real"."""
    def __contains__(self, item):
        return True


ANY_ID = Any()


@pytest.fixture(autouse=True)
def made_up_content(monkeypatch):
    monkeypatch.setattr(sf, "_real_content", lambda: (ANY_ID, ANY_ID))


def plant(data, name, change):
    doc = read(data / name)
    doc = json.loads(json.dumps(doc))  # no list is shared between two places
    change(doc)
    write(data / name, doc)


@pytest.mark.parametrize("rule, what, name, change", MISTAKES, ids=[f"{m[0]}-{m[1]}" for m in MISTAKES])
def test_a_planted_mistake_fails_its_rule_alone(site, rule, what, name, change):
    plant(site, name, change)
    assert failing(site) == {rule}


def test_every_rule_has_a_planted_mistake():
    assert {m[0] for m in MISTAKES} == set(RULES) - {"modded_content"}


def test_votes_without_the_counted_rows_is_skipped(site):
    (site / "votes.json").unlink()
    assert isinstance(check(site, "votes"), base.Skipped)


def listing(data, rewritten=(), uploaded=()):
    """listing.json where the named profiles changed, and the named accounts uploaded, after the build."""
    keys = {path: AT for path, _ in sf.NIGHTLY.values()}
    for slug, account in ACCOUNTS.items():
        when = AT + 1 if slug in rewritten else T
        keys[f"users/{slug}.json.gz"] = keys[f"users/{slug}/2023-11.json.gz"] = when
        keys[f"raw/{account}/upload.json.gz"] = AT + 1 if slug in uploaded else T
    write(data / "listing.json", keys)


def test_a_mistake_in_a_file_built_minutes_after_a_rebuild_fails(site):
    keys = {path: AT for path, _ in sf.NIGHTLY.values()}
    keys |= {f"users/{slug}.json.gz": AT - 300 for slug in ACCOUNTS}
    write(site / "listing.json", keys)
    plant(site, SHOW, put(("held", 0), "n", 8))
    assert not sf.built_before_data(site, "showcase")
    assert failing(site) == {"showcase"}


def test_a_run_uploaded_after_the_build_is_left_out(site):
    new = T + 200

    def later(data):
        made = players(data)
        made["ann"].pubs[new] = {**solo_pub(new, 99), "seed": f"SEED{new}"}
        made["ann"].docs[new], made["ann"].seats[new] = solo_doc("ann", new, 2, 0), 0
        return made

    raw_file(site, ACCOUNTS["ann"], "20231115T120000", [new])
    listing(site, rewritten=["ann"], uploaded=["ann"])
    assert not sf.built_before_data(site, "hall")
    assert failing(site, NIGHTLY, later) == set()


@pytest.mark.parametrize("name", [*NIGHTLY, "player_list", "act_totals", "event_totals", "seed_file"])
def test_a_removed_run_is_not_judged(site, name):
    def removed(data):
        made = players(data)
        del made["ann"].docs[B]
        return made

    n, bad, unjudged = check(site, name, removed(site))
    assert bad == []
    if name != "op_runs":  # B is no OP run, so no tile depends on it
        assert unjudged


def rebuilt_by_listing(data):
    listing(data, rewritten=["ann", "bob"])


@pytest.mark.parametrize("rule, name, change", [
    ("hall", HALL, put(("feats", "damage", 0), "n", 999)),
    ("op_runs", OP, put(("runs", 0), "asc", 9)),
    ("showcase", SHOW, put(("held", 0), "n", 8)),
    ("fight_lines", DEMAND, put(("ratings", CHAR, "1"), 3, 2)),
    ("mod_pack", PACK, put(("lanes", "solo", "chars"), CHAR, [4, 3])),
])
def test_a_file_older_than_a_rebuild_is_returned_as_not_judged(site, rule, name, change):
    plant(site, name, change)
    assert check(site, rule)[1]
    rebuilt_by_listing(site)
    n, bad, unjudged, *unproven = check(site, rule)
    assert bad == [] and unproven and unproven[0]


@pytest.mark.parametrize("newer", ["stats file", "upload stamp"])
def test_without_a_listing_a_mistake_is_not_excused_as_built_before_a_rebuild(site, newer):
    """A copy without listing.json whose file and upload times are later than the build."""
    plant(site, PACK, put(("ruler", "encounters", "ENCOUNTER.E0", "tiers", 1), "turns", 4))
    (site / "listing.json").unlink()
    if newer == "stats file":
        os.utime(site / "users" / "_stats.json.gz", (AT, AT))
    else:
        raw_file(site, ACCOUNTS["bob"], "20231115T120000")
    with pytest.raises(sf.NoListing):
        check(site, "mod_pack")


def test_a_rebuild_read_off_the_listing_is_named(site):
    plant(site, PACK, put(("ruler", "encounters", "ENCOUNTER.E0", "tiers", 1), "turns", 4))
    rebuilt_by_listing(site)
    assert check(site, "mod_pack")[1] == []
    assert len(check(site, "mod_pack")[3]) == 1


def test_uploads_alone_are_no_rebuild(site):
    listing(site, rewritten=["ann"], uploaded=["ann"])
    plant(site, HALL, put(("feats", "damage", 2), "n", 999))  # bob's row: not left out
    assert check(site, "hall")[1]


def without(ts, slug="ann"):
    def made(data):
        out = players(data)
        del out[slug].docs[ts]
        return out
    return made


@pytest.mark.parametrize("rule, name, change", [
    ("mod_pack", PACK, put(("lanes", "solo", "chars"), CHAR, [999, 4])),
    ("mod_pack", PACK, put(("lanes", "solo", "cards"), "CARD.X", [999, 4])),
    ("mod_pack", PACK, put(("lanes", "solo", "cards"), "CARD.Y", [1, 0])),
    ("mod_pack", PACK, put(("lanes", "multi", "chars"), CHAR, [3, 0])),
    ("fight_lines", DEMAND, put(("ratings", CHAR, "1"), 3, 999)),
    ("fight_lines", DEMAND, put(("encounters", "ENCOUNTER.E0", "tiers", 1), "turns", 999)),
    ("fight_lines", DEMAND, put(("cuts", "run", "guard"), 0, 999)),
])
def test_a_run_without_its_file_excuses_only_what_it_could_explain(site, rule, name, change):
    assert check(site, rule, without(B)(site))[1] == []
    plant(site, name, change)
    assert check(site, rule, without(B)(site))[1]


def set_aside(data, stamp):
    """A listing naming an upload of ann's that the data folder does not hold."""
    listing(data)
    keys = read(data / "listing.json")
    keys[f"raw/{ACCOUNTS['ann']}/{stamp}Z-upload.json.gz"] = T
    write(data / "listing.json", keys)


@pytest.mark.parametrize("rule", ["mod_pack", "fight_lines"])
def test_a_run_set_aside_after_the_build_excuses_nothing(site, rule):
    """B's figures are in the published files, so B being too new for them must fail, not excuse."""
    set_aside(site, "20231114T000000")
    assert check(site, rule, without(B)(site))[1] == []
    set_aside(site, "20231115T120000")
    assert check(site, rule, without(B)(site))[1]


def test_a_run_from_before_the_build_is_not_late_because_its_player_uploaded_since(site):
    raw_file(site, ACCOUNTS["ann"], "20231101T000000", [A, B, E_ANN])
    raw_file(site, ACCOUNTS["ann"], "20231115T120000", [T + 200])
    listing(site, rewritten=["ann"], uploaded=["ann"])
    made = players(site)
    assert [sf.facts(made["ann"])[ts]["left"] for ts in (A, B)] == [set(), set()]
    plant(site, PACK, put(("lanes", "solo", "chars"), CHAR, [4, 3]))
    assert check(site, "mod_pack")[1]


@pytest.mark.parametrize("rule, name, change", [
    ("act_totals", ACTS, put((*ACT, "cards"), "CARD.X", [999, 4, 0, 0, 4, 0, 0, 0])),
    ("act_totals", ACTS, put((*ACT, "cards"), "CARD.X", [1, 1, 0, 0, 1, 0, 0, 0])),
    ("card_since", STATS, put(("solo", "picks", CHAR), "cardsSince", {"CARD.X": [999, 4, 0, 0, 4]})),
    ("event_totals", STATS, put(EVENT, "v", 999)),
    ("event_totals", STATS, put(EVENT, "v", 2)),
    ("player_list", INDEX, put(("players", 0), "runs", 999)),
    ("player_list", INDEX, put(("players", 0), "runs", 1)),
    ("player_list", INDEX, put(("players", 0), "wins", 999)),
    ("player_list", INDEX, put(("players", 0), "a10", 0)),
    ("player_list", INDEX, put(("players", 0), "last", E_ANN + 1)),
    ("player_list", INDEX, put(("players", 0), "chars", {CHAR: [9, 0]})),
    ("player_list", INDEX, put(("players", 0), "chars", {CHAR: [10, 1]})),
])
def test_totals_excuse_only_what_a_run_without_its_file_could_explain(site, rule, name, change):
    assert check(site, rule, without(B)(site))[1] == []
    plant(site, name, change)
    assert check(site, rule, without(B)(site))[1]


@pytest.mark.parametrize("rule", ["act_totals", "card_since", "event_totals", "player_list"])
def test_a_total_missing_the_run_without_its_file_is_not_judged(site, rule):
    """The published files hold B and the recount does not, or the other way round: both are possible."""
    n, bad, unjudged = check(site, rule, without(B)(site))
    assert bad == [] and unjudged


def test_a_record_replaced_by_a_set_aside_upload_is_left_out(site):
    plant(site, PACK, put(("lanes", "solo", "chars"), CHAR, [3, 2]))  # not what ann's record now says
    set_aside(site, "20231115T120000")
    assert check(site, "mod_pack")[1]
    listing(site, rewritten=["ann"])
    keys = read(site / "listing.json")
    name = f"raw/{ACCOUNTS['ann']}/20231115T120000Z-upload.json.gz"
    keys[name] = AT
    write(site / "listing.json", keys)
    write(site / "aside.json", {name: [A, B, E_ANN]})
    n, bad, unjudged = check(site, "mod_pack")
    assert bad == [] and unjudged
    plant(site, PACK, put(("lanes", "solo", "chars"), CHAR, [999, 2]))
    assert check(site, "mod_pack")[1]


def ruler_of(encounter, value, left=False, coop=False):
    x = [None] * 9
    x[sf.ENC] = encounter
    return {"fights": [tuple(x)], "left": left, "coop": coop, "v": value}


def toy_ruler(monkeypatch, published, partials):
    """fight_lines_finish over a ruler that only adds up each run's value."""
    def lines(runs):
        total = {e: {"n": sum(r["v"] for r in runs if r["fights"][0][sf.ENC] == e)} for e in ("E", "F")}
        return {"encounters": total, "cuts": {"run": sum(r["v"] for r in runs)}, "ratings": {}}

    monkeypatch.setattr(sf, "demand_lines", lines)
    monkeypatch.setattr(sf, "load", lambda data, name: published)
    return sf.fight_lines_finish(None, partials)


def test_a_mix_of_late_runs_excuses_only_their_encounters(monkeypatch):
    runs = [ruler_of("E", 10), ruler_of("F", 5), *(ruler_of("E", v, left=True) for v in (1, 2, 4))]
    part = {"ann": {"runs": runs, "missing": []}}

    def judged(e, f=5):
        published = {"encounters": {"E": {"n": e}, "F": {"n": f}}, "cuts": {"run": 15}, "ratings": {}}
        _, bad, unjudged = toy_ruler(monkeypatch, published, part)
        return [field for field, _, _ in bad], unjudged

    bad, unjudged = judged(13)
    assert bad == [] and "mixes of them are not tried" in unjudged[0]
    assert judged(18)[0] == ["encounters.E.n"]
    assert judged(9)[0] == ["encounters.E.n"]
    assert judged(13, f=6)[0] == ["encounters.F.n"]


def test_a_run_that_cannot_be_rebuilt_leaves_the_cuts_unjudged(monkeypatch):
    published = {"encounters": {"E": {"n": 10}, "F": {"n": 0}}, "cuts": {"run": 17}, "ratings": {}}
    runs = [ruler_of("E", 10)]
    _, bad, unjudged = toy_ruler(monkeypatch, published,
                                 {"ann": {"runs": runs, "missing": [ruler_of("E", 7, coop=True)]}})
    assert bad == [] and "cannot be rebuilt" in unjudged[0]
    _, bad, _ = toy_ruler(monkeypatch, published, {"ann": {"runs": runs, "missing": []}})
    assert [field for field, _, _ in bad] == ["cuts.run"]


def test_a_reward_screens_row_at_a_shop_is_neither_bought_nor_on_the_shelf():
    rows = [{"floor": 2, "type": "shop", "picked": True}, {"floor": 2, "type": "shop", "picked": False},
            {"floor": 2, "type": "shop", "picked": True, "reward": True},
            {"floor": 2, "type": "shop", "picked": False, "reward": True}]
    pub = {"won": True, "cardsOffered": {"CARD.X": rows}}
    slots = [q for _, _, q in sf.offer_slots(pub, "cards", True)]
    # [2] bought, [3] won buying, [8] shelf offers, [9] wins left on the shelf
    assert [(q[2], q[3], q[8], q[9]) for q in slots] == [(1, 1, 1, 0), (0, 0, 1, 1), (0, 0, 0, 0), (0, 0, 0, 0)]


def test_a_showcase_hit_counted_as_the_old_rule_did_fails(site):
    assert check(site, "showcase")[1] == []
    plant(site, SHOW, put(("hit", 0), "n", 4))  # own HP damage only
    assert check(site, "showcase")[1]


def test_the_showcase_hit_is_read_from_a_run_the_check_has_released():
    run = log_of_a()
    run.release(types.SimpleNamespace(unpack=log_events))
    assert sf.log_peaks(run, False) == (7, 9)


def with_new_run(stamp):
    """The site's players with one more run of ann's, first uploaded at `stamp`."""
    new = T + 200

    def made(data):
        raw_file(data, ACCOUNTS["ann"], stamp, [new])
        out = players(data)
        out["ann"].pubs[new] = solo_pub(new, 99)
        out["ann"].docs[new], out["ann"].seats[new] = solo_doc("ann", new, 9, 50), 0
        return out
    return made


def ruler_with(data, made):
    runs = [run for p in made(data).values() for f in sf.facts(p).values() if (run := sf.bench_run(f))]
    write(data / DEMAND, sf.demand_lines(sorted(runs, key=lambda r: r["fights"][0][sf.TURNS])))


def test_a_run_first_uploaded_just_after_the_build_cannot_be_in_the_fight_averages(site):
    made = with_new_run("20231115T010100")  # a minute after AT
    assert check(site, "fight_lines", made(site))[1] == []
    ruler_with(site, made)
    assert check(site, "fight_lines", made(site))[1]


def test_a_run_first_uploaded_while_the_file_was_built_may_be_in_it_or_not(site):
    made = with_new_run("20231115T005000")  # ten minutes before AT
    assert check(site, "fight_lines", made(site))[1] == []
    ruler_with(site, made)
    assert check(site, "fight_lines", made(site))[1] == []


def test_a_later_upload_or_a_set_aside_one_leaves_older_runs_firm(site):
    raw_file(site, ACCOUNTS["ann"], "20231101T000000", [A, B, E_ANN])
    raw_file(site, ACCOUNTS["ann"], "20231115T120000", [A, B])  # uploaded again after the build
    listing(site, rewritten=["ann"])
    keys = read(site / "listing.json")
    keys[f"raw/{ACCOUNTS['ann']}/20231115T130000Z-upload.json.gz"] = AT  # set aside, runs not named
    write(site / "listing.json", keys)
    made = players(site)
    assert [sf.facts(made["ann"])[ts]["left"] - {"hall", "op", "showcase", "pack"} for ts in (A, B)] == [set(), set()]
    assert check(site, "fight_lines")[1] == []
    plant(site, DEMAND, put(("ratings", CHAR, "1"), 3, 999))
    assert check(site, "fight_lines")[1]


@pytest.mark.parametrize("rule", NIGHTLY)
def test_a_folder_without_listing_json_fails_the_nightly_rules(site, rule):
    (site / "listing.json").unlink()
    with pytest.raises(sf.NoListing):
        check(site, rule)
    assert check(site, "player_list")[1] == []


def test_a_whole_site_reason_says_how_many_rows_it_stands_for():
    assert sf.unsure_note(3, "rows")[0].rows == 3 and sf.unsure_note(0) == []


def test_a_row_kept_as_published_is_not_counted_as_passed():
    assert [sf.counted_rows([1, 2, 3], 1), sf.counted_rows([], 0), sf.counted_rows([1], 1)] == [2, 1, 0]


def party_without_the_uploader(ts):
    """A won co-op run file on ann's profile that names neither her nor bob."""
    doc = solo_doc("ann", ts, 3, 20)
    doc["players"] = [{**doc["players"][0], "id": i} for i in (1, 2)]
    for act, points in enumerate(doc["map_point_history"]):
        for point in points:
            point["player_stats"] *= 2
            for room in point["rooms"]:
                room["model_id"] += "_PARTY"
    return doc


def test_a_co_op_run_file_that_does_not_name_the_uploader_still_counts_in_the_fight_averages(site):
    docs = {ts: party_without_the_uploader(ts) for ts in range(T + 300, T + 305)}

    def made(data):
        out = players(data)
        for ts, doc in docs.items():
            out["ann"].pubs[ts] = {"ts": ts, "floor": 6, "char": CHAR, "mp": True, "mode": "standard"}
            out["ann"].docs[ts], out["ann"].seats[ts] = doc, None
        return out

    runs = [run for p in players(site).values() for f in sf.facts(p).values() if (run := sf.bench_run(f))]
    runs += [sf.bench_run({"doc": d, "assisted": False, "mp": True, "asc": 10, "build": BUILD,
                           "nodes": sf.nodes_of(d)}) for d in docs.values()]
    write(site / DEMAND, sf.demand_lines(runs))
    _, bad, unjudged = check(site, "fight_lines", made(site))
    assert (bad, unjudged) == ([], [])
    plant(site, DEMAND, put(("encounters", "ENCOUNTER.E0_PARTY", "tiers", 1, "coop"), "n", 7))
    assert [field for field, *_ in check(site, "fight_lines", made(site))[1]] == [
        "encounters.ENCOUNTER.E0_PARTY.tiers.1.coop.n"]


def test_a_fight_inside_an_event_is_rebuilt_from_the_record_under_its_encounter():
    row = {"act": 2, "floor": 4, "enc": "EVENT.E", "fight": "ENCOUNTER.E0", "turns": 3, "dmg": 9}
    run = sf.gone_fights({"assisted": False, "pub": {"mode": "standard", "floor": 6, "timeline": [row]}})
    assert [fight[sf.ENC] for fight in run["fights"]] == ["ENCOUNTER.E0"]



def test_a_pet_hit_between_the_enemies_turn_end_and_the_next_turn_belongs_to_the_ended_turn():
    """The game raises the turn number only after the enemies' end-of-turn effects (CombatManager
    EndEnemyTurn, then SwitchSides), so the turn is 20 + 15, not 15 + 8."""
    hit = {"t": "Nibbit", "targetId": 5, "enemy": True, "ovk": 0}
    mine = lambda n: ("hit", {**hit, "by": "P", "total": n, "unb": n})
    events = [("fight0", {"enc": "ENCOUNTER.E0"}), ("turn0", {"turn": 1, "energy": 3}), mine(20),
              ("side1", {"side": "Player"}), ("side0", {"side": "Enemy", "turn": 1}),
              ("side1", {"side": "Enemy"}),
              ("hit", {**hit, "by": "Osty", "petOwnerSlot": 0, "total": 15, "unb": 15}),
              ("side0", {"side": "Player", "turn": 2}), ("turn0", {"turn": 2, "energy": 3}), mine(8),
              ("fight1", {})]
    events = [{"q": q, "t": 1, "f": 0, "k": k, "a": a} for q, (k, a) in enumerate(events)]
    doc = solo_doc("ann", A, 2, 0)
    run = cp.Run({}, doc, 0, cp.facts_of(events, 0, doc, doc), None, parser=cp.PEAK_PARSER, raw_log=events)
    assert sf.log_peak_damage(run) == 35


def uploads(data, stamp, docs):
    path = data / "raw" / str(ACCOUNTS["ann"]) / f"{stamp}Z-upload.json.gz"
    with gzip.open(path, "wt", encoding="utf-8") as f:
        f.writelines(json.dumps({**doc, "start_time": ts}) + "\n" for ts, doc in docs.items())


@pytest.mark.parametrize("turns, judged", [(9, False), (2, True)])
def test_a_run_uploaded_again_with_a_corrected_fight_is_not_judged(site, turns, judged):
    """The file was built from the first copy. The run file read now is the corrected one."""
    uploads(site, "20231101T000000", {A: solo_doc("ann", A, 2, 0)})
    uploads(site, "20231115T120000", {A: solo_doc("ann", A, turns, 0)})
    listing(site, rewritten=["ann"])

    def made(data):
        out = players(data)
        out["ann"].docs[A] = solo_doc("ann", A, turns, 0)
        return out

    _, bad, unjudged = check(site, "fight_lines", made(site))
    assert bad == [] and bool(unjudged) != judged
    plant(site, DEMAND, put(("encounters",), "ENCOUNTER.ZZZ", {"many": False}))
    assert [field for field, *_ in check(site, "fight_lines", made(site))[1]] == ["encounters.ENCOUNTER.ZZZ.many"]


@pytest.mark.parametrize("rule", ["mod_pack", "fight_lines"])
def test_a_set_aside_upload_of_other_runs_leaves_a_removed_run_as_old_as_it_was(site, rule):
    set_aside(site, "20231115T120000")
    assert check(site, rule, without(B)(site))[1]  # nothing says which runs it holds
    write(site / "aside.json", {f"raw/{ACCOUNTS['ann']}/20231115T120000Z-upload.json.gz": [T + 900]})
    assert check(site, rule, without(B)(site))[1] == []


def test_an_all_character_row_kept_for_a_removed_run_is_not_counted_as_passed(site):
    def made(data):
        out = players(data)
        del out["ann"].docs[A], out["ann"].docs[B]
        return out

    n, bad, unjudged = check(site, "hall", made(site))
    assert bad == []
    for path, key in ((("a10",), 0), (("a10_by", "solo"), 0)):
        plant(site, HALL, drop(path, key))
    without_rows = check(site, "hall", made(site))
    assert without_rows[1] == [] and without_rows[0] == n
    assert unjudged[0].rows == without_rows[2][0].rows + 2


# Floats leave a guard or pace one step off the cut it sits exactly on; neither side of it counts.
ON_CUT = {"guard": [0.764, 3.4], "pace": [0.874, 1.196]}


@pytest.mark.parametrize("guard", [(0.1 + 0.2 + 2.1) + 1, (147.98 + 1) / 195])
def test_guard_exactly_on_a_cut_is_mid(guard):
    assert guard not in ON_CUT["guard"]
    assert sf.band(guard, ON_CUT["guard"]) == "meeting"
    assert sf.verdict(1.0, guard, ON_CUT) == "meeting"


def test_pace_exactly_on_the_fast_cut_does_not_lift_a_mid():
    assert 23.92 / 20 > 1.196
    assert sf.verdict(23.92 / 20, 1.5, ON_CUT) == "meeting"
