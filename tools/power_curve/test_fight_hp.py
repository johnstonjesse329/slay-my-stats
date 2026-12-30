"""What each enemy HP loss is put down to: one small scripted fight per cause."""
import sys
import time
import unittest
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

import derive_telemetry as dt  # noqa: E402
import fight_hp  # noqa: E402

BILLION = 999_999_999


def log_of(*items):
    """Events in order from (kind, args) pairs, inside one turn of one fight."""
    items = [("fight0", {"enc": "ENCOUNTER.X", "hp": 70}), ("turn0", {"turn": 1}), *items, ("fight1", {})]
    return [{"q": q, "f": 0, "t": 1, "k": k, "a": a} for q, (k, a) in enumerate(items)]


def creature(name, i, hp=30, mx=30, move="BITE_MOVE", pow=()):
    return {"c": name, "combatId": i, "you": False, "hp": hp, "max": mx, "move": move,
            "pow": dict.fromkeys(pow, 1)}


def snapshot(*creatures):
    return ("snap", {"why": "turn0", "creatures": [{"c": "P", "you": True, "hp": 70, "max": 70, "pow": {}},
                                                   *creatures]})


def lose(name, i, d, hp):
    return ("hp", {"c": name, "targetId": i, "d": -d, "hp": hp})


def hit(name, i, unb, enemy=True, ovk=0, by="P"):
    return ("hit", {"by": by, "t": name, "targetId": i, "enemy": enemy, "total": unb, "unb": unb, "ovk": ovk})


def die(name):
    return ("die", {"c": name, "stop": False})


def read(log):
    """(cause of each HP loss in order, derive()'s fight)."""
    got = fight_hp.causes(log)
    return [got[e["q"]] for e in log if e["q"] in got and e["k"] == "hp"], dt.derive({"v": 3, "log": log}, {})["fights"][0]


class Causes(unittest.TestCase):
    def test_a_normal_fight_reads_as_before(self):
        log = log_of(snapshot(creature("A", 1)), lose("A", 1, 10, 20), hit("A", 1, 10),
                     lose("A", 1, 20, 0), hit("A", 1, 20, ovk=4), die("A"))
        causes, f = read(log)
        self.assertEqual(causes, ["hit", "hit"])
        self.assertEqual((f["enemy_lost"], f["killed"], f["dmg_hit"], f["ovk_dealt"], f["pool"]), (30, ["A"], 30, 4, 30))

    def test_a_translated_ally_name_is_known_by_its_mark(self):
        log = log_of(snapshot(creature("A", 1), creature("奥斯提", 2, 5, 5, "UNSET_MOVE")),
                     lose("奥斯提", 2, 5, 0), hit("奥斯提", 2, 5, enemy=False, by="A"),
                     lose("A", 1, 10, 20), hit("A", 1, 10))
        causes, f = read(log)
        self.assertEqual(causes, ["ally", "hit"])
        self.assertEqual((f["enemy_lost"], f["killed"], f["dmg_hit"], f["pool"]), (10, [], 10, 30))

    def test_a_renamed_ally_with_no_marks_is_known_by_choosing_no_move(self):
        old = {"c": "Elysion", "you": False, "hp": 5, "max": 5, "move": "UNSET_MOVE", "pow": {}}
        log = log_of(snapshot({**creature("A", 1), "combatId": None} , old),
                     ("hp", {"c": "Elysion", "d": -5, "hp": 0}))
        log[2]["a"]["creatures"][1].pop("combatId")
        causes, f = read(log)
        self.assertEqual(causes, ["ally"])
        self.assertEqual((f["enemy_lost"], f["pool"]), (0, 30))

    def test_a_dead_body_takes_no_damage_from_that_event_on(self):
        log = log_of(snapshot(creature("Giant", 1, 8, 250)),
                     lose("Giant", 1, 8, 0), hit("Giant", 1, 8, ovk=16),
                     ("hp", {"c": "Giant", "targetId": 1, "d": BILLION, "hp": BILLION}), die("Giant"),
                     lose("Giant", 1, 40, BILLION - 40), hit("Giant", 1, 40))
        causes, f = read(log)
        self.assertEqual(causes, ["hit", "dead"])
        self.assertEqual((f["enemy_lost"], f["dmg_hit"], f["ovk_dealt"], f["turns"][0]["dmg"]), (8, 8, 16, 8))
        self.assertEqual(fight_hp.causes(log)[log[-2]["q"]], "dead", "the later hit itself")

    def test_a_minion_leaving_with_its_leader_is_not_damage(self):
        log = log_of(snapshot(creature("Boss", 1), creature("minion", 2, pow=["POWER.MINION_POWER"])),
                     lose("Boss", 1, 30, 0), hit("Boss", 1, 30), die("Boss"),
                     lose("minion", 2, 30, 0), die("minion"))
        causes, f = read(log)
        self.assertEqual(causes, ["hit", "left"])
        self.assertEqual((f["enemy_lost"], f["killed"], f["enemy_uncounted"]), (30, ["Boss"], 30))

    def test_a_minion_hit_right_after_its_leader_died_counts(self):
        log = log_of(snapshot(creature("Boss", 1), creature("minion", 2, pow=["POWER.MINION_POWER"])),
                     lose("Boss", 1, 30, 0), hit("Boss", 1, 30), die("Boss"),
                     lose("minion", 2, 30, 0), hit("minion", 2, 30), die("minion"))
        causes, f = read(log)
        self.assertEqual(causes, ["hit", "hit"])
        self.assertEqual((f["enemy_lost"], f["killed"]), (60, ["Boss", "minion"]))

    def test_fur_coat_setting_hp_to_one_is_not_damage(self):
        log = log_of(snapshot(creature("A", 1)), lose("A", 1, 29, 1), lose("A", 1, 1, 0), hit("A", 1, 1))
        causes, f = read(log)
        self.assertEqual(causes, ["coat", "hit"])
        self.assertEqual(f["enemy_lost"], 1)

    def test_a_bomb_blowing_itself_up_is_not_damage(self):
        log = log_of(snapshot(creature("bomb1", 1, 4, 4)), lose("bomb1", 1, 4, 0), die("bomb1"))
        causes, f = read(log)
        self.assertEqual(causes, ["bomb"])
        self.assertEqual((f["enemy_lost"], f["killed"]), (0, []))

    def test_a_loss_nothing_explains_still_counts_and_doom_and_judgement_do(self):
        log = log_of(snapshot(creature("A", 1), creature("B", 2), creature("C", 3)),
                     lose("A", 1, 7, 23), lose("B", 2, 30, 0), ("doom", {"c": ["B"]}),
                     lose("C", 3, 30, 0), ("play1", {"card": "CARD.JUDGEMENT"}))
        causes, f = read(log)
        self.assertEqual(causes, ["unknown", "doom", "judgement"])
        self.assertEqual(f["enemy_lost"], 67)


def me(hp):
    return {"c": "P", "you": True, "hp": hp, "max": 70, "pow": {}}


def seen(*creatures, hp=70):
    return ("snap", {"why": "play", "creatures": [me(hp), *creatures]})


def mine(d, hp):
    return ("hp", {"c": "P", "d": d, "hp": hp})


def on_me(n):
    return [("hit", {"by": "A", "t": "P", "unb": n, "blk": 0}), ("recv", {"by": "A", "t": "P", "unb": n, "blk": 0})]


class Undone(unittest.TestCase):
    def test_an_enemy_loss_taken_back_is_not_damage(self):
        log = log_of(snapshot(creature("A", 1)), lose("A", 1, 10, 20), hit("A", 1, 10),
                     seen(creature("A", 1)), lose("A", 1, 12, 18), hit("A", 1, 12))
        causes, f = read(log)
        self.assertEqual(causes, ["undone", "hit"])
        self.assertEqual((f["enemy_lost"], f["dmg_hit"], f["enemy_uncounted"]), (12, 12, 0))
        self.assertEqual(fight_hp.read(log).touched, {1})

    def test_a_death_taken_back_needs_an_id(self):
        def log(key):
            a = creature("A", 1)
            items = [seen(a), lose("A", 1, 30, 0), seen(a)]
            if key == "name":
                del a["combatId"]
                del items[1][1]["targetId"]
            return log_of(*items)

        self.assertEqual(read(log("id"))[0], ["undone"])
        self.assertEqual(read(log("name"))[0], ["unknown"])

    def test_player_damage_taken_back_does_not_count(self):
        log = log_of(snapshot(creature("A", 1)), mine(-9, 61), *on_me(9), seen(creature("A", 1)),
                     mine(-4, 66), *on_me(4))
        f = read(log)[1]
        self.assertEqual((f["taken"], f["hp_in"]), (4, 4))

    def test_an_undo_in_a_later_turn_touches_both(self):
        log = log_of(snapshot(creature("A", 1)), lose("A", 1, 10, 20), seen(creature("A", 1)))
        log[-2]["t"] = log[-1]["t"] = 2
        self.assertEqual(fight_hp.read(log).touched, {1, 2})

    def test_a_snapshot_logged_before_its_own_heal_or_loss_is_no_undo(self):
        log = log_of(snapshot(creature("A", 1)), lose("A", 1, 10, 20), seen(creature("A", 1)),
                     ("hp", {"c": "A", "targetId": 1, "d": 10, "hp": 30}))
        self.assertEqual(read(log)[0], ["unknown"])
        log = log_of(seen(creature("A", 1, 20)), ("hp", {"c": "A", "targetId": 1, "d": 10, "hp": 30}),
                     seen(creature("A", 1, 20)), lose("A", 1, 10, 20))
        self.assertEqual(read(log)[0], ["unknown"])
        self.assertEqual(fight_hp.read(log).touched, set())

    def test_only_a_minion_or_a_bot_leaves_with_another(self):
        log = log_of(snapshot(creature("Boss", 1), creature("B", 2), creature("bot1", 3)),
                     lose("Boss", 1, 30, 0), hit("Boss", 1, 30), die("Boss"),
                     lose("B", 2, 30, 0), lose("bot1", 3, 30, 0))
        self.assertEqual(read(log)[0], ["hit", "unknown", "left"])


class Robust(unittest.TestCase):
    N = 20_000

    def quick(self, *items):
        log = log_of(*items)
        start = time.perf_counter()
        got = fight_hp.read(log)
        self.assertLess(time.perf_counter() - start, 5)
        return got

    def test_many_losses_and_unmatched_hits_stay_linear(self):
        self.quick(*[lose("A", 1, 1, 10)] * self.N, *[hit("A", 1, 2)] * self.N)

    def test_same_named_enemies_alternating_stay_linear(self):
        def by_name(d, hp):
            return ("hp", {"c": "A", "d": d, "hp": hp})

        self.quick(*[x for i in range(self.N) for x in (by_name(-1, 10_000 + i), by_name(-1, 500_000 + i))])

    def test_many_player_losses_then_an_undo_stay_linear(self):
        n = self.N
        got = self.quick(seen(hp=n + 1), *[mine(-1, n - i) for i in range(n)], *[on_me(2)[0]] * n,
                         seen(hp=n + 1))
        self.assertEqual(len(got.undone), n)

    def test_a_bad_turn_number_builds_no_huge_range(self):
        log = log_of(snapshot(creature("A", 1)), lose("A", 1, 10, 20), seen(creature("A", 1)))
        log[-2]["t"] = 1_798_000_000
        start = time.perf_counter()
        self.assertEqual(fight_hp.read(log).touched, {1, 1_798_000_000})  # the two turns the events name
        self.assertLess(time.perf_counter() - start, 1)

    def test_wrong_types_read_as_absent(self):
        odd = creature("A", 1)
        fight_hp.read(log_of(
            ("snap", {"creatures": [5, {**odd, "hp": "x", "max": "y", "pow": 7, "move": [], "combatId": [1],
                                        "c": {}}]}), ("snap", {"creatures": 5}), ("hp", "text"),
            ("hp", {"c": "A", "targetId": [1], "d": "x", "hp": [2]}), ("hp", {"c": [], "d": -1, "hp": 1}),
            ("hp", {"c": "P", "targetSlot": [0], "d": "x", "hp": 1}),
            ("hit", {"by": "P", "t": "A", "targetId": {}, "unb": "x"}), ("hit", {"t": "P", "unb": "x"}),
            lose("A", 1, 30, 0), ("doom", {"c": 5}), ("die", {"c": []})))

    def test_a_snapshot_two_hits_ahead_is_no_undo(self):
        log = log_of(snapshot(creature("A", 1, 40, 40)), lose("A", 1, 20, 20), seen(creature("A", 1, 0, 40)),
                     lose("A", 1, 10, 10), lose("A", 1, 10, 0))
        self.assertEqual(fight_hp.read(log).touched, set())
        log = log_of(snapshot(creature("A", 1, 40, 40)), lose("A", 1, 20, 20), seen(creature("A", 1, 40, 40)),
                     seen(creature("A", 1, 20, 40)), lose("A", 1, 10, 10))
        self.assertEqual(read(log)[0], ["undone", "unknown"])


def power(name, i, p, d, n, slot=None, **more):
    a = {"c": name, "targetId": i, "p": f"POWER.{p}_POWER", "d": d, "n": n, **more}
    return ("pow", a if slot is None else {**a, "sourceSlot": slot})


def blow(i, unb, ovk=0, **more):
    """A hit with no dealer: its hp event and the hit."""
    return [lose("A", i, unb, 0 if ovk else None), ("hit", {"by": "", "t": "A", "targetId": i, "enemy": True,
                                                          "unb": unb, "ovk": ovk, **more})]


def play(action, card, slot, i=1, *inside):
    """A card: action0, its effects carrying the action, then play1."""
    a = {"sourceSlot": slot, "targetId": i}
    return [("action0", {"id": action, **a}), *[(k, {**x, "action": action}) for k, x in inside],
            ("play1", {"card": card, "action": action, **a})]


def side(kind, who):
    return (kind, {"side": who})


def haunt(slot, n):
    return ("pow", {"c": "P", "targetSlot": slot, "p": "POWER.HAUNT_POWER", "d": n, "n": n})


def owned(*items, slots=2):
    """(HP per seat, [(HP, reason) nobody's])."""
    log = log_of(*items)
    left = {}
    for e in log:  # a loss given no HP left follows on from the creature's last one
        a = e["a"]
        if e["k"] == "hp" and a and a.get("hp", 0) is None:
            a["hp"] = left[a["targetId"]] = left.get(a["targetId"], 1000) + a["d"]
    got, nobody = fight_hp.owners(log, fight_hp.read(log), slots)
    return got, [(hp, why) for _, hp, why in nobody]


def poison(amount, slot, held, i=1):
    return power("A", i, "POISON", amount, held, slot)


TICK = power("A", 1, "POISON", -1, 9)


class Owners(unittest.TestCase):
    def test_shared_poison_splits_the_tick_by_share(self):
        self.assertEqual(owned(poison(6, 0, 6), poison(4, 1, 10), side("side0", "Enemy"), *blow(1, 10), TICK),
                         ([6, 4], []))

    def test_the_decrement_can_come_long_after_the_hit_and_the_hit_can_be_capped(self):
        noise = [("damageCalc", {})] * 15
        self.assertEqual(owned(poison(10, 1, 10), side("side0", "Enemy"), *blow(1, 10), *noise, TICK), ([0, 10], []))
        self.assertEqual(owned(poison(10, 1, 10), *blow(1, 1), *noise, TICK), ([0, 1], []))

    def test_demise_equal_to_poison_after_a_tick_with_the_side_end_logged_late(self):
        got = owned(poison(6, 0, 6), power("A", 1, "DEMISE", 5, 5, 1), side("side0", "Enemy"),
                    *blow(1, 6), power("A", 1, "POISON", -1, 5), *blow(1, 5), ("damageCalc", {}),
                    side("side1", "Enemy"))
        self.assertEqual(got, ([6, 5], []))

    def test_poison_equal_to_demise_the_other_way_round(self):
        got = owned(poison(5, 0, 5), power("A", 1, "DEMISE", 5, 5, 1), side("side0", "Enemy"), *blow(1, 5),
                    power("A", 1, "POISON", -1, 4), *blow(1, 5), side("side1", "Enemy"), side("side0", "Player"))
        self.assertEqual(got, ([5, 5], []))

    def test_haunt_equal_to_a_demise_stack_in_the_players_turn(self):
        got = owned(power("A", 1, "DEMISE", 7, 7, 0), haunt(1, 7), side("side0", "Player"),
                    *play(3, "CARD.SOUL", 1, 1, *blow(1, 7)))
        self.assertEqual(got, ([0, 7], []))

    def test_a_lethal_outbreak_is_poison_though_another_players_demise_is_equal(self):
        got = owned(power("A", 1, "DEMISE", 9, 9, 0), side("side0", "Player"),
                    *play(3, "CARD.OUTBREAK", 1, 1, poison(9, 1, 9), *blow(1, 9, ovk=0)), ("win", {}))
        self.assertEqual(got, ([0, 9], []))

    def test_strangle_is_the_amount_from_before_the_card(self):
        strangle = lambda n: power("A", 1, "STRANGLE", 2, n, 1)
        got = owned(strangle(2), *play(3, "CARD.STRANGLE", 1, 1, strangle(4), *blow(1, 2)))
        self.assertEqual(got, ([0, 2], []))

    def test_a_repeated_strangle_hits_for_the_stack_the_first_play_left(self):
        def strangle(n):
            return ("pow", {**power("A", 1, "STRANGLE", 2, n, 1)[1], "action": 3})
        a = {"sourceSlot": 1, "targetId": 1}
        again = ("play1", {"card": "CARD.STRANGLE", "action": 3, **a})
        hits = [(k, {**x, "action": 3}) for k, x in blow(1, 2)]
        for name, between, after in (("play1 logged between", [again, strangle(4)], [again]),
                                     ("both gains first", [strangle(4)], [again, again])):
            with self.subTest(name):
                got = owned(("action0", {"id": 3, **a}), strangle(2), *between, *hits, *after)
                self.assertEqual(got, ([0, 2], []))

    def test_shares_stay_exact_through_the_rounding(self):
        ticks = [x for n in (7, 6, 5, 4) for x in (*blow(1, n), power("A", 1, "POISON", -1, n - 1))]
        got = owned(power("A", 1, "STRANGLE", 2, 2, 0), *play(3, "CARD.STRIKE", 0, 1, *blow(1, 2)),
                    poison(5, 0, 5), poison(2, 1, 7), *ticks)
        self.assertEqual(got, ([18, 6], []))

    def test_poison_that_logged_no_loss_on_a_survivor_does_not_block_demise(self):
        got = owned(poison(1, 0, 1), power("A", 1, "DEMISE", 9, 9, 1), side("side0", "Enemy"), *blow(1, 1),
                    side("side0", "Player"))
        self.assertEqual(got, ([0, 1], []))

    def test_misery_copies_the_shares_from_before_its_attack(self):
        copy = lambda p, d: power("B", 2, p, d, d, 1, card="CARD.MISERY")
        attack = power("A", 1, "DOOM", 5, 9, 1, card="CARD.MISERY")  # added on the attack: not copied
        got = owned(power("A", 1, "DOOM", 4, 4, 0),
                    *play(3, "CARD.MISERY", 1, 1, attack, copy("DOOM", 4)),
                    ("hp", {"c": "B", "targetId": 2, "d": -20, "hp": 0}), ("doom", {"c": ["B"]}))
        self.assertEqual(got, ([20, 0], []))

    def test_a_raised_misery_copy_gives_the_rise_to_who_the_event_names(self):
        got = owned(poison(6, 0, 6),
                    *play(3, "CARD.MISERY", 1, 1, power("B", 2, "POISON", 8, 8, 1, card="CARD.MISERY")),
                    lose("B", 2, 8, 22), ("hit", {"by": "", "t": "B", "targetId": 2, "unb": 8}),
                    power("B", 2, "POISON", -1, 7))
        self.assertEqual(got, ([6, 2], []))

    def test_misery_takes_its_own_target_not_another_stack_of_the_same_size(self):
        copy = power("C", 3, "POISON", 4, 4, 0, card="CARD.MISERY")
        got = owned(poison(4, 0, 4), power("B", 2, "POISON", 4, 4, 1), *play(3, "CARD.MISERY", 0, 2, copy),
                    lose("C", 3, 4, 26), ("hit", {"by": "", "t": "C", "targetId": 3, "unb": 4}),
                    power("C", 3, "POISON", -1, 3))
        self.assertEqual(got, ([0, 4], []))

    def test_a_loss_that_does_not_add_up_leaves_the_stack_unknown(self):
        got = owned(poison(10, 1, 10), power("A", 1, "POISON", -1, 7), *blow(1, 7),
                    power("A", 1, "POISON", -1, 6))
        self.assertEqual(got, ([0, 0], [(7, "unknown applier")]))

    def test_a_doom_kill_is_shared(self):
        got = owned(power("A", 1, "DOOM", 10, 10, 0), power("A", 1, "DOOM", 30, 40, 1),
                    lose("A", 1, 30, 0), ("doom", {"c": ["A"]}))
        self.assertEqual(got, ([8, 22], []))

    def test_a_stack_that_vanished_with_no_event_starts_over(self):
        for gone in ([], [snapshot(creature("A", 1))]):
            with self.subTest(gone):
                got = owned(poison(6, 0, 6), *gone, poison(4, 1, 4), *blow(1, 4), TICK)
                self.assertEqual(got, ([0, 4], []))

    def test_two_sources_that_fit_leave_it_to_nobody(self):
        got = owned(haunt(0, 3), power("A", 1, "STRANGLE", 3, 3, 0), haunt(1, 3),
                    *play(3, "CARD.SOUL", 1, 1, *blow(1, 3)))
        self.assertEqual(got, ([0, 3], []), "another seat's stacks are no candidates")
        got = owned(poison(3, 1, 3), haunt(0, 3), *play(3, "CARD.SOUL", 0, 1, *blow(1, 2, ovk=1)), slots=2)
        self.assertEqual(got, ([0, 0], [(2, "more than one source fits")]))

    def test_the_whole_fight_is_rounded_once(self):
        # Four 1 HP ticks, each a third per seat: 4/3 each, so one HP is left over for the lowest seat.
        ticks = [x for n in (8, 7, 6, 5) for x in (*blow(1, 1), power("A", 1, "POISON", -1, n))]
        got = owned(poison(3, 0, 3), poison(3, 1, 6), poison(3, 2, 9), *ticks, slots=3)
        self.assertEqual(got, ([2, 1, 1], []))

    def test_an_unknown_applier_is_credited_to_nobody(self):
        got = owned(poison(5, None, 5), poison(5, 0, 10), *blow(1, 10), TICK)
        self.assertEqual(got, ([5, 0], [(5, "unknown applier")]))

    def test_missing_and_wrong_typed_fields_are_tolerated(self):
        odd = [("pow", {}), ("pow", {"c": ["A"], "p": 3, "d": "4", "n": None, "sourceSlot": "0"}),
               ("pow", {"c": "A", "targetId": [1], "p": "POWER.POISON_POWER", "d": 4, "n": 4, "sourceSlot": True}),
               ("action0", {"id": {}}), ("play1", {"card": 5, "action": [], "sourceSlot": {}}),
               ("side1", {}), ("snap", {"creatures": [None, {"c": 1, "pow": []}]}),
               ("damageResolved", {"damageId": [], "hpLost": "x"}), ("hit", {"by": None, "t": "A", "unb": "3"}),
               ("hit", {}), ("hp", {"c": "A", "d": "x"}), ("hp", None)]
        self.assertEqual(owned(*odd)[0], [0, 0])

    def test_a_solo_log_publishes_what_it_did(self):
        log = log_of(snapshot(creature("A", 1)), poison(6, 0, 6), *blow(1, 6), TICK)
        _, f = read(log)
        self.assertEqual((f["damageBySlot"], f["enemy_lost"]), (None, 6))


def given(p, giver, holder, d, n):
    return ("pow", {"c": "P", "p": f"POWER.{p}_POWER", "d": d, "n": n, "sourceSlot": giver, "targetSlot": holder})


def concoct(giver, holder, d=3, n=None):
    return given("CONCOCT", giver, holder, d, d if n is None else n)


def added(holder, d, held, action=7):
    more = {} if action is None else {"action": action}
    return power("A", 1, "POISON", d, held, holder, card="", **more)


def swung(holder, unb=5, action=7, card="CARD.STRIKE_SILENT"):
    more = {} if action is None else {"action": action}
    return ("hit", {"by": "P", "t": "A", "targetId": 1, "enemy": True, "unb": unb, "sourceSlot": holder,
                    "card": card, **more})


def tick(n):
    return [*blow(1, n), power("A", 1, "POISON", -1, n - 1)]


class Concoct(unittest.TestCase):
    def counted(self, *items, slots=2, build="v0.115.0"):
        log = log_of(*items)
        left = {}
        for e in log:
            a = e["a"]
            if e["k"] == "hp" and a.get("hp", 0) is None:
                a["hp"] = left[a["targetId"]] = left.get(a["targetId"], 1000) + a["d"]
        how = Counter()
        got, _ = fight_hp.owners(log, fight_hp.read(log), slots, concoct_count=how, build=build)
        return got, dict(how)

    def test_the_poison_is_the_concoct_players(self):
        got = self.counted(concoct(0, 1), swung(1), added(1, 3, 3), *tick(3))
        self.assertEqual(got, ([3, 0], {"proven": 1}))

    def test_the_hit_can_be_logged_after_the_poison(self):
        got = self.counted(concoct(0, 1), added(1, 3, 3), swung(1), *tick(3))
        self.assertEqual(got, ([3, 0], {"proven": 1}))

    def test_one_poison_for_each_hit(self):
        got = self.counted(concoct(0, 1), swung(1), added(1, 3, 3), added(1, 3, 6), *tick(6))
        self.assertEqual(got, ([3, 3], {"proven": 1, "amount_only": 1}))

    def test_without_the_hit_or_an_action_id_nothing_moves(self):
        for items in ([added(1, 3, 3)], [added(1, 3, 3), swung(1, unb=0)], [added(1, 3, 3), swung(1, action=8)],
                      [added(1, 3, 3), swung(1, card="")], [added(1, 3, 3, action=None), swung(1, action=None)]):
            with self.subTest(items=items):
                got = self.counted(concoct(0, 1), *items, *tick(3))
                self.assertEqual(got, ([0, 3], {"amount_only": 1}))

    def test_envenom_of_the_same_amount_and_corrosive_wave_prove_nothing(self):
        for other in (given("ENVENOM", 1, 1, 3, 3), given("CORROSIVE_WAVE", 1, 1, 2, 2)):
            with self.subTest(other=other):
                got = self.counted(concoct(0, 1), other, swung(1), added(1, 3, 3), *tick(3))
                self.assertEqual(got, ([0, 3], {"amount_only": 1}))

    def test_envenom_of_another_amount_stays_the_attackers(self):
        got = self.counted(concoct(0, 1), given("ENVENOM", 1, 1, 1, 1), swung(1), added(1, 1, 1), added(1, 3, 4),
                           *tick(4))
        self.assertEqual(got, ([3, 1], {"not_tied": 1, "proven": 1}))

    def test_two_givers_share_by_amount(self):
        got = self.counted(concoct(0, 2), concoct(1, 2, 4, 7), swung(2), added(2, 7, 7), *tick(7), slots=3)
        self.assertEqual(got, ([3, 4, 0], {"proven": 1}))

    def test_snecko_skull_adds_one_only_when_the_holder_is_known_to_have_it(self):
        skull = ("snap", {"creatures": [], "you": [{"slot": 1, "relics": [{"id": "RELIC.SNECKO_SKULL"}]}]})
        got = self.counted(skull, concoct(0, 1), swung(1), added(1, 4, 4), *tick(4))
        self.assertEqual(got, ([4, 0], {"proven": 1}))
        got = self.counted(concoct(0, 1), swung(1), added(1, 4, 4), *tick(4))
        self.assertEqual(got, ([0, 4], {"not_tied": 1}))

    def test_both_checked_versions_credit_it(self):
        for build in ("v0.114.0", "v0.115.0"):
            with self.subTest(build=build):
                got = self.counted(concoct(0, 1), swung(1), added(1, 3, 3), *tick(3), build=build)
                self.assertEqual(got, ([3, 0], {"proven": 1}))

    def test_an_unchecked_version_leaves_it_with_the_attacker(self):
        for build in ("v0.113.1", "v0.116.0", None, ["v0.115.0"]):
            with self.subTest(build=build):
                got = self.counted(concoct(0, 1), swung(1), added(1, 3, 3), *tick(3), build=build)
                self.assertEqual(got, ([0, 3], {"unchecked_version": 1}))

    def test_concoct_ends_with_the_enemies_turn(self):
        got = self.counted(concoct(0, 1), side("side1", "Enemy"), swung(1), added(1, 3, 3), *tick(3))
        self.assertEqual(got, ([0, 3], {}))

    def test_each_power_ends_at_its_own_side_end(self):
        """Corrosive Wave goes as its owner's turn ends, Concoct only as the enemies' does: in an extra turn
        only Concoct is left."""
        wave = given("CORROSIVE_WAVE", 1, 1, 2, 2)
        got = self.counted(concoct(0, 1), wave, side("side1", "Player"), swung(1), added(1, 3, 3), *tick(3))
        self.assertEqual(got, ([3, 0], {"proven": 1}))
        got = self.counted(wave, side("side1", "Enemy"), concoct(0, 1), swung(1), added(1, 3, 3), *tick(3))
        self.assertEqual(got, ([0, 3], {"amount_only": 1}))

    def test_the_total_is_unchanged_and_a_solo_log_is_left_alone(self):
        items = [poison(2, 0, 2), concoct(0, 1), swung(1), added(1, 3, 5), *tick(5)]
        got, _ = self.counted(*items)
        plain, _ = self.counted(*[x for x in items if x[1].get("p") != "POWER.CONCOCT_POWER"])
        self.assertEqual((got, plain), ([5, 0], [2, 3]))
        self.assertEqual(sum(got), sum(plain))
        self.assertEqual(self.counted(concoct(0, 0), swung(0), added(0, 3, 3), *tick(3), slots=1), ([3], {}))


if __name__ == "__main__":
    unittest.main()
