"""
tools/blob_cache.py — a verified local copy of the S3 objects the rebuild tools read in bulk.

Bytes are kept once, in a file named by their sha256; a SQLite (WAL) index maps (bucket, key) to
that file with the ETag, size, LastModified, content headers and metadata of the GET or PUT that
brought it. A blob is in place before its row, every read re-hashes it, and a body shorter or longer
than S3 announced is never kept.

A successful put is kept too, so what was just written is not downloaded again. PutObject returns no
LastModified: such a row is trusted when a listing or response shows its ETag (and size, in a
listing), and takes that LastModified then. A failed put and a delete drop the row.

The bulk per-player objects (raw uploads, logs, month files, co-op files) are served with no request
when a listing taken in this scope shows the same ETag, size and LastModified (to the second), and
fetched whole when it shows another.
Everything else (summaries, indexes, stats, seeds, links, ids, and a key the listing lacks or that
this process has just written) is a GET conditional on the cached ETag, which brings no body when
unchanged: a listing costs about 12 GETs, more than it would save on those. A metadata-only rewrite
inside the same second as the cached one, or before a put's row has a LastModified, is not seen.

`attach(store, synced=folder)` also reads a folder copy of the bucket (tools/s3_cache.py's
<root>/<stage>), only read: an object whose bytes there have the MD5 that a listing of this scope
gives as its ETag is served from it, with or without `revalidate`, and with no metadata. Writes stay
conditional against S3, and a key this process has written is never served from the copy.

Without `synced` and without `revalidate`, raw/ and telemetry/ keys are read that way from
<cache root>/<stage> of the two data buckets; other keys are not, since the copy carries no metadata.
With `revalidate` only a folder that was passed in is read.

`attach(store)` puts this behind a handler.S3Store. Call store.new_scope() before each player's work
so the listings are fresh. coop/ writes and deletes are conditional (412), and coop/ is listed again
after every links read, so a links file is never built from seeds older than itself.
"""

import hashlib
import json
import os
import re
import secrets
import sqlite3
import sys
import threading
import time
from email.utils import parsedate_to_datetime
from pathlib import Path

sys.path.append(str(Path(__file__).resolve().parent))
import cache_home  # noqa: E402

ENV_ROOT = "SMS_BLOB_CACHE"  # tools/deploy.py sets it: a deploy runs from an export, not the checkout
_REPO_ROOT = Path(__file__).resolve().parent.parent

CACHEABLE = re.compile(r"^(?:(?:raw|telemetry)/[^/]+/[^/]+|coop/[^/]+|users/[^/_][^/]*/\d{4}-\d{2}\.json\.gz)$")
_LINKS = re.compile(r"^users/[^/_][^/]*/_coop\.json\.gz$")
_SUMMARY_OR_MONTH = re.compile(r"^users/[^/_][^/]*(?:\.json\.gz|/\d{4}-\d{2}\.json\.gz)$")
_HEADERS = ("ContentType", "ContentEncoding", "CacheControl", "ContentDisposition", "ContentLanguage")
STAGES = {"slay-my-stats-data": "prod", "slay-my-stats-gamma-data": "gamma"}
_WRITE_ONCE = ("raw/", "telemetry/")  # read from the synced copy without being asked


def default_root() -> Path:
    given = os.environ.get(ENV_ROOT)
    return Path(given) if given else cache_home.folder(_REPO_ROOT) / "blobs"


class BlobCache:
    """The files and the index. Safe across processes and threads. A cache that cannot be read or
    written only costs downloads: it warns once and the caller gets S3's bytes."""

    def __init__(self, root=None):
        self.root = Path(root) if root else default_root()
        self._local = threading.local()
        self._warned = False

    def _warn(self, exc):
        if not self._warned:
            self._warned = True
            print(f"Warning: the local S3 cache at {self.root} failed ({type(exc).__name__}); "
                  "reading from S3 where it cannot be used.", file=sys.stderr, flush=True)

    def _db(self):
        db = getattr(self._local, "db", None)
        if db is None:
            self.root.mkdir(parents=True, exist_ok=True)
            db = sqlite3.connect(self.root / "index.sqlite", timeout=60, isolation_level=None)
            for attempt in range(50):  # switching a new index to WAL does not wait on its own
                try:
                    db.execute("PRAGMA journal_mode=WAL")
                    db.execute("CREATE TABLE IF NOT EXISTS objects (bucket TEXT, key TEXT, sha256 TEXT, "
                               "etag TEXT, size INTEGER, modified REAL, headers TEXT, metadata TEXT, "
                               "PRIMARY KEY (bucket, key))")
                    break
                except sqlite3.OperationalError:
                    if attempt == 49:
                        raise
                    time.sleep(0.1)
            self._local.db = db
        return db

    def _blob(self, sha):
        return self.root / sha[:2] / sha

    def load(self, bucket, key, listed):
        """(body, modified, etag, metadata) when the copy is the listed version and still hashes to
        its name, else None. `listed` is (etag, size, modified in whole seconds)."""
        held = self.entry(bucket, key, listed)
        return None if held is None else held[:4]

    def entry(self, bucket, key, listed):
        """load(), followed by the content headers of the copy."""
        held = self.row(bucket, key)
        if held is None:
            return None
        body, modified, etag, metadata, headers = held
        if (etag, len(body)) != listed[:2]:
            return None
        if modified is None:
            modified = listed[2]
            self.adopt(bucket, key, etag, modified)
        elif int(modified) != listed[2]:
            return None
        return body, modified, etag, metadata, headers

    def has_index(self):
        """Whether anything was ever kept here: row() would create the folder."""
        return (self.root / "index.sqlite").is_file()

    def row(self, bucket, key):
        """(body, modified, etag, metadata, headers) of the copy, current or not, when it still
        hashes to its name. `modified` is None for a put no listing or response has shown yet."""
        try:
            row = self._db().execute("SELECT sha256, etag, size, modified, metadata, headers FROM objects "
                                     "WHERE bucket = ? AND key = ?", (bucket, key)).fetchone()
            if row is None:
                return None
            sha, etag, size, modified, metadata, headers = row
            body = self._blob(sha).read_bytes()
            if len(body) != size or hashlib.sha256(body).hexdigest() != sha:
                return None
            return body, modified, etag, json.loads(metadata), json.loads(headers)
        except (OSError, sqlite3.Error, ValueError) as exc:
            self._warn(exc)
            return None

    def adopt(self, bucket, key, etag, modified):
        """Give a put's row the LastModified S3 has since shown for it."""
        try:
            self._db().execute("UPDATE objects SET modified = ? WHERE bucket = ? AND key = ? AND etag = ? "
                               "AND modified IS NULL", (modified, bucket, key, etag))
        except (OSError, sqlite3.Error) as exc:
            self._warn(exc)

    def save(self, bucket, key, body, obj):
        """Keep what a GET returned or a PUT sent: the blob first, then the row that points at it."""
        try:
            sha = hashlib.sha256(body).hexdigest()
            self._publish(self._blob(sha), body, sha)
            headers = {h: obj[h] for h in _HEADERS if h in obj}
            self._db().execute("INSERT OR REPLACE INTO objects VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                               (bucket, key, sha, obj["ETag"], len(body),
                                obj["LastModified"].timestamp() if "LastModified" in obj else None,
                                json.dumps(headers), json.dumps(obj.get("Metadata", {}))))
        except (OSError, sqlite3.Error) as exc:
            self._warn(exc)

    def _publish(self, path, body, sha):
        def whole():
            try:
                return hashlib.sha256(path.read_bytes()).hexdigest() == sha
            except OSError:
                return False

        if whole():
            return
        path.parent.mkdir(parents=True, exist_ok=True)
        part = path.with_name(f"{path.name}.{secrets.token_hex(8)}.part")
        try:
            part.write_bytes(body)
            os.replace(part, path)
        except PermissionError:  # Windows: another process has the file open
            if not whole():
                raise
        finally:
            part.unlink(missing_ok=True)

    def erase(self, bucket, key):
        """drop(), and the blob file too when no other row points at it: for a key gone from the bucket."""
        try:
            db = self._db()
            row = db.execute("SELECT sha256 FROM objects WHERE bucket = ? AND key = ?", (bucket, key)).fetchone()
            self.drop(bucket, key)
            if row and not db.execute("SELECT 1 FROM objects WHERE sha256 = ?", row).fetchone():
                self._blob(row[0]).unlink(missing_ok=True)
        except (OSError, sqlite3.Error) as exc:
            self._warn(exc)

    def drop(self, bucket, key):
        try:
            self._db().execute("DELETE FROM objects WHERE bucket = ? AND key = ?", (bucket, key))
        except (OSError, sqlite3.Error) as exc:
            self._warn(exc)


class _Reads:
    """The get, put and delete of one S3Store, with the listings of the current scope."""

    def __init__(self, store, cache, revalidate, synced=None):
        self.revalidate = revalidate
        self.synced = Path(synced) if synced else None
        self.synced_keys = ("",)  # the key prefixes read from it
        stage = STAGES.get(store._bucket)
        if self.synced is None and stage and not revalidate:
            # a deploy runs from an export, which is told only where the blobs are
            beside = cache.root.parent if cache.root.name == "blobs" else cache_home.folder(_REPO_ROOT)
            self.synced = Path(os.environ.get("SMST_S3_CACHE") or beside) / stage
            self.synced_keys = _WRITE_ONCE
        self.wrote = set()
        self.from_synced, self.fetched = set(), set()  # keys, for the count a tool prints
        self.s3, self.bucket, self.cache = store._s3, store._bucket, cache
        self.live_put, self.live_delete = store.put, store.delete
        self.listings = {}  # prefix -> {key: (etag, size, modified in whole seconds)}
        self.served = {}  # key -> the ETag last handed out
        self.lock = threading.Lock()

    def new_scope(self):
        with self.lock:
            self.listings = {}

    def _drop_listings(self, start):
        with self.lock:
            for prefix in [p for p in self.listings if p.startswith(start)]:
                del self.listings[prefix]

    def _listed(self, key):
        prefix = key.rsplit("/", 1)[0] + "/"
        with self.lock:  # held while listing: one listing at a time, none outlives a drop made after it
            listing = self.listings.get(prefix)
            if listing is None:
                pages = self.s3.get_paginator("list_objects_v2").paginate(Bucket=self.bucket, Prefix=prefix)
                listing = self.listings[prefix] = {
                    o["Key"]: (o["ETag"], o["Size"], int(o["LastModified"].timestamp()))
                    for page in pages for o in page.get("Contents", [])}
            return listing.get(key)

    def get(self, key):
        got = self._read(key)
        self.served[key] = got[2] if got else None
        # What is read next must be at least as new as this.
        if _LINKS.match(key):
            self._drop_listings("coop/")
        elif _SUMMARY_OR_MONTH.match(key):
            self._drop_listings("telemetry/")
        return got

    def _copy(self, key):
        """The synced folder's bytes, when they are the listed version."""
        if self.synced is None or key in self.wrote or not key.startswith(self.synced_keys):
            return None
        try:
            body = (self.synced / key).read_bytes()
        except OSError:
            return None
        listed = self._listed(key)  # after the read: a key the copy lacks costs no listing
        if listed is None:
            return None
        if f'"{hashlib.md5(body).hexdigest()}"' != listed[0]:
            return None
        self.from_synced.add(key)
        return body, listed[2], listed[0], {}

    def _read(self, key):
        copy = self._copy(key)
        if copy is not None:
            return copy
        if CACHEABLE.match(key) and not self.revalidate:
            listed = self._listed(key)
            if listed is not None:
                held = self.cache.load(self.bucket, key, listed)
                if held is not None:
                    return held
                # A 304 only vouches for the bytes, and the listing says the copy is out of date.
                return self._get(key, None)
        return self._get(key, self.cache.row(self.bucket, key))

    def _get(self, key, held):
        """A GET, conditional on the copy's ETag when there is one."""
        condition = {"IfNoneMatch": held[2]} if held else {}
        try:
            obj = self.s3.get_object(Bucket=self.bucket, Key=key, **condition)
        except self.s3.exceptions.NoSuchKey:
            self.cache.drop(self.bucket, key)
            return None
        except self.s3.exceptions.ClientError as e:
            if not held or e.response.get("Error", {}).get("Code") not in ("304", "NotModified"):
                raise
            body, modified, etag, metadata, _ = held
            sent = e.response.get("ResponseMetadata", {}).get("HTTPHeaders", {}).get("last-modified")
            shown = parsedate_to_datetime(sent).timestamp() if sent else None
            if modified is None and shown is not None:
                self.cache.adopt(self.bucket, key, etag, shown)
                return body, shown, etag, metadata
            if modified is not None and (shown is None or int(shown) == int(modified)):
                return body, modified, etag, metadata
            return self._get(key, None)  # the same bytes written again: its metadata may differ
        body = obj["Body"].read()
        if len(body) != obj["ContentLength"]:
            raise OSError(f"S3 download cut short: {len(body)} of {obj['ContentLength']} bytes")
        self.cache.save(self.bucket, key, body, obj)
        self.fetched.add(key)
        return body, obj["LastModified"].timestamp(), obj["ETag"], obj.get("Metadata", {})

    def forget(self, key):
        self.cache.drop(self.bucket, key)
        self._unlist(key)

    def _unlist(self, key):
        with self.lock:
            for listing in self.listings.values():
                listing.pop(key, None)

    def _write(self, write, key, *args):
        self.wrote.add(key)
        self.forget(key)
        try:
            return write(key, *args)
        except BaseException:
            self.cache.drop(self.bucket, key)
            self.new_scope()  # someone else is writing (412), so no listing here can be trusted
            raise
        finally:
            self._unlist(key)

    def put(self, key, data, metadata, if_match):
        return self._write(self.live_put, key, data, metadata, if_match)

    def delete(self, key, if_match=None):
        # handler empties a coop/ file without a condition; an entry added since it was read would go too.
        if if_match is None and key.startswith("coop/"):
            if_match = self.served.get(key)
        return self._write(self.live_delete, key, if_match)


class _Client:
    """The store's S3 client, keeping what each successful put_object sent."""

    def __init__(self, s3, bucket, cache):
        self._s3, self._bucket, self._cache = s3, bucket, cache

    def __getattr__(self, name):
        return getattr(self._s3, name)

    def put_object(self, **sent):
        answer = self._s3.put_object(**sent)
        self._cache.save(self._bucket, sent["Key"], sent["Body"],
                         {**{h: sent[h] for h in (*_HEADERS, "Metadata") if h in sent}, "ETag": answer["ETag"]})
        return answer


def attach(store, cache=None, revalidate=False, synced=None):
    """`store` (a handler.S3Store) with its reads going through the cache; lists, HEADs and the
    conditions on writes are S3Store's own. With `revalidate`, no read is served from a listing: every
    get asks S3 at that moment (a conditional GET when there is a copy), for output that gets published."""
    reads = _Reads(store, cache or BlobCache(), revalidate, synced)
    store._s3 = _Client(store._s3, store._bucket, reads.cache)
    store.get, store.put, store.delete = reads.get, reads.put, reads.delete
    store.new_scope = reads.new_scope
    store.reads = reads
    return store
