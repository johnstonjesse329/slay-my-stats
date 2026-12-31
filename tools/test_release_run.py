"""tools/release_run.py (`release.py run`) on test_release's throwaway repos with a fake program runner.

    python -m unittest tools.test_release_run

Nothing real is started: ship.py, the upload check, the prod check and cdk are played by Fake.
"""
import ast
import contextlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import prod_check  # noqa: E402
import progress  # noqa: E402
import release  # noqa: E402
import release_run  # noqa: E402
import check_domains
import local_game_data  # noqa: E402
import worktree_setup  # noqa: E402
from test_release import Env, sh  # noqa: E402

SECRET = "hunter2-fake-secret"
CDK = f"""Stack SlayMyStatsStack
Parameters
[+] Parameter Key Key123: {{"Default":"{SECRET}"}}
IAM Statement Changes
| + | {SECRET} |
Resources
[-] AWS::S3::Bucket Old OldAB12 destroy
[~] AWS::Lambda::Function Ingest IngestCD34
 └─ [~] Environment
     └─ [+] {SECRET}
[+] Output Url Url9: {{"Value":"{SECRET}"}}
Number of stacks with differences: 1
"""


ROOT = Path(__file__).resolve().parents[1]
REAL_GIT = release.common_dir(ROOT).resolve()
_PATCHES, _BEFORE = [], {}


def real_passes():
    found = {}
    for p in ("*-ok", "*-ui-base", "*-validated"):
        for f in REAL_GIT.glob("slay-my-stats-" + p):
            try:
                found[f.name] = f.read_bytes()
            except FileNotFoundError:
                pass   # another session's deploy removed it just now
    return found


def setUpModule():
    """No test may reach the real git folder: its pass files gate real deploys."""
    scratch = tempfile.TemporaryDirectory()   # also under plain unittest, which loads no conftest
    env = mock.patch.dict(os.environ, {progress.DIR_VAR: scratch.name})
    env.start()
    _PATCHES.extend([mock.Mock(stop=scratch.cleanup), env])
    _BEFORE.update(real_passes())
    common = release.common_dir

    def guarded(repo):
        d = common(repo)
        if d.resolve() == REAL_GIT:
            raise AssertionError("a test reached the real git folder")
        return d

    _PATCHES.append(mock.patch.object(release, "common_dir", guarded))
    _PATCHES[-1].start()


def tearDownModule():
    while _PATCHES:
        _PATCHES.pop().stop()
    for name, data in real_passes().items():
        if data == _BEFORE.get(name):
            continue
        for sha in re.findall(rb"\b[0-9a-f]{40}\b", data):   # another session only writes real commits
            if subprocess.run(["git", "cat-file", "-e", sha.decode() + "^{commit}"], cwd=ROOT,
                              capture_output=True).returncode:
                raise AssertionError(f"a test wrote a made-up commit to the real {name}")


class Crash(BaseException):
    pass


class Fake:
    """Plays the programs. `calls` is what ran; `fail[label]` is an exit code; `crash` is a point to die after."""

    def __init__(self, t):
        self.t, self.calls, self.fail, self.crash = t, [], {}, set()
        self.upload_rcs, self.problems, self.broke_by_deploy, self.cdk_out = [], [], [], CDK
        self.prod_check_timeouts = []
        self.tests_rc, self.tests_out, self.tests_cmds = 0, "TOTAL collected=1 passed=1 failed=0\n", []
        self.published_rcs, self.published_args, self.published_run, self.nightly_rc = [], [], None, 0
        self.files_cmds = []

    def start(self, cmd, cwd, env, log):
        fake = self
        self.calls.append("tests start")
        self.tests_cmds.append(cmd)
        self.tests_env = env

        class Handle:
            pid = 999999999   # no such process

            def wait(self):
                fake.calls.append("tests wait")
                Path(log).write_text(fake.tests_out, encoding="utf-8")
                return fake.tests_rc

            def kill(self):
                fake.calls.append("tests kill")

        return Handle()

    def begin(self, cmd, cwd, env, timeout):
        """A background program: it "runs" from here until wait() or kill()."""
        fake = self
        rc, out = self.run(cmd, cwd, env, True, timeout)

        class Pending:
            done = False

            def wait(self):
                self.done = True
                return rc, out

            def kill(self):
                if not self.done:
                    self.done = True
                    fake.calls.append("cdk kill")

            def seconds(self):
                return 1.0

        return Pending()

    def point(self, name):
        if name in self.crash:
            self.crash.discard(name)
            raise Crash(name)

    def run(self, cmd, cwd, env=None, capture=False, timeout=None):
        if cmd[0] == "cdk":
            self.cdk_timeout = timeout
            self.calls.append("cdk")
            return self.fail.get("cdk", 0), self.cdk_out
        if cmd == release_run.NIGHTLY:
            self.calls.append("nightly")
            return self.nightly_rc, ""
        name, args = Path(cmd[1]).name, cmd[2:]
        if name == "build_showcase.py":
            self.calls.append("nightly files")
            self.files_cmds.append((Path(cmd[1]), args, Path(cwd)))
            self.point("nightly files")
            rc = self.fail.get("nightly files", 0)
            return rc, "raw/someone\nbuild_showcase: the refresh did not write users/_hall.json.gz.\n" if rc else ""
        if name == "release_data_check.py":
            self.calls.append("published")
            self.published_args.append(args)
            if self.published_run:   # the real tool on made-up gamma data
                rc, out = self.published_run(args)
            else:
                rc = self.published_rcs.pop(0) if self.published_rcs else 0
                out = (f"release data check: {'failed' if rc == 1 else 'x'}: 1 rules, 1 runs, 1 s"
                       f"{'; failed: gold_gained=1' if rc == 1 else ''}")
            self.point("published")
            return rc, out
        if name == "release.py":
            label = f"intent {args[2]}"
            self.calls.append(label)
            rc = self.fail.get(label, 0)
            self.intent(args[2], rc)
        elif name == "ship.py":
            rc, label = self.ship(args)
        elif name == "upload_check.py":
            label = "upload"
            self.calls.append(label)
            rc = self.upload_rcs.pop(0) if self.upload_rcs else 0
        else:
            label = "compare" if "--against" in args else "before"
            self.calls.append(label)
            self.prod_check_timeouts.append(timeout)
            return self.prod_check(label, args)
        self.point(label)
        return rc, ""

    def intent(self, stage, rc):
        with release.queue(self.t.work) as data:
            c = data["release"]
            c["intent"]["results"][stage] = {"tip": c["tip"], "ok": not rc, "at": "t", "checks": 1,
                                             "inconclusive": rc == 2, "failures": []}

    def ship(self, args):
        stage, redeploy = args[0], "--redeploy" in args
        label = f"ship {stage}" + (" redeploy" if redeploy else "")
        self.calls.append(label)
        if self.fail.get(label):
            return self.fail[label], label
        t = self.t
        tip = t.rel()["tip"]
        branch = {"gamma": "gamma", "prod": "main"}[stage]
        if not redeploy:
            ok, why = release.check_ship(t.work, stage, tip, tip[:7] if stage == "prod" else None)
            assert ok, why
            sh(t.work, "git", "push", "-q", "origin", f"{tip}:refs/heads/{branch}")
            self.point(f"{stage}:push")
        t.live[stage] = tip
        name = release.GAMMA_OK_FILE if stage == "gamma" else release_run.PROD_OK_FILE
        (release.common_dir(t.work) / name).write_text(tip)
        if stage != "gamma":
            self.problems += self.broke_by_deploy
        self.point(f"{stage}:deploy")
        if not redeploy:
            release.mark_shipped(t.work, stage, tip, say=lambda m: None)
            self.point(f"{stage}:record")
            self.intent(stage, self.fail.get(f"intent {stage}", 0))
            self.point(f"{stage}:intent")
        return 0, label

    def prod_check(self, label, args):
        if self.fail.get(label):
            return self.fail[label], "boom"
        check = {"n": 1, "name": "site", "status": "FAIL" if self.problems else "PASS", "evidence": "e",
                 "kind": "state", "items": list(self.problems), "crashed": False}
        report = {"since": "2026-01-01T00:00:00Z", "now": "2026-01-01T00:00:00Z", "dropped": False,
                  "checks": [check], "numbers": "none"}
        if label == "compare":
            before = json.loads(Path(args[args.index("--against") + 1]).read_text(encoding="utf-8"))
            report["comparison"] = prod_check.compare(before, report)
        self.point(label)
        return 0, json.dumps(report)


class World(Env):
    REAL_GATE = True

    def setUp(self):
        super().setUp()
        # what the real repo ignores and a run writes
        logs = tuple(f"{d}/1/r.gz" for d in local_game_data.RUN_LOG_DIRS)
        data = (*worktree_setup.REQUIRED, *worktree_setup.COPY_ONLY, "game_builds/v0.json", *logs)
        ignored = (*data, *(f"{d}/" for d in local_game_data.RUN_LOG_DIRS), "game_builds/", "output/", "local_data/")
        (self.work / ".git" / "info" / "exclude").write_text("\n".join(ignored))
        for name in data:
            self.write(name, "{}")
        self.fake = Fake(self)
        main = sh(self.work, "git", "rev-parse", "origin/main")
        self.live = {"gamma": main, "prod": main}
        self.slept = []
        merge = release.cmd_merge

        def merged(repo, *a, **kw):
            rc = merge(repo, *a, **kw)
            with release.queue(repo) as data:   # a spec'd member, so the intent steps have something to do
                data["release"]["intent"]["members"] = {"a": "blob"}
            self.fake.calls.append("merge")
            self.fake.point("merge")
            return rc

        # prod's and gamma's rebuild markers, and what the release would rebuild with: all the same, so no rebuild
        self.inputs, self.markers = {"parser_version": 1}, {"prod": {"parser_version": 1}, "gamma": {"parser_version": 1}}
        for owner, target, new in ((release_run, "rebuild_inputs", lambda wt: dict(self.inputs)),
                                   (release_run, "page_rules_of", lambda wt, files: release_run.page_rules(files)),
                                   (release_run.ship, "read_rebuild_marker", lambda stage, env=None: self.markers[stage])):
            p = mock.patch.object(owner, target, new)
            p.start()
            self.addCleanup(p.stop)

        exports = tempfile.TemporaryDirectory()
        self.addCleanup(exports.cleanup)

        self.export_log, self.export_breaks = [], False

        @contextlib.contextmanager
        def export(run, tip):
            ctx = Path(exports.name) / "infra" / "cdk.context.json"
            ctx.parent.mkdir(exist_ok=True)
            ctx.write_text(json.dumps({"gammaSessionSecret": SECRET}), encoding="utf-8")
            self.export_log.append("enter")
            try:
                yield Path(exports.name)
            finally:
                self.export_log.append("exit")
                if self.export_breaks:
                    raise OSError("stuck")

        self.number_patch = mock.patch.object(release_run.number_check, "refusal", lambda *a: "")
        self.number_patch.start()
        self.addCleanup(self.number_patch.stop)

        p = mock.patch.object(release_run.Run, "export", export)
        p.start()
        self.addCleanup(p.stop)
        for target, new in (("served_sha", lambda repo, stage: self.live[stage]), ("cmd_merge", merged),
                            ("intent_ready", lambda *a, **kw: None)):
            p = mock.patch.object(release, target, new)
            p.start()
            self.addCleanup(p.stop)

    def add(self, files=None, name="a"):
        self.branch(name, files or {f"{name}.txt": name})
        self.ready(name)

    def go(self, *names, confirm=None, **kw):
        self.say.seek(0)
        self.say.truncate()
        return release_run.cmd_run(self.work, names, confirm=confirm, say=self.sayfn, runner=self.fake,
                                   sleep=self.slept.append, **kw)

    def cont(self):
        return self.go(confirm=self.rel()["tip"][:7])

    def approve(self, files=None):
        self.add(files)
        self.assertEqual(self.go("a"), 3, self.out())


HAPPY = ["merge", "intent local", "tests start", "ship gamma", "tests wait"]
AFTER = ["before", "ship prod", "compare"]


class UnfinishedRebuild(World):
    def test_a_refused_deploy_stops_the_run_naming_the_flag_which_then_reaches_ship(self):
        self.add()
        self.fake.fail["ship gamma"] = release_run.ship.UNFINISHED_REFUSED
        self.assertEqual(self.go("a"), 1, self.out())
        self.assertIn("has an unfinished rebuild", self.out())
        self.assertIn(release_run.ship.ALLOW_UNFINISHED, self.out().splitlines()[-1])
        self.fake.fail.clear()
        seen, real = [], self.fake.ship
        self.fake.ship = lambda args: seen.append(list(args)) or real(args)
        self.go(allow_unfinished=True)
        self.assertIn(release_run.ship.ALLOW_UNFINISHED, seen[0], self.out())


class Happy(World):
    def test_stops_at_approval_then_finishes(self):
        self.approve()
        self.assertEqual(self.fake.calls, HAPPY)
        self.assertIn(f"release.py run --continue {self.rel()['tip'][:7]}", self.out().splitlines()[-1])
        self.assertIn("a.txt", Path(self.rel()["approval"]["path"]).read_text(encoding="utf-8"))
        self.assertEqual(self.cont(), 0, self.out())
        self.assertEqual(self.fake.calls, HAPPY + AFTER)
        self.assertEqual(self.rel()["state"], "deployed")
        self.assertEqual(self.go(), 0)
        self.assertEqual(self.fake.calls, HAPPY + AFTER)

    def test_daily_test_warning_is_shown_and_never_blocks(self):
        folder = self.work / "local_data" / "daily_tests"   # the throwaway repo's, never the real one
        folder.mkdir(parents=True)
        (folder / "last.json").write_text(json.dumps({"status": "finished", "verdict": "failed",
                                                      "failures": ["t::broken"]}), encoding="utf-8")
        self.approve()
        self.assertTrue(self.out().startswith("WARNING (daily tests):"), self.out())
        self.assertIn("t::broken", Path(self.rel()["approval"]["path"]).read_text(encoding="utf-8"))
        self.assertEqual(self.cont(), 0, self.out())

    def test_daily_data_check_warning_is_its_own_line_and_never_blocks(self):
        folder = self.work / "local_data" / "daily_data_check"
        folder.mkdir(parents=True)
        (folder / "last.json").write_text(json.dumps({"status": "finished", "verdict": "failed"}), encoding="utf-8")
        self.approve()
        line = "WARNING (daily data check): the last daily data check did not pass: failed"
        self.assertIn("\n" + line, "\n" + self.out())
        self.assertIn("- " + line, Path(self.rel()["approval"]["path"]).read_text(encoding="utf-8"))
        self.assertEqual(self.cont(), 0, self.out())

    def test_wrong_sha(self):
        self.approve()
        self.assertEqual(self.go(confirm="deadbee"), 1)
        self.assertEqual(self.fake.calls, HAPPY)

    def test_gamma_moved_while_waiting(self):
        self.approve()
        sh(self.work, "git", "push", "-q", "-f", "origin", f"{self.branch('z', {'z.txt': 'z'})}:refs/heads/gamma")
        self.assertEqual(self.cont(), 1)
        self.assertIn("gamma moved", self.out())
        self.assertEqual(self.fake.calls, HAPPY)

    def test_dry_run_changes_nothing(self):
        self.approve()
        before = self.state()
        self.assertEqual(self.go(dry_run=True), 0)
        self.assertIn("approval file: done", self.out())
        self.assertIn("prod push: to do", self.out())
        self.assertEqual((self.state(), self.fake.calls), (before, HAPPY))

    def test_undo_release_goes_all_the_way(self):
        self.approve()
        self.assertEqual(self.cont(), 0, self.out())
        self.assertEqual(release.cmd_undo(self.work, ["a"], say=self.sayfn), 0)
        del self.fake.calls[:]
        self.assertEqual(self.go(), 3, self.out())
        self.assertIn("undoes a", self.out())
        self.assertEqual(self.cont(), 0, self.out())
        self.assertEqual(self.rel()["kind"], "undo")
        self.assertEqual(self.rel()["state"], "deployed")


class Progress(World):
    """The release run's own record (tools/progress.py)."""

    def setUp(self):
        super().setUp()
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        p = mock.patch.dict(os.environ, {progress.DIR_VAR: d.name})
        p.start()
        self.addCleanup(p.stop)
        self.folder = Path(d.name)

    def records(self, kind="release"):
        found = [json.loads(p.read_text(encoding="utf-8")) for p in self.folder.glob(f"{kind}-*.json")]
        return sorted(found, key=lambda r: r["started"])

    def test_waits_for_go_ahead_with_steps_and_parent(self):
        self.approve()
        [r] = self.records()
        self.assertEqual((r["name"], r["verdict"]), (self.rel()["id"], "waiting for go-ahead"))
        for step in ("merge", "intent local", "tests start", "gamma", "tests", "approval"):
            self.assertIn(step, r["steps"])
        self.assertIsNone(r["waiting_on"])
        self.assertEqual(self.fake.tests_env[progress.PARENT_VAR], self.rel()["id"])

    def test_failed_and_done(self):
        self.add()
        self.fake.fail["ship gamma"] = 1
        self.assertEqual(self.go("a"), 1, self.out())
        self.assertEqual(self.records()[-1]["verdict"], "failed")
        self.assertIn("gamma", self.records()[-1]["detail"])
        del self.fake.fail["ship gamma"]
        self.assertEqual(self.go("a"), 3, self.out())
        (self.folder / "history.jsonl").unlink()
        for f in self.folder.glob("release-*"):
            f.unlink()   # two runs in one second and process share a file name
        self.assertEqual(self.cont(), 0, self.out())
        [r] = self.records()
        self.assertEqual(r["verdict"], "done")
        self.assertIn("prod check", r["steps"])

    def test_a_dry_run_records_nothing(self):
        self.add()
        self.assertEqual(self.go(dry_run=True), 0, self.out())
        self.assertEqual(self.records(), [])

    def test_a_killed_suite_is_closed(self):
        proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"], start_new_session=True)
        self.addCleanup(proc.wait)
        self.addCleanup(proc.kill)
        with mock.patch.object(progress.os, "getpid", return_value=proc.pid):
            progress.start("tests", "suite", worktree=str(self.work))
        self.add()
        self.fake.fail["ship gamma"] = 1
        self.assertEqual(self.go("a"), 1, self.out())
        release_run.record(self.work, self.rel(), "tests", "running", "d", pid=proc.pid,
                           started=release_run.proc_start(proc.pid), log="none", base="x")
        release_run.end_suites(self.work, say=self.sayfn)
        self.assertEqual(self.records("tests")[0]["verdict"], "replaced")


class Failures(World):
    def stops(self, label, code, at_prod=False, rc=1):
        self.add()
        self.fake.fail[label] = rc
        got = self.go("a")
        if at_prod:
            got = self.cont()
        self.assertEqual(got, code, self.out())
        last = [x for x in self.fake.calls if not x.startswith("tests ")][-1]
        self.assertEqual(last, label, self.fake.calls)

    def test_intent_local_fails(self):
        self.stops("intent local", 1)

    def test_intent_local_unchecked(self):
        self.stops("intent local", 2, rc=2)

    def test_ship_gamma_fails(self):
        self.stops("ship gamma", 1)

    def test_before_report_unchecked(self):
        self.stops("before", 2, at_prod=True)

    def test_ship_prod_fails(self):
        self.stops("ship prod", 1, at_prod=True)

    def test_compare_unchecked_then_waived(self):
        self.stops("compare", 2, at_prod=True)
        self.assertTrue(release_run.status_lines(self.rel()))
        release_run.cmd_waive(self.work, "prod", "looked by hand", say=self.sayfn)
        self.assertEqual(release_run.status_lines(self.rel()), [])

    def test_cdk_unchecked(self):
        self.add({"infra/a.txt": "a"})
        self.fake.cdk_out = "no ending"
        self.assertEqual(self.go("a"), 2, self.out())
        self.assertNotIn("approval", self.rel())
        self.assertEqual(self.fake.cdk_timeout, 600)

    def test_cdk_timeout_can_be_waived(self):
        self.add({"infra/a.txt": "a"})
        self.fake.fail["cdk"] = release_run.TIMED_OUT
        self.assertEqual(self.go("a"), 2, self.out())
        self.assertIn("timed out after 10 minutes", self.out())
        release_run.cmd_waive(self.work, "aws", "looked", say=self.sayfn)
        self.assertEqual(self.go(), 3, self.out())

    def test_stage_unreadable_is_unchecked(self):
        self.add()

        def unreadable(repo, stage):
            raise release.Refused("no answer")

        with mock.patch.object(release, "served_sha", unreadable):
            self.assertEqual(self.go("a"), 2, self.out())

    def test_new_problem_behind_an_old_one(self):
        self.approve()
        self.fake.problems = ["old"]
        self.fake.broke_by_deploy = ["fresh"]
        self.assertEqual(self.cont(), 1, self.out())
        self.assertIn("NEW: site: fresh", self.out())
        self.assertIn("release.py undo a", self.out())
        self.assertIn("ship.py prod --redeploy", self.out())


class Recovery(World):
    def half_prod(self, args):
        """A prod deploy that serves the tip and then fails a later step."""
        tip = self.rel()["tip"]
        self.fake.calls.append("ship " + " ".join(args))
        if "--redeploy" not in args:
            sh(self.work, "git", "push", "-q", "origin", f"{tip}:refs/heads/main")
        self.live["prod"] = tip
        return 1, "ship prod"

    def test_failed_prod_deploy_is_not_shipped(self):
        self.approve()
        self.fake.ship = self.half_prod
        self.assertEqual(self.cont(), 1, self.out())
        self.assertIn("recorded no pass", self.out())
        self.assertIn("exit 1", self.out())
        self.assertEqual(self.rel()["state"], "active")
        self.assertEqual(self.cont(), 1, self.out())
        self.assertIn("ship prod --redeploy", self.fake.calls[-1])
        self.assertEqual(self.go(dry_run=True), 0)
        self.assertIn("prod deploy passed: to do", self.out())

    def test_new_commits_on_a_shipped_branch_make_a_new_release(self):
        self.approve()
        self.assertEqual(self.cont(), 0, self.out())
        old = self.rel()["id"]
        self.branch("a", {"a2.txt": "new"}, frm="origin/a")
        self.ready("a")
        self.assertEqual(self.go("a"), 3, self.out())
        self.assertNotEqual(self.rel()["id"], old)

    def test_lost_before_report_takes_no_new_baseline(self):
        self.approve()
        self.fake.fail["compare"] = 2
        self.assertEqual(self.cont(), 2, self.out())
        saved = next((self.work / "output" / "releases").glob("*.before.json"))
        saved.write_text("{", encoding="utf-8")
        self.assertEqual(self.go(), 2, self.out())
        self.assertIn("previous main commit is unknown", self.out())
        self.assertEqual(self.fake.calls.count("before"), 1)
        release_run.cmd_waive(self.work, "prod", "looked", say=self.sayfn)
        self.assertEqual(self.go(), 0, self.out())

    def test_unreadable_prod_health_ships_nothing(self):
        self.approve()
        real = self.fake.prod_check

        def crashed(label, args):
            rc, out = real(label, args)
            doc = json.loads(out)
            doc["checks"][0]["crashed"] = True
            return rc, json.dumps(doc)

        self.fake.prod_check = crashed
        self.assertEqual(self.cont(), 2, self.out())
        self.assertIn("health could not be read", self.out())
        self.assertNotIn("ship prod", self.fake.calls)

    def test_a_hung_prod_check_is_ended_and_unchecked(self):
        self.approve()
        self.fake.fail["before"] = release_run.TIMED_OUT
        self.assertEqual(self.cont(), 2, self.out())
        self.assertIn("did not produce a report", self.out())
        self.assertEqual(self.fake.prod_check_timeouts, [300])
        self.assertNotIn("ship prod", self.fake.calls)

    def compare_with(self, new_state):
        self.approve()
        real = self.fake.prod_check

        def check(label, args):
            rc, out = real(label, args)
            doc = json.loads(out)
            if label == "compare":
                doc["comparison"] = {"new": ["uploads: errors"], "unchecked": [], "still": [], **new_state}
            return rc, json.dumps(doc)

        self.fake.prod_check = check
        self.assertEqual(self.cont(), 1, self.out())

    def test_an_unread_check_is_kept_in_the_detail(self):
        self.compare_with({"new_state": [], "unchecked": ["SNS: raised"]})
        detail = self.rel()["checks"]["prod"]["detail"]
        self.assertIn("uploads: errors", detail)
        self.assertIn("SNS: raised", detail)

    def test_a_skipped_check_ships_nothing(self):
        self.approve()
        real = self.fake.prod_check

        def skipped(label, args):
            rc, out = real(label, args)
            doc = json.loads(out)
            doc["checks"][0].update(status="SKIP", evidence="task not found")
            return rc, json.dumps(doc)

        self.fake.prod_check = skipped
        self.assertEqual(self.cont(), 2, self.out())
        self.assertIn("COULD NOT CHECK: site: task not found", self.out())
        self.assertNotIn("ship prod", self.fake.calls)

    def test_one_off_event_can_be_waived(self):
        self.compare_with({"new_state": []})
        self.assertIn("waive prod", self.out())
        release_run.cmd_waive(self.work, "prod", "one-off", say=self.sayfn)
        self.assertEqual(self.go(), 0, self.out())

    def test_other_failures_cannot(self):
        for state in ({}, {"new_state": ["uploads: errors"]}, {"new_state": [], "unchecked": ["SNS: raised"]}):
            with self.subTest(state):
                self.compare_with(state)
                self.assertNotIn("waive prod", self.out())
                with self.assertRaises(release.Refused):
                    release_run.cmd_waive(self.work, "prod", "r")
            self.doCleanups()
            self.setUp()


class Scoped(World):
    """A release in a repo with a check domain map (tools/check_domains.py)."""

    def mapped(self, value=True):
        p = mock.patch.object(release, "domain_map", lambda repo, ref: check_domains if value else None)
        p.start()
        self.addCleanup(p.stop)

    def run_args(self, files, full_pass=True, changed=None):
        self.mapped()
        self.add(files)
        if full_pass:
            last = release_run.full_data_file(self.work)
            last.parent.mkdir(parents=True, exist_ok=True)
            last.write_text(release_run.data_fingerprint(self.work), encoding="utf-8")
        if changed:
            self.write(changed, "changed")
        self.assertEqual(self.go("a"), 3, self.out())
        base = sh(self.work, "git", "rev-parse", "origin/main")
        text = Path(self.rel()["approval"]["path"]).read_text(encoding="utf-8")
        return self.fake.tests_cmds[0][2:], base, text

    def test_light_files_run_what_they_pick(self):
        self.fake.tests_out = ("PARTIAL RUN: only the test files the changes since x need (3 of 9), "
                               "not the full suite.\nTOTAL collected=1 passed=1 failed=0\n")
        args, base, text = self.run_args({"dashboard.css": "a{}"})
        self.assertEqual(args, ["--workers", "6", "--deadline", "1500", "--release", "--changed", base])
        self.assertIn("- tests (scoped: styling): passed", text)
        self.assertIn("ran: 3 of 9, not the full suite", text)
        self.assertNotIn("left out", text)
        self.assertEqual(self.go(dry_run=True), 0)
        self.assertIn("tests (scoped: styling): done", self.out())

    def test_the_selector_choosing_everything_is_reported_as_the_full_suite(self):
        self.fake.tests_out = ("Changed since x: 1 file(s); running 9 of 9 test files (full suite: why)\n"
                               "TOTAL collected=1 passed=1 failed=0\n")
        _, _, text = self.run_args({"dashboard.css": "a{}"})
        self.assertIn("- full test suite: passed", text)

    def test_a_page_file_with_a_parser_file_runs_the_full_suite(self):
        args, base, text = self.run_args({"js/a.js": "1", "infra/lambda/ingest/handler.py": "x = 1\n"})
        self.assertEqual(args, ["--workers", "6", "--deadline", "1500", "--base", base])
        self.assertIn("- full test suite: passed", text)

    def test_data_changed_since_the_last_full_pass_runs_the_full_suite(self):
        args, base, _ = self.run_args({"dashboard.css": "a{}"}, changed="power_data.json")
        self.assertEqual(args[-2:], ["--base", base])

    def test_no_full_pass_on_record_runs_the_full_suite_and_records_one(self):
        args, base, _ = self.run_args({"dashboard.css": "a{}"}, full_pass=False)
        self.assertEqual(args[-2:], ["--base", base])
        self.assertEqual(release_run.full_data_file(self.work).read_text(encoding="utf-8"),
                         release_run.data_fingerprint(self.work))

    def test_ready_uses_the_map_of_the_commit_being_released(self):
        own = Path(check_domains.__file__).read_text(encoding="utf-8").replace('"dashboard.css", ', '"new_folder/*", ')
        self.branch("a", {"tools/check_domains.py": own, "new_folder/b.css": "b"})
        self.ready("a")
        self.assertIn("a", self.state()["entries"])

    def test_the_refusal_names_the_scoped_run_that_is_missing(self):
        self.approve()
        c = self.rel()
        c["checks"]["tests"] = {"tip": c["tip"], "verdict": "failed", "scope": ["styling"]}
        said = release_run.prod_refusal(self.work, c)
        self.assertIn("no passing tests (scoped: styling) run", said)
        self.assertNotIn("full test suite", said)

    def test_ready_refuses_an_unmapped_file(self):
        self.mapped()
        self.branch("a", {"js/a.js": "1", "new_folder/b.css": "b"})
        with self.assertRaisesRegex(release.Refused, "new_folder/b.css.*coordinator.*check_domains"):
            self.ready("a")
        self.assertNotIn("a", self.state()["entries"])

    def test_run_stops_on_an_unmapped_file(self):
        with mock.patch.object(release, "domain_map", lambda repo, ref: None):
            self.add({"new_folder/b.css": "b"})
        self.mapped()
        self.assertEqual(self.go("a"), 1, self.out())
        self.assertIn("no check domain owns new_folder/b.css", self.out())
        self.assertEqual(self.fake.tests_cmds, [])
        self.assertNotIn("ship gamma", self.fake.calls)

    def test_a_scoped_pass_holds_for_its_own_tip_and_base_only(self):
        r = {"tip": "a", "verdict": "passed", "base": "m", "scope": ["styling"]}
        self.assertTrue(release_run.settled({"tip": "a", "checks": {"tests": r}}, "tests", "m"))
        self.assertFalse(release_run.settled({"tip": "b", "checks": {"tests": r}}, "tests", "m"))
        self.assertFalse(release_run.settled({"tip": "a", "checks": {"tests": r}}, "tests", "n"))


class Suite(World):
    def test_runs_alongside_gamma_and_is_listed(self):
        self.add({"run.py": "x = 1\n"})
        self.assertEqual(self.go("a"), 3, self.out())
        self.assertEqual(self.fake.calls[2:8], ["tests start", "ship gamma", "upload", "published", "cdk", "tests wait"])
        cmd = self.fake.tests_cmds[0]
        base = sh(self.work, "git", "rev-parse", "origin/main")
        self.assertEqual(cmd[2:], ["--workers", "6", "--deadline", "1500", "--base", base])
        self.assertTrue(Path(cmd[1]).parent.parent.name.endswith("-release"))
        text = Path(self.rel()["approval"]["path"]).read_text(encoding="utf-8")
        self.assertIn("- full test suite: passed", text)
        self.assertEqual(self.go(dry_run=True), 0)
        self.assertIn("full test suite: done", self.out())

    def test_game_data_runs_all_and_is_copied(self):
        self.add({"card_versions.json": "{}"})
        self.write("power_data.json", "new")
        self.write("game_builds/v1.json", "{}")
        self.assertEqual(self.go("a"), 3, self.out())
        cmd = self.fake.tests_cmds[0]
        self.assertEqual(cmd[-3:], ["--base", sh(self.work, "git", "rev-parse", "origin/main"), "--all"])
        wt = Path(cmd[1]).parent.parent
        self.assertEqual((wt / "power_data.json").read_text(), "new")
        self.assertTrue((wt / "game_builds" / "v1.json").is_file())
        for name in (*worktree_setup.REQUIRED, *worktree_setup.COPY_ONLY):
            self.assertTrue((wt / name).is_file(), name)
        for folder in local_game_data.RUN_LOG_DIRS:
            self.assertEqual((wt / folder / "1" / "r.gz").read_text(), "{}", folder)

    def test_game_data_missing_in_the_main_checkout_is_unchecked(self):
        self.add()
        (self.work / "card_data.json").unlink()
        self.assertEqual(self.go("a"), 2, self.out())
        self.assertIn("card_data.json", self.out())
        self.assertNotIn("tests start", self.fake.calls)

    def test_a_run_log_gone_from_the_main_checkout_leaves_the_release_worktree(self):
        self.add()
        gone = f"{local_game_data.RUN_LOG_DIRS[0]}/2/old.gz"
        self.write(gone, "{}")
        self.fake.tests_rc = 1
        self.assertEqual(self.go("a"), 1, self.out())
        wt = Path(self.fake.tests_cmds[0][1]).parent.parent
        self.assertTrue((wt / gone).is_file())
        (self.work / gone).unlink()
        self.assertEqual(self.go(), 1, self.out())
        self.assertFalse((wt / gone).exists())

    def test_missing_or_empty_run_logs_in_the_main_checkout_are_unchecked(self):
        self.add()
        for folder in local_game_data.RUN_LOG_DIRS:
            log = self.work / folder / "1" / "r.gz"
            log.unlink()
            self.assertEqual(self.go("a"), 2, self.out())   # empty
            shutil.rmtree(self.work / folder)
            self.assertEqual(self.go("a"), 2, self.out())   # missing
            self.assertIn(folder, self.out())
            self.assertIn("tools/power_curve/README.md", self.out())
            self.write(f"{folder}/1/r.gz", "{}")
        with mock.patch.object(local_game_data, "RUN_LOG_LIMIT", 1):
            self.assertEqual(self.go("a"), 2, self.out())
        self.assertNotIn("tests start", self.fake.calls)

    def test_skipped_real_run_tests_stop_the_release(self):
        self.add()
        self.fake.tests_out = "TOTAL collected=1\nNO RUN LOGS: 4 test(s) skipped\nRESULT: green\n"
        self.assertEqual(self.go("a"), 2, self.out())
        self.assertEqual(self.rel()["checks"]["tests"]["verdict"], "unchecked")
        self.assertIn("NO RUN LOGS: 4", self.out())
        self.assertIn("logs are missing", self.out())
        self.assertNotIn("approval", self.rel())

    def test_failed_stops_before_approval_and_runs_again(self):
        self.add()
        self.fake.tests_rc = 1
        self.fake.tests_out = "NEW FAILURE t.py::x: boom\nTOTAL collected=1 passed=0 failed=1\n"
        self.assertEqual(self.go("a"), 1, self.out())
        self.assertIn("NEW FAILURE t.py::x: boom", self.out())
        self.assertRegex(self.out(), r"\.tests-\d+\.log")
        self.assertNotIn("approval", self.rel())
        with self.assertRaises(release.Refused):
            release_run.cmd_waive(self.work, "tests", "r")
        self.fake.tests_rc, self.fake.tests_out = 0, "TOTAL collected=1\n"
        self.assertEqual(self.go(), 3, self.out())
        self.assertEqual(self.fake.calls.count("tests start"), 2)

    def test_no_data_and_no_summary_are_unchecked(self):
        self.add()
        for rc, out in ((0, "TOTAL collected=1\nNO DATA: 2 file(s) not run\n"), (0, "ERROR: no summary\n"),
                        (2, "ERROR: did not run, still waiting for another test run after 5s\n")):
            self.fake.tests_rc = rc
            self.fake.tests_out = out
            self.assertEqual(self.go("a"), 2, self.out())
            self.assertEqual(self.rel()["checks"]["tests"]["verdict"], "unchecked")
            self.assertNotIn("approval", self.rel())

    def test_cannot_start_is_unchecked(self):
        self.add()

        def refuse(*a):
            raise OSError("nope")

        self.fake.start = refuse
        self.assertEqual(self.go("a"), 2, self.out())
        self.assertEqual(self.rel()["checks"]["tests"]["verdict"], "unchecked")

    def test_an_OSError_copying_game_data_is_recorded_unchecked(self):
        self.add()
        real, calls = release_run.copy_game_data, []

        def first_fails(*a):   # only the copy before the suite; later steps copy for themselves
            calls.append(a)
            if len(calls) == 1:
                raise OSError("nope")
            real(*a)

        with mock.patch.object(release_run, "copy_game_data", first_fails):
            self.assertEqual(self.go("a"), 2, self.out())
        self.assertEqual(self.rel()["checks"]["tests"]["verdict"], "unchecked")

    def test_failed_gamma_deploy_kills_it(self):
        self.add()
        self.fake.fail["ship gamma"] = 1
        self.assertEqual(self.go("a"), 1, self.out())
        self.assertEqual(self.fake.calls[-3:], ["tests start", "ship gamma", "tests kill"])
        self.assertNotIn("tests", self.rel().get("checks", {}))

    def test_resume_does_not_rerun_a_passed_one(self):
        self.approve()
        self.assertEqual(self.go(), 3, self.out())
        self.assertEqual(self.cont(), 0, self.out())
        self.assertEqual(self.fake.calls.count("tests start"), 1)

    def test_check_ship_refuses_prod_without_it(self):
        self.approve()
        tip = self.rel()["tip"]
        self.assertTrue(release.check_ship(self.work, "prod", tip, tip[:7])[0])
        with release.queue(self.work) as data:
            del data["release"]["checks"]["tests"]
        ok, why = release.check_ship(self.work, "prod", tip, tip[:7])
        self.assertFalse(ok)
        self.assertRegex(why, "full test suite.*release.py run")


NOT_NEEDED = "AWS changes: not needed: no stack file, Lambda input or added or removed page in this release."


def printed_left_out(names: list) -> str:
    """What run_tests.py prints for these left-out files, by running its own statements."""
    tree = ast.parse((ROOT / "tools" / "run_tests.py").read_text(encoding="utf-8"))
    block, = [n for n in ast.walk(tree) if isinstance(n, ast.If) and isinstance(n.test, ast.Name)
              and n.test.id == "omitted" and "LEFT OUT" in ast.unparse(n)]
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        exec(compile(ast.Module(block.body, []), "run_tests.py", "exec"),
             {"omitted": [ROOT / n for n in names], "root": ROOT, "base": "abc1234"})
    return out.getvalue()


class LeftOut(World):
    NAMES = ["tools/test_release.py", "tools/power_curve/test_fight_demand.py"]
    LINE = f"  - left out: 2 test files this release's changes don't need: {', '.join(NAMES)}"

    def text(self):
        return Path(self.rel()["approval"]["path"]).read_text(encoding="utf-8")

    def suite_lines(self, out):
        self.fake.tests_out = out + "TOTAL collected=1\nRESULT: green\n"
        self.approve()
        lines = self.text().splitlines()
        return lines[lines.index("- full test suite: passed") + 1]

    def rewrite(self):
        with release.queue(self.work) as data:
            del data["release"]["approval"]
        self.assertEqual(self.go(), 3, self.out())
        return self.text()

    def test_run_tests_own_wording_is_read(self):
        self.assertEqual(release_run.left_out_of(printed_left_out(self.NAMES)),
                         {"count": 2, "names": self.NAMES})

    def test_some_left_out(self):
        self.assertEqual(self.suite_lines(printed_left_out(self.NAMES)), self.LINE)
        r = self.rel()["checks"]["tests"]
        self.assertEqual((r["left_out"], r["base"]), ({"count": 2, "names": self.NAMES},
                                                      sh(self.work, "git", "rev-parse", "origin/main")))

    def test_none_left_out_and_aws_not_needed(self):
        self.assertEqual(self.suite_lines(""), "  - left out: none")
        self.assertIn(NOT_NEEDED, self.text().splitlines())

    def test_aws_that_ran_has_no_not_needed_line(self):
        self.add({"site/pages/new.html": "<p>x</p>"})
        self.assertEqual(self.go("a"), 3, self.out())
        self.assertIn("## AWS changes", self.text())
        self.assertNotIn("not needed: no stack", self.text())

    def test_unreadable_is_unknown_and_still_passes(self):
        for out in ("LEFT OUT: several files\n", "LEFT OUT: 3 files\n  a.py\n", "LEFT OUT: 1 file\n"):
            self.assertIsNone(release_run.left_out_of(out), out)
        self.assertRegex(self.suite_lines("LEFT OUT: several files\n"),
                         r"^  - left out: unknown \(see .*\.tests-\d+\.log\)$")

    def test_older_record_is_unknown(self):
        self.suite_lines("")
        with release.queue(self.work) as data:
            r = data["release"]["checks"]["tests"]
            del r["left_out"], r["log"]
        self.assertRegex(self.rewrite(), r"  - left out: unknown \(see .*\.tests-\d+\.log\)\n")

    def test_adopted_suite(self):
        self.add()
        log = self.work / "output" / "releases" / "left.log"
        log.parent.mkdir(parents=True, exist_ok=True)
        start = self.fake.start

        def left_running(cmd, cwd, env, _):
            start(cmd, cwd, env, log)
            log.write_text(printed_left_out(self.NAMES) + "TOTAL collected=1\nRESULT: green\n", encoding="utf-8")
            raise Crash("killed")

        self.fake.start = left_running
        with self.assertRaises(Crash):
            self.go("a")
        with release.queue(self.work) as data:   # what a run that died with its suite going had recorded
            c = data["release"]
            c.setdefault("checks", {})["tests"] = {
                "tip": c["tip"], "verdict": "running", "pid": 999999999, "started": None, "log": str(log),
                "base": sh(self.work, "git", "rev-parse", "origin/main")}
        self.assertEqual(self.go(), 3, self.out())
        self.assertEqual(self.fake.calls.count("tests start"), 1)
        self.assertIn(self.LINE, self.text().splitlines())


class Killed(World):
    """A run that died while the suite ran on."""

    def left_running(self, log_text, code="import time; time.sleep(60)"):
        self.add()
        self.fake.fail["ship gamma"] = 1
        self.assertEqual(self.go("a"), 1, self.out())
        del self.fake.fail["ship gamma"], self.fake.calls[:]
        proc = subprocess.Popen([sys.executable, "-c", code], start_new_session=True)
        self.addCleanup(proc.wait)
        self.addCleanup(proc.kill)
        log = self.work / "output" / "releases" / "left.log"
        log.parent.mkdir(parents=True, exist_ok=True)
        log.write_text(log_text, encoding="utf-8")
        release_run.record(self.work, self.rel(), "tests", "running", "d", pid=proc.pid,
                           started=release_run.proc_start(proc.pid), log=str(log),
                           base=sh(self.work, "git", "rev-parse", "origin/main"))
        return proc

    def adopt(self, log_text, code):
        proc = self.left_running(log_text)
        self.slept = []

        def sleep(s):
            proc.kill()
            proc.wait()

        rc = release_run.cmd_run(self.work, say=self.sayfn, runner=self.fake, sleep=sleep)
        self.assertEqual(rc, code, self.out())
        self.assertNotIn("tests start", self.fake.calls)

    def test_green_log_passes(self):
        self.adopt("TOTAL collected=1 passed=1\nRESULT: green\n", 3)
        self.assertEqual(self.rel()["checks"]["tests"]["verdict"], "passed")

    def test_red_log_fails(self):
        self.adopt("TOTAL collected=1 failed=1\nRESULT: not green\n", 1)

    def test_log_without_a_verdict_is_unchecked_and_runs_again(self):
        self.adopt("TOTAL collected=1 passed=1\n", 2)
        self.assertEqual(self.go(), 3, self.out())
        self.assertIn("tests start", self.fake.calls)

    def finished(self, log_text):
        proc = self.left_running(log_text)
        proc.kill()
        proc.wait()

    def test_a_finished_green_one_is_used(self):
        self.finished("TOTAL collected=1\nRESULT: green\n")
        self.assertEqual(self.go(dry_run=True), 0)
        self.assertIn("full test suite: to do", self.out())
        self.assertEqual(self.go(), 3, self.out())
        self.assertNotIn("tests start", self.fake.calls)
        self.assertEqual(self.rel()["checks"]["tests"]["verdict"], "passed")

    def test_a_finished_red_one_fails_without_a_rerun(self):
        self.finished("TOTAL collected=1\nRESULT: not green\n")
        self.assertEqual(self.go(), 1, self.out())
        self.assertNotIn("tests start", self.fake.calls)
        self.assertEqual(self.rel()["checks"]["tests"]["verdict"], "failed")

    def test_a_finished_one_survives_a_failed_deploy(self):
        self.finished("TOTAL collected=1\nRESULT: green\n")
        self.fake.fail["ship gamma"] = 1
        self.assertEqual(self.go(), 1, self.out())
        del self.fake.fail["ship gamma"]
        self.assertEqual(self.go(), 3, self.out())
        self.assertNotIn("tests start", self.fake.calls)

    def test_a_dead_one_without_a_result_starts_again(self):
        self.finished("TOTAL collected=1\n")
        self.assertEqual(self.go(), 3, self.out())
        self.assertIn("tests start", self.fake.calls)

    def test_a_finished_one_for_another_tip_is_not_used(self):
        self.finished("TOTAL collected=1\nRESULT: green\n")
        with release.queue(self.work) as data:
            data["release"]["checks"]["tests"]["tip"] = "0" * 40
        self.assertEqual(self.go(), 3, self.out())
        self.assertIn("tests start", self.fake.calls)

    def test_one_for_another_tip_is_ended(self):
        proc = self.left_running("")
        self.branch("b", {"b.txt": "b"})
        self.ready("b")
        self.assertEqual(self.go("a", "b"), 3, self.out())
        self.assertIsNotNone(proc.wait(timeout=30))
        self.assertIn("tests start", self.fake.calls)


    def left_running_on_gamma(self):
        """As left_running, with the tip pushed to gamma, so there is something to undo."""
        proc = self.left_running("")
        sh(self.work, "git", "push", "-q", "origin", f"{self.rel()['tip']}:refs/heads/gamma")
        return proc

    def refused_then_runs_again(self, proc, refused, broken):
        with mock.patch.object(release, "entry_check", broken):
            refused()
        self.assertIsNotNone(proc.wait(timeout=30))
        self.assertNotIn("tests", self.rel().get("checks", {}))
        self.assertEqual(self.go(), 3, self.out())
        self.assertIn("tests start", self.fake.calls)

    def test_a_refused_undo_ends_the_suite(self):
        def undo():
            with self.assertRaisesRegex(release.Refused, "entry check"):
                release.cmd_undo(self.work, ["a"], say=self.sayfn)

        self.refused_then_runs_again(self.left_running_on_gamma(), undo, lambda *a: (False, "broken"))

    def test_a_refused_merge_ends_the_suite(self):
        def broken(*a):
            raise release.Refused("broken")

        def merge():
            self.branch("b", {"b.txt": "b"})
            self.ready("b")
            with self.assertRaisesRegex(release.Refused, "broken"):
                release.cmd_merge(self.work, say=self.sayfn, branches=["a", "b"])

        self.refused_then_runs_again(self.left_running(""), merge, broken)

    def test_a_suite_that_does_not_end_refuses(self):
        proc = self.left_running_on_gamma()
        wt = self.work.parent / f"{self.work.name}-release"
        head = sh(wt, "git", "rev-parse", "HEAD")
        with mock.patch.object(release_run, "end_tree", lambda pid: None), \
                mock.patch.object(release_run, "END_WAIT_S", 0), \
                self.assertRaisesRegex(release.Refused, "did not end"):
            release.cmd_undo(self.work, ["a"], say=self.sayfn)
        self.assertEqual(sh(wt, "git", "rev-parse", "HEAD"), head)
        self.assertIsNone(proc.poll())
        self.assertEqual(self.rel()["checks"]["tests"]["verdict"], "running")

    def test_one_left_on_a_moved_head_is_not_used(self):
        self.finished("TOTAL collected=1\nRESULT: green\n")
        sh(self.work.parent / f"{self.work.name}-release", "git", "checkout", "-q", "--detach", "origin/main")
        self.assertEqual(self.go(), 3, self.out())
        self.assertIn("tests start", self.fake.calls)

    def test_one_against_another_base_is_ended(self):
        for base in ("0" * 40, None):
            with self.subTest(base=base):
                if base:
                    proc = self.left_running("")
                with release.queue(self.work) as data:
                    data["release"]["checks"]["tests"]["base"] = base
                self.assertEqual(self.go(), 3, self.out())
                self.assertIsNotNone(proc.wait(timeout=30))
                self.assertEqual(self.fake.calls.count("tests start"), 1)
                del self.fake.calls[:]
                with release.queue(self.work) as data:
                    data["release"]["checks"]["tests"] = {
                        "tip": data["release"]["tip"], "verdict": "running", "pid": proc.pid, "log": "none"}

    def test_a_pass_against_another_base_runs_again(self):
        self.approve()
        self.assertEqual(self.rel()["checks"]["tests"]["base"], sh(self.work, "git", "rev-parse", "origin/main"))
        with release.queue(self.work) as data:
            data["release"]["checks"]["tests"]["base"] = "0" * 40
        tip = self.rel()["tip"]
        self.assertFalse(release.check_ship(self.work, "prod", tip, tip[:7])[0])
        self.assertEqual(self.go(), 3, self.out())
        self.assertEqual(self.fake.calls.count("tests start"), 2)


class Clean(World):
    def test_a_dirty_worktree_stops_before_the_suite(self):
        self.add()
        self.fake.fail["ship gamma"] = 1
        self.assertEqual(self.go("a"), 1, self.out())
        del self.fake.fail["ship gamma"], self.fake.calls[:]
        (self.work.parent / f"{self.work.name}-release" / "stray.txt").write_text("x")
        self.assertEqual(self.go(), 1, self.out())
        self.assertIn("stray.txt", self.out())
        self.assertNotIn("tests start", self.fake.calls)

    def test_a_change_while_it_ran_is_unchecked(self):
        self.add()
        ship = self.fake.ship

        def dirtying(args):
            (self.work.parent / f"{self.work.name}-release" / "stray.txt").write_text("x")
            return ship(args)

        self.fake.ship = dirtying
        self.assertEqual(self.go("a"), 2, self.out())
        self.assertEqual(self.rel()["checks"]["tests"]["verdict"], "unchecked")
        self.assertIn("stray.txt", self.out())


    def test_a_moved_head_while_it_ran_is_unchecked(self):
        self.add()
        ship = self.fake.ship

        def moving(args):
            got = ship(args)
            sh(self.work.parent / f"{self.work.name}-release", "git", "checkout", "-q", "--detach", "origin/main")
            return got

        self.fake.ship = moving
        self.fake.tests_out = "TOTAL collected=1\nRESULT: green\n"
        self.assertEqual(self.go("a"), 2, self.out())
        self.assertEqual(self.rel()["checks"]["tests"]["verdict"], "unchecked")
        self.assertIn("HEAD was", self.out())


class Rehearsal(World):
    def on_main(self):
        sh(self.work, "git", "fetch", "-q", "origin")
        return sh(self.work, "git", "ls-tree", "--name-only", "origin/main").split()

    def release(self, *names):
        """run, the approval stop, then --continue: prod is untouched until then."""
        before = self.live["prod"]
        del self.fake.calls[:]
        self.assertEqual(self.go(*names), 3, self.out())
        self.assertEqual(self.live["prod"], before)
        self.assertNotIn("ship prod", self.fake.calls)
        self.assertEqual(self.cont(), 0, self.out())
        self.assertIn("run: DONE", self.out())
        self.assertIn("ship prod", self.fake.calls)
        self.assertEqual(self.rel()["state"], "deployed")
        self.assertEqual(self.live["prod"], self.rel()["tip"])

    def test_ship_undo_and_bring_back(self):
        self.add()
        self.release("a")
        self.assertIn("a.txt", self.on_main())
        self.assertNotIn("a", self.state()["entries"])

        self.assertEqual(release.cmd_undo(self.work, ["a"], say=self.sayfn), 0, self.out())
        revert = self.rel()["undoes"]["a"][0]["revert"]
        self.release()
        self.assertEqual(self.rel()["kind"], "undo")
        self.assertNotIn("a.txt", self.on_main())
        self.assertNotIn("a", self.state()["entries"])

        sh(self.work, "git", "checkout", "-q", "-B", "a-again", "origin/main")
        sh(self.work, "git", "revert", "--no-edit", revert)
        sh(self.work, "git", "push", "-q", "origin", "a-again")
        self.ready("a-again")
        self.assertEqual(self.state()["entries"]["a-again"]["state"], "ready")
        self.release("a-again")
        self.assertIn("a.txt", self.on_main())
        self.assertEqual(list(self.rel()["members"]), ["a-again"])
        self.assertNotIn("a-again", self.state()["entries"])


class RolledBack(World):
    def deployed_unsettled(self):
        self.approve()
        self.fake.fail["compare"] = 2
        self.assertEqual(self.cont(), 2, self.out())
        self.assertEqual(self.rel()["state"], "deployed")
        del self.fake.calls[:]

    def refused(self, why):
        self.assertEqual(self.go(), 1, self.out())
        self.assertIn(why, self.out())
        self.assertIn("rolled back or redeployed by hand", self.out())
        self.assertTrue(self.out().rstrip().endswith("python tools/release.py undo a"), self.out())
        self.assertEqual(self.fake.calls, [])

    def test_prod_serving_something_else_is_never_redeployed(self):
        self.deployed_unsettled()
        self.live["prod"] = sh(self.work, "git", "rev-parse", f"{self.rel()['tip']}~1")
        self.refused("not the release tip")
        with self.assertRaisesRegex(release_run.Stop, "rolled back"):
            release_run.Run(self.work, self.sayfn, self.fake).deploy("prod", confirm=self.rel()["tip"][:7])
        self.assertEqual(self.fake.calls, [])

    def test_tip_without_a_pass_names_the_redeploy_first(self):
        self.deployed_unsettled()
        (release.common_dir(self.work) / release_run.PROD_OK_FILE).unlink()
        self.assertEqual(self.go(), 1, self.out())
        tip = self.rel()["tip"]
        last = self.out().splitlines()[-1]
        self.assertIn("without a recorded deploy pass", last)
        redeploy = last.index(f"ship.py prod --redeploy {tip} --confirm-prod {tip[:7]}")
        self.assertLess(redeploy, last.index("release.py undo a"))
        self.assertEqual(self.fake.calls, [])

    def test_a_settled_release_still_checks_prod(self):
        self.approve()
        self.assertEqual(self.cont(), 0, self.out())
        del self.fake.calls[:]
        self.live["prod"] = sh(self.work, "git", "rev-parse", f"{self.rel()['tip']}~1")
        self.refused("not the release tip")

    def test_one_shipped_by_hand_has_no_approval_and_just_says_done(self):
        self.approve()
        self.assertEqual(self.cont(), 0, self.out())
        with release.queue(self.work) as data:
            del data["release"]["approval"]
        self.live["prod"] = "0" * 40
        self.assertEqual(self.go(), 0, self.out())


class Aws(World):
    def test_failed_diff_masks_and_can_be_waived(self):
        self.add({"site/pages/new.html": "<p>x</p>"})
        self.fake.cdk_out = f"noise {SECRET}\nError: bad {SECRET} " + "x" * 300
        self.fake.fail["cdk"] = 1
        self.assertEqual(self.go("a"), 2, self.out())
        self.assertIn("Error: bad *** x", self.out())
        self.assertNotIn(SECRET, self.out())
        self.assertNotIn("noise", self.out())
        release_run.cmd_waive(self.work, "aws", "read it in the console", say=self.sayfn)
        self.assertEqual(self.go(), 3, self.out())
        text = Path(self.rel()["approval"]["path"]).read_text(encoding="utf-8")
        self.assertIn("AWS changes: NOT CHECKED, waived: read it in the console", text)
        self.assertNotIn("not needed: no stack", text)
        self.assertEqual(self.fake.calls.count("cdk"), 1)


class Beside(World):
    """The cdk diff and a failed gamma intent check, with the suite still running."""

    def during_the_suite(self, act):
        start = self.fake.start

        def started(*a):
            handle = start(*a)
            wait = handle.wait

            def waiting():
                act()
                return wait()

            handle.wait = waiting
            return handle

        self.fake.start = started

    def test_diff_overlaps_the_suite(self):
        self.add({"infra/a.txt": "a"})
        seen = []
        self.during_the_suite(lambda: seen.extend(self.fake.calls))
        self.assertEqual(self.go("a"), 3, self.out())
        self.assertIn("cdk", seen)
        self.assertEqual(self.fake.calls.count("cdk"), 1)
        self.assertNotIn("cdk kill", self.fake.calls)

    def test_a_failed_diff_keeps_the_suites_verdict(self):
        self.add({"infra/a.txt": "a"})
        self.fake.fail["cdk"] = 1
        self.assertEqual(self.go("a"), 2, self.out())
        self.assertNotIn("tests kill", self.fake.calls)
        checks = self.rel()["checks"]
        self.assertEqual((checks["tests"]["verdict"], checks["aws"]["verdict"]), ("passed", "unchecked"))
        self.assertNotIn("approval", self.rel())

    def test_a_diff_against_an_old_served_base_runs_again(self):
        self.add({"infra/a.txt": "a"})
        self.during_the_suite(lambda: self.live.__setitem__("prod", "0" * 40))
        self.assertEqual(self.go("a"), 3, self.out())
        self.assertEqual(self.fake.calls.count("cdk"), 2)
        self.assertIn("another tip or served base", self.out())
        self.assertEqual(self.export_log, ["enter", "exit"] * 2)

    def unreadable_after_the_suite(self, times):
        """Prod cannot be read for the first `times` reads made once the suite is being waited for."""
        left = [times]

        def served(repo, stage):
            if left[0]:
                left[0] -= 1
                raise release.Refused("no answer")
            return self.live[stage]

        def break_it():
            p = mock.patch.object(release, "served_sha", served)
            p.start()
            self.addCleanup(p.stop)

        self.during_the_suite(break_it)

    def test_one_unreadable_prod_keeps_the_diff(self):
        self.add({"infra/a.txt": "a"})
        self.unreadable_after_the_suite(1)
        self.assertEqual(self.go("a"), 3, self.out())
        self.assertEqual(self.fake.calls.count("cdk"), 1)

    def test_an_unreadable_prod_says_so_and_runs_the_diff_again(self):
        self.add({"infra/a.txt": "a"})
        self.unreadable_after_the_suite(2)
        self.assertEqual(self.go("a"), 3, self.out())
        self.assertEqual(self.fake.calls.count("cdk"), 2)
        self.assertIn("prod could not be read", self.out())
        self.assertNotIn("another tip or served base", self.out())

    def test_an_export_that_cannot_be_removed_is_unchecked(self):
        self.add({"infra/a.txt": "a"})
        self.export_breaks = True
        self.assertEqual(self.go("a"), 2, self.out())
        self.assertIn("the export for cdk diff failed: OSError", self.out())
        checks = self.rel()["checks"]
        self.assertEqual((checks["tests"]["verdict"], checks["aws"]["verdict"]), ("passed", "unchecked"))

    def test_an_error_starting_the_diff_leaves_the_suite(self):
        self.add({"infra/a.txt": "a"})
        with mock.patch.object(release_run.Run, "aws_needed", side_effect=[RuntimeError("git"), True]):
            self.assertEqual(self.go("a"), 3, self.out())
        self.assertNotIn("tests kill", self.fake.calls)
        self.assertEqual(self.rel()["checks"]["tests"]["verdict"], "passed")
        self.assertEqual(self.fake.calls.count("cdk"), 1)

    def test_a_failed_suite_ends_the_diff(self):
        self.add({"infra/a.txt": "a"})
        self.fake.tests_rc = 1
        self.assertEqual(self.go("a"), 1, self.out())
        self.assertEqual(self.fake.calls[-3:], ["cdk", "tests wait", "cdk kill"])
        self.assertNotIn("aws", self.rel()["checks"])
        self.assertEqual(self.export_log, ["enter", "exit"])

    def test_an_interrupt_ends_the_diff_and_the_suite(self):
        self.add({"infra/a.txt": "a"})

        def interrupt():
            raise KeyboardInterrupt

        self.during_the_suite(interrupt)
        with self.assertRaises(KeyboardInterrupt):
            self.go("a")
        self.assertIn("tests kill", self.fake.calls)
        self.assertIn("cdk kill", self.fake.calls)
        self.assertEqual(self.export_log, ["enter", "exit"])

    def test_an_intent_failure_keeps_the_suites_green_verdict(self):
        self.add({"infra/a.txt": "a"})
        self.fake.fail["intent gamma"] = 1
        self.assertEqual(self.go("a"), 1, self.out())
        self.assertIn("the intent check failed on gamma", self.out().splitlines()[-1])
        self.assertNotIn("tests kill", self.fake.calls)
        self.assertNotIn("cdk", self.fake.calls)
        self.assertEqual(self.rel()["checks"]["tests"]["verdict"], "passed")
        self.assertNotIn("approval", self.rel())
        del self.fake.fail["intent gamma"]
        self.assertEqual(self.go(), 3, self.out())
        self.assertEqual(self.fake.calls.count("tests start"), 1)

    def test_the_intent_failure_stays_the_reason_when_the_suite_fails_too(self):
        self.add()
        self.fake.fail["intent gamma"] = 1
        self.fake.tests_rc = 1
        self.assertEqual(self.go("a"), 1, self.out())
        self.assertIn("the intent check failed on gamma", self.out().splitlines()[-1])
        self.assertEqual(self.rel()["checks"]["tests"]["verdict"], "failed")

    def test_an_intent_failure_after_gamma_moved_ends_the_suite(self):
        self.add()
        self.fake.fail["intent gamma"] = 1
        other = self.branch("z", {"z.txt": "z"})
        intent, asked = self.fake.intent, []

        def moving(stage, rc):
            intent(stage, rc)
            asked.append(stage)
            if asked.count("gamma") == 2:   # after the deploy is verified: the run's own check of it
                sh(self.work, "git", "push", "-q", "-f", "origin", f"{other}:refs/heads/gamma")

        self.fake.intent = moving
        self.assertNotEqual(self.go("a"), 0, self.out())
        self.assertIn("tests kill", self.fake.calls)
        self.assertNotIn("tests wait", self.fake.calls)
        self.assertIn(f"ending the full test suite: gamma moved to {other[:7]}", self.out())

    def test_a_failed_fetch_after_an_intent_failure_keeps_the_suite(self):
        self.add()
        self.fake.fail["intent gamma"] = 1
        intent, asked, fetch = self.fake.intent, [], release.fetch_all

        def noting(stage, rc):
            intent(stage, rc)
            asked.append(stage)

        def flaky(repo):
            if asked.count("gamma") == 2:
                raise release.Refused("no network")
            return fetch(repo)

        self.fake.intent = noting
        with mock.patch.object(release, "fetch_all", flaky):
            self.assertEqual(self.go("a"), 1, self.out())
        self.assertIn("could not fetch", self.out())
        self.assertNotIn("tests kill", self.fake.calls)
        self.assertEqual(self.rel()["checks"]["tests"]["verdict"], "passed")


class WorktreeAnswers(unittest.TestCase):
    def test_rebuild_inputs_and_page_rules_come_from_the_release_worktrees_own_tools(self):
        with tempfile.TemporaryDirectory() as tmp:
            tools = Path(tmp) / "tools"
            tools.mkdir()
            (tools / "deploy.py").write_text("def profile_rebuild_inputs(): return {'new_layout': 2}\n")
            (tools / "release_run.py").write_text("def page_rules(files): return ['page_new'] + files\n")
            self.assertEqual(release_run.rebuild_inputs(Path(tmp)), {"new_layout": 2})
            self.assertEqual(release_run.page_rules_of(Path(tmp), ["a.js"]), ["page_new", "a.js"])

    def test_tests_and_docs_need_no_page_rule(self):
        self.assertEqual(release_run.page_rules(["tools/test_release.py", "tools/number_checks/notes.md"]), [])


class Published(World):
    """The published-number rules on gamma (release_data_check.py): when they run and what their result does."""

    def rebuilding(self):
        """A release whose parser moved: prod's marker differs, gamma's deploy wrote the new one."""
        self.inputs = self.markers["gamma"] = {"parser_version": 2}

    def page(self):
        self.add({"js/aggregation.js": "// x\n"})

    def checks(self):
        return self.rel()["checks"]

    def test_a_page_script_runs_the_rules_that_list_it(self):
        self.page()
        self.assertEqual(self.go("a"), 3, self.out())
        args = self.fake.published_args[0]
        self.assertEqual(args[0], "--rules")
        self.assertIn("page_overview", args[1].split(","))
        self.assertEqual(args[2:], ["--expect-commit", self.rel()["tip"], "--workers", "5", "--budget", "180"])
        self.assertEqual(self.checks()["published"]["verdict"], "passed")
        self.assertEqual(self.cont(), 0, self.out())
        self.assertNotIn("nightly", self.fake.calls)
        self.assertEqual(self.fake.calls.count("published"), 1)

    def test_a_rebuild_runs_every_rule_and_then_the_nightly(self):
        self.rebuilding()
        self.add()
        self.assertEqual(self.go("a"), 3, self.out())
        self.assertEqual(self.fake.published_args[0][0], "--all")
        self.assertEqual(self.fake.published_args[0][-1], "600")
        self.assertNotIn("nightly", self.fake.calls)
        self.markers["prod"] = self.inputs   # prod's deploy writes it, so the answer must be the saved one
        self.assertEqual(self.cont(), 0, self.out())
        self.assertEqual((self.go(), self.fake.calls.count("nightly"), self.fake.calls.count("published")), (0, 1, 1))

    def test_a_rebuild_refreshes_gammas_nightly_files_from_the_release_checkout_before_the_check(self):
        self.rebuilding()
        self.add()
        self.assertEqual(self.go("a"), 3, self.out())
        calls = self.fake.calls
        self.assertEqual(calls.index("nightly files"), calls.index("published") - 1)
        self.assertGreater(calls.index("nightly files"), calls.index("ship gamma"))
        (tool, args, cwd), = self.fake.files_cmds
        self.assertEqual((tool.parent.parent, args), (cwd, ["--write"]))   # gamma's bucket is the tool's default
        self.assertNotEqual(cwd, Path(self.work))

    def test_no_rebuild_refreshes_no_nightly_files(self):
        self.page()
        self.assertEqual(self.go("a"), 3, self.out())
        self.assertNotIn("nightly files", self.fake.calls)

    def test_a_failed_refresh_stops_without_checking_and_cannot_be_waived(self):
        self.rebuilding()
        self.add()
        self.fake.fail["nightly files"] = 1
        self.assertEqual(self.go("a"), 2, self.out())
        self.assertIn("did not write users/_hall.json.gz", self.out())
        self.assertNotIn("raw/someone", self.out())
        self.assertNotIn("published", self.fake.calls)
        self.assertNotIn("tests kill", self.fake.calls)
        with self.assertRaises(release.Refused):
            release_run.cmd_waive(self.work, "published", "skip it", say=self.sayfn)
        ok, why = self.ship_prod()
        self.assertFalse(ok)
        self.assertIn("published numbers", why)
        del self.fake.fail["nightly files"]
        self.assertEqual(self.go(), 3, self.out())
        self.assertEqual(self.fake.calls.count("nightly files"), 2)
        self.assertEqual(self.checks()["published"]["verdict"], "passed")

    def test_a_stop_during_the_refresh_runs_it_again(self):
        self.rebuilding()
        self.add()
        self.fake.crash = {"nightly files"}
        with self.assertRaises(Crash):
            self.go("a")
        self.assertEqual(self.go(), 3, self.out())
        self.assertEqual((self.fake.calls.count("nightly files"), self.fake.calls.count("published")), (2, 1))

    def test_the_second_try_after_running_out_of_time_does_not_refresh_again(self):
        self.rebuilding()
        self.add()
        self.fake.published_rcs = [3, 0]
        self.assertEqual(self.go("a"), 3, self.out())
        self.assertEqual((self.fake.calls.count("nightly files"), self.fake.calls.count("published")), (1, 2))

    def test_a_rolled_back_prod_marker_is_a_rebuild(self):
        self.markers["prod"] = {"parser_version": 1, "rolled_back": True}
        self.add()
        self.assertEqual(self.go("a"), 3, self.out())
        self.assertEqual(self.fake.published_args[0][0], "--all")

    def test_files_no_page_rule_lists_need_no_check(self):
        for k, files in enumerate(("dashboard.css", "site/whats-new/x.md", "docs/x.md", "infra/tests/test_x.py",
                                   "infra/slay_my_stats/x.py")):
            with self.subTest(files):
                self.assertEqual(release_run.page_rules([files]), [])
        self.add({"dashboard.css": "a{}\n", "docs/x.md": "x\n"})
        self.assertEqual(self.go("a"), 3, self.out())
        self.assertNotIn("published", self.fake.calls)
        self.assertIn("run: published numbers: not needed.", self.out())
        self.assertEqual(self.cont(), 0, self.out())

    def test_the_checks_own_code_picks_every_page_rule(self):
        import check_published  # noqa: F401
        from number_checks import registry
        every = sorted(registry.BRANCH_CODE)
        for path in ("tools/check_published.py", "tools/number_checks/page.py", "tools/number_checks/page_harness.js"):
            self.assertEqual(release_run.page_rules([path]), every, path)

    def test_a_failure_stops_the_run_and_cannot_be_waived(self):
        self.page()
        self.fake.published_rcs = [1]
        self.assertEqual(self.go("a"), 1, self.out())
        self.assertIn("gold_gained", self.out().splitlines()[-2] + self.out().splitlines()[-1])
        self.assertIn("tests kill", self.fake.calls)
        with self.assertRaisesRegex(release.Refused, "COULD NOT run"):
            release_run.cmd_waive(self.work, "published", "looks fine", say=self.sayfn)
        ok, why = self.ship_prod()
        self.assertFalse(ok)
        self.assertIn("published numbers", why)

    def ship_prod(self):
        """check_ship("prod") with everything else in order, so only the numbers can refuse."""
        tip = self.rel()["tip"]
        sh(self.work, "git", "push", "-q", "-f", "origin", f"{tip}:refs/heads/gamma")
        self.fake.intent("gamma", 0)
        record = release_run.record
        record(self.work, self.rel(), "tests", "passed", "", base=self.rel()["base"])
        note = Path(self.work) / "output" / "approval.md"
        note.parent.mkdir(exist_ok=True)
        note.write_text("x", encoding="utf-8")
        release_run.update(self.work, self.rel(),
                           lambda c: c.__setitem__("approval", {"tip": tip, "path": str(note)}))
        return release.check_ship(self.work, "prod", tip, tip[:7])

    def test_ship_prod_by_hand_with_no_saved_answer_is_refused(self):
        self.page()
        self.fake.fail["ship gamma"] = 1
        self.assertEqual(self.go("a"), 1, self.out())
        ok, why = self.ship_prod()
        self.assertFalse(ok)
        self.assertIn("no answer yet", why)

    def test_a_crashed_tool_is_unchecked_not_failed(self):
        self.page()
        self.fake.published_run = lambda args: (1, "Traceback: boom")
        self.assertEqual(self.go("a"), 2, self.out())
        self.assertEqual(self.checks()["published"]["verdict"], "unchecked")

    def test_could_not_judge_can_be_waived_and_leaves_the_suite_running(self):
        self.page()
        self.fake.published_rcs = [2]
        self.assertEqual(self.go("a"), 2, self.out())
        self.assertIn("release.py waive published", self.out())
        self.assertNotIn("tests kill", self.fake.calls)
        release_run.cmd_waive(self.work, "published", "AWS is down", say=self.sayfn)
        self.assertEqual(self.go(), 3, self.out())
        self.assertEqual(self.fake.calls.count("published"), 1)
        self.assertEqual(self.cont(), 0, self.out())

    def test_out_of_time_runs_again_after_the_suite(self):
        self.page()
        self.fake.published_rcs = [3, 0]
        self.assertEqual(self.go("a"), 3, self.out())
        self.assertEqual([x for x in self.fake.calls if x in ("published", "tests wait")],
                         ["published", "tests wait", "published"])
        self.assertEqual(self.checks()["published"]["verdict"], "passed")

    def test_out_of_time_twice_is_unchecked(self):
        self.page()
        self.fake.published_rcs = [3, 3]
        self.assertEqual(self.go("a"), 2, self.out())
        self.assertEqual(self.checks()["published"]["verdict"], "unchecked")
        release_run.cmd_waive(self.work, "published", "slow PC", say=self.sayfn)

    def test_an_unreadable_marker_is_unchecked_not_not_needed(self):
        self.page()
        self.markers["prod"] = None
        self.assertEqual(self.go("a"), 2, self.out())
        self.assertEqual(self.checks()["published"]["verdict"], "unchecked")
        self.assertNotIn("published numbers: not needed", self.out())
        self.markers["prod"] = {"parser_version": 1}
        self.assertEqual(self.go(), 3, self.out())

    def test_a_failed_gamma_rebuild_is_unchecked(self):
        self.inputs = {"parser_version": 2}   # gamma's marker is still the old one
        self.add()
        self.assertEqual(self.go("a"), 2, self.out())
        self.assertIn("Deploy gamma again", self.out())
        self.assertNotIn("published", self.fake.calls)
        self.markers["gamma"] = self.inputs
        self.assertEqual(self.go(), 3, self.out())
        self.assertEqual(self.fake.published_args[0][0], "--all")

    def test_stopped_and_started_again_runs_it_once_per_tip(self):
        for point in ("gamma:deploy", "published", "prod:deploy", "compare"):
            with self.subTest(point):
                self.fake.crash = {point}
                self.setUp()
                self.rebuilding()
                self.add()
                self.fake.crash = {point}
                done = 0
                for _ in range(3):
                    try:
                        done = self.go("a") if not self.rel() else self.go(confirm=None)
                        if done == 3:
                            self.cont()
                    except Crash:
                        continue
                    if self.rel()["state"] == "deployed" and release_run.settled(self.rel(), "prod"):
                        break
                self.assertEqual(self.go(), 0, self.out())
                # a stop inside the tool leaves no result, so that one run is repeated
                self.assertEqual(self.fake.calls.count("published"), 2 if point == "published" else 1)
                self.assertEqual(self.fake.calls.count("nightly"), 1)

    def test_a_nightly_that_will_not_start_is_one_line(self):
        self.rebuilding()
        self.fake.nightly_rc = 1
        self.approve()
        self.assertEqual(self.cont(), 0, self.out())
        self.assertIn("could not be started", self.out())
        self.assertNotIn("nightly_started", self.rel())

    def test_an_undo_release_is_checked_like_any_other(self):
        self.page()
        self.assertEqual((self.go("a"), self.cont()), (3, 0), self.out())
        self.assertEqual(release.cmd_undo(self.work, ["a"], say=self.sayfn), 0)
        del self.fake.calls[:]
        self.assertEqual(self.go(), 3, self.out())
        self.assertIn("published", self.fake.calls)

    def test_dry_run_has_the_line_and_runs_nothing(self):
        self.page()
        self.assertEqual(self.go("a"), 3, self.out())
        before, calls = self.state(), list(self.fake.calls)
        self.assertEqual(self.go(dry_run=True), 0)
        self.assertIn("published numbers check: done", self.out())
        self.assertEqual((self.state(), self.fake.calls), (before, calls))


class NumberGate(World):
    """A number release does not reach gamma without tools/number_check.py passed on its code and data inputs."""

    def setUp(self):
        super().setUp()
        self.number_patch.stop()
        self.inputs = {"parser_version": 2}   # prod's marker says 1: a rebuild

    def record(self, verdict="passed", tip=None):
        check = release_run.number_check
        check.record_path(self.work).write_text(json.dumps(
            {"digest": check.digest(self.work, tip or self.rel()["tip"], self.inputs), "verdict": verdict}),
            encoding="utf-8")

    def refused(self, why):
        self.assertNotEqual(self.go(), 3, self.out())
        self.assertIn(why, self.out())
        self.assertNotIn("ship gamma", self.fake.calls)

    def test_missing_failed_and_stale_records_are_refused_and_a_pass_ships(self):
        self.add()
        self.assertNotEqual(self.go("a"), 3, self.out())
        self.assertIn("no local number check is recorded", self.out())
        self.assertNotIn("ship gamma", self.fake.calls)
        self.record("failed")
        self.refused("number check FAILED")
        self.record(tip=sh(self.work, "git", "rev-parse", "origin/main"))   # other code
        self.refused("stale")
        self.record()
        self.inputs = {"parser_version": 3}   # other data inputs
        self.refused("stale")
        self.record()
        self.markers["gamma"] = self.inputs
        self.assertEqual(self.go(), 3, self.out())
        self.assertIn("ship gamma", self.fake.calls)

    def test_a_check_that_could_not_judge_stops_unchecked_until_a_person_waives_it(self):
        self.add()
        self.assertNotEqual(self.go("a"), 3, self.out())
        self.record("unchecked")
        self.markers["gamma"] = self.inputs
        self.assertEqual(self.go(), 2, self.out())
        self.assertNotIn("ship gamma", self.fake.calls)
        release_run.cmd_waive(self.work, "number", "read the output", say=self.sayfn)
        self.assertEqual(self.go(), 3, self.out())
        self.assertIn("ship gamma", self.fake.calls)

    def test_a_release_that_changes_no_numbers_needs_no_record(self):
        self.inputs = {"parser_version": 1}
        self.add()
        self.assertEqual(self.go("a"), 3, self.out())


class Upload(World):
    def test_missing_player_is_not_waited_on_and_leaves_the_suite_running(self):
        self.add({"run.py": "x = 1\n"})
        self.fake.upload_rcs = [3]
        self.assertEqual(self.go("a"), 2, self.out())
        self.assertEqual(self.slept, [])
        self.assertEqual(self.fake.calls.count("upload"), 1)
        self.assertEqual(self.rel()["checks"]["upload"]["verdict"], "unchecked")
        self.assertIn("upload_check.py --seed (needs AWS credentials), then python tools/release.py run",
                      self.out().splitlines()[-1])
        self.assertNotIn("tests kill", self.fake.calls)
        self.assertEqual(self.rel()["checks"]["tests"]["verdict"], "running")
        self.assertIn("The test suite is left to finish and the next run uses its result.", self.out())

    def test_unchecked_leaves_the_suite_running(self):
        self.add({"run.py": "x = 1\n"})
        self.fake.upload_rcs = [2, 2]
        self.assertEqual(self.go("a"), 2, self.out())
        self.assertNotIn("tests kill", self.fake.calls)
        self.assertEqual(self.rel()["checks"]["tests"]["verdict"], "running")
        self.assertIn("left to finish", self.out())

    def test_failed_stops_the_suite(self):
        self.add({"run.py": "x = 1\n"})
        self.fake.upload_rcs = [1]
        self.assertEqual(self.go("a"), 1, self.out())
        self.assertEqual(self.fake.calls[-2:], ["upload", "tests kill"])
        self.assertNotIn("tests", self.rel()["checks"])
        self.assertNotIn("left to finish", self.out())

    def test_infra_tests_alone_need_no_check(self):
        self.add({"infra/tests/test_x.py": "x = 1\n", "tools/x.py": "x = 1\n"})
        self.assertEqual(self.go("a"), 3, self.out())
        self.assertNotIn("upload", self.fake.calls)
        self.assertNotIn("cdk", self.fake.calls)

    def test_infra_tests_beside_the_lambda_still_need_it(self):
        self.add({"infra/tests/test_x.py": "x = 1\n", "infra/lambda/x.py": "x = 1\n"})
        self.assertEqual(self.go("a"), 3, self.out())
        self.assertIn("upload", self.fake.calls)
        self.assertIn("cdk", self.fake.calls)

    def test_needed_and_passed_with_one_retry(self):
        self.add({"run.py": "x = 1\n"})
        self.fake.upload_rcs = [2, 0]
        self.assertEqual(self.go("a"), 3, self.out())
        self.assertEqual(self.slept, [65])
        self.assertEqual(self.rel()["checks"]["upload"]["verdict"], "passed")

    def test_failed_cannot_be_waived(self):
        self.add({"run.py": "x = 1\n"})
        self.fake.upload_rcs = [1]
        self.assertEqual(self.go("a"), 1, self.out())
        with self.assertRaisesRegex(release.Refused, "COULD NOT"):
            release_run.cmd_waive(self.work, "upload", "r")

    def test_unchecked_then_waived(self):
        self.add({"run.py": "x = 1\n"})
        self.fake.upload_rcs = [2, 2]
        self.assertEqual(self.go("a"), 2, self.out())
        release_run.cmd_waive(self.work, "upload", "by hand", say=self.sayfn)
        self.assertEqual(self.go(), 3, self.out())
        c = self.rel()
        self.assertTrue(release_run.settled(c, "upload"))
        c["waivers"]["upload"]["tip"] = "0" * 40
        self.assertFalse(release_run.settled(c, "upload"))

    def test_check_ship_refuses_prod_without_file_or_proof(self):
        self.approve({"run.py": "x = 1\n"})
        tip = self.rel()["tip"]
        self.assertTrue(release.check_ship(self.work, "prod", tip, tip[:7])[0])
        with release.queue(self.work) as data:
            data["release"]["checks"]["upload"]["verdict"] = "unchecked"
        ok, why = release.check_ship(self.work, "prod", tip, tip[:7])
        self.assertFalse(ok)
        self.assertRegex(why, "upload check.*release.py run")
        Path(self.rel()["approval"]["path"]).unlink()
        with release.queue(self.work) as data:
            data["release"]["checks"]["upload"]["verdict"] = "passed"
        ok, why = release.check_ship(self.work, "prod", tip, tip[:7])
        self.assertFalse(ok)
        self.assertRegex(why, "no approval file.*release.py run")

    def test_approval_file_holds_no_property_values(self):
        self.approve({"infra/a.txt": "a"})
        text = Path(self.rel()["approval"]["path"]).read_text(encoding="utf-8")
        self.assertIn("[-] AWS::S3::Bucket Old OldAB12 destroy", text)
        self.assertIn("[+] Output Url Url9\n", text)
        self.assertNotIn(SECRET, text + self.out())
        self.assertIn("REMOVED [-] AWS::S3::Bucket", self.out())


class Resume(World):
    def crash_then_finish(self, point):
        self.add({"run.py": "x = 1\n"})
        self.fake.crash.add(point)
        names = ["a"]
        for _ in range(4):
            try:
                rc = self.go(*names)
                if rc == 3:
                    rc = self.cont()
                if rc == 0:
                    break
                self.fail(f"{point}: exit {rc}: {self.out()}")
            except Crash:
                names = []
                if self.rel().get("approval"):
                    try:
                        rc = self.cont()
                    except Crash:
                        continue
                    self.assertEqual(rc, 0, f"{point}: {self.out()}")
                    break
        self.assertFalse(self.fake.crash, f"{point} never reached")
        self.assertEqual(self.rel()["state"], "deployed")
        self.assertTrue(release_run.settled(self.rel(), "prod"), point)
        calls = self.fake.calls
        for once in ("merge", "intent local", "upload", "compare"):
            # a crash before the result was written down repeats that one program, and only that one
            self.assertEqual(calls.count(once), 2 if once == point and once != "merge" and once != "intent local" else 1,
                             f"{point}: {calls}")
        for stage in ("gamma", "prod"):
            ships = [c for c in calls if c.startswith(f"ship {stage}")]
            want = [f"ship {stage}"] + ([f"ship {stage} redeploy"] if point == f"{stage}:push" else [])
            self.assertEqual(ships, want, f"{point}: {calls}")
        self.assertEqual(release.intent_state(self.rel(), "prod", self.rel()["tip"]), "ok", point)

    def test_after_merge(self):
        self.crash_then_finish("merge")

    def test_after_intent_local(self):
        self.crash_then_finish("intent local")

    def test_after_upload(self):
        self.crash_then_finish("upload")

    def test_after_before_report(self):
        self.add()
        self.go("a")
        self.fake.crash.add("before")
        with self.assertRaises(Crash):
            self.cont()
        self.assertEqual(self.cont(), 0, self.out())
        self.assertEqual(self.fake.calls.count("ship prod"), 1)

    def test_after_compare(self):
        self.crash_then_finish("compare")

    def test_gamma_parts_push(self):
        self.crash_then_finish("gamma:push")

    def test_gamma_parts_deploy(self):
        self.crash_then_finish("gamma:deploy")

    def test_gamma_parts_record(self):
        self.crash_then_finish("gamma:record")

    def test_gamma_parts_intent(self):
        self.crash_then_finish("gamma:intent")

    def test_prod_parts_push(self):
        self.crash_then_finish("prod:push")

    def test_prod_parts_deploy(self):
        self.crash_then_finish("prod:deploy")
        self.assertEqual(self.fake.calls.count("before"), 1)

    def test_prod_parts_record(self):
        self.crash_then_finish("prod:record")
        self.assertEqual(self.fake.calls.count("before"), 1)

    def test_prod_parts_intent(self):
        self.crash_then_finish("prod:intent")
        self.assertEqual(self.fake.calls.count("before"), 1)


class Timeout(unittest.TestCase):
    def test_the_program_is_ended(self):
        rc, _ = release_run.Runner().run([sys.executable, "-c", "import time; time.sleep(60)"], ROOT, capture=True,
                                         timeout=1)
        self.assertEqual(rc, release_run.TIMED_OUT)


class Begun(unittest.TestCase):
    """Runner.begin with real programs."""

    def begin(self, code, *args):
        child = release_run.Runner().begin([sys.executable, "-c", code, *args], ROOT, None, timeout=60)
        self.addCleanup(child.kill)
        return child

    def test_kill_ends_the_program_and_its_reader(self):
        child = self.begin("import time; time.sleep(60)")
        child.kill()
        self.assertIsNotNone(child.proc.poll())
        self.assertFalse(child.thread.is_alive())

    def test_returns_before_the_program_ends_and_wait_gives_its_result(self):
        with tempfile.TemporaryDirectory() as d:
            gate = Path(d) / "go"
            child = self.begin("import os, sys, time\nwhile not os.path.exists(sys.argv[1]): time.sleep(0.05)\n"
                               "print('done'); sys.exit(3)", str(gate))
            self.assertIsNone(child.proc.poll())
            gate.write_text("")
            self.assertEqual(child.wait(), (3, "done\n"))


if __name__ == "__main__":
    unittest.main()
