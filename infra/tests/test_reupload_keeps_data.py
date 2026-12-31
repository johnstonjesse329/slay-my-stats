r"""A run sent again with less than before (no event log, a shorter one, an older snapshot) removes nothing.

    infra\.venv\Scripts\python.exe -m unittest infra/tests/test_reupload_keeps_data.py
"""
import sys
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(REPO), str(REPO / "infra" / "lambda" / "ingest"), str(REPO / "tools"),
                str(REPO / "tools" / "power_curve"), str(REPO / "infra" / "tests")]

import handler  # noqa: E402
import run  # noqa: E402
from test_ingest import NOW, STEAM_ID, MemStore, Uploads, body_of, minimal_run  # noqa: E402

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
