"""tools/export_check.py with a fake deploy and a fake runner: no network, no browser, no real export.

    python -m unittest tools.test_export_check
"""
import datetime
import json
import os
import subprocess
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

TOOLS = Path(__file__).resolve().parent
sys.path.insert(0, str(TOOLS))
import deploy  # noqa: E402
import export_check as ec  # noqa: E402
import release  # noqa: E402

SHA = "a" * 40
BASE = "b" * 40


def sh(cwd, *args):
    return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", "-c",
                           "core.autocrlf=false", *args], cwd=cwd, check=True, capture_output=True,
                          text=True, encoding="utf-8").stdout.strip()


def commit(repo, name, text="x"):
    f = Path(repo) / name
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(text, encoding="utf-8")
    sh(repo, "add", "-A")
    sh(repo, "commit", "-m", name)
    return sh(repo, "rev-parse", "HEAD")


def cutoffs(folder, age_days=0):
    stamp = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(days=age_days)
    (Path(folder) / "fight_demand.json").write_text(
        json.dumps({"fetched": {"s3_last_modified": stamp.isoformat()}}), encoding="utf-8")
DEAD, LIVE = 111, 222


class Parent(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.local = Path(tmp.name)
        (self.local / "local_data" / "ready-builds").mkdir(parents=True)
        venv = self.local / "venv"
        venv.mkdir()
        (venv / ("python.exe" if os.name == "nt" else "python")).write_text("")
        self.said, self.exports, self.cmds = [], [], []
        self.changed = ["run.py"]

        def export_commit(sha):
            out = self.local / self.fake.EXPORT_DIR
            out.mkdir(parents=True, exist_ok=True)
            self.exports.append(out)
            self.content = "changed after the export"

        self.content = "as exported"

        def remove_export(out):   # the real one, reading the fake's EXPORT_DIR
            with mock.patch.object(deploy, "EXPORT_DIR", self.fake.EXPORT_DIR):
                deploy.remove_export(out)

        self.fake = types.SimpleNamespace(
            EXPORT_DIR=deploy.EXPORT_DIR, main_checkout=lambda: self.local, _venv_bin=lambda: venv,
            export_commit=export_commit, remove_export=remove_export,
            ui_inputs_key=lambda sha: ({"borrowed": self.content}, ""),
            ui_checks=types.SimpleNamespace(kill_tree=lambda p: None))
        for name, value in (("_git", lambda cwd, *a: BASE if a[0] == "merge-base" else SHA), ("changed_files", lambda *a: self.changed)):
            p = mock.patch.object(ec, name, value)
            p.start()
            self.addCleanup(p.stop)
        env = mock.patch.dict(os.environ, {"DEPLOY_SKIP_OVERFLOW": "1"})
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop(ec.SKIP_VAR, None)

    def run_with(self, code):
        def runner(cmd, env, timeout, say, kill):
            self.cmds.append((cmd, env))
            self.assertTrue(self.exports[-1].is_dir())
            return code
        return ec.run(self.local, SHA, "origin/gamma", self.said.append, deploy=self.fake, runner=runner,
                      alive=lambda pid: pid != DEAD)

    def test_verdicts_and_export_removed(self):
        for code, want in ((0, ec.PASS), (1, ec.FAIL), (2, ec.CANNOT), (None, ec.CANNOT), (5, ec.CANNOT)):
            self.assertEqual(self.run_with(code)[0], want, code)
            self.assertFalse(self.exports[-1].exists())
        self.assertEqual(self.exports[0], self.local / "local_data" / "ready-builds" / f"{SHA[:7]}-{os.getpid()}")
        self.assertEqual(self.cmds[0][0][-3:-1], [BASE, SHA])   # the merge base as a sha, not the name given
        self.assertEqual(self.cmds[0][0][-1], str(self.exports[0]) + "-tree")
        self.assertNotIn("DEPLOY_SKIP_OVERFLOW", self.cmds[0][1])
        self.assertEqual(self.fake.EXPORT_DIR, deploy.EXPORT_DIR)

    def test_the_inputs_are_keyed_before_the_export(self):
        self.run_with(0)
        self.assertEqual(json.loads(self.cmds[0][1][ec.INPUTS_VAR]), [{"borrowed": "as exported"}, ""])

    def test_the_refusal_names_the_tree_tests(self):
        def runner(cmd, env, timeout, say, kill):
            say("[tree] export-check: tree step 9s: FAILED (tools/a.py::T::test_x)")
            return 1
        code, why = ec.run(self.local, SHA, "origin/gamma", self.said.append, deploy=self.fake, runner=runner,
                           alive=lambda pid: True)
        self.assertEqual(code, ec.FAIL)
        self.assertIn("tools/a.py::T::test_x", why)

    def test_export_failure_could_not_run(self):
        def boom(sha):
            raise deploy.DeployError("the export lacks ignored inputs")
        self.fake.export_commit = boom
        code, why = self.run_with(0)
        self.assertEqual(code, ec.CANNOT)
        self.assertIn("lacks ignored inputs", why)

    def test_no_venv_could_not_run(self):
        self.fake._venv_bin = lambda: self.local / "nowhere"
        self.assertEqual(self.run_with(0)[0], ec.CANNOT)
        self.assertEqual(self.exports, [])

    def test_no_change_needs_no_export(self):
        self.changed = []
        self.assertEqual(self.run_with(1)[0], ec.PASS)
        self.assertEqual(self.exports, [])

    def test_skip_variable_is_loud(self):
        with mock.patch.dict(os.environ, {ec.SKIP_VAR: "1"}):
            self.assertEqual(self.run_with(1)[0], ec.PASS)
        self.assertIn("SKIPPED", self.said[0])
        self.assertEqual(self.exports, [])

    def test_sweep_removes_only_dead_runs_and_never_through_a_link(self):
        art = self.local / "card_final"
        art.mkdir()
        (art / "a.png").write_text("art")
        parent = self.local / "local_data" / "ready-builds"
        dead, live, other = parent / f"{SHA[:7]}-{DEAD}", parent / f"{SHA[:7]}-{LIVE}", parent / "notes"
        for d in (dead, live, other):
            d.mkdir()
        deploy._link_dir(art, dead / "card_final")
        self.run_with(0)
        self.assertEqual((dead.exists(), live.exists(), other.exists()), (False, True, True))
        self.assertEqual((art / "a.png").read_text(), "art")


class Git(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.repo = Path(tmp.name)
        sh(self.repo, "init", "-q")

    def test_changed_files_keeps_odd_names(self):
        base = commit(self.repo, "a.txt")
        sha = commit(self.repo, "js/\u00e9 b.js")
        self.assertEqual(ec.changed_files(self.repo, base, sha), ["js/\u00e9 b.js"])

    def test_gate_is_decided_by_the_commit_not_the_folder(self):
        without = commit(self.repo, "a.txt")
        with_it = commit(self.repo, "tools/deploy.py")
        (self.repo / "tools" / "deploy.py").unlink()
        with mock.patch.object(ec, "run", return_value=(ec.FAIL, "x")) as run:
            release.export_ready(self.repo, without, "origin/gamma")
            run.assert_not_called()
            with self.assertRaisesRegex(release.Refused, "checks fail"):
                release.export_ready(self.repo, with_it, "origin/gamma")

    def test_child_imports_nothing_from_the_folder_it_was_started_in(self):
        mine, export = self.repo / "wt" / "tools", self.repo / "export" / "tools"
        mine.mkdir(parents=True)
        export.mkdir(parents=True)
        (mine / "export_check.py").write_bytes((TOOLS / "export_check.py").read_bytes())
        (mine / "only_here.py").write_text("")
        (export / "deploy.py").write_text("import only_here\n")
        p = subprocess.run([sys.executable, str(mine / "export_check.py"), "--child", str(export.parent),
                            str(self.repo), SHA, SHA, str(self.repo / "tree")], capture_output=True, text=True,
                           env={**os.environ, "PYTHONPATH": ""})
        self.assertEqual(p.returncode, ec.CANNOT, p.stdout + p.stderr)
        self.assertIn("No module named 'only_here'", p.stdout)

    def test_export_check_with_a_failed_fetch_could_not_run(self):
        failed = subprocess.CompletedProcess([], 128, "", "no network")
        with mock.patch.object(release, "toplevel", lambda: self.repo), \
                mock.patch.object(release, "settings", lambda repo: release.SITE), \
                mock.patch.object(release, "git", lambda *a, **k: failed), \
                mock.patch.object(ec, "run") as run, mock.patch("builtins.print"):
            self.assertEqual(release.main(["export-check"]), ec.CANNOT)
        run.assert_not_called()


class RunChild(unittest.TestCase):
    def test_drops_passing_test_lines_and_times_out(self):
        said = []
        code = ec.run_child([sys.executable, "-c", "print('[tests] test_a (m.C) ... ok'); "
                             "print('[tests] test_b (m.C) ... FAIL'); raise SystemExit(1)"],
                            dict(os.environ), 60, said.append, lambda p: p.kill())
        self.assertEqual((code, said), (1, ["[tests] test_b (m.C) ... FAIL"]))
        code = ec.run_child([sys.executable, "-c", "import time; time.sleep(60)"], dict(os.environ), 0.2,
                            said.append, lambda p: p.kill())
        self.assertIsNone(code)


class Child(unittest.TestCase):
    """check(): the export's check_tests and check_ui, with deploy.run_lanes for real."""

    def deploy_with(self, tests=None, ui=True, jobs=("job",), ui_note=""):
        calls = self.calls = []

        def check_tests(commit, st=None):
            calls.append(("tests", commit))
            if tests:
                raise tests

        def check_ui(stage, commit, st):
            calls.append(("ui", stage, fake.popup_files_changed(commit)))
            if isinstance(ui, BaseException):
                raise ui
            if ui_note:
                st.skip(ui_note)
            return ui

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.main = Path(tmp.name)
        cutoffs(self.main)
        fake = types.SimpleNamespace(
            LOCAL=self.main, SRC=Path("x"), TEST_FILES=("run.py",), DeployError=deploy.DeployError,
            run_lanes=deploy.run_lanes, run=lambda *a, **k: calls.append(("build",)), check_tests=check_tests,
            check_ui=check_ui, popup_files_changed=None,
            ui_checks=types.SimpleNamespace(select=lambda c: c, plan_jobs=lambda s: list(jobs)))
        return fake

    def check(self, fake, test_files=("run.py",)):
        said = []
        with mock.patch.object(ec, "changed_files", lambda cwd, base, sha, paths=():
                               list(test_files) if paths else ["run.py", "js/a.js"]):
            return ec.check(fake, "origin/gamma", SHA, said.append), "\n".join(said)

    def test_pass_runs_both_without_a_stamp(self):
        code, out = self.check(self.deploy_with())
        self.assertEqual(code, ec.PASS)
        self.assertIn(("tests", None), self.calls)   # no commit: check_tests writes no tests-ok stamp
        self.assertIn(("ui", "gamma", ["run.py", "js/a.js"]), self.calls)
        self.assertRegex(out, r"tests step \d+s: pass")

    def test_failures(self):
        self.assertEqual(self.check(self.deploy_with(tests=deploy.DeployError("skipped test")))[0], ec.FAIL)
        self.assertEqual(self.check(self.deploy_with(ui=deploy.DeployError("overflow")))[0], ec.FAIL)

    def test_no_verdict(self):
        code, out = self.check(self.deploy_with(ui=False, ui_note="no local profiles"))
        self.assertEqual(code, ec.CANNOT)
        self.assertIn("no local profiles", out)
        self.assertEqual(self.check(self.deploy_with(ui=OSError("no browser")))[0], ec.CANNOT)

    def test_the_parents_key_reaches_check_ui(self):
        fake, got = self.deploy_with(), []
        fake.ui_inputs_key = None
        fake.check_ui = lambda stage, commit, st, inputs=None: got.append(inputs) or True
        with mock.patch.dict(os.environ, {ec.INPUTS_VAR: json.dumps([{"tree": "t"}, ""])}):
            self.assertEqual(self.check(fake)[0], ec.PASS)
        self.assertEqual(got, [({"tree": "t"}, "")])

    def test_old_cutoffs_could_not_run(self):
        fake = self.deploy_with()
        cutoffs(self.main, age_days=4)
        with mock.patch.dict(os.environ, {"SMS_ALLOW_STALE_CUTOFFS": ""}):
            code, out = self.check(fake)
        self.assertEqual(code, ec.CANNOT)
        self.assertIn("python tools/refresh_fight_demand.py", out)
        self.assertNotIn(("build",), self.calls)

    def test_four_workers_alone_two_beside_browser_checks(self):
        for jobs, want in ((("job",), 2), ((), 4)):
            fake, seen = self.deploy_with(jobs=jobs), []
            with mock.patch.object(ec, "changed_files", lambda cwd, base, sha, paths=(): []), \
                    mock.patch.object(ec, "tree_tests", lambda *a: seen.append(a[-1]) or (ec.PASS, "")):
                ec.check(fake, BASE, SHA, lambda line: None, tree=Path("t"))
            self.assertEqual(seen, [want])

    def test_tree_tests_are_a_third_lane_and_their_failure_fails(self):
        for verdict, want in (((ec.PASS, ""), ec.PASS), ((ec.FAIL, "t::x"), ec.FAIL)):
            said, seen, fake = [], [], self.deploy_with(jobs=())
            with mock.patch.object(ec, "changed_files", lambda *a: []), \
                    mock.patch.object(ec, "tree_tests", lambda *a: seen.append(a[-2:]) or verdict):
                self.assertEqual(ec.check(fake, BASE, SHA, said.append, tree=Path("t")), want)
            self.assertRegex("\n".join(said), r"tree step \d+s: " + ("pass" if want == ec.PASS else r"FAILED \(t::x\)"))

    def test_nothing_selected(self):
        self.assertEqual(self.check(self.deploy_with(jobs=()), test_files=())[0], ec.PASS)
        self.assertEqual(self.calls, [])


RUNNER = """import os, sys
print("tools/a.py  3  2  0  1  0  0.5  OK")
print("tools/b.py  1  1  0  0  0  0.1  OK")
if any(a.endswith("test_new.py") for a in sys.argv):
    print("tools/test_new.py  1  0  1  0  0  0.1  FAIL")
    print("NEW FAILURE tools/test_new.py::test_broken: boom")
    sys.exit(1)
assert os.environ["RUN_TESTS_LOCK_HELD"] == "1"   # no turn waited for or held
print("TOTAL wall=0.0s workers " + sys.argv[sys.argv.index("--workers") + 1])
if open("bad.txt").read() == "bad":
    print("NEW FAILURE tools/a.py::T::test_x: boom")
    sys.exit(1)
"""


class Tree(unittest.TestCase):
    """tree_tests() with a real clone and a stand-in runner and selector."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.repo = Path(tmp.name) / "repo"
        self.repo.mkdir()
        sh(self.repo, "init", "-q")
        commit(self.repo, "tools/select_tests.py", "ALWAYS = ('tools/a.py', 'tools/b.py')")
        commit(self.repo, "tools/run_tests.py", RUNNER)
        commit(self.repo, "tools/a.py")
        commit(self.repo, "tools/b.py")
        hooks = self.repo / ".git" / "hooks"
        (hooks / "post-checkout").write_text("#!/bin/sh\ntouch hook-ran\n", encoding="utf-8", newline="\n")
        os.chmod(hooks / "post-checkout", 0o755)
        sh(self.repo, "config", "core.hooksPath", str(hooks))
        self.good = commit(self.repo, "bad.txt", "good")
        self.bad = commit(self.repo, "bad.txt", "bad")
        self.wt = self.repo / "local_data" / "ready-builds" / f"{SHA[:7]}-{DEAD}-tree"
        self.wt.parent.mkdir(parents=True)
        self.said = []

    def remove(self):
        ec.remove(deploy, self.wt, self.said.append)
        self.assertFalse(self.wt.exists(), self.said)

    def test_the_commit_is_tested_not_the_folder(self):
        (self.repo / "bad.txt").write_text("bad", encoding="utf-8")   # the caller's own file does not count
        self.assertEqual(ec.tree_tests(self.repo, self.good, self.wt, self.said.append), (ec.PASS, ""))
        self.assertIn("3 passed; NOT checked: tools/a.py: 1 skipped.", "\n".join(self.said))
        self.assertFalse((self.wt / "hook-ran").exists())
        self.assertFalse((self.wt / ".git" / "hooks").exists())
        self.assertEqual(sh(self.repo, "worktree", "list").count("\n"), 0)   # nothing registered
        self.remove()
        (self.repo / "bad.txt").write_text("good", encoding="utf-8")
        self.assertEqual(ec.tree_tests(self.repo, self.bad, self.wt, self.said.append),
                         (ec.FAIL, "tools/a.py::T::test_x"))
        self.remove()

    def test_the_clone_sees_our_origin_main_not_the_local_branch(self):
        sh(self.repo, "update-ref", "refs/remotes/origin/main", self.good)
        ec.tree_tests(self.repo, self.good, self.wt, self.said.append)
        self.assertEqual(sh(self.wt, "rev-parse", "origin/main").strip(), self.good)
        self.remove()

    def test_a_changed_tool_adds_the_guard_the_selector_picks(self):
        """Planted mistake: the guard has no result row here, so leaving it out would pass and adding it cannot."""
        commit(self.repo, "bad.txt", "good")
        commit(self.repo, "tools/guard.py")
        sha = commit(self.repo, "tools/select_tests.py", "ALWAYS = ('tools/a.py', 'tools/b.py')\n"
                     "GUARDS = ('tools/guard.py',)\ndef select(root, changed, tests):\n"
                     "    return {t: 'x' for t in tests}, ''")
        self.assertEqual(ec.tree_tests(self.repo, sha, self.wt, self.said.append, changed=("docs/a.md",))[0], ec.PASS)
        self.remove()
        self.assertEqual(ec.tree_tests(self.repo, sha, self.wt, self.said.append, changed=("tools/new.py",)),
                         (ec.CANNOT, "no result row for tools/guard.py"))
        self.remove()

    def test_the_tests_of_what_changed_run_too(self):
        """Planted mistake: the changed module's test fails, and only running it can show that."""
        commit(self.repo, "tools/areas.py", "def guard_needed(t, changed):\n    return True\n"
               "def pick(root, changed, have):\n    return ({'tools/test_new.py': 'x'} if 'tools/new.py' in changed else {}, '')")
        commit(self.repo, "tools/test_new.py")
        sha = commit(self.repo, "bad.txt", "good")
        with mock.patch.dict(sys.modules, {"release_run": mock.Mock()}):
            self.assertEqual(ec.tree_tests(self.repo, sha, self.wt, self.said.append, changed=("tools/new.py",)),
                             (ec.FAIL, "tools/test_new.py::test_broken"))
        self.remove()

    def test_workers_phases_and_no_second_run(self):
        self.assertEqual(ec.tree_tests(self.repo, self.good, self.wt, self.said.append, 4), (ec.PASS, ""))
        out = "\n".join(self.said)
        self.assertIn("workers 4", out)
        self.assertRegex(out, r"tree phases \(4 workers\): clone \d+s, data copy \d+s, "
                              r"runner start and collection \d+s, tests 0s\.")

    def test_a_listed_test_the_commit_lacks_or_without_a_row_is_no_verdict(self):
        lacking = commit(self.repo, "tools/select_tests.py", "ALWAYS = ('tools/a.py', 'tools/gone.py')")
        code, why = ec.tree_tests(self.repo, lacking, self.wt, self.said.append)
        self.assertEqual(code, ec.CANNOT)
        self.assertIn("not in " + lacking[:7] + ": tools/gone.py", why)
        row = "tools/a.py 1 1 0 0 0 0.1 OK"
        self.assertEqual(ec.tree_verdict(0, row, self.said.append, ("tools/a.py", "tools/b.py")),
                         (ec.CANNOT, "no result row for tools/b.py"))
        self.assertEqual(ec.tree_verdict(0, row, self.said.append, ("tools/a.py",)), (ec.PASS, ""))

    def test_removal_never_follows_a_link_and_the_sweep_takes_dead_clones(self):
        keep = self.repo / "keep"
        keep.mkdir()
        (keep / "a.txt").write_text("x")
        deploy._link_dir(keep, self.wt)   # the folder itself is a link
        ec.remove(deploy, self.wt, self.said.append)
        self.assertTrue((keep / "a.txt").is_file(), self.said)
        os.rmdir(self.wt) if os.name == "nt" else self.wt.unlink()
        (self.wt / "sub").mkdir(parents=True)
        deploy._link_dir(keep, self.wt / "sub" / "deep")   # a link further down
        ec.sweep(deploy, self.repo, lambda pid: pid != DEAD, self.said.append)
        self.assertFalse(self.wt.exists(), self.said)
        self.assertTrue((keep / "a.txt").is_file())

    def test_no_verdict(self):
        self.assertEqual(ec.tree_verdict(2, "ERROR: local game data is incomplete", self.said.append)[0], ec.CANNOT)
        code, why = ec.tree_verdict(1, "tools/a.py 1 1 0 0 0 0.1 OK\n!! RESIDUE: tmp", self.said.append)
        self.assertEqual((code, why), (ec.CANNOT, "RESIDUE: tmp"))
        code, why = ec.tree_verdict(1, "tools/a.py 1 1 0 0 0 0.1 OK\ntools/b.py 0 0 0 0 0 240.0 TIMEOUT\n"
                                       "tools/c.py 0 0 0 0 0 0.0 NOT RUN", self.said.append)
        self.assertEqual(code, ec.CANNOT)
        for part in ("the PC was busy or a test hung", "did not finish: tools/b.py, tools/c.py", "Run ready again"):
            self.assertIn(part, why)
        for row, want in (("tools/b.py 0 0 0 0 0 0.0 NO DATA", "tools/b.py (NO DATA)"),
                          ("tools/b.py 2 0 0 2 0 0.1 OK", "tools/b.py (nothing passed)")):
            code, why = ec.tree_verdict(0, "tools/a.py 1 1 0 0 0 0.1 OK\n" + row, self.said.append)
            self.assertEqual((code, why), (ec.CANNOT, "nothing was checked by " + want))
        self.assertEqual(ec.tree_verdict(0, "", self.said.append)[0], ec.CANNOT)   # nothing passed is no pass


class Ready(unittest.TestCase):
    def test_refuses_fail_and_could_not_run(self):
        with mock.patch.object(ec, "run") as run, mock.patch.object(release, "gout", lambda *a: "tools/deploy.py"):
            run.return_value = (ec.PASS, "")
            release.export_ready(".", SHA, "origin/gamma")
            run.return_value = (ec.FAIL, "x")
            with self.assertRaisesRegex(release.Refused, "checks fail"):
                release.export_ready(".", SHA, "origin/gamma")
            run.return_value = (ec.CANNOT, "no venv")
            with self.assertRaisesRegex(release.Refused, "could not run.*no venv.*for the owner only"):
                release.export_ready(".", SHA, "origin/gamma")


if __name__ == "__main__":
    unittest.main()
