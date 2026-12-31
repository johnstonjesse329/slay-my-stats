"""tools/detach.py: killing the command that started a run does not stop it. Stub steps only, real processes."""
import io
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

TOOLS = Path(__file__).resolve().parent
sys.path.insert(0, str(TOOLS))
import detach  # noqa: E402
import progress  # noqa: E402
import release  # noqa: E402
import ship  # noqa: E402

# The command under test: notes that it started, waits for the file "go" (or Ctrl+C), then writes "done".
STUB = """
import sys, time
from pathlib import Path
d = Path(sys.argv[1])
with open(d / "starts", "a") as f: f.write("x")
print("stub: started", flush=True)
try:
    end = time.time() + 30
    while not (d / "go").exists() and time.time() < end:
        time.sleep(0.05)
except KeyboardInterrupt:
    (d / "interrupted").write_text("1")
    sys.exit(5)
(d / "done").write_text("1")
print("stub: finished", flush=True)
sys.exit(3)
"""
# A caller, as a tool shell is: it asks for the run and follows it.
CALLER = """
import sys
sys.path.insert(0, sys.argv[1])
import detach
repo, d, key = sys.argv[2], sys.argv[3], sys.argv[4]
sys.exit(detach.run(repo, key, [sys.executable, d + "/stub.py", d], ["run", "a"], cwd=repo))
"""


def kill_tree(pid: int) -> None:
    """What a tool timeout does: end the process and everything found under it by parent pid."""
    if os.name == "nt":
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(pid)], capture_output=True, check=False)
    else:
        out = subprocess.run(["ps", "-eo", "pid=,ppid="], capture_output=True, text=True).stdout
        rows = [tuple(map(int, x.split())) for x in out.splitlines()]
        todo = [pid]
        for p in todo:
            todo += [c for c, parent in rows if parent == p]
        for p in todo:
            try:
                os.kill(p, 9)
            except ProcessLookupError:
                pass


def wait_for(path: Path, seconds: float = 20) -> bool:
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if path.exists():
            return True
        time.sleep(0.05)
    return False


class Detach(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.d = Path(tmp.name)
        self.repo = self.d / "repo"
        subprocess.run(["git", "init", "-q", str(self.repo)], check=True)
        self.commit()
        (self.d / "stub.py").write_text(STUB, encoding="utf-8")
        (self.d / "caller.py").write_text(CALLER, encoding="utf-8")
        self.addCleanup(lambda: (self.d / "go").write_text("1"))   # no stub is left waiting
        env = mock.patch.dict(os.environ)   # this suite may itself run inside a detached release
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop(detach.MARK, None)

    def git(self, *args):
        subprocess.run(["git", "-C", str(self.repo), "-c", "user.name=t", "-c", "user.email=t@example.invalid",
                        "-c", "core.hooksPath=none", *args], check=True, capture_output=True)

    def commit(self):
        self.git("commit", "-q", "--allow-empty", "-m", "c")

    def caller(self, key="k"):
        p = subprocess.Popen([sys.executable, str(self.d / "caller.py"), str(TOOLS), str(self.repo), str(self.d), key],
                             stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.addCleanup(lambda: p.poll() is None and kill_tree(p.pid))
        self.assertTrue(wait_for(self.d / "starts"), "the run never started")
        return p

    def again(self, argv=("run", "a"), key="k", cwd=None, **kw):
        out = io.StringIO()
        cmd = [sys.executable, str(self.d / "stub.py"), str(self.d)]
        rc = detach.run(self.repo, key, cmd, list(argv), cwd=cwd or self.repo, out=out, **kw)
        return rc, out.getvalue()

    def finish(self):
        (self.d / "go").write_text("1")
        self.assertTrue(wait_for(self.d / "done"), "the run did not survive its caller")
        results = self.repo / "local_data" / "detached"
        end = time.monotonic() + 20
        while not list(results.glob("*.result.json")) and time.monotonic() < end:
            time.sleep(0.05)

    def test_killed_caller_leaves_the_run_and_a_second_call_gets_its_result(self):
        kill_tree(self.caller().pid)
        time.sleep(0.5)
        rc, out = self.again(("run", "b"))
        self.assertEqual(rc, 1)
        self.assertIn("Another run is going", out)
        self.finish()
        rc, out = self.again()
        self.assertEqual(rc, 3)
        self.assertIn("stub: finished", out)
        self.assertIn("whose caller was gone", out)
        self.assertEqual((self.d / "starts").read_text(), "x")
        rc, out = self.again()   # that result has been seen: a new run
        self.assertEqual(rc, 3)
        self.assertEqual((self.d / "starts").read_text(), "xx")

    def test_a_second_call_attaches_to_the_going_run(self):
        kill_tree(self.caller().pid)
        threading.Timer(1.0, lambda: (self.d / "go").write_text("1")).start()
        rc, out = self.again(("run",), bare=True)
        self.assertEqual(rc, 3)
        self.assertIn("attaching to the run", out)
        self.assertEqual((self.d / "starts").read_text(), "x")

    def test_without_detaching_the_kill_takes_the_run_with_it(self):
        """The control: the same kill on a plain child. It shows the kill above reaches what it should."""
        (self.d / "caller.py").write_text(
            "import subprocess, sys\n"
            "sys.exit(subprocess.run([sys.executable, sys.argv[3] + '/stub.py', sys.argv[3]]).returncode)\n",
            encoding="utf-8")
        kill_tree(self.caller().pid)
        (self.d / "go").write_text("1")
        self.assertFalse(wait_for(self.d / "done", 2))

    def test_ctrl_c_in_the_caller_reaches_the_run(self):
        sleep, hit = time.sleep, []

        def interrupt_once(s):
            if not hit and (self.d / "starts").exists():
                hit.append(1)
                raise KeyboardInterrupt
            sleep(s)

        with mock.patch.object(detach.time, "sleep", interrupt_once), self.assertRaises(KeyboardInterrupt):
            self.again()
        self.assertTrue((self.d / "interrupted").exists())   # the real signal arrived, not the tree kill
        self.assertFalse((self.d / "done").exists())
        log = next((self.repo / "local_data" / "detached").glob("k-*.log"))
        self.assertNotIn("COULD NOT BE SENT", log.read_text(encoding="utf-8"))

    @unittest.skipUnless(os.name == "nt", "Windows console signals")
    def test_a_ctrl_c_that_cannot_be_sent_ends_the_tree_and_says_so(self):
        p = subprocess.Popen([sys.executable, "-c", "import subprocess, sys, time\n"
                              "c = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)'])\n"
                              "print(c.pid, flush=True)\ntime.sleep(30)"], stdout=subprocess.PIPE, text=True)
        self.addCleanup(lambda: p.poll() is None and kill_tree(p.pid))
        self.addCleanup(p.stdout.close)
        grandchild = int(p.stdout.readline())
        with open(self.d / "log", "ab") as f:
            detach.interrupt(p, f, send=lambda: 0)
        p.wait(timeout=20)
        self.assertIn("COULD NOT BE SENT", (self.d / "log").read_text())
        self.assertIsNone(progress.proc_start(grandchild))

    def test_two_runs_in_the_same_second_do_not_share_files(self):
        """A shared name hands the second run the first one's result, which then comes back after a later ship."""
        real, logs = time.strftime, []
        (self.d / "go").write_text("1")
        with mock.patch.object(detach.time, "strftime",
                               lambda f, *a: "20260101-000000" if f == "%Y%m%d-%H%M%S" else real(f, *a)):
            for _ in range(2):
                self.again()
                logs.append(json.loads((self.repo / "local_data" / "detached" / "k.json").read_text())["log"])
        self.assertNotEqual(logs[0], logs[1])

    def test_a_result_is_not_replayed_after_a_later_ship_or_release_change(self):
        ok = self.repo / ".git" / "slay-my-stats-prod-ok"
        queue = self.repo / ".git" / release.QUEUE_FILE
        changes = [lambda: ok.write_text("b" * 40),
                   lambda: (self.repo / ".git" / release.GAMMA_OK_FILE).write_text("c" * 40),
                   lambda: queue.write_text('{"version": 1, "release": {"state": "deployed"}}')]
        (self.d / "go").write_text("1")
        results = self.repo / "local_data" / "detached"
        for n, change in enumerate(changes, 1):
            self.again()
            result = max(results.glob("*.result.json"), key=lambda f: f.stat().st_mtime_ns)
            doc = json.loads(result.read_text())
            result.write_text(json.dumps({**doc, "delivered": False}))   # as if its caller had gone
            change()
            rc, out = self.again()
            self.assertNotIn("whose caller was gone", out, n)

    def test_a_ship_run_is_not_shared_with_another_folder_or_head(self):
        other = self.d / "other"
        self.git("worktree", "add", "-q", "--detach", str(other))
        kill_tree(self.caller("ship-gamma").pid)
        rc, out = self.again(key="ship-gamma", cwd=other)
        self.assertEqual(rc, 1, out)
        self.assertIn("Another run is going", out)
        self.commit()
        rc, out = self.again(key="ship-gamma")
        self.assertEqual(rc, 1, out)
        self.assertIn("Another run is going", out)
        self.finish()
        rc, out = self.again(key="ship-gamma", cwd=other)   # finished, but not this folder's: a run of its own
        self.assertNotIn("whose caller was gone", out)
        self.assertEqual((self.d / "starts").read_text(), "xx")

    def test_the_launcher_records_the_supervisor_before_it_exits(self):
        state = self.d / "s.json"
        state.write_text(json.dumps({"argv": [], "cmd": [sys.executable, str(self.d / "stub.py"), str(self.d)],
                                     "cwd": str(self.repo), "at": "now", "log": str(self.d / "s.log")}))
        p = subprocess.run([sys.executable, str(TOOLS / "detach.py"), "launch", str(state)], capture_output=True,
                           text=True, timeout=30)
        recorded = json.loads(state.read_text()).get("process")
        (self.d / "go").write_text("1")
        self.assertTrue(wait_for(self.d / "s.result.json"))
        self.assertEqual((recorded or {}).get("pid"), json.loads(p.stdout)["pid"])

    def test_release_run_and_ship_go_through_it(self):
        with mock.patch.object(detach, "run", return_value=3) as run, \
                mock.patch.object(release, "toplevel", return_value=self.repo):
            self.assertEqual(release.main(["run"]), 3)
            self.assertEqual(run.call_args.args[1], "release-run")
            self.assertTrue(run.call_args.kwargs["bare"])
            self.assertEqual(ship.main(["gamma"]), 3)
            self.assertEqual(run.call_args.args[1], "ship-gamma")


if __name__ == "__main__":
    unittest.main()
