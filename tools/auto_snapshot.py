"""
tools/auto_snapshot.py -- take the data-only game-data snapshot of the installed build by itself.

Called by tools/build_watch.py (hourly, local only, no AWS) for an installed build that has no
snapshot. The check stays cheap; this heavy work only starts for a new, unsnapshotted build and only when
every precondition holds, otherwise it skips quietly (the reason goes in the state file) and the next
run tries again:

  * the game is not running (SlayTheSpire2 process),
  * Steam is not mid-update (appmanifest StateFlags 4 and BytesToDownload 0),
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

import hashlib
import json
import re
import subprocess
import sys
import time
from pathlib import Path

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
    """{"StateFlags": int|None, "BytesToDownload": int|None} from Steam's appmanifest (empty = unreadable)."""
    f = game.parent.parent / f"appmanifest_{app_id}.acf"
    try:
        text = f.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return {}
    out = {}
    for key in ("StateFlags", "BytesToDownload"):
        m = re.search(r'"%s"\s+"(\d+)"' % key, text)
        out[key] = int(m.group(1)) if m else None
    return out


def steam_settled(state: dict) -> bool:
    return state.get("StateFlags") == 4 and (state.get("BytesToDownload") or 0) == 0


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


def _run(cmd, cwd, timeout):
    return subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, encoding="utf-8",
                          errors="replace", timeout=timeout)


def _python() -> str:
    exe = Path(sys.executable)
    py = exe.with_name("python.exe")
    return str(py) if exe.name.lower() == "pythonw.exe" and py.exists() else str(exe)


def worktree_branch(version: str, root: Path) -> str:
    """refresh-<v>, or refresh-<v>-<n> when an earlier (failed) attempt left its worktree behind."""
    base = f"refresh-{version}"
    n, branch = 1, base
    while (root.parent / f"smst-wt-{branch}").exists():
        n += 1
        branch = f"{base}-{n}"
    return branch


# ---------------------------------------------------------------------------
# The attempt
# ---------------------------------------------------------------------------
def attempt(bw, p, state: dict, game: Path, info: dict, alerts: list[str], *, retry=False,
            running=game_running, steam=None, runner=_run, now=time.time, alive=None,
            fingerprinter=None) -> str:
    """Try to take the snapshot of `info`. Returns taken | failed | given-up | skipped:<reason>.
    Skips are recorded in state["auto_snapshot"][ident]["skipped"] and never alert."""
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
    target = p.snap_root / bw.game_builds.BUILDS_DIR / f"{version}.json"
    if target.exists():
        return skip(f"{target.name} already exists (never overwritten)")
    lock = bw.Lock(p.dir / "auto_snapshot.lock", now=now, **({"alive": alive} if alive else {}))
    if not lock.acquire():
        return skip("another auto-snapshot is running")
    try:
        fp = fingerprinter or (lambda: fingerprint(bw, game, info))
        before = fp()
        r.pop("skipped", None)
        ok, why = _take(bw, p, version, target, runner)
        if ok:
            after_info = bw.read_release_info(game)
            if after_info is None or bw.identity(after_info) != ident or fp() != before:
                _drop(target)
                ok, why = False, "the build changed while the snapshot was being taken"
        if ok:
            ok, why = _verify(bw, p, state, info, target)
            if not ok:
                _drop(target)
        if ok:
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


def _take(bw, p, version: str, target: Path, runner) -> tuple[bool, str]:
    root = p.snap_root
    log = p.dir / f"auto_snapshot_{version}.log"
    p.dir.mkdir(parents=True, exist_ok=True)
    branch = worktree_branch(version, root)
    wt = root.parent / f"smst-wt-{branch}"
    steps = [
        ("refresh", [_python(), str(root / "tools" / "refresh_game_data.py"), "--worktree", branch],
         REFRESH_TIMEOUT),
        ("snapshot", [_python(), str(root / "tools" / "game_builds.py"), "--data-only", version,
                      "--from-data", str(wt / "local_data" / "game_data" / version)], SNAPSHOT_TIMEOUT),
    ]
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


def _verify(bw, p, state: dict, info: dict, target: Path) -> tuple[bool, str]:
    """data_only_problems empty, and the build now classifies as covered."""
    try:
        snap = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False, f"{target.name} was not written or is not valid JSON"
    probs = bw.game_builds.data_only_problems(info["version"], snap, p.snap_root)
    if probs:
        return False, "snapshot check: " + "; ".join(probs)[:200]
    if bw.classify(info, bw.snapshot_identities(p, state)) != "covered":
        return False, "the build is not covered by the new snapshot"
    return True, ""
