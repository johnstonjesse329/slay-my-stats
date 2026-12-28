"""
End-to-end check of the signed-in site upload path, on gamma only.

    infra\\.venv\\Scripts\\python.exe tools/upload_check.py --expect-commit <sha>

It does what the Upload page does, minus Steam's login: signs in with a short-lived cookie it mints
itself for a dedicated test Steam ID, asks POST /auth/upload for an upload slot, sends one fresh run to
S3 as gzip NDJSON, polls for the result file the processing writes, and reads the player's profile to
find the run there. Then it replays the same run (the server must say it already has it) and checks
that the refusals answer exactly as written (no cookie, wrong Origin).

Steps, in order (the positive path first, so a refusal never hides a broken upload):
  version    /build.json names the commit gamma serves; it must match --expect-commit.
  player     /users/uploadchecktest.json.gz -> 200: the test player exists. Nothing is uploaded when it does not.
  authorize  POST /auth/upload -> 200 with uploadId, url, fields; the url must be gamma's data bucket.
  send       POST to S3 (no site cookie goes there).
  result     poll /users/_uploads/<id>.json.gz: status done, added 1, a slug.
  profile    /users/<slug>.json.gz lists the run.
  replay     after the 60 s cooldown the same run again: added 0, duplicates >= 1.
  no cookie  POST /auth/upload without a cookie: 401 signed_out.
  bad origin POST /auth/upload with a cookie and another Origin: 403 forbidden.

Exit codes:
  0  proven: every step passed.
  1  failed: the site answered, and the answer was wrong.
  2  NOT PROVEN: it could not be judged (rate limited, timeout, network, version marker missing or
     different, config missing, host refused). Never read this as a pass.
  3  NOT PROVEN: the test player is missing on gamma (run --seed). Nothing was uploaded. Never a pass.

Config (infra/cdk.context.json, ignored, never edited by this tool; in a worktree the repo folder's copy is used):
  gammaSessionSecret        signs the cookie (already there for the gamma deploy).
  gammaUploadCheckSteamId   a dedicated 17-digit Steam ID for this check. Add it to gammaAllowedSteamIds
                            too (and deploy gamma), or the gamma gate and the upload function refuse it. The
                            deploy also tells gamma not to hold it to the per-address upload limit.

The test ID must be synthetic: every mode refuses an ID in the real individual account range (FIRST_REAL_ID and up). Ingest asks Steam for a
NEW player's name, which fails for it, so the player must exist first:

  --seed             (needs AWS credentials, profile sms-claude) create the test player on gamma as ingest would
                     for a returning player with no runs. Idempotent. Writes only ids/<id>.json.gz and
                     users/<slug>.json.gz; the public players index is not touched.
  --cleanup          list what would be deleted (dry run); --cleanup --yes deletes it, then puts the empty test
                     player back (as --seed does) so the next check finds it. Only objects that belong to the test
                     ID, the test slug or an upload id found under the test raw prefix are deleted.
  --remove-player    only with --cleanup: do not put the test player back.

The default run is HTTP only and needs no AWS credentials. What a check leaves on gamma: one raw object under
raw/ for the test ID, result files, month files and the profile, and an entry in the players index (ingest adds
it); --cleanup --remove-player --yes removes all of that, and --cleanup refuses if the stored ids/<id> record
names another slug or cannot be read. It leaves limits/steam/<id> in place. Stats the run added to the site totals are not reverted.

Not covered: prod (its sign-in secret is not available to agents; this tool refuses any other host), Steam's
own login, and the cookie-issuing step (/auth/callback). A minted cookie skips both.
Cookies, the signing key and the presigned fields are never printed; every message is redacted.
"""
from __future__ import annotations

import argparse
import gzip
import hashlib
import hmac
import json
import os
import re
import secrets
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
HOST = "gamma.slay-my-stats.com"
ORIGIN = "https://" + HOST
DATA_BUCKET = "slay-my-stats-gamma-data"  # tools/deploy.py DATA_BUCKETS["gamma"]
COOKIE_NAME = "__Host-gamma"
COOKIE_SECONDS = 300
COOLDOWN_WAIT = 63  # the per-Steam-ID cooldown is 60 s (handler.COOLDOWN_SECONDS)
POLL_DEADLINE = 150
PROFILE_DEADLINE = 90  # the profile rebuild can land after the result file
STEAM_ID_RE = re.compile(r"\d{17}")
SLUG_RE = re.compile(r"[a-z0-9]{1,32}(-[1-9][0-9]{0,5})?")
FIRST_REAL_ID = 76561197960265728  # secrets-ok: not an ID, a range bound. The first individual account ID: anything at or above it can be a real player
SYNTHETIC_MSG = ("the upload check needs a synthetic Steam ID (below the real account range), never a real player's; "
                 "change gammaUploadCheckSteamId")
COOKIE_SHAPE = re.compile(r"\d{17}\.\d{10}\.[a-f0-9]{64}")

OK, FAILED, NOT_PROVEN, PLAYER_MISSING = 0, 1, 2, 3

TEST_NAME = "Upload check (test)"
TEST_SLUG = "uploadchecktest"  # handler.slugify(TEST_NAME): slugs are a-z0-9 only (dashes are the "-2" suffix)


class Failed(Exception):
    """The site answered and the answer was wrong (exit 1)."""


class NotProven(Exception):
    """The check could not be judged (exit 2)."""


class PlayerMissing(Exception):
    """The test player is not on gamma (exit 3)."""


# ---- redaction ---------------------------------------------------------------

class Redactor:
    def __init__(self):
        self.secrets: set[str] = set()

    def add(self, *values):
        self.secrets |= {str(v) for v in values if v and len(str(v)) >= 6}

    def __call__(self, text) -> str:
        text = str(text)
        for s in sorted(self.secrets, key=len, reverse=True):
            text = text.replace(s, "[redacted]")
        text = COOKIE_SHAPE.sub("[redacted]", text)
        text = re.sub(r"(__Host-[A-Za-z-]+=)[^\s;,]+", r"\1[redacted]", text)
        return re.sub(r"([?&](?:X-Amz-[A-Za-z-]+|AWSAccessKeyId|Signature)=)[^&\s]+", r"\1[redacted]", text)


# ---- transport -----------------------------------------------------------------

class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def urllib_transport(method, url, headers, body, timeout):
    """(status, headers, body); 3xx and 4xx/5xx are answers, not errors; redirects are never followed."""
    req = urllib.request.Request(url, data=body, method=method, headers=headers)
    try:
        with urllib.request.build_opener(_NoRedirect()).open(req, timeout=timeout) as r:
            return r.status, {k.lower(): v for k, v in r.headers.items()}, r.read()
    except urllib.error.HTTPError as e:
        return e.code, {k.lower(): v for k, v in e.headers.items()}, e.read()


def s3_host_ok(url: str, bucket: str = DATA_BUCKET) -> bool:
    """Whether a presigned POST url is the gamma data bucket (virtual-hosted or path style)."""
    parts = urllib.parse.urlsplit(url)
    if parts.scheme != "https" or parts.username or parts.password or parts.port not in (None, 443):
        return False
    host = (parts.hostname or "").lower()
    if re.fullmatch(re.escape(bucket) + r"\.s3(\.[a-z0-9-]+)?\.amazonaws\.com", host):
        return True
    return bool(re.fullmatch(r"s3(\.[a-z0-9-]+)?\.amazonaws\.com", host)
                and parts.path.strip("/").split("/")[0] == bucket)


class Client:
    """Every request this tool can make: gamma's own host, and one POST to gamma's data bucket."""

    def __init__(self, host: str, transport=urllib_transport, timeout: int = 30):
        if host != HOST:
            raise NotProven(f"refused: this check only runs against {HOST}, not {host!r}")
        self.transport, self.timeout = transport, timeout

    def site(self, method, path, headers=None, body=None):
        if not path.startswith("/"):
            raise ValueError("path")
        return self.transport(method, ORIGIN + path, dict(headers or {}), body, self.timeout)

    def s3_post(self, url, content_type, body):
        if not s3_host_ok(url):
            raise NotProven("refused: the upload URL is not gamma's data bucket; nothing was sent")
        # Only a content type: the site cookie never goes to S3.
        return self.transport("POST", url, {"Content-Type": content_type}, body, self.timeout)


# ---- config, cookie, run -------------------------------------------------------

def find_context(explicit: str | None = None) -> Path:
    if explicit:
        return Path(explicit)
    here = Path(__file__).resolve().parent.parent
    candidates = [here / "infra" / "cdk.context.json"]
    try:  # a worktree: the repo folder next to .git's common dir holds the ignored files
        common = subprocess.run(["git", "-C", str(here), "rev-parse", "--git-common-dir"], capture_output=True,
                                text=True, check=True).stdout.strip()
        candidates.append(Path(common).resolve().parent / "infra" / "cdk.context.json")
    except (OSError, subprocess.CalledProcessError):
        pass
    return next((c for c in candidates if c.exists()), candidates[0])


def load_config(path: Path) -> tuple[str, str]:
    """(steam id, session secret), or NotProven naming what is missing (never the values)."""
    try:
        config = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise NotProven(f"config missing or unreadable: {path.name} (set --config or create infra/cdk.context.json)")
    steam = config.get("gammaUploadCheckSteamId")
    if not isinstance(steam, str) or not STEAM_ID_RE.fullmatch(steam):
        raise NotProven('config missing: "gammaUploadCheckSteamId" (a dedicated 17-digit Steam ID for this check; '
                        'add it to "gammaAllowedSteamIds" too)')
    if int(steam) >= FIRST_REAL_ID:
        raise NotProven("refused: " + SYNTHETIC_MSG)
    secret = config.get("gammaSessionSecret")
    if not isinstance(secret, str) or not secret:
        raise NotProven('config missing: "gammaSessionSecret"')
    allowed = config.get("gammaAllowedSteamIds")
    if isinstance(allowed, list) and steam not in allowed:
        raise NotProven('"gammaUploadCheckSteamId" is not in "gammaAllowedSteamIds": gamma would refuse it')
    return steam, secret


def mint_cookie(steam: str, secret: str, now: float) -> str:
    payload = f"{steam}.{int(now) + COOKIE_SECONDS}"
    return payload + "." + hmac.new(secret.encode(), payload.encode(), hashlib.sha256).hexdigest()


def make_run(start_time: int) -> dict:
    """The smallest run the parser accepts (infra/tests/test_ingest.py minimal_run), unique by start time and seed."""
    return {"start_time": start_time, "run_time": 1200, "ascension": 3, "win": True,
            "was_abandoned": False, "killed_by_encounter": "NONE.NONE", "seed": "UC" + secrets.token_hex(4).upper(),
            "build_id": "v0.99.1", "game_mode": "standard",
            "players": [{"character": "CHARACTER.IRONCLAD", "deck": [], "relics": []}],
            "map_point_history": [[{}, {}, {}]]}


def multipart(fields: dict, filename: str, data: bytes, content_type: str) -> tuple[str, bytes]:
    boundary = "----uploadcheck" + uuid.uuid4().hex
    out = b""
    for k, v in fields.items():
        out += (f'--{boundary}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n').encode()
    out += (f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="{filename}"\r\n'
            f"Content-Type: {content_type}\r\n\r\n").encode() + data + f"\r\n--{boundary}--\r\n".encode()  # file last
    return f"multipart/form-data; boundary={boundary}", out


def json_body(body: bytes):
    if body[:2] == b"\x1f\x8b":
        body = gzip.decompress(body)
    return json.loads(body)


# ---- seed and cleanup (the only code that touches AWS; both gamma's data bucket only) ----------------

class Refused(Exception):
    """A write or delete outside the test player's own objects, or a bucket other than gamma's (exit 2)."""


def load_handler():
    """The ingest handler's own key and record helpers, so the shapes cannot drift."""
    for p in (REPO, REPO / "infra" / "lambda" / "ingest"):
        if str(p) not in sys.path:
            sys.path.insert(0, str(p))
    import handler
    return handler


def open_store(bucket: str = DATA_BUCKET):
    if bucket != DATA_BUCKET:
        raise Refused(f"refused: only {DATA_BUCKET} may be touched, not {bucket!r}")
    return load_handler().S3Store(bucket)


def upload_ids(h, store, steam: str) -> list[str]:
    """Upload ids of the objects under the test raw prefix."""
    ids = []
    for key in store.list(f"raw/{steam}/"):
        m = h.RAW_KEY_RE.match(key)
        if m and m.group(1) == steam:
            ids.append(m.group(3))
    return sorted(set(ids))


def in_scope(h, key: str, steam: str, slug: str, ids) -> bool:
    """Whether a key belongs to the test player: its Steam ID, its slug, or an upload id found under its raw prefix."""
    if key.startswith((f"raw/{steam}/", f"telemetry/{steam}/", f"users/{slug}/")):
        return True
    return key in {h.id_key(steam), h.blob_key(slug)} | {h.result_key(i) for i in ids}


def check_ids(steam: str, slug: str) -> None:
    if slug != TEST_SLUG:
        raise Refused(f"refused: the test slug is {TEST_SLUG!r}")
    if not STEAM_ID_RE.fullmatch(steam):
        raise Refused("refused: not a 17-digit Steam ID")
    if int(steam) >= FIRST_REAL_ID:
        raise Refused("refused: " + SYNTHETIC_MSG)


def seed(store, steam: str, out=print, h=None) -> list[str]:
    """Create the test player the way ingest does for a returning player with no runs (an id record and an
    empty profile summary). Idempotent: what is there is left as it is. Never touches the players index."""
    h = h or load_handler()
    check_ids(steam, TEST_SLUG)
    if h.slugify(TEST_NAME) != TEST_SLUG:
        raise Refused("refused: the handler no longer slugs the test name to the test slug")
    written = []
    rec = store.get(h.id_key(steam))
    if rec is not None and h._unpack(rec[0]).get("slug") != TEST_SLUG:
        raise Refused("refused: the test ID is already tied to another slug; nothing written")
    empty = h._pack(h._summary(TEST_NAME, {}, [], h.run.PARSER_VERSION))
    try:  # the profile first, as _claim_slug does: the must-not-exist write is what reserves the slug
        store.put(h.blob_key(TEST_SLUG), empty, {}, None)
        written.append(h.blob_key(TEST_SLUG))
    except h.StoreConflict:
        pass  # already there (an earlier seed, or a check that has run): left as it is
    if rec is None:
        try:
            store.put(h.id_key(steam), h._pack({"slug": TEST_SLUG}), {}, None)
            written.append(h.id_key(steam))
        except h.StoreConflict:
            pass
    for k in written:
        out(f"WROTE {k}")
    if not written:
        out("OK    the test player is already seeded; nothing written")
    out("INFO  the players index was not touched")
    return written


def cleanup_plan(store, steam: str, h=None) -> dict:
    """Everything that belongs to the test player: keys to delete, and whether the index has its entry."""
    h = h or load_handler()
    check_ids(steam, TEST_SLUG)
    try:  # the stored record must name the test slug; a missing one (partly cleaned) is fine
        rec = store.get(h.id_key(steam))
        stored = None if rec is None else h._unpack(rec[0]).get("slug")
    except Exception:
        raise Refused("refused: the test ID's stored record cannot be read; nothing deleted")
    if rec is not None and stored != TEST_SLUG:
        raise Refused("refused: the test ID is tied to another slug (or has none); nothing deleted")
    ids = upload_ids(h, store, steam)
    keys = set(store.list(f"raw/{steam}/")) | set(store.list(f"telemetry/{steam}/")) | set(store.list(f"users/{TEST_SLUG}/"))
    keys |= {k for k in (h.id_key(steam), h.blob_key(TEST_SLUG), *map(h.result_key, ids)) if store.get(k) is not None}
    keys = sorted(keys)
    stray = [k for k in keys if not in_scope(h, k, steam, TEST_SLUG, ids)]
    if stray:
        raise Refused(f"refused: {len(stray)} key(s) are not the test player's: {stray[:3]}")
    players, _ = h._read_index(store)
    return {"keys": keys, "uploadIds": ids, "index": any(p.get("slug") == TEST_SLUG for p in players)}


def cleanup(store, steam: str, yes: bool, out=print, h=None, remove_player: bool = False) -> dict:
    h = h or load_handler()
    plan = cleanup_plan(store, steam, h)
    for k in plan["keys"]:
        out(f"{'DELETE' if yes else 'WOULD DELETE'} {k}")
    if plan["index"]:
        out(f"{'REMOVE' if yes else 'WOULD REMOVE'} the {TEST_SLUG!r} entry from {h.INDEX_KEY}")
    if not plan["keys"] and not plan["index"]:
        then = "" if remove_player else ("; the empty test player is created" if yes
                                         else "; --yes would create the empty test player")
        out(f"OK    nothing of the test player is on gamma{then}")
    if not yes:
        after = ("and leaves no test player (--remove-player)" if remove_player
                 else "then puts the empty test player back")
        out(f"INFO  dry run; --cleanup --yes deletes the above, {after}")
        return plan
    for k in plan["keys"]:
        if not in_scope(h, k, steam, TEST_SLUG, plan["uploadIds"]):  # again, at the point of deleting
            raise Refused(f"refused: {k} is not the test player's")
        store.delete(k)
    for _ in range(h.INDEX_RETRIES):
        players, etag = h._read_index(store)
        if all(p.get("slug") != TEST_SLUG for p in players):
            break
        try:
            store.put(h.INDEX_KEY, h._pack({"v": 1, "players": [p for p in players if p.get("slug") != TEST_SLUG]}), {}, etag)
            break
        except h.StoreConflict:
            continue
    else:
        raise Refused("the player list kept changing; run --cleanup --yes again")
    if not remove_player:
        seed(store, steam, out, h)
    return plan


# ---- the check -----------------------------------------------------------------

class Check:
    def __init__(self, client: Client, steam: str, secret: str, expect_commit: str, redact: Redactor,
                 out=print, sleep=time.sleep, clock=time.time):
        self.c, self.steam, self.secret, self.expect = client, steam, secret, expect_commit
        self.redact, self.out, self.sleep, self.clock = redact, out, sleep, clock
        self.cookie = mint_cookie(steam, secret, clock())
        redact.add(self.cookie, secret)
        self.slug = self.upload_id = None

    def say(self, status, step, detail=""):
        self.out(self.redact(f"{status:<5} {step}: {detail}".rstrip()))

    def _cookie_header(self):
        return {"Cookie": f"{COOKIE_NAME}={self.cookie}"}

    def _post_upload(self, headers):
        return self.c.site("POST", "/auth/upload", headers)

    def _json(self, body, what):
        try:
            return json_body(body)
        except (ValueError, OSError):
            raise Failed(f"{what}: the answer is not JSON")

    # steps
    def version(self):
        status, _, body = self.c.site("GET", f"/build.json?cb={secrets.token_hex(4)}", self._cookie_header())
        if status != 200:
            raise NotProven(f"version: /build.json answered {status}, so the deployed commit is unknown")
        try:
            commit = str(json_body(body).get("commit") or "")
        except (ValueError, AttributeError):
            raise NotProven("version: /build.json is not the expected JSON")
        want = self.expect.lower()
        if len(commit) < 7 or not re.fullmatch(r"[0-9a-f]+", commit.lower()):
            raise NotProven(f"version: /build.json names {commit[:7] or 'no commit'}, which is not at least 7 hex "
                            "characters, so it cannot be matched to --expect-commit")
        commit = commit.lower()
        if len(want) < 7 or not (commit.startswith(want) or want.startswith(commit)):
            raise NotProven(f"version: gamma serves {commit[:7] or 'no commit'}, expected {want[:7]}")
        self.say("PASS", "version", f"gamma serves {commit[:7]}")

    def player(self):
        status, _, _ = self.c.site("GET", f"/users/{TEST_SLUG}.json.gz?cb={secrets.token_hex(4)}",
                                   self._cookie_header())
        if status in (403, 404):
            raise PlayerMissing()
        if status == 429:
            raise NotProven("player: rate limited (429)")
        if status != 200:
            raise Failed(f"player: the profile answered {status}")
        self.say("PASS", "player", "the test player is on gamma")

    def authorize(self, step):
        status, _, body = self._post_upload({**self._cookie_header(), "Origin": ORIGIN})
        if status == 429:
            # The code says which limit: cooldown or rate_limited. A body that is not JSON just goes unnamed.
            try:
                code = str(self._json(body, step)["error"])
            except (Failed, KeyError, TypeError):
                code = ""
            raise NotProven(f"{step}: rate limited ({f'429 {code}'.rstrip()})")
        data = self._json(body, step)
        if status != 200:
            raise Failed(f"{step}: /auth/upload answered {status}, expected 200")
        if not isinstance(data, dict) or not all(data.get(k) for k in ("uploadId", "url", "fields")) \
                or not isinstance(data["fields"], dict):
            raise Failed(f"{step}: /auth/upload 200 without uploadId, url and fields")
        self.redact.add(data["url"], *map(str, data["fields"].values()))
        return data

    def send(self, auth, run_line):
        body = gzip.compress(run_line.encode())
        ctype, payload = multipart(auth["fields"], "runs.ndjson.gz", body, "application/gzip")
        status, _, _ = self.c.s3_post(auth["url"], ctype, payload)
        if status not in (200, 201, 204):
            raise Failed(f"send: S3 answered {status}")

    def result(self, upload_id):
        deadline, wait, tries = self.clock() + POLL_DEADLINE, 2.0, 0
        while True:
            tries += 1
            status, _, body = self.c.site("GET", f"/users/_uploads/{upload_id}.json.gz?cb={tries}-{secrets.token_hex(3)}",
                                          self._cookie_header())
            if status == 200:
                data = self._json(body, "result")
                if not isinstance(data, dict):
                    raise Failed("result: not an object")
                return data
            if status == 429:
                raise NotProven("result: rate limited (429)")
            if status not in (403, 404):
                raise Failed(f"result: the result file answered {status}")
            if self.clock() + wait > deadline:
                raise NotProven(f"TIMEOUT: no result for the upload within {POLL_DEADLINE} s (the run may still land)")
            self.sleep(wait)
            wait = min(wait * 1.5, 8.0)

    def profile_has(self, slug, ts):
        deadline, wait, tries = self.clock() + PROFILE_DEADLINE, 2.0, 0
        while True:
            tries += 1
            status, _, body = self.c.site("GET", f"/users/{slug}.json.gz?cb={tries}-{secrets.token_hex(3)}",
                                          self._cookie_header())
            if status == 200:
                if self._profile_found(self._json(body, "profile"), ts):
                    return
            elif status == 429:
                raise NotProven("profile: rate limited (429)")
            elif status not in (403, 404):
                raise Failed(f"profile: the profile answered {status}")
            if self.clock() + wait > deadline:
                raise NotProven(f"profile not updated in time: the run is not on the profile after {PROFILE_DEADLINE} s "
                                "(the rebuild may still land)")
            self.sleep(wait)
            wait = min(wait * 1.5, 8.0)

    @staticmethod
    def _profile_found(doc, ts) -> bool:
        shape = Failed("unexpected profile shape")
        if not isinstance(doc, dict):
            raise shape
        months = doc.get("months")
        if months is not None:
            if not isinstance(months, dict) or not all(
                    isinstance(v, list) and all(not isinstance(t, (dict, list)) for t in v) for v in months.values()):
                raise shape
            return ts in {t for v in months.values() for t in v}
        runs = doc.get("runs", [])
        if not isinstance(runs, list) or not all(isinstance(r, dict) for r in runs):
            raise shape
        return ts in {r.get("ts") for r in runs}

    def run(self):
        ts = int(self.clock())
        run = make_run(ts)
        line = json.dumps(run)
        self.version()
        self.player()

        auth = self.authorize("authorize")
        self.upload_id = auth["uploadId"]
        first_at = self.clock()
        self.say("PASS", "authorize", f"uploadId {self.upload_id}")
        self.send(auth, line)
        self.say("PASS", "send", "run sent to S3")
        res = self.result(self.upload_id)
        if res.get("status") != "done" or res.get("added") != 1 or not res.get("slug"):
            raise Failed(f"result: expected done/added 1/slug, got status={res.get('status')!r} "
                         f"added={res.get('added')!r} slug={'yes' if res.get('slug') else 'no'}")
        slug = res["slug"]
        if not isinstance(slug, str) or not SLUG_RE.fullmatch(slug):
            raise Failed("result: the slug is not a valid slug")
        self.slug = slug
        self.say("PASS", "result", f"added 1, slug {slug}")
        self.profile_has(slug, ts)
        self.say("PASS", "profile", f"run {ts} is on /u/{slug}")

        wait = first_at + COOLDOWN_WAIT - self.clock()
        if wait > 0:
            self.sleep(wait)
        auth2 = self.authorize("replay authorize")
        self.send(auth2, line)
        res2 = self.result(auth2["uploadId"])
        if res2.get("status") != "done" or res2.get("added") != 0 or not (res2.get("duplicates") or 0) >= 1:
            raise Failed(f"replay: expected done/added 0/duplicates >= 1, got status={res2.get('status')!r} "
                         f"added={res2.get('added')!r} duplicates={res2.get('duplicates')!r}")
        self.say("PASS", "replay", f"added 0, duplicates {res2['duplicates']}, uploadId {auth2['uploadId']}")

        self.expect_refusal("no cookie", {"Origin": ORIGIN}, 401, "signed_out", "Sign in through Steam to upload.")
        self.expect_refusal("bad origin", {**self._cookie_header(), "Origin": "https://example.invalid"},
                            403, "forbidden", "Uploads must start from the site.")

    def expect_refusal(self, step, headers, status, error, message):
        got, _, body = self._post_upload(headers)
        if got == 429:
            raise NotProven(f"{step}: rate limited (429)")
        try:
            data = json_body(body)
        except (ValueError, OSError):
            data = None
        if got != status or not isinstance(data, dict) or data.get("error") != error or data.get("message") != message:
            raise Failed(f"{step}: expected {status} {error}, got {got} "
                         f"{data.get('error') if isinstance(data, dict) else 'non-JSON'}")
        self.say("PASS", step, f"{status} {error}")


def admin(args, out, store=None) -> int:
    if args.seed and args.cleanup:
        out("STOP  use --seed or --cleanup, not both")
        return NOT_PROVEN
    if args.yes and not args.cleanup:
        out("STOP  --yes only goes with --cleanup")
        return NOT_PROVEN
    if args.remove_player and not args.cleanup:
        out("STOP  --remove-player only goes with --cleanup")
        return NOT_PROVEN
    try:
        if args.host != HOST:
            raise Refused(f"refused: only {HOST} is accepted, not {args.host!r}")
        steam, _ = load_config(find_context(args.config))
        store = store or open_store()
        if args.seed:
            seed(store, steam, out)
        else:
            cleanup(store, steam, args.yes, out, remove_player=args.remove_player)
    except (Refused, NotProven) as e:
        out(f"STOP  {e}")
        return NOT_PROVEN
    except Exception as e:  # AWS denied or unreachable: name the error type and message, never a secret
        out(f"STOP  {type(e).__name__}: {e}")
        return NOT_PROVEN
    return OK


def main(argv=None, transport=urllib_transport, out=print, sleep=time.sleep, clock=time.time, store=None) -> int:
    ap = argparse.ArgumentParser(description="Gamma-only end-to-end check of the signed-in site upload.")
    ap.add_argument("--expect-commit", help="the commit gamma should be serving (7+ hex digits)")
    ap.add_argument("--host", default=HOST, help=f"only {HOST} is accepted")
    ap.add_argument("--config", help="path to cdk.context.json (default: infra/cdk.context.json, or the repo folder's)")
    ap.add_argument("--seed", action="store_true", help="create the test player on gamma (AWS credentials needed)")
    ap.add_argument("--cleanup", action="store_true", help="list the test player's objects on gamma (dry run)")
    ap.add_argument("--yes", action="store_true", help="with --cleanup: delete them")
    ap.add_argument("--remove-player", action="store_true", help="with --cleanup: do not put the test player back")
    args = ap.parse_args(argv)
    if args.seed or args.cleanup or args.yes or args.remove_player:
        return admin(args, out, store)
    if not args.expect_commit:
        ap.error("--expect-commit is required")
    redact = Redactor()
    summary = None
    try:
        client = Client(args.host, transport)
        steam, secret = load_config(find_context(args.config))
        redact.add(secret)
        check = Check(client, steam, secret, args.expect_commit, redact, out, sleep, clock)
        try:
            check.run()
        finally:
            if check.upload_id or check.slug:
                out(redact(f"INFO  uploadId {check.upload_id}, test profile slug {check.slug}; "
                           "the raw object and test profile stay on gamma"))
        summary, code = "PROVEN: the signed-in upload path works on gamma", OK
    except PlayerMissing:
        summary = ("NOT PROVEN: the test player is missing on gamma; run tools/upload_check.py --seed "
                   "(needs AWS credentials)")
        code = PLAYER_MISSING
    except Failed as e:
        out(redact(f"FAIL  {e}"))
        summary, code = "FAILED: the site answered wrongly", FAILED
    except NotProven as e:
        out(redact(f"STOP  {e}"))
        summary, code = "NOT PROVEN: this run could not judge the upload path", NOT_PROVEN
    except (OSError, ValueError, KeyError, TypeError) as e:  # network or an unexpected shape; the text is redacted
        out(redact(f"STOP  {type(e).__name__}: {e}"))
        summary, code = "NOT PROVEN: this run could not judge the upload path", NOT_PROVEN
    out(summary)
    return code


if __name__ == "__main__":
    sys.exit(main())
