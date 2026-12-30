"""Waste that grows with stored history: each real entry point runs on a player with 10 stored
uploads and again with 100, against an in-memory store that counts what is read and listed.

Other players, in proportion, share the store. It checks the shape of growth, not budgets. Work that needn't depend on history stays the same;
work that has to read history reads each thing no more often as there is more of it. Bytes are
bytes returned by get() and given to put(), so memory, parse time and listing cost in S3 pages are not measured.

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
# Some counts below pin today's repeat reads. Reading less fails too, so the pin follows the code down.
LOWER = ". If the code now reads less, lower the pinned number in this test."


class CountingStore(MemStore):
    """MemStore that records every call: (key, bytes) of each get and put, the key of each etag and
    delete, and (prefix, keys returned) of each listing."""

    def __init__(self):
        super().__init__()
        self.reset()

    def reset(self):
        self.reads, self.writes, self.heads, self.removals, self.listings = [], [], [], [], []  # thread-appended

    def get(self, key):
        got = super().get(key)
        self.reads.append((key, len(got[0]) if got else 0))
        return got

    def put(self, key, data, metadata, if_match):
        self.writes.append((key, len(data)))
        super().put(key, data, metadata, if_match)

    def etag(self, key):
        self.heads.append(key)
        return super().etag(key)

    def delete(self, key, if_match=None):
        self.removals.append(key)
        super().delete(key, if_match)

    def list(self, prefix):
        keys = super().list(prefix)
        self.listings.append((prefix, len(keys)))
        return keys

    def list_modified(self, prefix):
        keys = super().list_modified(prefix)
        self.listings.append((prefix, len(keys)))
        return keys


def kind(key):
    """A key with the player, ids, months and times taken out."""
    key = re.sub(r"^users/(?:player|other\d+)(?=[./])", "users/@", key)
    return re.sub(r"\d{8}T\d{6}Z-[\w-]{16}|\d{17}|\d{4}-\d{2}|\b[0-9a-f]{16}\b|\b\d{10}\b", "*", key)


def by_kind(keys):
    return dict(collections.Counter(map(kind, keys)))


class Cost:
    """What one call read, wrote and listed."""

    def __init__(self, store, result):
        self.result = result
        self.keys = collections.Counter(key for key, _ in store.reads)
        self.gets = len(store.reads)
        self.bytes = sum(size for _, size in store.reads)
        self.put_keys = collections.Counter(key for key, _ in store.writes)
        self.put_bytes = sum(size for _, size in store.writes)
        self.puts = by_kind(key for key, _ in store.writes)
        self.etags = by_kind(store.heads)
        self.deletes = by_kind(store.removals)
        self.listings = sorted(store.listings)

    def under(self, prefix):
        return collections.Counter({k: n for k, n in self.keys.items() if k.startswith(prefix)})

    def kinds(self, without=()):
        """Gets by kind of object."""
        return by_kind(k for k in self.keys.elements() if not k.startswith(tuple(without)))


POINT = run_doc(1)["map_point_history"][0][0]


def players(n):
    """How many players share the store with the one under test when it has `n` uploads."""
    return n // 5


def all_uploads(n):
    return n + 2 * players(n)


def steam_id(player):
    return str(int(STEAM_ID) + player)


def name_of(sid):
    player = int(sid) - int(STEAM_ID)
    return f"Other{player}" if player else "Player"


def add_upload(store, player, number, at):
    """Store one upload of two runs, each with an event log for the showcase to fetch."""
    sid = steam_id(player)
    key = handler.raw_key(sid, f"{player:04x}{number:012x}", at)
    starts = [int(at) - n * 100 for n in (1, 2)]
    store.clock = at
    store.put(key, body_of(*(minimal_run(t, build_id="v0.106.1", map_point_history=[[POINT] * 3])
                             for t in starts)), {}, None)
    for t in starts:
        store.put(handler.telemetry_key(sid, t), handler._pack({"v": 3, "log": [], "pad": "x" * 200}), {}, None)
        store.runs.add((sid, t))
    return key


def history(n, step):
    """A store holding `n` uploads of the player under test, `step` seconds apart, the last one `step`
    before NOW and not yet processed, and two processed uploads of each of players(n) others."""
    store = CountingStore()
    store.runs = set()  # (steam id, start time) of every run stored
    for player in range(1, players(n) + 1):
        for i in range(2):
            at = NOW - (2 - i) * step - player
            process(store, add_upload(store, player, i, at), at)
    for i in range(n):
        at = NOW - (n - i) * step
        key = add_upload(store, 0, i, at)
        if i < n - 1:
            process(store, key, at)
    return store, key, at


def process(store, key, at):
    sid = key.split("/")[1]
    result = handler.process_upload(key, store, now=at, lookup_name=lambda _: name_of(sid))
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
        hint = LOWER if any(n < times for n in wrong.values()) else ""
        self.assertFalse(wrong, f"{what}: {len(wrong)} object(s) not read exactly {times} time(s), "
                                f"e.g. {dict(list(wrong.items())[:3])}{hint}")
        self.assertEqual(len(reads), expected, f"{what}: {len(reads)} objects read, expected {expected}")

    def only_own(self, what, cost):
        """No object of another player is read or written."""
        touched = list(cost.keys) + list(cost.put_keys)
        others = [k for k in touched if re.match(r"users/other|(?:raw|telemetry)/(?!%s)|ids/(?!%s)"
                                                 % (STEAM_ID, STEAM_ID), k)]
        self.assertEqual(len(others), 0, f"{what} touched {len(others)} object(s) of other players, "
                                         f"e.g. {others[:3]}")

    def expect(self, what, expected, got):
        dropped = isinstance(expected, dict) and any(got.get(k, 0) < n for k, n in expected.items() if n > 1)
        self.assertEqual(got, expected, f"{what}: expected {expected}, got {got}{LOWER if dropped else ''}")

    def test_processing_a_new_upload_does_not_read_more_as_history_grows(self):
        costs = []
        for n in (SMALL, LARGE):
            store, key, at = history(n, 2 * DAY)
            cost = measure(store, lambda: process(store, key, at))
            what = f"processing one upload with {n} stored"
            self.assertEqual(cost.result["total"], 2 * n)
            self.expect(f"{what}, raw reads", {key: 1}, dict(cost.under("raw/")))
            self.expect(f"{what}, gets by kind", {
                "raw/*/*.ndjson.gz": 1, "ids/*.json.gz": 1, "users/@.json.gz": 2, "users/@/*.json.gz": 1,
                "users/_index.json.gz": 1, "users/@/_seeds.json.gz": 1, "users/_stats.json.gz": 1,
                "users/_stats_acts.json.gz": 1}, cost.kinds())
            self.expect(f"{what}, listings", [], cost.listings)
            self.only_own(what, cost)
            costs.append(cost)
        small, large = costs
        self.same("process: puts by kind", small.puts, large.puts)
        self.same("process: etag calls", small.etags, large.etags)
        self.same("process: deletes", small.deletes, large.deletes)
        # The summary, seed index and player list hold every run or player, so their size does grow.
        self.at_most_linear("process: bytes read", small.bytes, large.bytes)
        self.at_most_linear("process: bytes written", small.put_bytes, large.put_bytes)

    def test_rebuild_reads_each_upload_once_and_each_month_twice(self):
        costs = []
        for n in (SMALL, LARGE):
            store, key, at = history(n, 2 * DAY)
            process(store, key, at)
            months = sum(k.startswith("users/player/2") for k in store.objects)
            cost = measure(store, lambda: handler.rebuild_profile(store, STEAM_ID, now=NOW,
                                                                  lookup_name=lambda _: "Player"))
            what = f"rebuild with {n} uploads"
            self.assertEqual(cost.result["fromRaw"], 2 * n)
            self.once_each(f"{what}, raw uploads", cost.under("raw/"), n)
            # Today's behaviour: a rebuild reads every month file in its first pass and again in the
            # writing pass (the second guards against an upload landing in between).
            self.once_each(f"{what}, month files", cost.under("users/player/2"), months, times=2)
            self.expect(f"{what}, other gets by kind",
                        {"ids/*.json.gz": 1, "users/@.json.gz": 1, "users/_index.json.gz": 1},
                        cost.kinds(("raw/", "users/player/2")))
            self.expect(f"{what}, listings", [(f"raw/{STEAM_ID}/", n)], cost.listings)
            self.only_own(what, cost)
            costs.append(cost)
        small, large = costs
        for name, a, b in (("puts", small.puts, large.puts), ("etag calls", small.etags, large.etags),
                           ("deletes", small.deletes, large.deletes)):
            self.at_most_linear(f"rebuild: {name}", sum(a.values()), sum(b.values()))
        self.at_most_linear("rebuild: bytes read", small.bytes, large.bytes)
        self.at_most_linear("rebuild: bytes written", small.put_bytes, large.put_bytes)

    def test_digest_does_not_fetch_results_older_than_its_day(self):
        costs = []
        for n in (SMALL, LARGE):
            store, key, at = history(n, 2 * DAY)
            process(store, key, at)  # two days old, like the rest
            cost = measure(store, lambda: handler.build_digest(store, NOW))
            # No result and no profile is fetched.
            self.expect(f"digest of an old history with {n} uploads, gets by kind",
                        {"users/_stats.json.gz": 1, "users/_index.json.gz": 1}, cost.kinds())
            # The listing has every kept result (S3 expires them after 7 days).
            self.expect(f"digest with {n} uploads, listings", [("users/_uploads/", all_uploads(n))], cost.listings)
            costs.append(cost)
        small, large = costs
        self.same("digest of an old history: etag calls", small.etags, large.etags)
        self.at_most_linear("digest of an old history: bytes read", small.bytes, large.bytes)

    def test_digest_reads_each_of_the_days_results_once(self):
        costs = []
        for n in (SMALL, LARGE):
            store, key, at = history(n, 600)  # all inside the digest's day
            process(store, key, at)
            cost = measure(store, lambda: handler.build_digest(store, NOW))
            total = all_uploads(n)
            self.once_each(f"digest of {total} results", cost.under("users/_uploads/"), total)
            # Two analytics lookups per result (this month and the one before; no note is stored here),
            # and no profile reads however many uploads one player made.
            self.expect(f"digest of {total} results, gets by kind",
                        {"users/_uploads/*.json.gz": total, "analytics/*/*.json.gz": 2 * total,
                         "users/_stats.json.gz": 1, "users/_index.json.gz": 1}, cost.kinds())
            self.expect(f"digest of {total} results, listings", [("users/_uploads/", total)], cost.listings)
            costs.append(cost)
        small, large = costs
        self.at_most_linear("digest: etag calls", sum(small.etags.values()), sum(large.etags.values()))
        self.at_most_linear("digest: bytes read", small.bytes, large.bytes)

    def refresh(self, store):
        start = len(self.log.getvalue())
        cost = measure(store, lambda: benchmark.refresh({}, None))
        # The publishing steps log a failure and carry on, which would hide the reads they never made.
        failed = [line for line in self.log.getvalue()[start:].splitlines() if "_failed" in line]
        self.assertFalse(failed, f"a publishing step failed: {failed[:3]}")
        return cost

    def check_refresh(self, what, store, cost, n, raw, fetched=None):
        """`raw` are the uploads this refresh should read, `fetched` the event logs (every log in the
        showcase window when None)."""
        self.expect(f"{what}, raw reads", dict.fromkeys(raw, 1), dict(cost.under("raw/")))
        # The upload cache is written again only when an upload was read into it.
        self.expect(f"{what}, upload cache writes", 1 if raw else 0, cost.put_keys[benchmark.UPLOAD_CACHE_KEY])
        # An event log is fetched only when its saved reading does not match; `logs` are those.
        window = NOW - benchmark.showcase.WINDOW_DAYS * DAY
        recent = {handler.telemetry_key(sid, t) for sid, t in store.runs if t >= window}
        logs = cost.under("telemetry/")
        fetched = recent if fetched is None else fetched
        self.assertEqual(set(logs), fetched, f"{what}: {len(logs)} event logs read, expected {len(fetched)}")
        self.once_each(f"{what}, event logs", logs, len(fetched))
        # A run with a saved reading is asked for its log's version tag once, without the body.
        tagged = collections.Counter(k for k in store.heads if k.startswith("telemetry/"))
        self.assertEqual(tagged, collections.Counter(recent - fetched), f"{what}: version tags asked")
        # Each player's id and profile are read twice: for the published runs (whose names the OP runs
        # and Hall of Fame files reuse) and, today, again for the showcase.
        everyone = 2 * (players(n) + 1)
        self.expect(f"{what}, other gets by kind", {
            "ids/*.json.gz": everyone, "users/@.json.gz": everyone,
            **{kind(k): 1 for k in (benchmark.BENCHMARK_KEY, benchmark.UPLOAD_CACHE_KEY, benchmark.SHOWCASE_KEY,
                                    benchmark.OP_RUNS_KEY, benchmark.HALL_KEY, benchmark.STATS_KEY, benchmark.ACTS_KEY,
                                    benchmark.PICK_SCREENS_KEY, benchmark.PEAKS_KEY, benchmark.mod_pack.PACK_KEY,
                                    benchmark.mod_pack.META_KEY)}}, cost.kinds(("raw/", "telemetry/")))
        self.expect(f"{what}, listings", [("raw/", len(store.list("raw/")))], cost.listings)

    def test_benchmark_refresh_reads_uploads_once_and_none_when_warm(self):
        self.check_refreshes()

    def test_benchmark_refresh_adds_no_reads_for_winners_with_no_op_run(self):
        # With no OP run anywhere, the Hall of Fame is the only file that names these winners.
        with mock.patch.object(benchmark.showcase, "is_op", return_value=False):
            self.check_refreshes()

    def check_refreshes(self):
        colds, warms, news = [], [], []
        for n in (SMALL, LARGE):
            store, key, at = history(n, 2 * DAY)
            process(store, key, at)
            raws = [k for k in store.objects if k.startswith("raw/")]
            with mock.patch.object(benchmark, "_get_store", return_value=store):
                cold = self.refresh(store)
                self.check_refresh(f"cold refresh with {n} uploads", store, cold, n, raws)
                warm = self.refresh(store)
                self.check_refresh(f"warm refresh with {n} uploads", store, warm, n, [], set())
                before = set(store.runs)
                new = add_upload(store, 0, n, NOW - 300)
                process(store, new, NOW - 300)
                after = self.refresh(store)
                self.check_refresh(f"refresh after one new upload with {n} before it", store, after, n, [new],
                                   {handler.telemetry_key(sid, t) for sid, t in set(store.runs) - before})
            colds.append(cold)
            warms.append(warm)
            news.append(after)
        for name, (small, large) in (("warm refresh", warms), ("refresh after one new upload", news)):
            self.same(f"{name}: puts by kind", small.puts, large.puts)
            # the showcase window's version tags grow with recent play (check_refresh counts them)
            self.same(f"{name}: etag calls", *({k: v for k, v in c.etags.items() if not k.startswith("telemetry/")}
                                               for c in (small, large)))
            self.same(f"{name}: deletes", small.deletes, large.deletes)
        small, large = colds
        for name, a, b in (("puts", small.puts, large.puts), ("etag calls", small.etags, large.etags),
                           ("deletes", small.deletes, large.deletes)):
            self.at_most_linear(f"cold refresh: {name}", sum(a.values()), sum(b.values()))
        for name, (small, large) in (("cold refresh", colds), ("warm refresh", warms),
                                     ("refresh after one new upload", news)):
            self.at_most_linear(f"{name}: bytes read", small.bytes, large.bytes)
            self.at_most_linear(f"{name}: bytes written", small.put_bytes, large.put_bytes)


if __name__ == "__main__":
    unittest.main()
