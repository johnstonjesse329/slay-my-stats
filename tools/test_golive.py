"""tools/golive.py on real git repos, with deploy.py and the live site faked."""
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import golive

ENV = {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t",
       "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}


def sh(repo, *args):
    return subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True, text=True).stdout.strip()


class Fake(golive.Live):
    def __init__(self, repo, said):
        super().__init__(repo, said.append)
        self.calls, self.checks, self.deploy_rc = [], [], 0
        self.watched, self.watch_error = [], None

    def watch_status(self):   # never the real watcher
        if self.watch_error:
            raise self.watch_error
        return ["Upload watch: earlier."]

    def watch_start(self, sha):
        if self.watch_error:
            raise self.watch_error
        self.watched.append(sha)
        return "Upload watch started."

    def live_commit(self):
        return self.before

    page_rc, page_ranges = 0, ()

    def page_check(self, before, sha):
        self.page_ranges += (f"{before}..{sha}",)
        if isinstance(self.page_rc, BaseException):
            raise self.page_rc
        return self.page_rc

    def deploy_py(self, *args):
        if args == ("--live-check",):
            return self.checks.pop(0) if self.checks else 0
        self.calls.append(args)
        if not self.deploy_rc:
            self.before = args[3]   # live now serves it
        return self.deploy_rc


class GoLive(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        p = mock.patch.dict(os.environ, ENV)
        p.start()
        self.addCleanup(p.stop)
        root = Path(tmp.name)
        self.origin, self.work = root / "origin.git", root / "work"
        sh(root, "init", "-q", "--bare", "-b", "main", str(self.origin))
        sh(root, "clone", "-q", str(self.origin), str(self.work))
        self.commit("main", {"a.txt": "1"})
        self.said = []
        self.live = Fake(self.work, self.said)
        self.live.before = sh(self.work, "rev-parse", "origin/main")

    def commit(self, branch, files, frm=None):
        if frm:
            sh(self.work, "checkout", "-q", "-B", branch, frm)
        else:
            sh(self.work, "checkout", "-q", "-B", branch)
        for name, text in files.items():
            (self.work / name).write_text(text)
        sh(self.work, "add", "-A")
        sh(self.work, "commit", "-qm", "c")
        sh(self.work, "push", "-q", "origin", branch)

    def main_files(self):
        sh(self.work, "fetch", "-q", "origin")
        return sh(self.work, "ls-tree", "--name-only", "origin/main").split()

    def said_all(self):
        return "\n".join(self.said)

    def test_branches_are_merged_pushed_and_deployed_live(self):
        self.commit("x", {"x.txt": "x"}, "origin/main")
        self.commit("y", {"y.txt": "y"}, "origin/main")
        self.assertEqual(self.live.main(["x", "y"]), 0, self.said_all())
        self.assertEqual(self.main_files(), ["a.txt", "x.txt", "y.txt"])
        tip = sh(self.work, "rev-parse", "origin/main")
        self.assertEqual(self.live.calls, [("--stage", "prod", "--ref", tip, "--shipped",
                                            "--allow-unfinished-rebuild")])

    def test_the_page_check_runs_on_the_release_and_only_reports(self):
        before = self.live.before
        for i, (rc, words) in enumerate(((1, "BROWSER PAGE CHECK found problems"), (2, "could not run"),
                                         (subprocess.TimeoutExpired("page_check", 120), "did not finish"),
                                         (KeyboardInterrupt(), "did not finish (KeyboardInterrupt)"))):
            self.commit(f"p{i}", {f"p{i}.txt": "p"}, "origin/main")
            self.live.page_rc = rc
            self.assertEqual(self.live.main([f"p{i}"]), 0, self.said_all())
            self.assertIn(words, self.said_all())
        self.assertEqual(len(self.live.calls), 4)   # no put back
        self.assertTrue(self.live.page_ranges[0].startswith(before + ".."), self.live.page_ranges)

    def test_a_release_and_an_undo_start_the_upload_watch_on_what_is_live(self):
        self.commit("x", {"x.txt": "x"}, "origin/main")
        self.assertEqual(self.live.main(["x"]), 0, self.said_all())
        self.assertIn("golive: Upload watch: earlier.", self.said)
        self.assertEqual(self.live.watched, [self.live.before])
        self.assertEqual(self.live.main(["undo"]), 0, self.said_all())
        self.assertEqual(self.live.watched[-1], self.live.before)
        self.assertEqual(len(self.live.watched), 2)

    def test_an_automatic_put_back_starts_the_watch_on_what_went_back(self):
        self.commit("x", {"x.txt": "x"}, "origin/main")
        self.live.checks = [3, 0]
        self.assertEqual(self.live.main(["x"]), 1)
        self.assertEqual(self.live.watched, [sh(self.work, "rev-parse", "origin/main")])

    def test_a_put_back_that_failed_starts_no_watch(self):
        self.commit("x", {"x.txt": "x"}, "origin/main")
        self.live.checks = [3, 3]
        self.assertEqual(self.live.main(["x"]), 1)
        self.assertEqual(self.live.watched, [])

    def test_an_unfinished_deploy_that_serves_the_new_commit_is_watched(self):
        self.commit("x", {"x.txt": "x"}, "origin/main")

        def deploy_py(*args):
            if args == ("--live-check",):
                return 0
            self.live.before = args[3]
            return 1
        self.live.deploy_py = deploy_py
        self.assertEqual(self.live.main(["x"]), 1)
        self.assertEqual(self.live.watched, [sh(self.work, "rev-parse", "origin/main")])
        self.assertIn("golive: Upload watch started.", self.said)

    def test_the_watch_is_launched_with_the_release_python_and_asks_nothing_of_the_network(self):
        import upload_watch
        seen = []
        self.live.py = "the-venv-python"
        with mock.patch.object(upload_watch, "start", lambda *a, **k: seen.append((a, k)) or "line"), \
                mock.patch.object(self.live, "live_commit", side_effect=AssertionError("network")):
            self.assertEqual(golive.Live.watch_start(self.live, "a" * 40), "line")
        self.assertEqual(seen[0][1], {"python": "the-venv-python"})

    def test_a_raising_watch_changes_nothing(self):
        for i, error in enumerate((RuntimeError("boom"), KeyboardInterrupt())):
            self.live.watch_error = error
            self.commit(f"w{i}", {f"w{i}.txt": "w"}, "origin/main")
            self.assertEqual(self.live.main([f"w{i}"]), 0, self.said_all())
            self.assertEqual(self.live.main(["undo"]), 0, self.said_all())
            self.assertIn(f"did not start ({type(error).__name__})", self.said_all())
            self.assertIn(f"could not be read ({type(error).__name__})", self.said_all())

    def test_a_conflict_ships_nothing(self):
        self.commit("x", {"a.txt": "x"}, "origin/main")
        self.commit("y", {"a.txt": "y"}, "origin/main")
        before = self.live.before
        self.assertEqual(self.live.main(["x", "y"]), 1)
        sh(self.work, "fetch", "-q", "origin")
        self.assertEqual(sh(self.work, "rev-parse", "origin/main"), before)
        self.assertEqual(self.live.calls, [])

    def test_undo_puts_the_old_files_back_on_main_and_live(self):
        self.commit("x", {"x.txt": "x"}, "origin/main")
        self.live.main(["x"])
        self.assertEqual(self.live.main(["undo"]), 0, self.said_all())
        self.assertEqual(self.main_files(), ["a.txt"])
        tip = sh(self.work, "rev-parse", "origin/main")
        self.assertEqual(self.live.calls[-1], ("--stage", "prod", "--ref", tip, "--rollback"))

    def test_running_a_release_again_keeps_what_was_before_it(self):
        self.commit("x", {"x.txt": "x"}, "origin/main")
        before = self.live.before
        self.live.main(["x"])
        self.assertEqual(self.live.main(["x"]), 0, self.said_all())
        self.assertEqual(self.live.main(["undo"]), 0, self.said_all())
        self.assertIn(f"{before[:7]} is back", self.said_all())
        self.assertEqual(self.main_files(), ["a.txt"])

    def test_a_deploy_that_switched_nothing_puts_nothing_back(self):
        self.commit("x", {"x.txt": "x"}, "origin/main")
        self.live.deploy_rc, self.live.checks = 1, [3]
        self.assertEqual(self.live.main(["x"]), 1)
        self.assertEqual(len(self.live.calls), 1)
        self.assertIn("nothing to put back", self.said_all())

    def test_a_check_that_cannot_run_puts_nothing_back(self):
        self.commit("x", {"x.txt": "x"}, "origin/main")
        self.live.checks = [golive.UNCHECKED]
        self.assertEqual(self.live.main(["x"]), 0, self.said_all())
        self.assertEqual(len(self.live.calls), 1)
        self.assertIn("NOT CHECKED", self.said_all())

    def test_broken_uploads_go_back_by_themselves(self):
        self.commit("x", {"x.txt": "x"}, "origin/main")
        self.live.checks = [3, 0]
        self.assertEqual(self.live.main(["x"]), 1)
        self.assertEqual(self.main_files(), ["a.txt"])
        self.assertIn("--rollback", self.live.calls[-1])
        self.assertIn("is back and uploads answer", self.said_all())

    def test_a_put_back_that_leaves_uploads_broken_is_said(self):
        self.commit("x", {"x.txt": "x"}, "origin/main")
        self.live.checks = [3, 3]
        self.assertEqual(self.live.main(["x"]), 1)
        self.assertIn("BACK FAILED", self.said_all())

    def test_a_broken_page_only_reports(self):
        self.commit("x", {"x.txt": "x"}, "origin/main")
        self.live.checks = [golive.PAGE_BROKEN]
        self.assertEqual(self.live.main(["x"]), 0)
        self.assertEqual(len(self.live.calls), 1)
        self.assertIn("PAGE CHECK FAILED", self.said_all())
        self.assertEqual(self.main_files(), ["a.txt", "x.txt"])


if __name__ == "__main__":
    unittest.main()
