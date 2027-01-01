r"""The push validation's two lanes, its progress lines and the side-effect-free --help.

    infra\.venv\Scripts\python.exe -m unittest infra.tests.test_deploy_lanes

Nothing here touches AWS, git or the network: lanes run small functions and `python -c` children.
"""
import contextlib
import io
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(REPO / "tools")]

import deploy  # noqa: E402
import ship  # noqa: E402
import bench_prepush  # noqa: E402


class FakeClock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now

    def advance(self, seconds):
        self.now += seconds


@contextlib.contextmanager
def captured():
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        yield out, err


class LaneRunner(unittest.TestCase):
    def test_lane_lines_are_prefixed_and_step_lines_are_not(self):
        def infra():
            print("Infra: diffing")
            deploy.step_event("cdk diff", "start")
            deploy.step_event("cdk diff", "end", "ok")

        def site():
            print("Site: building")
            print("partial", end="")   # no newline: written whole when the lane ends

        with captured() as (out, _):
            deploy.run_lanes({"infra": infra, "site": site})
        lines = out.getvalue().splitlines()
        self.assertIn("[infra] Infra: diffing", lines)
        self.assertIn("[site] Site: building", lines)
        self.assertIn("[site] partial", lines)
        self.assertIn("::step cdk_diff start", lines)          # at the start of the line, unprefixed
        self.assertIn("::step cdk_diff end ok", lines)
        self.assertFalse([l for l in lines if "::step" in l and not l.startswith("::step")])
        self.assertTrue(all(l.startswith(("[infra] ", "[site] ", "::step ")) for l in lines), lines)

    def test_streams_are_restored_and_other_threads_write_straight_through(self):
        before = sys.stdout
        seen = threading.Event()
        release = threading.Event()

        def lane():
            seen.set()
            release.wait(5)

        with captured() as (out, _):
            real = sys.stdout
            t = threading.Thread(target=lambda: deploy.run_lanes({"site": lane}))
            t.start()
            seen.wait(5)
            print("from the main thread")   # not a lane thread
            release.set()
            t.join()
            self.assertIs(sys.stdout, real)
        self.assertIn("from the main thread", out.getvalue().splitlines())
        self.assertNotIn("[site] from the main thread", out.getvalue())
        self.assertIsNot(before, None)

    def test_a_failing_lane_lets_the_other_finish_and_both_are_reported(self):
        finished = []

        def infra():
            raise deploy.DeployError("tests failed")

        def site():
            deploy.TIMINGS.__class__  # touch nothing shared
            threading.Event().wait(0.3)   # still running when the other lane has already failed
            finished.append("site")
            raise deploy.DeployError("ui check failed")

        with captured(), self.assertRaises(deploy.DeployError) as cm:
            deploy.run_lanes({"infra": infra, "site": site})
        self.assertEqual(finished, ["site"])
        self.assertIn("infra lane: tests failed", str(cm.exception))
        self.assertIn("site lane: ui check failed", str(cm.exception))

    def test_one_failure_alone_still_fails_and_the_other_lane_ran(self):
        ran = []
        with captured(), self.assertRaisesRegex(deploy.DeployError, "site lane: bad build"):
            deploy.run_lanes({"infra": lambda: ran.append("infra"),
                              "site": lambda: (_ for _ in ()).throw(deploy.DeployError("bad build"))})
        self.assertEqual(ran, ["infra"])

    def test_both_passing_returns_quietly(self):
        with captured():
            deploy.run_lanes({"infra": lambda: None, "site": lambda: None})

    def test_a_prompt_nobody_can_answer_is_reraised_after_the_other_lane_finishes(self):
        done = []
        with captured(), self.assertRaises(SystemExit) as cm:
            deploy.run_lanes({"infra": lambda: (_ for _ in ()).throw(SystemExit(2)),
                              "site": lambda: done.append(1)})
        self.assertEqual(cm.exception.code, 2)
        self.assertEqual(done, [1])

    def test_an_unexpected_error_is_raised_as_it_was_and_the_other_failure_is_named(self):
        with captured() as (_, err), self.assertRaises(KeyError):
            deploy.run_lanes({"infra": lambda: (_ for _ in ()).throw(KeyError("x")),
                              "site": lambda: (_ for _ in ()).throw(deploy.DeployError("ui failed"))})
        self.assertIn("Lane site failed too: ui failed", err.getvalue())

    def test_a_child_process_streams_through_the_prefix_in_a_lane(self):
        def lane():
            deploy.run([sys.executable, "-c", "print('child line')"], cwd=REPO)

        with captured() as (out, _):
            deploy.run_lanes({"site": lane})
        self.assertIn("[site] child line", out.getvalue().splitlines())

    def test_a_failing_child_raises_in_its_lane(self):
        with captured(), self.assertRaisesRegex(deploy.DeployError, "site lane: .* exited with 3"):
            deploy.run_lanes({"site": lambda: deploy.run([sys.executable, "-c", "raise SystemExit(3)"], cwd=REPO)})


class LaneSafety(unittest.TestCase):
    def test_stdout_and_stderr_share_one_lock(self):
        seen = []
        with captured():
            deploy.run_lanes({"site": lambda: seen.append((sys.stdout._lock, sys.stderr._lock))})
        self.assertIs(seen[0][0], seen[0][1])

    def test_every_failed_lane_is_printed_before_a_systemexit_is_raised(self):
        with captured() as (_, err), self.assertRaises(SystemExit):
            deploy.run_lanes({"infra": lambda: (_ for _ in ()).throw(deploy.DeployError("cdk said no")),
                              "site": lambda: (_ for _ in ()).throw(SystemExit(2))})
        self.assertIn("Lane infra failed too: cdk said no", err.getvalue())

    def test_ctrl_c_kills_the_running_commands_and_waits_for_the_lanes(self):
        started = threading.Event()
        order = []

        def lane():
            try:
                deploy.run([sys.executable, "-c", "import time; print('up', flush=True); time.sleep(60)"], cwd=REPO)
            except deploy.DeployError:
                order.append("lane ended")

        real_join = deploy._join_all

        def interrupt(threads):
            deadline = threading.Event()
            for _ in range(100):   # until the child is running
                with deploy._children_lock:
                    if deploy._children:
                        break
                deadline.wait(0.1)
            deploy._join_all = real_join
            raise KeyboardInterrupt

        with captured(), mock.patch.object(deploy, "_join_all", interrupt):
            with self.assertRaises(KeyboardInterrupt):
                deploy.run_lanes({"site": lane})
            order.append("raised")
        self.assertEqual(order, ["lane ended", "raised"])   # the lane had stopped before the interrupt propagated
        self.assertEqual(deploy._children, set())
        self.assertFalse(deploy.CANCEL.is_set())


class TimingsThreads(unittest.TestCase):
    def test_steps_from_two_threads_all_land_and_nothing_stays_active(self):
        clock = FakeClock()
        t = deploy.Timings(clock=clock)

        def work(lane):
            for i in range(50):
                with t.step(f"{lane} {i}"):
                    pass
                t.add(f"{lane} job {i}", 0.5, within=f"{lane} {i}")
                t.skipped(f"{lane} skip {i}")

        with captured() as (out, _):
            threads = [threading.Thread(target=work, args=(n,)) for n in ("a", "b")]
            for th in threads:
                th.start()
            for th in threads:
                th.join()
        self.assertEqual(len(t.rows), 2 * 50 * 3)
        self.assertEqual(t.active, [])
        self.assertIsNone(t.failed_step())
        self.assertEqual(len(t.record("gamma", None, "x")["steps"]), 300)
        self.assertEqual(len([l for l in out.getvalue().splitlines() if l.startswith("::step ")]), 200)

    def test_concurrent_steps_are_both_active_until_they_end(self):
        t = deploy.Timings(clock=FakeClock())
        with captured():
            with t.step("ingest tests"):
                with t.step("art check"):
                    self.assertEqual(t.active, ["ingest tests", "art check"])
                self.assertEqual(t.active, ["ingest tests"])
        self.assertEqual(t.active, [])

    def test_a_failed_step_in_one_lane_is_the_failed_step(self):
        t = deploy.Timings(clock=FakeClock())
        with captured(), self.assertRaises(ValueError):
            with t.step("cdk diff"):
                raise ValueError("boom")
        self.assertEqual(t.failed_step(), "cdk diff")


class PhaseLines(unittest.TestCase):
    def test_every_step_edge_says_the_elapsed_time(self):
        clock = FakeClock()
        t = deploy.Timings(clock=clock)
        clock.advance(2)
        with captured() as (out, _):
            with t.step("export"):
                clock.advance(63)
            with self.assertRaises(RuntimeError), t.step("page check"):
                raise RuntimeError
        lines = out.getvalue().splitlines()
        self.assertIn("phase export start, elapsed 0:02", lines)
        self.assertIn("phase export end ok, elapsed 1:05", lines)
        self.assertIn("phase page check end failed, elapsed 1:05", lines)
        self.assertIn("::step export start", lines)    # the line ship.py reads is still there, unchanged
        self.assertIn("::step page_check end failed", lines)

    def test_ui_job_durations_are_rows_inside_the_ui_step(self):
        t = deploy.Timings(clock=FakeClock())
        t.add("ui check overflow@1280x720", 41.2, within="ui checks", status="failed", note="FAILED")
        rec = t.record("gamma", "a" * 40, "validation")
        row = rec["steps"][0]
        self.assertEqual((row["step"], row["within"], row["seconds"], row["status"]),
                         ("ui check overflow@1280x720", "ui checks", 41.2, "failed"))


class FiveMinuteMark(unittest.TestCase):
    def test_says_once_at_five_minutes_what_is_still_running(self):
        clock = FakeClock()
        t = deploy.Timings(clock=clock)
        mark = deploy.FiveMinuteMark(t)
        with captured() as (out, _):
            with t.step("ui checks"), t.step("cdk diff"):
                clock.advance(299)
                self.assertFalse(mark.check())
                clock.advance(1)
                self.assertTrue(mark.check())
                clock.advance(60)
                mark.check()   # one shot
        lines = [l for l in out.getvalue().splitlines() if "-minute mark" in l]
        self.assertEqual(lines, ["5-minute mark: running ui checks, cdk diff, elapsed 5:00"])

    def test_a_deploy_that_finished_before_the_mark_says_nothing(self):
        clock = FakeClock()
        t = deploy.Timings(clock=clock)
        mark = deploy.FiveMinuteMark(t)
        with captured() as (out, _):
            clock.advance(120)
            mark.check()
        self.assertEqual(out.getvalue(), "")

    def test_the_line_is_one_write_ending_in_a_newline(self):
        clock = FakeClock()
        t = deploy.Timings(clock=clock)
        clock.advance(300)
        writes = []

        class Spy:
            def write(self, text):
                writes.append(text)

            def flush(self):
                pass

        with mock.patch.object(sys, "stdout", Spy()):
            deploy.FiveMinuteMark(t).check()
        self.assertEqual(len(writes), 1)
        self.assertTrue(writes[0].endswith("\n"))

    def test_between_steps_is_said_too(self):
        clock = FakeClock()
        t = deploy.Timings(clock=clock)
        mark = deploy.FiveMinuteMark(t)
        clock.advance(400)
        with captured() as (out, _):
            mark.check()
        self.assertIn("5-minute mark: running no step (between steps), elapsed 5:00", out.getvalue())

    def test_the_watcher_thread_stops_cleanly(self):
        mark = deploy.FiveMinuteMark(deploy.Timings(clock=FakeClock()), poll=0.01)
        mark.start()
        mark.stop()


class HelpAndUsage(unittest.TestCase):
    def test_help_prints_the_docstring_and_touches_nothing(self):
        with tempfile.TemporaryDirectory() as tmp:   # a cwd that is no checkout: any git or lock lookup would show
            for flag in ("--help", "-h"):
                r = subprocess.run([sys.executable, str(REPO / "tools" / "deploy.py"), flag], cwd=tmp,
                                   capture_output=True, text=True, encoding="utf-8", errors="replace", stdin=subprocess.DEVNULL, timeout=60)
                self.assertEqual(r.returncode, 0, r.stderr)
                self.assertIn("The push only VALIDATES", r.stdout)
                self.assertNotIn("Deploying", r.stdout + r.stderr)
                self.assertEqual(r.stderr, "")

    def test_help_wins_over_other_flags(self):
        with tempfile.TemporaryDirectory() as tmp:
            r = subprocess.run([sys.executable, str(REPO / "tools" / "deploy.py"), "--stage", "prod", "--help"], cwd=tmp,
                               capture_output=True, text=True, encoding="utf-8", errors="replace", stdin=subprocess.DEVNULL, timeout=60)
        self.assertEqual(r.returncode, 0)
        self.assertIn("The push only VALIDATES", r.stdout)

    def test_the_ship_command_is_written_once(self):
        self.assertEqual(ship.SHIP_USAGE, "python tools/golive.py <branch>")
        r = subprocess.run([sys.executable, str(REPO / "tools" / "ship.py"), "--help"], capture_output=True, text=True,
                           encoding="utf-8", errors="replace", stdin=subprocess.DEVNULL, timeout=60)
        self.assertEqual(r.returncode, 0)
        self.assertIn("use: " + ship.SHIP_USAGE, r.stdout)


class BenchOutput(unittest.TestCase):
    def test_a_sparkle_line_does_not_crash_a_cp1252_console(self):
        raw = io.BytesIO()
        console = io.TextIOWrapper(raw, encoding="cp1252", errors="strict", write_through=True)
        log = io.StringIO()
        bench_prepush.pump(iter(["Stack \u2728 diff\n", "plain\n"]), log, console)
        self.assertIn("Stack \u2728 diff", log.getvalue())      # the log keeps the real text
        self.assertEqual(raw.getvalue().decode("cp1252").splitlines()[1], "plain")
        self.assertIn(b"Stack ", raw.getvalue())

    def test_kill_tree_ends_a_running_child(self):
        p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
        bench_prepush.kill_tree(p)
        self.assertIsNotNone(p.wait(10))


class OnlyProdStage(unittest.TestCase):
    REFUSED = (["--stage=gamma"], ["--stage", "gamma"], ["--stag=gamma"], ["--st", "gamma"], ["--s=gamma"],
               ["--stage=prod", "--stage=gamma"], ["--stage="], ["--stage"], ["gamma"], ["-stage", "gamma"],
               ["--stages", "gamma"], ["--stage", "prod", "gamma"], ["--ref=" + "a" * 40],
               ["--allow-rebuild=why"], ["--ref", "a" * 40, "gamma"])

    def test_every_other_stage_is_refused_before_anything_runs(self):
        for argv in self.REFUSED:
            for extra in ([], ["--live-check"], ["--break-lock"], ["--feedback-table"], ["--edge-alarms"], ["--preflight"]):
                reached = mock.Mock(side_effect=AssertionError(f"ran past the refusal: {argv + extra}"))
                names = ("main_checkout", "lock_status", "live_check", "preflight", "deploy_lock")
                with mock.patch.multiple(deploy, **{n: reached for n in names}), \
                        mock.patch.object(sys, "argv", ["deploy.py", *argv, *extra]), \
                        mock.patch.object(sys, "stdout", io.StringIO()), mock.patch.object(sys, "stderr", io.StringIO()):
                    sys.stdout.reconfigure = lambda **kw: None
                    self.assertEqual(deploy.main(), 1, argv + extra)
                    self.assertIn("--stage takes only prod", sys.stderr.getvalue())
                reached.assert_not_called()

    def test_prod_spellings_and_golives_calls_are_accepted(self):
        for argv in ([], ["--live-check"], ["--stage=prod"], ["--stage", "prod", "--ref", "a" * 40, "--rollback"],
                     ["--stage", "prod", "--ref", "a" * 40, "--shipped", "--allow-unfinished-rebuild"],
                     ["--pre-push", "origin", "https://github.com/example/repo.git"],
                     ["--allow-rebuild", "a new parser"], ["--allow-rebuild", "--shipped"], ["--reheader"]):
            self.assertEqual(deploy.use_stage(["deploy.py", *argv]), "prod", argv)


if __name__ == "__main__":
    unittest.main()
