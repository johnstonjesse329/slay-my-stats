"""tools/ship.py (the guard installer and AWS profile default) and the Claude push guard
(tools/claude_push_guard.py). Touches no AWS: git runs on throwaway repos.

    python infra/tests/test_ship.py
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
        ship.install_guard(home=home, settings_dir=self.root / "p6")
        self.assertEqual(ship.guard_status(home), "ok")
        copy = home / ".claude" / "hooks" / "claude_push_guard.py"
        copy.write_text(copy.read_text(encoding="utf-8") + "# old" + chr(10), encoding="utf-8")
        self.assertEqual(ship.guard_status(home), "stale")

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

    def test_golive_exemption_needs_an_interpreter(self):
        self.assertTrue(self.blocked("grep golive.py x && git push origin HEAD:gamma"))
        self.assertTrue(self.blocked("git push origin HEAD:gamma golive.py"))
        self.assertTrue(self.blocked("echo tools/golive.py; git push origin main"))
        self.assertFalse(self.blocked("python -u tools/golive.py my-branch"))
        self.assertFalse(self.blocked(r"py -3 tools\golive.py undo"))

    def test_allows_ship_and_ordinary_git(self):
        for cmd in ("python tools/golive.py my-branch", "python tools/golive.py undo",
                    r"infra\.venv\Scripts\python.exe tools\golive.py my-branch", "git push origin my-feature",
                    "git push -u origin feat/x", "git status", "git commit -m 'git push origin gamma'",
                    "python tools/deploy.py --lock-status", "git fetch origin gamma", "git log origin/gamma",
                    "git push origin feat --push-option gamma", "git push -o gamma origin feat", "git push --push-option=main origin feat",
                    "git push origin feature-branch"):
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
        self.assertIn("tools/golive.py", p.stderr)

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
        self.assertIn("tools/golive.py", p.stderr)
        self.assertEqual(self.run_hook("git push origin main", tool="PowerShell").returncode, 2)

    def test_hook_allows_ship_and_other_tools(self):
        self.assertEqual(self.run_hook("python tools/golive.py my-branch").returncode, 0)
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
        self.assertIn("tools/golive.py", p.stderr)

    def test_a_crash_inside_the_guard_allows_with_a_warning(self):
        payload = json.dumps({"tool_name": "Bash", "tool_input": {"command": "git push origin gamma"}, "cwd": self.cwd})
        code = (f"import sys,runpy; sys.path.insert(0, r'{REPO / 'tools'}'); import claude_push_guard as g; "
                "g.check = lambda *a, **k: 1/0; sys.exit(g.main())")
        p = subprocess.run([sys.executable, "-c", code], input=payload, capture_output=True, text=True, timeout=30)
        self.assertEqual(p.returncode, 0)
        self.assertIn("allowing it", p.stderr)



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


if __name__ == "__main__":
    unittest.main()
