"""tools/preview.py: who owns the port, and the proof that the server serves the fresh build (fakes, no server).

    python tools/test_preview.py
"""
import gzip
import hashlib
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import preview  # noqa: E402


class FakeSystem:
    """listeners: {port: [pids]}, procs: {pid: (create_time, cmdline)}."""

    def __init__(self, listeners=None, procs=None):
        self.listeners, self.procs = listeners or {}, procs or {}

    def listening_pids(self, port):
        return list(self.listeners.get(port, []))

    def proc_info(self, pid):
        return self.procs.get(pid)


RECORD = {"pid": 100, "port": 8090, "create_time": "T1", "cmdline": "python serve_site.py"}


class Ownership(unittest.TestCase):
    def test_free_port_needs_nothing(self):
        self.assertEqual(preview.decide(FakeSystem(), 8090, None), {"stop": [], "refuse": None})

    def test_recorded_listener_is_restarted(self):
        s = FakeSystem({8090: [100]}, {100: ("T1", "python serve_site.py")})
        self.assertEqual(preview.decide(s, 8090, RECORD), {"stop": [100], "refuse": None})

    def test_reused_pid_is_not_ours(self):
        s = FakeSystem({8090: [100]}, {100: ("T2", "python -m http.server 8090")})
        d = preview.decide(s, 8090, RECORD)
        self.assertEqual(d["refuse"], (100, "python -m http.server 8090"))
        self.assertEqual(d["stop"], [])

    def test_foreign_listener_without_a_record_is_refused_with_its_command_line(self):
        s = FakeSystem({8090: [7]}, {7: ("T9", "python -m http.server 8090")})
        self.assertEqual(preview.decide(s, 8090, None)["refuse"], (7, "python -m http.server 8090"))

    def test_foreign_listener_with_unreadable_process_is_still_refused(self):
        d = preview.decide(FakeSystem({8090: [7]}), 8090, None)
        self.assertEqual(d["refuse"][0], 7)

    def test_recorded_server_on_another_port_is_stopped_first(self):
        s = FakeSystem({8090: [100]}, {100: ("T1", "python serve_site.py")})
        self.assertEqual(preview.decide(s, 8095, RECORD), {"stop": [100], "refuse": None})

    def test_recorded_server_on_another_port_that_died_is_ignored(self):
        self.assertEqual(preview.decide(FakeSystem(), 8095, RECORD), {"stop": [], "refuse": None})

    def test_recorded_pid_reused_on_another_port_is_not_stopped(self):
        s = FakeSystem({}, {100: ("T2", "something else")})
        self.assertEqual(preview.decide(s, 8095, RECORD), {"stop": [], "refuse": None})


def sha(b):
    return hashlib.sha256(b).hexdigest()


class Proof(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dist = Path(self.tmp.name)
        self.files = {"app.aaaaaaaaaa.js": b"app code", "dashboard.bbbbbbbbbb.css": b"css"}
        for name, data in self.files.items():
            (self.dist / name).write_bytes(data)
        self.manifest = {"app.js": "app.aaaaaaaaaa.js", "dashboard.css": "dashboard.bbbbbbbbbb.css"}
        self.served = dict(self.files)

    def tearDown(self):
        self.tmp.cleanup()

    def fetch(self, url_path):
        data = self.served.get(url_path.lstrip("/"))
        return (200, data) if data is not None else (404, b"")

    def page(self, app="app.aaaaaaaaaa.js", css="dashboard.bbbbbbbbbb.css"):
        return (f'<div class="site-links"></div><link href="/{css}">'
                f'<script>l("/{app}","script")</script>').encode()

    def prove(self, page, path="/"):
        return preview.prove(page, self.fetch, self.dist, self.manifest, path)

    def test_fresh_build_passes(self):
        self.assertEqual(self.prove(self.page()), ([], "app.aaaaaaaaaa.js"))

    def test_stale_name_in_the_page_fails(self):
        problems, _ = self.prove(self.page(app="app.0123456789.js"))
        self.assertTrue(any("app.0123456789.js" in p and "app.aaaaaaaaaa.js" in p for p in problems), problems)

    def test_every_reference_is_checked(self):
        page = self.page() + b'<link rel="preload" href="/app.0123456789.js">'
        self.assertTrue(self.prove(page)[0])

    def test_served_bytes_that_differ_from_dist_print_both_hashes(self):
        self.served["app.aaaaaaaaaa.js"] = b"old code under the new name"
        problems, _ = self.prove(self.page())
        text = "\n".join(problems)
        self.assertIn(sha(b"old code under the new name"), text)
        self.assertIn(sha(b"app code"), text)

    def test_missing_asset_fails(self):
        del self.served["dashboard.bbbbbbbbbb.css"]
        self.assertTrue(any("HTTP 404" in p for p in self.prove(self.page())[0]))

    def test_page_without_the_build_files_fails(self):
        self.assertTrue(self.prove(b'<div class="site-links"></div>')[0])

    def test_home_needs_its_marker(self):
        page = self.page().replace(b'<div class="site-links"></div>', b"")
        self.assertTrue(any("marker" in p for p in self.prove(page)[0]))

    def test_profile_route_needs_its_data(self):
        problems, _ = preview.prove(self.page(), self.fetch, self.dist, self.manifest, "/u/slug", lambda: False)
        self.assertTrue(any("profile" in p for p in problems))
        ok, _ = preview.prove(self.page(), self.fetch, self.dist, self.manifest, "/u/slug", lambda: True)
        self.assertEqual(ok, [])


class Inputs(unittest.TestCase):
    def test_copies_missing_refreshes_own_copy_and_keeps_a_changed_one(self):
        with tempfile.TemporaryDirectory() as t:
            main, root = Path(t) / "main", Path(t) / "wt"
            main.mkdir()
            root.mkdir()
            (main / "card_data.json").write_text("1")
            (main / "game_builds").mkdir()
            (main / "game_builds" / "v1.json").write_text("b1")
            rec = Path(t) / "borrowed.json"
            self.assertEqual(sorted(preview.sync_inputs(main, root, ["card_data.json"], rec)),
                             ["card_data.json", "game_builds/v1.json"])
            (main / "card_data.json").write_text("2")
            self.assertEqual(preview.sync_inputs(main, root, ["card_data.json"], rec), ["card_data.json"])
            self.assertEqual((root / "card_data.json").read_text(), "2")
            (root / "card_data.json").write_text("mine")   # edited here: not this tool's copy any more
            (main / "card_data.json").write_text("3")
            self.assertEqual(preview.sync_inputs(main, root, ["card_data.json"], rec), [])
            self.assertEqual((root / "card_data.json").read_text(), "mine")


class Args(unittest.TestCase):
    def test_parse(self):
        self.assertEqual(preview.parse([]), {"port": 8090, "path": "/", "stop": False})
        self.assertEqual(preview.parse(["--port", "8123", "--path", "/u/x"]), {"port": 8123, "path": "/u/x", "stop": False})
        self.assertTrue(preview.parse(["--stop"])["stop"])
        with self.assertRaises(preview.PreviewError):
            preview.parse(["--nope"])
        with self.assertRaises(preview.PreviewError):
            preview.parse(["--path", "u/x"])


if __name__ == "__main__":
    unittest.main()
