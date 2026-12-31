"""Run the gamma deploy's test gate and browser checks on a clean export of one commit, before `release.py ready`
queues it (and by hand: `python tools/release.py export-check [<ref>] [--base <ref>]`).

A feature folder holds things an export does not (local data, the decompiled game source), so a check can pass
there and fail at deploy time. This exports the commit the way the deploy does (deploy.export_commit) into a folder
of its own, local_data/ready-builds/<sha7>-<pid>, and runs, side by side, from that export's own tools/deploy.py:

  check_tests   when its TEST_FILES changed since the merge base with <base> (origin/gamma)
  check_ui      the browser checks tools/ui_checks.py selects for the files changed since then, on the export's build
  tree tests    the guard tests the selector picks for changed tools (select_tests.GUARDS), and always the tests that scan the whole tree (the commit's select_tests.ALWAYS), so any file can break
                them. The export has no git repository (git ls-files there lists nothing and they would pass on
                nothing), so they run in a throwaway clone of the repo with the commit checked out (objects shared,
                no hooks, no junctions), local_data/ready-builds/<sha7>-<pid>-tree, with the game data they read
                copied in. 4 workers, 2 beside browser checks,
                no test-run turn.

No deploy lock is taken and no deploy stamp is written (check_tests gets no commit). check_ui records each browser
job that passed (deploy.record_ui_proofs), so a deploy of identical content does not run it again.
Exit codes: 0 pass, 1 a check failed, 2 the checks could not run. RELEASE_SKIP_EXPORT_CHECKS=1 (for the owner
only) skips.
"""
import contextlib
import json
import os
import re
import runpy
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

PASS, FAIL, CANNOT = 0, 1, 2
SKIP_VAR = "RELEASE_SKIP_EXPORT_CHECKS"
INPUTS_VAR = "SMS_EXPORT_CHECK_INPUTS"   # deploy.ui_inputs_key from before the export, for the child
PARENT = Path("local_data") / "ready-builds"   # tools/worktree_remove.py leaves this out of its loss check
FOLDER_RE = re.compile(r"[0-9a-f]{7}-(\d+)(?:-tree)?")   # an export, or the clone of its tree tests
TREE_DEADLINE_S = 420   # under TIMEOUT_S, so a hung test is named before the whole child is killed
TREE_WORKERS, TREE_WORKERS_ALONE = 2, 4   # beside the browser checks; without any
# The ignored game data the tree tests read, besides game_builds/. No art folder: no tree test reads one.
TREE_DATA = ("card_data.json", "power_data.json")
# A row of run_tests.py's table: file, collected, passed, failed, skipped, errors, seconds, status.
ROW_RE = re.compile(r"^(\S+\.py)\s+\d+\s+(\d+)\s+\d+\s+(\d+)\s+\d+\s+[\d.]+\s+(.+)$")
TREE_WHY_RE = re.compile(r"export-check: tree step \d+s: (?:FAILED|COULD NOT RUN) \((.*)\)$")
TIMEOUT_S = 1800      # the whole child (tests, build, browser checks); a step over it is "could not run"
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


# ---- the tree tests, in a throwaway clone ----

def tree_tests(local: Path, sha: str, wt: Path, say=print, workers: int = TREE_WORKERS,
               changed: tuple = ()) -> tuple[int, str]:
    """Run `sha`'s own tree-scanning tests, with its own runner, in a clone of `local` made at `wt` with `sha`
    checked out. The caller removes `wt`."""
    local = Path(local)
    phases: list = []
    began = [time.monotonic()]
    deadline = TREE_DEADLINE_S

    def phase(name, seconds=None):
        now = time.monotonic()
        phases.append(f"{name} {now - began[0] if seconds is None else seconds:.0f}s")
        began[0] = now

    try:
        # A clone, not a worktree: nothing registers it, so removing the folder is all the cleanup. No template and
        # no hooks path: nothing of ours is installed or run in it.
        no_hooks = ("-c", f"core.hooksPath={os.devnull}")
        _git(local, "clone", "-q", "--shared", "--no-checkout", "--template=", *no_hooks, str(local), str(wt))
        _git(wt, "checkout", "-q", "--detach", sha)
        # The clone's origin is this folder, so its origin/main is our local branch, often old; tests compare with ours.
        with contextlib.suppress(Exception):
            _git(wt, "update-ref", "refs/remotes/origin/main", _git(local, "rev-parse", "origin/main").strip())
        phase("clone")
        for name in TREE_DATA:   # none present: the tests that need them show NO DATA
            if (local / name).is_file():
                shutil.copy2(local / name, wt / name)
        if (local / "game_builds").is_dir():
            shutil.copytree(local / "game_builds", wt / "game_builds", dirs_exist_ok=True)
        phase("data copy")
        selector = runpy.run_path(str(wt / "tools" / "select_tests.py"))
        always = selector["ALWAYS"]
        import areas   # only the guards that scan a changed file
        files = [t for t in always if areas.guard_needed(t, changed)]
        # The guard tests the selector picks for the tools this commit changed (deleted ones too).
        tools = [c for c in changed if c.startswith("tools/")]
        if guards := [g for g in selector.get("GUARDS", ()) if g not in files and (wt / g).is_file()]:
            if tools:
                files += sorted(selector["select"](wt, tools, guards)[0].keys() & set(guards))
        guard_files = list(files)
        # The tests of what this commit changed, so the release's run does not find them first.
        if changed and (wt / "tools" / "areas.py").is_file():
            have = [t for t in _git(wt, "ls-files", "*test_*.py").split()]
            own = set(runpy.run_path(str(wt / "tools" / "areas.py"))["pick"](wt, list(changed), have)[0]) - set(files)
            if own:
                import release_run
                try:
                    release_run.copy_game_data(local, wt)
                except release_run.Stop as e:   # tests that need it show NO DATA
                    say(f"export-check: {e}")
                files += sorted(own)
                workers, deadline = max(workers, 6), 1500
        if missing := [f for f in files if not (wt / f).is_file()]:
            return CANNOT, f"listed in select_tests.ALWAYS but not in {sha[:7]}: {', '.join(missing)}"
        if not files:
            return CANNOT, f"{sha[:7]} lists no test in select_tests.ALWAYS"
        # The variable: this run neither waits for a turn of tools/run_lock.py nor holds one.
        env = {**os.environ, "RUN_TESTS_LOCK_HELD": "1"}
        if len(files) > len(guard_files):
            env.pop("RUN_TESTS_LOCK_HELD")   # a big run takes its turn like any other
        cmd = [sys.executable, str(wt / "tools" / "run_tests.py"), "--files", *(str(wt / f) for f in files),
               "--workers", str(workers), "--deadline", str(deadline)]
        p = subprocess.run(cmd, cwd=wt, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                           stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace")
        took = time.monotonic() - began[0]
        walled = re.search(r"\bwall=([\d.]+)s", p.stdout)
        tests = float(walled[1]) if walled else 0.0
        phase("runner start and collection", max(took - tests, 0))
        phase("tests", tests)
        return tree_verdict(p.returncode, p.stdout, say, files, tuple(f for f in files if f not in guard_files))
    finally:
        say(f"export-check: tree phases ({workers} workers): {', '.join(phases)}.")


def tree_verdict(code: int, output: str, say=print, files=(), own=()) -> tuple[int, str]:
    """(PASS | FAIL | CANNOT, the failing tests) from run_tests.py's exit code and output."""
    passed, not_run, failed, unfinished, rows = 0, [], [], [], set()
    empty, late = [], []   # files that checked nothing; files a time limit cut off
    for line in output.splitlines():
        say(line)
        if m := ROW_RE.match(line):
            rows.add(m[1])
            passed += int(m[2])
            if int(m[3]):
                not_run.append(f"{m[1]}: {m[3]} skipped")
            if m[4].startswith(("TIMEOUT", "NOT RUN")):
                late.append(m[1])
            elif m[4].startswith("NO DATA"):
                empty.append(f"{m[1]} (NO DATA)")
            elif not int(m[2]):
                empty.append(f"{m[1]} (nothing passed)")
        elif line.startswith("NEW FAILURE "):
            failed.append(line[len("NEW FAILURE "):].split(": ", 1)[0])
        elif line.startswith("!! "):
            unfinished.append(line[3:])
    again = {line.split()[3][:-3].replace("/", ".") for line in output.splitlines()
             if line.startswith("PASSED ON RERUN: ")}
    failed = [f for f in failed if f.split("::")[0] not in again]
    say(f"export-check: tree tests: {passed} passed; NOT checked: {'; '.join(not_run) or 'nothing'}.")
    if failed:
        return FAIL, ", ".join(failed)
    if late:
        return CANNOT, ("the tree tests hit their time limit (the PC was busy or a test hung); did not finish: "
                        f"{', '.join(late)}. Run ready again")
    if missing := [f for f in files if f not in rows]:
        return CANNOT, f"no result row for {', '.join(missing)}"
    if empty := [e for e in empty if e.split(" ", 1)[0] not in own]:   # a changed module's tests may need data
        return CANNOT, f"nothing was checked by {', '.join(empty)}"
    if code == 0 and passed:
        return PASS, ""
    return CANNOT, "; ".join(unfinished) or f"the test runner exited {code} with {passed} passed (lines above)"


# ---- the parent: export, run the child, remove the export ----

def sweep(deploy, local: Path, alive, say=print, parent: Path = PARENT) -> None:
    """Remove the exports of runs that died. deploy.remove_export unlinks the borrowed folders first."""
    for d in sorted((local / parent).glob("*")):
        m = FOLDER_RE.fullmatch(d.name)
        if m and not alive(int(m[1])):
            remove(deploy, d, say, parent)


def remove(deploy, out: Path, say=print, parent: Path = PARENT) -> None:
    """deploy.remove_export for one of our folders (it checks the folder against deploy.EXPORT_DIR)."""
    # remove_export unlinks the links inside a folder; a folder that is itself a link would be emptied through it.
    if os.path.islink(out) or os.path.isjunction(out):
        say(f"export-check: WARNING: {out} is a link, not one of our folders; left alone.")
        return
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
            tree = out.with_name(out.name + "-tree")
            cmd = [str(python), str(Path(__file__).resolve()), "--child", str(out), str(local), since, sha, str(tree)]
            named: list = []   # what the tree tests named, for the refusal

            def heard(line):
                if m := TREE_WHY_RE.search(line):
                    named.append(m[1])
                say(line)

            try:
                code = runner(cmd, env, TIMEOUT_S, heard, deploy.ui_checks.kill_tree)
            finally:
                if os.path.lexists(tree):
                    cleaning = time.monotonic()
                    remove(deploy, tree, say)
                    say(f"export-check: tree cleanup {time.monotonic() - cleaning:.0f}s.")
            if code is None:
                return CANNOT, f"the checks were still running after {TIMEOUT_S}s and were killed"
            if code == PASS:
                return PASS, ""
            if code == FAIL:
                return FAIL, "; ".join(["a check failed (lines above)", *named])
            return CANNOT, "; ".join(["see the 'could not run' lines above", *named])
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


def check(deploy, base: str, sha: str, say=print, tree: Path | None = None) -> int:
    """Both checks of `deploy` (the export's module, SRC and LOCAL already set) and, given the folder for their
    clone, the tree tests, side by side."""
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
    if tree:
        workers = TREE_WORKERS if jobs else TREE_WORKERS_ALONE
        extra = {"changed": tuple(changed)} if any(c.startswith("tools/") for c in changed) else {}
        lanes["tree"] = step("tree", lambda: tree_tests(deploy.LOCAL, sha, tree, say, workers, **extra))
    if lanes:
        deploy.run_lanes(lanes)
    codes = [code for code, _ in results.values()]
    if len(codes) != len(lanes):
        return CANNOT
    return FAIL if FAIL in codes else CANNOT if CANNOT in codes else PASS


def child(argv) -> int:
    export, local, base, sha, tree = argv
    try:
        # Python put this script's folder first: a helper the commit leaves out must not be found there.
        here = Path(__file__).resolve().parent
        sys.path[:] = [p for p in sys.path if Path(p).resolve() not in (here, here.parent)]
        sys.path.insert(0, str(Path(export) / "tools"))
        import deploy
        if Path(deploy.__file__).resolve().parent != (Path(export) / "tools").resolve():
            raise RuntimeError(f"loaded {deploy.__file__}, not the export's deploy.py")
        deploy.SRC, deploy.LOCAL = Path(export), Path(local)
        return check(deploy, base, sha, tree=Path(tree))
    except BaseException as e:  # noqa: BLE001
        print(f"export-check: could not run: {type(e).__name__}: {e}", flush=True)
        return CANNOT


if __name__ == "__main__":
    if sys.argv[1:2] != ["--child"]:
        sys.exit("use: python tools/release.py export-check [<ref>] [--base <ref>]")
    sys.exit(child(sys.argv[2:]))
