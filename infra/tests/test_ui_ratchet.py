"""tools/check_ui_ratchet.py: hand-built UI patterns may not grow past the committed baseline."""
import contextlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "tools"))
import check_ui_ratchet as ratchet  # noqa: E402


class Signals(unittest.TestCase):
    def count(self, text, suffix=".js"):
        return {s: len(v) for s, v in ratchet.scan_text(text, suffix).items()}

    def test_markup_and_script_signals(self):
        self.assertEqual(self.count('x = `<table class="a">`; document.createElement("table");'), {"table": 2})
        self.assertEqual(self.count('`<th data-sort="n">\u25b2`'), {"sort-header": 2})
        self.assertEqual(self.count('`<b title="${x}">`; el.title = "y"; el.setAttribute("title", z);'), {"native-title": 3})
        self.assertEqual(self.count('const title = "a"; document.title = b; if (el.title == c) {}'), {})
        self.assertEqual(self.count('matchMedia("(max-width: 700px)"); matchMedia(`(max-width: ${BP}px)`);'),
                         {"matchmedia-px": 1})

    def test_comment_lines_do_not_count(self):
        self.assertEqual(self.count('// <table>\n  /* title="a"\n <table> */\nx = 1;'), {})

    def test_css_signals(self):
        css = ("@media (max-width: 700px) { .a { display: none; } }\n"
               "@media (min-width: 900px) { .b { display: none; } }\n"
               ".c { border: 1px solid red; border-radius: 4px; padding: 2px; }\n"
               ".d { border: none; border-radius: 4px; padding: 2px; }\n"
               ".e { border: 1px solid red; padding: 2px; }\n")
        self.assertEqual(ratchet.scan_text(css, ".css"), {"phone-hide": [1], "own-box": [3]})
        self.assertEqual(ratchet.scan_text(f"<p></p>\n<style>\n{css}</style>", ".html"),
                         {"phone-hide": [3], "own-box": [5]})


class Ratchet(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        (self.root / "tools").mkdir()
        (self.root / "js").mkdir()
        self.write(2)
        self.assertEqual(self.run_main("--init")[0], 0)

    def write(self, tables, name="a.js"):
        (self.root / "js" / name).write_text("<table>\n" * tables, encoding="utf-8")

    def run_main(self, *argv):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            code = ratchet.main(list(argv), root=self.root)
        return code, out.getvalue()

    def baseline(self):
        return json.loads((self.root / ratchet.BASELINE).read_text(encoding="utf-8"))

    def test_a_rise_fails_and_names_the_lines(self):
        self.write(3)
        code, out = self.run_main()
        self.assertEqual(code, 1)
        self.assertIn("lines 1, 2, 3", out)
        self.assertEqual(self.run_main("--update")[0], 1)
        self.assertEqual(self.baseline(), {"js/a.js:table": 2})

    def test_a_new_file_starts_at_zero_until_allowed(self):
        self.write(1, "b.js")
        self.assertEqual(self.run_main()[0], 1)
        code, out = self.run_main("--allow", "js/b.js:table")
        self.assertEqual(code, 0)
        self.assertIn(ratchet.COMMIT_NOTE, out)
        self.assertEqual(self.run_main()[0], 0)

    def test_a_fall_passes_and_update_lowers(self):
        self.write(1)
        code, out = self.run_main()
        self.assertEqual((code, "--update" in out), (0, True))
        code, out = self.run_main("--update")
        self.assertEqual((code, ratchet.COMMIT_NOTE in out), (0, True))
        self.assertEqual(self.baseline(), {"js/a.js:table": 1})
        self.assertEqual(self.run_main("--init")[0], 1)

    def test_the_repo_is_within_its_baseline(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            self.assertEqual(ratchet.main([]), 0, out.getvalue())


class Hook(unittest.TestCase):
    """githooks/pre-commit, run by git in a throwaway repo whose check scripts all pass."""

    def test_an_unstaged_baseline_change_fails_the_commit(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        env.update(SHARED_HOOKS="1", GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@t",
                   GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@t")

        def git(*args):
            return subprocess.run(["git", *args], cwd=root, env=env, capture_output=True, text=True)

        def write(name, text):
            (root / name).parent.mkdir(parents=True, exist_ok=True)
            (root / name).write_text(text, encoding="utf-8", newline="\n")

        self.assertEqual(git("init", "-q").returncode, 0)
        (root / "githooks").mkdir()
        shutil.copy(REPO / "githooks" / "pre-commit", root / "githooks" / "pre-commit")
        os.chmod(root / "githooks" / "pre-commit", 0o755)
        for name in ("secrets", "owner_quotes", "styles", "ui_ratchet", "beta_not_filtering"):
            write(f"tools/check_{name}.py", "")
        write("infra/.venv/bin/python", f'#!/bin/sh\nexec "{Path(sys.executable).as_posix()}" "$@"\n')
        os.chmod(root / "infra/.venv/bin/python", 0o755)
        write(ratchet.BASELINE, "{}\n")
        self.assertEqual(git("add", "githooks", "tools").returncode, 0)
        self.assertEqual(git("config", "core.hooksPath", "githooks").returncode, 0)
        write("js/a.js", "x = 1;\n")
        git("add", "js")
        write(ratchet.BASELINE, '{"js/a.js:table": 1}\n')
        done = git("commit", "-qm", "c")
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("unstaged changes", done.stderr)
        git("add", ratchet.BASELINE)
        done = git("commit", "-qm", "c")
        self.assertEqual(done.returncode, 0, done.stderr)


if __name__ == "__main__":
    unittest.main()
