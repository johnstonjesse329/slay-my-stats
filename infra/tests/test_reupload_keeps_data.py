r"""A run sent again with less than before (no event log, a shorter one, an older snapshot) removes nothing.

    infra\.venv\Scripts\python.exe -m unittest infra/tests/test_reupload_keeps_data.py
"""
import sys
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(REPO), str(REPO / "infra" / "lambda" / "ingest"), str(REPO / "tools"),
                str(REPO / "tools" / "power_curve"), str(REPO / "infra" / "tests")]

import fixture_ids  # noqa: E402
import handler  # noqa: E402
import run  # noqa: E402
from test_ingest import NOW, STEAM_ID, MemStore, Uploads, body_of, minimal_run  # noqa: E402

_IDS = fixture_ids.table("ENCOUNTER.TOAD")  # made-up ID of these fixtures


def setUpModule():
    _IDS.start()


def tearDownModule():
    _IDS.stop()


PAL_ID = "76561198000000002"
TS = 1700000001
ENC = "ENCOUNTER.TOAD"
FIGHT = [("fight0", {"enc": ENC, "hp": 80}), ("turn0", {}), ("hp", {"c": "enemy", "enemy": True, "d": -30}),
         ("hit", {"by": "P", "t": "enemy", "enemy": True, "unb": 30}), ("fight1", {})]
MORE = FIGHT + [("turn0", {})] * 3  # the same fight in a fuller log
MOD = {"help": [{"kind": "rest", "floor": 1, "options": ["HEAL", "SMITH"], "taken": "HEAL"}],
       "maps": [{"act": 1, "width": 3, "height": 3, "points": [[0, 0, "Monster", []]], "path": [[0, 0]]}],
       "mods": [{"id": "BaseLib", "version": "1"}],
       "logHealth": {"v": 1, "incompleteFights": []}}


def node(hp=80, kind="monster", enc=ENC):
    return {"map_point_type": kind, "rooms": [{"room_type": kind, "model_id": enc, "turns_taken": 1}],
            "player_stats": [{"current_hp": hp, "max_hp": 80}]}


def copy(events=None, mod=None, floors=(80, 70, 60), ts=TS, **extra):
    """One upload of a run: `floors` is the HP after each floor, `events` the mod's log."""
    r = minimal_run(ts, build_id="v0.114.0", map_point_history=[[node(hp) for hp in floors]], **extra)
    if mod is not None:
        r["slay_my_stats_mod"] = mod
    if events:
        r["telemetry"] = {"v": 3, "log": [{"q": q, "f": 0, "t": 1, "k": k, "a": a}
                                          for q, (k, a) in enumerate(events, 1)]}
    return r


def full(**kw):
    return copy(MORE, mod=MOD, **kw)


KEPT = ("measured", "records", "help", "maps", "mods", "logHealth")


class Reupload(Uploads, unittest.TestCase):
    def send(self, *copies, steam_id=STEAM_ID):
        self.clock = getattr(self, "clock", NOW) + 120
        return self.ingest(body_of(*copies), now=self.clock, steam_id=steam_id)

    def stored(self, steam_id=STEAM_ID):
        (r,) = self.store.runs(steam_id)
        return r

    def kept(self, steam_id=STEAM_ID):
        r = self.stored(steam_id)
        return {k: r.get(k) for k in KEPT}

    def assertFull(self, got):
        self.assertEqual([k for k in KEPT if not got.get(k)], [])

    def test_mod_then_run_file(self):
        self.send(full())
        before = self.kept()
        self.assertFull(before)
        self.send(copy())
        self.assertEqual(self.kept(), before)

    def test_run_file_then_mod(self):
        self.send(copy())
        self.send(full())
        self.assertFull(self.kept())

    def test_mod_then_a_shorter_mod_log(self):
        self.send(full())
        before = self.stored()
        self.send(copy(FIGHT[:2], mod={}))
        self.assertEqual(self.stored(), before)

    def test_two_players_copies_of_one_multiplayer_run_stay_apart(self):
        def seat(events=None, mod=None):
            r = copy(events, mod=mod, seed="SHARED")
            r["players"] = [{"id": STEAM_ID, "character": "CHARACTER.IRONCLAD"},
                            {"id": PAL_ID, "character": "CHARACTER.SILENT"}]
            for n in r["map_point_history"][0]:
                n["player_stats"] = n["player_stats"] * 2
            return r

        self.send(seat(MORE, MOD))
        mine = self.stored()
        self.send(seat(), steam_id=PAL_ID)
        self.assertEqual(self.stored(), mine)
        self.assertEqual([k for k in ("measured", "help", "maps") if k in self.stored(PAL_ID)], [])

    def test_a_corrected_copy_with_another_history_wins_and_carries_nothing(self):
        self.send(full())
        self.send(copy(floors=(80, 55, 40)))
        self.assertEqual([k for k in KEPT if k in self.stored()], [])
        self.assertEqual(self.stored()["timeline"][1]["hpAfter"], 55)

    def test_snapshot_then_the_finished_run(self):
        self.send(full(floors=(80, 70, 60)))
        self.send(copy(floors=(80, 70, 60, 50)))
        self.assertEqual(self.stored()["floor"], 4)
        self.assertFull(self.kept())

    def test_finished_run_then_a_late_older_snapshot(self):
        self.send(copy(floors=(80, 70, 60, 50)))
        finished = self.stored()
        self.send(full(floors=(80, 70, 60)))
        self.assertEqual(self.stored(), finished)

    def test_an_auto_play_flag_stays_through_an_older_snapshot(self):
        self.send(copy(floors=(80, 70, 60, 50)))
        self.send(copy(floors=(80, 70, 60), mod={"mods": [{"id": "SpeedX"}]}))
        self.assertTrue(run.run_is_assisted(self.stored()))
        self.assertEqual(self.stored()["floor"], 4)

    def test_a_rebuild_from_the_raw_copies_keeps_the_data(self):
        self.send(full())
        before = self.stored()
        self.send(copy())
        handler.rebuild_profile(self.store, STEAM_ID)
        self.assertEqual(self.stored(), before)

    def test_a_rebuild_does_not_restore_a_floor_the_stored_log_withholds_or_abandons(self):
        cases = {"withheld": (FIGHT + [("turn0", {})], {"logHealth": {"v": 1, "incompleteFights": [0]}}, FIGHT),
                 "abandoned": (FIGHT[:4] + [("restart", {})], {}, FIGHT[:4])}
        for name, (events, mod, shorter) in cases.items():
            with self.subTest(name):
                self.store = MemStore()
                self.send(copy(events, mod=mod))  # the fuller log, with no row for the fight
                self.assertNotIn("measured", self.stored())
                self.send(copy(shorter, mod={}))  # a shorter log that has one
                handler.rebuild_profile(self.store, STEAM_ID)
                self.assertNotIn("measured", self.stored())

    def test_a_further_shorter_log_neither_repeats_nor_restores_the_last_floor(self):
        """Fights on floors 1 to 3, then a further copy of the run with a shorter log of them."""
        cases = {"has a row": ({}, [1, 2, 3], None),
                 "withheld": ({"logHealth": {"v": 1, "incompleteFights": [2]}}, [1, 2], 3)}
        for name, (mod, floors, cut) in cases.items():
            with self.subTest(name):
                self.store = MemStore()
                self.send(copy(MORE * 3, mod=mod, floors=(80, 70, 60)))
                self.assertEqual([r["floor"] for r in self.stored()["measured"]], floors)
                self.send(copy(FIGHT * 3, mod={}, floors=(80, 70, 60, 50)))
                got = self.stored()
                self.assertEqual(got["floor"], 4)
                self.assertEqual([r["floor"] for r in got["measured"]], floors)
                self.assertEqual(got.get("logCut", {}).get("floor"), cut)

    def test_the_same_copy_twice_leaves_the_month_file_unwritten(self):
        self.send(full())
        key = handler.month_key(self.store.slug(), handler.month_of(TS))
        for again in (full(), copy()):
            before = self.store.etag(key)
            self.send(again)
            self.assertEqual(self.store.etag(key), before)

    def test_shorter_copies_give_the_same_result_together_or_one_at_a_time(self):
        short, shorter = copy(FIGHT[:4], mod={}), copy(FIGHT[:2], mod={})
        cases = {"after the full log": ([full()], [short, shorter]),
                 "full log first in the same upload": ([], [full(), short]),
                 "full log last in the same upload": ([], [short, full()])}
        for name, (first, rest) in cases.items():
            with self.subTest(name):
                got = []
                for batches in ([rest], [[c] for c in rest]):
                    self.store = MemStore()
                    for batch in [first] * bool(first) + batches:
                        self.send(*batch)
                    key = handler.telemetry_key(STEAM_ID, TS)
                    got.append((self.stored(), self.store.json(key)))
                self.assertEqual(got[0], got[1])
                self.assertFull(got[0][0])
                self.assertEqual(len(got[0][1]["log"]), len(MORE))


    def test_an_equally_long_copy_with_another_result_carries_nothing(self):
        for other in ({"win": False}, {"was_abandoned": True}):
            with self.subTest(other):
                self.store = MemStore()
                self.send(full())
                self.send(copy(**other))
                self.assertEqual([k for k in KEPT if k in self.stored()], [])

    def test_a_rebuild_puts_no_figures_on_another_history(self):
        self.send(full())
        self.send(copy(FIGHT[:2], mod={}, floors=(80, 55, 40)))
        uploaded = self.stored()  # the new play, with only what its own log gives
        self.assertNotIn("help", uploaded)
        handler.rebuild_profile(self.store, STEAM_ID)
        self.assertEqual(self.stored(), uploaded)

    def test_a_rebuild_takes_a_shorter_log_as_the_upload_does(self):
        self.send(full())
        self.send(copy(FIGHT, mod={}))
        uploaded = self.stored()
        for key in self.store.list("telemetry/"):
            self.store.delete(key)  # the raw copies alone decide
        handler.rebuild_profile(self.store, STEAM_ID)
        self.assertEqual(self.stored(), uploaded)

    def test_a_rebuild_takes_no_figures_from_a_stored_log_of_another_play(self):
        self.send(copy(MORE, mod={}))
        self.send(copy(FIGHT[:2], mod={}, floors=(80, 55, 40)))
        uploaded = self.stored()  # what the new play's own log gives
        handler.rebuild_profile(self.store, STEAM_ID)
        self.assertEqual(self.stored(), uploaded)

    def multiplayer(self, floors, **kw):
        r = copy(floors=floors, seed="SHARED", **kw)
        r["players"] = [{"id": STEAM_ID, "character": "CHARACTER.IRONCLAD"},
                        {"id": PAL_ID, "character": "CHARACTER.SILENT"}]
        for n in r["map_point_history"][0]:
            n["player_stats"] = n["player_stats"] * 2
        return r

    def coop_file(self):
        return self.store.json(handler.coop_key("SHARED"))

    def test_a_late_older_snapshot_leaves_the_multiplayer_entry(self):
        finished, snapshot = self.multiplayer((80, 70, 60, 50)), self.multiplayer((80, 70, 60))
        self.send(finished)
        before = self.coop_file()
        self.send(snapshot)
        self.assertEqual(self.coop_file(), before)
        handler.rebuild_profile(self.store, STEAM_ID)
        self.assertEqual(self.coop_file(), before)
        self.store.delete(handler.coop_key("SHARED"))  # a rebuild lists it again from the finished copy
        handler.rebuild_profile(self.store, STEAM_ID)
        self.assertEqual(self.coop_file(), before)


class Combine(unittest.TestCase):
    """handler.combine on parsed records."""

    def record(self, floors=1, **fields):
        return {"timeline": [{"floor": n, "type": "monster", "enc": ENC, "hpBefore": 80, "hpAfter": 70}
                             for n in range(floors)], **fields}

    def test_a_further_copy_with_a_shorter_log_adds_only_what_is_missing(self):
        prev = self.record(1, measured=[{"floor": 1, "v": "old"}], records={"a": 1, "b": None},
                           logHealth={"v": 1})
        new = self.record(2, measured=[{"floor": 1, "v": "new"}, {"floor": 2, "v": "new"}],
                          records={"a": 2, "b": 3, "c": 4}, logCut={"floor": 2}, logHealth={"v": 2})
        got = handler.combine(prev, new, True)
        self.assertEqual(got["measured"], [{"floor": 1, "v": "old"}, {"floor": 2, "v": "new"}])
        self.assertEqual(got["records"], {"a": 1, "b": 3, "c": 4})
        self.assertNotIn("logCut", got)  # floor 2 has a row
        self.assertEqual(got["logHealth"], {"v": 1})
        self.assertEqual(len(got["timeline"]), 2)

    def test_a_further_copy_gives_no_row_to_a_floor_the_fuller_log_reached_without_one(self):
        prev = self.record(2, measured=[{"floor": 1}])
        new = self.record(3, measured=[{"floor": 1}, {"floor": 2}, {"floor": 3}])
        self.assertEqual(handler.combine(prev, new, True)["measured"], [{"floor": 1}, {"floor": 3}])

    def test_a_copy_without_a_log_keeps_the_unsettled_floors(self):
        prev = self.record(2, logUnsettled=[1])
        self.assertEqual(handler.combine(prev, self.record(2)).get("logUnsettled"), [1])

    def test_a_further_copy_adds_only_the_unsettled_floors_past_the_fuller_log(self):
        prev = self.record(2, logUnsettled=[1])
        new = self.record(4, measured=[{"floor": 4}], logUnsettled=[2, 3, 4])
        self.assertEqual(handler.combine(prev, new, True)["logUnsettled"], [1, 3])

    def test_a_log_cut_never_names_a_floor_with_a_row(self):
        prev = self.record(1, measured=[{"floor": 1}])
        for floor, cut in ((1, None), (2, {"floor": 2})):
            with self.subTest(floor):
                new = self.record(2, logCut={"floor": floor})
                self.assertEqual(handler.combine(prev, new, True).get("logCut"), cut)

    def test_lists_are_joined_by_what_each_entry_is(self):
        def entry(floor, kind, taken):
            return {"floor": floor, "kind": kind, "taken": taken}

        prev = self.record(help=[entry(1, "card", "a"), entry(2, "shop", "b"), entry(2, "shop", "c")],
                           helpEvery=True, maps=[{"act": 1, "v": "old"}, {"act": 2, "v": "old"}],
                           mods=[{"id": "A", "version": "1"}, {"id": "B", "version": "1"}])
        new = self.record(help=[entry(1, "card", "z"), entry(2, "shop", "y"), entry(3, "rest", "x")],
                          maps=[{"act": 3, "v": "new"}, {"act": 2, "v": "new"}],
                          mods=[{"id": "A", "version": "2"}, {"id": "C", "version": "1"}])
        got = handler.combine(prev, new)
        self.assertEqual([e["taken"] for e in got["help"]], ["z", "b", "c", "x"])
        self.assertTrue(got["helpEvery"])
        self.assertEqual([(m["act"], m["v"]) for m in got["maps"]], [(1, "old"), (2, "new"), (3, "new")])
        self.assertEqual({m["id"]: m["version"] for m in got["mods"]}, {"A": "2", "B": "1", "C": "1"})
        self.assertEqual(handler.combine(got, got), got)
        unsorted = self.record(maps=[{"act": 2}, {"act": 1}])
        self.assertEqual(handler.combine(unsorted, unsorted), unsorted)


class Fields(unittest.TestCase):
    """A field only a mod upload has must be one combine knows about."""

    def test_every_field_only_a_mod_upload_has_is_listed(self):
        read = set()

        class Watched(dict):
            def get(self, key, default=None):
                read.add(key)
                return super().get(key, default)

        parsed = run.parse_run_data(copy(mod=Watched(MOD)), steam_id=STEAM_ID)
        plain = run.parse_run_data(copy(), steam_id=STEAM_ID)
        listed = {*handler.LOG_BLOCK, *handler.CARRIED_LISTS, *handler.NOT_CARRIED,
                  *(f for along in handler.CARRIED_LISTS.values() for f in along)}
        self.assertEqual(set(parsed) - set(plain) - listed, set())
        # A new mod key the parser reads may give a new field this run doesn't trigger: list the field in
        # handler.py (LOG_BLOCK, CARRIED_LISTS or NOT_CARRIED), then the key here.
        self.assertEqual(read - {"help", "maps", "mods", "logHealth", "shops", "chests", "bot_health",
                                 "installed_game_version"}, set())


if __name__ == "__main__":
    unittest.main()
