"""Run the gamma deploy's test gate and browser checks on a clean export of one commit, before `release.py ready`
queues it (and by hand: `python tools/release.py export-check [<ref>] [--base <ref>]`).

A feature folder holds things an export does not (local data, the decompiled game source), so a check can pass
there and fail at deploy time. This exports the commit the way the deploy does (deploy.export_commit) into a folder
of its own, local_data/ready-builds/<sha7>-<pid>, and runs, side by side, from that export's own tools/deploy.py:

  check_tests   when its TEST_FILES changed since the merge base with <base> (origin/gamma)
  check_ui      the browser checks tools/ui_checks.py selects for the files changed since then, on the export's build

No deploy lock is taken and no deploy stamp is written (check_tests gets no commit). check_ui records each browser
job that passed (deploy.record_ui_proofs), so a deploy of identical content does not run it again.
Exit codes: 0 pass, 1 a check failed, 2 the checks could not run. RELEASE_SKIP_EXPORT_CHECKS=1 (for the owner
only) skips.
"""
import contextlib
import json
import os
import re
import subprocess
import sys
import threading
import time
from pathlib import Path

PASS, FAIL, CANNOT = 0, 1, 2
SKIP_VAR = "RELEASE_SKIP_EXPORT_CHECKS"
INPUTS_VAR = "SMS_EXPORT_CHECK_INPUTS"   # deploy.ui_inputs_key from before the export, for the child
PARENT = Path("local_data") / "ready-builds"   # tools/worktree_remove.py leaves this out of its loss check
FOLDER_RE = re.compile(r"[0-9a-f]{7}-(\d+)")
TIMEOUT_S = 480      # the whole child (tests, build, browser checks); a step over it is "could not run"
# A passing test is one line or two; the failures, skips and summaries are what the caller needs.
NOISE = re.compile(r"(\.\.\. ok$)|(^\[tests\] test\w+ \([\w.]+\)$)")


def _git(cwd, *args) -> str:
    p = subprocess.run(["git", *args], cwd=cwd, stdin=subprocess.DEVNULL, capture_output=True, text=True,
                       encoding="utf-8", errors="replace")
    if p.returncode:
        raise RuntimeError(f"git {' '.join(args)} failed: {(p.stderr or p.stdout).strip()[:300]}")
    return p.stdout.strip()


def changed_files(cwd, base: str, sha: str, paths: tuple = ()) -> list[str]:
    """What `sha` changed since its merge base with `base` (a rename counts under both names)."""
    out = _git(cwd, "diff", "--name-only", "-z", "--no-renames", f"{base}...{sha}", "--", *paths)
    return [x for x in out.split("\0") if x]


# ---- the parent: export, run the child, remove the export ----

def sweep(deploy, local: Path, alive, say=print, parent: Path = PARENT) -> None:
    """Remove the exports of runs that died. deploy.remove_export unlinks the borrowed folders first."""
    for d in sorted((local / parent).glob("*")):
        m = FOLDER_RE.fullmatch(d.name)
        if m and not alive(int(m[1])):
            remove(deploy, d, say, parent)


def remove(deploy, out: Path, say=print, parent: Path = PARENT) -> None:
    """deploy.remove_export for one of our folders (it checks the folder against deploy.EXPORT_DIR)."""
    was = deploy.EXPORT_DIR
    deploy.EXPORT_DIR = parent / out.name
    try:
        deploy.remove_export(out)
    except (OSError, AssertionError) as e:
        say(f"export-check: WARNING: could not remove {out} ({e}); the next run tries again.")
    finally:
        deploy.EXPORT_DIR = was


@contextlib.contextmanager
def exported(deploy, local: Path, sha: str, alive, say=print, parent: Path = PARENT):
    """A clean export of `sha` in local/parent/<sha7>-<pid>, made the way the deploy makes its own, and always
    removed. Exports of dead runs are swept first. deploy.LOCAL must already be `local`."""
    sweep(deploy, local, alive, say, parent)
    out = local / parent / f"{sha[:7]}-{os.getpid()}"
    try:
        was = deploy.EXPORT_DIR
        deploy.EXPORT_DIR = parent / out.name
        try:
            deploy.export_commit(sha)
        finally:
            deploy.EXPORT_DIR = was
        yield out
    finally:
        remove(deploy, out, say, parent)


def run_child(cmd: list, env: dict, timeout: float, say, kill) -> int | None:
    """Run the child, passing its output on without the passing tests' lines. None: killed at the timeout."""
    proc = subprocess.Popen(cmd, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace")
    late = threading.Event()

    def stop():
        late.set()
        kill(proc)

    timer = threading.Timer(timeout, stop)
    timer.start()
    try:
        for line in proc.stdout:
            line = line.rstrip("\n")
            if not NOISE.search(line):
                say(line)
        code = proc.wait()
    finally:
        timer.cancel()
        kill(proc)   # a Ctrl+C: nothing may still be using the export when it is removed
    return None if late.is_set() else code


def run(repo, ref: str = "HEAD", base: str = "origin/gamma", say=print, deploy=None, runner=run_child,
        alive=None) -> tuple[int, str]:
    """(PASS | FAIL | CANNOT, why) for `ref` of `repo`."""
    if os.environ.get(SKIP_VAR) == "1":
        say(f"export-check: SKIPPED ({SKIP_VAR}=1). NOTHING was checked on a clean export; "
            "the gamma deploy may still refuse this commit.")
        return PASS, "skipped"
    started = time.monotonic()
    try:
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        import cpu_affinity
        cpu_affinity.avoid_cpu0()   # the export and the child's processes inherit it
        if deploy is None:
            import deploy
        if alive is None:
            from run_tests import pid_alive as alive
        sha = _git(repo, "rev-parse", "--verify", f"{ref}^{{commit}}")
        # Resolved here, once: the child's git runs in the main checkout, where HEAD~3 and the like mean other commits.
        since = _git(repo, "merge-base", base, sha)
        if not changed_files(repo, since, sha):
            say(f"export-check: {sha[:7]} changes nothing since {base}; nothing to check.")
            return PASS, ""
        deploy.LOCAL = local = deploy.main_checkout()
        python = deploy._venv_bin() / ("python.exe" if os.name == "nt" else "python")
        if not python.is_file():
            return CANNOT, f"no infra venv python at {python}"
        inputs = deploy.ui_inputs_key(sha)   # before the export: see deploy.ui_inputs_key
        with exported(deploy, local, sha, alive, say) as out:
            say(f"export-check: export took {time.monotonic() - started:.0f}s.")
            env = {**os.environ, "PYTHONIOENCODING": "utf-8", "PYTHONUNBUFFERED": "1"}
            # ready must run every selected check: the deploy's own skip switches are not honoured here.
            for k in [k for k in env if k.startswith("DEPLOY_SKIP_")]:
                del env[k]
            env[INPUTS_VAR] = json.dumps(inputs)
            env.pop("PYTHONPATH", None)   # nothing of this checkout may stand in for a file the commit lacks
            cmd = [str(python), str(Path(__file__).resolve()), "--child", str(out), str(local), since, sha]
            code = runner(cmd, env, TIMEOUT_S, say, deploy.ui_checks.kill_tree)
            if code is None:
                return CANNOT, f"the checks were still running after {TIMEOUT_S}s and were killed"
            if code == PASS:
                return PASS, ""
            if code == FAIL:
                return FAIL, "a check failed (lines above)"
            return CANNOT, "see the 'could not run' lines above"
    except Exception as e:  # noqa: BLE001 -- anything unexpected means no verdict, never a pass
        return CANNOT, f"{type(e).__name__}: {e}"
    finally:
        say(f"export-check: total {time.monotonic() - started:.0f}s.")


# ---- the child: runs under the infra venv's python with the EXPORT's deploy.py ----

class _Note:
    """Stands in for deploy.Step, to keep check_ui's reason for not giving a verdict."""
    reason = ""

    def skip(self, note=""):
        self.reason = note

    def warn(self, note=""):
        self.reason = note

    def note(self, note):
        pass


def check(deploy, base: str, sha: str, say=print) -> int:
    """Both checks of `deploy` (the export's module, SRC and LOCAL already set), side by side."""
    test_files = changed_files(deploy.LOCAL, base, sha, deploy.TEST_FILES)
    changed = changed_files(deploy.LOCAL, base, sha)
    jobs = deploy.ui_checks.plan_jobs(deploy.ui_checks.select(changed))
    results: dict = {}

    def step(name, body):
        def lane():
            began = time.monotonic()
            try:
                results[name] = body()
            except deploy.DeployError as e:
                results[name] = (FAIL, str(e))
            except BaseException as e:  # noqa: BLE001 -- also SystemExit: no verdict
                results[name] = (CANNOT, f"{type(e).__name__}: {e}")
            code, why = results[name]
            say(f"export-check: {name} step {time.monotonic() - began:.0f}s: "
                + {PASS: "pass", FAIL: "FAILED", CANNOT: "COULD NOT RUN"}[code] + (f" ({why})" if why else ""))
        return lane

    def tests():
        deploy.check_tests(None)   # no commit: every run.py, Lambda and test module, and no tests-ok stamp
        return PASS, ""

    def browser():
        # The build refuses old rating cutoffs. They are a file of the main checkout, not of this commit.
        import refresh_fight_demand
        fresh, message = refresh_fight_demand.freshness(Path(deploy.LOCAL) / "fight_demand.json")
        if not fresh and os.environ.get("SMS_ALLOW_STALE_CUTOFFS") != "1":
            return CANNOT, message
        deploy.run([sys.executable, str(deploy.SRC / "build_site.py")])
        deploy.popup_files_changed = lambda commit, files=(): changed   # select by this change, not gamma's stamp
        note = _Note()
        taken = os.environ.get(INPUTS_VAR)
        # A commit from before ui_inputs_key has a check_ui that takes no inputs.
        extra = {"inputs": tuple(json.loads(taken))} if taken and hasattr(deploy, "ui_inputs_key") else {}
        if deploy.check_ui("gamma", sha, note, **extra):
            return PASS, ""
        return CANNOT, note.reason or "no verdict"

    lanes = {}
    if test_files:
        lanes["tests"] = step("tests", tests)
    else:
        say("export-check: tests step skipped: no run.py, Lambda or test file changed.")
    if jobs:
        lanes["browser"] = step("browser", browser)
    else:
        say("export-check: browser step skipped: no covered file changed.")
    if lanes:
        deploy.run_lanes(lanes)
    codes = [code for code, _ in results.values()]
    if len(codes) != len(lanes):
        return CANNOT
    return FAIL if FAIL in codes else CANNOT if CANNOT in codes else PASS


def child(argv) -> int:
    export, local, base, sha = argv
    try:
        # Python put this script's folder first: a helper the commit leaves out must not be found there.
        here = Path(__file__).resolve().parent
        sys.path[:] = [p for p in sys.path if Path(p).resolve() not in (here, here.parent)]
        sys.path.insert(0, str(Path(export) / "tools"))
        import deploy
        if Path(deploy.__file__).resolve().parent != (Path(export) / "tools").resolve():
            raise RuntimeError(f"loaded {deploy.__file__}, not the export's deploy.py")
        deploy.SRC, deploy.LOCAL = Path(export), Path(local)
        return check(deploy, base, sha)
    except BaseException as e:  # noqa: BLE001
        print(f"export-check: could not run: {type(e).__name__}: {e}", flush=True)
        return CANNOT


if __name__ == "__main__":
    if sys.argv[1:2] != ["--child"]:
        sys.exit("use: python tools/release.py export-check [<ref>] [--base <ref>]")
    sys.exit(child(sys.argv[2:]))
