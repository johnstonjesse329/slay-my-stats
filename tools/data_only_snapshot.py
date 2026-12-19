"""Write one data-only game-data snapshot: game_builds.snapshot_data_only(version, data_dir, out=<out>).

    python tools/data_only_snapshot.py <version> <game_data/<version> folder> <out root>

Writes <out root>/game_builds/<version>.json and never replaces an existing one. This is the step
tools/auto_snapshot.py runs (as a subprocess, so its time limit and process-tree kill apply); it exists so
the snapshot can go to the data root or a scratch folder without game_builds.py needing a flag for it.
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import game_builds  # noqa: E402


def main(argv=None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if len(args) != 3:
        raise SystemExit("usage: data_only_snapshot.py <version> <game_data folder> <out root>")
    version, data_dir, out = args
    print(f"data-only snapshot -> {game_builds.snapshot_data_only(version, Path(data_dir), out=Path(out), force=False)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
