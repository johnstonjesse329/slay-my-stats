"""The command contract of tools/ship.py, tools/preview.py, tools/deploy.py and tools/worktree_setup.py, from a clean checkout.

    python tools/test_command_contract.py

`--help` of each tool must print its usage and exit 0 with no side effect: no network, no git, no subprocess,
no lock, nothing written. The test copies the tracked files as they are on disk (never the ignored ones) into
a temp folder, runs `python -B tools/<x>.py --help` there with a sitecustomize.py that makes socket connects
and process launches raise, and compares the tree byte for byte afterwards.

Also: ship.py's --help carries SHIP_USAGE, and deploy.py's pre-push refusal prints `use: ` + that constant.
"""
import hashlib
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

TOOLS = Path(__file__).resolve().parent
ROOT = TOOLS.parent

SITECUSTOMIZE = '''
import os, socket, subprocess

def _blocked(what):
    def refuse(*args, **kwargs):
        raise RuntimeError(f"--help must not use {what}")
    return refuse

socket.socket.connect = _blocked("the network")
socket.socket.connect_ex = _blocked("the network")
socket.create_connection = _blocked("the network")
subprocess.Popen.__init__ = _blocked("a subprocess (git, a build, a server)")
os.system = _blocked("a subprocess")
os.popen = _blocked("a subprocess")
'''


def tracked_files() -> list[str]:
    out = subprocess.run(["git", "ls-files", "-z"], cwd=ROOT, capture_output=True, check=True).stdout
    return [n for n in out.decode("utf-8").split("\0") if n]


def tree_digest(root: Path) -> dict[str, str]:
    return {p.relative_to(root).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in sorted(root.rglob("*")) if p.is_file()}


class CommandContract(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory(prefix="smst-contract-")
        cls.clean = Path(cls.tmp.name) / "checkout"
        for name in tracked_files():
            src = ROOT / name
            if src.is_file():   # a tracked file deleted in the working tree is not part of this checkout
                dst = cls.clean / name
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src, dst)
        cls.site = Path(cls.tmp.name) / "blocker"
        cls.site.mkdir()
        (cls.site / "sitecustomize.py").write_text(SITECUSTOMIZE, encoding="utf-8")
        sys.path.insert(0, str(TOOLS))
        import ship
        cls.ship_usage = ship.SHIP_USAGE

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def env(self, **extra):
        env = {k: v for k, v in os.environ.items() if k not in ("PYTHONPATH", "SHIP_ORCHESTRATED")}
        env.update(PYTHONDONTWRITEBYTECODE="1", PYTHONPATH=str(self.site), **extra)
        return env

    def help(self, tool: str) -> str:
        before = tree_digest(self.clean)
        r = subprocess.run([sys.executable, "-B", f"tools/{tool}.py", "--help"], cwd=self.clean, env=self.env(),
                           stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=120)
        self.assertEqual(r.returncode, 0, f"{tool} --help exited {r.returncode}:\n{r.stdout}\n{r.stderr}")
        self.assertTrue(r.stdout.strip(), f"{tool} --help printed no usage on stdout:\n{r.stderr}")
        self.assertEqual(tree_digest(self.clean), before, f"{tool} --help changed the checkout")
        return r.stdout

    def test_ship_help(self):
        out = self.help("ship")
        self.assertIn(self.ship_usage, out)

    def test_preview_help(self):
        out = self.help("preview")
        self.assertIn("tools/preview.py", out)

    def test_worktree_setup_help(self):
        """worktree_setup.py copies data and junctions art folders when run, so --help must not reach that."""
        before = {p.name for p in self.clean.iterdir()}
        out = self.help("worktree_setup")
        self.assertIn("worktree_setup.py", out)
        self.assertEqual({p.name for p in self.clean.iterdir()}, before, "--help created files or links")

    def test_deploy_help(self):
        out = self.help("deploy")
        self.assertIn("--help", out)

    def test_deploy_pre_push_refusal_names_the_release_command(self):
        """A plain `git push` of a deploy branch is refused with the one command that releases."""
        work = Path(self.tmp.name) / "refusal"
        shutil.copytree(self.clean, work)
        subprocess.run(["git", "init", "-q"], cwd=work, check=True, capture_output=True)
        sys.path.insert(0, str(TOOLS))
        import deploy
        branch = next(iter(deploy.DEPLOY_BRANCHES))
        line = f"refs/heads/{branch} {'1' * 40} refs/heads/{branch} {'0' * 40}\n"
        # No blocker here: a push really does use git; only the --help runs must not.
        env = {k: v for k, v in self.env().items() if k != "PYTHONPATH"}
        r = subprocess.run([sys.executable, "-B", "tools/deploy.py", "--pre-push"], cwd=work, env=env,
                           input=line, capture_output=True, text=True, timeout=120)
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("use: " + self.ship_usage, r.stderr)


if __name__ == "__main__":
    unittest.main()
