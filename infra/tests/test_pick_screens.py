import contextlib
import io
import json
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "lambda" / "ingest"))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))

import benchmark
import pick_screens
from test_benchmark import MemStore, NOW, PLAYER_A, profile, raw_key, run_doc, upload
import fixture_ids

_IDS = fixture_ids.table("CARD.DEFEND", "CARD.STRIKE", "CARD.W", "CARD.X", "CARD.Y", "CARD.Z", unknown_too=True)  # made-up IDs of these fixtures


def setUpModule():
    _IDS.start()


def tearDownModule():
    _IDS.stop()


BASIC, COMMON = 1, 2
CARDS = {"CARD.STRIKE": [1, BASIC], "CARD.DEFEND": [2, BASIC], "CARD.X": [1, COMMON], "CARD.Y": [2, COMMON],
         "CARD.Z": [2, COMMON], "CARD.W": [1, COMMON]}


def card(cid, level=0):
    return {"id": cid, **({"current_upgrade_level": level} if level else {})}


def floor(kind, **stats):
    return {"map_point_type": kind, "player_stats": [stats]}


def choices(*offers):
    return [{"card": card(c, lvl), "was_picked": picked} for c, lvl, picked in offers]


def synthetic():
    """Start STRIKE, DEFEND. Floor 1 offers X/Y and takes X. Floor 2 upgrades X. Floor 3 removes DEFEND and
    transforms STRIKE into Z. Floor 4 offers W and takes nothing. Floor 5 (a shop) gains Y then downgrades it."""
    return {"start_time": 1, "win": True, "ascension": 3, "build_id": "v0.114.1",
            "players": [{"character": "CHARACTER.FOOL",
                         "deck": [card("CARD.Z"), card("CARD.X", 1), card("CARD.Y")]}],
            "map_point_history": [[
                floor("monster", cards_gained=[card("CARD.X")],
                      card_choices=choices(("CARD.X", 0, True), ("CARD.Y", 0, False))),
                floor("rest_site", upgraded_cards=["CARD.X"]),
                floor("event", cards_removed=[card("CARD.DEFEND")],
                      cards_transformed=[{"original_card": card("CARD.STRIKE"), "final_card": card("CARD.Z")}]),
                floor("elite", card_choices=choices(("CARD.W", 0, False))),
                floor("shop", cards_gained=[card("CARD.Y")]),
            ]]}


class RunScreens(unittest.TestCase):
    def test_rebuilds_each_screen_from_the_final_deck_backwards(self):
        got = pick_screens.run_screens(synthetic(), CARDS)
        self.assertEqual((got["character"], got["ascension"], got["build"], got["won"], got["deck_size"]),
                         ("FOOL", 3, "v0.114.1", True, 3))
        first, second = got["screens"]
        self.assertEqual((first["act"], first["floor"]), (1, 1))
        self.assertEqual(sorted(first["deck"]), [["CARD.DEFEND", 0], ["CARD.STRIKE", 0]])
        self.assertEqual(first["offered"], [["CARD.X", 0, True], ["CARD.Y", 0, False]])
        self.assertEqual((second["act"], second["floor"]), (1, 4))
        self.assertEqual(sorted(second["deck"]), [["CARD.X", 1], ["CARD.Z", 0]])
        self.assertEqual(second["offered"], [["CARD.W", 0, False]])

    def test_downgrade_is_undone_upwards(self):
        raw = synthetic()
        raw["players"][0]["deck"] = [card("CARD.Z"), card("CARD.X", 1), card("CARD.Y")]
        raw["map_point_history"][0][4] = floor("shop", downgraded_cards=["CARD.Y"], cards_gained=[card("CARD.Y", 1)])
        raw["players"][0]["deck"][2] = card("CARD.Y")  # ends at level 0 after the downgrade from 1
        screens = pick_screens.run_screens(raw, CARDS)["screens"]
        self.assertEqual(len(screens), 2)

    def test_a_take_that_misses_is_lost(self):
        raw = synthetic()
        raw["players"][0]["deck"] = [card("CARD.Z"), card("CARD.X", 1)]  # the gained Y is not in the deck
        self.assertIsNone(pick_screens.run_screens(raw, CARDS))

    def test_a_level_that_misses_is_lost(self):
        raw = synthetic()
        raw["map_point_history"][0][1] = floor("rest_site", upgraded_cards=["CARD.W"])
        self.assertIsNone(pick_screens.run_screens(raw, CARDS))

    def test_a_start_deck_with_more_than_two_non_basic_cards_is_dropped(self):
        raw = {"start_time": 1, "win": True, "players": [{"character": "CHARACTER.FOOL",
               "deck": [card("CARD.X"), card("CARD.Y"), card("CARD.Z")]}], "map_point_history": [[floor("monster")]]}
        self.assertIsNone(pick_screens.run_screens(raw, CARDS))
        self.assertEqual(pick_screens.run_screens(raw, {**CARDS, "CARD.Z": [2, BASIC]})["screens"], [])

    def test_only_solo_standard_runs(self):
        raw = synthetic()
        self.assertIsNone(pick_screens.run_screens({**raw, "game_mode": "daily"}, CARDS))
        self.assertIsNone(pick_screens.run_screens({**raw, "players": raw["players"] * 2}, CARDS))

    def test_current_compares_versions_numerically(self):
        self.assertTrue(pick_screens.current("FOOL", "v0.114.0"))
        self.assertFalse(pick_screens.current("FOOL", "v0.113.9"))
        self.assertTrue(pick_screens.current("FOOL", "v0.200.0"))
        self.assertTrue(pick_screens.current("SILENT", "v0.111.0"))
        self.assertFalse(pick_screens.current("SILENT", "v0.99.0"))
        self.assertFalse(pick_screens.current("SILENT", None))


class PickRuns(unittest.TestCase):
    """The benchmark keeps only winning runs' screens and publishes the OP and Hype ones."""

    def setUp(self):
        for patcher in (mock.patch.object(benchmark.time, "time", return_value=NOW),
                        mock.patch.object(benchmark.fight_demand, "monster_data", return_value={}),
                        mock.patch.object(benchmark, "pick_cards", return_value=CARDS)):
            patcher.start()
            self.addCleanup(patcher.stop)

    def raw(self, start, win=True):
        return {**synthetic(), "start_time": start, "win": win, "map_point_history": synthetic()["map_point_history"]}

    def test_only_won_runs_carry_screens(self):
        store = MemStore({raw_key(PLAYER_A, 1): upload(self.raw(5), self.raw(6, win=False))})
        runs = benchmark.upload_fights(store, raw_key(PLAYER_A, 1))
        self.assertIn("pick", runs[5])
        self.assertNotIn("pick", runs[6])
        self.assertEqual(runs[5]["pick"]["screens"][0]["offered"][0], ["CARD.X", 0, True])

    def test_an_assisted_run_carries_no_screens_or_fights(self):
        auto = {**self.raw(5), "slay_my_stats_mod": {"mods": [{"id": "SpireAdvisor", "version": "1"}]}}
        base = {**self.raw(6), "slay_my_stats_mod": {"mods": [{"id": "BaseLib", "version": "1"}]}}
        store = MemStore({raw_key(PLAYER_A, 1): upload(auto, base)})
        runs = benchmark.upload_fights(store, raw_key(PLAYER_A, 1))
        self.assertEqual(runs[5], {"fights": [], "assisted": True})
        self.assertIn("pick", runs[6])

    def test_a_broken_run_keeps_its_fights(self):
        with mock.patch.object(benchmark.pick_screens, "run_screens", side_effect=KeyError("x")), \
                contextlib.redirect_stdout(io.StringIO()):
            runs = benchmark.upload_fights(MemStore({raw_key(PLAYER_A, 1): upload(self.raw(5))}), raw_key(PLAYER_A, 1))
        self.assertIn("fights", runs[5])
        self.assertNotIn("pick", runs[5])

    def test_publishes_op_double_hype_and_mid_single_and_the_rest_not(self):
        def pick(character="FOOL", build="v0.114.0", size=20):
            return {"character": character, "ascension": 3, "build": build, "deck_size": size,
                    "screens": [{"act": 1, "floor": 2, "deck": [["CARD.STRIKE", 0]], "offered": [["CARD.X", 0, True]]}]}
        picks = {("a", 1): pick(), ("a", 2): pick(), ("a", 3): pick(), ("a", 4): pick(size=71),
                 ("a", 5): pick(build="v0.113.0"), ("a", 6): pick(), ("a", 7): pick()}
        by_run = {key: [{"f": key[1]}] for key in picks}
        readings = {1: {"op": True, "verdict": "ahead"}, 2: {"op": False, "verdict": "ahead"},
                    3: {"op": False, "verdict": "meeting"}, 4: {"op": True, "verdict": "ahead"},
                    5: {"op": True, "verdict": "ahead"}, 6: None, 7: {"op": False, "verdict": "behind"}}
        store = MemStore()
        with mock.patch.object(benchmark, "act_readings", side_effect=lambda fights, *a: fights[0]["f"]), \
                mock.patch.object(benchmark, "run_reading", side_effect=lambda n, cuts: readings[n]), \
                contextlib.redirect_stdout(io.StringIO()):
            benchmark.publish_pick_screens(store, by_run, picks, {"encounters": {}, "cuts": {}}, NOW)
        doc = benchmark._unpack(store.objects[benchmark.PICK_SCREENS_KEY])
        self.assertEqual((doc["v"], doc["built"]), (1, NOW))
        self.assertEqual([(r["run"], r["wt"], r["top"]) for r in doc["runs"]],
                         [("0", 2, True), ("1", 1, True), ("2", 1, False)])  # OP, Hype, Mid
        self.assertEqual(set(doc["runs"][0]), {"run", "character", "ascension", "build", "wt", "top", "screens"})

    def test_starts_the_training_function_when_named(self):
        client = mock.Mock()
        fake = mock.Mock(client=mock.Mock(return_value=client))
        with mock.patch.dict(sys.modules, {"boto3": fake}), mock.patch.dict("os.environ", {"PICK_MODEL_FUNCTION": "fn"}), \
                contextlib.redirect_stdout(io.StringIO()):
            benchmark.publish_pick_screens(MemStore(), {}, {}, {"encounters": {}, "cuts": {}}, NOW)
        client.invoke.assert_called_once_with(FunctionName="fn", InvocationType="Event", Payload=b"{}")

    def test_the_cache_version_covers_the_pick_code(self):
        self.assertEqual(len(benchmark.CACHE_VERSION), 16)


if __name__ == "__main__":
    unittest.main()
