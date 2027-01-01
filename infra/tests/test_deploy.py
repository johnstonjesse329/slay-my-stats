"""The deploy's own guards: the ingest smoke check and the gamma-before-prod gate.

    infra\\.venv\\Scripts\\python.exe -m unittest discover infra/tests

tools/deploy.py answers an empty POST to the ingest URL (any status under 500 passes, a 5xx or
silence fails the deploy) and lets production take only the commit gamma last passed.
"""
import contextlib
import hashlib
import os
import shutil
import subprocess
import io
import json
import re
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
    def stop():
        srv.shutdown()
        srv.server_close()   # shutdown alone leaves the port listening, so a connect waits out the 30 s timeout
    return f"http://127.0.0.1:{srv.server_port}/", stop


_PATCHES, _BEFORE, _REAL = [], {}, []


def real_passes():
    found = {}
    for p in ("*-ok", "*-ui-base", "*-validated"):
        for f in _REAL[0].glob("slay-my-stats-" + p):
            try:
                found[f.name] = f.read_bytes()
            except FileNotFoundError:
                pass   # another session's deploy removed it just now
    return found


def guarded(fn, path):
    def run(*a, **kw):
        if path().resolve().parent == _REAL[0]:
            raise AssertionError(f"{fn.__name__} would write to the real git folder")
        return fn(*a, **kw)
    return run


def setUpModule():
    """No test may touch the real git directory: its pass files gate real deploys."""
    _REAL.append(deploy._git_common().resolve())
    _BEFORE.update(real_passes())
    tmp = tempfile.TemporaryDirectory()
    unittest.addModuleCleanup(tmp.cleanup)
    _PATCHES.append(mock.patch.object(deploy, "_git_common", lambda: Path(tmp.name)))
    for name, path in (("record_stage_ok", "_gamma_ok_file"), ("clear_stage_ok", "_gamma_ok_file"),
                       ("record_validated", "_validated_file"), ("record_ui_baseline", "_ui_baseline_file")):
        _PATCHES.append(mock.patch.object(
            deploy, name, guarded(getattr(deploy, name), lambda p=path: getattr(deploy, p)())))
    for p in _PATCHES:
        p.start()


def tearDownModule():
    while _PATCHES:
        _PATCHES.pop().stop()
    for name, data in real_passes().items():
        if data == _BEFORE.get(name):
            continue
        for sha in re.findall(rb"\b[0-9a-f]{40}\b", data):   # another session only writes real commits
            if subprocess.run(["git", "cat-file", "-e", sha.decode() + "^{commit}"], cwd=_REAL[0],
                              capture_output=True).returncode:
                raise AssertionError(f"a test wrote a made-up commit to the real {name}")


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
        real = deploy.urllib.request.urlopen
        # The real connect to the closed port is still made; only the 30 s patience is cut to 2 s.
        with mock.patch.object(deploy.urllib.request, "urlopen",
                               lambda req, timeout: real(req, timeout=2)), \
                self.assertRaises(deploy.DeployError):
            deploy.smoke_test_ingest(url)


class SmokeSession(unittest.TestCase):
    """The gamma smoke test signs in as the upload check's account when one is configured."""

    def signed_in_as(self, **extra):
        config = {"gammaAllowedSteamIds": ["first-id", "check-id"], "gammaSessionSecret": "k", **extra}
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "infra").mkdir()
            (Path(tmp) / "infra" / "cdk.context.json").write_text(json.dumps(config))
            done = mock.Mock(returncode=0, stdout="")
            with mock.patch.object(deploy, "LOCAL", Path(tmp)), \
                    mock.patch.object(deploy, "STACK_NAME", deploy.STAGES["gamma"][2]), \
                    mock.patch.object(deploy.subprocess, "run", return_value=done) as run, \
                    contextlib.redirect_stdout(io.StringIO()):
                deploy.smoke_test_site()
        return run.call_args.kwargs["env"]["SMS_SMOKE_COOKIE"].split(".")[0]

    def test_upload_check_account_when_configured_else_the_first(self):
        self.assertEqual(self.signed_in_as(gammaUploadCheckSteamId="check-id"), "check-id")
        self.assertEqual(self.signed_in_as(), "first-id")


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

    def ui_diff_base(self):
        """The commit the next browser checks would diff from, or None."""
        with mock.patch.object(deploy.subprocess, "run", return_value=mock.Mock(returncode=0, stdout="")) as ran:
            if deploy.popup_files_changed("f" * 40) is None:
                return None
        return ran.call_args.args[0][4]

    def rollback_to(self, sha):
        with mock.patch.object(sys, "argv", ["deploy.py", "--rollback"]):
            deploy.record_gamma_ok(sha)

    def test_a_rollback_passes_the_prod_gate_but_keeps_the_browser_check_base(self):
        self.head("b" * 40)
        deploy.record_gamma_ok("a" * 40)
        self.rollback_to("b" * 40)
        deploy.require_gamma_ok(None)
        self.assertEqual(self.ui_diff_base(), "a" * 40)
        self.rollback_to("c" * 40)
        self.assertEqual(self.ui_diff_base(), "a" * 40)
        deploy.record_gamma_ok("d" * 40)
        self.assertEqual(self.ui_diff_base(), "d" * 40)

    def test_a_rollback_keeps_a_pass_recorded_before_the_second_stamp_existed(self):
        self.file.write_text("a" * 40, encoding="utf-8")
        self.rollback_to("b" * 40)
        self.assertEqual(self.ui_diff_base(), "a" * 40)

    def test_a_rollback_with_no_earlier_pass_leaves_the_base_unknown(self):
        self.rollback_to("b" * 40)
        self.assertIsNone(self.ui_diff_base())

    def test_a_dirty_tree_records_nothing(self):
        self.head("a" * 40, dirty=True)
        deploy.record_gamma_ok(None)  # a dirty tree has no commit to pass
        self.assertFalse(self.file.exists())

    def test_the_hotfix_override(self):
        self.head("a" * 40)
        with mock.patch.dict(os.environ, {"DEPLOY_SKIP_GAMMA": "1"}):
            deploy.require_gamma_ok(None)


class StageOk(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        p = mock.patch.object(deploy, "_git_common", lambda: self.dir)
        p.start()
        self.addCleanup(p.stop)

    def test_prod_records_and_a_new_deploy_removes_it(self):
        deploy.record_stage_ok("prod", "a" * 40)
        f = self.dir / "slay-my-stats-prod-ok"
        self.assertEqual(f.read_text(encoding="utf-8"), "a" * 40)
        deploy.record_stage_ok("gamma", "b" * 40)
        deploy.clear_stage_ok("prod")
        self.assertFalse(f.exists())
        self.assertTrue((self.dir / "slay-my-stats-gamma-ok").exists())

    def test_a_file_vanishing_under_real_passes_is_tolerated(self):
        (self.dir / "slay-my-stats-gamma-ok").write_text("a" * 40, encoding="utf-8")
        with mock.patch.dict(globals(), _REAL=[self.dir]), \
                mock.patch.object(Path, "read_bytes", side_effect=FileNotFoundError):
            self.assertEqual(real_passes(), {})

    def test_clearing_gamma_keeps_the_browser_check_base(self):
        (self.dir / "slay-my-stats-gamma-ok").write_text("a" * 40, encoding="utf-8")
        deploy.clear_stage_ok("gamma")
        self.assertFalse((self.dir / "slay-my-stats-gamma-ok").exists())
        self.assertEqual((self.dir / "slay-my-stats-gamma-ui-base").read_text(encoding="utf-8"), "a" * 40)


class CdkRedaction(unittest.TestCase):
    SECRET = "made-up-session-value-0123456789"

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        (self.dir / "infra").mkdir()
        (self.dir / "infra" / "cdk.context.json").write_text(json.dumps(
            {"gammaSessionSecret": self.SECRET, "shortKey": "abc", "name": "not-a-secret-long-value"}), encoding="utf-8")

    def test_only_long_values_of_secret_looking_keys(self):
        self.assertEqual(deploy.context_secrets(self.dir / "infra" / "cdk.context.json"), [self.SECRET])

    def test_streamed_cdk_output_is_redacted_before_printing_and_returning(self):
        line = f"print('{self.SECRET}')\n"
        proc = mock.Mock(stdout=iter([line]), args=["cdk"])
        proc.wait.return_value = 0
        out = io.StringIO()
        with mock.patch.object(deploy, "SRC", self.dir), mock.patch.object(deploy, "LOCAL", self.dir), \
                mock.patch.object(deploy.shutil, "which", return_value="cdk"), \
                mock.patch.object(deploy.subprocess, "Popen", return_value=proc), mock.patch("sys.stdout", out):
            result = deploy.run(["cdk", "diff", "S"], cwd=self.dir, stream=True)
        self.assertEqual(result.stdout, "print('***')\n")
        self.assertIn("***", out.getvalue())
        self.assertNotIn(self.SECRET, out.getvalue())


class UiCheckGate(unittest.TestCase):
    """A gamma deploy runs the browser jobs its changed files reach (tools/ui_checks.py); a failure stops it."""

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
        env = mock.patch.dict(os.environ, {}, clear=False)   # the pops below are undone after each test
        env.start()
        self.addCleanup(env.stop)
        for var in ("DEPLOY_SKIP_OVERFLOW", "DEPLOY_SKIP_POPUPS", "DEPLOY_SKIP_PARTNERS"):
            os.environ.pop(var, None)

    def run_check(self, changed, codes=None, stage="gamma", env=None):
        """Runs check_ui with fake results; returns (the jobs run, what it printed)."""
        codes = codes or {}
        ran = []

        def fake_run(jobs, **kw):
            ran.extend(jobs)
            return [deploy.ui_checks.Result(j, codes.get(j.check.name, 0),
                                            f"FAIL {j.check.name} x\n" if codes.get(j.check.name) == 1 else "",
                                            "could not finish\n", 1.0) for j in jobs]
        with mock.patch.object(deploy, "popup_files_changed", return_value=changed), \
             mock.patch.object(deploy.ui_checks, "run_checks", side_effect=fake_run), \
             mock.patch.dict(os.environ, env or {}), \
             mock.patch("sys.stdout", io.StringIO()) as printed:
            deploy.check_ui(stage, "a" * 40)
        return ran, printed.getvalue()

    def names(self, *a, **kw):
        ran, printed = self.run_check(*a, **kw)
        return {j.check.name for j in ran}

    def test_a_page_script_runs_only_the_checks_that_visit_its_pages(self):
        ran, printed = self.run_check(["js/relics-page.js"])
        names = {j.check.name for j in ran}
        self.assertIn("popups", names)
        self.assertIn("bundle_smoke", names)
        self.assertNotIn("keyboard", names)
        self.assertNotIn("table_clip", names)
        self.assertIn("relics-page.js", printed)      # which file picked them
        self.assertIn("skipped:", printed)

    def test_a_shared_file_runs_every_check(self):
        self.assertEqual(self.names(["dashboard.css"]), {c.name for c in deploy.ui_checks.CHECKS})

    def test_runs_everything_when_the_change_cannot_be_told(self):
        self.assertEqual(self.names(None), {c.name for c in deploy.ui_checks.CHECKS})

    def test_a_rollback_runs_no_browser_checks(self):
        with mock.patch.object(sys, "argv", ["deploy.py", "--rollback"]):
            ran, printed = self.run_check(None)
            with mock.patch("sys.stdout", io.StringIO()):
                self.assertIs(deploy.check_ui("gamma", "a" * 40), False)
        self.assertEqual(ran, [])
        self.assertEqual(len(printed.splitlines()), 1)
        self.assertIn("rollback", printed)

    def test_an_unmapped_file_runs_everything_and_says_so(self):
        ran, printed = self.run_check(["js/brand-new.js"])
        self.assertEqual({j.check.name for j in ran}, {c.name for c in deploy.ui_checks.CHECKS})
        self.assertIn("unmapped: js/brand-new.js (add it to tools/ui_checks.py)", printed)

    def test_skips_when_no_covered_file_changed_on_prod_and_on_the_override(self):
        self.assertEqual(self.names([]), set())
        self.assertEqual(self.names(["site/pages/about.html"]), set())
        self.assertEqual(self.names(["dashboard.css"], stage="prod"), set())

    def test_a_skip_variable_drops_its_group_only(self):
        ran = self.names(["dashboard.css"], env={"DEPLOY_SKIP_POPUPS": "1"})
        self.assertNotIn("popups", ran)
        self.assertIn("overflow", ran)
        ran = self.names(["dashboard.css"], env={"DEPLOY_SKIP_PARTNERS": "1"})
        self.assertFalse({"partners_sections", "table_clip"} & ran)
        ran = self.names(["dashboard.css"], env={"DEPLOY_SKIP_OVERFLOW": "1"})
        self.assertEqual(ran, {"popups", "partners_sections", "table_clip"})

    def test_skips_without_local_profiles(self):
        (deploy.LOCAL / "local_data" / "users" / "_index.json.gz").unlink()
        self.assertEqual(self.names(["dashboard.css"]), set())

    def test_a_failure_stops_the_deploy_after_every_job_ran(self):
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


class UiSkipBaseline(unittest.TestCase):
    """The browser checks are skipped only when the stage has a clean pass on an ancestor and nothing the
    build reads changed since (real git repo, real baseline file)."""

    def git(self, *args):
        return subprocess.run(["git", *args], cwd=self.repo, check=True, capture_output=True, text=True).stdout.strip()

    def commit(self, files=None, delete=(), move=()):
        for rel, text in (files or {}).items():
            f = self.repo / rel
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_text(text, encoding="utf-8")
        for rel in delete:
            (self.repo / rel).unlink()
        for old, new in move:
            (self.repo / new).parent.mkdir(parents=True, exist_ok=True)
            (self.repo / old).rename(self.repo / new)
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "c")
        return self.git("rev-parse", "HEAD")

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.repo = Path(tmp.name) / "repo"
        self.repo.mkdir()
        self.git("init", "-q")
        self.git("config", "user.email", "t@example.com")
        self.git("config", "user.name", "t")
        self.git("config", "commit.gpgsign", "false")
        self.base = self.commit({"site/x.html": "x", "js/a.js": "a", "docs/d.md": "d", "infra/lambda/h.py": "h"})
        self.baseline_file = Path(tmp.name) / "ui-baseline"
        p = mock.patch.object(deploy, "_ui_baseline_file", return_value=self.baseline_file)
        p.start()
        self.addCleanup(p.stop)
        deploy.record_ui_baseline("gamma", self.base, "fp1")

    def decide(self, commit, fp="fp1", stage="gamma"):
        return deploy.ui_skip_decision(stage, commit, fp, repo=self.repo)

    def test_only_allowlisted_paths_skip(self):
        c = self.commit({"infra/lambda/h.py": "h2", "docs/new.md": "n", "README.md": "r", "tools/test_x.py": "t",
                         "site/pages/README.md": "m"})
        skip, why = self.decide(c)
        self.assertTrue(skip, why)
        self.assertEqual(why, f"ui checks skipped: only Lambda/doc/test files changed since {self.base[:7]} (5 files); "
                              "borrowed inputs unchanged")

    def test_an_unchanged_commit_skips(self):
        self.assertTrue(self.decide(self.base)[0])

    def test_a_js_change_runs(self):
        skip, why = self.decide(self.commit({"js/a.js": "b"}))
        self.assertFalse(skip)
        self.assertIn("js/a.js", why)

    def test_a_move_out_of_site_runs_under_both_names(self):
        skip, why = self.decide(self.commit(move=[("site/x.html", "docs/x.html")]))
        self.assertFalse(skip)
        self.assertIn("site/x.html", why)

    def test_a_deleted_site_file_runs(self):
        self.assertFalse(self.decide(self.commit(delete=["site/x.html"]))[0])

    def test_a_non_test_tool_runs(self):
        self.assertFalse(self.decide(self.commit({"tools/build_x.py": "1"}))[0])

    def test_mixed_runs(self):
        self.assertFalse(self.decide(self.commit({"docs/d.md": "2", "dashboard.css": "c"}))[0])

    def test_a_type_change_runs(self):
        (self.repo / "docs" / "d.md").unlink()
        try:
            os.symlink("../site/x.html", self.repo / "docs" / "d.md")
        except (OSError, NotImplementedError):
            self.skipTest("no symlinks here")
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "t")
        self.assertFalse(self.decide(self.git("rev-parse", "HEAD"))[0])

    def test_no_baseline_runs(self):
        self.baseline_file.unlink()
        skip, why = self.decide(self.base)
        self.assertFalse(skip)
        self.assertIn("no UI-check pass", why)

    def test_the_baseline_is_per_stage(self):
        self.assertFalse(self.decide(self.base, stage="prod")[0])

    def test_a_baseline_that_is_not_an_ancestor_runs(self):
        self.git("checkout", "-q", "-b", "other", self.base)
        other = self.commit({"docs/o.md": "o"})
        self.git("checkout", "-q", "-")
        main = self.commit({"docs/m.md": "m"})
        deploy.record_ui_baseline("gamma", other, "fp1")
        skip, why = self.decide(main)
        self.assertFalse(skip)
        self.assertIn("not an ancestor", why)

    def test_an_unknown_baseline_commit_runs(self):
        deploy.record_ui_baseline("gamma", "f" * 40, "fp1")
        self.assertFalse(self.decide(self.base)[0])

    def test_changed_borrowed_inputs_run(self):
        skip, why = self.decide(self.commit({"docs/m.md": "m"}), fp="fp2")
        self.assertFalse(skip)
        self.assertIn("borrowed inputs", why)

    def test_no_fingerprint_or_commit_runs(self):
        self.assertFalse(self.decide(self.base, fp=None)[0])
        self.assertFalse(self.decide(None)[0])

    def test_fingerprint_follows_the_ignored_inputs(self):
        local = self.repo / "local"
        local.mkdir()
        (local / "game_builds").mkdir()
        (local / "game_builds" / "v1.json").write_text("{}", encoding="utf-8")
        (local / "card_data.json").write_text("1", encoding="utf-8")
        # a local clone whose ignore file names them, as the main checkout's does
        main = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, main, True)
        subprocess.run(["git", "init", "-q"], cwd=main, check=True)
        (main / ".gitignore").write_text("card_data.json\n", encoding="utf-8")
        (main / "card_data.json").write_text("1", encoding="utf-8")
        (main / "game_builds").mkdir()
        (main / "game_builds" / "v1.json").write_text("{}", encoding="utf-8")
        a = deploy.borrowed_fingerprint(main, manifest=main / "none.json")
        self.assertEqual(a, deploy.borrowed_fingerprint(main, manifest=main / "none.json"))
        (main / "card_data.json").write_text("2", encoding="utf-8")
        self.assertNotEqual(a, deploy.borrowed_fingerprint(main, manifest=main / "none.json"))
        b = deploy.borrowed_fingerprint(main, manifest=main / "none.json")
        (main / "game_builds" / "v2.json").write_text("{}", encoding="utf-8")
        self.assertNotEqual(b, deploy.borrowed_fingerprint(main, manifest=main / "none.json"))


class UiBaselineWiring(unittest.TestCase):
    """validate_site records a baseline only after a clean pass of the selected checks, never after a skip."""
    SHA = "b" * 40

    def run_validate(self, decision, check_result):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        with mock.patch.object(deploy, "check_data_inputs"), mock.patch.object(deploy, "run", fake_build), \
             mock.patch.object(deploy, "SRC", Path(tmp.name)), \
             mock.patch.object(deploy, "borrowed_fingerprint", return_value="fp"), \
             mock.patch.object(deploy, "ui_skip_decision", return_value=decision), \
             mock.patch.object(deploy, "check_ui", return_value=check_result) as ui, \
             mock.patch.object(deploy, "record_ui_baseline") as rec, \
             mock.patch("sys.stdout", io.StringIO()) as out:
            deploy.validate_site("gamma", self.SHA)
        return ui, rec, out.getvalue()

    def test_a_skip_runs_nothing_and_records_nothing(self):
        ui, rec, out = self.run_validate((True, "ui checks skipped: only Lambda/doc/test files changed since abc1234 (1 files); borrowed inputs unchanged"), True)
        ui.assert_not_called()
        rec.assert_not_called()
        self.assertIn("ui checks skipped: only Lambda/doc/test files", out)

    def test_a_rollback_goes_straight_to_check_ui_and_records_nothing(self):
        with mock.patch.object(sys, "argv", ["deploy.py", "--rollback"]):
            ui, rec, out = self.run_validate((False, "x"), False)
        ui.assert_called_once()
        rec.assert_not_called()
        self.assertNotIn("ui checks run", out)

    def test_a_full_pass_records_the_baseline(self):
        ui, rec, out = self.run_validate((False, "no UI-check pass recorded for gamma"), True)
        ui.assert_called_once()
        rec.assert_called_once_with("gamma", self.SHA, "fp")
        self.assertIn("ui checks run: no UI-check pass recorded", out)

    def test_a_partial_run_records_nothing(self):
        _, rec, _ = self.run_validate((False, "x"), False)
        rec.assert_not_called()

    def test_the_real_baseline_file_keeps_one_line_per_stage(self):
        with tempfile.TemporaryDirectory() as t, mock.patch.object(deploy, "_ui_baseline_file", return_value=Path(t) / "b"):
            deploy.record_ui_baseline("gamma", "1" * 40, "f1")
            deploy.record_ui_baseline("prod", "2" * 40, "f2")
            deploy.record_ui_baseline("gamma", "3" * 40, "f3")
            self.assertEqual(deploy.read_ui_baseline("gamma"), ("3" * 40, "f3"))
            self.assertEqual(deploy.read_ui_baseline("prod"), ("2" * 40, "f2"))


class UiProofReuse(unittest.TestCase):
    """A browser job that passed on identical content is not run again; every difference runs it."""
    KEY = {"tree": "t1", "borrowed": "b1", "users": "u1", "env": "e1"}
    CHANGED = ["js/relics-page.js"]

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        (self.root / "local_data" / "users").mkdir(parents=True)
        (self.root / "local_data" / "users" / "_index.json.gz").write_bytes(b"")
        self.store = self.root / "proof.json"
        self.key = dict(self.KEY)
        for target, new in (("LOCAL", self.root), ("SRC", self.root),
                            ("_proof_file", lambda: self.store),
                            ("ui_inputs_key", lambda commit: (dict(self.key), "")),
                            ("_tree_files", lambda tree: {"dashboard.css": tree}),
                            ("ui_proof_key", self.proof_key)):
            p = mock.patch.object(deploy, target, new)
            p.start()
            self.addCleanup(p.stop)
        env = mock.patch.dict(os.environ, {}, clear=False)
        env.start()
        self.addCleanup(env.stop)
        for var in ("DEPLOY_SKIP_OVERFLOW", "DEPLOY_SKIP_POPUPS", "DEPLOY_SKIP_PARTNERS"):
            os.environ.pop(var, None)

    def proof_key(self, commit, inputs):
        if not inputs or not inputs[0]:
            return None, "no key", False
        if inputs[0] != self.key:
            return None, "the inputs changed since the export was made", True
        return dict(self.key), "", False

    def check(self, changed=None, codes=None, env=None, during=None, inputs=None):
        """(check_ui's result, labels of the jobs run, output)."""
        ran = []
        inputs = inputs or (dict(self.key), "")

        def fake_run(jobs, **kw):
            ran.extend(j.label for j in jobs)
            if during:
                during()
            return [deploy.ui_checks.Result(j, (codes or {}).get(j.check.name, 0), "", "x\n", 1.0) for j in jobs]
        with mock.patch.object(deploy, "popup_files_changed", return_value=changed or self.CHANGED), \
             mock.patch.object(deploy.ui_checks, "run_checks", side_effect=fake_run), \
             mock.patch.dict(os.environ, env or {}), mock.patch("sys.stdout", io.StringIO()) as out:
            result = deploy.check_ui("gamma", "a" * 40, inputs=inputs)
        return result, ran, out.getvalue()

    def test_identical_content_runs_nothing_and_counts_as_a_pass(self):
        first = self.check()[1]
        self.assertTrue(first)
        result, ran, out = self.check()
        self.assertEqual((result, ran), (True, []))
        self.assertIn(f"reused {len(first)} UI job pass(es)", out)

    def test_every_difference_runs(self):
        first = self.check()[1]
        for part, words in deploy._PROOF_PARTS:
            self.key = {**self.KEY, part: "other"}
            self.store.unlink()
            self.key = dict(self.KEY)
            self.check()
            self.key["tree" if part == "files" else part] = "other"
            _, ran, out = self.check()
            self.assertEqual(ran, first, part)
            self.assertIn(words, out)

    def test_a_job_with_other_pages_or_sizes_runs(self):
        self.check()
        passes = json.loads(self.store.read_text(encoding="utf-8"))["passes"]
        for x in passes:
            x["job"] = x["job"] + ["--pages", "other"]
        self.store.write_text(json.dumps({"passes": passes}), encoding="utf-8")
        self.assertEqual(len(self.check()[1]), len(passes))

    def test_only_the_missing_jobs_run_and_a_failure_is_not_recorded(self):
        with self.assertRaises(deploy.DeployError):
            self.check(codes={"popups": 1})
        result, ran, _ = self.check()
        self.assertEqual(result, True)
        self.assertEqual({x.split("[")[0] for x in ran}, {"popups"})

    def test_could_not_run_is_not_recorded(self):
        self.assertFalse(self.check(codes={"popups": 2})[0])
        self.assertEqual({x.split("[")[0] for x in self.check()[1]}, {"popups"})

    def test_a_skip_switch_records_nothing_and_never_counts_as_a_full_pass(self):
        self.assertFalse(self.check(env={"DEPLOY_SKIP_POPUPS": "1"})[0])
        self.assertFalse(self.store.exists())
        self.check()
        result, ran, _ = self.check(env={"DEPLOY_SKIP_POPUPS": "1"})
        self.assertEqual((result, ran), (False, []))

    def test_inputs_changing_during_the_run_record_nothing(self):
        result, _, out = self.check(during=lambda: self.key.update(users="u2"))
        self.assertFalse(result)   # so the UI baseline stays
        self.assertFalse(self.store.exists())
        self.assertIn("no pass is recorded", out)

    def test_inputs_changed_since_the_export_reuse_and_record_nothing(self):
        first = self.check()[1]
        stored = self.store.read_text(encoding="utf-8")
        result, ran, _ = self.check(inputs=({**self.KEY, "borrowed": "before"}, ""))
        self.assertEqual((result, ran), (False, first))
        self.assertEqual(self.store.read_text(encoding="utf-8"), stored)

    def test_a_change_during_a_partly_reused_run_is_not_a_pass(self):
        self.check(["js/relics-page.js"], codes={"popups": 2})
        result, ran, _ = self.check(during=lambda: self.key.update(tree="t2"))
        self.assertEqual({x.split("[")[0] for x in ran}, {"popups"})
        self.assertFalse(result)

    def test_a_pass_older_than_seven_days_runs_again(self):
        with mock.patch.object(deploy.time, "time", return_value=1_000_000.0):
            first = self.check()[1]
        with mock.patch.object(deploy.time, "time", return_value=1_000_000.0 + 6 * 86400):
            self.assertEqual(self.check()[1], [])
        with mock.patch.object(deploy.time, "time", return_value=1_000_000.0 + 8 * 86400):
            _, ran, out = self.check()
        self.assertEqual(ran, first)
        self.assertIn("older than 7 days", out)

    def test_an_unreadable_store_runs_everything_and_is_replaced(self):
        first = self.check()[1]
        for damaged in ("{", '{"passes": 3}', "[]"):
            self.store.write_text(damaged, encoding="utf-8")
            _, ran, out = self.check()
            self.assertEqual(ran, first)
            self.assertIn("unreadable", out)
        self.assertEqual(self.check()[1], [])

    def test_the_store_is_bounded_and_leaves_no_temp_file(self):
        with mock.patch.object(deploy, "UI_PROOF_MAX", 3):
            self.check(["dashboard.css"])
        self.assertEqual(len(deploy.read_ui_proofs()), 3)
        self.assertEqual(list(self.root.glob("*.tmp")), [])


class UiProofKey(unittest.TestCase):
    """What a recorded pass is keyed by."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.users = self.root / "local_data" / "users"
        self.users.mkdir(parents=True)
        (self.users / "a").write_text("1", encoding="utf-8")
        for target, new in (("LOCAL", self.root), ("SRC", self.root), ("git", lambda *a, **k: "tree1"),
                            ("borrowed_fingerprint", lambda *a, **k: "b1")):
            p = mock.patch.object(deploy, target, new)
            p.start()
            self.addCleanup(p.stop)
        p = mock.patch.object(deploy.importlib.metadata, "version", return_value="1.0")
        p.start()
        self.addCleanup(p.stop)

    def test_the_profiles_count_by_content(self):
        a = deploy.ui_inputs_key("c")[0]
        self.assertEqual((a["tree"], a["borrowed"]), ("tree1", "b1"))
        (self.users / "a").write_text("2", encoding="utf-8")
        self.assertNotEqual(a["users"], deploy.ui_inputs_key("c")[0]["users"])

    def test_doubt_gives_no_key(self):
        self.assertIsNone(deploy.ui_inputs_key(None)[0])
        with mock.patch.object(deploy, "borrowed_fingerprint", return_value=None):
            self.assertIsNone(deploy.ui_inputs_key("c")[0])
        with mock.patch.object(deploy, "git", return_value=""):
            self.assertIsNone(deploy.ui_inputs_key("c")[0])
        inputs = deploy.ui_inputs_key("c")
        self.assertTrue(deploy.ui_proof_key("c", inputs)[0])
        self.assertIsNone(deploy.ui_proof_key("c", None)[0])
        with mock.patch.object(deploy.importlib.metadata, "version", side_effect=LookupError("playwright")):
            self.assertIsNone(deploy.ui_proof_key("c", inputs)[0])
        (self.root / ".git").write_text("gitdir: x", encoding="utf-8")
        self.assertIsNone(deploy.ui_proof_key("c", inputs)[0])

    def test_a_folder_that_cannot_be_listed_or_followed_gives_no_key(self):
        def unlistable(top, onerror=None, **kw):
            onerror(PermissionError("denied"))
            return iter(())
        with mock.patch.object(deploy.os, "walk", unlistable):
            self.assertIsNone(deploy.ui_inputs_key("c")[0])
        (self.users / "sub").mkdir()
        with mock.patch.object(deploy.os.path, "islink", lambda p: str(p).endswith("sub")):
            self.assertIsNone(deploy.ui_inputs_key("c")[0])

    def test_the_cutoffs_fetch_time_does_not_count(self):
        f = self.root / "fight_demand.json"
        f.write_text('{"cuts": 1, "fetched": {"at": "x"}}', encoding="utf-8")
        a = deploy._input_digest(f)
        f.write_text('{"cuts": 1, "fetched": {"at": "y"}}', encoding="utf-8")
        self.assertEqual(a, deploy._input_digest(f))
        f.write_text('{"cuts": 2, "fetched": {"at": "y"}}', encoding="utf-8")
        self.assertNotEqual(a, deploy._input_digest(f))


class UiBaselineRecordedByCheckUi(unittest.TestCase):
    """check_ui's return value: True after a clean pass of the selected jobs only."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        (root / "local_data" / "users").mkdir(parents=True)
        (root / "local_data" / "users" / "_index.json.gz").write_bytes(b"")
        for target in ("LOCAL", "SRC"):
            p = mock.patch.object(deploy, target, root)
            p.start()
            self.addCleanup(p.stop)
        env = mock.patch.dict(os.environ, {}, clear=False)   # the pops below are undone after each test
        env.start()
        self.addCleanup(env.stop)
        for var in ("DEPLOY_SKIP_OVERFLOW", "DEPLOY_SKIP_POPUPS", "DEPLOY_SKIP_PARTNERS"):
            os.environ.pop(var, None)

    def check(self, changed, code=0, env=None):
        def fake_run(jobs, **kw):
            return [deploy.ui_checks.Result(j, code, "", "could not finish\n", 1.0) for j in jobs]
        with mock.patch.object(deploy, "popup_files_changed", return_value=changed), \
             mock.patch.object(deploy.ui_checks, "run_checks", side_effect=fake_run), \
             mock.patch.dict(os.environ, env or {}), mock.patch("sys.stdout", io.StringIO()):
            return deploy.check_ui("gamma", "a" * 40)

    def test_a_selected_subset_passing_counts(self):
        self.assertIs(self.check(["js/relics-page.js"]), True)

    def test_a_skipped_group_does_not(self):
        self.assertFalse(self.check(["dashboard.css"], env={"DEPLOY_SKIP_POPUPS": "1"}))

    def test_an_unrun_check_does_not(self):
        self.assertFalse(self.check(["dashboard.css"], code=2))

    def test_nothing_to_run_does_not(self):
        self.assertFalse(self.check([]))

    def test_a_failure_raises(self):
        with self.assertRaises(deploy.DeployError):
            self.check(["dashboard.css"], code=1)


class UiSelection(unittest.TestCase):
    """tools/ui_checks.py: which checks, on which pages, a set of changed files needs."""
    uc = deploy.ui_checks

    def names(self, *files):
        return set(self.uc.select(list(files)).picked)

    def test_a_shared_file_picks_every_check_on_every_page(self):
        every = {c.name for c in self.uc.CHECKS}
        for f in ("dashboard.css", "site/players.css", "site/boot.js", "build_site.py", "js/data.js", "js/render-helpers.js",
                  "vendor/chart.umd.js", "tools/serve_site.py", "tools/preview_server.py"):
            sel = self.uc.select([f])
            self.assertEqual(set(sel.picked), every, f)
            self.assertTrue(all(p is None for p in sel.pages.values()), f)

    def test_a_mapped_file_picks_the_checks_that_visit_its_pages_and_only_those_pages(self):
        sel = self.uc.select(["js/partners.js"])
        self.assertEqual(set(sel.picked), {"numbers", "partners_sections", "table_clip", "bundle_smoke"})
        self.assertEqual(sel.pages["numbers"], ("partners",))
        self.assertEqual(set(self.names("js/relics-page.js")) & {"overflow", "numbers", "popups", "polish"},
                         {"overflow", "numbers", "popups"})   # polish never opens Relics
        self.assertEqual(self.names("site/home-intro.html"), {"layout_shift", "nav_overlap", "bundle_smoke"})   # a page, not a script
        self.assertEqual(self.names("site/tips.js"), {"bundle_smoke"})   # the only check that opens /tips

    def test_a_page_used_by_more_than_one_renderer_selects_every_page_it_serves(self):
        """js/op-board.js draws the Overview's OP tiles (update.js calls renderOpBoard) as well as /op-runs."""
        self.assertIn("renderOpBoard", (REPO / "js" / "update.js").read_text(encoding="utf-8"))
        pages = self.uc.FILE_PAGES["js/op-board.js"]
        self.assertIn("overview", pages)
        self.assertIn("op-runs", pages)
        self.assertIn("daily_only", self.names("js/op-board.js"))     # visits only the Overview

    def test_what_prices_shop_relics_is_in_the_gate_and_on_every_page(self):
        for name in ("shop_prices_seed.py", "shop_balance.py", "relic_prices.json", "card_shop.json"):
            self.assertIn(name, deploy.TEST_FILES)
            self.assertIn(name, self.uc.SHARED)

    def test_no_check_script_is_in_shared(self):
        bad = [p for p in self.uc.SHARED if p.startswith("tools/check_")]
        self.assertEqual(bad, [], "a check script in SHARED runs every check on every edit; rely on import tracking "
                                  "(importers_of) and put shared helpers in a module like tools/preview_server.py")

    def test_a_check_script_change_picks_only_itself_and_its_importers(self):
        self.assertEqual(self.names("tools/check_popups.py"), {"popups"})
        ov = self.names("tools/check_overflow.py")
        self.assertIn("overflow", ov)
        self.assertTrue({"numbers", "cls_still", "layout_shift", "polish", "popups", "bundle_smoke"} <= ov, ov)
        self.assertFalse({"keyboard"} & ov, ov)
        self.assertEqual(self.names("tools/preview_server.py"), {c.name for c in self.uc.CHECKS})

    def test_a_tools_module_imported_by_a_check_picks_that_check_without_being_mapped(self):
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "check_fake.py").write_text("from helper_a import x\n", encoding="utf-8")
            (Path(d) / "helper_a.py").write_text("import helper_b\n", encoding="utf-8")
            (Path(d) / "helper_b.py").write_text("", encoding="utf-8")
            table = (self.uc.Check("fake", "check_fake.py"),)
            with mock.patch.object(self.uc, "_TOOLS", Path(d)), mock.patch.object(self.uc, "_IMPORTERS", {}):
                self.assertEqual(set(self.uc.select(["tools/helper_b.py"], table).picked), {"fake"})
                self.assertEqual(self.uc.select(["tools/helper_b.py"], table).pages["fake"], None)

    def test_a_check_script_picks_itself_whole(self):
        sel = self.uc.select(["tools/check_keyboard.py"])
        self.assertEqual((set(sel.picked), sel.pages["keyboard"]), ({"keyboard"}, None))
        self.assertEqual(self.names("tools/check_cls.py"), {"cls_still"})
        self.assertEqual(self.names("tools/partners_pages.py", "tools/check_bundle_smoke.py"),
                         {"partners_sections", "table_clip", "bundle_smoke"})

    def test_a_file_with_no_browser_check_picks_nothing(self):
        for f in ("site/pages/about.html", "site/whats-new/2026-12-08-partners.html", "README.md", "infra/x.py", "tools/check_styles.py"):
            self.assertEqual(self.names(f), set(), f)
        self.assertEqual(self.names("site/feedback.js"), {"bundle_smoke"})   # a script: only the smoke check

    def test_an_unmapped_file_fans_out_to_every_check_and_page_and_is_reported(self):
        sel = self.uc.select(["js/not-listed-anywhere.js"])
        self.assertEqual(set(sel.picked), {c.name for c in self.uc.CHECKS})
        self.assertTrue(all(p is None for p in sel.pages.values()))
        self.assertEqual(sel.unmapped, [("js/not-listed-anywhere.js", False)])
        self.assertIn("unmapped: js/not-listed-anywhere.js (add it to tools/ui_checks.py)", self.uc.describe(sel))
        with mock.patch.object(self.uc, "UNMAPPED_ON_PURPOSE", ("js/untraced.js",)):
            self.assertTrue(self.uc.select(["js/untraced.js"]).unmapped[0][1])   # untraced on purpose

    def test_an_unknown_diff_picks_everything(self):
        sel = self.uc.select(None)
        self.assertEqual(set(sel.picked), {c.name for c in self.uc.CHECKS})
        self.assertTrue(all(p is None for p in sel.pages.values()))

    def test_every_tracked_ui_file_is_in_a_list(self):
        """A new stylesheet, page or script must be put in tools/ui_checks.py (FILE_PAGES, SHARED, NO_UI or UNMAPPED_ON_PURPOSE)."""
        out = deploy.subprocess.run(["git", "ls-files"], cwd=REPO, capture_output=True, text=True, encoding="utf-8").stdout
        uc = self.uc
        gaps = [f for f in out.splitlines()
                if uc.matches(f, uc.UI_LOOKING) and not f.startswith(("infra/", "output/", "docs/", "local_data/"))
                and not (uc.matches(f, uc.SHARED) or uc.matches(f, uc.NO_UI) or uc.matches(f, uc.UNMAPPED_ON_PURPOSE)
                         or uc.pages_of(f) is not None)]
        self.assertEqual(gaps, [], "add these to tools/ui_checks.py")

    def test_the_table_names_real_scripts_files_pages_and_arguments(self):
        uc = self.uc
        tracked = set(deploy.subprocess.run(["git", "ls-files"], cwd=REPO, capture_output=True, text=True, encoding="utf-8").stdout.splitlines())
        for c in uc.CHECKS + (uc.CLS_FULL,):
            self.assertTrue((REPO / c.own).is_file(), c.own)
            self.assertTrue(set(c.pages) <= set(uc.PAGES), c.name)
            for f in c.own_files:
                self.assertIn(f, tracked)
        for f, pages in uc.FILE_PAGES.items():
            self.assertIn(f, tracked)
            self.assertTrue(set(pages) <= set(uc.PAGES), f)
        import check_numbers, check_overflow, check_cls
        by = {c.name: c for c in uc.CHECKS}
        # overflow and cls_still leave out 1600x790@1.25 (popups and 1920x1080 cover it); the scripts keep it by default
        omitted = {"1600x790@1.25"}
        self.assertEqual(set(by["overflow"].sizes), set(check_overflow.DEFAULT_SIZES.split(",")) - omitted)
        self.assertEqual(",".join(by["numbers"].sizes), check_numbers.DEFAULT_SIZES)
        self.assertEqual(set(by["cls_still"].sizes), set(check_cls.STILL_SIZES.split(",")) - omitted)
        for page in by["overflow"].pages:      # every page token the table sends is one the script knows
            self.assertTrue(set(by["overflow"].tokens(page)) <= set(check_overflow.PAGES), page)
        for page in by["numbers"].pages:
            self.assertIn(page, check_numbers.PAGES)

    def test_a_script_rejects_a_page_it_does_not_know(self):
        for script in ("check_overflow.py", "check_numbers.py"):
            r = deploy.subprocess.run([sys.executable, str(REPO / "tools" / script), "--pages", "nonsense"],
                                      capture_output=True, text=True, cwd=REPO)
            self.assertNotEqual(r.returncode, 0, script)
            self.assertIn("unknown page", r.stderr, script)

    def test_check_names_and_weights(self):
        names = [c.name for c in self.uc.CHECKS]
        self.assertEqual(len(names), len(set(names)))
        self.assertEqual({c.name: c.weight for c in self.uc.CHECKS}["popups"], 2)


class UiJobs(unittest.TestCase):
    """Selected pages become jobs; a long check is cut by window size and page, one that keeps browser state is not."""
    uc = deploy.ui_checks

    def jobs(self, *files):
        return self.uc.plan_jobs(self.uc.select(list(files)))

    def test_a_partners_change_is_a_few_short_jobs(self):
        jobs = self.jobs("js/partners.js")
        self.assertEqual({j.label for j in jobs}, {"numbers[partners]", "partners_sections", "table_clip", "bundle_smoke"})
        numbers = next(j for j in jobs if j.check.name == "numbers")
        self.assertEqual(numbers.extra, ("--pages", "partners"))
        self.assertLess(max(j.est for j in jobs), 25)

    def test_a_whole_site_change_cuts_the_long_checks_by_window_size(self):
        jobs = self.jobs("dashboard.css")
        by = {}
        for j in jobs:
            by.setdefault(j.check.name, []).append(j)
        self.assertEqual(len(by["overflow"]), 4)
        self.assertEqual(len(by["numbers"]), 2)
        self.assertEqual(len(by["cls_still"]), 3)
        self.assertEqual(by["overflow"][0].extra[0], "--sizes")      # all pages, one size: no --pages
        self.assertNotIn("--pages", by["overflow"][0].extra)
        for name in ("keyboard", "polish", "layout_shift", "charts", "daily_only", "popups"):
            self.assertEqual([j.extra for j in by[name]], [()], name)   # kept whole: they carry state between tabs
        self.assertEqual(len({j.label for j in jobs}), len(jobs))

    def test_a_check_over_the_limit_is_cut_by_page_too(self):
        tight = self.uc.Check("t", "check_overflow.py", pages=("overview", "runs", "seeds", "relics"), page_flag="--pages",
                              size_flag="--sizes", sizes=("1x1",), fixed_s=0, size_s=0, unit_s=30)
        sel = self.uc.Selection({"t": []}, [], [], {"t": None})
        jobs = self.uc.plan_jobs(sel, (tight,))
        self.assertEqual(len(jobs), 4)
        self.assertTrue(all(j.est <= self.uc.SPLIT_S for j in jobs))
        self.assertEqual(",".join(j.extra[1] for j in jobs), "overview,runs,seeds,relics")

    def test_a_skipped_group_makes_no_jobs(self):
        sel = self.uc.select(["dashboard.css"])
        self.assertFalse([j for j in self.uc.plan_jobs(sel, skipped_groups=("popups",)) if j.check.name == "popups"])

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

    def test_each_job_gets_its_own_temp_folder_and_it_is_removed_afterwards(self):
        seen = self.root / "temps"     # one file per job: two processes appending to one file can lose a line on Windows
        seen.mkdir()
        (self.root / "tools" / "temp.py").write_text(
            "import os, tempfile\n"
            f"open(os.path.join({str(seen)!r}, str(os.getpid())), 'w').write(tempfile.gettempdir())\n"
            "open(os.path.join(tempfile.gettempdir(), 'mine'), 'w').close()\n", encoding="utf-8")
        self.run_checks([("t1", "temp.py", 1), ("t2", "temp.py", 1)])
        folders = [f.read_text() for f in seen.iterdir()]
        self.assertEqual(len(set(folders)), 2)
        self.assertFalse([f for f in folders if Path(f).exists()])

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
                f"open(os.path.join({str(self.root)!r}, 'peak-%d' % os.getpid()), 'w').write(str(peak))\n"
                "os.remove(mine)\n")
        (self.root / "tools" / "gate.py").write_text(gate, encoding="utf-8")
        res = self.run_checks([(f"gate{i}", "gate.py", 1) for i in range(4)], cap=2)
        self.assertEqual([r.code for r in res], [0, 0, 0, 0])
        peaks = [int(f.read_text()) for f in self.root.glob("peak-*")]
        self.assertEqual(len(peaks), 4)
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
        # gamma's skip does not reach the table
        with mock.patch.dict(os.environ, {"DEPLOY_YES": "1"}), \
                mock.patch.object(deploy, "ask", return_value=False), self.assertRaises(deploy.DeployError):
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
        self.s3.put_object.return_value = {"ETag": '"narrowed"'}
        mocks = (
            mock.patch("boto3.client", return_value=self.s3),
            mock.patch.object(deploy, "profile_rebuild_inputs", return_value=self.inputs),
            mock.patch.object(deploy, "run"),
            # main() would fetch the live cutoffs and write fight_demand.json at the repo root
            mock.patch.object(deploy, "refresh_cutoffs"),
        )
        for patcher in mocks:
            patcher.start()
            self.addCleanup(patcher.stop)
        patcher = mock.patch.object(deploy.after_data_change, "start")  # never the real Windows task
        self.check_started = patcher.start()
        self.addCleanup(patcher.stop)

    def test_the_data_check_starts_after_a_live_rebuild_only(self):
        self.marker(self.inputs)
        deploy.rebuild_held_runs("prod")   # skipped: nothing changed
        self.check_started.assert_not_called()
        self.marker({**self.inputs, "parser_version": 6})
        deploy.rebuild_held_runs("gamma")
        self.check_started.assert_not_called()
        self.marker({**self.inputs, "parser_version": 6})
        deploy.rebuild_held_runs("prod")
        self.check_started.assert_called_once_with()

    def test_the_data_check_starts_after_a_rollback_recount(self):
        deploy.recount_after_rollback("prod", False)
        self.check_started.assert_not_called()
        deploy.recount_after_rollback("prod", True)
        self.check_started.assert_called_once_with()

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
                cache = str(deploy.main_checkout().parent / "smst-s3-cache" / "blobs")
                self.assertEqual([c.kwargs["env"]["SMS_BLOB_CACHE"] for c in deploy.run.call_args_list], [cache, cache])
                self.assertTrue(all(arg[-1] == deploy.DATA_BUCKETS["prod"] for arg in args))
                self.s3.put_object.assert_called_with(Bucket=deploy.DATA_BUCKETS["prod"], Key=deploy.PROFILE_REBUILD_KEY,
                                                        Body=json.dumps(self.inputs).encode(), ContentType="application/json",
                                                        IfMatch='"narrowed"')

    def test_a_changed_log_reading_alone_re_reads_stored_logs_without_a_raw_reparse(self):
        self.marker({**self.inputs, "derivation": 2})
        deploy.rebuild_held_runs("prod")
        args = [call.args[0] for call in deploy.run.call_args_list]
        self.assertEqual([(Path(arg[1]).name, arg[2]) for arg in args],
                         [("rebuild_profiles.py", "--measured"), ("rebuild_stats.py", "--bucket")])
        self.assertIn("--all", args[0])
        self.assertNotIn("--strict", args[0])
        self.assertTrue(all(arg[-1] == deploy.DATA_BUCKETS["prod"] for arg in args))
        folder = Path(args[0][args[0].index("--backup-dir") + 1])
        self.assertEqual(folder, deploy.main_checkout() / "local_data" / "rebuild-backups"
                         / f"prod-derivation3-{(deploy.CURRENT_COMMIT or 'unknown')[:7]}")
        self.s3.put_object.assert_called_with(Bucket=deploy.DATA_BUCKETS["prod"], Key=deploy.PROFILE_REBUILD_KEY,
                                                Body=json.dumps(self.inputs).encode(), ContentType="application/json",
                                                IfMatch='"narrowed"')

    def test_a_marker_from_before_the_log_reading_was_versioned_rebuilds(self):
        old = {k: v for k, v in self.inputs.items() if k != "derivation"}
        self.marker(old)
        deploy.rebuild_held_runs("gamma")
        self.assertEqual(deploy.run.call_count, 2)

    def test_a_log_reading_with_another_changed_input_does_both_passes(self):
        self.marker({**self.inputs, "derivation": 2, "parser_version": 6})
        deploy.rebuild_held_runs("gamma")
        self.assertEqual([Path(c.args[0][1]).name + c.args[0][2] for c in deploy.run.call_args_list],
                         ["rebuild_profiles.py--scoped", "rebuild_profiles.py--measured", "rebuild_stats.py--bucket"])

    def test_a_stage_with_no_marker_rebuilds_every_profile(self):
        from botocore.exceptions import ClientError
        self.s3.get_object.side_effect = ClientError({"Error": {"Code": "NoSuchKey"}}, "GetObject")
        deploy.rebuild_held_runs("gamma")
        self.assertEqual([c.args[0][2] for c in deploy.run.call_args_list], ["--all", "--measured", "--bucket"])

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
            "check_site_pages", "check_tests", "require_feedback_table", "deploy_infra", "smoke_test_ingest",
            "ingest_function_url", "deploy_site", "smoke_test_site", "report_timings", "clear_stage_ok")]
        patches.append(mock.patch.object(deploy, "validate_site", return_value=None))
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        with mock.patch.object(deploy, "record_gamma_ok", stamped),                 mock.patch.object(deploy, "use_stage", return_value="gamma"),                 mock.patch.object(deploy, "use_ref", return_value="a" * 40),                 mock.patch.object(deploy, "deploy_lock"),                 mock.patch.object(sys, "argv", ["deploy.py"]):
            self.assertEqual(deploy.main(), 1)
        stamped.assert_not_called()

    def assertOnlyMarkedUnfinished(self):
        self.s3.put_object.assert_called_once()
        self.assertEqual(json.loads(self.s3.put_object.call_args.kwargs["Body"])["reason"], deploy.UNFINISHED)

    def main_with_rebuild(self):
        """deploy.main() with everything but the rebuild mocked: (exit code, the Gamma OK stamp)."""
        stamped = mock.Mock()
        patches = [mock.patch.object(deploy, name) for name in (
            "check_site_pages", "check_tests", "require_feedback_table", "deploy_infra", "smoke_test_ingest",
            "ingest_function_url", "deploy_site", "smoke_test_site", "report_timings", "clear_stage_ok")]
        patches.append(mock.patch.object(deploy, "validate_site", return_value=None))
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        with mock.patch.object(deploy, "record_gamma_ok", stamped),                 mock.patch.object(deploy, "use_stage", return_value="gamma"),                 mock.patch.object(deploy, "use_ref", return_value="a" * 40),                 mock.patch.object(deploy, "deploy_lock"),                 mock.patch.object(deploy, "log_allowed_rebuild"), \
                mock.patch.object(sys, "argv", ["deploy.py", deploy.ALLOW_REBUILD, "test"]):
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
        self.assertOnlyMarkedUnfinished()

    def test_a_failed_raw_reparse_with_no_log_pass_pending_fails_the_deploy(self):
        self.marker({**self.inputs, "parser_version": 6})
        deploy.run.side_effect = deploy.DeployError("strict reparse failed")
        code, stamped = self.main_with_rebuild()
        self.assertEqual(code, 1)
        stamped.assert_not_called()
        self.assertOnlyMarkedUnfinished()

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
        self.assertEqual(self.s3.put_object.call_args_list[0].kwargs["IfNoneMatch"], "*")

    def test_failed_rebuild_saves_no_marker(self):
        self.marker({**self.inputs, "parser_version": 6})
        deploy.run.side_effect = [None, deploy.DeployError("stats recount failed")]
        with self.assertRaises(deploy.BackfillFailed):
            deploy.rebuild_held_runs("gamma")
        self.assertOnlyMarkedUnfinished()   # the profile pass finished: only the recount is owed


    def test_the_inputs_validation_returned_are_not_worked_out_again(self):
        self.marker(self.inputs)
        deploy.rebuild_held_runs("gamma", self.inputs)
        deploy.profile_rebuild_inputs.assert_not_called()


class RollbackInputs(unittest.TestCase):
    def test_a_missing_layout_constant_is_tolerated_only_on_a_rollback(self):
        names = ("PICK_SLOTS", "ASC_PICK_VERSION", "ACT_PICK_VERSION", "EVENTS_VERSION", "OFFERS_VERSION",
                 "SHOP_VERSION")
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(deploy, "SRC", Path(tmp)):
            (Path(tmp) / "run.py").write_text("PARSER_VERSION = 7\n")
            ingest = Path(tmp) / "infra" / "lambda" / "ingest"
            ingest.mkdir(parents=True)
            (ingest / "handler.py").write_text("".join(f"{n} = 1\n" for n in names) + "DERIVATION_VERSION = 2\n")
            with self.assertRaisesRegex(deploy.DeployError, "stats layout"):
                deploy.profile_rebuild_inputs()
            with mock.patch.object(sys, "argv", ["deploy.py", "--rollback"]):
                self.assertTrue(deploy.profile_rebuild_inputs()["stats_layout"].startswith("1.1.1.1.1.-.1."))


class PatchGate(unittest.TestCase):
    """A newer parser alone never stops a release and never rebuilds silently."""
    def setUp(self):
        self.old = {"parser_version": 6, "stats_layout": "1", "derivation": 3, "known_ids_sha256": "k"}
        self.new = {**self.old, "parser_version": 7}
        self.other = {**self.old, "parser_version": 8}
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        for p in (mock.patch.object(deploy, "LOCAL", Path(self.tmp.name)), mock.patch.object(deploy, "run")):
            p.start()
            self.addCleanup(p.stop)

    def store(self, value):
        store = FakeMarkerStore(value)
        p = mock.patch("boto3.client", return_value=store)
        p.start()
        self.addCleanup(p.stop)
        return store

    def release(self, inputs, **kw):
        deploy.rebuild_held_runs("gamma", inputs, deploy.mark_unfinished("gamma", inputs, **kw))

    def scripts(self):
        return [Path(c.args[0][1]).name + " " + c.args[0][2] for c in deploy.run.call_args_list]

    def test_a_newer_parser_records_a_patch_owed_and_rebuilds_nothing(self):
        store = self.store(self.old)
        with mock.patch("builtins.print") as said:
            self.release(self.new)
        self.assertEqual(sum("PATCH OWED" in str(c) for c in said.call_args_list), 1)
        self.assertEqual(store.marker, {**self.old, "patch_owed": self.new})
        deploy.run.assert_not_called()

    def test_every_other_reason_to_rebuild_still_rebuilds(self):
        for marker, inputs in ((None, self.new), ({**self.old, "rolled_back": True}, self.new),
                               (self.new, self.old), (self.old, {**self.old, "derivation": 4}),
                               (self.old, {**self.new, "derivation": 4}), (self.old, {**self.new, "stats_layout": "2"}),
                               (self.old, {**self.old, "known_ids_sha256": "n"}),
                               ({**self.old, "patch_owed": self.new}, self.old),
                               ({**self.old, "patch_owed": self.new}, {**self.new, "derivation": 4})):
            with self.subTest(marker=marker, inputs=inputs):
                store = self.store(marker)
                deploy.run.reset_mock()
                self.release(inputs)
                self.assertTrue(self.scripts())
                self.assertEqual(store.marker, inputs)

    def test_a_patch_owed_stage_takes_the_same_or_newer_parser_without_a_rebuild(self):
        store = self.store(self.old)
        for inputs in (self.new, self.new, self.other):
            self.release(inputs)
            self.assertEqual(store.marker, {**self.old, "patch_owed": inputs})
        store.body = json.dumps(self.other).encode()   # what patch_runs stamp writes clears it
        self.release(self.other)
        deploy.run.assert_not_called()

    def test_a_newly_known_id_rebuilds_even_with_a_newer_parser(self):
        inputs = {**self.new, "known_ids_sha256": "n"}
        store = self.store(self.old)
        self.release(inputs)
        self.assertTrue(self.scripts())
        self.assertEqual(store.marker, inputs)

    def test_a_revert_to_a_lower_owed_parser_rebuilds(self):
        store = self.store({**self.old, "patch_owed": self.other})
        self.release(self.new)
        self.assertTrue(self.scripts())
        self.assertEqual(store.marker, self.new)

    def test_an_allowed_rebuild_runs_and_is_logged(self):
        store = self.store(self.old)
        self.release(self.new, allow_rebuild="card rework")
        self.assertEqual(self.scripts(), ["rebuild_profiles.py --scoped", "rebuild_stats.py --bucket"])
        self.assertEqual(store.marker, self.new)
        log = (Path(self.tmp.name) / "local_data" / "deploy-logs" / "rebuild-ok.log").read_text(encoding="utf-8")
        self.assertIn("gamma", log)
        self.assertIn("card rework", log)

    def test_allowing_a_rebuild_over_owed_old_code_rebuilds_everything(self):
        store = self.store({**self.old, "patch_owed": {**self.new, "derivation": 4}})
        self.release(self.old, allow_rebuild="patch dropped")
        self.assertEqual(self.scripts(), ["rebuild_profiles.py --all", "rebuild_profiles.py --measured",
                                          "rebuild_stats.py --bucket"])
        self.assertEqual(store.marker, self.old)

    def test_an_unfinished_rebuild_is_never_recorded_as_patch_owed(self):
        store = self.store({**self.old, "rolled_back": True, "reason": deploy.UNFINISHED})
        self.release(self.new, allow_unfinished=True)
        self.assertTrue(self.scripts())
        self.assertEqual(store.marker, self.new)

    def test_a_rollback_to_the_owed_code_recounts_nothing(self):
        store = self.store({**self.old, "patch_owed": self.new})
        with mock.patch.object(deploy, "tip_has_versions", return_value=True):
            self.assertFalse(deploy.mark_rollback("gamma", self.new))
            self.assertEqual(store.writes, 0)
            self.assertTrue(deploy.mark_rollback("gamma", self.old))

    def test_allow_rebuild_reads_its_reason_and_never_refuses(self):
        self.assertEqual(deploy.rebuild_reason(["deploy.py", deploy.ALLOW_REBUILD, "why"]), "why")
        self.assertEqual(deploy.rebuild_reason(["deploy.py"]), "")
        for argv in ([deploy.ALLOW_REBUILD], [deploy.ALLOW_REBUILD, "--shipped"], [deploy.ALLOW_REBUILD, " "]):
            self.assertEqual(deploy.rebuild_reason(argv), "no reason given")


class FakeMarkerStore:
    """get_object/put_object over one stored rebuild marker, with S3's conditional writes."""
    def __init__(self, value):
        self.body = None if value is None else (value if isinstance(value, str) else json.dumps(value)).encode()
        self.writes = 0

    @property
    def marker(self):
        return json.loads(self.body)

    def get_object(self, Bucket, Key):
        if self.body is None:
            raise ClientError({"Error": {"Code": "NoSuchKey"}}, "GetObject")
        return {"Body": io.BytesIO(self.body), "ETag": str(self.writes)}

    def put_object(self, Bucket, Key, Body, ContentType, IfMatch=None, IfNoneMatch=None):
        if (IfNoneMatch and self.body is not None) or (IfMatch is not None and IfMatch != str(self.writes)):
            raise ClientError({"Error": {"Code": "PreconditionFailed"}}, "PutObject")
        self.body = Body
        self.writes += 1
        return {"ETag": str(self.writes)}


def fake_build(args):
    """Stands in for deploy.run: running build_site.py leaves a dist/ beside the script."""
    if Path(str(args[-1])).name == "build_site.py":
        (Path(args[-1]).parent / "dist").mkdir(exist_ok=True)
        (Path(args[-1]).parent / "dist" / "index.html").write_text("<html></html>")


def read_build_stamp(src):
    return json.loads((Path(src) / "dist" / "build.json").read_text(encoding="utf-8"))


class PushThenDeploy(unittest.TestCase):
    """The push only validates; tools/ship.py deploys what git accepted (deploy.py --shipped)."""
    SHA = "a" * 40
    LINE = f"refs/heads/gamma {SHA} refs/heads/gamma {'0' * 40}\n"
    WRITERS = ("smoke_test_ingest", "upload_changed_dist", "upload_art_object", "invalidate", "smoke_test_site",
               "rebuild_held_runs", "record_gamma_ok", "save_art_manifest",
               "clear_stage_ok", "record_stage_ok", "mark_unfinished")

    real_record = staticmethod(deploy.record_validated)
    real_is_validated = staticmethod(deploy.is_validated)

    def setUp(self):
        patcher = mock.patch.object(deploy.after_data_change, "start")  # never the real Windows task
        patcher.start()
        self.addCleanup(patcher.stop)
        self.calls = mock.Mock()
        self.raw = io.BytesIO()
        self.out = io.TextIOWrapper(self.raw, encoding="utf-8", write_through=True)
        self.err = io.StringIO()
        self.cdk = []

        def run(args, **kw):
            self.cdk.append(list(args))
            fake_build(args)
            return mock.Mock(stdout="Resources\n[~] something changed")
        export = tempfile.TemporaryDirectory()
        self.addCleanup(export.cleanup)
        self.export = Path(export.name)
        (self.export / "encounter_art").mkdir()
        names = ("export_commit", "finish_export", "check_site_pages", "check_tests", "require_feedback_table",
                 "check_art", "check_game_builds", "check_ingest_bundle", "check_ui", "report_timings", "set_stage", "record_validated",
                 "borrowed_fingerprint", "ui_skip_decision", "record_ui_baseline", "ui_inputs_key",
                 "profile_rebuild_inputs") + self.WRITERS
        for name in names:
            p = mock.patch.object(deploy, name, getattr(self.calls, name))
            p.start()
            self.addCleanup(p.stop)
        self.calls.export_commit.return_value = self.export
        self.calls.ui_skip_decision.return_value = (False, "mocked")
        self.calls.upload_changed_dist.return_value = ["index.html"]
        for name, value in (("run", run), ("deploy_lock", mock.MagicMock()), ("use_stage", mock.Mock(return_value="gamma")),
                            ("use_ref", mock.Mock(return_value=self.SHA)), ("is_validated", mock.Mock(return_value=False)),
                            ("art_digests", mock.Mock(return_value={})), ("read_art_manifest", mock.Mock(return_value=({}, "e"))),
                            ("ingest_function_url", mock.Mock(return_value="u"))):
            p = mock.patch.object(deploy, name, value)
            p.start()
            self.addCleanup(p.stop)
        p = mock.patch("boto3.client", return_value=mock.Mock())
        p.start()
        self.addCleanup(p.stop)
        # main() would fetch the live cutoffs and write fight_demand.json at the repo root
        p = mock.patch.object(deploy, "refresh_cutoffs")
        p.start()
        self.addCleanup(p.stop)
        p = mock.patch.object(deploy, "STACK_NAME", deploy.STAGES["gamma"][2])
        p.start()
        self.addCleanup(p.stop)

    def main(self, argv, env=None, tip=None):
        env = {k: v for k, v in os.environ.items() if k != "SHIP_ORCHESTRATED"} | (env or {})
        with mock.patch.object(sys, "argv", ["deploy.py", *argv]), mock.patch.dict(os.environ, env, clear=True), \
                mock.patch.object(sys, "stdin", io.StringIO(self.LINE)), \
                mock.patch.object(deploy, "remote_tip", return_value=tip or self.SHA), \
                contextlib.redirect_stdout(self.out), contextlib.redirect_stderr(self.err):
            return deploy.main()

    def output(self):
        return self.raw.getvalue().decode("utf-8")

    def assertNoLiveWrite(self):
        for name in self.WRITERS:
            getattr(self.calls, name).assert_not_called()
        self.assertFalse([c for c in self.cdk if "deploy" in c[:2]], self.cdk)

    def test_the_ui_inputs_are_keyed_before_the_export_and_handed_to_check_ui(self):
        self.main(["--pre-push"], env={"SHIP_ORCHESTRATED": "1"})
        order = [c[0] for c in self.calls.mock_calls if c[0] in ("ui_inputs_key", "export_commit", "check_ui")]
        self.assertEqual(order, ["ui_inputs_key", "export_commit", "check_ui"])
        self.assertIs(self.calls.check_ui.call_args.args[3], self.calls.ui_inputs_key.return_value)

    def test_a_plain_push_to_gamma_is_refused_with_the_command_to_use(self):
        self.assertEqual(self.main(["--pre-push"]), 1)
        self.assertIn("use: python tools/golive.py <branch>", self.err.getvalue())
        self.calls.export_commit.assert_not_called()
        self.assertNoLiveWrite()

    def test_a_push_of_another_branch_is_not_refused(self):
        self.LINE = f"refs/heads/topic {self.SHA} refs/heads/topic {'0' * 40}\n"
        self.assertEqual(self.main(["--pre-push"]), 0)

    def test_validation_writes_nothing_live_and_records_the_pass(self):
        self.assertEqual(self.main(["--pre-push"], {"SHIP_ORCHESTRATED": "1", "DEPLOY_YES": "1"}), 0)
        self.assertNoLiveWrite()
        self.assertTrue([c for c in self.cdk if c[:2] == ["cdk", "diff"]])
        self.calls.check_art.assert_called_once()
        self.calls.check_ui.assert_called_once()
        self.calls.record_validated.assert_called_once_with("gamma", self.SHA)
        self.assertNotRegex(self.output(), r"(?m)^Deployed ")

    def test_a_failed_validation_records_nothing(self):
        self.calls.check_site_pages.side_effect = deploy.DeployError("bad page")
        self.assertEqual(self.main(["--pre-push"], {"SHIP_ORCHESTRATED": "1"}), 1)
        self.calls.record_validated.assert_not_called()
        self.assertNoLiveWrite()

    def test_a_failing_infra_lane_lets_the_site_lane_finish_and_records_nothing(self):
        self.calls.check_tests.side_effect = deploy.DeployError("tests broke")
        self.assertEqual(self.main(["--pre-push"], {"SHIP_ORCHESTRATED": "1"}), 1)
        self.calls.check_art.assert_called_once()   # the site lane ran to the end
        self.calls.check_ui.assert_called_once()
        self.calls.record_validated.assert_not_called()
        self.assertIn("infra lane: tests broke", self.err.getvalue())
        self.assertNoLiveWrite()

    def test_a_failing_site_lane_lets_cdk_diff_finish_and_records_nothing(self):
        self.calls.check_ui.side_effect = deploy.DeployError("UI check failed: overflow")
        self.assertEqual(self.main(["--pre-push"], {"SHIP_ORCHESTRATED": "1"}), 1)
        self.assertTrue([c for c in self.cdk if c[:2] == ["cdk", "diff"]])
        self.calls.record_validated.assert_not_called()
        self.assertIn("site lane: UI check failed: overflow", self.err.getvalue())

    def test_validation_output_marks_each_lane_and_keeps_step_lines_bare(self):
        self.assertEqual(self.main(["--pre-push"], {"SHIP_ORCHESTRATED": "1", "DEPLOY_YES": "1"}), 0)
        lines = self.output().splitlines()
        self.assertIn("::step cdk_diff start", lines)
        self.assertIn("::step site_build start", lines)
        self.assertTrue([l for l in lines if l.startswith("[infra] phase cdk diff start, elapsed ")], lines)
        self.assertFalse([l for l in lines if "::step" in l and not l.startswith("::step")])

    def test_a_refusing_gate_stops_before_either_lane_starts(self):
        self.calls.require_feedback_table.side_effect = deploy.DeployError("feedback table not deployed")
        self.assertEqual(self.main(["--pre-push"], {"SHIP_ORCHESTRATED": "1"}), 1)
        self.calls.check_tests.assert_not_called()
        self.calls.check_art.assert_not_called()
        self.calls.check_ui.assert_not_called()
        self.assertEqual(self.cdk, [])
        self.assertIn("feedback table not deployed", self.err.getvalue())

    def test_stale_tip_writes_nothing(self):
        other = "b" * 40
        code = self.main(["--stage", "gamma", "--ref", self.SHA, "--shipped"], {"SHIP_ORCHESTRATED": "1"}, tip=other)
        self.assertEqual(code, 0)
        self.assertIn(f"stale: gamma is now {other}; that push deploys it", self.output())
        self.calls.export_commit.assert_not_called()
        self.assertEqual(self.cdk, [])
        self.assertNoLiveWrite()
        self.assertNotRegex(self.output(), r"(?m)^Deployed ")

    def test_happy_path_writes_in_order_and_prints_deployed(self):
        order = []
        for name in ("smoke_test_ingest", "upload_changed_dist", "smoke_test_site", "rebuild_held_runs", "record_gamma_ok"):
            getattr(self.calls, name).side_effect = lambda *a, _n=name, **k: order.append(_n) or (["index.html"] if _n == "upload_changed_dist" else None)
        cdk = self.cdk

        def run(args, **kw):
            cdk.append(list(args))
            fake_build(args)
            if args[:2] == ["cdk", "deploy"]:
                order.append("cdk deploy")
            return mock.Mock(stdout="[~] changed")
        with mock.patch.object(deploy, "run", run):
            code = self.main(["--stage", "gamma", "--ref", self.SHA, "--shipped"], {"SHIP_ORCHESTRATED": "1", "DEPLOY_YES": "1"})
        self.assertEqual(code, 0)
        self.assertEqual(order, ["cdk deploy", "smoke_test_ingest", "upload_changed_dist", "smoke_test_site",
                                 "rebuild_held_runs", "record_gamma_ok"])
        self.assertRegex(self.output(), r"(?m)^Deployed " + self.SHA[:7] + r"\.\s*$")
        stamp = read_build_stamp(self.export)
        self.assertEqual((stamp["commit"], stamp["stage"], stamp["dirty"]), (self.SHA, "gamma", False))

    real_rebuild = staticmethod(deploy.rebuild_held_runs)

    def live(self, stage, run):
        """A shipped live deploy of `stage` with `run` in place of deploy.run."""
        with mock.patch.object(deploy, "use_stage", return_value=stage), mock.patch.object(deploy, "run", run), \
                mock.patch.object(deploy, "require_gamma_ok"):
            return self.main(["--stage", stage, "--ref", self.SHA, "--shipped"],
                             {"SHIP_ORCHESTRATED": "1", "DEPLOY_YES": "prod" if stage == "prod" else "1"})

    def test_a_refusal_in_validation_changes_nothing_live(self):
        def build_fails(args):
            if Path(str(args[-1])).name == "build_site.py":
                raise deploy.DeployError("build broke")

        def build_leaves_a_map(args):
            fake_build(args)
            if Path(str(args[-1])).name == "build_site.py":
                (self.export / "dist" / "app.js.map").write_text("{}")

        cases = [(name, fake_build) for name in ("check_art", "check_game_builds", "check_ingest_bundle",
                                                 "profile_rebuild_inputs")]
        def build_without_index(args):
            fake_build(args)
            if Path(str(args[-1])).name == "build_site.py":
                (self.export / "dist" / "index.html").unlink()

        cases += [("site build", build_fails), ("unknown dist file", build_leaves_a_map),
                  ("missing index", build_without_index)]
        for stage in ("gamma", "prod"):
            for name, build in cases:
                with self.subTest(stage=stage, failing=name):
                    failing = getattr(self.calls, name, None) if " " not in name else None
                    if failing:
                        failing.side_effect = deploy.DeployError(name + " broke")
                    self.cdk.clear()

                    def run(args, **kw):
                        self.cdk.append(list(args))
                        build(args)
                        return mock.Mock(stdout="[~] changed")
                    self.err.seek(0)
                    self.err.truncate()
                    self.assertEqual(self.live(stage, run), 1)
                    self.assertIn({"unknown dist file": "app.js.map", "missing index": "dist/index.html"}.get(name, "broke"),
                                  self.err.getvalue())
                    self.assertNoLiveWrite()   # no cdk deploy, no upload, the stage's pass is not cleared
                    if failing:
                        failing.side_effect = None
                    shutil.rmtree(self.export / "dist", ignore_errors=True)

    def test_the_live_order_builds_first_and_works_the_rebuild_inputs_out_once(self):
        inputs = {"parser_version": 7, "derivation": 3, "stats_layout": "1", "known_ids_sha256": "k"}
        self.calls.profile_rebuild_inputs.return_value = inputs
        s3 = mock.Mock()
        s3.get_object.return_value = {"Body": io.BytesIO(json.dumps(inputs).encode()), "ETag": '"e"'}
        for stage in ("gamma", "prod"):
            with self.subTest(stage=stage):
                self.calls.reset_mock()
                s3.get_object.return_value["Body"].seek(0)
                order = []
                for name in ("clear_stage_ok", "smoke_test_ingest", "upload_changed_dist"):
                    getattr(self.calls, name).side_effect = \
                        lambda *a, _n=name: order.append(_n) or (["index.html"] if _n == "upload_changed_dist" else None)

                def run(args, **kw):
                    fake_build(args)
                    if Path(str(args[-1])).name == "build_site.py":
                        order.append("build")
                    elif args[:2] == ["cdk", "deploy"]:
                        order.append("cdk deploy")
                    return mock.Mock(stdout="[~] changed")
                with mock.patch.object(deploy, "rebuild_held_runs", self.real_rebuild), \
                        mock.patch.object(deploy, "mark_unfinished", self.real_unfinished), \
                        mock.patch("boto3.client", return_value=s3):
                    self.assertEqual(self.live(stage, run), 0, self.err.getvalue())
                self.assertEqual(order, ["build", "clear_stage_ok", "cdk deploy", "smoke_test_ingest",
                                         "upload_changed_dist"])
                self.calls.profile_rebuild_inputs.assert_called_once()
                s3.get_object.assert_any_call(Bucket=deploy.DATA_BUCKETS[stage], Key=deploy.PROFILE_REBUILD_KEY)

    real_mark = staticmethod(deploy.mark_rollback)
    real_unfinished = staticmethod(deploy.mark_unfinished)

    NEW = {"parser_version": 8, "derivation": 4, "stats_layout": "2", "known_ids_sha256": "k"}
    OLD = {"parser_version": 7, "derivation": 3, "stats_layout": "1", "known_ids_sha256": "k"}

    def stage_marker(self, value, tip=None):
        """A fake S3 that really holds the stage's rebuild marker. `tip` is what the branch tip's files read
        (the marker's versions by default; {} for an unreadable tip)."""
        self.s3 = FakeMarkerStore(value)
        self.tip = value if tip is None else tip
        real_git = deploy.git

        def git(*args, cwd=None):
            if args[0] != "show":
                return real_git(*args, cwd=cwd)
            name, key = (("PARSER_VERSION", "parser_version") if args[1].endswith(":run.py")
                         else ("DERIVATION_VERSION", "derivation"))
            return f"{name} = {self.tip[key]}  # why" if isinstance(self.tip, dict) and key in self.tip else ""
        for p in (mock.patch("boto3.client", return_value=self.s3), mock.patch.object(deploy, "git", git),
                  mock.patch.object(deploy, "rebuild_held_runs", self.real_rebuild),
                  mock.patch.object(deploy, "mark_rollback", self.real_mark),
                  mock.patch.object(deploy, "mark_unfinished", self.real_unfinished)):
            p.start()
            self.addCleanup(p.stop)

    def switch(self, inputs, rollback=False, fail=None, accept=False):
        """One live gamma deploy of a commit with `inputs`: (exit code, the rebuild scripts it ran)."""
        self.calls.reset_mock()
        self.calls.profile_rebuild_inputs.return_value = inputs
        self.cdk.clear()
        self.err.seek(0)
        self.err.truncate()
        ran = []

        def run(args, **kw):
            self.cdk.append(list(args))
            fake_build(args)
            if len(args) > 2 and Path(args[1]).name.startswith("rebuild_"):
                name = Path(args[1]).name
                ran.append(name if name == "rebuild_stats.py" else args[2])
                if name == fail:
                    raise deploy.DeployError(name + " failed")
            return mock.Mock(stdout="[~] changed")
        argv = ["--rollback"] if rollback else []
        argv += [deploy.ALLOW_UNFINISHED] if accept else []
        argv += [deploy.ALLOW_REBUILD, "test"]
        patcher = mock.patch.object(deploy, "log_allowed_rebuild")   # would write the real log
        patcher.start()
        self.addCleanup(patcher.stop)
        with mock.patch.object(deploy, "use_stage", return_value="gamma"), mock.patch.object(deploy, "run", run):
            code = self.main(["--stage", "gamma", "--ref", self.SHA, "--shipped", *argv],
                             {"SHIP_ORCHESTRATED": "1", "DEPLOY_YES": "1"})
        return code, ran

    def test_back_then_forward_rebuilds_every_profile_once(self):
        self.stage_marker(self.NEW)
        self.assertEqual(self.switch(self.OLD, rollback=True), (0, ["rebuild_stats.py"]))
        self.assertEqual(self.s3.marker, {**self.OLD, "derivation": 0, "rolled_back": True})
        self.assertEqual(self.switch(self.NEW), (0, ["--all", "--measured", "rebuild_stats.py"]))
        self.assertEqual(self.s3.marker, self.NEW)
        self.assertEqual(self.switch(self.NEW), (0, []))

    def test_a_rollback_that_fails_after_the_switch_still_rebuilds_on_the_way_forward(self):
        newer_parser = {**self.OLD, "parser_version": 8}
        self.stage_marker(newer_parser)
        self.calls.upload_changed_dist.side_effect = deploy.DeployError("upload failed")
        self.assertEqual(self.switch(self.OLD, rollback=True)[0], 1)
        self.calls.upload_changed_dist.side_effect = None
        self.assertEqual(self.switch(newer_parser), (0, ["--all", "rebuild_stats.py"]))
        self.assertEqual(self.s3.marker, newer_parser)

    def test_a_release_that_failed_half_way_is_flagged_although_the_marker_matches(self):
        newer_parser = {**self.OLD, "parser_version": 8}
        self.stage_marker(self.OLD, tip=newer_parser)
        self.calls.upload_changed_dist.side_effect = deploy.DeployError("upload failed")
        self.assertEqual(self.switch(newer_parser)[0], 1)
        self.calls.upload_changed_dist.side_effect = None
        owed = {**newer_parser, "rolled_back": True, "reason": deploy.UNFINISHED}
        self.assertEqual(self.s3.marker, owed)
        self.assertEqual(self.switch(self.OLD, rollback=True), (0, ["rebuild_stats.py"]))
        self.assertEqual(self.s3.marker, {**self.OLD, "rolled_back": True, "reason": deploy.UNFINISHED})
        self.assertEqual(self.switch(newer_parser), (1, []))   # refused until it is accepted
        self.assertEqual(self.switch(newer_parser, accept=True), (0, ["--all", "rebuild_stats.py"]))

    def test_an_unreadable_tip_flags(self):
        for tip in ({}, {"parser_version": 7}):
            with self.subTest(tip=tip):
                self.stage_marker(self.OLD, tip=tip)
                self.assertEqual(self.switch(self.OLD, rollback=True)[0], 0)
                self.assertTrue(self.s3.marker["rolled_back"])
        with mock.patch.object(deploy, "remote_tip", side_effect=deploy.DeployError("no network")):
            self.assertFalse(deploy.tip_has_versions("gamma", self.OLD))

    def test_a_rollback_while_a_re_read_is_owed_keeps_it_owed(self):
        self.stage_marker(self.OLD)   # derivation 3; the commit with 4 never finished its pass
        self.switch(self.NEW, rollback=True)
        self.assertEqual(self.s3.marker["derivation"], 0)
        self.assertIn("--measured", self.switch(self.NEW)[1])

    def test_a_second_rollback_keeps_the_flag_and_the_owed_log_re_read(self):
        self.stage_marker(self.NEW)
        self.switch(self.OLD, rollback=True)
        for inputs in (self.NEW, self.OLD):   # forward to a middle commit, then one whose inputs match
            self.assertEqual(self.switch(inputs, rollback=True), (0, ["rebuild_stats.py"]))
            self.assertEqual(self.s3.marker, {**inputs, "derivation": 0, "rolled_back": True})

    def test_a_missing_or_unreadable_marker_counts_as_no_log_reading(self):
        for value in (None, "not json", {**self.OLD, "derivation": "3"}):
            with self.subTest(value=value):
                self.stage_marker(value)
                self.switch(self.OLD, rollback=True)
                self.assertEqual(self.s3.marker, {**self.OLD, "derivation": 0, "rolled_back": True})

    def test_a_rollback_that_changes_nothing_writes_nothing(self):
        self.stage_marker(self.OLD)
        self.assertEqual(self.switch(self.OLD, rollback=True), (0, []))
        self.assertEqual(self.s3.writes, 0)

    def test_a_marker_that_cannot_be_read_or_written_refuses_the_rollback(self):
        for op in ("get_object", "put_object"):
            with self.subTest(op=op):
                self.stage_marker(self.NEW)
                setattr(self.s3, op, mock.Mock(side_effect=ClientError({"Error": {"Code": "AccessDenied"}}, op)))
                self.assertEqual(self.switch(self.OLD, rollback=True)[0], 1)
                self.assertIn("rollback refused", self.err.getvalue())
                self.assertNoLiveWrite()

    def test_a_failed_recount_on_a_rollback_only_warns(self):
        self.stage_marker(self.NEW)
        self.assertEqual(self.switch(self.OLD, rollback=True, fail="rebuild_stats.py")[0], 0)
        self.assertIn("stats recount did not complete", self.err.getvalue())
        self.assertTrue(self.s3.marker["rolled_back"])
        self.calls.record_gamma_ok.assert_called_once()

    def test_a_failed_step_on_the_way_forward_leaves_the_flag(self):
        flagged = {**self.NEW, "rolled_back": True}
        self.stage_marker(flagged)
        self.switch(self.NEW, fail="rebuild_profiles.py")
        self.assertEqual(self.s3.marker, {**flagged, "reason": deploy.UNFINISHED})

    def test_a_validated_commit_skips_the_browser_checks_in_the_deploy(self):
        with mock.patch.object(deploy, "is_validated", return_value=True):
            self.main(["--stage", "gamma", "--ref", self.SHA, "--shipped"], {"SHIP_ORCHESTRATED": "1", "DEPLOY_YES": "1"})
        self.calls.check_ui.assert_not_called()

    def test_without_shipped_the_tip_is_not_checked(self):
        code = self.main(["--stage", "gamma", "--ref", self.SHA], {"DEPLOY_YES": "1"}, tip="c" * 40)
        self.assertEqual(code, 0)

    def test_the_validated_file_records_one_line_per_stage(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(deploy, "_git_common", return_value=Path(tmp)):
            self.real_record("gamma", "1" * 40)
            self.real_record("prod", "2" * 40)
            self.real_record("gamma", "3" * 40)
            self.assertTrue(self.real_is_validated("gamma", "3" * 40))
            self.assertFalse(self.real_is_validated("gamma", "1" * 40))
            self.assertTrue(self.real_is_validated("prod", "2" * 40))


class ArtDeploy(unittest.TestCase):
    def setUp(self):
        self.s3 = mock.Mock()
        self.bucket = deploy.DATA_BUCKETS["gamma"]
        self.key = "card_final/example.webp"
        self.art = {self.key: "abc"}
        self.real_check_art = deploy.check_art
        self.real_check_game_builds = deploy.check_game_builds
        for name in ("check_art", "check_game_builds"):  # each tested on its own
            patcher = mock.patch.object(deploy, name)
            patcher.start()
            self.addCleanup(patcher.stop)
        # The browser checks are tested by UiCheckGate/UiSelection; here they would launch a real browser.
        self.check_ui = mock.Mock(return_value=False)
        for name, value in (("check_ui", self.check_ui), ("borrowed_fingerprint", mock.Mock(return_value=None)),
                            ("profile_rebuild_inputs", mock.Mock(return_value={})),
                            ("ui_skip_decision", mock.Mock(return_value=(False, "mocked")))):
            patcher = mock.patch.object(deploy, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def built_src(self):
        """A temporary SRC that passes the data checks; the stubbed build puts dist/ in it."""
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        return self.ingest_root(tmp.name)

    def test_art_differing_from_the_manifest_stops_the_deploy(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "tools").mkdir()
            (root / "tools" / "art_manifest.json").write_text(
                json.dumps({"files": {"ui_icons/map/marked_x.png": "0" * 64}}))
            with mock.patch.object(deploy, "LOCAL", root), mock.patch.object(deploy, "SRC", root):
                with self.assertRaisesRegex(deploy.DeployError, "missing: ui_icons/map/marked_x.png"):
                    self.real_check_art()

    def test_a_build_without_game_data_stops_the_deploy(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "tools").mkdir()
            (root / "data_provenance.json").write_text(json.dumps({"gameVersion": "v0.115.0"}))
            (root / "game_builds").mkdir()
            (root / "game_builds" / "v0.114.0.json").write_text(json.dumps({"build": "v0.114.0", "catalog": {}}))
            with mock.patch.object(deploy, "LOCAL", root), mock.patch.object(deploy, "SRC", root),                     mock.patch("game_builds.ingested_builds", return_value={"v0.115.0"}, create=True):
                with self.assertRaisesRegex(deploy.DeployError, "v0.115.0"):
                    self.real_check_game_builds()

    def ingest_root(self, tmp, cards=True, policy=True, prices=True,
                    copies=("CARD_VERSIONS", "BUILDS_POLICY", "RELIC_PRICES", "SHOP_PRICES_SEED", "CARD_SHOP", "SHOP_BALANCE"),
                    replay=True, shop=True, balance=True,
                    listing=f"INGEST_BUNDLE_FILES = {deploy.INGEST_BUNDLE_FILES!r}\n"):
        root = Path(tmp)
        (root / "tools").mkdir()
        (root / "tools" / "deploy.py").write_text(listing)
        (root / "encounter_art").mkdir()
        (root / "infra" / "slay_my_stats").mkdir(parents=True)
        if cards:
            (root / "card_versions.json").write_text("{}")
        if policy:
            (root / "tools" / "game_builds_policy.json").write_text('{"beta": []}')
        if prices:
            (root / "relic_prices.json").write_text('{"prices": {}}')
        if replay:
            (root / "shop_prices_seed.py").write_text("NEWEST = (0, 115)\n")
        if balance:
            (root / "shop_balance.py").write_text("MAX_STATES = 100_000\n")
        if shop:
            (root / "card_shop.json").write_text('{"cards": {}}')
        body = "".join(f"        shutil.copy({c}, output_dir)\n" for c in copies)
        (root / "infra" / "slay_my_stats" / "slay_my_stats_stack.py").write_text(
            "class _CopyIngestSources:\n    def try_bundle(self, output_dir):\n" + body + "        return True\n")
        return root

    def test_ingest_bundle_with_both_files_passes(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(deploy, "SRC", self.ingest_root(tmp)):
            deploy.check_ingest_bundle()

    def test_ingest_bundle_files_copied_through_the_shared_lists_pass(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = self.ingest_root(tmp, copies=())
            (root / "infra" / "slay_my_stats" / "slay_my_stats_stack.py").write_text(
                "INGEST_COPIED_REQUIRED = (RUN_PY, BUILDS_POLICY, RELIC_PRICES, SHOP_PRICES_SEED, CARD_SHOP, SHOP_BALANCE)\nINGEST_COPIED_OPTIONAL = (CARD_VERSIONS, X)\n\n"
                "class _CopyIngestSources:\n    def try_bundle(self, output_dir):\n"
                "        for src in INGEST_COPIED_REQUIRED:\n            shutil.copy(src, output_dir)\n")
            with mock.patch.object(deploy, "SRC", root):
                deploy.check_ingest_bundle()

    def test_ingest_bundle_missing_unparsable_or_uncopied_files_stop_the_deploy(self):
        for kwargs, text in (({"cards": False}, "card_versions.json is not in the commit"),
                             ({"policy": False}, "game_builds_policy.json is not in the commit"),
                             ({"prices": False}, "relic_prices.json is not in the commit"),
                             ({"replay": False}, "shop_prices_seed.py is not in the commit"),
                             ({"shop": False}, "card_shop.json is not in the commit"),
                             ({"copies": ("CARD_VERSIONS", "RELIC_PRICES", "SHOP_PRICES_SEED", "CARD_SHOP", "SHOP_BALANCE")},
                              "does not copy BUILDS_POLICY"),
                             ({"copies": ("BUILDS_POLICY", "RELIC_PRICES", "SHOP_PRICES_SEED", "CARD_SHOP", "SHOP_BALANCE")},
                              "does not copy CARD_VERSIONS"),
                             ({"copies": ("CARD_VERSIONS", "BUILDS_POLICY", "SHOP_PRICES_SEED", "CARD_SHOP", "SHOP_BALANCE")},
                              "does not copy RELIC_PRICES"),
                             ({"copies": ("CARD_VERSIONS", "BUILDS_POLICY", "RELIC_PRICES", "CARD_SHOP", "SHOP_BALANCE")},
                              "does not copy SHOP_PRICES_SEED"),
                             ({"copies": ("CARD_VERSIONS", "BUILDS_POLICY", "RELIC_PRICES", "SHOP_PRICES_SEED", "SHOP_BALANCE")},
                              "does not copy CARD_SHOP"),
                             ({"balance": False}, "shop_balance.py is not in the commit"),
                             ({"copies": ("CARD_VERSIONS", "BUILDS_POLICY", "RELIC_PRICES", "SHOP_PRICES_SEED", "CARD_SHOP")},
                              "does not copy SHOP_BALANCE")):
            with self.subTest(text), tempfile.TemporaryDirectory() as tmp:
                with mock.patch.object(deploy, "SRC", self.ingest_root(tmp, **kwargs)):
                    with self.assertRaisesRegex(deploy.DeployError, text):
                        deploy.check_ingest_bundle()
        with tempfile.TemporaryDirectory() as tmp:
            root = self.ingest_root(tmp)
            (root / "card_versions.json").write_text("{nope")
            with mock.patch.object(deploy, "SRC", root):
                with self.assertRaisesRegex(deploy.DeployError, "card_versions.json does not parse"):
                    deploy.check_ingest_bundle()

    def test_an_older_commit_is_held_only_to_the_files_it_lists(self):
        listing = f"INGEST_BUNDLE_FILES = {deploy.INGEST_BUNDLE_FILES[:2]!r}\n"
        with tempfile.TemporaryDirectory() as tmp, mock.patch("sys.stdout", io.StringIO()) as out, \
                mock.patch.object(deploy, "SRC", self.ingest_root(tmp, listing=listing, prices=False, replay=False,
                                                                  copies=("CARD_VERSIONS", "BUILDS_POLICY"))):
            deploy.check_ingest_bundle()
        self.assertIn("holds card_versions.json and game_builds_policy.json.", out.getvalue())

    def test_a_bundle_list_that_cannot_be_read_stops_the_deploy(self):
        good = 'INGEST_BUNDLE_FILES = (("card_versions.json", "CARD_VERSIONS"),)\n'
        for listing, text in (("", "predates the bundle check"),
                              ("x = (", "cannot read"),
                              ("INGEST_BUNDLE_FILES = ()\n", "non-empty tuple"),
                              ("INGEST_BUNDLE_FILES = tuple(NAMES)\n", "not a literal"),
                              ("INGEST_BUNDLE_FILES += (1,)\n", "not a literal"),
                              (good + "INGEST_BUNDLE_FILES += ()\n", "more than once"),
                              (good + good, "more than once"),
                              ('INGEST_BUNDLE_FILES = ("card_versions.json",)\n', "non-empty tuple"),
                              ('INGEST_BUNDLE_FILES = (("card_versions.json",),)\n', "non-empty tuple"),
                              ('INGEST_BUNDLE_FILES = (("card_versions.json", 1),)\n', "non-empty tuple"),
                              ('INGEST_BUNDLE_FILES = (("card_versions.json", "A"), ("card_versions.json", "B"))\n',
                               "twice"),
                              ('INGEST_BUNDLE_FILES = (("card_versions.json", "A"), ("relic_prices.json", "A"))\n',
                               "twice")):
            with self.subTest(listing=listing), tempfile.TemporaryDirectory() as tmp:
                with mock.patch.object(deploy, "SRC", self.ingest_root(tmp, listing=listing)):
                    with self.assertRaisesRegex(deploy.DeployError, text):
                        deploy.check_ingest_bundle()

    def test_a_stack_without_the_bundler_stops_the_deploy(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = self.ingest_root(tmp)
            (root / "infra" / "slay_my_stats" / "slay_my_stats_stack.py").write_text("class Other:\n    pass\n")
            with mock.patch.object(deploy, "SRC", root):
                with self.assertRaisesRegex(deploy.DeployError, "_CopyIngestSources"):
                    deploy.check_ingest_bundle()

    def test_a_missing_committed_art_folder_stops_the_deploy(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = self.ingest_root(tmp)
            (root / "encounter_art").rmdir()
            with mock.patch.object(deploy, "SRC", root):
                with self.assertRaisesRegex(deploy.DeployError, "Missing art folder"):
                    deploy.check_data_inputs()

    def test_the_real_commit_passes_the_ingest_bundle_check(self):
        with mock.patch.object(deploy, "SRC", REPO):
            deploy.check_ingest_bundle()

    def test_first_deploy_seeds_from_existing_s3_objects(self):
        self.s3.get_object.side_effect = ClientError({"Error": {"Code": "NoSuchKey"}}, "GetObject")
        self.s3.get_paginator.return_value.paginate.return_value = [
            {"Contents": [{"Key": self.key, "ETag": '"abc"'}, {"Key": "index.html", "ETag": '"extra"'}]},
        ]
        self.s3.put_object.return_value = {"ETag": '"baseline"'}
        self.assertEqual(deploy.read_art_manifest(self.s3, self.bucket, self.art), (self.art, '"baseline"'))
        self.assertEqual(json.loads(self.s3.put_object.call_args.kwargs["Body"]), self.art)
        self.assertEqual(self.s3.put_object.call_args_list[0].kwargs["IfNoneMatch"], "*")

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
        src, stamps = self.built_src(), []
        with mock.patch("boto3.client", return_value=self.s3), mock.patch.object(deploy, "run", fake_build), \
                mock.patch.object(deploy, "SRC", src), \
                mock.patch.object(deploy, "art_digests", return_value=self.art), \
                mock.patch.object(deploy, "upload_changed_dist", lambda pending: stamps.append(read_build_stamp(src)) or []), \
                mock.patch.object(deploy, "upload_art_object", calls.upload), \
                mock.patch.object(deploy, "invalidate", calls.invalidate):
            self.s3.attach_mock(calls, "deploy")
            deploy.validate_site("prod")
            deploy.deploy_site("prod")
        self.check_ui.assert_called_once()   # prod still goes through the gate (it skips itself there)
        self.assertEqual([entry[0] for entry in self.s3.mock_calls],
                         ["get_object", "deploy.upload", "deploy.invalidate", "put_object"])
        calls.invalidate.assert_called_once_with(["/" + self.key])
        self.assertEqual(self.s3.put_object.call_args.kwargs["IfMatch"], '"old"')
        self.assertEqual([s["stage"] for s in stamps], ["prod"])   # build.json is in dist/ before the upload

    def _deploy_site(self, stage, dist):
        self.s3.get_object.return_value = {"Body": io.BytesIO(b'{}'), "ETag": '"old"'}
        self.s3.put_object.return_value = {"ETag": '"new"'}
        invalidate = mock.Mock()
        src, stamps = self.built_src(), []
        with mock.patch("boto3.client", return_value=self.s3), mock.patch.object(deploy, "run", fake_build), \
                mock.patch.object(deploy, "SRC", src), \
                mock.patch.object(deploy, "art_digests", return_value=self.art), \
                mock.patch.object(deploy, "upload_changed_dist", lambda pending: stamps.append(read_build_stamp(src)) or dist), \
                mock.patch.object(deploy, "upload_art_object"), \
                mock.patch.object(deploy, "invalidate", invalidate):
            deploy.validate_site(stage)
            deploy.deploy_site(stage)
        self.assertEqual([s["stage"] for s in stamps], [stage])   # build.json is in dist/ before the upload
        self.check_ui.assert_called_once()
        self.assertEqual(self.check_ui.call_args.args[0], stage)
        return invalidate

    def test_gamma_never_invalidates_but_records_art(self):
        invalidate = self._deploy_site("gamma", ["index.html"])
        invalidate.assert_not_called()
        self.assertEqual(self.s3.put_object.call_args.kwargs["IfMatch"], '"old"')

    def test_hashed_files_are_not_invalidated(self):
        invalidate = self._deploy_site("prod", ["app.3fa91c20ab.js", "dashboard.0123456789.css", "index.html"])
        invalidate.assert_called_once_with(["/" + self.key, "/index.html"])


class SiteUpload(unittest.TestCase):
    """The upload order, and the invalidation a dead deploy still owes. upload_changed_dist is the real one."""
    HASHED = "app.0123456789.js"
    FILES = ("about.html", HASHED, "asset-manifest.json", "index.html", "zz.png")

    def setUp(self):
        src, git = tempfile.TemporaryDirectory(), tempfile.TemporaryDirectory()
        self.addCleanup(src.cleanup)
        self.addCleanup(git.cleanup)
        self.src = Path(src.name)
        (self.src / "dist").mkdir()
        for name in self.FILES:
            (self.src / "dist" / name).write_text(name)
        self.remote, self.sent, self.invalidations = {}, [], []
        self.fail_upload = self.fail_invalidation = None
        for name, value in (("SRC", self.src), ("run", self.run_aws), ("invalidate", self.invalidate),
                            ("_git_common", lambda: Path(git.name)), ("art_digests", mock.Mock(return_value={})),
                            ("read_art_manifest", mock.Mock(return_value=({}, "e")))):
            p = mock.patch.object(deploy, name, value)
            p.start()
            self.addCleanup(p.stop)
        for p in (mock.patch("boto3.client"), mock.patch("sys.stdout", io.StringIO())):
            p.start()
            self.addCleanup(p.stop)

    def run_aws(self, args, **kw):
        if args[1] == "s3api":
            return mock.Mock(stdout=json.dumps([[k, f'"{v}"'] for k, v in self.remote.items()] or None))
        key = args[4].split("/", 3)[3]
        if key == self.fail_upload:
            raise deploy.DeployError("upload died")
        self.sent.append(key)
        self.remote[key] = hashlib.md5(Path(args[3]).read_bytes()).hexdigest()

    def invalidate(self, paths):
        if self.fail_invalidation:
            raise deploy.DeployError("invalidation died")
        self.invalidations.append(sorted(paths))

    def deploy(self, commit="a", stage="prod"):
        self.sent.clear()
        deploy.deploy_site(stage, commit * 40)

    def pending(self, stage="prod"):
        return deploy._pending_invalidation_file(stage)

    def test_pages_go_after_what_they_point_to_and_build_json_last(self):
        self.deploy()
        self.assertEqual(self.sent, [self.HASHED, "zz.png", "about.html", "asset-manifest.json", "index.html",
                                     "build.json"])

    def test_index_html_goes_after_every_other_page(self):
        keys = ["build.json", "index.html", "page-runs.html", "zz.html", self.HASHED]
        self.assertEqual(sorted(keys, key=deploy.upload_order),
                         [self.HASHED, "page-runs.html", "zz.html", "index.html", "build.json"])

    OWED = ["/about.html", "/asset-manifest.json", "/build.json", "/index.html", "/zz.png"]

    def test_a_failed_invalidation_is_owed_to_the_next_deploy_until_it_succeeds(self):
        self.fail_invalidation = True
        with self.assertRaises(deploy.DeployError):
            self.deploy()
        self.fail_invalidation = False
        self.deploy("b")
        self.assertEqual(self.sent, ["build.json"])
        self.assertEqual(self.invalidations, [self.OWED])
        self.assertFalse(self.pending().exists())
        self.deploy("c")
        self.assertEqual(self.invalidations[-1], ["/build.json"])

    def test_a_deploy_that_dies_mid_upload_still_owes_what_it_sent(self):
        self.fail_upload = "index.html"
        with self.assertRaises(deploy.DeployError):
            self.deploy()
        self.assertIn("about.html", self.sent)
        self.fail_upload = None
        self.deploy("b")
        self.assertNotIn("about.html", self.sent)
        self.assertEqual(self.invalidations, [self.OWED])

    def test_an_unreadable_record_invalidates_everything(self):
        self.pending().write_text("[\"ind", encoding="utf-8")
        self.deploy()
        self.assertEqual(self.invalidations, [["/*"]])
        self.assertFalse(self.pending().exists())

    def test_gamma_keeps_no_record_and_leaves_prods_alone(self):
        deploy.note_pending_invalidation(self.pending(), ["index.html"])
        self.deploy(stage="gamma")
        self.assertEqual(self.invalidations, [])
        self.assertFalse(self.pending("gamma").exists())
        self.assertEqual(deploy.read_pending_invalidation(self.pending()), ["index.html"])

    def test_art_is_sent_again_after_a_failed_invalidation(self):
        self.fail_invalidation = True
        with mock.patch.object(deploy, "art_digests", return_value={"card_final/a.webp": "ab"}), \
                mock.patch.object(deploy, "upload_art_object"), \
                mock.patch.object(deploy, "save_art_manifest") as save:
            with self.assertRaises(deploy.DeployError):
                self.deploy()
        save.assert_not_called()


class IngestTestGate(unittest.TestCase):
    """A push that changes run.py, the Lambda or the tests runs the ingest suite first; a failure aborts it."""
    OK = "help invariants: scanned 12 local runs with help data, 0 violations\nRan 41 tests in 3.2s\n\nOK\n"

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        for target, new in (("LOCAL", self.root), ("SRC", self.root)):
            p = mock.patch.object(deploy, target, new)
            p.start()
            self.addCleanup(p.stop)
        p = mock.patch.object(deploy, "_tests_ok_file", return_value=self.root / "tests-ok")
        p.start()
        self.addCleanup(p.stop)
        self.gate_file(f"TEST_MODULES = {deploy.TEST_MODULES!r}\nTEST_MODULE = TEST_MODULES[0]\n")

    def gate_file(self, text):
        """The exported commit's tools/deploy.py, which holds the gate's lists."""
        (self.root / "tools").mkdir(exist_ok=True)
        (self.root / "tools" / "deploy.py").write_text(text, encoding="utf-8")

    def modules_run(self, popen):
        return [c.args[0][-1] for c in popen.call_args_list]

    def test_an_older_commit_runs_only_the_modules_it_lists(self):
        self.gate_file('TEST_MODULES = ("m.one", "m.two", "m.three")\nTEST_MODULE = TEST_MODULES[0]\n')
        self.assertEqual(self.modules_run(self.gate(["run.py"])[0]), ["m.one", "m.two", "m.three"])

    def test_a_single_test_module_works(self):
        self.gate_file('TEST_MODULE = "m.only"\n')
        self.assertEqual(self.modules_run(self.gate(["run.py"])[0]), ["m.only"])

    def test_skips_are_the_ones_the_commit_allows(self):
        out = self.OK.replace("Ran 41", "test_a (m.C.test_a) ... skipped 'x'\nRan 41")
        self.gate_file('TEST_MODULE = "m.only"\nWHY = "w"\nALLOWED_SKIPS: dict[str, str] = {"test_a": WHY}\n')
        self.assertIn("1 skipped", self.gate(["run.py"], out=out)[1])
        self.gate_file('TEST_MODULE = "m.only"\n')
        with self.assertRaises(deploy.DeployError):
            self.gate(["run.py"], out=out)

    def test_a_missing_or_unreadable_list_fails(self):
        for text in ("", "x = (", "TEST_MODULES = ()", "TEST_MODULES = tuple(NAMES)", "TEST_MODULES = ('a', B)",
                     "TEST_MODULE = NAME", "TEST_MODULE = 'm'\nALLOWED_SKIPS = dict(a='b')",
                     "TEST_MODULE = 'm'\nALLOWED_SKIPS = {**OLD}", None):
            with self.subTest(text=text):
                if text is None:
                    (self.root / "tools" / "deploy.py").unlink()
                else:
                    self.gate_file(text)
                with self.assertRaisesRegex(deploy.DeployError, "Tests failed"):
                    self.gate(["run.py"])
                self.assertFalse((self.root / "tests-ok").exists())

    def test_this_checkouts_own_lists_are_readable(self):
        with mock.patch.object(deploy, "SRC", REPO):
            self.assertEqual(deploy.gate_lists(), (deploy.TEST_MODULES, set(deploy.ALLOWED_SKIPS)))

    def gate(self, changed, code=0, out=OK):
        with mock.patch.object(deploy, "test_files_changed", return_value=changed), \
             mock.patch.object(deploy.shutil, "which", side_effect=lambda x: x), \
             mock.patch.object(deploy.subprocess, "Popen") as popen, \
             mock.patch("sys.stdout", io.StringIO()) as printed:
            def fresh(*a, **k):
                m = mock.MagicMock()
                m.stdout, m.args = iter(out.splitlines(True)), []
                m.wait.return_value = code
                return m
            popen.side_effect = fresh
            deploy.check_tests("a" * 40)
        return popen, printed.getvalue()

    def test_runs_when_run_py_changed(self):
        popen, printed = self.gate(["run.py"])
        self.assertEqual(popen.call_count, 4)
        self.assertEqual([c.args[0][1:] for c in popen.call_args_list],
                         [["-m", "unittest", "-v", "infra.tests.test_ingest"],
                          ["-m", "unittest", "-v", "infra.tests.test_measured"],
                          ["-m", "unittest", "-v", "infra.tests.test_log_health"],
                          ["-m", "unittest", "-v", "infra.tests.test_growth"]])
        self.assertIn("Tests: 164 passed (41 + 41 + 41 + 41), 0 skipped; help invariants scanned 12 runs", printed)
        self.assertEqual((self.root / "tests-ok").read_text(), "a" * 40)

    def test_runs_when_the_change_is_unknown(self):
        self.assertEqual(self.gate(None)[0].call_count, len(deploy.TEST_MODULES))

    def test_skipped_for_a_site_only_push(self):
        popen, _ = self.gate([])
        self.assertEqual(popen.call_count, 0)
        self.assertFalse((self.root / "tests-ok").exists())

    def test_a_failing_test_aborts_and_records_nothing(self):
        with self.assertRaises(deploy.DeployError) as cm:
            self.gate(["run.py"], code=1, out="FAIL: test_x\nRan 41 tests in 3.2s\n\nFAILED (failures=1)\n")
        self.assertIn("Tests failed", str(cm.exception))
        self.assertFalse((self.root / "tests-ok").exists())

    def test_a_skipped_test_not_on_the_allowlist_aborts(self):
        out = self.OK.replace("Ran 41", "test_a (m.C.test_a) ... skipped 'no local run copies'\nRan 41")
        with self.assertRaises(deploy.DeployError) as cm:
            self.gate(["run.py"], out=out)
        self.assertIn("test_a", str(cm.exception))
        self.assertFalse((self.root / "tests-ok").exists())

    def test_an_allowlisted_skip_passes(self):
        out = self.OK.replace("Ran 41", "test_a (m.C.test_a) ... skipped 'x'\nRan 41")
        self.gate_file(f"TEST_MODULES = {deploy.TEST_MODULES!r}\nALLOWED_SKIPS = {{'test_a': 'reason'}}\n")
        self.assertIn(f"{len(deploy.TEST_MODULES)} skipped", self.gate(["run.py"], out=out)[1])

    def test_a_zero_or_missing_scan_aborts(self):
        for out in (self.OK.replace("scanned 12", "scanned 0"), "Ran 41 tests in 3.2s\n\nOK\n"):
            with self.assertRaises(deploy.DeployError):
                self.gate(["run.py"], out=out)

    def test_the_gate_points_the_tests_at_the_repo_folders_runs(self):
        popen, _ = self.gate(["run.py"])
        self.assertEqual(popen.call_args.kwargs["env"]["SMS_REPO_FOLDER"], str(self.root))

    def test_the_real_runs_scan_is_not_allowlisted(self):
        self.assertNotIn("test_help_invariants_hold_on_every_local_run_with_help", deploy.ALLOWED_SKIPS)

    def test_a_suite_that_runs_nothing_aborts(self):
        with self.assertRaises(deploy.DeployError):
            self.gate(["run.py"], out="Ran 0 tests in 0.0s\n\nOK\n")

    def test_the_change_list_watches_run_py_lambda_and_tests(self):
        self.assertEqual(set(deploy.TEST_FILES), {"run.py", "relic_rolls.py", "shop_prices_seed.py", "shop_balance.py", "relic_prices.json",
                                                  "card_shop.json", "infra/lambda", "infra/tests",
                                                  "tools/power_curve/derive_telemetry.py",
                                                  "tools/power_curve/fight_hp.py", "tools/power_curve/kept.py",
                                                  "tools/power_curve/concoct_checked.json",
                                                  "tools/deploy.py"})

    def test_the_measured_suite_with_the_derivation_guard_is_in_the_gate(self):
        self.assertIn("infra.tests.test_measured", deploy.TEST_MODULES)
        src = (REPO / "infra" / "tests" / "test_measured.py").read_text(encoding="utf-8")
        self.assertIn("class DerivationVersionGuard(", src)

    def test_the_log_health_suite_is_in_the_gate(self):
        self.assertIn("infra.tests.test_log_health", deploy.TEST_MODULES)

    def test_a_failing_second_suite_aborts_and_records_nothing(self):
        runs = iter([(0, self.OK), (1, "FAIL: test_y\nRan 5 tests in 1s\n\nFAILED (failures=1)\n")])
        with mock.patch.object(deploy, "test_files_changed", return_value=["run.py"]), \
             mock.patch.object(deploy.shutil, "which", side_effect=lambda x: x), \
             mock.patch.object(deploy.subprocess, "Popen") as popen, \
             mock.patch("sys.stdout", io.StringIO()):
            def nxt(*a, **k):
                code, out = next(runs)
                m = mock.MagicMock()
                m.stdout, m.args = iter(out.splitlines(True)), []
                m.wait.return_value = code
                return m
            popen.side_effect = nxt
            with self.assertRaises(deploy.DeployError) as cm:
                deploy.check_tests("a" * 40)
        self.assertIn("infra.tests.test_measured", str(cm.exception))
        self.assertFalse((self.root / "tests-ok").exists())

    def test_a_skip_with_a_docstring_is_still_seen(self):
        out = ("test_a (m.C.test_a)\nDoes a thing. ... skipped 'x'\ntest_b (m.C.test_b) ... ok\n"
               "test_c (m.C.test_c)\nDoc. ... ok\n")
        self.assertEqual(deploy.parse_skips(out), ["test_a"])
        out = self.OK.replace("Ran 41", "test_a (m.C.test_a)\nDoes a thing. ... skipped 'x'\nRan 41")
        with self.assertRaises(deploy.DeployError) as cm:
            self.gate(["run.py"], out=out)
        self.assertIn("test_a", str(cm.exception))

    def test_the_no_local_logs_skips_are_allowed(self):
        for t in ("test_a_stored_run_gets_numbers_from_its_stored_log", "test_an_upload_carries_them_on_the_run",
                  "test_card_table_matches_the_report", "test_floors_match_export_measured"):
            self.assertIn(t, deploy.ALLOWED_SKIPS)

    def test_a_change_to_only_derive_telemetry_is_reported(self):
        with tempfile.TemporaryDirectory() as d:
            def g(*a):
                return subprocess.run(["git", "-C", d, *a], check=True, capture_output=True, text=True).stdout.strip()
            g("init", "-q")
            g("config", "user.email", "t@t")
            g("config", "user.name", "t")
            f = Path(d) / "tools" / "power_curve" / "derive_telemetry.py"
            f.parent.mkdir(parents=True)
            f.write_text("x = 1\n")
            g("add", "-A")
            g("commit", "-qm", "a")
            ok = g("rev-parse", "HEAD")
            f.write_text("x = 1\n# note\n")
            g("commit", "-qam", "b")
            (self.root / "tests-ok").write_text(ok)
            with mock.patch.object(deploy, "_HERE", Path(d)):
                self.assertEqual(deploy.test_files_changed(g("rev-parse", "HEAD")),
                                 ["tools/power_curve/derive_telemetry.py"])


class SealBuildsTests(unittest.TestCase):
    """The deploy seals snapshot versions in the data bucket's build registry (builds.py)."""

    def setUp(self):
        sys.path.insert(0, str(REPO / "infra" / "lambda" / "ingest"))
        self.builds = deploy._build_registry_module()

        class Store:
            def __init__(self):
                self.objects, self.n = {}, 0

            def get(self, key):
                return self.objects.get(key)

            def put(self, key, data, meta, if_match):
                cur = self.objects.get(key)
                if (cur[2] if cur else None) != if_match:
                    raise self_outer.builds.Conflict()
                self.n += 1
                self.objects[key] = (data, 0, f"e{self.n}", meta)

        self_outer = self
        self.store = Store()

    def registry(self):
        return self.builds._unpack(self.store.get(self.builds.REGISTRY_KEY)[0])

    def test_a_build_id_the_registry_lacks_is_added_with_a_loud_warning(self):
        self.store.put(self.builds.REGISTRY_KEY, self.builds._pack(
            {"versions": {"v0.115.0": {"build_ids": ["1"], "source": "steam"}}, "lookups": {}, "conflicts": {}}), {}, None)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            warnings = deploy.seal_builds("gamma", store=self.store, sealed={"v0.115.0": "2", "v0.114.0": "7"})
        self.assertEqual(len(warnings), 1)
        self.assertIn("WARNING", out.getvalue())
        doc = self.registry()
        self.assertEqual(doc["versions"]["v0.115.0"]["build_ids"], ["1", "2"])
        self.assertTrue(doc["versions"]["v0.115.0"]["sealed"])
        self.assertEqual((doc["versions"]["v0.114.0"]["source"], doc["versions"]["v0.114.0"]["build_ids"]), ("files", ["7"]))

    def test_a_matching_build_id_seals_without_a_warning_and_the_deploy_never_fails_on_it(self):
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(deploy.seal_builds("gamma", store=self.store, sealed={"v0.115.0": "2"}), [])
            self.assertEqual(deploy.seal_builds("gamma", store=self.store, sealed={"v0.115.0": "2"}), [])

            class Broken:
                def get(self, key):
                    raise OSError("down")
            self.assertEqual(deploy.seal_builds("gamma", store=Broken(), sealed={"v0.115.0": "2"}), [])
        self.assertTrue(self.registry()["versions"]["v0.115.0"]["sealed"])

    def test_sealed_builds_reads_only_snapshots_with_a_recorded_steam_build(self):
        with tempfile.TemporaryDirectory() as t:
            root = Path(t)
            (root / "game_builds").mkdir()
            (root / "game_builds" / "v0.115.0.json").write_text("{}")
            (root / "local_data" / "build_watch").mkdir(parents=True)
            (root / "local_data" / "build_watch" / "state.json").write_text(json.dumps({"seen": {
                "a": {"version": "v0.115.0", "steam_buildid": "27301894"},
                "b": {"version": "v0.116.0", "steam_buildid": "5"},      # no snapshot
                "c": {"version": "v0.115.0"}, "d": "junk"}}))
            with mock.patch.object(deploy, "LOCAL", root):
                self.assertEqual(deploy.sealed_builds(), {"v0.115.0": "27301894"})


if __name__ == "__main__":
    unittest.main()
