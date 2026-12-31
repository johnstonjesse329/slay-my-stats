"""check_rating_cuts.py: a run that compared nothing is a failure, not a pass."""
import collections
import gzip
import json
import sys
import tempfile
import unittest
import unittest.mock
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import check_rating_cuts as check  # noqa: E402


class NothingCompared(unittest.TestCase):
    def test_no_eligible_run_fails(self):
        self.assertTrue(check.failed(collections.Counter()))
        self.assertTrue(check.failed(collections.Counter({"runs": 2, "Fur Coat runs": 2})))
        self.assertFalse(check.failed(collections.Counter({"runs": 2, "Fur Coat runs": 1})))
        self.assertTrue(check.failed(collections.Counter({"runs": 2, "DISAGREE page / run_db.py": 1})))

    def test_a_folder_with_no_run_files_exits_1(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "users").mkdir()
            with gzip.open(Path(tmp) / "users" / "_fight-demand.json.gz", "wt", encoding="utf-8") as f:
                json.dump({}, f)
            with unittest.mock.patch.object(sys, "argv", ["x", "--site", tmp]), \
                    unittest.mock.patch.object(check, "avoid_cpu0"):
                self.assertEqual(check.main(), 1)


if __name__ == "__main__":
    unittest.main()
