r"""Tests for the Lambda rebuild: recount_stats, the worker and the coordinator.

    infra\.venv\Scripts\python.exe -m unittest infra/tests/test_rebuild.py

The coordinator's call to the worker function (handler._invoke_worker) is replaced
by a fake, so nothing here touches AWS.
"""
import io
import json
import os
import sys
import threading
import time
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(REPO), str(REPO / "infra" / "lambda" / "ingest"), str(REPO / "tools"),
                str(REPO / "infra" / "tests")]

import handler  # noqa: E402
from test_ingest import STEAM_ID, NOW, Uploads, body_of, minimal_run  # noqa: E402
import fixture_ids  # noqa: E402

_IDS = fixture_ids.table("ENCOUNTER.A", "ENCOUNTER.B", "ENCOUNTER.C")  # made-up IDs of these fixtures


def setUpModule():
    _IDS.start()


def tearDownModule():
    _IDS.stop()


OTHER_ID = "76561198000000002"


class RecountTests(Uploads, unittest.TestCase):
    def test_recount_matches_a_one_at_a_time_tally(self):
        self.ingest(body_of(minimal_run(1700000001), minimal_run(1700000002)))
        self.ingest(body_of(minimal_run(1700000003)), steam_id=OTHER_ID, name="Other", now=NOW + 120)
        # What tools/rebuild_stats.py always did, one player at a time.
        players, _ = handler._read_index(self.store)
        expected, seeds = handler.empty_stats(), {}
        for p in players:
            got = self.store.get(handler.blob_key(p["slug"]))
            seeded = []
            for _, runs in handler.stored_months(self.store, p["slug"], handler._unpack(got[0])):
                handler.merge_stats(expected, handler.tally(runs, p["slug"]))
                seeded += handler.seed_entries(runs)
            seeds[p["slug"]] = seeded
        solo, multi = expected["solo"]["runs"], expected["multi"]["runs"]
        acts = handler.split_acts(expected)  # moves the per-act picks out of expected, as the recount does
        self.store.delete(handler.STATS_KEY)
        self.store.delete(handler.ACTS_KEY)
        lines = []
        result = handler.recount_stats(self.store, workers=3, report=lines.append)
        self.assertEqual(result, {"players": 2, "allRuns": expected["allRuns"],
                                  "solo": solo, "multi": multi})
        self.assertEqual(result["allRuns"], 3)
        self.assertEqual(self.store.json(handler.STATS_KEY), json.loads(json.dumps(expected)))
        self.assertEqual(self.store.json(handler.ACTS_KEY), json.loads(json.dumps(acts)))
        for slug, seeded in seeds.items():
            self.assertEqual(self.store.json(handler.seeds_key(slug)), {"v": 1, "runs": seeded})
        self.assertEqual(len(lines), 2)
        self.assertIn("[2/2]", lines[1])


class AssistedRecountTests(Uploads, unittest.TestCase):
    def test_recount_rewrites_stats_acts_seeds_and_index_without_the_assisted_run(self):
        self.ingest(body_of(minimal_run(1700000001, seed="CLEAN"),
                            minimal_run(1700000002, seed="AUTO", slay_my_stats_mod={"mods": [{"id": "SpeedX", "version": "1"}]}),
                            minimal_run(1700000003, seed="BASE", slay_my_stats_mod={"mods": [{"id": "BaseLib", "version": "1"}]})))
        slug = handler._read_index(self.store)[0][0]["slug"]
        for key in (handler.STATS_KEY, handler.ACTS_KEY, handler.seeds_key(slug)):
            self.store.delete(key)
        out = handler.recount_stats(self.store, workers=1)
        self.assertEqual(out["allRuns"], 2)
        self.assertEqual(self.store.json(handler.STATS_KEY)["allRuns"], 2)
        self.assertIn(handler.ACTS_KEY, self.store.objects)
        self.assertEqual(sorted(s["s"] for s in self.store.json(handler.seeds_key(slug))["runs"]), ["BASE", "CLEAN"])
        self.assertEqual(handler._read_index(self.store)[0][0]["runs"], 2)
        self.assertEqual(len(self.store.runs()), 3)  # the month file still holds all three


class RawOrderTests(Uploads, unittest.TestCase):
    def test_raw_uploads_come_in_key_order_however_the_reads_finish(self):
        keys = [f"raw/{STEAM_ID}/2026010{i}T000000Z-{i:016d}.ndjson.gz" for i in range(1, 8)]
        for k in keys:
            self.store.put(k, k.encode(), {}, None)
        real_get = self.store.get

        def slow_get(key):  # the earlier the key, the later its read finishes
            if key in keys:
                time.sleep(0.01 * (len(keys) - keys.index(key)))
            return real_get(key)

        with patch.object(self.store, "get", slow_get):
            got = list(handler._raw_uploads(self.store, STEAM_ID))
        self.assertEqual([k for k, _ in got], keys)
        self.assertEqual([b for _, b in got], [k.encode() for k in keys])

    def test_more_uploads_than_the_read_window(self):
        keys = [f"raw/{STEAM_ID}/20260101T000000Z-{i:016d}.ndjson.gz" for i in range(handler.IO_THREADS * 3 + 5)]
        for k in keys:
            self.store.put(k, k.encode(), {}, None)
        self.assertEqual([k for k, _ in handler._raw_uploads(self.store, STEAM_ID)], keys)


class StatsWorkerTests(Uploads, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.ingest(body_of(minimal_run(1700000001), minimal_run(1700000002)))
        self.ingest(body_of(minimal_run(1700000003)), steam_id=OTHER_ID, name="Other", now=NOW + 120)
        self.patches = [patch.object(handler, "_get_store", return_value=self.store),
                        patch.dict(os.environ, {"REBUILD_WORKER_FUNCTION": "worker"})]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in self.patches:
            p.stop()

    def fake_client(self, calls):
        class Body:
            def __init__(self, out):
                self.out = out

            def read(self):
                return json.dumps(self.out).encode()

        def invoke(FunctionName, InvocationType, Payload):
            event = json.loads(Payload)
            calls.append(event)
            time.sleep(0.03 if event["slug"] == handler._read_index(self.store)[0][0]["slug"] else 0)
            return {"Payload": Body(handler.rebuild_worker_handler(event, None))}

        return type("Client", (), {"invoke": staticmethod(invoke)})

    def test_stats_event_writes_seeds_and_a_temp_tally(self):
        slug = handler._read_index(self.store)[0][0]["slug"]
        out = handler.rebuild_worker_handler({"stats": True, "slug": slug}, None)
        self.assertEqual(out["tmpKey"], f"rebuild-tmp/stats/{slug}.json.gz")
        self.assertEqual((out["slug"], out["count"]), (slug, 2))
        self.assertEqual(len(self.store.json(out["tmpKey"])), 1)  # one month
        self.assertIn("runs", self.store.json(handler.seeds_key(slug)))
        self.assertEqual(handler.rebuild_worker_handler({"stats": True, "slug": "nobody"}, None),
                         {"slug": "nobody", "missing": True})

    def test_merge_in_list_order_matches_a_local_recount(self):
        handler.recount_stats(self.store)
        local = self.store.json(handler.STATS_KEY), self.store.json(handler.ACTS_KEY)
        merged, calls = [], []
        real_merge = handler.merge_stats

        def spy(total, delta):
            merged.append(delta["allRuns"])
            return real_merge(total, delta)

        client = self.fake_client(calls)
        with patch.object(handler, "merge_stats", spy):
            res = handler.recount_stats(
                self.store, 8, read=lambda slug: handler._stats_from_worker(self.store, slug, client))
        self.assertEqual((self.store.json(handler.STATS_KEY), self.store.json(handler.ACTS_KEY)), local)
        self.assertEqual(res["allRuns"], 3)
        self.assertEqual(merged, [2, 1])  # the first listed player first, though it finished last
        self.assertEqual(len(calls), 2)
        self.assertEqual(self.store.list("rebuild-tmp/"), [])  # temp tallies are gone

    def test_coordinator_recounts_through_workers(self):
        client = self.fake_client([])
        with patch.object(handler, "known_ids", return_value={"x"}),                 patch.object(handler, "_worker_client", lambda parallel: client):
            out = handler.rebuild_handler({"statsOnly": True}, None)
        self.assertEqual((out["stats"]["players"], out["stats"]["allRuns"]), (2, 3))


class WorkerTests(Uploads, unittest.TestCase):
    def test_worker_returns_summary_or_error_dict(self):
        self.ingest(body_of(minimal_run(1700000001)))
        with patch.object(handler, "_get_store", return_value=self.store):
            ok = handler.rebuild_worker_handler({"steamId": STEAM_ID, "dryRun": False}, None)
            self.assertEqual((ok["runs"], ok["fromRaw"]), (1, 1))
            steps = {"read_summary", "read_raw", "parse", "read_months", "write_months", "coop", "put_summary", "total"}
            self.assertEqual(set(ok["timings"]), steps)
            self.assertTrue(all(v >= 0 and v == round(v, 2) for v in ok["timings"].values()))
            self.assertGreaterEqual(ok["timings"]["total"], ok["timings"]["parse"])
            missing = handler.rebuild_worker_handler({"steamId": OTHER_ID}, None)
        self.assertEqual(missing, {"steamId": OTHER_ID, "error": "no_profile",
                                   "message": f"No profile for {OTHER_ID}."})

    def test_worker_links_mode_returns_links_summary_and_timings(self):
        self.ingest(body_of(minimal_run(1700000001)))
        with patch.object(handler, "_get_store", return_value=self.store):
            out = handler.rebuild_worker_handler({"steamId": STEAM_ID, "links": True}, None)
            self.assertEqual((out["slug"], out["multiplayerRuns"], out["seeds"]), ("mrbean", 0, 0))
            self.assertEqual(set(out["timings"]), {"read_summary", "read_months", "links", "total"})
            missing = handler.rebuild_worker_handler({"steamId": OTHER_ID, "links": True}, None)
        self.assertEqual(missing["error"], "no_profile")


class ParallelLimitTests(Uploads, unittest.TestCase):
    """Calls block until LIMIT of them are in flight, then wait a moment for one too many."""
    LIMIT = 3
    TARGETS = 8

    def setUp(self):
        super().setUp()
        self.cond = threading.Condition()
        self.live, self.peak = {}, {}
        self.ids = [f"765611980000001{i:02d}" for i in range(self.TARGETS)]
        self.store.put(handler.INDEX_KEY, handler._pack({"players": [{"slug": f"s{i}"} for i in range(self.TARGETS)]}),
                       {}, None)
        client = type("Client", (), {"invoke": staticmethod(self.invoke)})
        for p in (patch.object(handler, "_get_store", return_value=self.store),
                  patch.object(handler, "known_ids", return_value={"x"}),
                  patch.object(handler, "_worker_client", lambda parallel: client),
                  patch.dict(os.environ, {"REBUILD_PARALLEL": str(self.LIMIT), "REBUILD_WORKER_FUNCTION": "worker"})):
            p.start()
            self.addCleanup(p.stop)

    def invoke(self, FunctionName, InvocationType, Payload):
        event = json.loads(Payload)
        kind = "stats" if event.get("stats") else "links" if event.get("links") else "full"
        with self.cond:
            self.live[kind] = self.live.get(kind, 0) + 1
            self.peak[kind] = max(self.peak.get(kind, 0), self.live[kind])
            self.cond.notify_all()
            self.cond.wait_for(lambda: self.peak[kind] >= self.LIMIT, timeout=2)
            self.cond.wait_for(lambda: self.peak[kind] > self.LIMIT, timeout=0.2)
            self.live[kind] -= 1
        out = {"slug": event.get("slug"), "missing": True} if kind == "stats" else {"slug": "p", "runs": 1}
        return {"Payload": io.BytesIO(json.dumps(out).encode())}

    def check(self, event, *kinds):
        handler.rebuild_handler(event, None)
        self.assertEqual(self.peak, {kind: self.LIMIT for kind in kinds})

    def test_full_pass(self):
        self.check({"steamIds": self.ids, "passes": 1, "stats": False}, "full")

    def test_links_only_pass(self):
        self.check({"steamIds": self.ids, "passes": 2, "stats": False}, "full", "links")

    def test_stats_recount_after_a_rebuild(self):
        self.check({"steamIds": self.ids, "passes": 1}, "full", "stats")

    def test_stats_only(self):
        self.check({"statsOnly": True}, "stats")


class ParallelValueTests(unittest.TestCase):
    def read(self, value):
        env = {} if value is None else {"REBUILD_PARALLEL": value}
        out = io.StringIO()
        with patch.dict(os.environ, env), redirect_stdout(out):
            if value is None:
                os.environ.pop("REBUILD_PARALLEL", None)
            return handler._rebuild_parallel(), out.getvalue()

    def test_missing_or_invalid_warns_and_gives_one(self):
        for value in (None, "", "lots", "2.5", "0", "-4"):
            with self.subTest(value=value):
                got, printed = self.read(value)
                self.assertEqual(got, 1)
                self.assertIn("WARNING: REBUILD_PARALLEL", printed)

    def test_a_valid_value_is_used_quietly(self):
        self.assertEqual(self.read("55"), (55, ""))


class CoordinatorTests(Uploads, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.saved = handler._known
        handler._known = frozenset({"CHARACTER.IRONCLAD"})
        self.calls, self.live, self.peak = [], 0, 0
        self.link_calls = []
        self.drop_calls = []
        self.lock = threading.Lock()
        self.busy_once = set()
        self.patches = [
            patch.object(handler, "_get_store", return_value=self.store),
            patch.object(handler, "_invoke_worker", self.fake_invoke),
            patch.object(handler, "_worker_client", lambda parallel: None),
            patch.dict(os.environ, {"REBUILD_PARALLEL": "3"}),
        ]
        for p in self.patches:
            p.start()
        for sid in ("76561198000000020", "76561198000000021", "76561198000000022",
                    "76561198000000003", "76561198000000009"):
            self.store.put(handler.id_key(sid), handler._pack({"slug": "p" + sid[-2:]}), {}, None)

    def tearDown(self):
        for p in self.patches:
            p.stop()
        handler._known = self.saved

    def fake_invoke(self, steam_id, dry_run, client=None, links=False, allow_drop=None):
        with self.lock:
            self.live += 1
            self.peak = max(self.peak, self.live)
            self.calls.append((steam_id, dry_run))
            self.link_calls.append((steam_id, links))
            self.drop_calls.append((steam_id, allow_drop))
        time.sleep(0.02)
        with self.lock:
            self.live -= 1
        if steam_id in self.busy_once:
            self.busy_once.discard(steam_id)
            return {"steamId": steam_id, "error": "busy", "message": "changed"}
        if steam_id.endswith("22"):
            return {"steamId": steam_id, "error": "no_profile", "message": "none"}
        if steam_id.endswith("03"):
            return {"steamId": steam_id, "error": "bad", "slug": "p03", "message": "broke"}
        # The worker's slower players: the higher the last digits, the longer it took.
        total = int(steam_id[-2:]) / 10
        return {"slug": "p" + steam_id[-2:], "runs": 4, "held": 1, "dropped": 2,
                "timings": {"parse": total / 2, "total": total}}

    def test_two_passes_in_order_with_capped_parallelism(self):
        out = handler.rebuild_handler({"all": True, "stats": False}, None)
        self.assertEqual(len(self.calls), 9)  # the player with no profile is left out of the links pass
        self.assertEqual(len(set(s for s, _ in self.calls[:5])), 5)  # pass 1 finished before pass 2 began
        self.assertEqual({s for s, _ in self.calls[:5] if not s.endswith("22")}, {s for s, _ in self.calls[5:]})
        self.assertLessEqual(self.peak, 3)
        self.assertGreater(self.peak, 1)
        first = out["passes"][0]
        self.assertEqual((first["rebuilt"], first["held"], first["dropped"]), (3, 3, 6))
        self.assertEqual(first["failed"], [{"slug": "p03", "message": "broke"}])  # no_profile isn't a failure
        self.assertNotIn("stats", out)
        self.assertEqual([w["steamId"] for w in first["slowest"]], ["76561198000000021", "76561198000000020", "76561198000000009"])
        self.assertEqual(first["slowest"][0], {"steamId": "76561198000000021", "seconds": 2.1,
                                               "timings": {"parse": 1.05, "total": 2.1}})
        self.assertIn("elapsedSeconds", out)
        # Pass 1 is the full rebuild, pass 2 only refreshes links.
        self.assertEqual({l for _, l in self.link_calls[:5]}, {False})
        self.assertEqual({l for _, l in self.link_calls[5:]}, {True})
        self.assertEqual([p["links"] for p in out["passes"]], [False, True])

    def test_allow_drop_reaches_every_worker_in_every_pass(self):
        handler.rebuild_handler({"steamIds": ["76561198000000020", "76561198000000021"], "allowDrop": [1690000000],
                                 "stats": False}, None)
        self.assertEqual(len(self.drop_calls), 4)  # two players, a full pass and a links pass
        self.assertEqual([a for _, a in self.drop_calls], [[1690000000]] * 4)

    def test_no_allow_drop_means_workers_get_none(self):
        handler.rebuild_handler({"steamIds": ["76561198000000020"], "stats": False}, None)
        self.assertEqual({a for _, a in self.drop_calls}, {None})

    def test_passes_option_counts_one_full_plus_link_passes(self):
        handler.rebuild_handler({"steamIds": ["76561198000000020"], "passes": 3, "stats": False}, None)
        self.assertEqual(self.link_calls, [("76561198000000020", False), ("76561198000000020", True),
                                           ("76561198000000020", True)])

    def test_dry_run_skips_the_links_pass(self):
        out = handler.rebuild_handler({"steamIds": ["76561198000000020"], "dryRun": True}, None)
        self.assertEqual(self.link_calls, [("76561198000000020", False)])
        self.assertEqual(len(out["passes"]), 1)

    def test_busy_is_retried_once_and_stats_follow(self):
        self.busy_once = {"76561198000000020"}
        out = handler.rebuild_handler({"steamIds": ["76561198000000020", "76561198000000021"], "passes": 1}, None)
        self.assertEqual([s for s, _ in self.calls].count("76561198000000020"), 2)
        self.assertEqual((out["passes"][0]["rebuilt"], out["passes"][0]["failed"]), (2, []))
        self.assertEqual(out["stats"]["players"], 0)  # recounted from the (empty) index

    def test_stats_only_skips_the_passes(self):
        out = handler.rebuild_handler({"statsOnly": True}, None)
        self.assertEqual(self.calls, [])
        self.assertEqual(out["passes"], [])
        self.assertIn("stats", out)

    def test_dry_run_passes_through_and_recounts_nothing(self):
        out = handler.rebuild_handler({"steamIds": ["76561198000000020"], "dryRun": True}, None)
        self.assertEqual({d for _, d in self.calls}, {True})
        self.assertNotIn("stats", out)

    def test_refuses_without_game_data(self):
        handler._known = None
        with patch.object(handler, "known_ids", return_value=None):
            with self.assertRaises(RuntimeError):
                handler.rebuild_handler({"all": True}, None)
        self.assertEqual(self.calls, [])


if __name__ == "__main__":
    unittest.main()


class MeasuredGuardTests(Uploads, unittest.TestCase):
    """A re-read never drops a floor a run publishes; a shorter stored log is put back from raw/ first."""

    def setUp(self):
        super().setUp()
        import tempfile
        import rebuild_profiles
        import test_ingest
        self.tool = rebuild_profiles
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.root = Path(self.folder.name)
        kind = next(c for c in vars(test_ingest).values()
                    if isinstance(c, type) and "stale_month" in vars(c))
        t = kind("test_a_partial_reupload_never_shortens_the_private_log")
        t.setUp()
        first, second, third = (t.t.attempt(q, f, enc=enc) for f, (q, enc) in
                                enumerate(zip((0, 101, 301), ("ENCOUNTER.A", "ENCOUNTER.B", "ENCOUNTER.C"))))
        events = first + second + third
        self.kind, self.third = t, third
        self.first, self.abandoned = first, t.t.attempt(101, 1, enc="ENCOUNTER.B", finish=False) + [t.t.restart(200, 1, 1)]
        self.doc = doc = t.run_doc(3)
        for node, enc in zip(doc["map_point_history"][0], ("ENCOUNTER.A", "ENCOUNTER.B", "ENCOUNTER.C")):
            node["rooms"][0]["model_id"] = enc
        self.store = handler.DirStore(self.root / "data")
        self.ingest(body_of({**doc, "telemetry": {"v": 3, "log": events}}))
        self.ts = self.store_runs()[0]["ts"]
        self.log_key = handler.telemetry_key(STEAM_ID, self.ts)
        self.month_key = handler.month_key("mrbean", handler.month_of(self.ts))
        self.full = len(self.read(self.log_key)["log"])
        self.published = self.store_runs()[0]["measured"]
        self.store_log(first)  # the stored log lacks the second and third fights
        self.assertEqual([row["floor"] for row in self.published], [1, 2, 3])

    def store_log(self, events):
        self.put(self.log_key, {**self.read(self.log_key), "log": events})

    def floors(self):
        return [row["floor"] for row in self.store_runs()[0].get("measured", [])]

    def read(self, key):
        return handler._unpack(self.store.get(key)[0])

    def put(self, key, obj):
        held = self.store.get(key)
        self.store.put(key, handler._pack(obj), {}, held[2])

    def store_runs(self):
        return self.read(handler.month_key("mrbean", handler.month_of(1700000000)
                                           if not hasattr(self, "ts") else handler.month_of(self.ts)))["runs"]

    def stale(self, **extra):
        doc = self.read(self.month_key)
        doc["runs"][0].update(extra)
        self.put(self.month_key, doc)

    def files(self, folder="data"):
        root = self.root / folder
        return {p.relative_to(root).as_posix(): p.read_bytes() for p in root.rglob("*") if p.is_file()}

    def redo(self, store=None, **kw):
        return self.tool.rederive_measured(store or self.store, STEAM_ID, "mrbean", redo=True, **kw)

    def drop_raw(self):
        for key in self.store.list("raw/"):
            self.store.delete(key)

    def test_the_fuller_log_is_put_back_and_every_floor_stays(self):
        raw = {k: self.store.get(k)[0] for k in self.store.list("raw/")}
        done = self.redo()
        self.assertEqual((done["restored"], done["kept"]), (1, 0))
        self.assertEqual(len(self.read(self.log_key)["log"]), self.full)
        self.assertEqual(self.store_runs()[0]["measured"], self.published)
        self.assertEqual({k: self.store.get(k)[0] for k in self.store.list("raw/")}, raw)

    def test_a_dry_run_writes_nothing(self):
        before = self.files()
        done = self.redo(dry_run=True)
        self.assertEqual((done["restored"], done["kept"], done["added"]), (1, 0, 0))
        self.assertEqual(self.files(), before)

    def test_with_no_fuller_upload_the_published_numbers_stay(self):
        self.drop_raw()
        self.stale(records={"damageInTurn": {"n": 5}})
        before = self.files()
        done = self.redo()
        self.assertEqual((done["kept"], done["restored"], done["added"], done["errors"]), (1, 0, 0, 0))
        self.assertEqual(list(done["keptRuns"]), [self.ts])
        self.assertEqual(self.files(), before)

    def test_an_abandoned_only_floor_is_removed(self):
        self.drop_raw()
        self.stale(measured=self.published[:2])
        self.store_log(self.first + self.abandoned)
        done = self.redo()
        self.assertEqual((done["kept"], done["restored"]), (0, 0))
        self.assertEqual(self.floors(), [1])

    def test_a_replay_cut_short_without_attempt_numbers_keeps_its_floor(self):
        self.drop_raw()
        self.stale(measured=self.published[:2])
        replay = [self.kind.t.attempt(q, 1, enc="ENCOUNTER.B", finish=False) for q in (101, 201)]
        self.store_log(self.first + replay[0] + replay[1])
        done = self.redo()
        self.assertEqual(done["keptRuns"], {self.ts: [2]})
        self.assertEqual(self.floors(), [1, 2])

    def stripped(self):
        """A log with its abandoned attempts and restarts cut out: fight A finished, then B as attempt 2."""
        return self.first + self.kind.t.attempt(201, 1, enc="ENCOUNTER.B", number=2) + self.third

    def test_a_log_with_its_abandoned_attempts_cut_out_is_restored(self):
        real = self.first + self.abandoned + self.stripped()[len(self.first):]  # what was uploaded
        self.drop_raw()
        self.store.put(f"raw/{STEAM_ID}/20260101T000000Z-{1:016d}.mod.ndjson.gz",
                       body_of({**self.doc, "telemetry": {"v": 3, "log": real}}), {}, None)
        self.store_log(self.stripped())
        done = self.redo()
        self.assertEqual((done["restored"], done["kept"]), (1, 0))
        self.assertEqual(self.store_runs()[0]["measured"], self.published)

    def test_a_log_with_its_abandoned_attempts_cut_out_and_no_upload_keeps_the_fight(self):
        self.drop_raw()
        self.store_log(self.stripped())
        done = self.redo()
        self.assertEqual(done["keptRuns"], {self.ts: [1]})
        self.assertEqual(self.floors(), [1, 2, 3])

    def test_a_killed_backup_leaves_no_file_to_trust(self):
        backup = self.tool._Backup(self.store, self.root / "backup")
        held = self.store.get(self.month_key)
        with patch.object(self.tool.os, "replace", side_effect=OSError("killed")), self.assertRaises(OSError):
            backup.put(self.month_key, b"new", {}, held[2])
        self.assertFalse((self.root / "backup" / self.month_key).exists())
        backup.put(self.month_key, b"new", {}, held[2])
        self.assertEqual((self.root / "backup" / self.month_key).read_bytes(), held[0])

    def test_an_upload_between_two_tries_leaves_both_versions_in_the_backup(self):
        first = self.store.get(self.month_key)[0]
        for data in (b"first try", b"second try"):
            self.tool._Backup(self.store, self.root / "backup").put(
                self.month_key, data, {}, self.store.get(self.month_key)[2])
            if data == b"first try":
                self.store.put(self.month_key, b"an upload", {}, self.store.get(self.month_key)[2])
        saved = self.files("backup")
        self.assertEqual(saved.pop(self.month_key), first)
        self.assertEqual(list(saved.values()), [b"an upload"])

    def test_every_months_counts_add_up(self):
        doc = self.read(handler.blob_key("mrbean"))
        later = self.ts + 40 * 86400
        other = handler.month_of(later)
        self.store.put(handler.month_key("mrbean", other),
                       handler._pack({"v": 2, "runs": [{**self.store_runs()[0], "ts": later}]}), {}, None)
        doc["months"][other] = next(iter(doc["months"].values()))
        self.put(handler.blob_key("mrbean"), doc)
        self.store.put(handler.telemetry_key(STEAM_ID, later), self.store.get(self.log_key)[0], {}, None)
        done = self.redo()  # the second month is short too, and the uploads are read during the first
        self.assertEqual((done["runs"], done["kept"], done["restored"]), (2, 1, 1))
        real, hit = self.store.put, []

        def put(key, data, metadata, if_match):
            if key == handler.month_key("mrbean", other) and not hit:
                hit.append(1)
                raise handler.StoreConflict()
            return real(key, data, metadata, if_match)

        for month in (self.month_key, handler.month_key("mrbean", other)):
            held = self.read(month)
            held["runs"][0]["measured"][0]["draw"] = 99
            self.put(month, held)
        with patch.object(self.store, "put", put):
            done = self.redo()
        self.assertEqual((done["runs"], done["added"], len(hit)), (2, 2, 1))

    def test_a_missing_floor_is_kept_and_an_abandoned_one_removed_in_one_run(self):
        self.drop_raw()
        self.stale(measured=[{**row, "draw": 99} for row in self.published], records={"damageInTurn": {"n": 5}})
        self.store_log(self.first + self.abandoned)
        done = self.redo()
        self.assertEqual(done["keptRuns"], {self.ts: [3]})
        self.assertEqual(self.floors(), [1, 3])
        run = self.store_runs()[0]
        self.assertEqual([row["draw"] for row in run["measured"]], [self.published[0]["draw"], 99])
        self.assertNotEqual(run.get("records"), {"damageInTurn": {"n": 5}})  # floor 2's fight may have set them

    def test_a_run_that_loses_nothing_never_reads_the_uploads(self):
        self.assertEqual(self.redo()["restored"], 1)
        asked, real = [], self.store.list
        with patch.object(self.store, "list", lambda p: (asked.append(p), real(p))[1]):
            self.assertEqual(self.redo()["restored"], 0)
        self.assertEqual([p for p in asked if p.startswith("raw/")], [])

    def test_an_upload_landing_before_the_write_survives(self):
        self.stale(measured=[{**self.published[0], "draw": 99}, *self.published[1:]])
        real, hit = self.store.put, []

        def put(key, data, metadata, if_match):
            if key == self.month_key and not hit:
                hit.append(1)
                doc = self.read(key)
                doc["runs"].append({**doc["runs"][0], "ts": self.ts + 1})
                real(key, handler._pack(doc), {}, self.store.get(key)[2])
            return real(key, data, metadata, if_match)

        with patch.object(self.store, "put", put):
            done = self.redo(self.tool._Backup(self.store, self.root / "backup"))
        self.assertEqual([r["ts"] for r in self.store_runs()], [self.ts, self.ts + 1])
        self.assertEqual(self.store_runs()[0]["measured"], self.published)
        self.assertEqual(done["restored"], 1)
        saved = handler._unpack((self.root / "backup" / self.month_key).read_bytes())
        self.assertEqual(len(saved["runs"]), 2)  # the backup is of what was replaced, upload included

    def test_the_backup_holds_what_was_replaced_and_restores_it(self):
        import measured_diff
        self.stale(measured=[{**self.published[0], "draw": 99}, *self.published[1:]])
        before = self.files()
        self.redo(self.tool._Backup(self.store, self.root / "backup"))
        after = self.files()
        saved = self.files("backup")
        self.assertEqual(set(saved), {self.month_key, self.log_key})
        self.assertEqual(saved, {k: before[k] for k in saved})
        rows = list(measured_diff.changes(handler.DirStore(self.root / "backup"), self.store, saved))
        self.assertEqual([(r["path"], r["old"]) for r in rows],
                         [(f"measured[floor={self.published[0]['floor']}].draw", 99)])
        for key, data in saved.items():
            (self.root / "data" / key).write_bytes(data)
        self.assertEqual(self.files(), before)
        self.assertNotEqual(after, before)

    def test_the_diff_of_a_whole_store_reads_month_files_only(self):
        import measured_diff
        seeds = "users/mrbean/_seeds.json.gz"
        if self.store.get(seeds) is None:
            self.store.put(seeds, handler._pack({"v": 1}), {}, None)
        keys = measured_diff._keys(str(self.root / "data"), self.store)
        self.assertTrue({seeds, self.month_key} <= set(keys))
        self.assertEqual(list(measured_diff.changes(self.store, self.store, keys)), [])

    def test_a_second_pass_changes_nothing(self):
        self.assertEqual(self.redo()["restored"], 1)
        before = self.files()
        done = self.redo()
        self.assertEqual((done["added"], done["restored"], done["kept"]), (0, 0, 0))
        self.assertEqual(self.files(), before)
