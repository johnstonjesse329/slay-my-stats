"""Guard: no tool launches a child with DETACHED_PROCESS (python -m unittest tools.test_no_detached_process).

A detached (console-less) parent makes its child get a brand-new console; with the venv's
python.exe launcher that shows as an empty visible window for the child's whole life.
Use CREATE_NO_WINDOW (0x08000000) instead.
"""
import re
import unittest
from pathlib import Path

TOOLS = Path(__file__).parent
# build_watch.py launches pythonw.exe (a GUI interpreter, no console), so detaching is fine there.
ALLOWED = {"build_watch.py"}
PATTERN = re.compile(r"DETACHED_PROCESS|0x0*8\b(?!\w)")


class NoDetachedProcessTests(unittest.TestCase):
    def test_no_detached_process_flag(self):
        bad = []
        for path in sorted(TOOLS.glob("*.py")):
            if path.name in ALLOWED or path.name == Path(__file__).name:
                continue
            for n, line in enumerate(path.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
                if PATTERN.search(line):
                    bad.append(f"{path.name}:{n}: {line.strip()}")
        self.assertEqual(bad, [], "DETACHED_PROCESS / 0x00000008 used as a creation flag. Use "
                         "CREATE_NO_WINDOW (0x08000000) instead: a console-less parent makes the "
                         "venv python.exe launcher's child open a visible console window.")


if __name__ == "__main__":
    unittest.main()
