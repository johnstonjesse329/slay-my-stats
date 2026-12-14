"""Tests for the steering hard links in tools/worktree_setup.py: python -m unittest tools.test_worktree_setup

All paths are temp dirs; SMS_STEERING_DIR points at a fake steering folder.
"""
import contextlib
import io
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).parent))
import worktree_setup as ws  # noqa: E402


class SteeringLinkTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        tmp = Path(self._tmp.name).resolve()
        self.steer, self.wt = tmp / "steering", tmp / "wt"
        (self.steer / "agents").mkdir(parents=True)
        self.wt.mkdir()
        (self.steer / "CLAUDE.md").write_text("claude")
        (self.steer / "AGENTS.md").write_text("agents")
        (self.steer / "agents" / "one.md").write_text("one")
        env = mock.patch.dict(os.environ, {"SMS_STEERING_DIR": str(self.steer)})
        env.start()
        self.addCleanup(env.stop)

    def link(self, root=None):
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            done = ws.link_steering(root or self.wt)
        return done, err.getvalue()

    def test_links_are_the_same_file(self):
        done, err = self.link()
        self.assertEqual(len(done), 3)
        self.assertEqual(err, "")
        for rel, src in (("CLAUDE.md", "CLAUDE.md"), ("AGENTS.md", "AGENTS.md"),
                         (".claude/agents/one.md", "agents/one.md")):
            self.assertTrue(os.path.samefile(self.wt / rel, self.steer / src), rel)

    def test_edit_through_link_reaches_source(self):
        self.link()
        with open(self.wt / "CLAUDE.md", "w") as f:
            f.write("edited")
        self.assertEqual((self.steer / "CLAUDE.md").read_text(), "edited")

    def test_removing_link_keeps_source(self):
        self.link()
        os.unlink(self.wt / "CLAUDE.md")
        self.assertEqual((self.steer / "CLAUDE.md").read_text(), "claude")

    def test_differing_file_left_alone_with_warning(self):
        (self.wt / "CLAUDE.md").write_text("mine")
        done, err = self.link()
        self.assertEqual((self.wt / "CLAUDE.md").read_text(), "mine")
        self.assertFalse(os.path.samefile(self.wt / "CLAUDE.md", self.steer / "CLAUDE.md"))
        self.assertIn("left alone", err)
        self.assertEqual(len(done), 2)

    def test_rerun_is_quiet(self):
        self.link()
        done, err = self.link()
        self.assertEqual((done, err), ([], ""))

    def test_missing_steering_folder_warns_with_path(self):
        gone = self.steer.parent / "nope"
        with mock.patch.dict(os.environ, {"SMS_STEERING_DIR": str(gone)}):
            done, err = self.link()
        self.assertEqual(done, [])
        self.assertIn(str(gone), err)

    def test_steering_only_cli(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = ws.main(["--steering-only", str(self.wt)])
        self.assertEqual(rc, 0)
        self.assertEqual(out.getvalue().count("hard-linked"), 3)
        self.assertTrue(os.path.samefile(self.wt / "AGENTS.md", self.steer / "AGENTS.md"))


if __name__ == "__main__":
    unittest.main()
