"""tools/auto_queue.py (the build watch opening and queuing the data branch after a snapshot), the refresh
worktree cleanup in tools/auto_snapshot.py, and the --dry-run / --out-root modes. Real git in temp repos
(a bare "origin" and a clone); the card_versions generator and release.py ready are fakes.

    infra\\.venv\\Scripts\\python.exe -m unittest infra/tests/test_auto_queue.py
"""
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from io import StringIO
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

REPO = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(REPO / "tools"), str(REPO / "infra"), str(REPO / "infra" / "tests")]

import auto_queue as aq  # noqa: E402
import auto_snapshot as asn  # noqa: E402
import build_watch as bw  # noqa: E402
from test_auto_snapshot import Fixture, V  # noqa: E402

PREV = "v0.100.0"


def git(cwd, *args):
    r = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, encoding="utf-8")
    assert r.returncode == 0, (args, r.stderr)
    return r.stdout.strip()


def snap(cards):
    return json.dumps({"build": "x", "art": True, "provenance": {"buildCommit": "c"},
                       "catalog": {"cardData": {i: {"name": n} for i, n in cards.items()}}})


class QueueFixture(unittest.TestCase):
    def setUp(self):
        self._t = tempfile.TemporaryDirectory()
        self.addCleanup(self._t.cleanup)
        self.tmp = Path(self._t.name)
        self.origin = self.tmp / "origin.git"
        git(self.tmp, "init", "--bare", "-b", "gamma", str(self.origin))
        seed = self.tmp / "seed"
        git(self.tmp, "clone", str(self.origin), str(seed))
        for k, v in (("user.name", "t"), ("user.email", "t@example.com")):
            git(seed, "config", k, v)
        (seed / "card_versions.json").write_text("{}\n", encoding="utf-8")
        (seed / "card_versions_changes.json").write_text('{"changes": {}}\n', encoding="utf-8")
        (seed / ".gitignore").write_text("game_builds/\nlocal_data/\n", encoding="utf-8")
        git(seed, "add", "-A")
        git(seed, "commit", "-m", "seed")
        git(seed, "push", "origin", "gamma")
        self.root = self.tmp / "repo"
        git(self.tmp, "clone", "-b", "gamma", str(self.origin), str(self.root))
        for k, v in (("user.name", "t"), ("user.email", "t@example.com")):
            git(self.root, "config", k, v)
        gbd = self.root / "game_builds"
        gbd.mkdir()
        (gbd / f"{PREV}.json").write_text(snap({"CARD.A": "Alpha"}), encoding="utf-8")
        (gbd / f"{V}.json").write_text(snap({"CARD.A": "Alpha", "CARD.B": "Beta"}), encoding="utf-8")
        self.p = bw.Paths(self.root, self.root, self.tmp / "arch")
        self.state = bw.load_state(self.p)
        self.info = {"version": V, "commit": "c"}
        self.state["auto_snapshot"] = {bw.identity(self.info): {"fails": 0, "taken": "2026-01-01T00:00:00Z"}}
        self.calls, self.queue_set, self.write = [], set(), True
        self.stray = False

    def runner(self, fail=None):
        def run(cmd, cwd, timeout):
            if cmd[0] == "git":
                if fail and fail in cmd:
                    return SimpleNamespace(returncode=1, stdout="", stderr=f"{fail} refused")
                return aq._run(cmd, cwd, timeout)
            self.calls.append((Path(cmd[1]).name, cmd[2:], Path(cwd)))
            if Path(cmd[1]).name == "release.py":
                if fail == "ready":
                    return SimpleNamespace(returncode=1, stdout="", stderr="refused")
                self.queue_set.add(cmd[3])
            return SimpleNamespace(returncode=0, stdout="", stderr="")
        return run

    def generate(self, wt, snap_root, runner):
        if self.write:
            (wt / "card_versions.json").write_text('{\n "CARD.A": "%s"\n}\n' % V, encoding="utf-8")
            (wt / "card_versions_changes.json").write_text(json.dumps(
                {"changes": {"CARD.A": [{"build": V, "source": "diff"}]}}, indent=1) + "\n", encoding="utf-8")
        if self.stray:
            (wt / "stray.txt").write_text("x", encoding="utf-8")
            (wt / "tools").mkdir(exist_ok=True)
            (wt / "tools" / "other.py").write_text("x", encoding="utf-8")

    def go(self, fail=None, alerts=None, generate=None):
        alerts = [] if alerts is None else alerts
        res = aq.reconcile(bw, self.p, self.state, self.info, alerts, runner=self.runner(fail),
                           queued=lambda repo, b: b in self.queue_set, generate=generate or self.generate)
        return res, alerts

    @property
    def wt(self):
        return self.tmp / f"smst-wt-data-{V}"

    def branches(self, where):
        return git(where, "branch", "--list", f"data-{V}")


class Reconcile(QueueFixture):
    def test_tracked_change_commits_pushes_and_readies_once_then_is_a_noop(self):
        res, alerts = self.go()
        self.assertEqual(res, "queued")
        ready = [c for c in self.calls if c[0] == "release.py"]
        self.assertEqual(len(ready), 1)
        self.assertEqual(ready[0][1][:3], ["ready", f"data-{V}", "--summary"])
        self.assertEqual(ready[0][1][3], f"Game data snapshot {V} (1 cards changed, 1 new): card_versions refreshed")
        self.assertEqual(ready[0][2], self.wt)                               # run from the worktree
        self.assertTrue(git(self.origin, "rev-parse", "--verify", f"refs/heads/data-{V}"))
        msg = git(self.root, "log", "-1", "--format=%B", f"data-{V}")
        self.assertTrue(msg.rstrip().endswith("Co-Authored-By: Claude Sonnet 5.5 <noreply@anthropic.com>"))  # secrets-ok
        self.assertIn("Changed: Alpha", msg)
        self.assertIn("New: Beta", msg)
        self.assertEqual(git(self.root, "show", "--name-only", "--format=", f"data-{V}").split(),
                         ["card_versions.json", "card_versions_changes.json"])
        self.assertEqual(len(alerts), 1)
        self.assertFalse(self.wt.exists())                                   # worktree removed
        self.calls.clear()
        res2, alerts2 = self.go()
        self.assertEqual((res2, self.calls, alerts2), ("done:queued", [], []))
        # a fresh state (state file lost): the branch is on origin and queued -> still nothing
        self.state = bw.load_state(bw.Paths(self.root, self.root, self.tmp / "other"))
        self.state["auto_snapshot"] = {bw.identity(self.info): {"fails": 0, "taken": "2026-01-01T00:00:00Z"}}
        self.assertEqual(self.go()[0], "exists")
        self.assertEqual(self.calls, [])

    def test_no_tracked_change_alerts_only_and_makes_no_branch(self):
        self.write = False
        res, alerts = self.go()
        self.assertEqual(res, "no-change")
        self.assertEqual(alerts, [f"snapshot {V} taken; card_versions unchanged, so no data branch was needed"])
        self.assertEqual([c for c in self.calls if c[0] == "release.py"], [])
        self.assertEqual(self.branches(self.root), "")
        self.assertEqual(git(self.root, "ls-remote", "--heads", "origin", f"data-{V}"), "")
        self.assertFalse(self.wt.exists())
        self.assertEqual(self.go()[0], "done:no-change")

    def test_allowlist_staging_excludes_stray_files(self):
        self.stray = True
        self.assertEqual(self.go()[0], "queued")
        files = git(self.root, "show", "--name-only", "--format=", f"data-{V}").split()
        self.assertEqual(sorted(files), ["card_versions.json", "card_versions_changes.json"])

    def test_push_failure_is_retried_next_run_on_the_same_branch(self):
        res, _ = self.go(fail="push")
        self.assertEqual(res, "failed")
        self.assertEqual([c for c in self.calls if c[0] == "release.py"], [])
        self.assertFalse(self.wt.exists())                                   # cleaned up on failure too
        tip = git(self.root, "rev-parse", f"data-{V}")                       # the commit is kept for the retry
        res, _ = self.go()
        self.assertEqual(res, "queued")
        self.assertEqual(git(self.root, "rev-parse", f"data-{V}"), tip)      # reused, not redone
        self.assertEqual(len([c for c in self.calls if c[0] == "release.py"]), 1)

    def test_ready_failure_after_the_push_is_retried_with_ready_only(self):
        self.assertEqual(self.go(fail="ready")[0], "failed")
        self.assertTrue(git(self.root, "ls-remote", "--heads", "origin", f"data-{V}"))
        self.assertEqual(self.go()[0], "queued")
        self.assertEqual(len([c for c in self.calls if c[0] == "release.py"]), 2)
        self.assertEqual(self.state["auto_queue"][V]["done"], "queued")

    def test_generator_failure_cleans_up_and_alerts_once_after_three(self):
        def boom(wt, root, runner):
            raise aq.QueueError("generator exited 1")
        alerts = []
        self.assertEqual(self.go(generate=boom, alerts=alerts)[0], "failed")
        self.assertFalse(self.wt.exists())
        self.assertEqual(self.branches(self.root), "")                       # empty branch removed
        self.assertEqual(self.go(generate=boom, alerts=alerts)[0], "failed")
        self.assertEqual(alerts, [])
        self.assertEqual(self.go(generate=boom, alerts=alerts)[0], "given-up")
        self.assertEqual(len(alerts), 1)
        self.assertIn(f"data-{V} NOT QUEUED after 3 tries", alerts[0])
        self.assertTrue(self.state["auto_queue"][V]["given_up"])
        fetches = []
        run = self.runner()
        def counting(cmd, cwd, timeout):
            fetches.append(cmd)
            return run(cmd, cwd, timeout)
        res = aq.reconcile(bw, self.p, self.state, self.info, alerts, runner=counting,
                           queued=lambda r, b: False, generate=boom)
        self.assertEqual((res, fetches), ("given-up", []))                   # stopped: no hourly fetch, no 2nd alert
        self.assertEqual(len(alerts), 1)
        res = aq.reconcile(bw, self.p, self.state, self.info, alerts, runner=self.runner(),
                           queued=lambda r, b: b in self.queue_set, generate=self.generate, retry=True)
        self.assertEqual(res, "queued")                                      # --retry-snapshot recovers

    def test_missing_snapshot_file_fails_before_any_git_call(self):
        (self.root / "game_builds" / f"{V}.json").unlink()
        seen = []
        res = aq.reconcile(bw, self.p, self.state, self.info, [], runner=lambda *a: seen.append(a),
                           queued=lambda r, b: False, generate=self.generate)
        self.assertEqual((res, seen), ("failed", []))

    def test_already_covered_build_is_never_queued(self):
        self.state["auto_snapshot"] = {}                                     # covered at install: no "taken" record
        seen = []
        res = aq.reconcile(bw, self.p, self.state, self.info, [], runner=lambda *a: seen.append(a),
                           queued=lambda r, b: False, generate=self.generate)
        self.assertEqual((res, seen, self.state.get("auto_queue")), ("not-taken", [], None))
        self.assertEqual(self.branches(self.root), "")
        self.assertFalse(self.wt.exists())
        self.assertEqual(git(self.root, "ls-remote", "--heads", "origin", f"data-{V}"), "")

    def test_branch_already_on_origin_is_left_alone(self):
        git(self.root, "push", "origin", f"origin/gamma:refs/heads/data-{V}")
        self.assertEqual(self.go()[0], "exists")
        self.assertEqual(self.calls, [])

    @unittest.skipUnless(sys.platform == "win32", "junctions are a Windows thing")
    def test_remove_worktree_unlinks_junctions_without_touching_the_target(self):
        git(self.root, "worktree", "add", "-b", "tmpb", str(self.wt), "origin/gamma")
        target = self.tmp / "precious"
        target.mkdir()
        (target / "keep.txt").write_text("keep", encoding="utf-8")
        subprocess.run(["cmd", "/c", "mklink", "/J", str(self.wt / "art"), str(target)], check=True,
                       capture_output=True)
        self.assertTrue(aq.remove_worktree(self.root, self.wt, "tmpb"))
        self.assertFalse(self.wt.exists())
        self.assertEqual((target / "keep.txt").read_text(encoding="utf-8"), "keep")
        self.assertEqual(self.branches(self.root), "")


class KillTree(unittest.TestCase):
    def test_timeout_kills_the_child_and_its_grandchild(self):
        with tempfile.TemporaryDirectory() as d:
            pidfile = Path(d) / "grandchild.pid"
            child = ("import subprocess, sys, time\n"
                     f"g = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(120)'])\n"
                     f"open({str(pidfile)!r}, 'w').write(str(g.pid))\n"
                     "time.sleep(120)\n")
            script = Path(d) / "child.py"
            script.write_text(child, encoding="utf-8")
            with self.assertRaises(subprocess.TimeoutExpired):
                aq._run([sys.executable, str(script)], d, 5)
            gpid = int(pidfile.read_text())
            time.sleep(1)
            self.assertFalse(bw.pid_alive(gpid), "grandchild survived the timeout")

    def test_normal_run_returns_output_and_code(self):
        r = aq._run([sys.executable, "-c", "import sys; print('hi'); sys.exit(3)"], None, 60)
        self.assertEqual((r.returncode, r.stdout.strip()), (3, "hi"))


class Hook(QueueFixture):
    def test_covered_build_reconciles_and_a_taken_snapshot_queues(self):
        seen = []
        queue = lambda p, st, info, alerts: seen.append(info["version"]) or "queued"  # noqa: E731
        game = self.tmp / "game"
        (game / bw.DATA_DIR).mkdir(parents=True)
        (game / "release_info.json").write_text(json.dumps({"version": V, "commit": "c", "date": "d"}), encoding="utf-8")
        code, _ = bw.check_installed(self.p, self.state, game, [], queue=queue)
        self.assertEqual((code, seen), (0, [V]))
        self.assertEqual(self.state["seen"][bw.identity(bw.read_release_info(game))]["auto_queue"], "queued")


class RefreshCleanup(Fixture):
    """The refresh worktree and branch auto_snapshot opens are removed again, whatever happens."""

    def setUp(self):
        super().setUp()
        git(self.root, "init", "-b", "gamma")
        for k, v in (("user.name", "t"), ("user.email", "t@example.com")):
            git(self.root, "config", k, v)
        (self.root / "README").write_text("x", encoding="utf-8")
        git(self.root, "add", "README")
        git(self.root, "commit", "-m", "seed")
        self.branch, self.wt = f"refresh-{V}", self.tmp / f"smst-wt-refresh-{V}"

    def refresh_runner(self, mode):
        def run(cmd, cwd, timeout):
            name = Path(cmd[1]).name
            if name == "refresh_game_data.py":
                git(self.root, "worktree", "add", "-b", self.branch, str(self.wt), "HEAD")
                self.assertTrue(self.wt.exists())
                if mode == "fail":
                    return SimpleNamespace(returncode=1, stdout="", stderr="boom")
                if mode == "timeout":
                    raise subprocess.TimeoutExpired(cmd, timeout)
                if mode == "interrupt":
                    raise KeyboardInterrupt
            if name == "game_builds.py":
                out = Path(cmd[cmd.index("--out") + 1]) if "--out" in cmd else self.root
                (out / "game_builds").mkdir(parents=True, exist_ok=True)
                (out / "game_builds" / f"{V}.json").write_text(json.dumps(
                    {"build": V, "art": False, "provenance": {"gameVersion": V, "buildCommit": None, "buildDate": None},
                     "catalog": {"cardData": {"A": {"pool": "x"}}, "relicData": {"R": {}}, "potionData": {"P": {}}}}),
                    encoding="utf-8")
            return SimpleNamespace(returncode=0, stdout="", stderr="")
        return run

    def gone(self):
        self.assertFalse(self.wt.exists())
        self.assertEqual(git(self.root, "branch", "--list", self.branch), "")

    def test_failed_timed_out_and_interrupted_refresh_clean_up(self):
        for mode in ("fail", "timeout"):
            self.clock[0] += 7 * 3600
            self.assertEqual(self.go(runner=self.refresh_runner(mode))[0], "failed", mode)
            self.gone()
        self.clock[0] += 7 * 3600
        with self.assertRaises(KeyboardInterrupt):
            self.go(runner=self.refresh_runner("interrupt"))
        self.gone()

    def test_success_cleans_up_and_a_leftover_branch_gets_a_new_name(self):
        self.assertEqual(self.go(runner=self.refresh_runner("ok"))[0], "taken")
        self.gone()
        git(self.root, "branch", self.branch)                               # cleanup once failed: branch left over
        self.assertEqual(asn.worktree_branch(V, self.root), f"{self.branch}-2")

    def test_out_root_writes_only_the_scratch_snapshot(self):
        scratch = self.tmp / "scratch"
        res, alerts = self.go(runner=self.refresh_runner("ok"), out_root=scratch)
        self.assertEqual(res, "taken-in-scratch")
        self.assertTrue((scratch / "game_builds" / f"{V}.json").exists())
        self.assertFalse((self.root / "game_builds" / f"{V}.json").exists())
        self.assertEqual(alerts, [])
        self.gone()


class DryRun(Fixture):
    def tree(self):
        return sorted(str(p.relative_to(self.tmp)) for p in self.tmp.rglob("*"))

    def run_dry(self):
        before, out = self.tree(), StringIO()
        with mock.patch("sys.stdout", out):
            code = bw.main(["--dry-run", "--game", str(self.game), "--archive-root", str(self.tmp / "arch")],
                           root=self.root, data_root=self.root)
        self.assertEqual(self.tree(), before)                               # not one file written
        return code, out.getvalue()

    def test_new_build_prints_the_plan_and_writes_nothing(self):
        code, text = self.run_dry()
        self.assertEqual(code, 0)
        self.assertIn(f"installed {V}", text)
        self.assertIn("new", text)
        self.assertIn("would archive", text)
        self.assertIn("nothing was written", text)

    def test_covered_build_reports_the_release_prep_plan(self):
        (self.root / "game_builds" / f"{V}.json").write_text(json.dumps({"build": V, "art": False,
            "provenance": {"gameVersion": V, "buildCommit": "aaa"}, "catalog": {}}), encoding="utf-8")
        code, text = self.run_dry()
        self.assertIn("covered", text)
        self.assertIn("release prep: the watch did not take the snapshot", text)
        self.assertIn("nothing to queue", text)

    def test_plan_reports_a_running_game(self):
        lines = asn.plan(bw, self.p, self.state, self.game, self.info, running=lambda: True)
        self.assertEqual(lines, ["auto-snapshot: would skip, the game is running"])


if __name__ == "__main__":
    unittest.main()
