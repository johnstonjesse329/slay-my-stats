"""`release.py run`: one command from ready branches to prod, with one stop for approval (site repo only).

    release.py run <branch>... [--also <sha>]   merge, check, ship to gamma, prove uploads, write the approval file
    release.py run                              continue the active release from whatever is already done
    release.py run --continue <sha7>            the approval: ship that tip to prod and check prod
    release.py run --dry-run ...                list the steps and which are done; changes nothing
    release.py waive <check> --reason "..."     accept a check that COULD NOT run (never one that failed)

Every step is "done" only from evidence read at the time (git, what the stage serves, the gamma pass file, results
recorded for this exact tip), so a run can be interrupted anywhere and started again. When the release rebuilds gamma's runs, or
changes a file a page rule of the published-number checks lists, tools/release_data_check.py runs those rules on
gamma's data (after a rebuild, gamma's nightly files are refreshed first: gamma has no nightly job) beside the suite, and prod needs it passed (see published_needed). The full test suite runs once
per release tip, alongside the gamma deploy, and prod needs it passed (it cannot be waived). The cdk diff for the
approval file starts after gamma and the upload check, beside what is left of the suite. A failed gamma intent check
stops the release only after the suite has finished and its verdict is recorded.

`release.py` starts a run apart from the calling shell (tools/detach.py): killing that shell does not stop it, and
`run` again follows it and returns its exit code.

Each run records its progress (tools/progress.py): the step, what it waits for and how it ended.

Exit codes: 0 done, 1 a step failed, 2 a step could not be checked, 3 waiting for approval. The last line says which
and gives the next command. This module never rolls prod back by itself.
"""
import contextlib
import filecmp
import importlib
import hashlib
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

import export_check
import local_game_data
import carry
import number_check
from export_check import ROW_RE
import progress
import release
import ship
import upload_check
import worktree_setup
from progress import proc_start

DONE, FAILED, UNCHECKED, APPROVAL = 0, 1, 2, 3
CMD = "python tools/release.py run"
STACK = "SlayMyStatsStack"
RETRY_AFTER_S = 65   # the upload check's account has a 60 s cooldown, which the gamma smoke test also starts
CHECKS = ("upload", "number", "published", "aws", "prod")
PUBLISHED_OUT_OF_TIME = 3   # release_data_check.py's exit code (not imported: the page rules' needs follow imports)
PUBLISHED_WORKERS = 5   # the suite beside it uses 6
PUBLISHED_BUDGET_S = {"all": 600, "some": 180}
NIGHTLY_FILES_TIMEOUT_S = 900   # build_showcase.py --write takes about 4 min
NIGHTLY = ["powershell", "-NoProfile", "-NonInteractive", "-Command",
           "Start-ScheduledTask -TaskName 'SlayMyStats daily data check' -ErrorAction Stop"]
PROD_OK_FILE = "slay-my-stats-prod-ok"   # written by deploy.py after a prod deploy's last step
CDK_TIMEOUT_S = 600
PROD_CHECK_TIMEOUT_S = 300
END_WAIT_S = 30
TIMED_OUT = 124
APPROVAL_EXPORTS = Path("local_data") / "deploy-build-approval"

# What can change the signed-in upload path: the stack, the site's upload page script, and every tracked file the
# ingest Lambda's bundle is built from (slay_my_stats_stack.py: INGEST_COPIED_*, _CopyIngestSources,
# _ingest_asset_hash, SYNERGY_SOURCES, and the modules those build scripts import). The ignored game data they also
# read can never appear in a diff. test_release_run.py fails when the stack names a file that is not here.
LAMBDA_INPUTS = (
    "run.py", "relic_rolls.py", "shop_prices_seed.py", "shop_balance.py", "relic_prices.json", "card_shop.json", "build_site.py", "card_versions.json", "card_variants.json", "mod_advice.json", "event_catalog.json",
    "tools/game_builds.py", "tools/game_builds_policy.json", "tools/game_data_resolver.py",
    "tools/build_measured_cards.py", "tools/build_known_ids.py", "tools/retired_ids.json",
    "tools/synergy_precision.py", "tools/pick_model/cards.py", "tools/pick_model/solves.json",
    "tools/power_curve/derive_telemetry.py", "tools/power_curve/fight_hp.py", "tools/power_curve/concoct_checked.json",
    "tools/power_curve/kept.py",
    "tools/power_curve/fight_demand.py",
    "tools/power_curve/archetypes.py", "tools/power_curve/power_curve.py", "tools/power_curve/approaches.py",
    "tools/power_curve/gamma_curves.py",
)
UPLOAD_DIRS = ("infra/",)
UPLOAD_FILES = (*LAMBDA_INPUTS, "site/upload.js", "site/pages/upload.html", "site/boot.js")


def infra_change(name: str) -> bool:
    """Whether a changed file is part of what infra deploys; its tests are not."""
    return name.startswith(UPLOAD_DIRS) and not name.startswith("infra/tests/")


class Stop(Exception):
    def __init__(self, code: int, why: str, nxt: str = CMD):
        super().__init__(why)
        self.code, self.why, self.nxt = code, why, nxt


class IntentStop(Stop):
    """An intent check that did not pass; the deploy before it did."""


class Runner:
    """Every program a run starts goes through here (tests replace it)."""

    def run(self, cmd: list, cwd, env=None, capture: bool = False, timeout: float | None = None) -> tuple[int, str]:
        """Output goes straight to the console unless `capture`, which returns stdout and stderr together.
        After `timeout` seconds the program and everything it started are ended: TIMED_OUT."""
        p = self._popen(cmd, cwd, env, capture, timeout)
        return (127, "") if p is None else self._collect(p, timeout)

    def begin(self, cmd: list, cwd, env, timeout: float) -> "Captured":
        """`run` with capture, in the background. The output is only ever held in memory. On Windows it and what it
        starts run below normal priority, so what runs beside it is not slowed."""
        low = getattr(subprocess, "BELOW_NORMAL_PRIORITY_CLASS", 0)   # 0 elsewhere
        return Captured(self._popen(cmd, cwd, env, True, timeout, low), lambda p: self._collect(p, timeout))

    def _popen(self, cmd, cwd, env, capture, timeout, flags: int = 0) -> subprocess.Popen | None:
        exe = shutil.which(cmd[0]) or cmd[0]
        sys.stdout.flush()
        try:
            return subprocess.Popen([exe, *cmd[1:]], cwd=cwd, env=env, stdin=subprocess.DEVNULL, text=True,
                                    encoding="utf-8", errors="replace", stdout=subprocess.PIPE if capture else None,
                                    stderr=subprocess.STDOUT if capture else None,
                                    start_new_session=timeout is not None and os.name != "nt", creationflags=flags)
        except OSError:
            return None

    def _collect(self, p: subprocess.Popen, timeout: float | None) -> tuple[int, str]:
        with p:
            try:
                out, _ = p.communicate(timeout=timeout)
            except subprocess.TimeoutExpired:
                from run_tests import kill_tree
                kill_tree(p)
                return TIMED_OUT, ""
            except BaseException:
                p.kill()
                raise
        return p.returncode, out or ""

    def start(self, cmd: list, cwd, env, log) -> "Background":
        """Start `cmd` in the background with all its output in `log`. OSError when it cannot start."""
        exe = shutil.which(cmd[0]) or cmd[0]
        with open(log, "wb") as out:
            return Background(subprocess.Popen([exe, *cmd[1:]], cwd=cwd, env=env, stdin=subprocess.DEVNULL,
                                               stdout=out, stderr=subprocess.STDOUT,
                                               start_new_session=os.name != "nt"))


class Background:
    def __init__(self, proc):
        self.proc, self.pid = proc, proc.pid

    def wait(self) -> int:
        return self.proc.wait()

    def kill(self) -> None:
        """End this process and everything it started, nothing else."""
        if self.proc.poll() is None:
            from run_tests import kill_tree
            kill_tree(self.proc)


class Captured:
    """A captured program running in the background, read by a thread so its pipe never fills."""

    def __init__(self, proc, collect):
        self.proc, self.result, self.error = proc, (127, ""), None
        self.started = self.ended = time.monotonic()
        self.thread = None
        if proc is not None:
            try:
                self.thread = threading.Thread(target=self._read, args=(collect,), daemon=True)
                self.thread.start()
            except BaseException:   # no reader, so nobody else could end it
                from run_tests import kill_tree
                kill_tree(proc)
                raise

    def _read(self, collect) -> None:
        try:
            self.result = collect(self.proc)
        except BaseException as e:  # noqa: BLE001 -- raised again in wait()
            self.error = e
        self.ended = time.monotonic()

    def wait(self) -> tuple[int, str]:
        while self.thread and self.thread.is_alive():
            self.thread.join(1)   # in slices, so Ctrl+C gets through
        if self.error:
            raise self.error
        return self.result

    def kill(self) -> None:
        """End the program and everything it started, if it is still running."""
        if self.proc is not None and self.proc.poll() is None:
            from run_tests import kill_tree
            kill_tree(self.proc)
        if self.thread:
            self.thread.join(END_WAIT_S)

    def seconds(self) -> float:
        return (time.monotonic() if self.thread and self.thread.is_alive() else self.ended) - self.started


class Diff:
    """One cdk diff on its own clean export. `key` is what it compares: (tip, base, what prod serves)."""

    def __init__(self, run: "Run", c: dict, key: tuple | None):
        self.run, self.key = run, key
        self.export, self.out_dir, self.child, self.error = None, None, None, None
        env = _env()
        venv = run.main_dir / "infra" / ".venv" / ("Scripts" if os.name == "nt" else "bin")
        env["PATH"] = f"{venv}{os.pathsep}{env.get('PATH', '')}"
        env["SMS_PICK_LAYER_CACHE"] = str(run.main_dir / "local_data" / "layer-cache")
        run.say("run: cdk diff on a clean export (a few minutes; only its resource lines are kept)...")
        try:
            export = run.export(c["tip"])
            self.out_dir = export.__enter__()
            self.export = export
            self.child = run.runner.begin(["cdk", "diff", STACK, "--no-color"], self.out_dir / "infra", env,
                                          timeout=CDK_TIMEOUT_S)
        except (Exception, SystemExit) as e:  # noqa: BLE001 -- held for result(): a suite may be running
            self.error = e
        except BaseException:
            self.close()
            raise

    def result(self) -> tuple[int | None, str, list[str]]:
        """(exit code, output, masked error lines). Waits for the diff, then removes its export."""
        try:
            if self.error:
                raise self.error
            rc, out = self.child.wait()
            errors = error_lines(out, context_values(self.out_dir / "infra" / "cdk.context.json"))
            self.close(strict=True)
            return rc, out, errors
        except Exception as e:  # noqa: BLE001 -- no export, no verdict
            self.run.say(f"run: the export for cdk diff failed: {type(e).__name__}")
            return None, "", []
        finally:
            self.close()

    def close(self, strict: bool = False) -> None:
        """End the program if it still runs and remove the export. Safe to call again. A removal that raises is
        only logged, unless `strict`."""
        if self.child:
            self.child.kill()
        export, self.export = self.export, None
        if export:
            try:
                export.__exit__(None, None, None)
            except Exception as e:  # noqa: BLE001 -- a leftover export is swept by the next one
                if strict:
                    raise
                self.run.say(f"run: the export for cdk diff was not removed: {type(e).__name__}")


def alive(r: dict) -> bool:
    """Whether the suite a "running" result names is still that process."""
    return bool(r.get("started")) and proc_start(r["pid"]) == r["started"]


def end_tree(pid: int) -> None:
    """End a suite an earlier run started, and everything it started."""
    if os.name == "nt":
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(pid)], capture_output=True, check=False)
    else:
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.killpg(pid, signal.SIGKILL)


def end_suites(repo, keep_tip: str | None = None, say=print) -> None:
    """End every suite recorded as running (but not one for `keep_tip`) and drop its "running" record. Refused when
    one does not end, so the caller leaves the release worktree as it is."""
    def recorded(data):
        for c in (data.get("release"), *data.get("history", [])):
            r = ((c or {}).get("checks") or {}).get("tests") or {}
            if r.get("verdict") == "running" and r.get("tip") != keep_tip:
                yield c, r

    found = list(recorded(release.read_state(repo)))
    for _, r in found:
        if not alive(r):
            continue
        say(f"run: ending the test suite still running for {r['tip'][:7]}.")
        end_tree(r["pid"])
        end = time.monotonic() + END_WAIT_S
        while alive(r):
            if time.monotonic() > end:
                raise release.Refused(f"the test suite still running for {r['tip'][:7]} (pid {r['pid']}) did not "
                                      "end, so the release worktree was not changed.")
            time.sleep(0.5)
        progress.close_for(r["pid"], f"ended for another release tip than {r['tip'][:7]}", repo)
    if found:
        with release.queue(repo) as data:
            for c, _ in list(recorded(data)):
                del c["checks"]["tests"]


def same_base(r: dict, base: str, tip: str) -> bool:
    """Whether a suite record's --base still holds. Once prod's branch is the tip, the base it had is gone for good."""
    return bool(r.get("base")) and (r["base"] == base or base == tip)


def log_result(r: dict) -> int | None:
    """What the last line of a suite's log says: 0 green, 1 not green, None when the suite wrote no result."""
    try:
        lines = Path(r["log"]).read_text(encoding="utf-8", errors="replace").rstrip().splitlines()
    except (KeyError, OSError):
        return None
    return {"RESULT: green": 0, "RESULT: not green": 1}.get(lines[-1] if lines else "")


class Adopted:
    """A suite an earlier run left going. Its exit code is gone, so the log's last line is the verdict."""

    def __init__(self, r: dict, sleep):
        self.r, self.pid, self.sleep = r, r["pid"], sleep

    def wait(self) -> int | None:
        """0 green, 1 not green, None when the log cannot tell."""
        while alive(self.r):
            self.sleep(5)
        return log_result(self.r)

    def kill(self) -> None:
        if alive(self.r):
            end_tree(self.pid)


def _env() -> dict:
    env = dict(os.environ)
    ship.default_aws_profile(env)
    return env


# ---- the record: results and waivers for one tip ----

def upload_needed(repo, c: dict) -> bool:
    main = release.rev(repo, f"origin/{release.settings(repo)['BASE']}")
    names = release.changed_files(repo, main, c["tip"])
    return any(n in UPLOAD_FILES or infra_change(n) for n in names)


def ask_worktree(wt: Path, expression: str, arg=None):
    """`expression` (which may use `arg`) worked out by the release worktree's own tools/, so it is the code the
    release ships and not the checkout running it: a release may change what counts as a rebuild or a page rule."""
    code = ("import json, sys; sys.path.insert(0, 'tools'); arg = json.load(sys.stdin); "
            f"print(json.dumps({expression}))")
    r = subprocess.run([sys.executable, "-c", code], cwd=wt, input=json.dumps(arg), capture_output=True, text=True,
                       timeout=120)
    if r.returncode:
        raise RuntimeError((r.stderr.strip().splitlines() or [f"exit {r.returncode}"])[-1])
    return json.loads(r.stdout.splitlines()[-1])


def rebuild_inputs(wt: Path) -> dict:
    """deploy.profile_rebuild_inputs() of the release worktree: what its deploy compares a rebuild marker with."""
    return ask_worktree(wt, "__import__('deploy').profile_rebuild_inputs()")


def page_rules_of(wt: Path, files: list) -> list[str]:
    """page_rules as the release worktree has it."""
    return ask_worktree(wt, "__import__('release_run').page_rules(arg)", files)


def page_rules(files: list) -> list[str]:
    """The page rules (registry.BRANCH_CODE) that list one of `files`, or all of them when the checks' own code
    changed. Not registry.select: it runs every rule for a file no rule lists."""
    here = Path(__file__).resolve().parent
    for folder in (here.parent, here, here / "power_curve"):   # what the rules import
        if str(folder) not in sys.path:
            sys.path.append(str(folder))
    from number_checks import registry
    files = [f for f in files if not registry.irrelevant(f)]   # docs and tests change no figure
    if any(registry.checks_changed(f) and not f.endswith(".json") for f in files):
        return sorted(registry.BRANCH_CODE)
    return sorted(r.name for r in registry.all_rules() if r.name in registry.BRANCH_CODE
                  and any(registry.matches(f, p) for f in files for p in registry.needs_of(r)))


def published_needed(repo, c: dict, wt: Path, patch_owed: bool = False) -> tuple | None:
    """Which published-number rules this release needs: ("all", []) when it rebuilds runs, ("some", rules) for the
    page rules whose files it changed, None when neither. Right only before prod ships: the markers match after."""
    try:
        inputs = rebuild_inputs(wt)
    except Exception as e:  # noqa: BLE001
        raise Stop(UNCHECKED, f"whether this release rebuilds runs is unknown: its rebuild inputs cannot be read "
                              f"({type(e).__name__}).")
    prod = ship.read_rebuild_marker("prod")
    if prod is None:   # missing and unreadable look the same, and neither means "no rebuild"
        raise Stop(UNCHECKED, "whether this release rebuilds runs is unknown: prod's rebuild marker cannot be read.")
    import deploy
    # deployed without a rebuild
    patched = prod.get("patch_owed") == inputs or (patch_owed and deploy.parser_moved(prod, inputs))
    if not patched and (prod.get("rolled_back") or prod != inputs):
        return "all", []
    base = release.rev(repo, f"origin/{release.settings(repo)['BASE']}")
    files = release.changed_files(repo, base, c["tip"])
    try:
        rules = page_rules_of(wt, files)
    except Exception as e:  # noqa: BLE001
        raise Stop(UNCHECKED, f"which page rules this release needs is unknown ({e}).")
    return ("some", rules) if rules else None


def settled(c: dict, name: str, base: str | None = None) -> bool:
    """A "passed" result for this tip, or a waiver for this tip of one that could not run (or of a prod failure that
    is only one-off events. With `base` (for "tests"), a pass against another base does not count."""
    r = (c.get("checks") or {}).get(name) or {}
    r = r if r.get("tip") == c["tip"] else {}
    if r.get("verdict") == "passed" and (base is None or same_base(r, base, c["tip"])):
        return True
    w = (c.get("waivers") or {}).get(name) or {}
    return w.get("tip") == c["tip"] and waivable(name, r)


def waivable(name: str, r: dict) -> bool:
    if name == "tests":
        return False
    return r.get("verdict") != "failed" or (name == "prod" and r.get("events_only") is True)


# ---- the full test suite ----

FAILING = re.compile(r"^(NEW FAILURE |!! |\s+(NOT RUN|TIMEOUT): )")


def game_data_files(src: Path) -> list[Path]:
    files = [src / n for n in (*worktree_setup.REQUIRED, *worktree_setup.COPY_ONLY)]
    return files + (sorted(src.glob(local_game_data.SNAPSHOTS)) or [src / local_game_data.SNAPSHOTS])


def data_fingerprint(src: Path) -> str:
    """A hash of everything copy_game_data copies from `src`, run logs included."""
    logs = (f for d in local_game_data.RUN_LOG_DIRS for f in (src / d).rglob("*") if f.is_file())
    total = hashlib.sha256()
    for f in sorted([*game_data_files(src), *logs]):
        got = hashlib.sha256(f.read_bytes()).hexdigest() if f.is_file() else "missing"
        total.update(f"{f.relative_to(src).as_posix()} {got}\n".encode())
    return total.hexdigest()


def copy_game_data(src: Path, wt: Path) -> None:
    """The ignored inputs the tests read, as plain copies; a release worktree has none of its own."""
    files = game_data_files(src)
    missing = [f.relative_to(src).as_posix() for f in files if not f.is_file()]
    if missing:
        raise Stop(UNCHECKED, f"the full test suite needs files the main checkout {src} does not have: "
                              f"{', '.join(missing)}.")
    try:
        local_game_data.copy_run_logs(src, wt)
    except local_game_data.RunLogError as e:
        raise Stop(UNCHECKED, f"the full test suite cannot get its run logs: {e}")
    for f in files:
        to = wt / f.relative_to(src)
        if not to.is_file() or not filecmp.cmp(f, to, shallow=False):
            to.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(f, to)


SHOWN = ("PASSED ON RERUN:", "NO TEST SEES:", "CARRIED:")   # lines of a green suite a person still has to read


def tests_verdict(rc: int, text: str) -> str:
    lines = text.splitlines()
    if not any(x.startswith("TOTAL collected=") for x in lines):
        return "unchecked"
    if rc != 0:
        return "failed"
    return "unchecked" if any(x.startswith(("NO DATA:", "NO RUN LOGS:")) for x in lines) else "passed"


def suite_scope(repo, base: str, tip: str, files: list) -> list[str] | None:
    """The domains a release's changes touch: its tests are picked from those changes (None in a repo with no domain
    map). Stops on a file no domain owns, so that the map gets it; nothing here ever turns into the full suite."""
    try:
        check_domains = release.domain_map(repo, tip)
        if not check_domains:
            return None
        bad = check_domains.unmapped(files)
        if not bad:
            return sorted({check_domains.domain_of(f) for f in files}) or ["no file changes"]
    except Exception:
        return ["areas unknown"]
    raise Stop(FAILED, f"{check_domains.unmapped_message(bad)}.")


def suite_name(r: dict) -> str:
    """What a suite record ran (or runs): "full suite" or "scoped: <domains>"."""
    scope = r.get("scope")
    return f"scoped: {', '.join(scope)}" if scope else "full suite"


def suite_said(r: dict) -> str:
    return f"tests ({suite_name(r)})" if r.get("scope") else "full test suite"


def approval_written(c: dict) -> bool:
    a = c.get("approval") or {}
    return a.get("tip") == c["tip"] and Path(a.get("path", "")).is_file()


def prod_refusal(repo, c: dict) -> str:
    """check_ship's prod gate: why this release may not go to prod, or ""."""
    fix = f"Run: {CMD}"
    if not settled(c, "tests", release.rev(repo, f"origin/{release.settings(repo)['BASE']}")):
        r = (c.get("checks") or {}).get("tests")
        if not r:   # nothing ran yet: name what this release's files would run
            base = release.settings(repo)["BASE"]
            try:
                r = {"scope": suite_scope(repo, f"origin/{base}", c["tip"],
                                          release.changed_files(repo, f"origin/{base}", c["tip"]))}
            except Stop:
                r = {}
        missing = suite_said(r)
        return f"release {c['id']} has no passing {missing} run for tip {c['tip'][:7]}. {fix}"
    if upload_needed(repo, c) and not settled(c, "upload"):
        return f"release {c['id']} touches the upload path and has no passing upload check for tip {c['tip'][:7]}. {fix}"
    if not settled(c, "published"):
        need = c.get("published") or {}
        if need.get("tip") != c["tip"]:
            return (f"release {c['id']} has no answer yet on whether tip {c['tip'][:7]} needs the published numbers "
                    f"check. {fix}")
        if need.get("gate") != "none":
            return f"release {c['id']} has no passing published numbers check for tip {c['tip'][:7]}. {fix}"
    if not approval_written(c):
        return f"no approval file was written for release {c['id']} tip {c['tip'][:7]}. {fix}"
    return ""


def status_lines(c: dict) -> list[str]:
    if c.get("state") != "deployed" or not c.get("approval") or settled(c, "prod"):
        return []
    r = (c.get("checks") or {}).get("prod") or {}
    what = {"failed": "found a NEW problem", "unchecked": "COULD NOT CHECK"}.get(r.get("verdict"), "has not run")
    ok = "a one-off event" if r.get("events_only") else "an unchecked"
    return [f"  !!! PROD IS DEPLOYED and the prod comparison {what}: {r.get('detail', '')}".rstrip(": "),
            f"      Run `{CMD}` until it passes (or a person waives {ok} result)."]


def update(repo, c: dict, change) -> dict:
    """Apply `change(release)` to the queue, refusing if the release was replaced meanwhile. Returns it."""
    with release.queue(repo) as data:
        cur = data.get("release")
        if not cur or cur["id"] != c["id"] or cur["tip"] != c["tip"]:
            raise release.Refused("the release changed while the run was working; nothing was recorded.")
        change(cur)
        return cur


def record(repo, c: dict, name: str, verdict: str, detail: str, **extra) -> dict:
    entry = {"tip": c["tip"], "verdict": verdict, "at": release.now(), "detail": detail, **extra}
    return update(repo, c, lambda cur: cur.setdefault("checks", {}).__setitem__(name, entry))


def cmd_waive(repo, check: str, reason: str, say=print) -> int:
    """For a person. An agent must not run this on its own."""
    if check not in CHECKS:
        raise release.Refused(f"no such check {check!r}; one of: {', '.join(CHECKS)}.")
    if not reason.strip():
        raise release.Refused("--reason is required.")
    c = release.read_state(repo).get("release")
    r = ((c or {}).get("checks") or {}).get(check) or {}
    if not c or r.get("tip") != c["tip"] or r.get("verdict") not in ("unchecked", "failed") or not waivable(check, r):
        raise release.Refused(f"only a check that COULD NOT run on the current tip (or a prod failure that is only "
                              f"one-off events) can be waived; {check} is {r.get('verdict', 'not run')}. Run: {CMD}")
    w = {"tip": c["tip"], "reason": reason.strip(), "at": release.now()}
    update(repo, c, lambda cur: cur.setdefault("waivers", {}).__setitem__(check, w))
    say(f"release: {check} waived for tip {c['tip'][:7]} ({reason.strip()}). A waiver is a person's decision: "
        "an agent must not run this on its own.")
    return 0


# ---- cdk diff ----

LINE = re.compile(r"^\[[+~-]\] ")


def aws_lines(output: str) -> list[str]:
    """Only the resource markers and the section headings of a cdk diff; never a property value."""
    out = []
    for line in output.splitlines():
        line = line.rstrip()
        if LINE.match(line):   # "[+] Output name id: {value}" carries a value: cut at the colon
            out.append(line.split(": ", 1)[0].split("{", 1)[0].rstrip(" :"))
        elif line == "Resources" or line in ("IAM Statement Changes", "IAM Policy Changes"):
            out.append(line)
    return out


def context_values(f: Path) -> list[str] | None:
    """Every string in a cdk.context.json, longest first; None when it cannot be read."""
    try:
        todo, found = [json.loads(f.read_text(encoding="utf-8-sig"))], set()
    except (OSError, ValueError):
        return None
    while todo:
        v = todo.pop()
        if isinstance(v, (dict, list)):
            todo += v.values() if isinstance(v, dict) else v
        elif isinstance(v, str) and v:
            found.add(v)
    return sorted(found, key=len, reverse=True)


ERROR_LINE = re.compile(r"^\s*(❌|Error|.*Error:)")


def error_lines(output: str, values: list | None) -> list[str]:
    """The error lines of a failed cdk run, every context value masked; none when the values are unknown."""
    if values is None:
        return []
    out = []
    for line in output.splitlines():
        if ERROR_LINE.match(line):
            for v in values:
                line = line.replace(v, "***")
            out.append(line.rstrip()[:160])
    return out


def healthy(before: dict) -> list[str]:
    """What the before report could not read (crashed or SKIPped); empty when it can be compared against. An unread
    check found only after shipping could do nothing but be waived."""
    bad = [f"{r['name']}: {r['evidence']}" for r in before["checks"] if r.get("crashed") or r.get("status") == "SKIP"]
    return bad + (["check list: a check was dropped or renumbered"] if before.get("dropped") else [])


# ---- the run ----

class Run:
    def __init__(self, repo, say=print, runner=None, sleep=time.sleep, allow_unfinished: bool = False,
                 all_tests: str = ""):
        self.all_tests = all_tests   # why this release needs every test; "" runs only what its changes need
        self.repo, self.say, self.sleep = Path(repo), say, sleep
        self.allow_unfinished = allow_unfinished
        self.patch_owed, self.allow_rebuild = False, ""
        self.runner = runner or Runner()
        self.cfg = release.settings(repo)
        self.main_dir = release.common_dir(repo).parent
        self.py = ship.venv_python()
        self.watching, self.moved, self.suite_base = False, "", ""   # the suite this run waits for
        self.data, self.kept = "", []
        self.scope, self.data = None, ""
        self.job = progress.OFF

    def daily_warning(self) -> str:
        """The daily test run's and daily data check's warnings, one line each, or "". They never block or change
        a verdict."""
        lines = []
        for module, what, result in (("daily_data_check", "daily data check", "daily data check"),):
            try:
                folder = self.main_dir / "local_data" / module
                line = importlib.import_module(module).warning_line(folder)
            except Exception as e:  # noqa: BLE001
                line = f"the {result} result could not be read ({type(e).__name__})."
            if line:
                lines.append(f"WARNING ({what}): {line}")
        return "\n".join(lines)

    # evidence

    def rel(self) -> dict | None:
        return release.read_state(self.repo).get("release")

    def origin(self, key: str) -> str:
        return release.rev(self.repo, f"origin/{self.cfg[key]}")

    def served(self, stage: str) -> str:
        try:
            return release.served_sha(self.repo, stage)
        except release.Refused as e:
            raise Stop(UNCHECKED, f"could not read what {stage} serves: {e}")

    def passed(self, stage: str, tip: str) -> bool:
        """deploy.py's own record that every step of a deploy of `tip` to `stage` passed."""
        f = release.common_dir(self.repo) / (release.GAMMA_OK_FILE if stage == "gamma" else PROD_OK_FILE)
        return f.is_file() and f.read_text(encoding="utf-8").strip() == tip

    def merged(self, names: list) -> bool:
        c = self.rel()
        if not c or set(c["members"]) != set(names) or c.get("kind") == "undo":
            return False
        entries = release.read_state(self.repo)["entries"]
        if any(n in entries and entries[n]["state"] == "ready" and entries[n]["sha"] != c["members"][n]
               for n in names):
            return False
        if c["state"] == "deployed":
            return True
        gamma = self.origin("GAMMA")
        return c["state"] == "active" and (c["base"] == gamma or c["tip"] == gamma)

    # programs

    def worktree_path(self, c: dict) -> Path:
        return Path(c.get("worktree") or self.main_dir.parent / f"{self.main_dir.name}-release")

    def head_moved(self, c: dict) -> str:
        """Why the release worktree is not on the tip, or "". Checks nothing out."""
        wt = self.worktree_path(c)
        if not wt.exists():
            return "the release worktree is gone"
        head = release.rev(wt, "HEAD")
        return "" if head == c["tip"] else f"the release worktree's HEAD was {head[:7]}, not the tip {c['tip'][:7]}"

    def worktree(self, c: dict) -> Path:
        """The release worktree, on the release's tip."""
        wt = self.worktree_path(c)
        moved = self.head_moved(c)
        if moved:
            if self.watching:
                self.moved = moved   # finish_tests must not take this suite's result
            else:
                end_suites(self.repo, say=self.say)
            release.prepare_worktree(self.repo, wt, c["tip"])
        return wt

    def tool(self, c: dict, name: str, *args, capture: bool = False, timeout: float | None = None) -> tuple[int, str]:
        wt = self.worktree(c)
        self.say(f"run: tools/{name} {' '.join(args)}")
        return self.runner.run([self.py, str(wt / "tools" / name), *args], wt, _env(), capture, timeout=timeout)

    def dirty(self, wt: Path) -> list[str]:
        """Uncommitted tracked or untracked files in `wt` (ignored ones are fine)."""
        return release.glines(wt, "status", "--porcelain", "--untracked-files=all")

    def stop_tests(self, started: tuple | None) -> None:
        """This run is giving up: end the suite and drop its "running" record, unless it already has its result."""
        if not started or not started[0]:
            return
        running = proc_start(started[0].pid) is not None  # one that had already died did not end on purpose
        started[0].kill()
        if running:
            progress.close_for(started[0].pid, "the release run gave up", self.repo)
        c = self.rel()
        r = ((c or {}).get("checks") or {}).get("tests") or {}
        if r.get("verdict") == "running" and log_result(r) is None:
            with contextlib.suppress(release.Refused):
                update(self.repo, c, lambda cur: cur["checks"].pop("tests", None))

    # steps

    def start_tests(self) -> tuple | None:
        """(handle, log) of the full suite for this tip, None when it already passed. A handle of None could not
        start. A suite an earlier run left going for this tip is waited for, or its result read if it has finished,
        not started again."""
        c = self.rel()
        base = self.origin("BASE")
        done = (c.get("checks") or {}).get("tests") or {}
        # a request for every test is met only by a record of every test
        if settled(c, "tests", base) and not (self.all_tests and done.get("scope")):
            self.say(f"run: {suite_said((c.get('checks') or {}).get('tests') or {})}: done.")
            return None
        self.job.step("tests start")
        end_suites(self.repo, c["tip"], self.say)
        r = (c.get("checks") or {}).get("tests") or {}
        if self.all_tests and r.get("verdict") == "running" and r.get("scope"):
            end_suites(self.repo, say=self.say)
        elif r.get("verdict") == "running" and r.get("tip") == c["tip"]:
            running = alive(r)
            if running or log_result(r) is not None:
                why = self.head_moved(c) or ("" if same_base(r, base, c["tip"]) else "it ran against another base")
                if why:
                    self.say(f"run: not using the test suite from an earlier run: {why}.")
                    end_suites(self.repo, say=self.say)
                else:
                    self.say(f"run: the {suite_said(r)} from an earlier run {'is still going' if running else 'has finished'} "
                             f"(output in {r['log']}).")
                    self.watching, self.suite_base, self.scope = True, r["base"], r.get("scope")
                    self.data = r.get("data")
                    return Adopted(r, self.sleep), Path(r["log"])
        wt = self.worktree(c)
        dirty = self.dirty(wt)
        if dirty:
            raise Stop(FAILED, f"the release worktree {wt} has uncommitted files, so the suite would not test the "
                               f"release: {'; '.join(dirty[:10])}.")
        log = self.main_dir / "output" / "releases" / f"{c['id']}.tests-{os.getpid()}.log"
        log.parent.mkdir(parents=True, exist_ok=True)
        files = release.changed_files(self.repo, self.origin("BASE"), c["tip"])
        scope = suite_scope(self.repo, self.origin("BASE"), c["tip"], files)
        if not (self.all_tests or "").strip():   # asked before gamma is deployed, not by the suite running beside it
            rc, out = self.runner.run([self.py, str(wt / "tools" / "run_tests.py"), "--changed", base, "--size-only"],
                                      wt, _env(), True)
            out = out or ""
            # an older tip's runner knows no --size-only and has no size rule; any other refusal stops here
            if rc and not re.search(r"unrecognized arguments: .*--size-only", out):
                raise Stop(FAILED, "the tests for this release cannot start, so gamma is not deployed: "
                                   + (out[out.index("ERROR:"):] if "ERROR:" in out else out).strip())
        # --base: prod's commit before this release, so the tool tests its changes need are picked. --changed: only
        # what the changes since it need (--release: --base gives a release its place in the queue, --changed does not)
        try:
            log.unlink(missing_ok=True)   # an earlier run's summary must never be read as this one's
            copy_game_data(self.main_dir, wt)
            full = (self.all_tests or "").strip()
            self.scope = None if full else scope
            args = ["--workers", "6", "--deadline", "1500", "--release",
                    *(["--all", "--reason", full] if full else ["--changed", base])]
            if full:
                self.say(f"run: FULL SUITE requested: {full}")
            args += self.carried(c, wt, base, log)
            self.say(f"run: tools/run_tests.py {' '.join(args)} (in the background, "
                     f"it may wait its turn behind other test runs; output in {log})")
            handle = self.runner.start([self.py, str(wt / "tools" / "run_tests.py"), *args], wt,
                                       {**_env(), progress.PARENT_VAR: c["id"]}, log)
            record(self.repo, c, "tests", "running", f"run_tests.py running, log {log}", pid=handle.pid,
                   started=proc_start(handle.pid), log=str(log), base=base, scope=scope)
            self.watching, self.suite_base = True, base
        except OSError as e:
            self.say(f"run: the full test suite could not start: {e}")
            handle = None
        return handle, log

    def passes_file(self) -> Path:
        """The last suite's passes, kept across releases: a fix makes a new release id."""
        return release.common_dir(self.repo) / "suite-passes.json"

    def carried(self, c: dict, wt: Path, base: str, log: Path) -> list[str]:
        """run_tests.py arguments that skip the files whose pass on an earlier commit still holds (tools/carry.py)."""
        self.data, self.kept = data_fingerprint(self.main_dir), []
        old = carry.load(self.passes_file())
        if self.all_tests or not old.get("passed") or (old.get("base"), old.get("data")) != (base, self.data):
            return []
        try:
            changed = release.glines(self.repo, "diff", "--name-only", "--no-renames", old["tip"], c["tip"])
            kept, why = carry.keep(wt, old["passed"], changed)
        except Exception as e:  # noqa: BLE001 - unknown means run them again
            kept, why = set(), f"the earlier passes could not be judged ({type(e).__name__})"
        if why:
            self.say(f"run: no test pass of {old['tip'][:7]} is carried: {why}.")
        if not kept:
            return []
        self.kept = sorted(kept)
        self.say(f"run: carrying {len(kept)} of {len(old['passed'])} test file passes from {old['tip'][:7]}.")
        path = log.with_suffix(".carried.json")
        path.write_text(json.dumps(self.kept), encoding="utf-8")
        return ["--carried", str(path)]

    def keep_passes(self, c: dict, base: str, text: str) -> None:
        rows = (ROW_RE.match(x) for x in text.splitlines())
        passed = {m[1] for m in rows if m and m[4].strip() == "OK"}
        passed |= {x.split()[3] for x in text.splitlines() if x.startswith("PASSED ON RERUN: ")}
        write = {"tip": c["tip"], "base": base, "data": self.data, "passed": sorted(passed | set(self.kept))}
        self.passes_file().write_text(json.dumps(write), encoding="utf-8")

    def finish_tests(self, started: tuple | None) -> None:
        if not started:
            return
        handle, log = started
        c = self.rel()
        rc = 127
        self.job.step("tests")
        if handle:
            said = suite_said({"scope": self.scope})
            self.say(f"run: waiting for the {said}...")
            self.job.waiting(f"the {said} (pid {handle.pid})")
            rc = handle.wait()
            self.job.resumed()
        text = log.read_text(encoding="utf-8", errors="replace") if handle and log.is_file() else ""
        verdict = "unchecked" if rc is None else tests_verdict(rc, text)
        detail = f"run_tests.py exit {'unknown' if rc is None else rc}, log {log}"
        moved = (self.moved or self.head_moved(c)) if handle else ""
        dirty = self.dirty(self.worktree_path(c)) if handle and not moved else []
        if moved:
            verdict, detail = "unchecked", f"{moved}, log {log}"
            self.say(f"run: {detail}")
        elif dirty:
            verdict, detail = "unchecked", f"the release worktree was changed ({'; '.join(dirty[:10])}), log {log}"
            self.say(f"run: {detail}")
        partial = re.search(r"^PARTIAL RUN: .*\((\d+ of \d+)\), not the full suite", text, re.MULTILINE)
        said = suite_said({"scope": self.scope})
        if handle and not (moved or dirty) and self.data and verdict != "unchecked":
            self.keep_passes(c, self.suite_base, text)
        record(self.repo, c, "tests", verdict, detail, base=self.suite_base, log=str(log),
               notes=[x for x in text.splitlines() if x.startswith(SHOWN)], scope=self.scope, ran=partial[1] if partial and self.scope else None)
        for line in [x for x in text.splitlines() if x.startswith(SHOWN)]:
            self.say(f"  {line}")
        if verdict == "passed":
            self.say(f"run: {said}: passed.")
            return
        for line in [x for x in text.splitlines()
                     if FAILING.match(x) or x.startswith(("NO DATA:", "NO RUN LOGS:"))][:30]:
            self.say(f"  {line}")
        if verdict == "failed":
            raise Stop(FAILED, f"the full test suite FAILED (log: {log}).")
        if rc == 0 and not (moved or dirty) and any(x.startswith("NO RUN LOGS:") for x in text.splitlines()):
            raise Stop(UNCHECKED, "the full test suite skipped the real-run tests because their logs are missing "
                                  f"(log: {log}).")
        raise Stop(UNCHECKED, f"the full test suite reached no verdict (exit {rc}, log: {log}).")

    def moved_since(self, c: dict) -> str:
        """What is no longer what the running suite was started for, or "". A failed fetch is not a move: the checks
        go on with what was last fetched, and finish_tests() and settled() still guard the result."""
        try:
            release.fetch_all(self.repo)
        except release.Refused as e:
            self.say(f"run: could not fetch, so a newer gamma or base would not be seen: {e}")
        try:
            moved = self.moved or self.head_moved(c)
            if moved:
                return moved
            cur = self.rel()
            if not cur or cur["id"] != c["id"] or cur["tip"] != c["tip"] or cur["state"] != "active":
                return "the release changed"
            gamma = self.origin("GAMMA")
            if gamma != c["tip"]:
                return f"gamma moved to {gamma[:7]}"
            base = self.origin("BASE")
            if self.watching and base != self.suite_base:
                return f"the base branch moved to {base[:7]}"
            entries = release.read_state(self.repo)["entries"]
            for n, sha in c["members"].items():
                e = entries.get(n)
                if e and e["state"] == "ready" and e["sha"] != sha:
                    return f"branch {n} moved to {e['sha'][:7]}"
        except release.Refused as e:
            return f"the release could not be read ({e})"
        return ""

    def finish_after_intent(self, c: dict, tests: tuple | None, why: Stop) -> None:
        """The gamma intent check failed: still take the suite's verdict, then raise `why`. It is ended instead when
        something it was testing has moved."""
        try:
            moved = self.moved_since(c)
            if moved:
                if tests and tests[0]:
                    self.say(f"run: ending the full test suite: {moved}.")
                self.stop_tests(tests)
            else:
                if tests:
                    self.say(f"run: {why.why} The full test suite is left to finish so its verdict is recorded.")
                try:
                    self.finish_tests(tests)
                except (Stop, release.Refused) as other:
                    self.say(f"run: {other}")
        except BaseException:
            self.stop_tests(tests)
            raise
        raise why

    def still_live(self, c: dict) -> None:
        """A deployed release is never deployed again: prod serving something else means someone changed it."""
        tip = c["tip"]
        seen = self.served("prod")
        if seen == tip and self.passed("prod", tip):
            return
        undo = f"python tools/release.py undo {' '.join(c['members']) or '<branch>...'}"
        if seen != tip:
            raise Stop(FAILED, f"prod serves {seen[:7]}, not the release tip {tip[:7]}: prod was rolled back or "
                               "redeployed by hand. Nothing was deployed.", undo)
        redeploy = f"python tools/ship.py prod --redeploy {tip} --confirm-prod {tip[:7]} {ship.ALLOW_UNFINISHED}"
        raise Stop(FAILED, f"prod serves {tip[:7]} without a recorded deploy pass: a deploy of it did not finish. "
                           "Nothing was deployed.", f"{redeploy} (or take the change out: {undo})")

    def merge(self, names: list, also: list) -> None:
        if self.merged(names):
            self.say("run: merge: done.")
            return
        wt = self.main_dir.parent / f"{self.main_dir.name}-release"
        self.job.step("merge")
        if release.cmd_merge(self.repo, wt, say=self.say, branches=names, also=also):
            raise Stop(FAILED, "the merge did not produce a usable release (see above).", f"{CMD} {' '.join(names)}")

    def intent(self, stage: str) -> None:
        c = self.rel()
        if release.intent_state(c, stage, c["tip"]) != "missing":
            self.say(f"run: intent {stage}: done.")
            return
        self.job.step(f"intent {stage}")
        rc, _ = self.tool(c, "release.py", "intent", "run", stage)
        c = self.rel()
        if release.intent_state(c, stage, c["tip"]) != "missing":
            return
        r = ((c.get("intent") or {}).get("results") or {}).get(stage) or {}
        if r.get("tip") != c["tip"] or r.get("inconclusive"):
            raise IntentStop(UNCHECKED, f"the intent check on {stage} reached no verdict (exit {rc}).")
        raise IntentStop(FAILED, f"the intent check failed on {stage}.")

    def deploy(self, stage: str, confirm: str | None = None) -> None:
        """Push, deploy, record, verify: only the parts that are missing."""
        c = self.rel()
        tip = c["tip"]
        branch = "GAMMA" if stage == "gamma" else "BASE"
        extra = ["--confirm-prod", tip[:7]] if confirm else []
        pushed = self.origin(branch) == tip
        if stage == "prod" and c["state"] == "deployed":
            self.still_live(c)
            live = True
        else:
            live = pushed and self.served(stage) == tip and self.passed(stage, tip)
        if not live:
            self.job.step(stage)
            args = [stage, *(["--redeploy", tip] if pushed else []), *extra]
            if self.allow_unfinished:
                args.append(ship.ALLOW_UNFINISHED)
            args += ship.rebuild_flags(self.patch_owed, self.allow_rebuild)
            rc, _ = self.tool(c, "ship.py", *args)
            release.fetch_all(self.repo)
            if rc == ship.UNFINISHED_REFUSED:
                again = f" --continue {tip[:7]}" if confirm else ""
                raise Stop(FAILED, f"{stage} has an unfinished rebuild (or its marker could not be read), so this "
                                   f"deploy was refused; nothing was {'' if pushed else 'pushed or '}deployed.",
                           f"{CMD}{again} {ship.ALLOW_UNFINISHED}")
            if rc == ship.REBUILD_REFUSED:
                raise Stop(FAILED, f"the {stage} deploy would rebuild stored runs (see the line above), so it was "
                                   f"refused; nothing was {'' if pushed else 'pushed or '}deployed.",
                           self.rebuild_next(tip, confirm))
            if self.origin(branch) != tip:
                raise Stop(FAILED, f"ship.py {stage} did not push {tip[:7]} (exit {rc}).")
            seen = self.served(stage)
            if seen != tip:
                raise Stop(FAILED, f"{stage} serves {seen[:7]}, not {tip[:7]}, after ship.py (exit {rc}).")
            if not self.passed(stage, tip):
                raise Stop(FAILED, f"{stage} serves {tip[:7]} but its deploy recorded no pass: a later step failed "
                                   f"(ship.py exit {rc}).")
        c = self.rel()
        recorded = c["state"] == "deployed" if stage == "prod" else bool(c.get("gamma_deployed_at"))
        if not recorded and release.mark_shipped(self.repo, stage, tip, say=self.say):
            raise Stop(FAILED, f"{stage} serves {tip[:7]} but the release could not be marked shipped.")
        self.intent(stage)

    def rebuild_next(self, tip: str, confirm) -> str:
        again = f" --continue {tip[:7]}" if confirm else ""
        return f'{CMD}{again} {ship.PATCH_OWED}  (or {ship.ALLOW_REBUILD} "<reason>")'

    def rebuild_gate(self, c: dict, confirm) -> None:
        """Before anything is pushed or deployed: neither stage may need a rebuild nobody asked for, so gamma
        is not shipped for a release prod would refuse."""
        stages = [s for s, b in (("gamma", "GAMMA"), ("prod", "BASE")) if self.origin(b) != c["tip"]]
        if not stages:
            return
        try:
            inputs = rebuild_inputs(self.game_data(c))
        except Exception:  # noqa: BLE001 -- ship.py and deploy.py ask again
            return
        import deploy
        for stage in stages:
            marker = ship.read_rebuild_marker(stage)
            if marker is None:   # absent or unreadable: ship.py tells them apart
                continue
            why = deploy.rebuild_refusal(stage, marker, inputs, self.patch_owed, self.allow_rebuild)
            if why:
                raise Stop(FAILED, f"{why} Nothing was pushed or deployed.", self.rebuild_next(c["tip"], confirm))

    def upload_proof(self) -> None:
        c = self.rel()
        if not upload_needed(self.repo, c):
            self.say("run: upload check: not needed.")
            return
        if settled(c, "upload"):
            self.say("run: upload check: done.")
            return
        args = ("upload_check.py", "--expect-commit", c["tip"])
        self.job.step("upload")
        rc, _ = self.tool(c, *args)
        if rc == UNCHECKED:
            self.say(f"run: the upload check could not judge (the gamma smoke test uses the same account, which has a "
                     f"60 s cooldown): waiting {RETRY_AFTER_S} s and retrying once.")
            self.job.waiting("the upload account's cooldown")
            self.sleep(RETRY_AFTER_S)
            self.job.resumed()
            rc, _ = self.tool(c, *args)
        verdict = {0: "passed", 1: "failed"}.get(rc, "unchecked")
        record(self.repo, c, "upload", verdict, f"upload_check.py exit {rc}")
        if rc == upload_check.PLAYER_MISSING:   # waiting cannot bring the player back
            raise Stop(UNCHECKED, "the upload check could not run: the test player is missing on gamma.",
                       f"python tools/upload_check.py --seed (needs AWS credentials), then {CMD}")
        if verdict == "failed":
            raise Stop(FAILED, "the upload check FAILED on gamma.")
        if verdict == "unchecked":
            raise Stop(UNCHECKED, "the upload check could not run. A person may accept that with "
                                  '`release.py waive upload --reason "..."`.')

    def game_data(self, c: dict) -> Path:
        """The release worktree, with the ignored game data copied in where it is missing. Nothing there is
        copied over: the suite may be reading it."""
        wt = self.worktree(c)
        names = (*worktree_setup.REQUIRED, *worktree_setup.COPY_ONLY)
        if not all((wt / n).is_file() for n in names) or not any(wt.glob(local_game_data.SNAPSHOTS)):
            copy_game_data(self.main_dir, wt)
        return wt

    def number_gate(self, c: dict) -> None:
        """Before gamma: a number release needs tools/number_check.py passed on this tip's code and data inputs."""
        if c.get("kind") == "undo" or self.origin("GAMMA") == c["tip"]:
            return
        wt = self.game_data(c)
        try:
            why = number_check.refusal(self.repo, c["tip"], rebuild_inputs(wt), wt)
        except Exception as e:  # noqa: BLE001
            why = f"the local number check cannot be compared ({type(e).__name__})"
        unjudged = why.startswith(number_check.UNJUDGED)
        if not why or unjudged and settled(c, "number"):
            return
        try:
            needed = published_needed(self.repo, c, wt)
        except Stop:   # unknown is not "no"
            needed = ("unknown", [])
        if needed and unjudged:
            record(self.repo, c, "number", "unchecked", why)
            raise Stop(UNCHECKED, f"release {c['id']} changes numbers and {why}. Nothing went to gamma. A person may "
                                  'accept that with `release.py waive number --reason "..."`.', CMD)
        if needed:
            raise Stop(FAILED, f"release {c['id']} changes numbers and {why}. Nothing went to gamma.",
                       f"cd {wt} && python tools/number_check.py, then {CMD}")

    def published_answer(self, c: dict) -> dict:
        """published_needed for this tip, decided once and kept in the release record."""
        saved = c.get("published") or {}
        if saved.get("tip") == c["tip"]:
            return saved
        got = published_needed(self.repo, c, self.game_data(c), self.patch_owed)
        saved = {"tip": c["tip"], "gate": got[0] if got else "none", "rules": got[1] if got else []}
        update(self.repo, c, lambda cur: cur.__setitem__("published", saved))
        return saved

    def refresh_nightly_files(self, c: dict) -> None:
        """What prod's nightly job builds, written to gamma from the release checkout (gamma has no such job), so
        the check judges files built from the rebuilt runs. A failed refresh leaves the check not run."""
        rc, out = self.tool(c, "build_showcase.py", "--write", capture=True, timeout=NIGHTLY_FILES_TIMEOUT_S)
        if not rc:
            return
        for line in out.splitlines():   # only its own lines: the rest may name players
            if line.startswith("build_showcase:"):
                self.say(line)
        # no result at all, so nothing can be waived and prod stays refused
        update(self.repo, c, lambda cur: cur.get("checks", {}).pop("published", None))
        raise Stop(UNCHECKED, f"gamma's nightly files could not be refreshed (build_showcase.py --write exit {rc}), "
                              "so the published numbers check was not run.")

    def published_proof(self, again: bool = False) -> bool:
        """The published-number rules on gamma's data. True when they ran out of time and are to be run `again`,
        once the suite is done."""
        c = self.rel()
        if settled(c, "published"):
            self.say("run: published numbers check: done.")
            return False
        waive = ' A person may accept that with `release.py waive published --reason "..."`.'
        try:
            need = self.published_answer(c)
            if need["gate"] == "none":
                self.say("run: published numbers: not needed.")
                return False
            self.job.step("published")
            wt = self.game_data(c)
            # the marker matches only after a finished rebuild
            if need["gate"] == "all" and ship.read_rebuild_marker("gamma") != rebuild_inputs(wt):
                raise Stop(UNCHECKED, "gamma's runs were not rebuilt by this release (its rebuild marker cannot be read "
                                      "or does not match). Deploy gamma again from the release worktree: python "
                                      f"tools/ship.py gamma --redeploy {c['tip']} {ship.ALLOW_UNFINISHED}.")
        except Stop as e:
            record(self.repo, c, "published", "unchecked", e.why)
            raise Stop(e.code, e.why + waive, e.nxt) from e
        if need["gate"] == "all" and not again:   # `again` follows a refresh in this same run
            self.refresh_nightly_files(c)
        rules = "all" if need["gate"] == "all" else need["rules"]
        which = ["--all"] if rules == "all" else ["--rules", ",".join(rules)]
        rc, out = self.tool(c, "release_data_check.py", *which, "--expect-commit", c["tip"],
                            "--workers", str(PUBLISHED_WORKERS), "--budget", str(PUBLISHED_BUDGET_S[need["gate"]]),
                            capture=True)
        for text in out.splitlines():
            self.say(text)
        if rc == PUBLISHED_OUT_OF_TIME and not again:
            self.say("run: the published numbers check ran out of time: it runs once more after the test suite.")
            return True
        judged = any(x.startswith("release data check: failed") for x in out.splitlines())
        verdict = "passed" if rc == 0 else "failed" if rc == 1 and judged else "unchecked"   # a crash judged nothing
        record(self.repo, c, "published", verdict, f"release_data_check.py exit {rc}", rules=rules)
        if verdict == "failed":
            last = next((x for x in reversed(out.splitlines()) if x.startswith("release data check:")), "")
            named = ", ".join(re.findall(r"(\w+)=", last.partition("; failed: ")[2])) or "see the lines above"
            raise Stop(FAILED, f"the published numbers check FAILED on gamma: {named}.")
        if verdict == "unchecked":
            raise Stop(UNCHECKED, "the published numbers check could not judge." + waive)
        return False

    def start_nightly(self) -> None:
        """After a release that rebuilt runs is live and compared, start the daily data check once. Never waited
        for."""
        c = self.rel()
        need = c.get("published") or {}
        # waived before the gate could be worked out: assume a rebuild, an extra nightly run costs nothing
        unknown = need.get("tip") != c["tip"] and settled(c, "published")
        if (not (unknown or need.get("tip") == c["tip"] and need.get("gate") == "all")
                or c.get("nightly_started") == c["tip"] or not settled(c, "prod")):
            return
        rc, _ = self.runner.run(NIGHTLY, self.repo, _env(), True, timeout=60)
        if rc:
            self.say(f"run: the daily data check could not be started (exit {rc}); it runs on its schedule.")
            return
        update(self.repo, c, lambda cur: cur.__setitem__("nightly_started", c["tip"]))
        self.say("run: started the daily data check.")

    @contextlib.contextmanager
    def export(self, tip: str):
        """A clean export of the tip with the ignored inputs cdk needs (the release worktree lacks them)."""
        import deploy
        from run_tests import pid_alive
        deploy.LOCAL = self.main_dir
        with export_check.exported(deploy, self.main_dir, tip, pid_alive, self.say, APPROVAL_EXPORTS) as out:
            yield out

    def aws_needed(self, c: dict, files: list) -> bool:
        """Whether the stack, a Lambda input or the set of site pages changed."""
        pages = release.glines(self.repo, "diff", "--name-only", "--no-renames", "--diff-filter=AD",
                               f"{self.origin('BASE')}..{c['tip']}", "--", "site/pages/*.html")
        return bool(pages) or any(n in LAMBDA_INPUTS or infra_change(n) for n in files)

    def release_files(self, c: dict) -> list[str]:
        return release.changed_files(self.repo, self.origin("BASE"), c["tip"])

    def aws_waived(self, c: dict) -> dict | None:
        """The waiver that stands in for the diff, or None."""
        w = (c.get("waivers") or {}).get("aws") or {}
        return w if w.get("tip") == c["tip"] and settled(c, "aws") else None

    def diff_key(self, c: dict) -> tuple | None:
        """What a diff of this release compares, or None when prod cannot be read."""
        try:
            return c["tip"], self.origin("BASE"), self.served("prod")
        except (Stop, release.Refused):
            return None

    def start_diff(self) -> Diff | None:
        """Start the approval's diff beside the suite, or None when approval() will not need one or it has to wait.
        Nothing but an interrupt gets out: the suite is running, and approval() meets the problem again."""
        try:
            c = self.rel()
            if approval_written(c) or self.aws_waived(c) or not self.aws_needed(c, self.release_files(c)):
                return None
            key = self.diff_key(c)
            if key is None:
                return None
            self.job.step("aws diff")
            return Diff(self, c, key)
        except (Exception, SystemExit) as e:  # noqa: BLE001
            self.say(f"run: the cdk diff could not start beside the suite ({type(e).__name__}); it is left for later.")
            return None

    def end_diff(self, diff: Diff | None) -> None:
        """Close a diff started beside the suite and note how long it ran."""
        if not diff:
            return
        diff.close()
        if diff.child and self.job.path:   # steps cannot overlap, so it gets an entry of its own
            with self.job.lock:
                self.job.state["steps"]["aws diff alongside"] = round(diff.child.seconds(), 3)

    def aws_changes(self, c: dict, files: list, early: Diff | None = None) -> list[str] | None:
        """The filtered cdk diff, or None when neither the stack, a Lambda input nor the set of site pages changed.
        The raw output can hold secrets: it is never saved, and only masked error lines of a failure are printed."""
        if not self.aws_needed(c, files):
            return None
        self.job.step("aws diff")
        diff = early
        if diff:
            key = self.diff_key(c) or self.diff_key(c)   # one more try before a finished diff is thrown away
            if key != diff.key:
                why = ("prod could not be read, so what the earlier cdk diff compared cannot be confirmed"
                       if key is None else "the cdk diff started earlier compared another tip or served base")
                self.say(f"run: {why}; running it again.")
                diff.close()
                diff = None
        diff = diff or Diff(self, c, None)
        try:
            rc, out, errors = diff.result()
        finally:
            diff.close()
        if rc != 0 or "Number of stacks" not in out:
            for line in errors:
                self.say(f"  {line}")
            how = f"timed out after {CDK_TIMEOUT_S // 60} minutes" if rc == TIMED_OUT else f"exit {rc}"
            record(self.repo, c, "aws", "unchecked", f"cdk diff did not finish ({how})")
            raise Stop(UNCHECKED, f"cdk diff did not finish ({how}). A person may accept that with "
                                  '`release.py waive aws --reason "..."`.')
        record(self.repo, c, "aws", "passed", "cdk diff read")
        return aws_lines(out)

    def approval(self, early: Diff | None = None) -> None:
        """Write the approval file once per tip, then stop. `early` is a diff already started for it."""
        c = self.rel()
        if not approval_written(c):
            main = self.origin("BASE")
            files = self.release_files(c)
            waived = self.aws_waived(c)
            aws = None if waived else self.aws_changes(c, files, early)
            self.job.step("approval")
            c = self.rel()
            entries = release.read_state(self.repo)["entries"]
            text = [f"# Release {c['id']}: {c['tip']}", "", "## Members"]
            text += [f"- {b} {s[:7]}: {entries.get(b, {}).get('summary', '')}" for b, s in c["members"].items()]
            text += ["", "## Undoes"] + ([f"- {b} {u['sha'][:7]} (revert {u['revert'][:7]})"
                                          for b, us in c.get("undoes", {}).items() for u in us] or ["- nothing"])
            text += ["", "## Also shipping (--also)"] + ([f"- {s[:7]} {t}" for s, t in c.get("also", {}).items()]
                                                          or ["- nothing"])
            text += ["", "## Waivers"] + ([f"- {n}: {w['reason']} ({w['at']})" for n, w in c.get("waivers", {}).items()
                                           if w["tip"] == c["tip"]] or ["- none"])
            text += ["", "## Checks"]
            for stage in ("local", "gamma"):
                text.append(f"- intent {stage}: {release.intent_state(c, stage, c['tip'])}")
            up = (c.get("checks") or {}).get("upload") or {}
            suite = (c.get("checks") or {}).get("tests") or {}
            text.append(f"- {suite_said(suite)}: {suite.get('verdict', 'not run')}")
            if suite.get("scope"):
                text.append(f"  - only the test files this release's changes need ran"
                            f"{': ' + suite['ran'] if suite.get('ran') else ''}, not the full suite")
            text += [f"  - {line}" for line in suite.get("notes") or []]
            text.append("- upload: " + (up.get("verdict", "not run") if upload_needed(self.repo, c) else "not needed"))
            if warning := self.daily_warning():
                text += [f"- {line}" for line in warning.splitlines()]
            if waived:
                text += ["", f"AWS changes: NOT CHECKED, waived: {waived['reason']}"]
            elif aws is not None:
                text += ["", "## AWS changes (cdk diff, resource lines only)", "", "```", *(aws or ["(none)"]), "```"]
            else:
                text += ["", "AWS changes: not needed: no stack file, Lambda input or added or removed page in this "
                             "release."]
            diff = release.git(self.repo, "diff", f"{main}..{c['tip']}").stdout
            text += ["", f"## git diff {main[:7]}..{c['tip'][:7]}", "", "~~~~diff", diff.rstrip(), "~~~~", ""]
            path = self.main_dir / "output" / "releases" / f"{c['id']}.md"
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("\n".join(text), encoding="utf-8")
            note = {"tip": c["tip"], "path": str(path), "at": release.now(),
                    "removed": [x for x in aws or [] if x.startswith("[-]")]}
            c = update(self.repo, c, lambda cur: cur.__setitem__("approval", note))
        entries = release.read_state(self.repo)["entries"]
        self.say(f"Approval file: {c['approval']['path']}")
        for line in c["approval"].get("removed", []):
            self.say(f"  REMOVED {line}")
        for b, s in c["members"].items():
            self.say(f"  {b} {s[:7]}  {entries.get(b, {}).get('summary', '')}")
        for b in c.get("undoes", {}):
            self.say(f"  undoes {b}")
        raise Stop(APPROVAL, f"release {c['id']} is on gamma and needs approval for prod.",
                   f"{CMD} --continue {c['tip'][:7]}")

    # prod

    def report(self, c: dict, *args) -> dict:
        rc, out = self.tool(c, "prod_check.py", *args, "--json", capture=True, timeout=PROD_CHECK_TIMEOUT_S)
        try:
            doc = json.loads(out[out.index("{"):])
            assert isinstance(doc["checks"], list)
        except (ValueError, KeyError, TypeError, AssertionError):
            raise Stop(UNCHECKED, f"prod_check did not produce a report (exit {rc}).")
        return doc

    def saved_before(self, saved: Path, tip: str) -> dict | None:
        """The saved before-report, only when it is whole and for this tip."""
        try:
            kept = json.loads(saved.read_text(encoding="utf-8"))
            assert kept["tip"] == tip and isinstance(kept["main"], str) and isinstance(kept["report"]["checks"], list)
        except (OSError, ValueError, KeyError, TypeError, AssertionError):
            return None
        return kept

    def prod(self) -> None:
        c = self.rel()
        tip = c["tip"]
        saved = self.main_dir / "output" / "releases" / f"{c['id']}.before.json"
        pushed = self.origin("BASE") == tip
        kept = self.saved_before(saved, tip) if pushed else None
        if pushed and not kept:   # main already has the tip: a report taken now would not be a "before"
            if not settled(c, "prod"):
                record(self.repo, c, "prod", "unchecked", "no before report")
                self.rollback_help(c, None)
                raise Stop(UNCHECKED, "there is no saved before-report for this tip, so prod cannot be compared. A "
                                      'person may accept that with `release.py waive prod --reason "..."`.')
            self.deploy("prod", confirm=tip[:7])
            return
        if not kept:
            self.job.step("prod before")
            kept = {"tip": tip, "main": self.origin("BASE"), "report": self.report(c)}
            bad = healthy(kept["report"])
            if bad:
                for line in bad:
                    self.say(f"COULD NOT CHECK: {line}")
                raise Stop(UNCHECKED, "prod's health could not be read; fix that first. Nothing was shipped to prod.")
            saved.parent.mkdir(parents=True, exist_ok=True)
            tmp = saved.with_name(saved.name + ".tmp")
            tmp.write_text(json.dumps(kept), encoding="utf-8")
            os.replace(tmp, saved)
        before = saved.with_name(f"{c['id']}.before-report.json")
        before.write_text(json.dumps(kept["report"]), encoding="utf-8")
        try:
            self.deploy("prod", confirm=tip[:7])
            self.compare(before)
        except Stop as e:
            self.rollback_help(c, kept["main"])
            raise e

    def compare(self, before: Path) -> None:
        c = self.rel()
        if settled(c, "prod"):
            self.say("run: prod comparison: done.")
            return
        self.job.step("prod check")
        try:
            result = self.report(c, "--against", str(before))["comparison"]
            new, unchecked = result["new"], result["unchecked"]
            new_state = result.get("new_state")
        except (Stop, KeyError, TypeError) as e:
            record(self.repo, c, "prod", "unchecked", str(e))
            raise Stop(UNCHECKED, "the prod comparison could not run.")
        for x in new:
            self.say(f"NEW: {x}")
        for x in unchecked:
            self.say(f"COULD NOT CHECK: {x}")
        verdict = "failed" if new else "unchecked" if unchecked else "passed"
        events_only = verdict == "failed" and new_state is not None and not new_state and not unchecked
        detail = " | ".join(f"{head}: {'; '.join(items)}"[:400]
                            for head, items in (("NEW", new), ("COULD NOT CHECK", unchecked)) if items)
        record(self.repo, c, "prod", verdict, detail,
               **({"events_only": True} if events_only else {}))
        if new:
            raise Stop(FAILED, "prod has a NEW problem since before this release."
                               + (" It is only one-off events, which a rerun cannot undo: a person may accept them with "
                                  '`release.py waive prod --reason "..."`.' if events_only else ""))
        if unchecked:
            raise Stop(UNCHECKED, "part of prod could not be checked.")

    def rollback_help(self, c: dict, previous: str | None) -> None:
        if self.origin("BASE") != c["tip"]:
            return
        self.say("run: nothing is rolled back automatically. If prod must go back:")
        if c["members"]:
            self.say(f"  python tools/release.py undo {' '.join(c['members'])}   (a new release through every gate; "
                     "slower, and leaves main and gamma right)")
        if previous is None:
            self.say("  the previous main commit is unknown (no saved before-report), so there is no redeploy command.")
        elif previous != c["tip"]:
            self.say(f"  python tools/ship.py gamma --redeploy {previous} --rollback, then\n"
                     f"  python tools/ship.py prod --redeploy {previous} --rollback --confirm-prod {previous[:7]}   "
                     "(faster: serves the previous commit; the branches keep the change)")

    # entry points

    def current(self) -> dict:
        c = self.rel()
        if not c:
            raise Stop(FAILED, "there is no release. Name the branches.", f"{CMD} <branch>...")
        if c["state"] == "invalid":
            names = " ".join(c["members"]) or "<branch>..."
            raise Stop(FAILED, f"release {c['id']} is invalid ({c.get('invalid_reason')}).",
                       "python tools/release.py undo <branch>..." if c.get("kind") == "undo" else f"{CMD} {names}")
        return c

    def go(self, names: list, also: list, confirm: str | None) -> None:
        release.fetch_all(self.repo)
        if names:
            self.merge(names, also)
        c = self.current()
        self.job.rename(c["id"])
        tip = c["tip"]
        if confirm is not None:
            if len(confirm) < 7 or not tip.startswith(confirm):
                raise Stop(FAILED, f"--continue {confirm} is not the release tip {tip[:7]}.", CMD)
            if c["state"] != "deployed" and not approval_written(c):
                raise Stop(FAILED, f"no approval file was written for tip {tip[:7]}, so there is nothing approved.")
        if c["state"] == "deployed":   # prod has it: only what is left of the after-checks
            if c.get("approval"):
                self.still_live(c)
                if not settled(c, "prod") or release.intent_state(c, "prod", tip) == "missing":
                    self.prod()
                self.start_nightly()
            return
        gamma = self.origin("GAMMA")
        if gamma not in (tip, c["base"]):
            raise Stop(FAILED, f"gamma moved to {gamma[:7]} since this release was built.",
                       "python tools/release.py undo <branch>..." if c.get("kind") == "undo"
                       else f"{CMD} {' '.join(c['members'])}")
        self.rebuild_gate(c, confirm)
        self.intent("local")
        tests = self.start_tests()
        try:
            self.number_gate(c)
            self.deploy("gamma")
        except IntentStop as e:
            if e.code != FAILED:
                self.stop_tests(tests)
                raise
            self.finish_after_intent(c, tests, e)
        except BaseException:
            self.stop_tests(tests)
            raise
        try:
            self.upload_proof()
            again = self.published_proof()
        except Stop as e:
            if e.code == UNCHECKED and tests and tests[0]:   # says nothing about the suite: leave it and its record
                raise Stop(e.code, f"{e.why} The test suite is left to finish and the next run uses its result.",
                           e.nxt) from e
            self.stop_tests(tests)
            raise
        except BaseException:
            self.stop_tests(tests)
            raise
        early = None
        try:
            try:
                if confirm is None:
                    early = self.start_diff()
                self.finish_tests(tests)
                if again:
                    self.published_proof(again=True)
            except KeyboardInterrupt:
                self.stop_tests(tests)
                raise
            if confirm is None:
                self.approval(early)
        finally:
            self.end_diff(early)
        self.prod()
        self.start_nightly()

    def dry(self, names: list) -> None:
        release.fetch_all(self.repo)
        c = self.rel()
        if names and not self.merged(names):
            self.say(f"  merge {' '.join(names)}: to do (everything after it too)")
            return
        if not c:
            self.say("  no release exists.")
            return

        def line(name, done):
            self.say(f"  {name}: {'done' if done else 'to do'}")

        def serves(stage):
            try:
                return release.served_sha(self.repo, stage) == c["tip"]
            except release.Refused:
                return False

        deployed = c["state"] == "deployed"
        self.say(f"Release {c['id']} tip {c['tip'][:7]} ({c['state']})")
        line("merge", c["state"] != "invalid")
        line("intent local", deployed or release.intent_state(c, "local", c["tip"]) != "missing")
        for stage, key in (("gamma", "GAMMA"), ("prod", "BASE")):
            if stage == "prod":
                line(suite_said((c.get("checks") or {}).get("tests") or {}),
                     deployed or settled(c, "tests", self.origin("BASE")))
                line("upload check", deployed or not upload_needed(self.repo, c) or settled(c, "upload"))
                need = c.get("published") or {}
                line("published numbers check", deployed or settled(c, "published")
                     or (need.get("tip") == c["tip"] and need.get("gate") == "none"))
                line("approval file", approval_written(c))
                self.say("  approval: " + ("given" if deployed or c.get("approved") == c["tip"] else "waiting"))
            line(f"{stage} push", deployed or self.origin(key) == c["tip"])
            line(f"{stage} serves the tip", deployed or serves(stage))
            line(f"{stage} deploy passed", self.passed(stage, c["tip"]))
            line(f"{stage} recorded", deployed or (stage == "gamma" and bool(c.get("gamma_deployed_at"))))
            line(f"{stage} intent", release.intent_state(c, stage, c["tip"]) != "missing")
        line("prod comparison", settled(c, "prod"))


def cmd_run(repo, names=(), also=(), confirm: str | None = None, dry_run: bool = False, say=print, runner=None,
            sleep=time.sleep, allow_unfinished: bool = False, all_tests: str = "", patch_owed: bool = False,
            allow_rebuild: str = "") -> int:
    if not release.settings(repo).get("PROOF"):
        raise release.Refused("run is for the site repo.")
    if all_tests and not all_tests.strip():
        raise release.Refused("--all-tests needs the reason this release needs every test.")
    names, also = list(dict.fromkeys(names)), list(also)
    if (confirm is not None and names) or (also and not names):
        raise release.Refused("--continue takes no branch names, and --also needs them.")
    r = Run(repo, say, runner, sleep, allow_unfinished, all_tests)
    r.patch_owed, r.allow_rebuild = patch_owed, allow_rebuild.strip()
    if warning := r.daily_warning():
        say(warning)
    try:
        if dry_run:
            r.dry(names)
            say("run: dry run; nothing was changed.")
            return DONE
        with release.shipper_lock(repo):
            name = " ".join(names) or (r.rel() or {}).get("id") or "release"
            r.job = progress.start("release", name, worktree=str(r.repo))
            r.go(names, also, confirm)
    except Stop as e:
        r.job.end({FAILED: "failed", UNCHECKED: "unchecked", APPROVAL: "waiting for go-ahead"}[e.code], e.why)
        word = {FAILED: "FAILED", UNCHECKED: "COULD NOT CHECK", APPROVAL: "WAITING FOR APPROVAL"}[e.code]
        say(f"run: {word}: {e.why} Next: {e.nxt}")
        return e.code
    except release.Refused as e:
        r.job.end("failed", str(e))
        say(f"run: FAILED: {e} Next: {CMD}")
        return FAILED
    except KeyboardInterrupt:
        r.job.end("interrupted")
        raise
    except BaseException as e:
        r.job.end("failed", type(e).__name__)
        raise
    r.job.end("done")
    say("run: DONE. Nothing left to do. Next: python tools/release.py status")
    return DONE
