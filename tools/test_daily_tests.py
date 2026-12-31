"""tools/daily_tests.py with a fake runner on throwaway git repos.

    python -m unittest tools.test_daily_tests
"""
import datetime as dt
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import daily_tests  # noqa: E402
import local_game_data  # noqa: E402


def sh(cwd, *args):
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false", *args], cwd=cwd,
                   check=True, capture_output=True)


class Daily(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name)
        env = mock.patch.dict(os.environ, {"SMS_STEERING_DIR": str(base / "none")})
        env.start()
        self.addCleanup(env.stop)
        self.main, self.wt = base / "repo", base / daily_tests.WORKTREE_NAME
        sh(base, "init", "-q", "--bare", "-b", "main", "origin.git")
        sh(base, "clone", "-q", "origin.git", "repo")
        (self.main / "a.txt").write_text("a")
        (self.main / ".gitignore").write_text("local_data/\ncard_data.json\ngame_builds/\n")
        sh(self.main, "add", "-A")
        sh(self.main, "commit", "-qm", "one")
        sh(self.main, "push", "-q", "origin", "HEAD:main")
        sh(self.main, "worktree", "add", "-q", "--detach", str(self.wt))
        for folder in local_game_data.RUN_LOG_DIRS:
            (self.main / folder / "1").mkdir(parents=True)
            (self.main / folder / "1" / "r.json").write_text("{}")
        self.calls, self.popups = [], []
        self.output, self.rc = "RESULT: green\n", 0

    def runner(self, cmd, cwd, log, timeout):
        self.calls.append(cmd)
        if cmd[1].endswith("run_tests.py"):
            if isinstance(self.output, Exception):
                raise self.output
            log.write(self.output)
            return self.rc
        return 0

    def go(self, root=None):
        return daily_tests.main([], root=root or self.wt, runner=self.runner,
                                popup=lambda title, text: self.popups.append(text))

    def last(self):
        return json.loads((daily_tests.results_dir(self.main) / "last.json").read_text(encoding="utf-8"))

    def warning(self, later=dt.timedelta()):
        return daily_tests.warning_line(daily_tests.results_dir(self.main), daily_tests.now() + later)

    def test_success_is_silent_and_not_a_release_run(self):
        self.assertEqual((self.go(), self.popups), (0, []))
        self.assertEqual((self.last()["status"], self.last()["verdict"]), ("finished", "passed"))
        cmd = self.calls[-1]
        self.assertEqual(cmd[2:7], ["--all", "--reason", "the nightly run", "--workers", "6"])
        self.assertFalse({"--base", "--release"} & set(cmd))
        self.assertEqual(self.warning(), "")
        self.assertIn("over 2 days old", self.warning(dt.timedelta(days=3)))

    def test_failing_tests_one_popup_not_repeated(self):
        self.output = "".join(f"NEW FAILURE t::n{i}: boom\n" for i in range(10)) + "RESULT: not green\n"
        self.rc = 1
        self.assertEqual(self.go(), 1)
        self.go()
        self.assertEqual(len(self.popups), 1)
        self.assertIn("t::n7 and 2 more", self.popups[0])
        self.assertIn(self.last()["commit"][:7], self.popups[0])
        self.assertIn("t::n4 and 5 more", self.warning())

    def test_each_other_failure_gives_one_popup(self):
        for output, rc, verdict in (("x\n", None, "timeout"), ("ERROR: did not run, still waiting\n", 2, "no verdict"),
                                    (RuntimeError("boom"), 0, "error"),
                                    ("NO DATA: 1 file\nRESULT: green\n", 0, "failed"),
                                    ("NO RUN LOGS: 4 test(s) skipped\nRESULT: green\n", 0, "failed")):
            self.output, self.rc, self.popups = output, rc, []
            self.assertEqual(self.go(), 1)
            self.assertEqual((len(self.popups), self.last()["verdict"]), (1, verdict))
            self.assertIn(verdict, self.warning())

    def test_giving_up_after_a_pause_did_not_finish(self):
        stop = "STOPPED: made way for a release and ran out of waiting time\n!! NOT RUN: tools/test_x.py\n"
        self.output, self.rc = stop + "RESULT: not green\n", 1
        self.assertEqual((self.go(), self.last()["verdict"], self.last()["failures"]), (1, "did not finish", []))
        self.output = "NEW FAILURE t::x: boom\n" + self.output
        self.go()
        self.assertEqual(self.last()["verdict"], "failed")

    def test_fetch_failure(self):
        sh(self.main, "remote", "set-url", "origin", str(self.main.parent / "gone"))
        self.go()
        self.assertIn("git fetch failed", self.popups[0])
        self.assertEqual(self.calls, [])

    def test_refuses_repo_folder_and_leaves_its_record(self):
        self.assertEqual(self.go(self.main), 1)
        self.assertIn("is the repo folder", self.popups[0])
        self.assertEqual(self.calls, [])
        self.assertFalse((daily_tests.results_dir(self.main) / "last.json").exists())

    def test_refuses_dirty_and_branch(self):
        (self.wt / "a.txt").write_text("changed")
        self.go()
        sh(self.wt, "checkout", "-q", "--", "a.txt")
        sh(self.wt, "checkout", "-q", "-b", "topic")
        self.go()
        self.assertIn("uncommitted", self.popups[0])
        self.assertIn("branch checked out", self.popups[1])
        self.assertEqual(self.calls, [])

    def test_data_refreshed_without_writing_the_repo_folder(self):
        (self.main / "card_data.json").write_text("new")
        (self.main / "game_builds").mkdir()
        (self.main / "game_builds" / "v1.json").write_text("{}")
        (self.wt / "card_data.json").write_text("old")
        raw = Path(local_game_data.RUN_LOG_DIRS[1]) / "1" / "r.json"
        self.go()
        self.assertTrue((self.wt / raw).is_file())
        self.assertEqual((self.wt / "card_data.json").read_text(), "new")
        self.assertTrue((self.wt / "game_builds" / "v1.json").is_file())
        self.assertEqual((self.main / "card_data.json").read_text(), "new")

    def test_run_logs_mirror_the_repo_folder(self):
        folder = Path(local_game_data.RUN_LOG_DIRS[0])
        gone = folder / "2" / "old.json"
        (self.main / gone).parent.mkdir()
        (self.main / gone).write_text("{}")
        self.go()
        self.assertTrue((self.wt / gone).is_file())
        (self.main / gone).unlink()
        self.go()
        self.assertFalse((self.wt / gone).exists())
        (self.main / folder / "1" / "r.json").unlink()
        ran = len(self.calls)
        self.assertEqual((self.go(), self.last()["verdict"]), (1, "error"))
        self.assertIn(folder.as_posix(), self.popups[-1])
        self.assertTrue((self.wt / folder / "1" / "r.json").is_file())
        self.assertFalse(any(c[1].endswith("run_tests.py") for c in self.calls[ran:]))

    def test_previous_result_stands_while_the_next_runs_and_only_one_runs(self):
        self.output, self.rc = "NEW FAILURE t::old: boom\nRESULT: not green\n", 1
        self.go()
        seen = {}

        def during(cmd, cwd, log, timeout):
            if cmd[1].endswith("run_tests.py"):
                before, popups = self.last(), len(self.popups)
                seen.update(warning=self.warning(), second=self.go(), same=self.last() == before,
                            quiet=len(self.popups) == popups, later=self.warning(dt.timedelta(hours=1)))
                log.write("TOTAL collected=5 passed=4 failed=0 skipped=1 errors=0  wall=1s\nRESULT: green\n")
            return 0

        self.assertEqual(daily_tests.main([], root=self.wt, runner=during, popup=self.popups.append), 0)
        self.assertIn("t::old", seen["warning"])
        self.assertIn("t::old", seen["later"])
        self.assertEqual((seen["second"], seen["same"], seen["quiet"]), (1, True, True))
        last = self.last()
        self.assertEqual((last["collected"], last["passed"], last["skipped"]), (5, 4, 1))
        self.assertTrue(Path(last["log"]).read_text().endswith("passed collected=5 passed=4 skipped=1\n"))
        self.assertEqual(self.warning(), "")

    def test_old_logs_pruned(self):
        folder = daily_tests.results_dir(self.main)
        folder.mkdir(parents=True)
        for i in range(20):
            (folder / f"20000101-{i:06}.log").write_text("x")
        self.go()
        logs = sorted(folder.glob("*.log"))
        self.assertEqual(len(logs), 14)
        self.assertEqual(logs[-1], Path(self.last()["log"]))

    def test_warning_running_missing_unreadable(self):
        folder = daily_tests.results_dir(self.main)
        self.assertIn("install_daily_tests.ps1", self.warning())
        daily_tests.write_json(folder / "last.json", {"status": "running", "started": daily_tests.now().isoformat()})
        self.assertEqual(self.warning(), "")
        self.assertIn("did not finish", self.warning(dt.timedelta(hours=3)))
        (folder / "last.json").write_text("{not json")
        self.assertIn("could not be read", self.warning())


if __name__ == "__main__":
    unittest.main()
