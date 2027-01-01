"""
tools/s3_ledger.py - A record of every whole object this PC downloads from the two data buckets.

tools/install_s3_ledger.py copies this file into infra/.venv with a .pth, so every tool run by that
Python loads it. It only records: botocore's requests and responses pass through untouched, and a
ledger that cannot be written is ignored. A row is the time, the script's file name (no arguments),
bucket, key, ETag, LastModified and length, never any contents. repeats() names what was downloaded
twice unchanged; tools/daily_data_check.py fails on it.

Standard library only and no repo imports: the installed copy must work on its own. Importing it
does not import botocore; it is hooked when something else first does.
"""
import os
import sys

BUCKETS = ("slay-my-stats-data", "slay-my-stats-gamma-data")
FILE = "s3_downloads.sqlite"
ROOT_FILE = "s3_ledger_root.txt"  # beside the installed copy: the folder the ledger goes in

# Read whole on purpose each time, so repeats() leaves them out.
EXEMPT_PREFIX = "analytics/deploy/"  # deploy.py's markers (profile rebuild, art manifest), read by every deploy
EXEMPT_KEYS = (
    "builds/registry.json",  # builds.REGISTRY_KEY, the build registry deploy.py reads before writing to it
    "users/_fight-demand.json.gz",  # refresh_fight_demand.KEY, the one file that tool fetches
)


def ledger_path():
    """Where the installed copy writes; None for a copy that was not installed."""
    try:
        with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), ROOT_FILE), encoding="utf-8") as f:
            return os.path.join(f.read().strip(), FILE)
    except OSError:
        return None


def _connect(path):
    import sqlite3
    os.makedirs(os.path.dirname(path), exist_ok=True)
    db = sqlite3.connect(path, timeout=10)
    db.execute("PRAGMA synchronous=OFF")
    db.execute("CREATE TABLE IF NOT EXISTS downloads (at REAL, script TEXT, bucket TEXT, key TEXT, "
               "etag TEXT, size INTEGER, modified REAL)")
    return db


def _record(params, response):
    if "PYTEST_CURRENT_TEST" in os.environ or "AWS_LAMBDA_FUNCTION_NAME" in os.environ:
        return
    if params.get("Bucket") not in BUCKETS or "Range" in params:
        return
    path = ledger_path()
    if path is None:
        return
    import time
    script = os.path.basename((getattr(sys, "argv", None) or [""])[0])
    db = _connect(path)
    try:
        with db:
            modified = response.get("LastModified")
            db.execute("INSERT INTO downloads VALUES (?, ?, ?, ?, ?, ?, ?)",
                       (time.time(), script, params["Bucket"], params["Key"], response.get("ETag"),
                        response.get("ContentLength"), modified.timestamp() if modified else None))
    finally:
        db.close()


def wrap(client_class):
    """Record the successful GetObject calls of `client_class` (botocore's BaseClient)."""
    real = client_class._make_api_call
    if getattr(real, "_s3_ledger", False):
        return

    def _make_api_call(self, operation_name, api_params):
        response = real(self, operation_name, api_params)
        if operation_name == "GetObject":
            try:
                _record(api_params, response)
            except Exception:  # noqa: BLE001 - recording must never reach the caller
                pass
        return response

    _make_api_call._s3_ledger = True
    client_class._make_api_call = _make_api_call


class _Hook:
    """A meta path finder that wraps BaseClient as botocore.client is first imported."""

    def find_spec(self, name, path=None, target=None):
        if name != "botocore.client":
            return None
        from importlib.machinery import PathFinder
        spec = PathFinder.find_spec(name, path)
        if spec is None or spec.loader is None:
            return None
        run = spec.loader.exec_module

        def exec_module(module):
            run(module)
            try:
                wrap(module.BaseClient)
            except Exception:  # noqa: BLE001 - botocore must import whatever happens here
                pass

        spec.loader.exec_module = exec_module
        return spec


def hook():
    loaded = sys.modules.get("botocore.client")
    if loaded is not None:
        wrap(loaded.BaseClient)
    else:
        sys.meta_path.insert(0, _Hook())


def repeats(since, path=None):
    """The objects downloaded more than once at or after `since` (epoch seconds) with the same bucket,
    key, ETag and LastModified, EXEMPT_PREFIX and EXEMPT_KEYS left out:
    [{"bucket", "key", "etag", "times", "scripts"}]. Downloads before `since` are not counted."""
    path = path or ledger_path()
    if path is None or not os.path.isfile(path):
        return []
    db = _connect(str(path))
    try:
        rows = db.execute("SELECT bucket, key, etag, COUNT(*), GROUP_CONCAT(script, char(10)) FROM downloads "
                          "WHERE at >= ? AND substr(key, 1, ?) != ? AND key NOT IN (%s) "
                          "GROUP BY bucket, key, etag, modified HAVING COUNT(*) > 1" % ", ".join("?" * len(EXEMPT_KEYS)),
                          (since, len(EXEMPT_PREFIX), EXEMPT_PREFIX, *EXEMPT_KEYS)).fetchall()
    finally:
        db.close()
    return [{"bucket": b, "key": k, "etag": e, "times": n, "scripts": sorted(set(names.split("\n")))}
            for b, k, e, n, names in rows]


hook()
