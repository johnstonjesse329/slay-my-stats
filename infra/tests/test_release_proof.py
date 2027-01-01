"""release_proof.py: what counts as a real mod or website upload since the live release."""
import json
import sys
import threading
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "lambda" / "ingest"))

import release_proof  # noqa: E402


def at(text):
    return release_proof.parse_deployed(text)


DEPLOYED = at("2027-01-01T20:12:00Z")   # 2:12 PM in Chicago
NOW = DEPLOYED + 3600


def offset(day):
    return -6


def done(**kw):
    return {"status": "done", "added": 0, "duplicates": 0, "rejected": 0, **kw}


class Store:
    def __init__(self):
        self.objects = {}

    def add(self, upload_id, modified, result, via=None, handed_out=None, month=None):
        self.objects[f"users/_uploads/{upload_id}.json.gz"] = (json.dumps(result), modified)
        if via:
            month = month or datetime.fromtimestamp(handed_out, timezone.utc).strftime("%Y-%m")
            self.objects[f"analytics/{month}/{upload_id}.json.gz"] = (json.dumps({"via": via, "at": handed_out}), 0)

    def get(self, key):
        got = self.objects.get(key)
        return None if got is None else (got[0], got[1], "e", {})

    def list_modified(self, prefix):
        return [(k, v[1]) for k, v in self.objects.items() if k.startswith(prefix)]


class Proof(unittest.TestCase):
    def setUp(self):
        self.store = Store()

    def add(self, upload_id, result, via="mod", handed_out=DEPLOYED + 60, modified=None, **kw):
        self.store.add(upload_id, handed_out + 60 if modified is None else modified, result, via, handed_out, **kw)

    def proof(self, now=NOW):
        items = release_proof.collect(self.store, release_proof.since(DEPLOYED, now), json.loads)
        return release_proof.add(release_proof.new_proof(), DEPLOYED, items)

    def line(self, now=NOW):
        return release_proof.line(self.proof(now), DEPLOYED, now, offset)

    def test_nothing_seen_is_unproven(self):
        self.assertEqual(self.line(), "Uploads since the last release (Jan 1, 2:12 PM): mod not proven yet "
                         "(no completed upload seen), website not proven yet (no completed upload seen).")
        self.assertFalse(release_proof.failed(self.proof()))

    def test_added_duplicates_only_and_held_only_are_proven(self):
        for result in (done(added=1), done(duplicates=2), done(held=3), done(held=1, duplicates=1, rejected=1)):
            self.assertEqual(release_proof.classify(result), ("proven", None), result)

    def test_neither_proof_nor_failure(self):
        for result in (done(), done(skippedEarly=2), {"status": "processing"}):
            self.assertIsNone(release_proof.classify(result), result)

    def test_failed_and_nothing_accepted(self):
        self.assertEqual(release_proof.classify({"status": "failed", "error": "no_runs"}), ("failed", "no_runs"))
        self.assertEqual(release_proof.classify(done(rejected=2)), ("nothing", None))
        self.assertEqual(release_proof.classify(done(rejected=2, held=1)), ("proven", None))

    def test_one_or_two_with_nothing_accepted_are_only_counted(self):
        self.add("a", done(rejected=2), "site")
        self.add("b", done(rejected=1), "site")
        self.assertIn("website not proven yet (no completed upload seen), 2 uploads with nothing accepted.", self.line())
        self.assertFalse(release_proof.failed(self.proof()))
        self.assertEqual(release_proof.findings(self.proof()), [])

    def test_three_with_nothing_accepted_and_none_proven_is_a_failure(self):
        for i in range(3):
            self.add(f"n{i}", done(rejected=1), "site")
        self.assertIn("website FAILED (nothing accepted).", self.line())
        self.assertTrue(release_proof.failed(self.proof()))
        self.assertEqual(release_proof.findings(self.proof()), ["website: nothing accepted"])
        self.add("good", done(added=1), "site")
        self.assertIn("website proven (first 2:14 PM), 3 uploads with nothing accepted.", self.line())
        self.assertFalse(release_proof.failed(self.proof()))

    def test_only_settled_routed_results_are_not_read_again(self):
        self.add("done", done(added=1))
        self.store.add("unrouted", DEPLOYED + 60, done(added=1))
        self.add("pending", {"status": "processing"})
        items = release_proof.collect(self.store, DEPLOYED, json.loads)
        self.assertEqual(list(release_proof.settled(items)), ["done"])

    def test_a_note_that_turns_up_moves_the_upload_out_of_unknown(self):
        self.store.add("a", DEPLOYED + 60, {"status": "failed", "error": "no_runs"})
        proof = self.proof()
        self.assertEqual(release_proof.findings(proof), ["route unknown: no_runs"])
        release_proof.add(proof, DEPLOYED, [("a", DEPLOYED + 60, {"status": "failed", "error": "no_runs"},
                                             {"via": "mod", "at": DEPLOYED + 1})])
        self.assertEqual((proof["unknown"], proof["mod"]["failed"]), ({}, {"a": "no_runs"}))

    def test_results_are_read_side_by_side(self):
        for i in range(release_proof.WORKERS):
            self.add(f"a{i}", done(added=1))
        gate, get = threading.Barrier(release_proof.WORKERS, timeout=5), self.store.get

        def gated(key):
            if key.startswith("users/"):
                gate.wait()   # breaks unless WORKERS reads are in flight together
            return get(key)
        self.store.get = gated
        self.assertEqual(len(release_proof.collect(self.store, DEPLOYED, json.loads)), release_proof.WORKERS)

    def test_a_scan_past_its_deadline_raises_without_waiting_for_the_read(self):
        self.add("a", done(added=1))
        release = threading.Event()
        self.addCleanup(release.set)
        for method in ("get", "list_modified"):
            store = Store()
            store.objects = self.store.objects
            setattr(store, method, lambda *a: release.wait(5))
            began = time.monotonic()
            with self.assertRaises(TimeoutError, msg=method):
                release_proof.collect(store, DEPLOYED, json.loads, deadline_s=0.2)
            self.assertLess(time.monotonic() - began, 2, method)

    def test_one_route_proven_the_other_failed(self):
        self.add("a", done(added=1), handed_out=DEPLOYED + 1200, modified=DEPLOYED + 1260)
        self.add("b", {"status": "failed", "error": "process_failed"}, "site")
        self.assertIn("mod proven (first 2:33 PM), website FAILED (process_failed).", self.line())
        self.assertEqual(release_proof.findings(self.proof()), ["website: process_failed"])

    def test_handed_out_before_the_deploy_does_not_count(self):
        self.add("a", done(added=1), handed_out=DEPLOYED - 30, modified=DEPLOYED + 30)
        self.add("b", {"status": "failed", "error": "no_runs"}, "site", handed_out=DEPLOYED - 30,
                 modified=DEPLOYED + 30)
        self.assertEqual(self.proof(), release_proof.new_proof())

    def test_no_note_is_route_unknown_and_credits_no_route(self):
        self.store.add("a", DEPLOYED + 60, done(added=1))
        self.store.add("b", DEPLOYED - 60, done(added=1))   # modified before the deploy
        proof = self.proof()
        self.assertEqual(proof["unknown"], {"a": None})
        self.assertIsNone(proof["mod"]["first"])
        self.assertIsNone(proof["site"]["first"])
        self.assertIn("website not proven yet (no completed upload seen), 1 upload with no route recorded.",
                      self.line())

    def test_a_later_success_keeps_the_failure(self):
        self.add("a", {"status": "failed", "error": "too_large"})
        self.add("b", done(added=1), handed_out=DEPLOYED + 1200, modified=DEPLOYED + 1260)
        self.assertIn("mod proven (first 2:33 PM), but 1 upload failed (too_large)", self.line())
        self.assertTrue(release_proof.failed(self.proof()))
        # the same upload retried and now fine: what was seen stays seen
        proof = self.proof()
        release_proof.add(proof, DEPLOYED, [("a", DEPLOYED + 2000, done(added=1), {"via": "mod", "at": DEPLOYED + 60})])
        self.assertEqual(proof["mod"]["failed"], {"a": "too_large"})

    def test_a_note_in_the_month_before_is_found(self):
        deployed = at("2027-01-31T23:00:00Z")
        self.store.add("a", at("2027-02-01T00:05:00Z"), done(added=1), "mod", at("2027-01-31T23:59:00Z"))
        proof = release_proof.add(release_proof.new_proof(), deployed,
                                  release_proof.collect(self.store, deployed, json.loads))
        self.assertIsNotNone(proof["mod"]["first"])

    def test_a_first_upload_on_a_later_day_names_the_day(self):
        self.add("a", done(added=1), handed_out=at("2027-01-02T14:59:00Z"), modified=at("2027-01-02T15:00:00Z"))
        self.assertIn("mod proven (first Jan 2, 9:00 AM)", self.line(at("2027-01-02T16:00:00Z")))

    def test_a_release_older_than_the_results_kept(self):
        now = DEPLOYED + release_proof.KEEP_S + 3600
        self.add("a", done(added=1), handed_out=now - 600, modified=now - 500)
        self.add("old", done(added=1), "site", handed_out=DEPLOYED + 60)   # expired in real life: not read
        self.assertIn("mod proven, website can't be told (upload results are only kept 7 days).", self.line(now))

    def test_a_result_already_seen_is_not_read_again(self):
        self.add("a", done(added=1))
        seen = release_proof.settled(release_proof.collect(self.store, DEPLOYED, json.loads))
        self.assertEqual(release_proof.collect(self.store, DEPLOYED, json.loads, seen), [])

    def test_the_unchecked_line(self):
        self.assertEqual(release_proof.unchecked_line("TimeoutError"),
                         "Uploads since the last release: could not check (TimeoutError).")


if __name__ == "__main__":
    unittest.main()
