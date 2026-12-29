"""A local DirStore folder that several processes and threads can use at once. Stdlib only.

handler.DirStore alone is not concurrency-safe: a reader can see a half-written file, and put() checks the etag and
writes in two steps. This wraps it (handler.py also ships in the upload Lambda, so the lock lives here): one OS lock
per folder is held for each call, and the OS drops it when its process dies. Only users of this wrapper take turns.
"""
from __future__ import annotations

import contextlib
import hashlib
import os
import tempfile
import time
from pathlib import Path

import run_lock

POLL_S = 0.005
TIMEOUT_S = 60.0


def lock_path(root) -> Path:
    """In the system temp folder, so nothing appears in the store's own folder."""
    name = os.path.normcase(str(Path(root).resolve()))
    return Path(tempfile.gettempdir()) / f"smst-dirstore-{hashlib.sha256(name.encode('utf-8')).hexdigest()[:20]}.lock"


class SharedDirStore:
    def __init__(self, store, root):
        self._store, self._root, self._lock_path = store, Path(root), lock_path(root)

    def __getattr__(self, name):
        if name == "_store":  # not set yet (copying, unpickling): no recursion
            raise AttributeError(name)
        return getattr(self._store, name)

    @contextlib.contextmanager
    def _locked(self):
        lock = run_lock._Lock(self._lock_path)  # its own handle each time, so threads exclude each other too
        deadline = time.monotonic() + TIMEOUT_S
        while not lock.try_take():
            if time.monotonic() >= deadline:
                raise TimeoutError(f"the local store {self._root} stayed locked for {TIMEOUT_S:.0f}s "
                                   f"(lock file {self._lock_path})")
            time.sleep(POLL_S)
        try:
            yield
        finally:
            lock.drop()

    def get(self, key):
        with self._locked():
            return self._store.get(key)

    def put(self, key, data, metadata, if_match):
        """DirStore's etag is mtime and size, so each write of a key gets a later mtime than the one before."""
        path = self._root / key
        with self._locked():
            try:
                before = path.stat().st_mtime_ns
            except FileNotFoundError:
                before = None
            self._store.put(key, data, metadata, if_match)
            if before is not None:
                st = path.stat()
                if st.st_mtime_ns <= before:
                    os.utime(path, ns=(st.st_atime_ns, before + 1000))

    def etag(self, key):
        with self._locked():
            return self._store.etag(key)

    def delete(self, key, if_match=None):
        with self._locked():
            return self._store.delete(key, if_match)

    def list(self, prefix):
        with self._locked():
            return self._store.list(prefix)

    def list_modified(self, prefix):
        with self._locked():
            return self._store.list_modified(prefix)

    def list_sizes(self, prefix, limit):
        with self._locked():
            return self._store.list_sizes(prefix, limit)
