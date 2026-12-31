"""
tools/build_run_ids.py — The second table of real game content, for the ingest Lambda (run_ids.json).

infra/lambda/ingest/modded.py checks every ID a run file names against the known IDs
(tools/build_known_ids.py) and this table. It is a file of its own, apart from the known IDs: a
deploy that changes it runs the scoped rebuild (run_ids_sha256 in tools/deploy.py), which rebuilds
only the profiles with a flagged or held-off-game ID that is now known. Sources: game_ids.json (the game source,
tools/extract_game_ids.py), the game data files, every game_builds/ snapshot, tools/retired_ids.json
and tools/unsettled_ids.json. Written when the Lambda bundle is made; it fails when the extraction
lacks a kind or is older than the newest snapshot.

    python tools/build_run_ids.py
"""
import json
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(Path(__file__).resolve().parent))
from extract_game_ids import ID_RE, KINDS  # noqa: E402

EXTRACTED = "game_ids.json"
DATA_FILES = ("card_data.json", "relic_data.json", "potion_data.json", "enchantments_data.json",
              "power_data.json", "event_catalog.json", "encounter_slots.json")
HAND_LISTS = ("retired_ids.json", "unsettled_ids.json")  # beside this file; keys, "_about" aside
OUT = _ROOT / "infra" / "lambda" / "ingest" / "run_ids.json"


def ids_in(doc) -> set:
    """Every string, key or value, that is an ID of one of the KINDS."""
    out, todo = set(), [doc]
    while todo:
        x = todo.pop()
        if isinstance(x, dict):
            todo.extend(x.keys())
            todo.extend(x.values())
        elif isinstance(x, list):
            todo.extend(x)
        elif isinstance(x, str) and ID_RE.fullmatch(x):
            out.add(x)
    return out


def load(root: Path | None = None) -> list[str]:
    """The table, sorted. Raises ValueError (or OSError for a missing file) rather than give part of it."""
    import game_builds
    root = root or _ROOT
    read = lambda p: json.loads(p.read_text(encoding="utf-8"))
    extracted = read(root / EXTRACTED)
    missing = [k for k in KINDS if not extracted.get("ids", {}).get(k)]
    if missing:
        raise ValueError(f"{EXTRACTED} has no {', '.join(missing)} IDs: run tools/extract_game_ids.py")
    snapshots = game_builds.snapshots(root)
    newest = max(snapshots, key=game_builds.build_key, default=None)
    if newest and game_builds.build_key(extracted.get("build")) < game_builds.build_key(newest):
        raise ValueError(f"{EXTRACTED} is from {extracted.get('build')}, older than the newest snapshot "
                         f"{newest}: run tools/extract_game_ids.py")
    ids = ids_in(extracted["ids"])
    for name in DATA_FILES:
        ids |= ids_in(read(root / name))
    for path in snapshots.values():
        ids |= ids_in(read(path).get("catalog"))
    for name in HAND_LISTS:
        ids |= {k for k in read(Path(__file__).resolve().with_name(name)) if not k.startswith("_")}
    return sorted(ids)


def write(path: Path = OUT) -> Path:
    path.write_text(json.dumps(load(), separators=(",", ":")), encoding="utf-8")
    return path


if __name__ == "__main__":
    out = write()
    print(f"{out.name}: {len(json.loads(out.read_text(encoding='utf-8')))} IDs")
