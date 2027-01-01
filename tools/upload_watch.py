#!/usr/bin/env python
"""After a release, watch for a real mod upload and a real website upload (infra/lambda/ingest/release_proof.py).

    infra\\.venv\\Scripts\\python.exe tools/upload_watch.py start <sha>    (golive.py does this)
    infra\\.venv\\Scripts\\python.exe tools/upload_watch.py --status

It only reads: list and get on prod's data bucket (AWS_PROFILE=sms-claude when none is set) and the public
build.json. `start` returns at once and leaves a hidden process that looks every 5 minutes until both routes are
proven, the live release changes, or 24 hours pass. A popup appears only for a failed upload, when three reads in a
row fail, or when the watch itself crashes. State and logs: <main checkout>/local_data/upload_watch/, one file per
watch, named by when it started.
"""
import json
import os
import re
import subprocess
import sys
import time
import uuid
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
sys.path[:0] = [str(HERE), str(REPO / "infra" / "lambda" / "ingest"), str(REPO)]

import release_proof  # noqa: E402

POLL_S, LIMIT_S, STALE_S, FAILED_READS = 300, 24 * 3600, 15 * 60, 3
NO_WINDOW, BREAKAWAY = 0x08000000, 0x01000000
ACCESS_DENIED = 5
TITLE = "Slay My Stats upload watch"
ENDED = {"proven": "finished", "superseded": "replaced by a newer release", "expired": "ended after 24 h",
         "crashed": "crashed"}
NAME = re.compile(r"\d{14}-[0-9a-f]{7}-[0-9a-f]{8}\.json")
REFUSED = " Windows refused to let it break away, so it ends if this app is quit."


def folder(main_dir=None) -> Path:
    if main_dir is None:
        import detach
        main_dir = detach.common_dir(REPO).parent
    return Path(main_dir) / "local_data" / "upload_watch"


def state_path(where: Path, started: float, sha: str, watch_id: str) -> Path:
    """Unique per watch; the names sort by start time, so the newest is known without reading any."""
    return where / f"{int(started * 1000):014d}-{sha[:7]}-{watch_id[:8]}.json"


def read(path: Path) -> dict | None:
    for _ in range(20):
        try:
            doc = json.loads(path.read_text(encoding="utf-8"))
        except PermissionError:   # Windows: it is being replaced
            time.sleep(0.05)
            continue
        except (OSError, ValueError):
            return None
        return doc if isinstance(doc, dict) and {"commit", "deployed", "started", "proof"} <= set(doc) else None
    return None


def save(path: Path, state: dict) -> None:
    import detach
    detach._write(path, state)   # retries while Windows has the file open


def watches(where: Path) -> list[Path]:
    """State files, oldest first."""
    return sorted(p for p in where.glob("*.json") if NAME.fullmatch(p.name))


def status_lines(where: Path, now: float | None = None) -> list[str]:
    """The latest watch in one or two lines (the wording is a draft)."""
    now = time.time() if now is None else now
    found = watches(where)
    if not found:
        return ["Upload watch: none recorded."]
    s = read(found[-1])
    if s is None:   # never an older watch's result in its place
        return [f"Upload watch: the latest state file could not be read ({found[-1].name})."]
    state = ENDED.get(s.get("finished"), "watching")
    lines = [f"Upload watch {s['commit'][:7]} ({state}): {s.get('line') or 'no result yet.'}"]
    problems = []
    if not s.get("finished") and now - (s.get("heartbeat") or s["started"]) > STALE_S:
        problems.append("watch stopped without finishing")
    read_at = s.get("last_ok_read")
    # A finished watch is judged as of when it finished.
    as_of = (s.get("heartbeat") or now) if s.get("finished") else now
    if read_at is None:
        if s.get("finished") or now - s["started"] > STALE_S:
            problems.append("could not check (no read has succeeded)")
    elif as_of - read_at > STALE_S:
        problems.append(f"could not check since {s.get('last_ok_text')}")
    if problems:
        lines.append(f"Upload watch: {'; '.join(problems)}.")
    return lines


# ---- starting ----

def launch(path: Path, log: Path, script: Path | None = None, python: str | None = None, popen=subprocess.Popen) -> bool:
    """The watcher as its own hidden process, its output in `log`; no handle of the caller's is passed on.
    Returns True when the caller's job object refused to let it break away."""
    flags = NO_WINDOW if os.name == "nt" else 0
    args = [python or sys.executable, "-u", str(script or Path(__file__).resolve()), "watch", str(path)]
    with open(log, "ab") as out:
        def spawn(extra, more=()):
            popen([*args, *more], cwd=str(path.parent), stdin=subprocess.DEVNULL, stdout=out,
                  stderr=subprocess.STDOUT, close_fds=True, creationflags=flags | extra,
                  start_new_session=os.name != "nt")
        try:
            spawn(BREAKAWAY if os.name == "nt" else 0)
        except OSError as e:
            if getattr(e, "winerror", None) != ACCESS_DENIED:
                raise
            spawn(0, ["--no-breakaway"])
            return True
    return False


def read_stamp() -> dict:
    import whats_at
    return whats_at.read_stamp("prod")


def start(sha: str, where: Path | None = None, launcher=None, clock=time.time, python: str | None = None) -> str:
    """Write a pending state and launch the watcher, which reads build.json itself: nothing here waits on the
    network. Returns the line to print."""
    where = folder() if where is None else where
    where.mkdir(parents=True, exist_ok=True)
    watch_id, now = uuid.uuid4().hex, clock()
    path = state_path(where, now, sha, watch_id)
    save(path, {"commit": sha, "deployed": "", "id": watch_id, "started": now, "heartbeat": None,
                "last_ok_read": None, "finished": None, "line": None, "proof": release_proof.new_proof(),
                "alerted": []})
    launcher = launcher or (lambda p, log: launch(p, log, python=python))
    refused = launcher(path, path.with_suffix(".log"))
    return "Upload watch started." + (REFUSED if refused else "")


def carry_over(path: Path, state: dict) -> None:
    """What earlier watches of exactly this release (commit and deploy time) saw, now that both are known."""
    for other in watches(path.parent):
        old = read(other) if other.name < path.name else None
        if old and (old["commit"], old["deployed"]) == (state["commit"], state["deployed"]):
            release_proof.merge(state["proof"], old["proof"])
            state["alerted"] = sorted(set(state["alerted"]) | set(old.get("alerted", [])))


# ---- watching ----

def watch(path: Path, store, unpack, offset_hours, stamp=read_stamp, popup=None, clock=time.time,
          sleep=time.sleep, no_breakaway: bool = False) -> str:
    """Poll until finished; returns "proven", "superseded" or "expired"."""
    if popup is None:
        from daily_tests import default_popup as popup
    state = read(path)
    seen, fails, proven_reads = {}, 0, 0
    if no_breakaway:
        state["no_breakaway"] = True

    def tell(text):
        try:
            popup(TITLE, text)
        except Exception as e:  # noqa: BLE001 -- a popup must not end the watch
            print(f"popup failed: {type(e).__name__}")

    while True:
        replaced = watches(path.parent)[-1].name > path.name
        now, ok = clock(), False
        if not replaced:
            try:
                live = stamp()
                if live["commit"] != state["commit"] or state["deployed"] not in ("", live["deployed"]):
                    replaced = True
                else:
                    if not state["deployed"]:
                        state["deployed"] = live["deployed"]
                        carry_over(path, state)
                    deployed = release_proof.parse_deployed(state["deployed"])
                    items = release_proof.collect(store, release_proof.since(deployed, now), unpack, seen)
                    release_proof.add(state["proof"], deployed, items)
                    seen.update(release_proof.settled(items))
                    state["line"] = release_proof.line(state["proof"], deployed, now, offset_hours)
                    state["last_ok_read"], state["last_ok_text"] = now, release_proof.clock(now, offset_hours)
                    ok = True
            except Exception as e:  # noqa: BLE001
                fails += 1
                print(f"{release_proof.clock(now, offset_hours)} read failed: {type(e).__name__}: {str(e)[:200]}")
                if fails == FAILED_READS:
                    at = state["last_ok_read"] or state["started"]
                    tell(f"Uploads since the last release: could not check since "
                         f"{release_proof.clock(at, offset_hours)} ({type(e).__name__}).")
        if ok:
            fails = 0
            proven_reads = proven_reads + 1 if release_proof.all_proven(state["proof"]) else 0
            new = [f for f in release_proof.findings(state["proof"]) if f not in state["alerted"]]
            if new:
                state["alerted"] += new
                tell("\n".join([state["line"], *(f for f in new if f.startswith("route unknown"))]))
        done = ("superseded" if replaced else "proven" if proven_reads >= 2
                else "expired" if now - state["started"] >= LIMIT_S else None)
        state["heartbeat"], state["finished"] = now, done
        try:
            save(path, state)
        except OSError as e:   # the watch goes on; the next poll saves again
            print(f"state not saved: {type(e).__name__}: {str(e)[:200]}")
        print(f"{release_proof.clock(now, offset_hours)} {done or 'watching'}: {state['line']}")
        if done:
            return done
        sleep(POLL_S)


def _watch_prod(path: Path, no_breakaway: bool) -> None:
    import handler
    from deploy import DATA_BUCKETS
    from ship import default_aws_profile
    default_aws_profile(os.environ)
    watch(path, handler.S3Store(DATA_BUCKETS["prod"]), handler._unpack, handler._chicago_offset_hours,
          no_breakaway=no_breakaway)


def run_watch(path: Path, no_breakaway: bool = False, body=_watch_prod, popup=None, clock=time.time) -> int:
    """The watcher process. Anything it did not expect pops up once and is recorded: never a silent end."""
    try:
        body(path, no_breakaway)
        return 0
    except Exception as e:  # noqa: BLE001
        import traceback
        traceback.print_exc()
        state = read(path)
        if state:
            try:
                save(path, {**state, "finished": "crashed", "heartbeat": clock()})
            except OSError as failed:
                print(f"state not saved: {type(failed).__name__}")
        if popup is None:
            from daily_tests import default_popup as popup
        popup(TITLE, f"Uploads since the last release: the watch crashed ({type(e).__name__}).")
        return 1


def main(argv=None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if args == ["--status"]:
        print("\n".join(status_lines(folder())))
    elif len(args) == 2 and args[0] == "start":
        print(start(args[1]))
    elif args[:1] == ["watch"] and args[2:] in ([], ["--no-breakaway"]):
        return run_watch(Path(args[1]), bool(args[2:]))
    else:
        print(__doc__)
        return 0 if args[:1] in (["-h"], ["--help"]) else 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
