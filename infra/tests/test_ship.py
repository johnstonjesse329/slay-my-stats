"""tools/ship.py (plan, pin, push, watch), the non-interactive prompt contract in tools/deploy.py, and the
Claude push guard (tools/claude_push_guard.py). Touches no AWS: git runs on throwaway repos, and the deploy
is a fake child process.

    infra\\.venv\\Scripts\\python.exe -m unittest infra.tests.test_ship
"""
import atexit
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(REPO / "tools")]

import claude_push_guard as guard  # noqa: E402
import deploy  # noqa: E402
import ship  # noqa: E402

GIT_ENV = {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"}


def git(cwd, *args):
    p = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, env={**os.environ, **GIT_ENV})
    assert p.returncode == 0, f"git {args}: {p.stderr}"
    return p.stdout.strip()


def commit(cwd, name, msg=None):
    Path(cwd, name).write_text(name)
    git(cwd, "add", name)
    git(cwd, "commit", "-m", msg or f"add {name}")
    return head_sha(cwd)


def head_sha(cwd):
    """HEAD's commit read from the plain-clone .git folder (what `git rev-parse HEAD` prints), no spawn."""
    gd = Path(cwd, ".git")
    head = (gd / "HEAD").read_text().strip()
    if not head.startswith("ref: "):
        return head
    ref = gd / head[5:]
    return ref.read_text().strip() if ref.exists() else git(cwd, "rev-parse", "HEAD")


def _build_repos(root: Path):
    origin, work, other = root / "slay-my-stats-origin.git", root / "work", root / "other"
    git(root, "init", "--bare", "-b", "main", str(origin))
    git(root, "clone", str(origin), str(work))
    git(work, "checkout", "-b", "main")
    commit(work, "a")
    git(work, "push", "origin", "main")
    git(work, "branch", "gamma")
    git(work, "push", "origin", "gamma")
    git(root, "clone", str(origin), str(other))


_TEMPLATE = {}


def _template(kind="base"):
    """The fixture world, built once per process with real git (init/clone/push, and for "ahead" the real
    gamma_ahead) and copied per test."""
    if kind not in _TEMPLATE:
        d = Path(tempfile.mkdtemp(prefix=f"smst-ship-{kind}-")).resolve()
        _build_repos(d)
        if kind in ("ahead", "released"):
            r = Repos.__new__(Repos)
            r.root, r.origin, r.work, r.other = d, d / "slay-my-stats-origin.git", d / "work", d / "other"
            if kind == "ahead":
                r.gamma_ahead_real()
            else:
                import release
                with mock.patch.dict(release.MOD, {"ENTRY_CHECK": [sys.executable, "-c", "pass"]}):
                    ReleaseGate.release_built_real(r, d)
        _TEMPLATE[kind] = d
        atexit.register(_rm, str(d))  # git objects are read-only: a plain rmtree leaves them behind
    return _TEMPLATE[kind]


def _rm(path):
    def onerr(fn, p, exc):
        os.chmod(p, 0o700)
        fn(p)
    shutil.rmtree(path, onerror=onerr)


def _fix_urls(src, dst):
    """Rewrite the folder name in the few text files that carry it (remote URLs, worktree pointers)."""
    old, new = str(src), str(dst)
    pairs = ((old.replace("\\", "\\\\"), new.replace("\\", "\\\\")), (old, new), (Path(old).as_posix(), Path(new).as_posix()))
    files = [dst / "work" / ".git" / "config", dst / "other" / ".git" / "config", dst / "work" / ".git" / "FETCH_HEAD",
             dst / "release-wt" / ".git", dst / "work" / ".git" / "worktrees" / "release-wt" / "gitdir"]
    for f in files:
        if f.is_file():
            text = f.read_text(encoding="utf-8")
            for o, n in pairs:
                text = text.replace(o, n)
            os.chmod(f, 0o600)
            with open(f, "r+b") as fh:   # r+: a hidden .git file refuses a truncating open on Windows
                fh.seek(0)
                fh.write(text.encode("utf-8"))
                fh.truncate()


class Repos:
    """A bare origin, a work clone (main = gamma = A), and a second clone for moving the remote.

    Built once per process and copied into a fresh folder per test; only the clones' remote URLs name the
    folder, so those two config files are rewritten (no mutable state is shared between tests)."""

    def __init__(self, root: Path):
        self.root = root
        self.origin = root / "slay-my-stats-origin.git"
        self.work = root / "work"
        self.other = root / "other"
        self._copy("base")
        self.a = head_sha(self.work)

    def _copy(self, kind):
        tpl = _template(kind)
        for name in ("slay-my-stats-origin.git", "work", "other"):
            shutil.copytree(tpl / name, self.root / name, symlinks=True)
        if kind == "released":
            shutil.copytree(tpl / "release-wt", self.root / "release-wt", symlinks=True)
        _fix_urls(tpl, self.root)

    def checkout_gamma(self):
        """`git checkout gamma` from a clean main that equals gamma: only HEAD moves, so write it."""
        gd = self.work / ".git"
        if (gd / "HEAD").read_text().strip() == "ref: refs/heads/gamma":
            return
        if (gd / "HEAD").read_text().strip() == "ref: refs/heads/main" and \
                (gd / "refs/heads/main").read_text() == (gd / "refs/heads/gamma").read_text():
            (gd / "HEAD").write_text("ref: refs/heads/gamma\n")
        else:
            git(self.work, "checkout", "gamma")

    def gamma_ahead(self, with_merge=True):
        """Put gamma one merge ahead of main, on the remote; the work clone ends up on gamma. Copied from a
        fixture built once by gamma_ahead_real."""
        for name in ("slay-my-stats-origin.git", "work", "other"):
            _rm(self.root / name)
        self._copy("ahead")
        self.a = self.remote("main")   # the ahead fixture has its own A (same shape, different timestamps)
        return head_sha(self.work)

    def gamma_ahead_real(self):
        git(self.work, "checkout", "-b", "feat")
        commit(self.work, "f")
        self.checkout_gamma()
        git(self.work, "merge", "--no-ff", "feat", "-m", "Merge feat into gamma")
        git(self.work, "push", "origin", "gamma")
        return head_sha(self.work)

    def marker(self, sha):
        (self.work / ".git" / ship.GAMMA_OK_FILE).write_text(sha)

    def remote(self, branch):
        ref = self.origin / "refs" / "heads" / branch   # loose after a push; packed refs fall back to git
        return ref.read_text().strip() if ref.exists() else git(self.origin, "rev-parse", branch)

    def move_remote(self, branch, name):
        git(self.other, "fetch", "origin")
        git(self.other, "checkout", "-B", branch, f"origin/{branch}")
        sha = commit(self.other, name)
        git(self.other, "push", "origin", branch)
        return sha


def py(code):
    return [sys.executable, "-u", "-c", code]


SLOW_STEP = ("import sys,time\n"
             "print('::step slow start',flush=True)\n"
             "time.sleep({sleep})\n"
             "print('::step slow end ok',flush=True)\n"
             "sys.exit({rc})\n")


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        p = mock.patch.dict(os.environ, GIT_ENV)
        p.start()
        self.addCleanup(p.stop)

    def repos(self):
        return Repos(self.root)


class PromptContract(Base):
    def test_ask_exits_2_with_the_command_when_noninteractive(self):
        with mock.patch.dict(os.environ, {"DEPLOY_NONINTERACTIVE": "1"}), \
                mock.patch("sys.stderr", new=io.StringIO()) as err, mock.patch("sys.stdout", new=io.StringIO()):
            with self.assertRaises(SystemExit) as cm:
                deploy.ask("Deploy these infra changes?", "tools/ship.py prod --confirm-prod abc1234")
        self.assertEqual(cm.exception.code, 2)
        self.assertIn("tools/ship.py prod --confirm-prod abc1234", err.getvalue())

    def test_claudecode_alone_makes_a_prompt_exit_2(self):
        """Claude Code sets CLAUDECODE=1 in every command it runs, wherever the session started."""
        env = {k: v for k, v in os.environ.items() if k != "DEPLOY_NONINTERACTIVE"}
        env["CLAUDECODE"] = "1"
        with mock.patch.dict(os.environ, env, clear=True), mock.patch("sys.stderr", new=io.StringIO()), \
                mock.patch("sys.stdout", new=io.StringIO()):
            self.assertTrue(deploy.noninteractive())
            with self.assertRaises(SystemExit) as cm:
                deploy.ask("Q?", "RERUN")
        self.assertEqual(cm.exception.code, 2)

    def test_neither_variable_means_a_human(self):
        env = {k: v for k, v in os.environ.items() if k not in ("DEPLOY_NONINTERACTIVE", "CLAUDECODE")}
        with mock.patch.dict(os.environ, env, clear=True):
            self.assertFalse(deploy.noninteractive())

    def test_exit_2_under_git_hook_stdin_and_redirected_output(self):
        """pre-push owns stdin (ref lines) and its output is piped: no console is ever opened."""
        code = f"import sys; sys.path.insert(0, r'{REPO / 'tools'}'); import deploy; deploy.ask('Q?', 'RERUN THIS')"
        p = subprocess.run([sys.executable, "-c", code], input="refs/heads/gamma abc refs/heads/gamma def\n",
                           capture_output=True, text=True, timeout=30,
                           env={**os.environ, "DEPLOY_NONINTERACTIVE": "1"})
        self.assertEqual(p.returncode, 2)
        self.assertIn("RERUN THIS", p.stdout + p.stderr)

    def test_infra_prompt_names_the_prod_command(self):
        diff = mock.Mock(stdout="Stack changes\n")
        with mock.patch.dict(os.environ, {"DEPLOY_NONINTERACTIVE": "1", "DEPLOY_YES": "1"}), \
                mock.patch.object(deploy, "STACK_NAME", deploy.STAGES["prod"][2]), \
                mock.patch.object(deploy, "CURRENT_COMMIT", "abcdef1234567"), \
                mock.patch.object(deploy, "_cdk_env", return_value={}), mock.patch.object(deploy, "run", return_value=diff), \
                mock.patch("sys.stderr", new=io.StringIO()) as err, mock.patch("sys.stdout", new=io.StringIO()):
            with self.assertRaises(SystemExit) as cm:
                deploy.deploy_infra()
        self.assertEqual(cm.exception.code, 2)
        self.assertIn("tools/ship.py prod --confirm-prod abcdef1", err.getvalue())

    def test_feedback_and_edge_prompts_name_their_commands(self):
        for fn, want in ((deploy.deploy_feedback_table, "owner step, not for agents: DEPLOY_YES=feedback"), (deploy.deploy_edge_alarms, "owner step, not for agents: DEPLOY_YES=edge")):
            with mock.patch.dict(os.environ, {"DEPLOY_NONINTERACTIVE": "1"}), mock.patch.object(deploy, "_cdk_env", return_value={}), \
                    mock.patch.object(deploy, "run", return_value=mock.Mock(stdout="changes")), \
                    mock.patch("sys.stderr", new=io.StringIO()) as err, mock.patch("sys.stdout", new=io.StringIO()):
                with self.assertRaises(SystemExit) as cm:
                    fn()
            self.assertEqual(cm.exception.code, 2)
            self.assertIn(want, err.getvalue())

    def test_a_preset_answer_still_skips_the_prompt(self):
        with mock.patch.dict(os.environ, {"DEPLOY_NONINTERACTIVE": "1", "DEPLOY_YES": "1"}), \
                mock.patch.object(deploy, "STACK_NAME", deploy.STAGES["gamma"][2]), mock.patch.object(deploy, "_cdk_env", return_value={}), \
                mock.patch.object(deploy, "run", return_value=mock.Mock(stdout="changes")), \
                mock.patch("sys.stdout", new=io.StringIO()):
            deploy.deploy_infra()  # reaches the cdk deploy run() without asking

    def test_interactive_behaviour_is_unchanged(self):
        env = {k: v for k, v in os.environ.items() if k not in ("DEPLOY_NONINTERACTIVE", "CLAUDECODE")}
        with mock.patch.dict(os.environ, env, clear=True), mock.patch("sys.stdout", new=io.StringIO()):
            with mock.patch("builtins.open", mock.mock_open(read_data="y\n")) as o:
                self.assertTrue(deploy.ask("Q?", "hint"))
            self.assertIn(o.call_args[0][0], ("CONIN$", "/dev/tty"))
            with mock.patch("builtins.open", mock.mock_open(read_data="n\n")):
                self.assertFalse(deploy.ask("Q?"))
            with mock.patch("builtins.open", side_effect=OSError):
                self.assertFalse(deploy.ask("Q?"))


class StepLines(unittest.TestCase):
    def test_timings_print_step_start_and_end(self):
        t = deploy.Timings()
        with mock.patch("sys.stdout", new=io.StringIO()) as out:
            with t.step("page check"):
                pass
            with t.step("cdk deploy") as st:
                st.skip("no changes")
            with self.assertRaises(ValueError):
                with t.step("site smoke"):
                    raise ValueError("x")
        lines = [l for l in out.getvalue().splitlines() if l.startswith("::step ")]   # phase lines are for people
        self.assertEqual(lines, ["::step page_check start", "::step page_check end ok",
                                 "::step cdk_deploy start", "::step cdk_deploy end skipped",
                                 "::step site_smoke start", "::step site_smoke end failed"])


class Plan(Base):
    def test_prod_fast_forwards_to_gamma_and_lists_the_merges(self):
        r = self.repos()
        tip = r.gamma_ahead()
        r.marker(tip)
        plan = ship.make_plan("prod", ship.Git(r.work))
        self.assertEqual(plan.target, tip)
        self.assertEqual(plan.tip, r.a)
        self.assertEqual(plan.branch, "main")
        self.assertEqual(len(plan.target), 40)
        self.assertEqual(plan.merges and plan.merges[0].split(" ", 1)[1], "Merge feat into gamma")
        self.assertEqual(plan.command(), ["git", "push", "origin", f"{tip}:refs/heads/main", f"--force-with-lease=main:{r.a}"])

    def test_prod_refuses_when_main_is_ahead(self):
        r = self.repos()
        r.gamma_ahead()
        r.move_remote("main", "hotfix")
        with self.assertRaises(ship.ShipError) as cm:
            ship.make_plan("prod", ship.Git(r.work), {"DEPLOY_SKIP_GAMMA": "1"})
        self.assertIn("main has commits", str(cm.exception))
        self.assertIn("hotfix", str(cm.exception))

    def test_prod_refuses_when_gamma_has_not_passed_the_pinned_commit(self):
        r = self.repos()
        r.gamma_ahead()
        r.marker(r.a)
        with self.assertRaises(ship.ShipError) as cm:
            ship.make_plan("prod", ship.Git(r.work), {})
        self.assertIn("tools/ship.py gamma", str(cm.exception))
        # the hotfix override is a human's env var
        ship.make_plan("prod", ship.Git(r.work), {"DEPLOY_SKIP_GAMMA": "1"})

    def test_plan_fetches_so_a_stale_origin_gamma_is_not_pinned(self):
        r = self.repos()
        newer = r.move_remote("gamma", "late")
        plan = ship.make_plan("gamma", ship.Git(r.work), allow_rewrite=True)  # work's origin/gamma was stale; HEAD is behind the tip
        self.assertEqual(plan.tip, newer)
        self.assertTrue(plan.rewrites)  # HEAD (A) does not contain the newer tip: flagged, not silent

    def test_rewrite_without_the_flag_is_refused_and_lists_what_it_drops(self):
        r = self.repos()
        r.checkout_gamma()
        commit(r.work, "mine")
        r.move_remote("gamma", "theirs")   # another session shipped in between
        git(r.work, "checkout", "-b", "cut", r.a)
        commit(r.work, "mine2")            # HEAD built on the older gamma
        with self.assertRaises(ship.ShipError) as cm:
            ship.make_plan("gamma", ship.Git(r.work))
        msg = str(cm.exception)
        self.assertIn("add theirs", msg)
        self.assertIn("--allow-rewrite", msg)
        self.assertIn("git merge --no-ff", msg)
        out = io.StringIO()
        rc = ship.run_ship("gamma", repo=r.work, data_dir=self.root / "d", out=out, env={**os.environ}, dry_run=True)
        self.assertEqual(rc, 1)
        self.assertIn("add theirs", out.getvalue())

    def test_allow_rewrite_proceeds_and_the_plan_lists_the_dropped_commits(self):
        r = self.repos()
        r.move_remote("gamma", "theirs")
        git(r.work, "checkout", "-b", "cut", r.a)
        commit(r.work, "mine2")
        plan = ship.make_plan("gamma", ship.Git(r.work), allow_rewrite=True)
        self.assertTrue(plan.rewrites)
        self.assertEqual(len(plan.dropped), 1)
        self.assertIn("add theirs", plan.text())
        out = io.StringIO()
        rc = ship.run_ship("gamma", repo=r.work, data_dir=self.root / "d", out=out, env={**os.environ}, dry_run=True,
                           allow_rewrite=True)
        self.assertEqual(rc, 0)
        self.assertIn("add theirs", out.getvalue())

    def test_a_fast_forward_needs_no_flag(self):
        r = self.repos()
        r.checkout_gamma()
        commit(r.work, "g1")
        plan = ship.make_plan("gamma", ship.Git(r.work))
        self.assertEqual((plan.rewrites, plan.dropped), (False, []))

    def test_nothing_to_push_is_refused(self):
        r = self.repos()
        with self.assertRaises(ship.ShipError):
            ship.make_plan("gamma", ship.Git(r.work))

    def test_gamma_ships_head(self):
        r = self.repos()
        r.checkout_gamma()
        head = commit(r.work, "g1")
        plan = ship.make_plan("gamma", ship.Git(r.work))
        self.assertEqual((plan.target, plan.tip, plan.rewrites), (head, r.a, False))


class Redeploy(Base):
    def test_redeploy_allows_target_equal_to_tip_and_pushes_nothing(self):
        r = self.repos()
        plan = ship.make_plan("gamma", ship.Git(r.work), redeploy=r.a)
        self.assertTrue(plan.redeploy)
        self.assertEqual(plan.target, plan.tip)
        cmd = plan.command()
        self.assertNotIn("push", cmd)
        self.assertEqual(cmd[1:], [str(ship.REPO / "tools" / "deploy.py"), "--stage", "gamma", "--ref", r.a])
        self.assertIn("REDEPLOY (no push)", plan.text())

    def test_redeploy_of_a_commit_not_on_the_branch_is_refused(self):
        r = self.repos()
        r.checkout_gamma()
        stray = commit(r.work, "stray")  # local only
        with self.assertRaises(ship.ShipError):
            ship.make_plan("gamma", ship.Git(r.work), redeploy=stray)

    def test_prod_redeploy_needs_confirm_and_the_gamma_pass(self):
        r = self.repos()
        out = io.StringIO()
        rc = ship.run_ship("prod", None, redeploy=r.a, repo=r.work, data_dir=self.root / "d", out=out, env={**os.environ})
        self.assertEqual(rc, 1)  # gamma never passed it: refused before anything
        r.marker(r.a)
        ran = []
        rc = ship.run_ship("prod", None, redeploy=r.a, repo=r.work, data_dir=self.root / "d", out=out, env={**os.environ},
                           build_cmd=lambda p: ran.append(p) or py("pass"))
        self.assertEqual((rc, ran), (2, []))
        rc = ship.run_ship("prod", r.a[:7], redeploy=r.a, repo=r.work, data_dir=self.root / "d", out=out, heartbeat=60,
                           env={**os.environ}, build_cmd=lambda p: ran.append(p) or py("print('YES='+__import__('os').environ['DEPLOY_YES'])"))
        self.assertEqual((rc, len(ran)), (0, 1))
        self.assertIn("YES=prod", out.getvalue())
        self.assertEqual(r.remote("main"), r.a)  # nothing pushed

    def test_the_redeploy_command_quotes_paths_with_spaces(self):
        r = self.repos()
        text = ship.make_plan("gamma", ship.Git(r.work), redeploy=r.a).text()
        line = [x for x in text.splitlines() if x.strip().startswith("command")][0]
        self.assertEqual(subprocess.list2cmdline(ship.make_plan("gamma", ship.Git(r.work), redeploy=r.a).command()),
                         line.split("command      ", 1)[1])
        with mock.patch.object(ship, "REPO", Path("E:/a b/repo")), mock.patch.object(ship, "venv_python", return_value="E:/a b/py.exe"):
            cmd = subprocess.list2cmdline(ship.make_plan("gamma", ship.Git(r.work), redeploy=r.a).command())
        self.assertIn('"E:/a b/py.exe"', cmd)
        self.assertIn("deploy.py\"", cmd)

    def test_the_plan_text_has_no_doubled_push(self):
        r = self.repos()
        r.checkout_gamma()
        commit(r.work, "g1")
        text = ship.make_plan("gamma", ship.Git(r.work)).text()
        self.assertNotIn("push push", text)
        self.assertIn("command      git push origin", text)


class RebuildPreview(unittest.TestCase):
    """The plan's profile-rebuild line, from a fake checkout and a fake marker (no AWS)."""
    SCOPES = {21: {"label": "mod uploads", "handler_unchanged": True}, 22: {"all": "hold removed"}}

    def checkout(self, parser):
        d = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__("shutil").rmtree(d, ignore_errors=True))
        (d / "infra" / "lambda" / "ingest").mkdir(parents=True)
        (d / "run.py").write_text(f"PARSER_VERSION = {parser}\n")
        names = ("PICK_SLOTS", "ASC_PICK_VERSION", "ACT_PICK_VERSION", "EVENTS_VERSION", "OFFERS_VERSION",
                 "SINCE_VERSION", "SHOP_VERSION", "DERIVATION_VERSION")
        (d / "infra" / "lambda" / "ingest" / "handler.py").write_text("".join(f"{n} = 1\n" for n in names))
        return d

    def marker(self, d, **over):
        import deploy
        old = deploy.SRC
        deploy.SRC = d
        try:
            m = deploy.profile_rebuild_inputs()
        finally:
            deploy.SRC = old
        return {**m, **over}

    def line(self, d, marker):
        return ship.rebuild_preview("gamma", d, lambda stage: marker, self.SCOPES)

    def test_a_bump_without_a_scope_says_all_with_the_reason(self):
        d = self.checkout(22)
        out = self.line(d, self.marker(d, parser_version=21))
        self.assertIn("rebuild: all (reason step 22: hold removed)", out)
        self.assertIn("parser 21 -> 22", out)

    def test_a_declared_scope_says_scoped(self):
        d = self.checkout(21)
        out = self.line(d, self.marker(d, parser_version=20))
        self.assertIn("rebuild: scoped (mod uploads)", out)

    def test_nothing_changed_says_none(self):
        d = self.checkout(22)
        self.assertIn("rebuild: none", self.line(d, self.marker(d)))

    def test_known_ids_hash_change_is_shown(self):
        d = self.checkout(22)
        out = self.line(d, self.marker(d, known_ids_sha256="abc"))
        self.assertIn("known IDs hash changes", out)
        self.assertIn("rebuild: scoped", out)

    def test_the_first_deploy_after_a_rollback_says_all(self):
        d = self.checkout(22)
        self.assertEqual(self.line(d, self.marker(d, rolled_back=True)), "  rebuild: all (first deploy after a rollback)")
        warn, verdict = self.line(d, self.marker(d, rolled_back=True, reason="unfinished rebuild")).split("\n")
        self.assertIn("UNFINISHED REBUILD", warn)
        self.assertIn("a full rebuild of every profile", warn)
        self.assertEqual(verdict, "  rebuild: all (unfinished rebuild)")

    def test_an_owed_log_re_read_is_named(self):
        d = self.checkout(22)
        self.assertEqual(self.line(d, self.marker(d, rolled_back=True, derivation=0)),
                         "  rebuild: all (first deploy after a rollback; log re-read owed)")
        self.assertIn("log re-read owed", self.line(d, self.marker(d, derivation=0, stats_layout="unfinished")))

    def test_a_rollback_says_profiles_are_not_rebuilt(self):
        d = self.checkout(22)
        out = ship.rebuild_preview("gamma", d, lambda stage: 1 / 0, self.SCOPES, rollback=True)
        self.assertEqual(out, "  rebuild: none (rollback: profiles are not rebuilt)")

    def test_a_rollback_plan_passes_the_flag_to_the_preview(self):
        r = Repos(Path(tempfile.mkdtemp()))
        r.gamma_ahead()
        out = io.StringIO()
        ship.run_ship("gamma", None, redeploy=r.a, rollback=True, repo=r.work, dry_run=True, out=out, env={**os.environ}, read_marker=lambda s: None)
        self.assertIn("profiles are not rebuilt", out.getvalue())

    def test_an_unreadable_marker_is_unknown_and_never_raises(self):
        d = self.checkout(22)
        self.assertIn("rebuild: unknown (marker unreadable)", self.line(d, None))
        self.assertIn("rebuild: unknown", ship.rebuild_preview("gamma", d, lambda stage: 1 / 0, self.SCOPES))

    def test_a_checkout_without_inputs_is_unknown(self):
        self.assertIn("rebuild: unknown (inputs unreadable", ship.rebuild_preview("gamma", Path(tempfile.mkdtemp()), lambda s: {}))

    def test_the_dry_run_prints_it(self):
        r = Repos(Path(tempfile.mkdtemp()))
        out = io.StringIO()
        ship.run_ship("gamma", None, redeploy=r.a, rollback=True, repo=r.work, dry_run=True, out=out, env={**os.environ}, read_marker=lambda s: None)
        self.assertIn("rebuild: unknown", out.getvalue())


class Rollback(Base):
    def test_only_a_rollback_passes_the_flag_to_the_deploy(self):
        def cmd(**kw):
            return ship.Plan("gamma", "gamma", "a" * 40, "b" * 40, "b" * 40, "c" * 40, **kw).deploy_command()
        with mock.patch.object(ship, "venv_python", return_value="python"):
            self.assertIn("--rollback", cmd(redeploy=True, rollback=True))
            self.assertNotIn("--rollback", cmd(redeploy=True))
            self.assertNotIn("--rollback", cmd())

    def test_redeploy_of_an_older_commit_needs_rollback(self):
        r = self.repos()
        tip = r.gamma_ahead()
        with self.assertRaises(ship.ShipError) as cm:
            ship.make_plan("gamma", ship.Git(r.work), redeploy=r.a)
        self.assertIn(f"ROLLBACK: --redeploy {r.a[:7]} would serve {r.a[:7]} while gamma is at {tip[:7]}", str(cm.exception))
        plan = ship.make_plan("gamma", ship.Git(r.work), redeploy=r.a, rollback=True)
        self.assertTrue(plan.rollback)
        self.assertIn(f"ROLLBACK: serving {r.a[:7]} while gamma is at {tip[:7]}", plan.text())
        # the branch tip itself is a plain redeploy, not a rollback
        self.assertFalse(ship.make_plan("gamma", ship.Git(r.work), redeploy=tip).rollback)

    def test_cli_flag_reaches_run_ship(self):
        r = self.repos()
        tip = r.gamma_ahead()
        out = io.StringIO()
        self.assertEqual(ship.run_ship("gamma", None, redeploy=r.a, repo=r.work, dry_run=True, out=out, env={**os.environ}), 1)
        self.assertIn("ROLLBACK", out.getvalue())
        self.assertEqual(ship.run_ship("gamma", None, redeploy=r.a, rollback=True, repo=r.work, dry_run=True, out=io.StringIO(),
                                       env={**os.environ}), 0)


class InstallGuard(Base):
    def test_installs_and_merges_into_existing_settings(self):
        home, parent = self.root / "home", self.root / "parent" / ".claude"
        parent.mkdir(parents=True)
        (parent / "settings.json").write_text(json.dumps({
            "model": "x", "env": {"A": "1"},
            "hooks": {"PreToolUse": [{"matcher": "Edit", "hooks": [{"type": "command", "command": "other"}]}],
                      "Stop": [{"hooks": []}]}}), encoding="utf-8")
        msg = ship.install_guard(home=home, settings_dir=parent)
        self.assertIn("installed", msg)
        copy = home / ".claude" / "hooks" / "claude_push_guard.py"
        self.assertEqual(copy.read_bytes(), (REPO / "tools" / "claude_push_guard.py").read_bytes())
        s = json.loads((parent / "settings.json").read_text(encoding="utf-8"))
        self.assertEqual((s["model"], s["env"]), ("x", {"A": "1", "DEPLOY_NONINTERACTIVE": "1"}))
        self.assertIn("Stop", s["hooks"])
        cmds = [h["command"] for e in s["hooks"]["PreToolUse"] for h in e["hooks"]]
        self.assertEqual(cmds[0], "other")
        self.assertEqual(len(cmds), 2)
        self.assertNotIn("%USERPROFILE%", cmds[1])
        self.assertIn(str(home).replace("\\", "/") + "/.claude/hooks/claude_push_guard.py", cmds[1])
        ship.install_guard(home=home, settings_dir=parent)  # again: updated in place, not duplicated
        s2 = json.loads((parent / "settings.json").read_text(encoding="utf-8"))
        self.assertEqual(len([h for e in s2["hooks"]["PreToolUse"] for h in e["hooks"]]), 2)

    def test_updating_an_entry_also_sets_the_template_matcher(self):
        home, parent = self.root / "h5", self.root / "p5" / ".claude"
        parent.mkdir(parents=True)
        (parent / "settings.json").write_text(json.dumps({"hooks": {"PreToolUse": [
            {"matcher": "Bash", "hooks": [{"type": "command", "command": 'python "old/claude_push_guard.py"'}]}]}}), encoding="utf-8")
        ship.install_guard(home=home, settings_dir=parent)
        s = json.loads((parent / "settings.json").read_text(encoding="utf-8"))
        self.assertEqual(len(s["hooks"]["PreToolUse"]), 1)
        self.assertEqual(s["hooks"]["PreToolUse"][0]["matcher"], "Bash|PowerShell")

    def test_guard_copy_status_ok_stale_missing(self):
        home = self.root / "h6"
        self.assertEqual(ship.guard_status(home), "missing")
        out = io.StringIO()
        self.assertTrue(ship.check_guard(out, home))
        self.assertIn("warning", out.getvalue())
        self.assertEqual(len(out.getvalue().strip().splitlines()), 1)
        ship.install_guard(home=home, settings_dir=self.root / "p6")
        self.assertEqual(ship.guard_status(home), "ok")
        self.assertTrue(ship.check_guard(io.StringIO(), home))
        copy = home / ".claude" / "hooks" / "claude_push_guard.py"
        copy.write_text(copy.read_text(encoding="utf-8") + "# old" + chr(10), encoding="utf-8")
        self.assertEqual(ship.guard_status(home), "stale")
        out = io.StringIO()
        self.assertFalse(ship.check_guard(out, home))
        self.assertIn("run: python tools/ship.py --install-guard", out.getvalue())

    def test_main_fails_loudly_on_a_stale_guard_and_not_on_install(self):
        out = io.StringIO()
        with mock.patch.object(ship, "guard_status", return_value="stale"), mock.patch("sys.stdout", new=out):
            self.assertEqual(ship.main(["gamma", "--dry-run"]), 1)
        self.assertIn("--install-guard", out.getvalue())

    def test_installs_fresh_when_no_settings_exist(self):
        home, parent = self.root / "h2", self.root / "p2" / ".claude"
        ship.install_guard(home=home, settings_dir=parent)
        s = json.loads((parent / "settings.json").read_text(encoding="utf-8"))
        self.assertEqual(s["env"]["DEPLOY_NONINTERACTIVE"], "1")
        self.assertEqual(len(s["hooks"]["PreToolUse"]), 1)

    def test_the_installed_hook_command_runs_the_copy(self):
        home, parent = self.root / "h3", self.root / "p3" / ".claude"
        ship.install_guard(home=home, settings_dir=parent)
        copy = home / ".claude" / "hooks" / "claude_push_guard.py"
        p = subprocess.run([sys.executable, str(copy)], input=json.dumps({"tool_name": "Bash", "tool_input": {"command": "git status"}}),
                           capture_output=True, text=True, timeout=30)
        self.assertEqual(p.returncode, 0)


class StrictMarker(unittest.TestCase):
    READ = staticmethod(ship.read_rebuild_marker)   # taken before setUpModule replaces it

    def read(self, code, out="", err=""):
        done = subprocess.CompletedProcess([], code, out, err)
        with mock.patch.object(ship.subprocess, "run", return_value=done):
            return self.READ("gamma", strict=True)

    def test_only_a_confirmed_absence_reads_as_none(self):
        self.assertIsNone(self.read(1, err="An error occurred (404) when calling the HeadObject operation"))
        for code, out, err in ((255, "", "Unable to locate credentials"), (1, "", "(403) Forbidden"), (0, "{", "")):
            with self.subTest(err=err, out=out), self.assertRaises(ship.MarkerUnreadable):
                self.read(code, out, err)


def setUpModule():
    """No test reads a stage's real marker: run_ship without read_marker finds none."""
    patcher = mock.patch.object(ship, "read_rebuild_marker", lambda stage, env=None, strict=False: None)
    patcher.start()
    unittest.addModuleCleanup(patcher.stop)


class Confirm(Base):
    def run_ship(self, r, stage, confirm=None, **kw):
        out = io.StringIO()
        kw.setdefault("deploy_cmd", lambda p: py("pass"))  # the live half is deploy.py's; tested in test_deploy
        repo = kw.pop("repo", r.work)
        # These tests are about planning and pushing; the release gate has its own class below.
        extra = kw.pop("env_extra", {"SHIP_ALLOW_ADHOC": "1"})
        rc = ship.run_ship(stage, confirm, repo=repo, data_dir=self.root / "data", out=out, heartbeat=60,
                           env={**os.environ, "SHIP_TEST": "1", **extra}, **kw)
        return rc, out.getvalue()

    def ready_prod(self):
        r = self.repos()
        r.marker(r.gamma_ahead())
        return r

    def test_an_unfinished_rebuild_refuses_before_anything_is_pushed(self):
        r, ran = self.ready_prod(), []
        owed = {"rolled_back": True, "reason": "unfinished rebuild"}
        before = r.remote("main")
        rc, out = self.run_ship(r, "prod", r.remote("gamma")[:7], read_marker=lambda s: owed,
                                build_cmd=lambda p: ran.append(p) or py("pass"))
        self.assertEqual((rc, ran, r.remote("main")), (ship.UNFINISHED_REFUSED, [], before), out)
        self.assertIn("a full rebuild of every profile", out)
        self.assertIn(ship.ALLOW_UNFINISHED, out)

    def test_accepting_an_unfinished_rebuild_passes_the_flag_to_the_deploy(self):
        r, plans = self.ready_prod(), []
        owed = {"rolled_back": True, "reason": "unfinished rebuild"}
        rc, out = self.run_ship(r, "prod", r.remote("gamma")[:7], read_marker=lambda s: owed, allow_unfinished=True,
                                deploy_cmd=lambda p: plans.append(p) or py("pass"))
        self.assertEqual(rc, 0, out)
        self.assertIn(ship.ALLOW_UNFINISHED, plans[0].deploy_command())

    def test_a_marker_that_cannot_be_read_refuses_before_anything_is_pushed(self):
        r, ran = self.ready_prod(), []
        before = r.remote("main")
        rc, out = self.run_ship(r, "prod", r.remote("gamma")[:7], read_marker=lambda s: 1 / 0,
                                build_cmd=lambda p: ran.append(p) or py("pass"))
        self.assertEqual((rc, ran, r.remote("main")), (ship.UNFINISHED_REFUSED, [], before), out)
        self.assertIn("could not be read", out)

    def test_a_release_that_would_rebuild_is_refused_before_anything_is_pushed(self):
        r, ran = self.ready_prod(), []
        before, old = r.remote("main"), {"parser_version": 6, "known_ids_sha256": "k"}
        with mock.patch.object(ship, "checkout_inputs", lambda repo: {"parser_version": 7, "known_ids_sha256": "k"}):
            rc, out = self.run_ship(r, "prod", r.remote("gamma")[:7], read_marker=lambda s: old,
                                    build_cmd=lambda p: ran.append(p) or py("pass"))
            self.assertEqual((rc, ran, r.remote("main")), (ship.REBUILD_REFUSED, [], before), out)
            self.assertIn(ship.PATCH_OWED, out)
            self.assertIn(ship.ALLOW_REBUILD, out)

    def accepted_flags(self, **kw):
        """The flags deploy.py gets when a release that would rebuild is shipped with `kw`."""
        r, plans = self.ready_prod(), []
        new = {"parser_version": 7, "known_ids_sha256": "k"}
        with mock.patch.object(ship, "checkout_inputs", lambda repo: new):
            rc, out = self.run_ship(r, "prod", r.remote("gamma")[:7], deploy_cmd=lambda p: plans.append(p) or py("pass"),
                                    read_marker=lambda s: {**new, "parser_version": 6}, **kw)
        self.assertEqual(rc, 0, out)
        cmd = plans[0].deploy_command()
        return cmd[cmd.index("--ref") + 2:-1]

    def test_patch_owed_reaches_the_deploy(self):
        self.assertEqual(self.accepted_flags(patch_owed=True), [ship.PATCH_OWED])

    def test_allow_rebuild_and_its_reason_reach_the_deploy(self):
        self.assertEqual(self.accepted_flags(allow_rebuild="why"), [ship.ALLOW_REBUILD, "why"])

    def test_prod_without_confirm_prints_the_plan_and_exits_2(self):
        r = self.ready_prod()
        ran = []
        rc, out = self.run_ship(r, "prod", build_cmd=lambda p: ran.append(p) or py("pass"))
        self.assertEqual(rc, 2)
        self.assertEqual(ran, [])
        self.assertIn("--confirm-prod " + r.remote("gamma")[:7], out)

    def test_a_wrong_confirm_sha_is_refused_and_pushes_nothing(self):
        r = self.ready_prod()
        ran = []
        rc, out = self.run_ship(r, "prod", "deadbee", build_cmd=lambda p: ran.append(p) or py("pass"))
        self.assertEqual(rc, 1)
        self.assertEqual(ran, [])
        self.assertEqual(r.remote("main"), r.a)
        self.assertIn("does not match", out)

    def test_the_right_confirm_ships_with_the_flags_the_tool_sets(self):
        r = self.ready_prod()
        env_dump = py("import os;print('YES='+os.environ['DEPLOY_YES'],'NI='+os.environ['DEPLOY_NONINTERACTIVE'],'SO='+os.environ['SHIP_ORCHESTRATED'])")
        with mock.patch.dict(os.environ, {"DEPLOY_YES": "stale"}):
            rc, out = self.run_ship(r, "prod", r.remote("gamma")[:7], deploy_cmd=lambda p: env_dump)
        self.assertEqual(rc, 0)
        self.assertIn("YES=prod NI=1 SO=1", out)

    def test_gamma_sets_deploy_yes_1_and_logs_in_full(self):
        r = self.repos()
        r.checkout_gamma()
        commit(r.work, "g1")
        rc, out = self.run_ship(r, "gamma", deploy_cmd=lambda p: py("import os;print('YES='+os.environ['DEPLOY_YES'])"))
        self.assertEqual(rc, 0)
        logs = list((self.root / "data" / "deploy-logs").glob("gamma-*.log"))
        self.assertEqual(len(logs), 1)
        self.assertRegex(logs[0].name, r"^gamma-[0-9a-f]{7}-\d{8}-\d{6}\.log$")
        self.assertIn("YES=1", logs[0].read_text())

    def test_real_pushes_land_the_pinned_shas(self):
        r = self.repos()
        r.checkout_gamma()
        head = commit(r.work, "g1")
        self.assertEqual(self.run_ship(r, "gamma")[0], 0)
        self.assertEqual(r.remote("gamma"), head)
        r.marker(head)
        rc, _ = self.run_ship(r, "prod", head[:7])
        self.assertEqual(rc, 0)
        self.assertEqual(r.remote("main"), head)

    def test_the_lease_rejects_a_push_when_the_remote_moved_after_planning(self):
        r = self.repos()
        r.checkout_gamma()
        commit(r.work, "g1")

        def moved(plan):
            r.move_remote("gamma", "sneaky")
            return plan.command()
        rc, out = self.run_ship(r, "gamma", build_cmd=moved)
        self.assertNotEqual(rc, 0)
        self.assertNotEqual(r.remote("gamma"), head_sha(r.work))

    def test_a_push_that_did_not_land_deploys_nothing(self):
        r = self.repos()
        r.checkout_gamma()
        commit(r.work, "g1")
        deployed = []
        rc, out = self.run_ship(r, "gamma", build_cmd=lambda p: py("pass"),
                                deploy_cmd=lambda p: deployed.append(p) or py("pass"))
        self.assertEqual(rc, 1)
        self.assertEqual(deployed, [])
        self.assertIn("push did not land", out)

    def test_the_deploy_runs_after_the_push_has_landed_on_exactly_that_sha(self):
        r = self.repos()
        r.checkout_gamma()
        head = commit(r.work, "g1")
        seen = []

        def deploy(plan):
            seen.append((plan.target, r.remote("gamma")))  # the remote already holds it when the deploy starts
            return py("print('Deployed ' + %r + '.')" % plan.sha7)
        rc, out = self.run_ship(r, "gamma", deploy_cmd=deploy)
        self.assertEqual(rc, 0)
        self.assertEqual(seen, [(head, head)])
        self.assertIn(f"Deployed {head[:7]}.", out)

    def test_the_deploy_command_checks_the_tip_and_names_the_exact_sha(self):
        r = self.repos()
        r.checkout_gamma()
        head = commit(r.work, "g1")
        cmd = ship.make_plan("gamma", ship.Git(r.work)).deploy_command()
        self.assertIn("--shipped", cmd)
        self.assertEqual(cmd[cmd.index("--ref") + 1], head)

    def test_a_failed_push_deploys_nothing(self):
        r = self.repos()
        r.checkout_gamma()
        commit(r.work, "g1")
        deployed = []
        rc, out = self.run_ship(r, "gamma", build_cmd=lambda p: py("import sys;sys.exit(1)"),
                                deploy_cmd=lambda p: deployed.append(p) or py("pass"))
        self.assertEqual((rc, deployed), (1, []))

    def test_a_plain_failure_is_not_reported_as_a_rejected_push(self):
        r = self.repos()
        r.checkout_gamma()
        commit(r.work, "g1")
        rc, out = self.run_ship(r, "gamma", build_cmd=lambda p: py("import sys;print('Deploy failed: x');sys.exit(1)"))
        self.assertEqual(rc, 1)
        self.assertNotIn("PUSH REJECTED", out)


class ReleaseGate(Base):
    """ship.py asks tools/release.py: only the active release's tip ships; a human hatch skips it, loudly."""

    run_ship = Confirm.run_ship

    def setUp(self):
        super().setUp()
        import release
        self.release = release
        p = mock.patch.dict(release.MOD, {"ENTRY_CHECK": [sys.executable, "-c", "pass"]})
        p.start()
        self.addCleanup(p.stop)

    @staticmethod
    def release_built_real(r, root):
        import release
        git(r.work, "checkout", "-b", "feat", "origin/main")
        commit(r.work, "feat.txt")
        git(r.work, "push", "origin", "feat")
        release.cmd_ready(r.work, "feat", "a feature", [], say=lambda m: None)
        wt = root / "release-wt"
        assert release.cmd_merge(r.work, wt, say=lambda m: None, branches=["feat"]) == 0
        return wt

    def release_built(self, r):
        """A fresh fixture gets the release built once per process and copied; a fixture whose gamma already
        moved is built for real."""
        if r.remote("gamma") == r.a:
            for name in ("slay-my-stats-origin.git", "work", "other"):
                _rm(r.root / name)
            r._copy("released")
            r.a = r.remote("main")
            wt = r.root / "release-wt"
        else:
            wt = self.release_built_real(r, self.root)
        return wt, self.release.read_state(r.work)["release"]

    def test_gamma_refuses_a_head_that_is_not_the_release(self):
        r = self.repos()
        r.checkout_gamma()
        commit(r.work, "g1")
        ran = []
        rc, out = self.run_ship(r, "gamma", env_extra={}, build_cmd=lambda p: ran.append(p) or py("pass"))
        self.assertEqual((rc, ran), (1, []))
        self.assertIn("release.py ready", out)
        self.assertIn("release.py merge", out)
        self.assertEqual(r.remote("gamma"), r.a)

    def test_the_release_ships_to_gamma_then_prod_and_is_marked(self):
        r = self.repos()
        wt, c = self.release_built(r)
        deployed = lambda p: py("print('Deployed ' + %r + '.')" % p.sha7)  # noqa: E731
        rc, out = self.run_ship(r, "gamma", env_extra={}, repo=wt, deploy_cmd=deployed)
        self.assertEqual(rc, 0, out)
        self.assertEqual(r.remote("gamma"), c["tip"])
        self.assertIn("gamma_deployed_at", self.release.read_state(r.work)["release"])
        r.marker(c["tip"])
        rc, out = self.run_ship(r, "prod", "deadbee", env_extra={}, repo=wt, deploy_cmd=deployed)
        self.assertEqual(rc, 1)
        self.assertEqual(r.remote("main"), r.a)
        rc, out = self.run_ship(r, "prod", c["tip"][:7], env_extra={}, repo=wt, deploy_cmd=deployed)
        self.assertEqual(rc, 0, out)
        self.assertEqual(r.remote("main"), c["tip"])
        s = self.release.read_state(r.work)
        self.assertEqual(s["release"]["state"], "deployed")
        self.assertEqual(s["entries"], {})

    def test_a_release_on_a_moved_gamma_is_a_plain_fast_forward(self):
        r = self.repos()
        r.move_remote("gamma", "theirs")      # gamma carries a commit; the release is merged on top of it
        wt, c = self.release_built(r)
        rc, out = self.run_ship(r, "gamma", env_extra={}, repo=wt)
        self.assertEqual(rc, 0, out)
        self.assertNotIn("REWRITES", out)
        self.assertEqual(r.remote("gamma"), c["tip"])

    def test_a_release_is_refused_when_gamma_moved_after_the_merge(self):
        r = self.repos()
        wt, c = self.release_built(r)
        r.move_remote("gamma", "theirs")
        ran = []
        rc, out = self.run_ship(r, "gamma", env_extra={}, repo=wt, build_cmd=lambda p: ran.append(p) or py("pass"))
        self.assertEqual((rc, ran), (1, []))
        self.assertIn("--allow-rewrite", out)      # the plan refuses the rewrite, as for any ad-hoc ship

    def test_an_adhoc_ship_that_drops_gamma_commits_is_refused_without_the_flag(self):
        r = self.repos()
        wt, c = self.release_built(r)
        r.move_remote("gamma", "theirs")
        ran = []
        rc, out = self.run_ship(r, "gamma", repo=wt, build_cmd=lambda p: ran.append(p) or py("pass"))   # hatch set
        self.assertEqual((rc, ran), (1, []))
        self.assertIn("--allow-rewrite", out)
        self.assertIn("add theirs", out)
        rc, out = self.run_ship(r, "gamma", repo=wt, allow_rewrite=True)
        self.assertEqual(rc, 0, out)
        self.assertIn("--allow-rewrite), dropping:", out)

    def test_a_hold_between_the_plan_and_the_push_refuses_and_pushes_nothing(self):
        r = self.repos()
        wt, c = self.release_built(r)
        real = ship.release_gate

        def gate_then_hold(*a, **k):
            res = real(*a, **k)          # the plan-time check passed...
            self.release.cmd_set_state(r.work, "feat", "held", "maintainer", say=lambda m: None)   # ...then a hold lands
            return res
        ran = []
        with mock.patch.object(ship, "release_gate", gate_then_hold):
            rc, out = self.run_ship(r, "gamma", env_extra={}, repo=wt, build_cmd=lambda p: ran.append(p) or py("pass"))
        self.assertEqual((rc, ran), (1, []))
        self.assertIn("changed since the plan", out)
        self.assertEqual(r.remote("gamma"), r.a)

    def test_a_hold_during_the_deploy_is_flagged_loudly_and_records_nothing(self):
        r = self.repos()
        wt, c = self.release_built(r)

        def deploy_then_hold(p):
            self.release.cmd_set_state(r.work, "feat", "held", "maintainer", say=lambda m: None)
            return py("print('Deployed ' + %r + '.')" % p.sha7)
        rc, out = self.run_ship(r, "gamma", env_extra={}, repo=wt, deploy_cmd=deploy_then_hold)
        self.assertEqual(rc, 0, out)      # ship's exit stays the deploy's
        self.assertIn(f"{c['tip'][:7]} was deployed to gamma but the release was invalidated", out)
        self.assertIn("tell the maintainer", out)
        self.assertNotIn("gamma_deployed_at", self.release.read_state(r.work)["release"])

    def test_prod_dry_run_never_records_the_approval(self):
        r = self.repos()
        wt, c = self.release_built(r)
        deployed = lambda p: py("print('Deployed ' + %r + '.')" % p.sha7)  # noqa: E731
        self.assertEqual(self.run_ship(r, "gamma", env_extra={}, repo=wt, deploy_cmd=deployed)[0], 0)
        r.marker(c["tip"])
        out = io.StringIO()
        rc = ship.run_ship("prod", None, repo=wt, dry_run=True, out=out, env={**os.environ}, read_marker=lambda s: None)
        self.assertEqual(rc, 0)
        self.assertIn("release check: ok", out.getvalue())
        self.assertIsNone(self.release.read_state(r.work)["release"]["approved"])

    def test_a_failed_deploy_marks_nothing(self):
        r = self.repos()
        wt, c = self.release_built(r)
        rc, out = self.run_ship(r, "gamma", env_extra={}, repo=wt, deploy_cmd=lambda p: py("import sys;sys.exit(1)"))
        self.assertEqual(rc, 1)
        self.assertNotIn("gamma_deployed_at", self.release.read_state(r.work)["release"])

    def test_a_deploy_without_the_deployed_line_marks_nothing(self):
        r = self.repos()
        wt, c = self.release_built(r)
        rc, out = self.run_ship(r, "gamma", env_extra={}, repo=wt)
        self.assertEqual(rc, 0)
        self.assertNotIn("gamma_deployed_at", self.release.read_state(r.work)["release"])

    def test_the_hatch_bypasses_with_a_loud_warning_in_console_and_log(self):
        r = self.repos()
        r.checkout_gamma()
        commit(r.work, "g1")
        rc, out = self.run_ship(r, "gamma")   # the default test env sets the hatch
        self.assertEqual(rc, 0, out)
        self.assertIn("WARNING: SHIP_ALLOW_ADHOC=1", out)
        log = next((self.root / "data" / "deploy-logs").glob("gamma-*.log")).read_text()
        self.assertIn("WARNING: SHIP_ALLOW_ADHOC=1", log)

    def test_dry_run_prints_the_verdict_and_does_not_fail(self):
        r = self.repos()
        r.checkout_gamma()
        commit(r.work, "g1")
        out = io.StringIO()
        rc = ship.run_ship("gamma", None, repo=r.work, dry_run=True, out=out, env={**os.environ}, read_marker=lambda s: None)
        self.assertEqual(rc, 0)
        self.assertIn("WOULD REFUSE", out.getvalue())

    def test_redeploy_is_not_gated(self):
        r = self.repos()
        rc, out = self.run_ship(r, "gamma", env_extra={}, redeploy=r.a, rollback=True)
        self.assertEqual(rc, 0, out)


class IntentAfterShip(unittest.TestCase):
    """ship.py runs `release.py intent run <stage>` after a marked deploy and is loud when it fails."""

    def go(self, code):
        out, log = io.StringIO(), Path(tempfile.mkdtemp()) / "deploy.log"
        plan = mock.Mock(sha7="abc1234")
        rc = ship.run_intent_check("gamma", plan, Path.cwd(), out, log, cmd=[sys.executable, "-c", code])
        return rc, out.getvalue(), log.read_text(encoding="utf-8")

    def test_a_passing_check_is_quiet_and_logged(self):
        rc, out, log = self.go("print('intent: gamma: 2 check(s) passed')")
        self.assertEqual(rc, 0)
        self.assertNotIn("INTENT CHECK FAILED", out)
        self.assertIn("2 check(s) passed", log)

    def test_a_failing_check_is_loud_and_names_the_rerun(self):
        rc, out, log = self.go("print('FAIL x'); raise SystemExit(1)")
        self.assertEqual(rc, 1)
        self.assertIn("INTENT CHECK FAILED on gamma for abc1234", out)
        self.assertIn("intent run gamma", out)
        self.assertIn("FAIL x", log)


class Watchdog(Base):
    def go(self, code, budget, heartbeat=0.3):
        out = io.StringIO()
        log, alert = self.root / "d" / "x.log", self.root / "d" / "ALERT"
        res = ship.supervise(py(code), dict(os.environ), self.root, log, alert, budget, stage="gamma",
                             heartbeat=heartbeat, out=out)
        return res, out.getvalue(), log, alert

    def test_a_stall_alerts_but_the_deploy_finishes_successfully(self):
        res, out, log, alert = self.go(SLOW_STEP.format(sleep=1.5, rc=0), lambda n: 0.4)
        self.assertEqual(res.rc, 0)
        self.assertEqual([a[0] for a in res.alerts], ["slow"])
        self.assertIn("STALLED: step 'slow'", out)
        self.assertIn("STALLED", log.read_text())
        self.assertTrue(alert.exists())
        self.assertEqual(len(alert.read_text().strip().splitlines()), 1)
        self.assertIn("step=slow", alert.read_text())
        self.assertIn("::step slow end ok", out)  # still attached to the end

    def test_a_stall_then_failure_returns_the_childs_failure(self):
        res, out, log, alert = self.go(SLOW_STEP.format(sleep=1.0, rc=3), lambda n: 0.3)
        self.assertEqual(res.rc, 3)
        self.assertEqual(len(res.alerts), 1)
        self.assertTrue(alert.exists())

    def test_the_alert_fires_once_per_step(self):
        res, out, *_ = self.go(SLOW_STEP.format(sleep=1.2, rc=0), lambda n: 0.2)
        self.assertEqual(out.count("STALLED"), 1)

    def test_the_heartbeat_names_the_step_and_elapsed_time(self):
        res, out, log, alert = self.go(SLOW_STEP.format(sleep=1.2, rc=0), lambda n: 99)
        self.assertRegex(out, r"ship: still in slow, \d+s")
        self.assertNotIn("still in", log.read_text())  # heartbeats are console-only
        self.assertFalse(alert.exists())

    def test_two_steps_at_once_are_both_watched_and_listed(self):
        code = ("import time\n"
                "print('::step ingest_tests start',flush=True)\n"
                "print('::step site_build start',flush=True)\n"
                "time.sleep(0.2)\n"
                "print('::step site_build end ok',flush=True)\n"
                "time.sleep(1.2)\n"
                "print('::step ingest_tests end ok',flush=True)\n")
        res, out, *_ = self.go(code, lambda n: 0.7 if n == "ingest_tests" else 99, heartbeat=0.1)
        self.assertEqual([a[0] for a in res.alerts], ["ingest_tests"])   # a later step ending did not hide it
        self.assertRegex(out, r"still in ingest_tests, \d+s, site_build, \d+s")
        self.assertRegex(out, r"still in ingest_tests, \d+s \(run")   # after site_build ended

    def test_a_quiet_step_within_budget_never_alerts(self):
        res, out, log, alert = self.go(SLOW_STEP.format(sleep=1.0, rc=0), lambda n: 300)
        self.assertEqual((res.rc, res.alerts), (0, []))
        self.assertNotIn("STALLED", out)
        self.assertFalse(alert.exists())

    def test_silence_between_steps_never_alerts(self):
        res, out, *_ = self.go("import time;print('hello',flush=True);time.sleep(0.8)", lambda n: 0.1)
        self.assertEqual(res.alerts, [])

    def test_full_output_reaches_the_log(self):
        res, out, log, _ = self.go("for i in range(500): print('line', i)", lambda n: 300)
        self.assertEqual(len(log.read_text().splitlines()), 500)

    def timings(self, rows):
        p = self.root / "t.jsonl"
        p.write_text("\n".join(json.dumps({"stage": s, "steps": [{"step": "cdk deploy", "status": st, "seconds": sec}]})
                               for s, st, sec in rows), encoding="utf-8")
        return p

    def test_budget_is_2x_p90_with_a_floor_and_300_s_when_sparse(self):
        self.assertEqual(ship.step_budgets(self.root / "none.jsonl", "gamma")("cdk_deploy"), 300)
        two = self.timings([("gamma", "ok", 500)] * 2)
        self.assertEqual(ship.step_budgets(two, "gamma")("cdk_deploy"), 300)
        three = self.timings([("gamma", "ok", 100)] * 3)
        self.assertEqual(ship.step_budgets(three, "gamma")("cdk_deploy"), 200)
        fast = self.timings([("gamma", "ok", 10)] * 3)
        self.assertEqual(ship.step_budgets(fast, "gamma")("cdk_deploy"), 120)
        ten = self.timings([("gamma", "ok", s) for s in (10, 20, 30, 40, 50, 60, 70, 80, 90, 400)])
        self.assertEqual(ship.step_budgets(ten, "gamma")("cdk_deploy"), 180)  # p90 = 90

    def test_budget_counts_only_successful_runs_on_the_same_stage(self):
        mixed = self.timings([("gamma", "ok", 100)] * 2 + [("prod", "ok", 100)] * 5 + [("gamma", "failed", 100)] * 5)
        self.assertEqual(ship.step_budgets(mixed, "gamma")("cdk_deploy"), 300)


class Guard(Base):
    def setUp(self):
        super().setUp()
        self.r = Repos(self.root)
        self.cwd = str(self.r.work)
        self.r.checkout_gamma()

    def blocked(self, cmd, cwd=None):
        return guard.check(cmd, cwd or self.cwd) is not None

    def test_blocks_raw_pushes_to_gamma_and_main(self):
        for cmd in ("git push origin gamma", "git push origin main", "git push origin HEAD:gamma",
                    "git push origin abc123:refs/heads/main --force-with-lease=main:def", "git push -f origin +gamma",
                    "git push --all", "cd . && git push origin main:main", "git push origin feature gamma",
                    "git push origin +refs/heads/x:refs/heads/gamma", "git push origin @:gamma", 'git push origin "HEAD:gamma"',
                    "git -c k=v push origin main", "git push --repo=origin origin gamma", "git push --repo=origin HEAD:main",
                    "git push --repo origin HEAD:main", "git push origin :gamma",
                    'git push origin "$(git rev-parse HEAD)":gamma', "git push origin $(git rev-parse HEAD):main",
                    "git push origin `git rev-parse HEAD`:gamma", 'git push origin "$(git rev-parse HEAD):refs/heads/main"',
                    "& git push origin main", "DEPLOY_YES=prod git push origin main", "sudo git push origin gamma"):
            self.assertTrue(self.blocked(cmd), cmd)

    def test_blocks_pushes_inside_shell_wrappers(self):
        for cmd in ('pwsh -c "git push origin main"', 'pwsh -Command git push origin main', 'powershell -NoProfile -Command "git push origin gamma"',
                    'bash -c "git push origin main"', "sh -c 'git push origin gamma'", 'cmd /c git push origin main',
                    'pwsh -NoProfile -c "cd . ; git push origin main"', "bash -c \"bash -c 'git push origin main'\"",
                    'pwsh -c "python tools/deploy.py --stage prod"'):
            self.assertTrue(self.blocked(cmd), cmd)

    def test_blocks_direct_deploys(self):
        for cmd in ("python tools/deploy.py --stage gamma", r"infra\.venv\Scripts\python.exe tools\deploy.py --ref origin/gamma",
                    "DEPLOY_YES=1 python tools/deploy.py", "python tools/deploy.py --feedback-table",
                    "python -m tools.deploy --stage prod", "python -m deploy --stage gamma",
                    "DEPLOY_YES=edge python tools/deploy.py --edge-alarms"):
            self.assertTrue(self.blocked(cmd), cmd)

    def test_deploy_guard_matches_only_interpreter_runs(self):
        for cmd in ("grep -n x tools/deploy.py", 'grep -n x "tools/deploy.py"', r"grep -n x tools\deploy.py",
                    "rg check_art tools/deploy.py", "cat tools/deploy.py", 'cat "E:/repo/tools/deploy.py"', "head deploy.py",
                    "grep ship.py x"):
            self.assertFalse(self.blocked(cmd), cmd)
        for cmd in ("python tools/deploy.py", r"E:\repo\infra\.venv\Scripts\python.exe tools\deploy.py --stage gamma",
                    '"E:/repo/infra/.venv/Scripts/python.exe" "tools/deploy.py"', r"py -3 tools\deploy.py",
                    "py -3.12 tools/deploy.py", "python3 -I -B tools/deploy.py", "python -X utf8 tools/deploy.py",
                    "python -u -m tools.deploy", "cd x && python tools/deploy.py", "DEPLOY_YES=1 python tools/deploy.py",
                    "env DEPLOY_YES=prod python tools/deploy.py --stage prod", "python deploy.py"):
            self.assertTrue(self.blocked(cmd), cmd)
        for cmd in ("python tools/deploy.py --lock-status", r"py -3 tools\deploy.py --lock-status",
                    "python -u tools/deploy.py --lock-status"):
            self.assertFalse(self.blocked(cmd), cmd)

    def test_deploy_guard_fails_closed_on_sols_bypasses(self):
        for cmd in ("python -IB tools/deploy.py", "python -Xutf8 tools/deploy.py", "python -- tools/deploy.py",
                    "python -mtools.deploy", "python -m tools.deploy", "true & python tools/deploy.py",
                    "pwsh -CommandWithArgs 'python tools/deploy.py'", "pwsh -EncodedCommand !!notbase64!!",
                    "TOOLS/DEPLOY.PY", "python TOOLS/DEPLOY.PY", "python tools/./deploy.py",
                    r"python E:\GitHub\repo\tools\deploy.py", "python E:/GitHub/repo/tools/deploy.py",
                    "python tools/deploy.py --help", "python tools/deploy.py -h",
                    "python -X --lock-status tools/deploy.py", "python tools/deploy.py --lock-status --break-lock",
                    "python tools/deploy.py --break-lock --lock-status", "python tools/deploy.py --lock-status --stage prod",
                    "python -c 'x' tools/deploy.py --lock-status", "echo tools/deploy.py", "sed -i s/a/b/ tools/deploy.py",
                    "cat x > tools/deploy.py", "git commit tools/deploy.py", "grep x $(python tools/deploy.py)",
                    "python tools/ship.py gamma && python tools/deploy.py", "git push origin gamma tools/ship.py",
                    "git push origin 'feat&x:gamma'", "git push origin feat\\&x:gamma", 'git push origin "feat&x:main"',
                    "sed -n 1,5p tools/deploy.py", "sed -n '1e touch x' tools/deploy.py",
                    "rg --pre ./run.sh x tools/deploy.py", "rg --pre-glob '*.py' x tools/deploy.py",
                    "rg --hostname-bin ./h x tools/deploy.py", "git grep -O sh x tools/deploy.py",
                    "git grep --open-files-in-pager=sh x tools/deploy.py", "git grep -nOsh x tools/deploy.py",
                    "git -c core.pager=sh log tools/deploy.py", "git log --output=x tools/deploy.py",
                    "python -Bm tools.deploy", "python -IBm tools.deploy", "python -Im tools.deploy",
                    "python -bbc 'import x' tools/deploy.py",
                    "echo a\\\\& git push origin HEAD:gamma", "echo a\\\\&& git push origin main",
                    "rg --p're' ./run.sh x tools/deploy.py", 'rg "--pre=./run.sh" x tools/deploy.py',
                    "python -Bmtools.deploy", "python -IBmdeploy", "python -Bm deploy"):
            self.assertTrue(self.blocked(cmd), cmd)
        self.assertFalse(self.blocked("rg --pretty x tools/deploy.py"))
        for cmd in ("git diff tools/deploy.py", "git log -p -- tools/deploy.py", "git grep x tools/deploy.py",
                    "Get-Content tools/deploy.py", "Select-String x tools\\deploy.py", "findstr x tools\\deploy.py",
                    "tail -n 5 tools/deploy.py", "wc -l tools/deploy.py", "ls tools/deploy.py", "gc tools/deploy.py",
                    "Test-Path tools/deploy.py", "grep x tools/deploy.py 2>&1"):
            self.assertFalse(self.blocked(cmd), cmd)

    def test_ship_exemption_needs_an_interpreter(self):
        self.assertTrue(self.blocked("grep ship.py x && git push origin HEAD:gamma"))
        self.assertTrue(self.blocked("git push origin HEAD:gamma ship.py"))
        self.assertTrue(self.blocked("echo tools/ship.py; git push origin gamma"))
        self.assertFalse(self.blocked("python -u tools/ship.py gamma"))
        self.assertFalse(self.blocked(r"py -3 tools\ship.py gamma"))

    def test_allows_ship_and_ordinary_git(self):
        for cmd in ("python tools/ship.py gamma", "python tools/ship.py prod --confirm-prod abc1234",
                    r"infra\.venv\Scripts\python.exe tools\ship.py prod --dry-run", "git push origin my-feature",
                    "git push -u origin feat/x", "git status", "git commit -m 'git push origin gamma'",
                    "python tools/deploy.py --lock-status", "git fetch origin gamma", "git log origin/gamma",
                    "git push origin feat --push-option gamma", "git push -o gamma origin feat", "git push --push-option=main origin feat",
                    "python tools/ship.py gamma --redeploy abc1234", "git push origin feature-branch"):
            self.assertFalse(self.blocked(cmd), cmd)

    def test_a_bare_push_resolves_through_push_then_upstream(self):
        r = self.r
        r.checkout_gamma()
        self.assertTrue(self.blocked("git push"))          # branch gamma, upstream origin/gamma
        self.assertTrue(self.blocked("git push origin HEAD"))
        git(r.work, "checkout", "-b", "feat2")
        self.assertFalse(self.blocked("git push"))
        self.assertFalse(self.blocked("git push origin HEAD"))
        git(r.work, "branch", "--set-upstream-to=origin/gamma", "feat2")   # feat2 tracks gamma
        git(r.work, "config", "push.default", "upstream")
        self.assertTrue(self.blocked("git push"))
        self.assertTrue(self.blocked("git push origin"))
        git(r.work, "config", "remote.origin.pushurl", str(r.origin))
        git(r.work, "config", "branch.feat2.pushRemote", "origin")
        git(r.work, "config", "--unset", "push.default")
        git(r.work, "config", "push.default", "current")
        git(r.work, "branch", "--unset-upstream", "feat2")
        self.assertFalse(self.blocked("git push"))

    def test_dash_C_and_cd_pick_the_target_repo(self):
        r = self.r
        elsewhere = self.root / "elsewhere"
        elsewhere.mkdir()
        r.checkout_gamma()
        # session cwd is somewhere harmless; the command points at the repo on gamma
        self.assertTrue(self.blocked(f'git -C "{r.work}" push', str(elsewhere)))
        self.assertTrue(self.blocked(f'git -C "{r.work}" push origin gamma', str(elsewhere)))
        self.assertTrue(self.blocked(f'cd "{r.work}" && git push', str(elsewhere)))
        self.assertTrue(self.blocked(f'cd "{r.work}"; git push origin main', str(elsewhere)))
        self.assertTrue(self.blocked(f'Set-Location "{r.work}"; git push', str(elsewhere)))
        # the caller's cwd is on gamma but the command targets a different branch's checkout
        git(r.work, "worktree", "add", "-b", "wt-feat", str(self.root / "wt"), "gamma")
        self.assertFalse(self.blocked(f'git -C "{self.root / "wt"}" push origin HEAD', self.cwd))
        self.assertFalse(self.blocked(f'cd "{self.root / "wt"}" && git push origin HEAD', self.cwd))
        # relative -C
        self.assertTrue(self.blocked("git -C work push origin gamma", str(self.root)))

    def test_only_slay_my_stats_repos_are_guarded(self):
        other = self.root / "other-project"
        other.mkdir()
        git(other, "init", "-b", "main")
        git(other, "remote", "add", "origin", "https://github.com/someone/else.git")
        self.assertFalse(self.blocked("git push origin main", str(other)))
        self.assertFalse(self.blocked("git push origin gamma", str(other)))
        self.assertFalse(self.blocked("git push", str(other)))
        self.assertFalse(self.blocked("git push origin main", str(self.root)))  # not a repo at all
        git(other, "remote", "set-url", "origin", "https://example.invalid/me/slay-my-stats.git")
        self.assertTrue(self.blocked("git push origin main", str(other)))
        self.assertTrue(self.blocked("git push https://example.invalid/me/slay-my-stats.git HEAD:main", str(self.root)))
        # a deploy run is caught by its path, from any cwd
        self.assertTrue(self.blocked("python tools/deploy.py --stage prod", str(self.root)))

    def test_implicit_destination_follows_remote_push_config(self):
        r = self.r
        git(r.work, "checkout", "-b", "feat3")
        self.assertFalse(self.blocked("git push"))
        git(r.work, "config", "remote.origin.push", "HEAD:main")
        self.assertTrue(self.blocked("git push"))
        self.assertTrue(self.blocked("git push origin"))
        git(r.work, "config", "remote.origin.push", "HEAD:feat3")
        self.assertFalse(self.blocked("git push"))
        git(r.work, "config", "--add", "remote.origin.push", "HEAD:gamma")
        self.assertTrue(self.blocked("git push origin"))
        git(r.work, "config", "--unset-all", "remote.origin.push")
        git(r.work, "config", "remote.origin.push", "refs/heads/*:refs/heads/*")
        # Sol r3: a pattern push spec updates every matching branch, local main included; fail closed.
        self.assertTrue(self.blocked("git push"))
        self.assertTrue(self.blocked("git push origin"))
        git(r.work, "config", "--unset-all", "remote.origin.push")
        git(r.work, "config", "remote.origin.push", ":")
        self.assertTrue(self.blocked("git push"))
        git(r.work, "config", "--unset-all", "remote.origin.push")
        self.assertFalse(self.blocked("git push origin feat3"))

    def test_pattern_and_matching_refspecs_on_the_command_line_block(self):
        for cmd in ("git push origin 'refs/heads/*:refs/heads/*'", "git push origin refs/heads/*", "git push origin :",
                    "git push origin +refs/heads/*:refs/heads/*"):
            self.assertTrue(self.blocked(cmd), cmd)

    def test_implicit_destination_follows_push_default(self):
        r = self.r
        git(r.work, "checkout", "-b", "feat4")
        git(r.work, "config", "push.default", "matching")
        self.assertTrue(self.blocked("git push"))  # local main and gamma exist: matching would push them
        git(r.work, "config", "push.default", "nothing")
        self.assertFalse(self.blocked("git push"))
        git(r.work, "config", "push.default", "upstream")
        self.assertTrue(self.blocked("git push"))  # no upstream: unresolved, fails closed
        git(r.work, "config", "push.default", "current")
        self.assertFalse(self.blocked("git push"))
        git(r.work, "config", "push.default", "simple")
        git(r.work, "branch", "--set-upstream-to=origin/main", "feat4")
        self.assertTrue(self.blocked("git push"))

    def test_a_push_it_cannot_resolve_fails_closed_with_the_ship_message(self):
        r = self.r
        git(r.work, "checkout", "--detach")
        why = guard.check("git push", self.cwd)
        self.assertIn("unresolved", why)
        p = self.run_hook("git push")
        self.assertEqual(p.returncode, 2)
        self.assertIn("tools/ship.py gamma", p.stderr)

    def test_shell_wrapper_flag_variants(self):
        import base64
        enc = base64.b64encode("git push origin main".encode("utf-16-le")).decode()
        for cmd in ('bash -lc "git push origin main"', "sh -ec 'git push origin gamma'", 'bash -xc "git push origin main"',
                    'bash --norc -c "git push origin main"', 'bash -l -c "git push origin main"',
                    'pwsh -NoProfile -Command "git push origin main"', 'pwsh -NoProfile -c "git push origin main"',
                    'pwsh -Com "git push origin main"', 'powershell -NoLogo -NoProfile -Command git push origin gamma',
                    f"pwsh -EncodedCommand {enc}", "env VAR=x git push origin main", "env -i git push origin main",
                    'env FOO=1 bash -lc "git push origin main"', 'FOO=1 bash -lc "git push origin main"',
                    'env -u X bash -c "git push origin main"', "nohup git push origin main"):
            self.assertTrue(self.blocked(cmd), cmd)
        for cmd in ('bash -lc "git status"', "bash -l script.sh", 'pwsh -NoProfile -Command "git log"',
                    "env VAR=x git push origin feat", "sh -ec 'git push origin feat'"):
            self.assertFalse(self.blocked(cmd), cmd)

    def run_hook(self, command, tool="Bash"):
        payload = json.dumps({"tool_name": tool, "tool_input": {"command": command}, "cwd": self.cwd})
        return subprocess.run([sys.executable, str(REPO / "tools" / "claude_push_guard.py")], input=payload,
                              capture_output=True, text=True, timeout=30)

    def test_hook_exit_2_names_the_ship_command(self):
        p = self.run_hook("git push origin gamma")
        self.assertEqual(p.returncode, 2)
        self.assertIn("tools/ship.py gamma", p.stderr)
        self.assertIn("--confirm-prod", p.stderr)
        self.assertEqual(self.run_hook("git push origin main", tool="PowerShell").returncode, 2)

    def test_hook_allows_ship_and_other_tools(self):
        self.assertEqual(self.run_hook("python tools/ship.py gamma").returncode, 0)
        self.assertEqual(self.run_hook("git push origin gamma", tool="Read").returncode, 0)

    def test_hook_fails_visible_but_open_on_bad_input(self):
        p = subprocess.run([sys.executable, str(REPO / "tools" / "claude_push_guard.py")], input="not json",
                           capture_output=True, text=True, timeout=30)
        self.assertEqual(p.returncode, 0)
        self.assertIn("could not check", p.stderr)

    def test_settings_register_the_hook_and_the_noninteractive_env(self):
        s = json.loads((REPO / ".claude" / "settings.json").read_text(encoding="utf-8"))
        self.assertEqual(s["env"]["DEPLOY_NONINTERACTIVE"], "1")
        hook = s["hooks"]["PreToolUse"][0]
        self.assertIn("Bash", hook["matcher"])
        self.assertIn("PowerShell", hook["matcher"])
        self.assertIn("claude_push_guard.py", hook["hooks"][0]["command"])

    def test_the_parent_folder_template_uses_an_absolute_path_and_the_env(self):
        s = json.loads((REPO / "tools" / "claude_settings_parent.json").read_text(encoding="utf-8"))
        self.assertEqual(s["env"]["DEPLOY_NONINTERACTIVE"], "1")
        cmd = s["hooks"]["PreToolUse"][0]["hooks"][0]["command"]
        self.assertNotIn("CLAUDE_PROJECT_DIR", cmd)
        self.assertIn("%USERPROFILE%/.claude/hooks/claude_push_guard.py", cmd)

    def test_the_hook_runs_from_an_unrelated_cwd_by_absolute_path(self):
        payload = json.dumps({"tool_name": "Bash", "tool_input": {"command": f'git -C "{self.cwd}" push origin gamma'}, "cwd": str(self.root)})
        p = subprocess.run([sys.executable, str(REPO / "tools" / "claude_push_guard.py")], input=payload, capture_output=True,
                           text=True, timeout=30, cwd=str(self.root), env={k: v for k, v in os.environ.items() if k != "CLAUDE_PROJECT_DIR"})
        self.assertEqual(p.returncode, 2)
        self.assertIn("tools/ship.py gamma", p.stderr)

    def test_a_crash_inside_the_guard_allows_with_a_warning(self):
        payload = json.dumps({"tool_name": "Bash", "tool_input": {"command": "git push origin gamma"}, "cwd": self.cwd})
        code = (f"import sys,runpy; sys.path.insert(0, r'{REPO / 'tools'}'); import claude_push_guard as g; "
                "g.check = lambda *a, **k: 1/0; sys.exit(g.main())")
        p = subprocess.run([sys.executable, "-c", code], input=payload, capture_output=True, text=True, timeout=30)
        self.assertEqual(p.returncode, 0)
        self.assertIn("allowing it", p.stderr)


if __name__ == "__main__":
    unittest.main()


class GuardLineEndings(unittest.TestCase):
    def test_crlf_checkout_matches_lf_copy(self):
        # 2026-12-09: a CRLF worktree refused every deploy against the LF installed copy.
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            d = Path(d); (d / "src" / "tools").mkdir(parents=True)
            hooks = d / "home" / ".claude" / "hooks"; hooks.mkdir(parents=True)
            (d / "src" / "tools" / "claude_push_guard.py").write_bytes(b"a\r\nb\r\n")
            (hooks / "claude_push_guard.py").write_bytes(b"a\nb\n")
            self.assertEqual(ship.guard_status(d / "home", d / "src"), "ok")
            (hooks / "claude_push_guard.py").write_bytes(b"a\nc\n")
            self.assertEqual(ship.guard_status(d / "home", d / "src"), "stale")


class AwsProfileDefault(unittest.TestCase):
    def test_sets_profile_only_when_no_credentials_named(self):
        e = {}
        self.assertEqual(ship.default_aws_profile(e), "sms-claude"); self.assertEqual(e["AWS_PROFILE"], "sms-claude")
        e = {"AWS_PROFILE": "other"}; self.assertIsNone(ship.default_aws_profile(e)); self.assertEqual(e["AWS_PROFILE"], "other")
        e = {"AWS_ACCESS_KEY_ID": "x"}; self.assertIsNone(ship.default_aws_profile(e)); self.assertNotIn("AWS_PROFILE", e)
