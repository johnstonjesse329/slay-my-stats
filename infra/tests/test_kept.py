"""Undone turns (tools/power_curve/kept.py) and what measured.py and records.py do with them, on small
made-up logs.

    infra\\.venv\\Scripts\\python.exe -m unittest infra.tests.test_kept
"""
import sys
import unittest
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(REPO), str(REPO / "infra" / "lambda" / "ingest"), str(REPO / "tools" / "power_curve")]

import measured  # noqa: E402
import kept  # noqa: E402
import records  # noqa: E402


def log(*items):
    items = [("fight0", {"enc": "ENCOUNTER.TOAD"}), ("action0", {}), *items, ("fight1", {})]  # action0: a log with gains
    return [{"q": q, "f": 0, "t": 1, "k": k, "a": a} for q, (k, a) in enumerate(items)]


def turn(n=1, energy=3):
    return ("turn0", {"turn": n, "energy": energy, "targetSlot": 0})


def pay(n, left):
    return ("eps", {"sourceSlot": 0, "n": n, "energy": left, "card": "CARD.A"})


def block(n):
    return ("blk", {"c": "P", "n": n})


def pile(card, source, to, instance=None):
    return ("pile", {"card": card, "from": source, "to": to, "instance": instance, "targetSlot": 0})


def toad_hp(d, hp):
    return ("hp", {"c": "toad", "targetId": 4, "enemy": True, "d": d, "hp": hp})


def blocks(events):
    return [e["a"]["n"] for e in events if e["k"] == "blk"]


class Kept(unittest.TestCase):
    def assertFinal(self, events, expected_blocks):
        before = [dict(e) for e in events]
        final, why = kept.kept(events)
        self.assertIsNone(why)
        self.assertEqual(blocks(final), expected_blocks)
        self.assertEqual(events, before, "the events given are never changed")
        return final

    def assertUntouched(self, events, why="none"):
        final, got = kept.kept(events)
        self.assertIs(final, events)
        self.assertEqual(got, why)

    def test_an_undo_within_a_turn(self):
        self.assertFinal(log(turn(), pay(1, 2), block(5), pay(1, 2), block(7)), [7])

    def test_an_undo_across_a_turn_end(self):
        def opening(n):
            return ("erese", {"turn": n, "energy": 3, "targetSlot": 0}), turn(n)

        end = ("side1", {"side": "Player", "energy": 1})
        events = log(*opening(1), pay(1, 2), pay(1, 1), block(5), end, *opening(2), block(6),
                     pay(1, 1), block(7), end, *opening(2))
        final = self.assertFinal(events, [7])
        self.assertEqual([e["a"]["turn"] for e in final if e["k"] == "turn0"], [1, 2])

    def test_two_undos(self):
        self.assertFinal(log(turn(), pay(1, 2), block(5), pay(1, 2), block(7),
                             pay(1, 1), block(8), pay(1, 1), block(9)), [7, 9])

    def test_an_undo_then_a_gain(self):
        gain = ("energy+", {"targetSlot": 0, "n": 2, "energy": 4})
        final = self.assertFinal(log(turn(), pay(1, 2), block(5), pay(1, 2), gain, block(7)), [7])
        self.assertEqual(sum(e["k"] == "energy+" for e in final), 1)

    def test_an_undone_energy_gain(self):
        gain = ("energy+", {"targetSlot": 0, "n": 2, "energy": 4})
        potion = ("action0", {"kind": "potion"}), gain, ("potion", {})
        final = self.assertFinal(log(turn(), pay(1, 2), *potion, pay(3, 1), block(5), pay(1, 1), block(7)), [7])
        self.assertEqual(sum(e["k"] == "energy+" for e in final), 0)

    def test_a_free_card_played_again_shows_in_the_piles(self):
        play = [pay(0, 3), pile("CARD.A", "Hand", "Play", 1)]
        done = pile("CARD.A", "Play", "Discard", 1)
        self.assertFinal(log(pile("CARD.A", "Draw", "Hand", 1), turn(), *play, block(5), done,
                             *play, block(7), done), [7])

    def test_an_undone_potion(self):
        potion = ("action0", {"kind": "potion"})
        used = ("potion", {})
        final = self.assertFinal(log(turn(), toad_hp(-5, 25), block(1), potion, toad_hp(-10, 15), used,
                                     potion, toad_hp(-10, 15), used), [1])
        self.assertEqual(sum(e["k"] == "potion" for e in final), 1)

    def test_histories_that_publish_different_figures_are_ambiguous(self):
        events = log(turn(), block(5), block(7), pay(1, 9))
        n = len(events)
        spans = [((0, 2), (3, n)), ((0, 3), (4, n))]
        with mock.patch.object(kept, "_signed", return_value=True), mock.patch.object(kept, "_search", return_value=spans):
            self.assertUntouched(events, "ambiguous")

    def test_no_history_explains_it(self):
        self.assertUntouched(log(pile("CARD.A", "Draw", "Hand"), turn(), pile("CARD.B", "Hand", "Discard")), "unsolved")

    def test_an_ordinary_fight_is_the_same_list(self):
        self.assertUntouched(log(turn(), pay(1, 2), block(5), pay(1, 1), block(7)))

    def test_a_multiplayer_fight_is_left_alone(self):
        events = log(turn(), pay(1, 2), pay(1, 2), ("turn0", {"turn": 1, "energy": 3, "targetSlot": 1}))
        self.assertUntouched(events)

    def test_a_snapshot_logged_just_ahead_of_a_card_leaving_the_hand(self):
        for to, disc in (("Exhaust", 0), ("Discard", 1), ("Discard", 0)):
            snap = ("snap", {"why": "turn0", "you": [{"hand": ["CARD.B"], "disc": disc}]})
            events = log(pile("CARD.CLUMSY", "Draw", "Hand"), pile("CARD.B", "Draw", "Hand"), turn(), snap,
                         pile("CARD.CLUMSY", "Hand", to))
            with self.subTest(to=to, disc=disc):
                self.assertFalse(kept._card_out_of_place(events))
                s, look = kept._State(), kept._lookahead(events)
                self.assertEqual([r for r in (kept._step(s, i, e, look) for i, e in enumerate(events)) if r], [])
                self.assertUntouched(events)


class Published(unittest.TestCase):
    UNDONE = (turn(), pay(1, 2), block(5), pay(1, 2), block(7))
    UNSOLVED = (pile("CARD.A", "Draw", "Hand"), turn(), block(5), pile("CARD.B", "Hand", "Discard"))

    def rows(self, events):
        return measured.measured({"v": 3, "log": events}, [{"floor": 1, "turns": 1, "enc": "ENCOUNTER.TOAD"}],
                                 build="v0.114.0")

    def test_final_log(self):
        events = log(*self.UNDONE)
        final, whys = measured.final_log(events, [])
        self.assertEqual((blocks(final), whys), ([7], {}))
        events = log(*self.UNSOLVED)
        final, whys = measured.final_log(events, [])
        self.assertIs(final, events)
        self.assertEqual(whys, {0: "unsolved"})

    def test_an_unsettled_fight_has_no_figures_that_could_be_wrong(self):
        hit = toad_hp(-10, 20)
        (row,) = self.rows(log(*self.UNSOLVED, hit))
        self.assertEqual(set(row) & set(measured._UNSETTLED), set())
        self.assertIn("removed", row)
        (row,) = self.rows(log(*self.UNDONE, hit))
        self.assertEqual(row["spent"], 1)

    def records_of(self, events):
        return records.records({"v": 3, "log": events}, 0)

    def test_records_count_the_turns_that_replaced_undone_ones(self):
        got = self.records_of(log(*self.UNDONE))
        self.assertEqual((got["blockTotal"], got["blockInTurn"]["n"]), (7, 7))
        self.assertEqual(got["events"], len(log(*self.UNDONE)))

    def test_an_unsettled_fight_gives_no_block_total(self):
        self.assertIsNone(self.records_of(log(*self.UNSOLVED))["blockTotal"])


if __name__ == "__main__":
    unittest.main()
