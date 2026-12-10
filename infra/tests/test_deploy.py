"""The deploy's own guards: the ingest smoke check and the gamma-before-prod gate.

    infra\\.venv\\Scripts\\python.exe -m unittest discover infra/tests

tools/deploy.py answers an empty POST to the ingest URL (any status under 500 passes, a 5xx or
silence fails the deploy) and lets production take only the commit gamma last passed.
"""
import os
import io
import json
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(REPO / "tools")]

import deploy  # noqa: E402
from botocore.exceptions import ClientError  # noqa: E402


def serve(status):
    """A local server that answers every POST with this status; returns (url, stop)."""
    class H(BaseHTTPRequestHandler):
        def do_POST(self):
            self.rfile.read(int(self.headers.get("Content-Length", 0)))  # unread bodies reset the connection on Windows
            self.send_response(status)
            self.send_header("Content-Length", "0")
            self.end_headers()

        def log_message(self, *a):
            pass

    srv = HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return f"http://127.0.0.1:{srv.server_port}/", srv.shutdown


class SmokeTest(unittest.TestCase):
    def check(self, status):
        url, stop = serve(status)
        self.addCleanup(stop)
        return lambda: deploy.smoke_test_ingest(url)

    def test_passes_when_the_function_rejects_the_empty_request(self):
        for status in (200, 400, 401, 403, 429):
            with self.subTest(status=status):
                self.check(status)()

    def test_fails_on_a_server_error(self):
        # A Lambda that crashes on import answers 502 to everything.
        for status in (500, 502, 503):
            with self.subTest(status=status), self.assertRaisesRegex(deploy.DeployError, str(status)):
                self.check(status)()

    def test_fails_when_nothing_answers(self):
        url, stop = serve(401)
        stop()  # the port is closed by the time it is asked
        with self.assertRaises(deploy.DeployError):
            deploy.smoke_test_ingest(url)


class GammaGate(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.file = Path(tmp.name) / "slay-my-stats-gamma-ok"
        for target, new in (("_gamma_ok_file", lambda: self.file),):
            p = mock.patch.object(deploy, target, new)
            p.start()
            self.addCleanup(p.stop)
        p = mock.patch.dict(os.environ, {}, clear=False)
        p.start()
        self.addCleanup(p.stop)
        os.environ.pop("DEPLOY_SKIP_GAMMA", None)

    def head(self, sha, dirty=False):
        def fake_git(*args):
            if args[:1] == ("status",):
                return " M x" if dirty else ""
            return sha
        p = mock.patch.object(deploy, "git", fake_git)
        p.start()
        self.addCleanup(p.stop)

    def test_prod_stops_without_a_gamma_pass(self):
        self.head("a" * 40)
        with self.assertRaisesRegex(deploy.DeployError, "no pass recorded"):
            deploy.require_gamma_ok(None)

    def test_prod_takes_the_commit_gamma_passed(self):
        self.head("a" * 40)
        deploy.record_gamma_ok("a" * 40)
        deploy.require_gamma_ok(None)

    def test_prod_stops_on_a_newer_commit(self):
        self.head("a" * 40)
        deploy.record_gamma_ok("a" * 40)
        self.head("b" * 40)
        with self.assertRaisesRegex(deploy.DeployError, "last passed aaaaaaa"):
            deploy.require_gamma_ok(None)

    def test_a_dirty_tree_records_nothing(self):
        self.head("a" * 40, dirty=True)
        deploy.record_gamma_ok(None)  # a dirty tree has no commit to pass
        self.assertFalse(self.file.exists())

    def test_the_hotfix_override(self):
        self.head("a" * 40)
        os.environ["DEPLOY_SKIP_GAMMA"] = "1"
        deploy.require_gamma_ok(None)


class UiCheckGate(unittest.TestCase):
    """A gamma deploy runs the browser checks its changed files reach (tools/ui_checks.py); a failure stops it."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        (root / "local_data" / "users").mkdir(parents=True)
        (root / "local_data" / "users" / "_index.json.gz").write_bytes(b"")
        for target, new in (("LOCAL", root), ("SRC", root)):
            p = mock.patch.object(deploy, target, new)
            p.start()
            self.addCleanup(p.stop)
        for var in ("DEPLOY_SKIP_OVERFLOW", "DEPLOY_SKIP_POPUPS", "DEPLOY_SKIP_PARTNERS"):
            os.environ.pop(var, None)

    def run_check(self, changed, codes=None, stage="gamma", env=None):
        """Runs check_ui with fake results; returns (names of the checks run, what it printed)."""
        codes = codes or {}
        ran = []

        def fake_run(checks, **kw):
            ran.extend(c.name for c in checks)
            return [deploy.ui_checks.Result(c, codes.get(c.name, 0), f"FAIL {c.name} x\n" if codes.get(c.name) == 1 else "",
                                            "could not finish\n", 1.0) for c in checks]
        with mock.patch.object(deploy, "popup_files_changed", return_value=changed), \
             mock.patch.object(deploy.ui_checks, "run_checks", side_effect=fake_run), \
             mock.patch.dict(os.environ, env or {}), \
             mock.patch("sys.stdout", io.StringIO()) as printed:
            deploy.check_ui(stage, "a" * 40)
        return ran, printed.getvalue()

    def test_a_popup_script_runs_the_popup_check_and_the_smoke_check_only(self):
        ran, printed = self.run_check(["js/events-page.js"])
        self.assertEqual(set(ran), {"popups", "numbers", "bundle_smoke"})
        self.assertIn("events-page.js", printed)      # which file picked them
        self.assertIn("skipped:", printed)

    def test_a_shared_file_runs_every_check(self):
        self.assertEqual(len(self.run_check(["dashboard.css"])[0]), len(deploy.ui_checks.CHECKS))

    def test_runs_everything_when_the_change_cannot_be_told(self):
        self.assertEqual(len(self.run_check(None)[0]), len(deploy.ui_checks.CHECKS))

    def test_an_unmapped_file_runs_everything_and_says_so(self):
        ran, printed = self.run_check(["js/brand-new.js"])
        self.assertEqual(len(ran), len(deploy.ui_checks.CHECKS))
        self.assertIn("unmapped: js/brand-new.js (add it to tools/ui_checks.py)", printed)

    def test_skips_when_no_covered_file_changed_on_prod_and_on_the_override(self):
        self.assertEqual(self.run_check([])[0], [])
        self.assertEqual(self.run_check(["site/pages/about.html"])[0], [])
        self.assertEqual(self.run_check(["dashboard.css"], stage="prod")[0], [])

    def test_a_skip_variable_drops_its_group_only(self):
        ran, _ = self.run_check(["dashboard.css"], env={"DEPLOY_SKIP_POPUPS": "1"})
        self.assertNotIn("popups", ran)
        self.assertIn("overflow", ran)
        ran, _ = self.run_check(["dashboard.css"], env={"DEPLOY_SKIP_PARTNERS": "1"})
        self.assertFalse({"partners_sections", "table_clip"} & set(ran))
        ran, _ = self.run_check(["dashboard.css"], env={"DEPLOY_SKIP_OVERFLOW": "1"})
        self.assertEqual(set(ran), {"popups", "partners_sections", "table_clip"})

    def test_skips_without_local_profiles(self):
        (deploy.LOCAL / "local_data" / "users" / "_index.json.gz").unlink()
        self.assertEqual(self.run_check(["dashboard.css"])[0], [])

    def test_a_failure_stops_the_deploy_after_every_check_ran(self):
        with self.assertRaisesRegex(deploy.DeployError, "numbers"):
            self.run_check(["dashboard.css"], codes={"numbers": 1})

    def test_a_check_that_cannot_run_does_not_stop_the_deploy(self):
        _, printed = self.run_check(["dashboard.css"], codes={"popups": 2})
        self.assertIn("could not run", printed)

    def test_the_diff_lists_both_paths_of_a_rename(self):
        with mock.patch.object(deploy.subprocess, "run", return_value=mock.Mock(returncode=0, stdout="a.js\n")) as ran, \
             mock.patch.object(deploy, "_gamma_ok_file", return_value=Path(__file__)):
            deploy.popup_files_changed("b" * 40)
        self.assertIn("--no-renames", ran.call_args.args[0])


class UiSelection(unittest.TestCase):
    """tools/ui_checks.py: which checks a set of changed files needs."""
    select = staticmethod(deploy.ui_checks.select)

    def names(self, *files):
        return set(self.select(list(files)).picked)

    def test_a_shared_file_picks_every_check(self):
        every = {c.name for c in deploy.ui_checks.CHECKS}
        for f in ("dashboard.css", "site/players.css", "site/boot.js", "build_site.py", "js/data.js", "vendor/chart.umd.js",
                  "tools/serve_site.py", "tools/check_popups.py"):
            self.assertEqual(self.names(f), every, f)

    def test_a_mapped_file_picks_its_checks_and_a_script_adds_the_smoke_check(self):
        self.assertEqual(self.names("js/partners.js"), {"overflow", "numbers", "partners_sections", "table_clip", "bundle_smoke"})
        self.assertEqual(self.names("js/charts.js"), {"charts", "numbers", "cls_still", "bundle_smoke"})
        self.assertEqual(self.names("site/home-intro.html"), {"overflow", "layout_shift"})   # a page, not a script

    def test_a_check_script_picks_itself_only(self):
        self.assertEqual(self.names("tools/check_keyboard.py"), {"keyboard"})
        self.assertEqual(self.names("tools/check_cls.py"), {"cls_still"})
        self.assertEqual(self.names("tools/partners_pages.py", "tools/check_bundle_smoke.py"),
                         {"partners_sections", "table_clip", "bundle_smoke"})

    def test_a_file_with_no_browser_check_picks_nothing(self):
        for f in ("site/pages/about.html", "site/whats-new/2026-12-08-partners.html", "README.md", "infra/x.py", "tools/check_styles.py"):
            self.assertEqual(self.names(f), set(), f)
        self.assertEqual(self.names("site/feedback.js"), {"bundle_smoke"})   # a script: only the smoke check

    def test_an_unmapped_file_picks_everything_and_is_reported(self):
        sel = self.select(["js/not-listed-anywhere.js"])
        self.assertEqual(set(sel.picked), {c.name for c in deploy.ui_checks.CHECKS})
        self.assertEqual(sel.unmapped, [("js/not-listed-anywhere.js", False)])
        self.assertIn("unmapped: js/not-listed-anywhere.js (add it to tools/ui_checks.py)", deploy.ui_checks.describe(sel))
        self.assertTrue(all(d for _, d in self.select(["js/run-help.js"]).unmapped))   # untraced on purpose

    def test_an_unknown_diff_picks_everything(self):
        self.assertEqual(set(self.select(None).picked), {c.name for c in deploy.ui_checks.CHECKS})

    def test_every_tracked_ui_file_is_in_a_list(self):
        """A new stylesheet, page or script must be put in tools/ui_checks.py (a check's row, SHARED, NO_UI or UNMAPPED_ON_PURPOSE)."""
        out = deploy.subprocess.run(["git", "ls-files"], cwd=REPO, capture_output=True, text=True, encoding="utf-8").stdout
        uc = deploy.ui_checks
        gaps = []
        for f in out.splitlines():
            if not uc.matches(f, uc.UI_LOOKING) or f.startswith(("infra/", "output/", "docs/", "local_data/")):
                continue
            listed = (uc.matches(f, uc.SHARED) or uc.matches(f, uc.NO_UI) or uc.matches(f, uc.UNMAPPED_ON_PURPOSE)
                      or any(uc.matches(f, c.globs) for c in uc.CHECKS))
            if not listed:
                gaps.append(f)
        self.assertEqual(gaps, [], "add these to tools/ui_checks.py")

    def test_every_check_script_exists_and_every_glob_names_a_real_file(self):
        uc = deploy.ui_checks
        tracked = set(deploy.subprocess.run(["git", "ls-files"], cwd=REPO, capture_output=True, text=True, encoding="utf-8").stdout.splitlines())
        for c in uc.CHECKS + (uc.CLS_FULL,):
            self.assertTrue((REPO / c.own).is_file(), c.own)
            for g in c.globs:
                self.assertTrue(any(uc.matches(f, (g,)) for f in tracked) or (REPO / g).exists(), f"{c.name}: {g} matches nothing")

    def test_the_smoke_check_watches_the_profile_before_its_first_load(self):
        """A listener added after open_profile's goto misses errors thrown while the page loads."""
        src = (REPO / "tools" / "check_bundle_smoke.py").read_text(encoding="utf-8")
        self.assertIn("on_page=lambda pg: watch(pg, bag)", src)
        self.assertIn("on_page(page)", (REPO / "tools" / "check_overflow.py").read_text(encoding="utf-8").split("page.goto")[0].split("def open_profile")[1])
    def test_check_names_and_weights(self):
        names = [c.name for c in deploy.ui_checks.CHECKS]
        self.assertEqual(len(names), len(set(names)))
        self.assertEqual({c.name: c.weight for c in deploy.ui_checks.CHECKS}["popups"], 3)


class UiRunner(unittest.TestCase):
    """The parallel runner, with fake check scripts."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        (self.root / "tools").mkdir()
        self.log = self.root / "log.txt"
        body = ("import sys, time, os\n"
                "log = {log!r}\n"
                "open(log, 'a').write('start %s %f\\n' % (sys.argv[0][-9:], time.time()))\n"
                "{code}\n"
                "open(log, 'a').write('end %s %f\\n' % (sys.argv[0][-9:], time.time()))\n"
                "sys.exit({exit})\n")
        scripts = {"ok.py": ("time.sleep(0.5); print('check_ok: clean')", 0),
                   "bad.py": ("print('FAIL page broke'); print('check_bad: 1 failed')", 1),
                   "two.py": ("sys.stderr.write('no browser\\n')", 2),
                   "hang.py": ("import subprocess; subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)']); time.sleep(60)", 0)}
        for name, (code, exit_) in scripts.items():
            (self.root / "tools" / name).write_text(body.format(log=str(self.log), code=code, exit=exit_), encoding="utf-8")

    def run_checks(self, specs, cap=4, timeouts=None):
        checks = [deploy.ui_checks.Check(n, s, weight=w, usual_s=1) for n, s, w in specs]
        return deploy.ui_checks.run_checks(checks, env=dict(os.environ), cwd=self.root, cap=cap, timeouts=timeouts)

    def test_every_check_finishes_and_a_failure_does_not_cancel_the_rest(self):
        res = self.run_checks([("bad", "bad.py", 1), ("ok", "ok.py", 1), ("two", "two.py", 1)])
        self.assertEqual([r.status for r in res], ["FAILED", "ok", "could not run"])
        buf = io.StringIO()
        failed, unrun = deploy.ui_checks.report(res, out=buf)
        self.assertEqual((failed, unrun), (["bad"], ["two"]))
        text = buf.getvalue()
        self.assertLess(text.index("-- bad"), text.index("-- ok"))      # table order, not finish order
        self.assertIn("FAIL page broke", text)
        self.assertIn("no browser", text)

    def test_the_slot_cap_limits_how_many_run_at_once(self):
        """Each fake check marks itself running, then waits (up to 20 s) until two are running at once, so the peak
        is reached however loaded the machine is; a third check starting while two still run would show as 3."""
        running = self.root / "running"
        running.mkdir()
        gate = ("import os, sys, time\n"
                f"d = {str(running)!r}\n"
                "mine = os.path.join(d, str(os.getpid()))\n"
                "open(mine, 'w').close()\n"
                "peak = len(os.listdir(d))\n"
                "end = time.time() + 20\n"
                "while len(os.listdir(d)) < 2 and time.time() < end:\n"
                "    time.sleep(0.02)\n"
                "peak = max(peak, len(os.listdir(d)))\n"
                "time.sleep(0.3)\n"          # hold the slot, so an over-cap start would see 3
                f"open(os.path.join({str(self.root)!r}, 'peaks.txt'), 'a').write(str(peak) + '\\n')\n"
                "os.remove(mine)\n")
        (self.root / "tools" / "gate.py").write_text(gate, encoding="utf-8")
        res = self.run_checks([(f"gate{i}", "gate.py", 1) for i in range(4)], cap=2)
        self.assertEqual([r.code for r in res], [0, 0, 0, 0])
        peaks = [int(x) for x in (self.root / "peaks.txt").read_text().split()]
        self.assertEqual(max(peaks), 2)      # two ran together (each waited for the other)
    def test_a_heavy_check_takes_its_slots(self):
        self.run_checks([("heavy", "ok.py", 3), ("light", "ok.py", 2)], cap=4)   # 3 + 2 > 4: one after the other
        lines = self.log.read_text().splitlines()
        self.assertEqual([l.split()[0] for l in lines], ["start", "end", "start", "end"])

    def test_a_timeout_kills_the_whole_process_tree_and_counts_as_could_not_run(self):
        started = __import__("time").time()
        res = self.run_checks([("hang", "hang.py", 1), ("ok", "ok.py", 1)], timeouts={"hang": 3})
        self.assertLess(__import__("time").time() - started, 30)
        self.assertTrue(res[0].timed_out)
        self.assertEqual(res[0].status, "could not run")
        self.assertEqual(res[1].status, "ok")
        buf = io.StringIO()
        _, unrun = deploy.ui_checks.report(res, out=buf)
        self.assertEqual(unrun, ["hang"])
        self.assertIn("COULD NOT RUN", buf.getvalue())

class FeedbackTableGuard(unittest.TestCase):
    """The table's stack deploys only by --feedback-table; a push stops while its file differs."""
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.file = Path(tmp.name) / "slay-my-stats-feedback-ok"
        self.calls, self.diff, self.dirty, self.head = [], "", "", "a" * 40
        def fake_git(*args):
            self.calls.append(("git", *args))
            return {"diff": self.diff, "status": self.dirty}.get(args[0], self.head)
        def fake_run(args, **kw):
            self.calls.append(tuple(args))
            out = self.cdk_diff if args[1] == "diff" else ""
            return deploy.subprocess.CompletedProcess(args, 0, out, "")
        self.cdk_diff = "There were no differences"
        for target, new in (("_feedback_ok_file", lambda: self.file), ("git", fake_git), ("run", fake_run)):
            p = mock.patch.object(deploy, target, new)
            p.start()
            self.addCleanup(p.stop)
        p = mock.patch.dict(os.environ, {}, clear=False)
        p.start()
        self.addCleanup(p.stop)
        os.environ.pop("DEPLOY_YES", None)

    def test_a_push_stops_with_no_table_deploy_recorded(self):
        with self.assertRaisesRegex(deploy.DeployError, "--feedback-table"):
            deploy.require_feedback_table(None)

    def test_a_push_goes_ahead_while_the_file_matches(self):
        self.file.write_text("c" * 40)
        deploy.require_feedback_table(None)
        self.assertIn(("git", "diff", "--name-only", "c" * 40, "--", deploy.FEEDBACK_STACK_FILE), self.calls)

    def test_a_push_stops_once_the_file_changed(self):
        self.file.write_text("c" * 40)
        self.diff = deploy.FEEDBACK_STACK_FILE
        with self.assertRaisesRegex(deploy.DeployError, r"changed since .*(ccccccc)"):
            deploy.require_feedback_table(None)

    def test_an_unchanged_table_records_the_commit_without_deploying(self):
        deploy.deploy_feedback_table()
        self.assertEqual(self.file.read_text(), "a" * 40)
        self.assertFalse([c for c in self.calls if c[:2] == ("cdk", "deploy")])

    def test_a_change_is_asked_about_and_deploys_only_the_table(self):
        self.cdk_diff = "[+] AWS::DynamoDB::GlobalTable"
        with mock.patch.object(deploy, "ask", return_value=True):
            deploy.deploy_feedback_table()
        self.assertIn(("cdk", "deploy", deploy.FEEDBACK_STACK, "--exclusively", "--require-approval", "never"), self.calls)
        self.assertEqual(self.file.read_text(), "a" * 40)

    def test_a_declined_change_deploys_and_records_nothing(self):
        self.cdk_diff = "[+] AWS::DynamoDB::GlobalTable"
        os.environ["DEPLOY_YES"] = "1"  # gamma's skip does not reach the table
        with mock.patch.object(deploy, "ask", return_value=False), self.assertRaises(deploy.DeployError):
            deploy.deploy_feedback_table()
        self.assertFalse(self.file.exists())

    def test_an_uncommitted_file_records_nothing(self):
        self.dirty = " M " + deploy.FEEDBACK_STACK_FILE
        deploy.deploy_feedback_table()
        self.assertFalse(self.file.exists())


class ProfileRebuildGuard(unittest.TestCase):
    def setUp(self):
        self.inputs = {"parser_version": 7, "derivation": 3, "known_ids_sha256": "new"}
        self.s3 = mock.Mock()
        mocks = (
            mock.patch("boto3.client", return_value=self.s3),
            mock.patch.object(deploy, "profile_rebuild_inputs", return_value=self.inputs),
            mock.patch.object(deploy, "run"),
        )
        for patcher in mocks:
            patcher.start()
            self.addCleanup(patcher.stop)

    def marker(self, previous):
        self.s3.get_object.return_value = {"Body": io.BytesIO(json.dumps(previous).encode()), "ETag": '"old"'}

    def test_matches_skip_this_stage(self):
        self.marker(self.inputs)
        deploy.rebuild_held_runs("gamma")
        deploy.run.assert_not_called()
        self.s3.get_object.assert_called_once_with(Bucket=deploy.DATA_BUCKETS["gamma"], Key=deploy.PROFILE_REBUILD_KEY)
        self.s3.put_object.assert_not_called()

    def test_each_input_change_rebuilds_before_recording(self):
        for changed in ({"parser_version": 6}, {"known_ids_sha256": "old"}):
            with self.subTest(changed=changed):
                self.marker({**self.inputs, **changed})
                deploy.run.reset_mock()
                deploy.rebuild_held_runs("prod")
                args = [call.args[0] for call in deploy.run.call_args_list]
                self.assertEqual([Path(arg[1]).name for arg in args], ["rebuild_profiles.py", "rebuild_stats.py"])
                self.assertIn("--strict", args[0])
                self.assertTrue(all(arg[-1] == deploy.DATA_BUCKETS["prod"] for arg in args))
                self.s3.put_object.assert_called_with(Bucket=deploy.DATA_BUCKETS["prod"], Key=deploy.PROFILE_REBUILD_KEY,
                                                        Body=json.dumps(self.inputs).encode(), ContentType="application/json",
                                                        IfMatch='"old"')

    def test_a_changed_log_reading_alone_re_reads_stored_logs_without_a_raw_reparse(self):
        self.marker({**self.inputs, "derivation": 2})
        deploy.rebuild_held_runs("prod")
        args = [call.args[0] for call in deploy.run.call_args_list]
        self.assertEqual([(Path(arg[1]).name, arg[2]) for arg in args],
                         [("rebuild_profiles.py", "--measured"), ("rebuild_stats.py", "--bucket")])
        self.assertIn("--all", args[0])
        self.assertNotIn("--strict", args[0])
        self.assertTrue(all(arg[-1] == deploy.DATA_BUCKETS["prod"] for arg in args))
        self.s3.put_object.assert_called_with(Bucket=deploy.DATA_BUCKETS["prod"], Key=deploy.PROFILE_REBUILD_KEY,
                                                Body=json.dumps(self.inputs).encode(), ContentType="application/json",
                                                IfMatch='"old"')

    def test_a_marker_from_before_the_log_reading_was_versioned_rebuilds(self):
        old = {k: v for k, v in self.inputs.items() if k != "derivation"}
        self.marker(old)
        deploy.rebuild_held_runs("gamma")
        self.assertEqual(deploy.run.call_count, 2)

    def test_a_log_reading_with_another_changed_input_does_both_passes(self):
        self.marker({**self.inputs, "derivation": 2, "parser_version": 6})
        deploy.rebuild_held_runs("gamma")
        self.assertEqual([Path(c.args[0][1]).name + c.args[0][2] for c in deploy.run.call_args_list],
                         ["rebuild_profiles.py--all", "rebuild_profiles.py--measured", "rebuild_stats.py--bucket"])

    def test_the_other_inputs_do_not_pay_for_the_log_pass(self):
        self.marker({**self.inputs, "parser_version": 6})
        deploy.rebuild_held_runs("gamma")
        self.assertEqual(deploy.run.call_count, 2)

    def test_a_failed_log_pass_saves_no_marker(self):
        self.marker({**self.inputs, "derivation": 2})
        deploy.run.side_effect = [deploy.DeployError("log pass failed"), None]
        with self.assertRaises(deploy.DeployError):
            deploy.rebuild_held_runs("gamma")
        self.s3.put_object.assert_not_called()

    def test_a_failed_backfill_fails_the_deploy_and_saves_no_marker(self):
        self.marker({**self.inputs, "derivation": 2})
        deploy.run.side_effect = deploy.DeployError("a run could not be read")
        with self.assertRaises(deploy.DeployError):
            deploy.rebuild_held_runs("gamma")
        self.s3.put_object.assert_not_called()

    def test_a_failed_backfill_stamps_no_gamma_ok_and_main_returns_non_zero(self):
        self.marker({**self.inputs, "derivation": 2})
        deploy.run.side_effect = deploy.DeployError("a run could not be read")
        stamped = mock.Mock()
        patches = [mock.patch.object(deploy, name) for name in (
            "check_site_pages", "require_feedback_table", "deploy_infra", "smoke_test_ingest",
            "ingest_function_url", "deploy_site", "smoke_test_site", "report_timings")]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        with mock.patch.object(deploy, "record_gamma_ok", stamped),                 mock.patch.object(deploy, "use_stage", return_value="gamma"),                 mock.patch.object(deploy, "use_ref", return_value="a" * 40),                 mock.patch.object(deploy, "deploy_lock"),                 mock.patch.object(sys, "argv", ["deploy.py"]):
            self.assertEqual(deploy.main(), 1)
        stamped.assert_not_called()

    def main_with_rebuild(self):
        """deploy.main() with everything but the rebuild mocked: (exit code, the Gamma OK stamp)."""
        stamped = mock.Mock()
        patches = [mock.patch.object(deploy, name) for name in (
            "check_site_pages", "require_feedback_table", "deploy_infra", "smoke_test_ingest",
            "ingest_function_url", "deploy_site", "smoke_test_site", "report_timings")]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        with mock.patch.object(deploy, "record_gamma_ok", stamped),                 mock.patch.object(deploy, "use_stage", return_value="gamma"),                 mock.patch.object(deploy, "use_ref", return_value="a" * 40),                 mock.patch.object(deploy, "deploy_lock"),                 mock.patch.object(sys, "argv", ["deploy.py"]):
            return deploy.main(), stamped

    def test_an_unreadable_marker_fails_the_deploy_and_stamps_nothing(self):
        self.s3.get_object.side_effect = ClientError({"Error": {"Code": "AccessDenied"}}, "GetObject")
        code, stamped = self.main_with_rebuild()
        self.assertEqual(code, 1)
        stamped.assert_not_called()
        self.s3.put_object.assert_not_called()

    def test_a_failed_raw_reparse_with_a_log_pass_pending_fails_the_deploy_and_stamps_nothing(self):
        self.marker({**self.inputs, "derivation": 2, "parser_version": 6})
        deploy.run.side_effect = deploy.DeployError("strict reparse failed")
        code, stamped = self.main_with_rebuild()
        self.assertEqual(code, 1)
        self.assertEqual(deploy.run.call_count, 1)  # the log pass never started
        stamped.assert_not_called()
        self.s3.put_object.assert_not_called()

    def test_a_failed_raw_reparse_with_no_log_pass_pending_still_only_warns(self):
        self.marker({**self.inputs, "parser_version": 6})
        deploy.run.side_effect = deploy.DeployError("strict reparse failed")
        code, stamped = self.main_with_rebuild()
        self.assertEqual(code, 0)
        self.s3.put_object.assert_not_called()

    def test_a_backfill_that_was_required_but_could_not_be_worked_out_fails_the_deploy(self):
        # the inputs cannot be read, so whether the log pass is owed is unknown: not certified
        with mock.patch.object(deploy, "profile_rebuild_inputs", side_effect=deploy.DeployError("no PARSER_VERSION")):
            code, stamped = self.main_with_rebuild()
        self.assertEqual(code, 1)
        deploy.run.assert_not_called()
        stamped.assert_not_called()
        self.s3.put_object.assert_not_called()

    def test_missing_marker_initializes_after_success(self):
        self.s3.get_object.side_effect = ClientError({"Error": {"Code": "NoSuchKey"}}, "GetObject")
        deploy.rebuild_held_runs("gamma")
        self.assertEqual(deploy.run.call_count, 3)  # a missing marker has no log reading to compare
        self.assertEqual(self.s3.put_object.call_args.kwargs["IfNoneMatch"], "*")

    def test_failed_rebuild_saves_no_marker(self):
        self.marker({**self.inputs, "parser_version": 6})
        deploy.run.side_effect = [None, deploy.DeployError("stats recount failed")]
        deploy.rebuild_held_runs("gamma")
        self.s3.put_object.assert_not_called()


class ArtDeploy(unittest.TestCase):
    def setUp(self):
        self.s3 = mock.Mock()
        self.bucket = deploy.DATA_BUCKETS["gamma"]
        self.key = "card_final/example.webp"
        self.art = {self.key: "abc"}
        self.real_check_art = deploy.check_art
        patcher = mock.patch.object(deploy, "check_art")  # tested on its own below
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_art_differing_from_the_manifest_stops_the_deploy(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "tools").mkdir()
            (root / "tools" / "art_manifest.json").write_text(
                json.dumps({"files": {"ui_icons/map/marked_x.png": "0" * 64}}))
            with mock.patch.object(deploy, "LOCAL", root), mock.patch.object(deploy, "SRC", root):
                with self.assertRaisesRegex(deploy.DeployError, "missing: ui_icons/map/marked_x.png"):
                    self.real_check_art()

    def test_first_deploy_seeds_from_existing_s3_objects(self):
        self.s3.get_object.side_effect = ClientError({"Error": {"Code": "NoSuchKey"}}, "GetObject")
        self.s3.get_paginator.return_value.paginate.return_value = [
            {"Contents": [{"Key": self.key, "ETag": '"abc"'}, {"Key": "index.html", "ETag": '"extra"'}]},
        ]
        self.s3.put_object.return_value = {"ETag": '"baseline"'}
        self.assertEqual(deploy.read_art_manifest(self.s3, self.bucket, self.art), (self.art, '"baseline"'))
        self.assertEqual(json.loads(self.s3.put_object.call_args.kwargs["Body"]), self.art)
        self.assertEqual(self.s3.put_object.call_args.kwargs["IfNoneMatch"], "*")

    def test_existing_manifest_skips_remote_art_listing(self):
        self.s3.get_object.return_value = {"Body": io.BytesIO(json.dumps(self.art).encode()), "ETag": '"art"'}
        self.assertEqual(deploy.read_art_manifest(self.s3, self.bucket, self.art), (self.art, '"art"'))
        self.s3.get_paginator.assert_not_called()
        self.s3.put_object.assert_not_called()

    def test_same_size_art_edit_changes_digest(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(deploy, "LOCAL", Path(tmp)), \
                mock.patch.object(deploy, "ART_DIRS", ["card_final"]):
            path = Path(tmp) / self.key
            path.parent.mkdir()
            path.write_bytes(b"one")
            first = deploy.art_digests()
            path.write_bytes(b"two")
            self.assertNotEqual(first[self.key], deploy.art_digests()[self.key])

    def test_art_manifest_advances_after_invalidation(self):
        self.s3.get_object.return_value = {"Body": io.BytesIO(b'{}'), "ETag": '"old"'}
        self.s3.put_object.return_value = {"ETag": '"new"'}
        calls = mock.Mock()
        with mock.patch("boto3.client", return_value=self.s3), mock.patch.object(deploy, "run"), \
                mock.patch.object(deploy, "art_digests", return_value=self.art), \
                mock.patch.object(deploy, "upload_changed_dist", return_value=[]), \
                mock.patch.object(deploy, "upload_art_object", calls.upload), \
                mock.patch.object(deploy, "invalidate", calls.invalidate):
            self.s3.attach_mock(calls, "deploy")
            deploy.deploy_site("prod")
        self.assertEqual([entry[0] for entry in self.s3.mock_calls],
                         ["get_object", "deploy.upload", "deploy.invalidate", "put_object"])
        calls.invalidate.assert_called_once_with(["/" + self.key])
        self.assertEqual(self.s3.put_object.call_args.kwargs["IfMatch"], '"old"')

    def _deploy_site(self, stage, dist):
        self.s3.get_object.return_value = {"Body": io.BytesIO(b'{}'), "ETag": '"old"'}
        self.s3.put_object.return_value = {"ETag": '"new"'}
        invalidate = mock.Mock()
        with mock.patch("boto3.client", return_value=self.s3), mock.patch.object(deploy, "run"),                 mock.patch.object(deploy, "art_digests", return_value=self.art),                 mock.patch.object(deploy, "upload_changed_dist", return_value=dist),                 mock.patch.object(deploy, "upload_art_object"),                 mock.patch.object(deploy, "invalidate", invalidate):
            deploy.deploy_site(stage)
        return invalidate

    def test_gamma_never_invalidates_but_records_art(self):
        invalidate = self._deploy_site("gamma", ["index.html"])
        invalidate.assert_not_called()
        self.assertEqual(self.s3.put_object.call_args.kwargs["IfMatch"], '"old"')

    def test_hashed_files_are_not_invalidated(self):
        invalidate = self._deploy_site("prod", ["app.3fa91c20ab.js", "dashboard.0123456789.css", "index.html"])
        invalidate.assert_called_once_with(["/" + self.key, "/index.html"])


if __name__ == "__main__":
    unittest.main()
