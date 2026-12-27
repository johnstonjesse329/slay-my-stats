"""Waste that grows with stored history: each real entry point runs on a player with 10 stored
uploads and again with 100, against an in-memory store that counts what is read and listed.

It checks the shape of growth, not budgets. Work that needn't depend on history stays the same;
work that has to read history reads each thing no more often as there is more of it. Bytes are
bytes returned by get(), so memory, parse time and listing cost in S3 pages are not measured.

    python -m unittest discover -s infra/tests -p test_growth.py
"""
import collections
import contextlib
import io
import os
import re
import socket
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_ingest import MemStore, body_of, minimal_run  # noqa: E402  (also puts the product code on sys.path)
from test_benchmark import run_doc  # noqa: E402

import benchmark  # noqa: E402
import handler  # noqa: E402

SMALL, LARGE = 10, 100
RATIO = LARGE // SMALL
STEAM_ID = "76561198000000001"
NOW = 1_800_000_000.0
DAY = 86400


class CountingStore(MemStore):
    """MemStore that records each get (key, bytes returned) and each listing (prefix, keys returned)."""

    def __init__(self):
        super().__init__()
        self.reset()

    def reset(self):
        self.reads, self.listings = [], []  # appended to from worker threads

    def get(self, key):
        got = super().get(key)
        self.reads.append((key, len(got[0]) if got else 0))
        return got

    def list(self, prefix):
        keys = super().list(prefix)
        self.listings.append((prefix, len(keys)))
        return keys

    def list_modified(self, prefix):
        keys = super().list_modified(prefix)
        self.listings.append((prefix, len(keys)))
        return keys


class Cost:
    """What one call read and listed."""

    def __init__(self, store, result):
        self.result = result
        self.keys = collections.Counter(key for key, _ in store.reads)
        self.gets = len(store.reads)
        self.bytes = sum(size for _, size in store.reads)
        self.lists = len(store.listings)
        self.listed = sum(n for _, n in store.listings)

    def under(self, prefix):
        return collections.Counter({k: n for k, n in self.keys.items() if k.startswith(prefix)})

    def kinds(self, without=()):
        """Gets by kind of object, with the ids and dates taken out of the keys."""
        out = collections.Counter()
        for key, n in self.keys.items():
            if not key.startswith(tuple(without)):
                out[re.sub(r"\d{4}-\d{2}|\d{8}T\d{6}Z-[\w-]{16}|\d{17}", "*", key)] += n
        return dict(out)


POINT = run_doc(1)["map_point_history"][0][0]


def history(uploads, step):
    """A store holding `uploads` processed uploads of two runs each, `step` seconds apart, the last
    one `step` before NOW. The last upload is stored but not yet processed."""
    store = CountingStore()
    for i in range(uploads):
        at = NOW - (uploads - i) * step
        key = handler.raw_key(STEAM_ID, f"{i:016x}", at)
        runs = [minimal_run(int(at) - n * 100, build_id="v0.106.1", map_point_history=[[POINT] * 3])
                for n in (1, 2)]
        store.clock = at
        store.put(key, body_of(*runs), {}, None)
        if i < uploads - 1:
            process(store, key, at)
    return store, key, at


def process(store, key, at):
    result = handler.process_upload(key, store, now=at, lookup_name=lambda _: "Player")
    assert result["status"] == "done" and result["added"] == 2, result
    return result


def measure(store, call):
    store.reset()
    return Cost(store, call())


class Growth(unittest.TestCase):
    longMessage = False  # the messages below say what grew; the default dump of keys buries them

    def setUp(self):
        self.log = io.StringIO()
        offline = OSError("this test runs offline")
        for patcher in (
                mock.patch.object(socket.socket, "connect", side_effect=offline),
                mock.patch.object(handler, "steam_branches", return_value=None),
                mock.patch.object(benchmark.time, "time", return_value=NOW),
                # The fight maths needs game data a checkout may not have, and none of it reads the store.
                mock.patch.object(benchmark, "cuts_of", return_value={}),
                mock.patch.object(benchmark, "rating_mix", return_value={}),
                mock.patch.object(benchmark.fight_demand, "monster_data", return_value={}),
                # Every run OP, so the OP runs file does its name lookups.
                mock.patch.object(benchmark.showcase, "is_op", return_value=True),
                mock.patch.dict(os.environ, {"PICK_MODEL_FUNCTION": ""}),
                contextlib.redirect_stdout(self.log)):
            patcher.__enter__()
            self.addCleanup(patcher.__exit__, None, None, None)

    def same(self, what, small, large):
        self.assertEqual(large, small, f"{what} grew with history: {small} with {SMALL} stored uploads, "
                                       f"{large} with {LARGE}")

    def at_most_linear(self, what, small, large):
        self.assertLessEqual(large, small * RATIO,
                             f"{what} grew faster than history: {small} with {SMALL} stored uploads, {large} with "
                             f"{LARGE} ({large / max(small, 1):.1f}x for {RATIO}x the uploads)")

    def once_each(self, what, reads, expected, times=1):
        wrong = {k: n for k, n in reads.items() if n != times}
        self.assertFalse(wrong, f"{what}: {len(wrong)} object(s) not read exactly {times} time(s), "
                                f"e.g. {dict(list(wrong.items())[:3])}")
        self.assertEqual(len(reads), expected, f"{what}: {len(reads)} objects read, expected {expected}")

    def test_processing_a_new_upload_does_not_read_more_as_history_grows(self):
        costs = []
        for n in (SMALL, LARGE):
            store, key, at = history(n, 2 * DAY)
            cost = measure(store, lambda: process(store, key, at))
            self.assertEqual(cost.result["total"], 2 * n)
            self.assertEqual(dict(cost.under("raw/")), {key: 1},
                             f"processing one upload made {sum(cost.under('raw/').values())} raw reads with "
                             f"{n} stored, expected 1 (its own)")
            month_reads = sum(cost.under("users/player/2").values())
            self.assertEqual(month_reads, 1, f"processing one upload read month files {month_reads} times with "
                                             f"{n} stored, expected 1 (its own)")
            costs.append(cost)
        small, large = costs
        self.same("process: gets by kind", small.kinds(), large.kinds())
        self.same("process: list calls", small.lists, large.lists)
        self.same("process: keys listed", small.listed, large.listed)
        # The summary and seed index hold every run, so their size does grow.
        self.at_most_linear("process: bytes read", small.bytes, large.bytes)

    def test_rebuild_reads_each_upload_once_and_each_month_twice(self):
        costs = []
        for n in (SMALL, LARGE):
            store, key, at = history(n, 2 * DAY)
            process(store, key, at)
            months = sum(k.startswith("users/player/2") for k in store.objects)
            cost = measure(store, lambda: handler.rebuild_profile(store, STEAM_ID, now=NOW,
                                                                  lookup_name=lambda _: "Player"))
            self.assertEqual(cost.result["fromRaw"], 2 * n)
            self.once_each(f"rebuild with {n} uploads, raw uploads", cost.under("raw/"), n)
            # Today's behaviour: a rebuild reads every month file in its first pass and again in the
            # writing pass (the second guards against an upload landing in between).
            self.once_each(f"rebuild with {n} uploads, month files", cost.under("users/player/2"), months, times=2)
            self.assertEqual(cost.listed, n, f"rebuild listed {cost.listed} keys for {n} uploads")
            costs.append(cost)
        small, large = costs
        history_reads = ("raw/", "users/player/2")
        self.same("rebuild: other gets by kind", small.kinds(history_reads), large.kinds(history_reads))
        self.same("rebuild: list calls", small.lists, large.lists)
        self.at_most_linear("rebuild: bytes read", small.bytes, large.bytes)

    def test_digest_does_not_fetch_results_older_than_its_day(self):
        costs = []
        for n in (SMALL, LARGE):
            store, key, at = history(n, 2 * DAY)
            process(store, key, at)  # two days old, like the rest
            cost = measure(store, lambda: handler.build_digest(store, NOW))
            old = sum(cost.under("users/_uploads/").values())
            self.assertEqual(old, 0, f"digest fetched old results {old} times with {n} stored")
            costs.append(cost)
        small, large = costs
        self.same("digest of an old history: gets by kind", small.kinds(), large.kinds())
        self.same("digest of an old history: list calls", small.lists, large.lists)
        # The listing has every kept result (S3 expires them after 7 days).
        self.at_most_linear("digest of an old history: keys listed", small.listed, large.listed)
        self.at_most_linear("digest of an old history: bytes read", small.bytes, large.bytes)

    def test_digest_reads_each_of_the_days_results_once(self):
        costs = []
        for n in (SMALL, LARGE):
            store, key, at = history(n, 600)  # all inside the digest's day
            process(store, key, at)
            cost = measure(store, lambda: handler.build_digest(store, NOW))
            self.once_each(f"digest of {n} results", cost.under("users/_uploads/"), n)
            costs.append(cost)
        small, large = costs
        self.at_most_linear("digest: gets", small.gets, large.gets)
        self.same("digest: list calls", small.lists, large.lists)
        self.at_most_linear("digest: keys listed", small.listed, large.listed)
        self.at_most_linear("digest: bytes read", small.bytes, large.bytes)

    def refresh(self, store):
        cost = measure(store, lambda: benchmark.refresh({}, None))
        # The publishing steps log a failure and carry on, which would hide the reads they never made.
        failed = [line for line in self.log.getvalue().splitlines() if "_failed" in line]
        self.assertFalse(failed, f"a publishing step failed: {failed[:3]}")
        return cost

    def test_benchmark_refresh_reads_uploads_once_and_none_when_warm(self):
        colds, warms = [], []
        for n in (SMALL, LARGE):
            store, key, at = history(n, 2 * DAY)
            process(store, key, at)
            with mock.patch.object(benchmark, "_get_store", return_value=store):
                cold, warm = self.refresh(store), self.refresh(store)
            self.once_each(f"cold refresh with {n} uploads, raw uploads", cold.under("raw/"), n)
            self.assertFalse(warm.under("raw/"), f"warm refresh with {n} uploads re-read "
                                                 f"{sum(warm.under('raw/').values())} raw uploads")
            # Today's behaviour: every refresh, warm ones too, fetches the event log of each run in
            # the showcase window again. That grows with recent play, not with all stored history.
            window = NOW - benchmark.showcase.WINDOW_DAYS * DAY
            logs = warm.under("telemetry/")
            recent = sum(k.startswith("telemetry/") for k, _ in store.reads)
            self.assertEqual(recent, len(logs), f"warm refresh read an event log more than once with {n} uploads")
            old = [k for k in logs if int(k.rsplit("/", 1)[1].split(".")[0]) < window]
            self.assertFalse(old, f"warm refresh with {n} uploads read {len(old)} event logs older than the window")
            colds.append(cold)
            warms.append(warm)
        for name, (small, large) in (("cold refresh", colds), ("warm refresh", warms)):
            per_history = ("raw/", "telemetry/")
            self.same(f"{name}: other gets by kind", small.kinds(per_history), large.kinds(per_history))
            self.same(f"{name}: list calls", small.lists, large.lists)
            self.at_most_linear(f"{name}: keys listed", small.listed, large.listed)
            self.at_most_linear(f"{name}: bytes read", small.bytes, large.bytes)


if __name__ == "__main__":
    unittest.main()
