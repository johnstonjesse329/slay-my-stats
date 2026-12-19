"""The feedback inbox, kept in the shared DynamoDB table (docs/prod-feedback-plan.md).

Served at /auth/feedback (session.py): gamma's auth Lambda on gamma, the ingest Lambda on prod.
Each request's signed session cookie is checked here, so the direct Function URL is no way
around it. Which environment a note belongs to is fixed by
the Lambda's own FEEDBACK_ENV, never by the request; FEEDBACK_READ_ENVS lists the ones it may
read (gamma reads prod too, prod never reads gamma), and IAM holds each role to those.

Items, all keyed by env (partition) and sk:
    note      sk = the note id; the note's JSON in `body`, plus plus_count and the index keys
    +1        sk = vote#<note id>#<steam id>
    throttle  sk = rate#<steam id>#<UTC hour>, deleted by TTL
    reply     sk = reply#<note id>#<created, 10 digits>-<8 hex>; `body` holds the reply's JSON
              (id = the sk, note, author, comment, created, and hidden / hidden_by / hidden_at)
    follow    sk = follow#<steam id>#<note id>; `at` and `seen` (unix seconds). Who gets the
              note's unread dot: written for the author, repliers and +1ers, and for every admin on each
              new note (seen 0, so it is unread for them until they open it) and each reply
    report    sk = report#<reply id>#<steam id>; `at`. One per player per reply
    FB-n      env = counter, sk = seq

A note also carries plain attributes beside its body (so the body-conditioned edits are not
touched): reply_count, activity (when it last got a reply, resolution or backlog change) and
activity_by (who; a new note starts with its filing as activity), and reports_pending (replies with an open report). A note is unread for a follower when activity is newer than their `seen`
and somebody else caused it.

Reads that are not a page of the inbox: GET ?unread=1 is the count and ids of this player's unread
followed notes; with &notes=1 it also returns those notes themselves (every status, most recent
activity first, read by id so their age or state never matters), for the "New for you" view.
They go through the same masking as any other read.
"""
import base64
import hashlib
import json
import os
import re
import time
import urllib.parse
import uuid

PAGE_SIZE = 25
READ_LIMIT = 400  # items one request may read for a page view, which filters what it reads
COMMIT = re.compile(r"[0-9a-f]{7,40}")
COMMIT_URL = re.compile(r"https://github\.com/johnstonjesse329/(slay-my-stats|slay-my-stats-mod)/commit/([0-9a-f]{7,40})")
CATEGORIES = {"bug": "Bug", "feature": "Feature request", "improvement": "Improvement idea", "kudos": "Kudos"}
NOTE_ID = re.compile(r"feedback/\d{10}-[a-f0-9]{32}\.json")
OUTCOMES = ("done", "declined", "duplicate")
STATUSES = ("open", "waiting", "backlog", "resolved", "all")
RESOLUTION = ("resolved_by", "resolved_at", "close_note", "resolved_in", "outcome", "duplicate_of")
ENVS = ("gamma", "prod")
RATE_WRITES = 60  # writes one player may make in a UTC hour...
RATE_NOTES = 10   # ...of which new notes
RATE_REPLIES = 20  # ...and of which replies
REPLY_ID = re.compile(r"reply#feedback/\d{10}-[a-f0-9]{32}\.json#\d{10}-[a-f0-9]{8}")
REPLY_MAX = 2000
# Index name -> its sort key. Every index is partitioned on env, like the table, so the IAM
# rule on env (dynamodb:LeadingKeys) covers the indexes too.
INDEXES = {"base": "sk", "ByState": "st", "ByStateCategory": "stcat", "ByCategory": "cat", "ByPage": "pg"}


def _outcome(data):
    """The validated close fields of a resolve request; ValueError when they do not fit.

    done needs a close note unless the note is kudos (check_done_note, once the note is known;
    the commit, a GitHub commit URL of either repo, is optional), declined needs a close note saying why, and
    duplicate needs the id of the note it repeats. Every user can read these, so an
    unexplained decline is refused here rather than left to the person closing it.
    """
    outcome = data.get("outcome")
    close_note = data.get("close_note", "")
    commit = str(data.get("resolved_in", "")).strip().lower()
    duplicate_of = data.get("duplicate_of", "")
    if (outcome not in OUTCOMES or not isinstance(close_note, str) or len(close_note.strip()) > 2000
            or not isinstance(duplicate_of, str)):
        raise ValueError()
    close_note = close_note.strip()
    if commit:
        match = COMMIT_URL.fullmatch(commit)  # a URL is rendered as a link, so only our two repos pass
        if not match:
            raise Refused(400, "Paste the GitHub commit URL (github.com/johnstonjesse329/slay-my-stats or slay-my-stats-mod, /commit/<hash>).")
        commit = "https://github.com/johnstonjesse329/%s/commit/%s" % match.groups()
    if outcome == "declined" and not close_note:
        raise Refused(400, "Declined needs a note saying why.")
    if outcome == "duplicate" and not NOTE_ID.fullmatch(duplicate_of):
        raise Refused(400, "Duplicate needs the id of the note it repeats.")
    return {"outcome": outcome, "close_note": close_note, "resolved_in": commit if outcome == "done" else "",
            "duplicate_of": duplicate_of if outcome == "duplicate" else ""}


def check_done_note(fields, category):
    """Done needs a note on what changed, except on kudos: thanks has nothing to change."""
    if fields.get("outcome") == "done" and not fields.get("close_note") and category != "kudos":
        raise Refused(400, "Done needs a note on what changed.")


def _state(note):
    """open, backlog or resolved: backlog is an open note we will take on, but not now."""
    if note.get("resolved"):
        return "resolved"
    return "backlog" if note.get("backlog") else "open"


def _matches(note, status):
    """Whether a note belongs to a status filter. `waiting` (Needs info) is an open note with a question out."""
    if status == "all":
        return True
    if status == "waiting":
        return _state(note) == "open" and bool(note.get("waiting"))
    return _state(note) == status


def _backlog(note, steam, on, reason):
    """Put an open note in the backlog, or take it back out. Resolved notes are left alone."""
    if note.get("resolved"):
        return False
    if on:
        note.pop("waiting", None)
        note["backlog"] = {"by": steam, "at": int(time.time()), "reason": reason}
    elif "backlog" in note:
        del note["backlog"]
    else:
        return False
    return True


def _resolve(note, steam, resolved, fields):
    """Resolve or reopen a note in place, keeping who did it, when, why and in which commit.

    Reopening moves the resolution into the note's history rather than erasing it, so a note
    that was closed, reopened and closed again still shows every step. Resolving a note that is
    already resolved changes nothing, so a second click cannot overwrite the first resolution.
    """
    now = int(time.time())
    if resolved:
        if note.get("resolved"):
            return
        check_done_note(fields, note.get("category"))
        note.pop("backlog", None)
        note.pop("waiting", None)
        note.update(resolved=True, resolved_by=steam, resolved_at=now, **fields)
    elif note.get("resolved"):
        entry = {k: note.pop(k, None) for k in RESOLUTION}
        entry.update(reopened_by=steam, reopened_at=now)
        note.setdefault("history", []).append(entry)
        note["resolved"] = False


_NAMES = {}          # steam id -> (looked up at, display name); warm Lambdas reuse it
NAME_TTL = 6 * 3600


_db = None


def _dynamodb():
    """The DynamoDB client, built on first use and reused by warm Lambdas."""
    global _db
    if _db is None:
        import boto3
        _db = boto3.client("dynamodb")
    return _db


_NO_NAME = {}       # steam id -> when a lookup found nothing; not asked again for NO_NAME_TTL
NO_NAME_TTL = 60


def _steam_name(steam):
    """A player's current Steam display name, or None if Steam could not be asked."""
    cached = _NAMES.get(steam)
    if cached and time.time() - cached[0] < NAME_TTL:
        return cached[1]
    if time.time() - _NO_NAME.get(steam, -NO_NAME_TTL) < NO_NAME_TTL:
        return None  # an outage must not cost every request a slow call per player
    try:
        from handler import lookup_steam_name
        name = lookup_steam_name(steam)
    except Exception:
        name = None
    if name:
        _NAMES[steam] = (time.time(), name)
    else:
        _NO_NAME[steam] = time.time()
    return name


def _prime(notes, env=None):
    """Look up everything `_named` will need for these notes at once: the display names in one
    Steam call (50 ids each, so the reply fits the read cap), then the profile slugs side by side. Only fills the caches;
    anything missed here is looked up by `_named` as before."""
    try:
        import handler
        ids = list(dict.fromkeys(str(n[f]) for n in notes for f in ("author", "resolved_by") if n.get(f)))
        now = time.time()
        todo = [i for i in ids if not (_NAMES.get(i) and now - _NAMES[i][0] < NAME_TTL)
                and now - _NO_NAME.get(i, -NO_NAME_TTL) >= NO_NAME_TTL]
        key = handler._steam_api_key() if todo else None
        got = set()
        for start in range(0, len(todo) if key else 0, 50):
            chunk = todo[start:start + 50]
            try:
                q = urllib.parse.urlencode({"key": key, "steamids": ",".join(chunk)})
                players = json.loads(handler._http_get(f"{handler.PLAYER_SUMMARIES_URL}?{q}"))["response"]["players"]
            except Exception:  # the key is in the URL, so say nothing; the fallback below asks again
                continue
            for p in players:
                if p.get("steamid") in chunk and p.get("personaname"):
                    _NAMES[p["steamid"]] = (now, p["personaname"])
                    got.add(p["steamid"])
        # Ids the batch did not return take the single-id path (API, then profile XML).
        handler._parallel(_steam_name, [i for i in todo if i not in got])
        authors = dict.fromkeys((str(n["author"]), env or n.get("env")) for n in notes if n.get("author"))
        handler._parallel(lambda a: _profile_slug(*a), authors)
    except Exception:
        pass


_SLUGS = {}          # (bucket, steam id) -> (looked up at, slug or None); warm Lambdas reuse it
_STORES = {}         # bucket -> S3Store


def _profile_slug(steam, env=None):
    """The slug of a player's published profile, or None (no profile, or the store could not be read).

    Profiles live in the data bucket of the site the player uploaded to, so the note's `env`
    picks the bucket: a prod note on gamma reads the prod bucket (PROD_DATA_BUCKET), anything
    else this Lambda's own DATA_BUCKET. On gamma the auth function may only GetObject ids/* and users/*."""
    own = os.environ.get("DATA_BUCKET")
    bucket = os.environ.get("PROD_DATA_BUCKET") if env == "prod" and os.environ.get("PROD_DATA_BUCKET") else own
    cached = _SLUGS.get((bucket, steam))
    if cached and time.time() - cached[0] < NAME_TTL:
        return cached[1]
    try:
        import handler
        if bucket == own:
            store = handler._get_store()
        else:
            store = _STORES.get(bucket) or _STORES.setdefault(bucket, handler.S3Store(bucket))
        player = store.get(handler.id_key(steam))
        slug = player and handler._unpack(player[0]).get("slug")
        slug = slug if slug and store.get(handler.blob_key(slug)) else None
    except Exception:
        return None
    _SLUGS[(bucket, steam)] = (time.time(), slug)
    return slug


def _named(note, env=None):
    """The note as sent to the page: who wrote and who resolved it, by Steam name. Names are looked
    up per response, never stored on the note, so a rename shows up and nothing extra is kept.
    `env` (default: the note's own) says whose bucket holds the author's profile."""
    out = dict(note)
    for field in ("author", "resolved_by"):
        name = note.get(field) and _steam_name(str(note[field]))
        if name:
            out[field + "_name"] = name
    slug = note.get("author") and _profile_slug(str(note["author"]), env or note.get("env"))
    if slug:  # a site path, never the Steam ID, so it survives `_masked` for every reader
        out["author_page"] = "/u/" + urllib.parse.quote(slug, safe="")
    return out


def _valid_path(path) -> bool:
    r"""A path on this site: one leading slash, and no backslash or control character a browser
    could read as a second slash (so "/\evil.example" never becomes a link off the site)."""
    return (isinstance(path, str) and path.startswith("/") and not path.startswith("//") and len(path) <= 3000
            and "\\" not in path and not any(ord(c) < 0x20 or ord(c) == 0x7F for c in path))


ID_FIELDS = ("author", "resolved_by", "reopened_by", "by", "hidden_by")  # every place a note records a Steam ID


def _masked(note, steam):
    """The note as a non-admin reader sees it: other players' Steam IDs, at any depth (backlog,
    history), become an opaque tag keyed on the session secret, so notes by one person still group
    without naming the account. Builds a copy; the stored note is untouched."""
    import hmac
    import session

    def tag(who):
        return "p" + hmac.new(session._key(), str(who).encode(), hashlib.sha256).hexdigest()[:12]

    def walk(value):
        if isinstance(value, list):
            return [walk(v) for v in value]
        if isinstance(value, dict):
            return {k: tag(v) if k in ID_FIELDS and v and str(v) != steam else walk(v) for k, v in value.items()}
        return value
    return walk(note)


class Refused(Exception):
    """A request the inbox turns down: the HTTP status and the message the panel shows."""
    def __init__(self, status, message):
        super().__init__(message)
        self.status, self.message = status, message


def _code(error):
    """The DynamoDB error code of a botocore ClientError, or "" for anything else."""
    return getattr(error, "response", {}).get("Error", {}).get("Code", "")


def _page_hash(path):
    """A page's key in the ByPage index: a raw path can pass the 1 KB key limit."""
    return hashlib.sha256(path.encode()).hexdigest()[:20]


def _index_keys(note):
    """The index sort keys a note is filed under. A note without a type stays out of the type indexes."""
    state, nid, category = _state(note), note["id"], note.get("category")
    keys = {"st": f"{state}#{nid}", "pg": f"{_page_hash(note.get('path', ''))}#{nid}"}
    if category:
        keys.update(stcat=f"{state}#{category}#{nid}", cat=f"{category}#{nid}")
    return keys


def note_item(env, note, plus_count, filed=False):
    """A note as a table item. The note's own JSON goes in `body` (its target holds fractional pixel
    sizes, which DynamoDB numbers would turn into Decimals); seq and created sit beside it. A note
    being filed now (`filed`) starts with its filing as activity by its author."""
    item = {"env": {"S": env}, "sk": {"S": note["id"]}, "body": {"S": json.dumps(note)},
            "created": {"N": str(int(note.get("created", 0)))}, "plus_count": {"N": str(int(plus_count))}}
    if filed and note.get("author"):  # unread for the admins who follow it
        item["activity"] = {"N": str(int(note.get("created", 0)))}
        item["activity_by"] = {"S": str(note["author"])}
    if isinstance(note.get("seq"), int):
        item["seq"] = {"N": str(note["seq"])}
    item.update({name: {"S": value} for name, value in _index_keys(note).items()})
    return item


def vote_key(env, note_id, steam):
    return {"env": {"S": env}, "sk": {"S": f"vote#{note_id}#{steam}"}}


def vote_item(env, note_id, steam, at):
    return {**vote_key(env, note_id, steam), "at": {"N": str(int(at))}}


def _from_item(item):
    """The note as the page sees it: its stored fields, its env and its +1 count."""
    note = json.loads(item["body"]["S"])
    note["env"] = item["env"]["S"]
    note["plus_count"] = int(item.get("plus_count", {}).get("N", "0"))
    note["reply_count"] = int(item.get("reply_count", {}).get("N", "0"))
    note["activity"] = int(item.get("activity", {}).get("N", "0"))
    note["reports_pending"] = int(item.get("reports_pending", {}).get("N", "0"))
    if "activity_by" in item:  # private: _with_votes turns it into `unread` and drops it
        note["_by"] = item["activity_by"]["S"]
    return note


def follow_key(env, steam, note_id):
    return {"env": {"S": env}, "sk": {"S": f"follow#{steam}#{note_id}"}}


def _plan(scope, path, status, category):
    """Which index answers a view, the prefix its keys start with, and the filter a page view applies.

    Each index key ends in the note id, so ascending order is newest first. A page has few notes,
    so This page reads ByPage and checks status and type itself.
    """
    if scope == "page":
        def keep(note):
            return (note.get("path") == path and _matches(note, status)
                    and (not category or note.get("category") == category))
        return "ByPage", _page_hash(path) + "#", keep
    state = "open" if status == "waiting" else status
    keep = (lambda note: _matches(note, status)) if status == "waiting" else None
    if status != "all" and category:
        return "ByStateCategory", f"{state}#{category}#", keep
    if status != "all":
        return "ByState", f"{state}#", keep
    if category:
        return "ByCategory", f"{category}#", None
    return "base", "feedback/", None


def _key(env, note_id, index, prefix):
    """The key to resume a query after this note, as DynamoDB's LastEvaluatedKey would give it."""
    key = {"env": {"S": env}, "sk": {"S": note_id}}
    if index != "base":
        key[INDEXES[index]] = {"S": prefix + note_id}
    return key


def _query(db, table, env, plan, start, want):
    """Up to `want` notes of one env from `start`, newest first, and the key to go on from (None at the end)."""
    index, prefix, keep = plan
    args = {"TableName": table, "KeyConditionExpression": "#e = :e AND begins_with(#s, :p)",
            "ExpressionAttributeNames": {"#e": "env", "#s": INDEXES[index]},
            "ExpressionAttributeValues": {":e": {"S": env}, ":p": {"S": prefix}}}
    if index != "base":
        args["IndexName"] = index
    notes, read = [], 0
    while True:
        args["Limit"] = 100 if keep else want - len(notes)
        if start:
            args["ExclusiveStartKey"] = start
        page = db.query(**args)
        items = page.get("Items", [])
        for i, item in enumerate(items):
            read += 1
            note = _from_item(item)
            if keep and not keep(note):
                continue
            notes.append(note)
            if len(notes) >= want:
                more = i + 1 < len(items) or "LastEvaluatedKey" in page
                return notes, (_key(env, note["id"], index, prefix) if more else None)
        start = page.get("LastEvaluatedKey")
        if not start:
            return notes, None
        if read >= READ_LIMIT:
            return notes, start


def _encode_cursor(cursor):
    """{env: key or None (from the start)} -> the opaque string the page sends back; envs read to the end are left out."""
    plain = {env: key and {name: value["S"] for name, value in key.items()} for env, key in cursor.items()}
    return base64.urlsafe_b64encode(json.dumps(plain, separators=(",", ":")).encode()).decode()


def _decode_cursor(raw, envs, plan):
    """The cursor the page sent, checked strictly: only the envs being read, and keys of exactly the
    shape this view's index gives, for a real note id. Anything else is a 400."""
    index, prefix, _ = plan
    try:
        plain = json.loads(base64.urlsafe_b64decode(raw.encode()))
    except ValueError:
        raise Refused(400, "Invalid page cursor.")
    names = {"env", "sk"} | ({INDEXES[index]} if index != "base" else set())
    if not isinstance(plain, dict) or not plain or not set(plain) <= set(envs):
        raise Refused(400, "Invalid page cursor.")
    cursor = {}
    for env, key in plain.items():
        if key is not None:
            if (not isinstance(key, dict) or set(key) != names or key["env"] != env
                    or not isinstance(key["sk"], str) or not NOTE_ID.fullmatch(key["sk"])
                    or (index == "base" and not key["sk"].startswith(prefix))
                    or (index != "base" and key[INDEXES[index]] != prefix + key["sk"])):
                raise Refused(400, "Invalid page cursor.")
            key = {name: {"S": value} for name, value in key.items()}
        cursor[env] = key
    return cursor


def _read(db, table, plan, cursor):
    """A page of notes across the envs in the cursor, merged newest first, and the cursor for the next page.

    Each env is read for a full page; what is not shown is read again next time from the last note
    shown of that env, so Both never skips or repeats a note.
    """
    index, prefix, _ = plan
    found, read = [], {}
    for env, start in cursor.items():
        notes, end = _query(db, table, env, plan, start, PAGE_SIZE)
        found += notes
        read[env] = (notes, end, start)
    page = sorted(found, key=lambda n: n["id"])[:PAGE_SIZE]
    following = {}
    for env, (notes, end, start) in read.items():
        shown = [n for n in page if n["env"] == env]
        if len(shown) < len(notes):
            following[env] = _key(env, shown[-1]["id"], index, prefix) if shown else start
        elif end is not None:
            following[env] = end
    return page, (_encode_cursor(following) if following else None)


def _with_votes(db, table, notes, steam, refresh=False):
    """Read personal votes, and refresh note bodies and totals for lists read from an index."""
    pairs = [(note, vote_key(note["env"], note["id"], steam)) for note in notes]
    keys = [vote for _, vote in pairs]
    keys.extend(follow_key(note["env"], steam, note["id"]) for note in notes)
    if refresh:
        keys.extend({"env": {"S": note["env"]}, "sk": {"S": note["id"]}} for note, _ in pairs)
    items = _batch_get(db, table, keys)
    result = []
    for note, vote in pairs:
        env = note["env"]
        if refresh:
            current = items.get((env, note["id"]))
            if not current:
                continue
            note = _from_item(current)
        follow = items.get((env, f"follow#{steam}#{note['id']}"))
        by = note.pop("_by", None)
        unread = bool(follow and note.get("activity", 0) > int(follow.get("seen", {}).get("N", "0"))
                      and by != steam)
        result.append({**note, "plus_mine": (env, vote["sk"]["S"]) in items,
                       "following": follow is not None, "unread": unread})
    _prime(result)
    return [_named(note) for note in result]


_ALIASES = {"#body": "body", "#seen": "seen", "#act": "activity", "#by": "activity_by", "#rc": "reply_count",
            "#rp": "reports_pending", "#at": "at"}


def _batch_get(db, table, keys, projection="env, sk, #body, plus_count, #rc, #rp, #act, #by, #seen", names=None):
    """{(env, sk): item} for the keys that exist, read consistently in batches of 100."""
    items, keys = {}, list(keys)
    names = names or {k: v for k, v in _ALIASES.items() if k in projection}
    while keys:
        batch, keys = keys[:100], keys[100:]
        request = {table: {"Keys": batch, "ProjectionExpression": projection,
                           "ExpressionAttributeNames": names, "ConsistentRead": True}}
        while request:
            got = db.batch_get_item(RequestItems=request)
            for item in got.get("Responses", {}).get(table, []):
                items[item["env"]["S"], item["sk"]["S"]] = item
            request = got.get("UnprocessedKeys") or None
    return items


def _get(db, table, env, note_id):
    item = db.get_item(TableName=table, Key={"env": {"S": env}, "sk": {"S": note_id}}, ConsistentRead=True).get("Item")
    if not item:
        raise Refused(404, "That note no longer exists.")
    return item


def _throttle(db, table, env, steam, creating, replying=False):
    """Count this write against the player's hour; refuse once the hour is used up (FB-24).

    One conditional ADD, so two writes at once cannot both slip under the cap. The counter
    deletes itself (TTL on `expires`) a day after its hour.
    """
    hour = int(time.time() // 3600)
    names, values = {"#n": "n", "#x": "expires"}, {":one": {"N": "1"}, ":max": {"N": str(RATE_WRITES)},
                                                     ":exp": {"N": str((hour + 25) * 3600)}}
    update, condition = "SET #x = if_not_exists(#x, :exp) ADD #n :one", "(attribute_not_exists(#n) OR #n < :max)"
    if creating:
        names["#c"] = "c"
        values[":cmax"] = {"N": str(RATE_NOTES)}
        update += ", #c :one"
        condition += " AND (attribute_not_exists(#c) OR #c < :cmax)"
    if replying:
        names["#r"] = "r"
        values[":rmax"] = {"N": str(RATE_REPLIES)}
        update += ", #r :one"
        condition += " AND (attribute_not_exists(#r) OR #r < :rmax)"
    try:
        db.update_item(TableName=table, Key={"env": {"S": env}, "sk": {"S": f"rate#{steam}#{hour}"}},
                       UpdateExpression=update, ConditionExpression=condition,
                       ExpressionAttributeNames=names, ExpressionAttributeValues=values)
    except Exception as error:
        if _code(error) != "ConditionalCheckFailedException":
            raise
        raise Refused(429, "That's a lot of feedback for one hour. Try again later.")


def _change(db, table, env, note_id, steam, change, bump=False):
    """Apply change(note) -> bool on condition its body and state are still the ones read.
    An edit cannot overwrite a concurrent edit or moderation action. The body and state keys are written;
    plus_count is left to the +1 transactions. With `bump`, a change that happened also sets the note's
    activity (now, by `steam`), which is what makes it unread for its followers."""
    item = _get(db, table, env, note_id)
    note = json.loads(item["body"]["S"])
    if not change(note):
        return
    names, values = {"#b": "body", "#st": "st"}, {":b": {"S": json.dumps(note)}, ":was": item["st"],
                                                   ":old": item["body"],
                                                   ":st": {"S": _index_keys(note)["st"]}}
    update = "SET #b = :b, #st = :st"
    if "stcat" in item:
        names["#sc"] = "stcat"
        values[":sc"] = {"S": _index_keys(note)["stcat"]}
        update += ", #sc = :sc"
    if bump:
        names.update({"#act": "activity", "#by": "activity_by"})
        values.update({":now": {"N": str(int(time.time()))}, ":by": {"S": steam}})
        update += ", #act = :now, #by = :by"
    try:
        db.update_item(TableName=table, Key={"env": {"S": env}, "sk": {"S": note_id}}, UpdateExpression=update,
                       ConditionExpression="#st = :was AND #b = :old",
                       ExpressionAttributeNames=names, ExpressionAttributeValues=values)
    except Exception as error:
        if _code(error) != "ConditionalCheckFailedException":
            raise
        raise Refused(409, "Someone changed this note just now. Refresh and try again.")


def _plus(db, table, env, note_id, steam, on):
    """Give or take back this player's +1: the vote item and the count move together in one transaction.

    The vote is put only if absent and deleted only if present, so a repeat fails its condition
    and changes nothing: one +1 per player, and the count stays exact.
    """
    note_key = {"env": {"S": env}, "sk": {"S": note_id}}
    count = {"Update": {"TableName": table, "Key": note_key, "UpdateExpression": "ADD plus_count :d",
                        "ConditionExpression": "attribute_exists(sk)",
                        "ExpressionAttributeValues": {":d": {"N": "1" if on else "-1"}}}}
    vote = ({"Put": {"TableName": table, "Item": vote_item(env, note_id, steam, time.time()),
                     "ConditionExpression": "attribute_not_exists(sk)"}} if on else
            {"Delete": {"TableName": table, "Key": vote_key(env, note_id, steam),
                        "ConditionExpression": "attribute_exists(sk)"}})
    try:
        db.transact_write_items(TransactItems=[vote, count])
    except Exception as error:
        if _code(error) != "TransactionCanceledException":
            raise
        _get(db, table, env, note_id)  # a missing note is a 404; otherwise it was a repeat
    if on:
        follow(db, table, env, steam, note_id)


def follow(db, table, env, steam, note_id, seen=None, now=None):
    """Follow a note (a no-op if already following). A new row starts as seen now; an existing one
    keeps its `seen` unless one is given."""
    now = int(now if now is not None else time.time())
    names, values = {"#at": "at", "#seen": "seen"}, {":at": {"N": str(now)}}
    if seen is None:
        values[":seen"] = {"N": str(now)}
        update = "SET #at = if_not_exists(#at, :at), #seen = if_not_exists(#seen, :seen)"
    else:
        values[":seen"] = {"N": str(int(seen))}
        update = "SET #at = if_not_exists(#at, :at), #seen = :seen"
    db.update_item(TableName=table, Key=follow_key(env, steam, note_id), UpdateExpression=update,
                   ExpressionAttributeNames=names, ExpressionAttributeValues=values)


def mark_seen(db, table, env, steam, note_id, now=None):
    """The note has been read up to now. Does nothing for someone who does not follow it."""
    now = int(now if now is not None else time.time())
    try:
        db.update_item(TableName=table, Key=follow_key(env, steam, note_id), UpdateExpression="SET #seen = :now",
                       ConditionExpression="attribute_exists(sk)", ExpressionAttributeNames={"#seen": "seen"},
                       ExpressionAttributeValues={":now": {"N": str(now)}})
    except Exception as error:
        if _code(error) != "ConditionalCheckFailedException":
            raise


def _comment_reply(comment):
    if not isinstance(comment, str) or not 1 <= len(comment.strip()) <= REPLY_MAX:
        raise Refused(400, f"Use a reply of 1–{REPLY_MAX} characters.")
    return comment.strip()


def add_reply(db, table, env, steam, note_id, comment, now=None):
    """Add a reply, bump the note's activity and reply count, and make the replier (seen now) and the
    note's author followers, so the author is told. Every admin (ADMIN_STEAM_IDS) other than the replier
    is made a follower too if they are not already, so a note filed before admins were followed
    on creation still badges them. Returns the reply."""
    comment = _comment_reply(comment)
    now = int(now if now is not None else time.time())
    note = json.loads(_get(db, table, env, note_id)["body"]["S"])
    reply = {"id": f"reply#{note_id}#{now:010d}-{uuid.uuid4().hex[:8]}", "note": note_id, "author": steam,
             "comment": comment, "created": now}
    try:
        db.transact_write_items(TransactItems=[
            {"Put": {"TableName": table, "ConditionExpression": "attribute_not_exists(sk)",
                     "Item": {"env": {"S": env}, "sk": {"S": reply["id"]}, "body": {"S": json.dumps(reply)}}}},
            {"Update": {"TableName": table, "Key": {"env": {"S": env}, "sk": {"S": note_id}},
                        "UpdateExpression": "ADD #rc :one SET #act = :now, #by = :by",
                        "ConditionExpression": "attribute_exists(sk)",
                        "ExpressionAttributeNames": {"#rc": "reply_count", "#act": "activity", "#by": "activity_by"},
                        "ExpressionAttributeValues": {":one": {"N": "1"}, ":now": {"N": str(now)},
                                                      ":by": {"S": steam}}}},
            {"Update": {"TableName": table, "Key": follow_key(env, steam, note_id),
                        "UpdateExpression": "SET #at = if_not_exists(#at, :now), #seen = :now",
                        "ExpressionAttributeNames": {"#at": "at", "#seen": "seen"},
                        "ExpressionAttributeValues": {":now": {"N": str(now)}}}}])
    except Exception as error:
        if _code(error) != "TransactionCanceledException":
            raise
        _get(db, table, env, note_id)  # gone meanwhile: 404
        raise Refused(409, "That reply could not be saved. Try again.")
    if str(note.get("author")) != steam and note.get("author"):
        try:  # best effort: notes from before follows still tell their author
            db.put_item(TableName=table, ConditionExpression="attribute_not_exists(sk)",
                        Item={**follow_key(env, str(note["author"]), note_id), "at": {"N": str(now)},
                              "seen": {"N": str(int(note.get("created", 0)))}})
        except Exception as error:
            if _code(error) != "ConditionalCheckFailedException":
                raise
    for admin in dict.fromkeys(os.environ.get("ADMIN_STEAM_IDS", "").split(",")):
        if not admin or admin == steam:
            continue
        try:  # best effort: an admin with no follow row on an older note still gets the badge
            db.put_item(TableName=table, ConditionExpression="attribute_not_exists(sk)",
                        Item={**follow_key(env, admin, note_id), "at": {"N": str(now)},
                              "seen": {"N": str(int(note.get("created", 0)))}})
        except Exception as error:
            if _code(error) != "ConditionalCheckFailedException":
                raise
    if note.get("waiting") and str(note.get("author")) == steam:  # the author answered: no longer waiting
        try:
            _change(db, table, env, note_id, steam, lambda n: n.pop("waiting", None) is not None)
        except Refused:
            pass
    return reply


def ask(db, table, env, steam, note_id, comment, on=True, now=None):
    """Ask the author for more information (the admin's question is a reply) and mark the note as
    waiting; or with on=False take the mark off, no reply needed. Resolving, the backlog and the
    author's own reply also clear it. The caller checks that `steam` is an admin."""
    now = int(now if now is not None else time.time())
    if not on:
        _change(db, table, env, note_id, steam, lambda n: n.pop("waiting", None) is not None, bump=True)
        return None
    note = json.loads(_get(db, table, env, note_id)["body"]["S"])
    if _state(note) != "open":
        raise Refused(400, "Only an open note can need more information.")
    posted = add_reply(db, table, env, steam, note_id, comment, now=now)

    def mark(n):
        n["waiting"] = {"by": steam, "at": now}
        return True
    _change(db, table, env, note_id, steam, mark, bump=True)
    return posted


def _reply_row(db, table, env, reply_id):
    key = {"env": {"S": env}, "sk": {"S": reply_id}}
    item = db.get_item(TableName=table, Key=key, ConsistentRead=True).get("Item")
    if not item:
        raise Refused(404, "That reply no longer exists.")
    return key, item, json.loads(item["body"]["S"])


def _reply_writes(table, env, key, item, reply, pending=0):
    """The transaction items that write a changed reply body on condition it is still the one read;
    with `pending` (+1 or -1), the note's reports_pending moves in the same transaction."""
    items = [{"Update": {"TableName": table, "Key": key, "UpdateExpression": "SET #b = :b",
                         "ConditionExpression": "#b = :old", "ExpressionAttributeNames": {"#b": "body"},
                         "ExpressionAttributeValues": {":b": {"S": json.dumps(reply)}, ":old": item["body"]}}}]
    if pending:
        items.append({"Update": {"TableName": table, "Key": {"env": {"S": env}, "sk": {"S": reply["note"]}},
                                 "UpdateExpression": "ADD #rp :d", "ConditionExpression": "attribute_exists(sk)",
                                 "ExpressionAttributeNames": {"#rp": "reports_pending"},
                                 "ExpressionAttributeValues": {":d": {"N": str(pending)}}}})
    return items


def _commit_reply(db, items):
    try:
        db.transact_write_items(TransactItems=items)
    except Exception as error:
        if _code(error) != "TransactionCanceledException":
            raise
        raise Refused(409, "Someone changed this reply just now. Refresh and try again.")


def report_reply(db, table, env, steam, reply_id, now=None):
    """Report a reply, once per player (a repeat changes nothing). The reply's report_count goes up and
    reports_open is set; the first open report on a reply also counts it in the note's reports_pending,
    all in one transaction with the player's report row. A player cannot report their own reply."""
    now = int(now if now is not None else time.time())
    key, item, reply = _reply_row(db, table, env, reply_id)
    if str(reply.get("author")) == steam:
        raise Refused(403, "You cannot report your own reply.")
    row = {"env": {"S": env}, "sk": {"S": f"report#{reply_id}#{steam}"}}
    if "Item" in db.get_item(TableName=table, Key=row, ConsistentRead=True):
        return {**reply, "reported": True}
    was_open = bool(reply.get("reports_open"))
    reply.update(report_count=int(reply.get("report_count", 0)) + 1, reports_open=True)
    items = _reply_writes(table, env, key, item, reply, 0 if was_open else 1)
    items.append({"Put": {"TableName": table, "Item": {**row, "at": {"N": str(now)}},
                          "ConditionExpression": "attribute_not_exists(sk)"}})
    _commit_reply(db, items)
    return {**reply, "reported": True}


def clear_reports(db, table, env, steam, reply_id):
    """Mark a reply's reports dealt with (the admin's call): reports_open off and the note's
    reports_pending down by one. The report rows stay, so nobody can report the same reply twice.
    The caller checks that `steam` is an admin."""
    key, item, reply = _reply_row(db, table, env, reply_id)
    if reply.get("reports_open"):
        reply["reports_open"] = False
        _commit_reply(db, _reply_writes(table, env, key, item, reply, -1))
    return reply


def reported_by(db, table, env, steam, reply_ids):
    """The ids among `reply_ids` this player has reported."""
    keys = [{"env": {"S": env}, "sk": {"S": f"report#{r}#{steam}"}} for r in reply_ids]
    found = _batch_get(db, table, keys, "env, sk, #at") if keys else {}
    return {r for r in reply_ids if (env, f"report#{r}#{steam}") in found}


def hide_reply(db, table, env, steam, reply_id, hidden=True, now=None):
    """Hide a reply from non-admins (or show it again). The caller checks that `steam` is an admin."""
    key, item, reply = _reply_row(db, table, env, reply_id)
    pending = 0
    if hidden:
        reply.update(hidden=True, hidden_by=steam, hidden_at=int(now if now is not None else time.time()))
        if reply.get("reports_open"):  # hiding settles its reports
            reply["reports_open"], pending = False, -1
    else:
        for field in ("hidden", "hidden_by", "hidden_at"):
            reply.pop(field, None)
    _commit_reply(db, _reply_writes(table, env, key, item, reply, pending))
    return reply


def replies(db, table, env, note_id):
    """A note's replies, oldest first."""
    args = {"TableName": table, "KeyConditionExpression": "#e = :e AND begins_with(#s, :p)",
            "ExpressionAttributeNames": {"#e": "env", "#s": "sk"},
            "ExpressionAttributeValues": {":e": {"S": env}, ":p": {"S": f"reply#{note_id}#"}}}
    found = []
    while True:
        page = db.query(**args)
        found += [json.loads(item["body"]["S"]) for item in page.get("Items", [])]
        if "LastEvaluatedKey" not in page:
            return found
        args["ExclusiveStartKey"] = page["LastEvaluatedKey"]


def _follows(db, table, env, steam, limit=READ_LIMIT):
    """{note id: seen} for the notes this player follows in one env, newest note first, up to `limit`."""
    prefix = f"follow#{steam}#"
    args = {"TableName": table, "KeyConditionExpression": "#e = :e AND begins_with(#s, :p)",
            "ExpressionAttributeNames": {"#e": "env", "#s": "sk"},
            "ExpressionAttributeValues": {":e": {"S": env}, ":p": {"S": prefix}}}
    found = {}
    while len(found) < limit:
        page = db.query(**args)
        for item in page.get("Items", []):
            found[item["sk"]["S"][len(prefix):]] = int(item.get("seen", {}).get("N", "0"))
        if "LastEvaluatedKey" not in page:
            break
        args["ExclusiveStartKey"] = page["LastEvaluatedKey"]
    return dict(list(found.items())[:limit])


def unread(db, table, env, steam):
    """Ids of the followed notes with activity this player has not seen and did not cause."""
    seen = _follows(db, table, env, steam)
    items = _batch_get(db, table, [{"env": {"S": env}, "sk": {"S": n}} for n in seen],
                       "env, sk, #act, #by")
    return [n for n, at in seen.items() if (item := items.get((env, n)))
            and int(item.get("activity", {}).get("N", "0")) > at
            and item.get("activity_by", {}).get("S") != steam]


def backfill_follows(db, table, env, apply=False):
    """Follow rows for notes filed before follows existed: every note's author and every +1 voter,
    marked seen now so nothing turns unread at once. Existing rows are never overwritten.
    Counts only unless `apply`."""
    now = int(time.time())
    notes = {n["id"]: n for n in all_notes(db, table, env)}
    wanted = {(str(n["author"]), nid) for nid, n in notes.items() if n.get("author")}
    existing = set()
    for prefix in ("vote#", "follow#"):
        args = {"TableName": table, "KeyConditionExpression": "#e = :e AND begins_with(#s, :p)",
                "ExpressionAttributeNames": {"#e": "env", "#s": "sk"},
                "ExpressionAttributeValues": {":e": {"S": env}, ":p": {"S": prefix}},
                "ProjectionExpression": "sk"}
        while True:
            page = db.query(**args)
            for item in page.get("Items", []):
                first, _, rest = item["sk"]["S"].partition("#")
                if prefix == "vote#":
                    nid, _, who = rest.rpartition("#")
                    if nid in notes:
                        wanted.add((who, nid))
                else:
                    who, _, nid = rest.partition("#")
                    existing.add((who, nid))
            if "LastEvaluatedKey" not in page:
                break
            args["ExclusiveStartKey"] = page["LastEvaluatedKey"]
    missing = sorted(wanted - existing)
    created = 0
    if apply:
        for who, nid in missing:
            try:
                db.put_item(TableName=table, ConditionExpression="attribute_not_exists(sk)",
                            Item={**follow_key(env, who, nid), "at": {"N": str(now)}, "seen": {"N": str(now)}})
                created += 1
            except Exception as error:
                if _code(error) != "ConditionalCheckFailedException":
                    raise
    return {"notes": len(notes), "wanted": len(wanted), "existing": len(wanted & existing),
            "missing": len(missing), "created": created}


def _create(db, table, env, steam, note):
    """Number the note (one sequence across both envs), then put it and its author's +1 together.
    A failed put leaves a gap in the numbers, never a repeat."""
    got = db.update_item(TableName=table, Key={"env": {"S": "counter"}, "sk": {"S": "seq"}},
                         UpdateExpression="ADD #v :one", ExpressionAttributeNames={"#v": "value"},
                         ExpressionAttributeValues={":one": {"N": "1"}}, ReturnValues="UPDATED_NEW")
    note["seq"] = int(got["Attributes"]["value"]["N"])
    created = str(int(note["created"]))
    admins = [a for a in dict.fromkeys(os.environ.get("ADMIN_STEAM_IDS", "").split(",")) if a and a != steam]
    db.transact_write_items(TransactItems=[
        {"Put": {"TableName": table, "ConditionExpression": "attribute_not_exists(sk)",
                 "Item": {**follow_key(env, admin, note["id"]), "at": {"N": created}, "seen": {"N": "0"}}}}
        for admin in admins] + [
        {"Put": {"TableName": table, "Item": note_item(env, note, 1, filed=True), "ConditionExpression": "attribute_not_exists(sk)"}},
        {"Put": {"TableName": table, "Item": vote_item(env, note["id"], steam, note["created"]),
                 "ConditionExpression": "attribute_not_exists(sk)"}},
        {"Put": {"TableName": table, "ConditionExpression": "attribute_not_exists(sk)",
                 "Item": {**follow_key(env, steam, note["id"]), "at": {"N": str(int(note["created"]))},
                          "seen": {"N": str(int(note["created"]))}}}}])


def file_from_mod(data, steam):
    """Create only, after the mod endpoint has verified the Steam ticket."""
    version = data.get("modVersion")
    if not isinstance(version, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9.+_-]{0,63}", version):
        raise Refused(400, "Invalid mod version.")
    context = data.get("fight")
    if context is not None:
        if not isinstance(context, dict):
            raise Refused(400, "Invalid fight context.")
        encounter, turn, card = context.get("encounter"), context.get("turn"), context.get("lastCard")
        if (not isinstance(encounter, str) or not re.fullmatch(r"[A-Za-z0-9_.-]{1,120}", encounter)
                or (turn is not None and (type(turn) is not int or not 1 <= turn <= 100000))):
            raise Refused(400, "Invalid fight context.")
        context = {"encounter": encounter, "turn": turn}
        if card is not None:
            if not isinstance(card, str) or not re.fullmatch(r"[A-Za-z0-9_.-]{1,120}", card):
                raise Refused(400, "Invalid card context.")
            context["lastCard"] = card

    target = {"kind": "mod", "text": "In-game"}
    if context is not None:
        target["fight"] = context
    try:
        note = _new_note({"comment": data.get("comment"), "category": data.get("category"),
                          "path": "/", "target": target}, steam, os.environ["FEEDBACK_ORIGIN"])
    except (ValueError, TypeError):
        raise Refused(400, "Invalid feedback. Use a comment of 1–4000 characters.") from None
    note.update(source="mod", mod_version=version)
    db = _dynamodb()
    table, env = os.environ["FEEDBACK_TABLE"], os.environ["FEEDBACK_ENV"]
    _throttle(db, table, env, steam, creating=True)
    _create(db, table, env, steam, note)
    return {"seq": note["seq"]}


def handle(event):
    def reply(status, body):
        return {"statusCode": status, "headers": {"content-type": "application/json",
                "cache-control": "no-store"}, "body": json.dumps(body)}

    import session
    steam = session.steam_id(event)
    if not steam:
        return reply(401, {"message": "Sign in to gamma again to use feedback." if os.environ.get("GAMMA_ORIGIN")
                           else "Sign in through Steam to use feedback."})
    method = event.get("requestContext", {}).get("http", {}).get("method")
    if method not in ("GET", "POST"):
        return reply(405, {"message": "Method not allowed."})
    origin = session.origin()
    if method == "POST" and not session.same_origin(event):
        return reply(403, {"message": "Feedback must be sent from the site."})
    table, env = os.environ["FEEDBACK_TABLE"], os.environ["FEEDBACK_ENV"]
    readable = [e for e in os.environ.get("FEEDBACK_READ_ENVS", env).split(",") if e in ENVS] or [env]
    admin = steam in [s for s in os.environ.get("ADMIN_STEAM_IDS", "").split(",") if s]
    about = {"me": steam, "env": env, "envs": readable, "admin": admin}
    db = _dynamodb()
    try:
        if method == "GET":
            view = _get_view(db, table, readable, env, steam, event)
            if "notes" in view:
                view["notes"] = [_served(n, steam, admin, _public_note) for n in view["notes"]]
            if "replies" in view:
                view["replies"] = [_served(r, steam, admin, _public_reply) for r in view["replies"]]
            return reply(200, {**about, **view})
        out = _post(db, table, env, steam, admin, origin, event)
        if "note" in out:
            out["note"] = _served(out["note"], steam, admin, _public_note)
        if "reply" in out:
            out["reply"] = _served(out["reply"], steam, admin, _public_reply)
        return reply(200, {**about, **out})
    except Refused as refused:
        return reply(refused.status, {"message": refused.message})


def _served(item, steam, admin, public):
    """A note or reply as sent: `author_admin` set when an admin wrote it (worked out now, never
    stored), then, for a non-admin reader, `public`'s masking and stripping. Builds a copy."""
    out = dict(item)
    admins = [s for s in os.environ.get("ADMIN_STEAM_IDS", "").split(",") if s]
    if out.get("author") and str(out["author"]) in admins:
        out["author_admin"] = True
    return out if admin else public(out, steam)


def _public_note(note, steam):
    """A note as a non-admin reader sees it: IDs masked, and the admin-only counters left out."""
    out = _masked(note, steam)
    out.pop("reports_pending", None)
    return out


def _public_reply(reply, steam):
    """A reply as a non-admin reader sees it: IDs masked, a hidden reply's text left out, and the
    report counters (admin-only) removed."""
    out = _masked(reply, steam)
    for field in ("report_count", "reports_open"):
        out.pop(field, None)
    if reply.get("hidden"):
        out["comment"] = ""
    return out


def _mine(db, table, envs, steam, status, category, source):
    """The notes this player follows in `envs`, most recent activity first, in one page (no cursor).
    Honors the status, category and source filters; scope=page's path does not apply."""
    stubs = [{"env": e, "id": n} for e in envs for n in _follows(db, table, e, steam)]
    notes = _with_votes(db, table, stubs, steam, refresh=True)
    notes = [n for n in notes if _matches(n, status)
             and (not category or n.get("category") == category)
             and (not source or n.get("source", "website") == source)]
    return sorted(notes, key=lambda n: max(n.get("activity", 0), n.get("created", 0)), reverse=True)


def _get_view(db, table, readable, env, steam, event):
    params = dict(urllib.parse.parse_qsl(event.get("rawQueryString", "")))
    if params.get("unread"):  # the new-activity count, for the badge
        ids = unread(db, table, env, steam)
        if not params.get("notes"):
            return {"unread": len(ids), "ids": ids}
        # The notes themselves, by id: an unread note can be old and resolved, so no page of a list holds it.
        found = _with_votes(db, table, [{"env": env, "id": n} for n in ids], steam, refresh=True)
        found.sort(key=lambda n: max(n.get("activity", 0), n.get("created", 0)), reverse=True)
        return {"unread": len(ids), "ids": ids, "notes": found, "next": None}
    if "id" in params:  # one note, for a ?feedback= link
        if not NOTE_ID.fullmatch(params["id"]):
            raise Refused(400, "Invalid note id.")
        for e in readable:
            item = db.get_item(TableName=table, Key={"env": {"S": e}, "sk": {"S": params["id"]}}).get("Item")
            if item:
                found = replies(db, table, e, params["id"])
                mine = reported_by(db, table, e, steam, [r["id"] for r in found])
                _prime(found, e)
                return {"notes": _with_votes(db, table, [_from_item(item)], steam), "next": None,
                        "replies": [{**_named(r, e), **({"reported": True} if r["id"] in mine else {})}
                                    for r in found]}
        return {"notes": [], "next": None, "replies": []}
    scope = params.get("scope", "site")
    if scope not in ("page", "site", "mine"):
        raise Refused(400, "Scope must be page, site or mine.")
    if scope == "mine":
        status, category = params.get("status", "all"), params.get("category", "")
        source = params.get("source", "")
        which = params.get("env", env)
        envs = readable if which == "both" else [which]
        if (status not in STATUSES or (category and category not in CATEGORIES) or source not in ("", "website", "mod")
                or not set(envs) <= set(readable)):
            raise Refused(400, "Invalid filter.")
        return {"notes": _mine(db, table, envs, steam, status, category, source), "next": None, "scope": scope}
    if scope == "page" and not _valid_path(params.get("path")):
        raise Refused(400, "A page view needs a path.")
    status, category = params.get("status", "all"), params.get("category", "")
    if status not in STATUSES or (category and category not in CATEGORIES):
        raise Refused(400, "Status must be open, waiting, backlog, resolved or all, and category a known type.")
    source = params.get("source", "")
    if source not in ("", "website", "mod"):
        raise Refused(400, "Source must be website or mod.")
    which = params.get("env", env)
    envs = readable if which == "both" else [which]
    if not set(envs) <= set(readable):
        raise Refused(400, "Environment must be one this inbox can read.")
    plan = _plan(scope, params.get("path", ""), status, category)
    if source:
        index, prefix, keep = plan
        plan = (index, prefix, lambda note: (keep is None or keep(note))
                and note.get("source", "website") == source)
    cursor = _decode_cursor(params["cursor"], envs, plan) if params.get("cursor") else {e: None for e in envs}
    notes, following = _read(db, table, plan, cursor)
    current = _with_votes(db, table, notes, steam, refresh=True)
    # The index can still point to a note that has since left this state. Keep its cursor position.
    notes = [note for note in current if _matches(note, status)
             and (not category or note.get("category") == category)]
    return {"notes": notes, "next": following, "scope": scope}


def _post(db, table, env, steam, admin, origin, event):
    action = "create"
    try:
        raw = event.get("body") or ""
        if len(raw) > 40000:
            raise ValueError()
        data = json.loads(base64.b64decode(raw) if event.get("isBase64Encoded") else raw)
        action = data.get("action", "create") if isinstance(data, dict) else "create"
        if action not in ("create", "edit", "plus", "resolve", "backlog", "reply", "hide", "seen", "report"):
            raise ValueError()
        if action in ("hide", "report"):
            reply_id = data.get("reply", "")
            if not isinstance(reply_id, str) or not REPLY_ID.fullmatch(reply_id):
                raise ValueError()
            if data.get("env", env) != env:
                raise Refused(403, f"Replies from {data.get('env')} can only be changed there.")
            if action == "hide" and not admin:
                raise Refused(403, "Only the site's admin can hide replies.")
            hidden = bool(data.get("hidden", True))
        elif action != "create":
            note_id = data.get("id", "")
            if not NOTE_ID.fullmatch(note_id):
                raise ValueError()
            if data.get("env", env) != env:
                raise Refused(403, f"Notes from {data.get('env')} can only be changed there.")
            if action in ("resolve", "backlog") and not admin:
                raise Refused(403, "Only the site's admin can resolve or backlog notes.")
        if action == "reply":
            comment = _comment_reply(data.get("comment", ""))
        if action == "edit":
            try:
                comment = _comment(data)
            except ValueError:
                raise Refused(400, "Use a comment of 1–4000 characters.")
            change = lambda note: _edit(note, steam, comment)
        elif action == "resolve":
            resolved = bool(data.get("resolved"))
            fields = _outcome(data) if resolved else {}
            change = lambda note: _changed(note, lambda n: _resolve(n, steam, resolved, fields))
        elif action == "backlog":
            reason = data.get("reason", "")
            if not isinstance(reason, str) or len(reason.strip()) > 500:
                raise ValueError()
            on = bool(data.get("on"))
            change = lambda note: _backlog(note, steam, on, reason.strip())
        elif action == "create":
            note = _new_note(data, steam, origin)
    except (ValueError, TypeError, AttributeError):
        if action == "create":
            raise Refused(400, "Invalid feedback. Use a comment of 1–4000 characters.")
        raise Refused(400, "That change could not be saved. Refresh and try again.")
    if action == "hide":  # an admin's moderation, like resolve: not counted against the hour
        return {"reply": hide_reply(db, table, env, steam, reply_id, hidden)}
    if action == "seen":  # one write per opened note: not counted, so reading never uses up replying
        _get(db, table, env, note_id)
        mark_seen(db, table, env, steam, note_id)
        return {"note": _with_votes(db, table, [_from_item(_get(db, table, env, note_id))], steam)[0]}
    _throttle(db, table, env, steam, action == "create", action == "reply")
    if action == "report":
        return {"reply": _named(report_reply(db, table, env, steam, reply_id), env)}
    out = {}
    if action == "create":
        _create(db, table, env, steam, note)
        note_id = note["id"]
    elif action == "plus":
        _plus(db, table, env, note_id, steam, bool(data.get("on")))
    elif action == "reply":
        out["reply"] = _named(add_reply(db, table, env, steam, note_id, comment), env)
    else:
        _change(db, table, env, note_id, steam, change, bump=action in ("resolve", "backlog"))
    out["note"] = _with_votes(db, table, [_from_item(_get(db, table, env, note_id))], steam)[0]
    return out


def _changed(note, change):
    """Run an in-place change and say whether it changed anything."""
    before = json.dumps(note, sort_keys=True)
    change(note)
    return json.dumps(note, sort_keys=True) != before


def _comment(data):
    comment = data.get("comment", "")
    if not isinstance(comment, str):
        raise ValueError()
    comment = comment.strip()
    if not 1 <= len(comment) <= 4000:
        raise ValueError()
    return comment


def _edit(note, steam, comment):
    if str(note.get("author")) != steam:
        raise Refused(403, "Only the author can edit this note.")
    if note["comment"] == comment:
        return False
    note["comment"] = comment
    return True


def _new_note(data, steam, origin):
    comment = _comment(data)
    category = data.get("category")  # notes from before categories have none
    if category is not None and category not in CATEGORIES:
        raise ValueError()
    path = data.get("path", "")
    target = data.get("target", {})
    if not _valid_path(path) or not isinstance(target, dict) or len(json.dumps(target)) > 12000:
        raise ValueError()
    # The exact page URL, so a report can be reopened without guessing the host.
    # Older clients send only the path; those notes still get one.
    url = data.get("url") or origin + path
    if (not isinstance(url, str) or len(url) > 3200
            or not (url == origin or url.startswith(origin + "/"))):
        raise ValueError()
    now = int(time.time())
    note = {"id": f"feedback/{9999999999 - now:010d}-{uuid.uuid4().hex}.json", "created": now, "author": steam,
            "comment": comment, "path": path, "url": url, "target": target, "resolved": False}
    if category:
        note["category"] = category
    return note


def all_notes(db, table, env):
    """Every note of one env, newest first, for the digests and the batch tool."""
    args = {"TableName": table, "KeyConditionExpression": "#e = :e AND begins_with(sk, :p)",
            "ExpressionAttributeNames": {"#e": "env"},
            "ExpressionAttributeValues": {":e": {"S": env}, ":p": {"S": "feedback/"}}}
    notes = []
    while True:
        page = db.query(**args)
        notes += [{k: v for k, v in _from_item(item).items() if k != "_by"} for item in page.get("Items", [])]
        if "LastEvaluatedKey" not in page:
            return notes
        args["ExclusiveStartKey"] = page["LastEvaluatedKey"]


def _line(row):
    text = row["text"] if len(row["text"]) <= 100 else row["text"][:99] + "…"
    text = f"[{row['kind']}] {text}" if row["kind"] else text
    text = f"FB-{row['seq']} {text}" if row["seq"] is not None else text
    return f"{row['who']}: {text}\n  {row['url']}"


def touched(note):
    """When an open note last changed state: filed, reopened, or put in the backlog.
    Comment edits and +1s leave no timestamp, so they don't count."""
    times = [note.get("created", 0), (note.get("backlog") or {}).get("at", 0)]
    times += [h.get("reopened_at") or 0 for h in note.get("history", [])]
    return max(times)


def preview_row(note, origin):
    """One note as the digest shows it: FB number, category, comment, author, +1s and link."""
    return {"seq": note.get("seq") if isinstance(note.get("seq"), int) else None,
            "kind": CATEGORIES.get(note.get("category")),
            "text": " ".join(note.get("comment", "").split()),
            "who": _named(note).get("author_name") or "…" + str(note.get("author", "?"))[-4:],
            "plus": int(note.get("plus_count") or 0),
            "url": note.get("url") or origin + note.get("path", "")}


def report_data(notes, now, period, origin, label, preview=None):
    """One site's (`label`: "Prod", "Gamma") part of the owner's morning email, as counts and
    rows, or None when there is nothing worth sending. build_report writes it as text,
    digest_html as tables.

    "daily" lists what came in over the last day, leaving out notes already resolved, and sends nothing on a quiet day (replies
    reported by players still make a day worth sending). "weekly"
    always sends: how many notes are open, how many came in and how many were resolved over
    the week, and the open ones: all of them oldest first or, with `preview` set, that many,
    most recently touched first, with the rest only counted. Notes resolved before
    resolutions were timestamped have no date, so they are not counted as resolved this week.
    """
    window = 86400 if period == "daily" else 7 * 86400
    since = now - window
    opened = [n for n in notes if _state(n) == "open"]
    later = [n for n in notes if _state(n) == "backlog"]
    waiting = [n for n in opened if n.get("waiting")]
    reported = [n for n in notes if (n.get("reports_pending") or 0) > 0]
    new = sorted((n for n in notes if n.get("created", 0) >= since), key=lambda n: n["created"])
    if period == "daily":  # a note already closed (a release test, a quick fix) is not news
        new = [n for n in new if _state(n) != "resolved"]
    closed = [n for n in notes if n.get("resolved") and n.get("resolved_at", 0) >= since]
    if period == "daily":
        if not new and not reported:
            return None
        shown, listed = new, "new"
    elif preview:
        shown, listed = sorted(opened, key=lambda n: -touched(n))[:preview], "recent"
    else:
        shown, listed = sorted(opened, key=lambda n: n.get("created", 0)), "open"
    return {"label": label, "period": period, "open": len(opened), "backlog": len(later),
            "waiting": len(waiting), "reported": len(reported), "new": len(new), "resolved": len(closed), "listed": listed,
            "rows": [preview_row(n, origin) for n in shown],
            "more": len(opened) - len(shown) if listed == "recent" else 0}


def build_report(notes, now, period, origin, label, preview=None, data=None):
    """One site's section of the morning email as (headline, plain text), or None (see
    report_data, or pass its result as `data`)."""
    data = data or report_data(notes, now, period, origin, label, preview)
    if data is None:
        return None
    lines = "\n".join(_line(row) for row in data["rows"])
    flagged = f"Replies reported: {data['reported']} (feedback_batch.py reports)\n" if data["reported"] else ""
    if period == "daily":
        head = (f"New feedback in the last day: {data['new']}. Open in total: {data['open']}, "
                f"backlog: {data['backlog']}, Needs info: {data['waiting']}.\n{flagged}\n")
        return f"{label} feedback: {data['new']} new, {data['open']} open", head + lines
    body = (f"Open in total: {data['open']}, backlog: {data['backlog']}, Needs info: {data['waiting']}\n"
            f"Came in this week: {data['new']}\nResolved this week: {data['resolved']}\n{flagged}")
    if data["rows"]:
        title = "Open, most recently touched" if data["listed"] == "recent" else "Still open"
        body += f"\n{title}:\n" + lines
        if data["more"]:
            body += f"\n…and {data['more']} more open"
    return (f"{label} feedback, this week: {data['open']} open, {data['new']} in, {data['resolved']} resolved",
            body)
