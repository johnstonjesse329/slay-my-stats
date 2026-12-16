"""The pushed-history guard (tools/check_pushed_history.py), run against temp git repos.

    python tools/test_check_pushed_history.py
"""
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parent / "check_pushed_history.py"
ZERO = "0" * 40
# Built from pieces so this file passes its own check.
WORD = "own" + "er"
QUOTE = f"// kept for later ({WORD}, 2026-12-06: \"a remark\")"
ENV = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t",
       "GIT_COMMITTER_EMAIL": "t@t", "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_SYSTEM": os.devnull}


class Guard(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        root = Path(self._tmp.name)
        self.bare = root / "origin.git"
        self.work = root / "work"
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(self.bare)], check=True, env=ENV)
        subprocess.run(["git", "clone", "-q", str(self.bare), str(self.work)], check=True, env=ENV,
                       capture_output=True)
        self.g("checkout", "-q", "-b", "main")
        self.commit("base.txt", "hello\n", "base")
        self.g("push", "-q", "origin", "main")
        self.base = self.rev("HEAD")

    def tearDown(self):
        self._tmp.cleanup()

    def g(self, *args):
        return subprocess.run(["git", *args], cwd=self.work, check=True, env=ENV, capture_output=True,
                              text=True).stdout

    def rev(self, ref):
        return self.g("rev-parse", ref).strip()

    def commit(self, name, text, msg):
        p = self.work / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
        self.g("add", "-f", name)
        self.g("commit", "-q", "-m", msg)
        return self.rev("HEAD")

    def run_guard(self, local_ref="refs/heads/main", local=None, remote=None):
        local = local or self.rev("HEAD")
        line = f"{local_ref} {local} refs/heads/main {remote or self.base}\n"
        got = subprocess.run([sys.executable, str(SCRIPT), "origin", str(self.bare)], cwd=self.work, input=line,
                             text=True, capture_output=True, env=ENV)
        return got.returncode, got.stderr

    def test_clean_push_passes(self):
        self.commit("a.txt", "fine\n", "add a")
        code, err = self.run_guard()
        self.assertEqual(code, 0, err)

    def test_quote_line_fails_with_file_and_line(self):
        bad = self.commit("a.txt", f"ok\n{QUOTE}\n", "add a")
        code, err = self.run_guard()
        self.assertEqual(code, 1)
        self.assertIn(bad[:9], err)
        self.assertIn("a.txt:2:", err)

    def test_steering_file_fails(self):
        for name in ("CLAUDE.md", "docs/AGENTS.md"):
            self.commit(name, "notes\n", "add notes")
            code, err = self.run_guard()
            self.assertEqual(code, 1)
            self.assertIn(name, err)
            self.g("reset", "-q", "--hard", "HEAD~1")

    def test_message_quote_fails(self):
        self.commit("a.txt", "fine\n", f"tidy\n\n{QUOTE}")
        code, err = self.run_guard()
        self.assertEqual(code, 1)
        self.assertIn("commit message", err)

    def test_merge_with_superseded_second_parent_fails(self):
        self.g("checkout", "-q", "-b", "stale")
        stale = self.commit("s.txt", "stale work\n", "stale work")
        self.g("checkout", "-q", "main")
        self.commit("a.txt", "fine\n", "add a")
        self.g("merge", "-q", "--no-ff", "-s", "ours", "-m", "merge stale", "stale")
        common = Path(self.g("rev-parse", "--path-format=absolute", "--git-common-dir").strip())
        (common / "superseded-commits.txt").write_text(stale + "\n", encoding="utf-8")
        code, err = self.run_guard()
        self.assertEqual(code, 1)
        self.assertIn("superseded", err)
        self.assertIn(stale[:9], err)

    def _write_old_history(self, *oids):
        common = Path(self.g("rev-parse", "--path-format=absolute", "--git-common-dir").strip())
        (common / "old-history-shas.txt").write_text("\n".join(oids) + "\n", encoding="utf-8")

    def test_new_branch_on_old_history_fails(self):
        old = self.commit("o.txt", "old work\n", "old work")
        self._write_old_history(old)
        self.g("checkout", "-q", "-b", "feature")
        self.commit("f.txt", "new work\n", "new work")
        code, err = self.run_guard(local_ref="refs/heads/feature", remote=ZERO)
        self.assertEqual(code, 1)
        self.assertIn(old[:9], err)
        self.assertIn("old-history-shas", err)

    def test_merge_with_old_history_second_parent_fails(self):
        self.g("checkout", "-q", "-b", "stale")
        stale = self.commit("s.txt", "stale work\n", "stale work")
        self.g("checkout", "-q", "main")
        self.commit("a.txt", "fine\n", "add a")
        self.g("merge", "-q", "--no-ff", "-s", "ours", "-m", "merge stale", "stale")
        self._write_old_history(stale)
        code, err = self.run_guard()
        self.assertEqual(code, 1)
        self.assertIn(stale[:9], err)

    def test_kept_steering_file_in_tip_tree_fails(self):
        self.commit(".claude/settings.local.json", "{}\n", "old steering")
        self.commit("a.txt", "fine\n", "later work")
        # The adding commit is already upstream: only the tip tree still carries the file.
        self.g("push", "-q", "origin", "HEAD~1:refs/heads/other")
        code, err = self.run_guard(remote=self.rev("HEAD~1"))
        self.assertEqual(code, 1)
        self.assertIn(".claude/settings.local.json", err)

    def test_repo_tooling_settings_json_passes(self):
        self.commit(".claude/settings.json", "{}\n", "tooling config")
        code, err = self.run_guard()
        self.assertEqual(code, 0, err)

    def test_other_claude_paths_refused(self):
        for name in (".claude/agents/x.md", ".claude/sub/settings.json", "pkg/.claude/settings.json"):
            self.commit(name, "x\n", "add")
            code, err = self.run_guard()
            self.assertEqual(code, 1, name)
            self.assertIn(name, err)
            self.g("reset", "-q", "--hard", "HEAD~1")

    def test_absent_superseded_file_skips_that_part(self):
        self.g("checkout", "-q", "-b", "stale")
        self.commit("s.txt", "stale work\n", "stale work")
        self.g("checkout", "-q", "main")
        self.g("merge", "-q", "--no-ff", "-m", "merge stale", "stale")
        code, err = self.run_guard()
        self.assertEqual(code, 0, err)

    def test_branch_delete_passes(self):
        code, err = self.run_guard(local=ZERO)
        self.assertEqual(code, 0, err)

    def test_tag_message_quote_fails(self):
        self.g("tag", "-a", "v1", "-m", QUOTE)
        code, err = self.run_guard(local_ref="refs/tags/v1", local=self.rev("v1"), remote=ZERO)
        self.assertEqual(code, 1)
        self.assertIn("tag message", err)


if __name__ == "__main__":
    unittest.main()
