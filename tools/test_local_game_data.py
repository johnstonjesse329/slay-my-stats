"""local_game_data.status() and the conftest that skips power curve tests needing ignored local game data."""
import ast
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import local_game_data as local_data  # noqa: E402
import run_tests  # noqa: E402

HERE = Path(__file__).resolve().parent


def make(root, snapshot=False, power_data=False):
    root = Path(root)
    if snapshot:
        (root / "game_builds").mkdir(exist_ok=True)
        (root / "game_builds" / "v0.1.0.json").write_text("{}", encoding="utf-8")
    if power_data:
        (root / "power_data.json").write_text("{}", encoding="utf-8")


class Status(unittest.TestCase):
    def check(self, expected_state, expected_missing, **have):
        with tempfile.TemporaryDirectory() as d:
            make(d, **have)
            self.assertEqual(local_data.status(d), (expected_state, expected_missing))

    def test_nothing_there_is_absent(self):
        self.check("absent", [local_data.SNAPSHOTS, local_data.POWER_DATA])

    def test_everything_there_is_present(self):
        self.check("present", [], snapshot=True, power_data=True)

    def test_only_the_snapshot_is_partial(self):
        self.check("partial", [local_data.POWER_DATA], snapshot=True)

    def test_only_power_data_is_partial(self):
        self.check("partial", [local_data.SNAPSHOTS], power_data=True)

    def test_an_empty_game_builds_folder_counts_as_missing(self):
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "game_builds").mkdir()
            self.assertEqual(local_data.status(d)[0], "absent")


# Tests of the runner tools: they name the run log folders to build fake ones, and do not read real logs.
NAMES_RUN_LOGS_ONLY = ("tools/test_daily_tests.py", "tools/test_local_game_data.py", "tools/test_release_run.py",
                       "tools/test_run_lock.py", "tools/test_run_tests.py")


def skip_messages(source):
    """The literal message of each skip call ("" when it has none to read)."""
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Call):
            name = getattr(node.func, "attr", getattr(node.func, "id", ""))
            if name in ("skip", "skipif", "skipIf", "skipUnless", "SkipTest"):
                values = [*node.args, *(k.value for k in node.keywords)]
                yield " ".join(v.value for v in values
                               if isinstance(v, ast.Constant) and isinstance(v.value, str))


class RunLogSkips(unittest.TestCase):
    def test_every_test_reading_the_run_logs_skips_with_the_marker(self):
        """run_tests.py counts these skips by their message, so a reworded one would go unreported."""
        readers = []
        for pattern in run_tests.PATTERNS:
            for path in sorted(HERE.parent.glob(pattern)):
                rel = path.relative_to(HERE.parent).as_posix()
                source = path.read_text(encoding="utf-8")
                if rel in NAMES_RUN_LOGS_ONLY or not any(Path(d).name in source for d in local_data.RUN_LOG_DIRS):
                    continue
                readers.append(rel)
                messages = list(skip_messages(source))
                self.assertTrue(messages, f"{rel} reads the run logs and has no skip for their absence")
                for message in messages:
                    self.assertIn(run_tests.NO_LOGS_SKIP, message, rel)
        self.assertIn("infra/tests/test_measured.py", readers)
        self.assertIn("tools/power_curve/test_real_runs.py", readers)


@unittest.skipUnless(sys.platform == "win32", "needs mklink /J")
class LinkedDestination(unittest.TestCase):
    def test_a_link_is_refused_and_the_source_files_survive(self):
        first, second = local_data.RUN_LOG_DIRS
        for linked in (first, "tools/power_curve", f"{second}/1"):
            with self.subTest(linked), tempfile.TemporaryDirectory() as d:
                src, dst = Path(d) / "src", Path(d) / "dst"
                logs = [src / folder / "1" / "r.gz" for folder in (first, second)]
                for log in logs:
                    log.parent.mkdir(parents=True)
                    log.write_text("kept")
                (dst / linked).parent.mkdir(parents=True, exist_ok=True)
                made = subprocess.run(["cmd", "/c", "mklink", "/J", str(dst / linked), str(src / linked)],
                                      stdin=subprocess.DEVNULL, capture_output=True, text=True)
                self.assertEqual(made.returncode, 0, made.stderr)
                try:
                    with self.assertRaisesRegex(local_data.RunLogError, "is a link"):
                        local_data.copy_run_logs(src, dst)
                    self.assertEqual([log.read_text() for log in logs], ["kept", "kept"])
                finally:
                    (dst / linked).rmdir()   # the junction only, so the cleanup never goes through it

    def test_the_source_itself_is_refused(self):
        with tempfile.TemporaryDirectory() as d:
            with self.assertRaisesRegex(local_data.RunLogError, "onto itself"):
                local_data.copy_run_logs(d, d)


class Listing(unittest.TestCase):
    def test_every_listed_module_exists(self):
        for name in local_data.DATA_DEPENDENT:
            self.assertTrue((HERE.parent / name).is_file(), name)

    def test_a_module_not_listed_imports_without_local_data(self):
        """Collect the folder in a checkout with no data: anything that crashes at import and is not in
        DATA_DEPENDENT shows up as a collection error. Run it where the data is absent (a clean worktree)."""
        if local_data.status()[0] != "absent":
            self.skipTest("this checkout has local game data, so a crash at import cannot be simulated here")
        r = subprocess.run([sys.executable, "-m", "pytest", str(HERE / "power_curve"), "--collect-only", "-q",
                            "-p", "no:cacheprovider"],
                           capture_output=True, text=True, timeout=200)
        self.assertEqual(r.returncode, 0, "a power_curve test file needs local data but is not in "
                         "local_data.DATA_DEPENDENT:\n" + "\n".join(
                             ln for ln in r.stdout.splitlines() if "ERROR" in ln))


if __name__ == "__main__":
    unittest.main()
