#!/usr/bin/env python
"""The one way to deploy: plan, pin, push, and watch it run.

    infra\\.venv\\Scripts\\python.exe tools/ship.py gamma
    infra\\.venv\\Scripts\\python.exe tools/ship.py prod                      # prints the plan, exits 2
    infra\\.venv\\Scripts\\python.exe tools/ship.py prod --confirm-prod <sha7>
    infra\\.venv\\Scripts\\python.exe tools/ship.py prod --dry-run            # the plan only

What it does, in order:
1. Fetches origin, then pins full commit IDs: the gamma tip, the main tip and the target.
   gamma ships the current HEAD; if HEAD does not contain origin/gamma (it was built on an older gamma),
   the push would drop what is only on origin/gamma, so it refuses and lists those commits, unless
   `--allow-rewrite` says dropping them is intended (a release from `release.py merge <branch>...` never needs it: it
   is a fast-forward of gamma). prod ships origin/gamma, and only when origin/main is an ancestor of
   it (a fast-forward); if main has commits gamma lacks it refuses. It prints the commit and the merges
   riding along. For prod it checks the gamma-pass marker covers the pinned commit.
2. prod needs `--confirm-prod <sha7>` matching the planned commit, the sha the owner approved, so a
   stale approval can't ship a different commit. Without it the plan is printed and the exit is 2.
3. Sets the flags itself (DEPLOY_YES=1 for gamma, =prod for prod, DEPLOY_NONINTERACTIVE=1,
   SHIP_ORCHESTRATED=1), then runs `git push origin <sha>:refs/heads/<branch>
   --force-with-lease=<branch>:<pinned tip>`. The pre-push hook (githooks/pre-push -> tools/deploy.py
   --pre-push) only validates: it writes nothing live, and it refuses any push not started here
   (SHIP_ORCHESTRATED unset) with `use: python tools/ship.py gamma|prod` (SHIP_USAGE).
3b. Once git has taken the push, `git ls-remote origin refs/heads/<branch>` must equal the pushed sha
   (else "push did not land", nothing deployed). Then `tools/deploy.py --stage <stage> --ref <sha>
   --shipped` takes the deploy lock, checks the branch still points at the sha (if it moved on:
   "stale: <branch> is now <sha>; that push deploys it", exit 0, nothing written), and deploys that
   exact commit from an export, ending with `Deployed <sha7>.`. So a stage never serves a commit
   the remote refused.
4. Stays attached until both exit. A real run is started apart from the calling shell (tools/detach.py): killing
   that shell does not stop it, and the same command again follows it. Output goes to the console and in full to
   local_data/deploy-logs/<stage>-<sha7>-<time>.log (the main checkout's). Every 30 s it prints
   "still in <step>, <elapsed>", from the `::step` lines deploy.py prints (every step running at once is
   listed: the push validation runs an infra lane and a site lane side by side).
5. A step over its budget (2x the p90 of that step's successful runs on the same stage, floor 120 s,
   or 300 s with fewer than 3 runs) is an alert, not an exit: a STALLED line goes to the log and console
   and a one-line local_data/deploy-logs/ALERT file is written. The deploy keeps running and holds the
   lock; the operator decides. Silence alone never alerts.
6. `--redeploy <sha>` deploys a commit already on the branch again, without pushing (the recovery for 7).
7. The exit code is the push's, or the deploy's when the push landed.

Exit codes: 0 shipped, the push's own code when it fails, 1 refused to plan, 2 needs `--confirm-prod`.
Release gate (tools/release.py): before pushing, gamma must be shipping the active release's tip and
prod that same release with --confirm-prod equal to its sha7; otherwise it refuses, naming `release.py ready`
and `release.py merge <branch>...`. gamma also needs `release.py intent run local` to have passed for the tip, prod the gamma run.
After a deploy that printed `Deployed <sha7>.` it calls `release.py mark-shipped`
(a failed deploy marks nothing; prod records "deployed", not proof it is live) and then `release.py intent run <stage>`:
the release's specs, run against the stage once it serves the tip. A failure exits non-zero with an INTENT CHECK FAILED
line (the deploy stands: roll back or fix forward; the check re-runs without redeploying). The check runs again right before
the push. --redeploy is not gated. --dry-run prints the verdict without failing on it and records no approval.

Escape hatches for humans (not for agents): DEPLOY_SKIP_GAMMA=1, SKIP_DEPLOY=1, SHIP_ALLOW_ADHOC=1 (skip the
release gate; prints a loud warning and logs it).
"""
import argparse
import datetime
import json
import math
import os
import re
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
# The command to run to ship; deploy.py's pre-push refusal prints it as `use: <this>`.
SHIP_USAGE = "python tools/ship.py gamma|prod"
BRANCH = {"gamma": "gamma", "prod": "main"}
GAMMA_OK_FILE = "slay-my-stats-gamma-ok"
HEARTBEAT_S = 30.0
FLOOR_S = 120.0
NO_HISTORY_S = 300.0
MIN_RUNS = 3

STEP_RE = re.compile(r"^::step (\S+) (start|end)(?: (\S+))?\s*$")


class ShipError(Exception):
    """A refusal to plan or ship. The message says why and what to do."""


class Git:
    """The few git questions the plan asks, against one checkout. Tests build this on throwaway repos."""

    def __init__(self, cwd: Path):
        self.cwd = Path(cwd)

    def run(self, *args, check: bool = True) -> subprocess.CompletedProcess:
        p = subprocess.run(["git", *args], cwd=self.cwd, stdin=subprocess.DEVNULL, capture_output=True,
                           text=True, encoding="utf-8", errors="replace")
        if check and p.returncode != 0:
            raise ShipError(f"git {' '.join(args)} failed: {(p.stderr or p.stdout).strip()}")
        return p

    def out(self, *args) -> str:
        return self.run(*args).stdout.strip()

    def rev(self, ref: str) -> str:
        return self.out("rev-parse", "--verify", f"{ref}^{{commit}}")

    def is_ancestor(self, a: str, b: str) -> bool:
        return self.run("merge-base", "--is-ancestor", a, b, check=False).returncode == 0

    def lines(self, *args) -> list[str]:
        return [x for x in self.out(*args).splitlines() if x.strip()]

    def common_dir(self) -> Path:
        d = Path(self.out("rev-parse", "--git-common-dir"))
        return d if d.is_absolute() else (self.cwd / d).resolve()

    def main_checkout(self) -> Path:
        return self.common_dir().parent


def venv_python() -> str:
    """The infra venv's python (CDK and boto3 live there), from this checkout or the main one; else this python."""
    try:
        roots = [REPO, Git(REPO).main_checkout()]
    except ShipError:
        roots = [REPO]
    for root in roots:
        for rel in ("infra/.venv/Scripts/python.exe", "infra/.venv/bin/python"):
            if (root / rel).exists():
                return str(root / rel)
    return sys.executable


@dataclass
class Plan:
    stage: str
    branch: str
    target: str          # full sha being shipped
    tip: str             # full sha the remote branch is pinned at (the lease)
    gamma_tip: str
    main_tip: str
    merges: list[str] = field(default_factory=list)
    commits: int = 0
    rewrites: bool = False
    dropped: list[str] = field(default_factory=list)   # commits only on the remote tip that a rewrite would drop
    redeploy: bool = False
    rollback: bool = False
    allow_unfinished: bool = False   # deploy onto a stage whose last rebuild did not finish
    patch_owed: bool = False         # deploy without the rebuild, recording that a patch is owed
    allow_rebuild: str = ""          # why this deploy may rebuild stored runs

    @property
    def sha7(self) -> str:
        return self.target[:7]

    def refspec(self) -> str:
        return f"{self.target}:refs/heads/{self.branch}"

    def lease(self) -> str:
        return f"--force-with-lease={self.branch}:{self.tip}"

    def deploy_command(self) -> list[str]:
        """The live half: deploy.py on exactly this commit. After a push it also checks the branch still points here."""
        cmd = [venv_python(), str(REPO / "tools" / "deploy.py"), "--stage", "gamma" if self.stage == "gamma" else "prod",
               "--ref", self.target]
        if self.rollback:
            cmd.append("--rollback")
        if self.allow_unfinished:
            cmd.append(ALLOW_UNFINISHED)
        cmd += rebuild_flags(self.patch_owed, self.allow_rebuild)
        return cmd if self.redeploy else [*cmd, "--shipped"]

    def command(self) -> list[str]:
        if self.redeploy:  # deploy this commit again, no push: the branch already points where it should
            return self.deploy_command()
        return ["git", "push", "origin", self.refspec(), self.lease()]

    def text(self) -> str:
        out = [f"Plan: {'REDEPLOY (no push)' if self.redeploy else 'ship'} {self.stage}",
               f"  commit       {self.target} ({self.sha7})",
               f"  origin/{self.branch:<5} {self.tip}" + ("" if self.redeploy else " (the push is leased to this)"),
               f"  origin/gamma {self.gamma_tip[:7]}   origin/main {self.main_tip[:7]}",
               f"  command      {subprocess.list2cmdline(self.command())}",
               f"  {self.commits} commit(s) go up, {len(self.merges)} merge(s) riding along"]
        if self.rewrites:
            out.insert(2, f"  NOTE: not a fast-forward of origin/{self.branch}: this REWRITES it (--allow-rewrite), dropping:")
            for i, d in enumerate(self.dropped):
                out.insert(3 + i, f"    {d}")
        if self.rollback:
            out.insert(1, f"  ROLLBACK: serving {self.sha7} while {self.branch} is at {self.tip[:7]}")
        out += [f"    {m}" for m in self.merges]
        return "\n".join(out)


def check_gamma_pass(stage: str, g: Git, target: str, env) -> None:
    if stage == "prod" and env.get("DEPLOY_SKIP_GAMMA") != "1":
        f = g.common_dir() / GAMMA_OK_FILE
        ok = f.read_text(encoding="utf-8").strip() if f.exists() else ""
        if ok != target:
            raise ShipError(f"gamma hasn't deployed and passed {target[:7]}"
                            + (f" (it last passed {ok[:7]})" if ok else " (no pass recorded)")
                            + ". Ship it to gamma first: tools/ship.py gamma")


def make_plan(stage: str, g: Git, env=None, redeploy: str | None = None, rollback: bool = False,
              allow_rewrite: bool = False) -> Plan:
    """Fetch, pin full SHAs, and decide what ships. Raises ShipError to refuse."""
    env = os.environ if env is None else env
    g.run("fetch", "origin")
    gamma_tip, main_tip = g.rev("origin/gamma"), g.rev("origin/main")
    branch = BRANCH[stage]
    if redeploy:
        target = g.rev(redeploy)
        tip = gamma_tip if stage == "gamma" else main_tip
        if not g.is_ancestor(target, tip):
            raise ShipError(f"--redeploy {redeploy}: {target[:7]} is not on origin/{branch}, so there is nothing to redeploy.")
        check_gamma_pass(stage, g, target, env)
        if target != tip and not rollback:
            raise ShipError(f"ROLLBACK: --redeploy {target[:7]} would serve {target[:7]} while {branch} is at {tip[:7]}. "
                            f"If that is intended, add --rollback.")
        return Plan(stage, branch, target, tip, gamma_tip, main_tip, redeploy=True, rollback=target != tip)
    if stage == "gamma":
        target, tip = g.rev("HEAD"), gamma_tip
        rewrites = not g.is_ancestor(tip, target)
        dropped = g.lines("log", "--format=%h %s", f"{target}..{tip}") if rewrites else []
        if rewrites and not allow_rewrite:
            raise ShipError(
                f"this would rewrite origin/gamma and drop {len(dropped)} commit(s) that are only there:\n  "
                + "\n  ".join(dropped[:20]) + (f"\n  ... and {len(dropped) - 20} more" if len(dropped) > 20 else "")
                + "\nRebuild your merge on the current origin/gamma: git fetch origin && git switch -c <new> "
                  "refs/remotes/origin/gamma && git merge --no-ff <your-branch>; "
                  "or pass --allow-rewrite if dropping them is intended.")
    else:
        target, tip = gamma_tip, main_tip
        rewrites, dropped = False, []
        if not g.is_ancestor(main_tip, gamma_tip):
            ahead = g.lines("log", "--format=%h %s", f"{gamma_tip}..{main_tip}")
            raise ShipError("origin/main has commits origin/gamma lacks, so prod can't fast-forward to gamma:\n  "
                            + "\n  ".join(ahead[:10]) + "\nMerge main into gamma (and deploy gamma) first.")
    if target == tip:
        raise ShipError(f"origin/{branch} is already at {target[:7]}: nothing to push, so no deploy would run.")
    check_gamma_pass(stage, g, target, env)
    base = g.run("merge-base", tip, target, check=False).stdout.strip() or tip
    merges = g.lines("log", "--merges", "--format=%h %s", f"{base}..{target}")
    commits = int(g.out("rev-list", "--count", f"{base}..{target}") or 0)
    return Plan(stage, branch, target, tip, gamma_tip, main_tip, merges, commits, rewrites, dropped)


def child_env(plan: Plan, base=None) -> dict:
    env = dict(os.environ if base is None else base)
    env.pop("DEPLOY_YES", None)
    env["DEPLOY_YES"] = "1" if plan.stage == "gamma" else "prod"
    env["DEPLOY_NONINTERACTIVE"] = "1"
    env["SHIP_ORCHESTRATED"] = "1"
    env["PYTHONUNBUFFERED"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    return env


def step_budgets(timings_path: Path, stage: str):
    """name -> seconds. 2x the p90 of that step's successful runs on this stage (floor 120 s); 300 s with
    fewer than 3 runs. Step names are keyed the way deploy.py prints them (spaces as underscores)."""
    runs: dict[str, list[float]] = {}
    try:
        for line in Path(timings_path).read_text(encoding="utf-8").splitlines():
            try:
                rec = json.loads(line)
            except ValueError:
                continue
            if rec.get("stage") != stage:
                continue
            for r in rec.get("steps", []):
                if r.get("status") == "ok" and not r.get("within"):
                    runs.setdefault(r["step"].replace(" ", "_"), []).append(float(r.get("seconds", 0)))
    except OSError:
        pass

    def budget(name: str) -> float:
        xs = sorted(runs.get(name, []))
        if len(xs) < MIN_RUNS:
            return NO_HISTORY_S
        p90 = xs[max(0, math.ceil(0.9 * len(xs)) - 1)]
        return max(FLOOR_S, 2 * p90)
    return budget


@dataclass
class Result:
    rc: int
    alerts: list[tuple[str, float]]
    log: Path
    seconds: float


def supervise(cmd, env, cwd, log_path: Path, alert_path: Path, budget, *, stage: str = "", heartbeat: float = HEARTBEAT_S,
              out=None, clock=time.monotonic, tick: float = 0.05) -> Result:
    """Run `cmd`, tee its output to `out` and the log, print a heartbeat, raise an alert for a step over
    budget, and return only when the child has exited. Never kills the child; rc is the child's."""
    out = sys.stdout if out is None else out
    log_path.parent.mkdir(parents=True, exist_ok=True)
    wlock = threading.Lock()
    state = {"steps": {}, "alerted": set()}   # step name -> when it began: the validation runs two lanes at once
    alerts: list[tuple[str, float]] = []
    began = clock()
    logf = open(log_path, "ab")

    def emit(text: str, to_log: bool = True) -> None:
        with wlock:
            if to_log:
                logf.write((text + "\n").encode("utf-8", "replace"))
                logf.flush()
            try:
                out.write(text + "\n")
                out.flush()
            except (UnicodeError, ValueError, OSError):
                pass

    proc = subprocess.Popen(cmd, cwd=cwd, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT)

    def reader() -> None:
        for raw in iter(proc.stdout.readline, b""):
            text = raw.decode("utf-8", "replace").rstrip("\r\n")
            emit(text)
            m = STEP_RE.match(text)
            if m:
                name, edge = m.group(1), m.group(2)
                with wlock:
                    if edge == "start":
                        state["steps"][name] = clock()
                    else:
                        state["steps"].pop(name, None)

    t = threading.Thread(target=reader, daemon=True)
    t.start()
    last_beat = began
    try:
        while proc.poll() is None:
            time.sleep(tick)
            now = clock()
            with wlock:
                steps = dict(state["steps"])
            for step, since in steps.items():
                if step not in state["alerted"] and now - since > budget(step):
                    state["alerted"].add(step)
                    el = now - since
                    alerts.append((step, el))
                    emit(f"STALLED: step '{step}' has run {el:.0f}s, over its {budget(step):.0f}s budget. "
                         f"The deploy is still running and holds the lock; ship.py stays attached. Log: {log_path}")
                    try:
                        alert_path.write_text(
                            f"{datetime.datetime.now().isoformat(timespec='seconds')} STALLED {stage} step={step} "
                            f"elapsed={el:.0f}s budget={budget(step):.0f}s log={log_path}\n", encoding="utf-8")
                    except OSError as e:
                        emit(f"(could not write the ALERT file: {e})")
            if now - last_beat >= heartbeat:
                last_beat = now
                if steps:
                    where = ", ".join(f"{step}, {now - since:.0f}s" for step, since in steps.items())
                    emit(f"ship: still in {where} (run total {now - began:.0f}s)", to_log=False)
                else:
                    emit(f"ship: still running, between steps (run total {now - began:.0f}s)", to_log=False)
        t.join()
        proc.stdout.close()
    except KeyboardInterrupt:
        emit("ship: interrupted; the push/deploy it started is still running. Check tools/deploy.py --lock-status.")
        raise
    finally:
        logf.close()
    return Result(proc.returncode, alerts, log_path, clock() - began)


def landed(plan: Plan, g: Git) -> str:
    """What origin's branch points at right now (git ls-remote), to confirm git took the push."""
    return g.out("ls-remote", "origin", f"refs/heads/{plan.branch}").split("	")[0].strip()


class MarkerUnreadable(Exception):
    """The marker may be there, but could not be read."""


def read_rebuild_marker(stage: str, env=None, strict: bool = False) -> dict | None:
    """The stage's deploy marker (analytics/deploy/profile-rebuild.json): one S3 GET through the aws CLI
    with the deploy profile. None when it is absent or unreadable; with `strict`, None only when S3 says it
    is absent, and MarkerUnreadable otherwise."""
    sys.path.insert(0, str(REPO / "tools"))
    try:
        import deploy
        cenv = dict(os.environ if env is None else env)
        cenv.setdefault("AWS_PROFILE", DEPLOY_PROFILE)
        res = subprocess.run(["aws", "s3", "cp", f"s3://{deploy.DATA_BUCKETS[stage]}/{deploy.PROFILE_REBUILD_KEY}", "-"],
                             capture_output=True, text=True, timeout=20, env=cenv)
        if strict and res.returncode != 0 and not re.search(r"\(404\)|NoSuchKey", res.stderr or ""):
            raise MarkerUnreadable(f"aws exit {res.returncode}")
        doc = json.loads(res.stdout) if res.returncode == 0 else None
        if strict and res.returncode == 0 and not isinstance(doc, dict):
            raise MarkerUnreadable("not a marker")
        return doc if isinstance(doc, dict) else None
    except Exception as e:  # noqa: BLE001 -- the preview never blocks a ship
        if strict:
            raise MarkerUnreadable(type(e).__name__) from e
        return None
    finally:
        sys.path.remove(str(REPO / "tools"))


# deploy.ALLOW_UNFINISHED (deploy.py is imported only where it is needed), and run_ship's exit code when
# it refuses for want of it: release.py run reads that.
ALLOW_UNFINISHED = "--allow-unfinished-rebuild"
UNFINISHED_REFUSED = 4
# deploy.PATCH_OWED and deploy.ALLOW_REBUILD, and the exit code when a deploy would rebuild without either.
PATCH_OWED, ALLOW_REBUILD = "--patch-owed", "--allow-rebuild"
REBUILD_REFUSED = 5


def rebuild_flags(patch_owed: bool, allow_rebuild: str) -> list[str]:
    return ([PATCH_OWED] if patch_owed else []) + ([ALLOW_REBUILD, allow_rebuild] if allow_rebuild else [])


def checkout_inputs(repo: Path) -> dict:
    """deploy.profile_rebuild_inputs() of the checkout at `repo`."""
    for p in (REPO / "tools", REPO / "infra" / "lambda" / "ingest", REPO):  # the handler imports run.py at the root
        if str(p) not in sys.path:
            sys.path.insert(0, str(p))
    import deploy
    old_src = deploy.SRC
    deploy.SRC = Path(repo)
    try:
        return deploy.profile_rebuild_inputs()
    finally:
        deploy.SRC = old_src


def rebuild_refusal(stage: str, repo: Path, marker, patch_owed: bool, allow_rebuild: str) -> str:
    """deploy.rebuild_refusal for this checkout, asked before anything is pushed. "" also when the checkout's
    inputs cannot be read: deploy.py asks again before it switches anything."""
    try:
        inputs = checkout_inputs(repo)
        import deploy
    except Exception:  # noqa: BLE001
        return ""
    return deploy.rebuild_refusal(stage, marker, inputs, patch_owed, allow_rebuild)


def rebuild_preview(stage: str, repo: Path, read_marker=None, scopes=None, rollback: bool = False) -> str:
    """The profile rebuild the deploy to `stage` will do, from the checkout's inputs and the stage's marker.
    Never raises: anything unreadable prints as unknown."""
    if rollback:
        return "  rebuild: none (rollback: profiles are not rebuilt)"
    warn = ""
    try:
        for p in (REPO / "tools", REPO / "infra" / "lambda" / "ingest", REPO):  # the handler imports run.py at the root
            if str(p) not in sys.path:
                sys.path.insert(0, str(p))
        import deploy
        try:  # said even when the checkout's inputs cannot be read
            marker = (read_marker or read_rebuild_marker)(stage)
        except Exception:  # noqa: BLE001
            marker = None
        warn = ""
        if isinstance(marker, dict) and marker.get("reason") == deploy.UNFINISHED:
            warn = f"  UNFINISHED REBUILD: {deploy.unfinished_notice(stage, marker)}\n"
        import rebuild_scope
        scopes = rebuild_scope.PARSER_SCOPES if scopes is None else scopes
        inputs = checkout_inputs(repo)
    except Exception as e:  # noqa: BLE001
        return f"{warn}  rebuild: unknown (inputs unreadable: {type(e).__name__}: {str(e)[:120]})"
    if not isinstance(marker, dict):
        return "  rebuild: unknown (marker unreadable)"
    if "patch_owed" in marker:
        same = "this code" if marker["patch_owed"] == inputs else "other code"
        return f"{warn}  PATCH OWED on {stage} for {same}"
    owed = "; log re-read owed" if marker.get("derivation") == 0 else ""
    if marker.get("rolled_back"):
        return f"{warn}  rebuild: all ({marker.get('reason') or 'first deploy after a rollback'}{owed})"
    new_p, old_p = inputs["parser_version"], marker.get("parser_version")
    known_changed = marker.get("known_ids_sha256") != inputs["known_ids_sha256"]
    facts = [f"parser {old_p} -> {new_p}" if old_p != new_p else f"parser {new_p} (unchanged)",
             "known IDs hash changes" if known_changed else "known IDs hash unchanged"]
    changed = [k for k in inputs if marker.get(k) != inputs[k]]
    if not changed:
        verdict = "rebuild: none"
    elif changed == ["derivation"]:
        verdict = "rebuild: none (profiles; log reading backfill only)"
    elif changed == ["stats_layout"]:
        verdict = "rebuild: none (profiles; stats recount only)"
    else:
        verdict = "rebuild: scoped (known IDs: only profiles held for added IDs, all if any removed)"
        if isinstance(old_p, int) and old_p < new_p:
            found = rebuild_scope.scopes_between(old_p, new_p, scopes)
            if found is None:
                why = "; ".join(f"step {n}: {r}" for n in range(old_p + 1, new_p + 1)
                                if (r := rebuild_scope.step_all_reason(n, scopes)))
                verdict = f"rebuild: all (reason {why})"
            elif found:
                verdict = "rebuild: scoped (" + ", ".join(s.get("label", "?") for s in found) + ")"
        elif old_p != new_p:
            verdict = "rebuild: all (parser version moved backwards or is unreadable)"
        elif "known_ids_sha256" not in changed:
            verdict = "rebuild: none (profiles; stats recount only)"
    if changed != ["derivation"]:
        verdict += owed
    return warn + "  " + verdict + f"   [{'; '.join(facts)}]"


def release_module():
    tools = str(Path(__file__).resolve().parent)
    if tools not in sys.path:
        sys.path.insert(0, tools)
    import release
    return release


def release_gate(stage: str, plan: Plan, confirm, repo: Path, env, out, log: Path | None = None, dry_run: bool = False) -> str:
    """Ask the release queue whether this plan is the active release. Returns "ok", "adhoc" (the human
    hatch skipped it) or "refused" (already printed)."""
    env = os.environ if env is None else env
    if env.get("SHIP_ALLOW_ADHOC") == "1" and not dry_run:
        msg = (f"ship: WARNING: SHIP_ALLOW_ADHOC=1, shipping {plan.sha7} to {stage} WITHOUT the release "
               "check (not a release; for humans only).")
        print(msg, file=out)
        if log:
            with open(log, "ab") as f:
                f.write((msg + "\n").encode("utf-8"))
        return "adhoc"
    ok, why = release_module().check_ship(repo, stage, plan.target, confirm if stage == "prod" else None, fetch=True,
                                          record=not dry_run)   # a dry run only looks: it never records an approval
    if dry_run:
        print(f"ship: release check: {'ok' if ok else 'WOULD REFUSE'}, {why}", file=out)
        return "ok"
    if not ok:
        print(f"ship: refused. Not the active release: {why} Nothing was pushed. "
              "Feature sessions run `python tools/release.py ready <branch> --summary ...`; the shipper runs "
              "`python tools/release.py merge <branch>...`, then ships from the release worktree.", file=out)
        return "refused"
    return "ok"


def run_intent_check(stage: str, plan: Plan, repo: Path, out, log: Path, cmd=None) -> int:
    """After a deploy was marked shipped: `release.py intent run <stage>` (waits for the stage to serve the tip,
    then runs every member's spec). Output goes to the console and the log. Non-zero is loud; the deploy stands."""
    tools = Path(__file__).resolve().parent
    cmd = cmd or [sys.executable, str(tools / "release.py"), "intent", "run", stage]
    print(f"ship: verifying that {stage} shows what the release meant to change (release.py intent run {stage}).", file=out)
    try:
        p = subprocess.run(cmd, cwd=repo, stdin=subprocess.DEVNULL, capture_output=True, text=True, encoding="utf-8",
                           errors="replace")
        text, rc = (p.stdout or "") + (p.stderr or ""), p.returncode
    except OSError as e:
        text, rc = f"could not start the intent check: {e}\n", 1
    print(text.rstrip(), file=out)
    with open(log, "ab") as f:
        f.write(text.encode("utf-8", "replace"))
    done = f"ship: intent check finished with exit code {rc}."
    print(done, file=out)
    with open(log, "ab") as f:
        f.write((done + "\n").encode("utf-8"))
    if rc != 0:
        print(f"ship: INTENT CHECK FAILED on {stage} for {plan.sha7}: what the release meant to change is NOT confirmed "
              f"(the deploy itself stands). Screenshots and the verdict are above; full log {log}. "
              f"Check `python tools/release.py status`, then roll back or fix forward; "
              f"`python tools/release.py intent run {stage}` re-runs the check without redeploying.", file=out)
    return rc


def run_ship(stage: str, confirm: str | None = None, *, redeploy: str | None = None, rollback: bool = False, repo: Path = REPO, dry_run: bool = False,
             allow_rewrite: bool = False, data_dir: Path | None = None, heartbeat: float = HEARTBEAT_S, out=None, env=None, build_cmd=None, deploy_cmd=None,
             clock=time.monotonic, tick: float = 0.05, read_marker=None, intent_cmd=None, allow_unfinished: bool = False,
             patch_owed: bool = False, allow_rebuild: str = "") -> int:
    out = sys.stdout if out is None else out
    g = Git(repo)
    try:
        plan = make_plan(stage, g, env, redeploy, rollback, allow_rewrite)
    except ShipError as e:
        print(f"ship: refused. {e}", file=out)
        return 1
    plan.allow_unfinished = allow_unfinished
    plan.patch_owed, plan.allow_rebuild = patch_owed, allow_rebuild.strip()
    print(plan.text(), file=out)
    # Read once, apart from the preview (which stops early on unreadable inputs): both judge the same marker.
    # One that can't be read refuses like an unfinished one, as it may be one.
    marker, unread = None, False
    if not plan.rollback:
        try:
            marker = read_marker(stage) if read_marker else read_rebuild_marker(stage, strict=True)
        except Exception:  # noqa: BLE001
            unread = True
    print(rebuild_preview(stage, repo, lambda s: marker, rollback=plan.rollback), file=out)
    unfinished = isinstance(marker, dict) and marker.get("reason") == "unfinished rebuild"
    if (unfinished or unread) and not allow_unfinished:
        why = "has an unfinished rebuild" if unfinished else "has a rebuild marker that could not be read"
        print(f"ship: {'WOULD REFUSE' if dry_run else 'refused'}: {stage} {why}. "
              f"Pass {ALLOW_UNFINISHED} to accept the rebuild.{'' if dry_run else ' Nothing was pushed.'}", file=out)
        if not dry_run:
            return UNFINISHED_REFUSED
    why = "" if plan.rollback or unread else rebuild_refusal(stage, repo, marker, patch_owed, plan.allow_rebuild)
    if why:
        print(f"ship: {'WOULD REFUSE' if dry_run else 'refused'}: {why}{'' if dry_run else ' Nothing was pushed.'}",
              file=out)
        if not dry_run:
            return REBUILD_REFUSED
    if dry_run:
        if not plan.redeploy:
            release_gate(stage, plan, plan.sha7, repo, env, out, dry_run=True)
        return 0
    if stage == "prod":
        if not confirm:
            print(f"ship: prod needs the owner's approval of {plan.sha7}. Once approved, run:\n"
                  f"  python tools/ship.py prod --confirm-prod {plan.sha7}"
                  + (f" {ALLOW_UNFINISHED}" if allow_unfinished else "")
                  + "".join(" " + subprocess.list2cmdline([x]) for x in rebuild_flags(patch_owed, plan.allow_rebuild)),
                  file=out)
            return 2
        if confirm != plan.sha7:
            print(f"ship: refused. --confirm-prod {confirm} does not match the planned commit {plan.sha7} "
                  "(origin/gamma moved, or the approval is for another commit). Nothing was pushed.", file=out)
            return 1
    data = Path(data_dir) if data_dir else g.main_checkout() / "local_data"
    logs = data / "deploy-logs"
    logs.mkdir(parents=True, exist_ok=True)
    alert = logs / "ALERT"
    alert.unlink(missing_ok=True)
    log = logs / f"{stage}-{plan.sha7}-{datetime.datetime.now():%Y%m%d-%H%M%S}.log"
    budget = step_budgets(data / "deploy-timings.jsonl", stage)
    cenv = child_env(plan, env)
    gate = "ok" if plan.redeploy else release_gate(stage, plan, confirm, repo, env, out, log)
    if gate == "refused":
        return 1

    def run_phase(cmd) -> Result:
        return supervise(cmd, cenv, repo, log, alert, budget, stage=stage, heartbeat=heartbeat, out=out,
                         clock=clock, tick=tick)

    def finish(res: Result, what: str) -> int:
        note = f" (alerted: {', '.join(f'{s} at {e:.0f}s' for s, e in res.alerts)})" if res.alerts else ""
        print(f"ship: {stage} {plan.sha7} {what} finished with exit code {res.rc} after {res.seconds:.0f}s{note}. Log: {log}", file=out)
        return res.rc

    if plan.redeploy:
        print(f"ship: redeploying; full log {log}", file=out)
        return finish(run_phase((build_cmd or deploy_cmd or Plan.deploy_command)(plan)), "deploy")
    if gate == "ok":   # the queue can change while the plan is read and approved: ask again right before the push
        ok, why = release_module().check_ship(repo, stage, plan.target, confirm if stage == "prod" else None, fetch=True)
        if not ok:
            print(f"ship: refused. The release changed since the plan: {why} Nothing was pushed.", file=out)
            return 1
    print(f"ship: pushing (validation runs in the hook, nothing goes live); full log {log}", file=out)
    rc = finish(run_phase(build_cmd(plan) if build_cmd else plan.command()), "push")
    if rc != 0:
        return rc
    tip = landed(plan, g)
    if tip != plan.target:
        print(f"ship: push did not land: origin/{plan.branch} is {tip[:7] or 'missing'}, not {plan.sha7}. Nothing was deployed.", file=out)
        return 1
    print(f"ship: {plan.sha7} is on origin/{plan.branch}; deploying it.", file=out)
    rc = finish(run_phase(deploy_cmd(plan) if deploy_cmd else plan.deploy_command()), "deploy")
    if rc == 0 and gate == "ok":
        try:
            deployed = f"Deployed {plan.sha7}." in log.read_text(encoding="utf-8", errors="replace")
        except OSError:
            deployed = False
        if deployed:
            marked = release_module().mark_shipped(repo, stage, plan.target, say=lambda m: print(m, file=out))
            if marked == 0 and release_module().settings(repo).get("INTENT"):
                return 1 if run_intent_check(stage, plan, repo, out, log, intent_cmd) != 0 else rc
        else:
            print(f"ship: no `Deployed {plan.sha7}.` line in the log, so the release queue is not marked deployed.", file=out)
    return rc


def install_guard(home: Path | None = None, settings_dir: Path | None = None, src: Path | None = None) -> str:
    """Copy tools/claude_push_guard.py to <home>/.claude/hooks/ and write <settings_dir>/settings.json from
    tools/claude_settings_parent.json, merging into any file already there (other keys, other hooks and
    env values are kept; an earlier guard entry is updated in place). The template's %USERPROFILE% is
    replaced by the real home, since the hook's shell may not expand it. Defaults: the user's home, and
    the folder that holds the main checkout."""
    import shutil
    home = Path(home) if home else Path.home()
    src = Path(src) if src else REPO
    settings_dir = Path(settings_dir) if settings_dir else Git(src).main_checkout().parent / ".claude"
    hooks = home / ".claude" / "hooks"
    hooks.mkdir(parents=True, exist_ok=True)
    dest = hooks / "claude_push_guard.py"
    shutil.copyfile(src / "tools" / "claude_push_guard.py", dest)
    tpl = json.loads((src / "tools" / "claude_settings_parent.json").read_text(encoding="utf-8"))
    entry = tpl["hooks"]["PreToolUse"][0]
    command = entry["hooks"][0]["command"].replace("%USERPROFILE%", str(home).replace("\\", "/"))
    entry["hooks"][0]["command"] = command
    target = settings_dir / "settings.json"
    cur = json.loads(target.read_text(encoding="utf-8")) if target.exists() else {}
    cur.setdefault("env", {}).update(tpl["env"])
    pre = cur.setdefault("hooks", {}).setdefault("PreToolUse", [])
    for e in pre:
        for h in e.get("hooks", []):
            if "claude_push_guard.py" in h.get("command", ""):
                h["command"] = command
                e["matcher"] = entry["matcher"]  # an older Bash-only entry must not stay blind to PowerShell
                break
        else:
            continue
        break
    else:
        pre.append(entry)
    settings_dir.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(cur, indent=2) + "\n", encoding="utf-8")
    return f"installed the guard at {dest} and its hook and env into {target}"


def guard_status(home: Path | None = None, src: Path | None = None) -> str:
    """'ok', 'stale' (the installed copy differs from tools/claude_push_guard.py) or 'missing'."""
    home = Path(home) if home else Path.home()
    src = Path(src) if src else REPO
    copy = home / ".claude" / "hooks" / "claude_push_guard.py"
    if not copy.exists():
        return "missing"
    # Line endings differ by checkout (core.autocrlf), so compare the text, not the bytes.
    def text(p):
        return p.read_bytes().replace(b"\r\n", b"\n")
    return "ok" if text(copy) == text(src / "tools" / "claude_push_guard.py") else "stale"


def check_guard(out, home: Path | None = None, src: Path | None = None) -> bool:
    """False (after saying so) when the installed guard copy is stale; a missing copy only warns."""
    st = guard_status(home, src)
    if st == "stale":
        print("ship: refused. The installed push guard (~/.claude/hooks/claude_push_guard.py) differs from "
              "tools/claude_push_guard.py, so sessions use an old guard. run: python tools/ship.py --install-guard", file=out)
        return False
    if st == "missing":
        print("ship: warning: no push guard installed at ~/.claude/hooks/claude_push_guard.py "
              "(run: python tools/ship.py --install-guard).", file=out)
    return True


DEPLOY_PROFILE = "sms-claude"


def default_aws_profile(env) -> str | None:
    """Set AWS_PROFILE to the deploy profile when no credentials are named, so cdk can resolve the
    account (2026-12-09: a ship run without it failed 54 s into cdk diff). Returns what it set."""
    if env.get("AWS_PROFILE") or env.get("AWS_ACCESS_KEY_ID"):
        return None
    env["AWS_PROFILE"] = DEPLOY_PROFILE
    return DEPLOY_PROFILE


def detached(argv: list, stage: str) -> int:
    """Run this same command apart from the calling shell, so killing that does not stop a deploy."""
    tools = str(Path(__file__).resolve().parent)
    if tools not in sys.path:
        sys.path.insert(0, tools)
    import detach
    return detach.run(REPO, f"ship-{stage}", [sys.executable, str(Path(__file__).resolve()), *argv], argv, cwd=REPO,
                      about="head")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Plan, pin, push, then deploy what git accepted, and watch it.",
                                 epilog=f"use: {SHIP_USAGE}")
    ap.add_argument("stage", nargs="?", choices=sorted(BRANCH))
    ap.add_argument("--confirm-prod", metavar="SHA7", help="the 7-character commit the owner approved for prod")
    ap.add_argument("--redeploy", metavar="SHA", help="deploy this commit (already on the branch) again, without pushing")
    ap.add_argument("--rollback", action="store_true", help="allow --redeploy of a commit older than the branch tip")
    ap.add_argument("--allow-rewrite", action="store_true",
                    help="gamma only: ship a commit that lacks commits already on origin/gamma, dropping them (the plan lists them)")
    ap.add_argument("--install-guard", action="store_true",
                    help="copy the push guard to ~/.claude/hooks and merge its hook and env into the parent folder's .claude/settings.json")
    ap.add_argument("--dry-run", action="store_true", help="print the plan and stop")
    ap.add_argument(ALLOW_UNFINISHED, action="store_true",
                    help="deploy although the stage's last rebuild did not finish: this deploy runs it again")
    how = ap.add_mutually_exclusive_group()
    how.add_argument(PATCH_OWED, action="store_true",
                     help="deploy the code without the rebuild and recount, and record that a patch is owed")
    how.add_argument(ALLOW_REBUILD, default="", metavar="REASON", help="let this deploy rebuild stored runs (logged)")
    a = ap.parse_args(argv)
    if a.install_guard:
        print(install_guard())
        return 0
    if not a.stage:
        ap.error("a stage (gamma or prod) is required")
    if a.allow_rewrite and a.stage != "gamma":
        ap.error("--allow-rewrite is for gamma only; prod never rewrites main")
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")
    # a plan only (dry run, or prod not yet confirmed) deploys nothing; a release run is detached as a whole
    if not a.dry_run and (a.stage == "gamma" or a.confirm_prod) and not os.environ.get("SMS_DETACHED"):
        return detached(list(sys.argv[1:] if argv is None else argv), a.stage)
    if not check_guard(sys.stdout):
        return 1
    if default_aws_profile(os.environ):
        print(f"ship: AWS_PROFILE not set; using {DEPLOY_PROFILE}.")
    return run_ship(a.stage, a.confirm_prod, redeploy=a.redeploy, rollback=a.rollback, dry_run=a.dry_run,
                    allow_rewrite=a.allow_rewrite, allow_unfinished=a.allow_unfinished_rebuild,
                    patch_owed=a.patch_owed, allow_rebuild=a.allow_rebuild)


if __name__ == "__main__":
    sys.exit(main())
