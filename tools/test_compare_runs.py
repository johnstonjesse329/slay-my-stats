"""tools/compare_runs.py on a tiny synthetic data store in a temp folder."""
import gzip
import hashlib
import io
import json
import sys
import tempfile
import unittest
from concurrent.futures.process import BrokenProcessPool
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

_ROOT = Path(__file__).resolve().parent.parent
for _folder in (_ROOT, _ROOT / "infra" / "lambda" / "ingest", _ROOT / "infra" / "tests", _ROOT / "tools"):
    sys.path.insert(0, str(_folder))

import compare_runs  # noqa: E402
import deploy  # noqa: E402
import handler  # noqa: E402
import test_ingest  # noqa: E402  (the module, so its tests are not collected twice)
import worktree_setup  # noqa: E402

STEAM_ID, NOW = test_ingest.STEAM_ID, test_ingest.NOW
START = 1_700_000_000


class CompareRuns(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.data = Path(folder.name) / "data"
        self.out = Path(folder.name) / "diff.json"
        # No known-ID table, so nothing is held whatever game data this checkout has.
        known = patch.object(handler, "_known", frozenset())
        known.start()
        self.addCleanup(known.stop)
        # A checkout with stand-ins for the game data, whatever this one has.
        self.root = Path(folder.name) / "checkout"
        self.inputs = [self.root / n for n in worktree_setup.REQUIRED]
        self.inputs += [self.root / d / "v1.json" for d in deploy.GAME_DATA_DIRS]
        for path in self.inputs:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("{}", encoding="utf-8")
        root = patch.object(compare_runs, "_ROOT", self.root)
        root.start()
        self.addCleanup(root.stop)
        store = handler.DirStore(self.data)
        with redirect_stdout(io.StringIO()):
            key = handler.authorize(STEAM_ID, "203.0.113.7", store, test_ingest.fake_presign, now=NOW)["fields"]["key"]
            store.put(key, test_ingest.body_of(test_ingest.minimal_run(START)), {}, None)
            handler.process_upload(key, store, now=NOW, lookup_name=test_ingest.named("Tester"))
            handler.rebuild_profile(store, STEAM_ID, now=NOW)  # stored is now exactly what a rebuild gives
        self.store = store
        self.slug = handler._read_profile(store, STEAM_ID)[0]

    def files(self):
        return {p.relative_to(self.data).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
                for p in self.data.rglob("*") if p.is_file()}

    def compare(self):
        before, out, err = self.files(), io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = compare_runs.main(["--data", str(self.data), "--out", str(self.out)])
        self.assertEqual(self.files(), before, "the copy was written to")
        self.assertNotIn(STEAM_ID, out.getvalue() + err.getvalue())
        return code, out.getvalue(), json.loads(self.out.read_text(encoding="utf-8"))["differences"]

    def test_an_unchanged_copy_lists_nothing(self):
        code, said, found = self.compare()
        self.assertEqual((code, found), (0, []))
        self.assertIn("runs 1, changed 0, missing 0, added 0", said)

    def test_an_edited_record_is_listed(self):
        month = self.data / handler.month_key(self.slug, handler.month_of(START))
        doc = json.loads(gzip.decompress(month.read_bytes()))
        doc["runs"][0]["planted"] = "edit"
        month.write_bytes(gzip.compress(json.dumps(doc).encode()))
        code, said, found = self.compare()
        self.assertEqual(code, 1)
        self.assertEqual(found, [{"slug": self.slug, "ts": START, "change": "changed", "fields": ["planted"],
                                  "old": {"planted": "edit"}, "new": {}}])
        self.assertIn("fields: planted 1", said)

    def month(self):
        path = self.data / handler.month_key(self.slug, handler.month_of(START))
        return path, json.loads(gzip.decompress(path.read_bytes()))

    def parser_raising(self, error):
        return patch.object(handler.run, "parse_run_data", side_effect=error)

    def test_a_guarded_run_is_not_compared_and_not_a_pass(self):
        with self.parser_raising(handler.run.RunRejected("planted")):
            code, said, found = self.compare()
        self.assertEqual((code, found), (1, []))
        self.assertIn("guarded 1, noRaw 0", said)

    def test_a_held_run_is_not_compared_and_not_a_pass(self):
        with patch.object(handler, "unknown_ids", return_value={"CARD.PLANTED"}):
            code, said, found = self.compare()
        self.assertEqual((code, found), (1, []))
        self.assertIn("held 1 (stored records kept 1)", said)

    def test_a_held_run_never_stored_is_not_a_difference(self):
        body = test_ingest.body_of(test_ingest.minimal_run(START + 100_000))
        with patch.object(handler, "unknown_ids", return_value={"CARD.PLANTED"}), redirect_stdout(io.StringIO()):
            upload = handler.authorize(STEAM_ID, "203.0.113.7", self.store, test_ingest.fake_presign,
                                       now=NOW + 120)["fields"]["key"]
            self.store.put(upload, body, {}, None)
            handler.process_upload(upload, self.store, now=NOW + 120, lookup_name=test_ingest.named("Tester"))
        real = handler.unknown_ids
        with patch.object(handler, "unknown_ids",
                          lambda record, *a, **k: {"CARD.PLANTED"} if record["start_time"] != START else real(record, *a, **k)):
            code, said, found = self.compare()
        self.assertEqual((code, found), (0, []))
        self.assertIn("held 1 (stored records kept 0)", said)

    def test_a_run_without_a_raw_upload_is_counted(self):
        for path in (self.data / "raw").rglob("*"):
            if path.is_file():
                path.unlink()
        path = self.data / handler.blob_key(self.slug)  # as for a run uploaded before raw uploads were kept
        doc = json.loads(gzip.decompress(path.read_bytes()))
        path.write_bytes(gzip.compress(json.dumps({**doc, "noRaw": [START]}).encode()))
        code, said, found = self.compare()
        self.assertEqual((code, found), (0, []))
        self.assertIn("noRaw 1", said)

    def test_a_run_that_crashes_the_parser_is_missing_not_a_failed_player(self):
        with self.parser_raising(KeyError("planted")):
            code, said, found = self.compare()
        self.assertEqual(code, 1)
        self.assertIn("failed 0, runs 1, changed 0, missing 1", said)
        self.assertEqual([(d["ts"], d["change"]) for d in found], [(START, "missing")])

    def test_a_dead_worker_exits_2(self):
        class Dead:
            def __init__(self, **kwargs):
                pass

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def map(self, *args):
                raise BrokenProcessPool("planted")

        out = io.StringIO()
        with patch.object(compare_runs, "ProcessPoolExecutor", Dead), redirect_stdout(out):
            code = compare_runs.main(["--data", str(self.data), "--workers", "2"])
        self.assertEqual(code, 2)

    def test_a_duplicate_start_time_is_a_difference(self):
        path, doc = self.month()
        doc["runs"].append(doc["runs"][0])
        path.write_bytes(gzip.compress(json.dumps(doc).encode()))
        code, said, found = self.compare()
        self.assertEqual(code, 1)
        self.assertIn("runs 2, changed 0, missing 1, added 0", said)

    def test_steam_ids_are_redacted_and_the_list_stays_json(self):
        path, doc = self.month()
        other = "76561198000000002"
        doc["runs"][0]["planted"] = {STEAM_ID: int(STEAM_ID), other: [f"by {other}", int(other)]}
        path.write_bytes(gzip.compress(json.dumps(doc).encode()))
        code, _, found = self.compare()  # reads the list back as JSON
        self.assertEqual(code, 1)
        self.assertEqual(found[0]["old"]["planted"], {"<id>": "<id>", "<id>#2": ["by <id>", "<id>"]})
        self.assertNotIn("7656119", self.out.read_text(encoding="utf-8"))

    def test_missing_game_data_exits_2_and_names_it(self):
        for path in self.inputs:
            path.unlink()
        out = io.StringIO()
        with redirect_stdout(out):
            code = compare_runs.main(["--data", str(self.data), "--out", str(self.out)])
        self.assertEqual(code, 2)
        for name in (*worktree_setup.REQUIRED, *(f"{d}/*.json" for d in deploy.GAME_DATA_DIRS)):
            self.assertIn(name, out.getvalue())
        self.assertFalse(self.out.exists())

    def test_a_player_who_fails_to_rebuild_exits_2(self):
        other = "76561198000000002"  # an id record with no profile and no uploads
        self.store.put(handler.id_key(other), gzip.compress(json.dumps({"slug": "ghost"}).encode()), {}, None)
        code, said, _ = self.compare()
        self.assertEqual(code, 2)
        self.assertIn("players 2, failed 1", said)


if __name__ == "__main__":
    unittest.main()
