"""
tools/build_showcase.py — Build the home page's showcase (users/_showcase.json.gz)
and the fight benchmark now, instead of waiting for the daily job.

The daily Benchmark Lambda (infra/lambda/ingest/benchmark.py) builds both from every
published run, but only prod has it; gamma has no such job, and prod's copy is
what the nightly seed would bring over once prod ships it. This runs the very same
refresh from this checkout against any data bucket.

Usage:
    python tools/build_showcase.py
        Gamma bucket, dry run: reads the bucket, writes nothing, prints what would be
        written and the showcase's contents.
    python tools/build_showcase.py --write
        Same, then writes what the job publishes: users/_fight-demand.json.gz, users/_showcase.json.gz,
        users/_op-runs.json.gz, users/_hall.json.gz and the mod's snapshot (mod/v1/pack.json.gz). Exits
        non-zero unless all five were written. release.py run does this after a release rebuilds gamma's runs.
    python tools/build_showcase.py --bucket slay-my-stats-data --write
        Another bucket (prod's is refused unless you pass it explicitly).

    python tools/build_showcase.py --local
        No AWS: reads this checkout's local_data/ (the runs you uploaded or ran the
        site on) and writes users/_fight-demand.json.gz and users/_showcase.json.gz
        there, so tools/serve_site.py shows the home page showcase. Turn data comes from
        local_data/telemetry/ and, where that has none, from the telemetry kept with
        the act-validation work (local_data/act_validation/confirmation/telemetry/).
        Each row's deck synergies need the table build_site.py writes
        (infra/lambda/ingest/showcase_synergy.json, gitignored), made here first.
        The tabs only fill from runs in the last 30 days with turn data, so on a
        local copy a tab can be short or absent.

    python tools/build_showcase.py --bucket slay-my-stats-data --to-local
        Reads the bucket, never writes to it, and writes everything the refresh publishes (the
        Hall of Fame's users/_hall.json.gz included) under local_data/ for tools/serve_site.py.
        The upload cache is kept there too (local_data/cache/), so a second run reads only the
        uploads that are new.

The bucket modes need AWS credentials (`aws login`).
"""

import argparse
import hashlib
import json
import os
import sys
import tempfile
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_REPO_ROOT))  # tools.power_curve, run.py
sys.path.insert(0, str(_REPO_ROOT / "infra" / "lambda" / "ingest"))

GAMMA = "slay-my-stats-gamma-data"


class _ReadOnly:
    """A store that reads through and only reports what a put would have written."""

    def __init__(self, store):
        self._store = store
        self.puts = {}

    def __getattr__(self, name):
        return getattr(self._store, name)

    def put(self, key, data, *args, **kwargs):
        self.puts[key] = data
        return None


class _ToLocal:
    """Reads a bucket and writes a local store: what the refresh publishes, and reads back, is local.
    Only the calls the refresh makes exist, so nothing can reach the bucket's write side."""

    def __init__(self, remote, local, own):
        self._remote, self._local, self._own = remote, local, own

    def get(self, key):
        mine = key in self._own or key.startswith("mod/")  # mod_pack's static files too
        return (self._local if mine else self._remote).get(key)

    def put(self, key, data, metadata, if_match):
        return self._local.put(key, data, metadata, if_match)

    def list(self, prefix):
        return self._remote.list(prefix)

    def etag(self, key):
        return self._remote.etag(key)


class _Recording:
    """A store that notes each key it wrote: the refresh only logs most of its failures."""

    def __init__(self, store):
        self._store = store
        self.written = set()

    def __getattr__(self, name):
        return getattr(self._store, name)

    def put(self, key, *args, **kwargs):
        result = self._store.put(key, *args, **kwargs)
        self.written.add(key)
        return result


def _write_bucket(store, benchmark, handler) -> None:
    """The refresh into the bucket, with the files the Lambda's bundle would carry."""
    import build_site
    mod_pack = benchmark.mod_pack
    if not build_site.write_showcase_synergy(_REPO_ROOT / "infra" / "lambda" / "ingest" / "showcase_synergy.json"):
        sys.exit("build_showcase: power_data.json is missing; nothing was written.")
    with tempfile.TemporaryDirectory() as folder:
        # or the mod's snapshot would be published without its synergy table and advice
        mod_pack._STATIC_FILE = Path(folder) / "mod_synergy.json"
        build_site.write_mod_synergy(mod_pack._STATIC_FILE)
        mod_pack._ADVICE_FILE = _REPO_ROOT / "mod_advice.json"
        handler._store = recording = _Recording(store)
        benchmark.refresh({}, None)
    missing = [key for key in (benchmark.BENCHMARK_KEY, benchmark.SHOWCASE_KEY, benchmark.OP_RUNS_KEY,
                               benchmark.HALL_KEY, mod_pack.PACK_KEY) if key not in recording.written]
    if missing:
        sys.exit(f"build_showcase: the refresh did not write {', '.join(missing)}.")


class _LocalTelemetry:
    """A DirStore over local_data/ that, for a run with no telemetry of its own, reads the
    telemetry kept under act_validation/confirmation/telemetry/<steam id>/<ts>.json.gz."""

    def __init__(self, store, fallback):
        self._store = store
        self._fallback = fallback

    def __getattr__(self, name):
        return getattr(self._store, name)

    def get(self, key):
        got = self._store.get(key)
        if got is None and key.startswith("telemetry/"):
            path = self._fallback / key.split("/", 1)[1]
            if path.is_file():
                body = path.read_bytes()
                return (body, path.stat().st_mtime, self._digest(body), {})
        return got

    def etag(self, key):
        tag = self._store.etag(key)
        if tag is None and key.startswith("telemetry/") and (self._fallback / key.split("/", 1)[1]).is_file():
            return self._digest((self._fallback / key.split("/", 1)[1]).read_bytes())
        return tag

    @staticmethod
    def _digest(body):
        return "fallback-" + hashlib.sha256(body).hexdigest()[:16]


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--bucket", default=GAMMA)
    ap.add_argument("--write", action="store_true", help="write the results (default: dry run)")
    ap.add_argument("--local", action="store_true",
                    help="build from local_data/ instead of a bucket, and write it there")
    ap.add_argument("--to-local", action="store_true",
                    help="read the bucket, write the results and the upload cache under local_data/")
    args = ap.parse_args()
    os.environ["DATA_BUCKET"] = args.bucket
    import benchmark
    import handler
    if args.local:
        # The synergy table the Lambda bundle would carry (gitignored next to showcase.py).
        import build_site
        build_site.write_showcase_synergy(_REPO_ROOT / "infra" / "lambda" / "ingest" / "showcase_synergy.json")
        local = _REPO_ROOT / "local_data"
        handler._store = _LocalTelemetry(handler.DirStore(local),
                                         local / "act_validation" / "confirmation" / "telemetry")
        args.write = True
    store = handler._get_store()
    if args.to_local:
        import build_site
        build_site.write_showcase_synergy(_REPO_ROOT / "infra" / "lambda" / "ingest" / "showcase_synergy.json")
        os.environ.pop("PICK_MODEL_FUNCTION", None)  # never starts anything in AWS
        own = {benchmark.BENCHMARK_KEY, benchmark.UPLOAD_CACHE_KEY, benchmark.SHOWCASE_KEY, benchmark.OP_RUNS_KEY,
               benchmark.HALL_KEY, benchmark.PICK_SCREENS_KEY, benchmark.PEAKS_KEY, benchmark.mod_pack.PACK_KEY, benchmark.mod_pack.META_KEY}
        handler._store = _ToLocal(store, handler.DirStore(_REPO_ROOT / "local_data"), own)
        benchmark.refresh({}, None)
        return
    if args.write and not args.local:
        _write_bucket(store, benchmark, handler)
        return
    if not args.write:
        store = _ReadOnly(store)
        handler._store = store
    benchmark.refresh({}, None)
    if not args.write:
        for key, data in store.puts.items():
            print(f"would write {key} ({len(data)} bytes)")
            if key == benchmark.SHOWCASE_KEY:
                print(json.dumps(handler._unpack(data), indent=1))


if __name__ == "__main__":
    main()
