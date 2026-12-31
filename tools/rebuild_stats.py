"""
tools/rebuild_stats.py — Recount the site-wide stats from every profile, and
rewrite each player's seed index (users/<slug>/_seeds.json.gz, what the Seeds
page's "all players" toggle searches).

Uploads keep users/_stats.json.gz up to date by adding each upload's new
runs onto it (see the ingest handler's tally/merge_stats). That never
rereads anyone's history, so this full recount is only needed when a new
figure is added to the stats, a profile is removed, or a best-effort update
was missed (the card and relic picks behind the Cards page's All players
favorites were such a new figure). Run it by hand; nothing schedules it.

Normally this runs in AWS: tools/rebuild.py --env gamma|prod --stats-only. This
script is the offline fallback, and the way to recount local_data/.

Usage:
    python tools/rebuild_stats.py
        Recount local_data/ (the dev server's store).

    python tools/rebuild_stats.py --bucket slay-my-stats-data
        Recount the live data bucket (needs AWS credentials).

    --workers <n>        Players read at once (default 8); the totals are the same.
"""

import sys
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_REPO_ROOT))  # the handler imports run.py
sys.path.insert(0, str(_REPO_ROOT / "infra" / "lambda" / "ingest"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import blob_cache
import handler

_DATA_DIR = _REPO_ROOT / "local_data"
DEFAULT_WORKERS = 8


def main():
    args = sys.argv[1:]
    bucket = args[args.index("--bucket") + 1] if "--bucket" in args else None
    data_dir = Path(args[args.index("--data-dir") + 1]) if "--data-dir" in args else _DATA_DIR
    store = (blob_cache.attach(handler.S3Store(bucket, config=handler.s3_client_config())) if bucket
             else handler.DirStore(data_dir))
    workers = max(1, int(args[args.index("--workers") + 1]) if "--workers" in args else DEFAULT_WORKERS)
    r = handler.recount_stats(store, workers, report=lambda line: print(line, flush=True))
    print(f"{r['players']} players, {r['allRuns']} runs ({r['solo']} solo, "
          f"{r['multi']} multiplayer) -> {handler.STATS_KEY}, {handler.ACTS_KEY}")


if __name__ == "__main__":
    main()
