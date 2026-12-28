"""What each enemy HP loss is put down to: one small scripted fight per cause."""
import sys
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


def creature(name, i, hp=30, mx=30, move="BITE_MOVE"):
    return {"c": name, "combatId": i, "you": False, "hp": hp, "max": mx, "move": move, "pow": {}}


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
        log = log_of(snapshot(creature("Boss", 1), creature("minion", 2)),
                     lose("Boss", 1, 30, 0), hit("Boss", 1, 30), die("Boss"),
                     lose("minion", 2, 30, 0), die("minion"))
        causes, f = read(log)
        self.assertEqual(causes, ["hit", "left"])
        self.assertEqual((f["enemy_lost"], f["killed"], f["enemy_uncounted"]), (30, ["Boss"], 30))

    def test_a_minion_hit_right_after_its_leader_died_counts(self):
        log = log_of(snapshot(creature("Boss", 1), creature("minion", 2)),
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


if __name__ == "__main__":
    unittest.main()
