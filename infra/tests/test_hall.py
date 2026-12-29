"""The Hall of Fame file (infra/lambda/ingest/hall.py) and how the daily refresh fills it."""
import contextlib
import io
import unittest
from unittest import mock

import test_benchmark as tb
from test_benchmark import benchmark

import hall
import run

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


class File(unittest.TestCase):
    def rows(self, *items):
        return [({"slug": slug, "name": slug.upper(), "ts": ts}, {"asc": 10, **e}) for slug, ts, e in items]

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
