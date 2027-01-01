"""Exercise local feedback checkpoints against an isolated Git repository."""

import contextlib
import io
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import feedback_batch as batch


class FeedbackBatchTest(unittest.TestCase):
    def setUp(self):
        scratch = batch.ROOT / "local_data"
        scratch.mkdir(exist_ok=True)
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory(dir=scratch))).resolve()
        self.handoffs = self.root / "local_data" / "feedback" / "handoffs"
        self.handoffs.mkdir(parents=True)
        self.enterContext(patch.multiple(batch, ROOT=self.root, BATCH=self.handoffs.parent / "batch.json"))
        self.enterContext(contextlib.redirect_stdout(io.StringIO()))
        self.git("init", "-q")
        self.base = self.commit("base")
        self.initial = self.commit("candidate")
        self.revised = self.commit("revision")
        batch._save({"entries": [
            {"seq": 1, "env": "prod", "group": "charts", "status": "planned"},
            {"seq": 2, "env": "gamma", "group": "inbox", "status": "planned"},
        ]})

    def git(self, *args):
        return subprocess.run(["git", *args], cwd=self.root, check=True,
                              capture_output=True, text=True).stdout.strip()

    def commit(self, message):
        self.git("-c", "user.name=Test", "-c", "user.email=test@example.com",
                 "-c", "commit.gpgsign=false", "commit", "--allow-empty", "-qm", message)
        return self.git("rev-parse", "HEAD")

    def handoff(self, name):
        path = self.handoffs / f"{name}.md"
        path.touch()
        return path

    def record_candidate(self, commit):
        batch.record_candidate(["FB-1"], self.base, commit, "Syntax check passed", self.handoff(commit))

    def test_queue_scopes_production_and_shows_pending_verification(self):
        self.record_candidate(self.initial)
        with contextlib.redirect_stdout(io.StringIO()) as output:
            batch.queue(source="prod", show_ids=True)
        self.assertIn("verification pending: FB-1 [prod]", output.getvalue())
        self.assertNotIn("FB-2", output.getvalue())

    def test_pull_reads_production_unless_told_and_still_reaches_old_gamma_notes(self):
        batch._save({"entries": []})
        with patch.object(batch, "_db"), patch.object(batch.feedback, "all_notes", return_value=[]) as notes:
            batch.pull()
            self.assertEqual([c.args[2] for c in notes.call_args_list], ["prod"])
            notes.reset_mock()
            batch.pull("gamma")
            self.assertEqual([c.args[2] for c in notes.call_args_list], ["gamma"])

    def test_a_previewed_fix_waits_for_the_owner_then_for_production(self):
        entry = {"env": "prod", "status": "built", "preview_commit": "abc"}
        self.assertEqual(batch._queue_checkpoint(entry), "waiting for owner")
        entry["owner_decision"] = {"action": "ok", "preview_commit": "abc"}
        self.assertEqual(batch._queue_checkpoint(entry), "waiting for production")

    def test_two_failures_across_revisions_defer_only_affected_report(self):
        self.record_candidate(self.initial)
        first = self.handoff("first-review")
        for _ in range(2):
            batch.record_review(["FB-1"], self.initial, "changes-requested", first, "Keyboard check failed")
        entry = batch._load()["entries"][0]
        self.assertEqual(batch._queue_checkpoint(entry), "validation failed")
        self.assertEqual(len(entry["validation_failures"]), 1)

        self.record_candidate(self.revised)
        entry = batch._load()["entries"][0]
        self.assertNotIn("agent_review", entry)
        batch.record_review(["FB-1"], self.revised, "inconclusive", self.handoff("second-review"), "Fixture unavailable")
        blocked, other = batch._load()["entries"]
        self.assertEqual(batch._queue_checkpoint(blocked), "blocked")
        self.assertEqual(blocked["blocker"], "Fixture unavailable")
        self.assertEqual(len(blocked["validation_failures"]), 2)
        self.assertEqual(batch._queue_checkpoint(other), "queued")
        with self.assertRaises(SystemExit):
            self.record_candidate(self.initial)

    def test_review_must_match_every_recorded_candidate(self):
        self.record_candidate(self.initial)
        handoff = self.handoff("passing-review")
        with self.assertRaises(SystemExit):
            batch.record_review(["FB-1", "FB-2"], self.initial, "pass", handoff)
        with self.assertRaises(SystemExit):
            batch.record_review(["FB-1"], self.revised, "pass", handoff)
        self.assertNotIn("agent_review", batch._load()["entries"][0])

        batch.record_review(["FB-1"], self.initial, "pass", handoff)
        entry = batch._load()["entries"][0]
        self.assertEqual(batch._queue_checkpoint(entry), "candidate")
        self.assertEqual(entry["status"], "built")

    def test_backlog_dry_run_then_apply_on_each_source(self):
        entries = batch._load()
        for e in entries["entries"]:
            e.update(id=f"note-{e['seq']}", author="author-1")
        batch._save(entries)
        notes = {"note-1": {}, "note-2": {}}
        calls = []

        def change(db, table, env, note_id, steam, fn):
            calls.append((env, note_id))
            fn(notes[note_id])

        with patch.object(batch, "_db", return_value=object()), patch.object(batch.feedback, "_change", change):
            batch.backlog(["FB-1", "FB-2"], "  After the chart rework  ")
            self.assertEqual(calls, [])
            batch.backlog(["FB-1", "FB-2"], "  After the chart rework  ", apply=True)
            self.assertEqual(calls, [("prod", "note-1"), ("gamma", "note-2")])
            self.assertEqual(notes["note-1"]["backlog"]["reason"], "After the chart rework")
            self.assertEqual([e["inbox_status"] for e in batch._load()["entries"]], ["backlog", "backlog"])
            with contextlib.redirect_stdout(io.StringIO()) as output:
                batch.queue()
            self.assertIn("0 active", output.getvalue())

            batch.backlog(["FB-1"], apply=True)  # already there: no second write
            self.assertEqual(len(calls), 2)
            batch.backlog(["FB-1"], on=False, apply=True)
            self.assertNotIn("backlog", notes["note-1"])
            self.assertEqual(batch._load()["entries"][0]["inbox_status"], "open")

    def test_backlog_skips_resolved_and_long_reasons(self):
        entries = batch._load()
        entries["entries"][0].update(id="note-1", author="1", inbox_status="resolved")
        batch._save(entries)
        with patch.object(batch, "_db") as db:
            with self.assertRaises(SystemExit):
                batch.backlog(["FB-1"], "x" * 501, apply=True)
            batch.backlog(["FB-1"], apply=True)
        self.assertNotIn("backlog", batch._load()["entries"][0].get("inbox_status", ""))
        db.assert_called_once()


class ReplyCommandsTest(FeedbackBatchTest):
    def setUp(self):
        super().setUp()
        entries = batch._load()
        entries["entries"][1].update(id="note-2", author="9", comment="The chart is cut off on phones")
        batch._save(entries)
        (self.root / "cdk.context.json").write_text('{"ownerSteamId": "7656", "other": "x"}', encoding="utf-8")
        self.out = self.enterContext(contextlib.redirect_stdout(io.StringIO()))
        self.enterContext(patch.object(batch, "_db"))
        self.fb = {name: self.enterContext(patch.object(batch.feedback, name, create=True))
                   for name in ("add_reply", "hide_reply", "replies", "backfill_follows", "ask", "clear_reports", "all_notes")}

    def test_reply_dry_run_posts_nothing(self):
        batch.reply("gamma", "FB-2", "Fixed, thanks")
        self.fb["add_reply"].assert_not_called()
        self.assertIn("The chart is cut off", self.out.getvalue())
        self.assertIn("Fixed, thanks", self.out.getvalue())

    def test_reply_apply_resolves_tag_and_acts_as_admin(self):
        self.fb["add_reply"].return_value = {"id": "reply#note-2#0000000001-abcd1234"}
        batch.reply("gamma", "FB-2", " Fixed ", apply=True)
        args = self.fb["add_reply"].call_args.args
        self.assertEqual(args[1:], (batch.TABLE, "gamma", "7656", "note-2", "Fixed"))

    def test_reply_override_and_wrong_env_tag(self):
        batch.reply("gamma", "FB-2", "x", apply=True, admin="42")
        self.assertEqual(self.fb["add_reply"].call_args.args[3], "42")
        with self.assertRaises(SystemExit):
            batch.reply("gamma", "FB-1", "x")  # FB-1 is a prod note

    def test_missing_admin_id_fails(self):
        (self.root / "cdk.context.json").write_text("{}", encoding="utf-8")
        with self.assertRaises(SystemExit):
            batch.reply("gamma", "FB-2", "x", apply=True)
        (self.root / "cdk.context.json").unlink()
        with self.assertRaises(SystemExit):
            batch.hide("gamma", "reply#n#1-a")

    def test_hide_dry_run_and_apply(self):
        self.fb["hide_reply"].return_value = {"id": "r", "hidden": True}
        batch.hide("prod", "r")
        self.fb["hide_reply"].assert_not_called()
        batch.hide("prod", "r", hidden=False, apply=True)
        self.assertEqual(self.fb["hide_reply"].call_args.args[1:], (batch.TABLE, "prod", "7656", "r", False))

    def test_replies_lists(self):
        self.fb["replies"].return_value = [{"id": "r1", "author": "7656", "created": 0, "hidden": True, "comment": "hi"}]
        batch.replies("gamma", "FB-2")
        self.assertIn("hidden", self.out.getvalue())
        self.assertEqual(self.fb["replies"].call_args.args[1:], (batch.TABLE, "gamma", "note-2"))

    def test_follow_backfill_dry_run_vs_apply(self):
        self.fb["backfill_follows"].return_value = {"notes": 3}
        batch.follow_backfill("prod")
        self.assertIs(self.fb["backfill_follows"].call_args.kwargs["apply"], False)
        batch.follow_backfill("prod", apply=True)
        self.assertIs(self.fb["backfill_follows"].call_args.kwargs["apply"], True)

    def test_ask_dry_run_then_apply_and_off(self):
        self.fb["ask"].return_value = {"id": "reply#note-2#0000000001-abcd1234"}
        batch.ask("gamma", "FB-2", " Which phone? ")
        self.fb["ask"].assert_not_called()
        self.assertIn("Which phone?", self.out.getvalue())
        batch.ask("gamma", "FB-2", " Which phone? ", apply=True)
        self.assertEqual(self.fb["ask"].call_args.args[1:], (batch.TABLE, "gamma", "7656", "note-2", "Which phone?"))
        self.assertIs(self.fb["ask"].call_args.kwargs["on"], True)
        self.fb["ask"].reset_mock()
        self.fb["ask"].return_value = None
        batch.ask("gamma", "FB-2", on=False)
        self.fb["ask"].assert_not_called()
        batch.ask("gamma", "FB-2", on=False, apply=True)
        self.assertIs(self.fb["ask"].call_args.kwargs["on"], False)
        with self.assertRaises(SystemExit):
            batch.ask("gamma", "FB-2", "")  # asking needs a question
        with self.assertRaises(SystemExit):
            batch.ask("gamma", "FB-1", "x")  # FB-1 is a prod note

    def test_reports_lists_reported_replies_only(self):
        self.fb["all_notes"].return_value = [{"id": "note-1", "seq": 1, "reports_pending": 0},
                                             {"id": "note-2", "seq": 2, "reports_pending": 1}]
        self.fb["replies"].return_value = [
            {"id": "r1", "comment": "fine", "reports_open": False},
            {"id": "r2", "comment": "rude", "reports_open": True, "report_count": 3, "hidden": True}]
        batch.reports("gamma")
        out = self.out.getvalue()
        self.assertIn("FB-2", out)
        self.assertIn("r2  x3  hidden  rude", out)
        self.assertNotIn("r1", out)
        self.assertNotIn("FB-1", out)
        self.assertIn("1 notes with reported replies", out)

    def test_clear_reports_dry_run_and_apply(self):
        self.fb["clear_reports"].return_value = {"id": "r", "hidden": False}
        batch.clear_reports("prod", "r")
        self.fb["clear_reports"].assert_not_called()
        batch.clear_reports("prod", "r", apply=True)
        self.assertEqual(self.fb["clear_reports"].call_args.args[1:], (batch.TABLE, "prod", "7656", "r"))
        batch.clear_reports("prod", "r", apply=True, admin="42")
        self.assertEqual(self.fb["clear_reports"].call_args.args[3], "42")

    def test_env_is_required_on_the_command_line(self):
        for cmd in (["reply", "--id", "FB-2", "--text", "x"], ["hide", "--reply", "r"], ["follow-backfill"],
                    ["ask", "--id", "FB-2", "--off"], ["reports"], ["clear-reports", "--reply", "r"]):
            result = subprocess.run([sys.executable, str(Path(batch.__file__)), *cmd],
                                    capture_output=True, text=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("--env", result.stderr)


GAMMA_ID = "feedback/1700000000-" + "a" * 32 + ".json"


class ResolveEnvTest(FeedbackBatchTest):
    NOTE = "Fixed so the chart fits on phones now."

    def setUp(self):
        super().setUp()
        (self.root / "cdk.context.json").write_text('{"ownerSteamId": "76561198000000001"}', encoding="utf-8")
        self.out = self.enterContext(contextlib.redirect_stdout(io.StringIO()))
        self.enterContext(patch.object(batch, "_db"))
        self.change = self.enterContext(patch.object(batch.feedback, "_change"))

    def approve(self):
        data = batch._load()
        base = dict(status="approved", close_note=self.NOTE, commit="", duplicate_of="", category="", author="9")
        data["entries"][0].update(base, id="note-1")
        data["entries"][1].update(base, id=GAMMA_ID)
        batch._save(data)

    def test_prod_apply_writes_env_prod_as_admin(self):
        self.approve()
        batch.resolve(True, (), "prod")
        self.change.assert_called_once()
        args = self.change.call_args.args
        self.assertEqual(args[1:5], (batch.TABLE, "prod", "note-1", "76561198000000001"))
        self.assertIn("FB-2 skipped", self.out.getvalue())

    def test_resolve_has_no_default_env(self):
        result = subprocess.run([sys.executable, str(Path(batch.__file__)), "resolve"], capture_output=True, text=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("--env", result.stderr)

    def test_prod_skips_gamma_notes(self):
        self.approve()
        batch.resolve(True, (), "prod")
        self.assertEqual(self.change.call_args.args[2:4], ("prod", "note-1"))
        self.assertEqual(self.change.call_count, 1)
        self.assertIn("FB-2 skipped", self.out.getvalue())

    def test_old_gamma_notes_still_close_when_named(self):
        self.approve()
        batch.resolve(True, (), "gamma")
        self.assertEqual(self.change.call_args.args[2:4], ("gamma", GAMMA_ID))
        self.assertEqual(self.change.call_count, 1)
        self.assertIn("FB-1 skipped", self.out.getvalue())

    def test_cross_env_duplicate_refused(self):
        self.approve()
        data = batch._load()
        data["entries"][0].update(status="duplicate", duplicate_of=GAMMA_ID, close_note="Same as another note.")
        batch._save(data)
        batch.resolve(True, ["FB-1"], env="prod")
        self.change.assert_not_called()
        self.assertIn("not a prod note", self.out.getvalue())

    def test_dry_run_prints_full_note_and_writes_nothing(self):
        self.approve()
        batch.resolve(False, (), "prod")
        self.change.assert_not_called()
        out = self.out.getvalue()
        self.assertIn(self.NOTE, out)
        self.assertIn("FB-1 [prod] -> done", out)
        self.assertEqual(batch._load()["entries"][0]["status"], "approved")

    def test_dry_run_hint_names_env_and_ids(self):
        self.approve()
        batch.resolve(False, ["FB-1"], env="prod")
        self.assertIn("rerun with --env prod --id FB-1 --apply", self.out.getvalue())
        batch.resolve(False, (), "prod")
        self.assertIn("rerun with --env prod --apply", self.out.getvalue())

    def test_steam_id_never_printed(self):
        self.approve()
        batch.resolve(True, (), "prod")
        batch.resolve(False, (), "prod")
        self.assertNotIn("76561198000000001", self.out.getvalue())

    def test_resolve_rejects_env_both(self):
        result = subprocess.run([sys.executable, str(Path(batch.__file__)), "resolve", "--env", "both"],
                                capture_output=True, text=True)
        self.assertNotEqual(result.returncode, 0)


if __name__ == "__main__":
    unittest.main()
