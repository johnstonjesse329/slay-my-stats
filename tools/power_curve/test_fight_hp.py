"""What each enemy HP loss is put down to: one small scripted fight per cause."""
import sys
import time
import unittest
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


if __name__ == "__main__":
    unittest.main()
