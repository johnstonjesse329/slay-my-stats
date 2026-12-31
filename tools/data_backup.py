"""
tools/data_backup.py — read-only snapshots of a data bucket, through the verified local cache.

    python tools/data_backup.py take <gamma|prod> [--name NAME] [--root DIR]
    python tools/data_backup.py verify <snapshot>
    python tools/data_backup.py export <snapshot> --to <folder>

A snapshot is <root>/<name>/manifest.json plus <root>/<name>/data/<key> (the default root is
D:\\SlayMyStats\\backups; <snapshot> is a name under it or a path). It holds every object except
raw/, which is listed with its ETags only. The files are real copies, never links, so later
changes to the cache cannot reach them.

An object is read from tools/blob_cache.py's cache, with no request, when the listing shows the
same ETag, size and LastModified; anything else is one GET. So a second take downloads only what
changed. Headers and metadata come from the GET that filled the cache.

The snapshot is built in a new <name>.partial-* folder of the run's own, re-hashed, then renamed to
a name not in use. A take that stops leaves no finished snapshot and removes only its own folder; run
it again and what it had already downloaded comes from the cache. Names containing ".partial" are
refused. Nothing is written to S3.

The bucket is listed again after reading. Keys that changed, appeared, vanished or could not be read
are read again, up to 3 passes; a bucket still changing after that fails the take.
"""
import argparse
import hashlib
import json
import os
import shutil
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import blob_cache  # noqa: E402

BUCKETS = {"gamma": "slay-my-stats-gamma-data", "prod": "slay-my-stats-data"}
DEFAULT_ROOT = Path(r"D:\SlayMyStats\backups")
SPARE_BYTES = 1_000_000_000  # left free on a disk after a take
WORKERS = 32
RETRY_PASSES = 3
_HEADERS = (("ct", "ContentType"), ("ce", "ContentEncoding"), ("cc", "CacheControl"))
_DEVICES = {"con", "prn", "aux", "nul", *(f"{d}{n}" for d in ("com", "lpt") for n in range(1, 10))}


class BackupError(Exception):
    pass


def _client():
    import boto3
    from botocore.config import Config
    return boto3.client("s3", config=Config(max_pool_connections=40,
                                            retries={"max_attempts": 8, "mode": "adaptive"}))


def _retained(key):
    return not key.startswith("raw/")


def _check_names(keys):
    """Refuse keys that would not each get their own file on Windows."""
    seen = {}
    for key in keys:
        for part in key.split("/"):
            if (not part or part[-1] in ". " or any(c in '<>:"\\|?*' or ord(c) < 32 for c in part)
                    or part.split(".")[0].lower() in _DEVICES):
                raise BackupError(f"a key cannot be a Windows file name: {key!r}")
        other = seen.setdefault(key.casefold(), key)
        if other != key:
            raise BackupError(f"two keys are one file on Windows: {other!r} and {key!r}")


def _existing(path):
    path = Path(path).resolve()
    while not path.exists() and path != path.parent:
        path = path.parent
    return path


def _free(path):
    return shutil.disk_usage(_existing(path)).free


def _check_disk(folder, cache_root, size, free):
    same = os.stat(_existing(folder)).st_dev == os.stat(_existing(cache_root)).st_dev
    for where, need in ((folder, size * 2 if same else size), (cache_root, 0 if same else size)):
        if need and free(where) < need + SPARE_BYTES:
            raise BackupError(f"low disk at {where}: {free(where) / 1e9:.1f} GB free, "
                              f"{(need + SPARE_BYTES) / 1e9:.1f} GB needed")


def _listing(s3, bucket):
    return {o["Key"]: o for page in s3.get_paginator("list_objects_v2").paginate(Bucket=bucket, Prefix="")
            for o in page.get("Contents", [])}


def _fetch(s3, cache, bucket, key, listed):
    """(body, manifest entry, downloaded) for one object, or None when it has left the bucket."""
    modified = listed["LastModified"]
    held = cache.entry(bucket, key, (listed["ETag"], listed["Size"], int(modified.timestamp())))
    if held is not None:
        body, _, etag, metadata, headers = held
        downloaded = False
    else:
        try:
            headers = s3.get_object(Bucket=bucket, Key=key)
        except s3.exceptions.NoSuchKey:
            cache.drop(bucket, key)
            return None
        body = headers["Body"].read()
        if len(body) != headers["ContentLength"]:
            raise BackupError(f"download cut short: {len(body)} of {headers['ContentLength']} bytes of {key}")
        cache.save(bucket, key, body, headers)
        etag, metadata, modified = headers["ETag"], headers.get("Metadata", {}), headers["LastModified"]
        downloaded = True
    entry = {"e": etag.strip('"'), "s": len(body), "m": modified.isoformat(),
             "sha": hashlib.sha256(body).hexdigest(), "meta": metadata,
             **{short: headers.get(name) for short, name in _HEADERS}}
    return body, entry, downloaded


def verify(folder):
    """The keys whose file is missing, damaged or not in the manifest."""
    folder = Path(folder)
    objects = json.loads((folder / "manifest.json").read_text())["objects"]
    want = {k: o["sha"] for k, o in objects.items() if _retained(k)}
    data = folder / "data"
    have = {p.relative_to(data).as_posix() for p in data.rglob("*") if p.is_file()}
    return sorted((have - set(want)) | {
        k for k, sha in want.items()
        if k not in have or hashlib.sha256((data / k).read_bytes()).hexdigest() != sha})


def _new_folder(final):
    """An empty staging folder beside `final`, owned by this run. Refuses a name already taken."""
    if ".partial" in final.name.casefold():
        raise BackupError(f"a name cannot contain .partial: {final.name!r}")
    if final.exists():
        raise BackupError(f"{final} already exists")
    final.parent.mkdir(parents=True, exist_ok=True)
    return Path(tempfile.mkdtemp(prefix=final.name + ".partial-", dir=final.parent))


def _write(folder, key, body):
    path = folder / "data" / key
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(body)


def _remove(data, key):
    """Delete a staged file and the folders it leaves empty: a later key may need the name."""
    path = data / key
    path.unlink()
    for folder in path.parents:
        if folder == data or any(folder.iterdir()):
            break
        folder.rmdir()


def _finish(partial, final, manifest):
    (partial / "data").mkdir(parents=True, exist_ok=True)
    (partial / "manifest.json").write_text(json.dumps(manifest))
    bad = verify(partial)
    if bad:
        raise BackupError(f"{len(bad)} files in {partial} do not match the manifest, first {bad[0]!r}")
    if final.exists():
        raise BackupError(f"{final} already exists")
    os.rename(partial, final)


def _version(listed):
    return None if listed is None else (listed["ETag"], listed["Size"], listed["LastModified"])


def _read(s3, cache, bucket, partial, listed, free):
    """Write every retained object under `partial`. (manifest objects, downloads) once a listing
    taken after the reads matches the one before them."""
    objects, downloaded = {}, 0
    todo = [k for k in listed if _retained(k)]

    def one(key):
        got = _fetch(s3, cache, bucket, key, listed[key])
        if got is None:
            return key, 0
        body, objects[key], fetched = got
        _write(partial, key, body)
        return None, int(fetched)

    for _ in range(RETRY_PASSES + 1):
        _check_names([k for k in listed if _retained(k)])
        _check_disk(partial, cache.root, sum(listed[k]["Size"] for k in todo), free)
        with ThreadPoolExecutor(WORKERS) as pool:
            done = list(pool.map(one, todo))
        downloaded += sum(n for _, n in done)
        again = _listing(s3, bucket)
        changed = {k for k in listed.keys() | again.keys() if _version(listed.get(k)) != _version(again.get(k))}
        changed |= {k for k, _ in done if k is not None}
        listed = again
        if not changed:
            objects.update({k: {"e": o["ETag"].strip('"'), "s": o["Size"], "m": o["LastModified"].isoformat()}
                            for k, o in listed.items() if not _retained(k)})
            return objects, downloaded
        for key in changed:   # all removed before the next writes: a key may differ only in case
            if objects.pop(key, None) is not None:
                _remove(partial / "data", key)
        todo = sorted(k for k in changed if _retained(k) and k in listed)
    raise BackupError(f"the bucket was still changing after {RETRY_PASSES} retry passes: "
                      f"{len(changed)} keys, first {min(changed)!r}")


def take(stage, folder, s3=None, cache=None, free=_free):
    """Snapshot the stage's bucket into `folder`, which must not exist."""
    final, bucket = Path(folder), BUCKETS[stage]
    partial = _new_folder(final)
    try:
        s3, cache = s3 or _client(), cache or blob_cache.BlobCache()
        objects, downloaded = _read(s3, cache, bucket, partial, _listing(s3, bucket), free)
        _finish(partial, final, {"bucket": bucket, "taken": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                                 "objects": objects})
    finally:
        shutil.rmtree(partial, ignore_errors=True)   # gone already when it was published
    return {"listed": len(objects), "downloaded": downloaded,
            "raw": sum(not _retained(k) for k in objects)}


def export(snapshot, to):
    """Copy a snapshot into `to`, which must not exist, checking every file on the way."""
    snapshot, final = Path(snapshot), Path(to)
    bad = verify(snapshot)
    if bad:
        raise BackupError(f"{len(bad)} files in {snapshot} do not match its manifest, first {bad[0]!r}")
    manifest = json.loads((snapshot / "manifest.json").read_text())
    partial = _new_folder(final)
    try:
        for key in manifest["objects"]:
            if _retained(key):
                _write(partial, key, (snapshot / "data" / key).read_bytes())
        _finish(partial, final, manifest)
    finally:
        shutil.rmtree(partial, ignore_errors=True)


def main(argv=None):
    ap = argparse.ArgumentParser(description="Read-only snapshots of a data bucket (raw/ listed only).")
    sub = ap.add_subparsers(dest="cmd", required=True)
    t = sub.add_parser("take", help="snapshot a bucket")
    t.add_argument("stage", choices=sorted(BUCKETS))
    t.add_argument("--name", help="folder name (default: <stage>-<UTC time>)")
    v = sub.add_parser("verify", help="re-hash a snapshot's files")
    e = sub.add_parser("export", help="copy a snapshot into a folder")
    e.add_argument("--to", required=True)
    for p in (v, e):
        p.add_argument("snapshot")
    for p in (t, v, e):
        p.add_argument("--root", type=Path, default=DEFAULT_ROOT)
    args = ap.parse_args(argv)
    try:
        if args.cmd == "take":
            folder = args.root / (args.name or f"{args.stage}-{time.strftime('%Y%m%d-%H%M%S', time.gmtime())}")
            start = time.time()
            n = take(args.stage, folder)
            print(f"{args.stage}: {n['listed']} objects listed, {n['downloaded']} downloaded, "
                  f"raw/ listed {n['raw']}, {time.time() - start:.0f}s -> {folder}")
            return 0
        given = Path(args.snapshot)
        snapshot = given if given.exists() else args.root / given
        if args.cmd == "verify":
            bad = verify(snapshot)
            print(f"{snapshot}: bad {len(bad)}", *bad[:5])
            return 1 if bad else 0
        export(snapshot, args.to)
        print(f"{snapshot} -> {args.to}")
        return 0
    except (BackupError, OSError) as exc:
        print(f"data_backup: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
