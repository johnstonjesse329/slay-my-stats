"""The What's new screenshot check (tools/check_whatsnew_shots.py), against a throwaway repo.

    python tools/test_check_whatsnew_shots.py
"""
import contextlib, datetime, io, os, subprocess, sys, tempfile, unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import check_whatsnew_shots as c  # noqa: E402


def sh(cwd, *args, date=None):
    env = dict(os.environ)
    if date:
        env["GIT_COMMITTER_DATE"] = env["GIT_AUTHOR_DATE"] = f"{date}T12:00:00"
    return subprocess.run(args, cwd=cwd, check=True, capture_output=True, text=True, env=env).stdout.strip()


class Window(unittest.TestCase):
    def test_edge(self):
        head = datetime.date(2026, 12, 8)
        self.assertTrue(c.in_window(datetime.date(2026, 12, 1), head))   # exactly 7 days: checked
        self.assertFalse(c.in_window(datetime.date(2026, 11, 30), head))  # 8 days: skipped
        self.assertTrue(c.in_window(head, head))


class Repo(unittest.TestCase):
    def make(self, post_date):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        r = Path(d.name)
        sh(r, "git", "init", "-q")
        sh(r, "git", "config", "user.email", "t@t"); sh(r, "git", "config", "user.name", "t")
        (r / "site/whats-new/screenshots").mkdir(parents=True); (r / "js").mkdir()
        (r / "site/whats-new/screenshots/a.webp").write_bytes(b"1")
        (r / "js/p.js").write_text("1")
        (r / f"site/whats-new/{post_date}-x.html").write_text(
            '<!--\ntitle: T\nscreenshot: a.webp shows js/p.js\n-->\n<img src="/a.webp">\n')
        sh(r, "git", "add", "-A"); sh(r, "git", "commit", "-qm", "shot", date="2026-12-01")
        (r / "js/p.js").write_text("2")
        sh(r, "git", "commit", "-qam", "code", date="2026-12-08")
        return r

    def run_check(self, r):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            errors = c.check(r)
        return errors, buf.getvalue()

    def test_stale_in_window_fails(self):
        errors, _ = self.run_check(self.make("2026-12-01"))
        self.assertEqual(len(errors), 1)
        self.assertIn("js/p.js", errors[0])

    def test_stale_outside_window_skipped(self):
        errors, out = self.run_check(self.make("2026-11-30"))
        self.assertEqual(errors, [])
        self.assertIn("INFO", out)

    def test_staged_retake_after_committed_source_change_passes(self):
        r = self.make("2026-12-01")  # shot committed 12-01, p.js changed and committed 12-08: stale
        self.assertEqual(len(self.run_check(r)[0]), 1)
        (r / "site/whats-new/screenshots/a.webp").write_bytes(b"retaken")
        sh(r, "git", "add", "site/whats-new/screenshots/a.webp")
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            self.assertEqual(c.check(r, use_index=True), [])

    def test_staged_source_alone_fails(self):
        r = self.make("2026-12-01")
        (r / "site/whats-new/screenshots/a.webp").write_bytes(b"retaken")
        sh(r, "git", "add", "-A"); sh(r, "git", "commit", "-qm", "retake", date="2026-12-08")
        (r / "js/p.js").write_text("3")
        sh(r, "git", "add", "js/p.js")
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(len(c.check(r, use_index=True)), 1)


if __name__ == "__main__":
    unittest.main()
