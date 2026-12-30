import contextlib
import gzip
import hashlib
import io
import json
import re
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import test_benchmark  # noqa: F401 -- sets up the import path
import benchmark
import handler
import mod_pack

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tools"))
import build_mod_pack  # noqa: E402

STATIC = {"synergy": {"cards": {}}, "archetypes": {}, "basic": ["CARD.STRIKE"],
          "fixedEvents": ["E"]}
BENCH = {"encounters": {"ENCOUNTER.A": {"pool": [90, 110], "many": False, "count": 1, "tiers": [
    {"turns": 3.1, "taken": 6.2, "rate": 2, "n": 40, "fast": 2,
     "coop": {"turns": 4, "taken": 5, "n": 6, "rate": 1}}, {}]}},
    "cuts": {"acts": [], "run": {"guard": [0, 1], "pace": [0, 1]}}, "ratings": {"x": 1}}
STATS = {"givenVersion": 1, "solo": {"chars": {"FOOL": [20, 15]}, "cards": {"CARD.A": [20, 15]}, "relics": {},
                  "killers": {"X": 1},
                  "records": {"fastestWin": {"slug": "me", "steamId": "76561198000000001"}},
                  "picks": {"FOOL": {"cards": {"CARD.A": [9, 2, 3, 4, 5, 6, 7, 0],
                                               "CARD.B": [1, 2, 3, 4]},
                                     "events": {"E": {"v": 5, "o": {"A": [3, 2, {"hurt": 1}],
                                                                    "B.C": [1, 1, {}]}},
                                                "F": {"v": 2, "o": {"A": [2, 0, {}]}}}},
                            "SILENT": {"events": {"E": {"v": 4, "o": {"A": [1, 1, {}]}}}}}}}
ACTS = {"v": 1, "actPickVersion": 1, "givenVersion": 1, "solo": {"actPicks": {"2": {
    "picks": {"FOOL": {"cards": {"CARD.A": [4, 1, 0, 0, 6, 2, 1, 0]}}},
    "asc": {"5": {"FOOL": {"cards": {"CARD.A": [4, 1, 0, 0, 6, 2, 1, 0]}}}}}}}, "multi": {"actPicks": {}}}


class ShopSlots(unittest.TestCase):
    """The shop's share (slots 8 and 9) is for the site alone: the mod pack reads the first slots and is unchanged."""

    def test_the_pack_is_byte_identical_with_longer_slot_lists(self):
        def longer(doc):
            if isinstance(doc, dict):
                return {k: longer(v) for k, v in doc.items()}
            return doc + [0] * (8 - len(doc)) + [3, 1] if isinstance(doc, list) and len(doc) == 8 else doc
        pack = lambda stats, acts: mod_pack.encode(mod_pack.build(BENCH, stats, {}, 0, acts)[0])
        self.assertEqual(longer(STATS["solo"]["picks"]["FOOL"]["cards"]["CARD.A"])[8:], [3, 1])
        self.assertEqual(pack({**longer(STATS), "shopVersion": 1}, {**longer(ACTS), "shopVersion": 1}), pack(STATS, ACTS))


class Granted(unittest.TestCase):
    """Relics obtained without a choice count in neither picks nor wins picked."""

    @staticmethod
    def pack(relics, given):
        mark = {"givenVersion": handler.GIVEN_VERSION} if given else {}
        stats = {**mark, "solo": {"picks": {"FOOL": {"relics": relics}}}}
        acts = {**mark, "solo": {"actPicks": {"1": {"picks": {"FOOL": {"relics": relics}}}}}}
        lane = mod_pack.build(BENCH, stats, {}, 0, acts)[0]["lanes"]["solo"]
        return lane["picks"]["FOOL"]["relics"], lane["actPicks"]["1"]["FOOL"]["relics"]

    def test_granted_wins_are_left_out(self):
        runs = [{"char": "FOOL", "won": won, "mins": 9, "relicsOffered": {"RELIC.A": [
            {"floor": 1, "type": "elite", "picked": True, "granted": True}] if handed else [
            {"floor": 1, "type": "shop", "picked": True}]}}
            for won, handed in ((True, True), (True, True), (True, False), (False, False))]
        relics = handler.tally(runs, "a")["solo"]["picks"]["FOOL"]["relics"]
        for got in self.pack(relics, True):
            self.assertEqual(got, {"RELIC.A": [2, 1, 2, 0]})

    def test_wins_never_exceed_picks(self):
        relics = {"RELIC.MOSTLY_GIVEN": [10, 9, 0, 0, 1, 0, 9, 8], "RELIC.ONLY_GIVEN": [5, 5, 0, 0, 0, 0, 5, 5]}
        for got in self.pack(relics, True):
            self.assertEqual(got, {"RELIC.MOSTLY_GIVEN": [1, 1, 1, 0], "RELIC.ONLY_GIVEN": [0, 0, 0, 0]})
            self.assertTrue(all(wins <= picks for picks, wins, _, _ in got.values()))

    def test_old_totals_keep_every_id_and_its_granted_wins(self):
        seven = {"RELIC.GIVEN": [10, 9, 0, 0, 1, 0, 9], "RELIC.CHOSEN": [2, 1, 0, 0, 3, 1, 0],
                 "RELIC.SIX": [2, 1, 0, 0, 3, 1]}
        partial = {"RELIC.GIVEN": [10, 9, 0, 0, 1, 0, 9, 1]}  # slot 7 counted only since the release
        for given in (False, True):  # a 7-slot entry has no granted wins to take out either way
            for got in self.pack(seven, given):
                self.assertEqual(got, {"RELIC.GIVEN": [1, 9, 1, 0], "RELIC.CHOSEN": [2, 1, 3, 1],
                                       "RELIC.SIX": [2, 1, 3, 1]})
        for given, wins in ((False, 9), (True, 8)):
            for got in self.pack(partial, given):
                self.assertEqual(got, {"RELIC.GIVEN": [1, wins, 1, 0]})
        self.assertEqual(mod_pack.GIVEN_VERSION, handler.GIVEN_VERSION)


class Build(unittest.TestCase):
    def test_pack(self):
        pack, name, body, _, _ = mod_pack.build(BENCH, STATS, STATIC, 100.5, ACTS)
        self.assertEqual((pack["v"], pack["built"], pack["synergy"]), (1, 100, name))
        self.assertEqual(pack["ruler"]["encounters"]["ENCOUNTER.A"], {"pool": [90, 110], "tiers": [
            {"turns": 3.1, "taken": 6.2, "n": 40, "coop": {"turns": 4, "taken": 5, "n": 6}}, {}]})
        self.assertNotIn("ratings", pack["ruler"])
        solo = pack["lanes"]["solo"]
        self.assertEqual(set(solo), {"chars", "cards", "relics", "picks", "actPicks", "events"})
        self.assertEqual(solo["events"], {"E": {"v": 9, "o": {"A": [4, 3]}}, "F": {"o": {"A": [2, 0]}}})
        self.assertEqual(solo["picks"], {"FOOL": {"cards": {"CARD.A": [2, 2, 5, 6]}, "relics": {}},
                                          "SILENT": {"cards": {}, "relics": {}}})
        self.assertEqual(solo["actPicks"], {"2": {"FOOL": {"cards": {"CARD.A": [3, 1, 6, 2]}, "relics": {}}}})
        self.assertEqual(pack["lanes"]["multi"]["actPicks"], {})
        self.assertEqual(mod_pack.build(BENCH, STATS, STATIC, 1)[0]["lanes"]["solo"]["actPicks"], {})  # no file: empty
        self.assertEqual(json.loads(body)["basic"], ["CARD.STRIKE"])
        self.assertRegex(name, r"^synergy\.[0-9a-f]{10}\.json$")

    def test_event_stages_sum_over_characters_and_drop_grants(self):
        stats = {"solo": {"picks": {
            "FOOL": {"events": {"EVENT.MUSEUM_OF_TORTURE": {
                "v": 3, "h": 2, "o": {"CONTINUE": [3, 2, {}]},
                "s": {"DISPLAY": {"DISPLAY.BREAK_OUT": [2, 1, {"hurt": 2}]}}},
                "EVENT.NOHIST": {"v": 1, "o": {"A": [1, 0, {}]}}}},
            "SILENT": {"events": {"EVENT.MUSEUM_OF_TORTURE": {
                "v": 1, "h": 1, "o": {"CONTINUE": [1, 1, {}]},
                "s": {"DISPLAY": {"DISPLAY.BREAK_OUT": [1, 1, {}], "DISPLAY.STAY": [0, 0, {}]}}}}}}}}
        events = mod_pack.build(BENCH, stats, {}, 0)[0]["lanes"]["solo"]["events"]
        self.assertEqual(events["EVENT.MUSEUM_OF_TORTURE"], {
            "o": {"CONTINUE": [4, 3]}, "h": 3,
            "s": {"DISPLAY": {"DISPLAY.BREAK_OUT": [3, 2], "DISPLAY.STAY": [0, 0]}}})
        self.assertEqual(events["EVENT.NOHIST"], {"o": {"A": [1, 0]}})  # no "s" or "h"

    def test_no_game_data_leaves_out_synergy(self):
        pack, name, body, _, _ = mod_pack.build(BENCH, {}, {}, 0)
        self.assertEqual((name, body, pack["synergy"]), (None, None, None))
        self.assertIsNone(pack["advice"])


ADVICE = {"v": 1, "rev": 3, "solves": {"CARD.A": 1}, "sets": {}, "cardLines": {}, "lines": {}, "numbers": {},
          "extra": [1]}
REPO_ROOT = Path(__file__).resolve().parents[2]


class Advice(unittest.TestCase):
    def test_committed_advice_file_is_valid(self):
        """The pre-publish check: mod_advice.json at the repo root must have the shape the mod reads."""
        doc = json.loads((REPO_ROOT / "mod_advice.json").read_text(encoding="utf-8"))
        self.assertIsNone(mod_pack.advice_problem(doc))
        self.assertIsNotNone(mod_pack.advice_file(doc)[0])

    def test_shape_check(self):
        bad = [None, [], {**ADVICE, "v": 2}, {**ADVICE, "v": True}, {**ADVICE, "rev": -1}, {**ADVICE, "rev": "1"},
               {**ADVICE, "rev": 1.5}, {**ADVICE, "rev": True}] +               [{**ADVICE, k: []} for k in mod_pack.ADVICE_SECTIONS] +               [{k: v for k, v in ADVICE.items() if k != "numbers"}]
        for doc in bad:
            self.assertIsNotNone(mod_pack.advice_problem(doc), doc)
        self.assertIsNone(mod_pack.advice_problem(ADVICE))

    def test_name_is_hash_of_compact_sorted_bytes(self):
        name, body = mod_pack.advice_file(ADVICE)
        self.assertEqual(body, json.dumps(ADVICE, sort_keys=True, separators=(",", ":")).encode())
        self.assertEqual(name, f"advice.{hashlib.sha256(body).hexdigest()[:10]}.json")
        reordered = dict(reversed(list(ADVICE.items())))
        self.assertEqual(mod_pack.advice_file(reordered), (name, body))
        self.assertEqual(mod_pack.build(BENCH, STATS, STATIC, 1, None, ADVICE)[0]["advice"], name)

    def test_unusable_file_is_logged_and_the_pack_still_publishes(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "mod_advice.json"
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                self.assertIsNone(mod_pack.advice_data(path))  # missing
                path.write_text("{not json", encoding="utf-8")
                self.assertIsNone(mod_pack.advice_data(path))
                path.write_text('{"v": 2}', encoding="utf-8")
                self.assertIsNone(mod_pack.advice_data(path))
            self.assertEqual(out.getvalue().count("mod_advice_unusable"), 3)
        store = FakeStore({benchmark.STATS_KEY: benchmark._pack(STATS)})
        with mock.patch.object(mod_pack, "static_data", return_value=STATIC), \
                mock.patch.object(mod_pack, "advice_data", return_value=None), \
                contextlib.redirect_stdout(io.StringIO()):
            benchmark.publish_mod_pack(store, BENCH, 100)
        pack = json.loads(gzip.decompress(store.objects[mod_pack.PACK_KEY]))
        self.assertIsNone(pack["advice"])
        self.assertFalse([k for k in store.objects if k.startswith("mod/v1/advice.")])

    def test_published_before_the_pack_and_kept(self):
        order = []

        class Store(FakeStore):
            def put(self, key, data, metadata, if_match):
                order.append(key)
                super().put(key, data, metadata, if_match)

        store = Store({})
        with contextlib.redirect_stdout(io.StringIO()):
            mod_pack.publish(store, BENCH, STATS, 1, STATIC, None, ADVICE)
            name = mod_pack.advice_file(ADVICE)[0]
            mod_pack.publish(store, BENCH, STATS, 2, STATIC, None, {**ADVICE, "rev": 4})
        self.assertLess(order.index(mod_pack.PREFIX + name), order.index(mod_pack.PACK_KEY))
        self.assertEqual(order.count(mod_pack.PREFIX + name), 1)  # written once
        self.assertIn(mod_pack.PREFIX + name, store.objects)  # the old version is still there
        self.assertEqual(len([k for k in store.objects if k.startswith("mod/v1/advice.")]), 2)
        self.assertEqual(gzip.decompress(store.objects[mod_pack.PREFIX + name]),
                         mod_pack.advice_file(ADVICE)[1])


class FakeStore:
    def __init__(self, objects):
        self.objects = objects

    def get(self, key):
        return (self.objects[key], 0, "etag", {}) if key in self.objects else None

    def put(self, key, data, metadata, if_match):
        self.objects[key] = data


class CacheHeaders(unittest.TestCase):
    def test_s3_cache_control(self):
        store = handler.S3Store.__new__(handler.S3Store)
        store._s3, store._bucket = mock.Mock(), "b"
        for key in ("mod/v1/pack.json.gz", "mod/v1/synergy.0a1b2c3d4e.json", "mod/v1/advice.0a1b2c3d4e.json"):
            store.put(key, b"x", {}, None)
        self.assertEqual([c.kwargs["CacheControl"] for c in store._s3.put_object.call_args_list],
                         ["public, max-age=3600", "public, max-age=31536000, immutable",
                          "public, max-age=31536000, immutable"])


class Publish(unittest.TestCase):
    def test_writes_both_files_without_steam_ids(self):
        store = FakeStore({benchmark.STATS_KEY: benchmark._pack(STATS)})
        with mock.patch.object(mod_pack, "static_data", return_value=STATIC), \
                mock.patch.object(mod_pack, "advice_data", return_value=ADVICE), \
                contextlib.redirect_stdout(io.StringIO()):
            benchmark.publish_mod_pack(store, BENCH, 100)
            benchmark.publish_mod_pack(store, BENCH, 200)  # the next day replaces the pack
        files = {k: gzip.decompress(v).decode() for k, v in store.objects.items() if k.startswith("mod/v1/")}
        self.assertEqual(len(files), 4)  # pack, its meta, synergy, advice
        pack = json.loads(files[mod_pack.PACK_KEY])
        self.assertEqual(pack["built"], 200)
        meta = json.loads(files[mod_pack.META_KEY])  # what the ingest compares uploaded runs with
        self.assertEqual(meta, {"built": 200, "id": hashlib.sha256(store.objects[mod_pack.PACK_KEY]).hexdigest()[:10]})
        self.assertIn(mod_pack.PREFIX + pack["synergy"], files)
        self.assertIn(mod_pack.PREFIX + pack["advice"], files)
        for text in files.values():
            self.assertIsNone(re.search(r"7656119\d{10}", text))

    def test_gamma_script_publishes_from_gamma_data(self):
        store = FakeStore({benchmark.STATS_KEY: benchmark._pack(STATS),
                           benchmark.BENCHMARK_KEY: benchmark._pack(BENCH)})
        with mock.patch.object(build_mod_pack, "game_data", return_value=STATIC),                 contextlib.redirect_stdout(io.StringIO()):
            build_mod_pack.publish_gamma(store)
        pack = json.loads(gzip.decompress(store.objects[mod_pack.PACK_KEY]))
        self.assertIn(mod_pack.PREFIX + pack["synergy"], store.objects)

    def test_a_failure_is_logged_not_raised(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            benchmark.publish_mod_pack(FakeStore({}), BENCH, 0)
        self.assertIn("mod_pack_failed", out.getvalue())


if __name__ == "__main__":
    unittest.main()
