import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
LIVE = HERE / "ship_live.py"


class ShipLiveTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name)
        self.logs = self.dir / "logs"
        self.addCleanup(self._tmp.cleanup)

    def fake(self, body):
        p = self.dir / "fake_ship.py"
        p.write_text("import sys, time\n" + body)
        return p

    def args(self, script, *rest):
        return [sys.executable, str(LIVE), "--ship-script", str(script),
                "--log-dir", str(self.logs), *rest]

    def test_success(self):
        s = self.fake("print('noise line')\nprint('ship: pinned abc')\nprint('Deployed abc1234.')\n")
        r = subprocess.run(self.args(s, "gamma"), capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("ship: pinned abc", r.stdout)
        self.assertIn("Deployed abc1234.", r.stdout)
        self.assertNotIn("noise line", r.stdout)
        self.assertIn("ship_live: done, ship.py exit 0", r.stdout)
        self.assertTrue(r.stdout.startswith("ship_live: log "))
        logs = list(self.logs.glob("ship-live-gamma-*.log"))
        self.assertEqual(len(logs), 1)
        self.assertIn("noise line", logs[0].read_text())
        self.assertFalse(Path(str(logs[0]) + ".pid").exists())

    def test_failure_exit(self):
        s = self.fake("print('ship: boom')\nprint('Deploy failed')\nsys.exit(1)\n")
        r = subprocess.run(self.args(s, "gamma"), capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 1)
        self.assertIn("Deploy failed", r.stdout)
        self.assertIn("exit 1", r.stdout)

    def test_stuck_prompt_before_exit(self):
        s = self.fake("sys.stdout.write('Proceed? [y/N] '); sys.stdout.flush()\ntime.sleep(2)\n")
        p = subprocess.Popen(self.args(s, "gamma"), stdout=subprocess.PIPE, text=True)
        self.addCleanup(p.kill)
        out = []
        for line in p.stdout:
            out.append(line)
            if "STUCK" in line:
                self.assertIsNone(p.poll())
                break
        self.assertTrue(any("STUCK on a y/N prompt" in x for x in out))
        p.wait(timeout=20)

    def test_attach_dead_pid(self):
        log = self.dir / "x.log"
        log.write_text("noise\nship: refused, nothing pushed\n")
        Path(str(log) + ".pid").write_text("99999999")
        r = subprocess.run([sys.executable, str(LIVE), "--attach", str(log)],
                           capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 1)
        self.assertIn("ship: refused", r.stdout)
        self.assertIn("not running", r.stdout)
        log.write_text("ship: all good\nDeployed abc1234.\n")
        Path(str(log) + ".pid").unlink()
        r = subprocess.run([sys.executable, str(LIVE), "--attach", str(log)],
                           capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0)

    def test_attach_live_pid_ends_with_it(self):
        log = self.dir / "y.log"
        log.write_text("ship: start\nDeployed abc1234.\n")
        child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(3)"])
        self.addCleanup(child.kill)
        Path(str(log) + ".pid").write_text(str(child.pid))
        t0 = time.time()
        r = subprocess.run([sys.executable, str(LIVE), "--attach", str(log)],
                           capture_output=True, text=True, timeout=30)
        self.assertGreater(time.time() - t0, 1)
        self.assertIn("ship: start", r.stdout)
        self.assertIn("ship_live: done", r.stdout)
        self.assertEqual(r.returncode, 0)

    def test_attach_partial_log_is_not_success(self):
        log = self.dir / "z.log"
        for text in ("ship: pushing\n",
                     "Deployed abc1234.\nship: verifying that gamma shows what the release meant to change.\n"):
            log.write_text(text)
            child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(2)"])
            self.addCleanup(child.kill)
            Path(str(log) + ".pid").write_text(str(child.pid))
            r = subprocess.run([sys.executable, str(LIVE), "--attach", str(log)],
                               capture_output=True, text=True, timeout=30)
            self.assertEqual(r.returncode, 1, r.stdout)
            self.assertIn("run the ship command again", r.stdout)


if __name__ == "__main__":
    unittest.main()
