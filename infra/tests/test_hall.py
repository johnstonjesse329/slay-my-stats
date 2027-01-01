"""The Hall of Fame file (infra/lambda/ingest/hall.py) and how the daily refresh fills it."""
import contextlib
import io
import unittest
from unittest import mock

import test_benchmark as tb
from test_benchmark import benchmark

import hall
import run
import fixture_ids

_IDS = fixture_ids.table("CARD.A", "ENCOUNTER.A", "ENCOUNTER.B", "MONSTER.X", unknown_too=True)  # made-up IDs of these fixtures


def setUpModule():
    _IDS.start()


def tearDownModule():
    _IDS.stop()


UPLOADER = "76561198000000001"
SPEEDX = {"mods": [{"id": "SpeedX", "version": "1"}]}


def won(start=1, **extra):
    boss = {"map_point_type": "boss", "player_stats": [{"damage_taken": 0}],
            "rooms": [{"model_id": "ENCOUNTER.A"}]}
    return {"start_time": start, "win": True, "ascension": 10, "run_time": 600,
            "players": [{"id": UPLOADER, "character": "CHARACTER.SILENT", "deck": [{"id": "CARD.A"}, {}]}],
            "map_point_history": [[], [], [boss, boss]], **extra}  # A10 ends on two bosses


def entries(*docs, found=None):
    """{start: hall entry} of one upload of `docs`."""
    log = (None, found)
    with mock.patch.object(benchmark, "run_fights", return_value=[[]]), \
            mock.patch.object(benchmark, "read_log", return_value=log), \
            contextlib.redirect_stdout(io.StringIO()):
        got = benchmark.upload_fights(tb.FakeStore({tb.KEY: tb.upload(*docs)}), tb.KEY)
    return {start: entry["hall"] for start, entry in got.items() if "hall" in entry}


class Entries(unittest.TestCase):
    def test_the_game_s_characters_are_the_ones_the_site_knows(self):
        self.assertEqual(sorted(hall.CHARS), sorted(run.CHAR_COLORS))

    def test_a_won_standard_or_dread_run_without_modifiers_counts(self):
        docs = [won(1), won(2, game_mode="dread"), won(3, game_mode="daily"), won(4, game_mode="blitz"),
                won(5, game_mode="custom"), won(6, modifiers=[{"id": "MODIFIER.SEALED_DECK"}]),
                won(7, modifiers=[]), won(8, win=False), won(9, slay_my_stats_mod={"mods": [{"id": "Rewind"}]}),
                won(10, game_mode="some_new_mode"), won(11, game_mode="standard")]
        self.assertEqual(sorted(entries(*docs)), [1, 2, 7, 9, 11])

    def test_the_figures_of_a_run(self):
        found = {"damageInTurn": {"n": 40}, "largestHit": {"n": 30, "card": "CARD.B"}, "blockInTurn": None,
                 "cardsInTurn": {"n": 7}, "energyInTurn": None}
        self.assertEqual(entries(won(), found=found)[1], {
            "asc": 10, "time": 600, "char": "SILENT", "deck": 1, "damage": 40, "hit": 30, "card": "CARD.B",
            "cards": 7, "flawless": True})

    def test_a_missing_or_non_positive_run_time_is_absent(self):
        for value in (None, 0, -5, "600"):
            self.assertNotIn("time", entries(won(run_time=value))[1], value)

    def test_an_unconfirmed_multiplayer_seat_has_no_figure_of_one_player(self):
        party = [{"id": "76561198000000020", "character": "CHARACTER.DEFECT", "deck": [{"id": "CARD.A"}]},
                 {"id": "76561198000000021", "character": "CHARACTER.SILENT", "deck": [{"id": "CARD.A"}]}]
        boss = {"map_point_type": "boss", "player_stats": [{"damage_taken": 0}, {"damage_taken": 0}],
                "rooms": [{"model_id": "ENCOUNTER.A"}]}
        raw = won(players=party, map_point_history=[[], [], [boss, boss]])
        self.assertEqual(entries(raw, found={"damageInTurn": {"n": 40}})[1], {"asc": 10, "mp": True, "time": 600})
        party[1]["id"] = UPLOADER
        confirmed = entries(raw, found={"damageInTurn": {"n": 40}})[1]
        self.assertEqual((confirmed["char"], confirmed["damage"], confirmed["flawless"]), ("SILENT", 40, True))

    def test_a_later_copy_in_the_upload_that_no_longer_counts_takes_it_out(self):
        self.assertEqual(entries(won(), won(win=False)), {})

    def test_the_log_is_read_once_for_the_tile_and_the_hall_and_once_for_dread(self):
        for mode in ("standard", "dread"):
            with mock.patch.object(benchmark, "run_fights", return_value=[[]]), \
                    mock.patch.object(benchmark, "clean_telemetry", return_value={"v": 3}) as clean, \
                    mock.patch.object(benchmark, "_run_records", return_value=None) as records:
                benchmark.upload_fights(tb.FakeStore({tb.KEY: tb.upload(won(game_mode=mode))}), tb.KEY)
            self.assertEqual((clean.call_count, records.call_count), (1, 1), mode)


    def test_records_that_cannot_be_read_keep_the_cleaned_log(self):
        with mock.patch.object(benchmark, "clean_telemetry", return_value={"v": 3}), \
                mock.patch.object(benchmark, "_run_records", side_effect=ValueError("bad")), \
                contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(benchmark.read_log(won(), UPLOADER)[:2], ({"v": 3}, None))

    def test_the_final_boss_is_checked_once_per_run(self):
        with mock.patch.object(benchmark, "run_fights", return_value=[[]]), \
                mock.patch.object(benchmark.showcase, "final_boss_no_damage", return_value=True) as check:
            got = benchmark.upload_fights(tb.FakeStore({tb.KEY: tb.upload(won())}), tb.KEY)
        entry = got[1]
        self.assertEqual((check.call_count, entry["hall"]["flawless"], entry["facts"]["boss_no_damage"]),
                         (1, True, True))


def streak_records(*docs, fights=None):
    """{start: the cache entry} of one upload of `docs`."""
    with mock.patch.object(benchmark, "run_fights", **(fights or {"return_value": [[]]})), \
            contextlib.redirect_stdout(io.StringIO()):
        return benchmark.upload_fights(tb.FakeStore({tb.KEY: tb.upload(*docs)}), tb.KEY)


class StreakRecords(unittest.TestCase):
    def test_every_standard_and_dread_run_is_recorded_losses_and_modifiers_included(self):
        got = streak_records(won(1, win=False), won(2, game_mode="dread", ascension=3), won(3, modifiers=[{}]),
                             won(4, game_mode="daily"), won(5, players=[{}, {}], map_point_history=[]))
        self.assertEqual({k: v["streak"] for k, v in got.items()},
                         {1: ["standard", 10, False, False], 2: ["dread", 3, True, False],
                          3: ["standard", 10, True, False], 4: None, 5: ["standard", 10, True, True]})
        self.assertNotIn("fights", got[5])
        self.assertEqual(got[1]["hall"] if "hall" in got[1] else None, None)

    def test_a_run_without_history_players_or_readable_fights_still_counts(self):
        got = streak_records(won(1, map_point_history=[]), won(2, players=[]))
        self.assertEqual([got[1]["streak"][2], got[2]["streak"][2]], [True, True])
        got = streak_records(won(1, win=False), fights={"side_effect": ValueError("bad")})
        self.assertEqual(got[1], {"streak": ["standard", 10, False, False]})

    def test_an_auto_play_copy_without_history_still_marks_the_run(self):
        got = streak_records(won(1), won(1, map_point_history=[], slay_my_stats_mod=SPEEDX))
        self.assertTrue(got[1]["assisted"])


class Streaks(unittest.TestCase):
    def runs(self, slug, *items):
        return [({"slug": slug, "name": slug, "ts": ts}, list(record)) for ts, record in items]

    def test_longest_streak_per_kind_and_player_count(self):
        won_, lost = ("standard", 10, True, False), ("standard", 10, False, False)
        runs = self.runs("a", (1, won_), (2, won_), (3, lost), (4, won_),
                         (5, ("standard", 9, False, False)),      # below A10: breaks nothing
                         (6, ("standard", 10, False, True)),      # multiplayer: its own streak
                         (7, won_), (8, ("dread", 0, True, True)), (9, ("dread", 2, True, True)))
        runs += self.runs("b", (1, won_), (11, lost))             # one win: left out
        got = hall.build([], 5, runs)["streaks"]
        self.assertEqual([(r["slug"], r["n"], r["ts"]) for r in got["a10"]["solo"]], [("a", 2, 2)])
        self.assertEqual(got["a10"]["multi"], [])
        self.assertEqual(got["dread"]["multi"], [{"slug": "a", "name": "a", "ts": 9, "n": 2, "mp": True}])

    def test_a_tie_goes_to_the_earlier_and_only_ten_are_kept(self):
        runs = []
        for i in range(12):
            runs += self.runs(f"p{i:02d}", (100 - i, ("dread", 0, True, False)), (200 - i, ("dread", 0, True, False)))
        got = hall.build([], 5, runs)["streaks"]["dread"]["solo"]
        self.assertEqual([r["slug"] for r in got], [f"p{i:02d}" for i in range(11, 1, -1)])


class File(unittest.TestCase):
    def rows(self, *items):
        return [({"slug": slug, "name": slug.upper(), "ts": ts}, {"asc": 10, **e}) for slug, ts, e in items]

    def test_views_split_by_players_and_game_mode(self):
        rows = self.rows(("a", 1, {"deck": 10}), ("b", 2, {"deck": 11, "mp": True}),
                         ("c", 3, {"deck": 12, "mode": "dread"}), ("d", 4, {"deck": 13, "mp": True, "mode": "dread"}))
        doc = hall.build(rows, 5)
        def who(players, mode):
            return [r["slug"] for r in doc["views"][players][mode]["deck_small"]]
        self.assertEqual([r["slug"] for r in doc["feats"]["deck_small"]], ["a", "b", "c", "d"])
        self.assertEqual(sum(len(v) for v in doc["views"].values()), 8)
        self.assertEqual(who("solo", "all"), ["a", "c"])
        self.assertEqual(who("multi", "standard"), ["b"])
        self.assertEqual(who("all", "dread"), ["c", "d"])
        self.assertEqual(who("multi", "dread"), ["d"])
        self.assertEqual(doc["views"]["multi"]["dread"]["deck_big"][0]["mode"], "dread")

    def test_top_ten_ties_to_the_earliest_and_missing_figures_left_out(self):
        rows = self.rows(*[("p", ts, {"deck": 30, "time": 100 + ts}) for ts in range(12, 0, -1)], ("q", 20, {}))
        doc = hall.build(rows, 5)
        self.assertEqual([r["ts"] for r in doc["feats"]["deck_big"]], list(range(1, 11)))
        self.assertEqual([r["ts"] for r in doc["feats"]["deck_small"]], list(range(1, 11)))
        self.assertEqual(doc["feats"]["fastest"][0]["n"], 101)
        self.assertEqual(doc["feats"]["energy"], [])

    def test_flawless_is_every_one_newest_first_and_a10_needs_all_six(self):
        rows = self.rows(*[("zed", i, {"char": c, "flawless": True}) for i, c in enumerate(hall.CHARS)],
                         *[("amy", 10 + i, {"char": c}) for i, c in enumerate(hall.CHARS)],
                         *[("low", 30 + i, {"char": c, "asc": 9}) for i, c in enumerate(hall.CHARS)],
                         *[("few", 40 + i, {"char": c}) for i, c in enumerate(hall.CHARS[:5])])
        doc = hall.build(rows, 5)
        self.assertEqual([r["ts"] for r in doc["flawless"]], [5, 4, 3, 2, 1, 0])
        self.assertEqual([p["slug"] for p in doc["a10"]], ["amy", "zed"])

    def test_a10_on_every_character_apart_for_solo_and_multiplayer(self):
        rows = self.rows(*[("sol", i, {"char": c}) for i, c in enumerate(hall.CHARS)],
                         *[("duo", 10 + i, {"char": c, "mp": True}) for i, c in enumerate(hall.CHARS)],
                         *[("mix", 20 + i, {"char": c, "mp": i > 2}) for i, c in enumerate(hall.CHARS)])
        doc = hall.build(rows, 5)
        self.assertEqual([p["slug"] for p in doc["a10"]], ["duo", "mix", "sol"])
        self.assertEqual({k: [p["slug"] for p in v] for k, v in doc["a10_by"].items()},
                         {"solo": ["sol"], "multi": ["duo"]})


class Refresh(tb.IncrementalRefresh):
    """The hall file from the whole refresh. Only this class's own tests run."""

    def fame(self, store=None):
        return benchmark._unpack((store or self.store).objects[benchmark.HALL_KEY])

    def listed(self, store=None):
        return [r["ts"] for r in self.fame(store)["feats"]["deck_big"]]

    def test_the_file_is_the_same_warm_and_cold_and_drops_unpublished_runs(self):
        self.refresh()
        first = self.store.objects[benchmark.HALL_KEY]
        self.assertEqual(self.listed(), sorted([self.a1, self.a2, NOW_150, self.b1]))
        self.refresh()
        self.assertEqual(self.store.objects[benchmark.HALL_KEY], first)
        self.store.objects.update(tb.profile(tb.PLAYER_B, []))
        self.refresh()
        self.assertNotIn(self.b1, self.listed())

    def test_an_auto_play_copy_removes_the_run_in_either_order_and_stays_removed(self):
        for day in (0, 9):  # the assisted copy sorts before the clean one, then after it
            store = tb.MemStore(dict(self.store.objects))
            self.refresh(store)
            store.add(tb.raw_key(tb.PLAYER_A, day, "f"),
                      tb.upload({**tb.run_doc(self.a1), "slay_my_stats_mod": SPEEDX}))
            for _ in range(2):
                self.refresh(store)
                self.assertNotIn(self.a1, self.listed(store), day)

    def test_a_newer_copy_that_does_not_count_replaces_a_won_one(self):
        self.refresh()
        self.store.add(tb.raw_key(tb.PLAYER_A, 9, "f"), tb.upload(tb.run_doc(self.a1, win=False)))
        for _ in range(2):
            self.refresh()
            self.assertNotIn(self.a1, self.listed())

    def test_streaks_reach_the_file_count_losses_and_drop_unpublished_runs(self):
        def streak():
            return [(r["slug"], r["n"]) for r in self.fame()["streaks"]["a10"]["solo"]]
        docs = [tb.run_doc(self.a1), tb.run_doc(self.a2), tb.run_doc(NOW_150)]
        docs = [{**d, "ascension": 10} for d in docs]
        self.store.add(tb.raw_key(tb.PLAYER_A, 9, "f"), tb.upload(*docs))
        self.refresh()
        self.assertEqual(streak(), [("slug1", 3)])
        # a loss with no map history, between the wins in play order
        self.store.add(tb.raw_key(tb.PLAYER_A, 10, "f"), tb.upload(
            {**tb.run_doc(NOW_150 - 10, win=False), "ascension": 10, "map_point_history": []}))
        self.store.objects.update(tb.profile(tb.PLAYER_A, [self.a1, self.a2, NOW_150, NOW_150 - 10]))
        for _ in range(2):
            self.refresh()
            self.assertEqual(streak(), [("slug1", 2)])
        self.store.objects.update(tb.profile(tb.PLAYER_A, [self.a1]))
        self.refresh()
        self.assertEqual(streak(), [])

    def test_a_copy_the_profile_would_refuse_keeps_the_good_copys_streak_record(self):
        def streak():
            return [(r["slug"], r["n"]) for r in self.fame()["streaks"]["a10"]["solo"]]
        docs = [{**tb.run_doc(start), "ascension": 10} for start in (self.a1, self.a2)]
        self.store.add(tb.raw_key(tb.PLAYER_A, 9, "f"), tb.upload(*docs))
        self.refresh()
        self.assertEqual(streak(), [("slug1", 2)])
        for day, history in ((10, docs[0]["map_point_history"]), (11, [])):
            bad = {**tb.run_doc(self.a1, win=False), "map_point_history": history}
            del bad["ascension"]
            self.store.add(tb.raw_key(tb.PLAYER_A, day, "f"), tb.upload(bad))
            for _ in range(2):
                self.refresh()
                self.assertEqual(streak(), [("slug1", 2)], history)

    def test_a_failed_hall_build_costs_nothing_else(self):
        self.store.fail_put.add(benchmark.HALL_KEY)
        self.refresh()
        self.assertTrue(any("hall_failed" in line for line in self.store.log))
        self.assertIn(benchmark.OP_RUNS_KEY, self.store.objects)


NOW_150 = tb.NOW - 150
for name in [n for n in dir(tb.IncrementalRefresh) if n.startswith("test_")]:
    setattr(Refresh, name, None)


if __name__ == "__main__":
    unittest.main()
