"""
tools/build_watch.py -- notice a new game build the hour it lands, not when the mod fails to compile.

Runs hourly (tools/install_build_watch.ps1 registers the task). The cheap pass reads the installed
game's release_info.json and compares it with the game-data snapshots (game_builds/) and with the last
state (local_data/build_watch/state.json); with nothing new it records the check time and exits 0
silently. It never writes the top-level game data (card_data.json, card_final/, thumbs/ ...).

    python tools/build_watch.py                  # the hourly pass (local only, no AWS)
    python tools/build_watch.py --dry-run        # print what a run would do for the installed build; writes nothing
    python tools/build_watch.py --prod           # manual check: also scan prod's logs for held BUILD.* runs
    python tools/build_watch.py --resolved v0.113.1   # clear a held build once it is dealt with
    python tools/build_watch.py --from <folder>  # treat a Steam depot download as the install:
                                                 # archive it, print its snapshot commands, touch nothing else

A new build (version, commit and date not seen, and no snapshot) is archived under
D:\\SlayMyStats\\build_archive\\<version>-<commit>\\ (--archive-root or SMS_BUILD_ARCHIVE; bulk data lives on D:) (the .pck, sts2.dll and the assemblies the data
tools load, release_info.json; kept forever, complete only when manifest.json exists, written last),
the mod is compiled against it, and the data-only snapshot is taken by tools/auto_snapshot.py when its
preconditions hold (game closed, Steam settled, build unchanged; --no-auto-snapshot turns it off,
--retry-snapshot restarts after 3 failures); otherwise the commands for it are printed. The top-level
game data is never written and nothing is shipped. Once the snapshot exists (every run, so a failed step is
retried) tools/auto_queue.py opens the release branch data-<v> with the regenerated card_versions files and
queues it with release.py ready (--no-auto-queue turns it off); shipping stays manual. A build whose release_info changes during the copy (a Steam update) is
discarded and retried next hour. The same version with another commit than its snapshot is a
"collision" for the owner to review.

The hourly task is local-only and never calls AWS; --prod is a manual check that reads the process Lambda's log (profile sms-claude) for held runs naming BUILD.<build>
(handler.unknown_ids), tallies players (last 4 of the Steam ID) and runs per build in the state file,
and reports builds with no snapshot and no mapping (tools/game_builds_policy.json). Without
credentials it says "prod scan failed", never zero.

Alerts: one line per actionable item, once per build per change of action (state file), written to
local_data/build_watch/alerts.log and printed. Exit 0 = nothing to do, 2 = action needed, 1 = a check failed.
Each run's new alerts, and each distinct failed check, also raise one Windows popup window (a message box
through ctypes, shown by a detached process so the watch never waits; it stays until dismissed; --no-popup
turns it off, --test-popup shows a sample; the old --no-toast/--test-toast still work). A popup that cannot be
launched is logged to popup_errors.log, never an exit code.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import textwrap
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(HERE))
import game_builds  # noqa: E402  (stdlib only: cheap to import)

APP_ID = "2868840"
GAME_DIR_NAME = "Slay the Spire 2"
DATA_DIR = "data_sts2_windows_x86_64"
RELEASE_INFO = "release_info.json"
# What a snapshot needs: the pck(s) GDRE unpacks, the assembly tools/extract_card_data.py loads and the
# assemblies beside it that it (and the mod's build) resolve. Not the whole install.
ARCHIVE_DATA_FILES = ("sts2.dll", "sts2.deps.json", "sts2.runtimeconfig.json", "0Harmony.dll",
                      "GodotSharp.dll", "Steamworks.NET.dll")
# game_builds/ (snapshots) is git-ignored data that lives only in the repo folder, not in a worktree.
DEFAULT_DATA_ROOT = ROOT.parent / "slay-my-stats"
MOD_REPO = ROOT.parent / "slay-my-stats-mod"
MOD_TMP = ROOT.parent / "smst-mod-wt-buildwatch-tmp"
DEFAULT_ARCHIVE = r"D:\SlayMyStats\build_archive"
REGION = "us-west-2"
PROD_LOG_PREFIX = "SlayMyStatsStack-ProcessLogGroup"
FIRST_SCAN_DAYS = 7
LOCK_MAX_AGE = 3 * 3600
RETRY_ALERT_AFTER = 3          # consecutive failed archives before it is worth an alert
OK, FAILED, ACTION = 0, 1, 2


def now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


# ---------------------------------------------------------------------------
# Paths and state
# ---------------------------------------------------------------------------
class Paths:
    def __init__(self, root: Path, snap_root: Path | None = None, archive_root: Path | None = None,
                 state_dir: Path | None = None):
        self.root = Path(root)
        self.snap_root = Path(snap_root) if snap_root else self.root   # the data root: game_builds/ + policy
        self.dir = Path(state_dir) if state_dir else self.root / "local_data" / "build_watch"
        self.state = self.dir / "state.json"
        self.alerts = self.dir / "alerts.log"
        self.lock = self.dir / "lock"
        self.archive = Path(archive_root or os.environ.get("SMS_BUILD_ARCHIVE") or DEFAULT_ARCHIVE)


def load_state(p: Paths) -> dict:
    try:
        s = json.loads(p.state.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        s = {}
    s.setdefault("seen", {})
    s.setdefault("alerted", {})
    s.setdefault("snap_cache", {})
    s.setdefault("prod", {"last_scan": None, "builds": {}})
    return s


def save_state(p: Paths, s: dict) -> None:
    p.dir.mkdir(parents=True, exist_ok=True)
    tmp = p.state.with_suffix(".tmp")
    tmp.write_text(json.dumps(s, indent=1, sort_keys=True), encoding="utf-8")
    os.replace(tmp, p.state)


# ---------------------------------------------------------------------------
# Lock
# ---------------------------------------------------------------------------
def pid_alive(pid: int) -> bool:
    if sys.platform == "win32":
        import ctypes
        h = ctypes.windll.kernel32.OpenProcess(0x1000, False, pid)   # QUERY_LIMITED_INFORMATION
        if not h:
            return False
        code = ctypes.c_ulong()
        ok = ctypes.windll.kernel32.GetExitCodeProcess(h, ctypes.byref(code))
        ctypes.windll.kernel32.CloseHandle(h)
        return bool(ok) and code.value == 259          # STILL_ACTIVE
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


class Lock:
    """lock file holding {pid, started}; a lock whose process is gone or older than LOCK_MAX_AGE is stale."""
    def __init__(self, path: Path, now=time.time, alive=pid_alive):
        self.path, self.now, self.alive, self.held = path, now, alive, False

    def acquire(self) -> bool:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        for _ in range(2):
            try:
                fd = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            except FileExistsError:
                try:
                    d = json.loads(self.path.read_text(encoding="utf-8"))
                    pid, started = int(d["pid"]), float(d["started"])
                except (OSError, ValueError, KeyError, TypeError):
                    pid, started = 0, 0.0
                if pid and self.alive(pid) and self.now() - started < LOCK_MAX_AGE:
                    return False
                try:
                    self.path.unlink()          # stale: its run died or hung
                except FileNotFoundError:
                    pass
                continue
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump({"pid": os.getpid(), "started": self.now()}, f)
            self.held = True
            return True
        return False

    def release(self) -> None:
        if self.held:
            try:
                self.path.unlink()
            except FileNotFoundError:
                pass
            self.held = False


# ---------------------------------------------------------------------------
# The installed game
# ---------------------------------------------------------------------------
def steam_libraries() -> list[Path]:
    roots = []
    for base in (Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")) / "Steam",
                 Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "Steam",
                 Path.home() / ".steam" / "steam"):
        vdf = base / "steamapps" / "libraryfolders.vdf"
        if vdf.exists():
            for m in re.finditer(r'"path"\s+"([^"]+)"', vdf.read_text(encoding="utf-8", errors="ignore")):
                roots.append(Path(m.group(1).replace("\\\\", "\\")))
    return roots


def find_game() -> Path | None:
    for lib in steam_libraries():
        cand = lib / "steamapps" / "common" / GAME_DIR_NAME
        if cand.exists():
            return cand
    return None


def read_release_info(game: Path) -> dict | None:
    f = game / RELEASE_INFO
    try:
        d = json.loads(f.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(d, dict) or not d.get("version"):
        return None
    return {"version": d.get("version"), "commit": d.get("commit"), "date": d.get("date"),
            "branch": d.get("branch")}


def read_appmanifest(game: Path) -> dict:
    """Steam's record of the install (buildid, beta branch), for the record only."""
    f = game.parent.parent / f"appmanifest_{APP_ID}.acf"
    try:
        text = f.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return {}
    out = {}
    for key, name in (("buildid", "steam_buildid"), ("BetaKey", "steam_branch")):
        m = re.search(r'"%s"\s+"([^"]*)"' % key, text)
        if m:
            out[name] = m.group(1)
    return out


def identity(info: dict) -> str:
    return f"{info['version']}|{info.get('commit')}|{info.get('date')}"


def folder_name(info: dict) -> str:
    return re.sub(r"[^\w.\-]", "_", f"{info['version']}-{info.get('commit')}")


# ---------------------------------------------------------------------------
# Snapshots
# ---------------------------------------------------------------------------
def snapshot_identities(p: Paths, state: dict) -> dict[str, dict]:
    """{version: {commit, date}} of every snapshot. A snapshot file is large, so its identity is
    cached by (mtime, size) in the state file and only a changed file is read again."""
    out, cache = {}, state["snap_cache"]
    for version, path in game_builds.snapshots(p.snap_root).items():
        st = path.stat()
        key = [st.st_mtime_ns, st.st_size]
        c = cache.get(version)
        if not c or c.get("key") != key:
            try:
                prov = (json.loads(path.read_text(encoding="utf-8")).get("provenance") or {})
            except (OSError, ValueError):
                prov = {}
            c = {"key": key, "commit": prov.get("buildCommit"), "date": prov.get("buildDate")}
            cache[version] = c
        out[version] = c
    for gone in set(cache) - set(out):
        del cache[gone]
    return out


def classify(info: dict, snaps: dict[str, dict]) -> str:
    """covered | collision | new, for one build against the snapshots."""
    s = snaps.get(info["version"])
    if s is None:
        return "new"
    if s.get("commit") and info.get("commit") and s["commit"] != info["commit"]:
        return "collision"
    return "covered"


# ---------------------------------------------------------------------------
# Archive
# ---------------------------------------------------------------------------
def source_files(game: Path) -> list[tuple[str, Path]]:
    """(archive-relative name, source) for what a snapshot needs; missing required ones are an error."""
    files = [(RELEASE_INFO, game / RELEASE_INFO)]
    files += [(p.name, p) for p in sorted(game.glob("*.pck"))]
    files += [(f"{DATA_DIR}/{n}", game / DATA_DIR / n) for n in ARCHIVE_DATA_FILES]
    return files


def _stat(path: Path):
    st = path.stat()
    return [st.st_size, st.st_mtime_ns]


def _sha_file(path: Path) -> str:
    h = hashlib.sha256(path.read_bytes())
    return h.hexdigest()


def copy_hashed(src: Path, dst: Path, chunk=8 << 20) -> str:
    dst.parent.mkdir(parents=True, exist_ok=True)
    h = hashlib.sha256()
    with open(src, "rb") as a, open(dst, "wb") as b:
        while True:
            buf = a.read(chunk)
            if not buf:
                break
            h.update(buf)
            b.write(buf)
    return h.hexdigest()


class ArchiveError(Exception):
    pass


def archive_build(game: Path, info: dict, p: Paths) -> Path:
    """Copy the snapshot inputs into archive/<version>-<commit>/. release_info.json (hash) and every
    source file's size and mtime are read before and after; any difference means Steam changed the
    install during the copy: the partial copy is deleted and ArchiveError raised (retry next hour).
    manifest.json is written last and is the only mark of a complete archive."""
    dest = p.archive / folder_name(info)
    if (dest / "manifest.json").exists():
        return dest
    shutil.rmtree(dest, ignore_errors=True)            # an interrupted earlier copy
    srcs = source_files(game)
    missing = [str(s) for _, s in srcs if not s.exists()]
    if missing:
        raise ArchiveError("missing game files: " + ", ".join(missing))
    ri_before = _sha_file(game / RELEASE_INFO)
    stat_before = {n: _stat(s) for n, s in srcs}
    entries = {}
    try:
        for name, src in srcs:
            entries[name] = {"sha256": copy_hashed(src, dest / name), "size": src.stat().st_size}
        ri_after = _sha_file(game / RELEASE_INFO)
        after = read_release_info(game)
        stat_after = {n: _stat(s) for n, s in srcs}
        if ri_before != ri_after or after is None or identity(after) != identity(info) or stat_before != stat_after:
            raise ArchiveError("the game changed while it was being copied (a Steam update?)")
        (dest / "manifest.json").write_text(json.dumps({
            "version": info["version"], "commit": info.get("commit"), "date": info.get("date"),
            "archived_at": now_iso(), "source": str(game), "files": entries}, indent=1), encoding="utf-8")
    except BaseException:
        shutil.rmtree(dest, ignore_errors=True)
        raise
    return dest


# ---------------------------------------------------------------------------
# Mod check
# ---------------------------------------------------------------------------
def run(cmd, cwd=None, timeout=600):
    return subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, encoding="utf-8",
                          errors="replace", timeout=timeout)


def mod_check(game: Path, mod_repo: Path = MOD_REPO, tmp: Path = MOD_TMP, runner=run) -> dict:
    """Compile the mod's origin/gamma against the installed sts2.dll, then run its check_patches.py.
    Uses a throwaway detached worktree, removed afterwards. Returns {ok, build, patches, errors}."""
    out = {"ok": False, "build": None, "patches": None, "errors": []}
    if not mod_repo.exists():
        out["errors"] = [f"mod repo not found at {mod_repo}"]
        return out
    try:
        if tmp.exists():
            runner(["git", "-C", str(mod_repo), "worktree", "remove", "--force", str(tmp)])
            shutil.rmtree(tmp, ignore_errors=True)
        runner(["git", "-C", str(mod_repo), "fetch", "-q", "origin", "gamma"])
        r = runner(["git", "-C", str(mod_repo), "worktree", "add", "--detach", str(tmp), "origin/gamma"])
        if r.returncode:
            out["errors"] = ["worktree add failed: " + (r.stderr or r.stdout).strip()[:200]]
            return out
        dll = game / DATA_DIR / "sts2.dll"
        r = runner(["dotnet", "build", "-nologo", "-v:q", "-clp:NoSummary", f"-p:Sts2Path={game}"], cwd=tmp)
        text = (r.stdout or "") + (r.stderr or "")
        errs = []
        for line in text.splitlines():
            if re.search(r"\berror\b", line) and line.strip() not in errs:
                errs.append(re.sub(r"^.*?[\\/]([^\\/]+\(\d+,\d+\))", r"\1", line.strip())[:220])
        out["build"] = "pass" if r.returncode == 0 else "fail"
        out["errors"] = errs[:5]
        if r.returncode == 0:
            code = ("import sys, pathlib; sys.path.insert(0, 'tools'); import check_patches as c; "
                    f"c.DEFAULT_DLLS = [pathlib.Path(sys.argv[1])]; sys.exit(c.main())")
            r2 = runner([sys.executable, "-I", "-c", code, str(dll)], cwd=tmp, timeout=300)
            lines = [l for l in ((r2.stdout or "") + (r2.stderr or "")).splitlines() if l.strip()]
            out["patches"] = "pass" if r2.returncode == 0 else "fail"
            out["errors"] = ([l for l in lines if l.startswith("FAIL")] or lines[-3:])[:5] if r2.returncode else []
            out["summary"] = lines[-1] if lines else ""
        out["ok"] = out["build"] == "pass" and out["patches"] == "pass"
    except (subprocess.TimeoutExpired, OSError) as e:
        out["errors"] = [f"mod check did not finish: {type(e).__name__}"]
    finally:
        try:
            runner(["git", "-C", str(mod_repo), "worktree", "remove", "--force", str(tmp)])
            shutil.rmtree(tmp, ignore_errors=True)
            runner(["git", "-C", str(mod_repo), "worktree", "prune"])
        except (subprocess.TimeoutExpired, OSError):
            pass
    return out


# ---------------------------------------------------------------------------
# Prod scan
# ---------------------------------------------------------------------------
def parse_held_events(messages: list[str]) -> dict[str, dict]:
    """{build: {"players": {last4: held runs}, "uploads": n, "runs": n}} from the process Lambda's
    {"held": n, "steamId": id, "ids": [...]} lines, BUILD.* ids only. The line carries the upload's
    total held runs, not a count per ID, so "runs" is exact only when BUILD.x is the upload's sole ID
    and an upper bound otherwise ("exact": false)."""
    out: dict[str, dict] = {}
    for msg in messages:
        i = msg.find("{")
        if i < 0:
            continue
        try:
            d = json.loads(msg[i:])
        except ValueError:
            continue
        if not isinstance(d, dict) or not isinstance(d.get("held"), int) or d["held"] <= 0:
            continue
        ids = [x for x in (d.get("ids") or []) if isinstance(x, str)]
        builds = [x[len("BUILD."):] for x in ids if x.startswith("BUILD.")]
        who = str(d.get("steamId") or "")[-4:] or "?"
        for b in builds:
            e = out.setdefault(b, {"players": {}, "uploads": 0, "runs": 0, "exact": True})
            e["players"][who] = e["players"].get(who, 0) + d["held"]
            e["uploads"] += 1
            e["runs"] += d["held"]
            if len(ids) > 1:
                e["exact"] = False
    return out


def merge_prod(state_prod: dict, found: dict[str, dict], scanned_to: str) -> None:
    builds = state_prod.setdefault("builds", {})
    for b, e in found.items():
        cur = builds.setdefault(b, {"players": {}, "uploads": 0, "runs": 0, "exact": True, "first": scanned_to})
        for who, n in e["players"].items():
            cur["players"][who] = cur["players"].get(who, 0) + n
        cur["uploads"] += e["uploads"]
        cur["runs"] += e["runs"]
        cur["exact"] = cur["exact"] and e["exact"]
        cur["last"] = scanned_to
    state_prod["last_scan"] = scanned_to


def fetch_prod_held(since_ms: int, until_ms: int, logs=None) -> list[str]:
    """Raw messages of `{ $.held > 0 }` lines in the process log group. Raises on AWS trouble."""
    if logs is None:
        import boto3
        sess = boto3.Session(profile_name=os.environ.get("AWS_PROFILE") or "sms-claude", region_name=REGION)
        logs = sess.client("logs")
    groups = logs.describe_log_groups(logGroupNamePrefix=PROD_LOG_PREFIX).get("logGroups", [])
    if not groups:
        raise RuntimeError(f"no log group starting {PROD_LOG_PREFIX}")
    msgs, token = [], None
    while True:
        kw = dict(logGroupName=groups[0]["logGroupName"], startTime=since_ms, endTime=until_ms,
                  filterPattern="{ $.held > 0 }")
        if token:
            kw["nextToken"] = token
        r = logs.filter_log_events(**kw)
        msgs += [e["message"] for e in r.get("events", [])]
        token = r.get("nextToken")
        if not token:
            return msgs


def prod_scan(state: dict, fetch=fetch_prod_held, now: datetime | None = None) -> tuple[bool, str]:
    """Updates state['prod'] in place. Returns (ok, message). A failed scan leaves last_scan alone."""
    now = now or datetime.now(timezone.utc)
    last = state["prod"].get("last_scan")
    since = (datetime.strptime(last, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc) if last
             else now - timedelta(days=FIRST_SCAN_DAYS))
    try:
        msgs = fetch(int(since.timestamp() * 1000), int(now.timestamp() * 1000))
    except Exception as e:                                   # noqa: BLE001 -- any AWS failure is "failed"
        return False, f"prod scan failed ({type(e).__name__}: {str(e)[:120]})"
    merge_prod(state["prod"], parse_held_events(msgs), now.strftime("%Y-%m-%dT%H:%M:%SZ"))
    return True, f"prod scan ok ({len(msgs)} held line(s) since {since:%Y-%m-%d %H:%M}Z)"


def uncovered_held(state: dict, snaps: dict, policy: dict) -> dict[str, dict]:
    return {b: e for b, e in state["prod"]["builds"].items()
            if b not in snaps and b not in policy.get("mappings", {})}


# ---------------------------------------------------------------------------
# Desktop popup (Windows message box through ctypes; no packages). It stays on screen until dismissed
# and is shown by a detached process, so the watch never waits for it.
# ---------------------------------------------------------------------------
POPUP_TITLE = "Slay My Stats build watch"
MB_OK, MB_ICONWARNING, MB_ICONINFORMATION = 0x0, 0x30, 0x40
MB_SYSTEMMODAL, MB_SETFOREGROUND, MB_TOPMOST = 0x1000, 0x10000, 0x40000
POPUP_WIDTH = 90
POPUP_CODE = ("import sys, ctypes; "
              "ctypes.windll.user32.MessageBoxW(0, sys.argv[1], sys.argv[2], int(sys.argv[3]))")


def popup_icon(text: str) -> int:
    """Information for a new build that is saved and whose mod checks out; warning for anything else."""
    parts = [l for l in text.split("\n") if l.strip()]
    if parts and all(l.startswith("NEW BUILD") and "mod OK" in l for l in parts):
        return MB_ICONINFORMATION
    return MB_ICONWARNING


def wrap_popup(text: str) -> str:
    return "\n\n".join(textwrap.fill(l, POPUP_WIDTH) for l in text.split("\n") if l.strip())


def show_popup(title: str, text: str) -> None:
    """Launches a detached process that shows one message box and returns at once. Raises if it cannot
    be launched (callers log it)."""
    if os.name != "nt":
        raise OSError("popups need Windows")
    exe = Path(sys.executable)
    exe = exe.with_name("pythonw.exe") if exe.with_name("pythonw.exe").exists() else exe
    flags = MB_OK | popup_icon(text) | MB_TOPMOST | MB_SETFOREGROUND | MB_SYSTEMMODAL
    subprocess.Popen([str(exe), "-I", "-c", POPUP_CODE, wrap_popup(text), title, str(flags)],
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                     close_fds=True,
                     creationflags=subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP)


def notify_all(p: Paths, lines: list[str], notifier) -> None:
    """One popup listing every line. A failure to launch it is logged to popup_errors.log and never
    changes the exit code."""
    if not lines:
        return
    try:
        notifier(POPUP_TITLE, "\n".join(lines))
    except Exception as e:  # noqa: BLE001 - a popup must never break the watch
        try:
            p.dir.mkdir(parents=True, exist_ok=True)
            with open(p.dir / "popup_errors.log", "a", encoding="utf-8") as f:
                f.write(f"{now_iso()} {type(e).__name__}: {str(e)[:200]}\n")
        except OSError:
            pass


def failure_lines(state: dict, lines: list[str]) -> list[str]:
    """The text of a failed check worth a popup: once per distinct failure (cleared when a check passes)."""
    text = " | ".join(l for l in lines if l)[:250]
    if not text or state["alerted"].get("check-failed") == text:
        return []
    state["alerted"]["check-failed"] = text
    return [text]


# ---------------------------------------------------------------------------
# Alerts
# ---------------------------------------------------------------------------
def commands_for(info: dict, game: Path | None, from_folder: bool) -> list[str]:
    v = info["version"]
    game_flag = f' --game "{game}"' if from_folder and game else ""
    return [
        f"python tools/refresh_game_data.py --worktree refresh-{v}{game_flag}"
        "   (own worktree: GDRE recovery + data export; never in the repo folder)",
        f"python tools/game_builds.py --data-only {v} --from-data <that worktree>\\local_data\\game_data\\{v}"
        "   (data-only snapshot; the top level stays the newest stable build)",
        "then ship it (a deploy is needed: the Lambda's known_ids.json and the site catalogs are rebuilt "
        "by the deploy, and held runs join after python tools/rebuild.py)",
    ]


def raise_alert(p: Paths, state: dict, key: str, action: str, line: str, out: list[str]) -> None:
    """One alert line per build per change of action."""
    if state["alerted"].get(key) == action:
        return
    state["alerted"][key] = action
    stamp = f"{now_iso()} {line}"
    out.append(line)
    p.dir.mkdir(parents=True, exist_ok=True)
    with open(p.alerts, "a", encoding="utf-8") as f:
        f.write(stamp + "\n")


def clear_alert(state: dict, key: str) -> None:
    state["alerted"].pop(key, None)


# ---------------------------------------------------------------------------
# The pass
# ---------------------------------------------------------------------------
def check_installed(p: Paths, state: dict, game: Path, alerts: list[str], *, from_folder=False,
                    do_mod_check=mod_check, archiver=archive_build, auto=None, queue=None) -> tuple[int, list[str]]:
    """The cheap pass plus, for a new build, archive and mod check. Returns (exit code, extra output)."""
    info = read_release_info(game)
    if info is None:
        return FAILED, [f"cannot read {game / RELEASE_INFO}"]
    info.update(read_appmanifest(game) if not from_folder else {})
    snaps = snapshot_identities(p, state)
    ident, name = identity(info), info["version"]
    status = classify(info, snaps)
    seen = state["seen"].setdefault(ident, {"first_seen": now_iso(), **info})
    extra: list[str] = []
    if status == "covered":
        seen["status"] = "covered"
        for k in (f"build:{name}",):
            clear_alert(state, k)
        if from_folder:
            extra.append(f"{name} already has a snapshot (commit {snaps[name].get('commit')}); nothing to do")
        elif queue is not None:
            _queue(queue, p, state, seen, info, alerts)     # reconcile: retries a release prep that failed earlier
        return OK, extra
    if status == "collision":
        seen["status"] = "collision"
        line = (f"COLLISION {name}: installed commit {info.get('commit')} but the snapshot is commit "
                f"{snaps[name].get('commit')}; owner review (no archive taken, nothing overwritten)")
        raise_alert(p, state, f"build:{name}", "collision", line, alerts)
        return ACTION, extra
    # a build with no snapshot: archive it
    try:
        dest = archiver(game, info, p)
    except (ArchiveError, OSError) as e:
        seen["status"] = "archive-failed"
        seen["fails"] = seen.get("fails", 0) + 1
        msg = f"archive of {name} not taken ({e}); will retry"
        if seen["fails"] >= RETRY_ALERT_AFTER:
            raise_alert(p, state, f"build:{name}", "archive-failed",
                        f"ARCHIVE FAILED {name} {seen['fails']} times: {e}", alerts)
        return FAILED, [msg]
    seen.update(status="archived", fails=0, archive=str(dest))
    if from_folder:
        return OK, [f"archived {name} to {dest}"] + ["  " + c for c in commands_for(info, game, True)]
    if seen.get("mod") is not None and seen.get("mod_for") == ident:
        mod = {**seen["mod"], "errors": seen.get("mod_errors") or []}     # checked already: not every hour
    else:
        mod = do_mod_check(game)
        seen["mod"] = {k: mod.get(k) for k in ("ok", "build", "patches")}
        seen["mod_errors"], seen["mod_for"] = mod.get("errors") or [], ident
    mod_txt = ("mod OK (builds, check_patches passes)" if mod["ok"] else
               f"mod BROKEN (build {mod.get('build')}, patches {mod.get('patches')}): "
               + "; ".join(mod.get("errors") or ["no detail"]))
    cmds = commands_for(info, game, False)
    line = (f"NEW BUILD {name} (commit {info.get('commit')}, {info.get('date')}) has no game-data snapshot; "
            f"archived to {dest}; {mod_txt}; next: {cmds[0].split('   ')[0]}, then "
            f"{cmds[1].split('   ')[0]}, then a deploy")
    raise_alert(p, state, f"build:{name}", "new-" + ("ok" if mod["ok"] else "modbroken"), line, alerts)
    if auto is not None:
        try:
            seen["auto_snapshot"] = auto(p, state, game, info, alerts)
        except Exception as e:  # noqa: BLE001 -- the snapshot attempt must never break the watch
            seen["auto_snapshot"] = f"error: {type(e).__name__}: {str(e)[:120]}"
        if seen.get("auto_snapshot") == "taken" and queue is not None:
            _queue(queue, p, state, seen, info, alerts)
    return ACTION, extra


def _queue(queue, p, state, seen, info, alerts) -> None:
    try:
        seen["auto_queue"] = queue(p, state, info, alerts)
    except Exception as e:  # noqa: BLE001 -- the release prep must never break the watch
        seen["auto_queue"] = f"error: {type(e).__name__}: {str(e)[:120]}"


def prod_lines(state: dict, p: Paths, ok: bool, msg: str, alerts: list[str]) -> int:
    snaps = snapshot_identities(p, state)
    policy = game_builds.load_policy(p.snap_root / "tools" / "game_builds_policy.json"
                                     if (p.snap_root / "tools" / "game_builds_policy.json").exists()
                                     else game_builds.POLICY)
    code = OK
    if not ok:
        raise_alert(p, state, "prod-scan", "failed", msg, alerts)
        code = FAILED
    else:
        clear_alert(state, "prod-scan")
    held = uncovered_held(state, snaps, policy)
    for b, e in sorted(held.items()):
        players = ", ".join(f"..{w}:{n}" for w, n in sorted(e["players"].items()))
        runs = f"{e['runs']} run(s)" if e.get("exact") else f"up to {e['runs']} run(s)"
        raise_alert(p, state, f"held:{b}", "held",
                    f"HELD ON PROD {b}: {len(e['players'])} player(s) ({players}), {runs}, no snapshot "
                    f"or mapping; recover its files or ask the owner to map it", alerts)
        code = max(code, ACTION)
    for key in [k for k in state["alerted"] if k.startswith("held:") and k[5:] not in held]:
        clear_alert(state, key)
    return code


def resolve(state: dict, build: str) -> bool:
    found = state["prod"]["builds"].pop(build, None) is not None
    clear_alert(state, f"held:{build}")
    return found


def _default_auto(retry: bool = False):
    """The real auto-snapshot attempt (tools/auto_snapshot.py), as the callable check_installed expects."""
    import auto_snapshot
    me = sys.modules[__name__]
    return lambda p, state, game, info, alerts: auto_snapshot.attempt(me, p, state, game, info, alerts, retry=retry)


def _default_queue(retry: bool = False):
    """The real release prep (tools/auto_queue.py), as the callable check_installed expects."""
    import auto_queue
    me = sys.modules[__name__]
    return lambda p, state, info, alerts: auto_queue.reconcile(me, p, state, info, alerts, retry=retry)


def dry_run(p: Paths, state: dict, game: Path, say=print) -> int:
    """Print what a normal run would do for the installed build; write NOTHING (no state, alerts, popup, lock,
    archive, git change or branch). Git is only read (local refs, as of the last fetch)."""
    import auto_queue
    import auto_snapshot
    info = read_release_info(game)
    if info is None:
        say(f"dry run: cannot read {game / RELEASE_INFO}")
        return FAILED
    info.update(read_appmanifest(game))
    state = json.loads(json.dumps(state))                      # a private copy; the real file is never saved
    status = classify(info, snapshot_identities(p, state))
    say(f"dry run: installed {info['version']} (commit {info.get('commit')}): {status}")
    if status == "collision":
        say("would raise a COLLISION alert and stop")
    elif status == "new":
        say(f"would archive the build under {p.archive}, check the mod, raise the NEW BUILD alert and popup")
        for line in auto_snapshot.plan(sys.modules[__name__], p, state, game, info):
            say(line)
        say("then, once the snapshot is taken: release prep (data-branch) as the next pass reports")
    else:
        for line in auto_queue.plan(sys.modules[__name__], p, state, info):
            say(line)
    say("dry run: nothing was written")
    return OK


_UNSET = object()


def main(argv=None, root: Path = ROOT, scan=prod_scan, do_mod_check=mod_check, archiver=archive_build,
         data_root: Path | None = None, notifier=None, auto_snapshotter=_UNSET, auto_queuer=_UNSET) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--prod", action="store_true", help="also scan prod's logs for held BUILD.* runs")
    ap.add_argument("--resolved", metavar="BUILD", help="clear a held build from the state and exit")
    ap.add_argument("--from", dest="from_folder", metavar="FOLDER",
                    help="a Steam depot download to use as the install (archive it, print its snapshot commands)")
    ap.add_argument("--game", help="the install folder (default: found through Steam)")
    ap.add_argument("--archive-root", metavar="DIR", help="where archives go (default: SMS_BUILD_ARCHIVE, "
                    "else " + DEFAULT_ARCHIVE + ")")
    ap.add_argument("--data-root", "--snapshots-from", dest="data_root", metavar="DIR",
                    help="read game_builds/ and the policy from DIR (default: SMS_DATA_ROOT, else the repo "
                    "folder " + str(DEFAULT_DATA_ROOT) + ")")
    ap.add_argument("--state-dir", metavar="DIR", help="keep state, alerts and lock in DIR "
                    "(default: local_data/build_watch in this checkout)")
    ap.add_argument("--no-popup", "--no-toast", dest="no_popup", action="store_true",
                    help="do not show desktop popups")
    ap.add_argument("--test-popup", "--test-toast", dest="test_popup", action="store_true",
                    help="show one sample popup and exit")
    ap.add_argument("--no-auto-snapshot", action="store_true",
                    help="do not take the data-only snapshot of a new build by itself (print the commands)")
    ap.add_argument("--no-auto-queue", action="store_true",
                    help="do not open and queue the data branch (card_versions) after a snapshot")
    ap.add_argument("--dry-run", action="store_true",
                    help="read the install, classify the build, print what this run would do; write nothing")
    ap.add_argument("--retry-snapshot", action="store_true",
                    help="try the automatic snapshot and release prep again after they gave up (3 failures)")
    args = ap.parse_args(argv)
    notifier = notifier or show_popup
    if args.test_popup:
        try:
            notifier(POPUP_TITLE, "Sample popup: the build watch can reach your desktop.")
        except Exception as e:  # noqa: BLE001
            print(f"popup failed: {e}")
            return FAILED
        print("popup launched")
        return OK
    if args.no_popup:
        notifier = lambda title, text: None  # noqa: E731
    droot = Path(args.data_root or os.environ.get("SMS_DATA_ROOT") or data_root or DEFAULT_DATA_ROOT)
    p = Paths(root, droot, Path(args.archive_root) if args.archive_root else None,
              Path(args.state_dir) if args.state_dir else None)
    if args.dry_run:
        game = Path(args.game) if args.game else find_game()
        if game is None or not game.exists():
            print("dry run: the game install was not found")
            return FAILED
        return dry_run(p, load_state(p), game)
    lock = Lock(p.lock)
    if not lock.acquire():
        print("build watch: another run is in progress; skipped")
        return OK
    try:
        if not args.resolved and not game_builds.snapshots(p.snap_root):
            msg = f"check failed: no game-data snapshots under {p.snap_root / game_builds.BUILDS_DIR}"
            print(msg)
            st = load_state(p)
            notify_all(p, failure_lines(st, [msg]), notifier)
            save_state(p, st)
            return FAILED
        state = load_state(p)
        if args.resolved:
            ok = resolve(state, args.resolved)
            save_state(p, state)
            print(f"{args.resolved}: " + ("cleared" if ok else "was not in the held list"))
            return OK
        alerts: list[str] = []
        extra: list[str] = []
        code = OK
        if args.from_folder:
            game = Path(args.from_folder)
            if not game.is_dir():
                print(f"--from folder not found: {game}")
                return FAILED
            code, extra = check_installed(p, state, game, alerts, from_folder=True,
                                          do_mod_check=do_mod_check, archiver=archiver)
            save_state(p, state)
            for l in extra + alerts:
                print(l)
            return code
        game = Path(args.game) if args.game else find_game()
        if game is None or not game.exists():
            msg = "build watch: the game install was not found"
            print(msg)
            notify_all(p, failure_lines(state, [msg]), notifier)
            save_state(p, state)
            return FAILED
        auto = None if args.no_auto_snapshot else (
            _default_auto(args.retry_snapshot) if auto_snapshotter is _UNSET else auto_snapshotter)
        queue = None if args.no_auto_queue else (_default_queue(args.retry_snapshot) if auto_queuer is _UNSET else auto_queuer)
        code, extra = check_installed(p, state, game, alerts, do_mod_check=do_mod_check, archiver=archiver,
                                      auto=auto, queue=queue)
        if args.prod:
            ok, msg = scan(state)
            if not ok:
                print(msg)
            code = max(code, prod_lines(state, p, ok, msg, alerts))
        state["last_check"] = now_iso()
        if code != FAILED:
            state["last_ok"] = state["last_check"]
            clear_alert(state, "check-failed")
        popups = list(alerts)
        if code == FAILED and not alerts:
            popups = failure_lines(state, extra)
        save_state(p, state)
        for l in extra + alerts:
            print(l)
        notify_all(p, popups, notifier)
        return code
    finally:
        lock.release()


if __name__ == "__main__":
    raise SystemExit(main())
