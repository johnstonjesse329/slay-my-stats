"""tools/upload_watch.py with a fake store, live stamp and clock. Starts no process but its own stand-in."""
import contextlib
import io
import json
import sys
import tempfile
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path

import upload_watch

SHA = "a" * 40
STAMP = {"commit": SHA, "deployed": "2027-01-01T20:12:00Z"}
DEPLOYED = upload_watch.release_proof.parse_deployed(STAMP["deployed"])


def offset(day):
    return -6


class Store:
    def __init__(self):
        self.objects, self.broken = {}, False

    def add(self, upload_id, when, via, **result):
        month = datetime.fromtimestamp(when, timezone.utc).strftime("%Y-%m")
        self.objects[f"users/_uploads/{upload_id}.json.gz"] = (json.dumps(result), when)
        self.objects[f"analytics/{month}/{upload_id}.json.gz"] = (json.dumps({"via": via, "at": when}), when)

    def get(self, key):
        got = self.objects.get(key)
        return None if got is None else (got[0], got[1], "e", {})

    def list_modified(self, prefix):
        if self.broken:
            raise OSError("no network")
        return [(k, v[1]) for k, v in self.objects.items() if k.startswith(prefix)]


class Watch(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        self.store, self.popups, self.now = Store(), [], DEPLOYED + 60
        self.live, self.polls, self.on_poll = dict(STAMP), 0, {}

    def start(self, sha=SHA):
        return upload_watch.start(sha, self.folder, lambda: self.live, lambda path, log: None, lambda: self.now)

    def sleep(self, seconds):
        self.now += seconds
        self.polls += 1
        self.assertLess(self.polls, 400, "the watch never ended")
        if self.polls in self.on_poll:
            self.on_poll[self.polls]()

    def watch(self, path):
        with contextlib.redirect_stdout(io.StringIO()):   # the watcher's log
            return upload_watch.watch(path, self.store, json.loads, offset, lambda: self.live,
                                      lambda title, text: self.popups.append(text), lambda: self.now, self.sleep)

    def state(self, path):
        return upload_watch.read(path)

    def status(self, later=0):
        return "\n".join(upload_watch.status_lines(self.folder, self.now + later))

    def proven_both(self):
        self.store.add("m", self.now, "mod", status="done", added=1)
        self.store.add("s", self.now, "site", status="done", added=0, duplicates=1)

    def test_start_writes_a_pending_state_named_for_the_release(self):
        launched = []
        path = upload_watch.start(SHA, self.folder, lambda: self.live, lambda p, log: launched.append(self.state(p)),
                                  lambda: self.now)
        self.assertEqual(path.name, "20270101T201200Z-aaaaaaa.json")
        self.assertEqual(launched[0]["deployed"], STAMP["deployed"])
        self.assertIsNone(launched[0]["finished"])
        self.assertIn("(watching): no result yet.", self.status())

    def test_both_proven_ends_after_one_more_poll_without_a_popup(self):
        path = self.start()
        self.proven_both()
        self.assertEqual(self.watch(path), "proven")
        self.assertEqual(self.polls, 1)
        self.assertEqual(self.popups, [])
        self.assertIn("(finished): Uploads since the last release", self.status(10 ** 6))
        self.assertNotIn("could not check", self.status(10 ** 6))

    def test_unproven_for_a_day_ends_without_a_popup(self):
        path = self.start()
        self.assertEqual(self.watch(path), "expired")
        self.assertEqual(self.popups, [])
        self.assertIn("not proven yet", self.status())

    def test_one_popup_for_each_distinct_failure(self):
        path = self.start()
        self.store.add("a", self.now, "site", status="failed", error="process_failed")
        self.on_poll[2] = lambda: self.store.add("b", self.now, "site", status="failed", error="process_failed")
        self.on_poll[4] = lambda: self.store.add("c", self.now, "mod", status="done", rejected=1)
        self.assertEqual(self.watch(path), "expired")
        self.assertEqual(len(self.popups), 2, self.popups)
        self.assertIn("website FAILED (process_failed)", self.popups[0])
        self.assertIn("mod FAILED (nothing accepted)", self.popups[1])

    def test_three_failed_reads_pop_up_once_and_status_says_could_not_check(self):
        path = self.start()
        self.on_poll[1] = lambda: setattr(self.store, "broken", True)
        self.assertEqual(self.watch(path), "expired")
        self.assertEqual(self.popups, ["Uploads since the last release: could not check since 2:13 PM (OSError)."])
        self.assertIn("could not check since 2:13 PM", self.status())

    def test_two_failed_reads_are_silent(self):
        path = self.start()
        self.on_poll[1] = lambda: setattr(self.store, "broken", True)
        self.on_poll[3] = lambda: (setattr(self.store, "broken", False), self.proven_both())
        self.assertEqual(self.watch(path), "proven")
        self.assertEqual(self.popups, [])

    def test_a_new_live_release_supersedes(self):
        path = self.start()
        self.on_poll[1] = lambda: self.live.update(deployed="2027-01-01T21:00:00Z")   # the same commit again
        self.assertEqual(self.watch(path), "superseded")
        self.assertEqual(self.state(path)["finished"], "superseded")

    def test_a_newer_watch_supersedes(self):
        path = self.start()
        other = "b" * 40

        def newer():
            self.live = {"commit": SHA, "deployed": STAMP["deployed"]}   # live not yet seen to change
            upload_watch.start(other, self.folder, lambda: {"commit": other, "deployed": "2027-01-01T21:00:00Z"},
                               lambda p, log: None, lambda: self.now)
        self.on_poll[1] = newer
        self.assertEqual(self.watch(path), "superseded")
        self.assertIn("bbbbbbb", self.status())

    def test_watching_the_same_release_again_keeps_what_was_seen_and_ends_the_old_watch(self):
        path = self.start()
        self.store.add("a", self.now, "site", status="failed", error="no_runs")
        self.on_poll[1] = self.start
        self.assertEqual(self.watch(path), "superseded")
        self.assertEqual(self.state(path)["proof"]["site"]["failed"], {"a": "no_runs"})
        self.assertIsNone(self.state(path)["finished"])   # the newer watch's file is left alone

    def test_a_dead_watch_shows_in_status(self):
        path = self.start()
        self.assertNotIn("stopped", self.status(60))
        self.assertIn("watch stopped without finishing", self.status(16 * 60))

        def die():
            raise SystemExit("killed")
        self.on_poll[1] = die
        with self.assertRaises(SystemExit):
            self.watch(path)
        self.assertNotIn("stopped", self.status(60))
        self.assertIn("watch stopped without finishing", self.status(16 * 60))
        self.assertIn("could not check since", self.status(16 * 60))

    def test_nothing_recorded(self):
        self.assertEqual(upload_watch.status_lines(self.folder), ["Upload watch: none recorded."])

    def test_the_watcher_runs_on_its_own_and_start_does_not_wait_for_it(self):
        script, path = self.folder / "stand_in.py", self.folder / "x.json"
        script.write_text("import sys, time\ntime.sleep(2)\nprint(sys.argv[1], 'ran')\n", encoding="utf-8")
        log, began = self.folder / "x.log", time.monotonic()
        upload_watch.launch(path, log, script)
        self.assertLess(time.monotonic() - began, 1.5)
        until = time.monotonic() + 30
        while "ran" not in log.read_text() and time.monotonic() < until:
            time.sleep(0.2)
        self.assertIn("watch ran", log.read_text())


if __name__ == "__main__":
    unittest.main()
