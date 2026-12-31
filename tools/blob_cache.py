"""
tools/blob_cache.py — a verified local copy of the S3 objects the rebuild tools read in bulk.

Bytes are kept once, in a file named by their sha256; a SQLite (WAL) index maps (bucket, key) to
that file with the ETag, size, LastModified, content headers and metadata of the GET that brought
it. A blob is in place before its row, every read re-hashes it, and a body shorter or longer than
S3 announced is never kept.

A cached object is served with no request only when a listing taken in this scope shows the same
ETag, size and LastModified (to the second). Everything else is a real GET: a key the listing
lacks (new or deleted), a mismatch, a damaged blob, a key this process has written or deleted.
A metadata-only rewrite inside the same second as the cached one is not seen.

`attach(store)` puts this behind a handler.S3Store. Call store.new_scope() before each player's work
so the listings are fresh. Why a change between the listing and the use is caught or harmless:

  raw/<id>/        the rebuild never writes them and lists their keys live; a replaced one is
                   parsed as it was until the next rebuild.
  telemetry/<id>/  listed again after every profile read, so a log is never older than the month it
                   is computed into; an upload that replaces one later also writes that month (412).
  users/<slug>*    summary, months, seeds, links: every write is conditional on the ETag read (412).
                   Read without a write: a run that arrived since is linked and counted by its own
                   upload, and a recount's stats write is conditional on a live read made first.
  coop/            writes and deletes are conditional (412). Listed again after every links read,
                   so a links file is never built from seeds older than itself.
  ids/             written once, create-only; kept across scopes. One removed meanwhile reads as it was.
  anything else    (users/_*: player list, stats; build registry) is read live: every worker writes
                   them, or there are too few for a listing to pay.

A listing costs about 12 GETs, so this saves bytes and request counts, not always request money.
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
from pathlib import Path

ENV_ROOT = "SMS_BLOB_CACHE"  # tools/deploy.py sets it: a deploy runs from an export, not the checkout
_REPO_ROOT = Path(__file__).resolve().parent.parent

# The part of a key that is listed to vouch for it; a key matching none is read live.
_GROUPS = (re.compile(r"^((?:raw|telemetry)/[^/]+/|coop/|ids/)[^/]+$"),
           re.compile(r"^(users/[^/_][^/]*?)(?:\.json\.gz|/[^/]+\.json\.gz)$"))
_LINKS = re.compile(r"^users/[^/_][^/]*/_coop\.json\.gz$")
_SUMMARY_OR_MONTH = re.compile(r"^users/[^/_][^/]*(?:\.json\.gz|/\d{4}-\d{2}\.json\.gz)$")
_HEADERS = ("ContentType", "ContentEncoding", "CacheControl", "ContentDisposition", "ContentLanguage")


def default_root() -> Path:
    given = os.environ.get(ENV_ROOT)
    return Path(given) if given else _REPO_ROOT.parent / "smst-s3-cache" / "blobs"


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
        """load(), followed by the content headers of the GET that brought the copy."""
        try:
            row = self._db().execute("SELECT sha256, etag, size, modified, metadata, headers FROM objects "
                                     "WHERE bucket = ? AND key = ?", (bucket, key)).fetchone()
            if row is None:
                return None
            sha, etag, size, modified, metadata, headers = row
            if (etag, size, int(modified)) != listed:
                return None
            body = self._blob(sha).read_bytes()
            if hashlib.sha256(body).hexdigest() != sha:
                return None
            return body, modified, etag, json.loads(metadata), json.loads(headers)
        except (OSError, sqlite3.Error, ValueError) as exc:
            self._warn(exc)
            return None

    def save(self, bucket, key, body, obj):
        """Keep what a GET returned: the blob first, then the row that points at it."""
        try:
            sha = hashlib.sha256(body).hexdigest()
            self._publish(self._blob(sha), body, sha)
            headers = {h: obj[h] for h in _HEADERS if h in obj}
            self._db().execute("INSERT OR REPLACE INTO objects VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                               (bucket, key, sha, obj["ETag"], len(body), obj["LastModified"].timestamp(),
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

    def drop(self, bucket, key):
        try:
            self._db().execute("DELETE FROM objects WHERE bucket = ? AND key = ?", (bucket, key))
        except (OSError, sqlite3.Error) as exc:
            self._warn(exc)


class _Reads:
    """The get, put and delete of one S3Store, with the listings of the current scope."""

    def __init__(self, store, cache):
        self.s3, self.bucket, self.cache = store._s3, store._bucket, cache
        self.live_get, self.live_put, self.live_delete = store.get, store.put, store.delete
        self.listings = {}  # prefix -> {key: (etag, size, modified in whole seconds)}
        self.served = {}  # key -> the ETag last handed out
        self.lock = threading.Lock()

    def new_scope(self, *, everything=False):
        with self.lock:
            self.listings = {p: v for p, v in self.listings.items() if p == "ids/" and not everything}

    def _drop_listings(self, start):
        with self.lock:
            for prefix in [p for p in self.listings if p.startswith(start)]:
                del self.listings[prefix]

    def _listed(self, prefix, key):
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

    def _read(self, key):
        match = next(filter(None, (g.match(key) for g in _GROUPS)), None)
        if match is None:
            return self.live_get(key)
        listed = self._listed(match.group(1), key)
        if listed is not None:
            held = self.cache.load(self.bucket, key, listed)
            if held is not None:
                return held
        try:
            obj = self.s3.get_object(Bucket=self.bucket, Key=key)
        except self.s3.exceptions.NoSuchKey:
            self.cache.drop(self.bucket, key)
            return None
        body = obj["Body"].read()
        if len(body) != obj["ContentLength"]:
            raise OSError(f"S3 download cut short: {len(body)} of {obj['ContentLength']} bytes")
        self.cache.save(self.bucket, key, body, obj)
        return body, obj["LastModified"].timestamp(), obj["ETag"], obj.get("Metadata", {})

    def forget(self, key):
        self.cache.drop(self.bucket, key)
        with self.lock:
            for listing in self.listings.values():
                listing.pop(key, None)

    def _write(self, write, key, *args):
        self.forget(key)
        try:
            return write(key, *args)
        except BaseException:
            self.new_scope(everything=True)  # someone else is writing (412): trust no listing
            raise
        finally:
            self.forget(key)

    def put(self, key, data, metadata, if_match):
        return self._write(self.live_put, key, data, metadata, if_match)

    def delete(self, key, if_match=None):
        # handler empties a coop/ file without a condition; an entry added since it was read would go too.
        if if_match is None and key.startswith("coop/"):
            if_match = self.served.get(key)
        return self._write(self.live_delete, key, if_match)


def attach(store, cache=None):
    """`store` (a handler.S3Store) with its reads going through the cache; lists, HEADs and the
    conditions on writes are S3Store's own."""
    reads = _Reads(store, cache or BlobCache())
    store.get, store.put, store.delete = reads.get, reads.put, reads.delete
    store.new_scope = reads.new_scope
    return store
