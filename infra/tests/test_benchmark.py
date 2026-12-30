import contextlib
import gzip
import io
import json
import sys
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "lambda" / "ingest"))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))

import benchmark
from handler import StoreConflict

KEY = "raw/76561198000000001/19700101T000000Z-abcdefghijklmnop.ndjson.gz"
RUN = {"start_time": 1, "map_point_history": [[]], "players": [{}]}


def gz(*lines):
    return gzip.compress(b"\n".join(lines) + b"\n")


class FakeStore:
    def __init__(self, objects):
        self.objects = objects

    def get(self, key):
        return (self.objects[key], {}, "etag") if key in self.objects else None

    def etag(self, key):
        return "etag" if key in self.objects else None


class PeakInputs(unittest.TestCase):
    def test_no_shop_is_split_and_the_output_is_the_full_timelines(self):
        shop = {"map_point_type": "shop", "rooms": [{"room_type": "shop"}],
                "player_stats": [{"cards_gained": [{"id": "CARD.ANGER"}]}]}
        fight = {"map_point_type": "monster", "player_stats": [{}],
                 "rooms": [{"model_id": "ENCOUNTER.A", "monster_ids": ["MONSTER.Z"], "turns_taken": 3}]}
        raw = {**RUN, "build_id": "v0.115.0", "map_point_history": [[shop, fight]]}
        full = benchmark.run_module.extract_timeline(raw, 0)
        with mock.patch.object(benchmark.run_module, "_shop_splits") as split:
            got = benchmark.peak_inputs(raw)
        split.assert_not_called()
        self.assertEqual(got["timeline"],
                         [{k: n[k] for k in ("floor", "enc", "fight", "turns") if k in n} for n in full if n["turns"]])
        self.assertEqual([n["enc"] for n in got["timeline"]], ["ENCOUNTER.A"])


class UploadFights(unittest.TestCase):
    def test_showcase_reads_the_uploading_players_deck_and_boss_damage(self):
        uploader = "76561198000000001"
        boss = {"map_point_type": "boss", "player_stats": [{"damage_taken": 7}, {"damage_taken": 0}],
                "rooms": [{"model_id": "ENCOUNTER.A"}]}
        raw = {**RUN, "win": True, "players": [
            {"id": "76561198000000002", "character": "CHARACTER.DEFECT", "deck": [{"id": "CARD.A"}]},
            {"id": uploader, "character": "CHARACTER.SILENT", "deck": [{"id": "CARD.B"}, {"id": "CARD.C"}]},
        ], "map_point_history": [[], [], [boss]]}
        with mock.patch.object(benchmark, "run_fights", return_value=[[{"each": [14, 3], "build": (0, 106)}]]):
            facts = benchmark.upload_fights(FakeStore({KEY: gz(json.dumps(raw).encode())}), KEY)[1]["facts"]
        self.assertEqual(facts["slot"], 1)
        self.assertEqual(facts["char"], "CHARACTER.SILENT")
        self.assertEqual(facts["deck"], 2)
        self.assertTrue(facts["boss_no_damage"])

    def test_a_cached_entry_does_not_depend_on_the_day_the_upload_was_read(self):
        raw = {**RUN, "win": True, "players": [{"character": "CHARACTER.SILENT"}]}
        got = []
        for now in (RUN["start_time"] + 1, RUN["start_time"] + 400 * 86400):
            with mock.patch.object(benchmark, "run_fights", return_value=[[{"each": [1], "build": (0, 106)}]]), \
                    mock.patch.object(benchmark.time, "time", return_value=now):
                got.append(benchmark.upload_fights(FakeStore({KEY: gz(json.dumps(raw).encode())}), KEY))
        self.assertIn("facts", got[0][1])
        self.assertEqual(got[0], got[1])

    def test_facts_are_kept_only_for_runs_the_showcase_could_still_show(self):
        stored = 1_793_491_200  # 2026-11-01, the key's time
        key = KEY.replace("19700101", "20261101")
        window = benchmark.showcase.WINDOW_DAYS * 86400
        raw = {**RUN, "win": True, "players": [{"character": "CHARACTER.SILENT"}]}
        docs = [{**raw, "start_time": stored - window - 1}, {**raw, "start_time": stored - window}]
        with mock.patch.object(benchmark, "run_fights", return_value=[[{"each": [1], "build": (0, 106)}]]):
            got = benchmark.upload_fights(
                FakeStore({key: gz(*(json.dumps(r).encode() for r in docs))}), key)
        self.assertEqual([("facts" in got[r["start_time"]]) for r in docs], [False, True])

    def test_an_upload_stamp_that_is_no_date_keeps_the_facts(self):
        raw = {**RUN, "win": True, "players": [{"character": "CHARACTER.SILENT"}]}
        key = KEY.replace("19700101", "19700100")
        with mock.patch.object(benchmark, "run_fights", return_value=[[{"each": [1], "build": (0, 106)}]]):
            got = benchmark.upload_fights(FakeStore({key: gz(json.dumps(raw).encode())}), key)
        self.assertIn("facts", got[1])

    def test_a_win_whose_facts_cannot_be_read_keeps_the_rest_and_is_logged(self):
        raw = {**RUN, "win": True, "players": [{"character": "CHARACTER.SILENT", "deck": ["CARD.A"]}]}
        out = io.StringIO()
        with mock.patch.object(benchmark, "run_fights", return_value=[[{"each": [1], "build": (0, 106)}]]), \
                contextlib.redirect_stdout(out):
            got = benchmark.upload_fights(FakeStore({KEY: gz(json.dumps(raw).encode())}), KEY)
        self.assertNotIn("facts", got[1])
        self.assertTrue(got[1]["fights"])
        self.assertIn('"showcase_facts_failed"', out.getvalue())

    def test_showcase_facts_and_file_carry_the_game_mode(self):
        uploader = "76561198000000001"
        raw = {**RUN, "win": True, "players": [{"id": uploader, "character": "CHARACTER.SILENT"}]}
        raw.pop("game_mode", None)
        for extra, mode in (({}, "standard"), ({"game_mode": "daily"}, "daily")):
            with mock.patch.object(benchmark, "run_fights", return_value=[[{"each": [1], "build": (0, 106)}]]):
                facts = benchmark.upload_fights(FakeStore({KEY: gz(json.dumps({**raw, **extra}).encode())}), KEY)[1]["facts"]
            self.assertEqual(facts["mode"], mode)

        written = {}
        store = FakeStore({})
        store.put = lambda key, body, *args: written.update({key: body})
        facts = {**facts, "ts": 1000}
        with mock.patch.object(benchmark, "profile_name", return_value=("a", "A")):
            benchmark.publish_showcase(store, {(uploader, 1000): []}, {(uploader, 1000): facts},
                                       {"encounters": {}, "cuts": {}}, 2000)
        doc = benchmark._unpack(written[benchmark.SHOWCASE_KEY])
        self.assertEqual(doc["boss_no_damage"], [])
        self.assertEqual(doc["deck"], [])
        self.assertEqual(list(doc["other"]), ["daily"])

    def test_coop_unmatched_uploader_does_not_qualify_for_zero_boss_damage(self):
        uploader = "76561198000000001"
        boss = {"map_point_type": "boss", "player_stats": [{"damage_taken": 0}, {"damage_taken": 0}],
                "rooms": [{"model_id": "ENCOUNTER.A"}]}
        raw = {**RUN, "win": True, "players": [{}, {}], "map_point_history": [[], [], [boss]]}
        facts = benchmark.upload_fights(FakeStore({KEY: gz(json.dumps(raw).encode())}), KEY)[1]["facts"]
        self.assertFalse(facts["boss_no_damage"])

    def test_a_win_that_is_not_dread_carries_the_op_runs_tile_and_other_runs_do_not(self):
        uploader = "76561198000000001"
        card = {"id": "CARD.B", "current_upgrade_level": 1,
                "props": {"ints": [{"name": "TinkerTimeType", "value": 3}]}}
        win = {**RUN, "win": True, "ascension": 7, "game_mode": "daily", "players": [
            {"id": uploader, "character": "CHARACTER.SILENT", "deck": [{"id": "CARD.A"}, card, {}],
             "relics": [{"id": "RELIC.X"}, {}]}]}
        runs = [win, {**win, "start_time": 2, "win": False}, {**win, "start_time": 3, "game_mode": "dread"}]
        with mock.patch.object(benchmark, "run_fights", return_value=[[{"build": (0, 106)}]]):
            got = benchmark.upload_fights(FakeStore({KEY: gz(*(json.dumps(r).encode() for r in runs))}), KEY)
        self.assertEqual(got[1]["tile"], {
            "slot": None, "char": "SILENT", "asc": 7, "mode": "daily", "relics": ["RELIC.X"],
            "deck": [["CARD.A", 0], ["CARD.B", 1, {"TinkerTimeType": 3}]],
            "fights": [{"build": (0, 106)}]})
        self.assertNotIn("tile", got[2])
        self.assertNotIn("tile", got[3])

    def test_a_daily_win_keeps_its_own_fights_for_the_op_rating_and_stays_out_of_the_benchmark(self):
        daily = {**run_doc(5), "game_mode": "daily"}
        got = benchmark.upload_fights(FakeStore({KEY: upload(daily, run_doc(6))}), KEY)
        self.assertEqual(got[5]["fights"], [])
        self.assertEqual(len(got[5]["tile"]["fights"]), 2)
        self.assertIsInstance(got[5]["tile"]["fights"][0]["build"], tuple)
        self.assertNotIn("fights", got[6]["tile"])
        self.assertEqual(len(benchmark.run_fights({("s", 5): daily})), 0)

    def test_a_possible_fur_coat_fight_stays_omitted_from_the_op_rating_only_with_the_logs_evidence(self):
        enc = {"E": {"count": 2}}
        fights = [{"enc": "E", "floor": 4, "possible_fur_coat": True}, {"enc": "E", "floor": 5, "possible_fur_coat": True},
                  {"enc": "E", "floor": 6, "possible_fur_coat": True}, {"enc": "E", "floor": 7}]
        got = benchmark.rated_fights(fights, {"4": 1, "5": 3, "7": 1}, enc)
        self.assertEqual([f.get("possible_fur_coat") for f in got], [True, False, False, None])
        self.assertTrue(fights[1]["possible_fur_coat"])  # the benchmark's own fights are untouched
        self.assertFalse(benchmark.rated_fights(fights[:1], None, enc)[0]["possible_fur_coat"])

    def test_the_tile_of_a_run_with_possible_fur_coat_fights_carries_the_logs_removed_hp_by_floor(self):
        raw = {**RUN, "win": True, "players": [{"character": "CHARACTER.SILENT", "relics": [{"id": "RELIC.FUR_COAT"}]}],
               "telemetry": {"v": 3}}
        with mock.patch.object(benchmark, "clean_telemetry", return_value={"v": 3}),                 mock.patch.object(benchmark.run_module, "parse_run_data", return_value={}),                 mock.patch.object(benchmark, "_measured_rows", return_value=[{"floor": 4, "removed": 1}, {"floor": 5}]):
            tile = benchmark.tile_facts(raw, "76561198000000001", None, raw["players"][0], None,
                                        [{"possible_fur_coat": True}])
            self.assertEqual(tile["coat"], {"4": 1})
            self.assertNotIn("coat", benchmark.tile_facts(raw, "76561198000000001", None, raw["players"][0], None, [{}]))

    def test_the_tile_keeps_only_the_three_records_it_draws(self):
        log = {"log": []}
        found = {"damageInTurn": {"n": 40, "enc": "A", "turn": 2}, "cardsInTurn": {"n": 9}, "blockInTurn": None,
                 "energyInTurn": {"n": 6, "turn": 3}}
        raw = {**RUN, "win": True, "players": [{"character": "CHARACTER.SILENT"}], "telemetry": log}
        with mock.patch.object(benchmark, "clean_telemetry", return_value=log),                 mock.patch.object(benchmark, "_run_records", return_value=found):
            tile = benchmark.tile_facts(raw, "76561198000000001", None, raw["players"][0])
        self.assertEqual(tile["rec"], {"damageInTurn": {"n": 40, "enc": "A", "turn": 2},
                                       "energyInTurn": {"n": 6, "turn": 3}})

    def fights(self, body, key=KEY):
        with mock.patch.object(benchmark, "run_fights", return_value=[[{"build": (0, 106)}]]):
            return benchmark.upload_fights(FakeStore({key: body}), key)

    def test_long_run_is_read(self):
        # Prod's benchmark failed on 11-22 and 11-23 on mod runs over 4 MB.
        run = {**RUN, "ascension": 7}
        big = json.dumps({**run, "pad": "x" * (12 * 1024 * 1024)}).encode()
        self.assertEqual(self.fights(gz(big), KEY.replace(".ndjson", ".mod.ndjson")),
                         {1: {"fights": [{"build": (0, 106)}], "streak": benchmark.hall.streak_record(run)}})

    def test_bad_upload_is_skipped_and_logged(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertIsNone(self.fights(b"not gzip"))
        self.assertIn(KEY, out.getvalue())


class AssistedUploads(unittest.TestCase):
    def test_assisted_uploads_leave_no_fights_but_other_mods_do(self):
        key = raw_key(PLAYER_A, 1)
        docs = [{**run_doc(100), "slay_my_stats_mod": {"mods": [{"id": "SpeedX", "version": "1"}]}},
                {**run_doc(200), "slay_my_stats_mod": {"mods": [{"id": "Rewind", "version": "1"}]}}]
        with mock.patch.object(benchmark.fight_demand, "monster_data", return_value={}):
            got = benchmark.upload_fights(MemStore({key: upload(*docs)}), key)
        self.assertEqual(got[100], {"fights": [], "assisted": True})
        self.assertTrue(got[200]["fights"])


class BadRuns(unittest.TestCase):
    def test_fight_room_without_model_id_is_dropped(self):
        good = run_doc(5)
        bad_room = {"monster_ids": ["MONSTER.TOADPOLE"], "room_type": "monster", "turns_taken": 2}
        raw = run_doc(6)
        raw["map_point_history"][0][0] = {**raw["map_point_history"][0][0], "rooms": [bad_room]}
        fights = benchmark.run_fights({("s", 6): raw, ("s", 5): good})
        self.assertEqual(sorted(len(f) for f in fights), [2])

    def with_maps(self, start, hist_types, maps):
        raw = run_doc(start)
        raw["map_point_history"] = [[
            {**raw["map_point_history"][0][0], "map_point_type": t} for t in hist_types]]
        raw["slay_my_stats_mod"] = {"maps": maps}
        return raw

    MAP = {"act": 0, "path": [[0, 0], [1, 0], [2, 0]],
           "points": [[0, 0, "Monster", []], [1, 0, "Monster", []], [2, 0, "RestSite", []]]}

    def test_inserted_room_off_the_map_drops_the_run(self):
        bad = self.with_maps(9, ["monster", "monster", "monster", "rest_site"], [self.MAP])
        fights = benchmark.run_fights({("s", 9): bad, ("s", 5): run_doc(5)})
        self.assertEqual([len(f) for f in fights], [2])

    def test_clean_run_with_maps_is_kept(self):
        m = {"act": 0, "path": [[0, 0], [1, 0], [2, 0]],
             "points": [[0, 0, "Monster", []], [1, 0, "Unknown", []], [2, 0, "RestSite", []]]}
        raw = self.with_maps(9, ["ancient", "monster", "monster", "rest_site", "boss"], [m])
        self.assertEqual([len(f) for f in benchmark.run_fights({("s", 9): raw})], [5])

    def test_run_the_mod_marks_as_debug_command_is_dropped(self):
        marked = run_doc(9)
        marked["slay_my_stats_mod"] = {"used_debug_command": True}
        unmarked = run_doc(5)
        unmarked["slay_my_stats_mod"] = {"used_debug_command": False}
        fights = benchmark.run_fights({("s", 9): marked, ("s", 5): unmarked})
        self.assertEqual([len(f) for f in fights], [2])

    def test_malformed_maps_do_not_raise_and_run_is_kept(self):
        for maps in ("x", [None, 3, {"act": "a"}, {"act": 0, "path": 5, "points": []},
                           {"act": 0, "path": [[1]], "points": [[1]]}, {"act": 9, "path": [], "points": []}]):
            raw = self.with_maps(9, ["monster", "monster"], maps)
            self.assertEqual([len(f) for f in benchmark.run_fights({("s", 9): raw})], [2])

    def test_run_that_raises_while_parsing_is_skipped(self):
        real = benchmark.run_fights

        def flaky(runs):
            if any(r["start_time"] == 7 for r in runs.values()):
                raise KeyError("model_id")
            return real(runs)

        out = io.StringIO()
        with mock.patch.object(benchmark, "run_fights", flaky), contextlib.redirect_stdout(out):
            got = benchmark.upload_fights(FakeStore({KEY: upload(run_doc(7), run_doc(8))}), KEY)
        self.assertEqual([start for start, entry in got.items() if "fights" in entry], [8])
        self.assertIn("benchmark_skipped_run", out.getvalue())
        self.assertIn("KeyError", out.getvalue())

    def test_disappeared_upload_still_raises(self):
        with self.assertRaises(RuntimeError):
            benchmark.upload_fights(FakeStore({}), KEY)


class Refresh(unittest.TestCase):
    def test_only_zero_damage_boss_wins_are_published_in_boss_tab(self):
        uploader = "76561198000000001"
        now = 100 * 86400
        boss = {"map_point_type": "boss", "player_stats": [{"damage_taken": 0}],
                "rooms": [{"model_id": "ENCOUNTER.A"}]}
        raw = {"start_time": now - 1, "win": True, "players": [{"character": "CHARACTER.SILENT"}],
               "map_point_history": [[], [], [boss]]}
        damaged_boss = {**boss, "player_stats": [{"damage_taken": 4, "hp_healed": 4}],
                        "rooms": [{"model_id": "ENCOUNTER.A", "turns_taken": 1}]}
        damaged_run = {**raw, "start_time": now - 2, "map_point_history": [[], [], [damaged_boss]]}
        storage = FakeStore({
            KEY: gz(json.dumps(raw).encode(), json.dumps(damaged_run).encode()),
            benchmark.id_key(uploader): benchmark._pack({"slug": "player"}),
            benchmark.blob_key("player"): benchmark._pack({"name": "Player", "months": {"2026-11": [now - 1, now - 2]}}),
        })
        with mock.patch.object(benchmark, "_get_store") as gs, \
                mock.patch.object(benchmark.time, "time", return_value=now), \
                mock.patch.object(benchmark, "cuts_of", return_value={}), \
                contextlib.redirect_stdout(io.StringIO()):
            store = gs.return_value
            store.get.side_effect = storage.get
            store.list.return_value = [KEY]
            benchmark.refresh({}, None)
        outputs = {call.args[0]: call.args[1] for call in store.put.call_args_list}
        saved = benchmark._unpack(outputs[benchmark.SHOWCASE_KEY])
        self.assertEqual([(r["slug"], r["ts"]) for r in saved["boss_no_damage"]], [("player", now - 1)])
        self.assertEqual(saved["modes"]["solo"]["boss_no_damage"], saved["boss_no_damage"])
        self.assertEqual(saved["modes"]["multiplayer"]["boss_no_damage"], [])

    def test_skipped_uploads_are_counted(self):
        out = io.StringIO()
        with mock.patch.object(benchmark, "_get_store") as gs, \
                mock.patch.object(benchmark, "published_starts", return_value={1}), \
                mock.patch.object(benchmark, "upload_fights", side_effect=[None, {1: {"fights": ["f"]}}]), \
                mock.patch.object(benchmark, "table", return_value={}), \
                mock.patch.object(benchmark, "cuts_of", return_value={}), \
                mock.patch.object(benchmark, "rating_mix", return_value={}), \
                contextlib.redirect_stdout(out):
            store = gs.return_value
            store.get.return_value = None
            store.list.return_value = [
                "raw/76561198000000001/20261101T000000Z-aaaaaaaaaaaaaaaa.ndjson.gz",
                "raw/76561198000000001/20261102T000000Z-bbbbbbbbbbbbbbbb.ndjson.gz"]
            benchmark.refresh({}, None)
        self.assertEqual(json.loads(out.getvalue().splitlines()[-1])["skipped_uploads"], 1)

    def test_the_rating_mix_is_published_with_the_benchmark(self):
        mix = {"CHARACTER.A": {"0": [1, 2, 3, 4]}}
        with mock.patch.object(benchmark, "_get_store") as gs, \
                mock.patch.object(benchmark, "published_starts", return_value={1}), \
                mock.patch.object(benchmark, "upload_fights", return_value={1: {"fights": ["f"]}}), \
                mock.patch.object(benchmark, "table", return_value={}), \
                mock.patch.object(benchmark, "cuts_of", return_value={"run": 1}), \
                mock.patch.object(benchmark, "rating_mix", return_value=mix), \
                mock.patch.object(benchmark, "publish_showcase"), \
                contextlib.redirect_stdout(io.StringIO()):
            store = gs.return_value
            store.get.return_value = None
            store.list.return_value = ["raw/76561198000000001/20261101T000000Z-aaaaaaaaaaaaaaaa.ndjson.gz"]
            benchmark.refresh({}, None)
        puts = {call.args[0]: call.args[1] for call in store.put.call_args_list}
        self.assertEqual(benchmark._unpack(puts[benchmark.BENCHMARK_KEY])["ratings"], mix)

    def test_mod_pack_only_event_publishes_the_pack_and_skips_the_rest(self):
        benchmark_doc = {"encounters": {"e": 1}, "cuts": {}, "ratings": {}}
        with mock.patch.object(benchmark, "_get_store") as gs, \
                mock.patch.object(benchmark, "publish_mod_pack") as pack, \
                mock.patch.object(benchmark, "publish_showcase") as show, \
                mock.patch.object(benchmark, "upload_fights") as fights:
            store = gs.return_value
            store.get.return_value = (benchmark._pack(benchmark_doc), {}, "etag")
            benchmark.refresh({"only": "mod_pack"}, None)
        pack.assert_called_once()
        self.assertEqual(pack.call_args.args[1], benchmark_doc)
        show.assert_not_called()
        fights.assert_not_called()
        store.list.assert_not_called()
        store.put.assert_not_called()


class MemStore:
    """A dict-backed store with etags and conditional puts, that records every get."""

    def __init__(self, objects=None):
        self.objects = dict(objects or {})
        self.etags = {key: "e0" for key in self.objects}
        self.meta = {}
        self.gets = []
        self.puts = []
        self.fail_put = set()
        self.log = []

    def get(self, key):
        self.gets.append(key)
        # the shape the S3 store returns: (body, last modified, etag, metadata)
        return (self.objects[key], 0, self.etags[key], self.meta.get(key, {})) if key in self.objects else None

    def put(self, key, data, metadata, if_match):
        if key in self.fail_put:
            raise OSError("write refused")
        if self.etags.get(key) != if_match:
            raise StoreConflict()
        self.puts.append(key)
        self.objects[key] = data
        self.meta[key] = dict(metadata)
        self.etags[key] = f"e{len(self.puts)}"

    def list(self, prefix):
        return sorted(key for key in self.objects if key.startswith(prefix))

    def etag(self, key):
        return self.etags.get(key)

    def raw_gets(self):
        return [key for key in self.gets if key.startswith("raw/")]

    def add(self, key, data):
        self.objects[key] = data
        self.etags[key] = "e0"


PLAYER_A, PLAYER_B = "76561198000000001", "76561198000000002"
NOW = 100 * 86400


def raw_key(player, day, tag="a"):
    return f"raw/{player}/197001{day:02d}T000000Z-{tag * 16}.ndjson.gz"


def run_doc(start, taken=5, win=True, enc="ENCOUNTER.A"):
    point = {"map_point_type": "monster", "player_stats": [{"damage_taken": taken}],
             "rooms": [{"model_id": enc, "monster_ids": ["MONSTER.X"], "turns_taken": 3}]}
    return {"start_time": start, "win": win, "build_id": "v0.106.1", "ascension": 1,
            "players": [{"character": "CHARACTER.SILENT", "deck": [{"id": "CARD.A"}]}],
            "map_point_history": [[point, point]]}


def upload(*runs):
    return gz(*(json.dumps(r).encode() for r in runs))


def profile(player, starts):
    return {benchmark.id_key(player): benchmark._pack({"slug": f"slug{player[-1]}"}),
            benchmark.blob_key(f"slug{player[-1]}"): benchmark._pack({"name": f"Name{player[-1]}",
                                                                      "months": {"2026-11": sorted(starts)}})}


class StageSeconds(unittest.TestCase):
    def test_one_line_times_every_stage_and_is_not_a_failure(self):
        out = io.StringIO()
        with mock.patch.object(benchmark, "_get_store", return_value=MemStore({benchmark.STATS_KEY: benchmark._pack({})})), \
                mock.patch.object(benchmark, "publish_mod_pack"), mock.patch.object(benchmark, "cuts_of", return_value={}), \
                contextlib.redirect_stdout(out):
            benchmark.refresh({}, None)
        lines = [json.loads(line) for line in out.getvalue().splitlines()]
        timed = [line for line in lines if "benchmark_seconds" in line]
        self.assertEqual(len(timed), 1)
        self.assertEqual(set(timed[0]["benchmark_seconds"]), {
            "cache_load", "player_reads", "upload_reads", "recount", "publish_showcase", "publish_op_runs",
            "publish_hall", "publish_mod_pack", "publish_pick_screens"})
        self.assertFalse([key for key in timed[0] if key.endswith("_failed")])


class SavedPeaks(unittest.TestCase):
    """The showcase's saved log readings: the published file never depends on them."""

    LOG_KEY = benchmark.telemetry_key(PLAYER_A, NOW - 10)

    def setUp(self):
        self.store = MemStore(profile(PLAYER_A, [NOW - 10]))
        self.facts = {"ts": NOW - 10, "char": "CHARACTER.SILENT", "asc": 1, "deck": 9, "slot": None,
                      "standard": True, "boss_no_damage": False, "build": "v0.106.1",
                      "timeline": [], "logHealth": None}
        self.reads = []
        self.put_log(30)

    def put_log(self, held, tag="t1"):
        self.store.objects[self.LOG_KEY] = benchmark._pack({"held": held})
        self.store.etags[self.LOG_KEY] = tag

    def publish(self, store=None, facts=None):
        store = store or self.store

        def peaks(log, slot, timeline, health, build):
            self.reads.append(log)
            return {"held": log["held"] + (slot or 0)}

        out = io.StringIO()
        with mock.patch.object(benchmark.showcase, "turn_peaks", peaks), \
                mock.patch.object(benchmark.showcase, "is_op", return_value=False), contextlib.redirect_stdout(out):
            benchmark.publish_showcase(store, {(PLAYER_A, NOW - 10): []}, {(PLAYER_A, NOW - 10): facts or self.facts},
                                       {"encounters": {}, "cuts": {}}, NOW)
        store.log = out.getvalue()
        self.assertNotIn('"showcase_failed"', store.log)
        return store.objects[benchmark.SHOWCASE_KEY]

    def held(self, body):
        return [row["n"] for row in benchmark._unpack(body)["held"]]

    def test_a_warm_file_publishes_the_same_and_reads_no_log(self):
        cold = self.publish()
        self.assertEqual(self.held(cold), [30])
        self.store.gets.clear()
        self.assertEqual(self.publish(), cold)
        self.assertEqual(len(self.reads), 1)
        self.assertNotIn(self.LOG_KEY, self.store.gets)
        self.assertEqual(self.store.puts.count(benchmark.PEAKS_KEY), 1)

    def test_a_damaged_file_publishes_the_same_and_is_written_over(self):
        cold = self.publish()
        good = self.store.objects[benchmark.PEAKS_KEY]
        entry = benchmark._unpack(good)["runs"]
        key = next(iter(entry))
        bad_value = {"v": 1, "runs": {key: [entry[key][0], {"held": "x"}]}}
        for bad in (b"not gzip", good[:-6], benchmark._pack([1]), benchmark._pack({"v": 1, "runs": {key: 5}}),
                    benchmark._pack(bad_value)):
            with self.subTest(bad=bad[:12]):
                self.store.objects[benchmark.PEAKS_KEY] = bad
                self.assertEqual(self.publish(), cold)
                self.assertEqual(self.store.objects[benchmark.PEAKS_KEY], good)

    def test_a_run_with_nothing_saved_is_not_asked_for_its_version_tag(self):
        with mock.patch.object(self.store, "etag", wraps=self.store.etag) as etag:
            self.publish()
            etag.assert_not_called()
            self.publish()
            etag.assert_called_once_with(self.LOG_KEY)

    def test_logs_are_unpacked_one_at_a_time(self):
        runs = [(PLAYER_A, NOW - 10 - i) for i in range(8)]
        store = MemStore(profile(PLAYER_A, [ts for _, ts in runs]))
        for _, ts in runs:
            store.add(benchmark.telemetry_key(PLAYER_A, ts), benchmark._pack({}))
        running, most = [], []

        def peaks(*args):
            running.append(1)
            time.sleep(0.02)
            most.append(len(running))
            running.pop()
            return {}

        with mock.patch.object(benchmark.showcase, "turn_peaks", peaks), \
                mock.patch.object(benchmark.showcase, "is_op", return_value=False), \
                contextlib.redirect_stdout(io.StringIO()):
            benchmark.publish_showcase(store, {r: [] for r in runs}, {r: {**self.facts, "ts": r[1]} for r in runs},
                                       {"encounters": {}, "cuts": {}}, NOW)
        self.assertEqual((len(most), max(most)), (8, 1))

    def test_a_replaced_log_is_read_again(self):
        self.publish()
        self.put_log(50, "t2")
        self.assertEqual(self.held(self.publish()), [50])

    def test_changed_inputs_are_read_again(self):
        self.publish()
        self.assertEqual(self.held(self.publish(facts={**self.facts, "slot": 1})), [31])
        for change in ({"timeline": [{"floor": 1}]}, {"logHealth": {"x": 1}}, {"build": "v0.107.0"}):
            before = len(self.reads)
            self.publish(facts={**self.facts, **change})
            self.assertEqual(len(self.reads), before + 1, change)

    def test_changed_reading_code_is_read_again(self):
        self.publish()
        with mock.patch.object(benchmark, "CACHE_VERSION", "other"):
            self.publish()
        self.assertEqual(len(self.reads), 2)

    def test_a_run_that_left_the_window_is_dropped(self):
        self.publish()
        self.publish(facts={**self.facts, "ts": NOW - 31 * 86400})
        self.assertEqual(benchmark._unpack(self.store.objects[benchmark.PEAKS_KEY])["runs"], {})

    def test_a_failed_save_is_logged_and_the_showcase_is_still_published(self):
        self.store.fail_put.add(benchmark.PEAKS_KEY)
        self.assertEqual(self.held(self.publish()), [30])
        self.assertIn("showcase_peaks_save_failed", self.store.log)


class IncrementalRefresh(unittest.TestCase):
    """The upload cache: a night's refresh reads only what it hasn't read before, and its output
    is the one a refresh with an empty cache would publish."""

    def setUp(self):
        for patcher in (mock.patch.object(benchmark.time, "time", return_value=NOW),
                        mock.patch.object(benchmark.fight_demand, "monster_data", return_value={}),
                        mock.patch.object(benchmark, "cuts_of", return_value={})):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.a1, self.a2, self.b1 = NOW - 100, NOW - 200, NOW - 300
        self.key_a1, self.key_a2, self.key_b1 = raw_key(PLAYER_A, 1), raw_key(PLAYER_A, 2), raw_key(PLAYER_B, 1)
        self.store = MemStore({
            self.key_a1: upload(run_doc(self.a1, taken=4), run_doc(self.a2, taken=9)),
            self.key_a2: upload(run_doc(NOW - 150, taken=6)),
            self.key_b1: upload(run_doc(self.b1, taken=2, enc="ENCOUNTER.B")),
            **profile(PLAYER_A, [self.a1, self.a2, NOW - 150]), **profile(PLAYER_B, [self.b1])})

    def refresh(self, store=None):
        store = store or self.store
        out = io.StringIO()
        with mock.patch.object(benchmark, "_get_store", return_value=store), contextlib.redirect_stdout(out):
            benchmark.refresh({}, None)
        store.log = out.getvalue().splitlines()
        return json.loads(store.log[-1])

    def outputs(self, store):
        return {key: store.objects[key] for key in (benchmark.BENCHMARK_KEY, benchmark.SHOWCASE_KEY)}

    def cold(self):
        """What a refresh with no cache publishes from the store's current objects."""
        fresh = MemStore({k: v for k, v in self.store.objects.items() if k != benchmark.UPLOAD_CACHE_KEY})
        self.refresh(fresh)
        return self.outputs(fresh)

    def cache(self):
        head, *lines = gzip.decompress(self.store.objects[benchmark.UPLOAD_CACHE_KEY]).splitlines()
        return {"v": json.loads(head)["v"], "uploads": dict(json.loads(line) for line in lines)}

    def test_second_refresh_reads_no_uploads_and_publishes_the_same(self):
        first = self.refresh()
        self.assertEqual((first["uploads_read"], first["uploads_cached"]), (3, 0))
        published = self.outputs(self.store)
        self.assertGreater(len(benchmark._unpack(published[benchmark.BENCHMARK_KEY])["encounters"]), 0)
        self.assertTrue(benchmark._unpack(published[benchmark.SHOWCASE_KEY]))
        self.store.gets.clear()
        second = self.refresh()
        self.assertEqual(self.store.raw_gets(), [])
        self.assertEqual((second["uploads_read"], second["uploads_cached"]), (0, 3))
        self.assertEqual(self.outputs(self.store), published)
        self.assertEqual(published, self.cold())

    def op_runs(self, store=None):
        return benchmark._unpack((store or self.store).objects[benchmark.OP_RUNS_KEY])

    def test_the_op_runs_file_lists_every_op_win_newest_first_and_is_the_same_warm_and_cold(self):
        # a2 is the one run that is not OP; a loss and a Dread win never have a tile.
        op = lambda fights, encounters, cuts, slot=None: list(fights[0]["each"]) != [9]
        with mock.patch.object(benchmark.showcase, "is_op", op):
            self.refresh()
            first = self.store.objects[benchmark.OP_RUNS_KEY]
            doc = self.op_runs()
            self.assertEqual((doc["v"], doc["built"]), (1, NOW))
            self.assertEqual([(r["slug"], r["name"], r["ts"]) for r in doc["runs"]],
                             [("slug1", "Name1", self.a1), ("slug1", "Name1", NOW - 150), ("slug2", "Name2", self.b1)])
            self.assertEqual(doc["runs"][0]["deck"], [["CARD.A", 0]])
            self.assertEqual((doc["runs"][0]["char"], doc["runs"][0]["asc"], doc["runs"][0]["mode"]), ("SILENT", 1, "standard"))
            self.assertNotIn("mp", doc["runs"][0])
            self.assertEqual(doc["runs"][0]["build"], "v0.106.1")
            self.store.gets.clear()
            self.refresh()
            self.assertEqual(self.store.raw_gets(), [])
            self.assertEqual(self.store.objects[benchmark.OP_RUNS_KEY], first)
            fresh = MemStore({k: v for k, v in self.store.objects.items() if k != benchmark.UPLOAD_CACHE_KEY})
            self.refresh(fresh)
            self.assertEqual(fresh.objects[benchmark.OP_RUNS_KEY], first)

    def test_an_unpublished_run_is_not_in_the_op_runs_file(self):
        with mock.patch.object(benchmark.showcase, "is_op", return_value=True):
            self.store.objects.update(profile(PLAYER_B, []))
            self.refresh()
        self.assertEqual({r["slug"] for r in self.op_runs()["runs"]}, {"slug1"})

    def test_a_failed_op_runs_build_costs_nothing_else(self):
        self.store.fail_put.add(benchmark.OP_RUNS_KEY)
        with mock.patch.object(benchmark.showcase, "is_op", return_value=True):
            self.refresh()
        self.assertTrue(any("op_runs_failed" in line for line in self.store.log))
        self.assertIn(benchmark.SHOWCASE_KEY, self.store.objects)
        self.assertNotIn(benchmark.OP_RUNS_KEY, self.store.objects)

    def test_a_new_upload_is_the_only_one_read(self):
        self.refresh()
        new_key = raw_key(PLAYER_B, 3, "b")
        self.store.add(new_key, upload(run_doc(NOW - 50, taken=7)))
        self.store.objects.update(profile(PLAYER_B, [self.b1, NOW - 50]))
        self.store.gets.clear()
        self.refresh()
        self.assertEqual(self.store.raw_gets(), [new_key])
        self.assertEqual(self.outputs(self.store), self.cold())

    def test_an_unpublished_run_drops_out_and_comes_back_without_a_read(self):
        self.refresh()
        with_run = self.outputs(self.store)
        self.store.objects.update(profile(PLAYER_A, [self.a1, NOW - 150]))  # a2 unpublished
        self.store.gets.clear()
        self.refresh()
        self.assertEqual(self.store.raw_gets(), [])
        without_run = self.outputs(self.store)
        self.assertNotEqual(without_run, with_run)
        self.assertEqual(without_run, self.cold())
        self.store.objects.update(profile(PLAYER_A, [self.a1, self.a2, NOW - 150]))
        self.store.gets.clear()
        self.refresh()
        self.assertEqual(self.store.raw_gets(), [])
        self.assertEqual(self.outputs(self.store), with_run)

    def test_a_deleted_upload_drops_out_with_its_cache_entry(self):
        self.refresh()
        with_upload = self.outputs(self.store)
        del self.store.objects[self.key_b1]
        self.store.gets.clear()
        result = self.refresh()
        self.assertEqual(self.store.raw_gets(), [])
        self.assertEqual(result["uploads_cached"], 2)
        self.assertEqual(set(self.cache()["uploads"]), {self.key_a1, self.key_a2})
        self.assertNotEqual(self.outputs(self.store), with_upload)
        self.assertEqual(self.outputs(self.store), self.cold())

    def test_another_version_or_a_corrupt_cache_is_read_in_full(self):
        self.refresh()
        good = self.outputs(self.store)
        blob = self.store.objects[benchmark.UPLOAD_CACHE_KEY]
        lines = gzip.decompress(blob).splitlines()
        head = {"v": benchmark.CACHE_VERSION, "n": 1}
        for bad in (jsonl({**head, "v": "something else"}, [self.key_a1, None]), b"not a gzip", jsonl(),
                    jsonl({"v": benchmark.CACHE_VERSION}), jsonl(head, [self.key_a1, {"runs": 5}]),
                    blob[:len(blob) // 2], blob[:-4],  # cut off
                    gzip.compress(b"\n".join(lines[:-1]) + b"\n")):  # whole gzip, one upload short
            self.store.objects[benchmark.UPLOAD_CACHE_KEY] = bad
            self.store.gets.clear()
            result = self.refresh()
            self.assertEqual(sorted(self.store.raw_gets()), sorted([self.key_a1, self.key_a2, self.key_b1]))
            self.assertEqual(result["uploads_read"], 3)
            self.assertEqual(self.outputs(self.store), good)
            self.assertEqual(self.cache()["v"], benchmark.CACHE_VERSION)  # and the cache is rewritten
            self.assertTrue(any("benchmark_cache_unreadable_failed" in line for line in self.store.log))

    def test_a_cache_of_another_version_is_dropped_by_its_metadata_without_being_unpacked(self):
        self.refresh()
        good = self.outputs(self.store)
        key = benchmark.UPLOAD_CACHE_KEY
        self.assertEqual(self.store.meta[key], {"v": benchmark.CACHE_VERSION})
        real_gzip = gzip.GzipFile
        for meta in ({"v": "something else"}, {}, {"v": None}, "not a dict"):
            self.store.meta[key] = meta
            cache_body, etag_before = self.store.objects[key], self.store.etags[key]
            unpacked = []

            def open_gzip(*args, fileobj=None, mode=None, **kwargs):
                if mode != "wb" and fileobj is not None:
                    unpacked.append(fileobj.getvalue())
                return real_gzip(*args, fileobj=fileobj, mode=mode, **kwargs)
            self.store.gets.clear()
            with mock.patch.object(benchmark.gzip, "GzipFile", open_gzip):
                self.assertEqual(benchmark.load_upload_cache(self.store), ({}, etag_before, False))
                result = self.refresh()
            self.assertNotIn(cache_body, unpacked)
            self.assertEqual(result["uploads_read"], 3)
            self.assertEqual(self.outputs(self.store), good)
            self.assertEqual(self.store.meta[key], {"v": benchmark.CACHE_VERSION})  # rewritten over the old one
            self.store.gets.clear()
            self.assertEqual(self.refresh()["uploads_read"], 0)  # and read warm the next time

    def test_a_store_that_returns_no_metadata_reads_everything(self):
        self.refresh()
        store = FakeStore(dict(self.store.objects))  # its get() is (body, {}, etag): no metadata item
        self.assertEqual(benchmark.load_upload_cache(store), ({}, "etag", False))

    def test_an_unreadable_upload_is_cached_as_skipped(self):
        bad_key = raw_key(PLAYER_A, 5, "c")
        self.store.add(bad_key, b"not gzip")
        first = self.refresh()
        self.assertEqual(first["skipped_uploads"], 1)
        self.assertIsNone(self.cache()["uploads"][bad_key])
        self.store.gets.clear()
        second = self.refresh()
        self.assertEqual(self.store.raw_gets(), [])
        self.assertEqual(second["skipped_uploads"], 1)
        self.assertEqual(self.outputs(self.store), self.cold())

    def test_the_newer_copy_of_a_run_wins_warm_as_it_does_cold(self):
        older, newer = raw_key(PLAYER_A, 6, "d"), raw_key(PLAYER_A, 7, "e")
        for key, taken in ((older, 20), (newer, 1)):
            self.store.add(key, upload(run_doc(self.a1, taken=taken)))
        cold = self.cold()
        self.refresh()
        self.assertEqual(self.outputs(self.store), cold)
        self.store.gets.clear()
        self.refresh()
        self.assertEqual(self.store.raw_gets(), [])
        self.assertEqual(self.outputs(self.store), cold)
        del self.store.objects[newer]  # the older copy is the latest one left: a different benchmark
        self.refresh()
        self.assertNotEqual(self.outputs(self.store), cold)

    def test_a_failed_cache_write_does_not_stop_the_refresh(self):
        refused = MemStore(self.store.objects)
        refused.fail_put.add(benchmark.UPLOAD_CACHE_KEY)
        conflicted = MemStore(self.store.objects)
        conflicted.add(benchmark.UPLOAD_CACHE_KEY, b"not a cache")
        real_get = conflicted.get

        def get(key):
            got = real_get(key)
            if key == benchmark.UPLOAD_CACHE_KEY:
                conflicted.etags[key] = "replaced meanwhile"  # the etag we were handed is now stale
            return got
        conflicted.get = get
        for store in (refused, conflicted):
            self.refresh(store)
            self.assertTrue(any("benchmark_cache_save_failed" in line for line in store.log))
            self.assertIn(benchmark.BENCHMARK_KEY, store.objects)
            self.assertIn(benchmark.SHOWCASE_KEY, store.objects)

    def test_the_cache_version_comes_from_the_source_files(self):
        self.assertRegex(benchmark.CACHE_VERSION, r"^[0-9a-f]{16}$")
        with mock.patch.object(benchmark, "__file__", str(Path(__file__).with_name("no-such-file.py"))):
            self.assertRegex(benchmark._code_version(), r"^[0-9a-f]{16}$")
            self.assertNotEqual(benchmark._code_version(), benchmark.CACHE_VERSION)

    def test_a_change_to_how_a_log_is_read_starts_the_next_refresh_from_an_empty_cache(self):
        # The tile's turn records and the showcase's peaks come from the stored log, so the files
        # that read it are part of the version: a cached upload read by an older reading is not reused.
        for module in (benchmark.measured, benchmark.run_records, benchmark.measured.dt,
                       benchmark.measured.dt.fight_hp, benchmark.hall):
            with self.subTest(module=module.__name__):
                with mock.patch.object(module, "__file__", str(Path(__file__).with_name("no-such-file.py"))):
                    self.assertNotEqual(benchmark._code_version(), benchmark.CACHE_VERSION)
        # of handler.py, only the functions that decide an entry and the limits they read
        for name, other in (("clean_event_log", lambda obj: None), ("_slot_records", lambda *a: None),
                            ("TELEMETRY_MAX_NAME", 1)):
            with self.subTest(name=name), mock.patch.object(benchmark.handler_module, name, other):
                self.assertNotEqual(benchmark._code_version(), benchmark.CACHE_VERSION)
        with mock.patch.object(benchmark.handler_module, "__file__", "no-such-file.py"):
            self.assertEqual(benchmark._code_version(), benchmark.CACHE_VERSION)


def jsonl(*docs):
    return gzip.compress(b"".join(json.dumps(doc).encode() + b"\n" for doc in docs))


class CacheValues(unittest.TestCase):
    """The cache's round trip, and the sharing of repeated values on both ways into memory."""

    FIGHT = {"enc": "E.A", "char": None, "kind": 7, "build": [0, 106], "ids": ["M.X", None, 3, "M.X"]}

    def check(self, first, second):
        a, b = first["fights"][0], second["fights"][0]
        self.assertEqual(a, {**self.FIGHT, "build": (0, 106)})
        self.assertIs(a["build"], b["build"])
        self.assertIs(a["enc"], b["enc"])
        self.assertIs(a["ids"][0], b["ids"][0])
        self.assertIsNot(a["ids"], b["ids"])
        self.assertIsNot(a, b)

    def fight(self):
        return json.loads(json.dumps(self.FIGHT))

    def test_cache_round_trip_keeps_values_and_shares_repeats(self):
        entry = {"fights": [self.fight()], "tile": {"fights": [self.fight()], "name": None}}
        uploads = {"k1": {1: entry}, "k2": {2: {"fights": [self.fight()], "assisted": True}}, "bad": None}
        store = MemStore()
        benchmark.save_upload_cache(store, uploads, None)
        got, _, usable = benchmark.load_upload_cache(store)
        self.assertTrue(usable)
        self.assertEqual(list(got), ["k1", "k2", "bad"])
        self.assertIsNone(got["bad"])
        self.assertIsNone(got["k1"][1]["tile"]["name"])
        self.assertIs(got["k2"][2]["assisted"], True)
        self.check(got["k1"][1], got["k2"][2])
        self.check(got["k1"][1]["tile"], got["k2"][2])

    def test_a_fresh_parse_shares_with_the_same_pool(self):
        shared = {}
        with mock.patch.object(benchmark, "run_fights", side_effect=lambda *a, **k: [[self.fight()]]):
            got = [benchmark.upload_fights(FakeStore({KEY: upload(run_doc(n, win=False))}), KEY, shared=shared)[n]
                   for n in (1, 2)]
        self.check(*got)


def real_fights():
    """run_fights' own output for a standard co-op run and for a daily one, unpatched."""
    coop = run_doc(1)
    coop["players"] = coop["players"] * 2
    for point in coop["map_point_history"][0]:
        point["player_stats"] = [{"damage_taken": 3}, {"damage_taken": 4}]
    daily = {**run_doc(2, win=False), "game_mode": "daily"}
    return [f for doc, any_mode in ((coop, False), (daily, True))
            for fights in benchmark.run_fights({("s", doc["start_time"]): doc}, any_mode=any_mode) for f in fights]


class CompactFights(unittest.TestCase):
    """A fight is held as a Fight, and reads and is written as the dict it came from."""

    def setUp(self):
        patcher = mock.patch.object(benchmark.fight_demand, "monster_data", return_value={})
        patcher.start()
        self.addCleanup(patcher.stop)

    def dicts(self):
        return json.loads(json.dumps(real_fights()))

    def restored(self, fights, shared=None):
        shared = {} if shared is None else shared
        return benchmark._restore({"fights": fights}, shared)["fights"], shared

    def test_every_fight_run_fights_builds_is_held_compact(self):
        # a key added to run_fights and not to FIGHT_FIELDS fails here
        fights = self.dicts()
        self.assertEqual(len(fights), 4)
        for f in fights:
            self.assertEqual(tuple(f), benchmark.FIGHT_FIELDS)
        got, shared = self.restored(fights)
        self.assertEqual([type(f) for f in got], [benchmark.Fight] * 4)
        self.assertNotIn(benchmark._UNPACKED, shared)
        self.assertIs(got[0]["ids"], got[3]["ids"])
        self.assertIs(got[0]["each"], got[1]["each"])
        self.assertIs(got[0]["build"], got[3]["build"])
        self.assertIsInstance(got[0]["ids"], tuple)
        self.assertIsInstance(got[0]["each"], tuple)

    def test_a_fight_reads_like_the_dict_it_replaces(self):
        want = self.dicts()[0]
        f = self.restored(self.dicts())[0][0]
        self.assertEqual(list(f), list(want))
        self.assertEqual(list(f.keys()), list(want))
        self.assertEqual(len(f), len(want))
        self.assertEqual(f["enc"], want["enc"])
        self.assertEqual((f.get("floor"), f.get("nothing"), f.get("nothing", 5)), (want["floor"], None, 5))
        self.assertIn("died", f)
        self.assertNotIn("get", f)
        for key in ("nothing", "get", "keys", "__class__"):
            with self.assertRaises(KeyError):
                f[key]
            self.assertIsNone(f.get(key))
        copy = {**f, "possible_fur_coat": True}
        self.assertIs(type(copy), dict)
        self.assertEqual(list(copy), list(want))
        self.assertTrue(copy["possible_fur_coat"])
        self.assertFalse(f["possible_fur_coat"])
        self.assertFalse(hasattr(f, "__dict__"))
        self.assertEqual(json.dumps(f, default=benchmark._fight_json), json.dumps(want))

    def test_equal_numbers_of_other_types_are_never_substituted(self):
        fights = self.dicts()[:4]
        for f, each, build in zip(fights, ([1], [1.0], [True], [1]), ([1], [1.0], [True], [1])):
            f["each"], f["build"] = each, build
        got, _ = self.restored(fights)
        self.assertEqual([repr(list(f["each"])) for f in got], ["[1]", "[1.0]", "[True]", "[1]"])
        self.assertEqual([repr(f["build"]) for f in got], ["(1,)", "(1.0,)", "(True,)", "(1,)"])
        self.assertEqual([type(f["each"]) for f in got], [tuple, list, list, tuple])
        self.assertIs(got[0]["each"], got[3]["each"])

    def test_odd_fights_stay_dicts_and_are_counted(self):
        extra, reordered, no_each, short, good = self.dicts()[:4] + self.dicts()[:1]
        extra["new"] = 1
        reordered = dict(reversed(list(reordered.items())))
        no_each["each"] = None
        del short["died"]
        got, shared = self.restored([extra, reordered, no_each, short, good])
        self.assertEqual([type(f) for f in got], [dict] * 4 + [benchmark.Fight])
        self.assertEqual(shared[benchmark._UNPACKED], 4)
        self.assertEqual([type(f["ids"]) for f in got[:4]], [list] * 4)

    def test_a_refresh_says_how_many_fights_stayed_dicts(self):
        odd = [[{"enc": "E", "build": [0, 106]}]]
        for fights, want in ((odd, ['{"benchmark_fight_unpacked_failed": 1}']), ([], [])):
            store = MemStore({raw_key(PLAYER_A, 1): upload(run_doc(1, win=False)), **profile(PLAYER_A, [1])})
            out = io.StringIO()
            with mock.patch.object(benchmark, "_get_store", return_value=store), contextlib.redirect_stdout(out), \
                    mock.patch.object(benchmark, "run_fights", side_effect=lambda *a, **k: json.loads(json.dumps(fights))), \
                    mock.patch.object(benchmark, "table", return_value={}), \
                    mock.patch.object(benchmark, "cuts_of", return_value={}), \
                    mock.patch.object(benchmark, "rating_mix", return_value={}):
                benchmark.refresh({}, None)
            self.assertEqual([line for line in out.getvalue().splitlines() if "unpacked" in line], want)

    def test_the_cache_text_is_that_of_the_dict_form_through_a_save_and_load(self):
        entry = {"fights": self.dicts(), "tile": {"fights": self.dicts()}}
        want = json.dumps(["k", {"runs": {1: entry}}], separators=(",", ":")).encode()
        parsed = json.loads(json.dumps(entry))
        shared = {}
        store = MemStore()
        uploads = {"k": {1: benchmark._restore_tile(benchmark._restore(parsed, shared), shared)}}
        benchmark.save_upload_cache(store, uploads, None)
        self.assertEqual(gzip.decompress(store.objects[benchmark.UPLOAD_CACHE_KEY]).splitlines()[1], want)
        loaded, etag, usable = benchmark.load_upload_cache(store)
        self.assertTrue(usable)
        for fights in (loaded["k"][1]["fights"], loaded["k"][1]["tile"]["fights"]):
            self.assertEqual([type(f) for f in fights], [benchmark.Fight] * 4)
        benchmark.save_upload_cache(store, loaded, etag)
        self.assertEqual(gzip.decompress(store.objects[benchmark.UPLOAD_CACHE_KEY]).splitlines()[1], want)


class ParseOneAtATime(unittest.TestCase):
    def test_uploads_are_fetched_together_and_parsed_one_at_a_time(self):
        together = threading.Barrier(4, timeout=10)  # breaks unless all four fetches are in at once
        parsing, most = [], []

        class Store(FakeStore):
            def get(self, key):
                together.wait()
                return super().get(key)

        def parse(*args, **kwargs):
            parsing.append(1)
            most.append(len(parsing))
            time.sleep(0.02)
            parsing.pop()
            return []

        store = Store({KEY: upload(run_doc(1, win=False))})
        with mock.patch.object(benchmark, "run_fights", parse), ThreadPoolExecutor(4) as pool:
            list(pool.map(lambda _: benchmark.upload_fights(store, KEY), range(4)))
        self.assertEqual(most, [1, 1, 1, 1])


class Context:
    invoked_function_arn = "arn:aws:lambda:x:1:function:benchmark"
    memory_limit_in_mb = "2048"

    def __init__(self, *seconds):
        self.seconds = list(seconds)  # the time left at each look; the last one repeats

    def get_remaining_time_in_millis(self):
        return 1000 * (self.seconds.pop(0) if len(self.seconds) > 1 else self.seconds[0])


class Resume(unittest.TestCase):
    """A rebuild too long for one invocation is handed to the next one."""

    setUp = IncrementalRefresh.setUp

    def run_once(self, event, context, store=None):
        store = store or self.store
        boto3, out = mock.Mock(), io.StringIO()
        with mock.patch.object(benchmark, "_get_store", return_value=store), contextlib.redirect_stdout(out), \
                mock.patch.object(benchmark, "READ_CHUNK", 2), mock.patch.dict(sys.modules, {"boto3": boto3}):
            benchmark.refresh(event, context)
        store.log = out.getvalue().splitlines()
        invoke = boto3.client.return_value.invoke
        return [json.loads(c.kwargs["Payload"]) for c in invoke.call_args_list], invoke

    def published(self, store):
        keys = ("BENCHMARK_KEY", "SHOWCASE_KEY", "OP_RUNS_KEY", "HALL_KEY")
        return {name: store.objects.get(getattr(benchmark, name)) for name in keys}

    def single_run(self):
        fresh = MemStore(self.store.objects)
        self.run_once({}, None, fresh)
        return self.published(fresh), fresh.objects[benchmark.UPLOAD_CACHE_KEY]

    def test_a_handed_off_rebuild_publishes_what_a_single_run_does(self):
        with mock.patch.object(benchmark.showcase, "is_op", return_value=True):
            want, cache = self.single_run()
            self.assertNotIn(None, want.values())
            payloads, invoke = self.run_once({"reserve_s": 800}, Context(700))
            self.assertEqual(payloads, [{"resume": 1, "cached": 2}])  # no reserve_s
            self.assertEqual(invoke.call_args.kwargs["InvocationType"], "Event")
            self.assertEqual(invoke.call_args.kwargs["FunctionName"], Context.invoked_function_arn)
            self.assertEqual(self.published(self.store), dict.fromkeys(want))
            self.store.gets.clear()
            payloads, _ = self.run_once(payloads[0], Context(900))
            self.assertEqual(payloads, [])
            self.assertEqual(self.store.raw_gets(), [self.key_b1])
            self.assertEqual(self.published(self.store), want)
            self.assertEqual(self.store.objects[benchmark.UPLOAD_CACHE_KEY], cache)

    def test_a_hand_off_after_the_last_chunk_leaves_a_publish_only_resume(self):
        want, _ = self.single_run()
        payloads, _ = self.run_once({}, Context(900, 100))  # short only after the second chunk
        self.assertEqual(payloads, [{"resume": 1, "cached": 3}])
        self.assertEqual(self.published(self.store), dict.fromkeys(want))
        self.store.gets.clear()
        payloads, _ = self.run_once(payloads[0], Context(10))  # nothing to read: the clock is not looked at
        self.assertEqual((payloads, self.store.raw_gets()), ([], []))
        self.assertEqual(self.published(self.store), want)

    def test_a_resumed_refresh_loads_compact_fights_and_publishes_the_same(self):
        seen = []
        real = benchmark.table

        def table(runs):
            seen.append([f for fights in runs for f in fights])
            return real(runs)

        with mock.patch.object(benchmark, "table", table), \
                mock.patch.object(benchmark.showcase, "is_op", return_value=True):
            want, _ = self.single_run()
            payloads, _ = self.run_once({}, Context(100))
            self.run_once(payloads[0], Context(900))
        self.assertEqual(self.published(self.store), want)
        for fights in seen:  # parsed fresh, then partly from the handed-off cache
            self.assertTrue(fights)
            self.assertEqual({type(f) for f in fights}, {benchmark.Fight})

    def test_a_resume_without_the_saved_cache_raises(self):
        with self.assertRaisesRegex(RuntimeError, "resume 1 found 0"):
            self.run_once({"resume": 1, "cached": 2}, None)  # no cache at all
        self.run_once({}, Context(100))
        with self.assertRaisesRegex(RuntimeError, "found 2 cached uploads, expected 3"):
            self.run_once({"resume": 1, "cached": 3}, None)
        for meta in ({"v": "something else"}, {"v": benchmark.CACHE_VERSION}):
            self.store.meta[benchmark.UPLOAD_CACHE_KEY] = meta
            self.store.objects[benchmark.UPLOAD_CACHE_KEY] = b"not a cache"
            with self.assertRaisesRegex(RuntimeError, "resume 1 found 0"):
                self.run_once({"resume": 1, "cached": 0}, None)
        self.assertNotIn(benchmark.BENCHMARK_KEY, self.store.objects)

    def test_a_failed_save_or_invoke_at_hand_off_raises(self):
        self.store.fail_put.add(benchmark.UPLOAD_CACHE_KEY)
        with self.assertRaisesRegex(RuntimeError, "could not save the cache"):
            self.run_once({}, Context(100))
        self.store.fail_put.clear()
        boto3 = mock.Mock()
        boto3.client.return_value.invoke.side_effect = OSError("denied")
        with mock.patch.object(benchmark, "_get_store", return_value=self.store), \
                mock.patch.dict(sys.modules, {"boto3": boto3}), mock.patch.object(benchmark, "READ_CHUNK", 2), \
                contextlib.redirect_stdout(io.StringIO()), self.assertRaisesRegex(OSError, "denied"):
            benchmark.refresh({}, Context(100))

    def test_no_ninth_resume(self):
        self.run_once({}, Context(100))
        for day in (4, 5, 6):
            self.store.add(raw_key(PLAYER_B, day, "z"), upload(run_doc(NOW - day)))
        self.store.objects.update(profile(PLAYER_B, [self.b1]))
        with self.assertRaisesRegex(RuntimeError, "after 8 resumes"):
            self.run_once({"resume": 8, "cached": 2}, Context(100))

    def test_a_retried_last_resume_raises_each_time_without_writing_or_invoking(self):
        self.run_once({}, Context(100))  # two of the three uploads are saved
        for day in (4, 5, 6):
            self.store.add(raw_key(PLAYER_B, day, "z"), upload(run_doc(NOW - day)))
        saved, puts = self.store.objects[benchmark.UPLOAD_CACHE_KEY], list(self.store.puts)
        boto3 = mock.Mock()
        for _ in range(2):
            with mock.patch.object(benchmark, "_get_store", return_value=self.store), \
                    mock.patch.dict(sys.modules, {"boto3": boto3}), mock.patch.object(benchmark, "READ_CHUNK", 2), \
                    contextlib.redirect_stdout(io.StringIO()), \
                    self.assertRaisesRegex(RuntimeError, "after 8 resumes"):
                benchmark.refresh({"resume": 8, "cached": 2}, Context(100))
        boto3.client.return_value.invoke.assert_not_called()
        self.assertEqual(self.store.puts, puts)
        self.assertEqual(self.store.objects[benchmark.UPLOAD_CACHE_KEY], saved)

    def test_a_hand_typed_resume_gets_no_extra_restarts(self):
        for typed in (-100, -1, 0, -float("inf")):
            payloads, _ = self.run_once({"resume": typed}, Context(100), self.store_with_cache())
            self.assertEqual([p["resume"] for p in payloads], [1], typed)
        for typed in (8, 999, float("inf"), float("nan"), "3", None, [], {}, True):
            store = self.store_with_cache()
            puts = list(store.puts)
            with self.assertRaisesRegex(RuntimeError, "after 8 resumes", msg=repr(typed)):
                self.run_once({"resume": typed}, Context(100), store)
            self.assertEqual(store.puts, puts, repr(typed))

    def store_with_cache(self):
        """A store holding an empty cache of this version, with every upload still to read."""
        store = MemStore(self.store.objects)
        store.objects.pop(benchmark.UPLOAD_CACHE_KEY, None)
        store.etags.pop(benchmark.UPLOAD_CACHE_KEY, None)
        benchmark.save_upload_cache(store, {}, None)
        return store

    def test_of_two_chains_on_the_same_cache_the_second_to_save_stops_quietly(self):
        store = self.store_with_cache()
        real_get, first = store.get, []

        def get(key):
            got = real_get(key)
            if key == benchmark.UPLOAD_CACHE_KEY and not first:
                first.append(None)  # the other chain loads this same etag, saves and hands off first
                first.extend(self.run_once({}, Context(100), store)[0])
                first.append(list(store.puts))
            return got

        store.get = get
        payloads, invoke = self.run_once({}, Context(100), store)
        self.assertEqual(first[1:-1], [{"resume": 1, "cached": 2}])
        self.assertEqual(payloads, [])
        invoke.assert_not_called()
        self.assertEqual(store.puts, first[-1])
        self.assertTrue(any("benchmark_handoff_conflict" in line for line in store.log))

    def test_a_conflict_at_hand_off_returns_quietly(self):
        self.store.add(benchmark.UPLOAD_CACHE_KEY, b"not a cache")
        real_get = self.store.get

        def get(key):
            got = real_get(key)
            if key == benchmark.UPLOAD_CACHE_KEY:
                self.store.etags[key] = "replaced meanwhile"
            return got
        self.store.get = get
        payloads, _ = self.run_once({}, Context(100))
        self.assertEqual(payloads, [])
        self.assertTrue(any("benchmark_handoff_conflict" in line for line in self.store.log))
        self.assertNotIn(benchmark.BENCHMARK_KEY, self.store.objects)

    def test_high_memory_is_reported_as_a_failure(self):
        resource = mock.Mock()
        resource.getrusage.return_value.ru_maxrss = 1600 * 1024  # past 75% of 2048 MB
        with mock.patch.dict(sys.modules, {"resource": resource}):
            self.run_once({}, Context(900))
        high = [json.loads(line) for line in self.store.log if "benchmark_memory_high_failed" in line]
        self.assertEqual((high[0]["peak_mb"], high[0]["limit_mb"], high[0]["resume"]), (1600, 2048, 0))
        resource.getrusage.return_value.ru_maxrss = 100 * 1024
        with mock.patch.dict(sys.modules, {"resource": resource}):
            self.run_once({}, Context(900))
        self.assertFalse(any("benchmark_memory_high" in line for line in self.store.log))


class BetaBuilds(unittest.TestCase):
    """A beta build is a normal build: its runs count in the benchmark and the pick screens."""

    def test_refresh_keeps_beta_runs_in_the_benchmark_and_the_pick_screens(self):
        seen = {}
        def table(runs):
            seen["runs"] = runs
            return {}
        upload = {1: {"fights": ["beta"], "build": "v0.115.0", "pick": {"build": "v0.115.0"}},
                  2: {"fights": ["ok"], "build": "v0.114.0"}}
        with mock.patch.object(benchmark, "_get_store") as gs,                 mock.patch.object(benchmark, "published_starts", return_value={1, 2}),                 mock.patch.object(benchmark, "upload_fights", return_value=upload),                 mock.patch.object(benchmark, "table", side_effect=table),                 mock.patch.object(benchmark, "cuts_of", return_value={}),                 mock.patch.object(benchmark, "rating_mix", return_value={}),                 mock.patch.object(benchmark, "publish_showcase"),                 mock.patch.object(benchmark, "publish_op_runs"),                 mock.patch.object(benchmark, "publish_mod_pack"),                 mock.patch.object(benchmark, "publish_pick_screens") as screens,                 contextlib.redirect_stdout(io.StringIO()):
            store = gs.return_value
            store.get.return_value = None
            store.list.return_value = ["raw/76561198000000001/20261101T000000Z-aaaaaaaaaaaaaaaa.ndjson.gz"]
            benchmark.refresh({}, None)
        self.assertEqual(sorted(seen["runs"]), [["beta"], ["ok"]])
        self.assertEqual(list(screens.call_args.args[2].values()), [{"build": "v0.115.0"}])

    def test_no_beta_switch_is_left_in_the_benchmark(self):
        self.assertFalse(hasattr(benchmark, "excluded_beta"))
        self.assertFalse(hasattr(benchmark, "beta_builds"))


if __name__ == "__main__":
    unittest.main()
