"""Tests for tools/worktree_remove.py: python -m unittest tools.test_worktree_remove

All paths are temp dirs; junctions only ever point at the temp "main" checkout.
"""
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).parent))
import worktree_remove as wr  # noqa: E402


def sh(*a, cwd):
    subprocess.run(a, cwd=cwd, check=True, capture_output=True)


def junction(link, target):
    subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)],
                   check=True, capture_output=True)


@unittest.skipUnless(sys.platform == "win32", "needs mklink /J")
class WorktreeRemoveTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        tmp = Path(self._tmp.name).resolve()
        origin, self.main, self.wt = tmp / "origin.git", tmp / "main", tmp / "wt"
        sh("git", "init", "--bare", str(origin), cwd=tmp)
        sh("git", "init", "-b", "gamma", str(self.main), cwd=tmp)
        for k, v in (("user.email", "t@t"), ("user.name", "t")):
            sh("git", "config", k, v, cwd=self.main)
        (self.main / "a.txt").write_text("a")
        sh("git", "add", ".", cwd=self.main)
        sh("git", "commit", "-m", "init", cwd=self.main)
        sh("git", "remote", "add", "origin", str(origin), cwd=self.main)
        sh("git", "push", "origin", "gamma", cwd=self.main)
        sh("git", "fetch", "origin", cwd=self.main)
        self.art = self.main / "card_final"
        self.art.mkdir()
        for i in range(5):
            (self.art / f"{i}.png").write_text("x")
        sh("git", "worktree", "add", "-b", "topic", str(self.wt), "origin/gamma", cwd=self.main)
        old = os.getcwd()
        os.chdir(self.main)
        self.addCleanup(os.chdir, old)

    def run_rm(self, path, *flags):
        return wr.main([str(path), *flags])

    def test_nested_junction_target_survives(self):
        deep = self.wt / "local_data" / "deep"
        deep.mkdir(parents=True)
        junction(deep / "card_final", self.art)
        self.assertEqual(self.run_rm(self.wt), 0)
        self.assertFalse(self.wt.exists())
        self.assertEqual(len(list(self.art.iterdir())), 5)

    def test_dirty_refused(self):
        (self.wt / "new.txt").write_text("x")
        self.assertEqual(self.run_rm(self.wt), wr.EXIT_REFUSED)
        self.assertTrue(self.wt.exists())

    def test_unmerged_refused(self):
        (self.wt / "n.txt").write_text("x")
        sh("git", "add", ".", cwd=self.wt)
        sh("git", "commit", "-m", "wip", cwd=self.wt)
        self.assertEqual(self.run_rm(self.wt), wr.EXIT_REFUSED)
        self.assertTrue(self.wt.exists())

    def test_main_refused(self):
        self.assertEqual(self.run_rm(self.main), wr.EXIT_REFUSED)

    def test_script_inside_target_refused(self):
        own = str(self.wt / "tools" / "worktree_remove.py")
        with mock.patch.object(wr, "__file__", own):
            self.assertEqual(self.run_rm(self.wt), wr.EXIT_REFUSED)
        self.assertTrue(self.wt.exists())

    def test_cwd_inside_target_refused(self):
        (self.wt / "sub").mkdir()
        os.chdir(self.wt / "sub")
        self.assertEqual(self.run_rm(self.wt), wr.EXIT_REFUSED)
        os.chdir(self.main)
        self.assertTrue(self.wt.exists())

    def test_sibling_with_shared_prefix_not_inside(self):
        self.assertFalse(wr.inside(str(self.wt) + "-other", self.wt))
        self.assertTrue(wr.inside(self.wt / "tools" / "x.py", self.wt))

    def test_guard_catches_drop(self):
        def bad(path, cwd):
            (self.art / "0.png").unlink()
        with mock.patch.object(wr, "remove_tree_step", bad):
            self.assertEqual(self.run_rm(self.wt), wr.EXIT_LOSS)


    def _patched(self, fn):
        return mock.patch.object(wr, "remove_tree_step", fn)

    def test_swap_to_junction_mid_walk(self):
        (self.wt / "sub").mkdir()
        (self.wt / "sub" / "f.txt").write_text("x")
        orig = wr._hook

        def swap(path):
            if path.endswith("sub"):
                shutil.rmtree(path)
                junction(path, self.art)
        with mock.patch.object(wr, "_hook", swap):
            rc = self.run_rm(self.wt, "--force-dirty")
        self.assertEqual(rc, 0)
        self.assertEqual(len(list(self.art.iterdir())), 5)
        self.assertFalse(self.wt.exists())

    def test_ancestor_swapped_after_listing(self):
        (self.wt / "sub").mkdir()
        (self.wt / "sub" / "0.png").write_text("x")
        (self.wt / "sub" / "1.png").write_text("x")

        def swap(path):
            if path.replace("\\", "/").endswith("sub/0.png") and (self.wt / "sub").is_dir()                     and not wr.is_link(str(self.wt / "sub")):
                shutil.rmtree(self.wt / "sub")
                junction(self.wt / "sub", self.art)
        with mock.patch.object(wr, "_hook", swap):
            rc = self.run_rm(self.wt, "--force-dirty")
        self.assertEqual(rc, wr.EXIT_REFUSED)
        self.assertEqual(len(list(self.art.iterdir())), 5)

    def test_local_data_deep_loss_detected(self):
        f = self.main / "local_data" / "users" / "valuable.txt"
        f.parent.mkdir(parents=True)
        f.write_text("v")

        def bad(path, cwd):
            f.unlink()
        with self._patched(bad):
            self.assertEqual(self.run_rm(self.wt), wr.EXIT_LOSS)

    def test_loss_reported_even_when_removal_raises(self):
        def bad(path, cwd):
            (self.art / "1.png").unlink()
            raise RuntimeError("boom")
        with self._patched(bad):
            self.assertEqual(self.run_rm(self.wt), wr.EXIT_LOSS)

    def test_truncated_file_detected(self):
        def bad(path, cwd):
            (self.art / "2.png").write_text("")
        with self._patched(bad):
            self.assertEqual(self.run_rm(self.wt), wr.EXIT_LOSS)

    def test_tracked_file_replaced_by_junction_is_dirty(self):
        os.remove(self.wt / "a.txt")
        junction(self.wt / "a.txt", self.art)
        self.assertEqual(self.run_rm(self.wt), wr.EXIT_REFUSED)
        self.assertTrue(self.wt.exists())
        self.assertEqual(len(list(self.art.iterdir())), 5)

    def test_inspection_error_refuses(self):
        (self.wt / "bad.txt").write_text("x")
        real = os.lstat

        def lstat(path, *a, **k):
            if str(path).endswith("bad.txt"):
                raise PermissionError("denied")
            return real(path, *a, **k)
        with mock.patch.object(wr.os, "lstat", lstat):
            rc = self.run_rm(self.wt, "--force-dirty")
        self.assertEqual(rc, wr.EXIT_REFUSED)
        self.assertTrue(self.wt.exists())


if __name__ == "__main__":
    unittest.main()
