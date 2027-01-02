"""The run-file rules on a made-up run: it passes all of them, and one changed figure fails one rule."""
import copy
from dataclasses import replace

import pytest

import check_published as cp
import run as parser
from number_checks import base, registry, run_file as rf

RULES = {r.name: r for r in rf.RULES}
PER_RUN = [r.name for r in rf.RULES if r.fn]
STRIKE, DEFEND, BASH = "CARD.STRIKE_IRONCLAD", "CARD.DEFEND_IRONCLAD", "CARD.BASH"
COLORLESS = sorted(rf.colorless_cards())[0]
EVENT = "EVENT.TEA_HOUSE"


def card(name, floor=1, **more):
    return {"id": name, "floor_added_to_deck": floor, **more}


def choice(name, picked):
    return {"choice": name, "was_picked": picked}


def offered(name, picked):
    return {"card": {"id": name}, "was_picked": picked}


def stats(hp, **more):
    return {"current_hp": hp, "max_hp": 80, "damage_taken": 80 - hp, "hp_healed": 2, "gold_gained": 10,
            "current_gold": 100 + hp, **more}


def seat_stats():
    """One player's record on each of the eight floors."""
    return [
        stats(80, ancient_choice=[{"TextKey": "ALPHA", "title": {"key": "ALPHA.title"}, "was_chosen": True},
                                  {"TextKey": "BETA", "title": {"key": "BETA.title"}, "was_chosen": False}],
              relic_choices=[choice("RELIC.ALPHA", True), choice("RELIC.BETA", False)]),
        stats(70, card_choices=[offered("CARD.REWARD", True), offered("CARD.PASSED", False)],
              cards_gained=[{"id": "CARD.REWARD"}],
              potion_choices=[choice("POTION.TAKEN", True), choice("POTION.LEFT", False)]),
        stats(70, card_choices=[offered("CARD.SHELF", False)],
              cards_gained=[{"id": "CARD.BOUGHT"}, {"id": COLORLESS}], bought_colorless=[COLORLESS],
              bought_relics=["RELIC.SOLD"], bought_potions=["POTION.SOLD"],
              relic_choices=[choice("RELIC.SOLD", True), choice("RELIC.UNSOLD", False)],
              potion_choices=[choice("POTION.SOLD", True), choice("POTION.UNSOLD", False)],
              cards_removed=[card(DEFEND)]),
        stats(75, rest_site_choices=["SMITH"], upgraded_cards=[BASH]),
        stats(60, cards_gained=[{"id": "CARD.GIFT"}], max_hp_gained=4,
              cards_transformed=[{"original_card": card(STRIKE), "final_card": {"id": "CARD.NEW"}}],
              relics_removed=["RELIC.START"],
              event_choices=[{"title": {"key": "TEA_HOUSE.pages.INITIAL.options.SIT.title"}},
                             {"title": {"key": "TEA_HOUSE.pages.SECOND.options.GO.title"}}]),
        stats(50, relic_choices=[choice("RELIC.ELITE", True)]),
        stats(40),
        stats(30),
    ]


def room(kind, model, **more):
    return {"room_type": kind, "model_id": model, **more}


def fought(kind, model, turns):
    return room(kind, model, monster_ids=["MONSTER.X"], turns_taken=turns)


NODES = [
    ("ancient", [room("event", "EVENT.NEOW")]),
    ("monster", [fought("monster", "ENCOUNTER.SLUGS", 4)]),
    ("shop", [room("shop", "")]),
    ("rest_site", [room("rest_site", "")]),
    ("unknown", [room("event", EVENT), fought("monster", "ENCOUNTER.THIEVES", 3)]),
    ("elite", [fought("elite", "ENCOUNTER.KNIGHTS", 5)]),
    ("boss", [fought("boss", "ENCOUNTER.QUEEN", 6)]),
    ("boss", [fought("boss", "ENCOUNTER.DOOR", 7)]),
]


def game(players=1):
    history = [{"map_point_type": kind, "rooms": copy.deepcopy(rooms), "player_stats": [seat_stats()[n] for _ in range(players)]}
               for n, (kind, rooms) in enumerate(NODES)]
    person = {"character": "CHARACTER.IRONCLAD",
              "deck": [card(STRIKE), card(DEFEND), card(BASH, enchantment={"id": "ENCHANTMENT.SHARP", "amount": 2},
                                                       props={"ints": [{"name": "Count", "value": 3}]}),
                       card("CARD.REWARD", 2), card("CARD.LATE", 7)],
              "relics": [{"id": "RELIC.ALPHA", "floor_added_to_deck": 1},
                         {"id": "RELIC.SOLD", "floor_added_to_deck": 3}],
              "badges": [{"id": "BADGE.ONE", "rarity": "gold"}]}
    doc = {"players": [{**copy.deepcopy(person), "id": i + 1} for i in range(players)],
           "map_point_history": [history[:6], history[6:]], "ascension": 10, "seed": "SEED", "build_id": "v1",
           "game_mode": "standard", "win": True, "was_abandoned": False,
           "killed_by_encounter": "NONE.NONE", "killed_by_event": "NONE.NONE",
           "slay_my_stats_mod": {"maps": [
               {"act": 0, "width": 3, "height": 6,
                "points": [[1, 1, "Monster"], [1, 2, "Shop"], [1, 3, "RestSite"], [1, 4, "Unknown"], [1, 5, "Elite"]],
                "path": [[1, 0], [1, 1], [1, 2], [1, 3], [1, 4], [1, 5]]},
               {"act": 1, "width": 3, "height": 2, "points": [], "path": [[1, 0], [1, 1]],
                "boss": [1, 0], "second_boss": [1, 1],
                "boss_encounter": "ENCOUNTER.QUEEN", "second_boss_encounter": "ENCOUNTER.DOOR"}]}}
    return doc


def row(floor, hp, **more):
    kind, rooms = NODES[floor]
    fight = next((r["model_id"] for r in rooms if r.get("monster_ids")), rooms[0]["model_id"])
    return {"floor": floor, "act": 1 if floor < 6 else 2, "type": kind, "enc": rooms[0]["model_id"],
            "fight": fight if fight != rooms[0]["model_id"] else None,
            "turns": next((r["turns_taken"] for r in rooms if r.get("monster_ids")), 0), "hpKnown": True,
            "hpAfter": hp, "maxHp": 80, "dmg": 80 - hp, "healed": 2, "goldGained": 10, "gold": 100 + hp,
            "cardsRewarded": [], "cardsBought": [], "cardsSkipped": [], "relicsRewarded": [], "potionsRewarded": [],
            "relicsBought": [], "potionsBought": [], "relicsForSale": [], "potionsForSale": [], "restChoice": None,
            "upgradedCards": [], "cardsRemoved": [], "cardPicked": None, "relicPicked": None, **more}


def timeline():
    return [
        row(0, 80, relicsRewarded=["RELIC.ALPHA"], relicsForSale=["RELIC.BETA"], relicPicked="RELIC.ALPHA"),
        row(1, 70, cardsRewarded=["CARD.REWARD"], cardsSkipped=["CARD.PASSED"], cardPicked="CARD.REWARD",
            potionsRewarded=["POTION.TAKEN"]),
        row(2, 70, cardsBought=["CARD.BOUGHT", COLORLESS], cardsSkipped=["CARD.SHELF"], cardPicked="CARD.BOUGHT",
            relicsBought=["RELIC.SOLD"], potionsBought=["POTION.SOLD"], relicPicked="RELIC.SOLD",
            relicsForSale=["RELIC.UNSOLD"], potionsForSale=["POTION.UNSOLD"], cardsRemoved=[DEFEND]),
        row(3, 75, restChoice="SMITH", upgradedCards=[BASH]),
        row(4, 60),
        row(5, 50, relicsRewarded=["RELIC.ELITE"], relicPicked="RELIC.ELITE"),
        row(6, 40),
        row(7, 30),
    ]


def seat_view():
    """What one seat publishes besides its timeline."""
    return {"finalDeck": [{"id": STRIKE, "upgrade": 0}, {"id": DEFEND, "upgrade": 0}, {"id": BASH, "upgrade": 0},
                          {"id": "CARD.REWARD", "upgrade": 0}, {"id": "CARD.LATE", "upgrade": 0}],
            "finalRelics": [{"id": "RELIC.ALPHA"}, {"id": "RELIC.SOLD"}],
            "deckAdded": [1, 1, 1, 2, 7], "relicsAdded": [1, 3],
            "cardsLost": [[DEFEND, 1, 3], [STRIKE, 1, 5]], "relicsLost": [["RELIC.START", 1, 5]]}


def offer(floor, picked):
    kind, rooms = NODES[floor]
    return {"floor": floor, "type": kind, "enc": rooms[0]["model_id"], "picked": picked}


def fight(floor, kind, turns, hp, cards):
    return {"enc": NODES[floor][1][0]["model_id"], "type": kind, "char": "IRONCLAD", "asc": 10, "maxHp": 80,
            "dmg": 80 - hp, "turns": turns, "cards": cards, "strikes": 1, "defends": 1}


def published():
    pub = seat_view()
    pub["finalDeck"][2].update(enchantment={"id": "ENCHANTMENT.SHARP", "amount": 2}, props={"Count": 3})
    pub.update(
        timeline=timeline(), restChoices={"1": {"SMITH": 1}},
        fights=[fight(5, "elite", 5, 50, 4), fight(6, "boss", 6, 40, 4), fight(7, "boss", 7, 30, 5)],
        cards=5, relics=2, strikes=1, defends=1, badges=[{"id": "BADGE.ONE", "rarity": "gold"}],
        end={"abandoned": False, "room_type": "boss", "room_id": "ENCOUNTER.DOOR",
             "killed_by_encounter": None, "killed_by_event": None},
        cardsOffered={"CARD.REWARD": [offer(1, True)], "CARD.PASSED": [offer(1, False)],
                      "CARD.SHELF": [offer(2, False)], "CARD.BOUGHT": [offer(2, True)],
                      COLORLESS: [offer(2, True)]},
        eventCardsGained={"CARD.GIFT": [offer(4, True)]},
        relicsOffered={"RELIC.ALPHA": [offer(0, True)], "RELIC.BETA": [offer(0, False)],
                       "RELIC.SOLD": [offer(2, True)], "RELIC.UNSOLD": [offer(2, False)],
                       "RELIC.ELITE": [offer(5, True)]},
        ancientScreens=[{"floor": 0, "act": 1, "enc": "EVENT.NEOW",
                         "offers": [["RELIC.ALPHA", True], ["RELIC.BETA", False]]}],
        events=[[EVENT, "SIT", sorted(["card-CARD.GIFT", "maxhp-4", "gold_up", "hurt", "transform"]),
                 [["TEA_HOUSE.pages.INITIAL.options.SIT.title", "INITIAL", "SIT"],
                  ["TEA_HOUSE.pages.SECOND.options.GO.title", "SECOND", "SECOND.GO"]]]],
        maps=[{"act": 0, "w": 3, "h": 6, "nodes": game()["slay_my_stats_mod"]["maps"][0]["points"],
               "path": [[1, 0], [1, 1], [1, 2], [1, 3], [1, 4], [1, 5]]},
              {"act": 1, "w": 3, "h": 2, "nodes": [], "path": [[1, 0], [1, 1]], "boss": [1, 0], "boss2": [1, 1],
               "bossEnc": "ENCOUNTER.QUEEN", "boss2Enc": "ENCOUNTER.DOOR"}])
    return pub


def party_published():
    pub = published()
    pub.update(party=["IRONCLAD", "IRONCLAD"], partySlot=0,
               partySeats=[None, {"timeline": timeline(), **seat_view()}])
    # The teammate's timeline carries the HP it entered each floor with; the file has it from the floor before.
    before = None
    for r in pub["partySeats"][1]["timeline"]:
        r["hpBefore"], before = before, r["hpAfter"]
    return pub


GAME = cp.Game(card_types={}, known=frozenset())  # no card data: a shop's cards are counted, not placed


def made_run(pub, doc, parser=cp.CARD_VOID_PARSER):
    return cp.Run(copy.deepcopy(pub), copy.deepcopy(doc), 0, None, GAME, parser=parser)


def judge(name, pub, doc):
    """(failures, unjudged reasons) of one rule."""
    result = RULES[name].fn(made_run(pub, doc))
    return result[1], result[2] if len(result) > 2 else []


def failing(pub, doc):
    return {name: bad for name in PER_RUN if (bad := judge(name, pub, doc)[0])}


def test_the_made_up_run_passes_every_rule():
    for pub, doc in ((published(), game()), (party_published(), game(2))):
        for name in PER_RUN:
            bad, unjudged = judge(name, pub, doc)
            assert (name, bad, unjudged) == (name, [], [])
    for name in PER_RUN:
        items = RULES[name].fn(made_run(party_published(), game(2)))[0]
        assert items > 0, name


# -- one changed figure ------------------------------------------------------

def changed(value):
    if isinstance(value, bool):
        return not value
    if isinstance(value, int):
        return value + 1
    if isinstance(value, str):
        return value + "_X"
    if isinstance(value, list):
        return value + ["CARD.EXTRA"]
    if isinstance(value, dict):
        return {**value, "EXTRA": 1}
    assert value is None
    return "EXTRA"


def plant(pub, path):
    at = pub
    for key in path[:-1]:
        at = at[key]
    last = path[-1]
    at[last] = changed(at.get(last) if isinstance(at, dict) else at[last])


FIGURES = ("floor act type enc fight turns hpKnown hpAfter maxHp dmg healed goldGained gold").split()
ITEMS = ("cardsRewarded cardsBought cardsSkipped relicsRewarded potionsRewarded relicsBought potionsBought "
         "relicsForSale potionsForSale restChoice upgradedCards cardsRemoved cardPicked relicPicked").split()
# The floor on which each list holds something.
WHERE = {"cardsRewarded": 1, "cardsBought": 2, "cardsSkipped": 1, "relicsRewarded": 5, "potionsRewarded": 1,
         "relicsBought": 2, "potionsBought": 2, "relicsForSale": 2, "potionsForSale": 2, "restChoice": 3,
         "upgradedCards": 3, "cardsRemoved": 2, "cardPicked": 1, "relicPicked": 5}

CASES = [("floor_figures", ("timeline", 4, f)) for f in FIGURES]
CASES += [("floor_items", ("timeline", WHERE[f], f)) for f in ITEMS]
CASES += [("floor_items", ("timeline", n, f)) for n, f in ((4, "cardsRewarded"), (1, "cardsBought"),
          (2, "cardsSkipped"), (2, "cardsRewarded"), (2, "relicsRewarded"), (2, "potionsRewarded"),
          (1, "relicsBought"), (1, "potionsBought"), (1, "potionsForSale"), (0, "relicsForSale"))]
CASES += [("floor_items", ("restChoices", "1", "SMITH"))]
CASES += [("fight_rows", ("fights", 1, f)) for f in
          "enc type char asc maxHp dmg turns cards strikes defends".split()]
CASES += [("deck_history", path) for path in (
    ("deckAdded", 3), ("relicsAdded", 1), ("cardsLost", 0, 1), ("cardsLost", 0, 2), ("cardsLost", 0, 0),
    ("relicsLost", 0, 2), ("relicsLost", 0, 1), ("finalDeck", 0, "id"), ("finalRelics", 0, "id"),
    ("finalDeck", 2, "enchantment", "id"), ("finalDeck", 2, "enchantment", "amount"),
    ("finalDeck", 2, "props", "Count"))]
CASES += [("run_counts", path) for path in (
    ("cards",), ("relics",), ("strikes",), ("defends",), ("badges", 0, "id"), ("badges", 0, "rarity"),
    ("end", "abandoned"), ("end", "room_type"), ("end", "room_id"), ("end", "killed_by_encounter"),
    ("end", "killed_by_event"))]
CASES += [("offers", (table, name, 0, f)) for table, name in
          (("cardsOffered", "CARD.REWARD"), ("eventCardsGained", "CARD.GIFT"), ("relicsOffered", "RELIC.ELITE"))
          for f in ("floor", "type", "enc", "picked") if (table, f) != ("eventCardsGained", "picked")]
CASES += [("offers", ("cardsOffered", "CARD.SHELF", 0, "picked")),
          ("offers", ("cardsOffered", "CARD.BOUGHT", 0, "picked")),
          ("offers", ("relicsOffered", "RELIC.BETA", 0, "picked")),
          ("offers", ("relicsOffered", "RELIC.UNSOLD", 0, "picked"))]
CASES += [("offers", ("ancientScreens", 0, *path)) for path in
          (("floor",), ("act",), ("enc",), ("offers", 0, 0), ("offers", 1, 1))]
CASES += [("event_visits", ("events", 0, *path)) for path in
          ((0,), (1,), (2,), (3, 0, 0), (3, 1, 1), (3, 1, 2))]
CASES += [("act_maps", ("maps", 1, f)) for f in ("w", "h", "nodes", "path", "boss", "boss2", "bossEnc", "boss2Enc")]
CASES += [("act_maps", ("maps", 0, "act")), ("act_maps", ("maps", 0, "nodes", 0, 2))]


@pytest.mark.parametrize("rule, path", CASES, ids=[".".join(map(str, p)) for _, p in CASES])
def test_a_changed_figure_fails_its_rule_alone(rule, path):
    pub = published()
    plant(pub, path)
    assert list(failing(pub, game())) == [rule]


def test_the_picked_flag_of_an_event_gain_is_checked():
    pub = published()
    plant(pub, ("eventCardsGained", "CARD.GIFT", 0, "picked"))
    assert list(failing(pub, game())) == ["offers"]


MATE = ("partySeats", 1)
PARTY_CASES = [("party", 1), ("partySlot",)]
PARTY_CASES += [(*MATE, "timeline", 4, f) for f in [*FIGURES, "hpBefore"]]
PARTY_CASES += [(*MATE, "timeline", WHERE[f], f) for f in ITEMS]
PARTY_CASES += [(*MATE, *path) for path in (
    ("finalDeck", 0, "id"), ("finalDeck", 0, "upgrade"), ("finalRelics", 0, "id"), ("deckAdded", 0),
    ("relicsAdded", 0), ("cardsLost", 0, 2), ("relicsLost", 0, 2))]


@pytest.mark.parametrize("path", PARTY_CASES, ids=[".".join(map(str, p)) for p in PARTY_CASES])
def test_a_changed_party_figure_fails_the_party_rule_alone(path):
    pub = party_published()
    plant(pub, path)
    assert list(failing(pub, game(2))) == ["party_seats"]


def test_rows_missing_or_extra():
    for rule, edit in (("floor_figures", lambda p: p["timeline"].pop()),
                       ("fight_rows", lambda p: p["fights"].pop()),
                       ("deck_history", lambda p: p["cardsLost"].pop()),
                       ("offers", lambda p: p["cardsOffered"].pop("CARD.PASSED")),
                       ("event_visits", lambda p: p["events"].clear()),
                       ("act_maps", lambda p: p["maps"].pop())):
        pub = published()
        edit(pub)
        assert rule in failing(pub, game()), rule
    pub = published()
    pub["partySeats"] = [None]
    assert list(failing(pub, game())) == ["party_seats"]


# -- two players' copies ------------------------------------------------------

def copies(edit=None, doc=None):
    """(items, failures) of party_copies over the same game as each of its two players uploaded it."""
    rule, doc, found = RULES["party_copies"], doc or game(2), {}
    for seat, slug in enumerate(("one", "two")):
        pub = party_published()
        pub.update(mp=True, won=True, asc=10, floor=8, build="v1", mode="standard", seed="SEED", partySlot=seat)
        if seat:
            mate, own = pub["partySeats"][1], {k: pub[k] for k in ("timeline", *rf.SEAT_PARTS)}
            pub["partySeats"] = [own, None]
            pub.update(mate)
        if seat and edit:
            edit(pub)
        player = base.Player(slug, str(seat + 1), slug, None, pubs={1000 + seat: pub},
                             docs={1000 + seat: doc}, seats={1000 + seat: seat})
        found[slug] = rule.partial(player)
    n, bad, unjudged = rule.finish(None, found)
    assert unjudged == []
    return n, bad


def test_two_copies_that_agree():
    n, bad = copies()
    assert n > 0 and bad == []


COPY_CASES = [(f,) for f in ("won", "asc", "floor", "build", "mode", "party")]
for seat_path in ((), ("partySeats", 0)):
    COPY_CASES += [(*seat_path, "timeline", 1, "gold"), (*seat_path, "finalDeck", 0, "upgrade"),
                   (*seat_path, "finalRelics", 0, "id"), (*seat_path, "deckAdded", 0),
                   (*seat_path, "relicsAdded", 0), (*seat_path, "cardsLost", 0, 2),
                   (*seat_path, "relicsLost", 0, 2)]


@pytest.mark.parametrize("path", COPY_CASES, ids=[".".join(map(str, p)) for p in COPY_CASES])
def test_two_copies_that_differ(path):
    assert len(copies(lambda pub: plant(pub, path))[1]) == 1


# The seed is judged by identity: it is part of what pairs two copies, so two that differ in it are two games.


# -- what a rule allows, and what it leaves unjudged --------------------------

def stat(doc, floor, seat=0):
    return doc["map_point_history"][0][floor]["player_stats"][seat]


def test_a_card_from_a_choose_a_card_screen_may_be_listed_or_not():
    pub, doc = published(), game()
    stat(doc, 5)["relic_choices"].append(choice("RELIC.LEAD_PAPERWEIGHT", True))
    stat(doc, 5)["cards_gained"] = [{"id": "CARD.SCREEN"}]
    pub["timeline"][5]["relicsRewarded"].append("RELIC.LEAD_PAPERWEIGHT")
    pub["relicsOffered"]["RELIC.LEAD_PAPERWEIGHT"] = [offer(5, True)]
    assert failing(pub, doc) == {}
    pub["timeline"][5].update(cardsRewarded=["CARD.SCREEN"], cardPicked="CARD.SCREEN")
    pub["cardsOffered"]["CARD.SCREEN"] = [offer(5, True)]
    assert failing(pub, doc) == {}
    pub["timeline"][5].update(cardsRewarded=["CARD.NEVER"], cardPicked="CARD.NEVER")
    pub["cardsOffered"]["CARD.NEVER"] = pub["cardsOffered"].pop("CARD.SCREEN")
    assert set(failing(pub, doc)) == {"floor_items", "offers"}


def test_a_card_a_relic_hands_over_in_a_shop_was_not_bought():
    pub, doc = published(), game()
    stat(doc, 2)["relic_choices"].append(choice("RELIC.JEWELRY_BOX", True))
    stat(doc, 2)["bought_relics"].append("RELIC.JEWELRY_BOX")
    stat(doc, 2)["cards_gained"].append({"id": "CARD.APOTHEOSIS"})
    pub["timeline"][2]["relicsBought"].append("RELIC.JEWELRY_BOX")
    pub["timeline"][2]["cardsRewarded"].append("CARD.APOTHEOSIS")
    pub["timeline"][2].update(cardPicked="CARD.APOTHEOSIS")
    assert judge("floor_items", pub, doc) == ([], [])
    pub["timeline"][2]["cardsBought"].append("CARD.APOTHEOSIS")
    assert judge("floor_items", pub, doc)[0]


def test_the_parasols_free_colorless_cards_were_not_bought():
    pub, doc = published(), game()
    doc["players"][0]["relics"].append({"id": "RELIC.LORDS_PARASOL", "floor_added_to_deck": 1})
    assert judge("floor_items", pub, doc)[0]  # still listed as bought
    pub["timeline"][2]["cardsBought"].remove(COLORLESS)
    pub["timeline"][2]["cardsRewarded"].append(COLORLESS)
    assert not [b for b in judge("floor_items", pub, doc)[0] if "colorless" in str(b).lower()]
    pub["timeline"][2]["cardsRewarded"].remove(COLORLESS)
    assert [b for b in judge("floor_items", pub, doc)[0] if "Parasol colorless" in str(b)]


def reasons(rules, pub, doc):
    return {name: judge(name, pub, doc)[1] for name in rules}


def test_two_fights_on_one_floor():
    doc = game()
    doc["map_point_history"][0][4]["rooms"].append(fought("monster", "ENCOUNTER.MORE", 9))
    assert judge("floor_figures", published(), doc) == ([], ["two fights with different turns on one floor"])


def test_a_floor_with_no_record():
    doc = game()
    doc["map_point_history"][0][3]["player_stats"] = []
    pub = published()
    pub["restChoices"] = {}
    for name in ("floor_figures", "floor_items", "offers"):
        assert judge(name, pub, doc) == ([], [rf.NO_STATS]), name


def test_a_teammate_with_a_floor_missing_has_no_end_of_run():
    pub, doc = party_published(), game(2)
    del doc["map_point_history"][0][3]["player_stats"][1]
    mate = pub["partySeats"][1]
    mate["timeline"][3] = {**row(3, 75), "hpKnown": False,
                           **dict.fromkeys(("hpAfter", "maxHp", "dmg", "healed", "gold", "goldGained"))}
    mate["timeline"][4]["hpBefore"] = None
    assert judge("party_seats", pub, doc)[0] == [("partySeats[1].finalDeck", mate["finalDeck"], None)]
    mate["finalDeck"] = None
    assert judge("party_seats", pub, doc) == ([], [])
    mate["timeline"][3]["gold"] = 1
    assert judge("party_seats", pub, doc)[0]


def test_a_blitz_shop_that_flags_cards_as_picked():
    pub, doc = published(), game()
    doc["game_mode"] = "blitz"
    stat(doc, 2)["card_choices"].append(offered("CARD.BOUGHT", True))
    assert ("a multiplayer or Blitz shop lists cards as picked: the file cannot tell them from purchases"
            in judge("floor_items", pub, doc)[1])


def test_a_shared_shop_with_a_card_both_gained_and_unsold():
    pub, doc = published(), game()
    doc["game_mode"] = "blitz"
    stat(doc, 2)["card_choices"].append(offered("CARD.BOUGHT", False))
    reason = "a multiplayer or Blitz shop lists a card as both gained and unsold"
    for name in ("floor_items", "offers"):
        assert reason in judge(name, pub, doc)[1], name


@pytest.mark.parametrize("kind", ["relic", "potion"])
def test_a_shared_shop_with_no_purchases_recorded(kind):
    doc = game(2)
    stat(doc, 2)[f"bought_{kind}s"] = []
    assert judge("floor_items", party_published(), doc) == (
        [], [f"a multiplayer or Blitz shop records no {kind} purchases"])


def test_a_fight_with_a_blank_record():
    doc = game()
    stat(doc, 5)["max_hp"] = 0
    assert judge("fight_rows", published(), doc) == ([], ["the fight's node has a blank record for this player"])


def test_a_card_or_relic_with_no_floor():
    doc = game()
    del doc["players"][0]["deck"][3]["floor_added_to_deck"]
    assert judge("fight_rows", published(), doc) == ([], ["a card has no floor it was added on"])
    assert judge("deck_history", published(), doc) == ([], ["a card has no floor it was added on"])
    del doc["players"][0]["relics"][0]["floor_added_to_deck"]
    assert "a relic has no floor it was added on" in judge("deck_history", published(), doc)[1]


def test_the_fake_merchants_shelf():
    pub, doc = published(), game()
    doc["map_point_history"][0][4]["rooms"][0]["model_id"] = "EVENT.FAKE_MERCHANT"
    stat(doc, 4)["relic_choices"] = [choice("RELIC.FAKE", False)]
    for rows in (pub["cardsOffered"], pub["eventCardsGained"]):
        for entry in (e for v in rows.values() for e in v if e["floor"] == 4):
            entry["enc"] = "EVENT.FAKE_MERCHANT"
    assert judge("offers", pub, doc) == ([], ["the Fake Merchant's shelf is not saved whole"])


def test_a_multiplayer_chest_filled_from_the_votes():
    pub, doc = party_published(), game(2)
    doc["map_point_history"][0][5]["rooms"].append(room("treasure", ""))
    pub["relicsOffered"]["RELIC.OTHERS"] = [offer(5, False)]
    assert [f for f, _, _ in judge("offers", pub, doc)[0]] == ["floor 5 relicsOffered not picked"]
    doc["slay_my_stats_mod"]["help"] = [{"kind": "treasure", "floor": 6, "options": ["ELITE", "OTHERS"],
                                         "taken": "ELITE"}]
    assert judge("offers", pub, doc) == ([], [])


def test_an_events_fixed_relic_offer():
    pub, doc = published(), game()
    pub["relicsOffered"]["RELIC.FIXED"] = [offer(4, False)]
    assert [f for f, _, _ in judge("offers", pub, doc)[0]] == ["floor 4 relicsOffered not picked"]
    doc["map_point_history"][0][4]["rooms"][0]["model_id"] = "EVENT.DOLL_ROOM"
    for rows in (pub["cardsOffered"], pub["eventCardsGained"], pub["relicsOffered"]):
        for entry in (e for v in rows.values() for e in v if e["floor"] == 4):
            entry["enc"] = "EVENT.DOLL_ROOM"
    assert judge("offers", pub, doc) == ([], ["an event's fixed relic offer is not in the run file"])


def test_a_recorded_route_shorter_than_the_act():
    pub, doc = published(), game()
    for maps in (pub["maps"], doc["slay_my_stats_mod"]["maps"]):
        del maps[0]["path"][3]
    assert judge("act_maps", pub, doc) == ([], ["the mod's recorded route is shorter than the act's floors"])


def test_a_run_abandoned_on_a_node_with_no_floor():
    pub, doc = published(), game()
    act = len(doc["map_point_history"]) - 1
    doc["map_point_history"][act].pop()
    ran_on = [f for f, _, _ in judge("act_maps", pub, doc)[0]]
    assert f"maps[act {act}].route" in ran_on
    doc["was_abandoned"] = True
    bad, unjudged = judge("act_maps", pub, doc)
    assert f"maps[act {act}].route" not in [f for f, _, _ in bad]
    assert unjudged == ["the run was abandoned on a node the run file has no floor for"]


def test_an_act_that_starts_on_a_monster():
    pub, doc = published(), game()
    doc["map_point_history"][0][0]["map_point_type"] = "monster"
    assert judge("act_maps", pub, doc) == ([], [])


def test_the_listed_paths_cover_every_import():
    for rule in rf.RULES:
        assert registry.missing_imports(replace(rule, needs=registry.needs_of(rule)), rf.ROOT) == [], rule.name


def test_a_run_with_no_maps_has_nothing_to_check():
    pub = published()
    del pub["maps"]
    assert RULES["act_maps"].fn(cp.Run(pub, game(), 0, None, None))[:2] == (0, [])


def with_copies(relic, floor, gains, players=1, seat=0):
    """The made-up shop with a copying relic on one seat and these further gains."""
    pub, doc = (published(), game()) if players == 1 else (party_published(), game(players))
    doc["players"][seat]["relics"].append({"id": relic, "floor_added_to_deck": floor})
    at = stat(doc, floor - 1, seat)
    at["relic_choices"] = [*at.get("relic_choices", []), choice(relic, True)]
    stat(doc, 2, seat)["cards_gained"] += [{"id": name} for name in gains]
    return pub, doc


def bought_list(pub, seat=0):
    return (pub if seat == 0 else pub["partySeats"][seat])["timeline"][2]["cardsBought"]


@pytest.mark.parametrize("players, seat, rule", [(1, 0, "floor_items"), (2, 1, "party_seats")])
def test_bing_bongs_copy_was_not_bought(players, seat, rule):
    pub, doc = with_copies("RELIC.BING_BONG", 1, ["CARD.BOUGHT", COLORLESS], players, seat)
    assert not [row for row in judge(rule, pub, doc)[0] if row[0].endswith(".cardsBought")]
    bought_list(pub, seat).extend(["CARD.BOUGHT", COLORLESS])
    assert [row for row in judge(rule, pub, doc)[0] if row[0].endswith(".cardsBought")]


def test_a_mirror_copy_of_a_card_in_the_deck_was_not_bought():
    pub, doc = with_copies("RELIC.DOLLYS_MIRROR", 3, [BASH])
    for gain in stat(doc, 2)["cards_gained"]:  # a clone keeps its original's floor, older than a purchase
        gain["floor_added_to_deck"] = 1 if gain["id"] == BASH else 3
    pub["timeline"][2].update(cardsRewarded=[BASH], cardPicked=BASH,  # the mirror itself was not paid for
                              relicsRewarded=["RELIC.DOLLYS_MIRROR"], relicPicked="RELIC.DOLLYS_MIRROR")
    assert judge("floor_items", pub, doc) == ([], [])
    bought_list(pub).append(BASH)
    assert [row for row in judge("floor_items", pub, doc)[0] if row[0].endswith(".cardsBought")]


@pytest.mark.parametrize("relic, floor, gains", [
    ("RELIC.BING_BONG", 1, []),  # one of each: the copies are missing from the record
    ("RELIC.BING_BONG", 3, ["CARD.BOUGHT"]),  # obtained here: before or after the two were bought
    ("RELIC.DOLLYS_MIRROR", 3, [BASH, STRIKE])])  # either could be the copy
def test_a_shop_where_the_file_cannot_tell_the_copy_is_unjudged(relic, floor, gains):
    pub, doc = with_copies(relic, floor, gains)
    doc["game_mode"] = "blitz"
    assert rf.COPY_UNTOLD in judge("floor_items", pub, doc)[1]


# -- known mistakes on the site -----------------------------------------------

def known(name, pub, doc):
    """The known mistake, or None for a new failure, of each row the rule fails."""
    run = made_run(pub, doc)
    return [cp._why(RULES[name], run, *row)[1] for row in RULES[name].fn(run)[1]]


def bought(key, shown, entry, name, more=()):
    """The shop of the made-up run with one more entry in its record, published as bought."""
    pub, doc = published(), game()
    stat(doc, 2)[key].append(entry)
    pub["timeline"][2][name] += [shown, *more]
    return pub, doc


def test_a_reward_pick_or_a_free_copy_shown_as_bought_fails():
    pub, doc = bought("card_choices", "CARD.ORRERY", offered("CARD.ORRERY", True), "cardsBought")
    stat(doc, 2)["cards_gained"].append({"id": "CARD.ORRERY"})
    pub2, doc2 = with_copies("RELIC.BING_BONG", 1, ["CARD.BOUGHT", COLORLESS])
    bought_list(pub2).append(COLORLESS)
    for case in ((pub, doc), (pub2, doc2)):
        assert "timeline[2].cardsBought" in [row[0] for row in judge("floor_items", *case)[0]]
        assert set(known("floor_items", *case)) == {None}


def reward_shop():
    """The shop of the made-up run with a reward screen's pick and pass and a copy the game made of a
    bought card, published as the current parser counts them."""
    pub, doc = published(), game()
    stat(doc, 2)["card_choices"] = [offered("CARD.ORRERY", True), offered("CARD.UNTAKEN", False),
                                    offered("CARD.SHELF", False), offered("CARD.LAST", True),
                                    offered("CARD.SHELF", False)]
    stat(doc, 2)["card_choices"] = [offered("CARD.ORRERY", True), offered("CARD.UNTAKEN", False),
                                    offered("CARD.LAST", True), offered("CARD.SHELF", False)]
    stat(doc, 2)["cards_gained"] += [{"id": "CARD.ORRERY"}, {"id": "CARD.LAST"}]
    pub["timeline"][2].update(cardsRewarded=["CARD.ORRERY", "CARD.LAST"], cardPicked="CARD.ORRERY",
                              cardsSkipped=["CARD.UNTAKEN", "CARD.SHELF"])
    reward = {**offer(2, True), "reward": True}
    pub["cardsOffered"].update({"CARD.ORRERY": [reward], "CARD.LAST": [reward],
                                "CARD.UNTAKEN": [{**offer(2, False), "reward": True}]})
    return pub, doc


def test_a_shop_with_a_reward_screen_passes_and_each_miscount_fails():
    pub, doc = reward_shop()
    for name in ("floor_items", "offers"):
        assert judge(name, pub, doc) == ([], []), name
    for edit, rules in (
            (lambda p: p["cardsOffered"]["CARD.ORRERY"][0].pop("reward"), {"offers"}),
            (lambda p: p["cardsOffered"]["CARD.UNTAKEN"][0].pop("reward"), {"offers"}),
            (lambda p: p["cardsOffered"]["CARD.BOUGHT"][0].update(reward=True), {"offers"}),
            (lambda p: p["timeline"][2]["cardsBought"].append("CARD.ORRERY"), {"floor_items"}),
            (lambda p: p["timeline"][2]["cardsRewarded"].remove("CARD.LAST"), {"floor_items"})):
        wrong = copy.deepcopy(pub)
        edit(wrong)
        assert set(failing(wrong, doc)) == rules


def test_a_copy_of_a_bought_card_is_an_event_gain_not_an_offer():
    pub, doc = published(), game()
    stat(doc, 0)["relic_choices"].append(choice("RELIC.BING_BONG", True))
    stat(doc, 2)["cards_gained"] += [{"id": "CARD.BOUGHT"}, {"id": COLORLESS}]
    pub["timeline"][2].update(cardsRewarded=["CARD.BOUGHT", COLORLESS], cardPicked="CARD.BOUGHT")
    pub["relicsOffered"]["RELIC.BING_BONG"] = [offer(0, True)]
    pub["eventCardsGained"]["CARD.BOUGHT"] = [offer(2, True)]
    pub["eventCardsGained"][COLORLESS] = [offer(2, True)]
    assert judge("offers", pub, doc) == ([], [])
    assert not [r for r in judge("floor_items", pub, doc)[0] if "cards" in r[0]]
    pub["cardsOffered"]["CARD.BOUGHT"].append(offer(2, True))
    assert judge("offers", pub, doc)[0]


def test_a_card_an_ancient_put_in_the_deck_is_listed_where_it_joined():
    pub, doc = published(), game()
    stat(doc, 0)["cards_gained"] = [{"id": "CARD.GLASS"}]
    assert judge("offers", pub, doc)[0]
    pub["eventCardsGained"]["CARD.GLASS"] = [offer(0, True)]
    assert judge("offers", pub, doc) == ([], [])


def test_a_shop_of_an_older_record_is_unjudged():
    for name in ("floor_items", "offers"):
        result = RULES[name].fn(made_run(published(), game(), parser=cp.CARD_VOID_PARSER - 1))
        assert rf.UNPARSED in result[2], name


def test_an_unsold_copy_left_off_the_skipped_cards_fails():
    pub, doc = published(), game()
    stat(doc, 2)["card_choices"].append(offered("CARD.BOUGHT", False))
    assert [r[0] for r in judge("floor_items", pub, doc)[0]] == ["timeline[2].cardsSkipped"]
    assert known("floor_items", pub, doc) == [None]


@pytest.mark.parametrize("key, name, more, reason", [
    ("potion_choices", "potionsBought", (), rf.UNPAID_POTION), ("potion_choices", "potionsBought", ("POTION.X",), None),
    ("relic_choices", "relicsBought", (), rf.UNPAID_RELIC), ("relic_choices", "relicsBought", ("RELIC.X",), None)])
def test_known_unpaid_item_shown_as_bought(key, name, more, reason):
    pub, doc = bought(key, "RELIC.FREE", choice("RELIC.FREE", True), name, more)
    given = rf.UNPAID_POTION if key == "potion_choices" else rf.UNPAID_RELIC
    assert known("floor_items", pub, doc) == [reason, given]  # the bought list, then the rewarded one


@pytest.mark.parametrize("more, reason", [((), rf.UNPAID_RELIC), (("RELIC.X",), None)])
def test_known_unpaid_relic_of_a_teammate(more, reason):
    pub, doc = party_published(), game(2)
    stat(doc, 2, 1)["relic_choices"].append(choice("RELIC.FREE", True))
    pub["partySeats"][1]["timeline"][2]["relicsBought"] += ["RELIC.FREE", *more]
    assert known("party_seats", pub, doc) == [reason, rf.UNPAID_RELIC]


def swapped_map(path, compass=True):
    """The first act's map with a second node on one row, published with `path`, which the file's floors
    did not follow."""
    pub, doc = published(), game()
    saved = doc["slay_my_stats_mod"]["maps"][0]
    saved["points"].append([2, 1, "Elite"])
    saved["path"] = path
    pub["maps"][0].update(nodes=copy.deepcopy(saved["points"]), path=path)
    if compass:
        doc["players"][0]["relics"].append({"id": "RELIC.GOLDEN_COMPASS", "floor_added_to_deck": 1,
                                            "props": {"ints": [{"name": "GoldenPathAct", "value": 0}]}})
        pub.update(relics=3, finalRelics=pub["finalRelics"] + [{"id": "RELIC.GOLDEN_COMPASS"}])
    return pub, doc


OFF_MAP = [[1, 0], [1, 1], [0, 2], [1, 3], [1, 4], [1, 5]]
ON_MAP = [[1, 0], [1, 1], [2, 1], [1, 3], [1, 4], [1, 5]]


@pytest.mark.parametrize("path, compass, reason", [(OFF_MAP, True, rf.COMPASS_MAP), (OFF_MAP, False, None),
                                                   (ON_MAP, True, None)])
def test_known_golden_compass_map(path, compass, reason):
    assert known("act_maps", *swapped_map(path, compass)) == [reason]


@pytest.mark.parametrize("gameplay, reason", [(True, rf.MODDED_MAP), (False, None)])
def test_known_map_changed_by_a_mod(gameplay, reason):
    pub, doc = published(), game()
    doc["slay_my_stats_mod"]["mods"] = [{"id": "Other", "affects_gameplay": gameplay}]
    doc["slay_my_stats_mod"]["maps"][1]["boss_encounter"] = pub["maps"][1]["bossEnc"] = "ENCOUNTER.OTHER"
    assert known("act_maps", pub, doc) == [reason]
    pub["maps"][1]["bossEnc"] = "ENCOUNTER.THIRD"  # not what the mod captured: the site's own mistake
    assert known("act_maps", pub, doc) == [None, None]


def test_an_act_map_an_earlier_upload_of_the_same_floors_holds_is_right(monkeypatch):
    monkeypatch.setattr(cp, "why_unpublishable", lambda d: None)  # another test's game data can hold the run
    pub, full = published(), game()
    later = copy.deepcopy(full)
    later["slay_my_stats_mod"]["maps"] = later["slay_my_stats_mod"]["maps"][-1:]
    run = made_run(pub, later)
    run.copies = [copy.deepcopy(full), run.doc]
    assert RULES["act_maps"].fn(run)[1] == []
    other = copy.deepcopy(full)  # the same floor numbers, another play: it lends nothing
    other["map_point_history"][0][0]["player_stats"][0]["current_hp"] += 1
    run = made_run(pub, later)
    run.copies = [other, run.doc]
    assert [f for f, _, _ in RULES["act_maps"].fn(run)[1]] == ["maps (acts)"]
    wrong = copy.deepcopy(pub)
    wrong["maps"][0]["w"] += 1
    run = made_run(wrong, later)
    run.copies = [copy.deepcopy(full), run.doc]
    assert [f for f, _, _ in RULES["act_maps"].fn(run)[1]] == ["maps[act 0].size"]


def test_a_map_changed_by_a_mod_is_known_from_an_earlier_upload_too(monkeypatch):
    monkeypatch.setattr(cp, "why_unpublishable", lambda d: None)
    pub, doc = published(), game()
    mod = doc["slay_my_stats_mod"]
    mod["mods"] = [{"id": "Other", "affects_gameplay": True}]
    mod["maps"][1]["boss_encounter"] = "ENCOUNTER.OTHER"
    pub["maps"][1]["bossEnc"] = "ENCOUNTER.OTHER"
    later = copy.deepcopy(doc)
    del later["slay_my_stats_mod"]["maps"]
    run = made_run(pub, later)
    run.copies = [doc, run.doc]
    assert cp._why(RULES["act_maps"], run, "maps[act 1].bossEnc fought", "ENCOUNTER.OTHER", None)[1]


def test_a_shorter_upload_sent_after_a_fuller_one_lends_nothing(monkeypatch):
    monkeypatch.setattr(cp, "why_unpublishable", lambda d: None)
    pub, full = published(), game()
    bare = copy.deepcopy(full)
    del bare["slay_my_stats_mod"]["maps"]
    short = copy.deepcopy(full)
    short["map_point_history"] = short["map_point_history"][:1]
    run = made_run(pub, bare)
    run.copies = [{**copy.deepcopy(bare), "sent": 1}, short, run.doc]
    assert RULES["act_maps"].fn(run)[1]
    run.copies = [short, copy.deepcopy(bare), run.doc]  # sent first, the site keeps its maps
    assert short in run.same_play_copies()



def test_the_parser_keeps_mad_sciences_roll_and_a_dropped_one_fails():
    roll = {"TinkerTimeType": 3, "TinkerTimeRider": 8}
    mad = card("CARD.MAD_SCIENCE", props={"ints": [{"name": k, "value": v} for k, v in roll.items()]})
    doc = game(2)
    for stats in doc["map_point_history"][0][4]["player_stats"]:
        stats["cards_removed"] = [copy.deepcopy(mad)]
    for person in doc["players"]:
        person["deck"].append(copy.deepcopy(mad))
    mine, theirs = (parser.extract_deck_history(doc, doc["players"][n], n) for n in (0, 1))
    assert ["CARD.MAD_SCIENCE", 1, 5, roll] in mine["cardsLost"]
    assert sorted(map(len, mine["cardsLost"])) == [3, 3, 4]  # no other card gets a fourth item
    seat = parser.party_seats(doc, doc["players"], 0)[1]
    assert seat["finalDeck"][-1] == {"id": "CARD.MAD_SCIENCE", "upgrade": 0, "props": roll}
    assert [x for x in seat["finalDeck"] if "props" in x] == seat["finalDeck"][-1:]
    pub = party_published()
    pub.update(cardsLost=mine["cardsLost"], deckAdded=mine["deckAdded"])
    pub["finalDeck"].append({"id": "CARD.MAD_SCIENCE", "upgrade": 0, "props": roll})
    for timeline_rows in (pub["timeline"], pub["partySeats"][1]["timeline"]):
        timeline_rows[4]["cardsRemoved"] = ["CARD.MAD_SCIENCE"]
    pub["partySeats"][1].update(cardsLost=theirs["cardsLost"], deckAdded=theirs["deckAdded"],
                                finalDeck=seat["finalDeck"])
    assert judge("deck_history", pub, doc) == ([], [])
    assert judge("party_seats", pub, doc) == ([], [])
    for seat_pub, rule in ((pub, "deck_history"), (pub["partySeats"][1], "party_seats")):
        kept = seat_pub["cardsLost"]
        seat_pub["cardsLost"] = [x[:3] for x in kept]  # the planted mistake: the roll dropped
        assert judge(rule, pub, doc)[0], rule
        seat_pub["cardsLost"] = kept
    del pub["partySeats"][1]["finalDeck"][-1]["props"]
    assert judge("party_seats", pub, doc)[0]
