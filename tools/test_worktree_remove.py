"""Tests for tools/worktree_remove.py: python -m unittest tools.test_worktree_remove

All paths are temp dirs; junctions only ever point at the temp "main" checkout.
"""
import os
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

    def test_guard_catches_drop(self):
        def bad(path, cwd):
            (self.art / "0.png").unlink()
        with mock.patch.object(wr, "do_git_remove", bad):
            self.assertEqual(self.run_rm(self.wt), wr.EXIT_LOSS)


if __name__ == "__main__":
    unittest.main()
