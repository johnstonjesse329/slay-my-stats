"""tools/whats_at.py and the build stamp of tools/deploy.py, against throwaway git repos.

    python -m unittest tools.test_whats_at      (or: python tools/test_whats_at.py, or pytest tools/test_whats_at.py)

No network beyond a local http.server; no AWS.
"""
import datetime
import http.server
import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path

TOOLS = Path(__file__).resolve().parent
sys.path.insert(0, str(TOOLS))
import deploy  # noqa: E402

TOOL = TOOLS / "whats_at.py"


def sh(cwd, *args):
    return subprocess.run(args, cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


def commit(repo, name, text="x\n"):
    (Path(repo) / name).write_text(text)
    sh(repo, "git", "add", "-A")
    sh(repo, "git", "commit", "-qm", name)
    return sh(repo, "git", "rev-parse", "HEAD")


def run_tool(cwd, *args, env=None):
    r = subprocess.run([sys.executable, str(TOOL), *args], cwd=cwd, capture_output=True, text=True,
                       env={**os.environ, **(env or {})})
    return r.returncode, r.stdout


class WhatsAtTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        t = Path(self.tmp.name)
        self.seed, self.origin, self.clone = t / "seed", t / "origin.git", t / "clone"
        sh(t, "git", "init", "-q", "-b", "main", str(self.seed))
        for k, v in (("user.email", "t@example.com"), ("user.name", "t")):
            sh(self.seed, "git", "config", k, v)
        self.first = commit(self.seed, "a.txt")
        sh(t, "git", "clone", "-q", "--bare", str(self.seed), str(self.origin))
        sh(t, "git", "clone", "-q", str(self.origin), str(self.clone))

    def tearDown(self):
        self.tmp.cleanup()

    def advance_origin(self, name):
        new = commit(self.seed, name, "needle\n")
        sh(self.seed, "git", "push", "-q", str(self.origin), "main")
        return new

    def test_stale_clone_reports_new_sha(self):
        new = self.advance_origin("newfile")
        self.assertNotEqual(sh(self.clone, "git", "rev-parse", "main"), new)   # local main and origin/main are stale
        code, out = run_tool(self.clone, "main", "--has", "newfile", "--has", "nope", "--grep", "needle")
        self.assertEqual(code, 0, out)
        self.assertTrue(out.startswith(f"origin/main at {new} (fetched "), out)
        self.assertIn("newfile: present", out)
        self.assertIn("nope: absent", out)
        self.assertIn(f"{new}:newfile:1:needle", out)

    def test_offline_never_falls_back_to_cached_ref(self):
        self.assertTrue(sh(self.clone, "git", "rev-parse", "refs/remotes/origin/main"))
        sh(self.clone, "git", "remote", "set-url", "origin", str(Path(self.tmp.name) / "missing.git"))
        code, out = run_tool(self.clone, "main", "--has", "a.txt")
        self.assertEqual(code, 3)
        self.assertTrue(out.startswith("UNVERIFIED"), out)
        self.assertNotIn("present", out)

    def test_fetch_failure_reason_is_the_fatal_line(self):
        env = {"GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "url.E:/nonexistent-host/.insteadOf",
               "GIT_CONFIG_VALUE_0": "https://github.com/"}
        sh(self.clone, "git", "remote", "set-url", "origin", "https://github.com/x/y.git")
        code, out = run_tool(self.clone, "main", env=env)
        self.assertEqual(code, 3)
        self.assertTrue(out.startswith("UNVERIFIED: git fetch failed: fatal:"), out)
        self.assertLessEqual(len(out.strip()), 260)

    def test_unknown_branch(self):
        code, out = run_tool(self.clone, "no-such-branch")
        self.assertEqual(code, 3)
        self.assertTrue(out.startswith("UNVERIFIED"), out)

    def test_usage_error(self):
        self.assertEqual(run_tool(self.clone)[0], 2)
        self.assertEqual(run_tool(self.clone, "live", "--stage", "nope")[0], 2)

    def serve(self, body, status=200):
        class H(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(status)
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *a):
                pass
        srv = http.server.HTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.shutdown)
        return f"http://127.0.0.1:{srv.server_port}/build.json"

    def test_live_reports_served_sha_and_distance(self):
        self.advance_origin("two")
        newest = self.advance_origin("three")
        stamp = {"commit": self.first, "deployed": "2026-01-02T03:04:05Z", "stage": "prod", "dirty": False}
        code, out = run_tool(self.clone, "live", env={"WHATS_AT_URL": self.serve(json.dumps(stamp).encode())})
        self.assertEqual(code, 0, out)
        self.assertIn(f"prod serves {self.first} (deployed 2026-01-02T03:04:05Z, read ", out)
        self.assertIn("2 commits behind origin/main", out)
        self.assertNotIn(f"serves {newest}", out)

    def test_live_equal_and_unknown_commit(self):
        main_sha = self.first
        ok = {"commit": main_sha, "deployed": "d", "stage": "prod", "dirty": False}
        code, out = run_tool(self.clone, "live", env={"WHATS_AT_URL": self.serve(json.dumps(ok).encode())})
        self.assertIn("relation: equal to origin/main", out)
        odd = dict(ok, commit="f" * 40)
        code, out = run_tool(self.clone, "live", env={"WHATS_AT_URL": self.serve(json.dumps(odd).encode())})
        self.assertIn("a commit this clone does not have", out)

    def test_live_unreadable_or_error(self):
        for body, status in ((b"<html>", 200), (b"{}", 200), (b"", 404)):
            code, out = run_tool(self.clone, "live", env={"WHATS_AT_URL": self.serve(body, status)})
            self.assertEqual(code, 3, out)
            self.assertTrue(out.startswith("UNVERIFIED"), out)
        code, out = run_tool(self.clone, "live", env={"WHATS_AT_URL": "http://127.0.0.1:1/build.json"})
        self.assertEqual((code, out.startswith("UNVERIFIED")), (3, True))


class BuildStampTest(unittest.TestCase):
    def test_export_commit_is_clean(self):
        now = datetime.datetime(2026, 3, 4, 5, 6, 7, tzinfo=datetime.timezone.utc)
        sha = "a" * 40
        self.assertEqual(deploy.build_stamp("gamma", sha, now),
                         {"commit": sha, "deployed": "2026-03-04T05:06:07Z", "stage": "gamma", "dirty": False})

    def test_working_tree_dirty_only_with_changes(self):
        real = deploy.git
        try:
            for status, expected in (("", False), (" M build_site.py", True)):
                deploy.git = lambda *a, status=status, **k: status if a[0] == "status" else "c" * 40
                s = deploy.build_stamp("prod", None)
                self.assertEqual((s["commit"], s["dirty"]), ("c" * 40, expected))
        finally:
            deploy.git = real

    def test_written_and_never_cached(self):
        with tempfile.TemporaryDirectory() as d:
            deploy.write_build_stamp(Path(d), "prod", "b" * 40)
            self.assertEqual(json.loads((Path(d) / "build.json").read_text())["commit"], "b" * 40)
        self.assertEqual(deploy.dist_cache_control("build.json"), "no-cache")
        self.assertIn(".json", deploy.CONTENT_TYPES)


if __name__ == "__main__":
    unittest.main()
