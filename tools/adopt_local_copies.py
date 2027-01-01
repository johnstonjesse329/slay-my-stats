"""
tools/adopt_local_copies.py - Put files this PC already has into tools/blob_cache.py's cache, so the
tools that read through it do not download them. No object body is ever downloaded.

    python tools/adopt_local_copies.py [--dry-run] [--from FOLDER ...]

Each data bucket is listed. An object the cache does not hold at the listed ETag and size is matched,
by content and whatever the file is called, against the files under the --from folders (default:
<cache root>/prod, <cache root>/gamma, the main checkout's local_data and D:/SlayMyStats): same size
and an MD5 equal to the ETag. One HEAD then gives the headers, metadata and LastModified to keep
with it, and it is kept only if the HEAD still shows the listed ETag. Multipart objects (their ETag
is not an MD5) and SSE-KMS or SSE-C objects are skipped, as is one whose HEAD is refused with 400
while the bucket itself still answers. Any other HEAD error but 404 stops the run.

--dry-run writes nothing and sends no HEAD, so it cannot tell which objects are encrypted that way.
"""
import argparse
import hashlib
import os
import sys
from collections import defaultdict
from pathlib import Path

sys.path.append(str(Path(__file__).resolve().parent))
import blob_cache  # noqa: E402
import cache_home  # noqa: E402

GB = 1024 ** 3


def default_folders() -> list:
    root = Path(os.environ.get("SMST_S3_CACHE") or cache_home.folder())
    return [root / "prod", root / "gamma", cache_home.main_checkout() / "local_data", Path("D:/SlayMyStats")]


def files_by_size(folders, wanted: set) -> dict:
    """{size: [paths]} of the files whose size some wanted object has."""
    found = defaultdict(list)
    for folder in folders:
        for parent, _, names in os.walk(folder):
            for name in names:
                path = os.path.join(parent, name)
                try:
                    size = os.path.getsize(path)
                except OSError:
                    continue
                if size in wanted:
                    found[size].append(path)
    return found


def md5(path) -> str:
    digest = hashlib.md5()
    try:
        with open(path, "rb") as f:
            for block in iter(lambda: f.read(1 << 20), b""):
                digest.update(block)
    except OSError:
        return ""
    return digest.hexdigest()


def listing(s3, bucket: str) -> list:
    pages = s3.get_paginator("list_objects_v2").paginate(Bucket=bucket, Prefix="")
    return [o for page in pages for o in page.get("Contents", [])]


def held(cache, bucket: str, o: dict) -> bool:
    row = cache.row(bucket, o["Key"]) if cache.has_index() else None
    if row is None or row[2] != o["ETag"] or len(row[0]) != o["Size"]:
        return False
    return row[1] is None or int(row[1]) == int(o["LastModified"].timestamp())


def keep(s3, cache, bucket: str, o: dict, path) -> str:
    """"adopted", "encrypted" (SSE-KMS or SSE-C), "refused" (a 400) or "" (the object or the file
    changed since)."""
    try:
        head = s3.head_object(Bucket=bucket, Key=o["Key"])
    except s3.exceptions.ClientError as e:
        code = e.response.get("Error", {}).get("Code")
        if code in ("404", "NoSuchKey", "NotFound"):
            return ""
        if code != "400":
            raise
        s3.head_bucket(Bucket=bucket)  # raises when it is not this one object that is refused
        return "refused"  # what S3 answers to a HEAD of an SSE-C object without its key
    if "SSECustomerAlgorithm" in head or str(head.get("ServerSideEncryption", "")).startswith("aws:kms"):
        return "encrypted"
    if head["ETag"] != o["ETag"]:
        return ""
    try:
        body = Path(path).read_bytes()
    except OSError:
        return ""
    if f'"{hashlib.md5(body).hexdigest()}"' != o["ETag"]:
        return ""
    cache.save(bucket, o["Key"], body, head)
    return "adopted" if held(cache, bucket, o) else ""


def adopt(s3, cache, bucket: str, folders, hashes: dict, dry_run: bool) -> dict:
    """The counts for one bucket: {name: [objects]}. `hashes` keeps each file's MD5 across buckets."""
    objects = listing(s3, bucket)
    out = {name: [] for name in ("current", "held", "adopted", "fetch", "multipart", "encrypted", "refused")}
    out["current"] = objects
    wanted = []
    for o in objects:
        if held(cache, bucket, o):
            out["held"].append(o)
        elif "-" in o["ETag"]:
            out["multipart"].append(o)
            out["fetch"].append(o)
        else:
            wanted.append(o)
    files = files_by_size(folders, {o["Size"] for o in wanted})
    for o in wanted:
        result = ""
        for path in files.get(o["Size"], ()):
            if path not in hashes:
                hashes[path] = md5(path)
            if f'"{hashes[path]}"' == o["ETag"]:
                result = "adopted" if dry_run else keep(s3, cache, bucket, o, path)
                if result:
                    break
        if result:
            out[result].append(o)
        if result != "adopted":
            out["fetch"].append(o)
    return out


def report(bucket: str, out: dict, dry_run: bool) -> str:
    def amount(objects):
        return f"{len(objects)} ({sum(o['Size'] for o in objects) / GB:.3f} GB)"

    lines = [f"{bucket}:",
             f"  current objects: {amount(out['current'])}",
             f"  already held: {amount(out['held'])}",
             f"  {'would adopt' if dry_run else 'adopted'}: {amount(out['adopted'])}",
             f"  still to fetch: {amount(out['fetch'])}"]
    prefixes = defaultdict(list)
    for o in out["fetch"]:
        prefixes[o["Key"].split("/", 1)[0] + "/" if "/" in o["Key"] else "(top level)"].append(o)
    lines += [f"    {prefix} {amount(objects)}" for prefix, objects in sorted(prefixes.items())]
    lines.append(f"  skipped, counted in still to fetch: multipart {len(out['multipart'])}, "
                 f"SSE-KMS or SSE-C {'not checked' if dry_run else len(out['encrypted'])}, "
                 f"HEAD refused (400) {'not checked' if dry_run else len(out['refused'])}")
    return "\n".join(lines)


def main(argv=None, s3=None) -> int:
    ap = argparse.ArgumentParser(description="Keep local copies of bucket objects in the blob cache, "
                                             "downloading no bodies")
    ap.add_argument("--dry-run", action="store_true", help="write nothing, send no HEAD")
    ap.add_argument("--from", dest="folders", nargs="+", type=Path, help="folders to match files from")
    args = ap.parse_args(argv)
    if s3 is None:
        import boto3
        import ship
        ship.default_aws_profile(os.environ)
        s3 = boto3.Session().client("s3", region_name="us-west-2")
    cache, hashes = blob_cache.BlobCache(), {}
    for bucket in blob_cache.STAGES:
        out = adopt(s3, cache, bucket, args.folders or default_folders(), hashes, args.dry_run)
        print(report(bucket, out, args.dry_run), flush=True)
    return 0


if __name__ == "__main__":
    from cpu_affinity import avoid_cpu0
    avoid_cpu0()
    sys.exit(main())
