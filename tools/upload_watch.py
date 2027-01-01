#!/usr/bin/env python
"""After a release, watch for a real mod upload and a real website upload (infra/lambda/ingest/release_proof.py).

    infra\\.venv\\Scripts\\python.exe tools/upload_watch.py start <sha>    (golive.py does this)
    infra\\.venv\\Scripts\\python.exe tools/upload_watch.py --status

It only reads: list and get on prod's data bucket (AWS_PROFILE=sms-claude when none is set) and the public
build.json. `start` returns at once and leaves a hidden process that looks every 5 minutes until both routes are
proven, the live release changes, or 24 hours pass. A popup appears only for a failed upload, or when three reads
in a row fail. State and logs: <main checkout>/local_data/upload_watch/.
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
TITLE = "Slay My Stats upload watch"
ENDED = {"proven": "finished", "superseded": "replaced by a newer release", "expired": "ended after 24 h"}


def folder(main_dir=None) -> Path:
    if main_dir is None:
        import detach
        main_dir = detach.common_dir(REPO).parent
    return Path(main_dir) / "local_data" / "upload_watch"


def state_path(where: Path, sha: str, deployed: str) -> Path:
    return where / f"{re.sub(r'[^0-9A-Za-z]', '', deployed) or 'unknown'}-{sha[:7]}.json"


def read(path: Path) -> dict | None:
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return doc if isinstance(doc, dict) and "started" in doc else None


def save(path: Path, state: dict) -> None:
    from daily_tests import write_json
    write_json(path, state)


def latest(where: Path) -> tuple[Path, dict] | None:
    found = [(p, s) for p in where.glob("*.json") if (s := read(p))]
    return max(found, key=lambda ps: ps[1]["started"]) if found else None


def status_lines(where: Path, now: float | None = None) -> list[str]:
    """The latest watch in one or two lines (the wording is a draft)."""
    now = time.time() if now is None else now
    got = latest(where)
    if not got:
        return ["Upload watch: none recorded."]
    _, s = got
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

def launch(path: Path, log: Path, script: Path | None = None) -> None:
    """The watcher as its own hidden process, its output in `log`; no handle of the caller's is passed on."""
    flags = NO_WINDOW if os.name == "nt" else 0
    args = [sys.executable, "-u", str(script or Path(__file__).resolve()), "watch", str(path)]
    with open(log, "ab") as out:
        def spawn(extra):
            subprocess.Popen(args, cwd=str(path.parent), stdin=subprocess.DEVNULL, stdout=out,
                             stderr=subprocess.STDOUT, close_fds=True, creationflags=flags | extra,
                             start_new_session=os.name != "nt")
        try:
            spawn(BREAKAWAY if os.name == "nt" else 0)
        except OSError:   # the caller's job object refuses breakaway
            spawn(0)


def read_stamp() -> dict:
    import whats_at
    return whats_at.read_stamp("prod")


def start(sha: str, where: Path | None = None, stamp=read_stamp, launcher=launch, clock=time.time) -> Path:
    """Write the pending state, then launch the watcher; returns the state file."""
    where = folder() if where is None else where
    where.mkdir(parents=True, exist_ok=True)
    try:
        live = stamp()
        deployed = live["deployed"] if live["commit"] == sha else ""
    except Exception:  # noqa: BLE001 -- the watcher reads it again
        deployed = ""
    path = state_path(where, sha, deployed)
    old = read(path) or {}   # the same release watched again keeps what was seen
    log = path.with_suffix(".log")
    save(path, {"commit": sha, "deployed": deployed, "id": uuid.uuid4().hex, "started": clock(),
                "heartbeat": None, "last_ok_read": None, "finished": None, "line": old.get("line"),
                "proof": old.get("proof") or release_proof.new_proof(), "alerted": old.get("alerted", [])})
    launcher(path, log)
    return path


# ---- watching ----

def watch(path: Path, store, unpack, offset_hours, stamp=read_stamp, popup=None, clock=time.time,
          sleep=time.sleep) -> str:
    """Poll until finished; returns "proven", "superseded" or "expired"."""
    if popup is None:
        from daily_tests import default_popup as popup
    state = read(path)
    mine, seen, fails, proven_reads = state["id"], {}, 0, 0

    def tell(text):
        try:
            popup(TITLE, text)
        except Exception as e:  # noqa: BLE001 -- a popup must not end the watch
            print(f"popup failed: {type(e).__name__}")

    while True:
        current = read(path)
        if current and current["id"] != mine:
            return "superseded"   # the file belongs to a newer watch of the same release
        newest = latest(path.parent)
        replaced = bool(newest) and newest[1]["started"] > state["started"]
        now, ok = clock(), False
        if not replaced:
            try:
                live = stamp()
                if live["commit"] != state["commit"] or state["deployed"] not in ("", live["deployed"]):
                    replaced = True
                else:
                    state["deployed"] = live["deployed"]
                    deployed = release_proof.parse_deployed(state["deployed"])
                    items = release_proof.collect(store, release_proof.since(deployed, now), unpack, seen)
                    release_proof.add(state["proof"], deployed, items)
                    seen.update({upload_id: modified for upload_id, modified, _, _ in items})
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
                tell(state["line"])
        done = ("superseded" if replaced else "proven" if proven_reads >= 2
                else "expired" if now - state["started"] >= LIMIT_S else None)
        state["heartbeat"], state["finished"] = now, done
        save(path, state)
        print(f"{release_proof.clock(now, offset_hours)} {done or 'watching'}: {state['line']}")
        if done:
            return done
        sleep(POLL_S)


def run_watch(path: Path) -> int:
    import handler
    from deploy import DATA_BUCKETS
    from ship import default_aws_profile
    default_aws_profile(os.environ)
    watch(path, handler.S3Store(DATA_BUCKETS["prod"]), handler._unpack, handler._chicago_offset_hours)
    return 0


def main(argv=None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if args == ["--status"]:
        print("\n".join(status_lines(folder())))
    elif len(args) == 2 and args[0] == "start":
        print(f"Upload watch started: {start(args[1])}")
    elif len(args) == 2 and args[0] == "watch":
        return run_watch(Path(args[1]))
    else:
        print(__doc__)
        return 0 if args[:1] in (["-h"], ["--help"]) else 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
