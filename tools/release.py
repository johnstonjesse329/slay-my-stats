#!/usr/bin/env python
"""Releases: feature sessions stop at `ready`; ONE shipper merges the ready branches onto gamma and ships.

    python tools/release.py ready <branch> --summary "..." [--with <branch> ...] [--session <id>]
    python tools/release.py status | drop <branch> | hold <branch> | requeue <branch>
    python tools/release.py merge <branch>... [--also <sha>] [--worktree <path>] [--wait-quiet <min> [--wait-max <min>]]
                                                       # the shipper only
    python tools/release.py check-ship <gamma|prod> <sha> [--confirm <sha7>]
    python tools/release.py mark-shipped <gamma|prod> <sha>    # ship.py calls this after a good deploy
    python tools/release.py intent run <local|gamma|prod> [--wait MIN] [--shots] [--worktree PATH]   # site only
    python tools/release.py export-check [<ref>] [--base <ref>]     # site only: exit 0 pass, 1 fail, 2 could not run

Workflow
1. Feature session: finish on a branch cut from origin/main, get the maintainer's OK, then run `ready`.
   You never touch gamma, prod or the game's mod folder. Tell the maintainer "queued" and stop.
   `ready` pushes the branch itself when it exists locally but not on origin (`git push -u origin <branch>`), or
   when local has commits origin lacks (fast-forward only, never force; a diverged branch is refused, and a failed
   push refuses with git's message). A branch that exists neither locally nor on origin is refused.
   `ready` pins the pushed sha (git ls-remote). It refuses a branch that merged gamma or another
   branch in, that holds commits another pushed branch also holds (a branch cut from someone else's unqueued work;
   a descendant of this branch and gamma don't count), or that shares commits with another queued branch.
   A clean branch already merged into gamma is fine. The fix is printed (for a foreign merge, the exact
   `git rebase --onto origin/<BASE> <upstream> <branch>`): rebase onto origin/<BASE>, or list the
   other branch with --with (the two then go in and out together). Pushing more to the branch, or running `ready`
   again with a different --with set, invalidates a release it is in; a branch deleted on origin is skipped by
   `merge` ("deleted on origin"). Pushing more also makes its entry "stale": run `ready` again.
   Site only, intent checks (tools/intent_check.py, intent-checks/README.md): `ready` says whether the branch
   changes a site build input (a UI change). A UI branch must commit intent-checks/<slug>.json (what it is meant
   to change, as assertions); `ready` refuses without a valid one. It then builds the branch in a disposable
   worktree and requires the spec to pass, builds origin/<BASE> in another and requires every "new" expectation
   to FAIL there (an inconclusive baseline is a refusal). A non-UI branch's spec is optional, validated if
   present. Two queued branches with the same slug are refused. The result is kept on the entry
   (intent: spec_blob, local_ok_sha, baseline_sha, checks); a new push invalidates it like the pinned sha.
   Site only (tools/export_check.py): `ready` then runs the gamma deploy's test gate and the browser checks the change
   needs on a clean export of the pinned sha, and refuses a failure or a run that gave no verdict.
   RELEASE_SKIP_EXPORT_CHECKS=1 (for the owner only) skips it. `export-check` runs the same step by hand.
2. Shipper (exactly one session, the project coordinator, on the maintainer's request): `merge <branch>...` makes
   ONE release of the named branches and nothing else. With no names it refuses, lists the ready entries and prints
   the command that ships them all. A named branch that is not queued or not "ready", one already on origin/<BASE>,
   or one whose --with group is not named whole is a refusal before anything is built. One already on gamma but not
   on <BASE> stays a valid member (it is waiting on gamma). Ready entries not named are listed under "Left out" and
   stay ready. In its own worktree on a detached HEAD starting at origin/<GAMMA>, it merges the named entries (in
   ready order, --no-ff, "Merge <branch> (<sha7>) into gamma"). The result is a fast-forward descendant of
   origin/<GAMMA>: gamma is never rewritten. A conflict, or a failing ENTRY_CHECK, bounces that entry (its merge is
   thrown away; the reason is printed). Stale entries are skipped with a reason. If ANY named branch did not get in,
   the release is written invalid and the exit is 1: what ships equals what was named. A new `merge`, `drop`,
   `hold` or a changed sha of a member invalidates the active release. A member whose spec differs in the merged
   tree from the one pinned at `ready` is bounced ("spec changed in merge"); the release records each member's
   spec blob. `merge` does not ship: it prints the
   command (from the release's worktree). A second `merge` while one runs is refused (single-shipper lock).
   Leftover check (site only, settings key LEFTOVERS): every commit in origin/<BASE>..tip must be reachable from a
   member's sha, or prod would get something nobody named. Merges count only when hand-edited (a non-empty
   --remerge-diff). A leftover leaves the release invalid; name its branch, accept the commit with --also <sha>
   (repeatable; stored on the release as "also"), or undo it. `check-ship` runs the same check again for both
   stages against the current origin/<BASE>, and a git failure inside it is a refusal. The mod repo skips it: its
   main is published by hand (Workshop) and lags gamma while test builds are tried, so most of main..gamma there
   is expected.
   Opt-in `--wait-quiet <min>`: first waits until no entry was marked ready/changed (newest `ready_at`) for that
   many minutes (named branches only), polling the queue every ~15 s with a plain read (no lock held), printing a line per change at
   most once a minute; `--wait-max <min>` (default 20) caps the wait, after which it merges anyway and says so.
   The queue lock is held only to snapshot the entries and to write the release, so a slow ENTRY_CHECK never
   blocks `ready`/`drop`/`hold`; one that lands mid-merge makes the new release invalid (with that reason).
3. ship.py gamma refuses any HEAD that is not the active release's tip, and any release whose base is no longer
   origin/<GAMMA> (gamma moved: run `merge` again). ship.py prod refuses unless the release is still active,
   origin/<GAMMA> is exactly its tip, and --confirm-prod is the tip's sha7 (the maintainer's approval of that exact
   sha); prod then fast-forwards main to gamma. Both stages re-run this check right before the push. A subset is a
   new release: hold the entry, merge, ship gamma again.
   Intent gates (site): the shipper runs `release.py intent run local` from the release worktree (serves the tip
   and runs every member's spec) before ship.py gamma; gamma refuses without a passing local result for this tip,
   prod refuses without a passing gamma result. ship.py runs `intent run gamma|prod` itself after each deploy: it
   first polls the stage's served commit (tools/whats_at.py) until it equals the tip, up to --wait minutes
   (default 10), then runs ALL members' specs against that stage (identity is polled; assertions never re-run to
   turn green). A release whose members have no spec records n/a and passes. Results are keyed by release and tip.
4. After a good deploy (exit 0 and a `Deployed <sha7>.` line) ship.py calls `mark-shipped`; prod records the
   release as "deployed" (not proof it is live: tools/whats_at.py is) and clears the members from the queue.
   If the release was invalidated meanwhile, nothing is recorded and a loud line says to tell the maintainer.
   Deployed is not verified: a deploy sets intent.pending; only a passing `intent run <stage>` clears it. If prod's
   run fails or is interrupted the deploy stands, `status` prints a loud line (roll back or fix forward) and
   `intent run prod` can be re-run without redeploying; the release is verified only once it passes.
Humans only: SHIP_ALLOW_ADHOC=1 lets ship.py skip this check (loud warning, logged).

State: <git common dir>/release-queue.json, shared by every worktree, never committed (an older file whose
"candidate" key predates the rename is read as "release"). Every change is a read-modify-write under an OS file
lock and written through a temp file. Entry states: ready, held (maintainer said hold; only `requeue` returns it),
bounced (a merge rejected it), dropped.

ENTRY_CHECK (run after each tentative merge), per repo below. Site: byte-compile every .py file
the merge changed (about a second; when infra/ python or json changed it also runs `cdk synth` for the gamma
stack and bounces the entry if the output has CloudFormation's circular-dependency warning, which cdk prints
but exits 0 on; about 15 s, needs the main checkout's infra venv and cdk.context.json, RELEASE_SKIP_SYNTH=1
skips it; deploy.py's real lanes take minutes: the ingest suite, cdk diff and
the browser checks run once on the final release, at ship.py gamma). Compiled in memory, nothing written.
Mod: `dotnet build -c Release` on the merged tree (a few seconds; a compile error bounces the entry).
Mod "gamma" is the test build: `tools/install_local.py`, run from the release's worktree, tags vX-test.N, pushes
origin/gamma and installs into the game; it refuses any HEAD that is not the active release's tip. The Workshop
upload (the mod's prod) is not gated by this tool.

Exit codes: 0 ok, 1 refused (the reason is printed) or an intent check failed/inconclusive, 2 usage error.
"""
import argparse
import contextlib
import copy
import datetime
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

if os.name == "nt":
    import msvcrt
else:
    import fcntl

SITE = {"BASE": "main", "GAMMA": "gamma", "INFRA_PATHS": ["infra/"], "ENTRY_CHECK": "compile-changed-py", "INTENT": True, "LEFTOVERS": True,
        "NEXT": "cd {worktree}; infra\\.venv\\Scripts\\python.exe tools/ship.py gamma"}
MOD = {"BASE": "main", "GAMMA": "gamma", "INFRA_PATHS": [],
       "ENTRY_CHECK": ["dotnet", "build", "-c", "Release", "-nologo", "-v", "q"],
       "NEXT": "cd {worktree}; python tools/install_local.py   (test build: tags vX-test.N, pushes origin/gamma, installs into the game)"}
QUEUE_FILE = "release-queue.json"
LOCK_FILE = "release-queue.lock"
SHIPPER_LOCK = "release-shipper.lock"
SHIPPER_HOLDER = "release-shipper.holder"
LOCK_WAIT_S = 60.0
LOCK_OFFSET = 1 << 20   # the byte the OS lock covers; the file stays empty and never needs to be that long


class Refused(Exception):
    """A refusal. The message says why and what to do."""


def settings(repo) -> dict:
    return SITE if (Path(repo) / "tools" / "ship.py").exists() else MOD


def now() -> str:
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def git(repo, *args, check=True) -> subprocess.CompletedProcess:
    p = subprocess.run(["git", *args], cwd=repo, stdin=subprocess.DEVNULL, capture_output=True, text=True,
                       encoding="utf-8", errors="replace", env={**os.environ, "GIT_TERMINAL_PROMPT": "0"})
    if check and p.returncode != 0:
        raise Refused(f"git {' '.join(args)} failed: {(p.stderr or p.stdout).strip()[:300]}")
    return p


def gout(repo, *args) -> str:
    return git(repo, *args).stdout.strip()


def glines(repo, *args) -> list[str]:
    return [x for x in gout(repo, *args).splitlines() if x.strip()]


def rev(repo, ref) -> str:
    return gout(repo, "rev-parse", "--verify", f"{ref}^{{commit}}")


def is_ancestor(repo, a, b) -> bool:
    return git(repo, "merge-base", "--is-ancestor", a, b, check=False).returncode == 0


def common_dir(repo) -> Path:
    d = Path(gout(repo, "rev-parse", "--git-common-dir"))
    return d if d.is_absolute() else (Path(repo) / d).resolve()


def toplevel(cwd=".") -> Path:
    return Path(gout(cwd, "rev-parse", "--show-toplevel"))


# ---- locking and state ----

class FileLock:
    """An OS lock on a sibling file. Blocks up to `wait` seconds (0 = try once) then raises Refused."""

    def __init__(self, path: Path, wait: float = LOCK_WAIT_S, what: str = "the release queue"):
        self.path, self.wait, self.what, self.fd = Path(path), wait, what, None

    def _try(self) -> bool:
        try:
            if os.name == "nt":
                os.lseek(self.fd, LOCK_OFFSET, 0)
                msvcrt.locking(self.fd, msvcrt.LK_NBLCK, 1)
            else:
                fcntl.flock(self.fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return True
        except OSError:
            return False

    def __enter__(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        # Nothing is ever written to the lock file: a write into a byte another process has locked fails on
        # Windows. msvcrt.locking can lock a byte past the end of an empty file.
        self.fd = os.open(str(self.path), os.O_RDWR | os.O_CREAT, 0o644)
        end = time.monotonic() + self.wait
        while not self._try():
            if time.monotonic() >= end:
                os.close(self.fd)
                raise Refused(f"{self.what} is locked by another process ({self.path.name}); try again in a moment.")
            time.sleep(0.05)
        return self

    def __exit__(self, *exc):
        try:
            if os.name == "nt":
                os.lseek(self.fd, LOCK_OFFSET, 0)
                msvcrt.locking(self.fd, msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(self.fd, fcntl.LOCK_UN)
        finally:
            os.close(self.fd)


def empty_state() -> dict:
    return {"version": 1, "entries": {}, "release": None, "history": []}


def read_state(repo) -> dict:
    f = common_dir(repo) / QUEUE_FILE
    if not f.exists():
        return empty_state()
    try:
        data = json.loads(f.read_text(encoding="utf-8"))
    except ValueError as e:
        raise Refused(f"{f} is not valid JSON ({e}); fix or remove it.")
    if data.get("version") != 1:
        raise Refused(f"{f} has version {data.get('version')!r}; this tool reads version 1.")
    if "candidate" in data:   # written before the rename
        data.setdefault("release", data.pop("candidate"))
        data.pop("candidate", None)
    return data


@contextlib.contextmanager
def queue(repo):
    """Locked read-modify-write: yields the state; saves it when the block ends without an error."""
    cd = common_dir(repo)
    with FileLock(cd / LOCK_FILE):
        data = read_state(repo)
        yield data
        fd, tmp = tempfile.mkstemp(dir=cd, prefix=QUEUE_FILE + ".", suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(data, fh, indent=2)
                fh.write("\n")
            os.replace(tmp, cd / QUEUE_FILE)
        except BaseException:
            with contextlib.suppress(OSError):
                os.unlink(tmp)
            raise


def invalidate(data: dict, reason: str, say=print) -> None:
    c = data.get("release")
    if c and c["state"] == "active":
        c["state"], c["invalid_reason"] = "invalid", reason
        say(f"release: release {c['id']} is now invalid ({reason}).")


def is_member(data: dict, branch: str) -> bool:
    c = data.get("release")
    return bool(c and c["state"] == "active" and branch in c["members"])


# ---- ready / requeue / drop / hold ----

def push_branch(repo, branch: str, extra: list) -> None:
    """Plain `git push` of the local branch (never --force); a failure refuses with git's own message."""
    p = git(repo, "push", *extra, "origin", f"refs/heads/{branch}:refs/heads/{branch}", check=False)
    if p.returncode != 0:
        raise Refused(f"git push of {branch} failed: {(p.stderr or p.stdout).strip()[:300]}")


def fetch_branch(repo, branch: str) -> str:
    """Pin the sha origin holds for exactly that branch right now (ls-remote: atomic, and unlike FETCH_HEAD it
    can't be overwritten by a fetch running at the same time), then fetch the branch so the commits are here."""
    r = git(repo, "ls-remote", "--heads", "origin", f"refs/heads/{branch}", check=False)
    line = r.stdout.strip().splitlines()[0] if r.returncode == 0 and r.stdout.strip() else ""
    local = git(repo, "rev-parse", "--verify", "-q", f"refs/heads/{branch}^{{commit}}", check=False)
    local_sha = local.stdout.strip() if local.returncode == 0 else ""
    if not line:
        if not local_sha:
            raise Refused(f"{branch} exists neither locally nor on origin; nothing to release.")
        push_branch(repo, branch, ["-u"])
        line = git(repo, "ls-remote", "--heads", "origin", f"refs/heads/{branch}").stdout.strip().splitlines()[0]
    elif local_sha and local_sha != line.split()[0]:
        # origin has it: push only local commits origin lacks, and only as a fast-forward (never force)
        git(repo, "fetch", "--no-tags", "origin", f"+refs/heads/{branch}:refs/remotes/origin/{branch}", check=False)
        remote_sha = line.split()[0]
        if git(repo, "cat-file", "-e", f"{remote_sha}^{{commit}}", check=False).returncode == 0 \
                and not is_ancestor(repo, local_sha, remote_sha):
            if not is_ancestor(repo, remote_sha, local_sha):
                raise Refused(f"local {branch} and origin/{branch} have diverged; not pushing (no force). "
                              "Rebase or merge so it fast-forwards, push, then run ready again.")
            push_branch(repo, branch, [])
            line = git(repo, "ls-remote", "--heads", "origin", f"refs/heads/{branch}").stdout.strip().splitlines()[0]
    sha = line.split()[0]
    p = git(repo, "fetch", "--no-tags", "origin", f"+refs/heads/{branch}:refs/remotes/origin/{branch}", check=False)
    if p.returncode != 0 or git(repo, "cat-file", "-e", f"{sha}^{{commit}}", check=False).returncode != 0:
        raise Refused(f"could not fetch {branch} at {sha[:7]} (it may have just moved); run ready again. "
                      + (p.stderr or "").strip()[:160])
    return sha


def fetch_all(repo) -> None:
    git(repo, "fetch", "--no-tags", "--prune", "origin")


def own_commits(repo, base: str, sha: str) -> set[str]:
    return set(glines(repo, "rev-list", f"{base}..{sha}"))


def remote_branches(repo) -> list[str]:
    pre = "refs/remotes/origin/"
    return [r[len(pre):] for r in glines(repo, "for-each-ref", "--format=%(refname)", pre)
            if r.startswith(pre) and r != pre + "HEAD"]


def foreign_commits(repo, cfg, data, branch, sha, base, mine, with_) -> None:
    """Refuse a commit that another origin branch also holds when that branch is neither this one, gamma,
    named in --with, nor a descendant of this branch (a descendant is built on top of us: fine for us)."""
    skip = {branch, cfg["GAMMA"], cfg["BASE"], *with_,
            *(o for o, e in data["entries"].items() if branch in e.get("with", []) and e["state"] != "dropped")}
    for other in sorted(remote_branches(repo)):
        if other in skip:
            continue
        tip = rev(repo, f"refs/remotes/origin/{other}")
        if tip == base or is_ancestor(repo, sha, tip) or is_ancestor(repo, tip, base):
            continue
        hit = sorted(mine & own_commits(repo, base, tip))
        if hit:
            raise Refused(f"{branch} contains {len(hit)} commit(s) that origin/{other} also holds (first: {hit[0][:7]}), "
                          f"and {other} is not part of this release: it was built on someone else's pushed work. "
                          f"Rebase onto origin/{cfg['BASE']} (git rebase --onto origin/{cfg['BASE']} origin/{other} {branch}), "
                          f"or ready {other} too and run ready {branch} --with {other}.")


def rebase_fix(repo, cfg, branch, sha, base) -> str:
    """The commands that drop foreign merges from `branch`: `git rebase --onto origin/<BASE> <upstream> <branch>`
    replays only the commits not reachable from <upstream>, and a rebase without --rebase-merges drops merge
    commits. <upstream> is origin/<GAMMA> when every foreign merge parent is on gamma (the branch was cut from
    or merged gamma), else the one foreign parent. With several unrelated foreign parents no single command is
    safe, so only the check afterwards is given."""
    gamma = f"origin/{cfg['GAMMA']}"
    foreign = []
    for line in glines(repo, "rev-list", "--merges", "--parents", f"{base}..{sha}"):
        foreign += [p for p in line.split()[2:] if not is_ancestor(repo, p, base) and p not in foreign]
    check = (f"Then check `git log --oneline origin/{cfg['BASE']}..{branch}` lists only your commits, "
             f"and push with `git push --force-with-lease origin {branch}`.")
    if foreign and all(is_ancestor(repo, p, rev(repo, gamma)) for p in foreign):
        upstream = gamma
    elif len(foreign) == 1:
        upstream = foreign[0]
    else:
        return check
    return f"Fix: `git rebase --onto origin/{cfg['BASE']} {upstream} {branch}`. " + check


def check_clean(repo, cfg, data, branch, sha, with_) -> None:
    """Refuse a branch that is not a clean line of commits on origin/<BASE>, or that shares commits with
    another queued branch not named in `with_`. Every refusal names the fix."""
    base = rev(repo, f"origin/{cfg['BASE']}")
    mine = own_commits(repo, base, sha)
    if not mine:
        raise Refused(f"{branch} has no commits beyond origin/{cfg['BASE']}: nothing to release "
                      "(already merged, or based on the wrong branch).")
    # A merge of a declared --with partner (at its pinned sha or origin tip, or earlier) is fine.
    partner_tips = []
    for w in sorted(with_):
        pinned = data["entries"].get(w, {}).get("sha")
        if pinned:
            partner_tips.append(pinned)
        r = git(repo, "rev-parse", "--verify", f"refs/remotes/origin/{w}^{{commit}}", check=False)
        if r.returncode == 0 and r.stdout.strip():
            partner_tips.append(r.stdout.strip())
    for line in glines(repo, "rev-list", "--merges", "--parents", f"{base}..{sha}"):
        c, *parents = line.split()
        bad = [p for p in parents[1:] if not is_ancestor(repo, p, base)
               and not any(is_ancestor(repo, p, t) for t in partner_tips)]
        if bad:
            raise Refused(f"{branch} contains merge {c[:7]} of {bad[0][:7]}, which is not on origin/{cfg['BASE']} "
                          f"(a merge of gamma or a branch not named in --with). Rebase onto origin/{cfg['BASE']} "
                          "without merge commits of other branches, then push and run ready again. "
                          + rebase_fix(repo, cfg, branch, sha, base))
    foreign_commits(repo, cfg, data, branch, sha, base, mine, with_)
    for other, e in data["entries"].items():
        if other == branch or e["state"] == "dropped":
            continue
        if other in with_ or branch in e.get("with", []):
            continue
        shared = mine & own_commits(repo, base, e["sha"])
        if shared:
            raise Refused(f"{branch} shares {len(shared)} commit(s) with queued branch {other} "
                          f"(first: {sorted(shared)[0][:7]}). If they belong together, run ready on both with "
                          f"--with (ready {branch} --with {other}); otherwise rebase {branch} onto origin/{cfg['BASE']}.")


def _ready_checks(repo, cfg, data, branch, sha, summary, with_, requeue):
    """The state and cleanliness checks `ready` makes before writing; returns (summary, with_). Run once on a
    plain read (before the slow intent runs) and again under the queue lock."""
    e = data["entries"].get(branch)
    if requeue:
        if not e or e["state"] not in ("held", "bounced"):
            raise Refused(f"{branch} is not held or bounced; nothing to requeue.")
        with_ = e.get("with", [])
        summary = e["summary"]
    elif e and e["state"] == "held":
        raise Refused(f"{branch} was held by the maintainer. Only `release.py requeue {branch}` brings it back.")
    elif e and e["state"] == "bounced" and e["sha"] == sha:
        raise Refused(f"{branch} was bounced ({e['reason']}) and has not changed. Push a fix, then run ready again.")
    elif not summary:
        raise Refused("--summary is required.")
    check_clean(repo, cfg, data, branch, sha, set(with_))
    if cfg.get("INTENT"):
        slug = _ic().branch_slug(branch)
        for other, oe in data["entries"].items():
            if other != branch and oe["state"] != "dropped" and _ic().branch_slug(other) == slug:
                raise Refused(f"{branch} and queued branch {other} map to the same intent spec file "
                              f"(intent-checks/{slug}.json). Rename one branch.")
    return summary, with_


def export_ready(repo, sha: str, base: str, say=print) -> None:
    """Refuse a sha whose checks fail, or give no verdict, on a clean export (tools/export_check.py). A repo
    whose commit has no tools/deploy.py has no deploy gate to run."""
    if not gout(repo, "ls-tree", "--name-only", sha, "--", "tools/deploy.py"):
        return
    ec = _export_check()
    code, why = ec.run(repo, sha, base, say)
    if code == ec.FAIL:
        raise Refused(f"the checks fail on a clean export of {sha[:7]}: {why}. Fix, push and run ready again.")
    if code != ec.PASS:
        raise Refused(f"the checks could not run on a clean export of {sha[:7]}: {why}. Fix that and run ready again. "
                      f"({ec.SKIP_VAR}=1 is for the owner only.)")


def cmd_ready(repo, branch, summary, with_, session=None, say=print, requeue=False) -> int:
    cfg = settings(repo)
    sha = fetch_branch(repo, branch)
    fetch_all(repo)
    intent = None
    if cfg.get("INTENT"):   # the slow part (builds and browser runs) happens outside the queue lock
        _ready_checks(repo, cfg, read_state(repo), branch, sha, summary, with_, requeue)
        intent = intent_ready(repo, cfg, branch, sha, say)
        export_ready(repo, sha, f"origin/{cfg['GAMMA']}", say)
    with queue(repo) as data:
        e = data["entries"].get(branch)
        summary, with_ = _ready_checks(repo, cfg, data, branch, sha, summary, with_, requeue)
        if is_member(data, branch):
            if (e or {}).get("sha") != sha:
                invalidate(data, f"{branch} moved to {sha[:7]} after the release was built", say)
            elif sorted(set(with_)) != sorted((e or {}).get("with", [])):
                invalidate(data, f"{branch}'s --with set changed after the release was built", say)
        data["entries"][branch] = {"sha": sha, "summary": summary, "with": sorted(set(with_)),
                                   "session": session or (e or {}).get("session", ""), "ready_at": now(),
                                   "state": "ready", "reason": ""}
        if intent:
            data["entries"][branch]["intent"] = intent
    say(f"release: {branch} is {'requeued' if requeue else 'ready'} at {sha[:7]}"
        + (f", together with {', '.join(sorted(set(with_)))}" if with_ else "") + ".")
    return 0


def cmd_set_state(repo, branch, state, reason, say=print) -> int:
    with queue(repo) as data:
        e = data["entries"].get(branch)
        if not e:
            raise Refused(f"{branch} is not in the queue (see: release.py status).")
        was_member = is_member(data, branch)
        e["state"], e["reason"] = state, reason
        if was_member:
            invalidate(data, f"{branch} was {state}", say)
    say(f"release: {branch} is {state}.")
    return 0


# ---- intent checks (site only: cfg["INTENT"]; the mod repo never imports tools/intent_check.py) ----

SPEC_EXAMPLE = ('{"branch": "<branch>", "summary": "one line: what changes for the user", "acceptance": ["plain-language criterion"], '
                '"checks": [{"name": "...", "path": "/u/{player}", "ready_when": "<selector visible once the page has loaded>", '
                '"expect": [{"selector": "<the new element>", "min": 1, "new": true}]}]}')
INTENT_STAGES = ("local", "gamma", "prod")


def _export_check():
    here = str(Path(__file__).resolve().parent)
    if here not in sys.path:
        sys.path.insert(0, here)
    import export_check
    return export_check


def _ic():
    here = str(Path(__file__).resolve().parent)
    if here not in sys.path:
        sys.path.insert(0, here)
    import intent_check
    return intent_check


def spec_blob(repo, ref: str, branch: str) -> str:
    """The blob id of the branch's intent spec at `ref`, or "" when it has none there."""
    r = git(repo, "rev-parse", "--verify", "-q", f"{ref}:{_ic().spec_path(branch)}", check=False)
    return r.stdout.strip() if r.returncode == 0 else ""


def remove_worktree(repo, wt: Path, say=print) -> None:
    """Remove a disposable worktree with tools/worktree_remove.py (it unlinks every junction first and checks the
    main checkout's art folders). A failure is a loud warning, never an exception that hides the real result."""
    tool = Path(__file__).resolve().parent / "worktree_remove.py"
    p = subprocess.run([sys.executable, str(tool), str(wt), "--unmerged", "--force-dirty"], cwd=repo,
                       stdin=subprocess.DEVNULL, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if p.returncode != 0:
        say(f"intent: WARNING: could not remove the disposable worktree {wt} (exit {p.returncode}); remove it with "
            f"python tools/worktree_remove.py \"{wt}\" --unmerged --force-dirty. {(p.stdout + p.stderr).strip()[-300:]}")


@contextlib.contextmanager
def intent_worktree(repo, ref: str, kind: str, say=print):
    """A disposable detached worktree at `ref`, next to the repo folder; removed afterwards."""
    repo = Path(repo)
    wt = repo.parent / f"{repo.name}-intent-{kind}-{os.getpid()}"
    git(repo, "worktree", "add", "-q", "--detach", str(wt), ref)
    try:
        yield wt
    finally:
        remove_worktree(repo, wt, say)


def intent_ready(repo, cfg, branch: str, sha: str, say=print) -> dict | None:
    """Classify the branch and, for a UI change, require a valid spec that passes on the branch's own build and
    whose `new` expectations fail on origin/<BASE>. Returns the entry's intent record (None: no spec)."""
    ic = _ic()
    path = ic.spec_path(branch)
    try:
        ui = ic.ui_files_changed(repo, f"origin/{cfg['BASE']}", sha)
    except ic.IntentError as e:
        raise Refused(str(e))
    blob = spec_blob(repo, sha, branch)
    say(f"intent: {branch} is a UI change ({len(ui)} site input file(s), first: {ui[0]}); a spec at {path} is required." if ui else
        f"intent: {branch} touches no site build input, so it is not a UI change; a spec at {path} is optional.")
    if not blob:
        if ui:
            raise Refused(f"{branch} changes the site but has no intent spec. Commit {path} (what the branch is meant to change, "
                          f"as assertions; see intent-checks/README.md), push, and run ready again. Minimal example: {SPEC_EXAMPLE}")
        return None
    obj, problems = ic.load_spec(git(repo, "show", f"{sha}:{path}").stdout, branch)
    if problems:
        raise Refused(f"{path} is not a valid intent spec:\n  - " + "\n  - ".join(problems))
    rec = {"spec_blob": blob, "ui": bool(ui), "local_ok_sha": "", "baseline_sha": "", **ic.spec_stats(obj)}
    if not ui:
        say(f"intent: {path} is valid (not run: not a UI change).")
        return rec
    player = obj.get("player") or ic.DEFAULT_PLAYER
    shots = ic.main_checkout(repo) / "output" / "intent" / ic.branch_slug(branch)
    base_sha = rev(repo, f"origin/{cfg['BASE']}")
    for kind, ref, baseline in (("branch", sha, False), ("baseline", base_sha, True)):
        say(f"intent: running {path} against {'origin/' + cfg['BASE'] + ' (baseline: new expectations must fail)' if baseline else 'the branch build'}...")
        try:
            with intent_worktree(repo, ref, kind, say) as wt, ic.serve_local(wt, [player], rederive=obj.get("rederive") is True,
                                                                           slug=ic.branch_slug(branch), label=kind,
                                                                           reparse=ic.reparse_uploads(obj)) as url:
                res = ic.run_spec([obj], url, shots_dir=shots, baseline=baseline)
        except ic.IntentError as e:
            raise Refused(f"the intent check could not run: {e}")
        if not res.ok:
            raise Refused(("the spec does not prove the change on the baseline" if baseline else "the spec fails on the branch's own build")
                          + (" (INCONCLUSIVE: no verdict is possible)" if res.inconclusive else "") + ":\n  - "
                          + "\n  - ".join(res.failures) + f"\n  screenshots: {shots}")
    rec["local_ok_sha"], rec["baseline_sha"] = sha, base_sha
    say(f"intent: {path} passes on the branch and fails where it should on origin/{cfg['BASE']} ({len(rec['checks'])} check(s)).")
    return rec


def intent_state(c: dict | None, stage: str, tip: str) -> str:
    """"na" (no member has a spec), "ok" (a recorded passing run of this stage for this tip) or "missing"."""
    it = (c or {}).get("intent") or {}
    if not it.get("members"):
        return "na"
    r = (it.get("results") or {}).get(stage)
    return "ok" if r and r.get("ok") and r.get("tip") == tip else "missing"


def intent_refusal(c: dict, stage: str) -> str:
    """The reason a ship stage may not go ahead for lack of an intent result, or ""."""
    need = {"gamma": "local", "prod": "gamma"}[stage]
    if intent_state(c, need, c["tip"]) != "missing":
        return ""
    return (f"the intent check has not passed on {need} for release {c['id']} tip {c['tip'][:7]}. Run: "
            f"python tools/release.py intent run {need}" + (" (from the release worktree)" if need == "local" else ""))


def _release_specs(repo, c: dict) -> list[tuple[str, dict]]:
    """Every member's spec read from its pinned sha; refuses one that changed since the merge or is invalid."""
    ic = _ic()
    pinned = (c.get("intent") or {}).get("members", {})
    out = []
    for b, sha in c["members"].items():
        blob = spec_blob(repo, sha, b)
        if not blob:
            continue
        if pinned and pinned.get(b) not in (None, blob):
            raise Refused(f"{b}'s spec changed since the release was merged; run release.py merge <branch>... again.")
        obj, problems = ic.load_spec(git(repo, "show", f"{sha}:{ic.spec_path(b)}").stdout, b)
        if problems:
            raise Refused(f"{ic.spec_path(b)} is not valid: " + "; ".join(problems))
        out.append((b, obj))
    return out


def cmd_intent_run(repo, stage: str, wait: float = 10.0, shots: bool = False, worktree=None, say=print,
                   sleep=time.sleep) -> int:
    """Run every member's spec against a stage and record the verdict on the release (see the docstring)."""
    cfg = settings(repo)
    if not cfg.get("INTENT"):
        raise Refused("intent checks are for the site repo.")
    ic = _ic()
    data = read_state(repo)
    c = data.get("release")
    if not c:
        raise Refused("no release exists. Build one: release.py ready <branch>, then release.py merge <branch>.")
    if c["state"] == "invalid" or (c["state"] == "deployed" and stage != "prod"):
        raise Refused(f"release {c['id']} is {c['state']}"
                      + (f" ({c['invalid_reason']})" if c.get("invalid_reason") else "") + ".")
    cid, tip = c["id"], c["tip"]
    specs = _release_specs(repo, c)
    failures: list[str] = []
    checks, inconclusive = 0, False
    shots_dir = ic.main_checkout(repo) / "output" / "intent" / cid
    if not specs:
        say(f"intent: {stage}: no member has a spec: n/a (pass).")
    else:
        try:
            if stage == "local":
                wt = Path(worktree) if worktree else toplevel()
                head = rev(wt, "HEAD")
                if head != tip:
                    raise Refused(f"{wt} is at {head[:7]}, not the release tip {tip[:7]}: run this from the release worktree "
                                  "(or pass --worktree).")
                if gout(wt, "status", "--porcelain", "--untracked-files=no"):
                    raise Refused(f"{wt} has uncommitted changes: the check would not be of the release tip.")
                plain = [o for _, o in specs if o.get("rederive") is not True]
                again = [o for _, o in specs if o.get("rederive") is True]
                res = ic.Result()
                if plain:
                    players = sorted({o.get("player") or ic.DEFAULT_PLAYER for o in plain})
                    with ic.serve_local(wt, players) as url:
                        res = ic.run_spec(plain, url, shots_dir=shots_dir, keep_shots=shots)
                # A spec that asks for re-derived data is served apart, so the others see the data they always did.
                for o in again:
                    with ic.serve_local(wt, [o.get("player") or ic.DEFAULT_PLAYER], rederive=True,
                                        slug=ic.branch_slug(o["branch"]), label="release",
                                        reparse=ic.reparse_uploads(o)) as url:
                        res = ic.merge_results(res, ic.run_spec([o], url, shots_dir=shots_dir, keep_shots=shots))
            else:
                reached, seen = ic.wait_for_sha(lambda: served_sha(repo, stage), tip, wait, say, sleep)
                if not reached:
                    res = None
                    failures = [f"inconclusive: {stage} does not serve the release tip {tip[:7]} ({seen}) after {wait:g} min; "
                                "nothing was asserted"]
                    inconclusive = True
                else:
                    res = ic.run_spec([o for _, o in specs], ic.STAGE_URLS[stage], shots_dir=shots_dir, keep_shots=shots,
                                      cookie=ic.gamma_cookie(repo) if stage == "gamma" else None)
            if res:
                failures, checks, inconclusive = res.failures, res.checks, res.inconclusive
        except ic.IntentError as e:
            failures, inconclusive = [f"inconclusive: {e}"], True
    ok = not failures
    with queue(repo) as d2:
        cur = d2.get("release")
        if not cur or cur["id"] != cid or cur["tip"] != tip:
            raise Refused(f"the release changed while the check ran (now {cur['id'] if cur else 'none'}); nothing was recorded.")
        it = cur.setdefault("intent", {"members": {}, "results": {}})
        it.setdefault("results", {})[stage] = {"tip": tip, "ok": ok, "at": now(), "failures": failures, "checks": checks,
                                                "na": not specs, "inconclusive": inconclusive}
        if ok and it.get("pending") == stage:
            it.pop("pending")
        if stage == "prod":
            if ok:
                it.pop("prod_failed", None)
            else:
                it["prod_failed"] = True
    for line in failures:
        say("FAIL " + line)
    say(f"intent: {stage}: " + ("n/a" if not specs else f"{checks} check(s) {'passed' if ok else 'FAILED'}"
        + (" (INCONCLUSIVE)" if inconclusive else "")) + f" for release {cid} tip {tip[:7]}; screenshots: {shots_dir}")
    if stage == "prod" and not ok:
        say("intent: PROD IS DEPLOYED BUT NOT VERIFIED. Roll back or fix forward; re-run `release.py intent run prod` "
            "(it never redeploys) until it passes.")
    return 0 if ok else 1


# ---- status ----

def cmd_status(repo, say=print) -> int:
    cfg = settings(repo)
    data = read_state(repo)
    try:
        fetch_all(repo)
        fetched = True
    except Refused as e:
        say(f"release: could not fetch ({e}); stale marks below are unchecked.")
        fetched = False
    say("Entries:")
    if not data["entries"]:
        say("  (none)")
    for b, e in sorted(data["entries"].items(), key=lambda kv: kv[1]["ready_at"]):
        state = e["state"]
        if fetched and state in ("ready", "held", "bounced"):
            r = git(repo, "rev-parse", "--verify", f"refs/remotes/origin/{b}^{{commit}}", check=False)
            cur = r.stdout.strip() if r.returncode == 0 else ""
            if cur != e["sha"]:
                state += (f" STALE (origin/{b} is {cur[:7]}; run ready again)" if cur
                          else f" STALE (deleted on origin; {b} cannot ship)")
        say(f"  {b:<32} {e['sha'][:7]}  {state}  {e['summary']}"
            + (f"  [with {', '.join(e['with'])}]" if e.get("with") else "")
            + (f"  ({e['reason']})" if e.get("reason") else ""))
        it = e.get("intent")
        if it and state.startswith(("ready", "held", "bounced")):
            say(f"      intent: {len(it.get('checks', []))} checks: " + "; ".join(it.get("checks", [])))
            for a in it.get("acceptance", []):
                say(f"        agreed: {a}")
    c = data.get("release")
    say("Release: " + ("none" if not c else
        f"{c['id']} tip {c['tip'][:7]} base {c['base'][:7]} state {c['state']}"
        + (f" ({c['invalid_reason']})" if c.get("invalid_reason") else "")
        + f", approved {c['approved'][:7] if c.get('approved') else 'no'}"))
    if c:
        for b, s in c["members"].items():
            say(f"  member {b} {s[:7]}")
        for b, why in c.get("bounced", {}).items():
            say(f"  bounced {b}: {why}")
        it = c.get("intent")
        if it and it.get("members"):
            say("  intent specs: " + ", ".join(sorted(it["members"])))
            for st in INTENT_STAGES:
                r = (it.get("results") or {}).get(st)
                say(f"  intent {st}: " + ("not run" if not r else
                    (f"{'ok' if r['ok'] else 'FAILED'} at {r['at']}, {r['checks']} check(s)" if r.get("tip") == c["tip"]
                     else f"result is for another tip ({str(r.get('tip'))[:7]}): run again")))
        if it and (it.get("prod_failed") or it.get("pending") == "prod"):
            say("  !!! PROD IS DEPLOYED BUT NOT VERIFIED by the intent check: roll back or fix forward, then re-run "
                "`release.py intent run prod` until it passes.")
        elif it and it.get("pending"):
            say(f"  intent: {it['pending']} is deployed but not yet verified: run `release.py intent run {it['pending']}`.")
    stage = None
    if c and c["state"] == "deployed":
        stage = "prod"
    elif c and c["state"] == "active" and c.get("gamma_deployed_at"):
        stage = "gamma"
    if stage:
        say(live_line(repo, stage, c["tip"]))
    else:
        say("(deployed = ship succeeded; confirm live with tools/whats_at.py live)")
    return 0


def served_sha(repo, stage: str) -> str:
    """The commit the stage serves right now, read in-process from tools/whats_at.py (the site's `live --stage`).
    Raises Refused when it cannot be read or does not apply (the mod's Workshop check matches release tags)."""
    if settings(repo) is not SITE:
        raise Refused("not available for mod test builds (use install_local --verify-loaded)")
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    try:
        import whats_at
        return whats_at.read_stamp(stage)["commit"]
    except Exception as e:  # network, cookie, unreadable stamp: status never fails because of it
        raise Refused(str(e) or type(e).__name__)
    finally:
        sys.path.pop(0)


def live_line(repo, stage: str, tip: str) -> str:
    try:
        served = served_sha(repo, stage)
    except Refused as e:
        if "not available" in str(e):
            return f"live check: {e}"
        return f"live: unknown ({e})"
    ok = served == tip or git(repo, "merge-base", "--is-ancestor", tip, served, check=False).returncode == 0
    return f"live: yes (serves {served[:7]})" if ok else f"live: NO, serves {served[:7]}"


# ---- leftovers: nothing reaches prod that nobody named ----

def contained(repo, a: str, b: str) -> bool:
    """is_ancestor for the leftover rules: git failing to answer is a refusal, never a "no"."""
    p = git(repo, "merge-base", "--is-ancestor", a, b, check=False)
    if p.returncode not in (0, 1):
        raise Refused(f"git merge-base --is-ancestor {a} {b} failed: {(p.stderr or p.stdout).strip()[:300]}")
    return p.returncode == 0


LOG_MARK = "\x01\x01"


def _unnamed(repo, tip: str, main: str, explained_shas, explained_commits) -> list[tuple[str, str]]:
    """leftovers() with full shas."""
    span = [tip, f"^{main}", *(f"^{s}" for s in sorted(set(explained_shas))), "--"]
    found = [line.partition(" ")[::2] for line in glines(repo, "log", "--no-merges", "--format=%H %s", *span)]
    # A merge counts only when someone edited it by hand: --remerge-diff is empty for a merge git can redo itself.
    log = git(repo, "log", "--merges", "--remerge-diff", "--no-ext-diff", "--no-textconv",
              f"--format={LOG_MARK}%H %s", *span).stdout
    for chunk in log.split(LOG_MARK)[1:]:
        head, _, diff = chunk.partition("\n")
        if diff.strip():
            found.append(head.partition(" ")[::2])
    return [(sha, subject) for sha, subject in found if sha not in explained_commits]


def leftovers(repo, tip: str, main: str, explained_shas, explained_commits) -> list[tuple[str, str]]:
    """(sha7, subject) of every commit in main..tip that nobody named: not reachable from a member's sha
    (explained_shas) and not listed in explained_commits. Merges count only when hand-edited."""
    return [(sha[:7], subject) for sha, subject in _unnamed(repo, tip, main, explained_shas, explained_commits)]


def release_leftovers(repo, data: dict, c: dict, tip: str, main: str) -> list[tuple[str, str]]:
    """The leftovers (full shas) of release record `c` against `main`."""
    return _unnamed(repo, tip, main, c["members"].values(), set(c.get("also", {})))


def leftover_text(cfg, left: list) -> str:
    return (f"{len(left)} commit(s) would reach prod that nobody named (in origin/{cfg['BASE']}..the release tip):\n"
            + "".join(f"  {sha[:7]} {subject}\n" for sha, subject in left)
            + "Ways out: name its branch in `release.py merge <branch>...`, accept one commit with `--also <sha>`, "
              "or take the change out with `release.py undo <branch>`.")


# ---- merge ----

def groups(entries: dict) -> list[list[str]]:
    """Entries joined by `with` (either direction) are one unit, ordered by their earliest ready_at."""
    parent = {b: b for b in entries}

    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x
    for b, e in entries.items():
        for w in e.get("with", []):
            if w in entries:
                parent[find(w)] = find(b)
    out: dict[str, list[str]] = {}
    for b in entries:
        out.setdefault(find(b), []).append(b)
    units = [sorted(g, key=lambda b: entries[b]["ready_at"]) for g in out.values()]
    return sorted(units, key=lambda g: entries[g[0]]["ready_at"])


def py_files_changed(wt: Path, a: str, b: str) -> list[str]:
    names = glines(wt, "diff", "--name-only", "--diff-filter=AM", a, b)
    return [n for n in names if n.endswith(".py") and (Path(wt) / n).exists()]


COMPILE = ("import sys\n"
           "bad = 0\n"
           "for f in sys.argv[1:]:\n"
           "    try:\n"
           "        compile(open(f, encoding='utf-8').read(), f, 'exec')\n"
           "    except (SyntaxError, ValueError) as e:\n"
           "        print(f'{f}: {e}'); bad = 1\n"
           "sys.exit(bad)\n")


CYCLE_TEXT = ("Circular Dependencies for resource", "Circular dependency between resources")
SYNTH_STACK = "SlayMyStatsGammaStack"   # what a release deploys to gamma
SYNTH_TIMEOUT_S = 600


def infra_files_changed(wt: Path, a: str, b: str) -> list[str]:
    """Python and JSON files under infra/ that changed between a and b (its tests excluded: they cannot move
    a resource), including deletions: a removed file can change what the stack builds."""
    names = glines(wt, "diff", "--name-only", a, b)
    return [n for n in names if n.startswith("infra/") and not n.startswith("infra/tests/")
            and n.endswith((".py", ".json"))]


def cycle_verdict(returncode: int, output: str) -> tuple[bool, str]:
    """The decision for `cdk synth`: the entry is bounced when the output holds CloudFormation's
    circular-dependency text (cdk only warns and exits 0, then `cdk deploy` fails on it) or synth itself failed.
    Returns (ok, output tail, or the matching lines first when it is a cycle)."""
    lines = (output or "").strip().splitlines()
    hits = [ln.strip()[:300] for ln in lines if any(t in ln for t in CYCLE_TEXT)]
    if hits:
        return False, "circular dependency in the stack (cdk synth):\n" + "\n".join(hits[:4])
    return returncode == 0, "\n".join(lines[-6:])


def cycle_check(wt: Path, files: list[str]) -> tuple[bool, str]:
    """Run `cdk synth` for the gamma stack in the merge worktree's infra/ when `files` (infra changes) is
    non-empty; see cycle_verdict. RELEASE_SKIP_SYNTH=1 skips it. The infra venv, the borrowed
    (gitignored, never printed) cdk.context.json and the pick-layer cache come from the main checkout."""
    if not files or os.environ.get("RELEASE_SKIP_SYNTH") == "1":
        return True, ""
    main = common_dir(wt).parent
    ctx_src, ctx = main / "infra" / "cdk.context.json", Path(wt) / "infra" / "cdk.context.json"
    if not ctx.exists() and ctx_src.is_file():
        shutil.copyfile(ctx_src, ctx)
    venv_bin = main / "infra" / ".venv" / ("Scripts" if os.name == "nt" else "bin")
    env = {**os.environ, "PATH": f"{venv_bin}{os.pathsep}{os.environ.get('PATH', '')}",
           "SMS_PICK_LAYER_CACHE": str(main / "local_data" / "layer-cache")}
    env.setdefault("AWS_PROFILE", "sms-claude")
    try:
        p = subprocess.run(["cdk", "synth", SYNTH_STACK, "--quiet"], cwd=Path(wt) / "infra", env=env,
                           stdin=subprocess.DEVNULL, capture_output=True, text=True, encoding="utf-8",
                           errors="replace", timeout=SYNTH_TIMEOUT_S, shell=(os.name == "nt"))
    except (OSError, subprocess.TimeoutExpired) as e:
        return False, f"the cdk synth cycle check did not run (RELEASE_SKIP_SYNTH=1 skips it): {e}"
    return cycle_verdict(p.returncode, (p.stdout or "") + (p.stderr or ""))


def entry_check(cfg, wt: Path, prev_tip: str) -> tuple[bool, str]:
    """Run ENTRY_CHECK on the tentative merge at HEAD (changes since `prev_tip`). Returns (ok, output tail).
    The default check also runs the cdk synth cycle check when infra/ python or json changed."""
    chk = cfg["ENTRY_CHECK"]
    infra = []
    if chk == "compile-changed-py":
        files = py_files_changed(wt, prev_tip, "HEAD")
        infra = infra_files_changed(wt, prev_tip, "HEAD")
        if not files:
            return cycle_check(wt, infra)
        cmd = [sys.executable, "-c", COMPILE, *files]
    else:
        cmd = list(chk)
    try:
        p = subprocess.run(cmd, cwd=wt, stdin=subprocess.DEVNULL, capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=600)
    except (OSError, subprocess.TimeoutExpired) as e:
        return False, f"the check did not run: {e}"
    tail = "\n".join(((p.stdout or "") + (p.stderr or "")).strip().splitlines()[-6:])
    if p.returncode != 0:
        return False, tail
    return cycle_check(wt, infra)


def next_release_id(data: dict) -> str:
    day = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%d")
    used = [c["id"] for c in data["history"] + ([data["release"]] if data.get("release") else [])]
    return f"{day}-{sum(1 for i in used if i.startswith(day + '-')) + 1}"


def prepare_worktree(repo: Path, wt: Path, base: str) -> None:
    """A worktree on a detached HEAD at `base`: no branch is created, so nothing can be pushed by accident."""
    if wt.exists():
        if git(wt, "rev-parse", "--git-common-dir", check=False).returncode != 0 \
                or common_dir(wt).resolve() != common_dir(repo).resolve():
            raise Refused(f"{wt} exists and is not a worktree of this repo; pass --worktree <new path>.")
        if gout(wt, "status", "--porcelain"):
            raise Refused(f"{wt} has uncommitted changes; clean it or pass --worktree <other path>.")
        git(wt, "checkout", "-q", "--detach", base)
    else:
        git(repo, "worktree", "add", "-q", "--detach", str(wt), base)


POLL_SECONDS = 15
SAY_EVERY_SECONDS = 60


def _epoch(stamp: str) -> float:
    return datetime.datetime.strptime(stamp, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=datetime.timezone.utc).timestamp()


def wait_quiet(repo, quiet: float, cap: float, say=print, sleep=time.sleep, clock=time.time, names=None) -> str:
    """Block until the newest `ready_at` among `names` (None: every entry) is `quiet` minutes old, or `cap` minutes have passed (then go on
    anyway and say so). Polls the queue by a plain read (no lock held between polls); one line per state change,
    at most one a minute. Returns "quiet", "cap" or "empty"."""
    start = clock()
    last_said, said_for = None, None
    while True:
        stamps = [(e["ready_at"], b) for b, e in read_state(repo)["entries"].items()
                  if e.get("ready_at") and (names is None or b in names)]
        if not stamps:
            return "empty"
        newest, branch = max(stamps)
        t = clock()
        age = t - _epoch(newest)
        if age >= quiet * 60:
            return "quiet"
        if t - start >= cap * 60:
            say(f"waiting: cap of {cap:g}m reached (last ready {age / 60:.0f}m ago, branch {branch}); merging anyway")
            return "cap"
        if newest != said_for and (last_said is None or t - last_said >= SAY_EVERY_SECONDS):
            say(f"waiting: last ready {age / 60:.0f}m ago (branch {branch}), merging at quiet {quiet:g}m")
            last_said, said_for = t, newest
        sleep(POLL_SECONDS)


def unnamed_refusal(data: dict) -> Refused:
    ready = sorted((b for b, e in data["entries"].items() if e["state"] == "ready"),
                   key=lambda b: data["entries"][b]["ready_at"])
    if not ready:
        return Refused("no ready entries: nothing to build. (see: release.py status)")
    lines = "".join(f"  {b} {data['entries'][b]['sha'][:7]}  {data['entries'][b]['summary']}\n" for b in ready)
    return Refused("merge ships only the branches you name. Ready:\n" + lines
                   + f"To ship all of them: python tools/release.py merge {' '.join(ready)}")


def check_named(repo, cfg, data: dict, names: list) -> None:
    """Refuse, before anything is built, a named branch that could not go in as named."""
    if not names:
        raise unnamed_refusal(data)
    entries = data["entries"]
    main = rev(repo, f"origin/{cfg['BASE']}")
    for b in names:
        e = entries.get(b)
        if not e:
            raise Refused(f"{b} is not queued. (see: release.py status)")
        if e["state"] != "ready":
            raise Refused(f"{b} is {e['state']}, not ready" + (f" ({e['reason']})" if e.get("reason") else "") + ".")
        if contained(repo, e["sha"], main):
            raise Refused(f"{b} is already on origin/{cfg['BASE']}: it would ship nothing. "
                          f"Clear it with `release.py drop {b}`.")
    for unit in groups(entries):
        hit = [b for b in unit if b in names]
        if not hit:
            continue
        others = [f"{b} ({entries[b]['state']})" for b in unit if b not in names]
        others += sorted({f"{w} (not queued)" for b in unit for w in entries[b].get("with", []) if w not in entries})
        if others:
            raise Refused(f"{', '.join(hit)} goes in together with its --with group; not named: {', '.join(others)}. "
                          "Name every member, or run ready again with the right --with set.")


@contextlib.contextmanager
def shipper_lock(repo):
    """One session builds releases at a time."""
    cd = common_dir(repo)
    with contextlib.ExitStack() as stack:
        try:
            stack.enter_context(FileLock(cd / SHIPPER_LOCK, wait=0, what="the release merge"))
        except Refused:
            holder = (cd / SHIPPER_HOLDER).read_text(encoding="utf-8").strip() if (cd / SHIPPER_HOLDER).exists() else "unknown"
            raise Refused(f"another release merge is running (holder: {holder}). Only one session ships; wait for it.")
        (cd / SHIPPER_HOLDER).write_text(f"pid {os.getpid()} since {now()}", encoding="utf-8")
        yield


def supersede(data: dict, cid: str, say=print) -> dict | None:
    """Move the current release to history, ahead of writing release `cid`. Returns it."""
    prev = data.get("release")
    if prev:
        if prev["state"] == "active":
            prev["state"], prev["invalid_reason"] = "invalid", f"superseded by {cid}"
            say(f"release: release {prev['id']} is now invalid (superseded by {cid}).")
        data["history"].append(prev)
    return prev


def infra_note(cfg, wt: Path, base: str, tip: str, say=print) -> None:
    if cfg["INFRA_PATHS"] and any(n.startswith(tuple(cfg["INFRA_PATHS"]))
                                  for n in glines(wt, "diff", "--name-only", f"{base}..{tip}")):
        say("infra changed: show the maintainer every [-] line of the cdk diff before shipping")


def cmd_merge(repo, worktree=None, say=print, quiet=None, wait_max=20.0, sleep=time.sleep, clock=time.time,
              branches=(), also=()) -> int:
    cfg = settings(repo)
    repo = Path(repo)
    names = list(dict.fromkeys(branches))
    if not names:
        raise unnamed_refusal(read_state(repo))
    if quiet:
        wait_quiet(repo, quiet, wait_max, say, sleep, clock, set(names))
    with shipper_lock(repo):
        return _merge(repo, cfg, worktree, say, names, also)


def _merge(repo, cfg, worktree, say, names: list, also=()) -> int:
    """The queue lock is held only to write the release: the build before it (ENTRY_CHECK can take minutes) never
    blocks ready/drop/hold. The shipper lock covers the whole run."""
    fetch_all(repo)
    base = rev(repo, f"origin/{cfg['GAMMA']}")
    wt = Path(worktree) if worktree else repo.parent / f"{repo.name}-release"
    snapshot = read_state(repo)
    check_named(repo, cfg, snapshot, names)
    entries = copy.deepcopy(snapshot["entries"])
    cid = next_release_id(snapshot)
    prepare_worktree(repo, wt, base)
    tip = base
    members: dict[str, str] = {}
    intent_members: dict[str, str] = {}
    bounced: dict[str, str] = {}
    skipped: dict[str, str] = {}
    for unit in groups(entries):
        if not set(unit) & set(names):   # check_named made sure a unit is named whole or not at all
            continue
        stale = []
        for b in unit:
            r = git(repo, "rev-parse", "--verify", f"refs/remotes/origin/{b}^{{commit}}", check=False)
            cur = r.stdout.strip() if r.returncode == 0 else ""
            if not cur:
                stale.append(f"{b}: deleted on origin")
            elif cur != entries[b]["sha"]:
                stale.append(f"{b}: origin/{b} is {cur[:7]}, pinned {entries[b]['sha'][:7]}")
        if stale:
            for b in unit:
                skipped[b] = "stale (" + "; ".join(stale) + ")" + ("; run ready again" if not all("deleted on origin" in x for x in stale) else "; push it again and run ready, or drop it")
            continue
        failure = ""
        for b in unit:
            sha = entries[b]["sha"]
            if is_ancestor(wt, sha, "HEAD"):
                continue
            m = git(wt, "merge", "--no-ff", "--no-edit", "-m", f"Merge {b} ({sha[:7]}) into {cfg['GAMMA']}", sha, check=False)
            if m.returncode != 0:
                failure = f"{b}: merge conflict: " + ", ".join(glines(wt, "diff", "--name-only", "--diff-filter=U")[:6])
                break
        if not failure and cfg.get("INTENT"):
            for b in unit:
                pinned = spec_blob(wt, entries[b]["sha"], b)
                if pinned and spec_blob(wt, "HEAD", b) != pinned:
                    failure = f"{b}: spec changed in merge (intent-checks/{_ic().branch_slug(b)}.json differs from the pinned one)"
                    break
        if not failure:
            ok, tail = entry_check(cfg, wt, tip)
            if not ok:
                failure = "entry check failed: " + tail.replace("\n", " | ")
        if failure:
            git(wt, "merge", "--abort", check=False)
            git(wt, "reset", "-q", "--hard", tip)
            for b in unit:
                bounced[b] = failure
                entries[b]["state"], entries[b]["reason"] = "bounced", failure
            continue
        tip = gout(wt, "rev-parse", "HEAD")
        for b in unit:
            members[b] = entries[b]["sha"]
            if cfg.get("INTENT") and spec_blob(wt, entries[b]["sha"], b):
                intent_members[b] = spec_blob(wt, entries[b]["sha"], b)
    absent = [b for b in names if b not in members]
    named_also: dict[str, str] = {}
    left: list = []
    if cfg.get("LEFTOVERS"):
        record = {"members": members}
        left = release_leftovers(repo, snapshot, record, tip, rev(repo, f"origin/{cfg['BASE']}"))
        named_also, left = take_also(repo, also, left)
    elif also:
        raise Refused("--also: this repo has no leftover check.")
    # Short write section: apply the outcome to the queue as it is NOW, not as it was at the snapshot.
    changed: dict[str, str] = {}
    with queue(repo) as data:
        live = data["entries"]
        for b, sha in members.items():
            e = live.get(b)
            if not e or e["state"] == "dropped":
                changed[b] = f"{b} was dropped while the merge ran"
            elif e["state"] != "ready":
                changed[b] = f"{b} was {e['state']} while the merge ran"
            elif e["sha"] != sha:
                changed[b] = f"{b} moved to {e['sha'][:7]} while the merge ran"
            elif sorted(e.get("with", [])) != sorted(entries[b].get("with", [])):
                changed[b] = f"{b}'s --with set changed while the merge ran"
        for b, why in bounced.items():
            e = live.get(b)
            if e and e["state"] == "ready" and e["sha"] == entries[b]["sha"]:
                e["state"], e["reason"] = "bounced", why
        supersede(data, cid, say)
        problems = list(changed.values()) if members else ["no entry could be merged"]
        if absent and members:
            problems.append(f"named but did not get in: {', '.join(absent)}")
        if left:
            problems.append(leftover_text(cfg, left))
        reason = "; ".join(problems)
        data["release"] = {"id": cid, "base": base, "tip": tip, "members": members, "bounced": bounced,
                             "state": "invalid" if reason else "active",
                             "invalid_reason": reason, "approved": None, "built_at": now(), "also": named_also}
        if cfg.get("INTENT"):
            data["release"]["intent"] = {"members": intent_members, "results": {}}
    say(f"Release {cid}: tip {tip[:7]} on origin/{cfg['GAMMA']} {base[:7]}, worktree {wt}")
    say("Members:" + ("" if members else " none"))
    for b in members:
        say(f"  {b} {members[b][:7]}  {entries[b]['summary']}")
    say("Bounced:" + ("" if bounced else " none"))
    for b, why in bounced.items():
        say(f"  {b}: {why}")
    say("Skipped:" + ("" if skipped else " none"))
    for b, why in skipped.items():
        say(f"  {b}: {why}")
    left_out = {b: e for b, e in entries.items() if e["state"] == "ready" and b not in names}
    say("Left out:" + ("" if left_out else " none"))
    for b, e in left_out.items():
        say(f"  {b} {e['sha'][:7]}  {e['summary']}")
    for full, subject in named_also.items():
        say(f"Also shipping (named with --also): {full[:7]} {subject}")
    say(gout(wt, "diff", "--stat", f"{base}..{tip}") or "(no changes)")
    infra_note(cfg, wt, base, tip, say)
    if not members:
        say("release: nothing to ship (no member merged).")
        return 1
    if reason:
        say(f"release: release {cid} is INVALID: {reason}\nFix that and run release.py merge <branch>... again.")
        return 1
    say("Next: " + cfg["NEXT"].format(worktree=wt))
    return 0


def take_also(repo, also, left: list) -> tuple[dict, list]:
    """Split the --also commits out of the leftovers; each must be one of them."""
    named: dict[str, str] = {}
    found = dict(left)
    for a in also:
        full = rev(repo, a)
        if full not in found:
            raise Refused(f"--also {a}: not a leftover of this release, so there is nothing to accept.")
        named[full] = found[full]
    return named, [(s, t) for s, t in left if s not in named]


# ---- check-ship / mark-shipped ----

def check_ship(repo, stage: str, sha: str, confirm: str | None = None, fetch: bool = True,
              record: bool = True) -> tuple[bool, str]:
    """(ok, one line). On a prod pass, records the approved sha, unless record=False (dry runs only look)."""
    cfg = settings(repo)
    try:
        if fetch:
            fetch_all(repo)
        checked = None   # (release id, leftovers): git work done outside the queue lock
        if cfg.get("LEFTOVERS"):
            pre = read_state(repo)
            c = pre.get("release")
            if c and c["state"] == "active" and c["tip"] == sha:
                checked = c["id"], release_leftovers(repo, pre, c, sha, rev(repo, f"origin/{cfg['BASE']}"))
        with (queue(repo) if record else contextlib.nullcontext(read_state(repo))) as data:
            c = data.get("release")
            if not c:
                return False, "no release exists. Build one: release.py ready <branch>, then release.py merge <branch>..."
            if c["state"] != "active":
                return False, (f"release {c['id']} is {c['state']}"
                               + (f" ({c['invalid_reason']})" if c.get("invalid_reason") else "")
                               + ". Build a new one: release.py merge <branch>...")
            if c["tip"] != sha:
                return False, (f"{sha[:7]} is not the active release's tip ({c['id']} is at {c['tip'][:7]}). "
                               "Feature work goes through release.py ready; the shipper runs release.py merge <branch>...")
            gamma_now = rev(repo, f"origin/{cfg['GAMMA']}")
            unnamed = ""
            if cfg.get("LEFTOVERS"):
                if not checked or checked[0] != c["id"]:
                    return False, "the release changed while it was checked; run it again."
                unnamed = leftover_text(cfg, checked[1]) if checked[1] else ""
            if stage == "gamma":
                if gamma_now != c["base"]:
                    return False, (f"{cfg['GAMMA']} moved since the release was merged ({c['base'][:7]} -> {gamma_now[:7]}): "
                                   "run release.py merge <branch>... again.")
                if unnamed:
                    return False, unnamed
                why = intent_refusal(c, "gamma") if cfg.get("INTENT") else ""
                if why:
                    return False, why
                return True, f"release {c['id']} tip {sha[:7]}"
            if gamma_now != sha:
                return False, (f"origin/{cfg['GAMMA']} is {gamma_now[:7]}, not the release tip {sha[:7]}: gamma moved "
                               "since the release was verified there. Run release.py merge <branch>..., then ship it to gamma again.")
            if unnamed:
                return False, unnamed
            why = intent_refusal(c, "prod") if cfg.get("INTENT") else ""
            if why:
                return False, why
            if not confirm:
                return False, f"prod needs the maintainer's approval: --confirm {sha[:7]}."
            if confirm != sha[:7]:
                return False, f"--confirm {confirm} is not the release tip {sha[:7]}."
            if record:
                c["approved"] = sha
            return True, f"release {c['id']} tip {sha[:7]} approved"
    except Refused as e:
        return False, str(e)


def mark_shipped(repo, stage: str, sha: str, say=print) -> int:
    """Record a deploy that ship.py saw succeed (exit 0 and a `Deployed <sha7>.` line). Prod records "deployed",
    which is not proof the site is live (tools/whats_at.py is). If the release was invalidated or replaced
    while the ship ran, nothing is recorded and the line says so."""
    with queue(repo) as data:
        c = data.get("release")
        if not c or c["tip"] != sha or c["state"] != "active":
            if not c:
                why = "no release exists"
            elif c["tip"] != sha:
                why = f"the release is now {c['id']} at {c['tip'][:7]}"
            else:
                why = f"{c['state']}: {c.get('invalid_reason') or 'no reason recorded'}"
            say(f"release: {sha[:7]} was deployed to {stage} but the release was invalidated ({why}) "
                "-- tell the maintainer. Nothing was recorded.")
            return 1
        if settings(repo).get("INTENT"):   # deployed is not verified: only a passing `intent run <stage>` clears this
            c.setdefault("intent", {"members": {}, "results": {}})["pending"] = stage
            (c["intent"].get("results") or {}).pop(stage, None)
        if stage == "gamma":
            c["gamma_deployed_at"] = now()
            say(f"release: release {c['id']} deployed to gamma.")
            return 0
        c["state"] = "deployed"
        c["deployed_at"] = now()
        c["entries"] = {b: data["entries"].pop(b) for b in list(c["members"]) if b in data["entries"]}
        say(f"release: release {c['id']} deployed to prod (ship succeeded; confirm live with tools/whats_at.py); "
            f"{len(c['entries'])} entr(ies) cleared from the queue.")
    return 0


# ---- CLI ----

def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Releases: ready queue, one shipper merges onto gamma, gated ship.",
                                 formatter_class=argparse.RawDescriptionHelpFormatter, epilog=__doc__)
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("ready")
    p.add_argument("branch")
    p.add_argument("--summary", required=True)
    p.add_argument("--with", dest="with_", action="append", default=[], metavar="BRANCH")
    p.add_argument("--session", default="")
    sub.add_parser("status")
    for n in ("drop", "hold", "requeue"):
        sub.add_parser(n).add_argument("branch")
    p = sub.add_parser("merge")
    p.add_argument("branches", nargs="*")
    p.add_argument("--also", action="append", default=[], metavar="SHA")
    p.add_argument("--worktree")
    p.add_argument("--wait-quiet", type=float, metavar="MINUTES")
    p.add_argument("--wait-max", type=float, default=20.0, metavar="MINUTES")
    p = sub.add_parser("check-ship")
    p.add_argument("stage", choices=["gamma", "prod"])
    p.add_argument("sha")
    p.add_argument("--confirm")
    p = sub.add_parser("mark-shipped")
    p.add_argument("stage", choices=["gamma", "prod"])
    p.add_argument("sha")
    p = sub.add_parser("intent")
    p.add_argument("action", choices=["run"])
    p.add_argument("stage", choices=list(INTENT_STAGES))
    p.add_argument("--wait", type=float, default=10.0, metavar="MINUTES")
    p.add_argument("--shots", action="store_true")
    p.add_argument("--worktree")
    p = sub.add_parser("export-check")
    p.add_argument("ref", nargs="?", default="HEAD")
    p.add_argument("--base")
    a = ap.parse_args(argv)
    try:
        repo = toplevel()
        if a.cmd == "ready":
            return cmd_ready(repo, a.branch, a.summary, a.with_, a.session)
        if a.cmd == "requeue":
            return cmd_ready(repo, a.branch, "", [], requeue=True)
        if a.cmd == "drop":
            return cmd_set_state(repo, a.branch, "dropped", "dropped")
        if a.cmd == "hold":
            return cmd_set_state(repo, a.branch, "held", "held by the maintainer")
        if a.cmd == "status":
            return cmd_status(repo)
        if a.cmd == "merge":
            return cmd_merge(repo, a.worktree, quiet=a.wait_quiet, wait_max=a.wait_max, branches=a.branches, also=a.also)
        if a.cmd == "check-ship":
            ok, msg = check_ship(repo, a.stage, a.sha, a.confirm)
            print(("release: ok, " if ok else "release: refused, ") + msg)
            return 0 if ok else 1
        if a.cmd == "mark-shipped":
            return mark_shipped(repo, a.stage, a.sha)
        if a.cmd == "export-check":
            cfg = settings(repo)
            if not cfg.get("INTENT"):
                raise Refused("export-check is for the site repo.")
            fetched = git(repo, "fetch", "--no-tags", "origin", check=False)
            if fetched.returncode:   # a stale base would choose the wrong checks
                print(f"release: export-check COULD NOT RUN: git fetch failed: {fetched.stderr.strip()[:300]}")
                return 2
            code, why = _export_check().run(repo, a.ref, a.base or f"origin/{cfg['GAMMA']}")
            print(f"release: export-check " + {0: "passed", 1: "FAILED", 2: "COULD NOT RUN"}[code] + (f": {why}" if why else ""))
            return code
        if a.cmd == "intent":
            return cmd_intent_run(repo, a.stage, a.wait, a.shots, a.worktree)
    except Refused as e:
        print(f"release: refused. {e}")
        return 1
    return 2


if __name__ == "__main__":
    sys.exit(main())
