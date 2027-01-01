"""Parallel test runner: one pytest process per test file, bounded in time.

Discovers infra/tests/test_*.py, tools/test_*.py and tools/power_curve/test_*.py
(tools/browser_checks is excluded by its own conftest), runs each file in its own
pytest process on a thread pool, and prints a table of results. Counts come from
each process's JUnit XML, never from parsing text.

Time limits: every file has a cap and the whole run has a wall-clock deadline
(--deadline, default 900 s). A full run can outlast a ten-minute foreground command, so run it in the
background. The cap is 3x the file's recorded seconds in the timings file, at least 240 s and at most 600 s
(240 s with no usable time: none, 0 or capped); every shard uses its file's cap; --cap N applies N to every
file. A file that ran well over its recorded time for this run's load prints "!! SLOW", a warning that leaves
the exit code alone. Load is the median of actual/recorded over the unsharded files calibrated "alone" at 5 s or more (never
below 1); with fewer than three such files nothing is called slow and one line says so. The warning needs
over 2x recorded x load and at least 20 s above it. A sharded file is judged by its longest shard against that shard's planned time. On
either limit the whole process tree is killed and the file is reported TIMEOUT
(or NOT RUN if it never started). Every file or shard that did not run is listed
by name, and any such file makes the exit code non-zero: a run that hit the
deadline is never green. A preflight line estimates the wall time (the longer of
the longest shard and total/workers) and warns above 60% of the deadline.

Sharding: tools/test_timings.json maps file -> {"seconds", "basis"} (basis alone, run or
estimated; plain numbers from the old format read as estimated). --update-timings records
whole-file seconds only for files that ran unsharded and never overwrites a sharded file's
entry with its inflated shard-time sum; --calibrate FILE... runs each file alone to record
a trustworthy "alone" figure. A file recorded above --shard-over (default
30 s) is collected with --collect-only, grouped by class (module-level functions
form one group), and the groups are bin-packed by test count into shards of about
--shard-target seconds (default 45: every shard
re-pays pytest start-up and class setup, so on a quiet machine 20 s shards made 183 units and 2,531 s of
shard time and missed the deadline, while 45 s finished the same suite in 227 s). The shards' node ids must equal the file's
full collected ids (as a multiset) or the file is a CRASH. Each shard is its own
pytest process under the same cap, deadline and tree-kill rules; results merge
back under the file (secs = longest shard). A file with no entry runs whole and
prints a warning. Longest units are scheduled first.

Every child process gets TMP/TEMP/TMPDIR pointing at its own folder inside a
per-run folder local_data/run_tests_<pid>_<start time> (on the repo's drive), plus
single-threaded BLAS/OpenMP settings and RUN_DB_PROCESSES=2 (tools/run_db.py's pool size;
a value the caller set wins). The per-run folder is removed afterwards
(retrying after a tree kill; residue is reported and fails the run). A start-up
sweep removes only per-run folders whose runner pid is dead. Every child also gets
GIT_CEILING_DIRECTORIES set to the folder holding the per-run folders, so git run
from a temp dir cannot walk up into the repo (which lives above local_data/); the
runner checks this at start-up with a git probe in the temp root and stops loudly
if git still finds a repository there.

Leftover guard: before the run the runner records the top-level entries of the
repo root, tools/ and infra/. After every run (normal, deadline kill or Ctrl-C) it
lists the new ones loudly and, only reports them and never deletes (another session may create files there). With
--clean-new (opt-in) it deletes just top-level folders of tools/ or infra/ named like a
tempfile folder (tmp + 8 of a-z0-9_) that are untracked and newer than the run's start;
it prints what it kept and why. The run exits non-zero if anything new appeared.

Preflight: a sharded file's units each pay pytest start-up again, so the estimate
adds a measured per-shard start-up cost (one no-op pytest run in this repo).

Every dispatched pytest process must leave a fresh, parseable JUnit XML with the
expected number of tests, and its exit code must agree with that XML (non-zero
exit without a failure in the XML, or exit 0 with one, is a CRASH). A test with a
failure and a teardown error counts once; the error is classified under
"<id> [teardown]".

NO DATA: when tools/local_game_data.py (else the older tools/power_curve/local_data.py)
exists the runner loads it by path and asks status(). "absent": the files it lists as DATA_DEPENDENT are reported
NO DATA (counted, not run, not failures); "partial": the run stops, non-zero;
"present": none of them may skip for lack of data.

NO RUN LOGS: tests skipped with NO_LOGS_SKIP (no synced event logs here) are counted per file on one summary line;
the run's result does not change (a release and the daily run treat the line as not passed).

EXPECTED_EMPTY lists browser-script files named test_*.py that hold no pytest
tests; they report "EMPTY (expected)" and do not fail the run.

Baseline: tools/test_baseline_failures.json maps a test id (or a file with a
collection error) to {"reason": <normalized first line of the error>}, optionally
with "reasons": [..] for a test that fails with more than one signature. A failure
is "known" only when the id matches and its reason equals "reason" or is in "reasons";
any other reason is a NEW failure. Reasons never hold checkout-specific text: the
repo root, the run's temp folder and the system temp dir become <repo>, <run-tmp>
and <tmp>, other drive paths <path>; a baseline with a drive letter, a \\Users\\
fragment or an absolute path in a reason is refused on load and on write. The file's
top-level "_state" key ("no-data" or "full-data") records the data state it was
generated in; a different current state prints a warning. --update-baseline keeps
existing reasons and adds a new signature of a known test to "reasons" (printing a
line); it never drops one. It refuses a baseline generated in the other data state
unless --replace-state is given. TIMEOUT, NOT RUN, crashes, empty collections and
collection errors can never be baselined: --update-baseline refuses a run that has
one (naming the file), and a collect-error key in the baseline file is ignored.

Exit code 0 only when there are no new failures and nothing timed out, was
left unrun, crashed or left residue.
A failed or timed-out collect check, or a count mismatch, also exits non-zero.
Ctrl-C stops queued files and kills running ones.
Child runs drop PYTEST_ADDOPTS, GIT_DIR, GIT_WORK_TREE and GIT_INDEX_FILE.

WHICH FILES: by default only those the difference from --base (default origin/main, uncommitted files included) can
break (tools/areas.py); --all with --reason runs every one. One failed or timed-out file is run again by itself.

Turns: runs in different worktrees take turns (tools/run_lock.py, OS file locks in the common git dir), one at a
time, and the waiting does not count toward the deadline. A release run (--base or --release) goes ahead of other
waiting runs. A run that holds the main lane (not a release, calibrating or child run) pauses for it: it starts
nothing new, lets the files already running finish, hands main over and takes it back afterwards (tools/run_lock.py's
resume.lock keeps other runs from overtaking it). The first wait is not capped unless --max-wait is
given; pauses get what is left of 45 minutes (or --max-wait) after it, and there is none with less than
RELEASE_SUITE_S left. The deadline and wall leave paused
time out. It runs nothing more, and is not green, if the worktree changed meanwhile or the time runs out ("STOPPED:"
lines). A run whose files are all timed and add up to 60 s or less
does not wait for a busy main lane: it runs beside it with at most 2 workers (one such run at a time). --calibrate
takes both lanes. --max-wait SECONDS gives up with exit 2; a caller with a time limit should run this in the
background. If the worktree changes while a diff-picked run waits, it exits 2. On Windows a command-line run that
is killed takes its test processes with it. Children get
RUN_TESTS_LOCK_HELD, so a runner started by a test does not wait for its parent. A --root other than this repo
takes no lock. A lock that cannot be used only warns.

Progress (tools/progress.py): a run of this repo records what it waits for, how many units are done of how many, new
failures and how it ended. Child runs, --root elsewhere, --lock-dir, --calibrate and --list record nothing.

--changed [BASE] (default origin/main) runs only the files the difference from BASE needs, chosen by
tools/select_tests.py; --list prints them with the reason and runs nothing.
"""
from __future__ import annotations

import argparse
import contextlib
import importlib.util
import json
import math
import os
import re
import shutil
import signal
import stat
import statistics
import subprocess
import sys
import tempfile
import threading
import time
import xml.etree.ElementTree as ET
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, wait as wait_futures
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from select_tests import TOOL_TESTS  # noqa: E402

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(Path(__file__).resolve().parent))
import progress  # noqa: E402
from local_game_data import RUN_LOG_DIRS  # noqa: E402
import run_lock  # noqa: E402
from progress import pid_alive  # noqa: E402
sys.path.insert(0, str(Path(__file__).resolve().parent / "reads_plugin"))
import reads_hook  # noqa: E402

SMALL_RUN_S = 60  # a run this short may go beside another one
SMALL_WORKERS = 2
PAUSE_CAP_S = 45 * 60  # for pauses: what is left of it after the first wait (which it does not cap)
RELEASE_SUITE_S = 1600  # a release suite's 1,500 s deadline plus margin: with less waiting time left, do not pause
RELEASE_POLL_S = 1.0  # how often a run looks for a waiting release; two looks must agree
STATE_LIMIT_S = 5  # all of tree_state's git calls together: the release is waiting meanwhile
CAP_FLOOR_S = 240  # per-file cap: CAP_FACTOR x the recorded time, between these two
CAP_CEILING_S = 600
CAP_FACTOR = 3
DEADLINE_S = 900
SLOW_FACTOR = 2  # "!! SLOW": over this many times recorded x load, and this many seconds past it
SLOW_MARGIN_S = 20
LOAD_MIN_S = 5  # files recorded below this say nothing about the run's load
LOAD_MIN_FILES = 3
DEFAULT_BASELINE = Path(__file__).resolve().parent / "test_baseline_failures.json"
DEFAULT_TIMINGS = Path(__file__).resolve().parent / "test_timings.json"
# Browser scripts that match test_*.py but define no pytest tests (checked: no
# "def test_", "class Test" or unittest in them). Add a path here only after the
# same check; anything else that collects nothing is still a failure.
EXPECTED_EMPTY = (
    "tools/test_chart_roster.py",
    "tools/test_default_view_shows_all_runs.py",
    "tools/test_feedback_browser.py",
    "tools/test_help_gem.py",
    "tools/test_help_hover.py",
    "tools/test_keep_share_chart.py",
    "tools/test_profile_filters.py",
    "tools/test_range_select.py",
    "tools/test_roster.py",
    "tools/test_synergy_explorer.py",
    "tools/test_synergy_precision_browser.py",
    "tools/test_tooltip_focus.py",
    "tools/test_whatif.py",
)
PATTERNS = ("infra/tests/test_*.py", "tools/test_*.py", "tools/power_curve/test_*.py")
THREAD_VARS = ("OMP_NUM_THREADS", "MKL_NUM_THREADS", "OPENBLAS_NUM_THREADS", "NUMEXPR_NUM_THREADS")
RUN_DIR_RE = re.compile(r"^run_tests_(\d+)_(\d+)$")
NO_DATA_SKIP = "no local game data"  # the skip message tools/power_curve/conftest.py uses
NO_LOGS_SKIP = "no logged runs"  # in the skip message of every test that reads local_game_data.RUN_LOG_DIRS
GOOD_STATUS = ("OK", "FAILED", "COLLECT ERROR", "EMPTY (expected)", "NO DATA")
NO_TIMING = ("COLLECT ERROR", "CRASH", "NOT RUN", "NO DATA")  # their seconds say nothing about the file
# inherited settings that would change what a child runs (-x truncates a file) or which repo its git sees, or stop
# the children sharing compiled files in the run folder (every process would recompile its libraries)
DROPPED_ENV = ("PYTEST_ADDOPTS", "GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "PYTHONDONTWRITEBYTECODE")
# every child started from the pool, so Ctrl-C can kill them and keep queued units from starting
_LIVE: list[subprocess.Popen] = []
_LIVE_LOCK = threading.Lock()
_STOP = threading.Event()


def discover(root: Path) -> list[Path]:
    found: set[Path] = set()
    for pat in PATTERNS:
        found.update(p for p in root.glob(pat) if p.is_file())
    return sorted(found)


# power_curve tests that always run; the others there belong to finished studies.
STUDY_KEPT = ("test_data_coverage.py", "test_derive_telemetry.py", "test_fight_demand.py", "test_real_runs.py")


def is_optional(rel: str) -> bool:
    folder, _, name = rel.rpartition("/")
    return rel in TOOL_TESTS or (folder == "tools/power_curve" and name not in STUDY_KEPT)


def resolve_commit(root: Path, ref: str) -> str | None:
    r = subprocess.run(["git", "rev-parse", "--verify", "--quiet", "--end-of-options", ref + "^{commit}"],
                       cwd=root, capture_output=True, text=True, stdin=subprocess.DEVNULL)
    return r.stdout.strip() if r.returncode == 0 else None


def base_warning(root: Path, base: str) -> str:
    """Why the diff against `base` cannot do its job, or ""."""
    commit = resolve_commit(root, base)
    if commit is None:
        return f"WARNING: base {base} does not resolve to a commit, so every test file runs."
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import ui_checks
    if commit == resolve_commit(root, "HEAD") and ui_checks.changed_since(base, cwd=root) == []:
        return (f"WARNING: HEAD is the base {base} and nothing is uncommitted, so no left-out test can be "
                "selected; pass --base COMMIT or --all.")
    return ""


BIG_PICK_MIN = 30   # below this many test files a third is a handful


def too_many(picked: dict, total: int) -> str:
    """Why a selection this big must not start without a reason, or "" when it may."""
    if total < BIG_PICK_MIN or len(picked) * 3 <= total:
        return ""
    reasons = Counter(picked.values()).most_common()
    return (f"{len(picked)} of {total} test files is more than a third of the suite, so it needs a stated reason:\n  "
            + "\n  ".join(f"{n} file(s): {why}" for why, n in reasons)
            + "\nRun it again with --reason \"<why this change needs them>\", or set SMST_TESTS_REASON (release.py).")


def changed_files(discovered: list[Path], root: Path, base: str, listing: bool, reason: str = "") -> list[Path] | None:
    """The discovered files the changes since `base` need (tools/areas.py); prints what was picked. None, with the
    reason printed, when the change cannot be tested by areas: the full suite is never a fallback."""
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import areas
    import ui_checks
    rel = {f.relative_to(root).as_posix(): f for f in discovered}
    changed = ui_checks.changed_since(base, cwd=root)
    why = [f"the diff against {base} could not be read"] if changed is None else areas.stops(changed)
    if why:
        print("ERROR: cannot choose the tests for this change:\n  " + "\n  ".join(why), file=sys.stderr)
        return None
    try:
        picked, unseen = areas.pick(root, changed, list(rel), base=base)
    except areas.CannotPick as e:
        print(f"ERROR: cannot choose the tests for this change: {e}", file=sys.stderr)
        return None
    print(f"Changed since {base}: {len(changed)} file(s); running {len(picked)} of {len(rel)} test files")
    for name in unseen:
        print(f"NO TEST SEES: {name}")
    if listing is True:
        for name in changed:
            print(f"  changed: {name}")
        for name in sorted(picked):
            print(f"  {name}: {picked[name]}")
    if listing != True and (why := too_many(picked, len(rel))):  # noqa: E712 - "size" still judges
        if not reason:
            print(f"ERROR: {why}", file=sys.stderr)
            return None
        print(f"BIG SELECTION requested: {reason}")
    return [rel[n] for n in sorted(picked)]


def rerun_alone(failed: set, discovered: list[Path], root: Path, a) -> bool:
    """Run the one test file that failed or timed out again, by itself. True if it passes then."""
    rel = {f.relative_to(root).as_posix(): f for f in discovered}
    if len(failed) != 1 or not failed <= set(rel):
        return False
    name = next(iter(failed))
    print(f"RERUN: {name} failed or timed out; running it once more by itself.", flush=True)
    p = subprocess.run([sys.executable, str(Path(__file__).resolve()), "--root", str(root), "--files", str(rel[name]),
                        "--workers", "1", "--deadline", str(a.deadline), "--baseline", str(a.baseline),
                        "--no-rerun", *(["--no-baseline"] if a.no_baseline else []),
                        *(["--cap", str(a.cap)] if a.cap else []), "--timings", str(a.timings)], env={**os.environ, "RUN_TESTS_LOCK_HELD": "1"}, stdin=subprocess.DEVNULL,
                       capture_output=True, text=True, encoding="utf-8", errors="replace")
    ok = p.returncode == 0
    print(f"PASSED ON RERUN: {name} (it failed once in this run; see above)" if ok
          else f"FAILED AGAIN ON RERUN: {name}", flush=True)
    return ok


def kill_tree(proc: subprocess.Popen) -> None:
    """Kill a process and everything it spawned, then wait for it to be gone."""
    if os.name == "nt":
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)],
                       capture_output=True, check=False)
    else:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass
    try:
        proc.kill()
    except OSError:
        pass
    end = time.monotonic() + 10
    while pid_alive(proc.pid) and time.monotonic() < end:
        time.sleep(0.2)


def spawn(cmd: list[str], **kw) -> subprocess.Popen | None:
    """Popen that is tracked for stop_all; None once the run is stopping."""
    with _LIVE_LOCK:
        if _STOP.is_set():
            return None
        proc = subprocess.Popen(cmd, **kw)
        _LIVE.append(proc)
    return proc


def stop_all(pool: ThreadPoolExecutor) -> None:
    """Cancel queued units, kill the live process trees and wait for the workers to let go."""
    with _LIVE_LOCK:
        _STOP.set()
    pool.shutdown(wait=False, cancel_futures=True)
    for proc in _LIVE:
        if proc.poll() is None:
            kill_tree(proc)
    pool.shutdown(wait=True)


def wait_result(fut):
    """fut.result() that Ctrl-C can interrupt (an untimed lock wait on Windows cannot be)."""
    while not fut.done():
        wait_futures([fut], timeout=0.5)
    return fut.result()


# --- reason normalization -------------------------------------------------------------

_PATH_TOKENS: list[tuple[re.Pattern, str]] = []


def _root_pattern(p: Path | str) -> str:
    """Regex for a folder in either slash style (doubled backslashes included); spaces literal."""
    s = str(p).rstrip("\\/")
    lead = r"[\\/]" if s[:1] in "\\/" else ""
    segs = [x for x in re.split(r"[\\/]+", s) if x]
    return lead + r"[\\/]+".join(re.escape(x) for x in segs)


def set_path_tokens(repo: Path, run_tmp: Path | None, system_tmp: Path | None) -> None:
    """Folders that name this checkout or run; replaced first by normalize_reason."""
    _PATH_TOKENS.clear()
    pairs = [(run_tmp, "<run-tmp>"), (repo, "<repo>"), (system_tmp, "<tmp>")]
    for folder, token in pairs:
        if not folder:
            continue
        variants = {str(folder)}
        try:
            variants.add(str(Path(folder).resolve()))
        except OSError:
            pass
        for v in sorted(variants, key=len, reverse=True):
            pat = re.compile(r"(?<![\w.\-])" + _root_pattern(v) + r"(?=[\\/'\"\s]|$)((?:[\\/]+[\w.\-]+)*)",
                             re.IGNORECASE)
            _PATH_TOKENS.append((pat, token))


def _tok_sub(token: str):
    def fn(m: re.Match) -> str:
        return token + re.sub(r"[\\/]+", "/", m.group(1))
    return fn


def normalize_reason(text: str) -> str:
    """First line of an error, with volatile parts (checkout paths, addresses, numbers) masked."""
    line = (text or "").strip().splitlines()[0] if (text or "").strip() else ""
    for pat, token in _PATH_TOKENS:  # first: before any other rule can break up a path with a space
        line = pat.sub(_tok_sub(token), line)
    line = re.sub(r"0x[0-9a-fA-F]+", "0xADDR", line)
    line = re.sub(r"[A-Za-z]:[\\/](?:[^\s'\"<>|]| (?=[\w.\-]+[\\/]))*|(?<![\w<>.:\-])/[\w.\-]+(?:/[\w.\-]+)+",
                  "<path>", line)
    line = re.sub(r"\d+(\.\d+)?", "N", line)
    return re.sub(r"\s+", " ", line).strip()[:300]


_BAD_REASON = re.compile(r"[A-Za-z]:[\\/]|[\\/]Users[\\/]|(?<![\w<>.:\-])/[\w.\-]+(?:/[\w.\-]+)+", re.IGNORECASE)


def baseline_path_problems(baseline: dict) -> list[str]:
    """Entries whose reasons name a drive, a user folder or an absolute path."""
    bad = []
    for key, entry in baseline.items():
        if key == "_state" or not isinstance(entry, dict):
            continue
        for r in entry_reasons(entry):
            if _BAD_REASON.search(r):
                bad.append(f"{key}: {r}")
    return bad


# --- JUnit ----------------------------------------------------------------------------

_RANK = {"passed": 0, "skipped": 1, "errors": 2, "failed": 3}


def parse_junit(xml_path: Path, rel: str) -> dict | None:
    """Return counts and failures from a JUnit file, or None if unreadable."""
    try:
        tree = ET.parse(xml_path)
    except (ET.ParseError, OSError):
        return None
    res = {"collected": 0, "passed": 0, "failed": 0, "skipped": 0, "errors": 0,
           "failures": {}, "collect_error": False, "collect_keys": [], "nodata_skips": 0, "nologs_skips": 0}
    seen: dict[str, dict[str, str]] = {}  # test id -> {outcome: reason}
    for case in tree.getroot().iter("testcase"):
        cname, name = case.get("classname", ""), case.get("name", "")
        bad = case.find("failure")
        err = case.find("error")
        skip = case.find("skipped")
        node = bad if bad is not None else err
        if node is not None and (not cname or name.endswith(".py")) and err is not None:
            # a collection error: reported against the file, not a test
            res["errors"] += 1
            res["collect_error"] = True
            res["collect_keys"].append(rel)
            res["failures"][rel] = normalize_reason(node.get("message") or node.text or "")
            continue
        key = f"{cname}::{name}"
        if node is not None:
            state = "failed" if bad is not None else "errors"
            reason = normalize_reason(node.get("message") or node.text or "")
        elif skip is not None:
            state, reason = "skipped", ""
            if NO_DATA_SKIP in (skip.get("message") or ""):
                res["nodata_skips"] += 1
            if NO_LOGS_SKIP in (skip.get("message") or ""):
                res["nologs_skips"] += 1
        else:
            state, reason = "passed", ""
        outcomes = seen.setdefault(key, {})
        outcomes.setdefault(state, reason)
        if bad is not None and err is not None:
            outcomes.setdefault("errors", normalize_reason(err.get("message") or err.text or ""))
    for key, outcomes in seen.items():
        # a test with a call failure and a teardown error appears twice: count it once,
        # as its worst outcome, but classify both (the error under its own id)
        state = max(outcomes, key=_RANK.get)
        res["collected"] += 1
        res[state] += 1
        if state in ("failed", "errors"):
            res["failures"][key] = outcomes[state]
        if state == "failed" and "errors" in outcomes:
            res["failures"][f"{key} [teardown]"] = outcomes["errors"]
    return res


def child_env(tmp: Path, idx: int) -> dict:
    """Environment for one child: its own temp folder, one thread per numeric library."""
    d = tmp / f"t{idx}"
    d.mkdir(exist_ok=True)
    env = {k: v for k, v in os.environ.items() if k.upper() not in DROPPED_ENV}
    env.update(TMP=str(d), TEMP=str(d), TMPDIR=str(d), PYTHONPYCACHEPREFIX=str(tmp / "pyc"),
               RUN_TESTS_CHILD="1",
               RUN_TESTS_LOCK_HELD="1",  # run_lock.HELD_VAR
               # one CDK synth per run (infra/tests/test_secrets_not_in_lambda_env.py), gone with the run folder
               SMST_SYNTH_CACHE=str(tmp / "synth"),
               # git must not walk from a temp dir up into the repo that holds local_data/
               GIT_CEILING_DIRECTORIES=str(tmp.parent))
    env.update({v: "1" for v in THREAD_VARS})
    # test files already run in parallel, so run_db's parse pool stays small inside each
    env.setdefault("RUN_DB_PROCESSES", "2")
    return env


def reads_dir(tmp: Path, rel: str) -> Path:
    """Where the processes of one test file (every shard) leave what they read."""
    return tmp / "reads" / rel.replace("/", "~")


def clean_head(root: Path) -> str:
    """HEAD, or "" when the tree differs from it: a record made from other code must not carry its name."""
    try:
        git = lambda *a: subprocess.run(["git", "-C", str(root), *a], capture_output=True, text=True,  # noqa: E731
                                        check=True).stdout.strip()
        return "" if git("status", "--porcelain") else git("rev-parse", "HEAD")
    except (OSError, subprocess.CalledProcessError):
        return ""


def keep_reads(root: Path, tmp: Path, results: list, head: str) -> None:
    """Add this run's records to the shared store (tools/reads_plugin/reads_hook.py). Never fails a run."""
    if not head or head != clean_head(root):
        return
    try:
        records = {r["file"]: reads_hook.collected(reads_dir(tmp, r["file"])) for r in results}
        git = lambda *a: subprocess.run(["git", "-C", str(root), *a], capture_output=True, text=True,  # noqa: E731
                                        check=True).stdout.strip()
        store = Path(git("rev-parse", "--path-format=absolute", "--git-common-dir"), reads_hook.STORE)
        # a skipped test reads nothing, so a file with one would record less than it needs
        reads_hook.save(store, head, records, {r["file"] for r in results if r["status"] == "OK" and not r["skipped"]})
    except Exception as e:  # noqa: BLE001
        print(f"reads: nothing recorded ({type(e).__name__}: {e})")


def blank(rel: str, label: str | None = None) -> dict:
    return {"file": rel, "label": label or rel, "collected": 0, "passed": 0, "failed": 0,
            "skipped": 0, "errors": 0, "secs": 0.0, "status": "", "failures": {},
            "collect_keys": [], "nodata_skips": 0, "nologs_skips": 0}


def run_file(path: Path, root: Path, tmp: Path, idx: int, cap: float,
             deadline_at: float, targets: list[str] | None = None,
             rel: str | None = None, label: str | None = None, turn: "Turn | None" = None) -> dict:
    """Run one pytest process: the whole file, or just the given node ids. With `turn` it first passes the pause
    gate and takes the run's (movable) deadline from it."""
    if turn is not None:
        with turn.step() as go:
            if go:
                return run_file(path, root, tmp, idx, cap, turn.deadline_at, targets, rel, label)
        rel = rel or path.relative_to(root).as_posix()
        return {**blank(rel, label), "status": "NOT RUN"}
    rel = rel or path.relative_to(root).as_posix()
    out = blank(rel, label)
    remaining = deadline_at - time.monotonic()
    if remaining <= 0:
        out["status"] = "NOT RUN"
        return out
    xml_path = tmp / f"{idx}.xml"
    log_path = tmp / f"{idx}.log"
    if targets:
        # node ids go through an args file (one per line): a big shard would pass the
        # Windows 32,767-character command-line limit
        args_path = tmp / f"{idx}.args"
        args_path.write_text("\n".join(targets) + "\n", encoding="utf-8")
        selection = [f"@{args_path}"]
    else:
        selection = [str(path)]
    cmd = [sys.executable, "-m", "pytest", *selection, "-q", "-p", "no:cacheprovider",
           f"--junitxml={xml_path}", f"--basetemp={tmp / f'bt{idx}'}",
           "-o", "junit_family=xunit2"]
    kw = {"start_new_session": True} if os.name != "nt" else {}
    env = child_env(tmp, idx)
    reads = reads_dir(tmp, rel)
    reads.mkdir(parents=True, exist_ok=True)
    env.update(reads_hook.child_env(root, reads, env.get("PYTHONPATH", "")))
    start_wall = time.time()
    start = time.monotonic()
    with open(log_path, "wb") as log:
        try:
            proc = spawn(cmd, cwd=root, stdout=log, stderr=subprocess.STDOUT,
                         env=env, **kw)
        except OSError as e:
            out["status"] = "CRASH"
            out["detail"] = f"could not start pytest: {e}"
            return out
        if proc is None:
            out["status"] = "NOT RUN"
            return out
        try:
            rc = proc.wait(timeout=min(cap, remaining))
        except KeyboardInterrupt:
            kill_tree(proc)
            proc.wait()
            raise
        except subprocess.TimeoutExpired:
            kill_tree(proc)
            proc.wait()
            out["secs"] = time.monotonic() - start
            out["status"] = "TIMEOUT"
            return out
    out["secs"] = time.monotonic() - start
    problem = None
    parsed = None
    if not xml_path.exists():
        problem = "no JUnit XML written"
    elif xml_path.stat().st_mtime < start_wall - 2:
        problem = "JUnit XML is stale (older than this process)"
    else:
        parsed = parse_junit(xml_path, rel)
        if parsed is None:
            problem = "JUnit XML is truncated or unparseable"
    if parsed is not None:
        bad_in_xml = parsed["failed"] + parsed["errors"]
        if rc not in (0, 1, 2, 5) or (rc == 2 and not parsed["collect_error"]):
            problem = f"pytest exit code {rc}"
        elif rc == 0 and bad_in_xml:
            problem = "pytest exit code 0 but the XML records failures"
        elif rc == 1 and not bad_in_xml:
            problem = "pytest exit code 1 but the XML records no failure"
        elif targets and not parsed["collect_error"] and parsed["collected"] != len(targets):
            problem = f"shard ran {parsed['collected']} of {len(targets)} tests"
    if rc == 5 and problem is None and not targets and (parsed is None or parsed["collected"] == 0):
        out["status"] = "EMPTY"
    elif problem is not None:
        out["status"] = "CRASH"
        tail = log_path.read_text(errors="replace").splitlines()[-5:]
        out["detail"] = problem + (": " + " | ".join(tail) if tail else "")
    else:
        out.update({k: parsed[k] for k in ("collected", "passed", "failed", "skipped", "errors",
                                           "failures", "collect_keys", "nodata_skips",
                                           "nologs_skips")})
        if parsed["collected"] == 0 and not parsed["collect_error"]:
            out["status"] = "EMPTY"
        elif parsed["collect_error"]:
            out["status"] = "COLLECT ERROR"
        else:
            out["status"] = "OK" if rc == 0 else "FAILED"
    return out


class PlanError(Exception):
    pass


def verify_partition(full: list[str], shards: list[list[str]]) -> None:
    """The shards' node ids must equal the full collected ids, as a multiset."""
    got = Counter(i for sh in shards for i in sh)
    want = Counter(full)
    if any(not sh for sh in shards):
        raise PlanError("empty shard")
    if got != want:
        lost = sum((want - got).values())
        extra = sum((got - want).values())
        raise PlanError(f"shards do not match the collected ids ({lost} missing, {extra} extra)")


def plan_shards(path: Path, root: Path, secs: float, target: float, cap: float,
                env: dict | None = None) -> list[list[str]]:
    """Split a slow file into node-id lists, one per shard; [] means run it whole."""
    rel = path.relative_to(root).as_posix()
    cmd = [sys.executable, "-m", "pytest", "--collect-only", "-q", "-p", "no:cacheprovider", str(path)]
    kw = {"start_new_session": True} if os.name != "nt" else {}
    proc = spawn(cmd, cwd=root, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                 text=True, errors="replace", env=env, **kw)
    if proc is None:
        return []
    try:
        text, _ = proc.communicate(timeout=min(cap, 60))
    except subprocess.TimeoutExpired:
        kill_tree(proc)
        proc.communicate()
        print(f"WARNING: collecting {rel} timed out; it runs whole", file=sys.stderr)
        return []
    if proc.returncode != 0:
        # exit 5 (nothing collected) or a collection error: the whole-file run reports it as a failure
        print(f"WARNING: collecting {rel} exited {proc.returncode}; it runs whole", file=sys.stderr)
        return []
    ids = []
    for line in text.splitlines():
        line = line.strip()
        parts = line.split("::")
        if len(parts) >= 2 and parts[0].endswith(".py"):
            ids.append(line)
    m = re.search(r"(\d+)(?:/\d+)? tests? collected", text)
    if not m or int(m[1]) != len(ids):
        raise PlanError(f"collect-only listed {len(ids)} ids but reported {m[1] if m else 'no count'}")
    groups: dict[str, list[str]] = {}
    for line in ids:
        parts = line.split("::")
        groups.setdefault(parts[1] if len(parts) > 2 else "", []).append(line)
    total = len(ids)
    units: list[list[str]] = []
    for gids in groups.values():
        k = math.ceil(secs * len(gids) / total / target) if total else 1
        if k > 1:
            # a class over the target: split its tests across shards (each shard runs
            # the class's own setUpClass itself)
            k = min(k, len(gids))
            units += [gids[i::k] for i in range(k)]
        else:
            units.append(gids)
    n = min(len(units), max(1, math.ceil(secs / target)))
    if n < 2:
        return []
    bins: list[list[str]] = [[] for _ in range(n)]
    for gids in sorted(units, key=len, reverse=True):
        min(bins, key=len).extend(gids)
    shards = [b for b in bins if b]
    verify_partition(ids, shards)
    return shards


def merge_shards(rel: str, parts: list[dict]) -> dict:
    out = blank(rel)
    out.update({"secs": max(p["secs"] for p in parts), "total_secs": sum(p["secs"] for p in parts),
                "shards": len(parts)})
    for p in parts:
        for k in ("collected", "passed", "failed", "skipped", "errors", "nodata_skips", "nologs_skips"):
            out[k] += p[k]
        out["failures"].update(p["failures"])
        out["collect_keys"] += p.get("collect_keys", [])
    statuses = {p["status"] for p in parts}
    for st in ("TIMEOUT", "NOT RUN", "CRASH", "COLLECT ERROR", "FAILED", "EMPTY"):
        if st in statuses:
            out["status"] = st
            break
    else:
        out["status"] = "OK"
    details = [p["detail"] for p in parts if p.get("detail")]
    if details:
        out["detail"] = " | ".join(details)
    return out


def dotted(rel: str) -> str:
    return rel[:-3].replace("/", ".")


def entry_reasons(entry: dict | None) -> list[str]:
    """Every signature a baseline entry accepts: "reason" plus the "reasons" list."""
    if not entry:
        return []
    out = [entry["reason"]] if entry.get("reason") else []
    out += [r for r in entry.get("reasons", []) if r not in out]
    return out


def classify(results: list[dict], baseline: dict, use_baseline: bool):
    new, known, stale = [], [], []
    seen_fail: set[str] = set()
    for r in results:
        for key, reason in r["failures"].items():
            seen_fail.add(key)
            # a collection error is never known, even if a baseline names it
            entry = (baseline.get(key) if use_baseline and key not in r.get("collect_keys", ())
                     else None)
            if entry is not None and reason in entry_reasons(entry):
                known.append(key)
            else:
                new.append((key, reason, " | ".join(entry_reasons(entry)) if entry else None))
    ran = {r["file"] for r in results if r["status"] in ("OK", "FAILED", "COLLECT ERROR")}
    ran_mods = {dotted(f) for f in ran}
    for key in baseline:
        if key in seen_fail or key == "_state":
            continue
        file_part = key.split("::")[0]
        if file_part in ran or any(file_part == m or file_part.startswith(m + ".") for m in ran_mods):
            stale.append(key)
    return new, known, stale


def check_pytest_version() -> None:
    """@file arguments need pytest 8.2+; fail clearly instead of mis-reading ids."""
    import pytest
    nums = re.match(r"(\d+)\.(\d+)", pytest.__version__)
    if not nums or (int(nums[1]), int(nums[2])) < (8, 2):
        raise SystemExit(f"ERROR: run_tests.py needs pytest 8.2 or newer (found {pytest.__version__}).")


def check_python() -> None:
    venv = REPO / "infra" / ".venv"
    exe = Path(sys.executable).resolve()
    try:
        exe.relative_to(venv.resolve())
    except ValueError:
        print(f"WARNING: running under {exe}, not the repo venv ({venv}). "
              "Results may differ from the real suite.", file=sys.stderr)


def parse_collect_count(text: str, returncode: int) -> int | None:
    """Tests counted by `pytest --collect-only -q`, or None when the output gives no clean count."""
    m = re.search(r"(\d+) tests? collected", text)
    if m:
        return int(m.group(1))
    # exit 5 is a clean empty collection; with errors pytest also says "no tests collected"
    return 0 if returncode == 5 and "no tests collected" in text else None


def collect_check(files: list[Path], root: Path, cap: float, env: dict | None = None) -> int | None:
    cmd = [sys.executable, "-m", "pytest", "--collect-only", "-q", "-p", "no:cacheprovider",
           *[str(f) for f in files]]
    kw = {"start_new_session": True} if os.name != "nt" else {}
    proc = subprocess.Popen(cmd, cwd=root, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                            text=True, errors="replace", env=env, **kw)
    try:
        text, _ = proc.communicate(timeout=cap)
    except subprocess.TimeoutExpired:
        kill_tree(proc)
        proc.communicate()
        return None
    except KeyboardInterrupt:
        kill_tree(proc)
        raise
    return parse_collect_count(text, proc.returncode)


def bounded_collect_check(files: list[Path], root: Path, cap: float, deadline_at: float,
                          env: dict | None = None) -> tuple[int | None, str]:
    """collect_check inside what is left of the run's deadline: (count, "") or (None, why)."""
    left = deadline_at - time.monotonic()
    if left <= 0:
        return None, "collect check not run: no time left before the deadline"
    count = collect_check(files, root, min(cap, left), env)
    return (count, "") if count is not None else (None, "collect check failed or timed out")


def nodata_files(files: list[Path], root: Path, ld, status: str) -> list[Path]:
    """The test files that cannot run because the local game data is absent."""
    if ld is None or status != "absent":
        return []
    # tools/local_game_data.py lists repo-relative paths; the older module listed bare file names
    listed = set(ld.DATA_DEPENDENT)
    return [f for f in files if f.parent == root / "tools" / "power_curve"
            and (f.name in listed or f.relative_to(root).as_posix() in listed)]


def load_local_data(root: Path):
    """tools/local_game_data.py loaded by path, else the older tools/power_curve/local_data.py, else None."""
    for path in (root / "tools" / "local_game_data.py", root / "tools" / "power_curve" / "local_data.py"):
        if path.is_file():
            spec = importlib.util.spec_from_file_location("smst_runner_local_data", path)
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
            return mod
    return None


def sweep_dead_runs(parent: Path) -> list[str]:
    """Remove per-run folders whose runner pid is dead; never touches a live run's folder."""
    swept = []
    for d in parent.iterdir():
        m = RUN_DIR_RE.match(d.name)
        if m and d.is_dir() and not pid_alive(int(m[1])):
            shutil.rmtree(d, ignore_errors=True)
            swept.append(d.name)
    return swept


def _force_remove(func, p, *_exc) -> None:
    """rmtree error hook: git object files are read-only on Windows; make writable and retry."""
    try:
        os.chmod(p, stat.S_IWRITE)
        func(p)
    except OSError:
        pass


def remove_run_dir(path: Path, tries: int = 12) -> bool:
    """Remove the per-run folder, retrying (a killed tree can hold files for a moment)."""
    for _ in range(tries):
        if sys.version_info >= (3, 12):
            shutil.rmtree(path, onexc=_force_remove)
        else:
            shutil.rmtree(path, onerror=_force_remove)
        if not path.exists():
            return True
        time.sleep(1)
    return not path.exists()


def bytecode_dirs(root: Path) -> set[Path]:
    """__pycache__ folders under tools/ and infra/ (the venv and build output pruned)."""
    found = set()
    for sub in ("tools", "infra"):
        for d, dirs, _ in os.walk(root / sub):
            dirs[:] = [x for x in dirs if x not in (".venv", "cdk.out", "node_modules", ".git")]
            if Path(d).name == "__pycache__":
                found.add(Path(d))
                dirs[:] = []
    return found


def top_level(root: Path) -> set[str]:
    """Names directly in the repo root, tools/ and infra/ (root entries have no slash)."""
    names = {p.name for p in root.iterdir() if p.name != "__pycache__"}
    for sub in ("tools", "infra"):
        d = root / sub
        if d.is_dir():
            names.update(f"{sub}/{p.name}" for p in d.iterdir() if p.name != "__pycache__")
    return names


def is_tracked(root: Path, name: str) -> bool:
    """True when git tracks anything at this path (or git cannot say: then never delete)."""
    try:
        r = subprocess.run(["git", "ls-files", "--", name], cwd=root, capture_output=True,
                           text=True, timeout=30)
    except (OSError, subprocess.SubprocessError):
        return True
    return r.returncode != 0 or bool(r.stdout.strip())


TEMPFILE_RESIDUE = re.compile(r"(?:tools|infra)/tmp[a-z0-9_]{8}")


def clean_new_entries(root: Path, before: set[str], clean: bool,
                      started: float = 0.0) -> tuple[list[str], list[str], list[str]]:
    """Compare against the snapshot and report new entries. -> (new, deleted, kept).

    Report-only unless clean is set (another session may legitimately create a file here during
    a run). Even then only a top-level folder of tools/ or infra/ named like a tempfile folder
    (tmp + 8 of [a-z0-9_]) that is untracked and was created or changed since `started` is deleted.
    """
    new = sorted(top_level(root) - before)
    deleted: list[str] = []
    kept: list[str] = []
    if new:
        print("!! NEW top-level entries in the repo root, tools/ or infra/ after the run "
              "(look for a test that wrote into the repo instead of its temp folder, or for another "
              "session's work): " + ", ".join(new))
    for name in new:
        path = root / name
        why = ""
        if not clean:
            why = "report-only (--clean-new not given)"
        elif not TEMPFILE_RESIDUE.fullmatch(name):
            why = "name is not a tempfile folder (tools/ or infra/ + tmpXXXXXXXX)"
        elif not path.is_dir() or path.is_symlink():
            why = "not a plain folder"
        elif max(path.stat().st_mtime, path.stat().st_ctime) < started - 1:
            why = "older than this run's start"
        elif is_tracked(root, name):
            why = "tracked by git"
        else:
            remove_run_dir(path, tries=3)
            if path.exists() or path.is_symlink():
                why = "removal failed"
            else:
                deleted.append(name)
                continue
        kept.append(f"{name} ({why})")
    if deleted:
        print("!! Deleted the new tempfile folders (--clean-new): " + ", ".join(deleted))
    if kept:
        print("!! KEPT (never deleted unless opted in and recognised as test residue): " + "; ".join(kept))
    return new, deleted, kept


def check_git_ceiling(tmp: Path) -> str | None:
    """None when git run in the per-run temp root finds no repository; else a loud message."""
    probe = tmp / "gitprobe"
    probe.mkdir(exist_ok=True)
    try:
        r = subprocess.run(["git", "rev-parse", "--show-toplevel"], cwd=probe, env=child_env(tmp, "g"),
                           capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.SubprocessError):
        return None  # no git here: the guard cannot be tested, and no test can run git either
    if r.returncode == 0:
        return (f"git run in the per-run temp root {tmp} finds a repository ({r.stdout.strip()}) "
                "even with GIT_CEILING_DIRECTORIES set; tests that expect 'not a git repository' "
                "would fail. Run from a checkout whose temp root has no .git ancestor.")
    return None


def measure_startup(root: Path, tmp: Path, cap: float) -> float:
    """Seconds one no-op pytest process takes here (start-up, plugin load, empty collection)."""
    d = tmp / "noop"
    d.mkdir(exist_ok=True)
    f = d / "test_noop.py"
    f.write_text("def test_noop():\n    pass\n", encoding="utf-8")
    cmd = [sys.executable, "-m", "pytest", str(f), "-q", "-p", "no:cacheprovider",
           f"--rootdir={root}", f"--basetemp={d / 'bt'}"]
    t = time.monotonic()
    try:
        subprocess.run(cmd, cwd=root, capture_output=True, env=child_env(tmp, "n"), timeout=min(cap, 60))
    except (OSError, subprocess.SubprocessError):
        return 0.0
    return time.monotonic() - t


def load_timings(path: Path) -> dict[str, dict]:
    """file -> {"seconds": N, "basis": "alone"|"run"|"estimated", ...}; the old plain-number format reads as "estimated"."""
    raw = json.loads(path.read_text(encoding="utf-8") or "{}") if path.exists() else {}
    out = {}
    for k, v in raw.items():
        if isinstance(v, dict):
            out[k] = {**v, "seconds": v.get("seconds", 0), "basis": v.get("basis", "estimated")}
        else:
            out[k] = {"seconds": v, "basis": "estimated"}
    return out


def usable_seconds(entry) -> float | None:
    """A timings entry's recorded seconds; None if missing, not positive, or capped (only a lower bound)."""
    secs = (entry or {}).get("seconds")
    if not isinstance(secs, (int, float)) or secs <= 0 or entry.get("capped"):
        return None
    return secs


def file_cap(entry, explicit: float | None = None) -> float:
    """Seconds one file (or one of its shards) may take."""
    if explicit is not None:
        return explicit
    secs = usable_seconds(entry)
    return CAP_FLOOR_S if secs is None else min(CAP_CEILING_S, max(CAP_FLOOR_S, CAP_FACTOR * secs))


def run_load(samples) -> float | None:
    """How much slower than recorded this run is: the median of actual/recorded over (actual, entry) samples of
    unsharded files. Only "alone" times count: the others may have been recorded under load. At least 1; None with
    too few samples."""
    ratios = [actual / usual for actual, entry in samples
              if (usual := usable_seconds(entry)) is not None and usual >= LOAD_MIN_S
              and entry.get("basis") == "alone"]
    return max(1.0, statistics.median(ratios)) if len(ratios) >= LOAD_MIN_FILES else None


def slow_line(label: str, actual: float, usual: float | None, load: float) -> str:
    """The "!! SLOW" warning, or "". `usual` is the recorded or planned seconds, None if there are none."""
    if usual is None or actual <= SLOW_FACTOR * usual * load or actual - usual * load < SLOW_MARGIN_S:
        return ""
    return f"!! SLOW: {label} took {actual:.0f} s, usually {usual:.0f} s (this run's load {load:.1f}x)"


def calibrate(files: list[Path], root: Path, a) -> int:
    """Run each file ALONE (serial, whole file) and record its wall seconds under basis "alone"."""
    scratch_parent = root / "local_data"
    scratch_parent.mkdir(exist_ok=True)
    tmp = scratch_parent / f"run_tests_{os.getpid()}_{int(time.time())}"
    tmp.mkdir()
    tpath = Path(a.timings)
    entries = load_timings(tpath)
    ld = load_local_data(root)
    nodata = set(nodata_files(files, root, ld, ld.status(root)[0] if ld else ""))
    try:
        for i, f in enumerate(files):
            rel = f.relative_to(root).as_posix()
            if f in nodata:
                print(f"{rel}: NO DATA, entry unchanged", file=sys.stderr)
                continue
            cap = file_cap(entries.get(rel), a.cap)
            r = run_file(f, root, tmp, i, cap, time.monotonic() + cap + 30, None, rel, rel)
            if r["status"] in NO_TIMING:
                print(f"{rel}: {r['status']}, entry unchanged {r.get('detail', '')}", file=sys.stderr)
                continue
            capped = r["status"] == "TIMEOUT"
            secs = round(cap if capped else r["secs"])
            entries[rel] = {"seconds": secs, "basis": "alone",
                            "calibrated": time.strftime("%Y-%m-%dT%H:%M:%S%z")}
            if capped:
                entries[rel]["capped"] = True
            print(f"{rel}: {secs}s alone" + (f" (hit the {cap:.0f}s cap, cap recorded)" if capped else "")
                  + f" [{r['status']}]")
            tpath.write_text(json.dumps(dict(sorted(entries.items())), indent=2) + "\n", encoding="utf-8")
    finally:
        remove_run_dir(tmp)
    return 0


def worktree_state(root: Path) -> list:
    """HEAD and `git status --porcelain` of `root` (None where git cannot say)."""
    env = {k: v for k, v in os.environ.items() if k.upper() not in DROPPED_ENV}
    out = []
    for args in (("rev-parse", "HEAD"), ("status", "--porcelain")):
        try:
            r = subprocess.run(["git", *args], cwd=root, env=env, capture_output=True, text=True, errors="replace",
                               stdin=subprocess.DEVNULL, timeout=60)
            out.append(r.stdout if r.returncode == 0 else None)
        except (OSError, subprocess.SubprocessError):
            out.append(None)
    return out


# ignored data the tests read, beside worktree_setup's lists: a data refresh during a pause must show
STATE_DATA = ("game_builds/*.json", "tools/power_curve/gamma_raw/**/*", "tools/power_curve/telemetry_raw/**/*")


def _left_out_of_state(entry: str, name: str) -> bool:
    """__pycache__, and untracked files under output/ and local_data/."""
    return "__pycache__/" in name or (entry.startswith("??") and name.startswith(("output/", "local_data/")))


def _files_under(folder: Path):
    """(path, stat) of every file below `folder`, in one scandir walk; nothing when it is not there."""
    try:
        with os.scandir(folder) as entries:
            found = list(entries)
    except (FileNotFoundError, NotADirectoryError):
        return
    for entry in found:
        if entry.is_dir():
            yield from _files_under(Path(entry.path))
        else:
            yield Path(entry.path), entry.stat()


def state_difference(before: dict, after: dict) -> str:
    """The first path (or "HEAD") that differs between two tree_state results, or ""."""
    return next((k for k in sorted(before.keys() | after.keys()) if before.get(k) != after.get(k)), "")


def tree_state(root: Path, limit: float = STATE_LIMIT_S) -> dict | None:
    """{"HEAD": commit, path: (git status, size, mtime)} for every changed and untracked file (one by one) and the
    ignored game data; a missing file has no size. None when it cannot be read within `limit` seconds."""
    import worktree_setup
    env = {k: v for k, v in os.environ.items() if k.upper() not in DROPPED_ENV}
    end = time.monotonic() + limit
    out = []
    try:
        for args in (("rev-parse", "HEAD"), ("status", "--porcelain", "-z", "--no-renames", "--untracked-files=all")):
            left = end - time.monotonic()
            if left <= 0:
                return None
            r = subprocess.run(["git", "--no-optional-locks", *args], cwd=root, env=env, capture_output=True,
                               stdin=subprocess.DEVNULL, timeout=left)
            if r.returncode != 0:
                return None
            out.append(r.stdout.decode("utf-8", "surrogateescape"))
        names = dict.fromkeys((*worktree_setup.REQUIRED, *worktree_setup.COPY_ONLY, "measured_runs.json"), "")
        for pattern in STATE_DATA:
            names.update((p.relative_to(root).as_posix(), "") for p in root.glob(pattern) if not p.is_dir())
        for entry in out[1].split("\0"):
            if entry and not _left_out_of_state(entry, entry[3:]):
                names[entry[3:]] = entry[:2]
        state: dict = {"HEAD": out[0].strip()}
        for name, status in names.items():
            if time.monotonic() > end:
                return None
            try:
                st = os.stat(root / name)
                state[name] = (status, st.st_size, st.st_mtime_ns)
            except (FileNotFoundError, NotADirectoryError):
                state[name] = (status, None, None)
        # ignored, so git never lists them, and test_check_run_data reads them
        for path, st in _files_under(root / "local_data" / "users"):
            if time.monotonic() > end:
                return None
            state[path.relative_to(root).as_posix()] = ("", st.st_size, st.st_mtime_ns)
    except (OSError, subprocess.SubprocessError):
        return None
    return state


class _Cancelled(Exception):
    """The run is stopping while it waits to get its turn back."""


class Turn:
    """The gate every step passes before it starts, and the run's movable deadline. With `folder` (a run holding the
    main lane in `held`) it pauses for a queued release: the last step to finish hands main over and takes it back."""

    def __init__(self, held: list, folder: Path | None = None, info: dict | None = None, budget: float = 0.0,
                 state=None, clock=time.monotonic, wait=None, sleep=None, alive=None, say=None):
        self.held, self.folder, self.info, self.budget = held, folder, info or {}, budget
        self.state, self.clock = state, clock
        self.cond = threading.Condition()
        self.job = progress.OFF
        self._wait = wait or self.cond.wait
        self._sleep = sleep or _STOP.wait
        self.alive = alive or pid_alive
        self.say = say or (lambda text: print(text, flush=True))
        self.reference = state() if state else None  # before the first test runs
        self.deadline_at = math.inf
        self.paused = 0.0
        self.why = ""  # set once nothing more may start
        self.running = 0
        self.handing = False
        self._polled, self._seen, self._release = -math.inf, None, None
        self._retry_at = -math.inf  # no looking for a release before this

    @contextlib.contextmanager
    def step(self):
        """True: go (counted as running until the block ends); False: this step must not run."""
        go = self._enter()
        try:
            yield go
        finally:
            if go:
                with self.cond:
                    self.running -= 1
                    self.cond.notify_all()

    def _enter(self) -> bool:
        while True:
            with self.cond:
                if _STOP.is_set() or self.why:
                    return False
                if self.handing:
                    self._wait(0.5)
                    continue
                self._poll()
                if self._release is None:
                    if self._seen is None:
                        self.running += 1
                        return True
                    self._wait(0.25)  # seen once: look again before believing it
                    continue
                if self.running:
                    self._wait(0.5)
                    continue
                self.handing = True
            self._hand_over()

    def _poll(self) -> None:
        """Set _release to the holder of release.lock once two looks RELEASE_POLL_S apart agree."""
        now = self.clock()
        if (self.folder is None or self.reference is None or now >= self.deadline_at or now < self._retry_at
                or self.budget - self.paused < RELEASE_SUITE_S):
            self._seen = self._release = None
            return
        if now - self._polled < RELEASE_POLL_S:
            return
        self._polled = now
        lock = run_lock._Lock(self.folder / "release.lock")
        holder = None
        try:
            h = lock.holder()  # read first: the lock is only touched when the file names a live release
            pid = h.get("pid")
            if h.get("release") is True and isinstance(pid, int) and pid != os.getpid() and self.alive(pid):
                if lock.try_take():  # "release": true outlives the release; mark the look, so no one names it
                    try:
                        lock.write({"probe": True})
                    finally:
                        lock.drop()
                else:
                    holder = (pid, h.get("folder", "?"))
        except OSError:
            pass
        self._release = holder if holder is not None and holder == self._seen else None
        self._seen = holder

    def _cancellable_sleep(self, seconds: float) -> None:
        if not _STOP.is_set():
            self._sleep(seconds)
        if _STOP.is_set():
            raise _Cancelled

    def _stop(self, why: str) -> None:
        self.why = why
        self.say(f"STOPPED: {why}")

    def _hand_over(self) -> None:
        """Called by one thread, with nothing running."""
        resume = run_lock._Lock(self.folder / "resume.lock")
        start = None
        try:
            # nothing is handed over yet: another paused run (or a momentary look) or an unusable lock file means
            # keep going and ask again later
            try:
                taken = resume.try_take()
                if taken:
                    resume.write({**self.info, "pid": os.getpid(), "started": time.strftime("%H:%M")})
            except OSError:
                taken = False
            if not taken:
                self._retry_at = self.clock() + RELEASE_POLL_S * 5
                return
            left = self.budget - self.paused
            start = self.clock()
            self.say(f"Paused for the release run in {self._release[1]}")
            self.job.waiting(f"the release run in {self._release[1]} (pid {self._release[0]})")
            for lease in self.held:
                lease.release()
            try:
                lease = run_lock.acquire(self.folder, self.info, max_wait=left, sleep=self._cancellable_sleep,
                                         clock=self.clock, say=self.say, resume=resume)
            except run_lock.GaveUp:
                self._stop("made way for a release and ran out of waiting time")
                return
            if lease.lane != "main":
                lease.release()
                self._stop("the test run lock could not be taken again after the pause.")
                return
            self.held[:] = [lease]
            now = self.state()
            if now is None or now != self.reference:
                lease.release()
                what = ("could not be read after the pause" if now is None else
                        f"changed while paused for a release ({state_difference(self.reference, now)} differs)")
                self._stop(f"the worktree {what}; run it again.")
                return
            self.say(f"Resumed after {self.clock() - start:.0f} s")
            self.job.resumed()
        except _Cancelled:
            pass
        except BaseException:
            self.why = self.why or "the pause failed"
            raise
        finally:
            resume.drop()
            with self.cond:
                if start is not None:
                    took = self.clock() - start
                    self.paused += took
                    self.deadline_at += took
                self._seen = self._release = None
                self._polled = -math.inf
                self.handing = False
                self.cond.notify_all()


def make_turn(a, root: Path, files: list[Path], held: list) -> Turn:
    """The run's Turn: it can pause only when it holds the main lane and is not a release or calibrating run (a child
    of another run holds nothing)."""
    lease = held[0] if held else None
    if lease is None or lease.lane != "main" or a.release or a.base is not None or a.calibrate:
        return Turn(held)
    folder = Path(a.lock_dir) if a.lock_dir else run_lock.lock_dir(REPO)
    budget = min(PAUSE_CAP_S, math.inf if a.max_wait is None else a.max_wait) - lease.waited
    return Turn(held, folder, {"folder": root.name, "files": len(files)}, budget, state=lambda: tree_state(root))


def lock_holder(folder: Path) -> str:
    """The run in the way, for the progress record: a queued release, else whoever holds the main lane."""
    for name in ("release", "main"):
        h = run_lock._Lock(Path(folder) / f"{name}.lock").holder()
        if (h.get("folder") and h.get("pid") != os.getpid() and (name == "main" or h.get("release"))
                and pid_alive(h.get("pid") or 0)):
            return f"{h['folder']} (pid {h['pid']})"
    return "another test run"


def take_turn(a, root: Path, files: list[Path], held: list, on_turn=None, from_diff: bool = False,
              job: progress.Job = progress.OFF) -> int:
    """Wait for this run's turn (tools/run_lock.py); the lease goes into `held`. A small run gets fewer workers.
    `from_diff`: the files were picked from the diff, so the worktree must not change while waiting.
    Returns 0 to go on, or the exit code of a run that must not start."""
    if not files or os.environ.get(run_lock.HELD_VAR) or (a.lock_dir is None and root != REPO):
        return 0
    release = a.release or a.base is not None
    small = False
    if not release and not a.calibrate:  # calibrating measures a file alone
        timings = load_timings(Path(a.timings))
        entries = [timings.get(f.relative_to(root).as_posix(), {}) for f in files]
        # a capped figure is only a lower bound, and 0 or a missing one says nothing
        known = all(isinstance(e.get("seconds"), (int, float)) and e["seconds"] > 0 and not e.get("capped")
                    for e in entries)
        small = known and sum(e["seconds"] for e in entries) <= SMALL_RUN_S
    before: list = []

    def on_wait():
        if from_diff:
            before.append(worktree_state(root))
        job.waiting(lock_holder(folder))

    try:
        folder = Path(a.lock_dir) if a.lock_dir else run_lock.lock_dir(REPO)
        lease = run_lock.acquire(folder, {"folder": root.name, "files": len(files)}, small=small, release=release,
                                 alone=bool(a.calibrate), max_wait=a.max_wait, on_wait=on_wait)
    except run_lock.GaveUp as e:
        print(f"ERROR: {e}", file=sys.stderr)
        job.end("stopped", str(e))
        return 2
    except OSError as e:
        print(f"WARNING: the test run lock cannot be found ({e}); running without it.", file=sys.stderr)
        lease = run_lock.Lease()
    held.append(lease)
    job.resumed()
    if on_turn:
        on_turn()
    if before and worktree_state(root) != before[0]:
        print("ERROR: did not run, the worktree changed while waiting, so the picked test files may be wrong; "
              "run it again.", file=sys.stderr)
        return 2
    if lease.lane == "small":
        a.workers = min(a.workers, SMALL_WORKERS)
    return 0


def not_green_reason(new: int, bad: int, not_run: int, residue: bool, new_top: int) -> str:
    """Why a run with no new failure is not green, short enough for its progress record."""
    parts = [f"{bad} test files crashed or could not be read" if bad else "",
             f"{not_run} timed out or not run" if not_run else "",
             "files left behind in the repo" if new_top else "", "a test process left residue" if residue else ""]
    return "; ".join(x for x in parts if x)


def main(argv: list[str] | None = None, on_turn=None) -> int:
    """`on_turn` runs once the run has its turn; only the command-line entry passes one."""
    held: list = []
    jobs = [progress.OFF]  # _main puts the run's record here
    try:
        code = _main(argv, held, on_turn, jobs)
        jobs[0].end("green" if code == 0 else "stopped")  # an early return; a full run has ended it already
        return code
    except KeyboardInterrupt:
        jobs[0].end("interrupted")
        raise
    except BaseException as e:
        jobs[0].end("stopped", type(e).__name__)
        raise
    finally:  # every exit, Ctrl-C included
        for lease in held:
            lease.release()


def _main(argv: list[str] | None, held: list, on_turn, jobs: list) -> int:
    ap = argparse.ArgumentParser(description="Parallel per-file pytest runner")
    ap.add_argument("--files", nargs="+", help="run only these files")
    ap.add_argument("--changed", nargs="?", const="origin/main", metavar="BASE",
                    help="run only the files the changes since BASE (default origin/main) need")
    ap.add_argument("--list", action="store_true", help="with --changed: print the selection and why, run nothing")
    ap.add_argument("--reason", help="with --all: why this change needs every test; it is printed in the log")
    ap.add_argument("--size-only", action="store_true", help="with --changed: only say whether the selection may start")
    ap.add_argument("--carried", metavar="FILE", help="release.py: a JSON list of test files whose earlier pass holds")
    ap.add_argument("--no-rerun", action="store_true", help=argparse.SUPPRESS)
    ap.add_argument("--all", action="store_true",
                    help="also run the tool and study tests the diff against --base does not select")
    ap.add_argument("--base", metavar="COMMIT",
                    help="what a plain run diffs against to leave tool and study tests out (default origin/main)")
    ap.add_argument("--release", action="store_true",
                    help="a release run: goes ahead of other runs waiting their turn (--base does the same)")
    ap.add_argument("--max-wait", type=float, metavar="SECONDS",
                    help="give up (exit 2) if other test runs still hold the turn after this long (default: no limit)")
    ap.add_argument("--lock-dir", help=argparse.SUPPRESS)
    ap.add_argument("--workers", type=int, default=min(os.cpu_count() or 1, 12))
    ap.add_argument("--cap", type=float, help="per-file seconds for every file (default: from its recorded time, "
                                               f"{CAP_FLOOR_S}-{CAP_CEILING_S})")
    ap.add_argument("--deadline", type=float, default=DEADLINE_S, help=f"whole-run seconds (default {DEADLINE_S})")
    ap.add_argument("--shard-over", type=float, default=30,
                    help="shard files recorded above this many seconds")
    ap.add_argument("--shard-target", type=float, default=45,
                    help="target seconds per shard (default 45: smaller shards re-pay pytest start-up "
                         "and class setup and made the whole suite slower)")
    ap.add_argument("--clean-new", action="store_true",
                    help="after the run delete new untracked tempfile folders (tools/tmpXXXXXXXX or "
                         "infra/tmpXXXXXXXX, created since the run started); default is report-only, and "
                         "nothing else is ever deleted")
    ap.add_argument("--update-timings", action="store_true",
                    help="after a complete run, rewrite tools/test_timings.json")
    ap.add_argument("--calibrate", nargs="+", metavar="FILE",
                    help="run each listed file ALONE, one at a time, and record its whole-file seconds "
                         "(basis alone) in the timings file; --cap applies per file")
    ap.add_argument("--timings", default=str(DEFAULT_TIMINGS), help=argparse.SUPPRESS)
    ap.add_argument("--no-baseline", action="store_true")
    ap.add_argument("--update-baseline", action="store_true")
    ap.add_argument("--replace-state", action="store_true",
                    help="let --update-baseline rewrite a baseline generated in another data state")
    ap.add_argument("--collect-check", action="store_true",
                    help="also run pytest --collect-only once and compare totals")
    ap.add_argument("--root", default=str(REPO), help=argparse.SUPPRESS)
    ap.add_argument("--baseline", default=str(DEFAULT_BASELINE), help=argparse.SUPPRESS)
    a = ap.parse_args(argv)
    _STOP.clear()
    _LIVE.clear()
    root = Path(a.root).resolve()
    baseline_path = Path(a.baseline)
    check_python()
    check_pytest_version()
    if (a.update_baseline or a.update_timings) and (a.files or a.no_baseline):
        print("REFUSED: --update-baseline/--update-timings need a complete, unfiltered run "
              "(no --files, no --no-baseline).", file=sys.stderr)
        return 2

    if a.list and a.changed is None:
        ap.error("--list needs --changed")
    if a.changed is not None and (a.files or a.calibrate or a.update_baseline or a.update_timings):
        ap.error("--changed cannot be combined with --files, --calibrate or --update-*")

    if a.all and a.changed is not None:
        ap.error("--all cannot be combined with --changed")
    if a.all and not (a.reason or "").strip():
        ap.error("--all runs every test and needs --reason \"<why this change needs it>\"")
    if a.all:
        print(f"FULL SUITE requested: {a.reason.strip()}")
    if a.size_only and a.changed is None:
        ap.error("--size-only needs --changed")
    if a.base is not None and a.changed is not None:
        ap.error("--base cannot be combined with --changed; use --changed BASE")

    discovered = discover(root)
    files = discovered
    base, warning = "", ""
    if not (a.all or a.files or a.calibrate or a.update_baseline or a.update_timings or a.changed is not None):
        if (root / "tools" / "areas.py").is_file():   # this repo: the full suite needs --all --reason
            a.changed = a.base or "origin/main"
    if a.changed is not None:
        warning = base_warning(root, a.changed)
        if warning:
            print(warning)
        files = changed_files(discovered, root, a.changed, "size" if a.size_only else a.list,
                              (a.reason or os.environ.get("SMST_TESTS_REASON") or "").strip())
        if files is None:
            return 2
        if a.list or a.size_only:
            return 0
    if a.carried:
        carried = set(json.loads(Path(a.carried).read_text(encoding="utf-8")))
        kept = [f for f in files if f.relative_to(root).as_posix() not in carried]
        print(f"CARRIED: {len(files) - len(kept)} test file(s) passed on an earlier commit and nothing they reach "
              "changed; they are not run again")
        files = kept
    if a.calibrate:
        want = {Path(f).resolve() for f in a.calibrate}
        cal = [p for p in discovered if p.resolve() in want]
        if len(cal) != len(want):
            print("ERROR: not test files the runner discovers: "
                  + ", ".join(str(m) for m in sorted(want - {p.resolve() for p in cal})), file=sys.stderr)
            return 2
        return take_turn(a, root, cal, held, on_turn) or calibrate(cal, root, a)
    if a.files:
        want = {Path(f).resolve() for f in a.files}
        files = [p for p in discovered if p.resolve() in want]
        missing = want - {p.resolve() for p in files}
        if missing:
            print("ERROR: not test files the runner discovers: "
                  + ", ".join(str(m) for m in sorted(missing)), file=sys.stderr)
            return 2

    raw_baseline = {}
    if baseline_path.exists() and not a.no_baseline:
        raw_baseline = json.loads(baseline_path.read_text(encoding="utf-8") or "{}")
        bad = baseline_path_problems(raw_baseline)
        if bad:
            print(f"ERROR: {baseline_path.name} holds checkout-specific paths in "
                  f"{len(bad)} reason(s); regenerate it with --update-baseline:", file=sys.stderr)
            for b in bad[:5]:
                print(f"  {b}", file=sys.stderr)
            return 2
    baseline_state = raw_baseline.get("_state")
    baseline = {k: v for k, v in raw_baseline.items() if k != "_state"}

    # NO DATA: ask tools/local_game_data.py (or the older power_curve/local_data.py, by path) which inputs this checkout has
    ld = load_local_data(root)
    data_state = None
    nodata_results: list[dict] = []
    if ld is not None:
        st, missing_inputs = ld.status(root)
        if st == "partial":
            print("ERROR: local game data is incomplete, missing: " + ", ".join(missing_inputs)
                  + ". Restore it or remove the rest; the run does not start on a half-present set.",
                  file=sys.stderr)
            return 2
        data_state = "no-data" if st == "absent" else "full-data"
        skipped = nodata_files(files, root, ld, st)
        for f in skipped:
            r = blank(f.relative_to(root).as_posix())
            r["status"] = "NO DATA"
            r["detail"] = "missing inputs: " + ", ".join(missing_inputs)
            nodata_results.append(r)
        files = [f for f in files if f not in skipped]
    if a.update_baseline and baseline_state and baseline_state != data_state and not a.replace_state:
        print(f"REFUSED: the baseline was generated with {baseline_state}; this run has "
              f"{data_state or 'no data state'}. Regenerate it on a machine in the {baseline_state} state, "
              "or pass --replace-state to rewrite it deliberately.", file=sys.stderr)
        return 2
    if baseline_state and data_state and baseline_state != data_state:
        print(f"WARNING: the baseline was generated with {baseline_state}; this run has {data_state}. "
              f'Entries for the {baseline_state} state are "not checked".', file=sys.stderr)

    # before anything is timed: waiting is not part of the deadline
    if root == REPO and not a.lock_dir and not os.environ.get(run_lock.HELD_VAR):
        jobs[0] = progress.start("tests", root.name, parent=os.environ.get(progress.PARENT_VAR), worktree=str(root))
    job = jobs[0]
    if rc := take_turn(a, root, files, held, on_turn, from_diff=bool(base) or a.changed is not None, job=job):
        return rc
    turn = make_turn(a, root, files, held)  # reads the worktree before the first test runs
    turn.job = job
    job.step("preflight")
    scratch_parent = root / "local_data"
    scratch_parent.mkdir(exist_ok=True)
    swept = sweep_dead_runs(scratch_parent)
    if swept:
        print(f"Swept {len(swept)} per-run folder(s) left by dead runs.")
    tmp = scratch_parent / f"run_tests_{os.getpid()}_{int(time.time())}"
    tmp.mkdir()
    set_path_tokens(root, tmp, Path(tempfile.gettempdir()))
    gmsg = check_git_ceiling(tmp)
    if gmsg:
        print("ERROR: " + gmsg, file=sys.stderr)
        remove_run_dir(tmp)
        return 2
    before_top = top_level(root)
    started_wall = time.time()
    head = clean_head(root)
    before_pyc = bytecode_dirs(root)
    t0 = time.monotonic()
    turn.deadline_at = t0 + a.deadline
    parts_all: list[dict] = []
    coll, coll_why = None, ""
    residue = False
    new_top: list[str] = []
    cleaned: list[str] = []
    try:
        tpath = Path(a.timings)
        timing_entries = load_timings(tpath)
        timings = {k: v["seconds"] for k, v in timing_entries.items()}
        rel_of = {f: f.relative_to(root).as_posix() for f in files}
        caps = {f: file_cap(timing_entries.get(rel_of[f]), a.cap) for f in files}
        common_cap = CAP_FLOOR_S if a.cap is None else a.cap  # for steps that are not one file
        unrecorded = [rel_of[f] for f in files if rel_of[f] not in timings]
        if unrecorded:
            print(f"WARNING: no timing entry for {len(unrecorded)} file(s), they run whole: "
                  + ", ".join(unrecorded[:6]) + (" ..." if len(unrecorded) > 6 else ""))
        slow = [f for f in files if timings.get(rel_of[f], 0) > a.shard_over]
        pool = ThreadPoolExecutor(max_workers=max(1, a.workers))
        try:
            plan_env = {f: child_env(tmp, f"p{i}") for i, f in enumerate(slow)}
            def plan(f: Path) -> list[list[str]]:
                with turn.step() as go:  # not allowed: run whole, and that unit is then NOT RUN
                    return plan_shards(f, root, timings[rel_of[f]], a.shard_target, caps[f], plan_env[f]) if go else []

            plans = {f: pool.submit(plan, f) for f in slow}
            units = []  # (expected secs, file, targets or None, label)
            plan_failed: dict[Path, dict] = {}
            for f in files:
                try:
                    shards = wait_result(plans[f]) if f in plans else []
                except PlanError as e:
                    r = blank(rel_of[f])
                    r["status"], r["detail"] = "CRASH", f"shard plan: {e}"
                    plan_failed[f] = r
                    continue
                if shards:
                    units += [(timings[rel_of[f]] / len(shards), f, sh, f"{rel_of[f]} [shard {i}/{len(shards)}]")
                              for i, sh in enumerate(shards, 1)]
                else:
                    units.append((timings.get(rel_of[f], 0), f, None, rel_of[f]))
            if any(u[2] for u in units):
                with turn.step() as go:
                    startup = measure_startup(root, tmp, common_cap) if go else 0.0
                print(f"Preflight: one no-op pytest run takes {startup:.1f}s; added to every shard")
                units = [(u[0] + startup if u[2] else u[0], *u[1:]) for u in units]
            planned = {}  # sharded file -> its longest planned shard
            for secs, f, sh, _ in units:
                if sh:
                    planned[rel_of[f]] = max(secs, planned.get(rel_of[f], 0))
            units.sort(key=lambda u: -u[0])
            total_est = sum(u[0] for u in units)
            longest = units[0][0] if units else 0
            est = max(longest, total_est / max(1, a.workers))
            print(f"Preflight: {len(units)} unit(s), longest {longest:.0f}s, total {total_est:.0f}s on "
                  f"{max(1, a.workers)} worker(s): estimated wall {est:.0f}s of the {a.deadline:.0f}s deadline")
            if est > 0.6 * a.deadline:
                print(f"!! WARNING: estimated wall {est:.0f}s is over 60% of the {a.deadline:.0f}s deadline; "
                      "this run is likely to time out. Split the slowest files or lower the load.")
            futs = [(f, pool.submit(run_file, f, root, tmp, i, caps[f], turn.deadline_at, sh, rel_of[f], lab, turn))
                    for i, (_, f, sh, lab) in enumerate(units)]
            job.plan(len(units) + len(plan_failed), est)
            job.step("tests")

            def tally(fut, label: str) -> None:  # in the pool thread, as each unit finishes
                if fut.cancelled() or fut.exception() or (r := fut.result())["status"] == "NOT RUN":
                    return
                new_now = [key for key, _, _ in classify([r], baseline, not a.no_baseline)[0]]
                if r["status"] in ("TIMEOUT", "CRASH"):
                    new_now.append(f"{r['status']} {label}")
                job.count(1, new_now)

            for (_, fut), unit in zip(futs, units):
                fut.add_done_callback(lambda done, label=unit[3]: tally(done, label))
            for r in plan_failed.values():
                job.count(1, [f"CRASH {r['file']}"])
            by_file: dict[Path, list[dict]] = {f: [r] for f, r in plan_failed.items()}
            for f, fut in futs:
                by_file.setdefault(f, []).append(wait_result(fut))
        except BaseException:
            stop_all(pool)  # before the temp folder is removed: nothing may still be running in it
            raise
        pool.shutdown()
        results = []
        for f in files:
            parts = by_file[f]
            parts_all += parts
            results.append(parts[0] if len(parts) == 1 else merge_shards(rel_of[f], parts))
        keep_reads(root, tmp, results, head)
        if a.collect_check:
            with turn.step() as go:
                if go:
                    coll, coll_why = bounded_collect_check(files, root, common_cap, turn.deadline_at,
                                                           child_env(tmp, "c"))
                else:
                    coll_why = "collect check not run: the run was stopped"
    finally:
        residue = not remove_run_dir(tmp)
        # runs on every exit, including a deadline kill and Ctrl-C
        new_top, cleaned, kept_new = clean_new_entries(root, before_top, a.clean_new, started_wall)
    wall = time.monotonic() - t0 - turn.paused
    results += nodata_results

    # a child run with python -I ignores PYTHONPYCACHEPREFIX and writes bytecode next to the source: remove it
    stray = sorted(bytecode_dirs(root) - before_pyc)
    for d in stray:
        shutil.rmtree(d, ignore_errors=True)
    for r in results:
        if r["status"] == "EMPTY" and r["file"] in EXPECTED_EMPTY:
            r["status"] = "EMPTY (expected)"
        if r["status"] in ("OK", "FAILED") and data_state == "full-data" and r.get("nodata_skips"):
            r["status"] = "DATA SKIPPED"
            r["detail"] = f"{r['nodata_skips']} test(s) skipped for lack of data although the data is present"
    results.sort(key=lambda r: r["secs"])
    new, known, stale = classify(results, baseline, not a.no_baseline)
    w = max([len(r["file"]) for r in results] + [4])
    print(f"{'file':<{w}} {'coll':>5} {'pass':>5} {'fail':>5} {'skip':>5} {'err':>4} {'secs':>6}  status")
    for r in results:
        print(f"{r['file']:<{w}} {r['collected']:>5} {r['passed']:>5} {r['failed']:>5} "
              f"{r['skipped']:>5} {r['errors']:>4} {r['secs']:>6.1f}  {r['status']}"
              + (f" ({r['shards']} shards)" if r.get("shards") else ""))
        if r.get("detail"):
            print(f"    {r['detail']}")
    tot = {k: sum(r[k] for r in results) for k in ("collected", "passed", "failed", "skipped", "errors")}
    print(f"\nTOTAL collected={tot['collected']} passed={tot['passed']} failed={tot['failed']} "
          f"skipped={tot['skipped']} errors={tot['errors']}  wall={wall:.1f}s"
          + (f"  paused={turn.paused:.0f}s (not in wall)" if turn.paused else ""))
    n_coll = sum(1 for r in results if r["collected"] > 0)
    print(f"Discovered {len(files) + len(nodata_results)} files; {n_coll} collected tests"
          + (f"; pytest --collect-only reports {coll} tests (runner counted {tot['collected']})"
             if a.collect_check else ""))
    if nodata_results:
        print(f"NO DATA: {len(nodata_results)} file(s) not run (no local game data: "
              f"{', '.join(missing_inputs)}); not failures, nothing baselined for them.")
    elif data_state:
        print(f"Data state: {data_state}")
    if no_logs := sorted((r["file"], r["nologs_skips"]) for r in results if r.get("nologs_skips")):
        print(f"NO RUN LOGS: {sum(n for _, n in no_logs)} test(s) skipped "
              f"({', '.join(f'{f}: {n}' for f, n in no_logs)}): {' and '.join(RUN_LOG_DIRS)} hold no logged runs "
              "here; not failures.")

    load = run_load((r["secs"], timing_entries.get(r["file"])) for r in results
                    if not r.get("shards") and r["status"] in ("OK", "FAILED"))
    if load is None:
        print(f"No slow-file check: fewer than {LOAD_MIN_FILES} files with a reference time (calibrated alone, "
              f"{LOAD_MIN_S} s or more) ran.")
    for r in results:
        if load is None or r["status"] == "NOT RUN":
            continue
        entry, label = timing_entries.get(r["file"]), r["file"]
        usual = usable_seconds(entry)
        if r.get("shards"):  # r["secs"] is the longest shard
            usual = planned.get(r["file"]) if usual is not None else None
            label += " (longest shard)"
        if line := slow_line(label, r["secs"], usual, load):
            print(line)
    bad_status = [r for r in results if r["status"] not in GOOD_STATUS]
    for r in bad_status:
        print(f"!! {r['status']}: {r['file']}")
    not_run = [p for p in parts_all if p["status"] in ("NOT RUN", "TIMEOUT")]
    if not_run:
        print(f"!! {len(not_run)} file(s)/shard(s) did not finish, so this run is not green:")
        for p in not_run:
            print(f"   {p['status']}: {p['label']}")
    if residue:
        print(f"!! RESIDUE: the per-run temp folder {tmp.name} could not be removed (a process may still "
              "hold it); delete it by hand once nothing is running")
    if new_top:
        print(f"!! {len(new_top)} new top-level entr{'y' if len(new_top) == 1 else 'ies'} left by the tests "
              f"({len(cleaned)} deleted); the run fails until the test that leaves them is fixed.")
    if stray:
        print(f"Removed {len(stray)} new __pycache__ folder(s) a test wrote next to the source (python -I ignores "
              "the cache redirect).")
    unclean = bool(residue or new_top)
    if turn.why:
        bad_status.append({"status": "STOPPED"})  # never green, whatever did run
    if a.collect_check and coll is None:
        print(f"!! {coll_why}")
        bad_status.append({"status": "COLLECT CHECK"})
    elif a.collect_check and coll != tot["collected"]:
        print(f"!! collected mismatch: runner {tot['collected']} vs pytest {coll}")
        bad_status.append({"status": "MISMATCH"})
    for key, reason, old in new:
        print(f"NEW FAILURE {key}: {reason}" + (f"  (baseline had: {old})" if old else ""))
    if known:
        print(f"{len(known)} known failure(s) from baseline")
    for key in stale:
        print(f"STALE baseline entry now passes, remove it: {key}")

    if a.update_timings:
        if bad_status or unclean or wall >= a.deadline:
            print("REFUSED: run was not complete, timings unchanged.", file=sys.stderr)
        else:
            fresh_t = dict(timing_entries)
            for r in sorted(results, key=lambda r: r["file"]):
                if r["status"] in NO_TIMING or r["status"] == "TIMEOUT":
                    continue  # keep the old entry
                if r.get("shards"):
                    # a sum of shard times is inflated by contention and by repeated start-up: never record it
                    if r["file"] not in fresh_t:
                        est = round(min(r["secs"] * r["shards"], r["total_secs"]))
                        fresh_t[r["file"]] = {"seconds": est, "basis": "estimated"}
                else:
                    fresh_t[r["file"]] = {"seconds": round(r["secs"]), "basis": "run"}
            fresh_t = dict(sorted(fresh_t.items()))
            Path(a.timings).write_text(json.dumps(fresh_t, indent=2) + "\n", encoding="utf-8")
            print(f"Timings updated -> {a.timings}")

    if a.update_baseline:
        coll_err = [r["file"] for r in results if r["status"] == "COLLECT ERROR"]
        if bad_status or coll_err or unclean or wall >= a.deadline:
            why = ("collection error in " + ", ".join(coll_err)) if coll_err else "run was not complete"
            print(f"REFUSED: {why}, baseline unchanged.", file=sys.stderr)
            return 2
        fresh = {}
        extended = []
        for r in results:
            for k, v in r["failures"].items():
                old = baseline.get(k)
                if old is None or k in r.get("collect_keys", ()) or v in entry_reasons(old):
                    fresh[k] = old if (old is not None and k not in r.get("collect_keys", ())) else {"reason": v}
                else:
                    # known test, new signature: keep the old ones, add this one
                    fresh[k] = {**old, "reasons": entry_reasons(old) + [v]}
                    extended.append((k, v))
        bad_paths = baseline_path_problems(fresh)
        if bad_paths:
            print("REFUSED: these reasons name a checkout-specific path, baseline unchanged:", file=sys.stderr)
            for b in bad_paths[:10]:
                print(f"  {b}", file=sys.stderr)
            return 2
        added = sorted(set(fresh) - set(baseline))
        removed = sorted(set(baseline) - set(fresh))
        changed = sorted(k for k, _ in extended)
        out_data = dict(sorted(fresh.items()))
        if data_state:
            out_data = {"_state": data_state, **out_data}
        baseline_path.write_text(json.dumps(out_data, indent=2) + "\n", encoding="utf-8")
        print(f"Baseline updated: +{len(added)} added, -{len(removed)} removed, "
              f"~{len(changed)} changed -> {baseline_path}")
        if data_state:
            print(f"Baseline state: {data_state}"
                  + (f" ({len(nodata_results)} NO DATA file(s) have nothing recorded)" if nodata_results else ""))
        for tag, ks in (("+", added), ("-", removed)):
            for k in ks:
                print(f"  {tag} {k}")
        for k, v in extended:
            print(f"  ~ {k}: added new reason (kept the existing ones): {v}")
        return 0

    if a.changed is not None and len(files) + len(nodata_results) < len(discovered):
        print(f"PARTIAL RUN: only the test files the changes since {a.changed} need "
              f"({len(files) + len(nodata_results)} of {len(discovered)}), not the full suite.")
    if warning:
        print(warning)
    code = 1 if (new or bad_status or unclean or not_run) else 0
    if code and not (a.no_rerun or turn.why or unclean):
        failed = ({r["file"] for r in results if any(k in r["failures"] for k, _, _ in new)}
                  | {str(r.get("file", r["status"])) for r in bad_status}
                  | {p["label"].split(" ")[0] for p in not_run})
        if rerun_alone(failed, discovered, root, a):
            code = 0
    why = turn.why or ("" if new or not code else not_green_reason(
        len(new), len(bad_status), len(not_run), residue, len(new_top)))
    job.end("stopped" if turn.why else "not green" if code else "green", why)
    print(f"RESULT: {'not green' if code else 'green'}")   # keep last: release.py run reads it from an adopted run
    return code


if __name__ == "__main__":
    import cpu_affinity
    cpu_affinity.avoid_cpu0()   # every process this run starts inherits it
    sys.exit(main(on_turn=run_lock.kill_children_on_exit))
