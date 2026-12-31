r"""Tests for tools/rebuild_profiles.py's process pool: a pool run gives the files and the report a serial run does.

    infra\.venv\Scripts\python.exe -m unittest infra/tests/test_rebuild_pool.py

Pool processes are spawned, so mocks made here do not reach them: the profiles are real files in a
temp DirStore, and each run gets its own copy of the same tree.
"""
import contextlib
import io
import re
import shutil
import sys
import tempfile
import unittest
from concurrent.futures.process import BrokenProcessPool
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(REPO), str(REPO / "infra" / "lambda" / "ingest"), str(REPO / "tools"),
                str(REPO / "infra" / "tests")]

import handler  # noqa: E402
import rebuild_profiles  # noqa: E402
from test_ingest import NOW, Uploads, body_of, minimal_run  # noqa: E402

PLAYERS = {"76561198000000001": "Mr. Bean!", "76561198000000002": "Ann", "76561198000000003": "Cy",  # secrets-ok
           "76561198000000004": "Di"}  # secrets-ok


@unittest.skipUnless(handler.known_ids(), "needs card_data.json and relic_data.json (ignored; copy them from the repo folder): "
                     "pool processes read the game data themselves")
class PoolTests(Uploads, unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.src = self.tmp / "src"
        self.store = handler.DirStore(self.src)
        for n, (sid, name) in enumerate(PLAYERS.items()):
            for i in range(3):
                self.ingest(body_of(minimal_run(1700000000 + n * 1000 + i * 100)), now=NOW + n * 1000 + i * 100,
                            name=name, ip=f"203.0.113.{n + 1}", steam_id=sid)

    def run_main(self, workers, *flags, tree=None):
        """(exit code, printed text, the tree it ran on)."""
        tree = tree or self.tmp / f"run{workers}-{len(flags)}"
        if not tree.exists():
            shutil.copytree(self.src, tree)
        out = io.StringIO()
        code = None
        argv = ["rebuild_profiles.py", "--all", "--workers", str(workers), *flags]
        with mock.patch.object(sys, "argv", argv), \
                mock.patch.object(rebuild_profiles, "_DATA_DIR", tree), \
                contextlib.redirect_stdout(out):
            try:
                rebuild_profiles.main()
            except SystemExit as e:
                code = e.code
        return code, out.getvalue(), tree

    @staticmethod
    def files(tree):
        return {p.relative_to(tree).as_posix(): p.read_bytes() for p in sorted(tree.rglob("*"))
                if p.is_file() and not p.name.endswith(".meta.json")}

    def test_pool_gives_the_serial_files_and_report(self):
        c1, serial, t1 = self.run_main(1)
        c3, pooled, t3 = self.run_main(3)
        self.assertIsNone(c1)
        self.assertIsNone(c3)
        self.assertIn("4 profile(s) rebuilt", serial)
        strip = lambda text: [re.sub(r"[0-9]+[.][0-9]s", "Ns", line) for line in text.splitlines() if not line.endswith("at a time.")]  # noqa: E731
        self.assertEqual(strip(serial), strip(pooled))
        a, b = self.files(t1), self.files(t3)
        self.assertEqual(sorted(a), sorted(b))
        for key in a:
            self.assertEqual(a[key], b[key], key)

    def test_a_failing_profile_is_reported_the_others_complete(self):
        for tree_name in ("bad1", "bad3"):
            shutil.copytree(self.src, self.tmp / tree_name)
            # a month file that cannot be read: this profile's rebuild raises, the rest do not
            (self.tmp / tree_name / "users" / "ann" / "2023-11.json.gz").write_bytes(b"not gzip")
        for workers, tree_name in ((1, "bad1"), (3, "bad3")):
            code, text, _ = self.run_main(workers, "--strict", tree=self.tmp / tree_name)
            self.assertIsNotNone(code, workers)
            self.assertIn("profile(s) could not be rebuilt", str(code))
            self.assertNotIn("76561198", text)
            self.assertIn("Failed: ann", text)
            self.assertIn("3 profile(s) rebuilt", text)

    def test_broken_pool_is_a_loud_failure(self):
        class Dead:
            def __init__(self, *a, **kw):
                pass

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def map(self, fn, items):
                raise BrokenProcessPool("a worker died")

        with mock.patch.object(rebuild_profiles, "ProcessPoolExecutor", Dead):
            code, text, _ = self.run_main(3)
        self.assertIn("BrokenProcessPool", str(code))
        self.assertNotIn("rebuilt with parser", text)

    def test_default_workers(self):
        self.assertTrue(1 <= rebuild_profiles.DEFAULT_WORKERS <= 10)


if __name__ == "__main__":
    unittest.main()
