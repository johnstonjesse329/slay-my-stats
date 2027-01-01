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
from unittest.mock import patch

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

    def start(self, sha=SHA, refused=False):
        upload_watch.start(sha, self.folder, lambda path, log: refused, lambda: self.now)
        return upload_watch.watches(self.folder)[-1]

    def sleep(self, seconds):
        self.now += seconds
        self.polls += 1
        self.assertLess(self.polls, 400, "the watch never ended")
        if self.polls in self.on_poll:
            self.on_poll[self.polls]()

    def watch(self, path):
        self.polls = 0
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

    def test_start_writes_a_pending_state_and_reads_nothing_from_the_network(self):
        launched = []

        def boom():
            raise AssertionError("network")
        with patch.object(upload_watch, "read_stamp", boom):
            line = upload_watch.start(SHA, self.folder, lambda p, log: launched.append(self.state(p)), lambda: self.now)
        self.assertEqual(line, "Upload watch started.")
        self.assertEqual((launched[0]["commit"], launched[0]["deployed"], launched[0]["finished"]), (SHA, "", None))
        self.assertIn("(watching): no result yet.", self.status())

    def test_a_watch_with_no_stamp_yet_inherits_nothing_and_each_has_its_own_file(self):
        first = self.start()
        self.store.add("a", self.now, "site", status="failed", error="no_runs")
        self.watch(first)
        self.now += 60
        second = self.start()
        self.assertNotEqual(first, second)
        self.assertEqual(self.state(second)["proof"], upload_watch.release_proof.new_proof())
        self.assertIsNone(self.state(second)["line"])

    def test_only_the_same_commit_and_deploy_time_carries_over(self):
        first = self.start()
        self.store.add("a", self.now, "site", status="failed", error="no_runs")
        self.watch(first)
        self.store.objects.clear()   # expired since
        self.now = DEPLOYED + 120
        second = self.start()
        self.watch(second)
        self.assertEqual(self.state(second)["proof"]["site"]["failed"], {"a": "no_runs"})
        self.live["deployed"] = "2027-01-03T20:12:00Z"   # the same commit deployed again
        self.now = upload_watch.release_proof.parse_deployed(self.live["deployed"]) + 60
        third = self.start()
        self.watch(third)
        self.assertEqual(self.state(third)["proof"]["site"]["failed"], {})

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
        self.on_poll[4] = lambda: [self.store.add(f"c{i}", self.now, "mod", status="done", rejected=1) for i in range(3)]
        self.assertEqual(self.watch(path), "expired")
        self.assertEqual(len(self.popups), 2, self.popups)
        self.assertIn("website FAILED (process_failed)", self.popups[0])
        self.assertIn("mod FAILED (nothing accepted)", self.popups[1])

    def test_nothing_accepted_uploads_are_silent_below_three(self):
        path = self.start()
        self.store.add("a", self.now, "mod", status="done", rejected=4)
        self.store.add("b", self.now, "mod", status="done", rejected=1)
        self.watch(path)
        self.assertEqual(self.popups, [])
        self.assertIn("2 uploads with nothing accepted", self.status())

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
        self.on_poll[1] = lambda: self.start("b" * 40)
        self.assertEqual(self.watch(path), "superseded")
        self.assertIn("bbbbbbb", self.status())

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

    def test_an_unknown_route_failure_pops_up(self):
        path = self.start()
        self.store.objects["users/_uploads/a.json.gz"] = (json.dumps({"status": "failed", "error": "no_runs"}), self.now)
        self.watch(path)
        self.assertEqual(len(self.popups), 1, self.popups)
        self.assertTrue(self.popups[0].endswith("\nroute unknown: no_runs"), self.popups[0])

    def test_a_result_with_no_note_yet_is_read_again(self):
        path = self.start()
        self.store.add("a", self.now, "site", status="done", added=1)
        note = next(k for k in self.store.objects if k.startswith("analytics/"))
        late = self.store.objects.pop(note)
        self.on_poll[1] = lambda: self.store.objects.__setitem__(note, late)
        self.watch(path)
        self.assertIsNotNone(self.state(path)["proof"]["site"]["first"])

    def test_a_save_that_windows_refuses_is_retried_and_one_that_fails_does_not_end_the_watch(self):
        path = self.start()
        real, calls = upload_watch.os.replace, []

        def busy(a, b):
            calls.append(1)
            if len(calls) < 3:
                raise PermissionError("in use")
            real(a, b)
        with patch("detach.os.replace", busy):
            upload_watch.save(path, self.state(path))
        self.assertEqual(len(calls), 3)
        real_save, failing = upload_watch.save, [True]

        def flaky(p, state):
            if failing and failing.pop():
                raise PermissionError("in use")
            real_save(p, state)
        self.proven_both()
        with patch.object(upload_watch, "save", flaky):
            self.assertEqual(self.watch(path), "proven")
        self.assertEqual(self.state(path)["finished"], "proven")

    def test_a_crash_pops_up_once_and_shows_in_status(self):
        path = self.start()

        def body(p, no_breakaway):
            raise KeyError("x")
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            rc = upload_watch.run_watch(path, body=body, popup=lambda t, x: self.popups.append(x),
                                        clock=lambda: self.now)
        self.assertEqual(rc, 1)
        self.assertEqual(self.popups, ["Uploads since the last release: the watch crashed (KeyError)."])
        self.assertIn("(crashed)", self.status())

    def test_an_unreadable_newest_state_never_shows_an_older_success(self):
        path = self.start()
        self.proven_both()
        self.watch(path)
        self.now += 600
        newest = self.start("b" * 40)
        for broken in ("", "{", '{"started": 1}'):
            newest.write_text(broken, encoding="utf-8")
            self.assertEqual(upload_watch.status_lines(self.folder, self.now),
                             [f"Upload watch: the latest state file could not be read ({newest.name})."])

    def test_a_refused_breakaway_is_said_and_recorded(self):
        calls = []

        def popen(args, **kw):
            calls.append((args, kw["creationflags"]))
            if len(calls) == 1:
                error = OSError("denied")
                error.winerror = 5
                raise error
        path = self.folder / "x.json"
        self.assertTrue(upload_watch.launch(path, self.folder / "x.log", python="venv-py", popen=popen))
        self.assertEqual(calls[1][0][0], "venv-py")
        self.assertEqual(calls[1][0][-1], "--no-breakaway")

        tries = []

        def other(args, **kw):
            tries.append(1)
            if len(tries) == 1:
                raise OSError("no such file")
        with self.assertRaises(OSError):
            upload_watch.launch(path, self.folder / "x.log", popen=other)
        self.assertEqual(len(tries), 1)
        line = upload_watch.start(SHA, self.folder, lambda p, log: True, lambda: self.now)
        self.assertIn("refused to let it break away", line)
        state = upload_watch.watches(self.folder)[-1]
        with contextlib.redirect_stdout(io.StringIO()):
            upload_watch.watch(state, self.store, json.loads, offset, lambda: {**STAMP, "commit": "c" * 40},
                               lambda t, x: None, lambda: self.now, self.sleep, no_breakaway=True)
        self.assertTrue(self.state(state)["no_breakaway"])

    def test_nothing_recorded(self):
        self.assertEqual(upload_watch.status_lines(self.folder), ["Upload watch: none recorded."])

    def test_the_watcher_runs_on_its_own_and_start_does_not_wait_for_it(self):
        script, path = self.folder / "stand_in.py", self.folder / "x.json"
        script.write_text("import sys, time\ntime.sleep(2)\nprint(sys.argv[1], 'ran')\n", encoding="utf-8")
        log, began = self.folder / "x.log", time.monotonic()
        upload_watch.launch(path, log, script, sys.executable)
        self.assertLess(time.monotonic() - began, 1.5)
        until = time.monotonic() + 30
        while "ran" not in log.read_text() and time.monotonic() < until:
            time.sleep(0.2)
        self.assertIn("watch ran", log.read_text())


if __name__ == "__main__":
    unittest.main()
