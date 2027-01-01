"""
tools/s3_cache.py - A local read cache for the write-once S3 prefixes.

Analysis scripts that re-read raw run uploads (raw/) and mod telemetry
(telemetry/) on every run once caused ~40,000 GETs in a night. Those objects are
written once under their own keys, so a copy keyed by key + ETag + size stays
valid. Each sync() makes ONE live paginated listing, reuses every key whose
ETag and size still match (no GET), downloads new or changed keys, and deletes
cached keys that left the bucket (erased uploads disappear this way).

Files that change often (users/, stats, indexes) are refused: only the
prefixes passed as `prefixes` can be synced.

    cache = ObjectCache("slay-my-stats-data", "prod")
    paths = cache.sync("raw/")        # {key: Path}
    data = cache.read(key)            # bytes, from disk

    store = CachedStore(handler.S3Store(bucket), cache)   # drop-in for S3Store reads

The cache is bulk data on E:, outside git: <root>/<stage>/<key>. Root defaults
to the sibling folder `smst-s3-cache` next to the main checkout (from any worktree); override with the
SMST_S3_CACHE environment variable or the `root` argument. Credentials come
from the caller's boto3 session (set AWS_PROFILE).
"""
from __future__ import annotations

import json
import os
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path, PurePosixPath

sys.path.append(str(Path(__file__).resolve().parent))
import blob_cache  # noqa: E402
import cache_home  # noqa: E402

DEFAULT_PREFIXES = ("raw/", "telemetry/")
_REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_ROOT = cache_home.folder(_REPO_ROOT)
_REPLACE_TRIES = 6
_REPLACE_PAUSE = 0.05
_MANIFEST = "_manifest.json"  # one per stage; a key can't collide (keys never start with "_")


def _atomic_write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    try:
        tmp.write_bytes(data)
        # On Windows another process holding the target open makes the replace fail for a moment.
        for attempt in range(_REPLACE_TRIES):
            try:
                os.replace(tmp, path)
                break
            except PermissionError:
                if attempt == _REPLACE_TRIES - 1:
                    raise
                time.sleep(_REPLACE_PAUSE * (attempt + 1))
    finally:
        if tmp.exists():
            tmp.unlink()


def _plain(p: Path) -> str:
    s = str(p)
    if s.startswith("\\\\?\\UNC\\"):
        s = "\\\\" + s[8:]
    elif s.startswith("\\\\?\\"):
        s = s[4:]
    return os.path.normcase(s)


def _inside(path: str, root: str) -> bool:
    return path.startswith(root.rstrip("\\/") + os.sep)


class ObjectCache:
    def __init__(self, bucket, stage, prefixes=DEFAULT_PREFIXES, root=None, s3=None, workers=8):
        self.bucket = bucket
        self.stage = stage
        self.prefixes = tuple(prefixes)
        self.workers = workers
        self._s3 = s3
        base = root if root is not None else os.environ.get("SMST_S3_CACHE") or DEFAULT_ROOT
        self.root = Path(base)
        # tools/blob_cache.py's folder: what it holds is copied from there, what is downloaded is kept there
        self.blobs = blob_cache.BlobCache(os.environ.get(blob_cache.ENV_ROOT)
                                          or (Path(root) / "blobs" if root is not None else None))
        self.stage_dir = self.root / stage
        self._synced: dict[str, Path] = {}
        self.last_etags: dict[str, str] = {}  # of the keys the last sync() kept, as it listed them
        self.last_stats = {"listed": 0, "reused": 0, "downloaded": 0, "deleted": 0}

    # -- plumbing ---------------------------------------------------------
    def _client(self):
        if self._s3 is None:
            import boto3
            self._s3 = boto3.client("s3")
        return self._s3

    def _path(self, key: str) -> Path:
        p = PurePosixPath(key)
        if (not key or key.startswith(("/", "\\")) or ".." in p.parts or "\\" in key
                or ":" in key or p.name == _MANIFEST):
            raise ValueError(f"unsafe cache key: {key!r}")
        # Resolve the root once and join the key onto the resolved root, so both
        # sides share one spelling of the prefix (8.3 short names, junctions,
        # drive-letter case on Windows). Then test containment with pathlib.
        # Windows spells a resolved path with a "\\?\" prefix only some of the
        # time (depending on whether parts exist yet, and when other threads
        # create them). So: create the folder before resolving, cache the root,
        # and compare with the prefix stripped and case folded.
        root = self._resolved_root()
        path = (root / key).resolve()
        if _plain(path) == _plain(root) or not _inside(_plain(path), _plain(root)):
            raise ValueError(f"cache key escapes the cache folder: {key!r}")
        return path

    def _resolved_root(self) -> Path:
        root = self.__dict__.get("_root_resolved")
        if root is None:
            self.stage_dir.mkdir(parents=True, exist_ok=True)
            root = self._root_resolved = self.stage_dir.resolve()
        return root

    def _check_prefix(self, prefix: str) -> None:
        if not any(prefix.startswith(p) for p in self.prefixes):
            raise ValueError(f"prefix {prefix!r} is not cacheable; allowed prefixes: {', '.join(self.prefixes)}")

    def _manifest_path(self) -> Path:
        return self.stage_dir / _MANIFEST

    def _load_manifest(self) -> dict:
        try:
            return json.loads(self._manifest_path().read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}

    def _save_manifest(self, manifest: dict) -> None:
        _atomic_write(self._manifest_path(), json.dumps(manifest, separators=(",", ":")).encode("utf-8"))

    def _list(self, prefix: str):
        s3 = self._client()
        out = []
        pages = s3.get_paginator("list_objects_v2").paginate(Bucket=self.bucket, Prefix=prefix)
        for page in pages:
            for o in page.get("Contents", []):
                out.append((o["Key"], o["ETag"], o["Size"]))
        return out

    def _download(self, key: str) -> bytes:
        obj = self._client().get_object(Bucket=self.bucket, Key=key)
        body = obj["Body"].read()
        # a data bucket's object goes into the blob cache too, so its readers do not download it again
        if self.bucket in blob_cache.STAGES and "ETag" in obj and obj.get("ContentLength") == len(body):
            self.blobs.save(self.bucket, key, body, obj)
        return body

    def _held(self, key: str, etag: str, size: int):
        """The blob cache's bytes of the listed version, hash-verified, or None."""
        row = self.blobs.row(self.bucket, key) if self.blobs.has_index() else None
        if row is None or row[2] != etag or len(row[0]) != size:
            return None
        return row[0]

    # -- public -----------------------------------------------------------
    def sync(self, prefix: str, want=None) -> dict:
        """Mirror `prefix`; returns {key: Path} of the keys kept. `want(key) -> bool`, when given, limits
        which keys are downloaded and returned. Deleting local copies still follows the full listing, so a
        live key outside `want` keeps its file and manifest entry."""
        self._check_prefix(prefix)
        listing = self._list(prefix)
        manifest = self._load_manifest()
        live = {}
        every = set()
        etags = {}
        todo = []
        reused = 0
        for key, etag, size in listing:
            every.add(key)
            if want is not None and not want(key):
                continue
            path = self._path(key)
            live[key] = path
            etags[key] = etag
            have = manifest.get(key)
            if have and have.get("etag") == etag and have.get("size") == size and path.is_file():
                reused += 1
            else:
                todo.append((key, etag, size))

        copied = []

        def fetch(item):
            key, etag, size = item
            body = self._held(key, etag, size)
            if body is None:
                body = self._download(key)
            else:
                copied.append(key)
            _atomic_write(self._path(key), body)
            return key, {"etag": etag, "size": size}

        downloaded = {}
        if todo:
            with ThreadPoolExecutor(max_workers=max(1, self.workers)) as pool:
                try:
                    for key, meta in pool.map(fetch, todo):
                        downloaded[key] = meta
                finally:
                    # keep what did arrive, so an interrupted run resumes cheaply
                    manifest.update(downloaded)
                    self._save_manifest(manifest)
        manifest.update(downloaded)

        deleted = 0
        for key in [k for k in manifest if k.startswith(prefix) and k not in every]:
            try:
                self._path(key).unlink()
            except FileNotFoundError:
                pass
            except ValueError:
                pass
            if self.bucket in blob_cache.STAGES and self.blobs.has_index():
                self.blobs.erase(self.bucket, key)  # an erased upload leaves this PC
            del manifest[key]
            deleted += 1
        if todo or deleted:
            self._save_manifest(manifest)

        self.last_etags = etags
        self._synced.update(live)
        for k in [k for k in self._synced if k.startswith(prefix) and k not in live]:
            del self._synced[k]
        self.last_stats = {"listed": len(listing), "reused": reused + len(copied),
                           "downloaded": len(downloaded) - len(copied), "deleted": deleted}
        return live

    def read(self, key: str) -> bytes:
        path = self._synced.get(key)
        if path is None:
            raise KeyError(f"{key!r} was not synced in this run (call sync() for its prefix first, "
                           f"or it is no longer in the bucket)")
        return path.read_bytes()

    def describe(self) -> str:
        s = self.last_stats
        return (f"s3 cache {self.stage}: listed {s['listed']}, reused {s['reused']}, "
                f"downloaded {s['downloaded']}, deleted {s['deleted']}")


class CachedStore:
    """Wraps a handler.S3Store: get/list of cached prefixes come from the cache,
    everything else (and every write) goes to the live store."""

    def __init__(self, store, cache: ObjectCache):
        self._store = store
        self._cache = cache
        self._meta: dict[str, tuple] = {}

    def _cached(self, key: str) -> bool:
        return any(key.startswith(p) for p in self._cache.prefixes)

    def _prefix_for(self, prefix: str):
        return prefix if any(prefix.startswith(p) for p in self._cache.prefixes) else None

    def list(self, prefix):
        if self._prefix_for(prefix) is None:
            return self._store.list(prefix)
        return list(self._cache.sync(prefix))

    def get(self, key):
        if not self._cached(key):
            return self._store.get(key)
        try:
            path = self._cache._synced.get(key)
            if path is None:
                self._cache.sync(key.rsplit("/", 1)[0] + "/")
                path = self._cache._synced.get(key)
            if path is None:
                return None
            data = path.read_bytes()
            m = self._cache._load_manifest().get(key, {})
            return (data, path.stat().st_mtime, m.get("etag"), {})
        except FileNotFoundError:
            return None

    def __getattr__(self, name):
        return getattr(self._store, name)
