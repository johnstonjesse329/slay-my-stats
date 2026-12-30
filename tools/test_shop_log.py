"""The mod's shop log ("slay_my_stats_mod"."shops") in run.py, on a made-up two-player run: two shop floors,
both players, a restock, a gold move and a sale row."""
import copy
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "tools")]
import check_published as cp  # noqa: E402
import run  # noqa: E402
import shop_balance as sb  # noqa: E402
import shop_prices_seed as sps  # noqa: E402

IDS = ("1001", "1002")
CHEAP, MID, DEAR = "CARD.BULLY", "CARD.TWIN_STRIKE", "CARD.RALLY"
NEW = "CARD.BREAKTHROUGH"
RELIC, BOUGHT_RELIC, POTION = "RELIC.NUNCHAKU", "RELIC.AKABEKO", "POTION.SWIFT_POTION"


def entry(floor=1, seat=0):
    """Arrives with 300, pays 36 for a card (restocked), gains 100, then pays 250 for a relic."""
    return {"floor": floor, "seat": seat, "gold": 300,
            "shelf": [[0, CHEAP, 36, 1], [1, MID, 51], [6, DEAR, 500], [7, RELIC, 395], [8, BOUGHT_RELIC, 250],
                      [10, POTION, 50]],
            "buys": [{"slot": 0, "id": CHEAP, "price": 36, "gold": 300, "after": 264, "set": [[0, NEW, 390]],
                      "gone": []},
                     {"slot": 8, "id": BOUGHT_RELIC, "price": 250, "gold": 364, "after": 114, "set": [],
                      "gone": [8]}],
            "moves": [[1, 364]]}


def stats(pid):
    return {"player_id": pid, "current_hp": 60, "max_hp": 80, "current_gold": 114, "gold_spent": 286,
            "gold_gained": 100, "cards_gained": [{"id": CHEAP}],
            "card_choices": [{"card": {"id": c}, "was_picked": False} for c in (NEW, MID, DEAR)],
            "relic_choices": [{"choice": BOUGHT_RELIC, "was_picked": True}, {"choice": RELIC, "was_picked": False}],
            "potion_choices": [{"choice": POTION, "was_picked": False}],
            "bought_relics": [BOUGHT_RELIC]}


def made(shops=None):
    shop = {"map_point_type": "shop", "rooms": [{"room_type": "shop"}],
            "player_stats": [stats(1), stats(2)]}
    first = {"map_point_type": "monster", "rooms": [{"room_type": "monster"}],
             "player_stats": [{"current_gold": 300, "current_hp": 60, "max_hp": 80}] * 2}
    data = {"start_time": 1_700_000_000, "ascension": 0, "build_id": "v0.114.0", "seed": "SEED1",
            "game_mode": "standard", "run_time": 60,
            "players": [{"id": pid, "character": "CHARACTER.IRONCLAD", "deck": [], "relics": []} for pid in IDS],
            "map_point_history": [[first, shop, {}, {}]]}
    if shops is not None:
        data["slay_my_stats_mod"] = {"shops": shops}
    return data


def parse(data, seat=0):
    return run.parse_run_data(copy.deepcopy(data), steam_id=IDS[seat])


def voids(parsed, key, item):
    return [(r["picked"], r.get("void")) for r in parsed[key].get(item, [])]


def logged_shop(**changes):
    return {**entry(floor=2), **changes}


@pytest.mark.parametrize("seat", [0, 1])
def test_the_logged_shelf_and_gold_decide_each_seat(seat):
    parsed = parse(made([logged_shop(seat=0), logged_shop(seat=1)]), seat)
    assert parsed["shopLog"] == {"used": 1, "fallback": 0}
    assert voids(parsed, "cardsOffered", CHEAP) == [(True, None)]
    assert voids(parsed, "cardsOffered", MID) == [(False, None)]
    assert voids(parsed, "cardsOffered", DEAR) == [(False, "gold")]
    # 390 arrived after the first purchase; 364 is the most held from then on
    assert voids(parsed, "cardsOffered", NEW) == [(False, "gold")]
    assert voids(parsed, "relicsOffered", RELIC) == [(False, "gold")]
    assert voids(parsed, "relicsOffered", BOUGHT_RELIC) == [(True, None)]
    floor = parsed["timeline"][1]
    assert floor["cardsBought"] == [CHEAP] and floor["relicsBought"] == [BOUGHT_RELIC]
    assert floor["potionsForSale"] == [POTION]


def test_a_partner_timeline_reads_the_partners_own_log():
    other = logged_shop(seat=1, gold=200, moves=[], buys=[])     # disagrees with the run file
    parsed = parse(made([logged_shop(seat=0), other]), 0)
    assert parsed["shopLog"] == {"used": 1, "fallback": 0}


def test_a_price_change_and_a_gold_move_count_while_the_item_is_there():
    shop = logged_shop()
    shop["buys"][0]["set"] = [[0, NEW, 364]]
    assert voids(parse(made([shop])), "cardsOffered", NEW) == [(False, None)]


@pytest.mark.parametrize("name, shop", [
    ("gap", logged_shop(gap=True)),
    ("not a shop floor", logged_shop(floor=1)),
    ("final gold", logged_shop(moves=[[1, 364], [2, 999]])),
    ("chain", logged_shop(gold=999)),
    ("price not shown", logged_shop(shelf=[[0, CHEAP, 35]])),
    ("purchase the run file lacks", logged_shop(buys=[], moves=[[0, 114]])),
    ("shelf differs", logged_shop(shelf=[[0, CHEAP, 36], [8, BOUGHT_RELIC, 250]])),
])
def test_a_log_that_disagrees_is_counted_and_changes_nothing(name, shop):
    plain, parsed = parse(made()), parse(made([shop]))
    assert parsed.pop("shopLog") == {"used": 0, "fallback": 1}, name
    assert parsed == plain, name


def with_stats(data, **changes):
    data["map_point_history"][0][1]["player_stats"][0].update(changes)
    return data


@pytest.mark.parametrize("key, value", [
    ("potion_choices", [{"choice": POTION}, {"choice": {"a": 1}}, {"choice": ["x"]}, {"choice": 5}]),
    ("card_choices", [{"card": {"id": c}} for c in (NEW, MID, DEAR)] + [{"card": {"id": {"a": 1}}, "was_picked": True}]),
    ("cards_gained", [{"id": CHEAP}, {"id": {"a": 1}}]),
    ("relics_removed", [{"a": 1}, ["x"]]),
])
@pytest.mark.parametrize("log", [True, False])
def test_an_id_that_is_not_a_string_is_ignored(key, value, log):
    data = with_stats(made([logged_shop()] if log else None), **{key: value})
    assert parse(data)["timeline"][1]["potionsForSale"] == [POTION]


@pytest.mark.parametrize("key, value", [
    ("card_choices", [{"card": {"id": {"a": 1}}, "was_picked": True}]),
    ("cards_gained", [{"id": {"a": 1}}, {"id": CHEAP}]),
])
def test_a_card_id_that_is_not_a_string_is_ignored_at_a_shop_without_a_shelf(key, value):
    data = with_stats(made(), **{key: value})    # a Blitz shop folds cards_gained into the rows itself
    data["game_mode"] = "blitz"
    assert all(isinstance(card, str) for card in parse(data)["cardsOffered"])


def test_gold_held_while_a_card_is_paid_for_does_not_count():
    shop = logged_shop(moves=[])
    shop["shelf"][1] = [1, MID, 390]
    shop["buys"][0].update(during=[400], after=364)    # 300 held on arrival, 400 before the price is taken
    shop["buys"][1]["gold"], shop["buys"][1]["after"] = 364, 114
    assert voids(parse(made([shop])), "cardsOffered", MID) == [(False, "gold")]


def test_what_a_purchase_paid_back_counts_between_purchases():
    # 74 held, a 12 card, 15 back: 77 held with a 76 card on the shelf
    entry_ = {"gold": 74, "shelf": [[0, "CARD.X", 12], [1, "CARD.A", 76], [2, "CARD.B", 78]], "moves": [],
              "buys": [{"slot": 0, "id": "CARD.X", "price": 12, "gold": 74, "during": [89], "after": 77,
                        "set": [], "gone": [0]}]}
    assert sb._follow(entry_)[5] == {"CARD.A": 1}
    assert cp._log_visit(entry_)["affordable"] == {"CARD.A": 1}


def test_gold_gained_after_a_relic_is_paid_for_is_counted_net_of_the_price():
    shop = logged_shop(moves=[])
    shop["shelf"][1] = [1, MID, 340]
    shop["buys"][1].update(gold=264, during=[364], after=114)    # 264 held, then 14, then 114
    parsed = parse(made([shop]))
    assert parsed["shopLog"]["used"] == 1
    assert voids(parsed, "cardsOffered", MID) == [(False, "gold")]


@pytest.mark.parametrize("name, shop", [
    ("moves", logged_shop(moves=[[1, 364], [2, 999], [2, 114]])),
    ("during", logged_shop()),
])
def test_gold_that_moves_in_a_way_the_run_file_does_not_show_is_refused(name, shop):
    if name == "during":
        shop["buys"][1].update(during=[999, 364])
    assert parse(made([shop]))["shopLog"] == {"used": 0, "fallback": 1}


def test_a_card_restocked_with_itself_at_a_higher_price_starts_over():
    shop = logged_shop()
    shop["buys"][0]["set"] = [[0, CHEAP, 390]]
    data = with_stats(made([shop]),
                      card_choices=[{"card": {"id": c}, "was_picked": False} for c in (CHEAP, MID, DEAR)])
    assert voids(parse(data), "cardsOffered", CHEAP) == [(False, "gold"), (True, None)]


def test_two_of_one_card_get_a_verdict_each():
    shop = logged_shop()
    shop["shelf"][2] = [6, MID, 500]
    data = with_stats(made([shop]),
                      card_choices=[{"card": {"id": c}, "was_picked": False} for c in (NEW, MID, MID)])
    assert sorted(voids(parse(data), "cardsOffered", MID), key=str) == [(False, "gold"), (False, None)]


def test_a_dearer_price_on_the_same_unsold_item_keeps_it_affordable():
    shop = logged_shop()
    shop["buys"][0]["set"].append([1, MID, 999])
    assert voids(parse(made([shop])), "cardsOffered", MID) == [(False, None)]


def test_two_entries_for_one_floor_are_not_used():
    assert parse(made([logged_shop(), logged_shop()]))["shopLog"] == {"used": 0, "fallback": 1}


HOSTILE = [None, 0, "shops", {}, [], [None], [0], [[]], [{}], [{"seat": 0}], [{"seat": 0, "floor": "2"}],
           [{"seat": 0, "floor": 10 ** 30}], [{"seat": 0, "floor": -5}], [{"seat": True, "floor": 2}]]
for key, value in [("gold", "1"), ("gold", -1), ("gold", 10 ** 40), ("gold", 1.5), ("shelf", None),
                   ("shelf", [[0]]), ("shelf", [[[], CHEAP, 1]]), ("shelf", [[0, {}, 1]]), ("shelf", [[0, "x", 1]]),
                   ("shelf", [[0, CHEAP, 1]] * 10_000), ("buys", None), ("buys", [None]), ("buys", [{}]),
                   ("buys", [{"slot": []}]), ("moves", 3), ("moves", [[1]]), ("moves", [[9, 1]]),
                   ("moves", [["a", "b"]])]:
    HOSTILE.append([logged_shop(**{key: value})])
for key, value in [("set", [[0]]), ("set", 1), ("gone", [{}]), ("during", ["x"]), ("id", ["x"]), ("price", None)]:
    bad = logged_shop()
    bad["buys"][0][key] = value
    HOSTILE.append([bad])
HOSTILE.append([logged_shop()] * 5_000)


@pytest.mark.parametrize("shops", HOSTILE, ids=range(len(HOSTILE)))
def test_hostile_shapes_never_break_the_parse(shops):
    plain, parsed = parse(made()), parse(made(shops))
    counted = parsed.pop("shopLog", None)
    assert counted is None or counted["used"] == 0
    assert parsed == plain


def test_a_run_file_of_an_odd_shape_refuses_the_entry():
    data = made([logged_shop()])
    data["map_point_history"][0][1]["player_stats"][0]["potion_choices"] = [{"choice": ["x"], "was_picked": True}]
    data["map_point_history"][0][1]["player_stats"][0]["gold_spent"] = "lots"
    visits, refused = sb.logged_visits(data, 0)
    assert visits == {} and len(refused) == 1


def test_a_declined_reward_potion_is_not_on_the_logged_shelf():
    data = made([logged_shop()])
    data["map_point_history"][0][1]["player_stats"][0]["potion_choices"].insert(0, {"choice": "POTION.DECLINED"})
    assert parse(data)["timeline"][1]["potionsForSale"] == [POTION]


@pytest.mark.parametrize("mod", [{}, {"shops": None}, {"help": []}, {"shops": []}])
def test_a_run_without_the_log_parses_as_before(mod):
    data = made()
    data["slay_my_stats_mod"] = mod
    parsed = parse(data)
    assert "shopLog" not in parsed
    assert json.dumps(parsed, sort_keys=True) == json.dumps(parse(made()), sort_keys=True)


# -- tools/check_published.py rule_shop_log ------------------------------------

FACTS = {CHEAP: ("Common", "Attack"), MID: ("Common", "Attack"), NEW: ("Common", "Attack"),
         DEAR: ("Rare", sps.COLOURLESS)}
GAME = cp.Game(card_types={c: k for c, (_, k) in FACTS.items() if k != sps.COLOURLESS}, known=frozenset(FACTS),
               card_info={c: (r, "colorless" if k == sps.COLOURLESS else "ironclad") for c, (r, k) in FACTS.items()},
               relic_rarity={r: run.relic_shop_rarity(r, "v0.114.0") for r in (RELIC, BOUGHT_RELIC)})


def priced():
    """A logged run whose opening prices are the replay's, and its run file."""
    data = made([])
    rolls = sps.walk_shops(data, 0, run.relic_shop_rarity)[1][1]
    version = sps.version_of(data["build_id"])
    opening = []
    for slot, item in ((0, CHEAP), (1, MID), (6, DEAR)):
        opening.append([slot, item, sps.card_price(sps.card_base(*FACTS[item]), rolls, slot, version)])
    for slot, item in ((7, RELIC), (8, BOUGHT_RELIC)):
        base = sps.BASES[run.relic_shop_rarity(item, "v0.114.0")]
        opening.append([slot, item, sps.price(base, rolls[sps.era_of(version)[4] + slot - 7])])
    rarity_at, price_at = sb.POTION_DRAWS[True][0]
    opening.append([10, POTION, sb._scaled(sb.POTION_BASES[sb._potion_rarity(rolls[rarity_at])], rolls[price_at])])
    opening.append([13, "CARD_REMOVAL", 75])
    card, relic = opening[0][2], opening[4][2]
    held = 2000 - card
    shop = {"floor": 2, "seat": 0, "gold": 2000, "shelf": opening, "moves": [[1, held + 100]],
            "buys": [{"slot": 0, "id": CHEAP, "price": card, "gold": 2000, "after": held,
                      "set": [[0, NEW, 5000]], "gone": []},
                     {"slot": 8, "id": BOUGHT_RELIC, "price": relic, "gold": held + 100,
                      "after": held + 100 - relic, "set": [], "gone": [8]}]}
    data["slay_my_stats_mod"] = {"shops": [shop]}
    data["map_point_history"][0][0]["player_stats"][0] = {"current_gold": 2000, "current_hp": 60, "max_hp": 80}
    data["map_point_history"][0][1]["player_stats"][0].update(
        current_gold=held + 100 - relic, gold_spent=card + relic)
    return data


def judged(data, pub=None, parser=39):
    published = parse(data) if pub is None else pub
    checked = cp.Run(published, data, 0, None, GAME, parser=parser)
    n, bad, *rest = cp.rule_shop_log(checked)
    return checked.tally, n, bad


def test_the_check_passes_an_honest_record_and_compares_every_opening_price():
    tally, n, bad = judged(priced())
    assert (n, bad) == (1, [])
    assert tally[cp.SHOPLOG, "used"] == 1 and tally[cp.SHOPLOG, "prices compared"] == 7


@pytest.mark.parametrize("slot", range(7), ids=["card", "card2", "colourless", "relic", "relic bought", "potion",
                                                "removal"])
def test_a_logged_price_the_replay_disagrees_with_fails(slot):
    data = priced()
    shop = data["slay_my_stats_mod"]["shops"][0]
    pub = parse(data)
    item = shop["shelf"][slot][1]
    shop["shelf"][slot][2] += 1
    bought = {CHEAP: 0, BOUGHT_RELIC: 1}
    if item in bought:    # keep the log adding up, so only the price is wrong
        stats = data["map_point_history"][0][1]["player_stats"][0]
        buy = shop["buys"][bought[item]]
        buy["price"] += 1
        buy["after"] -= 1
        stats["gold_spent"] += 1
        stats["current_gold"] -= 1
        if item == CHEAP:
            shop["buys"][1]["gold"] -= 1
            shop["buys"][1]["after"] -= 1
            shop["moves"][0][1] -= 1
    _, _, bad = judged(data, pub)
    assert [field for field, _, _ in bad if item in field and "price" in field], bad


@pytest.mark.parametrize("name, plant", [
    ("verdict", lambda p: p["cardsOffered"][MID][0].update(void="gold")),
    ("relic verdict", lambda p: p["relicsOffered"][RELIC][0].update(void="gold")),
    ("unaffordable shown as skipped", lambda p: p["cardsOffered"][NEW][0].pop("void")),
    ("a purchase dropped", lambda p: p["cardsOffered"][CHEAP][0].update(picked=False)),
    ("count", lambda p: p.update(shopLog={"used": 0, "fallback": 1})),
    ("count missing", lambda p: p.pop("shopLog")),
])
def test_a_planted_mistake_in_the_published_record_fails(name, plant):
    data = priced()
    pub = parse(data)
    plant(pub)
    assert judged(data, pub)[2], name


@pytest.mark.parametrize("name, change", [
    ("gap", {"gap": True}), ("chain", {"gold": 1}), ("not a shop", {"floor": 1}),
])
def test_the_check_refuses_what_the_parser_refuses(name, change):
    data = priced()
    data["slay_my_stats_mod"]["shops"][0].update(change)
    tally, n, bad = judged(data)
    assert (n, bad, tally[cp.SHOPLOG, "used"], tally[cp.SHOPLOG, "not used"]) == (0, [], 0, 1), name


@pytest.mark.parametrize("shops", HOSTILE, ids=range(len(HOSTILE)))
def test_the_check_survives_hostile_shapes(shops):
    data = made(shops)
    _, _, bad = judged(data)
    assert bad == []


def test_a_record_parsed_before_the_log_is_not_judged_on_it():
    data = priced()
    pub = parse(made())
    assert judged(data, pub, parser=36)[2] == []


# The checker's own reading of one entry.
def one_slot(buys, shelf, gold=100, moves=()):
    return cp._log_visit({"gold": gold, "shelf": shelf, "buys": buys, "moves": list(moves)})


def bought_from(slot, item, price, gold, **more):
    return {"slot": slot, "id": item, "price": price, "gold": gold, "after": gold - price, "set": [], "gone": [],
            **more}


@pytest.mark.parametrize("item, affordable", [("CARD.B", 0), ("CARD.A", 1)])
def test_the_check_keeps_affordability_per_shelf_place(item, affordable):
    """What is restocked into a place starts over; a new price on the same unsold item keeps it."""
    buy = bought_from(1, "CARD.X", 60, 100, set=[[0, item, 90]], gone=[1])
    visit_ = one_slot([buy], [[0, "CARD.A", 80], [1, "CARD.X", 60]])
    assert visit_["affordable"][item] == affordable


def test_the_check_ignores_gold_held_during_a_purchase():
    buy = {**bought_from(1, "CARD.X", 60, 100), "during": [115], "after": 55}
    assert one_slot([buy], [[0, "CARD.A", 110], [1, "CARD.X", 60]])["affordable"]["CARD.A"] == 0


def test_the_check_refuses_gold_that_rises_more_than_the_run_file_gained():
    data = priced()
    data["slay_my_stats_mod"]["shops"][0]["moves"] = [[0, 2500], [0, 2000], [1, data["slay_my_stats_mod"]
                                                       ["shops"][0]["moves"][0][1]]]
    tally, _, _ = judged(data)
    assert tally[cp.SHOPLOG, "refused", "the gold rises by more than the run file says was gained"] == 1


@pytest.mark.parametrize("field", ["potionsBought", "relicsBought"])
def test_the_check_compares_the_potions_and_relics_bought(field):
    data = priced()
    pub = parse(data)
    pub["timeline"][1][field] = [*(pub["timeline"][1].get(field) or []), "POTION.PLANTED"]
    assert any(field in at for at, _, _ in judged(data, pub)[2])


def test_a_logged_purchase_booked_as_lost_gold_is_not_also_a_reward():
    data = made([logged_shop()])
    ps = data["map_point_history"][0][1]["player_stats"][0]
    ps.update(gold_spent=0, gold_lost=286)
    ps["card_choices"][:0] = [{"card": {"id": CHEAP}, "was_picked": True}, {"card": {"id": CHEAP}, "was_picked": False}]
    parsed = parse(data)
    assert parsed["shopLog"] == {"used": 1, "fallback": 0}
    assert voids(parsed, "cardsOffered", CHEAP) == [(True, None)]
    floor = parsed["timeline"][1]
    assert floor["cardsBought"] == [CHEAP] and floor["cardsRewarded"] == [] and CHEAP not in floor["cardsSkipped"]
