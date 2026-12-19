"""
tools/auto_snapshot.py -- take the data-only game-data snapshot of the installed build by itself.

Called by tools/build_watch.py (hourly, local only, no AWS) for an installed build that has no
snapshot. The check stays cheap; this heavy work only starts for a new, unsnapshotted build and only when
every precondition holds, otherwise it skips quietly (the reason goes in the state file) and the next
run tries again:

  * the game is not running (SlayTheSpire2 process),
  * Steam is not mid-update (appmanifest StateFlags exactly 4 and TargetBuildID 0 or equal to buildid),
  * no other auto-snapshot is running (lock file with a pid, stale-lock aware),
  * backoff: after a failed attempt wait at least 6 hours; after 3 failures raise ONE alert and stop until
    the build changes or build_watch.py --retry-snapshot is passed,
  * the build identity (version, commit, sha256 of the .pck and sts2.dll) is the same before and after.

The action is the two commands the build watch used to print:
  tools/refresh_game_data.py --worktree refresh-<v>      (own worktree, 40 min limit)
  tools/game_builds.py --data-only <v> --from-data <worktree>/local_data/game_data/<v>   (5 min limit)
The snapshot is written only to the repo folder's game_builds/<v>.json, and only when that file does not
exist (additive: nothing existing is replaced, the top-level game data is never written). Afterwards the
snapshot is checked (game_builds.data_only_problems empty and the build classifies as covered) and one
alert line says SNAPSHOT TAKEN. It never ships, deploys or calls AWS; stable/top-level promotion stays manual.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import auto_queue  # noqa: E402
from auto_queue import _python, _run, remove_worktree  # noqa: E402,F401

# The scripts run are this module's own (a worktree may be newer than the data root); only data, the ignored
# inputs and game_builds/ come from the data root (p.snap_root).
TOOLS = Path(__file__).resolve().parent
GAME_PROCESS = "SlayTheSpire2.exe"
REFRESH_TIMEOUT = 40 * 60
SNAPSHOT_TIMEOUT = 5 * 60
BACKOFF = 6 * 3600
FAILS_BEFORE_ALERT = 3


# ---------------------------------------------------------------------------
# What the machine looks like
# ---------------------------------------------------------------------------
def game_running(name: str = GAME_PROCESS) -> bool:
    """True when a process called SlayTheSpire2 is running (tasklist; no packages)."""
    try:
        r = subprocess.run(["tasklist", "/FI", f"IMAGENAME eq {name}", "/FO", "CSV", "/NH"],
                           capture_output=True, text=True, timeout=60, encoding="utf-8", errors="replace")
    except (OSError, subprocess.TimeoutExpired):
        return True                      # cannot tell: do not touch the install
    return name.lower() in (r.stdout or "").lower()


def steam_update_state(game: Path, app_id: str) -> dict:
    """{"StateFlags", "TargetBuildID", "buildid"} (ints or None) from Steam's appmanifest (empty = unreadable)."""
    f = game.parent.parent / f"appmanifest_{app_id}.acf"
    try:
        text = f.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return {}
    out = {}
    for key in ("StateFlags", "TargetBuildID", "buildid"):
        m = re.search(r'"%s"\s+"(\d+)"' % key, text, re.I)
        out[key] = int(m.group(1)) if m else None
    return out


def steam_settled(state: dict) -> bool:
    """Fully installed (StateFlags exactly 4: no update, validate or other bit) and no other build targeted
    (TargetBuildID 0 or the installed buildid). BytesToDownload is not used: Steam leaves stale values in it."""
    target = state.get("TargetBuildID")
    return (state.get("StateFlags") == 4 and target is not None
            and (target == 0 or target == state.get("buildid")))


def _sha(path: Path, chunk: int = 8 << 20) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while True:
            buf = f.read(chunk)
            if not buf:
                return h.hexdigest()
            h.update(buf)


def fingerprint(bw, game: Path, info: dict) -> dict:
    """Build identity: version, commit and the sha256 of the .pck(s) and sts2.dll."""
    files = sorted(game.glob("*.pck")) + [game / bw.DATA_DIR / "sts2.dll"]
    return {"version": info.get("version"), "commit": info.get("commit"),
            "sha256": {f.name: _sha(f) for f in files}}


def _branch_exists(root: Path, branch: str) -> bool:
    try:
        return _run(["git", "rev-parse", "--verify", "--quiet", f"refs/heads/{branch}"], root, 60).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def worktree_branch(version: str, root: Path) -> str:
    """refresh-<v>, or refresh-<v>-<n> when an earlier attempt's worktree or branch could not be cleaned up
    (a failed or interrupted attempt removes its own, see _take)."""
    base = f"refresh-{version}"
    n, branch = 1, base
    while (root.parent / f"smst-wt-{branch}").exists() or _branch_exists(root, branch):
        n += 1
        branch = f"{base}-{n}"
    return branch


# ---------------------------------------------------------------------------
# The attempt
# ---------------------------------------------------------------------------
def attempt(bw, p, state: dict, game: Path, info: dict, alerts: list[str], *, retry=False,
            running=game_running, steam=None, runner=_run, now=time.time, alive=None,
            fingerprinter=None, out_root: Path | None = None) -> str:
    """Try to take the snapshot of `info`. Returns taken | failed | given-up | skipped:<reason>.
    Skips are recorded in state["auto_snapshot"][ident]["skipped"] and never alert.
    `out_root` (a scratch folder) writes the snapshot to <out_root>/game_builds/<v>.json instead of the repo
    folder's game_builds/ and skips the covered check; the caller keeps state and alerts out of the real dir."""
    ident, version = bw.identity(info), info["version"]
    rec = state.setdefault("auto_snapshot", {})
    for k in [k for k in rec if k != ident]:       # a new build starts clean
        del rec[k]
    r = rec.setdefault(ident, {"fails": 0})
    if retry:
        r.update(fails=0, last_fail=None)
        bw.clear_alert(state, f"autosnap:{version}")

    def skip(reason: str) -> str:
        r["skipped"], r["skipped_at"] = reason, bw.now_iso()
        return "skipped:" + reason

    if r["fails"] >= FAILS_BEFORE_ALERT:
        return skip("gave up after 3 failures (a new build or --retry-snapshot restarts)")
    if r.get("last_fail") and now() - r["last_fail"] < BACKOFF:
        return skip("waiting 6 hours after a failed attempt")
    if running():
        return skip("game is running")
    st = (steam or (lambda: steam_update_state(game, bw.APP_ID)))()
    if not steam_settled(st):
        return skip(f"Steam is not settled ({st or 'appmanifest unreadable'})")
    target = Path(out_root or p.snap_root) / bw.game_builds.BUILDS_DIR / f"{version}.json"
    if target.exists():
        return skip(f"{target.name} already exists (never overwritten)")
    lock = bw.Lock(p.dir / "auto_snapshot.lock", now=now, **({"alive": alive} if alive else {}))
    if not lock.acquire():
        return skip("another auto-snapshot is running")
    try:
        fp = fingerprinter or (lambda: fingerprint(bw, game, info))
        before = fp()
        r.pop("skipped", None)
        ok, why = _take(bw, p, version, target, runner, out_root)
        if ok:
            after_info = bw.read_release_info(game)
            if after_info is None or bw.identity(after_info) != ident or fp() != before:
                _drop(target)
                ok, why = False, "the build changed while the snapshot was being taken"
        if ok:
            ok, why = _verify(bw, p, state, info, target, scratch=out_root is not None)
            if not ok:
                _drop(target)
        if ok:
            if out_root is not None:
                return "taken-in-scratch"
            rec[ident] = {"fails": 0, "taken": bw.now_iso()}
            bw.clear_alert(state, f"autosnap:{version}")
            bw.raise_alert(p, state, f"autosnap-done:{version}", "taken",
                           f"SNAPSHOT TAKEN {version} (commit {info.get('commit')}): data-only, not shipped; "
                           "next: queue/ship", alerts)
            return "taken"
        r["fails"] += 1
        r["last_fail"], r["reason"] = now(), why
        if r["fails"] >= FAILS_BEFORE_ALERT:
            bw.raise_alert(p, state, f"autosnap:{version}", "failed",
                           f"SNAPSHOT FAILED {version} {r['fails']} times (last: {why}); auto-snapshot stopped; "
                           f"see local_data/build_watch/auto_snapshot_{version}.log; "
                           "build_watch.py --retry-snapshot tries again", alerts)
            return "given-up"
        return "failed"
    finally:
        lock.release()


def _drop(target: Path) -> None:
    """Remove the file this attempt itself just wrote (it did not exist before the attempt)."""
    try:
        target.unlink()
    except OSError:
        pass


def _take(bw, p, version: str, target: Path, runner, out_root: Path | None = None) -> tuple[bool, str]:
    root = p.snap_root
    log = p.dir / f"auto_snapshot_{version}.log"
    p.dir.mkdir(parents=True, exist_ok=True)
    branch = worktree_branch(version, root)
    wt = root.parent / f"smst-wt-{branch}"
    steps = [
        ("refresh", [_python(), str(TOOLS / "refresh_game_data.py"), "--worktree", branch],
         REFRESH_TIMEOUT),
        ("snapshot", [_python(), str(TOOLS / "game_builds.py"), "--data-only", version,
                      "--from-data", str(wt / "local_data" / "game_data" / version),
                      "--out", str(out_root or root)], SNAPSHOT_TIMEOUT),
    ]
    try:
        return _steps(bw, steps, log, target, runner, version, TOOLS.parent)
    finally:       # success, failure, timeout or Ctrl-C: the refresh worktree and branch do not stay behind
        if not remove_worktree(root, wt, branch, runner=_run):
            with open(log, "a", encoding="utf-8") as f:
                f.write(f"could not remove worktree {wt} / branch {branch}; the next attempt uses another name\n")


def _steps(bw, steps, log: Path, target: Path, runner, version: str, root: Path) -> tuple[bool, str]:
    with open(log, "a", encoding="utf-8") as f:
        f.write(f"\n=== {bw.now_iso()} auto-snapshot {version} ===\n")
        for name, cmd, limit in steps:
            f.write(f"--- {name}: {' '.join(cmd)}\n")
            if name == "snapshot" and target.exists():          # additive only, also against a race
                return False, f"{target.name} appeared meanwhile; not overwritten"
            try:
                res = runner(cmd, root, limit)
            except subprocess.TimeoutExpired:
                f.write(f"timed out after {limit}s\n")
                return False, f"{name} timed out after {limit // 60} min"
            except OSError as e:
                f.write(f"{type(e).__name__}: {e}\n")
                return False, f"{name} could not start ({type(e).__name__})"
            f.write((res.stdout or "") + (res.stderr or "") + f"\nexit {res.returncode}\n")
            if res.returncode:
                return False, f"{name} exited {res.returncode}"
    return True, ""


def _verify(bw, p, state: dict, info: dict, target: Path, scratch: bool = False) -> tuple[bool, str]:
    """data_only_problems empty, and the build now classifies as covered (not checked for a scratch snapshot)."""
    try:
        snap = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False, f"{target.name} was not written or is not valid JSON"
    probs = bw.game_builds.data_only_problems(info["version"], snap, p.snap_root)
    if probs:
        return False, "snapshot check: " + "; ".join(probs)[:200]
    if not scratch and bw.classify(info, bw.snapshot_identities(p, state)) != "covered":
        return False, "the build is not covered by the new snapshot"
    return True, ""


# ---------------------------------------------------------------------------
# Dry run and the scratch run
# ---------------------------------------------------------------------------
def plan(bw, p, state: dict, game: Path, info: dict, *, running=game_running, steam=None, now=time.time) -> list[str]:
    """What attempt() would do now, evaluating its preconditions in the same order; reads only."""
    ident, version = bw.identity(info), info["version"]
    r = (state.get("auto_snapshot") or {}).get(ident) or {}
    target = p.snap_root / bw.game_builds.BUILDS_DIR / f"{version}.json"
    if r.get("fails", 0) >= FAILS_BEFORE_ALERT:
        return ["auto-snapshot: would skip, gave up after 3 failures (a new build or --retry-snapshot restarts)"]
    if r.get("last_fail") and now() - r["last_fail"] < BACKOFF:
        return ["auto-snapshot: would skip, waiting 6 hours after a failed attempt"]
    if running():
        return ["auto-snapshot: would skip, the game is running"]
    st = (steam or (lambda: steam_update_state(game, bw.APP_ID)))()
    if not steam_settled(st):
        return [f"auto-snapshot: would skip, Steam is not settled ({st or 'appmanifest unreadable'})"]
    if target.exists():
        return [f"auto-snapshot: would skip, {target.name} already exists (never overwritten)"]
    if (p.dir / "auto_snapshot.lock").exists():
        return ["auto-snapshot: would skip if another auto-snapshot holds the lock (lock file present)"]
    return [f"auto-snapshot: every precondition holds; would run refresh_game_data.py --worktree refresh-{version} "
            f"(40 min limit), then game_builds.py --data-only {version} (5 min limit), check it, and remove the "
            "refresh worktree and branch"]


def main(argv=None) -> int:
    """Run the snapshot path once for real into a scratch folder: nothing in the repo folder's game_builds/,
    the real state dir or alerts log is written, and nothing is queued."""
    ap = argparse.ArgumentParser(description=main.__doc__)
    ap.add_argument("--out-root", required=True, metavar="DIR", help="scratch folder: the snapshot goes to "
                    "DIR/game_builds/<v>.json, state/alerts/lock/log to DIR/state (outside the repo)")
    ap.add_argument("--game", help="the install folder (default: found through Steam)")
    ap.add_argument("--data-root", metavar="DIR", help="where the art snapshot to borrow from lives "
                    "(default: SMS_DATA_ROOT, else the repo folder)")
    args = ap.parse_args(argv)
    import build_watch as bw
    out = Path(args.out_root).resolve()
    real = Path(os.environ.get("SMS_DATA_ROOT") or args.data_root or bw.DEFAULT_DATA_ROOT).resolve()
    if out == real or real in out.parents or (bw.ROOT.resolve() in out.parents):
        print(f"--out-root must be outside the repo ({out})")
        return 1
    game = Path(args.game) if args.game else bw.find_game()
    info = bw.read_release_info(game) if game else None
    if info is None:
        print("the game install or its release_info.json was not found")
        return 1
    info.update(bw.read_appmanifest(game))
    p = bw.Paths(bw.ROOT, real, None, out / "state")
    state, alerts = bw.load_state(p), []
    res = attempt(bw, p, state, game, info, alerts, out_root=out)
    bw.save_state(p, state)
    for a in alerts:
        print(a)
    print(f"auto-snapshot {info['version']}: {res}"
          + (f" -> {out / bw.game_builds.BUILDS_DIR / (info['version'] + '.json')}" if res == "taken-in-scratch" else ""))
    return 0 if res == "taken-in-scratch" else 2


if __name__ == "__main__":
    raise SystemExit(main())
