"""
tools/serve_site.py — Local dev server emulating the S3 + CloudFront setup.

stdlib-only (http.server), so no extra install is needed to preview the
built site. Routing mirrors what CloudFront will be configured to do against
the site bucket:

    /, /u/<anything>, /<page>, /whats-new/<post>
                         -> index.html, built fresh (client-side router)
    /page-<page>.html    -> site/pages/<page>.html      (read live, so edits
                            show on refresh; What's new with site/whats-new/'s posts)
    /home-intro.html     -> site/home-intro.html
    /users/<name>        -> local_data/users/<name>     (gzip'd profile summaries,
                                                         index, site stats)
    /users/<slug>/<month> -> local_data/users/<slug>/<month>  (a profile's runs, by month)
    /users/_uploads/<id> -> local_data/users/_uploads/<id>  (upload results)
    /card_final/...      -> card_final/...              (game art, repo root)
    /card_portraits/...  -> card_portraits/...
    /node_icons/...      -> node_icons/...
    /relic_images/...    -> relic_images/...
    /potion_images/...   -> potion_images/...
    /ui_icons/...        -> ui_icons/...
    /thumbs/...          -> thumbs/...                  (icon-size copies of the art)
    everything else      -> dist/...   (/ -> dist/index.html)

    /auth/login, /auth/callback, /auth/me, POST /auth/logout
                         -> the ingest Lambda's Steam sign-in (session.py), with a
                            key made up per server start; Steam's check is real
    POST /auth/upload    -> session.py, then the Lambda's authorize(), storing
                            into local_data/; the upload URL it hands out is
                            this server's own:
    POST /api/ingest/mod -> the same for the game mod: authorize_mod()
                            (stands in for the mod function's /mod)
    POST /api/ingest/mod/runs -> mod_runs(), the runs a profile has, which the
                            mod asks before backfilling (the Function
                            function's /mod/runs)
    POST /api/raw-upload -> stands in for the presigned S3 POST: stores the
                            file under local_data/raw/ and processes it on
                            the spot (stands in for the S3 event)

A missing /users/<name> answers 403, not 404 — that's what S3 (behind
CloudFront with Origin Access Control) returns for a key that doesn't exist,
and boot.js needs to tell "no data yet" apart from a real network failure.

Only one dev server is ever needed, so starting this again on the same port
replaces an earlier one -- see "One dev server per port" below.

Usage:
    python tools/serve_site.py
    python tools/serve_site.py --port 8080
    python tools/serve_site.py --port 0 --port-file p.txt   # a free port, written to p.txt (browser checks)
    python tools/serve_site.py --fallback-root <main checkout>   # art folders missing here come from there

--fallback-root serves a request for an ignored art folder (card_final/, thumbs/, ...) that has no file under
this checkout from the same path under that folder; code and dist/ are never read from it. Profiles come from
$SMS_LOCAL_USERS (default local_data/users). Every HTML response is Cache-Control: no-store; hashed assets
stay immutable. By default a start takes the port over from an earlier serve_site.py on it; --no-takeover
makes a held port a bind failure instead (what tools/preview.py passes, so it never kills a server it does not own).
tools/preview.py builds, starts this server and checks it serves the fresh build.
"""

import email.parser
import hashlib
import json
import os
import subprocess
import re
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote, urlsplit

_REPO_ROOT = Path(__file__).resolve().parent.parent
# The ingest Lambda's handler (and the run.py it imports), so /auth/upload
# runs exactly the code that's deployed.
sys.path[:0] = [str(_REPO_ROOT), str(_REPO_ROOT / "infra" / "lambda" / "ingest")]
import handler as ingest_handler  # noqa: E402
import session  # noqa: E402
# Sessions here are signed with a key that lives only as long as this server.
os.environ["SESSION_SECRET"] = os.urandom(32).hex()
for _name in ("GAMMA_ORIGIN", "ALLOWED_STEAM_IDS"):
    os.environ.pop(_name, None)
import build_site  # noqa: E402
_DIST = _REPO_ROOT / "dist"
# SMS_LOCAL_USERS points the preview at another folder's profiles: a deploy's export has none of its own
# (tools/deploy.py's pop-up check serves the export's build with the main checkout's local profiles).
_USERS_DIR = Path(os.environ.get("SMS_LOCAL_USERS") or _REPO_ROOT / "local_data" / "users")
_DATA_DIR = _USERS_DIR.parent

# Raw keys handed out by /auth/upload and not yet used, with the size each may
# be: what the presigned POST's signature pins down on real S3.
_issued_keys: dict[str, int] = {}
_issued_lock = threading.Lock()
_index_lock = threading.Lock()

# Committed game-art folders, served straight from the repo root — these
# mirror the root-absolute paths the real site bucket serves them at.
_ART_DIRS = {"card_final", "card_portraits", "node_icons", "relic_images", "potion_images",
             "event_images", "ui_icons", "thumbs", "encounter_art", "game_art"}

# Art folders git tracks: always read from this checkout, never from the fallback root
# (tools/test_preview.py checks this equals deploy.COMMITTED_ART_DIRS).
_TRACKED_ART_DIRS = {"encounter_art"}
# --fallback-root: another checkout whose ignored art folders stand in for the ones missing here.
_FALLBACK_ROOT: Path | None = None

_CONTENT_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".css":  "text/css; charset=utf-8",
    ".js":   "text/javascript; charset=utf-8",
    ".json": "application/json",
    ".webp": "image/webp",
    ".png":  "image/png",
    ".ttf":  "font/ttf",
    ".woff2": "font/woff2",
    ".gz":   "application/gzip",
}


_MONTH_PATH = re.compile(r"/users/[^/]+/\d{4}-\d{2}\.json\.gz")
_ETAGS: dict[tuple, str] = {}   # (path, mtime_ns, size) -> ETag of a month file


def _content_type(path: Path) -> str:
    return _CONTENT_TYPES.get(path.suffix.lower(), "application/octet-stream")


def _safe_join(root: Path, parts: list[str]) -> Path | None:
    """Join URL path segments onto root, refusing to let them escape it."""
    candidate = root
    for part in parts:
        if part in ("", ".", ".."):
            continue
        candidate = candidate / part
    # Compare lexically, not through resolve(): a worktree links the ignored art folders in
    # as junctions, and resolving them would put every art file outside the root (404).
    norm_root = os.path.normpath(os.path.abspath(root))
    norm_candidate = os.path.normpath(os.path.abspath(candidate))
    if norm_candidate != norm_root and not norm_candidate.startswith(norm_root + os.sep):
        return None
    return Path(norm_candidate)


def _presign(key, max_bytes, expires):
    """Stands in for the store's presign_post: an upload URL on this server."""
    with _issued_lock:
        _issued_keys[key] = max_bytes
    return {"url": "/api/raw-upload", "fields": {"key": key, "Content-Type": "application/gzip"}}


class Handler(BaseHTTPRequestHandler):
    def do_HEAD(self):
        # The page asks for a month file's ETag this way. The GET's status and headers, no body.
        if urlsplit(self.path).path.startswith("/auth/"):
            self.send_error(405)
            return
        self.do_GET()

    def do_GET(self):
        url_path = unquote(urlsplit(self.path).path)
        parts = [p for p in url_path.split("/") if p]

        if url_path.startswith("/auth/"):
            self._auth("GET")
            return

        # The SPA shell, built per request so a new site/pages/ file shows up
        # in the site bar without a rebuild.
        if (not parts or parts == ["index.html"] or parts[0] == "u"
                or (len(parts) == 1 and (build_site.PAGES_DIR / f"{parts[0]}.html").is_file())
                or (len(parts) == 2 and parts[0] == build_site.POSTS_PAGE)):
            with _index_lock:
                # build_site caches dist/asset-manifest.json at first use; read it afresh so a rebuild
                # shows without restarting the server.
                build_site.HASHED.clear()
                body = build_site.build_index_html().encode("utf-8")
            self._send_body(body, _CONTENT_TYPES[".html"])
            return

        # Hand-written page bodies, read from site/ rather than dist/.
        if url_path == "/home-intro.html":
            self._serve_file(build_site.HOME_INTRO)
            return
        if len(parts) == 1 and parts[0].startswith("page-") and parts[0].endswith(".html"):
            page = _safe_join(build_site.PAGES_DIR, [parts[0][len("page-"):]])
            if page is None or not page.is_file():
                self.send_error(404)
                return
            self._send_body(build_site.page_body(page.stem, page).encode("utf-8"), _CONTENT_TYPES[".html"])
            return

        # /users/<name> -> a gzip'd per-user data blob; 403 if it's not there,
        # same as S3-via-OAC would answer for a missing key.
        if parts and parts[0] == "users":
            if len(parts) not in (2, 3) or not parts[-1].endswith(".json.gz"):
                self.send_error(403)
                return
            user_path = _safe_join(_USERS_DIR, parts[1:])
            if user_path is None or not user_path.is_file():
                self.send_error(403)
                return
            self._serve_file(user_path, content_type="application/json", content_encoding="gzip")
            return

        # Game-art folders, served from the repo root (not dist/ — build_site.py never
        # copies these in). A file missing there comes from the same path under
        # --fallback-root, for the ignored folders only (a worktree reads the main
        # checkout's art by path instead of through junctions).
        if parts and parts[0] in _ART_DIRS:
            target = _safe_join(_REPO_ROOT, parts)
            if (_FALLBACK_ROOT and parts[0] not in _TRACKED_ART_DIRS
                    and (target is None or not target.is_file())):
                target = _safe_join(_FALLBACK_ROOT, parts)
            self._serve_file(target)
            return

        # Everything else comes from dist/.
        self._serve_file(_safe_join(_DIST, parts))

    def do_POST(self):
        path = urlsplit(self.path).path
        if path.startswith("/auth/"):
            self._auth("POST")
        elif path == "/api/ingest/mod":
            self._authorize_mod()
        elif path == "/api/ingest/mod/runs":
            self._mod_runs()
        elif path == "/api/raw-upload":
            self._raw_upload()
        else:
            self.send_error(404)

    def _auth(self, method: str):
        # session.handle, as CloudFront sends /auth/* to the Lambda. The site's origin is whichever
        # local name the browser used. Feedback and What's new reactions live in DynamoDB and
        # aren't served here.
        split = urlsplit(self.path)
        host = self.headers.get("Host", "")
        if split.path.rstrip("/") in ("/auth/feedback", "/auth/reactions") or not re.fullmatch(r"(localhost|127\.0\.0\.1):\d+", host):
            self.send_error(404)
            return
        os.environ["SITE_ORIGIN"] = f"http://{host}"
        length = int(self.headers.get("Content-Length") or 0)
        if length:
            self.rfile.read(length)
        event = {"rawPath": split.path, "rawQueryString": split.query,
                 "cookies": [c.strip() for c in self.headers.get("Cookie", "").split(";") if c.strip()],
                 "headers": {k.lower(): v for k, v in self.headers.items()},
                 "requestContext": {"http": {"method": method, "sourceIp": self.client_address[0]}}}
        response = session.handle(event, upload=self._upload)
        body = response.get("body", "").encode()
        self.send_response(response["statusCode"])
        for name, value in response.get("headers", {}).items():
            self.send_header(name, value)
        for cookie in response.get("cookies", []):
            self.send_header("Set-Cookie", cookie)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _upload(self, event, steam_id):
        # The real ingest Lambda's authorize(), writing into local_data/ instead of S3.
        try:
            result = ingest_handler.authorize(steam_id, self.client_address[0],
                                              ingest_handler.DirStore(_DATA_DIR), _presign)
        except ingest_handler.IngestError as e:
            return {"statusCode": e.status, "headers": {"content-type": "application/json"},
                    "body": json.dumps({"error": e.code, "message": e.message})}
        return {"statusCode": 200, "headers": {"content-type": "application/json"}, "body": json.dumps(result)}

    def _authorize_mod(self):
        # The same for the mod's door: the real authorize_mod(). The Steam
        # ticket check is real too, so it needs $STEAM_API_KEY and a ticket
        # from a running Steam client.
        length = int(self.headers.get("Content-Length") or 0)
        body = ingest_handler._mod_body({"body": self.rfile.read(length).decode("utf-8", "replace")})
        try:
            result = ingest_handler.authorize_mod(body, ingest_handler.DirStore(_DATA_DIR), _presign)
        except ingest_handler.IngestError as e:
            self._send_json(e.status, {"error": e.code, "message": e.message})
            return
        self._send_json(200, result)

    def _mod_runs(self):
        # mod_runs(), checked the same way as _authorize_mod().
        length = int(self.headers.get("Content-Length") or 0)
        body = ingest_handler._mod_body({"body": self.rfile.read(length).decode("utf-8", "replace")})
        try:
            result = ingest_handler.mod_runs(body, ingest_handler.DirStore(_DATA_DIR))
        except ingest_handler.IngestError as e:
            self._send_json(e.status, {"error": e.code, "message": e.message})
            return
        self._send_json(200, result)

    def _raw_upload(self):
        # Stands in for S3: a multipart form POST whose "key" field must be
        # one /auth/upload handed out, and whose "file" is capped at the same
        # size. Then the S3 event's processing, run right here.
        length = int(self.headers.get("Content-Length") or 0)
        if length > ingest_handler.UPLOAD_MAX_BYTES + 64 * 1024:
            self.send_error(400, "EntityTooLarge")
            return
        head = f"Content-Type: {self.headers.get('Content-Type', '')}\r\n\r\n".encode()
        form = email.parser.BytesParser().parsebytes(head + self.rfile.read(length))
        fields = {part.get_param("name", header="content-disposition"): part.get_payload(decode=True)
                  for part in form.get_payload()} if form.is_multipart() else {}
        key = (fields.get("key") or b"").decode()
        data = fields.get("file")
        with _issued_lock:
            max_bytes = _issued_keys.pop(key, None)
        if max_bytes is None or data is None:
            self.send_error(403, "AccessDenied")
            return
        if len(data) > max_bytes:
            self.send_error(400, "EntityTooLarge")
            return
        store = ingest_handler.DirStore(_DATA_DIR)
        store.put(key, data, {}, None)
        self.send_response(204)
        self.end_headers()
        try:
            ingest_handler.process_upload(key, store)
        except ingest_handler.IngestError as e:
            # The Lambda would retry; here it just stays in raw/ for a rebuild.
            print(f"processing {key} failed: {e.code}", file=sys.stderr)

    def _send_json(self, status: int, payload: dict):
        body = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _serve_file(self, file_path: Path | None, content_type: str | None = None,
                     content_encoding: str | None = None):
        if file_path is None or not file_path.is_file():
            self.send_error(404)
            return
        # A month file is served as the real bucket serves it: kept for a year, with an ETag, and a
        # 304 when the browser's copy still matches. The ETag is kept until the file changes, so a 304
        # reads nothing.
        etag = key = None
        if _MONTH_PATH.fullmatch(urlsplit(self.path).path):
            stat = file_path.stat()
            key = (file_path, stat.st_mtime_ns, stat.st_size)
            etag = _ETAGS.get(key)
            if etag and self.headers.get("If-None-Match") == etag:
                self._send_not_modified(etag)
                return
        body = file_path.read_bytes()
        if key and not etag:
            etag = _ETAGS[key] = f'"{hashlib.md5(body).hexdigest()}"'
            if self.headers.get("If-None-Match") == etag:
                self._send_not_modified(etag)
                return
        self._send_body(body, content_type or _content_type(file_path), content_encoding, etag)

    def _send_not_modified(self, etag: str):
        self.protocol_version = "HTTP/1.1"   # Chromium ignores an ETag on an HTTP/1.0 response
        self.send_response(304)
        self.send_header("ETag", etag)
        self.send_header("Cache-Control", "public, max-age=31536000")
        self.send_header("Connection", "close")
        self.end_headers()

    def _send_body(self, body: bytes, content_type: str, content_encoding: str | None = None,
                   etag: str | None = None):
        if etag:
            self.protocol_version = "HTTP/1.1"
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        # Text assets are the ones edited and reloaded while working on the site.
        # With no Cache-Control and no validator a browser falls back to
        # heuristic caching, so an ordinary refresh can keep serving the
        # previous dashboard.css or app.js however many times you rebuild --
        # which reads as "my change didn't take".
        #
        # Images deliberately keep the default: there are hundreds of them, they
        # change only when the art is re-baked, and re-fetching 200 thumbnails on
        # every navigation is the one thing that would make this server
        # noticeably slow to use.
        if re.search(r"\.[0-9a-f]{10}\.(js|css|json)$", urlsplit(self.path).path):
            # A content-hashed build file: the name changes when the content does.
            self.send_header("Cache-Control", "public, max-age=31536000, immutable")
        elif content_type.startswith("text/html"):
            # The index, router pages and page-*.html name the current hashed files: never cached.
            self.send_header("Cache-Control", "no-store")
        elif etag:
            self.send_header("Cache-Control", "public, max-age=31536000")
            self.send_header("ETag", etag)
            self.send_header("Connection", "close")
        elif content_type.startswith("text/") or "json" in content_type:
            self.send_header("Cache-Control", "no-store")
        if content_encoding:
            self.send_header("Content-Encoding", content_encoding)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def log_message(self, fmt, *args):
        sys.stderr.write(f"{self.address_string()} - {fmt % args}\n")


# ---------------------------------------------------------------------------
# One dev server per port
# ---------------------------------------------------------------------------
#
# http.server sets allow_reuse_address, and on Windows SO_REUSEADDR lets a
# second process bind an already-bound port instead of failing. So starting the
# server again while an older one is still up can leave BOTH listening, with
# requests going to whichever the OS happens to pick -- a "restart" that
# silently changed nothing, which is how a stale process ends up serving
# days-old responses (and a days-old build of /thumbs/).
#
# So a startup takes the port over. The target is whoever is LISTENING on the
# port, never "whoever mentions this script on their command line": the shell
# that ran the command and the venv's python.exe launcher both carry that same
# text, so matching on it kills the terminal or this very process with it.


class LocalHTTPServer(ThreadingHTTPServer):
    # On Windows this is what stops two servers sharing the port. Elsewhere the
    # flag is what lets a restart skip waiting out TIME_WAIT, and the silent
    # sharing problem doesn't exist, so leave the default alone.
    allow_reuse_address = sys.platform != "win32"
    # A page opens a burst of connections at once; with the default backlog of 5 several browsers loading
    # together got "connection refused" on some of their files (tools/check_popups.py hit it).
    request_queue_size = 128


def _listening_pids(port: int) -> list[int]:
    """PIDs holding a listening socket on this port."""
    if sys.platform == "win32":
        cmd = ["netstat", "-ano", "-p", "TCP"]
    else:
        cmd = ["lsof", "-ti", f"tcp:{port}", "-sTCP:LISTEN"]
    try:
        out = subprocess.run(cmd, capture_output=True, text=True, timeout=20).stdout
    except (OSError, subprocess.SubprocessError):
        return []
    pids = []
    for line in out.splitlines():
        if sys.platform == "win32":
            parts = line.split()
            if (len(parts) >= 5 and parts[0] == "TCP" and parts[3] == "LISTENING"
                    and parts[1].endswith(f":{port}")):
                pids.append(int(parts[4]))
        elif line.strip().isdigit():
            pids.append(int(line.strip()))
    return pids


def _command_lines(pids: list[int]) -> dict[int, str]:
    """pid -> command line, to check a port holder really is our server."""
    if sys.platform != "win32":
        lines = {}
        for pid in pids:
            try:
                raw = Path(f"/proc/{pid}/cmdline").read_bytes()
            except OSError:
                continue
            lines[pid] = raw.decode(errors="replace").replace("\x00", " ").strip()
        return lines
    query = 'Get-CimInstance Win32_Process | ForEach-Object { "$($_.ProcessId)|$($_.CommandLine)" }'
    try:
        out = subprocess.run(["powershell", "-NoProfile", "-Command", query],
                             capture_output=True, text=True, timeout=25).stdout
    except (OSError, subprocess.SubprocessError):
        return {}
    lines = {}
    for line in out.splitlines():
        pid, sep, cmdline = line.partition("|")
        if sep and pid.strip().isdigit():
            lines[int(pid.strip())] = cmdline
    return lines


def _take_port_over(port: int) -> bool:
    """Kill an earlier dev server listening on this port. True if one was."""
    holders = [p for p in _listening_pids(port) if p != os.getpid()]
    if not holders:
        return False
    command_lines = _command_lines(holders)
    ours = [p for p in holders if "serve_site.py" in command_lines.get(p, "")]
    if not ours:
        # Someone else's server on this port: leave it alone and let the bind
        # fail loudly rather than kill a process that isn't ours.
        return False
    shown = ", ".join(str(p) for p in ours)
    print(f"Taking port {port} over from {len(ours)} earlier dev server(s): {shown}")
    for pid in ours:
        if sys.platform == "win32":
            subprocess.run(["taskkill", "/PID", str(pid), "/F"], capture_output=True)
        else:
            subprocess.run(["kill", "-9", str(pid)], capture_output=True)
    return True


def _bind(port: int, retry_seconds: float):
    """Bind the port, giving a just-killed server a moment to let go of it."""
    deadline = time.monotonic() + retry_seconds
    while True:
        try:
            return LocalHTTPServer(("127.0.0.1", port), Handler)
        except OSError:
            if time.monotonic() >= deadline:
                raise
            time.sleep(0.15)


def main():
    args = sys.argv[1:]
    port = int(args[args.index("--port") + 1]) if "--port" in args else 8000
    # --port 0 lets the OS pick a free port: the server binds it itself (no gap for another process to take it,
    # which a "find a free port, release it, start on it" caller has) and reports it, on stdout and, with
    # --port-file PATH, in that file (what the browser checks read). Nothing is taken over for port 0.
    port_file = Path(args[args.index("--port-file") + 1]) if "--port-file" in args else None
    # The preview shows what a deploy of this checkout would: refuse art that isn't the
    # set tools/art_manifest.json pins (a stale or partial bake, or no art copied in).
    # With --fallback-root the art comes from that checkout (a worktree holds none of its own).
    global _FALLBACK_ROOT
    if "--fallback-root" in args:
        _FALLBACK_ROOT = Path(args[args.index("--fallback-root") + 1]).resolve()
        if not _FALLBACK_ROOT.is_dir():
            raise SystemExit(f"--fallback-root {_FALLBACK_ROOT} is not a folder")
    sys.path.insert(0, str(_REPO_ROOT / "tools"))
    import art_manifest
    art_manifest.require_match(_FALLBACK_ROOT or _REPO_ROOT, what="the preview")

    # --no-takeover: never kill the process holding the port; a taken port is a loud bind failure.
    killed = _take_port_over(port) if port and "--no-takeover" not in args else False
    try:
        server = _bind(port, 3.0 if killed else 0.0)
    except OSError as exc:
        print(f"Could not bind port {port}: {exc}\n"
              f"Something else is holding it. Check with:\n"
              f"  netstat -ano | findstr :{port}", file=sys.stderr)
        raise SystemExit(1)
    port = server.server_address[1]
    if port_file:
        tmp = port_file.with_name(port_file.name + ".tmp")
        tmp.write_text(str(port), encoding="utf-8")
        tmp.replace(port_file)   # whole or absent: a reader never sees half a number
    print(f"Serving dist/ at http://127.0.0.1:{port}/  (Ctrl+C to stop)", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
