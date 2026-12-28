"""Tests for tools/shared_dir_store.py, on a temp folder.

    infra\\.venv\\Scripts\\python.exe -m unittest tools/test_shared_dir_store.py
"""
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parents[1]
PATHS = [str(REPO), str(REPO / "infra" / "lambda" / "ingest"), str(REPO / "tools")]
sys.path[:0] = PATHS

import handler  # noqa: E402
import rebuild_profiles  # noqa: E402
import shared_dir_store  # noqa: E402
from shared_dir_store import SharedDirStore  # noqa: E402

ENTRIES = 100

# argv: root, this writer's name, the go file
WRITER = f"""
import json, os, sys, time
sys.path[:0] = {PATHS!r}
import handler
from shared_dir_store import SharedDirStore
root, name, go = sys.argv[1:]
store = SharedDirStore(handler.DirStore(root), root)
print("ready", flush=True)
while not os.path.exists(go):
    time.sleep(0.005)
for i in range({ENTRIES}):
    while True:
        got = store.get("index.json")
        doc = json.loads(got[0]) if got else {{}}
        doc[f"{{name}}{{i}}"] = i
        try:
            store.put("index.json", json.dumps(doc).encode(), {{"by": name}}, got[2] if got else None)
            break
        except handler.StoreConflict:
            pass
"""

HOLDER = f"""
import sys, time
sys.path[:0] = {PATHS!r}
from shared_dir_store import SharedDirStore
class Stuck:
    def get(self, key):
        print("held", flush=True)
        time.sleep(60)
SharedDirStore(Stuck(), sys.argv[1]).get("x")
"""


class SharedDirStoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.root = self.tmp / "store"
        self.addCleanup(shared_dir_store.lock_path(self.root).unlink, True)
        self.store = SharedDirStore(handler.DirStore(self.root), self.root)

    def start(self, code, *args):
        proc = subprocess.Popen([sys.executable, "-c", code, *map(str, args)], stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, text=True)
        self.addCleanup(proc.communicate)
        self.addCleanup(proc.kill)  # runs first
        return proc

    def test_two_processes_lose_no_entry(self):
        go = self.tmp / "go"
        writers = [self.start(WRITER, self.root, name, go) for name in ("a", "b")]
        for proc in writers:
            self.assertEqual(proc.stdout.readline(), "ready\n")
        go.write_text("")
        for proc in writers:
            _, err = proc.communicate(timeout=90)
            self.assertEqual(proc.returncode, 0, err)
        got = self.store.get("index.json")
        self.assertEqual(len(handler.json.loads(got[0])), 2 * ENTRIES)
        self.assertEqual(sorted(p.name for p in self.root.rglob("*")), ["index.json", "index.json.meta.json"])

    def test_same_size_writes_get_different_etags(self):
        self.store.put("k", b"0000", {}, None)
        seen = [self.store.etag("k")]
        for i in range(1, 20):
            self.store.put("k", b"%04d" % i, {}, seen[-1])
            seen.append(self.store.etag("k"))
        self.assertEqual(len(set(seen)), len(seen))
        # a clock that has not moved past the last write: the next one is still later
        ahead = time.time_ns() + 10_000_000_000
        os.utime(self.root / "k", ns=(ahead, ahead))
        before = (self.root / "k").stat().st_mtime_ns
        self.store.put("k", b"9999", {}, self.store.etag("k"))
        self.assertEqual((self.root / "k").stat().st_mtime_ns, before + 1000)

    def test_a_refused_write_frees_the_lock_and_a_held_one_is_reported(self):
        with self.assertRaises(handler.StoreConflict):
            self.store.put("k", b"x", {}, "stale")
        with mock.patch.object(shared_dir_store, "TIMEOUT_S", 0.05):
            self.assertIsNone(self.store.get("k"))
            with self.store._locked(), self.assertRaisesRegex(TimeoutError, "stayed locked"):
                self.store.get("k")

    def test_a_killed_holder_frees_the_lock(self):
        holder = self.start(HOLDER, self.root)
        self.assertEqual(holder.stdout.readline(), "held\n")
        with mock.patch.object(shared_dir_store, "TIMEOUT_S", 0.05), self.assertRaises(TimeoutError):
            self.store.get("k")
        holder.kill()
        holder.wait(timeout=30)
        with mock.patch.object(shared_dir_store, "TIMEOUT_S", 5.0):
            self.assertIsNone(self.store.get("k"))

    def test_rebuild_profiles_wraps_a_local_store_in_both_places(self):
        self.addCleanup(setattr, rebuild_profiles, "_STORE", rebuild_profiles._STORE)
        rebuild_profiles._init_worker(None, str(self.root))
        self.assertIsInstance(rebuild_profiles._STORE, SharedDirStore)
        with mock.patch.object(sys, "argv", ["rebuild_profiles.py", "--index"]), \
                mock.patch.object(rebuild_profiles, "_DATA_DIR", self.root), \
                mock.patch.object(handler, "reindex_players", return_value=0) as reindex, \
                mock.patch("builtins.print"):
            rebuild_profiles.main()
        self.assertIsInstance(reindex.call_args.args[0], SharedDirStore)


if __name__ == "__main__":
    unittest.main()
