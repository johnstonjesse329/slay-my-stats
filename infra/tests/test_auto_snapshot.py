"""tools/auto_snapshot.py (the build watch taking the data-only snapshot itself) with fakes for the
subprocesses, the process list and Steam's appmanifest; plus the game_version.json writer in the stack's
local bundling. Nothing here touches the real install, snapshots, state or AWS.

    infra\\.venv\\Scripts\\python.exe -m unittest infra/tests/test_auto_snapshot.py
"""
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

REPO = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(REPO / "tools"), str(REPO / "infra")]

import auto_snapshot as asn  # noqa: E402
import build_watch as bw  # noqa: E402

V = "v0.116.0"
SETTLED = {"StateFlags": 4, "TargetBuildID": 0, "buildid": 27301894}


def full_snapshot(version, art_from="v0.100.0"):
    cat = {"cardData": {"A": {"pool": "x"}}, "relicData": {"R": {}}, "potionData": {"P": {}}}
    return {"build": version, "art": False,
            "provenance": {"gameVersion": version, "buildCommit": None, "buildDate": None}, "catalog": cat}


class Fixture(unittest.TestCase):
    def setUp(self):
        self._t = tempfile.TemporaryDirectory()
        self.addCleanup(self._t.cleanup)
        self.tmp = Path(self._t.name)
        self.root = self.tmp / "repo"
        (self.root / "game_builds").mkdir(parents=True)
        # a snapshot with art to borrow art from (data_only_problems wants one)
        (self.root / "game_builds" / "v0.100.0.json").write_text(json.dumps(
            {"build": "v0.100.0", "art": True, "provenance": {"gameVersion": "v0.100.0", "buildCommit": "old"},
             "catalog": {"cardData": {"A": {}}}}), encoding="utf-8")
        self.game = self.tmp / "game"
        (self.game / bw.DATA_DIR).mkdir(parents=True)
        self.write_game("aaa")
        self.p = bw.Paths(self.root, self.root, self.tmp / "arch")
        self.state = bw.load_state(self.p)
        self.info = bw.read_release_info(self.game)
        self.calls = []
        self.clock = [1000.0]

    def write_game(self, commit, pck=b"pck"):
        (self.game / "release_info.json").write_text(json.dumps(
            {"version": V, "commit": commit, "date": "d", "branch": V}), encoding="utf-8")
        (self.game / "G.pck").write_bytes(pck)
        (self.game / bw.DATA_DIR / "sts2.dll").write_bytes(b"dll")

    def runner(self, fail_at=None, change_build=False):
        """Fake subprocess runner: the refresh makes nothing; the snapshot step writes the file as the real
        data_only_snapshot.py would."""
        def run(cmd, cwd, timeout):
            self.calls.append((Path(cmd[1]).name, timeout, cwd))
            name = Path(cmd[1]).name
            if fail_at == name:
                return SimpleNamespace(returncode=1, stdout="boom", stderr="")
            if fail_at == "timeout" and name == "refresh_game_data.py":
                raise subprocess.TimeoutExpired(cmd, timeout)
            if name == "data_only_snapshot.py":
                (self.root / "game_builds" / f"{V}.json").write_text(json.dumps(full_snapshot(V)), encoding="utf-8")
            if change_build and name == "refresh_game_data.py":
                self.write_game("bbb")
            return SimpleNamespace(returncode=0, stdout="ok", stderr="")
        return run

    def go(self, **kw):
        alerts = kw.pop("alerts", [])
        kw.setdefault("running", lambda: False)
        kw.setdefault("steam", lambda: dict(SETTLED))
        kw.setdefault("runner", self.runner())
        kw.setdefault("now", lambda: self.clock[0])
        res = asn.attempt(bw, self.p, self.state, self.game, self.info, alerts, **kw)
        return res, alerts


class Attempt(Fixture):
    def test_success_runs_both_commands_in_order_and_alerts_once(self):
        res, alerts = self.go()
        self.assertEqual(res, "taken")
        self.assertEqual([c[0] for c in self.calls], ["refresh_game_data.py", "data_only_snapshot.py"])
        self.assertEqual([c[1] for c in self.calls], [40 * 60, 5 * 60])
        self.assertEqual(len(alerts), 1)
        self.assertTrue(alerts[0].startswith(f"SNAPSHOT TAKEN {V} (commit aaa): data-only, not shipped"))
        self.assertEqual(bw.classify(self.info, bw.snapshot_identities(self.p, self.state)), "covered")
        self.assertTrue((self.p.dir / f"auto_snapshot_{V}.log").exists())
        self.assertFalse((self.p.dir / "auto_snapshot.lock").exists())

    def test_scripts_come_from_the_modules_tools_not_the_data_root(self):
        seen = []

        def run(cmd, cwd, timeout):
            seen.append((Path(cmd[1]), Path(cwd)))
            if Path(cmd[1]).name == "data_only_snapshot.py":
                self.assertEqual(Path(cmd[4]), self.root)      # written to the data root
                (self.root / "game_builds" / f"{V}.json").write_text(json.dumps(full_snapshot(V)), encoding="utf-8")
            return SimpleNamespace(returncode=0, stdout="", stderr="")
        self.assertEqual(self.go(runner=run)[0], "taken")
        self.assertEqual(len(seen), 2)
        for script, cwd in seen:
            self.assertEqual(script.parent, Path(asn.__file__).resolve().parent)
            self.assertNotIn(self.root.resolve(), script.resolve().parents)
            self.assertNotIn(self.root.resolve(), [cwd.resolve(), *cwd.resolve().parents])

    def test_skipped_when_game_running(self):
        res, alerts = self.go(running=lambda: True)
        self.assertEqual(res, "skipped:game is running")
        self.assertEqual((self.calls, alerts), ([], []))
        self.assertIn("running", self.state["auto_snapshot"][bw.identity(self.info)]["skipped"])

    def test_skipped_when_steam_not_settled(self):
        for st in ({"StateFlags": 1026, "TargetBuildID": 0, "buildid": 1}, {"StateFlags": 4, "TargetBuildID": 2, "buildid": 1}, {}):
            res, alerts = self.go(steam=lambda st=st: st)
            self.assertTrue(res.startswith("skipped:Steam"), res)
        self.assertEqual((self.calls, alerts), ([], []))

    def test_build_changed_mid_run_is_a_failure_and_leaves_no_snapshot(self):
        res, alerts = self.go(runner=self.runner(change_build=True))
        self.assertEqual(res, "failed")
        self.assertFalse((self.root / "game_builds" / f"{V}.json").exists())
        self.assertEqual(alerts, [])
        self.assertIn("changed", self.state["auto_snapshot"][bw.identity(self.info)]["reason"])

    def test_pck_changing_with_same_release_info_is_caught(self):
        calls = iter([{"a": 1}, {"a": 2}])
        res, _ = self.go(fingerprinter=lambda: next(calls))
        self.assertEqual(res, "failed")
        self.assertFalse((self.root / "game_builds" / f"{V}.json").exists())

    def test_never_overwrites_an_existing_snapshot(self):
        f = self.root / "game_builds" / f"{V}.json"
        f.write_text('{"keep": 1}', encoding="utf-8")
        res, _ = self.go()
        self.assertTrue(res.startswith("skipped:"), res)
        self.assertEqual(self.calls, [])
        self.assertEqual(f.read_text(encoding="utf-8"), '{"keep": 1}')

    def test_snapshot_appearing_during_the_refresh_is_not_replaced(self):
        f = self.root / "game_builds" / f"{V}.json"

        def run(cmd, cwd, timeout):
            self.calls.append(Path(cmd[1]).name)
            f.write_text('{"keep": 1}', encoding="utf-8")
            return SimpleNamespace(returncode=0, stdout="", stderr="")
        res, _ = self.go(runner=run)
        self.assertEqual(res, "failed")
        self.assertEqual(self.calls, ["refresh_game_data.py"])
        self.assertEqual(f.read_text(encoding="utf-8"), '{"keep": 1}')

    def test_backoff_and_alert_after_three_failures(self):
        bad = self.runner(fail_at="refresh_game_data.py")
        res, alerts = self.go(runner=bad)
        self.assertEqual(res, "failed")
        n = len(self.calls)
        res, _ = self.go(runner=bad)                                  # inside the 6 hours: no new attempt
        self.assertEqual(res, "skipped:waiting 6 hours after a failed attempt")
        self.assertEqual(len(self.calls), n)
        self.clock[0] += 6 * 3600 + 1
        self.assertEqual(self.go(runner=bad)[0], "failed")
        self.clock[0] += 6 * 3600 + 1
        res, alerts = self.go(runner=bad)
        self.assertEqual(res, "given-up")
        self.assertEqual(len(alerts), 1)
        self.assertIn(f"SNAPSHOT FAILED {V} 3 times", alerts[0])
        self.clock[0] += 24 * 3600
        again = []
        res, _ = self.go(runner=bad, alerts=again)                     # stopped: no attempt, no second alert
        self.assertTrue(res.startswith("skipped:gave up"))
        self.assertEqual(again, [])
        self.assertEqual(len(self.calls), 3)
        # --retry-snapshot starts over
        res, _ = self.go(runner=self.runner(), retry=True)
        self.assertEqual(res, "taken")

    def test_a_new_build_starts_with_a_clean_record(self):
        self.go(runner=self.runner(fail_at="timeout"))
        self.assertEqual(len(self.state["auto_snapshot"]), 1)
        self.write_game("ccc")
        self.info = bw.read_release_info(self.game)
        self.clock[0] += 10
        self.assertEqual(self.go()[0], "taken")

    def test_timeout_is_a_failure(self):
        self.assertEqual(self.go(runner=self.runner(fail_at="timeout"))[0], "failed")

    def test_a_bad_snapshot_fails_verification_and_is_removed(self):
        def run(cmd, cwd, timeout):
            if Path(cmd[1]).name == "data_only_snapshot.py":
                (self.root / "game_builds" / f"{V}.json").write_text(json.dumps(
                    {"build": V, "provenance": {"gameVersion": V}, "catalog": {}}), encoding="utf-8")
            return SimpleNamespace(returncode=0, stdout="", stderr="")
        self.assertEqual(self.go(runner=run)[0], "failed")
        self.assertFalse((self.root / "game_builds" / f"{V}.json").exists())

    def test_lock_blocks_a_second_run_and_a_stale_lock_is_taken_over(self):
        lock = self.p.dir / "auto_snapshot.lock"
        self.p.dir.mkdir(parents=True)
        lock.write_text(json.dumps({"pid": 4242, "started": self.clock[0]}), encoding="utf-8")
        res, _ = self.go(alive=lambda pid: True)
        self.assertEqual(res, "skipped:another auto-snapshot is running")
        self.assertEqual(self.calls, [])
        res, _ = self.go(alive=lambda pid: False)                      # its process is gone
        self.assertEqual(res, "taken")

    def test_steam_state_reads_the_appmanifest(self):
        steam = self.tmp / "steamapps"
        game = steam / "common" / "Slay the Spire 2"
        game.mkdir(parents=True)
        (steam / f"appmanifest_{bw.APP_ID}.acf").write_text(
            '"AppState"\n{\n\t"StateFlags"\t\t"4"\n\t"buildid"\t\t"27301894"\n\t"TargetBuildID"\t\t"0"\n\t"BytesToDownload"\t\t"917872"\n\t"BytesToStage"\t\t"2015676"\n}\n', encoding="utf-8")
        st = asn.steam_update_state(game, bw.APP_ID)
        self.assertEqual(st, {"StateFlags": 4, "TargetBuildID": 0, "buildid": 27301894})   # stale BytesToDownload ignored
        self.assertTrue(asn.steam_settled(st))
        for bad in ({"StateFlags": 1026, "TargetBuildID": 0, "buildid": 27301894},
                    {"StateFlags": 4, "TargetBuildID": 27301895, "buildid": 27301894}, {"StateFlags": 4}):
            self.assertFalse(asn.steam_settled(bad), bad)
        self.assertTrue(asn.steam_settled({"StateFlags": 4, "TargetBuildID": 27301894, "buildid": 27301894}))
        self.assertEqual(asn.steam_update_state(self.tmp / "nowhere" / "x" / "y", bw.APP_ID), {})


class Hook(Fixture):
    def test_check_installed_calls_auto_after_the_alert_and_off_switch_skips_it(self):
        seen = []
        auto = lambda p, st, game, info, alerts: seen.append(info["version"]) or "taken"  # noqa: E731
        alerts = []
        code, _ = bw.check_installed(self.p, self.state, self.game, alerts, do_mod_check=lambda g: {
            "ok": True, "build": "pass", "patches": "pass", "errors": []}, auto=auto,
            archiver=lambda game, info, p: self.tmp / "arch" / "x")
        self.assertEqual((code, seen), (2, [V]))
        self.assertEqual(self.state["seen"][bw.identity(self.info)]["auto_snapshot"], "taken")
        seen.clear()
        argv = ["--game", str(self.game), "--archive-root", str(self.tmp / "a2"), "--no-auto-snapshot",
                "--no-popup"]
        with mock.patch.object(bw, "_default_auto", side_effect=AssertionError("must not be built")):
            bw.main(argv, root=self.root, data_root=self.root, do_mod_check=lambda g: {
                "ok": True, "build": "pass", "patches": "pass", "errors": []}, scan=lambda s: (True, ""),
                    archiver=lambda game, info, p: self.tmp / "arch" / "x")


class GameVersionWriter(unittest.TestCase):
    def test_game_version_json_lists_snapshots_and_newest(self):
        from slay_my_stats import slay_my_stats_stack as stack
        with tempfile.TemporaryDirectory() as t:
            t = Path(t)
            (t / "game_builds").mkdir()
            for v in ("v0.9.0", "v0.115.0", "v0.100.0"):
                (t / "game_builds" / f"{v}.json").write_text("{}", encoding="utf-8")
            (t / "data_provenance.json").write_text(json.dumps({"gameVersion": "v0.100.0"}), encoding="utf-8")
            out = t / "out"
            out.mkdir()
            gone = t / "missing"
            with mock.patch.object(stack, "PROVENANCE", t / "data_provenance.json"), \
                    mock.patch.object(stack, "INGEST_DIR", t / "noingest"), \
                    mock.patch.object(stack, "INGEST_COPIED_REQUIRED", ()), \
                    mock.patch.object(stack, "INGEST_COPIED_OPTIONAL", ()), \
                    mock.patch.object(stack, "INGEST_COPIED_TOOLS", ()), \
                    mock.patch.object(stack, "CARD_DATA", gone), mock.patch.object(stack, "RELIC_DATA", gone), \
                    mock.patch.object(stack, "POWER_DATA", gone):
                self.assertTrue(stack._CopyIngestSources().try_bundle(str(out)))
            got = json.loads((out / "game_version.json").read_text(encoding="utf-8"))
            self.assertEqual(got, {"gameVersion": "v0.100.0",
                                   "snapshots": ["v0.9.0", "v0.100.0", "v0.115.0"], "newest": "v0.115.0"})
            (t / "game_builds" / "v0.115.0.json").unlink()
            for f in (t / "game_builds").glob("*.json"):
                f.unlink()
            (t / "data_provenance.json").unlink()
            with mock.patch.object(stack, "PROVENANCE", t / "data_provenance.json"), \
                    mock.patch.object(stack, "INGEST_DIR", t / "noingest"), \
                    mock.patch.object(stack, "INGEST_COPIED_REQUIRED", ()), \
                    mock.patch.object(stack, "INGEST_COPIED_OPTIONAL", ()), \
                    mock.patch.object(stack, "INGEST_COPIED_TOOLS", ()), \
                    mock.patch.object(stack, "CARD_DATA", gone), mock.patch.object(stack, "RELIC_DATA", gone), \
                    mock.patch.object(stack, "POWER_DATA", gone):
                stack._CopyIngestSources().try_bundle(str(out))
            got = json.loads((out / "game_version.json").read_text(encoding="utf-8"))
            self.assertEqual(got, {"gameVersion": None, "snapshots": [], "newest": None})


if __name__ == "__main__":
    unittest.main()
