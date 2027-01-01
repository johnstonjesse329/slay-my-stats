"""Does a release taken back after a rebuild that stopped half way leave half-changed stored runs?

Fake S3 (one rebuild marker per bucket) and a fake deploy.run that rewrites a fake set of stored profiles the
way rebuild_profiles.py would, stopping after the first one when told to. Tests named `test_safe_*` assert the
SAFE behaviour (nothing keeps the taken-back version's data); the others state what happens.
"""
import contextlib
import io
import json
import sys
import unittest
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(REPO / "tools"), str(REPO / "infra" / "tests"), str(REPO),
                str(REPO / "infra" / "lambda" / "ingest")]

import deploy  # noqa: E402
import rebuild_profiles as rp  # noqa: E402
import test_deploy as td  # noqa: E402
import test_release as tr  # noqa: E402

OLD = {"parser_version": 37, "derivation": 4, "stats_layout": "1", "known_ids_sha256": "k"}
PARSER = {**OLD, "parser_version": 38}
DERIVATION = {**OLD, "derivation": 5}


class Markers:
    """S3 holding only each bucket's rebuild marker."""
    def __init__(self, value):
        self.buckets = {b: td.FakeMarkerStore(value) for b in deploy.DATA_BUCKETS.values()}

    def get_object(self, Bucket, Key):
        assert Key == deploy.PROFILE_REBUILD_KEY, Key
        return self.buckets[Bucket].get_object(Bucket, Key)

    def put_object(self, Bucket, Key, **kw):
        assert Key == deploy.PROFILE_REBUILD_KEY, Key
        return self.buckets[Bucket].put_object(Bucket=Bucket, Key=Key, **kw)


class Deploys(unittest.TestCase):
    # borrowed, not inherited: inheriting would run all of PushThenDeploy's tests again
    SHA, LINE, WRITERS = td.PushThenDeploy.SHA, td.PushThenDeploy.LINE, td.PushThenDeploy.WRITERS
    real_record = td.PushThenDeploy.__dict__["real_record"]
    real_is_validated = td.PushThenDeploy.__dict__["real_is_validated"]
    base_setUp = td.PushThenDeploy.setUp
    main = td.PushThenDeploy.main
    live = td.PushThenDeploy.live
    output = td.PushThenDeploy.output
    real_rebuild = staticmethod(deploy.rebuild_held_runs)
    real_mark = staticmethod(deploy.mark_rollback)
    real_unfinished = staticmethod(deploy.mark_unfinished)

    def setUp(self):
        self.base_setUp()
        self.s3 = Markers(OLD)
        self.tip = OLD   # what the branch tip's files read
        real_git = deploy.git

        def git(*args, cwd=None):
            if args[0] != "show":
                return real_git(*args, cwd=cwd)
            name, key = (("PARSER_VERSION", "parser_version") if args[1].endswith(":run.py")
                         else ("DERIVATION_VERSION", "derivation"))
            return f"{name} = {self.tip[key]}"
        for p in (mock.patch("boto3.client", return_value=self.s3), mock.patch.object(deploy, "git", git),
                  mock.patch.object(deploy, "rebuild_held_runs", self.real_rebuild),
                  mock.patch.object(deploy, "mark_rollback", self.real_mark),
                  mock.patch.object(deploy, "mark_unfinished", self.real_unfinished),
                  mock.patch.object(deploy, "seal_builds"),
                  mock.patch.object(deploy, "log_allowed_rebuild")):   # would write the real log
            p.start()
            self.addCleanup(p.stop)
        # stored runs per stage: one with a raw upload, one without (a re-parse cannot reach that one)
        self.data = {stage: {run: {"parser": 37, "derivation": 4} for run in ("raw_a", "raw_b", "noraw")}
                     for stage in deploy.DATA_BUCKETS}

    def switch(self, inputs, stage="gamma", rollback=False, fail=None, tip=None, accept=True):
        """One live deploy of a commit with `inputs`. fail: "reparse" or "measured" stops that pass after one
        run; "stats" fails the recount. Returns (exit code, the passes run)."""
        self.tip = tip or inputs
        self.calls.reset_mock()
        self.calls.profile_rebuild_inputs.return_value = inputs
        self.err.seek(0)
        self.err.truncate()
        ran, data = [], self.data[stage]

        def run(args, **kw):
            td.fake_build(args)
            script = Path(str(args[1])).name if len(args) > 2 else ""
            if script == "rebuild_stats.py":
                ran.append("stats")
                if fail == "stats":
                    raise deploy.DeployError(script + " failed")
            elif script == "rebuild_profiles.py":
                measured = args[2] == "--measured"
                ran.append(args[2])
                stop = fail == ("measured" if measured else "reparse")
                for name in (list(data) if measured else ["raw_a", "raw_b"])[:1 if stop else None]:
                    data[name]["derivation"] = inputs["derivation"]
                    if not measured:
                        data[name]["parser"] = inputs["parser_version"]
                if stop:
                    raise deploy.DeployError(script + " failed half way")
            return mock.Mock(stdout="[~] changed")
        argv = ["--stage", stage, "--ref", self.SHA, "--shipped"] + (["--rollback"] if rollback else [])
        argv += [deploy.ALLOW_UNFINISHED] if accept else []
        # a first parser rebuild is started on purpose; take-backs and finishing get no flag
        if self.marker(stage) == OLD and inputs["parser_version"] > OLD["parser_version"]:
            argv += [deploy.ALLOW_REBUILD, "test"]
        with mock.patch.object(deploy, "use_stage", return_value=stage), mock.patch.object(deploy, "run", run), \
                mock.patch.object(deploy, "require_gamma_ok"):
            code = self.main(argv, {"SHIP_ORCHESTRATED": "1", "DEPLOY_YES": "prod" if stage == "prod" else "1"})
        return code, ran

    def left(self, field, version, stage="gamma"):
        return [name for name, run in self.data[stage].items() if run[field] == version]

    # ---- controls: the harness can show a clean take-back ----

    def test_control_undo_after_a_finished_parser_rebuild_redoes_the_runs(self):
        self.assertEqual(self.switch(PARSER)[0], 0)
        code, ran = self.switch(OLD)
        self.assertEqual((code, ran), (0, ["--scoped", "stats"]))
        self.assertEqual(self.left("parser", 38), [])

    def test_control_undo_after_a_finished_log_re_read_redoes_the_runs(self):
        self.assertEqual(self.switch(DERIVATION)[0], 0)
        code, ran = self.switch(OLD)
        self.assertEqual((code, ran), (0, ["--measured", "stats"]))
        self.assertEqual(self.left("derivation", 5), [])

    # ---- (a) plain undo: the revert ships as a normal forward deploy ----

    def test_safe_plain_undo_after_half_a_parser_rebuild(self):
        code, _ = self.switch(PARSER, fail="reparse")
        self.assertEqual(code, 1)
        self.assertEqual(self.left("parser", 38), ["raw_a"])
        code, ran = self.switch(OLD)
        self.assertEqual(code, 0)
        self.assertEqual(self.left("parser", 38), [], f"parser 38 data stayed; the undo deploy ran {ran}")

    def test_safe_plain_undo_after_half_a_log_re_read(self):
        self.assertEqual(self.switch(DERIVATION, fail="measured")[0], 1)
        self.assertEqual(self.left("derivation", 5), ["raw_a"])
        code, ran = self.switch(OLD)
        self.assertEqual(code, 0)
        self.assertEqual(self.left("derivation", 5), [], f"reading 5 stayed; the undo deploy ran {ran}")

    def test_safe_plain_undo_when_gamma_finished_and_prod_stopped_half_way(self):
        for inputs, field, kind in ((PARSER, "parser", "reparse"), (DERIVATION, "derivation", "measured")):
            with self.subTest(pass_=kind):
                self.setUp()
                self.assertEqual(self.switch(inputs)[0], 0)
                self.switch(inputs, stage="prod", fail=kind)
                new = max(r[field] for r in self.data["prod"].values())
                self.switch(OLD)
                self.assertEqual(self.left(field, new), [])          # gamma's marker moved, so it redoes
                _, ran = self.switch(OLD, stage="prod")
                self.assertEqual(self.left(field, new, "prod"), [], f"prod kept {field} {new}; prod ran {ran}")

    # ---- (b) --rollback ----

    def test_a_rollback_leaves_stored_runs_alone_as_documented(self):
        self.switch(PARSER, fail="reparse")
        code, ran = self.switch(OLD, rollback=True, tip=PARSER)
        self.assertEqual((code, ran), (0, ["stats"]))
        self.assertEqual(self.left("parser", 38), ["raw_a"])
        marker = self.s3.buckets[deploy.DATA_BUCKETS["gamma"]].marker
        self.assertEqual((marker["rolled_back"], marker["parser_version"], marker["derivation"]), (True, 37, 4))

    def test_forward_to_the_tip_after_a_rollback_finishes_both_passes(self):
        both = {**PARSER, "derivation": 5}
        self.switch(both, fail="measured")
        self.switch(OLD, rollback=True, tip=both)
        code, ran = self.switch(both)
        self.assertEqual((code, ran), (0, ["--all", "--measured", "stats"]))
        self.assertEqual((self.left("parser", 37), self.left("derivation", 4)), (["noraw"], []))

    def test_safe_revert_shipped_after_a_rollback_of_half_a_parser_rebuild(self):
        self.switch(PARSER, fail="reparse")
        self.switch(OLD, rollback=True, tip=PARSER)
        code, ran = self.switch(OLD)
        self.assertEqual((code, ran), (0, ["--all", "stats"]))
        self.assertEqual(self.left("parser", 38), [])

    def test_safe_revert_shipped_after_a_rollback_of_half_a_log_re_read(self):
        self.switch(DERIVATION, fail="measured")
        self.data["gamma"]["noraw"]["derivation"] = 5   # the run the pass had reached has no raw copy
        self.switch(OLD, rollback=True, tip=DERIVATION)
        code, ran = self.switch(OLD)
        self.assertEqual(code, 0)
        self.assertEqual(self.left("derivation", 5), [], f"reading 5 stayed; the revert deploy ran {ran}")


    # ---- the unfinished mark ----

    def marker(self, stage="gamma"):
        return self.s3.buckets[deploy.DATA_BUCKETS[stage]].marker

    def test_the_mark_is_there_before_the_new_code_goes_live(self):
        seen = []
        self.calls.upload_changed_dist.side_effect = lambda *a: seen.append(self.marker()) or ["index.html"]
        layout = {**OLD, "stats_layout": "2"}
        cases = ((PARSER, {**PARSER, "rolled_back": True}),
                 ({**OLD, "known_ids_sha256": "n"}, {**OLD, "known_ids_sha256": "n", "rolled_back": True}),
                 (DERIVATION, {**OLD, "derivation": 0}),
                 ({**PARSER, "derivation": 5}, {**PARSER, "derivation": 0, "rolled_back": True}),
                 (layout, {**OLD, "stats_layout": "unfinished"}))
        for inputs, owed in cases:
            with self.subTest(inputs=inputs):
                self.s3, seen[:] = Markers(OLD), []
                with mock.patch("boto3.client", return_value=self.s3):
                    self.assertEqual(self.switch(inputs)[0], 0)
                self.assertEqual(seen, [{**owed, "reason": deploy.UNFINISHED}])
                self.assertEqual(self.marker(), inputs)

    def test_a_first_write_that_fails_refuses_the_deploy_with_nothing_switched(self):
        store = self.s3.buckets[deploy.DATA_BUCKETS["gamma"]]
        store.put_object = mock.Mock(side_effect=td.ClientError({"Error": {"Code": "AccessDenied"}}, "PutObject"))
        code, ran = self.switch(PARSER)
        self.assertEqual((code, ran), (1, []))
        self.assertIn("deploy refused, nothing was switched", self.err.getvalue())
        self.calls.upload_changed_dist.assert_not_called()
        self.calls.clear_stage_ok.assert_not_called()

    def test_an_unfinished_rebuild_that_fails_again_fails_the_deploy(self):
        self.switch(PARSER, fail="reparse")
        code, _ = self.switch(OLD, fail="reparse")
        self.assertEqual(code, 1)
        self.assertIn("unfinished rebuild did not complete", self.err.getvalue())
        self.assertIn("unfinished rebuild", self.output())
        self.calls.record_gamma_ok.assert_not_called()
        self.assertEqual(self.marker()["reason"], deploy.UNFINISHED)
        self.assertEqual(self.switch(OLD), (0, ["--all", "stats"]))
        self.assertEqual(self.marker(), OLD)

    def test_the_first_rebuild_that_fails_fails_the_deploy(self):
        code, _ = self.switch(PARSER, fail="reparse")
        self.assertEqual(code, 1)
        self.assertIn("profile rebuild did not complete", self.err.getvalue())
        self.calls.record_gamma_ok.assert_not_called()
        self.assertEqual(self.marker()["reason"], deploy.UNFINISHED)

    def test_an_unfinished_marker_refuses_a_deploy_that_does_not_accept_it(self):
        self.switch(PARSER, fail="reparse")
        before = self.marker()
        self.assertEqual(self.switch(OLD, accept=False), (1, []))
        self.assertIn("would run a full rebuild of every profile", self.err.getvalue())
        self.assertIn(deploy.ALLOW_UNFINISHED, self.err.getvalue())
        self.calls.upload_changed_dist.assert_not_called()
        self.assertEqual(self.marker(), before)

    def conflicts(self, times):
        """The clean marker's write loses `times` times."""
        store = self.s3.buckets[deploy.DATA_BUCKETS["gamma"]]
        real, left = store.put_object, [times]

        def put(**kw):
            if b"reason" not in kw["Body"] and left[0]:
                left[0] -= 1
                raise td.ClientError({"Error": {"Code": "PreconditionFailed"}}, "PutObject")
            return real(**kw)
        store.put_object = put

    def test_a_final_write_conflict_is_retried_once(self):
        self.conflicts(1)
        self.assertEqual(self.switch(PARSER)[0], 0)
        self.assertEqual(self.marker(), PARSER)

    def test_a_final_write_that_keeps_losing_leaves_the_mark_then_fails_the_next_deploy(self):
        self.conflicts(4)
        self.assertEqual(self.switch(PARSER)[0], 1)
        self.assertEqual(self.marker()["reason"], deploy.UNFINISHED)
        self.assertEqual(self.switch(PARSER)[0], 1)

    def other_writer(self, value):
        """Another writer puts `value` just before the first clean marker write."""
        store = self.s3.buckets[deploy.DATA_BUCKETS["gamma"]]
        real, done = store.put_object, []

        def put(**kw):
            if b"reason" not in kw["Body"] and not done:
                done.append(True)
                real(**{**kw, "Body": json.dumps(value).encode()})
            return real(**kw)
        store.put_object = put
        return store

    def test_another_writers_mark_survives_a_final_write_conflict(self):
        theirs = {**OLD, "parser_version": 39, "rolled_back": True, "reason": deploy.UNFINISHED}
        self.other_writer(theirs)
        self.assertEqual(self.switch(PARSER)[0], 1)
        self.assertEqual(self.marker(), theirs)
        self.assertIn("changed by another writer", self.err.getvalue())
        self.calls.record_gamma_ok.assert_not_called()

    def test_a_final_write_conflict_with_the_same_clean_marker_is_success(self):
        store = self.other_writer(PARSER)
        self.assertEqual(self.switch(PARSER)[0], 0)
        self.assertEqual((self.marker(), store.writes), (PARSER, 3))   # mark, narrowed mark, theirs

    def test_finished_then_rollback_then_revert_re_reads_the_logs(self):
        self.assertEqual(self.switch(DERIVATION)[0], 0)
        self.switch(OLD, rollback=True, tip=DERIVATION)
        self.assertEqual(self.marker()["derivation"], 0)
        code, ran = self.switch(OLD)
        self.assertEqual((code, ran), (0, ["--all", "--measured", "stats"]))
        self.assertEqual(self.left("derivation", 5), [])

    def test_a_failed_recount_does_not_cost_another_rebuild(self):
        for inputs, passes in ((PARSER, ["--scoped"]), (DERIVATION, ["--measured"])):
            with self.subTest(inputs=inputs):
                self.s3 = Markers(OLD)
                with mock.patch("boto3.client", return_value=self.s3):
                    self.assertEqual(self.switch(inputs, fail="stats")[1][:-1], passes)
                    self.assertEqual(self.marker(), {**inputs, "stats_layout": "unfinished",
                                                     "reason": deploy.UNFINISHED})
                    self.assertEqual(self.switch(inputs), (0, ["stats"]))
                    self.assertEqual(self.marker(), inputs)

    def test_a_layout_change_alone_only_recounts(self):
        layout = {**OLD, "stats_layout": "2"}
        self.assertEqual(self.switch(layout), (0, ["stats"]))
        self.assertEqual(self.marker(), layout)


class TheFakeMarkerStore(unittest.TestCase):
    def test_it_enforces_if_match_and_gives_a_new_etag_each_put(self):
        store = td.FakeMarkerStore(None)
        first = deploy.write_rebuild_marker(store, "b", {"a": 1}, None)
        second = deploy.write_rebuild_marker(store, "b", {"a": 2}, first)
        self.assertNotEqual(first, second)
        for stale in (first, None):
            with self.assertRaises(td.ClientError):
                deploy.write_rebuild_marker(store, "b", {"a": 3}, stale)


class PassesFailOnWhatTheyCannotRebuild(unittest.TestCase):
    def code(self, argv, **patched):
        with mock.patch.object(sys, "argv", ["rebuild_profiles.py", "--all", "--workers", "1", *argv]), \
                mock.patch.object(rp, "_dir_store"), mock.patch.object(rp, "_players", return_value={"1": "alpha"}), \
                mock.patch.object(rp.handler, "known_ids", return_value={"a": 1}), \
                mock.patch.multiple(rp, **patched), contextlib.redirect_stdout(io.StringIO()):
            try:
                rp.main()
            except SystemExit as e:
                return e.code
        return None

    def test_strict_fails_on_a_profile_it_cannot_rebuild(self):
        failed = mock.Mock(return_value=("1", None, ("would_drop", "refused")))
        self.assertIsNotNone(self.code(["--strict"], _rebuild_one=failed))

    def test_the_measured_pass_fails_on_any_run_or_month_it_cannot_re_read(self):
        clean = dict.fromkeys(("runs", "added", "restored", "kept", "errors", "exhausted"), 0)
        for name, result in (("errors", {**clean, "errors": 1}), ("exhausted", {**clean, "exhausted": 1})):
            with self.subTest(name):
                self.assertIsNotNone(self.code(["--measured"], rederive_measured=mock.Mock(return_value=result)))
        self.assertIsNotNone(self.code(["--measured"], rederive_measured=mock.Mock(side_effect=ValueError("x"))))
        self.assertIsNone(self.code(["--measured"], rederive_measured=mock.Mock(return_value=clean)))


class RunsStampedByTheTakenBackParser(unittest.TestCase):
    """The real tools/rebuild_scope.decide on a profile the half-run parser 38 rebuild already stamped."""

    def decide(self, target, scopes):
        import handler
        import rebuild_scope as rs
        doc = {"v": 2, "parser": 38, "built": {"known": "h", "held": [], "capped": False}}
        store = mock.Mock()
        store.get.return_value = (handler._pack(doc), 0, "e", {})
        store.list.return_value = []   # no raw upload matches a narrow scope
        return rs.decide(store, "1", "alice", rs.Context(target, "h", frozenset(), "h", frozenset(), scopes))

    def test_a_lower_target_never_skips_it(self):
        d = self.decide(37, {})
        self.assertEqual((d.action, d.reason), ("rebuild", "parser"))

    def test_a_higher_number_skips_it_unless_that_step_covers_it(self):
        narrow = {39: {"label": "x", "line_contains": "nothing", "handler_unchanged": True}}
        self.assertEqual(self.decide(39, narrow).action, "skip")
        self.assertEqual(self.decide(39, {39: {"all": "takes back 38"}}).action, "rebuild")


class UndoKeepsTheVersionUp(tr.UndoBase):
    """release.py undo itself, on a throwaway git world: the undone tree goes back to the old number, so
    nothing in the files says stored runs may be half rebuilt. Only the rebuild marker does."""

    def setUp(self):
        super().setUp()
        # intent specs are about what visitors see, not about this
        p = mock.patch.dict(tr.release.SITE, {"INTENT": False})
        p.start()
        self.addCleanup(p.stop)

    def version(self, path, name, value):
        tr.sh(self.work, "git", "checkout", "-q", "-B", "main", "origin/main")
        self.write(path, f"{name} = {value}\n")
        self.commit(f"{name} {value}")
        tr.sh(self.work, "git", "push", "-q", "origin", "main", "main:gamma")

    def check(self, path, name, old):
        self.version(path, name, old)
        self.released("bump", bump={path: f"{name} = {old + 1}\n"})
        try:
            rc, wt = self.undo("bump", data_ok="checked")
        except tr.release.Refused:
            return   # refusing is safe too
        self.assertEqual(rc, 0, self.out())
        got = (wt / path).read_text().strip()
        self.assertEqual(got, f"{name} = {old}")

    def test_undo_of_a_parser_bump_restores_the_old_number(self):
        self.check("run.py", "PARSER_VERSION", 37)

    def test_undo_of_a_derivation_bump_restores_the_old_number(self):
        self.check("infra/lambda/ingest/handler.py", "DERIVATION_VERSION", 4)


if __name__ == "__main__":
    unittest.main()
