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
import showcase  # noqa: E402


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


class Certainty(unittest.TestCase):
    UNDONE = (turn(), pay(1, 2), block(5), pay(1, 2), block(7))

    def why(self, events, *args):
        final, why = kept.kept(events, *args)
        if why is not None:
            self.assertIs(final, events)
        return why

    def mocked(self, events, spans, turns=None, sign="turns"):
        with mock.patch.object(kept, "_signed", return_value=sign), mock.patch.object(kept, "_search", return_value=spans):
            return self.why(events, turns)

    def test_a_recorder_gap_is_never_rewritten(self):
        self.assertEqual(self.why(log(*self.UNDONE, ("err", {}))), "gap")
        self.assertEqual(self.why(log(*self.UNDONE), None, True), "gap")
        self.assertEqual(self.why(log(turn(), pay(1, 2), ("err", {}))), "none")
        events = log(*self.UNDONE)
        flagged = measured.incomplete_fights(events, {"incompleteFights": [0]})
        self.assertEqual(measured.final_log(events, [], flagged)[1], {0: "gap"})

    def test_the_turn_count_must_match(self):
        self.assertEqual(self.why(log(*self.UNDONE), 2), "turns")
        self.assertIsNone(self.why(log(*self.UNDONE), 1))
        events = log(turn(), turn(2), pay(1, 2))
        n = len(events)
        self.assertEqual(self.mocked(events, [((0, 2), (3, n)), ((0, 4), (5, n))]), "ambiguous")

    def test_every_history_left_must_publish_the_same(self):
        events = log(turn(), block(5), block(7), pay(1, 2))
        n = len(events)
        self.assertEqual(self.mocked(events, [((0, 3), (4, n)), ((0, 3), (5, n))]), "ambiguous")

    def test_a_block_snapshot_drops_a_history_that_counts_too_much(self):
        end = ("snap", {"why": "side1", "creatures": [{"you": True, "blk": 7}]})
        events = log(turn(), ("blkc", {"c": "P"}), block(5), block(7), end)
        n = len(events)
        self.assertTrue(kept._over_block(events))
        with mock.patch.object(kept, "_signed", return_value="turns"), \
                mock.patch.object(kept, "_search", return_value=[((0, 4), (5, n)), ((0, 1), (2, n))]):
            final, why = kept.kept(events)
        self.assertEqual((why, blocks(final)), (None, [7]))

    def test_a_play_naming_another_turn_contradicts_the_state(self):
        state = kept._State()
        state.level, state.reset = 3, 2
        play = {"k": "play1", "a": {"playerTurn": 1}}
        self.assertEqual(kept._step(state, 0, play, {}), "turn")
        state.level = None  # between turns the events may already name the next one
        self.assertIsNone(kept._step(state, 0, play, {}))

    def test_an_hp_or_turn_sign_that_fits_as_it_stands_is_unsettled(self):
        events = log(turn(), pay(1, 2))
        whole = [((0, len(events)),)]
        self.assertEqual(self.mocked(events, whole), "fits")
        self.assertEqual(self.mocked(events, whole, sign="cards"), "none")

    def test_an_undo_never_goes_back_to_before_a_turns_opening(self):
        events = log(("side2", {"side": "Player"}), turn(), pay(1, 2))
        self.assertNotIn(3, kept._boundaries(events))
        self.assertIn(4, kept._boundaries(events))

    def test_published_takes_missing_fields(self):
        kept._published(log(turn(), ("hit", {"t": "toad", "card": None}), ("hit", {"t": "toad", "card": "CARD.A"})))


def hit_toad(n):
    return ("hit", {"by": "P", "t": "toad", "enemy": True, "total": n, "unb": n, "ovk": 0, "card": "CARD.A"})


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
        floors = []
        rows = measured.measured({"v": 3, "log": log(*self.UNSOLVED, hit)},
                                 [{"floor": 1, "turns": 1, "enc": "ENCOUNTER.TOAD"}], build="v0.114.0",
                                 unsettled_floors=floors)
        self.assertEqual((rows, floors), ([], [2]))
        (row,) = self.rows(log(*self.UNDONE, hit))
        self.assertEqual(row["spent"], 1)

    def test_an_ambiguous_fight_keeps_only_what_every_version_agrees_on(self):
        events = log(turn(), hit_toad(8))
        extra = ("recv", {"by": "toad", "t": "P", "unb": 4, "blk": 0})
        versions = [events, log(turn(), hit_toad(8), extra)]
        same, _ = measured.agreed_numbers({"v": 3, "log": events}, [], versions, {}, build="v0.114.0",
                                             junk=frozenset(), seat=None)
        self.assertEqual(same["enemyTurns"], 0)
        self.assertNotIn("taken", same)
        self.assertIn("removed", same)
        self.assertNotIn("draw", same)

    def test_arrived_is_left_out_when_the_log_misses_damage(self):
        def row(file_damage, *events):
            (got,) = measured.measured(
                {"v": 3, "log": log(turn(), *events)},
                [{"floor": 1, "turns": 1, "enc": "ENCOUNTER.TOAD", "dmg": file_damage}], build="v0.114.0")
            return got

        def taken(n, by="toad"):
            return (("hit", {"by": by, "t": "P", "unb": n, "blk": 0, "ovk": 0}),
                    ("recv", {"by": by, "t": "P", "unb": n, "blk": 0}))

        self.assertIn("arrived", row(6, *taken(6)))
        self.assertIn("arrived", row(9, *taken(6), *taken(3, "P")))  # self-inflicted damage is in the file
        self.assertNotIn("arrived", row(9, *taken(6)))

    def test_what_is_lost_outside_the_turns_excuses_only_that_much(self):
        def short(file_damage, events, before=0):
            (got,) = measured.measured(
                {"v": 3, "log": events},
                [{"floor": 1, "turns": 1, "enc": "ENCOUNTER.TOAD", "dmg": file_damage, "hpBefore": 50 + before}],
                build="v0.114.0")
            return "arrived" not in got

        def fight(*events, closed=True, after=()):
            out = [("fight0", {"enc": "ENCOUNTER.TOAD", "hp": 50}), ("action0", {}), turn(), *events,
                   *([("fight1", {})] if closed else []), *after]
            return [{"q": q, "f": 0, "t": 1, "k": k, "a": a} for q, (k, a) in enumerate(out)]

        hit = ("hit", {"by": "toad", "t": "P", "unb": 6, "blk": 0, "ovk": 0})
        recv = ("recv", {"by": "toad", "t": "P", "unb": 6, "blk": 0})
        self.assertFalse(short(11, fight(hit, recv, closed=False), before=5), "open, the log complete")
        self.assertTrue(short(16, fight(hit, recv), before=1), "1 before and 9 missing")
        self.assertFalse(short(10, fight(hit, recv, after=[("hp", {"c": "P", "d": -4, "hp": 40})])))
        blow = ("hit", {"by": "P", "t": "P", "unb": 4, "blk": 0, "ovk": 2}), ("die", {"c": "P"})
        self.assertFalse(short(10, fight(hit, recv, *blow, closed=False)))
        self.assertTrue(short(19, fight(hit, recv, *blow, closed=False)), "the blow and 9 missing")

    def test_a_loss_logged_ahead_of_the_fight_is_not_missing_even_when_a_heal_hides_it(self):
        events = [("hp", {"c": "P", "d": 5, "hp": 63}), ("hp", {"c": "P", "d": -1, "hp": 62}),
                  ("fight0", {"enc": "ENCOUNTER.TOAD", "hp": 62}), ("action0", {}), turn(),
                  ("hit", {"by": "toad", "t": "P", "unb": 7, "blk": 0}),
                  ("recv", {"by": "toad", "t": "P", "unb": 7, "blk": 0}), ("fight1", {})]
        events = [{"q": q, "f": int(q > 1), "t": 1, "k": k, "a": a} for q, (k, a) in enumerate(events)]
        node = {"floor": 1, "turns": 1, "enc": "ENCOUNTER.TOAD", "dmg": 8, "hpBefore": 58}

        def arrived(events, cap=63, **change):
            (got,) = measured.measured({"v": 3, "log": events}, [{"floor": 0, "maxHp": cap}, {**node, **change}],
                                       build="v0.114.0")
            return "arrived" in got

        self.assertTrue(arrived(events))
        self.assertFalse(arrived(events, dmg=9))
        # the HP the fight opened short of is that same cut: 1 HP does not excuse a gap of 2
        self.assertTrue(arrived(events, hpBefore=63))
        self.assertFalse(arrived(events, hpBefore=63, dmg=9))
        # not a max HP cut on this floor: it leaves another HP, or the floor before ended on it
        self.assertFalse(arrived(events, cap=70))
        self.assertFalse(arrived(events, hpBefore=62))
        # a fight before with no fight1 is not in the public log, so its own loss excuses nothing
        before = [{"q": -1, "f": 0, "t": 1, "k": "fight0", "a": {"enc": "ENCOUNTER.NIBBIT"}}]
        self.assertFalse(arrived(before + events))

    def test_a_self_inflicted_death_before_a_revive_is_not_missing_damage(self):
        events = [("fight0", {"enc": "ENCOUNTER.TOAD", "hp": 4}), ("action0", {}), turn(),
                  ("hit", {"by": "P", "t": "P", "unb": 4, "blk": 0, "ovk": 2}), ("die", {"c": "P"}),
                  ("hit", {"by": "toad", "t": "P", "unb": 6, "blk": 0, "ovk": 0}),
                  ("recv", {"by": "toad", "t": "P", "unb": 6, "blk": 0})]
        events = [{"q": q, "f": 0, "t": 1, "k": k, "a": a} for q, (k, a) in enumerate(events)]
        node = {"floor": 1, "turns": 1, "enc": "ENCOUNTER.TOAD", "dmg": 10}
        (got,) = measured.measured({"v": 3, "log": events}, [node], build="v0.114.0")
        self.assertIn("arrived", got)
        (got,) = measured.measured({"v": 3, "log": events}, [{**node, "dmg": 11}], build="v0.114.0")
        self.assertNotIn("arrived", got)

    def test_an_ambiguous_fight_is_checked_for_damage_in_every_version(self):
        events = log(turn(), hit_toad(8), pay(1, 2))
        lost = ("recv", {"by": "toad", "t": "P", "unb": 4, "blk": 0})
        full = log(turn(), hit_toad(8), lost, ("side0", {"side": "Enemy"}))
        node = {"floor": 1, "turns": 1, "enc": "ENCOUNTER.TOAD", "dmg": 4}

        def read(same, versions):
            floors = []
            def final(events_, timeline, incomplete=frozenset(), candidates=None):
                candidates[0] = versions
                return events_, {0: "ambiguous"}
            def agreed(*args, **kwargs):
                got, each = real(*args, **kwargs)
                return (dict(same) if same is not None else got), each
            real = measured.agreed_numbers
            with mock.patch.object(measured, "final_log", final), mock.patch.object(measured, "agreed_numbers", agreed):
                rows = measured.measured({"v": 3, "log": events}, [node], build="v0.114.0", unsettled_floors=floors)
            return rows, floors

        rows, floors = read({"arrived": 4.0, "enemyTurns": 1}, [full, events])  # only the second misses it
        self.assertEqual((rows, floors), ([{"floor": 2, "enemyTurns": 1}], []))
        self.assertEqual(read({"arrived": 4.0}, [full, events]), ([], [2]))
        self.assertEqual(read({}, [full, full]), ([], [2]))

    def records_of(self, events):
        return records.records({"v": 3, "log": events}, 0)

    def test_records_count_the_turns_that_replaced_undone_ones(self):
        got = self.records_of(log(*self.UNDONE))
        self.assertEqual((got["blockTotal"], got["blockInTurn"]["n"]), (7, 7))
        self.assertEqual(got["events"], len(log(*self.UNDONE)))

    def test_an_unsettled_fight_gives_no_block_total_or_turn_record(self):
        hit = ("hit", {"by": "P", "t": "toad", "enemy": True, "total": 8, "unb": 8, "ovk": 2, "card": "CARD.A"})
        events = log(*self.UNSOLVED, hit)
        got = self.records_of(events)
        for key in ("blockTotal", "blockInTurn", "damageInTurn", "largestHit", "mostOverkill"):
            self.assertIsNone(got[key], key)
        self.assertEqual(showcase.turn_peaks({"log": events}), {})

    def two_fights(self, settled, unsettled, unsettled_hit):
        """A settled fight gaining `settled` Block, then one that can't be settled gaining `unsettled`."""
        def hit(n):
            return ("hit", {"by": "P", "t": "toad", "enemy": True, "total": n, "unb": n, "ovk": 0, "card": "CARD.A"})

        first = log(turn(), block(settled), hit(10))
        second = log(*self.UNSOLVED[:2], block(unsettled), self.UNSOLVED[3], hit(unsettled_hit))
        return first + [{**e, "q": e["q"] + len(first), "f": 1} for e in second]

    def test_a_record_is_kept_unless_an_unsettled_fight_could_beat_it(self):
        for unsettled, hit, kept_record in ((5, 9, True), (7, 10, True), (8, 11, False)):
            events = self.two_fights(7, unsettled, hit)
            self.assertEqual(measured.final_log(events, [])[1], {1: "unsolved"})
            got, tile = self.records_of(events), showcase.turn_peaks({"log": events})
            for key, n in (("blockInTurn", 7), ("largestHit", 10), ("damageInTurn", 10)):
                self.assertEqual(got[key] and got[key]["n"], n if kept_record else None, (key, unsettled))
            self.assertEqual((tile.get("blocked"), tile.get("hit")), (7, 10) if kept_record else (None, None))

    def test_a_tile_and_the_records_agree(self):
        events = log(*self.UNDONE)
        self.assertEqual(showcase.turn_peaks({"log": events})["blocked"], self.records_of(events)["blockInTurn"]["n"])


if __name__ == "__main__":
    unittest.main()
