"""local_game_data.status() and the conftest that skips power curve tests needing ignored local game data."""
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import local_game_data as local_data  # noqa: E402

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
