"""Guard: tools that read raw/ or telemetry/ from S3 must go through tools/s3_cache.py.

An analysis script once re-read every raw upload on each run (~40,000 GETs in a
night). Those objects are write-once, so tools/s3_cache.py keeps a local copy
keyed by ETag. A tool that lists or reads those prefixes without it fails here.
"""
import re
import unittest
from pathlib import Path

TOOLS = Path(__file__).resolve().parent.parent.parent / "tools"

# Existing exceptions, plus narrowly scoped operations that need the live bucket. Each entry
# states its reason. New bulk readers use tools/s3_cache.py; listing a whole prefix is not a
# reason for an exception.
ALLOWLIST = {
    "blob_cache.py",          # is itself a cache: the rebuild tools' reads of these prefixes go through it
    "find_unknown_ids.py",    # one-off scan of the unknown-ID hold; predates the cache
    "rebuild_profiles.py",    # deploy-time rebuild tooling: must see live data
    "rebuild_scope.py",       # deploy-time rebuild tooling: must see live data
    "validate_parser.py",     # parser validation against the live store
    # gamma-only; lists one test player's raw/ and telemetry/ keys to clean them up, reads no
    # raw/ or telemetry/ bodies, and must see the live bucket. The exemption covers only that
    # single-player listing.
    "upload_check.py",
    "build_showcase.py",      # reads single telemetry keys for the showcase build
    "intent_check.py",        # its raw/ paths are local files under local_data on disk; it never calls S3
    # its raw/ and telemetry/ paths are files under the local data folder, dated by the local listing.json
    "site_files.py",          # it never calls S3
    "compare_data.py",        # compares two local folders; "raw/" only names what it leaves out; never calls S3
}

READS = re.compile(r"get_object|list_objects_v2|\.paginate\(|\.list\(|\.get\(")
PREFIX = re.compile(r"""f?["'](raw|telemetry)/""")


class S3ReadsGuard(unittest.TestCase):
    def test_raw_and_telemetry_reads_use_the_cache(self):
        offenders = []
        for path in sorted(TOOLS.rglob("*.py")):
            if path.name in ALLOWLIST or path.name.startswith("test_") or path.name == "s3_cache.py":
                continue
            text = path.read_text(encoding="utf-8", errors="replace")
            if READS.search(text) and PREFIX.search(text) and "s3_cache" not in text:
                offenders.append(str(path.relative_to(TOOLS.parent)))
        self.assertEqual(offenders, [],
                         "These scripts read raw/ or telemetry/ from S3 without the local cache. "
                         "Use tools/s3_cache.py (ObjectCache / CachedStore) so repeat runs make no GETs.")

    def test_allowlist_entries_match_scanned_files(self):
        scanned = {path.name for path in TOOLS.rglob("*.py")}
        stale = sorted(ALLOWLIST - scanned)
        self.assertEqual(stale, [],
                         "These ALLOWLIST entries match no file under tools/; remove them: "
                         + ", ".join(stale))


if __name__ == "__main__":
    unittest.main()
