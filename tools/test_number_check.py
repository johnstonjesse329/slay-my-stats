"""tools/number_check.py: it judges a rebuilt copy, records the verdict, and never leaves a pass it did not earn."""
import argparse
import gzip
import io
import json
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

import number_check  # noqa: E402

INPUTS = {"parser_version": 2}


class FakeS3:
    KEYS = ("users/a.json.gz", "users/_uploads/x.json.gz", "raw/1/u.ndjson.gz", "mod/v1/pack.json.gz",
            "analytics/deploy/profile-rebuild.json")

    def __init__(self):
        self.buckets = set()

    def get_paginator(self, name):
        seen = self.buckets

        class Pages:
            def paginate(self, Bucket, Prefix):
                seen.add(Bucket)
                yield {"Contents": [{"Key": k, "ETag": "e", "Size": 1, "LastModified": datetime(2026, 1, 1)}
                                    for k in FakeS3.KEYS if k.startswith(Prefix)]}
        return Pages()

    def get_object(self, Bucket, Key):
        self.buckets.add(Bucket)
        if Key.startswith("users/_uploads/"):
            raise PermissionError("AccessDenied")
        return {"Body": io.BytesIO(b"x")}


class Download(unittest.TestCase):
    def test_receipts_are_left_alone_and_the_listing_is_written(self):
        with tempfile.TemporaryDirectory() as tmp:
            data = Path(tmp) / "data"
            number_check.download(data, Path(tmp), client=FakeS3(), cache_root=Path(tmp) / "cache")
            self.assertFalse((data / "users" / "_uploads").exists())
            self.assertTrue((data / "analytics" / "deploy" / "profile-rebuild.json").is_file())
            listing = json.loads((data / "listing.json").read_text(encoding="utf-8"))
            self.assertEqual([k for k in sorted(listing) if "_uploads" not in k],
                             ["mod/v1/pack.json.gz", "raw/1/u.ndjson.gz", "users/a.json.gz"])

    def test_an_upload_that_arrived_during_the_download_is_set_aside_until_a_rebuild(self):
        late = "raw/1/20990101T000000Z-u.ndjson.gz"

        class Late(FakeS3):
            KEYS = (*FakeS3.KEYS, late)

            def get_paginator(self, name):
                class Pages:
                    def paginate(self, Bucket, Prefix):
                        yield {"Contents": [{"Key": k, "ETag": "e", "Size": 1, "LastModified": datetime(2026, 1, 1)}
                                            for k in Late.KEYS if k.startswith(Prefix)]}
                return Pages()

            def get_object(self, Bucket, Key):
                return {"Body": io.BytesIO(gzip.compress(b'{"start_time": 7}') if Key == late else b"x")}

        with tempfile.TemporaryDirectory() as tmp:
            data = Path(tmp) / "data"
            number_check.download(data, Path(tmp), client=Late(), cache_root=Path(tmp) / "cache")
            self.assertEqual(json.loads((data / "aside.json").read_text(encoding="utf-8")), {late: [7]})
            self.assertFalse((data / late).exists())
            self.assertTrue((data / "late" / late).is_file())
            args = argparse.Namespace(workers=1, budget=1)
            now = {"stats_layout": [1]}
            with mock.patch.object(number_check, "marker_of", return_value=now):
                number_check.judge(data, args, Path(tmp), lambda cmd, cwd: 0, now)
                self.assertFalse((data / late).exists())
                number_check.judge(data, args, Path(tmp), lambda cmd, cwd: 0, {"stats_layout": [2]})
                self.assertTrue((data / late).is_file())


    def test_the_live_bucket_and_the_prod_cache_are_read_never_gammas(self):
        s3 = FakeS3()
        with tempfile.TemporaryDirectory() as tmp:
            number_check.download(Path(tmp) / "data", Path(tmp), client=s3, cache_root=Path(tmp) / "cache")
            self.assertEqual(s3.buckets, {"slay-my-stats-data"})
            self.assertEqual([p.name for p in (Path(tmp) / "cache").iterdir()], ["prod"])

    def test_the_rules_are_the_live_ones(self):
        rebuilt = number_check.steps(Path("d"), 1, 1, None, INPUTS)[-1]
        same = number_check.steps(Path("d"), 1, 1, INPUTS, INPUTS)[-1]
        self.assertIn("--live", rebuilt)
        self.assertIn("--live", same)
        self.assertIn("--rebuilt", rebuilt)
        self.assertNotIn("--rebuilt", same)


class NumberCheck(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / "repo"
        self.data = Path(tmp.name) / "copy"
        (self.data / "users").mkdir(parents=True)
        (self.data / "users" / "a").write_text("kept", encoding="utf-8")
        self.root.mkdir()
        self.git("init", "-q")
        (self.root / ".gitignore").write_text("local_data/\n", encoding="utf-8")
        self.commit("run.py", "v1")
        self.ran = []

    def git(self, *args):
        subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *args], cwd=self.root,
                       check=True, capture_output=True)

    def commit(self, name, text):
        (self.root / name).write_text(text, encoding="utf-8")
        self.git("add", "-A")
        self.git("commit", "-qm", name)

    def check(self, fail=""):
        def run(cmd, cwd):
            self.ran.append((Path(cmd[1]).name, cmd[2:]))
            return int(Path(cmd[1]).name == fail)
        return number_check.main(["--data", str(self.data)], root=self.root, run=run, inputs=lambda root: INPUTS)

    def test_the_passes_are_the_ones_a_deploy_would_run(self):
        now = {"parser_version": 2, "derivation": 5, "stats_layout": [1]}
        for previous, want in (
                (None, ["--all", "--measured", "stats"]),
                (now, []),
                ({**now, "derivation": 4}, ["--measured", "stats"]),
                ({**now, "stats_layout": [0]}, ["stats"]),
                ({**now, "parser_version": 1}, ["--scoped", "stats"]),
                ({**now, "parser_version": 1, "derivation": 4}, ["--scoped", "--measured", "stats"]),
                ({**now, "rolled_back": True}, ["--all", "stats"])):
            got = [s[1] if s[0] == "rebuild_profiles.py" else "stats"
                   for s in number_check.steps(self.data, 1, 1, previous, now)[:-1]]
            self.assertEqual(got, want, previous)

    def why(self, inputs=INPUTS):
        return number_check.refusal(self.root, "HEAD", inputs)

    def test_a_pass_is_recorded_after_the_rebuild_and_the_rules_on_a_copy(self):
        self.assertIn("no local number check", self.why())
        self.assertEqual(self.check(), 0)
        self.assertEqual(self.why(), "")
        self.assertEqual([name for name, _ in self.ran],
                         ["rebuild_profiles.py", "rebuild_stats.py", "release_data_check.py"])
        self.assertNotIn(str(self.data), json.dumps(self.ran))  # the original is never rebuilt
        self.assertEqual((self.data / "users" / "a").read_text(encoding="utf-8"), "kept")

    def test_a_failed_step_is_recorded_as_failed(self):
        for step in ("rebuild_profiles.py", "release_data_check.py"):
            self.assertEqual(self.check(fail=step), 1)
            self.assertIn(f"FAILED ({step} exit 1)", self.why())

    def test_a_check_that_could_not_judge_or_ran_out_of_time_is_not_a_failure(self):
        for rc in (2, 3):
            number_check.main(["--data", str(self.data)], root=self.root, inputs=lambda root: INPUTS,
                              run=lambda cmd, cwd: rc if Path(cmd[1]).name == "release_data_check.py" else 0)
            self.assertTrue(self.why().startswith(number_check.UNJUDGED), self.why())

    def test_changed_code_or_data_inputs_make_the_record_stale_and_docs_do_not(self):
        self.check()
        self.commit("notes.md", "words")
        self.assertEqual(self.why(), "")
        self.assertIn("stale", self.why({"parser_version": 3}))
        self.commit("run.py", "v2")
        self.assertIn("stale", self.why())

    def test_changed_ignored_game_data_makes_the_record_stale(self):
        (self.root / ".gitignore").write_text("local_data/\ncard_data.json\n", encoding="utf-8")
        self.git("commit", "-qam", "ignore")
        (self.root / "card_data.json").write_text("{}", encoding="utf-8")
        self.check()
        self.assertEqual(self.why(), "")
        (self.root / "card_data.json").write_text("[]", encoding="utf-8")
        self.assertIn("stale", self.why())

    def test_scratch_is_cleaned_after_a_crash_and_data_may_not_overlap_it(self):
        scratch = self.root / "local_data" / "number-check"

        def crash(cmd, cwd):
            raise KeyboardInterrupt
        with self.assertRaises(KeyboardInterrupt):
            number_check.main(["--data", str(self.data)], root=self.root, run=crash, inputs=lambda root: INPUTS)
        self.assertEqual(list(scratch.iterdir()), [])
        (scratch / "mine").mkdir()
        for given in (scratch / "mine", self.root):
            self.assertEqual(number_check.main(["--data", str(given)], root=self.root, run=crash,
                                               inputs=lambda root: INPUTS), 2)
        self.assertTrue((scratch / "mine").is_dir())

    def test_uncommitted_code_is_not_judged(self):
        (self.root / "run.py").write_text("edited", encoding="utf-8")
        self.assertEqual(self.check(), 2)
        self.assertEqual(self.ran, [])


if __name__ == "__main__":
    unittest.main()
