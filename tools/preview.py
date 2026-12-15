"""
tools/preview.py -- build the site and serve it locally, and prove the server serves that build.

    python tools/preview.py [--port 8090] [--path /u/<slug>]    build, (re)start the preview, verify, print the URL
    python tools/preview.py --stop                              stop the preview server this checkout started
    python tools/preview.py --help                              this text; nothing is built, started or written

What it does, in order:
  1. Reads the ignored inputs (art folders, game data, profiles) from the main checkout by path. No junctions
     or symlinks: removing a worktree must never reach through to the main checkout's files. Data files and
     game_builds/ are copied in (and refreshed while the copy is still the one this tool made); the art folders
     are read in place by the build and served by tools/serve_site.py --fallback-root; profiles come from
     $SMS_LOCAL_USERS (default: the main checkout's local_data/users when this checkout has none).
  2. Runs build_site.py with the infra venv's python (non-zero exit: this exits 1).
  3. Restarts the server on --port. The server is owned through .preview/server.json (pid, port, process
     create time, command line) under a per-checkout lock (.preview/lock). A listener on the port that is not
     that recorded process (pid reuse is checked by create time) is never touched: exit 1, naming its pid and
     command line. A recorded server on another port is stopped first.
  4. Fetches the page until the new server answers (30 s), checks a marker for the route (the profile's data
     for /u/<slug>, the site bar for /), and requires every app.<hash>.js and dashboard.<hash>.css the page
     names to equal the names build_site.py just wrote (dist/asset-manifest.json) and the fetched bytes to
     equal the files in dist/. Any mismatch prints both hashes, leaves the server running and exits 1.
     Only then it prints:  preview: http://127.0.0.1:<port><path> (serving app.<hash>.js, verified)

State lives in .preview/ (ignored by git): lock, server.json, server.log, borrowed.json.
"""
import sys

if __name__ == "__main__" and any(a in ("-h", "--help") for a in sys.argv[1:]):
    print(__doc__.strip())
    raise SystemExit(0)

import gzip
import hashlib
import json
import os
import re
import subprocess
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
STATE_DIR = ROOT / ".preview"
LOCK_FILE = STATE_DIR / "lock"
SERVER_FILE = STATE_DIR / "server.json"
LOG_FILE = STATE_DIR / "server.log"
BORROWED_FILE = STATE_DIR / "borrowed.json"
DEFAULT_PORT = 8090
PROOF_SECONDS = 30
HOME_MARKER = 'class="site-links"'

# What the build runs under: it reads the main checkout's art folders (and local_data files) in place by
# rebasing the path constants run.py / build_site.py hold, instead of through links.
BUILD_BOOT = r"""
import os, sys
from pathlib import Path
main, names = Path(sys.argv[1]), set(sys.argv[2:])
sys.path.insert(0, os.getcwd())
import run, build_site
here = Path(run._HERE)
for mod in (run, build_site):
    for key, value in list(vars(mod).items()):
        if isinstance(value, Path) and not value.exists():
            try:
                rel = value.relative_to(here)
            except ValueError:
                continue
            if rel.parts and rel.parts[0] in names and (main / rel).exists():
                setattr(mod, key, main / rel)
_repo_url = build_site.repo_url
def repo_url(p):
    try:
        return _repo_url(p)
    except ValueError:
        return "/" + Path(p).relative_to(main).as_posix()
build_site.repo_url = repo_url
sys.argv = ["build_site.py"]
build_site.main()
"""


class PreviewError(Exception):
    pass


# ---- the operating system, behind one seam so the decisions can be tested with fakes ----

class System:
    def listening_pids(self, port: int) -> list[int]:
        if sys.platform == "win32":
            cmd = ["netstat", "-ano", "-p", "TCP"]
        else:
            cmd = ["lsof", "-ti", f"tcp:{port}", "-sTCP:LISTEN"]
        try:
            out = subprocess.run(cmd, capture_output=True, text=True, timeout=30).stdout
        except (OSError, subprocess.SubprocessError):
            return []
        pids = []
        for line in out.splitlines():
            if sys.platform == "win32":
                p = line.split()
                if len(p) >= 5 and p[0] == "TCP" and p[3] == "LISTENING" and p[1].endswith(f":{port}"):
                    pids.append(int(p[4]))
            elif line.strip().isdigit():
                pids.append(int(line.strip()))
        return sorted(set(pids))

    def proc_info(self, pid: int):
        """(create time, command line) of a live process, else None."""
        if sys.platform == "win32":
            query = (f'$p = Get-CimInstance Win32_Process -Filter "ProcessId={int(pid)}"; if ($p) '
                     '{ $p.CreationDate.ToUniversalTime().ToString("o") + "|" + $p.CommandLine }')
            try:
                out = subprocess.run(["powershell", "-NoProfile", "-Command", query],
                                     capture_output=True, text=True, timeout=30).stdout.strip()
            except (OSError, subprocess.SubprocessError):
                return None
            created, sep, cmdline = out.partition("|")
            return (created, cmdline) if sep else None
        try:
            stat = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()
            cmd = Path(f"/proc/{pid}/cmdline").read_bytes().decode(errors="replace").replace("\0", " ").strip()
        except OSError:
            return None
        return stat[19], cmd

    def kill(self, pid: int) -> None:
        if sys.platform == "win32":
            subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True)
        else:
            subprocess.run(["kill", "-9", str(pid)], capture_output=True)


# ---- who owns the port ----

def is_recorded(system, record: dict | None, pid: int) -> bool:
    """True when `pid` is the process the record names: same pid and the same create time (a reused pid
    has a different one)."""
    if not record or record.get("pid") != pid:
        return False
    info = system.proc_info(pid)
    return bool(info) and info[0] == record.get("create_time")


def decide(system, port: int, record: dict | None) -> dict:
    """What to do about the port: {"stop": [pids to stop first], "refuse": (pid, cmdline) | None}.
    A listener that is not the recorded process is refused; a live recorded server on another port is stopped."""
    stop = []
    for pid in system.listening_pids(port):
        if is_recorded(system, record, pid):
            stop.append(pid)
            continue
        info = system.proc_info(pid)
        return {"stop": [], "refuse": (pid, info[1] if info else "(command line unreadable)")}
    if record and record.get("port") != port and is_recorded(system, record, record.get("pid")):
        stop.append(record["pid"])
    return {"stop": stop, "refuse": None}


# ---- proof that the server serves the build ----

HASHED_REF = {"app": re.compile(r"\bapp\.[0-9a-f]{10}\.js"), "dashboard": re.compile(r"\bdashboard\.[0-9a-f]{10}\.css")}
_PLAIN = {"app": "app.js", "dashboard": "dashboard.css"}


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def prove(page: bytes, fetch, dist: Path, manifest: dict, path: str, marker_ok=None) -> tuple[list[str], str]:
    """Check a fetched page against the build. `fetch(url_path)` returns (status, bytes). Returns
    (problems, the app.js name served); no problems means verified."""
    problems = []
    text = page.decode("utf-8", "replace")
    if path == "/" or not path.startswith("/u/"):
        if HOME_MARKER not in text:
            problems.append(f"{path}: the page lacks the marker {HOME_MARKER} (not the site's index?)")
    elif marker_ok is not None and not marker_ok():
        problems.append(f"{path}: the profile's data is not served")
    served_app = ""
    for kind, rx in HASHED_REF.items():
        built = manifest.get(_PLAIN[kind])
        names = sorted(set(rx.findall(text)))
        if not built:
            problems.append(f"dist/asset-manifest.json has no {_PLAIN[kind]}")
            continue
        if not names:
            problems.append(f"the page names no {kind}.<hash> file (build wrote {built})")
            continue
        if kind == "app":
            served_app = names[0]
        for name in names:
            if name != built:
                problems.append(f"page names {name} but the build wrote {built}")
                continue
            status, body = fetch("/" + name)
            disk = dist / built
            want = sha256(disk.read_bytes()) if disk.is_file() else "(missing from dist/)"
            got = sha256(body) if status == 200 else f"(HTTP {status})"
            if got != want:
                problems.append(f"/{name}: served sha256 {got} != dist/{built} sha256 {want}")
    return problems, served_app


# ---- state files ----

def read_json(path: Path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


class Lock:
    """One preview.py at a time per checkout. A lock whose process is gone (or reused) is taken over."""

    def __init__(self, system, path: Path = LOCK_FILE):
        self.system, self.path = system, path

    def __enter__(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        for _ in range(2):
            try:
                fd = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            except FileExistsError:
                held = read_json(self.path) or {}
                if is_recorded(self.system, held, held.get("pid")):
                    raise PreviewError(f"another tools/preview.py is running here (pid {held['pid']})")
                self.path.unlink(missing_ok=True)   # its owner died
                continue
            info = self.system.proc_info(os.getpid())
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump({"pid": os.getpid(), "create_time": info[0] if info else None}, f)
            return self
        raise PreviewError(f"could not take {self.path}")

    def __exit__(self, *exc):
        self.path.unlink(missing_ok=True)


# ---- the ignored inputs, borrowed from the main checkout ----

def borrowed_names(main: Path):
    """(data files, art folders) the build borrows from the main checkout, by deploy.py's own rules."""
    sys.path.insert(0, str(ROOT / "tools"))
    import deploy
    candidates = sorted(set(deploy._borrowed_candidates(main)))
    files = [n for n in candidates if "/" not in n and n.endswith(".json") and (main / n).is_file()]
    art = [n for n in candidates if n in deploy.BAKED_ART_DIRS and (main / n).is_dir()]
    return files, art


def sync_inputs(main: Path, root: Path, files: list[str], record_file: Path = BORROWED_FILE) -> list[str]:
    """Copy the data files and game_builds/ into root when missing, and refresh a copy this tool made once
    the main checkout's file changes. A file that differs and is not this tool's copy is left alone."""
    recorded = read_json(record_file) or {}
    pairs = [(n, main / n, root / n) for n in files]
    builds = main / "game_builds"
    if builds.is_dir():
        pairs += [(f"game_builds/{p.name}", p, root / "game_builds" / p.name) for p in sorted(builds.glob("*.json"))]
    notes = []
    for key, src, dst in pairs:
        want = sha256(src.read_bytes())
        if not dst.exists() or (sha256(dst.read_bytes()) == recorded.get(key) and want != recorded.get(key)):
            dst.parent.mkdir(parents=True, exist_ok=True)
            dst.write_bytes(src.read_bytes())
            recorded[key] = want
            notes.append(key)
        elif sha256(dst.read_bytes()) != want and sha256(dst.read_bytes()) != recorded.get(key):
            print(f"note: {key} here differs from the main checkout's; using this checkout's own")
    record_file.parent.mkdir(parents=True, exist_ok=True)
    record_file.write_text(json.dumps(recorded, indent=1), encoding="utf-8")
    return notes


# ---- running things ----

def venv_python(main: Path) -> str:
    py = main / "infra" / ".venv" / ("Scripts" if os.name == "nt" else "bin") / ("python.exe" if os.name == "nt" else "python")
    return str(py) if py.is_file() else sys.executable


def build(python: str, main: Path, art: list[str]) -> None:
    print("preview: building (build_site.py)...", flush=True)
    r = subprocess.run([python, "-c", BUILD_BOOT, str(main), "local_data", *art], cwd=ROOT, stdin=subprocess.DEVNULL)
    if r.returncode:
        raise PreviewError(f"build_site.py failed (exit {r.returncode})")


def fetcher(base: str):
    def fetch(url_path: str):
        try:
            with urllib.request.urlopen(base + url_path, timeout=10) as r:
                return r.status, r.read()
        except urllib.error.HTTPError as e:
            return e.code, b""
    return fetch


def start_server(python: str, main: Path, port: int, env: dict) -> subprocess.Popen:
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    log = open(LOG_FILE, "wb")
    kwargs = {}
    if os.name == "nt":
        kwargs["creationflags"] = 0x00000008 | 0x00000200   # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
    else:
        kwargs["start_new_session"] = True
    cmd = [python, str(ROOT / "tools" / "serve_site.py"), "--port", str(port), "--fallback-root", str(main)]
    return subprocess.Popen(cmd, cwd=ROOT, env=env, stdin=subprocess.DEVNULL, stdout=log, stderr=log,
                            close_fds=True, **kwargs)


def wait_for_listener(system, proc, port: int, seconds: float) -> int:
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if proc.poll() is not None:
            tail = LOG_FILE.read_text(encoding="utf-8", errors="replace")[-800:] if LOG_FILE.exists() else ""
            raise PreviewError(f"the server exited ({proc.returncode}) before listening; {LOG_FILE}:\n{tail}")
        pids = system.listening_pids(port)
        if pids:
            return pids[0]
        time.sleep(0.5)
    raise PreviewError(f"nothing listened on port {port} within {seconds:.0f} s; see {LOG_FILE}")


def stop_pids(system, pids, port: int) -> None:
    for pid in pids:
        print(f"preview: stopping our server (pid {pid})")
        system.kill(pid)
    end = time.monotonic() + 10
    while port and system.listening_pids(port) and time.monotonic() < end:
        time.sleep(0.3)


def parse(argv: list[str]) -> dict:
    out = {"port": DEFAULT_PORT, "path": "/", "stop": False}
    it = iter(argv)
    for a in it:
        if a == "--stop":
            out["stop"] = True
        elif a in ("--port", "--path"):
            v = next(it, None)
            if v is None:
                raise PreviewError(f"{a} needs a value")
            out[a[2:]] = int(v) if a == "--port" else v
        else:
            raise PreviewError(f"unknown option {a} (see --help)")
    if not out["path"].startswith("/"):
        raise PreviewError("--path must start with /")
    return out


def run(argv: list[str], system=None) -> int:
    system = system or System()
    opts = parse(argv)
    port, path = opts["port"], opts["path"]
    with Lock(system):
        record = read_json(SERVER_FILE)
        if opts["stop"]:
            if not record:
                print("preview: no server recorded here; nothing to stop")
            elif is_recorded(system, record, record.get("pid")):
                stop_pids(system, [record["pid"]], record.get("port") or 0)
                print(f"preview: stopped the server on port {record.get('port')}")
            else:
                print("preview: the recorded server is already gone; nothing stopped")
            SERVER_FILE.unlink(missing_ok=True)
            return 0

        sys.path.insert(0, str(ROOT / "tools"))
        import deploy
        main = deploy.main_checkout()
        decision = decide(system, port, record)
        if decision["refuse"]:
            pid, cmdline = decision["refuse"]
            print(f"preview: port {port} is held by pid {pid}: {cmdline}\n"
                  "preview: not ours; not touching it. Use another --port.", file=sys.stderr)
            return 1

        python = venv_python(main)
        files, art = borrowed_names(main) if main != ROOT else ([], [])
        if main != ROOT:
            copied = sync_inputs(main, ROOT, files)
            print(f"preview: inputs from {main}: copied {len(copied)} file(s); art read in place: {', '.join(art)}")
        build(python, main, art if main != ROOT else [])

        manifest = read_json(ROOT / "dist" / "asset-manifest.json")
        if not manifest or "app.js" not in manifest:
            raise PreviewError("dist/asset-manifest.json is missing or has no app.js after the build")

        if decision["stop"]:
            stop_pids(system, decision["stop"], port if record and record.get("port") == port else 0)
            # a restart: the old process must be gone from the port before the new one binds it
            end = time.monotonic() + 10
            while system.listening_pids(port) and time.monotonic() < end:
                time.sleep(0.3)
            SERVER_FILE.unlink(missing_ok=True)

        env = dict(os.environ)
        if main != ROOT and not env.get("SMS_LOCAL_USERS") and not (ROOT / "local_data" / "users").is_dir():
            env["SMS_LOCAL_USERS"] = str(main / "local_data" / "users")
        proc = start_server(python, main, port, env)
        pid = wait_for_listener(system, proc, port, 120)
        info = system.proc_info(pid) or (None, "")
        STATE_DIR.mkdir(parents=True, exist_ok=True)
        SERVER_FILE.write_text(json.dumps({"pid": pid, "port": port, "create_time": info[0], "cmdline": info[1]}),
                               encoding="utf-8")

        base = f"http://127.0.0.1:{port}"
        fetch = fetcher(base)
        slug = path[len("/u/"):].split("/")[0] if path.startswith("/u/") else None
        deadline = time.monotonic() + PROOF_SECONDS
        page = None
        while time.monotonic() < deadline:
            try:
                status, body = fetch(path)
            except (OSError, urllib.error.URLError):
                status, body = 0, b""
            if status == 200:
                page = body
                break
            time.sleep(0.5)
        if page is None:
            raise PreviewError(f"{base}{path} did not answer 200 within {PROOF_SECONDS} s; see {LOG_FILE}")

        def marker_ok():
            status, body = fetch(f"/users/{slug}.json.gz")
            if status != 200:
                return False
            try:
                json.loads(gzip.decompress(body))
            except (OSError, ValueError):
                return False
            return True

        problems, served = prove(page, fetch, ROOT / "dist", manifest, path, marker_ok)
        if problems:
            print("preview: the server does NOT serve the fresh build (left running):", file=sys.stderr)
            for p in problems:
                print(f"  {p}", file=sys.stderr)
            return 1
        print(f"preview: {base}{path} (serving {served}, verified)")
        return 0


def main() -> int:
    try:
        return run(sys.argv[1:])
    except PreviewError as e:
        print(f"preview: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
