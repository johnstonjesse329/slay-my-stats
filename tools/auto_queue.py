"""
tools/auto_queue.py -- prepare and queue the release branch for a snapshot the build watch has taken.

Called by tools/build_watch.py every run for the installed build once its game-data snapshot exists
(game_builds/<v>.json, ignored, so on its own it is in no branch). The tracked outputs that change with a
new snapshot are card_versions.json and card_versions_changes.json (tools/build_card_versions.py). This:

  1. fetches origin and opens a temporary worktree ../smst-wt-data-<v> (never the repo folder) on the
     deterministic branch data-<v> (reused by a retry; else off origin/gamma),
  2. copies the repo folder's game_builds/*.json into it (read only there) and regenerates the two files,
  3. changed -> stages ONLY those two files (explicit allowlist), commits, pushes (never forced) and runs
     `tools/release.py ready data-<v> --summary ...`; unchanged -> no branch, one alert line,
  4. removes the worktree again (junctions unlinked first), also on failure.

Idempotent and reconciled on every run, independent of the snapshot step: nothing happens when the branch is
already on origin (and, if this tool pushed it, in the queue) or the state file records a result. Only builds auto_snapshot recorded as taken are queued (a build
already covered at install is not). A failed git step is retried by the next run (the snapshot is not redone);
one alert after 3 failures, then the record is marked given up until --retry-snapshot. It never merges,
ships or touches gamma/main.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

TRACKED = ("card_versions.json", "card_versions_changes.json")      # the allowlist: nothing else is staged
FAILS_BEFORE_ALERT = 3
GIT_TIMEOUT = 300
GEN_TIMEOUT = 10 * 60
READY_TIMEOUT = 60 * 60
CO_AUTHOR = "Co-Authored-By: Claude Sonnet 5.5 <noreply@anthropic.com>"  # secrets-ok
REPARSE_POINT = 0x400


class QueueError(Exception):
    pass


def kill_tree(proc) -> None:
    """Kill `proc` and everything it started (a timed-out refresh leaves GDRE/dotnet children behind)."""
    try:
        if sys.platform == "win32":
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)], capture_output=True, timeout=60)
        else:
            import signal
            os.killpg(proc.pid, signal.SIGKILL)
    except (OSError, subprocess.SubprocessError):
        pass
    try:
        proc.kill()
    except OSError:
        pass


def _run(cmd, cwd, timeout):
    """subprocess.run, but the child gets its own process group and a timeout (or Ctrl-C) kills the whole tree
    and waits for it, so nothing keeps running or holds the worktree after the limit."""
    kw = ({"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP} if sys.platform == "win32"
          else {"start_new_session": True})
    proc = subprocess.Popen(cmd, cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                            encoding="utf-8", errors="replace", **kw)
    try:
        out, err = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        kill_tree(proc)
        proc.communicate()
        raise subprocess.TimeoutExpired(cmd, timeout)
    except BaseException:
        kill_tree(proc)
        proc.wait()
        raise
    return subprocess.CompletedProcess(cmd, proc.returncode, out, err)


def _python() -> str:
    exe = Path(sys.executable)
    py = exe.with_name("python.exe")
    return str(py) if exe.name.lower() == "pythonw.exe" and py.exists() else str(exe)


def branch_name(version: str) -> str:
    return f"data-{version}"


def worktree_path(repo: Path, version: str) -> Path:
    return Path(repo).parent / f"smst-wt-data-{version}"


def _git(repo, *args, runner=_run, check=True, timeout=GIT_TIMEOUT):
    r = runner(["git", *args], repo, timeout)
    if check and r.returncode != 0:
        raise QueueError(f"git {args[0]} failed: {((r.stderr or '') + (r.stdout or '')).strip()[:200]}")
    return r


def _is_link(path: str) -> bool:
    try:
        st = os.lstat(path)
    except OSError:
        return False
    return os.path.islink(path) or bool(getattr(st, "st_file_attributes", 0) & REPARSE_POINT)


def unlink_junctions(wt: Path) -> int:
    """Remove every junction/symlink under `wt` WITHOUT touching what it points at; returns how many."""
    n = 0
    for dirpath, dirnames, _files in os.walk(wt):
        if ".git" in dirnames:
            dirnames.remove(".git")
        for d in list(dirnames):
            path = os.path.join(dirpath, d)
            if _is_link(path):
                dirnames.remove(d)                      # never walk into the target
                try:
                    os.rmdir(path) if not os.path.islink(path) else os.unlink(path)
                    n += 1
                except OSError:
                    pass
    return n


def remove_worktree(repo: Path, wt: Path, branch: str | None = None, *, runner=_run) -> bool:
    """Remove worktree `wt` (junctions unlinked first, per AGENTS.md), prune, and delete local `branch` when given.
    True when the worktree is gone (and the branch deleted when asked); never raises."""
    try:
        if Path(wt).exists():
            unlink_junctions(Path(wt))
            runner(["git", "worktree", "remove", "--force", str(wt)], repo, GIT_TIMEOUT)
        runner(["git", "worktree", "prune"], repo, GIT_TIMEOUT)
        if Path(wt).exists():
            return False
        if branch:
            have = runner(["git", "rev-parse", "--verify", "--quiet", f"refs/heads/{branch}"], repo, GIT_TIMEOUT)
            if have.returncode == 0:
                return runner(["git", "branch", "-D", branch], repo, GIT_TIMEOUT).returncode == 0
        return True
    except (OSError, subprocess.SubprocessError):
        return False


# ---------------------------------------------------------------------------
# What changed
# ---------------------------------------------------------------------------
def _read(path: Path) -> dict:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def card_report(snap_root: Path, wt: Path, version: str) -> dict:
    """{"changed": [names], "new": [names]} for `version`: the new cards come from diff_game_data.diff of the
    previous snapshot's card data against this one's; the changed ones are the IDs the regenerated
    card_versions_changes.json dates at this build. Names are the game's own."""
    import game_builds as gb
    import diff_game_data
    snaps = gb.snapshots(snap_root)
    key = lambda b: gb.build_key(b) or 0     # noqa: E731
    older = [b for b in snaps if key(b) < key(version)]
    new_cards = _read(snaps[version]).get("catalog", {}).get("cardData", {})
    old_cards = _read(snaps[older[-1]]).get("catalog", {}).get("cardData", {}) if older else {}
    names = {i: (c.get("name") or c.get("title") or i) for i, c in new_cards.items()}
    added = diff_game_data.diff(old_cards, new_cards)["added"] if older else []
    changes = _read(wt / "card_versions_changes.json").get("changes", {}) if (wt / "card_versions_changes.json").is_file() else {}
    changed = sorted(i for i, rows in changes.items()
                     if i.startswith("CARD.") and i not in added and any(r["build"] == version for r in rows))
    return {"changed": [names.get(i, i) for i in changed], "new": [names.get(i, i) for i in sorted(added)]}


def commit_args(version: str, rep: dict) -> list[str]:
    paras = [f"Game data snapshot {version}: card_versions refreshed"]
    if rep["changed"]:
        paras.append("Changed: " + ", ".join(rep["changed"]))
    if rep["new"]:
        paras.append("New: " + ", ".join(rep["new"]))
    paras.append(CO_AUTHOR)
    out = []
    for para in paras:
        out += ["-m", para]
    return out


def summary_line(version: str, rep: dict) -> str:
    return (f"Game data snapshot {version} ({len(rep['changed'])} cards changed, {len(rep['new'])} new): "
            "card_versions refreshed")


# ---------------------------------------------------------------------------
# The queue
# ---------------------------------------------------------------------------
def in_release_queue(repo: Path, branch: str) -> bool:
    """True when release.py's queue holds `branch` (not dropped). Unreadable queue = not queued."""
    try:
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        import release
        e = release.read_state(repo)["entries"].get(branch)
        return bool(e and e.get("state") != "dropped")
    except Exception:  # noqa: BLE001
        return False


def _generate(wt: Path, snap_root: Path, runner) -> None:
    src = Path(snap_root) / "game_builds"
    dst = wt / "game_builds"
    dst.mkdir(exist_ok=True)
    for f in src.glob("v*.json"):               # read-only use of the repo folder's ignored snapshots
        shutil.copy2(f, dst / f.name)
    r = runner([_python(), str(wt / "tools" / "build_card_versions.py")], wt, GEN_TIMEOUT)
    if r.returncode != 0:
        raise QueueError(f"build_card_versions exited {r.returncode}: {((r.stderr or '') + (r.stdout or '')).strip()[-200:]}")


def taken_by_watch(bw, state: dict, info: dict) -> bool:
    """True when auto_snapshot recorded that IT took this build's snapshot (a build that was already covered
    when the task was installed has no such record and is never queued here)."""
    rec = (state.get("auto_snapshot") or {}).get(bw.identity(info)) or {}
    return bool(rec.get("taken"))


def _work(p, state, version, rec, *, runner, queued, generate) -> tuple[str, dict | None]:
    repo = Path(p.snap_root)
    branch, wt = branch_name(version), worktree_path(repo, version)
    if not (repo / "game_builds" / f"{version}.json").is_file():      # before any git call
        raise QueueError(f"no snapshot game_builds/{version}.json")
    _git(repo, "fetch", "origin", runner=runner)
    on_origin = _git(repo, "rev-parse", "--verify", "--quiet", f"refs/remotes/origin/{branch}",
                     runner=runner, check=False).returncode == 0
    if queued(repo, branch) or (on_origin and not rec.get("pushed")):
        return "exists", None
    if wt.exists() and not remove_worktree(repo, wt, runner=runner):
        raise QueueError(f"{wt} is left over and could not be removed")
    local = _git(repo, "rev-parse", "--verify", "--quiet", f"refs/heads/{branch}", runner=runner,
                 check=False).returncode == 0
    if local:
        _git(repo, "worktree", "add", str(wt), branch, runner=runner)
    elif on_origin:
        _git(repo, "worktree", "add", "-b", branch, str(wt), f"origin/{branch}", runner=runner)
    else:
        _git(repo, "worktree", "add", "-b", branch, str(wt), "origin/gamma", runner=runner)
    pushed_any = False
    try:
        (generate or _generate)(wt, repo, runner)
        st = _git(wt, "status", "--porcelain", "--", *TRACKED, runner=runner).stdout
        dirty = [ln[3:].strip() for ln in st.splitlines() if ln.strip()]
        rep = card_report(repo, wt, version)
        if dirty:
            files = [f for f in dirty if f in TRACKED]
            _git(wt, "add", "--", *files, runner=runner)
            _git(wt, "commit", *commit_args(version, rep), "--", *files, runner=runner)
        ahead = _git(wt, "diff", "--name-only", "origin/gamma...HEAD", runner=runner).stdout.split()
        if not ahead:
            return "no-change", rep
        _git(wt, "push", "origin", f"refs/heads/{branch}:refs/heads/{branch}", runner=runner, timeout=900)
        rec["pushed"], pushed_any = True, True
        r = runner([_python(), "tools/release.py", "ready", branch, "--summary", summary_line(version, rep)],
                   wt, READY_TIMEOUT)
        if r.returncode != 0:
            raise QueueError(f"release.py ready exited {r.returncode}: "
                             f"{((r.stderr or '') + (r.stdout or '')).strip()[-200:]}")
        return "queued", rep
    finally:
        # a retry reuses a branch that holds work; an empty one (nothing to ship) is deleted
        keep = pushed_any or rec.get("pushed") or bool(
            _git(wt, "diff", "--name-only", "origin/gamma...HEAD", runner=runner, check=False).stdout.split()
            if wt.exists() else False)
        if not remove_worktree(repo, wt, None if keep else branch, runner=runner):
            rec["cleanup_failed"] = str(wt)


def reconcile(bw, p, state: dict, info: dict, alerts: list[str], *, runner=_run, queued=in_release_queue,
              generate=None, now=time.time, retry=False) -> str:
    """Make sure the release branch for the snapshot the watch took is queued. Returns
    not-taken | queued | no-change | exists | done:<what> | failed | given-up.
    A build whose snapshot the watch did not take (already covered at install) is never touched. After 3
    failures and the one alert the record is marked given up and nothing runs until `retry` (--retry-snapshot)."""
    version = info["version"]
    if not taken_by_watch(bw, state, info):
        return "not-taken"
    recs = state.setdefault("auto_queue", {})
    rec = recs.setdefault(version, {"fails": 0})
    if retry:
        rec.pop("given_up", None)
        rec["fails"] = 0
        bw.clear_alert(state, f"autoqueue:{version}")
    if rec.get("done"):
        return "done:" + rec["done"]
    if rec.get("given_up"):
        return "given-up"
    try:
        what, rep = _work(p, state, version, rec, runner=runner, queued=queued, generate=generate)
    except (QueueError, OSError, subprocess.SubprocessError, ValueError, KeyError) as e:
        rec["fails"] = rec.get("fails", 0) + 1
        rec["reason"], rec["last_fail"] = str(e)[:300], now()
        if rec["fails"] >= FAILS_BEFORE_ALERT:
            bw.raise_alert(p, state, f"autoqueue:{version}", "failed",
                           f"DATA BRANCH data-{version} NOT QUEUED after {rec['fails']} tries (last: {rec['reason']}); "
                           "stopped until build_watch.py --retry-snapshot", alerts)
            rec["given_up"] = True
            return "given-up"
        return "failed"
    rec.update(done=what, fails=0, finished=bw.now_iso())
    rec.pop("reason", None)
    bw.clear_alert(state, f"autoqueue:{version}")
    if what == "no-change":
        bw.raise_alert(p, state, f"autoqueue-done:{version}", what,
                       f"snapshot {version} taken; card_versions unchanged, so no data branch was needed",
                       alerts)
    elif what == "queued":
        bw.raise_alert(p, state, f"autoqueue-done:{version}", what,
                       f"DATA BRANCH data-{version} queued for release ({summary_line(version, rep)})", alerts)
    return what


def plan(bw, p, state: dict, info: dict, *, runner=_run, queued=in_release_queue) -> list[str]:
    """What reconcile would do, from local reads only (no fetch, no write, no state change)."""
    version, repo = info["version"], Path(p.snap_root)
    branch = branch_name(version)
    rec = (state.get("auto_queue") or {}).get(version) or {}
    if not taken_by_watch(bw, state, info):
        return [f"release prep: the watch did not take the snapshot of {version} (already covered); nothing to queue"]
    if rec.get("given_up"):
        return [f"release prep: gave up after {FAILS_BEFORE_ALERT} failures; nothing to do until --retry-snapshot"]
    if rec.get("done"):
        return [f"release prep: already recorded as '{rec['done']}'; nothing to do"]
    if not (repo / "game_builds" / f"{version}.json").is_file():
        return [f"release prep: no snapshot game_builds/{version}.json yet; nothing to prepare"]
    on_origin = _git(repo, "rev-parse", "--verify", "--quiet", f"refs/remotes/origin/{branch}",
                     runner=runner, check=False).returncode == 0
    if queued(repo, branch):
        return [f"release prep: {branch} is already in the release queue; nothing to do"]
    if on_origin and not rec.get("pushed"):
        return [f"release prep: {branch} is already on origin (as of the last fetch); nothing to do"]
    return [f"release prep: would fetch origin, open {worktree_path(repo, version)} on {branch}, regenerate "
            f"{' and '.join(TRACKED)}, then commit those files only, push {branch} and run release.py ready "
            "(or, with no tracked change, only alert); then remove the worktree"]
