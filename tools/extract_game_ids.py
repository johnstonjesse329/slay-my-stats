"""
tools/extract_game_ids.py — Every content ID the game source declares, into game_ids.json.

The ingest Lambda leaves a run out of site-wide figures when it names content the game does not have
(infra/lambda/ingest/modded.py). The data files cover only some kinds, so the rest come from the
decompiled game (pck_recover_full/src/Core), named the way its ModelDb names them: the category is the
class that extends AbstractModel, without "_MODEL", and the entry is the class name, both slugified as
StringHelper.Slugify does. The IDs the save migrations rename or delete are added too. Mock classes are
left out. IDs from an earlier extraction are kept, so content a later build removes stays real.

game_ids.json is the game's and stays out of the repo (like card_data.json). It is stamped with the
installed game's version, so the extraction must be no older than the installed game's files.
tools/refresh_game_data.py runs this after its recovery.

    python tools/extract_game_ids.py [--game <install folder>] [--build v0.0.0]
"""
import argparse
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(Path(__file__).resolve().parent))
OUT = ROOT / "game_ids.json"
KINDS = ("CHARACTER", "CARD", "RELIC", "EVENT", "ENCOUNTER", "MONSTER", "POTION", "ENCHANTMENT",
         "MODIFIER", "ACT", "AFFLICTION")
MOCK_DIRS = {"mock", "mocks"}
ID_RE = re.compile(r"(?:%s)\.[A-Z0-9_]+" % "|".join(KINDS))
_CLASS_RE = re.compile(r"^[ \t]*(?:(?:public|internal|private|protected|sealed|abstract|static|partial)\s+)*"
                       r"class\s+(\w+)(?:<[^>{]*>)?(?:\s*\([^)]*\))?\s*(?::\s*([\w.]+))?", re.M)


def slugify(text: str) -> str:
    """StringHelper.Slugify of the game."""
    text = re.sub(r"(?<=[A-Za-z0-9])(?=[A-Z])", "_", text.strip())
    return re.sub(r"[^A-Z0-9_]", "", re.sub(r"\s+", "_", text.upper()))


def declarations(core: Path) -> list:
    """(class name, base class name, is abstract) of every class in the source's Models folder, mocks left
    out. A name can repeat (a relic and an event are both LostWisp)."""
    out = []
    for path in sorted((core / "Models").rglob("*.cs")):
        if MOCK_DIRS & {p.lower() for p in path.relative_to(core).parts[:-1]}:
            continue
        for found in _CLASS_RE.finditer(path.read_text(encoding="utf-8-sig")):
            out.append((found[1], (found[2] or "").split(".")[-1], bool(re.search(r"\babstract\b", found[0]))))
    return out


def declared_ids(core: Path) -> dict:
    """{kind: set of IDs} from the model classes and the save migrations."""
    classes = declarations(core)
    # what a base name extends: an abstract class, or one that is itself extended, is the one meant
    bases = {name: base for name, base, abstract in sorted(classes, key=lambda c: c[2])}
    out = {kind: set() for kind in KINDS}
    for name, base, abstract in classes:
        if abstract:
            continue
        top, above, seen = name, base, set()
        while above not in ("", "AbstractModel") and above not in seen:
            seen.add(above)
            top, above = above, bases.get(above, "")
        if above != "AbstractModel":
            continue
        kind = slugify(top).removesuffix("_MODEL")
        if kind in out:
            out[kind].add(f"{kind}.{slugify(name)}")
    for path in (core / "Saves" / "Migrations").rglob("*.cs"):
        for found in re.findall(r'"(%s)"' % ID_RE.pattern, path.read_text(encoding="utf-8-sig")):
            out[found.split(".", 1)[0]].add(found)
    return out


def installed_build(core: Path, game: Path | None = None) -> str:
    """The version of the installed game the extraction was made from (gdre_export.log names its .pck),
    only when the extraction is no older than that file."""
    log = core.parent.parent / "gdre_export.log"
    if not log.is_file():
        raise SystemExit("cannot tell which build the extraction is: no gdre_export.log (pass --build)")
    opened = re.search(r"^Opening file: (.+\.pck)\s*$", log.read_text(encoding="utf-8", errors="replace"), re.M)
    pck = game / "SlayTheSpire2.pck" if game else Path(opened[1]) if opened else None
    if pck is None or not pck.is_file():
        raise SystemExit("cannot tell which build the extraction is: the game's .pck is not there (pass --build)")
    if log.stat().st_mtime < pck.stat().st_mtime:
        raise SystemExit("the extraction is older than the installed game: run tools/refresh_game_data.py "
                         "--force-recovery")
    return json.loads(pck.with_name("release_info.json").read_text(encoding="utf-8"))["version"]


def write(ids: dict, build: str, out: Path = OUT) -> dict:
    empty = [k for k in KINDS if not ids.get(k)]
    if empty:
        raise SystemExit(f"the game source gave no {', '.join(empty)} IDs: is the extraction complete?")
    try:
        before = json.loads(out.read_text(encoding="utf-8"))["ids"]
    except (OSError, ValueError, KeyError):
        before = {}
    merged = {k: sorted(ids[k] | set(before.get(k, ()))) for k in KINDS}
    out.write_text(json.dumps({"build": build, "ids": merged}, indent=1) + "\n", encoding="utf-8")
    return merged


def main(argv: list | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--game", help="the game's install folder (default: the one the extraction was made from)")
    ap.add_argument("--build", help="the version the extraction was made from, instead of the installed game's")
    args = ap.parse_args(argv)
    from pck_root import find_pck_root
    core = find_pck_root() / "src" / "Core"
    if not (core / "Models").is_dir():
        raise SystemExit(f"no game source at {core}")
    build = args.build or installed_build(core, Path(args.game) if args.game else None)
    merged = write(declared_ids(core), build)
    print(f"{OUT.name} ({build}): " + ", ".join(f"{k} {len(v)}" for k, v in merged.items()))
    return 0


if __name__ == "__main__":
    sys.exit(main())
