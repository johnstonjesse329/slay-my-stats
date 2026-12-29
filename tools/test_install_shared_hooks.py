"""The shared-hooks installer (tools/install_shared_hooks.py) and its wrappers, run against temp git repos.

    python tools/test_install_shared_hooks.py
"""
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

TOOLS = Path(__file__).resolve().parent
REPO = TOOLS.parent
INSTALLER = TOOLS / "install_shared_hooks.py"
ENV = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t",
       "GIT_COMMITTER_EMAIL": "t@t", "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_SYSTEM": os.devnull}
for _k in [k for k in ENV if k.startswith("GIT_") and k not in
           ("GIT_AUTHOR_NAME", "GIT_AUTHOR_EMAIL", "GIT_COMMITTER_NAME", "GIT_COMMITTER_EMAIL",
            "GIT_CONFIG_GLOBAL", "GIT_CONFIG_SYSTEM")]:
    del ENV[_k]
# Built from pieces so this file passes its own check.
BAD_LINE = "// kept (" + "own" + "er, 2026-12-06: \"a remark\")"

DELEGATE_PRE_PUSH = """#!/bin/sh
cat > "$(dirname "$0")/prepush.stdin"
echo ran >> "$(dirname "$0")/prepush.ran"
[ -e "$(dirname "$0")/fail-prepush" ] && { echo "delegate pre-push says no" >&2; exit 1; }
exit 0
"""
DELEGATE_PRE_COMMIT = """#!/bin/sh
echo ran >> "$(dirname "$0")/precommit.ran"
exit 0
"""


def run(cwd, *args, check=True, input=None):
    return subprocess.run(args, cwd=cwd, check=check, env=ENV, capture_output=True, text=True, input=input)


_TEMPLATE = {}


def setUpModule():
    """Build the fixture world once: origin, seed clone, main checkout with the installed hooks, one worktree.

    Each test copies it to a fresh temp folder (SharedCases._copy_template) instead of rebuilding it.
    """
    # The temp repos live under a folder whose name contains a space, like "E:/GitHub repos".
    _TEMPLATE["tmp"] = tempfile.TemporaryDirectory(prefix="smst hooks ")
    root = Path(_TEMPLATE["tmp"].name)
    bare, seed, main = root / "origin.git", root / "seed", root / "main checkout"
    wt, delegate = root / "wt one", root / "delegate hooks"
    run(root, "git", "init", "-q", "--bare", "-b", "main", str(bare))
    run(root, "git", "clone", "-q", str(bare), str(seed))
    run(seed, "git", "checkout", "-q", "-b", "main")
    for rel in ("tools/check_pushed_history.py", "tools/check_owner_quotes.py", "githooks/post-checkout"):
        dst = seed / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_bytes((REPO / rel).read_bytes().replace(b"\r\n", b"\n"))
    run(seed, "git", "add", "-A")
    run(seed, "git", "commit", "-q", "-m", "base")
    run(seed, "git", "push", "-q", "origin", "main")
    run(root, "git", "clone", "-q", str(bare), str(main))
    delegate.mkdir()
    (delegate / "pre-push").write_bytes(DELEGATE_PRE_PUSH.encode())
    (delegate / "pre-commit").write_bytes(DELEGATE_PRE_COMMIT.encode())
    for f in delegate.iterdir():
        f.chmod(0o755)
    run(main, "git", "config", "core.hooksPath", delegate.as_posix())
    (main / ".git" / "old-history-shas.txt").write_text("", encoding="utf-8")
    # The fixture's files do not depend on MSYS_NO_PATHCONV, so it is built with it unset.
    saved = ENV.pop("MSYS_NO_PATHCONV", None)
    try:
        run(main, sys.executable, str(INSTALLER))
    finally:
        if saved is not None:
            ENV["MSYS_NO_PATHCONV"] = saved
    run(main, "git", "worktree", "add", "-q", "-b", "work", str(wt))
    _TEMPLATE["root"] = root


def tearDownModule():
    _TEMPLATE["tmp"].cleanup()


class SharedCases:
    # None: MSYS_NO_PATHCONV unset in the hook environment; "1": set, as the deploy runbook requires.
    MSYS_NO_PATHCONV = None

    def _copy_template(self, root):
        """Copy the template world to `root` and point every recorded absolute path at the new place."""
        old = _TEMPLATE["root"]
        shutil.copytree(old, root, symlinks=True, dirs_exist_ok=True)
        pairs = [(str(old), str(root)), (old.as_posix(), root.as_posix()),
                 (str(old).replace("\\", "\\\\"), str(root).replace("\\", "\\\\"))]  # git config doubles backslashes
        common = root / "main checkout" / ".git"
        files = [common / "config", root / "seed" / ".git" / "config", root / "wt one" / ".git",
                 common / "shared-hooks" / "delegate-dir", common / "shared-hooks" / "state.json"]
        files += list((common / "worktrees").glob("*/gitdir"))
        for f in files:
            data = f.read_bytes()
            for o, n in pairs:
                data = data.replace(o.encode(), n.encode())
            with open(f, "r+b") as fh:  # r+b: git marks .git entries hidden, which blocks a plain rewrite
                fh.truncate(0)
                fh.write(data)

    def setUp(self):
        # The hooks run with ENV; the wrappers must work with and without Git Bash's path conversion.
        if self.MSYS_NO_PATHCONV is None:
            ENV.pop("MSYS_NO_PATHCONV", None)
        else:
            ENV["MSYS_NO_PATHCONV"] = self.MSYS_NO_PATHCONV
        self.addCleanup(ENV.pop, "MSYS_NO_PATHCONV", None)
        self._tmp = tempfile.TemporaryDirectory(prefix="smst hooks ")
        self.addCleanup(self._tmp.cleanup)
        root = Path(self._tmp.name)
        self.root = root
        self.bare = root / "origin.git"
        self.seed = root / "seed"
        self.main = root / "main checkout"
        self.wt = root / "wt one"
        self.delegate = root / "delegate hooks"
        self._copy_template(root)

    @property
    def common(self):
        return self.main / ".git"

    def g(self, cwd, *args, check=True, input=None):
        return run(cwd, "git", *args, check=check, input=input)

    def install(self, *flags, check=True):
        return run(self.main, sys.executable, str(INSTALLER), *flags, check=check)

    def commit(self, cwd, name, text, msg="c", sha=False):
        p = Path(cwd) / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
        self.g(cwd, "add", "-f", name)
        self.g(cwd, "commit", "-q", "--no-verify", "-m", msg)
        return self.g(cwd, "rev-parse", "HEAD").stdout.strip() if sha else None

    def origin_has(self, branch):
        return run(self.bare, "git", "rev-parse", "--verify", "-q", f"refs/heads/{branch}", check=False).returncode == 0

    # (a)
    def test_a_new_branch_with_old_history_grandparent_refused(self):
        self.g(self.wt, "checkout", "-q", "-b", "old")
        grand = self.commit(self.wt, "g.txt", "g\n", "grand", sha=True)
        self.commit(self.wt, "p.txt", "p\n", "parent")
        self.commit(self.wt, "t.txt", "t\n", "tip")
        (self.common / "old-history-shas.txt").write_text(grand + "\n", encoding="utf-8")
        r = self.g(self.wt, "push", "origin", "old", check=False)
        self.assertNotEqual(r.returncode, 0, r.stderr)
        self.assertIn("old-history", r.stderr)
        self.assertFalse(self.origin_has("old"))

    # (b)
    def test_b_clean_branch_passes_and_delegate_pre_push_runs(self):
        self.commit(self.wt, "ok.txt", "fine\n", "fine work")
        r = self.g(self.wt, "push", "origin", "work", check=False)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("check_pushed_history: ok", r.stderr)
        self.assertTrue(self.origin_has("work"))
        self.assertTrue((self.delegate / "prepush.ran").is_file())
        self.assertIn("refs/heads/work", (self.delegate / "prepush.stdin").read_text())

    # (c)
    def test_c_multi_ref_push_with_one_bad_ref_refused(self):
        self.commit(self.wt, "good.txt", "fine\n", "good")
        self.g(self.wt, "branch", "good")
        self.g(self.wt, "checkout", "-q", "-b", "bad", "main")
        self.commit(self.wt, "bad.txt", f"x\n{BAD_LINE}\n", "bad")
        r = self.g(self.wt, "push", "origin", "good", "bad", check=False)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("bad.txt:2", r.stderr)
        self.assertFalse(self.origin_has("good"))
        self.assertFalse(self.origin_has("bad"))

    # (d)
    def test_d_delegate_pre_push_failure_refuses(self):
        (self.delegate / "fail-prepush").write_text("x")
        self.commit(self.wt, "ok.txt", "fine\n", "fine work")
        r = self.g(self.wt, "push", "origin", "work", check=False)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("delegate pre-push says no", r.stderr)
        self.assertFalse(self.origin_has("work"))

    # (e)
    def test_e2_wrapper_exports_shared_hooks_var(self):
        (self.delegate / "pre-commit").write_bytes(b'#!/bin/sh\necho "SHARED_HOOKS=$SHARED_HOOKS" >&2\n')
        self.commit(self.wt, "q.txt", "q\n", "q")
        r = self.g(self.wt, "commit", "-q", "--allow-empty", "-m", "again")
        self.assertIn("SHARED_HOOKS=1", r.stderr)

    def test_e3_raw_pre_push_refuses_and_names_the_fix(self):
        # git ran githooks/pre-push directly (core.hooksPath = githooks): the shared hooks are bypassed.
        env = {k: v for k, v in ENV.items() if k != "SHARED_HOOKS"}
        repo = self.root / "raw"
        repo.mkdir()
        run(repo, "git", "init", "-q")
        run(repo, "git", "config", "core.hooksPath", "githooks")
        # git starts its own sh, as for a real hook: sh itself may not be on PATH (Windows, only Git\cmd).
        got = subprocess.run(["git", "-c", "alias.raw=!sh", "raw", str(REPO / "githooks" / "pre-push"), "origin", "x"], cwd=repo, env=env,
                             capture_output=True, text=True, input="")
        self.assertEqual(got.returncode, 1, got.stderr)
        self.assertIn("SHARED HOOKS NOT ACTIVE: core.hooksPath is githooks", got.stderr)
        self.assertIn("Fix: python tools/install_shared_hooks.py", got.stderr)

    def test_e_delegate_pre_commit_still_runs(self):
        (self.wt / "n.txt").write_text("n\n")
        self.g(self.wt, "add", "n.txt")
        self.g(self.wt, "commit", "-q", "-m", "via hook")
        self.assertTrue((self.delegate / "precommit.ran").is_file())

    def _advance_origin(self):
        self._n = getattr(self, "_n", 0) + 1
        tip = self.commit(self.seed, f"next{self._n}.txt", "n\n", "next", sha=True)
        run(self.seed, "git", "push", "-q", "origin", "main")
        return tip

    # (f)
    def test_f_checkout_main_pulls_and_offline_only_warns(self):
        self.g(self.main, "checkout", "-q", "-b", "side")
        tip = self._advance_origin()
        r = self.g(self.main, "checkout", "main", check=False)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.g(self.main, "rev-parse", "HEAD").stdout.strip(), tip)
        # Offline: origin becomes unreachable, the checkout still succeeds with a warning.
        self.g(self.main, "checkout", "-q", "side")
        self._advance_origin()
        self.g(self.main, "remote", "set-url", "origin", str(self.root / "nowhere.git"))
        r = self.g(self.main, "checkout", "main", check=False)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("WARNING", r.stderr)
        self.assertEqual(self.g(self.main, "symbolic-ref", "--short", "HEAD").stdout.strip(), "main")
        self.assertEqual(self.g(self.main, "rev-parse", "HEAD").stdout.strip(), tip)

    # (g)
    def test_g_uninstall_restores_previous_hooks_path(self):
        shared = (self.common / "shared-hooks").resolve().as_posix()
        self.assertEqual(self.g(self.main, "config", "core.hooksPath").stdout.strip(), shared)
        self.install("--uninstall")
        self.assertEqual(self.g(self.main, "config", "core.hooksPath").stdout.strip(), self.delegate.as_posix())
        # Re-install keeps the original delegate, not the shared folder itself.
        self.install()
        self.install()
        state = (self.common / "shared-hooks" / "delegate-dir").read_text().strip()
        self.assertEqual(state, self.delegate.as_posix())

    # (h)
    def test_h_missing_sha_list_refuses_push_and_install(self):
        self.commit(self.wt, "ok.txt", "fine\n", "fine work")
        (self.common / "old-history-shas.txt").unlink()
        r = self.g(self.wt, "push", "origin", "work", check=False)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("old-history-shas.txt", r.stderr)
        self.assertFalse(self.origin_has("work"))
        r = self.install(check=False)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("old-history-shas.txt", r.stderr)

    def test_install_refuses_when_fetch_fails_unless_offline(self):
        self.g(self.main, "remote", "set-url", "origin", str(self.root / "nowhere.git"))
        self.assertNotEqual(self.install(check=False).returncode, 0)
        r = self.install("--offline", check=False)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("offline", r.stdout)

    def test_wrappers_cover_delegate_hooks(self):
        names = {p.name for p in (self.common / "shared-hooks").iterdir()}
        self.assertTrue({"pre-push", "post-checkout", "pre-commit"} <= names)
        for n in ("pre-push", "post-checkout", "pre-commit"):
            self.assertNotIn(b"\r", (self.common / "shared-hooks" / n).read_bytes())


class PathConvUnset(SharedCases, unittest.TestCase):
    MSYS_NO_PATHCONV = None


class NoPathConv(SharedCases, unittest.TestCase):
    MSYS_NO_PATHCONV = "1"


if __name__ == "__main__":
    unittest.main()
