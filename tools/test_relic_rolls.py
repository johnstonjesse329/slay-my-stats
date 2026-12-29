"""relic_rolls.py (what the mod logged about a multiplayer chest), its parse in run.py, and the seed replay.

    infra\\.venv\\Scripts\\python.exe -m unittest tools.test_relic_rolls
"""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "tools")]

import relic_rolls  # noqa: E402
import relic_rolls_replay  # noqa: E402
import run  # noqa: E402


def chest(**kw):
    """Three players: two roll for the first relic, the third takes the second, the last one is left over."""
    c = {"floor": 9, "relics": ["ANCHOR", "LANTERN", "VAJRA"], "votes": [0, 0, 1], "got": [1, 2, 0],
         "rolls": [{"relic": 0, "who": [0, 1], "rounds": ["SS", "SP"]}]}
    c.update(kw)
    return c


def won_by(winner):
    return {"got": [winner, 2, 1 - winner]}


class Throws(unittest.TestCase):
    def test_the_games_rule(self):
        for rounds, players, left in ((["SP"], 2, 0), (["PR"], 2, 0), (["RS"], 2, 0), (["SS", "RS"], 2, 0),
                                      (["RSP", "RRP"], 3, 2), (["RRS", "PR-"], 3, 0)):
            self.assertEqual(relic_rolls.replay_throws(rounds, players), left, rounds)

    def test_rounds_that_do_not_follow_it(self):
        for rounds, players in (([], 2), (["SS"], 2), (["SP", "SP"], 2), (["S"], 2), (["SPR"], 2), (["S-"], 2),
                                (["RRS", "PRP"], 3), (["XP"], 2), (["SS"] * 61, 2), ("SP", 2), ([1], 2)):
            self.assertIsNone(relic_rolls.replay_throws(rounds, players), rounds)


class Clean(unittest.TestCase):
    def reason(self, entry, seats=3):
        kept, dropped = relic_rolls.clean([entry], seats)
        self.assertEqual(kept, [])
        return dropped[0]

    def test_a_right_chest_is_kept_with_only_the_known_keys(self):
        self.assertEqual(relic_rolls.clean([chest(player="someone", **won_by(0))], 3), ([chest(**won_by(0))], []))

    def test_each_broken_chest_is_dropped_with_a_reason(self):
        roll = chest(**won_by(0))["rolls"][0]
        for reason, broken in (
                ("floor", {"floor": 0}), ("floor", {"floor": True}), ("floor", {"floor": "9"}),
                ("blitz", {"blitz": False}), ("round", {"round": 1}),
                ("relics", {"relics": []}), ("relics", {"relics": ["A B", None, None]}),
                ("votes", {"votes": [0, 0]}), ("votes", {"votes": [0, 0, 3]}), ("votes", {"votes": [0, 0, 1.0]}),
                ("got", {"got": [0, 2]}), ("got", {"got": [0, 2, 3]}),
                ("two_relics", {"got": [0, 2, 2]}), ("skipper_owns", {"votes": [0, 0, -1], "got": [0, 2, -1]}),
                ("no_owner", {"got": [0, -1, 1]}), ("one_vote", {"got": [0, 1, 2]}),
                ("no_result", {"relics": ["A", "B", None], "got": [0, 2, -1]}),
                ("rolls", {"rolls": None}), ("roll_missing", {"rolls": []}),
                ("roll_relic", {"rolls": [roll, roll]}), ("roll_who", {"rolls": [{**roll, "who": [0, 2]}]}),
                ("roll_who", {"rolls": [{**roll, "who": [[0], 1]}]}),
                ("throws", {"rolls": [{**roll, "rounds": ["SS"]}]}),
                ("winner", won_by(1))):
            with self.subTest(reason=reason, broken=broken):
                self.assertEqual(self.reason(chest(**{**won_by(0), **broken})), reason)

    def test_seats_must_be_the_runs_players(self):
        self.assertEqual(self.reason(chest(), seats=1), "seats")
        self.assertEqual(self.reason(chest(**won_by(0)), seats=2), "votes")

    def test_blitz_first_award_may_have_a_place_with_no_result(self):
        first = chest(**won_by(0), blitz=True)
        first["relics"], first["got"] = ["ANCHOR", "LANTERN", "VAJRA", None], [0, 2, 1, -1]
        second = chest(**won_by(0), blitz=True, round=1)
        self.assertEqual(relic_rolls.clean([first, second], 3), ([first, second], []))

    def test_the_same_floor_and_round_replaces_and_only_forty_are_read(self):
        kept, dropped = relic_rolls.clean([chest(**won_by(0)), chest(**won_by(0), relics=["A", "B", "C"])], 3)
        self.assertEqual(([c["relics"] for c in kept], dropped), ([["A", "B", "C"]], ["replaced"]))
        kept, dropped = relic_rolls.clean([chest(**won_by(0), floor=f) for f in range(1, 43)], 3)
        self.assertEqual((len(kept), dropped), (40, ["too_many"] * 2))

    def test_never_raises_on_garbage(self):
        for raw in (None, 5, "x", {}, [None, 1, "a", [], {}, {"floor": {}}]):
            kept, _ = relic_rolls.clean(raw, 3)
            self.assertEqual(kept, [])


class Parsed(unittest.TestCase):
    def parse(self, mod, players=2):
        data = {"start_time": 1700000000, "ascension": 1, "win": True, "seed": "A", "build_id": "v0.115.0",
                "players": [{"character": "CHARACTER.IRONCLAD"} for _ in range(players)],
                "map_point_history": [[{}, {}, {}]], **({"slay_my_stats_mod": mod} if mod is not None else {})}
        return run.parse_run_data(data)

    ONE = {"floor": 2, "relics": ["ANCHOR"], "votes": [0, -1], "got": [0], "rolls": []}

    def test_kept_chests_are_on_a_multiplayer_run(self):
        self.assertEqual(self.parse({"chests": [self.ONE]})["relicRolls"], [self.ONE])

    def test_a_list_with_nothing_readable_publishes_nothing(self):
        with self.assertLogs("run", "WARNING") as log:
            self.assertNotIn("relicRolls", self.parse({"chests": [{"floor": "secret"}]}))
        self.assertIn("floor", log.output[0])
        self.assertNotIn("secret", log.output[0])
        for mod, players in ((None, 2), ({}, 2), ({"chests": "x"}, 2), ({"chests": []}, 2),
                             ({"chests": [self.ONE]}, 1)):
            self.assertNotIn("relicRolls", self.parse(mod, players))


class Replay(unittest.TestCase):
    # What the game's own code (RunRngSet, RelicPickingResult.GenerateRelicFight) drew for these seeds after
    # `skip` draws, every player in the fight.
    GAME = (("ABC123", 2, 2, ["PR"]), ("ABC123", 3, 3, ["RSP", "SSR"]), ("SEEDXY9", 9, 4, ["SSRS"]),
            ("oldSEEDXY9", 3, 3, ["PSR", "RSR", "R-P"]), ("Q1W2E3R4T5", 4, 4, ["RSRS", "R-S-"]))

    def test_throws_match_the_games_code(self):
        for seed, skip, who, rounds in self.GAME:
            draws = relic_rolls_replay.stream(seed)
            for _ in range(skip):
                next(draws)
            self.assertEqual(relic_rolls_replay.throws_for(draws, who), rounds, seed)

    def test_a_run_is_counted_matched_differs_or_not_checkable(self):
        doc = {"build_id": "v0.115.0", "seed": "ABC123", "game_mode": "standard",
               "map_point_history": [[{"map_point_type": "treasure"}, {"map_point_type": "treasure"}]]}

        def logged(floor, rounds):
            return {"floor": floor, "relics": ["A", "B"], "rolls": [{"relic": 0, "who": [0, 1], "rounds": rounds}]}

        replay = relic_rolls_replay.replay
        self.assertEqual(replay(doc, [logged(1, ["PR"])]), {"matched": 1})  # two rarity draws, then the throws
        self.assertEqual(replay(doc, [logged(1, ["RR"])]), {"differs": 1})
        self.assertEqual(replay(doc, [logged(2, ["PR"])]), {"not checkable": 1})  # floor 1 is not in the log
        self.assertEqual(replay({**doc, "build_id": "v0.112.0"}, [logged(1, ["PR"])]), {"not checkable": 1})
        self.assertEqual(replay(doc, [{**logged(1, ["PR"]), "blitz": True}]), {"not checkable": 1})

    # A made-up seed, four players, three chests on floors 1 to 3. The first two chests have the same votes
    # (leftover relics: 0, 1 or 3), the third is voted "0101". A vote string is each seat's shelf place.
    # (place, rounds) per contested relic. The values come from two programs independent of the replay: the
    # study solver (its own generator and shuffle) and a harness calling the real v0.115.0 game dll
    # (RunRngSet, RollRarity, GenerateRelicFight, StableShuffle of the leftovers). Both gave these.
    RUNS = {
        "0123": ([], [], [(0, ["SS", "PS"]), (1, ["RR", "SS", "SS", "PS"])]),
        "0012": ([(0, ["RS"])], [(0, ["RR", "PS"])], [(0, ["SS", "SS", "PS"]), (1, ["PP", "RP"])]),
        "0000": ([(0, ["RSRP", "RPSR", "RPSS", "PSRR", "SSSS", "PSPP"])],
                 [(0, ["RRRR", "PRSP", "PSSS", "-PSS", "--SP"])],
                 [(0, ["RP"]), (1, ["SS", "PP", "PP", "PP", "PP", "PS"])]),
    }

    def test_three_chests_whatever_the_earlier_ones_left_over(self):
        doc = {"build_id": "v0.115.0", "seed": "MADEUPSEED7", "game_mode": "standard",
               "map_point_history": [[{"map_point_type": "treasure"}] * 3]}
        for first, chests in self.RUNS.items():
            logged = [{"floor": floor, "relics": ["A", "B", "C", "D"],
                       "rolls": [{"relic": place, "who": [s for s in range(4) if int(votes[s]) == place],
                                  "rounds": rounds} for place, rounds in rolls]}
                      for floor, (votes, rolls) in enumerate(zip((first, first, "0101"), chests), 1)]
            with self.subTest(first=first):
                self.assertEqual(relic_rolls_replay.replay(doc, logged),
                                 {"matched": sum(map(len, chests))})


if __name__ == "__main__":
    unittest.main()
