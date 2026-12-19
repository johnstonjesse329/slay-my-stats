"""Guard: tools that read raw/ or telemetry/ from S3 must go through tools/s3_cache.py.

An analysis script once re-read every raw upload on each run (~40,000 GETs in a
night). Those objects are write-once, so tools/s3_cache.py keeps a local copy
keyed by ETag. A tool that lists or reads those prefixes without it fails here.
"""
import re
import unittest
from pathlib import Path

TOOLS = Path(__file__).resolve().parent.parent.parent / "tools"

# Existing uses that predate the cache. Do not add new scripts here; use tools/s3_cache.py.
ALLOWLIST = {
    "find_unknown_ids.py",    # one-off scan of the unknown-ID hold; predates the cache
    "log_health_report.py",   # reads raw/ directly; to adopt the cache when it lands
    "rebuild_profiles.py",    # deploy-time rebuild tooling: must see live data
    "rebuild_scope.py",       # deploy-time rebuild tooling: must see live data
    "validate_parser.py",     # parser validation against the live store
    "build_showcase.py",      # reads single telemetry keys for the showcase build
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


if __name__ == "__main__":
    unittest.main()
