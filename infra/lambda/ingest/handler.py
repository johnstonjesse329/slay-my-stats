"""Ingest: verifies a Steam sign-in, takes the upload straight into S3, and
merges its runs into the user's stored blob. Two Lambda entry points share
this file (plus failure_handler, below):

lambda_handler -- the Function URL. CloudFront sends the site's /auth/* here
    (session.py): Steam sign-in, a signed session cookie, feedback on prod,
    and POST /auth/upload, which the upload page calls once signed in.
    Flow: refuse a request with no valid session -> per-IP limit -> refuse
    if this Steam account asked less than COOLDOWN_SECONDS ago (a cost
    circuit-breaker, not a feature) -> answer with a presigned POST for one
    new raw/ object, capped at UPLOAD_MAX_BYTES, plus the upload's id.

    POST /mod is the game mod's way in, open to any Steam account. Its
    JSON body is {"steamId", "ticket"}: a Steam Web API ticket the game got
    from the Steam client it's running under, which stands in for the
    browser sign-in. Flow: Steam confirms the ticket is that account's, for
    this game -> looser limits (MOD_COOLDOWN_SECONDS, MOD_UPLOADS_PER_DAY)
    -> the same kind of presigned POST, capped at MOD_UPLOAD_MAX_BYTES.
    Everything after that is the same pipeline. On AWS the mod has a
    function of its own (ENTRY=mod), so it can be shut off without taking
    the website's uploads with it.

process_handler -- S3 "object created" events under raw/:
    The uploaded object is gzip'd NDJSON: one raw .run file's JSON per line
    (the browser re-serializes each file onto a single line), in any order.
    Stream-decompress it, parsing each run with run.py's parse_run_data ->
    reject anything outside a strict shape/charset allowlist -> park the
    runs on local disk by month (Spool) -> merge each month into its file
    by ts (runs already on the profile are re-parsed in place), with a
    conditional PutObject per month -> the profile summary last -> update
    the player list and site stats -> write the upload's result, which the
    browser polls for. Only the months an upload touches are read or
    written, so an upload costs the same however big the profile is. The
    raw object is kept so profiles can be rebuilt after a parser fix
    (rebuild_profile); only uploads with no run in them at all are deleted.

failure_handler -- the process function's on-failure destination:
    Lambda calls it (directly; no queue) once an upload has failed every
    try, by error or timeout. It writes a failed result for that upload, so
    the page that sent it says so instead of waiting, logs the key, and
    emails the site owner through SNS.

Storage (the data bucket; CloudFront serves users/* only):
    users/<slug>.json.gz    public profile summary: {"v":2, "name", "parser",
                            "months":{"YYYY-MM":[ts...]}, "noRaw":[ts...]}.
                            noRaw lists runs uploaded before raw uploads
                            were kept; the page sends those again so they
                            get a raw copy. A v1 profile ({"v":1, "name",
                            "runs":[...]}, from before month files) is split
                            into month files by its next upload
                            (migrate_profile).
    users/<slug>/<YYYY-MM>.json.gz
                            public: {"v":2, "runs":[...]}, the month's
                            parsed runs (UTC start time), sorted by ts.
                            Written before the summary lists them.
    users/_index.json.gz    public player list: {"v":1, "players":[{slug,
                            name, runs, updated, wins, a10, low, dread, last,
                            chars}]}, for search and the Players page.
                            wins: won runs (all modes); a10: won asc-10
                            runs in standard or dread mode; low: won
                            standard-mode runs below asc 10 (the Players
                            page's Wins sort); dread: won
                            dread runs; last: newest run's ts; chars:
                            {CHARACTER: [highest asc of a won standard
                            run or null, 1 if a dread run was won else 0]}
                            for every character played. Worked out from
                            the whole run history (see run_totals) and
                            kept as a small tally per month in the summary
                            ("tally"), so an upload only re-reads the
                            months it touched.
    users/_op-runs.json.gz  public: every OP win of every published profile, all
                            time, newest first, for the OP runs page. Written
                            nightly by benchmark.py: {"v":1, "built", "runs":[
                            {slug, name, ts, char, asc, mode, mp?, deck, relics,
                            rec?}]}.
    users/_hall.json.gz     public: the Hall of Fame page's top runs per record,
                            flawless final boss wins and A10 players. Written
                            nightly by benchmark.py (hall.py has the shape).
    users/_uploads/<id>.json.gz
                            public result of one upload, polled by the page
                            that made it. Counts and the slug only; the id
                            is random, so nobody else knows where it is.
    ids/<steamid>.json.gz   private: {"slug"}. The only place a Steam ID is
                            kept, so nothing public links a profile to a
                            Steam account.
    raw/<steamid>/<time>-<id>.ndjson.gz (manual) or .mod.ndjson.gz (mod)
                            private: every upload exactly as sent.
    analytics/snapshots/<id>.json.gz
                            private: per mod upload, which stats snapshot its runs were
                            rated on, checked against the current pack (snapshots.py);
                            read by the morning digest only.
    analytics/snapshots/rejects/<id>.json.gz
                            private: why an upload's runs were rejected (rejects.py);
                            read by the morning digest only.
    limits/steam/<steamid>.json.gz, limits/ip/<hash>.json.gz,
    limits/mod/<steamid>.json.gz
                            private: when upload URLs were last handed out.
A profile's slug is its Steam display name at first upload, lowercased with
everything but a-z0-9 dropped ("Mr. Bean!" -> "mrbean"; "player" if nothing
is left), plus "-2", "-3"... if taken. It never changes after that, so
shared links keep working; a rename only updates the shown name.

The cores (authorize(), authorize_mod(), process_upload()) take a storage object rather than
calling S3 themselves, so tools/serve_site.py can run the same code against
local_data/.
"""
import base64
import gzip
import hashlib
import hmac
import ipaddress
import json
import math
import os
import re
import secrets
import sys
import tempfile
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
import zlib
from collections import Counter
from datetime import date, datetime, time as clock_time, timedelta, timezone
from itertools import islice
from pathlib import Path

# Bundled next to this file in the Lambda asset (see the stack's bundling);
# on the dev server the repo root is on sys.path instead.
import digest_html
import health
import known_mods
import measured
import modded
import records as run_records
import release_proof
import rejects
import snapshots
import speed
import spirenet
import views
import workshop
import builds as game_builds
import run

STEAM_OPENID_ENDPOINT = "https://steamcommunity.com/openid/login"
CLAIMED_ID_RE = re.compile(r"^https://steamcommunity\.com/openid/id/(\d{17})$")

# A sign-in is good for this long after Steam issued it: long enough to pick
# the history folder and upload, short enough that a leaked return URL
# (browser history, a screenshot) goes stale quickly.
NONCE_MAX_AGE_SECONDS = 30 * 60
NONCE_MAX_SKEW_SECONDS = 5 * 60
COOLDOWN_SECONDS = 60
# Upload URLs per IP address (per /64 for IPv6, which hands out whole
# blocks) per hour: roomy for a household sharing one address, a wall for
# one machine spamming uploads.
IP_UPLOADS_PER_HOUR = 5
IP_WINDOW_SECONDS = 3600

# The mod's way in (authorize_mod). The limits are loose: the mod sends each
# run as it ends, and two runs can end close together (an abandon, then a
# quick death). What's left is there for a mod that has gone wrong and is
# sending in a loop -- the cooldown slows it to a crawl, the daily cap stops
# it, and the size cap (one run is a few KB gzip'd, so this is hundreds)
# bounds what each try can store. Past that, the mod's function is the one
# to shut off (README "Mod uploads").
MOD_COOLDOWN_SECONDS = 5
MOD_UPLOADS_PER_DAY = 50
MOD_WINDOW_SECONDS = 24 * 3600
MOD_UPLOAD_MAX_BYTES = 5 * 1024 * 1024
MOD_BODY_MAX_BYTES = 8 * 1024
# Slay the Spire 2 on Steam. A ticket is only good for the game it was issued
# to and the name it was asked for, which the mod and this file agree on.
STS2_APP_ID = "2868840"
TICKET_IDENTITY = "slay-my-stats"
AUTH_TICKET_URL = "https://api.steampowered.com/ISteamUserAuth/AuthenticateUserTicket/v1/"
STEAM_ID_RE = re.compile(r"^\d{17}$")
# Hex, as the Web API wants it. Steam's buffer for one is 2560 bytes.
TICKET_RE = re.compile(r"^[0-9A-Fa-f]{32,5120}$")

# Upload limits. Size is capped at the front door: the presigned POST's
# UPLOAD_MAX_BYTES / MOD_UPLOAD_MAX_BYTES, which S3 enforces. A real run is
# usually tens of KB raw, but some reach ~12 MB (measured over ~12,000
# uploaded runs), and ~2.7 KB once a whole history is gzip'd together, so
# 100 MB holds ~35,000 runs: any real history in one go. The one size check
# left here is the decompressed total, which S3 can't see: 20,000 runs is
# ~1.3 GB, and the cap stops a decompression bomb; parsing streams, so it
# never all sits in memory.
# Runs per upload are capped so the biggest one is processed well inside
# the Lambda's timeout (20,000 took ~50 s locally); a profile itself has no
# cap, since it's stored a month at a time. Months per upload are capped
# because each one is an open spool file and an S3 write.
UPLOAD_MAX_BYTES = 100 * 1024 * 1024
UPLOAD_URL_SECONDS = 10 * 60
MAX_DECOMPRESSED_BYTES = 2 * 1024 * 1024 * 1024
MAX_RUNS_PER_UPLOAD = 20000
MAX_MONTHS_PER_UPLOAD = 240
MERGE_RETRIES = 5

# Every string in a parsed run is a game id, type, seed or build -- in 666
# real runs all match [A-Za-z0-9_.] and are at most 39 chars. Anything else
# is rejected, because these strings end up rendered in other people's
# browsers when they view a profile.
SAFE_STRING_RE = re.compile(r"^[A-Za-z0-9_.\-]{0,80}$")
MAX_DEPTH = 12
_SAFE_CHARS_RE = re.compile(r"[A-Za-z0-9_.\-]*")  # SAFE_STRING_RE's characters at any length
MAX_ABS_INT = 2 ** 53
# Plausible run start times: 2020-01-01 .. 2100-01-01.
TS_MIN, TS_MAX = 1577836800, 4102444800

PLAYER_SUMMARIES_URL = "https://api.steampowered.com/ISteamUser/GetPlayerSummaries/v2/"
PROFILE_XML_URL = "https://steamcommunity.com/profiles/{}?xml=1"
MAX_NAME_CHARS = 64
MAX_SLUG_CHARS = 32
MAX_SLUG_TRIES = 50
INDEX_KEY = "users/_index.json.gz"
INDEX_RETRIES = 5
STATS_KEY = "users/_stats.json.gz"
# The per-act pick tallies, apart from the totals because the home page fetches those.
ACTS_KEY = "users/_stats_acts.json.gz"
UPLOAD_ID_RE = re.compile(r"^[A-Za-z0-9_-]{16}$")
RAW_KEY_RE = re.compile(r"^raw/(\d{17})/(\d{8}T\d{6}Z)-([A-Za-z0-9_-]{16})(?:\.mod)?\.ndjson\.gz$")


class StoreConflict(Exception):
    """The blob changed between our read and our conditional write."""


class IngestError(Exception):
    def __init__(self, status: int, code: str, message: str):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message


# ---------------------------------------------------------------------------
# Steam OpenID
# ---------------------------------------------------------------------------

def _post_to_steam(params: dict) -> str:
    data = urllib.parse.urlencode(params).encode()
    req = urllib.request.Request(STEAM_OPENID_ENDPOINT, data=data, method="POST")
    with urllib.request.urlopen(req, timeout=8) as resp:
        return resp.read(4096).decode("utf-8", "replace")


def _origin(url: str):
    """(scheme, host, port) of a URL, compared exactly -- never a string
    prefix, which "https://slay-my-stats.com.evil.example" would pass."""
    try:
        u = urllib.parse.urlsplit(url)
        return (u.scheme, u.hostname, u.port) if u.scheme in ("http", "https") and u.hostname and not u.username else None
    except ValueError:
        return None


def verify_openid(params: dict, allowed_return_to: list[str], now: float | None = None,
                  post=_post_to_steam) -> str:
    """
    Check an OpenID 2.0 positive assertion from Steam and return the verified
    SteamID64. Local checks come first so junk never costs a round trip:
    mode, endpoint, claimed/identity id shape, return_to on one of our own
    origins (an assertion minted for some other site must not work here),
    and nonce age. Then Steam itself confirms the signature.
    """
    now = time.time() if now is None else now
    if params.get("openid.mode") != "id_res":
        raise IngestError(401, "bad_openid", "Not a Steam sign-in response.")
    if params.get("openid.op_endpoint") != STEAM_OPENID_ENDPOINT:
        raise IngestError(401, "bad_openid", "Sign-in did not come from Steam.")
    claimed = params.get("openid.claimed_id", "")
    m = CLAIMED_ID_RE.match(claimed)
    if not m or params.get("openid.identity") != claimed:
        raise IngestError(401, "bad_openid", "Unrecognized Steam identity.")
    if _origin(params.get("openid.return_to", "")) not in {_origin(p) for p in allowed_return_to} - {None}:
        raise IngestError(401, "bad_openid", "Sign-in was for a different site.")
    signed = params.get("openid.signed", "").split(",")
    for field in ("return_to", "claimed_id", "identity", "response_nonce"):
        if field not in signed:
            raise IngestError(401, "bad_openid", "Sign-in response is missing signed fields.")

    nonce = params.get("openid.response_nonce", "")
    try:
        issued = datetime.strptime(nonce[:20], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc).timestamp()
    except ValueError:
        raise IngestError(401, "bad_openid", "Sign-in response has no valid timestamp.")
    if now - issued > NONCE_MAX_AGE_SECONDS:
        raise IngestError(401, "signin_expired", "Steam sign-in expired. Sign in again to upload.")
    if issued - now > NONCE_MAX_SKEW_SECONDS:
        raise IngestError(401, "bad_openid", "Sign-in timestamp is in the future.")

    check = {k: v for k, v in params.items() if k.startswith("openid.")}
    check["openid.mode"] = "check_authentication"
    try:
        answer = post(check)
    except Exception:
        raise IngestError(502, "steam_unreachable", "Couldn't reach Steam to verify the sign-in. Try again shortly.")
    if "is_valid:true" not in answer.splitlines():
        raise IngestError(401, "bad_openid", "Steam did not confirm the sign-in.")
    return m.group(1)


# ---------------------------------------------------------------------------
# Steam display name
# ---------------------------------------------------------------------------

_api_key = None  # cached per Lambda container once read


def _steam_api_key() -> str:
    """The Steam Web API key: $STEAM_API_KEY if set (dev), else the SSM
    parameter named by $STEAM_API_KEY_PARAM_NAME (Lambda), else ""."""
    global _api_key
    if _api_key is None:
        key = os.environ.get("STEAM_API_KEY", "")
        param = os.environ.get("STEAM_API_KEY_PARAM_NAME")
        if not key and param:
            try:
                import boto3
                key = boto3.client("ssm").get_parameter(Name=param, WithDecryption=True)["Parameter"]["Value"]
            except Exception:
                return ""  # not cached: try again on the next upload
        _api_key = key
    return _api_key


def _http_get(url: str) -> str:
    req = urllib.request.Request(url, headers={"User-Agent": "slay-my-stats"})
    with urllib.request.urlopen(req, timeout=5) as resp:
        return resp.read(65536).decode("utf-8", "replace")


def lookup_steam_name(steam_id: str) -> str | None:
    """
    The player's current Steam display name, or None if Steam couldn't be
    asked. Tries the Web API (needs the key), then the public profile XML
    (no key; what the dev server uses). Errors are swallowed without being
    logged -- the API URL carries the key.
    """
    key = _steam_api_key()
    if key:
        try:
            q = urllib.parse.urlencode({"key": key, "steamids": steam_id})
            players = json.loads(_http_get(f"{PLAYER_SUMMARIES_URL}?{q}"))["response"]["players"]
            if players and players[0].get("personaname"):
                return players[0]["personaname"]
        except Exception:
            pass
    try:
        m = re.search(r"<steamID><!\[CDATA\[(.*?)\]\]></steamID>", _http_get(PROFILE_XML_URL.format(steam_id)), re.S)
        if m:
            return m.group(1)
    except Exception:
        pass
    return None


# ---------------------------------------------------------------------------
# Steam tickets (the mod)
# ---------------------------------------------------------------------------

def verify_ticket(ticket: str, get=_http_get) -> str:
    """
    Ask Steam whose ticket this is and return that SteamID64. The game gets
    the ticket from the Steam client it's running under (the mod calls
    GetAuthTicketForWebApi), so only someone signed in to that account, with
    the game running, can produce one. Errors never carry the URL: the key
    is in it.
    """
    if not isinstance(ticket, str) or not TICKET_RE.match(ticket):
        raise IngestError(401, "bad_ticket", "Not a Steam ticket.")
    key = _steam_api_key()
    if not key:
        raise IngestError(503, "no_steam_key", "Mod uploads aren't set up here.")
    q = urllib.parse.urlencode({"key": key, "appid": STS2_APP_ID, "ticket": ticket, "identity": TICKET_IDENTITY})
    try:
        answer = json.loads(get(f"{AUTH_TICKET_URL}?{q}"))
    except urllib.error.HTTPError as e:
        # Steam answers a key it won't take with 401/403: ours to fix, not
        # something trying again helps.
        code = "steam_key_rejected" if e.code in (401, 403) else "steam_unreachable"
        raise IngestError(502, code, "Couldn't check the ticket with Steam. Try again shortly.") from None
    except Exception:
        raise IngestError(502, "steam_unreachable", "Couldn't check the ticket with Steam. Try again shortly.") from None
    params = (answer.get("response") or {}).get("params") if isinstance(answer, dict) else None
    steam_id = params.get("steamid") if isinstance(params, dict) else None
    if not isinstance(steam_id, str) or not STEAM_ID_RE.match(steam_id) or params.get("result") != "OK":
        raise IngestError(401, "bad_ticket", "Steam did not confirm the ticket.")
    return steam_id


def clean_name(name) -> str | None:
    """A display name fit to store: no control/format characters (which
    includes bidi overrides), whitespace collapsed, length capped. The page
    only ever shows it via textContent."""
    if not isinstance(name, str):
        return None
    name = "".join(ch for ch in name if unicodedata.category(ch)[0] != "C")
    name = " ".join(name.split())[:MAX_NAME_CHARS]
    return name or None


def slugify(name: str) -> str:
    """A name's URL form: lowercase a-z0-9 only, so easy to type. Dashes are
    reserved for the "-2" suffix, which keeps "bob-2" from ever clashing
    with a player actually named "bob2". Accents fold ("Zoë" -> "zoe")."""
    ascii_name = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]", "", ascii_name.lower())[:MAX_SLUG_CHARS] or "player"


# ---------------------------------------------------------------------------
# Upload body
# ---------------------------------------------------------------------------

def iter_upload_lines(body: bytes):
    """
    Yield each NDJSON line of a gzip'd body, decompressing incrementally so a
    small body that inflates enormously is cut off at MAX_DECOMPRESSED_BYTES
    instead of being expanded in full first.
    """
    d = zlib.decompressobj(wbits=31)  # gzip container
    total = 0
    buf = b""
    pending = body
    while True:
        try:
            chunk = d.decompress(pending, 1024 * 1024)
        except zlib.error:
            raise IngestError(400, "bad_body", "Upload isn't valid gzip.")
        pending = d.unconsumed_tail
        total += len(chunk)
        if total > MAX_DECOMPRESSED_BYTES:
            raise IngestError(413, "too_large", "Upload is too large.")
        buf += chunk
        *lines, buf = buf.split(b"\n")
        for line in lines:
            if line.strip():
                yield line
        if d.eof and d.unused_data:
            # Concatenated gzip members are one valid gzip stream; carry on
            # rather than silently dropping everything after the first.
            pending = d.unused_data
            d = zlib.decompressobj(wbits=31)
            continue
        if not chunk and not pending:
            break
    if not d.eof:
        raise IngestError(400, "bad_body", "Upload was cut off.")
    if buf.strip():
        yield buf


def check_safe(value, depth: int = 0) -> bool:
    """True if a parsed run only holds the kinds of values real runs hold."""
    if depth > MAX_DEPTH:
        return False
    if value is None or isinstance(value, bool):
        return True
    if isinstance(value, int):
        return abs(value) <= MAX_ABS_INT
    if isinstance(value, float):
        return math.isfinite(value)
    if isinstance(value, str):
        return SAFE_STRING_RE.match(value) is not None
    if isinstance(value, list):
        return all(check_safe(v, depth + 1) for v in value)
    if isinstance(value, dict):
        return all(
            (isinstance(k, int) and not isinstance(k, bool) and abs(k) <= MAX_ABS_INT
             or isinstance(k, str) and SAFE_STRING_RE.match(k) is not None)
            and check_safe(v, depth + 1)
            for k, v in value.items()
        )
    return False


def unsafe_part(value, path: str = "", depth: int = 0) -> tuple[str, str, object] | None:
    """The first part of a value check_safe refuses, as (path, reason code, refused value), or None
    if it passes. In the path, list positions are "[]" and a refused key's unsafe characters "?"
    (e.g. "help[].rules"), at most 80 characters of [A-Za-z0-9_.\\[\\]-]. The codes are rejects.REASONS."""
    def child(name):
        return f"{path}.{name}" if path else name
    def text_code(s):
        return "too_long" if len(s) > 80 and _SAFE_CHARS_RE.fullmatch(s) else "bad_chars"
    if check_safe(value, depth):
        return None
    if isinstance(value, list):
        for v in value:
            found = unsafe_part(v, path + "[]", depth + 1)
            if found is not None:
                return found
    elif isinstance(value, dict) and depth <= MAX_DEPTH:
        for k, v in value.items():
            name = k if isinstance(k, str) and SAFE_STRING_RE.match(k) else \
                re.sub(r"[^A-Za-z0-9_\-]", "?", str(k))
            found = unsafe_part(v, child(name), depth + 1)
            if found is not None:
                return found
            if not (isinstance(k, int) and not isinstance(k, bool) and abs(k) <= MAX_ABS_INT
                    or isinstance(k, str) and SAFE_STRING_RE.match(k) is not None):
                return child(name)[:80], "bad_key", k
    if depth > MAX_DEPTH or isinstance(value, (list, dict)):
        code = "too_deep"
    elif isinstance(value, str):
        code = text_code(value)
    elif isinstance(value, int):
        code = "big_number"
    elif isinstance(value, float):
        code = "not_finite"
    else:
        code = "bad_type"
    return path[:80] or "run", code, value


def unsafe_path(value, path: str = "", depth: int = 0) -> str | None:
    """Where check_safe refuses a value (see unsafe_part), or None if it passes. Never holds a value."""
    found = unsafe_part(value, path, depth)
    return found[0] if found else None


def _start_time(value) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) and abs(value) <= MAX_ABS_INT else None


def _note_reject(entries: list, data, parsed, error) -> None:
    """Add one rejected line to `entries` (rejects.add): what stopped it, as far as can be told."""
    ts = _start_time(parsed.get("ts") if isinstance(parsed, dict)
                     else data.get("start_time") if isinstance(data, dict) else None)
    where = value = None
    if isinstance(error, run.RunRejected):
        why = error.reason
    elif error is not None:
        why = "crash" if isinstance(data, dict) else "unreadable"
        value = type(error).__name__ if why == "crash" else None
    elif ts is None or not TS_MIN <= ts <= TS_MAX:
        why, value = "bad_start_time", parsed.get("ts")
    else:
        where, why, value = unsafe_part(parsed)
    rejects.add(entries, ts, why, where, value, data)


def month_of(ts: int) -> str:
    """The UTC month a run started in, "YYYY-MM": which month file it's in."""
    return time.strftime("%Y-%m", time.gmtime(ts))


class Spool:
    """
    Parsed runs parked on local disk (/tmp on Lambda), one gzip file per
    month, so an upload of any size is never held in memory at once: it's
    read through once, run by run, and then each month is merged on its
    own. Uploads can be in any order. Also remembers every ts it was given.
    """
    def __init__(self):
        self._dir = tempfile.TemporaryDirectory()
        self._files = {}
        self.ts = set()
        self._copies = {}     # ts -> log events of each copy, in the order they were added
        self._events = {}     # ts -> (log events of the latest copy, most of any copy)
        self._health = {}     # ts -> {log events: logHealth of the latest copy with that many}
        self._telemetry = {}  # ts -> path of that run's gzip JSON file in _dir
        self._kept = {}       # ts -> log events of the copy in that file
        self._coop = {}       # ts -> co-op entry (see coop_entry) of each copy, in order
        self._coop_drop = {}  # ts -> seed of a co-op run whose partners aren't shared
        self.snap = {}        # ts -> (mod version, snapshot record) the mod reported (snapshots.py)
        self.health = {}      # ts -> (mod version, health.run_flags) of a mod run: its log's health, for the digest
        self._offgame = {}    # ts -> IDs a run is held for by the wider check (modded.py)

    def hold_offgame(self, ts: int, ids) -> None:
        self._offgame[ts] = ids

    def offgame(self) -> set:
        """The IDs of the runs the wider check holds that no other copy in the upload gave."""
        return {i for ts, ids in self._offgame.items() if ts not in self.ts for i in ids}

    def count_events(self, ts: int, events: int, log_health: dict | None = None) -> None:
        self._copies.setdefault(ts, []).append(events)
        self._health.setdefault(ts, {})[events] = log_health
        self._events[ts] = (events, max(events, self._events.get(ts, (0, 0))[1]))

    def short_logs(self) -> dict[int, int]:
        """{ts: events of the latest copy} for runs where an earlier copy's log had more."""
        return {ts: last for ts, (last, most) in self._events.items() if last < most}

    def most_events(self, ts: int) -> int:
        """The most log events any copy of the run has."""
        return self._events.get(ts, (0, 0))[1]

    def health_of(self, ts: int, events: int, otherwise: dict | None) -> dict | None:
        """The logHealth sent with the copy whose log has `events` events, `otherwise` if no copy does."""
        return self._health.get(ts, {}).get(events, otherwise)

    def latest_is_fullest_play(self, ts: int, copies: list[dict]) -> bool:
        """Whether the latest of a run's copies (`copies`, as runs() gives them) is the same play as the one
        with the most log events (the later on a tie), whose log is the one stored."""
        events = self._copies[ts]
        fullest = max(range(len(copies)), key=lambda i: (events[i], i))
        return same_play(copies[fullest], copies[-1])

    def poorer(self, runs: list[dict], stored: dict) -> set[int]:
        """Positions in `runs` (a month's, as runs() gives them) of the copies whose log has fewer events than
        one that came before: the stored log ({ts: events}) or an earlier copy of this upload."""
        most, at, out = dict(stored), Counter(), set()
        for i, r in enumerate(runs):
            ts = r["ts"]
            events = self._copies[ts][at[ts]]
            at[ts] += 1
            if events < most.get(ts, 0):
                out.add(i)
            most[ts] = max(events, most.get(ts, 0))
        return out

    def add_coop(self, ts: int, seed, entry: dict | None) -> None:
        """A co-op run's entry for the private co-op index, or None when the
        uploader didn't share the party's Steam IDs (its old entry is then dropped)."""
        if entry:
            self._coop.setdefault(ts, []).append(entry)
            self._coop_drop.pop(ts, None)
        else:
            self._coop.pop(ts, None)
            if isinstance(seed, str) and seed:
                self._coop_drop[ts] = seed

    def coop(self, records: dict) -> tuple[list[dict], list[tuple[str, int]]]:
        """(entries to list, (seed, ts) to take off) for _update_coop. `records` is {ts: the record kept}: a
        run's entry is its latest copy's with that record's floor and result, so an older snapshot's entry
        never replaces the finished run's."""
        entries = []
        for ts, copies in self._coop.items():
            kept = records.get(ts) or {}
            match = [e for e in copies if (e["floor"], e["won"]) == (kept.get("floor"), bool(kept.get("won")))]
            if match:
                entries.append(match[-1])
        return entries, [(seed, ts) for ts, seed in self._coop_drop.items()]

    def add_telemetry(self, ts: int, telemetry: dict) -> None:
        """A run's cleaned event log, written to the spool's temp dir until the
        merge has a store to put it in. A heavy player's logs run to hundreds of
        MB, so they are kept on disk, never in memory; of one run's copies the
        fullest log is kept, the later on a tie."""
        events = len(telemetry.get("log") or [])
        if events < self._kept.get(ts, 0):
            return
        self._kept[ts] = events
        path = self._telemetry.get(ts)
        if path is None:
            path = os.path.join(self._dir.name, f"telemetry-{ts}.json.gz")
            self._telemetry[ts] = path
        with gzip.GzipFile(path, "wb", compresslevel=1) as f:
            f.write(json.dumps(telemetry, separators=(",", ":")).encode())

    def telemetry(self):
        """(ts, cleaned log) for each run, one read from disk at a time."""
        for ts, path in list(self._telemetry.items()):
            with gzip.open(path, "rb") as f:
                yield ts, json.loads(f.read())

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        for f in self._files.values():
            f.close()
        self._dir.cleanup()

    def add(self, parsed: dict) -> None:
        m = month_of(parsed["ts"])
        f = self._files.get(m)
        if f is None:
            if len(self._files) >= MAX_MONTHS_PER_UPLOAD:
                raise IngestError(413, "too_many_months", f"An upload can span at most {MAX_MONTHS_PER_UPLOAD} months.")
            f = self._files[m] = gzip.open(os.path.join(self._dir.name, m), "wb", compresslevel=1)
        f.write(json.dumps(parsed, separators=(",", ":")).encode("utf-8") + b"\n")
        self.ts.add(parsed["ts"])

    def months(self) -> list[str]:
        for f in self._files.values():
            f.close()  # flushes; reading starts once adding is done
        return sorted(self._files)

    def runs(self, month: str) -> list[dict]:
        if month not in self._files:
            return []
        with gzip.open(os.path.join(self._dir.name, month), "rb") as f:
            return [json.loads(line) for line in f]


def _final_log(cleaned: dict, parsed: dict):
    """One run's final log (measured.read_final), shared by its rows and records; none when it can't be
    read, and each of those then reads it and handles the failure itself."""
    try:
        return measured.read_final(cleaned, parsed.get("timeline"), parsed.get("logHealth"), parsed.get("partySlot"))
    except Exception:  # noqa: BLE001 -- derived from game-process input
        return None


def _measured_rows(cleaned: dict, parsed: dict, *, strict: bool = False, cut: dict | None = None,
                   final=None, unsettled: list | None = None) -> list[dict]:
    """The run's per-floor numbers from its event log, or none: a log in an older
    shape has nothing to read, and a log this can't read costs the run's charts, not
    the run. `strict` lets the exception through, for a re-read that must tell "nothing
    to read" from "could not read" before it replaces what a run published.
    A fight whose log was cut off (measured.withheld_fights, using the run's `logHealth`) gets no row;
    a `cut` dict, when given, receives {"floor", "reason"} of the first one, which the caller keeps as the
    run's `logCut`. An `unsettled` list receives the floors left without a row because their undone turns
    could not be settled (the run's `logUnsettled`)."""
    try:
        return measured.measured(cleaned, parsed.get("timeline"), run=parsed, cut=cut, final=final,
                                 unsettled_floors=unsettled)
    except Exception:  # noqa: BLE001 -- derived from game-process input; never fail an upload over it
        if strict:
            raise
        return []


def _run_records(cleaned: dict, data: dict, steam_id: str, *, final=None) -> dict | None:
    """The uploader's largest-of-the-run numbers, or none: a summary-shaped log has no events
    to read, and one this can't read costs the run its records panel, not the run."""
    try:
        slot = run.local_player_index(data, steam_id)
        if final is not None:
            return _slot_records(cleaned, slot, final=final, build=data.get("build_id"))
        return _slot_records(cleaned, slot, timeline=run.extract_timeline(data, slot, shop_cards=False),
                             log_health=run._log_health(data), build=data.get("build_id"))
    except Exception:  # noqa: BLE001 -- derived from game-process input; never fail an upload over it
        return None


def _slot_records(cleaned: dict, slot: int, *, strict: bool = False, timeline: list | None = None,
                  log_health: dict | None = None, final=None, build: str | None = None) -> dict | None:
    """`records` of one player's seat, or none for a log with no events (a summary-shaped one).
    `strict` lets the exception through, as for _measured_rows."""
    if not isinstance(cleaned.get("log"), list):
        return None
    try:
        return run_records.records(cleaned, slot, timeline, log_health=log_health, final=final, build=build)
    except Exception:  # noqa: BLE001 -- derived from game-process input
        if strict:
            raise
        return None


def log_figures(cleaned: dict, r: dict) -> tuple[list[dict], dict | None, dict, list]:
    """(measured rows, records, logCut, logUnsettled) that this log gives an already parsed run. Raises on a log
    that can't be read, so a caller never takes that for "nothing to read"."""
    cut, unsettled = {}, []
    final = _final_log(cleaned, r)
    rows = _measured_rows(cleaned, r, strict=True, cut=cut, final=final, unsettled=unsettled)
    return rows, _slot_records(cleaned, r.get("partySlot") or 0, strict=True, timeline=r.get("timeline"),
                               log_health=r.get("logHealth"), final=final, build=r.get("build")), cut, unsettled


def missing_floors(cleaned: dict, r: dict, rows: list) -> tuple[list, list]:
    """(missing, abandoned): the published floors the new rows lack, split. A floor is abandoned, and
    goes, only when its last attempt in the log is one derive_telemetry calls abandoned. That reading is
    not believed for a finished fight followed by another encounter with no `restart` between them: a log
    with its abandoned attempts cut out reads that way. Every other lost floor is missing, and stays."""
    lost = {row.get("floor") for row in r.get("measured") or []} - {row.get("floor") for row in rows}
    if not lost:
        return [], []
    dt = measured.dt
    fights = dt.derive(cleaned, {})["fights"]
    seen = []  # per fight0, in log order as derive() counts them: has a fight1, has a restart after it
    for e in sorted(cleaned.get("log") or [], key=lambda e: e.get("q", 0)):
        kind = e.get("k")
        if kind == "fight0":
            seen.append(set())
        elif kind in ("fight1", "restart") and seen:
            seen[-1].add(kind)
    last, misread = [], set()
    for i, (f, after) in enumerate(zip(fights, fights[1:] + [None])):
        # One fight per visit to a floor: an abandoned fight followed directly by the same encounter is an
        # earlier attempt. No attempt numbers needed: older logs have none.
        if f["abandoned"] and after and after["enc"] == f["enc"]:
            continue
        if after and after["enc"] != f["enc"] and i < len(seen) and seen[i] == {"fight1"}:
            misread.add(id(f))
        last.append(f)
    gone = {node["floor"] + 1 for f, node in dt.align_fights(last, r.get("timeline") or [])
            if f["abandoned"] and id(f) not in misread}
    return sorted(lost - gone), sorted(lost & gone)


def _use_stored_log(store, steam_id: str, r: dict, events: int, health_of) -> int | None:
    """Give a run whose raw copy has only `events` log events the figures of its stored log, when that
    log is fuller. It is read with health_of(its events), the logHealth of the copy it came from, which
    stays on the run so a later re-read agrees. The log is only read. Returns the stored log's events when
    its figures went on the run, else None."""
    got = store.get(telemetry_key(steam_id, r["ts"]))
    if got is None:
        return
    try:
        cleaned = _unpack(got[0])
        count = len(cleaned.get("log") or [])
        if cleaned.get("v") != 3 or count <= events:
            return
        read = {**r, "logHealth": health_of(count)}
        figures = log_figures(cleaned, read)
        withheld = set()
        measured.measured(cleaned, read.get("timeline"), run=read, withheld_floors=withheld)
    except Exception as e:  # noqa: BLE001 -- an unreadable log leaves the raw copy's own figures
        print(json.dumps({"warning": "stored_log_unreadable", "ts": r["ts"], "error": type(e).__name__}))
        return
    if read["logHealth"]:
        r["logHealth"] = read["logHealth"]
    else:
        r.pop("logHealth", None)
    rows, found, cut, unsettled = figures
    # A floor the copy's own log gave and this one lacks keeps its row, unless this log says its last attempt
    # was abandoned, withholds the fight (incomplete or cut off) or cannot prove its figures (logUnsettled):
    # then neither it nor the copy's records stay.
    missing, abandoned = missing_floors(cleaned, r, rows)
    dropped = (withheld | set(unsettled)) & set(missing)
    if abandoned or dropped:
        missing = [floor for floor in missing if floor not in dropped]
    else:
        found = {**(r.get("records") or {}), **(found or {})}
    rows = sorted(rows + [row for row in r.get("measured") or [] if row.get("floor") in missing],
                  key=lambda row: row.get("floor"))
    for name, value in (("measured", rows), ("records", found), ("logCut", cut), ("logUnsettled", unsettled)):
        r.pop(name, None)
        if value:
            r[name] = value
    return count


def _run_badges(data: dict, steam_id: str) -> list | None:
    """The badges the game gave the uploader (id and rarity), None when the file has no list."""
    try:
        players = data.get("players") or []
        i = run.local_player_index(data, steam_id)
        return run_records.badges(players[i] if 0 <= i < len(players) else {})
    except Exception:  # noqa: BLE001
        return None


_KNOWN_IDS = Path(__file__).with_name("known_ids.json")
MAX_HELD_IDS = 200  # distinct IDs an upload's held runs are tallied by
MAX_HELD_OTHER = 100  # distinct held IDs no known mod accounts for
MAX_HELD_MODS = 50
_known = None
# A character, card or relic as a run names it, for instance "CARD.STRIKE_IRONCLAD".
# Mods name theirs in their own ways ("CHARACTER.CLOUD-CLOUD"), so anything up to the quote.
_GAME_ID_RE = re.compile(r'"((?:CHARACTER|CARD|RELIC)\.[^"\\]+)"')
# An event the run visited: a whole string "EVENT.X" (a room's model_id), anywhere in the run.
_EVENT_ID_RE = re.compile(r'"(EVENT\.[A-Z0-9_]+)"')


def known_ids() -> frozenset | None:
    """Every core character, card, relic and event ID (tools/build_known_ids.py), built from the
    game data when the bundle is made; in the repo, cut from it on the spot. None with
    neither: then nothing is held, rather than every run."""
    global _known
    if _known is None:
        try:
            _known = frozenset(json.loads(_KNOWN_IDS.read_text(encoding="utf-8")))
        except (OSError, ValueError):
            try:
                sys.path.append(str(Path(__file__).resolve().parents[3] / "tools"))
                import build_known_ids
                _known = frozenset(build_known_ids.load(with_builds=True))
            except (OSError, ValueError, ImportError, IndexError):
                _known = frozenset()
    return _known or None


_GAME_VERSION = Path(__file__).with_name("game_version.json")


def game_version() -> str | None:
    """The game version our card data is from ("v0.114.0"), written into the bundle from
    data_provenance.json. None when the bundle has none (or in the repo): the digest then
    leaves out its "Card data" line."""
    try:
        v = json.loads(_GAME_VERSION.read_text(encoding="utf-8")).get("gameVersion")
    except (OSError, ValueError, AttributeError):
        return None
    return v if isinstance(v, str) and v else None


def snapshot_builds() -> list[str] | None:
    """The builds that have a game-data snapshot, written into the bundle beside the game version.
    None when the bundle doesn't list them (an older bundle): the digest then judges coverage by
    the game version alone."""
    try:
        v = json.loads(_GAME_VERSION.read_text(encoding="utf-8")).get("snapshots")
    except (OSError, ValueError, AttributeError):
        return None
    if not isinstance(v, list):
        return None
    return [b for b in v if isinstance(b, str) and b]


def _version_key(v) -> tuple:
    """"v0.114.0" as (0, 114, 0), for comparing builds numerically."""
    return tuple(int(n) for n in re.findall(r"\d+", v if isinstance(v, str) else ""))


def unknown_ids(data: dict, known: frozenset | None = None) -> set[str]:
    """The characters, cards, relics and events in a run that aren't core game content: from
    a mod, or from a patch newer than our game data. Every player's, in co-op, since a
    modded teammate means a modded game. Events are checked only when the known IDs list
    some (a table built without event_catalog.json has none).

    A run is never held for its build alone. When its build has no game-data snapshot (newer than
    the newest, or between two, with no approved mapping) and the run lists no mod that changes
    gameplay (a hand upload lists no mods at all), its unknown IDs are the new game's own: nothing is
    held, and the run draws them as placeholders until the snapshot ships. On a build we do
    have a snapshot for, or with a gameplay mod, unknown IDs hold the run as before (the modded-content
    filter)."""
    known = known_ids() if known is None else known
    if not known:
        return set()
    found = set(_GAME_ID_RE.findall(json.dumps(data.get("players") or [])))
    if any(k.startswith("EVENT.") for k in known):
        found |= set(_EVENT_ID_RE.findall(json.dumps(data.get("map_point_history") or [])))
    unknown = {m for m in found if m not in known}
    if unknown and _no_snapshot(data.get("build_id"), known) and not _gameplay_mod(data):
        return set()
    return unknown


def _no_snapshot(build, known: frozenset) -> bool:
    """True when the bundle has game-data snapshots and this build is neither one of them, nor
    approved, nor older than the first (an older build draws with the earliest data). The snapshot
    set is worked out once per `known` (builds.snapshot_info)."""
    return game_builds.has_no_snapshot(build, known)


_gameplay_mod = modded.gameplay_mod


def _tally_sources(held: dict, unknown: set, data) -> None:
    """One held run's IDs split for the digest (known_mods.py): the mods named, the IDs no mod
    accounts for (their own cap, so mod IDs can't crowd them out) and the runs held for mod
    content only."""
    other, mods = held.setdefault("other", {}), held.setdefault("mods", set())
    try:
        known = known_ids()
        sources = {i: known_mods.source(i, data, known) for i in unknown}
    except Exception as e:  # noqa: BLE001 -- only the digest's wording depends on it
        print(json.dumps({"mod_tally_failed": type(e).__name__}))
        sources = dict.fromkeys(unknown)  # listed as unknown, never as mod content
    for i, mod in sorted(sources.items()):
        if mod is None:
            if i in other or len(other) < MAX_HELD_OTHER:
                other[i] = other.get(i, 0) + 1
            else:
                held["otherMore"] = True
        elif mod in mods or len(mods) < MAX_HELD_MODS:
            mods.add(mod)
        else:
            held["modsMore"] = True
    held["modRuns"] = held.get("modRuns", 0) + all(sources.values())


def _ends_before_floor_three(parsed: dict) -> bool:
    return parsed.get("floor") in (0, 1, 2)


def spool_upload(body: bytes, steam_id: str, spool: Spool,
                 held: dict | None = None,
                 keep_telemetry: bool = True,
                 rejected_why: list | None = None,
                 guarded: set | None = None,
                 versions=None,
                 crashed: list | None = None,
                 reject_notes: list | None = None) -> tuple[int, int, int, int]:
    """Parse every run in the upload into the spool; returns (count good,
    count rejected, count that looked like .run files at all -- rejected ones
    included, since a run the parser can't handle yet may be the parser's
    fault). A `rejected_why` list, when given, gets the unsafe_path of each
    parsed run check_safe refused (never a value). A `reject_notes` list, when given, gets the
    owner-only detail of rejected runs (rejects.py). A run naming a character, card or relic the game data doesn't know
    is held (also a build between two game-data snapshots with no mapping): left out, counted in
    `held` ({"runs": n, "ids": {id: runs}, "ts": {start times}}; it adds up across calls and counts
    a start time once), and kept in raw/ for a rebuild once the game data has it. `keep_telemetry` False
    (a rebuild, which never writes telemetry) still reads each run's cleaned log
    for its measured rows and records, but doesn't store it. A run the parser refuses
    on purpose (no integer `ascension`) is rejected and logged by start time and
    reason; a `guarded` set, when given, gets its start time so a rebuild can keep the
    run's existing record. A `crashed` list, when given, gets an entry per rejected line that raised
    unexpectedly, as against one refused on purpose (RunRejected, check_safe). A run is never held for its game version: a `versions` registry
    (game_builds.Registry), when given, tags each run confirmed or unverified."""
    good, rejected, run_shaped, skipped_early = 0, 0, 0, 0
    if versions is not None:
        # Pass one: every run's Steam build claim, before any run is tagged, so a history run that
        # comes earlier in the file than the run that confirms its version is judged with it.
        for line in iter_upload_lines(body):
            if b"steam_build" not in line:
                continue
            try:
                d = json.loads(line, parse_constant=lambda c: None)
                if isinstance(d, dict):
                    versions.confirmed(d.get("build_id"), d.get("steam_build"))
            except (ValueError, TypeError, RecursionError):
                continue
    for line_number, line in enumerate(iter_upload_lines(body), start=1):
        if line_number > MAX_RUNS_PER_UPLOAD:
            raise IngestError(413, "too_many_runs", f"At most {MAX_RUNS_PER_UPLOAD} runs per upload.")
        parsed = None
        data = None
        error = None
        try:
            data = json.loads(line, parse_constant=lambda c: None)
            if not isinstance(data, dict):
                raise ValueError("not an object")
            # The mod's own account of the run, kept apart from the history the
            # parser rebuilds: never merged into a profile, never counted.
            telemetry = data.pop("telemetry", None)
            # Whether the mod left co-op partners' Steam IDs in the run: false when
            # the player's upload config strips them. Not part of a .run file, so
            # it is read here and put on the parsed run below.
            ids_shared = data.pop("multiplayerIdsShared", None)
            if "start_time" in data and "players" in data:
                run_shaped += 1
            parsed = run.parse_run_data(data, steam_id=steam_id)
            # Only co-op runs have partners; absent means shared (a .run file from
            # the site, or a mod from before the setting, always carried the IDs).
            if parsed.get("mp"):
                parsed["multiplayerIdsShared"] = ids_shared is not False
                parsed["partySeats"] = [seat if check_safe(seat, 2) else None
                                        for seat in parsed["partySeats"]]
            ts = parsed.get("ts")
            ok = (isinstance(ts, int) and not isinstance(ts, bool) and TS_MIN <= ts <= TS_MAX
                  and check_safe(parsed))
        except run.RunRejected as e:
            ok, error = False, e
            start = data.get("start_time") if isinstance(data, dict) else None
            start = start if isinstance(start, int) and not isinstance(start, bool) else None
            print(json.dumps({"run_rejected": start, "reason": e.reason}))
            if guarded is not None and start is not None:
                guarded.add(start)
        except (ValueError, TypeError, KeyError, AttributeError, IndexError, RecursionError) as e:
            ok, error = False, e
            if crashed is not None:
                crashed.append(type(e).__name__)
        if ok and _ends_before_floor_three(parsed):
            skipped_early += 1
            continue
        unknown = unknown_ids(data) if ok else set()
        if ok and not unknown:
            unknown = set(modded.offgame_ids(data))  # names content the game does not have
            if unknown:
                spool.hold_offgame(ts, unknown)
        if unknown:
            if held is not None:
                # The tally adds up across calls (a rebuild passes the same dict for every
                # upload) and counts a run once, by its start time, however many copies there are.
                seen_ts = held.setdefault("ts", set())
                if ts not in seen_ts:
                    seen_ts.add(ts)
                    held["runs"] = len(seen_ts)
                    ids = held.setdefault("ids", {})
                    for i in unknown:
                        # Echoed into the result, the log and the digest email: check_safe has
                        # already held every string to SAFE_STRING_RE; this caps how many.
                        if i in ids or len(ids) < MAX_HELD_IDS:
                            ids[i] = ids.get(i, 0) + 1
                    _tally_sources(held, unknown, data)
            continue
        if ok:
            if versions is not None:
                if versions.confirmed(parsed.get("build"), data.get("steam_build")):
                    parsed["versionStatus"] = "confirmed"  # beta-info-ok: a label; the run is kept either way
                else:
                    parsed["versionStatus"] = "unverified"  # beta-info-ok: a label; the run is kept either way
                    versions.note_unverified(parsed.get("build"))
            cleaned = clean_telemetry(telemetry)
            spool.count_events(parsed["ts"], len((cleaned or {}).get("log") or []), parsed.get("logHealth"))
            if cleaned:
                if keep_telemetry:
                    spool.add_telemetry(ts, cleaned)
                # What each fight did, read once here and kept on the run, so the page
                # draws its energy and card-draw charts without fetching the log.
                cut = {}
                final = _final_log(cleaned, parsed)
                unsettled = []
                rows = _measured_rows(cleaned, parsed, cut=cut, final=final, unsettled=unsettled)
                if unsettled:
                    parsed["logUnsettled"] = unsettled
                if rows:
                    parsed["measured"] = rows
                if cut:
                    parsed["logCut"] = cut  # why a fight has no row; the run page says where the turn stats stop
                # The run's largest numbers, read from the same log (the Run records panel).
                found = _run_records(cleaned, data, steam_id, final=final)
                if found:
                    parsed["records"] = found
            # The game's win badges come from the .run file itself, log or no log.
            earned = _run_badges(data, steam_id)
            if earned is not None:
                parsed["badges"] = earned
            spool.add(parsed)
            seen = snapshots.read_record(data)  # owner-only; never put on the run
            if seen:
                spool.snap[ts] = seen
                spool.health[ts] = (seen[0], health.run_flags(parsed))
            if parsed.get("mp"):
                shared = parsed.get("multiplayerIdsShared") is not False
                spool.add_coop(ts, parsed.get("seed"), coop_entry(data, parsed, steam_id) if shared else None)
            good += 1
        else:
            rejected += 1
            if reject_notes is not None:
                try:  # diagnostics only: never changes what the upload does
                    _note_reject(reject_notes, data, parsed, error)
                except Exception as e:  # noqa: BLE001
                    print(json.dumps({"reject_note_failed": type(e).__name__}))
            if rejected_why is not None and isinstance(parsed, dict):
                try:
                    why = unsafe_path(parsed)
                except RecursionError:
                    why = None
                if why:
                    rejected_why.append(why)
    return good, rejected, run_shaped, skipped_early


# ---------------------------------------------------------------------------
# Storage + merge
# ---------------------------------------------------------------------------

def blob_key(slug: str) -> str:
    return f"users/{slug}.json.gz"


def month_key(slug: str, month: str) -> str:
    return f"users/{slug}/{month}.json.gz"


def id_key(steam_id: str) -> str:
    return f"ids/{steam_id}.json.gz"


def raw_key(steam_id: str, upload_id: str, now: float, *, mod: bool = False) -> str:
    stamp = datetime.fromtimestamp(now, timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    suffix = ".mod.ndjson.gz" if mod else ".ndjson.gz"
    return f"raw/{steam_id}/{stamp}-{upload_id}{suffix}"


def result_key(upload_id: str) -> str:
    return f"users/_uploads/{upload_id}.json.gz"


def telemetry_key(steam_id: str, ts: int) -> str:
    """A run's per-turn telemetry, kept away from the profile: it is only wanted
    when someone opens that run, and it is the mod's own account of what
    happened, so it never has to be part of the history the site rebuilds."""
    return f"telemetry/{steam_id}/{ts}.json.gz"


TELEMETRY_MAX_FIGHTS = 80
TELEMETRY_MAX_TURNS = 40
TELEMETRY_MAX_CARDS = 40
TELEMETRY_MAX_POWERS = 40
TELEMETRY_MAX_NAME = 64
# Match the mod collector so accepted long fights keep their closing events.
TELEMETRY_MAX_EVENTS = 200_000
TELEMETRY_MAX_ARGS = 32
TELEMETRY_MAX_LIST = 240
TELEMETRY_MAX_DEPTH = 6
MAX_SAFE_INT = 2 ** 53


def _sanitize(value, depth: int = 0):
    """Any JSON the mod sends, bounded. Deep because a turn snapshot is objects
    inside objects, but bounded at every level: this arrives from a game process.
    Hot path (over a million events per heavy player): json only yields exact
    dict/list/str/int/float/bool/None, so those are matched by `type(x) is` and
    scalars are settled inline, without a call; anything else takes the isinstance
    route below so a subclass is still read the same way."""
    if depth > TELEMETRY_MAX_DEPTH:
        return None
    t = type(value)
    if t is str:
        return value[:TELEMETRY_MAX_NAME]
    if t is bool:
        return value
    if t is int:
        return value if -MAX_SAFE_INT < value < MAX_SAFE_INT else 0
    if t is dict:
        deeper = depth + 1
        if deeper > TELEMETRY_MAX_DEPTH:
            return {}  # every child is past the depth limit, so dropped
        out = {}
        for k, v in islice(value.items(), TELEMETRY_MAX_ARGS):
            tv = type(v)
            if tv is int:
                clean = v if -MAX_SAFE_INT < v < MAX_SAFE_INT else 0
            elif tv is str:
                clean = v[:TELEMETRY_MAX_NAME]
            else:
                clean = _sanitize(v, deeper)
            if clean is not None:
                out[str(k)[:TELEMETRY_MAX_NAME]] = clean
        return out
    if t is list:
        deeper = depth + 1
        if deeper > TELEMETRY_MAX_DEPTH:
            return []
        out = []
        for x in value[:TELEMETRY_MAX_LIST]:
            tx = type(x)
            if tx is int:
                clean = x if -MAX_SAFE_INT < x < MAX_SAFE_INT else 0
            elif tx is str:
                clean = x[:TELEMETRY_MAX_NAME]
            else:
                clean = _sanitize(x, deeper)
            if clean is not None:
                out.append(clean)
        return out
    if t is float:
        return value if math.isfinite(value) and abs(value) < 1e9 else 0
    if value is None:
        return None
    # Not something json.loads makes: the original reading, subclasses included.
    if isinstance(value, bool):
        return value
    if isinstance(value, int):
        return value if abs(value) < 2 ** 53 else 0
    if isinstance(value, float):
        return value if math.isfinite(value) and abs(value) < 1e9 else 0
    if isinstance(value, str):
        return value[:TELEMETRY_MAX_NAME]
    if isinstance(value, list):
        return [v for v in (_sanitize(x, depth + 1) for x in value[:TELEMETRY_MAX_LIST])
                if v is not None]
    if isinstance(value, dict):
        out = {}
        for k, v in list(value.items())[:TELEMETRY_MAX_ARGS]:
            clean = _sanitize(v, depth + 1)
            if clean is not None:
                out[str(k)[:TELEMETRY_MAX_NAME]] = clean
        return out
    return None


def _whole(v) -> int:
    """An event's counter: the int itself, 0 for anything else (a bool included)."""
    return v if isinstance(v, int) and not isinstance(v, bool) else 0


def clean_event_log(obj) -> dict | None:
    """
    The mod's v3 telemetry: every event a run produced, kept whole because the
    reading of an event is decided later, outside the game. Only the shape is
    checked and the values are bounded -- this arrives from a game process, so it
    is untrusted input like the rest of the upload -- and nothing is summed or
    interpreted here, so a wrong reading later costs a re-derive, not another run.

    Nothing about fights is dropped here. A fight the player quit and replayed (closed by a
    `restart` event, or an attempt that never ended with another fight after it) is recorded
    for private study and stays in this copy, which is never public. Every
    public reader cuts it itself, from the same events: `derive_telemetry.attempt_marks`,
    `eligible_fights` and `public_events`.
    """
    if not isinstance(obj, dict) or obj.get("v") != 3:
        return None
    log = obj.get("log")
    if not isinstance(log, list):
        return None

    out = []
    append = out.append
    max_name = TELEMETRY_MAX_NAME
    for e in log[:TELEMETRY_MAX_EVENTS]:
        if not isinstance(e, dict):
            continue
        kind = e.get("k")
        kind = kind[:max_name] if isinstance(kind, str) else ""
        if not kind:
            continue
        a = e.get("a")
        args = (_sanitize(a) if a else None) or {}
        q, f, t = e.get("q"), e.get("f"), e.get("t")
        ev = {"q": q if type(q) is int else _whole(q),
              "f": f if type(f) is int else _whole(f),
              "t": t if type(t) is int else _whole(t),
              "k": kind, "a": args if isinstance(args, dict) else {}}
        if "f" not in e:
            ev["f"] = None  # absent stays absent: an untagged event is owned by the fight it sits in
        append(ev)
    truncated = bool(obj.get("truncated")) or len(log) > len(out)
    if not out:
        return None
    cleaned = {"v": 3, "log": out, "truncated": truncated}
    # Self-check findings, sent only by a mod with its debug switch on (testers). Kept as
    # sent, bounded like everything else, and never read by the site.
    health = _sanitize(obj.get("health"))
    if isinstance(health, dict) and health:
        cleaned["health"] = health
    return cleaned


def clean_telemetry(obj) -> dict | None:
    """
    Either kind of telemetry the mod has sent: the v3 event log, or the v1/v2
    per-turn summary. The summaries are still accepted and still readable, but
    they carry a reading baked in at capture time (v1's damage taken is a third of
    what was really taken), so the log is what new runs send.
    """
    if isinstance(obj, dict) and obj.get("v") == 3:
        return clean_event_log(obj)
    return clean_telemetry_summary(obj)


def clean_telemetry_summary(obj) -> dict | None:
    """
    The mod's older per-turn telemetry, cut down to the shape the reports read:
    fights, each with its encounter, HP and turns; each turn with its counters,
    the cards it held and drew, its powers. Anything else is dropped, and
    anything that isn't that shape is refused -- it arrives from a game process,
    so it is untrusted input like any other. A fight keeps its place even when it
    has no turns, because these are read alongside the run's own fight list.
    """
    if not isinstance(obj, dict) or obj.get("v") not in (1, 2):
        return None
    fights = obj.get("fights")
    if not isinstance(fights, list):
        return None

    def num(v) -> int:
        return v if isinstance(v, int) and not isinstance(v, bool) else 0

    def name(v) -> str:
        return v[:TELEMETRY_MAX_NAME] if isinstance(v, str) else ""

    def names(v) -> list[str]:
        return [name(x) for x in v[:TELEMETRY_MAX_CARDS]] if isinstance(v, list) else []

    out = []
    for f in fights[:TELEMETRY_MAX_FIGHTS]:
        if not isinstance(f, dict):
            continue
        turns = []
        for t in (f.get("turns") or [])[:TELEMETRY_MAX_TURNS]:
            if not isinstance(t, dict):
                continue
            powers = t.get("powers") if isinstance(t.get("powers"), dict) else {}
            turns.append({
                "n": num(t.get("n")), "e": num(t.get("e")), "es": num(t.get("es")), "star": num(t.get("star")),
                "dmg": num(t.get("dmg")), "taken": num(t.get("taken")), "blk": num(t.get("blk")),
                "bgn": num(t.get("bgn")), "orbs": num(t.get("orbs")), "ee": num(t.get("ee")),
                "drawn": names(t.get("drawn")), "played": names(t.get("played")), "hand": names(t.get("hand")),
                "powers": {name(k): num(v) for k, v in list(powers.items())[:TELEMETRY_MAX_POWERS]},
            })
        out.append({"enc": name(f.get("enc")), "hp0": num(f.get("hp0")), "hp1": num(f.get("hp1")), "turns": turns})
    return {"v": obj["v"], "fights": out} if out else None


# ---------------------------------------------------------------------------
# Co-op links: the same game, as each player in it uploaded it
# ---------------------------------------------------------------------------
#
# Every player in a co-op game saves their own copy of it, on their own PC's clock,
# so the copies' start times differ (by seconds when the clocks agree, by anything
# when one is off). What ties them together for certain is the party's Steam IDs,
# which a run carries only when its uploader shared them (the mod's
# shareMultiplayerIds), and which are never published. So:
#
#   coop/<seed>.json.gz          private: {"v": 1, "runs": [{"slug", "ts", "i", "ids",
#                                "party", "asc", "mode", "won", "floor"}]}, one entry per
#                                uploaded copy whose uploader shared the IDs
#   users/<slug>/_coop.json.gz   public: {"v": 1, "runs": {"<ts>": {"i", "with":
#                                [{"slug", "ts", "i"}]}}}, each of that profile's
#                                co-op runs that another profile has a copy of
#
# Copies of one game have the same party Steam IDs and seed, and, since the party
# shares one map, the same characters in the same order, ascension, mode, result
# and floor (coop_bucket). One copy each in a bucket is one game. When a group played
# the same seed more than once with the same outcome, copies are paired by start
# time, corrected by how far apart the two players' clocks have been on their other
# games, and left unlinked when the pairing isn't clear (_pair_copies). A link needs
# both copies listed, so it only exists where both players shared their IDs. Whoever
# uploads a copy refreshes the links of every profile in that game, so it doesn't
# matter who uploads first, or whether the others had a profile yet.

COOP_MAX_SKEW = 6 * 3600  # seconds; past this, after correcting for the clocks, not the same game
COOP_CLEAR_MARGIN = 60    # seconds; how much nearer the chosen copy must be than the runner-up


def coop_key(seed: str) -> str:
    return f"coop/{seed}.json.gz"


def links_key(slug: str) -> str:
    return f"users/{slug}/_coop.json.gz"


def _norm_steam_id(value) -> str | None:
    """A Steam ID as the copies can compare it. Some game builds write it as a
    float64, rounding the last digit or two, so every copy's IDs are rounded the
    same way before they are compared (the IDs are never shown, only matched)."""
    if isinstance(value, bool):
        return None
    try:
        n = int(float(value))
    except (TypeError, ValueError, OverflowError):
        return None
    return str(n) if n > 0 else None


def coop_entry(data: dict, parsed: dict, steam_id: str) -> dict | None:
    """A co-op run's entry for coop/<seed>, or None when it can't be matched: a
    party Steam ID is missing (stripped by the uploader's config, or a save
    without them), the uploader isn't in the party, or the run has no seed."""
    players = data.get("players") or []
    ids = [_norm_steam_id(p.get("id")) if isinstance(p, dict) else None for p in players]
    seed = parsed.get("seed")
    if len(ids) < 2 or None in ids or _norm_steam_id(steam_id) not in ids:
        return None
    if not (isinstance(seed, str) and seed and SAFE_STRING_RE.match(seed)):
        return None
    return {"ts": parsed["ts"], "seed": seed, "i": run.local_player_index(data, steam_id),
            "ids": sorted(set(ids)), "party": list(parsed.get("party") or []),
            "asc": parsed.get("asc"), "mode": parsed.get("mode"),
            "won": bool(parsed.get("won")), "floor": parsed.get("floor")}


def coop_bucket(e: dict) -> str:
    """What every copy of one game shares (the seed is the file it's in)."""
    return json.dumps([e["ids"], e.get("party"), e.get("asc"), e.get("mode"), e.get("won"), e.get("floor")])


def _clock_offset(links: dict, other: str) -> float:
    """How far `other`'s clock has run ahead of this profile's, from the games
    they're already linked on (the median, so one odd pair doesn't move it)."""
    gaps = sorted(w["ts"] - int(ts) for ts, link in links.items()
                  for w in link.get("with", []) if w["slug"] == other)
    return gaps[len(gaps) // 2] if gaps else 0


def _pair_copies(mine: list[dict], theirs: list[dict], offset: float) -> dict:
    """Which of `theirs` is the same game as each of `mine` (ts -> entry), all in
    one bucket. One each is one game. Otherwise each pair has to be the nearest
    for both copies, after correcting for the clocks, and clearly nearer than the
    runner-up on either side; anything less clear stays unlinked."""
    if len(mine) == 1 and len(theirs) == 1:
        gap = abs(theirs[0]["ts"] - offset - mine[0]["ts"])
        return {mine[0]["ts"]: theirs[0]} if gap <= COOP_MAX_SKEW else {}
    def gap(m, t):
        return abs(t["ts"] - offset - m["ts"])
    pairs = {}
    for m in mine:
        near = sorted(theirs, key=lambda t: gap(m, t))
        t = near[0]
        back = sorted(mine, key=lambda x: gap(x, t))
        if back[0] is not m or gap(m, t) > COOP_MAX_SKEW:
            continue
        if len(near) > 1 and gap(m, near[1]) - gap(m, t) < COOP_CLEAR_MARGIN:
            continue
        if len(back) > 1 and gap(back[1], t) - gap(m, t) < COOP_CLEAR_MARGIN:
            continue
        pairs[m["ts"]] = t
    return pairs


def _update_coop(store, slug: str, entries: list[dict], drop=()) -> None:
    """List a profile's co-op runs in coop/<seed> (replacing its old entries for
    the same runs), take off the (seed, ts) in `drop`, and refresh the public links
    of every profile in those games."""
    by_seed = {}
    for e in entries:
        by_seed.setdefault(e["seed"], ([], set()))[0].append({k: v for k, v in e.items() if k != "seed"})
    for seed, ts in drop:
        by_seed.setdefault(seed, ([], set()))[1].add(ts)
    def one_seed(item):
        """Rewrite one seed's file; returns (seed, gone, old + new runs, the runs of this
        profile that were replaced)."""
        seed, (add, gone) = item
        key = coop_key(seed)
        replaced = {e["ts"] for e in add} | gone
        for _ in range(MERGE_RETRIES):
            got = store.get(key)
            old = _unpack(got[0])["runs"] if got else []
            new = [r for r in old if r["slug"] != slug or r["ts"] not in replaced]
            new += [{**e, "slug": slug} for e in add]
            new.sort(key=lambda r: (r["ts"], r["slug"]))
            if new == old:
                break
            try:
                if new:
                    store.put(key, _pack({"v": 1, "runs": new}), {}, got[2] if got else None)
                elif got:
                    store.delete(key)
                break
            except StoreConflict:
                continue
        else:
            raise IngestError(503, "busy", "Co-op links are busy. Try again shortly.")
        return seed, gone, old + new, replaced

    refresh = {}  # slug -> {seed: ts to take off its links}
    # Each seed is its own file, so they are rewritten side by side.
    for seed, gone, both, replaced in _parallel(one_seed, sorted(by_seed.items())):
        # Everyone who may have shared a game with these runs, before or after this change.
        buckets = {coop_bucket(r) for r in both if r["slug"] == slug and r["ts"] in replaced}
        for r in both:
            if r["slug"] != slug and coop_bucket(r) in buckets:
                refresh.setdefault(r["slug"], {}).setdefault(seed, set())
        refresh.setdefault(slug, {}).setdefault(seed, set()).update(gone)
    # Likewise each profile's links file is its own object.
    _parallel(lambda item: _refresh_links(store, *item), sorted(refresh.items()))


# Threads for the S3 round trips of one profile's co-op update and raw uploads.
IO_THREADS = 16


def _parallel(fn, items, threads: int = IO_THREADS) -> list:
    """[fn(item) for item in items], run `threads` at a time when there is more than
    one; results come back in the order of `items`, and the first failure (in that
    order) is raised."""
    items = list(items)
    if len(items) < 2:
        return [fn(i) for i in items]
    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(max_workers=min(threads, len(items))) as pool:
        return list(pool.map(fn, items))


def _refresh_links(store, member: str, seeds: dict) -> None:
    """Rewrite one profile's public links for its runs on these seeds from
    coop/<seed> as it stands. The seed files are read after the links file, and
    the write is conditional on that read, so a concurrent upload of the same
    game can't leave an older view on top."""
    key = links_key(member)
    for _ in range(MERGE_RETRIES):
        got = store.get(key)
        before = _unpack(got[0]).get("runs", {}) if got else {}
        runs = dict(before)
        # The seed files, fetched side by side (still after the links file was read).
        recs = _parallel(lambda seed: store.get(coop_key(seed)), sorted(seeds))
        for (seed, gone), rec in zip(sorted(seeds.items()), recs):
            for ts in gone:
                runs.pop(str(ts), None)
            listed = _unpack(rec[0])["runs"] if rec else []
            by_bucket = {}
            for e in listed:
                by_bucket.setdefault(coop_bucket(e), {}).setdefault(e["slug"], []).append(e)
            for slugs in by_bucket.values():
                mine = slugs.get(member, [])
                found = {e["ts"]: [] for e in mine}
                for other, theirs in slugs.items():
                    if other == member:
                        continue
                    for ts, t in _pair_copies(mine, theirs, _clock_offset(before, other)).items():
                        found[ts].append(t)
                for e in mine:
                    others = found[e["ts"]]
                    if others:
                        runs[str(e["ts"])] = {"i": e["i"], "with": [
                            {"slug": o["slug"], "ts": o["ts"], "i": o["i"]}
                            for o in sorted(others, key=lambda o: (o["i"], o["slug"]))]}
                    else:
                        runs.pop(str(e["ts"]), None)
        if runs == before and (got or not runs):
            return
        try:
            store.put(key, _pack({"v": 1, "runs": dict(sorted(runs.items()))}), {}, got[2] if got else None)
            return
        except StoreConflict:
            continue
    raise IngestError(503, "busy", "Co-op links are busy. Try again shortly.")


def _coop_runs(runs) -> list[tuple[str, int]]:
    """(seed, ts) of the co-op runs among these, for taking them off coop/."""
    return [(r["seed"], r["ts"]) for r in runs if r.get("mp") and isinstance(r.get("seed"), str) and r["seed"]]


def _withhold_assisted(coop: list, drop: list, runs) -> tuple[list, list]:
    """(co-op entries, (seed, ts) to take off) without the profile's own runs from an auto-play game: only
    the player's own entry goes, a partner's copy of the same game stays listed and counted. `runs` are
    the profile's stored runs (the flag is sticky across copies, see merge_runs)."""
    flagged = [r for r in runs if run.run_is_assisted(r)]
    if not flagged:
        return coop, drop
    gone = {r["ts"] for r in flagged}
    off = _coop_runs(flagged)
    return [e for e in coop if e["ts"] not in gone], list(dict.fromkeys([*drop, *off]))


def refresh_profile_links(store, steam_id: str, timings: dict | None = None) -> dict:
    """Only a player's multiplayer links (users/<slug>/_coop.json.gz), refreshed from
    coop/<seed> as it stands, for every multiplayer run on their stored months.
    Nothing is parsed and no month, summary, coop/ or index object is written. This is
    the second rebuild pass: after the first has listed every player's runs in coop/,
    the links of games whose copies are ambiguous can use the clock gaps learned from
    the games that did link. Returns {"slug", "multiplayerRuns", "seeds"};
    IngestError 404 "no_profile" when there is no profile."""
    with _Clock(timings, "read_summary"):
        slug, _, doc = _read_profile(store, steam_id)
    if doc is None:
        raise IngestError(404, "no_profile", f"No profile for {steam_id}.")
    seeds, count = set(), 0
    for _, runs in _timed(stored_months(store, slug, doc), timings, "read_months"):
        found = _coop_runs(runs)
        count += len(found)
        seeds.update(seed for seed, _ in found)
    with _Clock(timings, "links"):
        _refresh_links(store, slug, {seed: set() for seed in seeds})
    return {"slug": slug, "multiplayerRuns": count, "seeds": len(seeds)}


def steam_limit_key(steam_id: str) -> str:
    return f"limits/steam/{steam_id}.json.gz"


def mod_limit_key(steam_id: str) -> str:
    return f"limits/mod/{steam_id}.json.gz"


def ip_limit_key(ip: str) -> str:
    """Keyed by a hash, not the address itself. Bare IPv4 hashes can be
    brute-forced, so this only keeps addresses out of plain sight in a
    private bucket."""
    try:
        addr = ipaddress.ip_address(ip)
        if addr.version == 6:
            addr = ipaddress.ip_network(f"{ip}/64", strict=False)
        ip = str(addr)
    except ValueError:
        pass
    return f"limits/ip/{hashlib.sha256(ip.encode()).hexdigest()[:32]}.json.gz"


def _pack(obj) -> bytes:
    return gzip.compress(json.dumps(obj, separators=(",", ":")).encode("utf-8"), compresslevel=6, mtime=0)


def _unpack(raw: bytes):
    return json.loads(gzip.decompress(raw))


def _read_index(store) -> tuple[list[dict], str | None]:
    got = store.get(INDEX_KEY)
    return (_unpack(got[0]).get("players", []), got[2]) if got else ([], None)


def _claim_slug(store, steam_id: str, name: str, data: bytes, meta: dict) -> str:
    """
    Create a first-time player's profile under the first free slug for their
    name and record it against their Steam ID. Creating the profile with a
    must-not-exist write is what reserves the slug, so two new players with
    the same name can't both get it.
    """
    taken = {p["slug"] for p in _read_index(store)[0]}
    base, n, tries = slugify(name), 1, 0
    while True:
        slug = base if n == 1 else f"{base}-{n}"
        n += 1
        if slug in taken:
            continue
        try:
            store.put(blob_key(slug), data, meta, None)
            break
        except StoreConflict:  # created since the index was written
            tries += 1
            if tries >= MAX_SLUG_TRIES:
                raise IngestError(503, "busy", "Couldn't set up your profile. Try again shortly.")
    try:
        store.put(id_key(steam_id), _pack({"slug": slug}), {}, None)
    except StoreConflict:
        # This player's first upload from another tab won the race; give the
        # slug back rather than leave a second, orphaned copy.
        store.delete(blob_key(slug))
        raise IngestError(409, "conflict", "Another upload for this profile landed at the same time. Try again.")
    return slug


# Stored with every month tally; a cached tally without it (or with an older number) was
# counted before auto-play runs were left out and is recomputed (_tallies_for).
TALLY_VERSION = 2


def month_tally(runs: list[dict]) -> dict:
    """The roster figures of one month's runs (see run_totals). Runs from a game with an
    auto-play mod loaded are left out of every figure, including "n", the runs counted."""
    out = {"v": TALLY_VERSION, "n": 0, "wins": 0, "a10": 0, "low": 0, "dread": 0, "last": 0, "chars": {}}
    for r in runs:
        if run.run_is_assisted(r):
            continue
        out["n"] += 1
        out["last"] = max(out["last"], int(r.get("ts") or 0))
        cell = out["chars"].setdefault(r.get("char"), [None, 0])
        if not r.get("won"):
            continue
        out["wins"] += 1
        mode = r.get("mode")
        if r.get("asc") == 10 and mode in ("standard", "dread"):
            out["a10"] += 1
        if mode == "standard" and isinstance(r.get("asc"), int) and r["asc"] < 10:
            out["low"] += 1
        if mode == "dread":
            out["dread"] += 1
            cell[1] = 1
        elif mode == "standard" and isinstance(r.get("asc"), int):
            if cell[0] is None or r["asc"] > cell[0]:
                cell[0] = r["asc"]
    return out


def run_totals(tallies) -> dict:
    """A player's roster figures from their per-month tallies (month_tally).
    wins: won runs, all modes; a10: won asc-10 runs, standard or dread;
    low: won standard-mode runs below asc 10; dread: won dread runs; last: newest run's ts; chars: {character: [highest
    asc of a won standard run or None, 1 if a dread run was won]}; n: runs counted (the player
    list's run count; a run from an auto-play game is in none of these)."""
    out = {"n": 0, "wins": 0, "a10": 0, "low": 0, "dread": 0, "last": 0, "chars": {}}
    for t in tallies:
        for k in ("n", "wins", "a10", "low", "dread"):
            out[k] += t.get(k, 0)
        out["last"] = max(out["last"], t.get("last", 0))
        for c, (asc, dread) in t.get("chars", {}).items():
            cur = out["chars"].setdefault(c, [None, 0])
            if asc is not None and (cur[0] is None or asc > cur[0]):
                cur[0] = asc
            cur[1] = max(cur[1], dread)
    out["chars"] = dict(sorted(out["chars"].items()))
    return out


def _tallies_for(store, slug: str, months, known: dict) -> dict:
    """month -> tally for every month in `months`: from `known` where it has
    one, otherwise read from the month file (a profile from before tallies
    needs this once; the summary written next keeps them). A known tally
    not stamped with TALLY_VERSION (written before a figure was added) counts as missing."""
    out = {}
    for m in months:
        if m in known and known[m].get("v") == TALLY_VERSION:
            out[m] = known[m]
        else:
            got = store.get(month_key(slug, m))
            out[m] = month_tally(_unpack(got[0])["runs"] if got else [])
    return out


def _update_index(store, slug: str, name: str, runs: int, now: float, totals: dict | None = None,
                  keep_updated: bool = False) -> None:
    """Upsert this player into the public list. Best effort: the profile is
    already saved, and the next upload rewrites this entry anyway. `totals`
    is run_totals() of their history; without it the roster figures already
    in the entry are kept. keep_updated leaves an existing "updated" alone."""
    for _ in range(INDEX_RETRIES):
        players, etag = _read_index(store)
        old = next((p for p in players if p["slug"] == slug), {})
        players = [p for p in players if p["slug"] != slug]
        entry = {k: old[k] for k in ("wins", "a10", "low", "dread", "last", "chars") if k in old}
        entry.update(totals or {})
        counted = entry.pop("n", None)  # runs that count; the list shows these, not every stored run
        if counted is not None:
            if counted == 0:
                return _drop_from_index(store, slug)  # nothing to count: auto-play games only, or no runs left
            runs = counted
        updated = old["updated"] if keep_updated and "updated" in old else int(now)
        players.append({"slug": slug, "name": name, "runs": runs, "updated": updated, **entry})
        players.sort(key=lambda p: p["slug"])
        try:
            store.put(INDEX_KEY, _pack({"v": 1, "players": players}), {}, etag)
            return
        except StoreConflict:
            continue
    print(json.dumps({"warning": "index_update_failed", "slug": slug}))


def _drop_from_index(store, slug: str) -> None:
    """Take a player off the public list (their profile and month files stay reachable by link)."""
    for _ in range(INDEX_RETRIES):
        players, etag = _read_index(store)
        if all(p["slug"] != slug for p in players):
            return
        try:
            store.put(INDEX_KEY, _pack({"v": 1, "players": [p for p in players if p["slug"] != slug]}), {}, etag)
            return
        except StoreConflict:
            continue
    print(json.dumps({"warning": "index_update_failed", "slug": slug}))


def reindex_players(store, report=None) -> int:
    """Fill every index entry's roster figures from the month files, without
    re-parsing anything or touching a profile (tools/rebuild_profiles.py
    --index; a rebuild does the same as it goes). "updated" is kept. Returns
    the number of entries written."""
    players, _ = _read_index(store)
    done = 0
    for p in players:
        got = store.get(blob_key(p["slug"]))
        if got is None:
            continue
        doc = _unpack(got[0])
        tallies = [month_tally(runs) for _, runs in stored_months(store, p["slug"], doc)]
        _update_index(store, p["slug"], p["name"], p["runs"], p.get("updated", 0), run_totals(tallies),
                      keep_updated=True)
        done += 1
        if report:
            report(p["slug"])
    return done


# ---------------------------------------------------------------------------
# Site-wide stats: running totals, updated from each upload's new runs only
# ---------------------------------------------------------------------------
#
# Every figure is a sum ([runs, wins] pairs, counts, minutes) or a best-so-far
# record, so an upload's new runs make a small tally that's added onto the
# totals without rereading anyone's history. Solo and multiplayer runs are
# counted apart, since their win rates aren't comparable; solo follows the
# dashboard's Solo filter, which leaves out daily, Blitz and custom runs (Dread is standard rules at a
# higher difficulty, so it counts), in
# co-op too (they only count in allRuns). Card and relic counts are kept raw for
# every id, and the home page ranks them. Adding a new figure means recounting once with
# tools/rebuild_stats.py.

MODES = ("solo", "multi")
PAIR_KEYS = ("chars", "cards", "relics")
# picks[char][kind][id] = [obtained, wins of obtained, bought, wins of bought, offers,
# wins when skipped, granted, wins of granted, shop offers, wins of shop offers not picked], for the Cards and Relics pages' "all players"
# favourites and columns. "Obtained" is every time the character got the card or relic;
# "granted" the ones that were no recorded choice (run.py's "granted" rows), so picks from an
# offer are obtained - granted. "Bought" leaves granted ones out. A row with "void" (on the shop
# shelf but not affordable, or voted for at a multiplayer chest and not got) counts nowhere. Totals recounted before
# offers were kept carry four numbers, older ones seven or eight; the page reads the missing as unknown.
# picks[char]["events"][event id] = {"v": visits, "o": {option: [taken, wins, {grant: n}]}}:
# each mystery event visit (the run's "events"), the option taken, the wins of those runs
# and what the node recorded the option handing over, for the Events page's "all players".
# m["actPicks"][act][picks | asc[cohort]] holds the same picks tables (cards and relics only,
# no events) restricted to the offers made in that act; see _act_offers.
# "h" counts visits with ordered history. "s" counts picks and wins by decision
# stage, with visit-wide grant counts attached to the first decision only.
# Slots 8 and 9 are the shop's share of slots 0-7: 8 = shop offers (every counted shop row, picked or not),
# 9 = wins of shop offers not picked. A shop row is type "shop" and neither "reward" nor "granted"; its buys and
# their wins are slots 2 and 3. Card rewards are the total minus the shop: offers q4-q8, picks q0-q6-q2, pick wins
# q1-q7-q3, skip wins q5-q9. shopVersion says slots 8 and 9 are complete, which only a total counted from empty has.
PICK_SLOTS = 10
SHOP_VERSION = 1
# The published "pickSlots" stays at the layout pages opened before slot 7 check for; givenVersion
# says slot 7 is complete, which only a total counted from empty has.
PUBLISHED_PICK_SLOTS = 7
GIVEN_VERSION = 1
ASC_PICK_VERSION = 1
# actPicks (the same pick tallies split by act) exist only in a total counted from empty.
ACT_PICK_VERSION = 1
LAST_ACT = 3
# Bump when the reading of an event log changes what a run publishes: tools/power_curve/
# derive_telemetry.py, fight_hp.py, kept.py, measured.py or records.py (a test pins their text and says when). The
# deploy treats it as a rebuild input, re-deriving every run's per-floor numbers and records
# from its stored log (tools/rebuild_profiles.py --measured), or a parser bump that rebuilds every
# profile, which recomputes them from the raw uploads, so a published month never keeps what an
# older reading wrote.
DERIVATION_VERSION = 5  # 2: costs and junk come from the run's own game build (unknown builds leave them out); 3: a turn's damage counts overkill, like the largest hit; 4: a fight whose log was cut off (logHealth, an err event, or an open fight with later combats) gets no row, and the run gets a logCut note; 5: only damage to living enemies counts (fight_hp.py: no allies, dead bodies or HP the game removed), a turn a player took back doesn't count, and a party log with no seats gets no turn records
EVENTS_VERSION = 1
# Bumped when which runs the pick tallies skip changes, so a recount is due (see _ancient_offers_whole).
# 2: Touch of Orobas' starter upgrade (Black Blood...) is a relic handed over, not an offered one
# (run.ancient_handed_over), so its offer, pick and skip counts change.
# 3: runs from a game with an auto-play mod loaded (run.ASSISTED_MOD_IDS) are left out of every site-wide figure, seed
# list and player-list count; the recount (stats, seeds and the player list) is the whole change: no parser bump.
# 4: relic picks count real choices apart from relics merely obtained (slot 7, "void" rows left out, bought
# without granted ones, a partial Ancient node's relic counts as granted), and seed files mark "void" rows.
# 5: card rows count real choices too (parser v35): a shop card out of reach is "void", and a "reward" row (a
# reward screen's pick at a shop) is offered and picked but not bought.
# 6: shop offers and the wins of those not picked are counted apart (slots 8 and 9), so card rewards and shops split.
OFFERS_VERSION = 6
PICK_KINDS = (("cards", "cardsOffered"), ("relics", "relicsOffered"))
# picks[char]["cardsSince"][id]: the same slots as picks[char]["cards"][id], counting only the runs of a build at
# or after the card's last change (card_versions.json, tools/build_card_versions.py), beta builds included, for
# the Cards page's "Only runs since each card's last change". Only cards with a recorded change have one; the rest
# read "cards". It sits among the kinds, so ascension cohorts, acts and merges carry it. A recount is due when
# SINCE_VERSION or card_versions.json changes (tools/deploy.py). When the counting rule changes, raise
# CARDS_SINCE_MIN_VERSION in js/cards-page.js too.
SINCE_VERSION = 2   # 2: beta builds count
CARD_VERSIONS_FILE = Path(__file__).with_name("card_versions.json")
_BUILD_RX = re.compile(r"v?(\d+)\.(\d+)\.(\d+)")
_since_rules: list = []


def _build_key(build):
    """'v0.113.1' -> 113001 (tools/game_builds.build_key, which a test pins this to); None when it has none."""
    m = _BUILD_RX.match(build or "") if isinstance(build, str) else None
    return int(m[1]) * 1_000_000 + int(m[2]) * 1000 + int(m[3]) if m else None


def counts_since(build, since) -> bool:
    """Whether a run of `build` counts toward a card last changed in `since`: it has a version, is not
    older than the change (a beta build counts like any other) and its build has game data (a snapshot
    or an approved mapping, or is older than the first snapshot): a build without can't be placed
    against a card's change history yet, and counts again once its snapshot deploys and the profiles
    are rebuilt. The Cards page's own-runs rule (js/cards-page.js runCountsSince)
    is the same; a test pins them together."""
    key, floor = _build_key(build), _build_key(since)
    if key is None or floor is None or key < floor:
        return False
    known = known_ids()
    return not (known and _no_snapshot(build, known))


def _repo_copy(name_parts) -> Path | None:
    """The repo's own copy of a bundled file (tools, tests), or None when this module is not that deep in a
    repo (in Lambda it is /var/task/handler.py, which has no third parent)."""
    parents = Path(__file__).resolve().parents
    return parents[3].joinpath(*name_parts) if len(parents) > 3 else None


def since_rules():
    """(card id -> build of its last change), read once. Bundled next to this module; only when a
    bundled file is missing, and not in Lambda, the repo's own copy (tools, tests). In Lambda a missing or
    unreadable file raises, naming it, rather than quietly giving nothing a since tally."""
    if not _since_rules:
        in_lambda = bool(os.environ.get("AWS_LAMBDA_FUNCTION_NAME"))
        here = CARD_VERSIONS_FILE
        path = here
        if not path.exists() and not in_lambda:
            path = _repo_copy(("card_versions.json",)) or here
        try:
            out = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as e:
            if in_lambda:
                raise RuntimeError(f"{here.name} is missing or unreadable in the Lambda bundle ({path}): {e}") from e
            out = {}
        _since_rules.append(out)
    return _since_rules[0]


def _empty_mode() -> dict:
    return {"runs": 0, "wins": 0, "minutes": 0, "chars": {}, "cards": {}, "relics": {},
            "killers": {}, "records": {}, "picks": {}}


def _partial_ancient_offers(offered: dict) -> set:
    """The (floor, encounter) of every Ancient node whose offer was recorded as only the relic taken.
    An Ancient always offers at least three, and profiles from before the parser kept every option
    (before v8) list just the one picked: counted as an offer they would read as a pick every time
    and as a skip never, so these nodes are left out of the offer and skip tallies, and the relic
    taken counts only as obtained (granted)."""
    seen: dict = {}
    for locs in offered.values():
        for loc in locs:
            if loc.get("type") == "ancient" and not loc.get("granted"):
                seen[(loc.get("floor"), loc.get("enc"))] = seen.get((loc.get("floor"), loc.get("enc")), 0) + 1
    return {key for key, n in seen.items() if n == 1}


def _tally_picks(picks: dict, r: dict, won: bool) -> None:
    by_kind = picks.setdefault(r.get("char") or "UNKNOWN", {})
    for kind, field in PICK_KINDS:
        by_id = by_kind.setdefault(kind, {})
        offered = r.get(field) or {}
        if kind == "relics":   # a record parsed before v19 lists Touch of Orobas' upgrade as an offered relic
            offered = run.ancient_handed_over(offered, r.get("char"))
        partial = _partial_ancient_offers(offered) if kind == "relics" else ()
        versions = since_rules() if kind == "cards" else {}
        for item_id, locs in offered.items():
            since = by_kind.setdefault("cardsSince", {}) if (
                item_id in versions and counts_since(r.get("build"), versions[item_id])) else None
            for loc in locs:
                if loc.get("void"):   # no choice was to be had: neither offered nor skipped
                    continue
                if loc.get("type") == "ancient" and (loc.get("floor"), loc.get("enc")) in partial:
                    if not loc.get("picked"):
                        continue
                    loc = {**loc, "granted": True}
                for q in ([by_id.setdefault(item_id, [0] * PICK_SLOTS)]
                          + ([since.setdefault(item_id, [0] * PICK_SLOTS)] if since is not None else [])):
                    if loc.get("granted"):
                        # obtained without a recorded choice: no offer or skip
                        q[6] += 1
                        q[7] += won
                    else:
                        q[4] += 1
                    shop = loc.get("type") == "shop" and not loc.get("granted") and not loc.get("reward")
                    q[8] += shop
                    if not loc.get("picked"):
                        q[5] += won
                        q[9] += won and shop
                        continue
                    q[0] += 1
                    q[1] += won
                    if shop:
                        q[2] += 1
                        q[3] += won
    for event_id, opt, grants, *history in r.get("events") or []:
        ev = by_kind.setdefault("events", {}).setdefault(event_id, {"v": 0, "o": {}})
        ev["v"] += 1
        o = ev["o"].setdefault(opt, [0, 0, {}])
        o[0] += 1
        o[1] += won
        for g in grants:
            o[2][g] = o[2].get(g, 0) + 1
        if history:
            ev["h"] = ev.get("h", 0) + 1
            stages = ev.setdefault("s", {})
            first = True
            for _, stage, choice in history[0]:
                if stage:
                    pair = stages.setdefault(stage, {}).setdefault(choice, [0, 0, {}])
                    pair[0] += 1
                    pair[1] += won
                    if first:
                        for g in grants:
                            pair[2][g] = pair[2].get(g, 0) + 1
                        first = False


def _act_offers(r: dict) -> dict:
    """{act: a run-shaped dict holding only that act's offers} for the per-act pick tallies.
    An offer belongs to the act of its floor in the run's timeline; a boss reward counts toward
    the next act, and one after the last boss (no next act) is left out, as is an offer whose
    floor the timeline doesn't have. Ancient nodes sit on one floor, so their offers stay whole."""
    timeline = r.get("timeline") or []
    out: dict = {}
    for field in (f for _, f in PICK_KINDS):
        for item_id, locs in (r.get(field) or {}).items():
            for loc in locs:
                floor = loc.get("floor")
                if type(floor) is not int or not 0 <= floor < len(timeline):
                    continue
                node = timeline[floor]
                act = node.get("act")
                if type(act) is not int:
                    continue
                if node.get("type") == "boss":
                    act += 1
                if act > LAST_ACT:
                    continue
                view = out.setdefault(act, {"char": r.get("char"), "build": r.get("build")})
                view.setdefault(field, {}).setdefault(item_id, []).append(loc)
    return out


def _tally_act_picks(acts: dict, r: dict, won: bool, cohort: str) -> None:
    """Add a run's offers onto m["actPicks"], whole-run and under its ascension cohort."""
    for act, view in _act_offers(r).items():
        into = acts.setdefault(str(act), {"picks": {}, "asc": {}})
        _tally_picks(into["picks"], view, won)
        _tally_picks(into["asc"].setdefault(cohort, {}), view, won)


def empty_stats() -> dict:
    # pickSlots says the picks carry offers too: only a total counted from empty
    # has it, so one recounted before offers were kept never reads as complete.
    # eventsVersion likewise: events are only complete in a total counted from empty.
    return {"v": 1, "pickSlots": PUBLISHED_PICK_SLOTS, "givenVersion": GIVEN_VERSION,
            "shopVersion": SHOP_VERSION, "ascPickVersion": ASC_PICK_VERSION,
            "actPickVersion": ACT_PICK_VERSION, "eventsVersion": EVENTS_VERSION,
            "sinceVersion": SINCE_VERSION, "allRuns": 0, **{m: _empty_mode() for m in MODES}}


def _bump(pairs: dict, key, won: bool) -> None:
    pair = pairs.setdefault(key, [0, 0])
    pair[0] += 1
    pair[1] += won


def _offer_fastest(records: dict, rec: dict) -> None:
    old = records.get("fastestWin")
    if old is None or rec["mins"] < old["mins"]:
        records["fastestWin"] = rec


def tally(runs: list[dict], slug: str) -> dict:
    stats = empty_stats()
    for r in runs:
        # Runs that stop this early are abandoned and should not count as losses.
        if _ends_before_floor_three(r):
            continue
        # A game with an auto-play mod loaded says nothing about play: it feeds no site-wide figure.
        if run.run_is_assisted(r):
            continue
        stats["allRuns"] += 1
        if r.get("mode") in ("daily", "blitz", "custom"):
            continue
        elif r.get("mp"):
            m = stats["multi"]
        else:
            m = stats["solo"]
        won = bool(r.get("won"))
        mins = r.get("mins") or 0
        m["runs"] += 1
        m["wins"] += won
        m["minutes"] += mins
        _bump(m["chars"], r.get("char") or "UNKNOWN", won)
        for cid in {c.get("id") for c in r.get("finalDeck") or []} - {None}:
            _bump(m["cards"], cid, won)
        for rid in {c.get("id") for c in r.get("finalRelics") or []} - {None}:
            _bump(m["relics"], rid, won)
        _tally_picks(m["picks"], r, won)
        asc = r.get("asc")
        cohort = ("dread" if r.get("mode") == "dread" else str(asc)
                  if type(asc) is int and asc >= 0 else "unknown")
        grouped = m.setdefault("ascPicks", {}).setdefault(cohort, {"chars": {}, "picks": {}})
        _bump(grouped["chars"], r.get("char") or "UNKNOWN", won)
        _tally_picks(grouped["picks"], r, won)
        _tally_act_picks(m.setdefault("actPicks", {}), r, won, cohort)
        fights = r.get("fights") or []
        if not won and fights and fights[-1].get("won") is False and fights[-1].get("enc"):
            enc = fights[-1]["enc"]
            m["killers"][enc] = m["killers"].get(enc, 0) + 1
        if won and mins > 0:
            _offer_fastest(m["records"], {"slug": slug, "char": r.get("char"), "mins": mins, "ts": r.get("ts")})
    return stats


def _merge_picks(total: dict, delta: dict) -> None:
    for char, kinds in delta.items():
        for kind, by_id in kinds.items():
            into = total.setdefault(char, {}).setdefault(kind, {})
            if kind == "events":
                for event_id, ev in by_id.items():
                    have = into.setdefault(event_id, {"v": 0, "o": {}})
                    have["v"] += ev["v"]
                    if "h" in ev:
                        have["h"] = have.get("h", 0) + ev["h"]
                        stages = have.setdefault("s", {})
                        for stage, choices in ev["s"].items():
                            options = stages.setdefault(stage, {})
                            for choice, (n, w, grants) in choices.items():
                                pair = options.setdefault(choice, [0, 0, {}])
                                pair[0] += n
                                pair[1] += w
                                for g, count in grants.items():
                                    pair[2][g] = pair[2].get(g, 0) + count
                    for opt, (n, w, grants) in ev["o"].items():
                        o = have["o"].setdefault(opt, [0, 0, {}])
                        o[0] += n
                        o[1] += w
                        for g, c in grants.items():
                            o[2][g] = o[2].get(g, 0) + c
                continue
            for item_id, q in by_id.items():
                have = into.setdefault(item_id, [0] * PICK_SLOTS)
                have.extend([0] * (PICK_SLOTS - len(have)))  # a total from before offers, slot 7 or slots 8 and 9
                for i, n in enumerate(q):
                    have[i] += n


def _merge_act_picks(acts: dict, delta: dict) -> None:
    for act, grouped in delta.items():
        into = acts.setdefault(act, {"picks": {}, "asc": {}})
        _merge_picks(into["picks"], grouped["picks"])
        for cohort, picks in grouped["asc"].items():
            _merge_picks(into["asc"].setdefault(cohort, {}), picks)


def split_acts(stats: dict) -> dict:
    """Take the per-act picks out of a tally or total (what is stored as users/_stats.json.gz
    keeps the layout it had before them) and return them as the users/_stats_acts.json.gz document."""
    version = stats.pop("actPickVersion", None)
    # givenVersion and shopVersion go to both files: a total that lacks one gives the acts none either.
    given = {k: stats[k] for k in ("givenVersion", "shopVersion") if k in stats}
    return {"v": 1, "actPickVersion": version, **given,
            **{m: {"actPicks": stats.get(m, {}).pop("actPicks", {})} for m in MODES}}


def empty_acts() -> dict:
    return {"v": 1, "actPickVersion": ACT_PICK_VERSION, "givenVersion": GIVEN_VERSION,
            "shopVersion": SHOP_VERSION,
            **{m: {"actPicks": {}} for m in MODES}}


def merge_acts(total: dict, delta: dict) -> dict:
    if total.get("actPickVersion") == ACT_PICK_VERSION:
        for m in MODES:
            _merge_act_picks(total.setdefault(m, {}).setdefault("actPicks", {}),
                             delta.get(m, {}).get("actPicks", {}))
    return total


def merge_stats(total: dict, delta: dict) -> dict:
    total["allRuns"] = total.get("allRuns", 0) + delta.get("allRuns", 0)
    for mode in MODES:
        t, d = total.setdefault(mode, _empty_mode()), delta.get(mode, {})
        for k in ("runs", "wins", "minutes"):
            t[k] = t.get(k, 0) + d.get(k, 0)
        t["minutes"] = round(t["minutes"], 1)
        for k in PAIR_KEYS:
            pairs = t.setdefault(k, {})
            for key, (n, w) in d.get(k, {}).items():
                pair = pairs.setdefault(key, [0, 0])
                pair[0] += n
                pair[1] += w
        _merge_picks(t.setdefault("picks", {}), d.get("picks", {}))
        # Only a full recount can establish historical coverage.
        if total.get("ascPickVersion") == ASC_PICK_VERSION:
            cohorts = t.setdefault("ascPicks", {})
            for cohort, grouped in d.get("ascPicks", {}).items():
                into = cohorts.setdefault(cohort, {"chars": {}, "picks": {}})
                for char, (n, w) in grouped["chars"].items():
                    pair = into["chars"].setdefault(char, [0, 0])
                    pair[0] += n
                    pair[1] += w
                _merge_picks(into["picks"], grouped["picks"])
        if total.get("actPickVersion") == ACT_PICK_VERSION:
            _merge_act_picks(t.setdefault("actPicks", {}), d.get("actPicks", {}))
        killers = t.setdefault("killers", {})
        for enc, n in d.get("killers", {}).items():
            killers[enc] = killers.get(enc, 0) + n
        rec = d.get("records", {}).get("fastestWin")
        if rec:
            _offer_fastest(t.setdefault("records", {}), rec)
    return total


def _update_stats(store, delta: dict) -> None:
    """Add an upload's tally onto the public totals. Best effort, like the
    index: the profile is already saved, and a missed tally only leaves the
    totals a little short until the next rebuild."""
    acts = split_acts(delta)
    for _ in range(INDEX_RETRIES):
        got = store.get(STATS_KEY)
        total = _unpack(got[0]) if got else empty_stats()
        split_acts(total)  # a total from before the split may still hold them
        try:
            store.put(STATS_KEY, _pack(merge_stats(total, delta)), {}, got[2] if got else None)
            break
        except StoreConflict:
            continue
    else:
        print(json.dumps({"warning": "stats_update_failed", "runs": delta.get("allRuns")}))
        return
    # The per-act file is its own object, so its write can fail on its own; each write re-reads
    # and is conditional on its ETag, so a retry never adds the same upload twice. A failure
    # between the two leaves the acts a little short of the totals (never over) until a recount.
    # A missing file is not started from empty: only a recount counts it from the full history.
    for _ in range(INDEX_RETRIES):
        got = store.get(ACTS_KEY)
        if got is None:
            return
        try:
            store.put(ACTS_KEY, _pack(merge_acts(_unpack(got[0]), acts)), {}, got[2])
            return
        except StoreConflict:
            continue
    print(json.dumps({"warning": "acts_update_failed", "runs": delta.get("allRuns")}))


# ---------------------------------------------------------------------------
# Seed index: what each seeded run offered, for the Seeds page's "all players"
# ---------------------------------------------------------------------------
#
# users/<slug>/_seeds.json.gz holds, for each of a player's runs that has a
# seed, just what the seed search needs (the run's seed, character, result,
# ascension and the fields the shared filters read, plus every card and relic
# it was offered, where, and whether it was taken). The page fetches these
# only when the toggle is switched on, so searching everyone's seeds costs one
# small file per player, not their whole history. It is a copy of what the
# month files already hold: tools/rebuild_stats.py rewrites it from them.
# A location is [floor, node type, encounter, picked 0/1], plus a 1 when the relic was obtained without
# a recorded choice ("granted": elite or chest relics, Capsule contents, Touch of Orobas' upgrade;
# run.ancient_handed_over). A "void" row (no choice to be had) is [floor, type, enc, 0, 0, 1]. Cards an event or Ancient
# put straight in the deck use the same shape under "g", separate from the "o" offer data.

def seeds_key(slug: str) -> str:
    return f"users/{slug}/_seeds.json.gz"


def _seed_locs(offered: dict | None) -> dict:
    return {item_id: [[l.get("floor"), l.get("type"), l.get("enc"), int(bool(l.get("picked")))]
                      + ([1] if l.get("granted") else [0, 1] if l.get("void") else []) for l in locs]
            for item_id, locs in (offered or {}).items()}


def seed_entry(r: dict) -> dict | None:
    if not r.get("seed"):
        return None
    e = {"s": r["seed"], "c": r.get("char"), "w": int(bool(r.get("won"))), "t": r["ts"],
         "a": r.get("asc"), "b": r.get("build"), "o": _seed_locs(r.get("cardsOffered")),
         "r": _seed_locs(run.ancient_handed_over(r.get("relicsOffered") or {}, r.get("char")))}
    if r.get("eventCardsGained"):
        e["g"] = _seed_locs(r["eventCardsGained"])
    for short, field in (("p", "mp"), ("m", "mode"), ("x", "mods")):
        if r.get(field):
            e[short] = r[field]
    return e


def seed_entries(runs: list[dict]) -> list[dict]:
    return [entry for r in runs if not _ends_before_floor_three(r) and not run.run_is_assisted(r)
            and (entry := seed_entry(r))]


def merge_seeds(have: list[dict], new: list[dict]) -> list[dict]:
    """A player's entries with new ones added by ts; a run already there is replaced."""
    by_ts = {e["t"]: e for e in have}
    by_ts.update({e["t"]: e for e in new})
    return [by_ts[t] for t in sorted(by_ts)]


def _update_seeds(store, slug: str, entries: list[dict]) -> None:
    """Add an upload's seeded runs to the player's seed file. Best effort like
    the stats: a missed update only leaves the file short until the next rebuild."""
    if not entries:
        return
    for _ in range(INDEX_RETRIES):
        got = store.get(seeds_key(slug))
        doc = _unpack(got[0]) if got else {"v": 1, "runs": []}
        merged = merge_seeds(doc["runs"], entries)
        if got and merged == doc["runs"]:
            return  # nothing new; don't rewrite the file
        try:
            store.put(seeds_key(slug), _pack({"v": 1, "runs": merged}), {}, got[2] if got else None)
            return
        except StoreConflict:
            continue
    print(json.dumps({"warning": "seeds_update_failed", "slug": slug, "runs": len(entries)}))


# ---------------------------------------------------------------------------
# Handing out upload URLs
# ---------------------------------------------------------------------------

def authorize(steam_id: str, ip: str, store, presign, now: float | None = None) -> dict:
    """
    Check the limits for a signed-in player (session.py has already checked
    the session), then hand out a presigned POST for one new raw/ object. Storage-agnostic, like the rest: `store` provides
        get(key) -> (bytes, last_modified_epoch, etag, metadata) or None
        put(key, bytes, metadata, if_match_etag or None for "must not exist")
            raising StoreConflict if that precondition fails
        delete(key), list(prefix) -> [key, ...]
    and `presign(key, max_bytes, expires_seconds)` returns {"url", "fields"}.

    Gamma only: the account named in UPLOAD_CHECK_STEAM_ID (the release check's
    synthetic one) skips the per-IP limit, neither read nor written. The
    per-account cooldown still caps it.
    """
    now = time.time() if now is None else now
    per_ip = steam_id != os.environ.get("UPLOAD_CHECK_STEAM_ID")
    got_ip = store.get(ip_limit_key(ip)) if per_ip else None
    ip_times = [t for t in (_unpack(got_ip[0]).get("times", []) if got_ip else []) if now - t < IP_WINDOW_SECONDS]
    if per_ip and len(ip_times) >= IP_UPLOADS_PER_HOUR:
        raise IngestError(429, "rate_limited", "Too many uploads from your network. Try again in an hour.")

    require_allowed_steam_id(steam_id)
    got = store.get(steam_limit_key(steam_id))
    if got and now - _unpack(got[0]).get("at", 0) < COOLDOWN_SECONDS:
        raise IngestError(429, "cooldown", "You just uploaded. Wait a minute and try again.")
    try:
        store.put(steam_limit_key(steam_id), _pack({"at": now}), {}, got[2] if got else None)
        if per_ip:
            store.put(ip_limit_key(ip), _pack({"times": ip_times + [now]}), {}, got_ip[2] if got_ip else None)
    except StoreConflict:
        raise IngestError(409, "conflict", "Another upload started at the same time. Try again.")

    # The slug lets the page skip runs the profile already has, on any device.
    record = store.get(id_key(steam_id))
    upload_id = secrets.token_urlsafe(12)
    return {"uploadId": upload_id, "maxBytes": UPLOAD_MAX_BYTES,
            "slug": _unpack(record[0])["slug"] if record else None,
            **presign(raw_key(steam_id, upload_id, now), UPLOAD_MAX_BYTES, UPLOAD_URL_SECONDS)}


def _mod_player(body: dict, verify=None) -> str:
    """
    The SteamID64 a request from the mod is for: the claimed id, once Steam
    has confirmed the ticket is that same account's.
    """
    steam_id = body.get("steamId") if isinstance(body, dict) else None
    if not isinstance(steam_id, str) or not STEAM_ID_RE.match(steam_id):
        raise IngestError(400, "bad_request", "Expected a steamId and a ticket.")
    if (verify or verify_ticket)(body.get("ticket")) != steam_id:
        raise IngestError(401, "bad_ticket", "That ticket belongs to a different Steam account.")
    require_allowed_steam_id(steam_id)
    return steam_id


def mod_runs(body: dict, store, verify=None) -> dict:
    """
    What the mod asks before backfilling: the ts of every run on the
    player's profile, so it sends only the runs the site doesn't have.
    Checked like authorize_mod(), but it hands out no upload and isn't
    counted against the upload limits. Read from the profile summary only,
    never the month files.
    """
    steam_id = _mod_player(body, verify)
    slug, _, doc = _read_profile(store, steam_id)
    if doc is None:
        return {"slug": slug, "runs": []}
    if doc.get("v", 1) < 2:
        return {"slug": slug, "runs": sorted(r["ts"] for r in doc.get("runs", []))}
    return {"slug": slug, "runs": sorted(ts for month in doc.get("months", {}).values() for ts in month)}


def authorize_mod(body: dict, store, presign, now: float | None = None,
                  verify=None) -> dict:
    """
    authorize() for the game mod: the same answer, for {"steamId", "ticket"}
    instead of a browser sign-in (see _mod_player()).
    """
    now = time.time() if now is None else now
    steam_id = _mod_player(body, verify)

    got = store.get(mod_limit_key(steam_id))
    times = [t for t in (_unpack(got[0]).get("times", []) if got else []) if now - t < MOD_WINDOW_SECONDS]
    if times and now - max(times) < MOD_COOLDOWN_SECONDS:
        raise IngestError(429, "cooldown", "You just uploaded. Wait a few seconds and try again.")
    if len(times) >= MOD_UPLOADS_PER_DAY:
        raise IngestError(429, "rate_limited", "Too many uploads today. Try again tomorrow.")
    try:
        store.put(mod_limit_key(steam_id), _pack({"times": times + [now]}), {}, got[2] if got else None)
    except StoreConflict:
        raise IngestError(409, "conflict", "Another upload started at the same time. Try again.")

    record = store.get(id_key(steam_id))
    upload_id = secrets.token_urlsafe(12)
    return {"uploadId": upload_id, "maxBytes": MOD_UPLOAD_MAX_BYTES,
            "slug": _unpack(record[0])["slug"] if record else None,
            **presign(raw_key(steam_id, upload_id, now, mod=True), MOD_UPLOAD_MAX_BYTES, UPLOAD_URL_SECONDS)}


# ---------------------------------------------------------------------------
# Processing an upload
# ---------------------------------------------------------------------------

def _read_profile(store, steam_id: str) -> tuple[str | None, str | None, dict | None]:
    """(slug, etag, profile summary) for a player; the summary is None if
    they have no profile."""
    record = store.get(id_key(steam_id))
    slug = _unpack(record[0])["slug"] if record else None
    existing = store.get(blob_key(slug)) if slug else None
    return (slug, existing[2], _unpack(existing[0])) if existing else (slug, None, None)


def _no_raw(doc: dict | None) -> set:
    """ts of the runs on a profile with no raw copy: every run, on a profile
    from before raw uploads were kept."""
    if doc is None:
        return set()
    if "noRaw" in doc:
        return set(doc["noRaw"])
    return {r["ts"] for r in doc.get("runs", [])}


def _total(doc: dict) -> int:
    return sum(len(ts) for ts in doc.get("months", {}).values())


def table_ids() -> frozenset | None:
    """The known IDs without the BUILD.* entries: the one form the digest, the stamps and the
    scoped-rebuild sidecar use. The builds only feed the hold decision (known_ids)."""
    known = known_ids()
    return frozenset(k for k in known if not k.startswith("BUILD.")) if known else None


def known_ids_digest() -> str | None:
    """sha256 of the known-ID table as the deploy hashes it (tools/deploy.py profile_rebuild_inputs):
    the sorted list without builds, compact JSON. None without a table."""
    known = table_ids()
    return hashlib.sha256(json.dumps(sorted(known), separators=(",", ":")).encode()).hexdigest() if known else None


def build_stamp(held_ids, capped: bool = False, offgame=()) -> dict | None:
    """What a profile was last built against, written into its summary as "built" together with
    "parser" (tools/rebuild_scope.py reads it to rebuild only the profiles a change can touch):
    the known-ID table's digest and every ID or "BUILD.x" a run was held for. `capped` when the
    held tally hit MAX_HELD_IDS, so the list may be short. `offgame` lists the IDs runs are held for
    by the wider check (modded.py): one turning up in either table gets the profile rebuilt. None
    without a table."""
    digest = known_ids_digest()
    if digest is None:
        return None
    out = {"known": digest, "held": sorted(held_ids), "capped": bool(capped)}
    if offgame:
        out["offgame"] = sorted(offgame)
    return out


def _merge_built(built: dict | None, held: dict, offgame: set = frozenset()) -> dict | None:
    """An upload's held IDs added to a summary's "built" stamp; a profile with no stamp stays
    without one (its next rebuild makes it)."""
    if not isinstance(built, dict) or not held.get("ids"):
        return built
    ids = held["ids"]
    out = {**built, "held": sorted(set(built.get("held", ())) | set(ids)),
            "capped": bool(built.get("capped")) or len(ids) >= MAX_HELD_IDS}
    if offgame:
        out["offgame"] = sorted(set(built.get("offgame", ())) | offgame)
    return out


def _stamp_held(store, slug: str, held: dict, offgame: set) -> None:
    """Record an upload's held IDs on the summary as soon as they are known: an upload that adds
    nothing writes no summary, and a rebuild releases held runs by what the stamp lists."""
    for _ in range(MERGE_RETRIES):
        got = store.get(blob_key(slug))
        doc = _unpack(got[0])
        built = _merge_built(doc.get("built"), held, offgame)
        if built == doc.get("built"):
            return
        try:
            store.put(blob_key(slug), _pack({**doc, "built": built}), {}, got[2])
            return
        except StoreConflict:
            continue
    raise IngestError(503, "busy", "Your profile is busy. Try again shortly.")


def _summary(name: str, months: dict, no_raw, parser: int, tally: dict | None = None,
             built: dict | None = None) -> dict:
    out = {"v": 2, "name": name, "parser": parser, "months": dict(sorted(months.items())),
           "noRaw": sorted(no_raw)}
    if built:  # see build_stamp; written with the summary, the last write of a rebuild
        out["built"] = built
    if tally is not None:  # month -> month_tally(), for the index's roster figures
        out["tally"] = dict(sorted(tally.items()))
    return out


def stored_months(store, slug: str, doc: dict, etags: dict | None = None):
    """Yield (month, runs) for every month on a profile, oldest first, one
    month in memory at a time. Reads a profile from before month files
    (v1, every run in the one file) too. Pass a dict as `etags` to have it
    filled with each month file's ETag as read (None when the file is
    missing); a v1 profile has no month files, so nothing is recorded."""
    if doc.get("v", 1) < 2:
        by_month = {}
        for r in doc.get("runs", []):
            by_month.setdefault(month_of(r["ts"]), []).append(r)
        yield from sorted(by_month.items())
        return
    for m in sorted(doc.get("months", {})):
        got = store.get(month_key(slug, m))
        if etags is not None:
            etags[m] = got[2] if got else None
        yield m, _unpack(got[0])["runs"] if got else []


# What a copy of a run can say that a poorer copy of the same run cannot. parse_run_data's fields that only a
# mod upload has are all listed here (test_reupload_keeps_data.py fails on a new one).
LOG_BLOCK = ("measured", "records", "logCut", "logUnsettled", "logHealth")  # read from the event log, taken together
LOG_FIGURES = ("measured", "records", "logCut", "logUnsettled")  # a copy with none of these has no log block
CARRIED_LISTS = {"help": ("helpEvery",), "maps": (), "mods": ()}  # list -> the fields that go with it
LIST_IDS = {"help": ("floor", "kind"), "maps": ("act",), "mods": ("id",)}  # what makes two entries the same one
LIST_ORDER = {"help": "floor", "maps": "act"}  # re-sorted by this when entries are added
# Left as the newer copy has them: they describe how that copy's own history rows were read.
NOT_CARRIED = ("installedGameVersion", "botHealth", "relicRolls", "shopLog")


def history_key(r: dict) -> list[tuple]:
    """What has to agree, floor by floor, for two copies of a run to be the same play."""
    return [(n.get("floor"), n.get("type"), n.get("enc"), n.get("hpBefore"), n.get("hpAfter"))
            for n in r.get("timeline") or []]


def same_play(a: dict, b: dict) -> bool:
    """Whether two copies of a run are the same play: one's history starts with the other's, and copies
    equally long don't differ in result."""
    old_way, new_way = history_key(a), history_key(b)
    shared = min(len(old_way), len(new_way))
    other_result = len(old_way) == len(new_way) and any(
        k in a and k in b and a[k] != b[k] for k in ("won", "end"))
    return old_way[:shared] == new_way[:shared] and not other_result


def _union(prev: list, new: list, name: str) -> tuple[list, bool]:
    """(both lists as one, whether anything came from prev). Entries are matched by LIST_IDS; for one in both,
    the side with more entries for it is taken, the newer on a tie."""
    def by_id(entries):
        out = {}
        for e in entries:
            out.setdefault(tuple(e.get(k) for k in LIST_IDS[name]), []).append(e)
        return out
    ours, theirs = by_id(new), by_id(prev)
    taken = {k for k, v in theirs.items() if len(v) > len(ours.get(k, ()))}
    if not taken:
        return new, False
    out = [e for k, v in {**ours, **{k: theirs[k] for k in taken}}.items() for e in v]
    order = LIST_ORDER.get(name)
    if order:
        out.sort(key=lambda e: e.get(order) or 0)
    return out, True


def _add_floors(prev: dict, new: dict, out: dict) -> None:
    """`out` gets prev's log block, plus what `new`, whose history goes further, has and prev lacks. Rows are
    added only past prev's last floor: a floor prev reached with no row was withheld by its fuller log."""
    rows = prev.get("measured") or []
    last = max((n["floor"] + 1 for n in prev.get("timeline") or []), default=0)  # node floors are 0-based, rows' 1-based
    rows = sorted(rows + [row for row in new.get("measured") or [] if row.get("floor") > last],
                  key=lambda row: row.get("floor"))
    found = dict(prev.get("records") or {})
    for k, v in (new.get("records") or {}).items():
        if found.get(k) is None:
            found[k] = v
    cut = prev.get("logCut") or new.get("logCut")
    if cut and cut.get("floor") in {row.get("floor") for row in rows}:
        cut = None
    unsettled = set(prev.get("logUnsettled") or ()) | {f for f in new.get("logUnsettled") or () if f > last}
    block = {"measured": rows, "records": found,
             "logCut": cut,
             "logUnsettled": sorted(unsettled - {row.get("floor") for row in rows}),
             "logHealth": prev.get("logHealth") or new.get("logHealth")}
    for name in LOG_BLOCK:
        out.pop(name, None)
        if block[name]:
            out[name] = block[name]


def combine(prev: dict, new: dict, poorer_log: bool = False) -> dict:
    """The record of a run that had `prev` and is sent again as `new`. The newer copy wins, except that:
    an older snapshot (its history stops short of prev's) changes nothing; and when the histories agree
    (one starts with the other), a copy with no log figures, or whose log has fewer events (`poorer_log`),
    keeps prev's log figures (adding those of floors only it has; a fuller log's lack of any is kept too), and help, maps and mods keep what either
    lists. Copies that went different ways, or are equally long with a different result, carry nothing.
    The auto-play flag stays in every case."""
    old_way, new_way = history_key(prev), history_key(new)
    out = new
    if same_play(prev, new):
        if len(new_way) < len(old_way):
            out = prev
        else:
            out = dict(new)
            if poorer_log or not any(k in new for k in LOG_FIGURES):
                if len(new_way) > len(old_way):
                    _add_floors(prev, new, out)
                elif poorer_log or any(k in prev for k in LOG_FIGURES):
                    for name in LOG_BLOCK:
                        out.pop(name, None)
                        if name in prev:
                            out[name] = prev[name]
            for name, along in CARRIED_LISTS.items():
                both, carried = _union(prev.get(name) or [], new.get(name) or [], name)
                if not carried:
                    continue
                out[name] = both
                for field in along:  # the newer copy's, else prev's
                    if field not in out and field in prev:
                        out[field] = prev[field]
    if (run.run_is_assisted(prev) or run.run_is_assisted(new)) and not run.run_is_assisted(out):
        out = {**out, "assisted": True}  # a copy without the mod list cannot un-flag the run
    return out


def merge_runs(old_runs: list[dict], new_runs: list[dict],
               poorer: set[int] = frozenset()) -> tuple[list[dict], list[dict], int]:
    """
    An upload's runs merged into a profile's by ts. Every copy is combined, in
    order, with what there is so far (see combine), so a parser fix reaches a
    run the next time it's sent and copies give the same result together or
    one upload at a time. `poorer` holds the positions in new_runs of copies
    whose log has fewer events than the stored one or an earlier copy.
    Returns (merged, added, count already there).
    """
    by_ts = {r["ts"]: r for r in old_runs}
    there = set(by_ts)
    seen = set()
    for i, r in enumerate(new_runs):
        prev = by_ts.get(r["ts"])
        by_ts[r["ts"]] = r if prev is None else combine(prev, r, i in poorer)
        seen.add(r["ts"])
    added = [by_ts[ts] for ts in dict.fromkeys(r["ts"] for r in new_runs) if ts not in there]
    return sorted(by_ts.values(), key=lambda r: r["ts"]), added, len(seen & there)


def _merge_month(store, slug: str, month: str, new_runs: list[dict],
                 poorer: set[int] = frozenset()) -> tuple[list[int], list[dict], int, bool]:
    """Merge runs into one month file. Returns (every ts now in the month,
    runs added, count already there, whether the file changed). The month's
    month_tally is left in `_merge_month.tally` and the month's stored runs in `_merge_month.merged`
    for the caller."""
    key = month_key(slug, month)
    for _ in range(MERGE_RETRIES):
        got = store.get(key)
        old = _unpack(got[0])["runs"] if got else []
        merged, added, already = merge_runs(old, new_runs, poorer)
        ts = [r["ts"] for r in merged]
        _merge_month.tally = month_tally(merged)
        _merge_month.merged = merged
        if merged == old:
            return ts, added, already, False
        try:
            store.put(key, _pack({"v": 2, "runs": merged}), {}, got[2] if got else None)
            return ts, added, already, True
        except StoreConflict:  # another upload wrote this month first: merge onto that
            continue
    raise IngestError(503, "busy", "Your profile is busy. Try again shortly.")


def migrate_profile(store, slug: str) -> bool:
    """Split a profile from before month files (v1: every run in
    users/<slug>.json.gz) into month files plus the summary. Month files go
    first, so the summary never lists one that isn't there. Returns whether
    there was anything to do; raises IngestError "conflict" if the profile
    changed meanwhile."""
    got = store.get(blob_key(slug))
    if got is None:
        return False
    doc = _unpack(got[0])
    if doc.get("v", 1) >= 2:
        return False
    months = {}
    for m, runs in stored_months(store, slug, doc):
        runs.sort(key=lambda r: r["ts"])
        _put_over(store, month_key(slug, m), _pack({"v": 2, "runs": runs}))
        months[m] = [r["ts"] for r in runs]
    summary = _summary(doc["name"], months, _no_raw(doc), doc.get("parser", 0))
    try:
        store.put(blob_key(slug), _pack(summary), {}, got[2])
    except StoreConflict:
        raise IngestError(409, "conflict", "The profile changed while it was being migrated. Try again.")
    return True


steam_branches = game_builds.steam_branches  # the one place Steam's branch list is asked; tests replace it


def new_registry(store, now: float | None = None) -> "game_builds.Registry":
    """The game-version registry for one upload or rebuild (builds.py), reading and writing
    builds/registry.json in `store`."""
    return game_builds.Registry(store, known_ids(), fetch=lambda: steam_branches(),
                                 now=(lambda: now) if now is not None else time.time, conflict=StoreConflict)


def _merge_upload(store, steam_id: str, body: bytes, now: float, lookup_name,
                   snap_runs: list | None = None, crashed: list | None = None,
                   accepted: list | None = None, reject_notes: list | None = None) -> dict:
    """Merge one upload into the player's profile. A `snap_runs` list, when given, gets
    (ended, mod version, snapshot record) of each run this upload added that the mod reported
    on, for snapshots.upload_note; nothing of it goes into the result or the profile.
    An `accepted` list, when given, gets the count of runs taken from the upload before
    anything of them is saved, so a later failure is known to be a failed build."""
    with Spool() as spool:
        held, why = {}, []
        versions = new_registry(store, now)
        good, rejected, run_shaped, skipped_early = spool_upload(body, steam_id, spool, held,
                                                                 rejected_why=why, versions=versions,
                                                                 crashed=crashed, reject_notes=reject_notes)
        versions.save()
        if not run_shaped:
            raise IngestError(400, "no_runs", "None of those files could be read as runs.")
        slug, etag, doc = _read_profile(store, steam_id)
        if doc is not None and doc.get("v", 1) < 2:
            migrate_profile(store, slug)
            slug, etag, doc = _read_profile(store, steam_id)
        result = {"status": "done", "slug": slug, "name": doc.get("name") if doc else None, "added": 0,
                  "duplicates": 0, "rejected": rejected, "total": _total(doc) if doc else 0}
        if skipped_early:
            result["skippedEarly"] = skipped_early
        if rejected and why:
            result["rejectedWhy"] = sorted(set(why))[:5]  # where check_safe refused; no values
        if versions.unverified:
            # Published and counted like any run, tagged Unverified; named here for the digest.
            result["unverified"] = dict(sorted(versions.unverified.items())[:20])
            print(json.dumps({"unverified_versions": result["unverified"], "steamId": steam_id}))
        if versions.conflicts:
            result["versionConflicts"] = versions.conflicts[:10]
        if held:
            # Held, not refused: raw/ keeps them, and tools/rebuild_profiles.py adds
            # them once the game data has what they name (see known_ids()).
            result["held"] = held["runs"]
            result["heldIds"] = sorted(held["ids"], key=lambda i: (-held["ids"][i], i))[:20]
            result["heldOther"] = sorted(held["other"], key=lambda i: (-held["other"][i], i))
            result["heldMods"] = sorted(held["mods"])
            result["heldByModsOnly"] = held["modRuns"]
            for flag, name in (("otherMore", "heldOtherMore"), ("modsMore", "heldModsMore")):
                if held.get(flag):
                    result[name] = True
            print(json.dumps({"held": held["runs"], "steamId": steam_id, "ids": result["heldIds"]}))
        if held and doc is not None:
            _stamp_held(store, slug, held, spool.offgame())
        if not good:
            return result
        if accepted is not None:
            accepted.append(good)

        # A player's name is only asked once there's something to save, so
        # junk uploads never reach Steam. A returning player keeps their old
        # name if Steam can't be asked; a new one can't be given an address
        # without one, so their slug is claimed (with an empty profile)
        # before any month is written under it.
        name = None
        if doc is None:
            name = clean_name(lookup_name(steam_id))
            if name is None:
                raise IngestError(502, "steam_unreachable", "Couldn't get your Steam name from Steam.")
            empty = _pack(_summary(name, {}, [], run.PARSER_VERSION))
            claimed = False
            if slug is None:
                try:
                    slug, claimed = _claim_slug(store, steam_id, name, empty, {}), True
                except IngestError as e:
                    if e.code != "conflict":
                        raise
                    # Their first upload from another tab claimed a slug first: use that one.
                    slug = _unpack(store.get(id_key(steam_id))[0])["slug"]
            if not claimed:  # a record whose profile isn't there (yet): create it in place
                try:
                    store.put(blob_key(slug), empty, {}, None)
                except StoreConflict:
                    pass

        # What each run's deck actually did, one small object per run, so the
        # site only pays for it when someone opens that run. Written before any public
        # month or summary: if the private write is busy (503), public state is untouched
        # and the retry publishes normally instead of finding months already written.
        logged = {}  # ts -> events of the log stored before this upload
        for ts, telemetry in spool.telemetry():
            logged[ts] = _keep_telemetry(store, telemetry_key(steam_id, ts), telemetry)

        # One month at a time: merged into its file, written, then dropped.
        months, changed = {}, False
        tallied = {}  # month -> month_tally of the months this upload touched
        # Every run of this upload as stored in its month file. A crash after the month write (the
        # summary, index, seeds and stats come after it) leaves a run stored but not in the summary, and
        # the retry sees it as a duplicate. Which of these runs this invocation publishes (stats, seeds)
        # is decided below by the summary's conditional write, never by what was read earlier.
        stored = []
        added_ts = set()
        listed = doc.get("months", {}) if doc is not None else {}
        builds = {}  # game build -> runs this upload added
        mod_health = []  # (mod version, health.run_flags) of each mod run this upload added
        for m in spool.months():
            runs = spool.runs(m)
            ts, added, already, wrote = _merge_month(store, slug, m, runs, spool.poorer(runs, logged))
            months[m] = ts
            tallied[m] = _merge_month.tally
            result["added"] += len(added)
            result["duplicates"] += already
            changed |= wrote
            for r in added:
                if snap_runs is not None and r["ts"] in spool.snap:
                    snap_runs.append((r["ts"], *spool.snap[r["ts"]]))
                if r["ts"] in spool.health:
                    mod_health.append(spool.health[r["ts"]])
                b = r.get("build")
                if isinstance(b, str) and b != "UNKNOWN":
                    builds[b] = builds.get(b, 0) + 1
            added_ts.update(r["ts"] for r in added)
            up = {r["ts"] for r in runs}
            stored += [r for r in _merge_month.merged if r["ts"] in up]

        if builds:
            result["builds"] = builds  # the digest flags any newer than our card data
        if mod_health:
            result["logHealth"] = health.tally_versions(mod_health)  # per mod version, small counts, for the digest

        # Before the early return below, so a copy sent again still refreshes its links.
        coop, coop_drop = _withhold_assisted(*spool.coop({r["ts"]: r for r in stored}), stored)
        if coop or coop_drop:
            _update_coop(store, slug, coop, coop_drop)

        # The runs of this upload the summary doesn't list yet: added now, or stored by an attempt that
        # crashed before its summary. Tallied before the summary is written, so a crash there
        # still leaves the retry something to finish.
        repair = any(r["ts"] not in set(listed.get(month_of(r["ts"]), ())) for r in stored)
        if not changed and not repair and doc is not None and not (_no_raw(doc) & spool.ts):
            return result
        name = name or clean_name(lookup_name(steam_id)) or doc["name"]

        # The summary last. Another upload may have added to the same months
        # meanwhile; runs are never taken away here, so the ts lists are
        # unioned rather than replaced.
        full = None  # (runs, stats delta, seeds) for every stored run, computed once
        for _ in range(MERGE_RETRIES):
            got = store.get(blob_key(slug))
            cur = _unpack(got[0])
            # Whoever's conditional write of the summary lands first owns publishing a run: a run the
            # summary lists by now was published by another invocation, so it is not counted twice.
            have = {t for ts in cur.get("months", {}).values() for t in ts}
            won = [r for r in stored if r["ts"] not in have]
            if len(won) == len(stored):
                if full is None:
                    delta = empty_stats()
                    merge_stats(delta, tally(won, slug))
                    full = (delta, seed_entries(won))
                delta, seeded = full
            else:
                delta = empty_stats()
                merge_stats(delta, tally(won, slug))
                seeded = seed_entries(won)
            merged = dict(cur.get("months", {}))
            for m, ts in months.items():
                merged[m] = sorted(set(merged.get(m, [])) | set(ts))
            # Months this upload didn't touch keep the tally the summary has;
            # only a profile from before tallies reads them (once).
            month_tallies = _tallies_for(store, slug, merged, {**cur.get("tally", {}), **tallied})
            new = _summary(name, merged, _no_raw(cur) - spool.ts, cur.get("parser", run.PARSER_VERSION), month_tallies,
                           _merge_built(cur.get("built"), held, spool.offgame()))
            try:
                store.put(blob_key(slug), _pack(new), {}, got[2])
                break
            except StoreConflict:
                continue
        else:
            raise IngestError(503, "busy", "Your profile is busy. Try again shortly.")
    fixed = len([r for r in won if r["ts"] not in added_ts])
    if fixed:
        result["repaired"] = fixed
    _update_index(store, slug, name, _total(new), now, run_totals(new["tally"].values()))
    _update_seeds(store, slug, seeded)
    if delta["allRuns"]:
        _update_stats(store, delta)
    result.update(slug=slug, name=name, total=_total(new))
    return result


def _keep_telemetry(store, key: str, log: dict) -> int:
    """Write a run's private event log, unless the stored copy is fuller. A run's log only
    grows, so a later copy with fewer events is an older or partial upload of the same run
    (a retry, a reupload from a checkpoint) and must not shorten what the study already
    has. The longer copy is kept whole (not merged: events are not given ids); equal length
    is written again, which is harmless. Returns the events of the log stored before (0 when
    there was none), which tells the merge whether this upload's copies are poorer than it."""
    for _ in range(MERGE_RETRIES):
        got = store.get(key)
        stored = 0
        if got is not None:
            try:
                old = _unpack(got[0])
            except Exception:  # noqa: BLE001 -- an unreadable copy is replaced
                old = None
            old_events = old.get("log") if isinstance(old, dict) else None
            stored = len(old_events) if isinstance(old_events, list) else 0
            if stored > len(log.get("log") or []):
                return stored
        try:
            # written against the copy that was compared (create-only when there was none), so
            # a longer copy stored meanwhile is read again, not written over
            store.put(key, _pack(log), {}, got[2] if got is not None else None)
            return stored
        except StoreConflict:
            continue
    raise IngestError(503, "busy", "Your profile is busy. Try again shortly.")


def _put_over(store, key: str, data: bytes) -> bool:
    """Write whether or not the key exists (S3 event deliveries can repeat).
    False when it gave up on conflicts and nothing was written."""
    etag = None  # first try as a new key; only a conflict needs the current ETag, and a HEAD gives it
    for _ in range(INDEX_RETRIES + 1):  # the create attempt doesn't use up a retry
        try:
            store.put(key, data, {}, etag)
            return True
        except StoreConflict:
            etag = store.etag(key)
    return False


def process_upload(key: str, store, now: float | None = None, lookup_name=None) -> dict | None:
    """
    Merge one uploaded raw/ object into its player's profile and publish the
    upload's result for the page to poll. The Steam ID comes from the key,
    which authorize() chose, never from the upload. Returns the result, or
    None for a key that isn't an upload or is already gone. Raises
    IngestError (status >= 500) when trying again later may work; the Lambda
    then retries, and the raw object stays either way.
    """
    m = RAW_KEY_RE.match(key)
    got = store.get(key) if m else None
    if got is None:
        return None
    steam_id, _, upload_id = m.groups()
    now = time.time() if now is None else now
    snap_runs, reject_notes = [], []
    try:
        result = _merge_upload(store, steam_id, got[0], now, lookup_name or lookup_steam_name, snap_runs,
                               reject_notes=reject_notes)
    except IngestError as e:
        if e.status >= 500:
            raise
        # Not a run history at all: spam, not a parser problem, so not kept.
        if e.code in ("no_runs", "bad_body", "too_large"):
            store.delete(key)
        result = {"status": "failed", "error": e.code, "message": e.message}
    _put_over(store, result_key(upload_id), _pack(result))
    if reject_notes and result.get("rejected"):
        try:  # owner-only note for the digest; never costs the player their upload
            _put_over(store, rejects.key(upload_id), _pack({"rejects": reject_notes}))
        except Exception as e:  # noqa: BLE001
            print(json.dumps({"reject_note_failed": type(e).__name__}))
    if snap_runs and key.endswith(".mod.ndjson.gz"):
        try:  # owner-only note for the digest; never costs the player their upload
            snapshots.put_note(store, upload_id, snapshots.upload_note(
                snap_runs, snapshots.read_pack_meta(store), result.get("slug"), now))
        except Exception as e:  # noqa: BLE001
            print(json.dumps({"snapshot_note_failed": type(e).__name__}))
    return result


def _raw_uploads(store, steam_id: str, failed: list | None = None):
    """A player's raw uploads as sent, oldest first. They are fetched IO_THREADS at a
    time, but handed over in key order, so later copies still win. A read that raises
    stops the lot, unless a `failed` list is given: it gets the exception's class name
    and that upload is left out."""
    keys = [k for k in sorted(store.list(f"raw/{steam_id}/")) if RAW_KEY_RE.match(k)]
    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(max_workers=max(1, min(IO_THREADS, len(keys)))) as pool:
        # Submitted a window at a time, so a heavy player's uploads aren't all held at once.
        window = IO_THREADS * 2
        pending = [pool.submit(store.get, k) for k in keys[:window]]
        for i, key in enumerate(keys):
            try:
                got = pending[i].result()
            except Exception as e:  # noqa: BLE001
                if failed is None:
                    raise
                failed.append(type(e).__name__)
                got = None
            pending[i] = None
            if i + window < len(keys):
                pending.append(pool.submit(store.get, keys[i + window]))
            if got is not None:
                yield key, got[0]


def _replay_raw(store, steam_id: str, now: float, dry_run: bool, lookup_name, strict: bool = False) -> dict:
    """rebuild_profile for someone with raw uploads but no profile: every run
    they sent was held (or unreadable). Each upload goes through again as if
    just sent, which makes the profile and counts the runs in the site stats.

    A player with no ids/ record from whom nothing is accepted never had a profile, so
    nothing about their uploads fails a rebuild: the result says "noProfile", with
    "skipReasons" counting the runs and uploads left out ("refused" by rule, "broken
    <exception class>", "unreadable"). With an ids/ record, or with runs accepted, a
    profile should exist, and not getting one is a failure."""
    added, held, unreadable, merged, slug, rejected, read = 0, 0, 0, 0, None, 0, 0
    dry_held, crashed, accepted, reasons, failed_reads = {}, [], [], {}, []
    # Asked before the replay, which claims a slug for the runs it accepts.
    lost = store.get(id_key(steam_id)) is not None

    def skip(reason, n=1):
        if n > 0:
            reasons[reason] = reasons.get(reason, 0) + n

    listed = sum(1 for k in store.list(f"raw/{steam_id}/") if RAW_KEY_RE.match(k))
    for key, body in _raw_uploads(store, steam_id, None if lost else failed_reads):
        read += 1
        raised, taken = len(crashed), len(accepted)
        try:
            if dry_run:
                with Spool() as spool:
                    refused = spool_upload(body, steam_id, spool, dry_held, keep_telemetry=False, crashed=crashed)[1]
                    added = added + len(spool.ts)
                    held = dry_held.get("runs", 0)
            else:
                res = _merge_upload(store, steam_id, body, now, lookup_name or lookup_steam_name,
                                    crashed=crashed, accepted=accepted)
                refused = res.get("rejected", 0)
        except IngestError as exc:
            if len(accepted) > taken:  # its runs were taken, so saving them is what failed
                raise IngestError(422, "build_failed", f"No profile was built: saving an upload failed ({exc.code}).")
            if strict and (exc.status >= 500 or exc.status == 409):
                raise
            unreadable += 1
            if exc.code == "bad_body":
                skip("unreadable")
            elif len(crashed) == raised:
                skip("refused")
            continue
        except Exception as exc:  # noqa: BLE001 -- only someone who never had a profile is let through
            if lost or accepted or store.get(id_key(steam_id)) is not None:
                raise
            unreadable += 1
            skip(f"broken {type(exc).__name__}")
            failed_reads.append(type(exc).__name__)  # fails the rebuild if a later upload is accepted
            continue
        skip("refused", refused - (len(crashed) - raised))
        rejected += refused
        if not dry_run:
            added, held, slug = added + res["added"], held + res.get("held", 0), res["slug"] or slug
            merged += 1
    missing = max(0, listed - read)  # listed, but the get gave nothing
    unreadable += missing
    skip("unreadable", missing)
    for name in crashed:
        skip(f"broken {name}")
    # An ids/ record alone names a slug: only a saved summary is a profile.
    saved = not dry_run and _read_profile(store, steam_id)[2] is not None
    if not saved:
        slug = None
    if slug and merged > 1:  # each upload replaced the runs of the ones before: a rebuild picks the fuller logs
        rebuild_profile(store, steam_id, now, lookup_name=lookup_name, strict=strict)
    # slug None: nothing was saved (or a dry run), so no profile is claimed and no Steam ID stands in.
    out = {"slug": slug, "runs": added, "fromRaw": added, "noRaw": 0, "dropped": 0,
           "unreadableUploads": unreadable, "held": held, "rejected": rejected, "new": bool(slug or (dry_run and added))}
    if failed_reads and accepted:  # what was saved lacks an upload; the next rebuild reads them all again
        raise IngestError(422, "build_failed", f"{len(failed_reads)} upload(s) could not be read: the profile is incomplete.")
    if not saved:
        if not dry_run and (lost or accepted):
            raise IngestError(422, "build_failed",
                              f"No profile was built: {unreadable} upload(s) unreadable, {len(crashed)} run(s) raised"
                              + (", and the player's profile is missing." if lost else "."))
        if not (lost or (dry_run and added)):
            out["noProfile"] = True
            out["skipReasons"] = reasons
    return out


def _timed(items, timings: dict | None, step: str):
    """`items` passed through, adding the seconds spent producing each one (not the
    caller's work in between) to timings[step]. A None `timings` costs nothing."""
    it = iter(items)
    while True:
        t = time.perf_counter()
        try:
            item = next(it)
        except StopIteration:
            break
        finally:
            if timings is not None:
                timings[step] = timings.get(step, 0.0) + time.perf_counter() - t
        yield item


class _Clock:
    """`with _Clock(timings, step):` adds the seconds the block took to timings[step]."""
    def __init__(self, timings: dict | None, step: str):
        self.timings, self.step = timings, step

    def __enter__(self):
        self.t = time.perf_counter()

    def __exit__(self, *exc):
        if self.timings is not None:
            self.timings[self.step] = self.timings.get(self.step, 0.0) + time.perf_counter() - self.t


class _MonthMoved(Exception):
    """A month file changed between a rebuild's first pass and its write."""


def rebuild_profile(store, steam_id: str, now: float | None = None, dry_run: bool = False,
                    lookup_name=None, *, strict: bool = False, timings: dict | None = None,
                    allow_drop: set | None = None) -> dict:
    """
    Re-parse every raw upload a player has made with the current parser and
    rewrite their profile from it; runs with no raw copy stay as they are.
    Like an upload, it goes a month at a time. Site stats aren't touched:
    run tools/rebuild_stats.py afterwards. Runs still naming content the game
    data lacks stay held (counted in "held",
    their IDs in "heldIds"; a build with no game data holds nothing, see unknown_ids);
    one that is already published keeps its published
    record, as a run the parser refuses does ("heldKept" of the "held").
    Someone with raw uploads and no profile, because every run was held, gets
    one made, as an upload would.
    Nothing is written when a published run would be removed (other than one ending
    before floor 3, which a rebuild always omits): a real rebuild raises IngestError
    "would_drop" naming each start time and why, and a dry run lists them as
    "proposedDrops". `allow_drop`, a set of those start times, lets exactly those go;
    any other proposed removal still refuses.
    Pass a dict as `timings` to have it filled with the seconds each step took:
    read_summary, read_raw (store reads of the raw uploads), parse, read_months,
    write_months, coop and put_summary (the summary and the player list).
    Each month write or delete is conditional on the month file the first pass read; if an
    upload changed one meanwhile, the rebuild starts over, and gives up with "busy" after
    MERGE_RETRIES tries.
    """
    for _ in range(MERGE_RETRIES):
        try:
            return _rebuild_profile_once(store, steam_id, now, dry_run, lookup_name, strict=strict,
                                         timings=timings, allow_drop=allow_drop)
        except _MonthMoved:
            continue
    raise IngestError(503, "busy", "The profile is busy. Run the rebuild again.")


def _rebuild_profile_once(store, steam_id: str, now: float | None = None, dry_run: bool = False,
                          lookup_name=None, *, strict: bool = False, timings: dict | None = None,
                          allow_drop: set | None = None) -> dict:
    """One attempt of rebuild_profile; raises _MonthMoved when a month changed under it."""
    with _Clock(timings, "read_summary"):
        slug, etag, doc = _read_profile(store, steam_id)
    if doc is None:
        if not store.list(f"raw/{steam_id}/"):
            if slug:  # an ids/ record and nothing to build the profile from
                raise IngestError(422, "build_failed", "The player's profile is missing and there are no uploads.")
            raise IngestError(404, "no_profile", f"No profile for {steam_id}.")
        return _replay_raw(store, steam_id, time.time() if now is None else now, dry_run, lookup_name, strict)
    unreadable, held, guarded = 0, {}, set()
    versions = new_registry(store, now)
    with Spool() as spool:
        for key, body in _timed(_raw_uploads(store, steam_id), timings, "read_raw"):  # oldest first: later copies win
            try:
                with _Clock(timings, "parse"):
                    spool_upload(body, steam_id, spool, held, keep_telemetry=False, guarded=guarded,
                                 versions=versions)
            except IngestError:
                unreadable += 1
        if not dry_run:
            versions.save()
        # A held copy never overwrites a valid parse of the same run from another upload.
        held_ts = held.get("ts", set()) - spool.ts
        no_raw = _no_raw(doc) - spool.ts
        # A raw copy the parser refuses (no integer ascension) or holds (unknown content or
        # build) leaves the run's published record as it is (spool_upload logged it); the
        # profile still counts the run as raw-backed.
        keep = no_raw | ((guarded | held_ts) - spool.ts)
        fresh_months = set(spool.months())
        short = spool.short_logs()  # their latest copy's figures would be from part of the log
        offgame = spool.offgame()

        def month_runs(m, old):
            """(The month's raw copies, the latest copy of a short one reading the stored log; the positions
            of those whose stored log has as many events as any raw copy of the run)."""
            runs = spool.runs(m)
            published = {r["ts"]: r.get("logHealth") for r in old}  # for a log no raw copy matches
            copies = {}  # ts -> its positions in runs
            for i, r in enumerate(runs):
                copies.setdefault(r["ts"], []).append(i)
            fullest = set()
            for ts, at in copies.items():
                if ts in short and spool.latest_is_fullest_play(ts, [runs[i] for i in at]):
                    count = _use_stored_log(store, steam_id, runs[at[-1]], short[ts],
                                            lambda n: spool.health_of(ts, n, published.get(ts)))
                    if count is not None and count >= spool.most_events(ts):
                        fullest.add(at[-1])
            return runs, fullest

        def rebuilt(m, old):
            """A month's records: the published ones that stay, with the raw copies combined as uploads are."""
            runs, fullest = month_runs(m, old)
            return merge_runs([r for r in old if r["ts"] in keep or r["ts"] in no_raw], runs,
                              spool.poorer(runs, {}) - fullest)[0]

        def every_month(etags=None):
            fresh = set(fresh_months)
            for m, old in _timed(stored_months(store, slug, doc, etags), timings, "read_months"):
                fresh.discard(m)
                yield m, old
            for m in sorted(fresh):  # not in the summary: its content counts as empty, but note any file there
                if etags is not None:
                    etags[m] = store.etag(month_key(slug, m))
                yield m, []

        # First pass, nothing written: the final run set of every month, and what would go.
        months, dropped, early_coop, tally, kept_runs, records = {}, 0, [], {}, [], {}
        published, proposed = set(), {}
        snap = {}  # month -> ETag the first pass read; the second pass writes only over that
        for m, old in every_month(snap):
            early = [r for r in old if _ends_before_floor_three(r)]
            no_raw.difference_update(r["ts"] for r in early)
            keep.difference_update(r["ts"] for r in early)
            runs = rebuilt(m, old)
            retained = {r["ts"] for r in runs}
            early_coop.extend(_coop_runs(r for r in early if r["ts"] not in retained))
            gone = {r["ts"] for r in old} - retained
            dropped += len(gone)
            published.update(r["ts"] for r in old)
            for r in old:
                if r["ts"] in gone and not _ends_before_floor_three(r):
                    proposed[r["ts"]] = "its raw copy no longer gives the run (unreadable, refused or missing)"
            if runs:
                months[m] = [r["ts"] for r in runs]
                tally[m] = month_tally(runs)
                kept_runs += [r for r in runs if run.run_is_assisted(r)]
                records.update((r["ts"], {"floor": r.get("floor"), "won": r.get("won")}) for r in runs)
        summary = {"slug": slug, "runs": sum(len(ts) for ts in months.values()),
                   "fromRaw": len(spool.ts), "noRaw": len(no_raw), "dropped": dropped,
                   "unreadableUploads": unreadable, "held": len(held_ts),
                   "heldKept": len(held_ts & published), "proposedDrops": sorted(proposed)}
        if held:
            summary["heldIds"] = sorted(held.get("ids", {}), key=lambda i: (-held["ids"][i], i))[:20]
            print(json.dumps({"held": summary["held"], "heldKept": summary["heldKept"], "steamId": steam_id,
                              "ts": sorted(held.get("ts", ())), "ids": summary["heldIds"]}))
        if dry_run:
            return summary
        refused = {ts: why for ts, why in proposed.items() if ts not in (allow_drop or ())}
        if refused:
            raise IngestError(409, "would_drop",
                              f"Rebuild of {slug} refused, nothing written: it would remove "
                              f"{len(refused)} published run(s), start times "
                              + "; ".join(f"{ts} ({why})" for ts, why in sorted(refused.items()))
                              + ". Pass exactly those start times as allow_drop to let them go.")
        # Second pass: write. no_raw and keep already have the early runs taken out.
        # Every write is conditional on the file the first pass read: an upload that landed in
        # between moves the month, and the whole rebuild runs again (_MonthMoved).
        reread = {}
        for m, old in every_month(reread):
            runs = rebuilt(m, old)
            if reread.get(m) != snap.get(m):
                raise _MonthMoved()
            with _Clock(timings, "write_months"):
                try:
                    if runs:  # snap[m] None: create-only; an unlisted file that hasn't moved is replaced
                        store.put(month_key(slug, m), _pack({"v": 2, "runs": runs}), {}, snap[m])
                    elif snap[m] is not None:
                        store.delete(month_key(slug, m), snap[m])
                except StoreConflict:
                    raise _MonthMoved() from None
        with _Clock(timings, "coop"):
            coop, coop_drop = _withhold_assisted(*spool.coop(records), kept_runs)
            _update_coop(store, slug, coop, [*coop_drop, *early_coop])
    with _Clock(timings, "put_summary"):
        try:
            store.put(blob_key(slug), _pack(_summary(doc["name"], months, no_raw, run.PARSER_VERSION, tally,
                                                     build_stamp(held.get("ids", ()), len(held.get("ids", ())) >= MAX_HELD_IDS,
                                                                 offgame))),
                      {}, etag)
        except StoreConflict:
            raise IngestError(503, "busy", "The profile changed during the rebuild; run it again.")
        # Always, so a rebuild fills the roster figures; "updated" only moves if runs were dropped.
        _update_index(store, slug, doc["name"], summary["runs"], time.time() if now is None else now,
                      run_totals(tally.values()), keep_updated=not dropped)
    return summary


def _refresh_index(store, roster: dict) -> None:
    """Rewrite the roster figures of the listed players from a recount's run_totals, in one write: the
    run count shown is the runs counted, and a player with none (only auto-play games, or no
    runs left) leaves the list. Their profile and month files stay where they were."""
    if not roster:
        return
    for _ in range(INDEX_RETRIES):
        players, etag = _read_index(store)
        out = []
        for p in players:
            got = roster.get(p["slug"])
            if got is None:
                out.append(p)
                continue
            stored, totals = got
            counted = totals.get("n", stored)
            if counted == 0:
                continue
            out.append({**p, "runs": counted, **{k: v for k, v in totals.items() if k != "n"}})
        try:
            store.put(INDEX_KEY, _pack({"v": 1, "players": out}), {}, etag)
            return
        except StoreConflict:
            continue
    print(json.dumps({"warning": "index_refresh_failed"}))


def player_stats(store, slug: str):
    """What one player adds to the site stats: (a tally per month, run count, seed entries
    listed), or None when their profile is missing. Also rewrites their seed index
    (users/<slug>/_seeds.json.gz). The one step of recount_stats that is per player, so
    it can run here or in a rebuild worker."""
    got = store.get(blob_key(slug))
    if got is None:
        return None
    tallies, seeded, count, months, off = [], [], 0, [], []
    for _, runs in stored_months(store, slug, _unpack(got[0])):
        tallies.append(tally(runs, slug))
        seeded += seed_entries(runs)
        count += len(runs)
        months.append(month_tally(runs))
        off += _coop_runs(r for r in runs if run.run_is_assisted(r))
    if off:  # this player's own co-op entries of auto-play games leave coop/ (partners keep theirs)
        _update_coop(store, slug, [], off)
    old = store.get(seeds_key(slug))
    store.put(seeds_key(slug), _pack({"v": 1, "runs": seeded}), {}, old[2] if old else None)
    # run_totals rides along so the recount can refresh the player list too (see recount_stats)
    return tallies, count, len(seeded), run_totals(months)


def recount_stats(store, workers: int = 8, report=None, read=None) -> dict:
    """Recount the site-wide stats from every profile and rewrite each player's
    seed index (users/<slug>/_seeds.json.gz). Uploads only ever add their own
    runs onto the stats; this rereads everyone, for a new figure, a removed
    profile or a missed update. Players are read `workers` at a time and merged
    in list order, so the totals match a one-at-a-time recount. `read(slug)`
    (default: player_stats on `store`) does the per-player part, which the
    rebuild coordinator hands to its workers; its tallies may be a function
    that fetches them, called as that player is merged. `report(line)` gets one line per
    player. Returns {"players", "allRuns", "solo", "multi"}.
    The write is guarded by the etag read first, so an upload landing
    mid-recount makes it fail (StoreConflict) rather than lose its tally."""
    current = store.get(STATS_KEY)
    current_acts = store.get(ACTS_KEY)
    players, _ = _read_index(store)
    total = empty_stats()
    read = read or (lambda slug: player_stats(store, slug))
    roster = {}  # slug -> (stored run count, run_totals): refreshes the player list below

    def one(p):
        return read(p["slug"])

    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        for done, (p, result) in enumerate(zip(players, pool.map(one, players)), 1):
            if result is None:
                line = f"  [{done}/{len(players)}] {p['slug']}: listed but missing, skipped"
            else:
                tallies, count, seeded, *rest = result
                if rest and rest[0]:
                    roster[p["slug"]] = (count, rest[0])
                for t in (tallies() if callable(tallies) else tallies):
                    merge_stats(total, t)
                line = f"  [{done}/{len(players)}] {p['slug']}: {count} runs, {seeded} seeded"
            if report:
                report(line)

    _refresh_index(store, roster)
    acts = split_acts(total)  # the per-act picks are their own file (the home page doesn't fetch them)
    store.put(STATS_KEY, _pack(total), {}, current[2] if current else None)
    store.put(ACTS_KEY, _pack(acts), {}, current_acts[2] if current_acts else None)
    return {"players": len(players), "allRuns": total["allRuns"],
            "solo": total["solo"]["runs"], "multi": total["multi"]["runs"]}


def save_profile(store, steam_id: str, slug: str | None, etag: str | None, name: str,
                 runs: list[dict], meta: dict, now: float, no_raw: list[int] | None = None) -> str:
    """Write a whole profile from a list of runs, replacing whatever was
    there (claiming a slug if the player has none yet), and list it in the
    public index. For tools and tests; uploads merge month by month instead.
    `etag` is the summary as read, or None. `no_raw` lists the runs with no
    raw copy; None means none of them have one. Returns the slug."""
    by_month = {}
    for r in sorted(runs, key=lambda r: r["ts"]):
        by_month.setdefault(month_of(r["ts"]), []).append(r)
    no_raw = [r["ts"] for r in runs] if no_raw is None else no_raw
    old_months = set()
    if slug:
        got = store.get(blob_key(slug))
        if (got[2] if got else None) != etag:
            raise IngestError(409, "conflict", "Another upload for this profile landed at the same time. Try again.")
        if got:
            old = _unpack(got[0])
            old_months = set(old.get("months", {})) if old.get("v", 1) >= 2 else set()
    else:
        slug = _claim_slug(store, steam_id, name, _pack(_summary(name, {}, [], run.PARSER_VERSION)), meta)
        etag = store.get(blob_key(slug))[2]
    for m, month_runs in by_month.items():
        _put_over(store, month_key(slug, m), _pack({"v": 2, "runs": month_runs}))
    for m in old_months - by_month.keys():
        store.delete(month_key(slug, m))
    months = {m: [r["ts"] for r in month_runs] for m, month_runs in by_month.items()}
    tally = {m: month_tally(month_runs) for m, month_runs in by_month.items()}
    try:
        store.put(blob_key(slug), _pack(_summary(name, months, no_raw, run.PARSER_VERSION, tally)), meta, etag)
    except StoreConflict:
        raise IngestError(409, "conflict", "Another upload for this profile landed at the same time. Try again.")
    _update_index(store, slug, name, len(runs), now, run_totals(tally.values()))
    return slug


def remove_profile(store, slug: str, raw: bool = False, dry_run: bool = False) -> dict:
    """
    Take a profile off the site: its month files, its summary, its entry in
    the player list and the record tying it to a Steam account, so the
    player's next upload starts a fresh profile (under the same slug, if
    it's still free). With raw=True their kept uploads go too. Site stats
    aren't touched: run tools/rebuild_stats.py afterwards.
    """
    steam_ids = [k[len("ids/"):-len(".json.gz")] for k in store.list("ids/")
                 if (got := store.get(k)) and _unpack(got[0]).get("slug") == slug]
    profile = store.get(blob_key(slug))
    if profile and not dry_run:
        # Off the co-op index first, so the other players' links to it go too.
        drop = [st for _, runs in stored_months(store, slug, _unpack(profile[0])) for st in _coop_runs(runs)]
        if drop:
            _update_coop(store, slug, [], drop)
    keys = sorted(store.list(f"users/{slug}/"))
    if store.get(blob_key(slug)):
        keys.append(blob_key(slug))
    keys += [id_key(s) for s in steam_ids]
    if raw:
        keys += [k for s in steam_ids for k in sorted(store.list(f"raw/{s}/"))]
    summary = {"slug": slug, "steamIds": steam_ids, "deleted": keys}
    if dry_run:
        return summary
    for _ in range(INDEX_RETRIES):
        players, etag = _read_index(store)
        if all(p["slug"] != slug for p in players):
            break
        try:
            store.put(INDEX_KEY, _pack({"v": 1, "players": [p for p in players if p["slug"] != slug]}), {}, etag)
            break
        except StoreConflict:
            continue
    else:
        raise IngestError(503, "busy", "The player list kept changing; run it again.")
    for k in keys:
        store.delete(k)
    return summary


def _line_ts(line: bytes):
    """The start_time of one raw upload line, or None if it isn't a readable run."""
    try:
        return json.loads(line, parse_constant=lambda c: None).get("start_time")
    except (ValueError, AttributeError):
        return None


def remove_runs(store, slug: str, ts_list, dry_run: bool = False) -> dict:
    """
    Take individual runs (by ts) off a profile, for runs that never belonged
    there, such as mod test runs. Removes them from the month files, from the
    kept raw uploads (a rebuild re-parses those, so a month-file edit alone
    would be undone) and from the telemetry store, then rewrites the summary
    and the player list's run count. Site stats aren't touched: run
    tools/rebuild_stats.py afterwards. Returns what was (or, with dry_run,
    would be) removed: {"slug", "months": {month: [ts]}, "raw": {key: runs},
    "telemetry": [key], "missing": [ts found nowhere]}.
    """
    want = {int(t) for t in ts_list}
    got = store.get(blob_key(slug))
    if got is None:
        raise IngestError(404, "no_profile", f"No profile {slug}.")
    doc = _unpack(got[0])
    if doc.get("v", 1) < 2:
        raise IngestError(409, "old_format", f"{slug} isn't in month files yet; migrate it first.")
    steam_ids = [k[len("ids/"):-len(".json.gz")] for k in store.list("ids/")
                 if (k2 := store.get(k)) and _unpack(k2[0]).get("slug") == slug]

    out = {"slug": slug, "months": {}, "raw": {}, "telemetry": []}
    # Raw uploads first: if this stops partway, the month files still show what
    # is left to remove, and a rebuild can't bring anything back.
    for s in steam_ids:
        for key in sorted(store.list(f"raw/{s}/")):
            rec = store.get(key) if RAW_KEY_RE.match(key) else None
            if rec is None:
                continue
            lines = list(iter_upload_lines(rec[0]))
            keep = [ln for ln in lines if _line_ts(ln) not in want]
            if len(keep) == len(lines):
                continue
            out["raw"][key] = len(lines) - len(keep)
            if dry_run:
                continue
            if keep:
                store.put(key, gzip.compress(b"\n".join(keep) + b"\n"), rec[3], rec[2])
            else:
                store.delete(key)

    months = {m: list(ts) for m, ts in doc.get("months", {}).items()}
    tally = dict(doc.get("tally", {}))
    coop_drop = []
    for m in sorted(months):
        hit = want & set(months[m])
        if not hit:
            continue
        out["months"][m] = sorted(hit)
        if dry_run:
            continue
        month = store.get(month_key(slug, m))
        stored = _unpack(month[0])["runs"] if month else []
        coop_drop += _coop_runs(r for r in stored if r["ts"] in want)
        runs = [r for r in stored if r["ts"] not in want]
        if runs:
            _put_over(store, month_key(slug, m), _pack({"v": 2, "runs": runs}))
            months[m] = [r["ts"] for r in runs]
            tally[m] = month_tally(runs)
        else:
            store.delete(month_key(slug, m))
            del months[m]
            tally.pop(m, None)

    for s in steam_ids:
        for ts in sorted(want):
            key = telemetry_key(s, ts)
            if store.get(key) is not None:
                out["telemetry"].append(key)
                if not dry_run:
                    store.delete(key)

    found = {t for ts in out["months"].values() for t in ts}
    out["missing"] = sorted(want - found)
    if dry_run:
        return out
    if coop_drop:
        _update_coop(store, slug, [], coop_drop)
    no_raw = set(doc.get("noRaw", [])) - want
    tally = _tallies_for(store, slug, months, tally)
    try:
        store.put(blob_key(slug), _pack(_summary(doc["name"], months, no_raw, doc.get("parser", 0), tally, doc.get("built"))), got[3], got[2])
    except StoreConflict:
        raise IngestError(503, "busy", "The profile changed meanwhile; run it again.")
    _update_index(store, slug, doc["name"], sum(len(ts) for ts in months.values()), time.time(),
                  run_totals(tally.values()))
    return out


_presign_client = None  # built on first use, reused by warm Lambdas


def s3_client_config():
    """For the tools (rebuild, deploy), not the ingest Lambda, which keeps boto3's defaults: adaptive
    retries, up to 8 attempts in all. S3 answers an occasional InternalError or SlowDown (a rebuild
    writes thousands of objects), and backing off is the cure. There is no retry loop of our own around
    a write; S3Store.put settles what a retried conditional write means."""
    from botocore.config import Config
    return Config(retries={"mode": "adaptive", "total_max_attempts": 8})


class S3Store:
    def __init__(self, bucket: str, config=None):
        import boto3  # only on Lambda; the dev server uses a local store
        self._s3 = boto3.client("s3", config=config) if config else boto3.client("s3")
        self._bucket = bucket

    def get(self, key):
        try:
            obj = self._s3.get_object(Bucket=self._bucket, Key=key)
        except self._s3.exceptions.NoSuchKey:
            return None
        return (obj["Body"].read(), obj["LastModified"].timestamp(), obj["ETag"], obj.get("Metadata", {}))

    def put(self, key, data, metadata, if_match):
        # Conditional write: if someone else's upload replaced the blob since
        # we read it (or created it, when we saw none), S3 refuses with 412
        # instead of one upload silently discarding the other's runs.
        cond = {"IfMatch": if_match} if if_match else {"IfNoneMatch": "*"}
        # A unique id in the object's metadata, so that after a retried write we can tell our own
        # object from someone else's with the same bytes.
        write_id = secrets.token_hex(16)
        metadata = {**metadata, "write-id": write_id}
        # Month files are fetched at a URL keyed by their run list (site/boot.js), so
        # a browser may keep one for a year; a changed month is a different URL.
        if re.search(r"/\d{4}-\d{2}\.json\.gz$", key):
            cond["CacheControl"] = "public, max-age=31536000"
        # The mod's snapshot (mod_pack.py): the synergy and advice files are named by their
        # content, the pack is replaced daily.
        elif key.startswith(("mod/v1/synergy.", "mod/v1/advice.")):
            cond["CacheControl"] = "public, max-age=31536000, immutable"
        elif key == "mod/v1/pack.json.gz":
            cond["CacheControl"] = "public, max-age=3600"
        try:
            self._s3.put_object(
                Bucket=self._bucket, Key=key, Body=data,
                ContentType="application/json", ContentEncoding="gzip",
                Metadata=metadata, **cond,
            )
        except self._s3.exceptions.ClientError as e:
            if e.response.get("Error", {}).get("Code") in ("PreconditionFailed", "ConditionalRequestConflict"):
                # botocore retries a failed write itself. If an earlier attempt landed but its answer
                # was lost, the retry meets our own write and is refused. Read the object back: if it
                # carries our write id, that is success; anything else (equal bytes included) is a real conflict.
                if e.response.get("ResponseMetadata", {}).get("RetryAttempts", 0) > 0:
                    held = self.get(key)
                    if held is not None and held[3].get("write-id") == write_id:
                        return
                raise StoreConflict() from e
            raise

    def etag(self, key):
        """The object's current ETag without its body, or None if it doesn't exist."""
        try:
            return self._s3.head_object(Bucket=self._bucket, Key=key)["ETag"]
        except self._s3.exceptions.ClientError as e:
            if e.response.get("Error", {}).get("Code") in ("404", "NoSuchKey", "NotFound"):
                return None
            raise

    def delete(self, key, if_match=None):
        """Remove the object; with `if_match`, only if it still has that ETag (else StoreConflict)."""
        cond = {"IfMatch": if_match} if if_match else {}
        try:
            self._s3.delete_object(Bucket=self._bucket, Key=key, **cond)
        except self._s3.exceptions.ClientError as e:
            if e.response.get("Error", {}).get("Code") in ("PreconditionFailed", "ConditionalRequestConflict"):
                raise StoreConflict() from e
            raise

    def list(self, prefix):
        return [key for key, _ in self.list_modified(prefix)]

    def list_modified(self, prefix):
        """[(key, last-modified timestamp)] under the prefix, from the listing alone."""
        pages = self._s3.get_paginator("list_objects_v2").paginate(Bucket=self._bucket, Prefix=prefix)
        return [(o["Key"], o["LastModified"].timestamp()) for page in pages for o in page.get("Contents", [])]

    def list_sizes(self, prefix, limit):
        """[(key, size in bytes)] under the prefix in key order, at most `limit`: no further
        listing pages are asked for once that many are known."""
        found = []
        for page in self._s3.get_paginator("list_objects_v2").paginate(Bucket=self._bucket, Prefix=prefix):
            found += [(o["Key"], o["Size"]) for o in page.get("Contents", [])]
            if len(found) >= limit:
                break
        return found[:limit]

    def presign_post(self, key, max_bytes, expires):
        """A form POST straight to S3 for exactly this key. The size cap is
        part of the signed policy, so S3 itself refuses anything bigger."""
        global _presign_client
        if _presign_client is None:
            import boto3
            from botocore.config import Config
            region = os.environ.get("AWS_REGION", "us-west-2")
            # The regional endpoint: the global one redirects POSTs for buckets
            # outside us-east-1, which a browser form upload can't follow.
            _presign_client = boto3.client("s3", region_name=region, endpoint_url=f"https://s3.{region}.amazonaws.com",
                                           config=Config(signature_version="s3v4", s3={"addressing_style": "virtual"}))
        s3 = _presign_client
        return s3.generate_presigned_post(
            Bucket=self._bucket, Key=key,
            Fields={"Content-Type": "application/gzip"},
            Conditions=[{"Content-Type": "application/gzip"}, ["content-length-range", 1, max_bytes]],
            ExpiresIn=expires,
        )


class DirStore:
    """
    The same interface over a local folder, for tools/serve_site.py. Keeps
    metadata in a sidecar file and uses the file's mtime as Last-Modified.
    Not concurrency-safe; the dev server is one user.
    """
    def __init__(self, root):
        from pathlib import Path
        self._root = Path(root)

    def _path(self, key):
        return self._root / key  # "users/x" -> <root>/users/x

    def get(self, key):
        p = self._path(key)
        if not p.exists():
            return None
        meta_path = p.with_name(p.name + ".meta.json")
        meta = json.loads(meta_path.read_text()) if meta_path.exists() else {}
        st = p.stat()
        return (p.read_bytes(), st.st_mtime, f"{st.st_mtime_ns}-{st.st_size}", meta)

    def put(self, key, data, metadata, if_match):
        p = self._path(key)
        current = self.get(key)
        if (current[2] if current else None) != if_match:
            raise StoreConflict()
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)
        p.with_name(p.name + ".meta.json").write_text(json.dumps(metadata))

    def etag(self, key):
        p = self._path(key)
        if not p.exists():
            return None
        st = p.stat()
        return f"{st.st_mtime_ns}-{st.st_size}"

    def delete(self, key, if_match=None):
        p = self._path(key)
        if if_match is not None and self.etag(key) != if_match:
            raise StoreConflict()
        for f in (p, p.with_name(p.name + ".meta.json")):
            f.unlink(missing_ok=True)

    def list(self, prefix):
        return [key for key, _ in self.list_modified(prefix)]

    def list_modified(self, prefix):
        folder = self._path(prefix).parent if not prefix.endswith("/") else self._path(prefix)
        if not folder.is_dir():
            return []
        files = ((f.relative_to(self._root).as_posix(), f) for f in folder.rglob("*") if f.is_file())
        return [(k, f.stat().st_mtime) for k, f in files if k.startswith(prefix) and not k.endswith(".meta.json")]

    def list_sizes(self, prefix, limit):
        keys = sorted(self.list(prefix))[:limit]
        return [(k, self._path(k).stat().st_size) for k in keys]


# ---------------------------------------------------------------------------
# Lambda entry points
# ---------------------------------------------------------------------------

_store = None


def _get_store():
    global _store
    if _store is None:
        _store = S3Store(os.environ["DATA_BUCKET"])
    return _store


def _response(status: int, body: dict) -> dict:
    return {"statusCode": status, "headers": {"Content-Type": "application/json"},
            "body": json.dumps(body)}


def _mod_body(event, limit=MOD_BODY_MAX_BYTES) -> dict:
    """The JSON object a POST /mod carried, or {} for anything else."""
    raw = event.get("body") or ""
    try:
        if event.get("isBase64Encoded"):
            raw = base64.b64decode(raw).decode("utf-8")
        body = json.loads(raw) if len(raw) <= limit else None
    except ValueError:
        body = None
    return body if isinstance(body, dict) else {}


def require_allowed_steam_id(steam_id: str) -> None:
    """Also applied to direct Function URL calls, after Steam verification."""
    allowed = os.environ.get("ALLOWED_STEAM_IDS")
    if allowed is not None and steam_id not in allowed.split(","):
        raise IngestError(403, "forbidden", "This Steam account does not have gamma access.")


def record_upload(store, event: dict, result: dict, via: str, now: float | None = None) -> None:
    """
    Keep a small note per upload handed out. Private: analytics/ isn't served.
    Best effort: a failure here never costs the player their upload.
    """
    try:
        now = time.time() if now is None else now
        headers = {k.lower(): v for k, v in (event.get("headers") or {}).items()}
        ip = viewer_ip(event)
        note = {
            "at": int(now), "via": via,
            "userAgent": headers.get("user-agent", "")[:300],
            "referer": headers.get("referer", "")[:300],
            "origin": headers.get("origin", "")[:100],
            "ip": ip,
            "network": ip_limit_key(ip).rsplit("/", 1)[-1].split(".")[0] if ip else "",
        }
        month = datetime.fromtimestamp(now, timezone.utc).strftime("%Y-%m")
        store.put(f"analytics/{month}/{result['uploadId']}.json.gz", _pack(note), {}, None)
    except Exception as e:  # noqa: BLE001
        print(json.dumps({"analytics_failed": type(e).__name__}))


def viewer_ip(event: dict) -> str:
    """The browser's address. Through CloudFront the caller is an edge server, so it is
    CloudFront's own CloudFront-Viewer-Address header ("ip:port"). A direct call to the Function URL
    could fake that header to dodge the per-address limit, so it counts only alongside the secret
    x-origin-verify header that CloudFront adds on the way in; without it, the caller's own address."""
    headers = event.get("headers") or {}
    # The function holds only the secret's SHA-256, so compare digests of both.
    expected = os.environ.get("ORIGIN_VERIFY_SHA256", "")
    received = hashlib.sha256(headers.get("x-origin-verify", "").encode()).hexdigest()
    via_cloudfront = bool(expected) and hmac.compare_digest(received.encode(), expected.encode())
    address = headers.get("cloudfront-viewer-address", "") if via_cloudfront else ""
    try:
        return str(ipaddress.ip_address(address.rsplit(":", 1)[0]))
    except ValueError:
        return event.get("requestContext", {}).get("http", {}).get("sourceIp", "")


def _site_upload(event: dict, steam_id: str) -> dict:
    """POST /auth/upload from a signed-in page (session.handle checked the session)."""
    store = _get_store()
    try:
        result = authorize(steam_id, viewer_ip(event), store, store.presign_post)
    except IngestError as e:
        print(json.dumps({"via": "site", "status": e.status, "code": e.code}))
        return _response(e.status, {"error": e.code, "message": e.message})
    print(json.dumps({"via": "site", "status": 200, "uploadId": result["uploadId"]}))
    record_upload(store, event, result, "site")
    return _response(200, result)


STALL_REASONS = ("no_files", "send_failed", "no_answer", "unreachable")
STALL_MAX_BODY = 256
STALL_LIMIT, STALL_WINDOW_S = 5, 600
_stall_seen: dict = {}  # steam id -> times of recent accepted reports (this container only)


def _stall_allowed(steam_id: str, now: float) -> bool:
    for k in [k for k, v in _stall_seen.items() if not v or v[-1] <= now - STALL_WINDOW_S]:
        del _stall_seen[k]
    recent = [t for t in _stall_seen.get(steam_id, []) if t > now - STALL_WINDOW_S]
    if len(recent) >= STALL_LIMIT:
        _stall_seen[steam_id] = recent
        return False
    recent.append(now)
    _stall_seen[steam_id] = recent
    return True


def _site_stall_report(event: dict, steam_id: str) -> dict:
    """POST /auth/upload-report from a signed-in page that stopped by itself (session.handle
    checked the session). Counts the stop in the logs and nothing else: no store, no Steam id
    or address in the line, and no "via"/"status" key, so no alarm or quiet-failure scan sees it."""
    def answer(status):
        return {"statusCode": status, "headers": {"cache-control": "no-store"}, "body": ""}
    raw = event.get("body") or ""
    try:
        if event.get("isBase64Encoded"):
            if len(raw) > STALL_MAX_BODY * 2:
                return answer(400)
            raw = base64.b64decode(raw, validate=True)
        else:
            raw = raw.encode()
        if len(raw) > STALL_MAX_BODY:
            return answer(400)
        body = json.loads(raw)
    except (ValueError, TypeError):
        return answer(400)
    reason = body.get("reason") if isinstance(body, dict) else None
    if not isinstance(reason, str) or reason not in STALL_REASONS:
        return answer(400)
    if _stall_allowed(steam_id, time.time()):
        print(json.dumps({"upload_stall": reason}))
    return answer(204)


def lambda_handler(event, context):
    """The Function URL (payload format 2.0). The site's way in (ENTRY "site") serves /auth/*
    through CloudFront: Steam sign-in, uploads and, on prod, feedback (session.py). The mod's
    (ENTRY "mod") serves /mod, /mod/runs and /mod/feedback."""
    http = event.get("requestContext", {}).get("http", {})
    path = event.get("rawPath", "").rstrip("/")
    entry = os.environ.get("ENTRY", "")
    if path.startswith("/auth/") and entry != "mod":
        import session
        return session.handle(event, upload=_site_upload, report=_site_stall_report)
    if http.get("method") != "POST":
        return _response(405, {"error": "method_not_allowed", "message": "POST only."})
    # Log lines from the mod's way in say so: the stack counts them, and
    # alarms when there are too many.
    via = {"via": "mod"} if path in ("/mod", "/mod/runs", "/mod/feedback") else {}
    # On AWS each function answers only its own way in: ENTRY is "site" on
    # the website's and "mod" on the mod's. Unset (the dev server, tests),
    # it answers both. The site's uploads now go through /auth/upload.
    if not via or entry not in ("", "mod"):
        return _response(404, {"error": "not_found", "message": "Nothing here."})
    try:
        if path == "/mod/feedback":
            if not os.environ.get("FEEDBACK_TABLE"):
                raise IngestError(503, "feedback_unavailable", "In-game feedback is unavailable here.")
            from feedback import Refused, file_from_mod
            body = _mod_body(event, limit=64000)
            steam_id = _mod_player(body)
            try:
                result = file_from_mod(body, steam_id)
            except Refused as e:
                raise IngestError(e.status, "feedback_refused", e.message) from None
            print(json.dumps({**via, "status": 200, "feedback": result["seq"]}))
            return _response(200, result)
        store = _get_store()
        if path == "/mod/runs":
            result = mod_runs(_mod_body(event), store)
            print(json.dumps({**via, "status": 200, "runs": len(result["runs"])}))
            return _response(200, result)
        result = authorize_mod(_mod_body(event), store, store.presign_post)
    except IngestError as e:
        print(json.dumps({**via, "status": e.status, "code": e.code}))
        return _response(e.status, {"error": e.code, "message": e.message})
    print(json.dumps({**via, "status": 200, "uploadId": result["uploadId"]}))
    record_upload(store, event, result, "mod")
    return _response(200, result)


def gamma_auth_handler(event, context):
    """Gamma's /auth/* (CloudFront sends /auth/upload to the ingest function instead): the
    same Steam sign-in as prod, with gamma's own cookie and reviewer list (session.py)."""
    import session
    return session.handle(event)


def process_handler(event, context):
    """S3 "object created" events for raw/. Invoked asynchronously, so an
    exception here makes Lambda retry the event (twice) and then hand it to
    failure_handler; the raw object stays put for a later rebuild."""
    for record in event.get("Records", []):
        key = urllib.parse.unquote_plus(record["s3"]["object"]["key"])
        result = process_upload(key, _get_store())
        log = {k: v for k, v in (result or {}).items() if k != "name"}
        print(json.dumps({"key": key, **log}))


def _rebuild_parallel() -> int:
    """Workers in flight at once, from the REBUILD_PARALLEL environment variable. The stack sets
    it a few under the worker function's own reserved concurrency (the hard ceiling), since
    calls running right at that limit get throttled. Missing or not a whole number of at
    least 1 means one at a time, with a warning in the log."""
    raw = os.environ.get("REBUILD_PARALLEL", "")
    try:
        value = int(raw)
    except ValueError:
        value = 0
    if value >= 1:
        return value
    print(f"WARNING: REBUILD_PARALLEL is {raw!r}, not a whole number of at least 1: rebuilding one player at a time.")
    return 1


def rebuild_worker_handler(event, context):
    """One player's profile rebuilt from their raw uploads (rebuild_profile), invoked
    by rebuild_handler. Never raises for an IngestError: it comes back as
    {"steamId", "error": code, "message"} ("no_profile" is not a failure of a rebuild). A rebuild's result
    carries "timings": seconds per step (see rebuild_profile), plus "total".
    {"steamId", "links": true} only refreshes that player's multiplayer links
    (refresh_profile_links; timings: read_summary, read_months, links, total)."""
    if event.get("stats"):
        return _worker_stats(_get_store(), event["slug"])
    steam_id = event["steamId"]
    timings, started = {}, time.perf_counter()
    try:
        if event.get("links"):
            out = refresh_profile_links(_get_store(), steam_id, timings=timings)
        else:
            out = rebuild_profile(_get_store(), steam_id, dry_run=bool(event.get("dryRun")), timings=timings,
                                  allow_drop={int(t) for t in event.get("allowDrop") or []})
    except IngestError as e:
        return {"steamId": steam_id, "error": e.code, "message": e.message}
    timings["total"] = time.perf_counter() - started
    return {**out, "timings": {k: round(v, 2) for k, v in timings.items()}}


STATS_TMP_PREFIX = "rebuild-tmp/stats/"


def _worker_stats(store, slug: str) -> dict:
    """One player's part of the stats recount (player_stats), for the coordinator. The
    month tallies of a heavy player run to ~6 MB of JSON, as big as a synchronous
    response may be, so they go to rebuild-tmp/stats/<slug>.json.gz and the answer
    is {"slug", "count", "seeded", "tmpKey"}, or {"slug", "missing": true}."""
    got = player_stats(store, slug)
    if got is None:
        return {"slug": slug, "missing": True}
    tallies, count, seeded, totals = got
    key = f"{STATS_TMP_PREFIX}{slug}.json.gz"
    _put_over(store, key, _pack(tallies))
    return {"slug": slug, "count": count, "seeded": seeded, "tmpKey": key, "totals": totals}


def _stats_from_worker(store, slug: str, client):
    """player_stats for `slug`, computed by a worker. The tallies come back as a function
    that reads them from the temp file (and deletes it), so the coordinator holds one
    player's at a time."""
    resp = client.invoke(FunctionName=os.environ["REBUILD_WORKER_FUNCTION"], InvocationType="RequestResponse",
                         Payload=json.dumps({"stats": True, "slug": slug}).encode())
    out = json.loads(resp["Payload"].read() or b"null")
    if resp.get("FunctionError") or not isinstance(out, dict):
        raise RuntimeError(f"stats worker failed for {slug}: {(out or {}).get('errorMessage', out) if isinstance(out, dict) else out}")
    if out.get("missing"):
        return None

    def tallies():
        got = store.get(out["tmpKey"])
        store.delete(out["tmpKey"])
        return _unpack(got[0])

    return tallies, out["count"], out["seeded"], out.get("totals")


def _worker_client(parallel: int):
    """One Lambda client for every invoke of a pass (boto3 clients are thread-safe), with a
    connection pool big enough that `parallel` threads don't wait on each other."""
    import boto3  # only on Lambda
    from botocore.config import Config
    return boto3.client("lambda", config=Config(read_timeout=330, max_pool_connections=max(10, parallel),
                                                retries={"mode": "standard", "max_attempts": 8}))


def _invoke_worker(steam_id: str, dry_run: bool, client=None, links: bool = False,
                   allow_drop: list | None = None) -> dict:
    """Run the worker function for one player (a full rebuild, or with `links` only
    the refresh of their multiplayer links) and return its result."""
    client = client or _worker_client(1)
    event = {"steamId": steam_id, "dryRun": dry_run}
    if allow_drop:
        event["allowDrop"] = sorted(allow_drop)
    if links:
        event["links"] = True
    resp = client.invoke(FunctionName=os.environ["REBUILD_WORKER_FUNCTION"], InvocationType="RequestResponse",
                         Payload=json.dumps(event).encode())
    out = json.loads(resp["Payload"].read() or b"null")
    if resp.get("FunctionError") or not isinstance(out, dict):
        return {"steamId": steam_id, "error": "worker_failed", "message": str((out or {}).get("errorMessage", out))}
    return out


def _rebuild_targets(store, event: dict) -> list[str]:
    """Steam IDs to rebuild: the ones named, or (all) everyone with a profile or a raw upload."""
    if event.get("steamIds"):
        return [str(s) for s in event["steamIds"]]
    ids = {k[len("ids/"):-len(".json.gz")] for k in store.list("ids/")}
    raw = {k.split("/")[1] for k in store.list("raw/") if RAW_KEY_RE.match(k)}
    return sorted(ids | raw)


def _rebuild_pass(targets: list[str], dry_run: bool, parallel: int, links: bool = False,
                  allow_drop: list | None = None, no_profile: set | None = None) -> dict:
    """Every target through the worker, `parallel` at a time; a `busy` result (an upload
    landed mid-rebuild) is tried once more when the rest are done. With `links` it is
    the links-only pass (the worker refreshes multiplayer links, parses nothing).
    A player with nothing to build a profile from is counted in "noProfile" and added to
    `no_profile`, so the later passes leave them out; a profile gone by the links pass is a failure."""
    from concurrent.futures import ThreadPoolExecutor
    client = _worker_client(parallel)

    def one(sid):
        try:
            return _invoke_worker(sid, dry_run, client, links=links, allow_drop=allow_drop)
        except Exception as e:  # a throttle that outlasted the retries, a timeout
            return {"steamId": sid, "error": "invoke_failed", "message": str(e)[:300]}

    with ThreadPoolExecutor(max_workers=max(1, parallel)) as pool:
        results = dict(zip(targets, pool.map(one, targets)))
        busy = [s for s, r in results.items() if r.get("error") == "busy"]
        results.update(zip(busy, pool.map(one, busy)))
    out = {"rebuilt": 0, "failed": [], "held": 0, "heldKept": 0, "dropped": 0, "links": links}
    timed = []
    for sid, r in results.items():
        print(json.dumps({"steamId": sid, **{k: v for k, v in r.items() if k != "steamId"}}))
        if r.get("noProfile") or (r.get("error") == "no_profile" and not links):
            out["noProfile"] = out.get("noProfile", 0) + 1
            out["held"] += r.get("held", 0)
            for why, n in r.get("skipReasons", {}).items():
                reasons = out.setdefault("skipReasons", {})
                reasons[why] = reasons.get(why, 0) + n
            if no_profile is not None:
                no_profile.add(sid)
            continue
        if r.get("error"):
            out["failed"].append({"slug": r.get("slug") or sid, "message": r.get("message", r["error"])})
            errors = out.setdefault("errors", {})  # error code -> players, for the digest
            errors[str(r["error"])] = errors.get(str(r["error"]), 0) + 1
            continue
        out["rebuilt"] += 1
        out["held"] += r.get("held", 0)
        out["heldKept"] += r.get("heldKept", 0)
        if r.get("proposedDrops"):
            out.setdefault("proposedDrops", {})[r.get("slug") or sid] = r["proposedDrops"]
        out["dropped"] += r.get("dropped", 0)
        if r.get("timings"):
            timed.append({"steamId": sid, "seconds": r["timings"].get("total", 0), "timings": r["timings"]})
    out["slowest"] = sorted(timed, key=lambda t: -t["seconds"])[:5]
    return out


def rebuild_handler(event, context):
    """Coordinator for a rebuild, invoked by hand (tools/rebuild.py). Options:
    {"all": true} or {"steamIds": [...]} choose the players; "passes" (2) is one full
    rebuild plus (passes - 1) links-only passes, each after the last finishes: the
    runs, months and summaries come out the same in a second full pass, but
    multiplayer links of ambiguous games use the clock gaps the games already linked
    in the first, so the later passes only refresh every player's links
    (refresh_profile_links; nothing re-parsed). "stats" (true) recounts the site stats
    after (per player in the workers, merged here); "statsOnly" skips the passes; "dryRun" writes nothing (and recounts
    nothing; it runs the full pass only, since the links pass has nothing new to read
    when pass 1 wrote nothing). Workers are invoked synchronously, at most
    REBUILD_PARALLEL at once. "allowDrop" (a list of run start times) lets a rebuild remove
    exactly those published runs; any other removal makes that player's rebuild fail
    ("would_drop") with nothing written (see rebuild_profile)."""
    started = time.time()
    if known_ids() is None:
        raise RuntimeError("No game data in this bundle (known_ids.json): modded runs would be rebuilt into the profiles.")
    store = _get_store()
    dry_run = bool(event.get("dryRun"))
    parallel = _rebuild_parallel()
    summary = {"passes": []}
    if not event.get("statsOnly"):
        if not (event.get("all") or event.get("steamIds")):
            raise ValueError('Say which players: {"all": true} or {"steamIds": [...]}.')
        targets = _rebuild_targets(store, event)
        nothing = set()  # players with nothing to build a profile from
        for n in range(int(event.get("passes", 2))):
            if n and dry_run:
                break
            summary["passes"].append(_rebuild_pass([t for t in targets if t not in nothing], dry_run, parallel,
                                                   links=bool(n), allow_drop=event.get("allowDrop"),
                                                   no_profile=nothing))
    if event.get("stats", True) and not dry_run:
        client = _worker_client(parallel)
        try:
            summary["stats"] = recount_stats(store, parallel, read=lambda slug: _stats_from_worker(store, slug, client))
        except Exception as e:  # noqa: BLE001
            summary["statsError"] = type(e).__name__
            summary["elapsedSeconds"] = round(time.time() - started, 1)
            _record_rebuild(store, summary, started, dry_run)
            raise
    summary["elapsedSeconds"] = round(time.time() - started, 1)
    print(json.dumps({"summary": summary}))
    _record_rebuild(store, summary, started, dry_run)
    return summary


def _record_rebuild(store, summary: dict, started: float, dry_run: bool) -> None:
    """Keep the last rebuild's compact record (health.rebuild_record) for the digest's Health
    section. Best effort: a failure here is logged and never fails the rebuild."""
    try:
        _put_over(store, health.REBUILD_KEY, _pack(health.rebuild_record(summary, started, dry_run)))
    except Exception as e:  # noqa: BLE001
        print(json.dumps({"rebuild_record_failed": type(e).__name__, "detail": str(e)[:200]}))


def _alert(subject: str, message: str) -> None:
    """Email the site owner, through the SNS topic the stack names (the dev
    server has none). SNS wants a subject under 100 characters."""
    topic = os.environ.get("ALERT_TOPIC_ARN")
    if topic:
        import boto3  # only on Lambda
        boto3.client("sns").publish(TopicArn=topic, Subject=subject[:99], Message=message)


def failure_handler(event, context):
    """Lambda's on-failure record for a process_handler event that failed
    every try: the original event plus the last error. Tells the page that
    sent the upload (its runs aren't on the profile, so sending them again
    later picks them up) and emails the site owner."""
    error = (event.get("responsePayload") or {}).get("errorMessage")
    keys = []
    for record in (event.get("requestPayload") or {}).get("Records", []):
        key = urllib.parse.unquote_plus(record["s3"]["object"]["key"])
        m = RAW_KEY_RE.match(key)
        if m:
            _put_over(_get_store(), result_key(m.group(3)), _pack({
                "status": "failed", "error": "process_failed",
                "message": "Something went wrong adding those runs. Try again later."}))
        print(json.dumps({"failed": key, "error": error}))
        keys.append(key)
    _alert("Slay My Stats: an upload failed",
           "An upload failed every try and wasn't added. Its raw copy is kept.\n\n"
           + "\n".join(keys) + f"\n\nLast error: {error}\n\n"
           + "Details are in the process function's logs (ProcessLogGroup in CloudWatch).")


# ---------------------------------------------------------------------------
# Daily digest: what was uploaded in the last day, emailed every morning
# ---------------------------------------------------------------------------

DIGEST_WINDOW_S = 24 * 3600
SITE_DOMAIN = os.environ.get("SITE_DOMAIN", "slay-my-stats.com")


def _upload_via(store, upload_id: str, at: float) -> str:
    """Where an upload came from ("site" or "mod"), from record_upload's
    note. The note is written when the upload URL is handed out, minutes
    before the result, so it may sit in the month before."""
    for t in (at, at - DIGEST_WINDOW_S):
        month = datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m")
        got = store.get(f"analytics/{month}/{upload_id}.json.gz")
        if got:
            return _unpack(got[0]).get("via", "?")
    return "?"


RELEASE_PROOF_DEADLINE_S = 30   # the email matters more than this line


def _live_deployed() -> float:
    """When the live site was deployed, from its build.json (tools/deploy.py writes it)."""
    req = urllib.request.Request(f"https://{SITE_DOMAIN}/build.json?t={time.time_ns()}",
                                 headers={"User-Agent": "slay-my-stats-digest/1", "Cache-Control": "no-cache"})
    with urllib.request.urlopen(req, timeout=5) as r:
        return release_proof.parse_deployed(json.loads(r.read())["deployed"])


def release_proof_line(store, now: float) -> tuple[str, bool]:
    """The digest's line on uploads since the live release (release_proof.py) and whether it needs
    attention. Never raises: a failed check says so in the line."""
    try:
        deployed = _live_deployed()
        proof = release_proof.add(release_proof.new_proof(), deployed, release_proof.collect(
            store, release_proof.since(deployed, now), _unpack, deadline_s=RELEASE_PROOF_DEADLINE_S))
        return release_proof.line(proof, deployed, now, _chicago_offset_hours), release_proof.failed(proof)
    except Exception as e:  # noqa: BLE001
        print(json.dumps({"release_proof_failed": type(e).__name__, "detail": str(e)[:200]}))
        return release_proof.unchecked_line(type(e).__name__), True


def build_digest(store, now: float, tally: dict | None = None,
                 data: dict | None = None) -> tuple[str, str]:
    """The subject and plain-text body of the email covering the day before `now`:
    each player's new runs, new players, held runs, rejected runs (and why, rejects.py),
    runs from a game build newer than our card data, failed uploads and the site's totals. Reads the upload results (kept 7 days), so it needs no record
    of its own. A `tally` dict, when given, is filled with the day's adoption
    numbers (see record_adoption); a `data` dict with the same as rows, for
    digest_html."""
    since = now - DIGEST_WINDOW_S
    players, failed, held_ids, held_unnamed = {}, [], {}, 0
    rejected_unnamed, rejected_why = 0, set()
    held_mods, held_mod_runs, held_more, mods_more, uncounted = set(), 0, False, False, False
    refused = {}  # slug (None: no profile) -> [name, entries, copies refused], for uploads with detail
    builds = {}
    unverified, conflicts = {}, []
    log_health = {}  # mod version -> health.LOG_FIELDS counts, for the Health section
    for key, modified in store.list_modified("users/_uploads/"):
        if not since <= modified < now:  # judged from the listing, so old results are never fetched
            continue
        got = store.get(key)
        if got is None or not since <= got[1] < now:
            continue
        try:
            res = _unpack(got[0])
        except (OSError, ValueError):
            continue
        upload_id = key.rsplit("/", 1)[-1].split(".", 1)[0]
        if res.get("status") == "failed":
            failed.append(res.get("error") or "unknown")
            continue
        if res.get("status") != "done":
            continue
        for b, n in (res.get("builds") or {}).items():
            if isinstance(n, int):
                builds[b] = builds.get(b, 0) + n
        if "heldOther" in res:
            other = res["heldOther"]
            held_mods.update(res.get("heldMods", []))
            held_mod_runs += res.get("heldByModsOnly", 0)
            held_more |= bool(res.get("heldOtherMore"))
            mods_more |= bool(res.get("heldModsMore"))
        else:  # a result from before the split: only the ID's own prefix tells, and no run count
            other = [i for i in res.get("heldIds", []) if not known_mods.prefix(i)]
            legacy = {known_mods.prefix(i) for i in res.get("heldIds", [])} - {None}
            held_mods |= legacy
            uncounted |= bool(legacy)
        for i in other:
            held_ids[i] = held_ids.get(i, 0) + 1
        for v, n in (res.get("unverified") or {}).items():
            if isinstance(n, int):
                unverified[v] = unverified.get(v, 0) + n
        health.merge_log_health(log_health, res.get("logHealth"))
        for c in res.get("versionConflicts") or []:
            if isinstance(c, dict) and c not in conflicts:
                conflicts.append(c)
        notes = _reject_notes(store, upload_id) if res.get("rejected") else []
        if notes:
            who = refused.setdefault(res.get("slug"), [res.get("name") or res.get("slug")
                                                       or "Players with no profile yet", [], 0])
            who[1] += notes
            who[2] += res["rejected"]
        else:
            rejected_why.update(res.get("rejectedWhy", []))
        if not res.get("slug"):
            # Every run held or rejected, from someone with no profile yet: no page to link.
            held_unnamed += res.get("held", 0)
            rejected_unnamed += res.get("rejected", 0)
            continue
        p = players.setdefault(res["slug"], {"name": res.get("name") or res["slug"], "added": 0,
                                             "uploads": 0, "via": set(), "new": False, "held": 0,
                                             "rejected": 0})
        p["added"] += res.get("added", 0)
        p["uploads"] += 1
        p["via"].add(_upload_via(store, upload_id, got[1]))
        p["new"] |= res.get("added", 0) > 0 and res.get("total") == res.get("added")
        p["held"] += res.get("held", 0)
        p["rejected"] += res.get("rejected", 0)

    added = sum(p["added"] for p in players.values())
    ranked = sorted(players.items(), key=lambda kv: -kv[1]["added"])
    held_ranked = sorted(held_ids, key=lambda i: (-held_ids[i], i))
    ours = game_version()
    snaps = snapshot_builds()
    newest_snap = max(snaps, key=_version_key) if snaps else None
    # Builds newer than the stable card data with no snapshot of their own (all of them, when the
    # bundle lists no snapshots).
    newer = ([] if not ours else
             sorted(((b, n) for b, n in builds.items()
                     if _version_key(b) > _version_key(ours) and b not in (snaps or ())),
                    key=lambda bn: _version_key(bn[0]), reverse=True))
    lines = []
    for slug, p in ranked:
        note = " - new player" if p["new"] else ""
        note += f", {p['held']} held" if p["held"] else ""
        note += f", {p['rejected']} rejected" if p["rejected"] else ""
        how = "/".join(sorted(p["via"]))
        lines.append(f"{p['name']}: {p['added']} new run(s) from {p['uploads']} upload(s), via {how}{note}\n"
                     f"  https://{SITE_DOMAIN}/u/{slug}")
    if held_unnamed:
        lines.append(f"Players with no profile yet: {held_unnamed} run(s), all held")
    if rejected_unnamed:
        lines.append(f"Players with no profile yet: {rejects.count(rejected_unnamed)} rejected")
    rejected_why = {rejects.place(w) for w in rejected_why}  # words, never field paths
    reject_lines = [line for name, notes, total in refused.values() for line in rejects.lines(name, notes, total)]
    if reject_lines:
        lines.append("\n" + "\n".join(reject_lines))
    if rejected_why:
        lines.append("\nRejected because of: " + ", ".join(sorted(rejected_why)))
    if held_ids:
        lines.append("\nHeld runs name content the game data doesn't have (a mod, or a newer patch):\n  "
                     + ", ".join(held_ranked) + ("\n  The list is cut off; there are more." if held_more else ""))
    mod_line = known_mods.digest_line(sorted(held_mods), None if uncounted else held_mod_runs, mods_more)
    if mod_line:
        lines.append("\n" + mod_line)
    if ours:
        where = f"stable {ours}" + (f", newest snapshot {newest_snap}" if newest_snap and newest_snap != ours else "")
        if newer:
            lines.append("\nCard data NOT current: " + ", ".join(f"{b} ×{n}" for b, n in newer)
                         + f" have no snapshot ({where})")
        else:
            lines.append(f"\nCard data: current ({where})")
    if unverified:
        lines.append("\nPublished as Unverified (version not confirmed by a snapshot or Steam): "
                     + ", ".join(f"{v} ×{n}" for v, n in sorted(unverified.items(), key=lambda vn: -vn[1])))
    if conflicts:
        lines.append("\nVersion conflicts (a Steam build id already paired with another version): "
                     + ", ".join(f"{c.get('version')} claimed build {c.get('buildId')} "
                                 f"(paired with {c.get('pairedWith')})" for c in conflicts[:10]))
    if failed:
        lines.append(f"\nFailed uploads: {len(failed)} ({', '.join(sorted(set(failed)))})")

    stats = store.get(STATS_KEY)
    total_runs = _unpack(stats[0]).get("allRuns", 0) if stats else 0
    total_players = len(_read_index(store)[0])
    day = datetime.fromtimestamp(since, timezone.utc).strftime("%Y-%m-%d")
    if data is not None:
        data.update({
            "day": day, "added": added, "total_runs": total_runs, "total_players": total_players,
            "held_unnamed": held_unnamed, "failed": failed, "held_ids": held_ranked,
            "held_more": held_more, "held_mod_line": mod_line, "reject_lines": reject_lines,
            "rejected_unnamed": rejected_unnamed, "rejected_why": sorted(rejected_why),
            "newer_builds": newer, "card_data_version": ours, "log_health": log_health,
            "unverified": sorted(unverified.items(), key=lambda vn: -vn[1]), "version_conflicts": conflicts[:10],
            "players": [{"slug": slug, "name": p["name"], "added": p["added"], "uploads": p["uploads"],
                         "via": "/".join(sorted(p["via"])), "new": p["new"], "held": p["held"],
                         "rejected": p["rejected"]}
                        for slug, p in ranked],
            "snapshots": snaps or [],
            "newest_snapshot": newest_snap,
        })
    if tally is not None:
        tally.update({
            "day": day,
            "TotalPlayers": total_players, "TotalRuns": total_runs,
            "ActivePlayersSite": sum("site" in p["via"] for p in players.values()),
            "ActivePlayersMod": sum("mod" in p["via"] for p in players.values()),
            "NewPlayers": sum(p["new"] for p in players.values()),
            "RunsAdded": added,
        })
    footer = f"\nSite total: {total_runs} runs, {total_players} players."

    if not players and not failed and not held_unnamed and not rejected_unnamed:
        return "Slay My Stats: no uploads yesterday", "No uploads yesterday." + footer
    contributors = sum(p["added"] > 0 for p in players.values())  # not those whose runs were all held
    subject = f"Slay My Stats: {added} new run(s) from {contributors} player(s) yesterday"
    return subject, "\n".join(lines) + "\n" + footer


def _reject_notes(store, upload_id: str) -> list:
    """The owner-only reject detail of one upload, [] when there is none or it can't be read."""
    try:
        got = store.get(rejects.key(upload_id))
        return [e for e in _unpack(got[0])["rejects"] if rejects.valid(e)] if got else []
    except Exception as e:  # noqa: BLE001 -- the email still goes
        print(json.dumps({"reject_note_unread": type(e).__name__}))
        return []


FEEDBACK_PREVIEW = {"prod": 10}  # Monday's open notes shown per site; the rest are counted


def feedback_sections(now: float, query=None, tally: dict | None = None,
                      data: list | None = None) -> list[tuple[str, str]]:
    """The feedback part of the morning email: for each site in FEEDBACK_DIGEST_SITES
    ("prod=https://slay-my-stats.com", comma separated), what came in over the last day, or
    on Mondays the open, incoming and resolved counts and the open notes (prod's: the ten
    most recently touched). Quiet sites add nothing. A `tally` dict, when given, gets
    FeedbackFiled: the notes filed on prod over that day. A `data` list gets each site's
    report_data, for digest_html."""
    from feedback import all_notes, build_report, report_data
    if query is None:
        import boto3
        db = boto3.client("dynamodb")
        query = lambda env: all_notes(db, os.environ["FEEDBACK_TABLE"], env)
    # 8 AM in Chicago is 13:00 or 14:00 UTC, so the UTC weekday is Chicago's.
    period = "weekly" if time.gmtime(now).tm_wday == 0 else "daily"
    sections = []
    for site in filter(None, os.environ.get("FEEDBACK_DIGEST_SITES", "").split(",")):
        env, origin = site.split("=", 1)
        notes = query(env)
        if tally is not None and env == "prod":
            tally["FeedbackFiled"] = sum(now - DIGEST_WINDOW_S <= n.get("created", 0) < now for n in notes)
        rows = report_data(notes, now, period, origin, env.capitalize(), FEEDBACK_PREVIEW.get(env))
        if rows:
            sections.append(build_report(notes, now, period, origin, rows["label"], data=rows))
            if data is not None:
                data.append(rows)
    return sections


# Sent to CloudWatch for the dashboard: nine of the free ten custom metrics (each past ten
# costs about $0.30 a month). The table keeps every field for good; CloudWatch drops daily
# points after 15 months. PageViews and Visitors come from views_section.
ADOPTION_METRICS = ("TotalPlayers", "ActivePlayersSite", "ActivePlayersMod", "NewPlayers", "RunsAdded",
                    "FeedbackFiled", "PageViews", "Visitors", "WhatsNewReactions")


def record_adoption(tally: dict, at: float, table: str | None = None, put_item=None,
                    put_metrics=None, reaction_snapshot_at: float | None = None) -> None:
    """Keep a day's adoption numbers: a row in the adoption table (kept for good) and
    the same numbers as CloudWatch metrics for the dashboard, stamped `at`. Best effort:
    the digest email still goes if this fails."""
    table = table or os.environ.get("ADOPTION_TABLE")
    if not table:
        return  # the dev server and tests have none
    try:
        if put_item is None or put_metrics is None:
            import boto3  # only on Lambda
            put_item = put_item or boto3.client("dynamodb").put_item
            put_metrics = put_metrics or boto3.client("cloudwatch").put_metric_data
        item = {"day": {"S": tally["day"]}}
        item.update({k: {"N": str(v)} for k, v in tally.items() if k != "day"})
        put_item(TableName=table, Item=item)
        stamp = datetime.fromtimestamp(at, timezone.utc)
        reaction_stamp = (datetime.fromtimestamp(reaction_snapshot_at, timezone.utc)
                          if reaction_snapshot_at is not None else stamp)
        put_metrics(Namespace="slay-my-stats", MetricData=[
            {"MetricName": k, "Value": float(tally[k]), "Unit": "Count",
             "Timestamp": reaction_stamp if k == "WhatsNewReactions" else stamp}
            for k in ADOPTION_METRICS if k in tally])
    except Exception as e:  # noqa: BLE001
        print(json.dumps({"adoption_failed": type(e).__name__, "detail": str(e)[:200]}))


VIEWS_KEY = "analytics/views/{day}.json.gz"


# The most of one day's access log that views_section reads before it stops and says so.
VIEWS_MAX_BYTES = 25 * 1024 * 1024  # gzipped
VIEWS_MAX_FILES = 4000
VIEWS_MAX_SECONDS = 60


def views_section(store, day: str, logs=None, log_prefix: str | None = None,
                  tally: dict | None = None, counted: list | None = None,
                  clock=time.monotonic) -> tuple[str, str]:
    """The morning email's page views: the view pings and page loads in the access logs for
    `day` (UTC, YYYY-MM-DD), counted (views.py) and kept as analytics/views/<day>.json.gz,
    then shown next to the six days before it that were kept. The page speed reports
    (speed.py) come from the same pass over the rows, are kept in the same file and
    follow as their own section, compared over two weeks. `logs` is a store over the
    access-log bucket; CloudFront names each file <prefix><distribution>.<day>-<hour>...,
    so one listing finds the day's. Reading stops at the VIEWS_MAX_* limits, and the
    sections then name the day as partial, for as long as it is in their window. The day's totals go into `tally` as PageViews and
    Visitors, for the adoption row and the dashboard; `counted` gets the day's counts, the
    earlier days' and the page speed figures (None if they failed), for digest_html."""
    if logs is None:
        logs = S3Store(os.environ["ACCESS_LOG_BUCKET"])
    prefix = (log_prefix if log_prefix is not None else os.environ.get("ACCESS_LOG_PREFIX", "")) + day
    started = clock()
    reports = speed.Collector(day)
    partial = []

    def rows():
        # One past the file limit is enough to know there are more.
        files = logs.list_sizes(prefix, VIEWS_MAX_FILES + 1)
        known = f"at least {len(files):,}" if len(files) > VIEWS_MAX_FILES else f"{len(files):,}"
        size = 0

        def stop(limit, read):
            partial.append(f"partial: stopped at {limit} ({read:,} of {known} log files read)")

        def late():
            return clock() - started >= VIEWS_MAX_SECONDS

        for n, (key, listed) in enumerate(files):
            if n >= VIEWS_MAX_FILES:
                return stop(f"{VIEWS_MAX_FILES:,} files", n)
            if late():
                return stop(f"{VIEWS_MAX_SECONDS} s", n)
            size += listed
            if size > VIEWS_MAX_BYTES:
                return stop(f"{VIEWS_MAX_BYTES / (1024 * 1024):g} MB of gzipped log", n)
            got = logs.get(key)
            if not got:
                continue
            for i, row in enumerate(views.read_log(got[0])):
                if i % 10_000 == 9_999 and late():
                    return stop(f"{VIEWS_MAX_SECONDS} s", n)
                reports.add(row)
                yield row

    today = views.count_views(rows(), day)
    note = partial[0] if partial else None
    if note:
        today["partial"] = note
    if tally is not None:
        tally.update(PageViews=today["views"], Visitors=today["visitors"])

    def speed_failed(kind):
        print(json.dumps({"speed_failed": kind}))

    speed_ok = not reports.failed
    if speed_ok:
        today["speed"] = reports.result()
        if reports.rejected:
            print(json.dumps({"speed_rejected": reports.rejected}))
    else:
        speed_failed(reports.failed)
    _put_over(store, VIEWS_KEY.format(day=day), _pack(today))
    earlier, older = [], []
    start = datetime.strptime(day, "%Y-%m-%d").replace(tzinfo=timezone.utc).timestamp()
    for back in range(1, speed.DAYS_READ):
        d = datetime.fromtimestamp(start - back * DIGEST_WINDOW_S, timezone.utc).strftime("%Y-%m-%d")
        try:
            got = store.get(VIEWS_KEY.format(day=d))
            if got:
                (earlier if back < 7 else older).append(_unpack(got[0]))
        except Exception as e:  # noqa: BLE001
            if back < 7:
                raise
            speed_ok = False  # only page speed reads this far back
            speed_failed(type(e).__name__)
    headline, _ = views.format_views(today, earlier, SITE_DOMAIN)
    text = "\n".join([f"Visitors: {today['visitors']:,}. Page loads: {today['loads']:,}."]
                     + views.partial_notes([today] + earlier))  # per-page counts stay in the day files
    figures = None
    if speed_ok:
        try:
            figures = speed.summary([today] + earlier + older, day)
            short = speed.format_short(figures)
            # CloudWatch makes one event per "\n"; "\r" keeps the tables in one, findable by name.
            print(("page_speed_full\n" + speed.format_text(figures)).replace("\n", "\r"))
            text += f"\n\nPage speed\n----------\n{short}"
        except Exception as e:  # noqa: BLE001
            figures = None
            speed_failed(type(e).__name__)
    if counted is not None:
        counted[:] = [today, earlier, figures]
    return headline, text


# The nightly rating-cutoff file benchmark.refresh writes (benchmark.BENCHMARK_KEY; a test keeps the
# two equal: benchmark imports this module, so this one can't import it).
CUTOFFS_KEY = "users/_fight-demand.json.gz"
# When that refresh is scheduled. Must match BenchmarkSchedule in
# infra/slay_my_stats/slay_my_stats_stack.py (a test reads the stack source and compares).
CUTOFFS_REFRESH_AT = clock_time(4, 30)
CUTOFFS_REFRESH_TZ = "America/Chicago"


def _finite(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


def _cutoffs_problem(doc) -> str | None:
    """Why this cutoff file is unusable, or None. The browser itself (loadFightBenchmark in
    site/boot.js) only rejects a document without truthy `encounters` and `cuts`, falling back
    to the bundled cutoffs; anything else it accepts, even if malformed, and the page may then
    misread it. So this also flags the shapes js/run-detail.js (fightReadings, actReadings, keepActCut, runReading)
    and js/render-helpers.js (the ratings mix) then read from it: encounters[id].pool is
    [base, Tough] numbers, cuts.run and each of cuts.acts hold guard and pace as two
    numbers, ratings is character -> tier -> counts. Numbers must be finite and not booleans."""
    if not isinstance(doc, dict):
        return "not an object"
    enc, cuts, ratings = doc.get("encounters"), doc.get("cuts"), doc.get("ratings")
    if not isinstance(enc, dict) or not enc:
        return "no encounters"
    if not isinstance(cuts, dict):
        return "no cuts"
    for name, e in enc.items():
        pool = e.get("pool") if isinstance(e, dict) else None
        if not (isinstance(pool, list) and len(pool) == 2 and all(_finite(n) for n in pool)):
            return f"encounter {str(name)[:40]} has no usable pool"
    acts = cuts.get("acts")
    if not isinstance(acts, list):
        return "cuts.acts is not a list"
    for label, cut in [("run", cuts.get("run"))] + [(f"acts[{i}]", c) for i, c in enumerate(acts)]:
        if not isinstance(cut, dict):
            return f"cuts.{label} missing"
        for key in ("guard", "pace"):
            edges = cut.get(key)
            if not (isinstance(edges, list) and len(edges) == 2 and all(_finite(n) for n in edges)):
                return f"cuts.{label}.{key} is not two numbers"
    if ratings is not None:
        if not isinstance(ratings, dict):
            return "ratings is not an object"
        for char, tiers in ratings.items():
            if not isinstance(tiers, dict):
                return f"ratings.{str(char)[:40]} is not an object"
            for tier, counts in tiers.items():
                if not (isinstance(counts, list) and all(_finite(n) for n in counts)):
                    return f"ratings.{str(char)[:40]}.{str(tier)[:10]} is not a list of numbers"
    return None


def _nth_sunday(year: int, month: int, n: int) -> date:
    first = date(year, month, 1)
    return first + timedelta(days=(6 - first.weekday()) % 7 + 7 * (n - 1))


def _chicago_offset_hours(day: date) -> int:
    """UTC offset of America/Chicago at 04:30 on `day`: CDT (-5) from the 2nd Sunday of March
    02:00 local to the 1st Sunday of November 02:00 local, CST (-6) otherwise. This encodes the
    post-2007 US rule by hand so the Lambda needs no timezone database; 04:30 is never inside
    a switch hour, so the date alone decides."""
    return -5 if _nth_sunday(day.year, 3, 2) <= day < _nth_sunday(day.year, 11, 1) else -6


def last_cutoffs_refresh(now: float) -> float:
    """The latest scheduled refresh (CUTOFFS_REFRESH_AT Chicago time, DST per
    _chicago_offset_hours) at or before `now`, as a timestamp."""
    today = datetime.fromtimestamp(now, timezone.utc).date()
    times = []
    for back in (-1, 0, 1):
        day = today + timedelta(days=back)
        local = datetime.combine(day, CUTOFFS_REFRESH_AT, tzinfo=timezone.utc)
        times.append((local - timedelta(hours=_chicago_offset_hours(day))).timestamp())
    return max(t for t in times if t <= now)


def cutoffs_alert(store, now: float) -> str | None:
    """The owner-only alert line for the nightly rating-cutoff file, or None when the latest
    scheduled refresh wrote it and the file is usable. Missing, the site falls back to the
    cutoffs bundled at the last deploy; so it does for a file the browser rejects (no
    encounters or cuts). A stale file is still used live, with no fallback, and a malformed
    one the browser doesn't reject may be too: nothing else would say so. A storage error
    other than a missing key raises."""
    got = store.get(CUTOFFS_KEY)
    if got is None:
        return "RATING CUTOFFS MISSING: site is using cutoffs from the last deploy."
    try:
        problem = _cutoffs_problem(_unpack(got[0]))
    except Exception as e:  # noqa: BLE001
        problem = f"cannot be unpacked ({type(e).__name__})"
    if problem:
        return f"RATING CUTOFFS UNREADABLE: {problem}."
    if got[1] < last_cutoffs_refresh(now):
        return f"RATING CUTOFFS STALE: no cutoff file written since the scheduled 4:30 AM Chicago refresh. Last written {round((now - got[1]) / 3600)} h ago."
    return None


def health_section(store, now: float, day: str, uploads: dict, logs_client=None, account: str = "") -> dict:
    """The Health section of the morning email (health.py): the kill-switch budget (the burst
    alarm), quiet failures in the Lambda logs, the mod's log health, the last profile rebuild and
    the scheduled jobs. Each check is independent and best effort: one that fails says so in its
    own row. HEALTH_LOG_GROUPS ("Ingest=<log group>,...") switches the log checks on, and
    KILL_SWITCH_BUDGET_NAME the budget row; without them (the dev server) they are left out.
    `logs_client` is a CloudWatch Logs client, made on first use."""
    rows = []
    store = health.CountingStore(store)  # the S3 requests the checks themselves make are shown too
    counted = [store]
    budget_name = os.environ.get("KILL_SWITCH_BUDGET_NAME")
    if budget_name:  # first, so the slower log checks below never starve it
        rows += health.run_check("Kill-switch budget", lambda: health.budget_rows(account, budget_name))
    groups = health.parse_groups(os.environ.get("HEALTH_LOG_GROUPS", ""))
    if groups:
        def quiet():
            client = logs_client
            if client is None:
                import boto3  # only on Lambda
                client = boto3.client("logs")
            return health.quiet_failures(client, groups, now)
        rows += health.run_check("Failed quietly", quiet)

        def stalls():
            client = logs_client
            if client is None:
                import boto3  # only on Lambda
                client = boto3.client("logs")
            return health.upload_stall_rows(client, groups, now)
        rows += health.run_check("Upload stalls", stalls)

    rows += health.run_check("Mod logs", lambda: health.mod_log_rows(uploads.get("log_health")))

    def last(key):
        got = store.get(key)
        return _unpack(got[0]) if got else None
    rows += health.run_check("Last profile rebuild", lambda: health.rebuild_rows(last(health.REBUILD_KEY)))
    rows += health.run_check("Daily digest", lambda: health.digest_missed(last(health.DIGEST_KEY), now))

    def picks():
        found = store.list_modified(health.PICKS_KEY)
        return health.freshness_rows(max((m for k, m in found if k == health.PICKS_KEY), default=None), now)
    if os.environ.get("HEALTH_PICKS_FRESHNESS"):  # the pick model runs on prod only
        rows += health.run_check("Pick model file", picks)
    rows.append(health.requests_row(*counted))  # the digest's own record, written after sending, is not in it
    return health.summary(rows)


def _record_digest_run(store, now: float) -> None:
    """The digest's own record, so the next one can tell a missed day. Best effort."""
    try:
        _put_over(store, health.DIGEST_KEY, _pack({"at": int(now)}))
    except Exception as e:  # noqa: BLE001
        print(json.dumps({"digest_record_failed": type(e).__name__, "detail": str(e)[:200]}))


def _account_id(context) -> str:
    """The AWS account id from the running function's ARN (arn:aws:lambda:region:account:...)."""
    parts = str(getattr(context, "invoked_function_arn", "") or "").split(":")
    return parts[4] if len(parts) > 4 and parts[4].isdigit() else ""


def _workshop_date(ts: float) -> str:
    """"Dec 21" in America/Chicago."""
    day = datetime.fromtimestamp(ts, timezone.utc).date()
    local = datetime.fromtimestamp(ts + 3600 * _chicago_offset_hours(day), timezone.utc)
    return f"{local:%b} {local.day}"


def workshop_report(store, now: float) -> dict:
    """The digest's Workshop section data (workshop.py), dates worded. Never raises: a Workshop
    error must never stop the email."""
    try:
        report = workshop.collect(workshop.read_state(store), now)
        report["date_text"] = _workshop_date
    except Exception as e:  # noqa: BLE001
        print(json.dumps({"workshop_failed": type(e).__name__, "detail": str(e)[:200]}))
        report = {**workshop.failed_report(), "date_text": _workshop_date}
    return report


def _save_workshop(store, report: dict) -> None:
    """Only after the email has gone, so nothing is marked seen that was never shown."""
    if report.get("state") is None:
        return
    try:
        _put_over(store, workshop.STATE_KEY, workshop.pack_state(report["state"]))
    except Exception as e:  # noqa: BLE001
        print(json.dumps({"workshop_state_save_failed": type(e).__name__, "detail": str(e)[:200]}))


def digest_handler(event, context):
    """Run by EventBridge Scheduler each morning (prod only): yesterday's uploads, then the
    feedback, then the page views, in one email (SES, HTML from digest_html with
    the text beside it; SNS text if that fails); and the day's adoption
    numbers and page views, kept (the totals also as dashboard metrics). Alert lines (the
    mod snapshot check, then the rating-cutoff file check, cutoffs_alert) lead the text and
    the HTML and add to the subject; each check is independent, and a check that itself
    fails is reported as an alert, never skipped.
    Invoked by hand with {"adoptionBackfill": n}, it instead records the n days before
    yesterday (at most 6: upload results are kept a week), sends no email, and leaves out
    the site totals, which are only known for today.
    The Workshop section (workshop_report) has the mod page's numbers, new comments and
    discussion activity. Invoked by hand with {"workshopDryRun": true}, it only reads Steam and prints
    counts: no email, nothing written."""
    now = time.time()
    store = _get_store()
    if (event or {}).get("workshopDryRun"):
        report = workshop_report(store, now)
        counts = {"found": report["found"], "new": len(report["items"]), "failed": report["failed"]}
        print(json.dumps({"workshop_dry_run": counts}))
        return counts
    backfill = int((event or {}).get("adoptionBackfill", 0))
    if backfill:
        for days in range(1, min(backfill, 6) + 1):
            tally = {}
            build_digest(store, now - days * DIGEST_WINDOW_S, tally)
            feedback_sections(now - days * DIGEST_WINDOW_S, tally=tally)
            tally.pop("TotalPlayers"), tally.pop("TotalRuns")
            record_adoption(tally, now - (days + 0.5) * DIGEST_WINDOW_S)
            print(json.dumps({"adoption_backfill": tally}))
        return
    tally, uploads, sites, counted = {}, {}, [], []
    subject, body = build_digest(store, now, tally, uploads)
    try:
        ws = workshop_report(store, now)
        ws_text = workshop.text_section(ws, ws["date_text"])
        piece = workshop.subject_piece(ws)
    except Exception as e:  # noqa: BLE001
        print(json.dumps({"workshop_failed": type(e).__name__, "detail": str(e)[:200]}))
        ws, ws_text, piece = None, "", None
    if piece:  # before the feedback headlines: SNS cuts a subject at 99 characters
        subject += f" | {piece}"
    if ws and workshop.has_news(ws):
        body = f"{ws_text}\n\n{body}"
    try:  # owner-only: spend, what failed quietly, mod logs, rebuilds, jobs (health.py)
        health_data = health_section(store, now, tally["day"], uploads,
                                     account=_account_id(context))
    except Exception as e:  # noqa: BLE001
        health_data = health.summary([health.row("Health", f"could not run: {type(e).__name__}", True)])
    # Here, not in health_section, so it still runs when the rest of the section fails.
    health_data = health.summary(health_data["rows"] + health.run_check("Spirenet", spirenet.rows))
    heading, health_text = health.text_section(health_data)
    body += f"\n\n{heading}\n{'-' * len(heading)}\n{health_text}"
    if ws and not workshop.has_news(ws):
        body += f"\n\n{ws_text}"
    snap = None
    try:  # owner-only: which snapshot the mod rated yesterday's runs on (snapshots.py)
        snap = snapshots.report_data(store, now)
        snapshots.mark_published(snap)  # only the newest published mod version raises the alert
    except Exception as e:  # noqa: BLE001
        print(json.dumps({"snapshot_report_failed": type(e).__name__, "detail": str(e)[:200]}))
    snap_text = snapshots.section(snap, SITE_DOMAIN)
    sections = feedback_sections(now, tally=tally, data=sites)
    # Page views are counted before the adoption numbers are kept, so they're kept with them.
    # Best effort: the email still goes.
    views_part = ""
    if os.environ.get("ACCESS_LOG_BUCKET"):
        try:
            headline, text = views_section(store, tally["day"], tally=tally, counted=counted)
            views_part = f"\n\n{headline}\n{'-' * len(headline)}\n{text}"
        except Exception as e:  # noqa: BLE001
            print(json.dumps({"views_failed": type(e).__name__, "detail": str(e)[:200]}))
    if os.environ.get("ADOPTION_TABLE") and os.environ.get("FEEDBACK_TABLE"):
        try:
            import boto3
            from reactions import total_reactions
            tally["WhatsNewReactions"] = total_reactions(
                boto3.client("dynamodb"), os.environ["FEEDBACK_TABLE"], "prod")
        except Exception as e:  # noqa: BLE001
            print(json.dumps({"reaction_snapshot_failed": type(e).__name__, "detail": str(e)[:200]}))
    # Daily activity is stamped inside the day it covers. The reaction total is a current snapshot.
    record_adoption(tally, now - DIGEST_WINDOW_S / 2, reaction_snapshot_at=now)
    if sections:
        subject = " | ".join([subject] + [headline for headline, _ in sections])
        body += "".join(f"\n\n{headline}\n{'-' * len(headline)}\n{text}" for headline, text in sections)
    if snap_text:
        body += f"\n\n{snap_text[0]}\n{'-' * len(snap_text[0])}\n{snap_text[1]}"
    proof_line, proof_warn = release_proof_line(store, now)
    body = f"{proof_line}\n\n{body}"
    alerts = []
    try:
        alert = snapshots.alert_line(snap)
    except Exception as e:  # noqa: BLE001
        alert = f"MOD SNAPSHOT CHECK FAILED: {type(e).__name__}"
    if alert:  # first lines, and in the subject: never buried in the totals
        alerts.append(alert)
        subject += " | mod snapshot " + ("check failed" if alert.startswith("MOD SNAPSHOT CHECK FAILED") else "mismatch")
    try:  # owner-only: the nightly rating-cutoff file (cutoffs_alert)
        cutoffs = cutoffs_alert(store, now)
    except Exception as e:  # noqa: BLE001
        cutoffs = f"RATING CUTOFFS CHECK FAILED: {type(e).__name__}"
    print(json.dumps({"cutoffs_alert": cutoffs}))
    if cutoffs:
        alerts.append(cutoffs)
        word = cutoffs.split(":", 1)[0].removeprefix("RATING CUTOFFS ").lower()
        subject += f" | rating cutoffs {word}"
    if health_data["flagged"]:
        subject += " | health: check this"
    if alerts:
        body = "\n\n".join(alerts) + "\n\n" + body
    # Page views go last and stay out of the subject.
    body += views_part
    print(json.dumps({"digest": subject}))
    try:
        html = digest_html.render(uploads, sites, tuple(counted) if counted else None, SITE_DOMAIN, snap,
                                 alerts=[cutoffs] if cutoffs else None, health=health_data, workshop=ws,
                                 proof=(proof_line, proof_warn))
    except Exception as e:  # noqa: BLE001
        print(json.dumps({"digest_html_failed": type(e).__name__, "detail": str(e)[:200]}))
        html = None
    sent = _send_digest(subject, body, html)
    if sent and ws:
        _save_workshop(store, ws)
    _record_digest_run(store, now)
    if sent:
        _keep_digest_copy(store, now, sent, body, html)


def _keep_digest_copy(store, now: float, sent: tuple[str, str], text: str, html: str | None) -> None:
    """A private copy of the email just sent, one per America/Chicago weekday, for
    tools/read_digest.py. Best effort: the email has already gone."""
    try:
        transport, subject = sent
        day = datetime.fromtimestamp(now, timezone.utc).date()
        weekday = datetime.fromtimestamp(now + 3600 * _chicago_offset_hours(day), timezone.utc).weekday()
        key = f"{health.DIGEST_SENT_PREFIX}{weekday}.json.gz"
        doc = {"schema": 1, "at": int(now), "transport": transport, "subject": subject, "text": text,
               "html": html if transport == "ses" else None}
        if _put_over(store, key, _pack(doc)):
            print(json.dumps({"digest_copy": key}))
        else:
            print(json.dumps({"digest_copy_failed": "StoreConflict", "detail": key}))
    except Exception as e:  # noqa: BLE001
        print(json.dumps({"digest_copy_failed": type(e).__name__, "detail": str(e)[:200]}))


def _send_digest(subject: str, text: str, html: str | None) -> tuple[str, str] | None:
    """The morning email goes through SES, so it can carry the HTML tables with the plain
    text beside them. SNS email is text only, so it stays the fallback: on the dev server
    (no DIGEST_FROM), when the HTML couldn't be built, or when SES refuses.
    Returns ("ses" or "sns", the subject as sent), or None when it was handed to neither."""
    sender, to = os.environ.get("DIGEST_FROM"), os.environ.get("DIGEST_TO")
    if sender and to and html:
        try:
            import boto3  # only on Lambda
            boto3.client("sesv2").send_email(
                FromEmailAddress=sender, Destination={"ToAddresses": [to]},
                Content={"Simple": {"Subject": {"Data": subject[:200], "Charset": "UTF-8"},
                                    "Body": {"Text": {"Data": text, "Charset": "UTF-8"},
                                             "Html": {"Data": html, "Charset": "UTF-8"}}}})
            return "ses", subject[:200]
        except Exception as e:  # noqa: BLE001
            print(json.dumps({"digest_ses_failed": type(e).__name__, "detail": str(e)[:200]}))
    _alert(subject, text)
    # _alert sends nothing without a topic, and cuts the subject to 99
    return ("sns", subject[:99]) if os.environ.get("ALERT_TOPIC_ARN") else None
