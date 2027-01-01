"""Start the daily data check after the numbers on stored runs change (a live rebuild or a patch).

It starts the Windows task "SlayMyStats daily data check" and does not wait for it. A start that fails only
warns: the change is already made, and the task still runs at its usual time."""
from __future__ import annotations

import os
import subprocess
import sys

TASK = "SlayMyStats daily data check"


def start(run=None) -> bool:
    """Never raises. False, with a warning, when the task could not be started."""
    if "PYTEST_CURRENT_TEST" in os.environ:   # set by pytest and inherited: a test never starts the real task
        return False
    try:
        done = (run or subprocess.run)(["schtasks", "/run", "/tn", TASK], capture_output=True, text=True,
                                       errors="replace", timeout=30)
        why = "" if done.returncode == 0 else (done.stderr or done.stdout or f"exit {done.returncode}").strip()
    except Exception as e:  # noqa: BLE001 - a deploy or patch that worked must not fail here
        why = f"{type(e).__name__}: {e}"
    if why:
        print(f'WARNING: the daily data check was NOT started ({why}). Start it by hand: schtasks /run /tn "{TASK}"',
              file=sys.stderr, flush=True)
        return False
    print("Started the daily data check.", flush=True)
    return True
