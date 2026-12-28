"""
tools/preview_server.py -- start and stop the local preview (tools/serve_site.py) for the browser checks, and read
the local profile index. Every tools/check_*.py imports these; they live apart from the checks so a change to one
check script does not count as a change to all of them (see tools/ui_checks.py).
"""
import gzip
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def art_fallback_args():
    """['--fallback-root', main checkout] in a worktree that holds no art of its own (never links into the main
    checkout: the server reads its art folders by path, as tools/preview.py does); [] anywhere else."""
    if (ROOT / "card_final").is_dir():
        return []
    r = subprocess.run(["git", "-C", str(ROOT), "rev-parse", "--path-format=absolute", "--git-common-dir"],
                       capture_output=True, text=True)
    common = Path(r.stdout.strip()) if r.returncode == 0 and r.stdout.strip() else None
    main = common.parent if common and common.name == ".git" else None
    return ["--fallback-root", str(main)] if main and main != ROOT and (main / "card_final").is_dir() else []


def start_server(env=None):
    """Start tools/serve_site.py on a port it picks and binds itself (--port 0, read back from a port file), so
    checks running side by side never share or take over a port. Returns (process, base URL)."""
    portdir = tempfile.mkdtemp(prefix="smst-port-")
    portfile = Path(portdir) / "port"
    errlog = tempfile.TemporaryFile()   # a pipe nobody drains would stall the server on its request log
    proc = subprocess.Popen([sys.executable, str(ROOT / "tools" / "serve_site.py"), "--port", "0",
                             "--port-file", str(portfile), *art_fallback_args()],
                            cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=errlog)
    deadline = time.time() + 60
    base = None
    while time.time() < deadline:
        if proc.poll() is not None:
            sys.exit(f"check_popups: the preview server stopped at start: {(errlog.seek(0), errlog.read().decode(errors="replace"))[1][-600:]}")
        if base is None and portfile.exists():
            base = f"http://127.0.0.1:{int(portfile.read_text(encoding='utf-8'))}"
        if base:
            try:
                urllib.request.urlopen(base + "/", timeout=1).close()
                shutil.rmtree(portdir, ignore_errors=True)
                return proc, base
            except Exception:
                pass
        time.sleep(0.25)
    proc.terminate()
    sys.exit("check_popups: the preview server did not answer within 60 s")


def stop_server(proc):
    if proc and proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(10)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(10)


# The profiles the browser checks open unless --profile names another: picking "the first suitable one" let a
# data refresh change what they test.
POPUPS_PROFILE = "antonii"     # check_popups: needs a solo and a multiplayer run
OVERFLOW_PROFILE = "atkins"    # check_overflow and the checks built on it: need a linked multiplayer run too


def pinned_slug(slug):
    """`slug`, one of the pinned profiles; exits naming it when local data has no such profile."""
    if slug not in local_slugs():
        sys.exit(f"browser checks: the pinned profile '{slug}' is not in the local profile index; sync it, or pass --profile")
    return slug


def local_slugs():
    path = Path(os.environ.get("SMS_LOCAL_USERS") or ROOT / "local_data" / "users") / "_index.json.gz"
    try:
        return [p["slug"] for p in json.load(gzip.open(path))["players"]]
    except Exception as exc:
        sys.exit(f"check_popups: cannot read the local profile index {path}: {exc}")
