import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import test_benchmark  # noqa: F401 -- sets up the import path

HERE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE))
from slay_my_stats import slay_my_stats_stack as stack  # noqa: E402


def fake_pip(cmd, check=True):
    target = Path(cmd[cmd.index("--target") + 1])
    (target / "sklearn").mkdir(parents=True)
    (target / "sklearn" / "__init__.py").write_text("x = 1\n")
    (target / "sklearn" / "tests").mkdir()
    (target / "sklearn" / "tests" / "t.py").write_text("drop\n")


class PickLayerCacheTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.cache = self.root / "cache"
        self.out = self.root / "out"
        self.out.mkdir()
        p = mock.patch.dict(os.environ, {"SMS_PICK_LAYER_CACHE": str(self.cache)})
        p.start()
        self.addCleanup(p.stop)
        self.addCleanup(self._tmp.cleanup)

    def build(self, out=None):
        out = out or self.out
        with mock.patch.object(stack.subprocess, "run", side_effect=fake_pip) as run:
            stack.build_pick_layer(str(out))
        return run

    def test_miss_builds_shrinks_and_publishes(self):
        run = self.build()
        self.assertEqual(run.call_count, 1)
        self.assertTrue((self.out / "python" / "sklearn" / "__init__.py").exists())
        self.assertFalse((self.out / "python" / "sklearn" / "tests").exists())
        entry = self.cache / stack.pick_layer_key()
        self.assertTrue((entry / "MANIFEST.json").exists())
        self.assertEqual([p.name for p in self.cache.iterdir()], [entry.name])  # no temp dir left

    def test_hit_copies_without_pip(self):
        self.build()
        out2 = self.root / "out2"
        out2.mkdir()
        run = self.build(out2)
        run.assert_not_called()
        self.assertTrue((out2 / "python" / "sklearn" / "__init__.py").exists())

    def test_corrupt_entry_is_rebuilt(self):
        self.build()
        entry = self.cache / stack.pick_layer_key()
        (entry / "python" / "sklearn" / "__init__.py").write_text("tampered\n")
        out2 = self.root / "out2"
        out2.mkdir()
        run = self.build(out2)
        self.assertEqual(run.call_count, 1)
        self.assertEqual((out2 / "python" / "sklearn" / "__init__.py").read_text(), "x = 1\n")
        self.assertTrue(stack._cache_entry_ok(entry, stack.pick_layer_key()))

    def test_no_env_means_no_cache(self):
        with mock.patch.dict(os.environ):
            os.environ.pop("SMS_PICK_LAYER_CACHE")
            with mock.patch.object(stack.subprocess, "run", side_effect=fake_pip) as run:
                stack.build_pick_layer(str(self.out))
        self.assertEqual(run.call_count, 1)
        self.assertFalse(self.cache.exists())

    def test_key_changes_with_inputs(self):
        base = stack.pick_layer_key()
        with mock.patch.object(stack, "PICK_LAYER_REQUIREMENTS", ["numpy==1.0.0"]):
            self.assertNotEqual(base, stack.pick_layer_key())
        with mock.patch.object(stack, "PICK_LAYER_BUILD_VERSION", "99"):
            self.assertNotEqual(base, stack.pick_layer_key())
        with mock.patch.object(stack, "_PICK_PIP_ARGS", ["--other"]):
            self.assertNotEqual(base, stack.pick_layer_key())

    def test_race_uses_the_winner(self):
        winner = self.root / "winner"
        winner.mkdir()
        self.build(winner)  # fills the cache with the winner's entry
        entry = self.cache / stack.pick_layer_key()
        real_rename = os.rename

        def pip_then_appear(cmd, check=True):
            fake_pip(cmd)

        # Make our own build look like a miss, then have the destination exist at publish time.
        calls = {"n": 0}

        def fake_ok(entry_, key):
            calls["n"] += 1
            return calls["n"] > 1  # first check (pre-build) fails, later ones pass

        out2 = self.root / "out2"
        out2.mkdir()
        with mock.patch.object(stack, "_cache_entry_ok", side_effect=fake_ok), \
                mock.patch.object(stack.shutil, "rmtree", wraps=stack.shutil.rmtree) as rm:
            # pre-build check fails -> entry deleted, then we rebuild; recreate the winner during our build
            def pip(cmd, check=True):
                fake_pip(cmd)
                entry.mkdir()
                (entry / "python").mkdir()
                (entry / "python" / "winner.txt").write_text("w")
            with mock.patch.object(stack.subprocess, "run", side_effect=pip):
                stack.build_pick_layer(str(out2))
        self.assertTrue((out2 / "python" / "winner.txt").exists())
        self.assertFalse((out2 / "python" / "sklearn").exists())
        self.assertEqual([p.name for p in self.cache.iterdir()], [entry.name])  # our temp dir is gone

    def test_nested_manifest_file_is_part_of_the_digest(self):
        self.build()
        entry = self.cache / stack.pick_layer_key()
        nested = entry / "python" / "MANIFEST.json"
        nested.write_text("one")
        self.assertFalse(stack._cache_entry_ok(entry, stack.pick_layer_key()))  # added after the digest
        out2 = self.root / "out2"
        out2.mkdir()
        run = self.build(out2)
        self.assertEqual(run.call_count, 1)
        self.assertFalse((out2 / "python" / "MANIFEST.json").exists())

    def test_malformed_manifest_is_rebuilt(self):
        self.build()
        entry = self.cache / stack.pick_layer_key()
        for bad in ("[]", "null", '{"key": 1}', "{", '{"key": "%s"}' % stack.pick_layer_key()):
            (entry / "MANIFEST.json").write_text(bad)
            self.assertFalse(stack._cache_entry_ok(entry, stack.pick_layer_key()), bad)
        (entry / "MANIFEST.json").write_text("[]")
        out2 = self.root / "out2"
        out2.mkdir()
        run = self.build(out2)
        self.assertEqual(run.call_count, 1)
        self.assertTrue(stack._cache_entry_ok(entry, stack.pick_layer_key()))

    def test_lock_serializes_and_is_released(self):
        lock = self.cache / f"{stack.pick_layer_key()}.lock"
        self.cache.mkdir()
        with stack._key_lock(lock):
            self.assertTrue(lock.exists())
            with self.assertRaises(TimeoutError):
                with stack._key_lock(lock, timeout=0.6):
                    pass
        self.assertFalse(lock.exists())
        self.build()
        self.assertFalse(lock.exists())

    def test_stale_lock_is_taken_over(self):
        lock = self.cache / f"{stack.pick_layer_key()}.lock"
        self.cache.mkdir()
        lock.write_text("")
        old = lock.stat().st_mtime - 4000
        os.utime(lock, (old, old))
        run = self.build()
        self.assertEqual(run.call_count, 1)


if __name__ == "__main__":
    unittest.main()
