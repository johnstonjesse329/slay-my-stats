"""Reusing validation's cdk diff and synthesized assembly in the live phase (tools/deploy.py), and the
browser-check scheduling that rides with the same change."""
import io
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(REPO / "tools")]

import deploy  # noqa: E402
import ui_checks  # noqa: E402

GAMMA, PROD = deploy.STAGES["gamma"][2], deploy.STAGES["prod"][2]
SHA = "a" * 40
TARGET = ("111122223333", "us-west-2")


def diff_text(stack, changed):
    body = "Resources\n[~] AWS::Lambda::Function Fn\n" if changed else "There were no differences\n"
    return (f"Stack {stack} (aws://{TARGET[0]}/{TARGET[1]})\n{body}\n"
            f"Number of stacks with differences: {1 if changed else 0}\n")


def make_assembly(folder: Path, stack: str) -> Path:
    folder.mkdir(parents=True)
    (folder / "manifest.json").write_text("{}", encoding="utf-8")
    (folder / f"{stack}.template.json").write_text('{"Resources": {}}', encoding="utf-8")
    (folder / "asset.abc").mkdir()
    (folder / f"{stack}.assets.json").write_text(
        json.dumps({"files": {"h": {"source": {"path": "asset.abc"}}}, "dockerImages": {}}), encoding="utf-8")
    return folder


class Base(unittest.TestCase):
    stack = GAMMA

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.git = self.root / "git"
        self.git.mkdir()
        self.main = self.root / "main"
        self.main.mkdir()
        self.export = self.root / "export"
        make_assembly(self.export / "infra" / "cdk.out", self.stack)
        timings = deploy.Timings()
        for name, val in (("_git_common", lambda: self.git), ("main_checkout", lambda: self.main),
                          ("current_aws_target", lambda: TARGET), ("_cdk_env", lambda: {}),
                          ("SRC", self.export), ("STACK_NAME", self.stack), ("CURRENT_COMMIT", SHA),
                          ("TIMINGS", timings)):
            p = mock.patch.object(deploy, name, new=val)
            p.start()
            self.addCleanup(p.stop)
        out = mock.patch("sys.stdout", new=io.StringIO())
        out.start()
        self.addCleanup(out.stop)

    def validate(self, changed, text=None):
        """Run the validation's diff with cdk faked: returns the recorded dict for the stage."""
        stage = deploy._stage_of_stack()
        fake = mock.Mock(stdout=text if text is not None else diff_text(self.stack, changed))
        with mock.patch.object(deploy, "run", return_value=fake):
            deploy.deploy_infra(apply=False)
        f = deploy._diff_record_file()
        return json.loads(f.read_text(encoding="utf-8")).get(stage) if f.exists() else None

    def live(self, yes="1", asked=None):
        calls = []

        def fake_run(args, **kw):
            calls.append(list(args))
            return mock.Mock(stdout=diff_text(self.stack, True))

        with mock.patch.object(deploy, "run", side_effect=fake_run), \
                mock.patch.dict("os.environ", {"DEPLOY_YES": yes}), \
                mock.patch.object(deploy, "ask", return_value=True) as ask:
            deploy.deploy_infra()
        return calls, ask

    def rewrite(self, **changes):
        f = deploy._diff_record_file()
        recs = json.loads(f.read_text(encoding="utf-8"))
        recs[deploy._stage_of_stack()].update(changes)
        f.write_text(json.dumps(recs), encoding="utf-8")


class Accepted(Base):
    def test_validation_keeps_the_record_and_a_copy_of_the_assembly(self):
        rec = self.validate(True)
        self.assertEqual((rec["commit"], rec["changed"], rec["account"], rec["region"]), (SHA, True, *TARGET))
        self.assertTrue((self.main / deploy.DIFF_ASSEMBLY_DIR / "gamma" / "manifest.json").is_file())
        self.assertIn("AWS::Lambda::Function", rec["diff"])

    def test_no_changes_reused_skips_diff_and_deploy(self):
        self.validate(False)
        calls, _ = self.live()
        self.assertEqual(calls, [])
        notes = {r["step"]: r["note"] for r in deploy.TIMINGS.rows}
        self.assertIn("reused validation diff", notes["cdk diff"])
        self.assertIn("reused", notes["cdk deploy"])

    def test_changes_reused_asks_and_deploys_the_saved_assembly_directly_on_gamma(self):
        self.validate(True)
        calls, _ = self.live()
        self.assertEqual(len(calls), 1)
        args = calls[0]
        self.assertEqual(args[:3], ["cdk", "deploy", GAMMA])
        self.assertEqual(args[args.index("--app") + 1], str(self.main / deploy.DIFF_ASSEMBLY_DIR / "gamma"))
        self.assertIn("--method=direct", args)
        self.assertIn("--require-approval", args)

    def test_changes_reused_still_asks_without_deploy_yes(self):
        self.validate(True)
        with mock.patch.object(deploy, "run", return_value=mock.Mock(stdout="")) as run, \
                mock.patch.dict("os.environ", {"DEPLOY_YES": ""}), \
                mock.patch.object(deploy, "ask", return_value=False) as ask:
            with self.assertRaises(deploy.DeployError):
                deploy.deploy_infra()
        ask.assert_called_once()
        run.assert_not_called()

    def test_a_deploy_stamps_the_last_deploy_file(self):
        self.validate(True)
        self.live()
        self.assertTrue(deploy._last_deploy_file().exists())

    def test_the_second_validation_replaces_the_first_assembly(self):
        self.validate(True)
        marker = self.main / deploy.DIFF_ASSEMBLY_DIR / "gamma" / "old.txt"
        marker.write_text("x")
        self.validate(True)
        self.assertFalse(marker.exists())


class Rejected(Base):
    def assertFresh(self, why):
        """The live phase falls back to the old path: a fresh cdk diff, then the normal synthesizing deploy."""
        calls, _ = self.live()
        self.assertEqual([c[1] for c in calls], ["diff", "deploy"], why)
        self.assertNotIn("--app", calls[1])
        self.assertIn("--method=direct", calls[1])   # gamma

    def test_stale_record(self):
        self.validate(False)
        self.rewrite(saved_ns=time.time_ns() - 31 * 60 * 10**9)
        self.assertFresh("stale")

    def test_other_sha(self):
        self.validate(False)
        deploy.CURRENT_COMMIT = "b" * 40
        self.assertFresh("sha")

    def test_other_stage(self):
        self.validate(False)
        self.rewrite(stage="prod")
        self.assertFresh("stage")

    def test_other_stack(self):
        self.validate(False)
        self.rewrite(stack=PROD)
        self.assertFresh("stack")

    def test_other_account_or_region(self):
        self.validate(False)
        with mock.patch.object(deploy, "current_aws_target", lambda: ("999", "us-west-2")):
            self.assertFresh("account")
        with mock.patch.object(deploy, "current_aws_target", lambda: None):
            self.assertFresh("unknown")

    def test_an_intervening_deploy_of_any_stack(self):
        self.validate(False)
        deploy.note_deploy_finished()   # e.g. --feedback-table or another stage
        self.assertFresh("deploy since")

    def test_missing_assembly(self):
        self.validate(False)
        import shutil
        shutil.rmtree(self.main / deploy.DIFF_ASSEMBLY_DIR / "gamma")
        self.assertFresh("missing")

    def test_assembly_missing_an_asset(self):
        self.validate(False)
        import shutil
        shutil.rmtree(self.main / deploy.DIFF_ASSEMBLY_DIR / "gamma" / "asset.abc")
        self.assertFresh("asset")

    def test_assembly_template_changed(self):
        self.validate(False)
        (self.main / deploy.DIFF_ASSEMBLY_DIR / "gamma" / f"{GAMMA}.template.json").write_text("{}")
        self.assertFresh("template")

    def test_no_record_at_all(self):
        self.assertFresh("none")

    def test_ambiguous_outcomes_are_never_recorded(self):
        for text in ("boom\n", "Stack %s (aws://1/r)\nsomething odd\n" % GAMMA,
                     diff_text(GAMMA, True).replace("with differences: 1", "with differences: 0"),
                     diff_text(GAMMA, False).replace("There were no differences", "hm")):
            self.assertIsNone(self.validate(True, text), text)

    def test_a_failed_diff_records_nothing(self):
        with mock.patch.object(deploy, "run", side_effect=deploy.DeployError("cdk exited with 1")):
            with self.assertRaises(deploy.DeployError):
                deploy.deploy_infra(apply=False)
        self.assertFalse(deploy._diff_record_file().exists())

    def test_a_record_for_the_prompting_commit_only(self):
        deploy.CURRENT_COMMIT = None
        self.assertIsNone(self.validate(False))


class ProdKeepsItsOwnWays(Base):
    stack = PROD

    def test_prod_validation_still_diffs_and_prod_deploy_has_no_direct_method(self):
        self.assertIsNotNone(self.validate(True))
        calls, _ = self.live(yes="prod")
        self.assertEqual(len(calls), 1)
        self.assertNotIn("--method=direct", calls[0])
        self.assertIn("--app", calls[0])

    def test_prod_fallback_has_no_direct_method(self):
        calls, _ = self.live(yes="prod")
        self.assertNotIn("--method=direct", calls[1])


class DeployStamp(unittest.TestCase):
    def test_stamps_strictly_increase(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.object(deploy, "_git_common", return_value=Path(d)):
            deploy.note_deploy_finished()
            a = int(deploy._last_deploy_file().read_text())
            with mock.patch.object(time, "time_ns", return_value=1):
                deploy.note_deploy_finished()
            self.assertGreater(int(deploy._last_deploy_file().read_text()), a)


class ReuseByFile(unittest.TestCase):
    """A job's pass holds while the committed files it depends on do, on a real git history."""
    BASE = ("dashboard.css", "build_site.py", "run.py", "js/partners.js", "js/data.js", "site/feedback.js",
            "site/pages/about.html", "tools/check_popups.py", "tools/release.py", "tools/power_curve/power_curve.html",
            "tools/ui_checks.py", "tools/serve_site.py", "infra/lambda/ingest/handler.py", "tools/art_manifest.py")
    # What these sources load; every other .py file is a comment.
    CODE = {"tools/ui_checks.py": "S = 'check_popups.py'", "tools/serve_site.py": "import handler\nimport art_manifest"}

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.repo = Path(tmp.name) / "repo"
        self.repo.mkdir()
        self.git("init", "-q", "-b", "main")
        self.commit(*self.BASE)
        for target, new in (("LOCAL", self.repo), ("_proof_file", lambda: Path(tmp.name) / "proof.json")):
            p = mock.patch.object(deploy, target, new)
            p.start()
            self.addCleanup(p.stop)
        self.jobs = ui_checks.plan_jobs(ui_checks.select(None))
        deploy.record_ui_proofs(self.jobs, self.key())

    def git(self, *args):
        return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", "-c", "core.autocrlf=false",
                               "-c", "core.hooksPath=none", *args], cwd=self.repo, check=True,
                              capture_output=True, text=True).stdout.strip()

    def commit(self, *paths, text="1"):
        for path in paths:
            f = self.repo / path
            f.parent.mkdir(parents=True, exist_ok=True)
            body = f"{self.CODE.get(path, '')}\n# {text}\n" if path.endswith(".py") else f"{path} {text}"
            f.write_text(body, encoding="utf-8")
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "c")

    def key(self):
        return {"tree": self.git("rev-parse", "HEAD^{tree}"), "borrowed": "b", "users": "u", "env": "e"}

    def rerun(self, *paths):
        """(the jobs that run after changing `paths`, why)."""
        self.commit(*paths, text="2")
        _, todo, why = deploy.reusable_jobs(self.jobs, self.key())
        return todo, why

    def test_two_branches_with_unrelated_files_merged_are_reused(self):
        self.git("checkout", "-q", "-b", "other")
        self.commit("docs/x.md", "infra/lambda/ingest/unused.py", "README.md")
        self.git("checkout", "-q", "main")
        self.commit("tools/test_x.py", "tools/release.py", "tools/power_curve/power_curve.html")
        self.git("merge", "-q", "--no-ff", "-m", "m", "other")
        reused, todo, _ = deploy.reusable_jobs(self.jobs, self.key())
        self.assertEqual((len(reused), todo), (len(self.jobs), []))

    def test_files_every_job_depends_on_rerun_all(self):
        for path in ("dashboard.css", "js/data.js", "run.py", "build_site.py", "site/feedback.js",
                     "site/pages/about.html", "tools/brand_new.json", "js/brand-new.js",
                     "tools/art_manifest.py"):
            todo, why = self.rerun(path)
            self.assertEqual(todo, self.jobs, path)
            self.assertIn(path, why)
            deploy.record_ui_proofs(self.jobs, self.key())

    def test_a_tool_the_build_and_checks_never_load_is_reused(self):
        todo, _ = self.rerun("tools/release.py", "tools/brand_new_tool.py")
        self.assertEqual(todo, [])

    def test_the_lambda_module_the_preview_server_imports_reruns_all(self):
        todo, why = self.rerun("infra/lambda/ingest/handler.py")
        self.assertEqual(todo, self.jobs)
        self.assertIn("infra/lambda/ingest/handler.py", why)

    def test_a_load_that_cannot_be_read_or_parsed_runs_everything(self):
        for code in ("import importlib\nimportlib.import_module(name)", "def ("):
            with mock.patch.dict(self.CODE, {"tools/serve_site.py": code}):
                todo, why = self.rerun("tools/serve_site.py")
            self.assertEqual(todo, self.jobs, code)
            self.assertIn("could not tell which committed files count", why)

    def test_a_check_script_reruns_its_jobs(self):
        todo, _ = self.rerun("tools/check_popups.py")
        self.assertEqual({j.check.name for j in todo}, {"popups"})

    def test_a_page_file_reruns_only_the_jobs_on_its_pages(self):
        todo, why = self.rerun("js/partners.js")
        want = [j for j in self.jobs
                if j.check.name == "bundle_smoke" or "partners" in ui_checks.job_pages(j)]
        self.assertEqual(todo, want)
        self.assertLess(len(todo), len(self.jobs))
        self.assertIn("js/partners.js", why)

    def test_a_record_of_the_old_shape_does_not_match(self):
        old = [{"job": deploy._job_id(j), **self.key(), "recorded_at": time.time()} for j in self.jobs]
        deploy._proof_file().write_text(json.dumps({"passes": old}), encoding="utf-8")
        _, todo, why = deploy.reusable_jobs(self.jobs, self.key())
        self.assertEqual(todo, self.jobs)
        self.assertIn("files this check depends on", why)

    def test_an_unlistable_tree_runs_everything(self):
        _, todo, why = deploy.reusable_jobs(self.jobs, {**self.key(), "tree": "0" * 40})
        self.assertEqual(todo, self.jobs)
        self.assertIn("could not tell which committed files count", why)


class ReuseOnThisRepo(unittest.TestCase):
    """The same on this repo's own committed files and check mapping, with real fingerprints of the ignored inputs.
    That a skipped, failed or could-not-run job is never recorded is covered in test_deploy.py's UiProofReuse:
    test_only_the_missing_jobs_run_and_a_failure_is_not_recorded, test_could_not_run_is_not_recorded and
    test_a_skip_switch_records_nothing_and_never_counts_as_a_full_pass."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.inputs = root / "inputs"     # stands in for the main checkout's ignored inputs
        (self.inputs / "local_data" / "users").mkdir(parents=True)
        subprocess.run(["git", "init", "-q"], cwd=self.inputs, check=True)
        (self.inputs / ".gitignore").write_text("card_data.json\nlocal_data/\n", encoding="utf-8")
        self.card_data = self.inputs / "card_data.json"
        self.profile = self.inputs / "local_data" / "users" / "profile.json"
        self.card_data.write_text('{"a": 1}\n', encoding="utf-8")
        self.profile.write_text('{"runs": 1}\n', encoding="utf-8")
        for target, new in (("LOCAL", REPO), ("_proof_file", lambda: root / "proof.json")):
            p = mock.patch.object(deploy, target, new)
            p.start()
            self.addCleanup(p.stop)
        self.tree = deploy.git("rev-parse", "--verify", "HEAD^{tree}", cwd=REPO)
        self.files = deploy._tree_files(self.tree)
        self.jobs = ui_checks.plan_jobs(ui_checks.select(None))
        deploy.record_ui_proofs(self.jobs, self.key())

    def key(self, tree=None):
        borrowed = deploy.borrowed_fingerprint(self.inputs, manifest=self.inputs / "no-art-manifest")
        self.assertTrue(borrowed)
        return {"tree": tree or self.tree, "borrowed": borrowed,
                "users": deploy._folder_digest(self.inputs / "local_data" / "users"), "env": "e"}

    def run_after(self, path):
        """The jobs that run after one committed file changes."""
        self.assertIn(path, self.files)
        changed = {**self.files, path: "100644 blob " + "1" * 40}
        real = deploy._tree_files
        with mock.patch.object(deploy, "_tree_files", lambda tree: changed if tree == "changed" else real(tree)):
            return deploy.reusable_jobs(self.jobs, self.key("changed"))[1]

    def test_nothing_changed_reuses_every_job(self):
        self.assertEqual(deploy.reusable_jobs(self.jobs, self.key())[1], [])

    def test_files_that_reach_every_page_rerun_every_job(self):
        for path in ("site/pages/about.html", "dashboard.css", "site/players.css", "shop_prices.json"):
            self.assertEqual(self.run_after(path), self.jobs, path)

    def test_a_page_specific_file_reruns_its_pages_jobs_and_no_others(self):
        todo = self.run_after("site/home-intro.html")
        self.assertEqual({j.check.name for j in todo}, {"layout_shift", "nav_overlap", "bundle_smoke"})
        self.assertEqual(todo, [j for j in self.jobs if "home" in ui_checks.job_pages(j)])

    def test_borrowed_data_reruns_every_job(self):
        self.card_data.write_text('{"a": 2}\n', encoding="utf-8")
        self.assertEqual(deploy.reusable_jobs(self.jobs, self.key())[1], self.jobs)

    def test_a_local_profile_reruns_every_job(self):
        self.profile.write_text('{"runs": 2}\n', encoding="utf-8")
        self.assertEqual(deploy.reusable_jobs(self.jobs, self.key())[1], self.jobs)


class UiScheduling(unittest.TestCase):
    def test_default_cap_is_nine(self):
        self.assertEqual(ui_checks.DEFAULT_CAP, 9)

    def test_default_cap_stays_nine_however_many_cores(self):
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("UI_CHECKS_CAP", None)
            with mock.patch.object(os, "cpu_count", return_value=64):
                self.assertEqual(ui_checks.default_cap(), 9)
        with mock.patch.dict(os.environ, {"UI_CHECKS_CAP": "4"}):
            self.assertEqual(ui_checks.default_cap(), 4)

    def test_longest_first_and_nothing_added_or_dropped(self):
        def job(name, est, w=1):
            return ui_checks.Job(ui_checks.Check(name, name + ".py", weight=w), (), name, est)
        jobs = [job("a", 5), job("b", 90), job("c", 40), job("d", 40, 3), job("e", 90)]
        order = ui_checks.schedule_order(jobs)
        self.assertEqual([j.label for j in order], ["b", "e", "d", "c", "a"])
        self.assertEqual(sorted(j.label for j in order), sorted(j.label for j in jobs))

    def test_real_plan_starts_with_the_slowest_job(self):
        jobs = ui_checks.plan_jobs(ui_checks.select(["dashboard.css"]))
        order = ui_checks.schedule_order(jobs)
        self.assertEqual(order[0].est, max(j.est for j in jobs))
        ests = [j.est for j in order]
        self.assertEqual(ests, sorted(ests, reverse=True))


if __name__ == "__main__":
    unittest.main()
