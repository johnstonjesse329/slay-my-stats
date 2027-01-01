"""tools/patch_runs.py on a tiny synthetic store: a "new parser" that adds one field to the planted runs."""
import copy
import gzip
import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

_ROOT = Path(__file__).resolve().parent.parent
for _folder in (_ROOT, _ROOT / "infra" / "lambda" / "ingest", _ROOT / "infra" / "tests", _ROOT / "tools"):
    sys.path.insert(0, str(_folder))

import handler  # noqa: E402
import patch_runs  # noqa: E402
import test_blob_cache  # noqa: E402  (the fake S3 client)
import test_ingest  # noqa: E402  (the module, so its tests are not collected twice)

STEAM_ID, NOW = test_ingest.STEAM_ID, test_ingest.NOW
A, B = 1_700_000_000, 1_710_000_000  # two months
OLD = 39


def parked(test):
    """A test of what version one refuses (removals, set/unset lists, log writes): the switch is on for it."""
    return patch.object(patch_runs, "FULL_VERSION", True)(test)


class PatchRuns(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)  # the cache's database stays open
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.journal = self.folder / "journal"
        self.start(patch.object(handler, "_known", frozenset()))
        self.store = handler.DirStore(self.folder / "data")
        with redirect_stdout(io.StringIO()):
            self.upload(A, B, at=NOW)
            handler.rebuild_profile(self.store, STEAM_ID, now=NOW)
            handler.recount_stats(self.store, workers=1)
        self.slug = handler._read_profile(self.store, STEAM_ID)[0]
        self.baseline_path = self.folder / "base.json"
        patch_runs.seed_baseline(self.store, [], OLD, self.baseline_path)
        self.baseline = json.loads(self.baseline_path.read_text())
        real = handler.run.parse_run_data

        def newer(*args, **kwargs):
            found = real(*args, **kwargs)
            if found and found["ts"] in (A, B):
                found["planted"] = 1
            return found

        self.start(patch.object(handler.run, "parse_run_data", newer))
        self.start(patch.object(patch_runs.compare_runs, "code_digest", return_value="code-1"))

    def again(self):
        """A fresh store, uploaded under the old parser."""
        patch.stopall()
        self.setUp()

    def start(self, patcher):
        patcher.start()
        self.addCleanup(patcher.stop)

    def upload(self, *starts, at):
        key = handler.authorize(STEAM_ID, "203.0.113.7", self.store, test_ingest.fake_presign, now=at)["fields"]["key"]
        self.store.put(key, test_ingest.body_of(*(test_ingest.minimal_run(s) for s in starts)), {}, None)
        handler.process_upload(key, self.store, now=at, lookup_name=test_ingest.named("Tester"))

    def state(self, store=None):
        """Every derived and month object's content."""
        store = store or self.store
        return {k: handler._unpack(store.get(k)[0]) for k in store.list("users/")}

    def items(self, *starts):
        """As tools/compare_runs.py --out lists them."""
        return [{"slug": self.slug, "ts": ts, "change": "changed", "fields": ["planted"], "old": {},
                 "new": {"planted": 1}} for ts in starts or (A, B)]

    def set_items(self, *starts):
        return [{"slug": self.slug, "ts": ts, "set": {"planted": 1}} for ts in starts or (A, B)]

    def compare(self):
        """What tools/compare_runs.py --out holds for this store under the current code."""
        _, _, found, failed, _, covered = patch_runs.compare_runs.compare_player(
            str(self.folder / "data"), (STEAM_ID, self.slug))
        self.assertIsNone(failed)
        return json.loads(json.dumps({"code": patch_runs.compare_runs.code_digest(), "failed": [],
                                      "covered": {self.slug: covered}, "differences": found}))

    def manifest(self, items=None, compare=None, baseline=None, **kwargs):
        return patch_runs.plan(self.store, items or self.items(), "test", OLD, baseline or self.baseline,
                               compare or self.compare(), **kwargs)

    def record(self, ts=A):
        return patch_runs._month_runs(self.store, self.slug, handler.month_of(ts))[0]

    def edit(self, ts, **fields):
        key = handler.month_key(self.slug, handler.month_of(ts))
        got = self.store.get(key)
        doc = handler._unpack(got[0])
        doc["runs"][0].update(fields)
        self.store.put(key, handler._pack(doc), {}, got[2])

    def test_plan_writes_nothing_and_apply_verifies(self):
        before = self.state()
        manifest = self.manifest()
        lines = patch_runs.summary_lines(self.store, manifest)
        self.assertEqual(self.state(), before)
        self.assertIn("runs 2, players 1, month files 2", lines[0])
        self.assertTrue(patch_runs.verify(self.store, manifest))
        patch_runs.apply(self.store, manifest, self.journal)
        self.assertEqual([self.record(A)["planted"], self.record(B)["planted"]], [1, 1])
        self.assertEqual(patch_runs.verify(self.store, manifest), [])
        self.assertTrue((self.journal / handler.month_key(self.slug, handler.month_of(A))).exists())

    def test_a_compare_list_is_accepted_and_a_changed_record_is_not(self):
        items = [{"slug": self.slug, "ts": ts, "change": "changed", "fields": ["planted"],
                  "old": {}, "new": {"planted": 1}} for ts in (A, B)]
        self.assertEqual(len(self.manifest(items)["ops"]), 2)
        compared = self.compare()
        self.edit(A, planted=7)
        with self.assertRaisesRegex(patch_runs.Stop, "changed since the comparison"):
            self.manifest(items, compare=compared)
        with self.assertRaisesRegex(patch_runs.Stop, "not the one that was compared"):
            self.manifest(items)

    @parked
    def test_plan_refuses_what_the_code_does_not_rebuild_or_the_list_leaves_out(self):
        with self.assertRaisesRegex(patch_runs.Stop, "differs but is not listed"):
            self.manifest(self.items(A))
        wrong = self.set_items()
        wrong[0]["set"] = {"planted": 2}
        with self.assertRaisesRegex(patch_runs.Stop, "not what this code rebuilds"):
            self.manifest(wrong)
        wrong[0] = {"slug": self.slug, "ts": A, "remove": True}
        with self.assertRaisesRegex(patch_runs.Stop, "would not hold"):
            self.manifest(wrong)

    def test_an_upload_outside_the_baseline_is_never_assumed_clean(self):
        compared = self.compare()
        with redirect_stdout(io.StringIO()):
            self.upload(A + 50, at=NOW + 120)
        with self.assertRaisesRegex(patch_runs.Stop, "1 upload.s. not in the baseline"):
            self.manifest(compare=compared)
        seen = []
        self.manifest(compare=compared, old_check=lambda store, sid, slug: seen.append(slug) or [])
        self.assertEqual(seen, [self.slug])
        with self.assertRaisesRegex(patch_runs.Stop, "old code does not give"):
            self.manifest(compare=compared, old_check=lambda *a: ["drift"])
        with self.assertRaisesRegex(patch_runs.Stop, "not in the baseline"):
            patch_runs.plan(self.store, self.items(), "test", OLD + 1, self.baseline, self.compare())

    def test_a_new_upload_is_replayed_after_the_comparison(self):
        compared = self.compare()
        with redirect_stdout(io.StringIO()):
            self.upload(A + 50, at=NOW + 120)
        real = handler.run.parse_run_data

        def drifts(*args, **kwargs):
            found = real(*args, **kwargs)
            if found and found["ts"] == A + 50:
                found["drift"] = 1
            return found

        with patch.object(handler.run, "parse_run_data", drifts), \
                self.assertRaisesRegex(patch_runs.Stop, f"{A + 50}: differs but is not listed"):
            self.manifest(compare=compared, old_check=lambda *a: [])

    def test_code_or_uploads_that_do_not_match_the_comparison_are_refused(self):
        compared = self.compare()
        with patch.object(patch_runs.compare_runs, "code_digest", return_value="code-2"), \
                self.assertRaisesRegex(patch_runs.Stop, "differs from what was compared"):
            self.manifest(compare=compared)
        compared["covered"][self.slug]["uploads"]["0" * 64] = [A]
        with self.assertRaisesRegex(patch_runs.Stop, "compared upload is gone"):
            self.manifest(compare=compared)

    def test_the_code_digest_changes_with_the_code_and_the_data(self):
        patch.stopall()
        root = self.folder / "checkout"
        (root / "infra" / "lambda" / "ingest").mkdir(parents=True)
        seen = []
        for name, text in (("run.py", "a"), ("run.py", "b"), ("card_data.json", "{}")):
            (root / name).write_text(text)
            seen.append(patch_runs.compare_runs.code_digest(root))
        self.assertEqual(len(set(seen)), 3)

    def test_only_the_uploads_naming_the_listed_runs_are_replayed(self):
        with redirect_stdout(io.StringIO()):
            self.upload(A + 50, at=NOW + 120)
        compared = self.compare()
        patch_runs.seed_baseline(self.store, {"differences": [], "failed": [], "covered": compared["covered"]},
                                 OLD, self.baseline_path)
        baseline = json.loads(self.baseline_path.read_text())
        manifest = self.manifest(compare=compared, baseline=baseline)
        self.assertEqual(len(manifest["replay"][self.slug]), 1)
        _, narrow, _ = patch_runs.recompute(
            self.store, STEAM_ID, self.slug,
            [patch_runs.uploads(self.store, STEAM_ID)[h] for h in manifest["replay"][self.slug]])
        _, full, _ = patch_runs.recompute(self.store, STEAM_ID, self.slug)
        self.assertEqual([narrow[A], narrow[B]], [full[A], full[B]])
        missed = {**baseline, "index": {h: [A + 50] for h in baseline["index"]}}  # planted: a wrong index
        with self.assertRaisesRegex(patch_runs.Stop, "not what this code rebuilds"):
            self.manifest(compare=compared, baseline=missed)

    def test_an_object_changed_elsewhere_fails_verify(self):
        self.store.put("users/_other.json.gz", handler._pack({"x": 1}), {}, None)
        manifest = self.manifest()
        patch_runs.apply(self.store, manifest, self.journal)
        self.assertEqual(patch_runs.verify(self.store, manifest), [])
        got = self.store.get("users/_other.json.gz")
        self.store.put("users/_other.json.gz", handler._pack({"x": 2}), {}, got[2])
        self.assertEqual(patch_runs.verify(self.store, manifest), ["not as planned: users/_other.json.gz"])

    def test_stamp_moves_the_stamps_only_after_verify_and_undo_takes_them_back(self):
        newer = handler.run.PARSER_VERSION + 1
        self.start(patch.object(handler.run, "PARSER_VERSION", newer))
        self.start(patch.object(handler, "known_ids_digest", return_value="table-2"))
        key = handler.blob_key(self.slug)
        got = self.store.get(key)
        doc = {**handler._unpack(got[0]), "parser": OLD, "built": {"known": "table-1", "held": [], "capped": False}}
        self.store.put(key, handler._pack(doc), {}, got[2])
        manifest = self.manifest()
        with self.assertRaisesRegex(patch_runs.Stop, "verify fails"):
            patch_runs.stamp(self.store, manifest, self.journal)
        self.assertEqual(handler._unpack(self.store.get(key)[0])["parser"], OLD)
        patch_runs.apply(self.store, manifest, self.journal)
        self.assertEqual(patch_runs.stamp(self.store, manifest, self.journal), (1, 0, False))
        self.assertEqual(patch_runs.rebuild_scope.read_sidecar(self.store)[0], "table-2")
        self.assertEqual(handler._unpack(self.store.get(key)[0])["parser"], newer)
        self.assertEqual(patch_runs.stamp(self.store, manifest, self.journal), (0, 0, False))
        patch_runs.undo(self.store, manifest, self.journal)
        self.assertEqual(handler._unpack(self.store.get(key)[0])["parser"], OLD)

    def test_undo_takes_back_every_stamp_and_keeps_a_later_upload(self):
        pal = test_ingest.PAL_ID

        def pal_upload(start, wait):
            key = handler.authorize(pal, "203.0.113.8", self.store, test_ingest.fake_presign,
                                    now=NOW + wait)["fields"]["key"]
            self.store.put(key, test_ingest.body_of(test_ingest.minimal_run(start)), {}, None)
            with redirect_stdout(io.StringIO()):
                handler.process_upload(key, self.store, now=NOW + wait, lookup_name=test_ingest.named("Pal"))

        pal_upload(A + 900, 120)  # a profile the patch does not list
        slug = handler._read_profile(self.store, pal)[0]
        key = handler.blob_key(slug)
        summary = lambda: handler._unpack(self.store.get(key)[0])
        newer = self.stamped_setup()
        got = self.store.get(key)
        self.store.put(key, handler._pack({**summary(), "parser": OLD,
                                           "built": {"known": "table-1", "held": [], "capped": False}}), {}, got[2])
        with redirect_stdout(io.StringIO()):
            handler.recount_stats(self.store, workers=1)
        before = self.state()
        manifest = self.manifest()
        patch_runs.apply(self.store, manifest, self.journal)
        self.assertEqual(patch_runs.stamp(self.store, manifest, self.journal), (2, 0, False))
        self.assertEqual(patch_runs.stamp(self.store, manifest, self.journal), (0, 0, False))
        self.assertEqual(patch_runs.undo(self.store, manifest, self.journal), [])
        self.assertEqual(self.state(), before)
        self.assertIsNone(self.store.get(patch_runs.rebuild_scope.SIDECAR_KEY))
        patch_runs.apply(self.store, manifest, self.journal)
        patch_runs.stamp(self.store, manifest, self.journal)
        self.assertEqual(summary()["parser"], newer)
        pal_upload(A + 950, 400)
        uploaded = summary()
        patch_runs.undo(self.store, manifest, self.journal)
        self.assertEqual(summary()["months"], uploaded["months"])
        self.assertIn(A + 950, summary()["months"][handler.month_of(A)])
        self.assertEqual((summary()["parser"], summary()["built"]["known"]), (OLD, "table-1"))

    def test_a_bucket_is_patched_through_s3store_and_only_with_confirm(self):
        s3 = test_blob_cache.FakeS3()
        for key in [*self.store.list("users/"), *self.store.list("ids/"), *self.store.list("raw/"),
                    *self.store.list("coop/"), *self.store.list("telemetry/")]:
            s3.set(key, self.store.get(key)[0])
        live = handler.S3Store.__new__(handler.S3Store)
        live._s3, live._bucket = s3, "bucket"
        cache = patch_runs.blob_cache.BlobCache(self.folder / "cache")
        store = patch_runs.blob_cache.attach(live, cache, revalidate=True)
        compared = self.compare()
        manifest = patch_runs.plan(store, self.items(), "test", OLD, self.baseline, compared)
        patch_runs.apply(store, manifest, self.journal)
        self.assertEqual(patch_runs.verify(store, manifest), [])
        # the fake's errors stand in for botocore's, which the undo's rebuild-marker read catches
        with patch("botocore.exceptions.ClientError", test_blob_cache._ClientError):
            self.assertEqual(patch_runs.undo(store, manifest, self.journal), [])
        said = io.StringIO()
        with patch.object(patch_runs.handler, "S3Store", side_effect=AssertionError("opened")), \
                redirect_stderr(said), self.assertRaises(SystemExit):
            patch_runs.main(["apply", "--bucket", "bucket", "--stage", "test", "--manifest", "m.json",
                             "--journal", "j"])
        self.assertIn("--confirm-write", said.getvalue())

    def test_a_dirty_comparison_cannot_seed_the_baseline(self):
        with self.assertRaises(patch_runs.Stop):
            patch_runs.seed_baseline(self.store, [{"ts": A}], OLD, self.folder / "other.json")
        with self.assertRaises(patch_runs.Stop):
            patch_runs.seed_baseline(self.store, {"differences": [{"ts": A}], "failed": [], "covered": {}},
                                     OLD, self.folder / "other.json")
        self.assertFalse((self.folder / "other.json").exists())

    def test_a_second_apply_writes_nothing(self):
        manifest = self.manifest()
        patch_runs.apply(self.store, manifest, self.journal)
        with patch.object(self.store, "put", side_effect=AssertionError("wrote")), \
                patch.object(self.store, "delete", side_effect=AssertionError("deleted")):
            patch_runs.apply(self.store, manifest, self.journal)

    def test_an_unexpected_live_record_stops_before_any_write(self):
        manifest = self.manifest()
        self.edit(B, planted=9)
        before = self.state()
        with self.assertRaisesRegex(patch_runs.Stop, "neither old nor new"):
            patch_runs.apply(self.store, manifest, self.journal)
        self.assertEqual(self.state(), before)

    def test_an_interrupted_apply_resumes(self):
        manifest = self.manifest()
        real, month = self.store.put, handler.month_key(self.slug, handler.month_of(B))

        def dies(key, *args):
            if key == month:
                raise KeyboardInterrupt
            real(key, *args)

        with patch.object(self.store, "put", dies), self.assertRaises(KeyboardInterrupt):
            patch_runs.apply(self.store, manifest, self.journal)
        self.assertEqual((self.record(A).get("planted"), self.record(B).get("planted")), (1, None))
        patch_runs.apply(self.store, manifest, self.journal)
        self.assertEqual(patch_runs.verify(self.store, manifest), [])

    def test_a_concurrent_upload_is_kept(self):
        manifest = self.manifest()
        real, month = self.store.put, handler.month_key(self.slug, handler.month_of(A))
        landed = []

        def races(key, *args):
            if key == month and not landed:
                landed.append(1)
                with redirect_stdout(io.StringIO()):
                    self.upload(A + 50, at=NOW + 120)  # moves the month under the patch's write
            real(key, *args)

        with patch.object(self.store, "put", races):
            patch_runs.apply(self.store, manifest, self.journal)
        runs = patch_runs._month_runs(self.store, self.slug, handler.month_of(A))
        self.assertEqual([(r["ts"], r.get("planted")) for r in runs], [(A, 1), (A + 50, None)])
        self.assertEqual(handler._unpack(self.store.get(handler.STATS_KEY)[0])["allRuns"], 3)
        self.assertEqual(patch_runs.verify(self.store, manifest), [])

    def later(self, *starts, wait=120):
        with redirect_stdout(io.StringIO()):
            self.upload(*starts, at=NOW + wait)

    def test_an_upload_between_plan_and_apply_or_after_apply_still_verifies_and_stamps(self):
        for name, before_apply in (("plan-apply", True), ("apply-verify", False)):
            with self.subTest(name):
                self.again()
                newer = handler.run.PARSER_VERSION + 1
                self.start(patch.object(handler.run, "PARSER_VERSION", newer))
                self.start(patch.object(handler, "known_ids_digest", return_value="table-2"))
                manifest = self.manifest()
                if before_apply:
                    self.later(A + 50)
                patch_runs.apply(self.store, manifest, self.journal)
                if not before_apply:
                    self.later(A + 50, A)
                self.assertEqual(patch_runs.verify(self.store, manifest), [])
                patch_runs.stamp(self.store, manifest, self.journal)
                self.assertEqual(patch_runs.verify(self.store, manifest, stamped=True), [])

    def test_an_unexplained_edit_beside_an_upload_fails_verify(self):
        manifest = self.manifest()
        patch_runs.apply(self.store, manifest, self.journal)
        self.later(A + 50)
        month = handler.month_key(self.slug, handler.month_of(A))
        got = self.store.get(month)
        doc = handler._unpack(got[0])
        doc["runs"][1]["floor"] = 99  # the newly uploaded run, edited by hand
        self.store.put(month, handler._pack(doc), {}, got[2])
        self.assertIn(f"{self.slug} {A + 50}: changed and not what their uploads give",
                      patch_runs.verify(self.store, manifest))
        self.again()
        manifest = self.manifest()
        patch_runs.apply(self.store, manifest, self.journal)
        self.later(A + 50)
        self.edit(B, planted=3)  # a listed run
        self.assertIn(f"{self.slug} {B}: not patched", patch_runs.verify(self.store, manifest))

    def test_a_new_coop_partner_after_apply_is_explained_and_an_edited_link_is_not(self):
        manifest = self.manifest()
        patch_runs.apply(self.store, manifest, self.journal)
        pal = test_ingest.PAL_ID
        for steam_id, start, wait in ((STEAM_ID, A + 500, 120), (pal, A + 501, 240)):
            key = handler.authorize(steam_id, "203.0.113.8", self.store, test_ingest.fake_presign,
                                    now=NOW + wait)["fields"]["key"]
            self.store.put(key, test_ingest.body_of(test_ingest.coop_copy(start)), {}, None)
            with redirect_stdout(io.StringIO()):
                handler.process_upload(key, self.store, now=NOW + wait, lookup_name=test_ingest.named("Pal"))
        coop = handler.coop_key("COOPSEED1")
        self.assertIsNotNone(self.store.get(coop))
        self.assertEqual(patch_runs.verify(self.store, manifest), [])
        for key, change in ((coop, lambda d: d["runs"][0].update(i=7)),
                            (handler.links_key(self.slug), lambda d: d["runs"].clear())):
            got = self.store.get(key)
            doc = handler._unpack(got[0])
            change(doc)
            self.store.put(key, handler._pack(doc), {}, got[2])
            self.assertIn(f"not as planned: {key}", patch_runs.verify(self.store, manifest))
            self.store.put(key, got[0], {}, self.store.etag(key))

    def test_a_log_uploaded_after_apply_is_explained_and_an_edited_one_is_not(self):
        manifest = self.manifest()
        patch_runs.apply(self.store, manifest, self.journal)
        log = {"v": 3, "log": [{"k": "fight0", "q": 0}]}
        key = handler.authorize(STEAM_ID, "203.0.113.8", self.store, test_ingest.fake_presign,
                                now=NOW + 120)["fields"]["key"]
        self.store.put(key, test_ingest.body_of(test_ingest.minimal_run(A + 50, telemetry=log)), {}, None)
        with redirect_stdout(io.StringIO()):
            handler.process_upload(key, self.store, now=NOW + 120, lookup_name=test_ingest.named("Tester"))
        stored = handler.telemetry_key(STEAM_ID, A + 50)
        self.assertIsNotNone(self.store.get(stored))
        self.assertEqual(patch_runs.verify(self.store, manifest), [])
        self.store.put(stored, handler._pack({"v": 3, "log": []}), {}, self.store.etag(stored))
        self.assertEqual(patch_runs.verify(self.store, manifest), [f"not as planned: {stored}"])

    @parked
    def test_a_restore_the_stored_log_gives_is_accepted(self):
        key = handler.telemetry_key(STEAM_ID, A)
        self.store.put(key, handler._pack({"v": 3, "log": [{"k": "x"}]}), {}, None)
        cut = self.record(A)
        self.edit(A, logCut={"floor": 1, "reason": "planted"})
        figures = ([{"floor": 1}], {"most": 2}, {}, [])
        items = [{"slug": self.slug, "ts": A, "set": {"planted": 1, "measured": figures[0], "records": figures[1]},
                  "unset": ["logCut"]}, *self.set_items(B)]
        self.assertNotIn("logCut", cut)
        with patch.object(handler, "log_figures", return_value=figures), \
                patch.object(handler.measured, "measured", return_value=[]):
            compared = self.compare()
            compared["differences"] = [d for d in compared["differences"] if d["ts"] == B]
            # the raw copy carries no log, so only the replay that reads the stored one gives these figures
            manifest = self.manifest(items, compare=compared)
            self.assertEqual(manifest["stored_log"], {self.slug: [A]})
            patch_runs.apply(self.store, manifest, self.journal)
            self.assertEqual(patch_runs.verify(self.store, manifest), [])
        with self.assertRaisesRegex(patch_runs.Stop, "not what this code rebuilds"):
            self.manifest(items)

    def test_undo_restores_and_leaves_what_changed_since(self):
        before = self.state()
        manifest = self.manifest()
        patch_runs.apply(self.store, manifest, self.journal)
        self.assertNotEqual(self.state(), before)
        self.assertEqual(patch_runs.undo(self.store, manifest, self.journal), [])
        self.assertEqual(self.state(), before)
        patch_runs.apply(self.store, manifest, self.journal)
        self.edit(B, planted=5)
        self.assertEqual(patch_runs.undo(self.store, manifest, self.journal), [(self.slug, B)])
        self.assertEqual((self.record(A).get("planted"), self.record(B)["planted"]), (None, 5))

    @parked
    def test_a_removal_leaves_totals_equal_to_a_recount_and_undo_brings_it_back(self):
        before = self.state()
        real = handler.unknown_ids
        with patch.object(handler, "unknown_ids",
                          lambda record, *a, **k: {"CARD.PLANTED"} if record["start_time"] == B else real(record, *a, **k)):
            manifest = self.manifest([{"slug": self.slug, "ts": A, "set": {"planted": 1}},
                                      {"slug": self.slug, "ts": B, "remove": True}])
            patch_runs.apply(self.store, manifest, self.journal)
            self.assertEqual(patch_runs.verify(self.store, manifest), [])
            self.assertEqual(handler._unpack(self.store.get(handler.STATS_KEY)[0])["allRuns"], 1)
            self.assertNotIn(handler.month_of(B), handler._read_profile(self.store, STEAM_ID)[2]["months"])
            patch_runs.undo(self.store, manifest, self.journal)
        self.assertEqual(self.state(), before)

    @parked
    def test_a_player_listed_again_keeps_their_upload_time(self):
        def plan_dropping():  # the patch excludes both runs, so the player drops off the list
            real = handler.run.parse_run_data

            def assisted(*args, **kwargs):
                found = real(*args, **kwargs)
                return {**found, "assisted": True} if found and found["ts"] in (A, B) else found

            self.start(patch.object(handler.run, "parse_run_data", assisted))
            return self.manifest([{**i, "set": {"planted": 1, "assisted": True}} for i in self.set_items()])

        listed = lambda: [p["updated"] for p in handler._read_index(self.store)[0]]
        manifest = plan_dropping()
        patch_runs.apply(self.store, manifest, self.journal)
        self.assertEqual(listed(), [])
        self.assertEqual(patch_runs.verify(self.store, manifest), [])
        patch_runs.undo(self.store, manifest, self.journal)
        self.assertEqual(listed(), [int(NOW)])
        for before_apply in (True, False):  # a newer upload's time is kept
            self.again()
            manifest = plan_dropping()
            if before_apply:
                self.later(A + 50)
            patch_runs.apply(self.store, manifest, self.journal)
            if not before_apply:
                self.later(A + 50)
            patch_runs.undo(self.store, manifest, self.journal)
            self.assertEqual(listed(), [int(NOW) + 120])

    def test_totals_count_only_listed_players_and_listed_months(self):
        """A local copy can keep the folder of a removed profile, and month files no summary names."""
        runs = copy.deepcopy(patch_runs._month_runs(self.store, self.slug, handler.month_of(A)))
        month = handler.month_of(A)
        self.store.put(handler.month_key("removed", month), handler._pack({"v": 2, "runs": runs}), {}, None)
        self.store.put(handler.blob_key("removed"),
                       handler._pack(handler._summary("Gone", {month: [A]}, [], OLD)), {}, None)
        self.store.put(handler.month_key(self.slug, "2001-01"), handler._pack({"v": 2, "runs": runs}), {}, None)
        manifest = self.manifest()
        patch_runs.apply(self.store, manifest, self.journal)
        self.assertEqual(handler._unpack(self.store.get(handler.STATS_KEY)[0])["allRuns"], 2)
        self.assertEqual(patch_runs.verify(self.store, manifest), [])

    def test_wrong_totals_are_found(self):
        manifest = self.manifest()
        patch_runs.apply(self.store, manifest, self.journal)
        got = self.store.get(handler.STATS_KEY)
        total = handler._unpack(got[0])
        total["allRuns"] += 1
        self.store.put(handler.STATS_KEY, gzip.compress(json.dumps(total).encode()), {}, got[2])
        self.assertEqual(patch_runs.verify(self.store, manifest),
                         [f"not as planned: {handler.STATS_KEY}", f"stale: {handler.STATS_KEY}"])

    @parked
    def test_the_nightly_files_are_reported_until_rebuilt(self):
        real = handler.unknown_ids  # the filter holds B, so a removal is what the code rebuilds
        self.start(patch.object(handler, "unknown_ids", lambda record, *a, **k:
                                {"CARD.PLANTED"} if record["start_time"] == B else real(record, *a, **k)))
        self.start(patch.object(patch_runs.compare_runs, "missing_inputs", return_value=[]))
        manifest = self.manifest([{"slug": self.slug, "ts": A, "set": {"planted": 1}},
                                  {"slug": self.slug, "ts": B, "remove": True}])
        path = self.folder / "m.json"
        path.write_text(json.dumps(manifest), encoding="utf-8")

        def put(key, doc):
            got = self.store.get(key)
            self.store.put(key, handler._pack(doc), {}, got[2] if got else None)

        def run(command, *extra):
            out = io.StringIO()
            with redirect_stdout(out), redirect_stderr(io.StringIO()):
                code = patch_runs.main([command, "--data", str(self.folder / "data"), "--manifest", str(path), *extra])
            return code, out.getvalue()

        for key in patch_runs.NIGHTLY:
            put(key, {"built": 1})
        code, out = run("apply", "--stage", "test", "--journal", str(self.journal))
        self.assertEqual(code, 0)
        for key in patch_runs.NIGHTLY:
            self.assertIn(f"stale until the nightly job runs: {key}", out)
        code, out = run("verify")
        self.assertEqual(code, 0)
        for key in patch_runs.NIGHTLY:
            self.assertIn(f"stale until the nightly job runs: {key}", out)
        for key in patch_runs.NIGHTLY:  # rebuilt after the apply
            put(key, {"built": 4_000_000_000})
        self.assertEqual(run("verify"), (0, "verified\n"))
        hall = "users/_hall.json.gz"  # a removed run still listed fails, however new the file is
        put(hall, {"built": 4_000_000_000, "feats": {"x": [{"slug": self.slug, "ts": B}]}})
        code, out = run("verify")
        self.assertEqual(code, 1)
        self.assertIn(f"stale: {hall} still lists a removed run", out)
        code, out = run("apply", "--stage", "test", "--journal", str(self.journal))  # apply fails on it too
        self.assertEqual(code, 1)
        self.assertIn(f"stale: {hall} still lists a removed run", out)

    def test_the_command_line_plans_applies_and_verifies(self):
        data, ops, manifest = str(self.folder / "data"), self.folder / "ops.json", str(self.folder / "m.json")
        ops.write_text(json.dumps(self.items()))
        compared = self.folder / "compare.json"
        compared.write_text(json.dumps(self.compare()))
        said = io.StringIO()
        with patch.object(patch_runs.compare_runs, "missing_inputs", return_value=[]), \
                patch.object(patch_runs.cpu_affinity, "avoid_cpu0"), redirect_stdout(said):
            run = lambda *a: patch_runs.main([a[0], "--data", data, "--manifest", manifest, *a[1:]])
            codes = [run("plan", "--from", str(ops), "--stage", "test", "--old-parser", str(OLD),
                         "--baseline", str(self.baseline_path), "--compare", str(compared)),
                     run("verify"),
                     run("apply", "--stage", "prod", "--journal", str(self.journal)),
                     run("apply", "--stage", "test", "--journal", str(self.journal)),
                     run("verify")]
        self.assertEqual(codes, [0, 1, 1, 0, 0], said.getvalue())
        self.assertNotIn(STEAM_ID, said.getvalue())

    def rebaseline(self):
        """The uploads made in this test are clean too."""
        patch_runs.seed_baseline(self.store, [], OLD, self.baseline_path)
        self.baseline = json.loads(self.baseline_path.read_text())

    def during_recount(self, do):
        """Run `do` once while the next recount is reading players."""
        real, done = handler.player_stats, []

        def racing(store, slug):
            if not done:
                done.append(1)
                do()
            return real(store, slug)

        return patch.object(handler, "player_stats", racing)

    def stamped_setup(self, parser=OLD):
        newer = handler.run.PARSER_VERSION + 1
        self.start(patch.object(handler.run, "PARSER_VERSION", newer))
        self.start(patch.object(handler, "known_ids_digest", return_value="table-2"))
        self.built({"known": "table-1", "held": [], "capped": False}, parser)
        return newer

    def built(self, built, parser=OLD):
        key = handler.blob_key(self.slug)
        got = self.store.get(key)
        self.store.put(key, handler._pack({**handler._unpack(got[0]), "parser": parser, "built": built}), {}, got[2])

    def summary(self, store=None):
        return handler._unpack((store or self.store).get(handler.blob_key(self.slug))[0])

    def test_an_upload_during_the_recount_is_retried_and_undo_still_restamps(self):
        newer = self.stamped_setup()
        manifest = self.manifest()
        with self.during_recount(lambda: self.later(A + 50)):
            patch_runs.apply(self.store, manifest, self.journal)
        self.assertEqual(handler._unpack(self.store.get(handler.STATS_KEY)[0])["allRuns"], 3)
        patch_runs.stamp(self.store, manifest, self.journal)
        self.assertEqual(self.summary()["parser"], newer)
        with self.during_recount(lambda: self.later(A + 60, wait=400)):
            patch_runs.undo(self.store, manifest, self.journal)
        self.assertEqual(self.summary()["parser"], OLD)

    def test_other_code_or_another_destination_is_refused(self):
        manifest = self.manifest()
        patch_runs.apply(self.store, manifest, self.journal)
        calls = (lambda m: patch_runs.apply(self.store, m, self.journal), lambda m: patch_runs.verify(self.store, m),
                 lambda m: patch_runs.stamp(self.store, m, self.journal))
        with patch.object(patch_runs.compare_runs, "code_digest", return_value="code-2"):
            for call in calls:
                with self.assertRaisesRegex(patch_runs.Stop, "differs from what was planned"):
                    call(manifest)
        other = {k: v for k, v in manifest.items() if k != "id"} | {"destination": "other"}
        other["id"] = patch_runs._manifest_digest(other)
        for call in (*calls, lambda m: patch_runs.undo(self.store, m, self.journal)):
            with self.assertRaisesRegex(patch_runs.Stop, "another destination"):
                call(other)

    def test_a_bucket_of_another_stage_is_refused(self):
        for command in ("plan", "apply", "undo", "stamp"):
            said = io.StringIO()
            with patch.object(patch_runs.handler, "S3Store", side_effect=AssertionError("opened")), \
                    redirect_stderr(said), self.assertRaises(SystemExit):
                patch_runs.main([command, "--bucket", "slay-my-stats-data", "--stage", "gamma", "--confirm-write",
                                 "--manifest", "m", "--journal", "j", "--from", "f", "--old-parser", "1",
                                 "--baseline", "b"])
            self.assertIn("not the data bucket", said.getvalue())

    @parked
    def test_a_removal_keeps_the_held_ids_a_rebuild_would(self):
        self.built({"known": "table-1", "held": ["CARD.OTHER"], "capped": False})
        before = self.state()
        real = handler.unknown_ids
        with patch.object(handler, "known_ids_digest", return_value="table-1"), patch.object(
                handler, "unknown_ids", lambda record, *a, **k:
                {"CARD.PLANTED"} if record["start_time"] == B else real(record, *a, **k)):
            manifest = self.manifest([{"slug": self.slug, "ts": A, "set": {"planted": 1}},
                                      {"slug": self.slug, "ts": B, "remove": True}])
            patch_runs.apply(self.store, manifest, self.journal)
            self.assertEqual(self.summary()["built"]["held"], ["CARD.OTHER", "CARD.PLANTED"])
            self.assertEqual(patch_runs.verify(self.store, manifest), [])
            self.built({"known": "table-1", "held": ["CARD.OTHER"], "capped": False}, self.summary()["parser"])
            self.assertIn(f"stale: {handler.blob_key(self.slug)}", patch_runs.verify(self.store, manifest))
            patch_runs.apply(self.store, manifest, self.journal)
            patch_runs.undo(self.store, manifest, self.journal)
        self.assertEqual(self.state(), before)

    def test_undo_leaves_a_record_an_upload_made_before_apply(self):
        manifest = self.manifest()
        self.edit(B, planted=1)  # as a re-upload would leave it
        patch_runs.apply(self.store, manifest, self.journal)
        self.assertEqual(patch_runs.undo(self.store, manifest, self.journal), [(self.slug, B)])
        self.assertEqual((self.record(A).get("planted"), self.record(B)["planted"]), (None, 1))

    def coop_game(self):
        """A multiplayer game of the player and a partner, and the patch that leaves the player's copy out."""
        for steam_id, start, wait in ((STEAM_ID, A + 500, 120), (test_ingest.PAL_ID, A + 501, 240)):
            key = handler.authorize(steam_id, "203.0.113.8", self.store, test_ingest.fake_presign,
                                    now=NOW + wait)["fields"]["key"]
            self.store.put(key, test_ingest.body_of(test_ingest.coop_copy(start)), {}, None)
            with redirect_stdout(io.StringIO()):
                handler.process_upload(key, self.store, now=NOW + wait, lookup_name=test_ingest.named("Pal"))
        self.rebaseline()
        return handler.coop_key("COOPSEED1"), handler.links_key(handler._read_profile(self.store, test_ingest.PAL_ID)[0])

    @parked
    def test_a_retry_after_a_partial_coop_update_refreshes_the_partner(self):
        coop, links = self.coop_game()
        real = handler.run.parse_run_data

        def assisted(*args, **kwargs):
            found = real(*args, **kwargs)
            return {**found, "assisted": True} if found and found["ts"] == A + 500 else found

        self.start(patch.object(handler.run, "parse_run_data", assisted))
        manifest = self.manifest([*self.set_items(), {"slug": self.slug, "ts": A + 500, "set": {"assisted": True}}])
        self.assertIn(self.slug, json.dumps(handler._unpack(self.store.get(links)[0])))
        put, lost = self.store.put, []

        def loses_once(key, *args):
            if key == links and not lost:
                lost.append(1)
                raise handler.StoreConflict()
            put(key, *args)

        with patch.object(self.store, "put", loses_once):
            patch_runs.apply(self.store, manifest, self.journal)
        self.assertEqual(lost, [1])
        self.assertNotIn(self.slug, json.dumps(handler._unpack(self.store.get(links)[0])))
        self.assertEqual(patch_runs.verify(self.store, manifest), [])

    def test_a_coop_file_lost_beside_an_unrelated_upload_fails_verify(self):
        coop, _ = self.coop_game()
        manifest = self.manifest()
        patch_runs.apply(self.store, manifest, self.journal)
        self.later(A + 50, wait=400)
        self.assertEqual(patch_runs.verify(self.store, manifest), [])
        got = self.store.get(coop)
        doc = handler._unpack(got[0])
        self.store.put(coop, handler._pack({**doc, "runs": doc["runs"][:1]}), {}, got[2])
        self.assertIn(f"not as planned: {coop}", patch_runs.verify(self.store, manifest))
        self.store.delete(coop)
        self.assertIn(f"not as planned: {coop}", patch_runs.verify(self.store, manifest))

    def test_stamp_refuses_a_summary_that_changed_after_verify(self):
        self.stamped_setup()
        manifest = self.manifest()
        patch_runs.apply(self.store, manifest, self.journal)
        real = patch_runs.verify

        def then_changes(*args, **kwargs):
            found = real(*args, **kwargs)
            self.built({"known": "table-1", "held": ["CARD.LATE"], "capped": False})
            return found

        with patch.object(patch_runs, "verify", then_changes), \
                self.assertRaisesRegex(patch_runs.Stop, "changed since it was verified"):
            patch_runs.stamp(self.store, manifest, self.journal)
        self.assertEqual(self.summary()["parser"], OLD)
        self.assertIsNone(self.store.get(patch_runs.rebuild_scope.SIDECAR_KEY))

    def bucket(self):
        class S3(test_blob_cache.FakeS3):
            def get_object(self, Bucket, Key, **kw):
                if Key.startswith("analytics/") and Key not in self.objects:
                    from botocore.exceptions import ClientError  # what deploy.py catches


                    class Missing(ClientError, self.exceptions.NoSuchKey):  # one of both, as boto3's is
                        pass

                    raise Missing({"Error": {"Code": "NoSuchKey"}}, "GetObject")
                return super().get_object(Bucket, Key, **kw)

            def put_object(self, Bucket, Key, Body, Metadata=None, **kw):
                return super().put_object(Bucket, Key, Body, Metadata, **kw)

        s3 = S3()
        for prefix in patch_runs.BUCKET_DATA:
            for key in self.store.list(prefix):
                s3.set(key, self.store.get(key)[0])
        live = handler.S3Store.__new__(handler.S3Store)
        live._s3, live._bucket = s3, "bucket"
        cache = patch_runs.blob_cache.BlobCache(self.folder / "cache")
        return s3, patch_runs.blob_cache.attach(live, cache, revalidate=True)

    def synced_bucket(self):
        """(fake S3, attach function) with a synced folder holding the bucket as it is now."""
        s3, _ = self.bucket()
        copy = self.folder / "synced"
        for key, (body, _, _) in s3.objects.items():
            (copy / key).parent.mkdir(parents=True, exist_ok=True)
            (copy / key).write_bytes(body)

        def attach():
            live = handler.S3Store.__new__(handler.S3Store)
            live._s3, live._bucket = s3, "bucket"
            cache = patch_runs.blob_cache.BlobCache(self.folder / "empty-cache")
            return patch_runs.blob_cache.attach(live, cache, revalidate=True, synced=copy)

        return s3, attach

    def test_an_unchanged_object_is_read_from_the_synced_copy_and_a_changed_one_is_fetched(self):
        s3, attach = self.synced_bucket()
        compared = self.compare()
        s3.gets, s3.fetched = 0, []
        manifest = patch_runs.plan(attach(), self.items(), "test", OLD, self.baseline, compared)
        self.assertEqual(s3.fetched, [])
        key = handler.blob_key(self.slug)
        s3.set(key, handler._pack({**handler._unpack(s3.objects[key][0]), "name": "renamed"}))
        store = attach()
        self.assertEqual(handler._unpack(store.get(key)[0])["name"], "renamed")
        self.assertEqual(s3.fetched, [key])
        s3.set(key, (self.folder / "synced" / key).read_bytes())  # back as planned
        store = attach()
        patch_runs.apply(store, manifest, self.journal)
        self.assertEqual(patch_runs.verify(attach(), manifest), [])
        self.assertEqual(patch_runs.undo(attach(), manifest, self.journal), [])

    def test_a_record_changed_since_the_synced_copy_is_still_refused(self):
        s3, attach = self.synced_bucket()
        compared = self.compare()
        manifest = patch_runs.plan(attach(), self.items(), "test", OLD, self.baseline, compared)
        key = handler.month_key(self.slug, handler.month_of(A))
        doc = handler._unpack(s3.objects[key][0])
        doc["runs"][0]["drifted"] = 1
        s3.set(key, handler._pack(doc))
        with self.assertRaisesRegex(patch_runs.Stop, "changed since the comparison"):
            patch_runs.plan(attach(), self.items(), "test", OLD, self.baseline, compared)
        before = dict(s3.objects)
        with self.assertRaisesRegex(patch_runs.Stop, "neither old nor new"):
            patch_runs.apply(attach(), manifest, self.journal)
        self.assertEqual(s3.objects, before)

    def test_stamp_writes_the_deploy_marker_only_when_nothing_is_owed(self):
        deploy = patch_runs.compare_runs.deploy
        newer = self.stamped_setup()
        inputs = {"parser_version": newer, "stats_layout": "1", "derivation": 4, "known_ids_sha256": "table-2"}
        before = {**inputs, "parser_version": OLD, "known_ids_sha256": "table-1"}
        self.start(patch.object(deploy, "profile_rebuild_inputs", return_value=inputs))
        compared = self.compare()
        owed = {**before, "patch_owed": inputs}
        for name, previous, parser, want in (
                ("owed", owed, OLD, True), ("rolled back", {**inputs, "rolled_back": True}, OLD, True),
                ("code not deployed", before, OLD, None), ("log re-read owed", {**owed, "derivation": 3}, OLD, None),
                ("unfinished", {**owed, "reason": deploy.UNFINISHED}, OLD, None),
                ("no marker", None, OLD, None), ("profile left", owed, OLD - 1, False)):
            with self.subTest(name):
                self.built({"known": "table-1", "held": [], "capped": False}, parser)
                s3, store = self.bucket()
                if previous:
                    s3.set(deploy.PROFILE_REBUILD_KEY, json.dumps(previous).encode())
                manifest = patch_runs.plan(store, self.items(), "test", OLD, self.baseline, compared)
                patch_runs.apply(store, manifest, self.folder / name)
                if want is None:
                    with self.assertRaisesRegex(patch_runs.Stop, "rebuild marker"):
                        patch_runs.stamp(store, manifest, self.folder / name)
                    self.assertEqual(self.summary(store)["parser"], OLD)
                else:
                    self.assertEqual(patch_runs.stamp(store, manifest, self.folder / name)[2], want)
                marker = s3.objects.get(deploy.PROFILE_REBUILD_KEY)
                self.assertEqual(marker and json.loads(marker[0]), inputs if want else previous)
                if name == "owed":
                    patch_runs.undo(store, manifest, self.folder / name)
                    marker = s3.objects[deploy.PROFILE_REBUILD_KEY]
                    self.assertEqual(json.loads(marker[0]), {**inputs, "parser_version": OLD, "patch_owed": inputs})

    def test_a_profile_without_a_built_stamp_is_not_left_for_a_rebuild(self):
        newer = self.stamped_setup()
        key = handler.blob_key(self.slug)
        got = self.store.get(key)
        doc = {k: v for k, v in handler._unpack(got[0]).items() if k != "built"}
        self.store.put(key, handler._pack(doc), {}, got[2])
        manifest = self.manifest()
        patch_runs.apply(self.store, manifest, self.journal)
        self.assertEqual(patch_runs.stamp(self.store, manifest, self.journal), (1, 0, False))
        self.assertEqual(self.summary()["parser"], newer)
        self.assertNotIn("built", self.summary())

    @parked
    def test_a_fuller_log_is_restored_under_telemetry_and_undone(self):
        full = {"v": 3, "log": [{"k": "fight0", "q": 0}, {"k": "x", "q": 1}]}
        key = handler.authorize(STEAM_ID, "203.0.113.8", self.store, test_ingest.fake_presign,
                                now=NOW + 120)["fields"]["key"]
        self.store.put(key, test_ingest.body_of(test_ingest.minimal_run(A, telemetry=full)), {}, None)
        with redirect_stdout(io.StringIO()):
            handler.process_upload(key, self.store, now=NOW + 120, lookup_name=test_ingest.named("Tester"))
        stored = handler.telemetry_key(STEAM_ID, A)
        log = lambda: handler._unpack(self.store.get(stored)[0])
        self.rebaseline()
        whole = log()
        short = {**whole, "log": whole["log"][:1]}
        self.store.put(stored, handler._pack(short), {}, self.store.etag(stored))  # planted: the log was cut
        manifest = self.manifest(self.set_items())
        self.assertEqual([manifest["ops"][0].get("log"), manifest["ops"][0].get("log_old")], [whole, short])
        self.assertEqual(log(), short)
        patch_runs.apply(self.store, manifest, self.journal)
        self.assertEqual(log(), whole)
        self.assertEqual(patch_runs.verify(self.store, manifest), [])
        self.store.put(stored, handler._pack(short), {}, self.store.etag(stored))  # planted: a miss
        self.assertIn(f"{self.slug} {A}: the log is not restored", patch_runs.verify(self.store, manifest))
        patch_runs.apply(self.store, manifest, self.journal)
        patch_runs.undo(self.store, manifest, self.journal)
        self.assertEqual(log(), short)

    def test_an_edited_manifest_is_refused(self):
        manifest = self.manifest()
        manifest["ops"][0]["new"]["planted"] = 2
        with self.assertRaisesRegex(patch_runs.Stop, "digest"):
            patch_runs.apply(self.store, manifest, self.journal)

    def leaving_b(self, **extra):
        return [*self.items(A), {"slug": self.slug, "ts": B, "exclude": "kept as is", **extra}]

    def test_an_excluded_run_is_recorded_printed_and_never_changed(self):
        before = self.record(B)
        manifest = self.manifest(self.leaving_b())
        self.assertEqual(manifest["excluded"], [{"slug": self.slug, "ts": B, "exclude": "kept as is"}])
        self.assertEqual([o["ts"] for o in manifest["ops"]], [A])
        self.assertIn(f"excluded {self.slug} {B}: kept as is", patch_runs.summary_lines(self.store, manifest))
        patch_runs.apply(self.store, manifest, self.journal)
        self.assertEqual((self.record(A)["planted"], self.record(B)), (1, before))
        self.assertEqual(patch_runs.verify(self.store, manifest), [])
        self.assertEqual(patch_runs.undo(self.store, manifest, self.journal), [])
        self.assertEqual((self.record(A).get("planted"), self.record(B)), (None, before))

    def test_verify_fails_when_an_excluded_record_changed(self):
        manifest = self.manifest(self.leaving_b())
        patch_runs.apply(self.store, manifest, self.journal)
        self.later(B)  # even a re-upload that explains the new record
        self.assertEqual(self.record(B)["planted"], 1)
        self.assertIn(f"{self.slug} {B}: the excluded record changed since plan",
                      patch_runs.verify(self.store, manifest))

    def test_a_bad_exclusion_is_refused(self):
        for reason in ("", "  ", None):
            with self.assertRaisesRegex(patch_runs.Stop, "needs a reason"):
                self.manifest(self.leaving_b(exclude=reason))
        for extra in ({"set": {"planted": 1}}, {"remove": True}):
            with self.assertRaisesRegex(patch_runs.Stop, "cannot also be changed"):
                self.manifest(self.leaving_b(**extra))
        with self.assertRaisesRegex(patch_runs.Stop, "names a run twice"):
            self.manifest([*self.items(), *self.leaving_b()[1:]])
        compared = self.compare()
        compared["differences"] = [d for d in compared["differences"] if d["ts"] == A]
        with self.assertRaisesRegex(patch_runs.Stop, "not a difference"):
            self.manifest(self.leaving_b(), compare=compared)

    def refused(self, call):
        with self.assertRaisesRegex(patch_runs.Stop, "^[^\n]*not in this version$"):
            call()

    def refused_on_a_manifest(self, manifest):
        before = patch_runs.object_hashes(self.store)
        self.refused(lambda: patch_runs.apply(self.store, manifest, self.journal))
        self.refused(lambda: patch_runs.undo(self.store, manifest, self.journal))
        self.refused(lambda: patch_runs.verify(self.store, manifest))
        self.refused(lambda: patch_runs.stamp(self.store, manifest, self.journal))
        self.assertEqual(patch_runs.object_hashes(self.store), before)

    @patch.object(patch_runs, "FULL_VERSION", False)
    def test_a_removal_is_refused(self):
        item = {"slug": self.slug, "ts": B, "remove": True}
        self.refused(lambda: self.manifest([*self.items(A), item]))
        real = handler.unknown_ids
        with patch.object(handler, "unknown_ids", lambda record, *a, **k:
                          {"CARD.PLANTED"} if record["start_time"] == B else real(record, *a, **k)):
            with patch.object(patch_runs, "FULL_VERSION", True):
                manifest = self.manifest([*self.items(A), item])
            self.refused_on_a_manifest(manifest)

    @patch.object(patch_runs, "FULL_VERSION", False)
    def test_set_and_unset_lists_are_refused(self):
        self.refused(lambda: self.manifest(self.set_items()))
        self.refused(lambda: self.manifest([{**i, "unset": []} for i in self.items()]))
        with patch.object(patch_runs, "FULL_VERSION", True):
            manifest = self.manifest(self.set_items())
        self.refused_on_a_manifest(manifest)

    @patch.object(patch_runs, "FULL_VERSION", False)
    def test_a_telemetry_write_is_refused(self):
        log = {"v": 3, "log": [{"k": "fight0", "q": 0}]}
        key = handler.authorize(STEAM_ID, "203.0.113.8", self.store, test_ingest.fake_presign,
                                now=NOW + 120)["fields"]["key"]
        self.store.put(key, test_ingest.body_of(test_ingest.minimal_run(A, telemetry=log)), {}, None)
        with redirect_stdout(io.StringIO()):
            handler.process_upload(key, self.store, now=NOW + 120, lookup_name=test_ingest.named("Tester"))
        self.rebaseline()
        stored = handler.telemetry_key(STEAM_ID, A)
        self.store.delete(stored)  # planted: the log was lost
        items = [{**self.items(A)[0], "fields": [], "new": {}}, *self.items(B)]
        self.refused(lambda: self.manifest(items))
        with patch.object(patch_runs, "FULL_VERSION", True):
            manifest = self.manifest(items)
        self.assertIn("log", manifest["ops"][0])
        self.refused_on_a_manifest(manifest)


if __name__ == "__main__":
    unittest.main()
