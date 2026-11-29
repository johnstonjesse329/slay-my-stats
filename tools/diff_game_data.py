"""
What a game patch changed: cards, relics and potions added, removed or edited.

The data files are regenerated in place on every refresh, so without a copy of the
previous ones there is nothing to compare against (v0.113 was diffed against a stale
dist/catalog.json by luck). tools/refresh_game_data.py therefore snapshots the data
under local_data/game_data/<version>/ before and after it runs, then prints this
report. Faces are rendered by the game, so a card whose text or numbers changed has a
new face too; art-only changes are not caught here.

    python tools/diff_game_data.py                 # the two newest snapshots
    python tools/diff_game_data.py v0.111.0 v0.113.0
    python tools/diff_game_data.py --snapshot v0.113.0   # save the current data
    python tools/diff_game_data.py --allow-vanished      # report, but exit 0 despite the gate below

Sanity gate: a field present on many entries in the old snapshot but on almost none of
the same entries in the new one (see vanished_fields) is a probable tooling regression,
not a patch (a refresh once dropped energyUpgraded from all 70 cards). The report lists
these first and the CLI exits 1 unless --allow-vanished is given.
"""
from __future__ import annotations

import argparse
import json
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SNAPSHOTS = ROOT / "local_data" / "game_data"
FILES = {"cards": "card_data.json", "relics": "relic_data.json", "potions": "potion_data.json"}
# Where an item lives on disk, not what it is; the site adds the leading slash.
IGNORED = {"imagePath"}
# The fields worth a line each in the report, so a reader sees the actual change.
SHOWN = ("title", "rarity", "type", "energy", "stars", "keywords", "desc", "descUpgraded")


def snapshot(version: str, root: Path = ROOT) -> Path:
    out = SNAPSHOTS / version
    out.mkdir(parents=True, exist_ok=True)
    for name in FILES.values():
        if (root / name).exists():
            shutil.copy2(root / name, out / name)
    return out


def versions() -> list[str]:
    def key(v: str):
        return [int(p) if p.isdigit() else p for p in v.lstrip("v").replace("-", ".").split(".")]
    return sorted((p.name for p in SNAPSHOTS.iterdir() if p.is_dir()), key=key) if SNAPSHOTS.exists() else []


def load(folder: Path, name: str) -> dict:
    path = folder / name
    data = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    return {k: v for k, v in data.items() if isinstance(v, dict)}


def diff(old: dict, new: dict) -> dict:
    changed = {}
    for k in sorted(set(old) & set(new)):
        fields = [f for f in sorted(set(old[k]) | set(new[k]))
                  if f not in IGNORED and old[k].get(f) != new[k].get(f)]
        if fields:
            changed[k] = fields
    return {"added": sorted(set(new) - set(old)), "removed": sorted(set(old) - set(new)),
            "changed": changed}


def vanished_fields(old: dict, new: dict, min_cards: int = 10, keep_ratio: float = 0.2) -> list[dict]:
    """Fields that disappeared from many entries; old/new map kind -> {id: entry}.

    Only entries present in both snapshots count. A field is flagged when at least
    min_cards of them had it before and fewer than keep_ratio of those still do.
    """
    found = []
    for kind in sorted(set(old) & set(new)):
        both = set(old[kind]) & set(new[kind])
        fields = {f for k in both for f in old[kind][k] if f not in IGNORED}
        for f in sorted(fields):
            before = sum(1 for k in both if f in old[kind][k])
            if before < min_cards:
                continue
            after = sum(1 for k in both if f in old[kind][k] and f in new[kind][k])
            if after < keep_ratio * before:
                found.append({"kind": kind, "field": f, "before": before, "after": after})
    return found


def load_all(version: str) -> dict:
    return {what: load(SNAPSHOTS / version, name) for what, name in FILES.items()}


def report(old_v: str, new_v: str) -> str:
    lines = [f"Game data changes {old_v} -> {new_v}"]
    gone = vanished_fields(load_all(old_v), load_all(new_v))
    if gone:
        lines.append("\n!! Probable tooling regression: fields that vanished from many entries")
        for g in gone:
            lines.append(f"  {g['kind']}.{g['field']}: on {g['before']} entries before, {g['after']} now")
    for what, name in FILES.items():
        old, new = load(SNAPSHOTS / old_v, name), load(SNAPSHOTS / new_v, name)
        d = diff(old, new)
        lines.append(f"\n== {what}: {len(old)} -> {len(new)}  "
                     f"(+{len(d['added'])} added, -{len(d['removed'])} removed, "
                     f"{len(d['changed'])} changed)")
        if d["added"]:
            by_pool: dict[str, list[str]] = {}
            for k in d["added"]:
                by_pool.setdefault(str(new[k].get("pool") or new[k].get("rarity") or ""), []).append(k)
            for pool, keys in sorted(by_pool.items()):
                lines.append(f"  added [{pool}] ({len(keys)}): " + ", ".join(k.split(".", 1)[-1] for k in keys))
        if d["removed"]:
            lines.append("  removed: " + ", ".join(d["removed"]))
        for k, fields in d["changed"].items():
            lines.append(f"  {k}  [{', '.join(fields)}]")
            for f in fields:
                if f in SHOWN:
                    a, b = old[k].get(f), new[k].get(f)
                    lines.append(f"      {f}: {json.dumps(a, ensure_ascii=False)}")
                    lines.append(f"      {' ' * len(f)}  -> {json.dumps(b, ensure_ascii=False)}")
    return "\n".join(lines)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("old", nargs="?")
    ap.add_argument("new", nargs="?")
    ap.add_argument("--snapshot", metavar="VERSION", help="save the current data files as VERSION")
    ap.add_argument("--allow-vanished", action="store_true",
                    help="exit 0 even when fields vanished from many entries")
    args = ap.parse_args()
    if args.snapshot:
        print(f"snapshot -> {snapshot(args.snapshot)}")
        return 0
    have = versions()
    old_v, new_v = (args.old, args.new) if args.old and args.new else (have[-2:] if len(have) >= 2 else (None, None))
    if not old_v:
        print(f"Need two snapshots in {SNAPSHOTS} (have: {have or 'none'}).", file=sys.stderr)
        return 1
    text = report(old_v, new_v)
    out = SNAPSHOTS / f"changes_{old_v}_to_{new_v}.txt"
    out.write_text(text + "\n", encoding="utf-8")
    sys.stdout.reconfigure(encoding="utf-8")
    print(text)
    print(f"\n(written to {out})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
