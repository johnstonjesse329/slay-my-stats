"""tools/build_watch.py: the state machine (no change, new build, change during the copy, collision, lock),
the prod log parsing, and that nothing is written outside the watch's own folders.

    infra\\.venv\\Scripts\\python.exe -m unittest infra/tests/test_build_watch.py
"""
import json
import os
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(REPO / "tools")]

import build_watch as bw  # noqa: E402

OK_MOD = {"ok": True, "build": "pass", "patches": "pass", "errors": []}

# ---- isolation guard: a test run must never touch the real state, lock, archive, policy or desktop ----
_GUARD_TMP = None
_REAL = {}
SHOWN = []                                   # popups the stub "showed"; tests assert on injected notifiers


def _real_files():
    out = [bw.ROOT / "local_data" / "build_watch" / n for n in ("state.json", "alerts.log", "lock", "popup_errors.log")]
    out += [bw.DEFAULT_DATA_ROOT / "local_data" / "build_watch" / n for n in ("state.json", "alerts.log", "lock")]
    return out


def _fingerprint():
    fp = {}
    for f in _real_files():
        try:
            st = f.stat()
            fp[str(f)] = (st.st_mtime_ns, st.st_size)
        except OSError:
            fp[str(f)] = None
    a = Path(bw.DEFAULT_ARCHIVE) if _REAL.get("archive") is None else Path(_REAL["archive"])
    try:
        fp["archive"] = sorted(x.name for x in a.iterdir())
    except OSError:
        fp["archive"] = None
    return fp


def setUpModule():
    global _GUARD_TMP
    _REAL["archive"] = bw.DEFAULT_ARCHIVE
    _REAL["fp"] = _fingerprint()
    _GUARD_TMP = tempfile.TemporaryDirectory()
    g = Path(_GUARD_TMP.name)
    (g / "policy.json").write_text(json.dumps({"beta": [], "mappings": {}}), encoding="utf-8")
    _REAL["saved"] = (bw.DEFAULT_DATA_ROOT, bw.DEFAULT_ARCHIVE, bw.show_popup, bw.game_builds.POLICY,
                      dict(os.environ))
    # anything a test forgets to pass explicitly lands in the temp folder (or fails), never in the real one
    bw.DEFAULT_DATA_ROOT = g / "no-data-root"
    bw.DEFAULT_ARCHIVE = str(g / "no-archive")
    bw.game_builds.POLICY = g / "policy.json"
    bw.show_popup = lambda title, text: SHOWN.append((title, text))
    _REAL["auto"] = bw._default_auto
    bw._default_auto = lambda retry=False: None      # the real snapshot attempt never runs in these tests
    for k in ("SMS_DATA_ROOT", "SMS_BUILD_ARCHIVE"):
        os.environ.pop(k, None)


def tearDownModule():
    bw.DEFAULT_DATA_ROOT, bw.DEFAULT_ARCHIVE, bw.show_popup, bw.game_builds.POLICY, env = _REAL["saved"]
    bw._default_auto = _REAL["auto"]
    os.environ.clear()
    os.environ.update(env)
    after = _fingerprint()
    _GUARD_TMP.cleanup()
    if after != _REAL["fp"]:
        raise AssertionError(f"the tests touched the real build-watch state, lock or archive: {_REAL['fp']} -> {after}")


def make_game(base: Path, version="v0.115.0", commit="aaa", date="2026-12-10T00:00:00+00:00"):
    g = base / "game"
    (g / bw.DATA_DIR).mkdir(parents=True, exist_ok=True)
    (g / "release_info.json").write_text(json.dumps({"version": version, "commit": commit, "date": date,
                                                     "branch": version}), encoding="utf-8")
    (g / "SlayTheSpire2.pck").write_bytes(b"pck" * 1000)
    for n in bw.ARCHIVE_DATA_FILES:
        (g / bw.DATA_DIR / n).write_bytes(n.encode())
    return g


def make_snapshot(root: Path, version, commit="aaa", date="2026-12-10T00:00:00+00:00"):
    d = root / "game_builds"
    d.mkdir(exist_ok=True)
    (d / f"{version}.json").write_text(json.dumps(
        {"provenance": {"gameVersion": version, "buildCommit": commit, "buildDate": date}}), encoding="utf-8")


class Base(unittest.TestCase):
    def setUp(self):
        self._t = tempfile.TemporaryDirectory()
        self.addCleanup(self._t.cleanup)
        self.tmp = Path(self._t.name)
        self.root = self.tmp / "repo"
        self.root.mkdir()
        make_snapshot(self.root, "v0.100.0", commit="old")   # the watch refuses to run with no snapshots at all
        self.arch = self.tmp / "archive"
        self.game = make_game(self.tmp)
        self.mod_calls = 0

    def mod(self, game):
        self.mod_calls += 1
        return OK_MOD

    def run_main(self, *extra, game=None, archiver=bw.archive_build, mod=None):
        argv = ["--game", str(game or self.game), "--archive-root", str(self.arch), *extra]
        return bw.main(argv, root=self.root, data_root=self.root, do_mod_check=mod or self.mod, archiver=archiver,
                       scan=lambda st: (True, "ok"))

    def state(self):
        return json.loads((self.root / "local_data" / "build_watch" / "state.json").read_text(encoding="utf-8"))


class StateMachine(Base):
    def test_covered_build_is_silent_and_records_check(self):
        make_snapshot(self.root, "v0.115.0")
        self.assertEqual(self.run_main(), 0)
        self.assertEqual(self.mod_calls, 0)
        self.assertFalse(self.arch.exists())
        self.assertIsNotNone(self.state()["last_ok"])
        self.assertFalse((self.root / "local_data" / "build_watch" / "alerts.log").exists())

    def test_new_build_archives_checks_mod_and_alerts_once(self):
        self.assertEqual(self.run_main(), 2)
        d = self.arch / "v0.115.0-aaa"
        man = json.loads((d / "manifest.json").read_text(encoding="utf-8"))
        self.assertIn("SlayTheSpire2.pck", man["files"])
        self.assertIn(f"{bw.DATA_DIR}/sts2.dll", man["files"])
        self.assertEqual(self.mod_calls, 1)
        log = (self.root / "local_data" / "build_watch" / "alerts.log").read_text(encoding="utf-8")
        self.assertEqual(len(log.strip().splitlines()), 1)
        self.assertIn("NEW BUILD v0.115.0", log)
        # the next hour: still action needed, but no second alert line and no second archive/mod check
        self.assertEqual(self.run_main(), 2)
        self.assertEqual(len((self.root / "local_data" / "build_watch" / "alerts.log").read_text().splitlines()), 1)
        self.assertEqual(self.mod_calls, 1)

    def test_broken_mod_changes_the_action_and_alerts_again(self):
        self.assertEqual(self.run_main(mod=lambda g: {"ok": False, "build": "fail", "patches": None,
                                                      "errors": ["X.cs(1,1): error CS1061"]}), 2)
        log = (self.root / "local_data" / "build_watch" / "alerts.log").read_text(encoding="utf-8")
        self.assertIn("mod BROKEN", log)
        self.assertIn("CS1061", log)

    def test_snapshot_appearing_resolves(self):
        self.assertEqual(self.run_main(), 2)
        make_snapshot(self.root, "v0.115.0")
        self.assertEqual(self.run_main(), 0)
        self.assertNotIn("build:v0.115.0", self.state()["alerted"])

    def test_change_during_copy_discards_and_retries(self):
        def racing(game, info, p):
            real = bw.copy_hashed
            def copy(src, dst, chunk=0):
                h = real(src, dst)
                if src.name == "SlayTheSpire2.pck":    # Steam updates the game right after the pck copy
                    (game / "release_info.json").write_text(json.dumps(
                        {"version": "v0.115.1", "commit": "bbb", "date": "x"}), encoding="utf-8")
                return h
            bw.copy_hashed = copy
            try:
                return bw.archive_build(game, info, p)
            finally:
                bw.copy_hashed = real
        self.assertEqual(self.run_main(archiver=racing), 1)
        self.assertFalse((self.arch / "v0.115.0-aaa").exists())
        self.assertEqual(self.mod_calls, 0)
        # next hour the game is stable at the new build: archived under its own name
        self.assertEqual(self.run_main(), 2)
        self.assertTrue((self.arch / "v0.115.1-bbb" / "manifest.json").exists())

    def test_interrupted_copy_without_manifest_is_redone(self):
        stale = self.arch / "v0.115.0-aaa"
        stale.mkdir(parents=True)
        (stale / "SlayTheSpire2.pck").write_bytes(b"half")
        self.assertEqual(self.run_main(), 2)
        self.assertTrue((stale / "manifest.json").exists())
        self.assertEqual((stale / "SlayTheSpire2.pck").stat().st_size, 3000)

    def test_collision_is_flagged_not_archived(self):
        make_snapshot(self.root, "v0.115.0", commit="zzz")
        self.assertEqual(self.run_main(), 2)
        log = (self.root / "local_data" / "build_watch" / "alerts.log").read_text(encoding="utf-8")
        self.assertIn("COLLISION", log)
        self.assertFalse(self.arch.exists())

    def test_from_folder_archives_and_prints_game_flag(self):
        depot = make_game(self.tmp / "depot", version="v0.113.1", commit="ccc")
        make_snapshot(self.root, "v0.115.0")
        import io, contextlib
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            code = bw.main(["--from", str(depot), "--archive-root", str(self.arch)], root=self.root,
                           data_root=self.root, do_mod_check=self.mod, archiver=bw.archive_build)
        self.assertEqual(code, 0)
        self.assertEqual(self.mod_calls, 0)
        self.assertTrue((self.arch / "v0.113.1-ccc" / "manifest.json").exists())
        self.assertIn(f'--game "{depot}"', buf.getvalue())
        self.assertTrue((depot / "release_info.json").exists())     # the source is untouched

    def test_archive_failure_alerts_after_three_tries(self):
        def boom(game, info, p):
            raise bw.ArchiveError("disk")
        for _ in range(bw.RETRY_ALERT_AFTER):
            self.assertEqual(self.run_main(archiver=boom), 1)
        log = (self.root / "local_data" / "build_watch" / "alerts.log").read_text(encoding="utf-8")
        self.assertIn("ARCHIVE FAILED", log)

    def test_only_watch_folders_are_written(self):
        self.run_main()
        for p in self.root.rglob("*"):
            rel = p.relative_to(self.root).parts
            if len(rel) < 2 or rel[0] == "game_builds":   # the input snapshot, not written by the watch
                continue
            self.assertEqual(rel[:2], ("local_data", "build_watch"), p)


class LockTests(unittest.TestCase):
    def setUp(self):
        self._t = tempfile.TemporaryDirectory()
        self.addCleanup(self._t.cleanup)
        self.path = Path(self._t.name) / "lock"

    def test_second_holder_is_refused_then_allowed_after_release(self):
        a, b = bw.Lock(self.path), bw.Lock(self.path)
        self.assertTrue(a.acquire())
        self.assertFalse(b.acquire())
        a.release()
        self.assertTrue(b.acquire())
        b.release()

    def test_dead_pid_and_old_lock_are_stale(self):
        self.path.write_text(json.dumps({"pid": 99999999, "started": 1e12}), encoding="utf-8")
        self.assertTrue(bw.Lock(self.path, alive=lambda p: False).acquire())
        self.path.write_text(json.dumps({"pid": os.getpid(), "started": 0}), encoding="utf-8")
        self.assertTrue(bw.Lock(self.path, now=lambda: bw.LOCK_MAX_AGE + 5).acquire())

    def test_real_pid_check(self):
        self.assertTrue(bw.pid_alive(os.getpid()))
        self.assertFalse(bw.pid_alive(99999999))

    def test_main_skips_when_locked(self):
        with tempfile.TemporaryDirectory() as t:
            root = Path(t)
            lock = bw.Lock(bw.Paths(root).lock)
            self.assertTrue(lock.acquire())
            self.assertEqual(bw.main(["--game", t], root=root, data_root=root), 0)
            lock.release()


class DataRoot(Base):
    def test_snapshots_come_from_the_data_root_not_the_checkout(self):
        data = self.tmp / "data"
        data.mkdir()
        make_snapshot(data, "v0.115.0")
        argv = ["--game", str(self.game), "--archive-root", str(self.arch), "--data-root", str(data),
                "--state-dir", str(self.tmp / "st")]
        self.assertEqual(bw.main(argv, root=self.root, do_mod_check=self.mod), 0)
        self.assertTrue((self.tmp / "st" / "state.json").exists())
        self.assertFalse((self.root / "local_data").exists())

    def test_env_data_root(self):
        data = self.tmp / "data"
        data.mkdir()
        make_snapshot(data, "v0.115.0")
        os.environ["SMS_DATA_ROOT"] = str(data)
        self.addCleanup(os.environ.pop, "SMS_DATA_ROOT", None)
        self.assertEqual(self.run_main("--state-dir", str(self.tmp / "st")), 0)

    def test_no_snapshots_fails_loudly_and_reports_no_new_build(self):
        import io, contextlib
        empty = self.tmp / "empty"
        for setup in (empty.mkdir, (empty / "game_builds").mkdir):
            setup()
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                self.assertEqual(self.run_main("--data-root", str(empty)), 1)
            self.assertIn("check failed: no game-data snapshots under", buf.getvalue())
            self.assertNotIn("NEW BUILD", buf.getvalue())
        st = self.root / "local_data" / "build_watch" / "state.json"   # only the popup-dedupe key may be written
        self.assertEqual(json.loads(st.read_text(encoding="utf-8"))["seen"] if st.exists() else {}, {})


LINES = [
    '{"held": 3, "steamId": "76561198000001234", "ids": ["BUILD.v0.113.1"]}',  # secrets-ok
    '2026-12-11T10:00:00 abc INFO {"held": 2, "steamId": "76561198000005678", "ids": ["CARD.MOD-X", "BUILD.v0.113.1", "BUILD.v0.116.0"]}',  # secrets-ok
    '{"held": 4, "steamId": "76561198000001234", "ids": ["CARD.MOD-Y"]}',  # secrets-ok
    '{"held": 0, "steamId": "1", "ids": ["BUILD.v0.9.9"]}',
    'not json {', '{"nope": 1}',
]


class ProdScan(unittest.TestCase):
    def test_parse(self):
        r = bw.parse_held_events(LINES)
        self.assertEqual(sorted(r), ["v0.113.1", "v0.116.0"])
        self.assertEqual(r["v0.113.1"]["players"], {"1234": 3, "5678": 2})
        self.assertEqual(r["v0.113.1"]["uploads"], 2)
        self.assertFalse(r["v0.113.1"]["exact"])
        self.assertNotIn("7656119800000", json.dumps(r))  # secrets-ok

    def test_scan_accumulates_and_first_window_is_seven_days(self):
        st = {"prod": {"last_scan": None, "builds": {}}}
        now = datetime(2026, 12, 12, 12, 0, tzinfo=timezone.utc)
        seen = []
        ok, _ = bw.prod_scan(st, fetch=lambda a, b: seen.append((a, b)) or LINES[:1], now=now)
        self.assertTrue(ok)
        self.assertEqual((seen[0][1] - seen[0][0]) // 86_400_000, 7)
        self.assertEqual(st["prod"]["last_scan"], "2026-12-12T12:00:00Z")
        later = datetime(2026, 12, 12, 13, 0, tzinfo=timezone.utc)
        bw.prod_scan(st, fetch=lambda a, b: seen.append((a, b)) or LINES[:1], now=later)
        self.assertEqual((seen[1][1] - seen[1][0]), 3_600_000)           # since the last scan
        self.assertEqual(st["prod"]["builds"]["v0.113.1"]["runs"], 6)

    def test_failed_scan_is_not_zero_and_keeps_last_scan(self):
        st = {"prod": {"last_scan": "2026-12-12T10:00:00Z", "builds": {}}}
        def boom(a, b):
            raise RuntimeError("no credentials")
        ok, msg = bw.prod_scan(st, fetch=boom)
        self.assertFalse(ok)
        self.assertIn("prod scan failed", msg)
        self.assertEqual(st["prod"]["last_scan"], "2026-12-12T10:00:00Z")

    def test_uncovered_and_resolved(self):
        st = {"prod": {"builds": {"v0.113.1": {}, "v0.115.0": {}, "v0.112.0": {}}}, "alerted": {"held:v0.113.1": "x"}}
        un = bw.uncovered_held(st, {"v0.115.0": {}}, {"mappings": {"v0.112.0": "v0.111.0"}})
        self.assertEqual(list(un), ["v0.113.1"])
        self.assertTrue(bw.resolve(st, "v0.113.1"))
        self.assertNotIn("v0.113.1", st["prod"]["builds"])
        self.assertNotIn("held:v0.113.1", st["alerted"])

    def test_main_prod_alerts_once_and_failed_scan_exit_code(self):
        with tempfile.TemporaryDirectory() as t:
            root, game = Path(t) / "r", make_game(Path(t))
            root.mkdir()
            make_snapshot(root, "v0.115.0")
            (root / "tools").mkdir()
            (root / "tools" / "game_builds_policy.json").write_text(
                json.dumps({"beta": [], "mappings": {}}), encoding="utf-8")   # not the real policy's mappings
            def scan(st):
                bw.merge_prod(st["prod"], bw.parse_held_events(LINES[:1]), "2026-12-12T12:00:00Z")
                return True, "ok"
            args = ["--prod", "--game", str(game), "--archive-root", str(Path(t) / "a")]
            self.assertEqual(bw.main(args, root=root, data_root=root, scan=scan), 2)
            self.assertEqual(bw.main(args, root=root, data_root=root, scan=scan), 2)
            log = (root / "local_data" / "build_watch" / "alerts.log").read_text(encoding="utf-8")
            self.assertEqual(log.count("HELD ON PROD v0.113.1"), 1)
            self.assertIn("..1234", log)
            bw.main(["--resolved", "v0.113.1", "--archive-root", str(Path(t) / "a")], root=root, data_root=root)
            self.assertEqual(bw.main(args, root=root, data_root=root, scan=lambda st: (False, "prod scan failed (x)")), 1)


class Popups(Base):
    def run_t(self, *extra, game=None, scan=None):
        got = []
        argv = ["--game", str(game or self.game), "--archive-root", str(self.arch), *extra]
        code = bw.main(argv, root=self.root, data_root=self.root, do_mod_check=self.mod,
                       scan=scan or (lambda st: (True, "ok")), notifier=lambda t, x: got.append((t, x)))
        return code, got

    def test_new_build_popups_once_with_title_and_alert_line(self):
        code, got = self.run_t()
        self.assertEqual(code, 2)
        self.assertEqual(len(got), 1)
        self.assertEqual(got[0][0], "Slay My Stats build watch")
        self.assertIn("NEW BUILD v0.115.0", got[0][1])
        self.assertIn("mod OK", got[0][1])
        code, got = self.run_t()                       # same build, same action: silent
        self.assertEqual((code, got), (2, []))

    def test_covered_build_is_silent(self):
        make_snapshot(self.root, "v0.115.0")
        self.assertEqual(self.run_t(), (0, []))

    def test_no_popup_flag(self):
        code, got = self.run_t("--no-popup")
        self.assertEqual((code, got), (2, []))

    def test_failed_check_popups_once_and_passing_clears(self):
        missing = self.tmp / "nope"
        code, got = self.run_t(game=missing)
        self.assertEqual((code, len(got)), (1, 1))
        self.assertIn("not found", got[0][1])
        self.assertEqual(self.run_t(game=missing)[1], [])       # same failure: once
        make_snapshot(self.root, "v0.115.0")
        self.assertEqual(self.run_t(), (0, []))                  # passes, clears
        self.assertEqual(len(self.run_t(game=missing)[1]), 1)    # a new failure popups again

    def test_popup_failure_keeps_exit_code_and_is_logged(self):
        def boom(t, x):
            raise OSError("no desktop")
        code = bw.main(["--game", str(self.game), "--archive-root", str(self.arch)], root=self.root,
                       data_root=self.root, do_mod_check=self.mod, scan=lambda st: (True, "ok"), notifier=boom)
        self.assertEqual(code, 2)
        log = (self.root / "local_data" / "build_watch" / "popup_errors.log").read_text(encoding="utf-8")
        self.assertIn("no desktop", log)

    def test_default_notifier_is_the_guarded_stub(self):
        SHOWN.clear()
        self.run_main()
        self.assertEqual(len(SHOWN), 1)                          # went to the stub, not the desktop

    def test_old_toast_names_still_work(self):
        self.assertEqual(self.run_t("--no-toast"), (2, []))

    def test_several_alerts_one_window(self):
        got = []
        bw.notify_all(bw.Paths(self.root), ["a", "b"], lambda t, x: got.append(x))
        self.assertEqual(got, ["a\nb"])

    def test_icon_and_wrap(self):
        self.assertEqual(bw.popup_icon("NEW BUILD x; mod OK (z)"), bw.MB_ICONINFORMATION)
        self.assertEqual(bw.popup_icon("NEW BUILD x; mod BROKEN"), bw.MB_ICONWARNING)
        self.assertEqual(bw.popup_icon("COLLISION x"), bw.MB_ICONWARNING)
        self.assertTrue(all(len(l) <= bw.POPUP_WIDTH for l in bw.wrap_popup("word " * 80).splitlines()))

    def test_test_popup_flag(self):
        got = []
        self.assertEqual(bw.main(["--test-popup"], root=self.root, notifier=lambda t, x: got.append(t)), 0)
        self.assertEqual(got, ["Slay My Stats build watch"])


if __name__ == "__main__":
    unittest.main()
