"""The post-checkout hook (githooks/post-checkout), run against temp git repos.

    python tools/test_post_checkout.py
"""
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

HOOKS = Path(__file__).resolve().parent.parent / "githooks"
ENV = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t",
       "GIT_COMMITTER_EMAIL": "t@t", "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_SYSTEM": os.devnull,
       "SHARED_HOOKS": "1"}  # as exported by the shared-hooks wrappers


class Hook(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        root = Path(self._tmp.name)
        self.bare = root / "origin.git"
        self.work = root / "work"
        self.other = root / "other"
        self.run_git(root, "init", "-q", "--bare", "-b", "main", str(self.bare))
        self.run_git(root, "clone", "-q", str(self.bare), str(self.work))
        self.run_git(root, "clone", "-q", str(self.bare), str(self.other))
        self.commit(self.work, "a.txt", "one\n", "base")
        self.g("push", "-q", "origin", "HEAD:main")
        # Only the hook under test: the repo's pre-commit and pre-push checks do not apply to temp repos.
        hooks = root / "hooks"
        hooks.mkdir()
        (hooks / "post-checkout").write_bytes((HOOKS / "post-checkout").read_bytes())
        self.g("config", "core.hooksPath", str(hooks))
        self.g("checkout", "-q", "-b", "side")

    def tearDown(self):
        self._tmp.cleanup()

    def run_git(self, cwd, *args, check=True):
        return subprocess.run(["git", *args], cwd=cwd, check=check, env=ENV, capture_output=True, text=True)

    def g(self, *args, check=True):
        return self.run_git(self.work, *args, check=check)

    def commit(self, repo, name, text, msg):
        (Path(repo) / name).write_text(text, encoding="utf-8")
        self.run_git(repo, "add", name)
        self.run_git(repo, "commit", "-q", "-m", msg)

    def advance_origin(self):
        self.run_git(self.other, "pull", "-q", "origin", "main")
        self.commit(self.other, "b.txt", "two\n", "next")
        self.run_git(self.other, "push", "-q", "origin", "HEAD:main")
        return self.run_git(self.other, "rev-parse", "HEAD").stdout.strip()

    def rev(self, ref):
        return self.g("rev-parse", ref).stdout.strip()

    def test_fast_forward(self):
        tip = self.advance_origin()
        r = self.g("checkout", "main")
        self.assertIn("main: fast-forwarded", r.stdout + r.stderr)
        self.assertEqual(self.rev("main"), tip)

    def test_up_to_date(self):
        r = self.g("checkout", "main")
        self.assertIn("main: up to date with origin", r.stdout + r.stderr)

    def test_offline(self):
        self.g("remote", "set-url", "origin", str(self.bare) + "-missing")
        r = self.g("checkout", "main", check=False)
        self.assertIn("MAIN NOT UPDATED:", r.stderr)
        self.assertEqual(self.g("symbolic-ref", "--short", "HEAD").stdout.strip(), "main")

    def test_diverged(self):
        self.g("branch", "-f", "main", "side")
        self.g("checkout", "-q", "main")
        self.commit(self.work, "c.txt", "local\n", "local only")
        self.g("checkout", "-q", "side")
        local = self.rev("main")
        self.advance_origin()
        r = self.g("checkout", "main", check=False)
        self.assertIn("MAIN NOT UPDATED:", r.stderr)
        self.assertIn("diverged", r.stderr)
        self.assertEqual(self.rev("main"), local)

    def test_other_branch_and_file_checkout(self):
        self.advance_origin()
        before = self.rev("main")
        r = self.g("checkout", "-q", "-b", "feature")
        self.assertEqual(r.stdout + r.stderr, "")
        r = self.g("checkout", "main", "--", "a.txt")
        self.assertNotIn("main:", r.stdout + r.stderr)
        self.assertEqual(self.rev("main"), before)


if __name__ == "__main__":
    unittest.main()
