"""Which game versions have had the code behind Concoct's Poison credit checked.

fight_hp.py credits Concoct's Poison to the Concoct player only for the versions listed in
tools/power_curve/concoct_checked.json, each with a sha256 of the game source files that credit depends
on (comment-only lines dropped and whitespace trimmed, so two decompiles of one build hash alike). This compares the decompile with those entries:

    python tools/concoct_fingerprint.py          # exit 0 when it matches and the installed version is listed
    python tools/concoct_fingerprint.py --add    # list the installed version as checked
    python tools/concoct_fingerprint.py --add --source <src/Core> --version <v>    # the same for another decompile

A file that differs is named, the exit code is 1 and nothing is added: read the new game code
against fight_hp.py (and check_published.py's _Owners) before listing the version by hand.

Listing or unlisting a version needs a PARSER_VERSION bump (run.py) with a rebuild scope
line_contains "POWER.CONCOCT_POWER" (tools/rebuild_scope.py), or published runs are not read again.
"""
import argparse
import hashlib
import json
import sys
from pathlib import Path

import pck_root
import refresh_game_data

CHECKED = Path(__file__).resolve().parent / "power_curve" / "concoct_checked.json"
FILES = ("Models/Powers/ConcoctPower.cs", "Models/Powers/PoisonPower.cs", "Models/Powers/CorrosiveWavePower.cs",
         "Models/Powers/EnvenomPower.cs", "Models/Relics/SneckoSkull.cs", "Models/Cards/Concoct.cs")


def normalised(path):
    lines = (line.strip() for line in path.read_text(encoding="utf-8-sig").splitlines())
    return "\n".join(line for line in lines if not line.startswith("//")).encode("utf-8")


def fingerprint(core):
    """{file: sha256, or None when it is missing} of the decompile's src/Core."""
    out = {}
    for name in FILES:
        path = Path(core) / name
        out[name] = hashlib.sha256(normalised(path)).hexdigest() if path.is_file() else None
    return out


def compare(core, checked=CHECKED):
    """(files that differ from the newest checked version, the decompile's hashes): no files differ when it
    is identical to any checked version."""
    found = fingerprint(core)
    versions = json.loads(Path(checked).read_text(encoding="utf-8"))["versions"]
    if found in versions.values():
        return [], found
    newest = versions[list(versions)[-1]] if versions else {}
    return [name for name in FILES if found[name] is None or found[name] != newest.get(name)], found


def listed(version, checked=CHECKED):
    """The hashes a version is listed with, or None."""
    return json.loads(Path(checked).read_text(encoding="utf-8"))["versions"].get(version)


def add(version, found, checked=CHECKED):
    data = json.loads(Path(checked).read_text(encoding="utf-8"))
    data["versions"][version] = found
    Path(checked).write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8", newline="\n")


def installed(game_path=None):
    """(installed version, when its .pck was written)."""
    game = refresh_game_data.find_game(game_path)
    release = refresh_game_data.read_release_info(game) or {}
    return release.get("version"), (game / refresh_game_data.PCK_NAME).stat().st_mtime


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--add", action="store_true", help="list the version as checked, if the files match")
    ap.add_argument("--source", help="the decompile's src/Core (default: the one in pck_recover_full/)")
    ap.add_argument("--version", help="the game version of --source")
    ap.add_argument("--checked", default=str(CHECKED), help="the checked-versions file")
    ap.add_argument("--game", help="the game's install folder")
    args = ap.parse_args(argv)
    if args.version and not args.source:
        ap.error("--version goes with --source")
    if args.add and args.source and not args.version:
        ap.error("--add with --source needs --version: that decompile may not be the installed game's")
    core = Path(args.source) if args.source else pck_root.find_pck_root() / "src" / "Core"
    differs, found = compare(core, args.checked)
    version, written = args.version, None
    if not args.source:
        try:
            version, written = installed(args.game)
        except (OSError, SystemExit) as error:
            print(f"Concoct credit: the installed game can't be read. {error}")
    if differs:
        for name in differs:
            print(f"Concoct credit: {name} {'is missing' if found[name] is None else 'differs'} in {core}")
        if version and listed(version, args.checked):
            print(f"{version} is listed, and the credit goes by version name: remove its entry from "
                  f"{Path(args.checked).name} and bump PARSER_VERSION (rebuild scope line_contains "
                  '"POWER.CONCOCT_POWER").')
        elif version:
            print("Concoct's Poison stays with the attacker for this version until its code is checked.")
        else:
            print("If this version is listed, remove its entry and bump PARSER_VERSION.")
        return 1
    print("Concoct credit: the decompile matches a checked version.")
    if args.source and not args.add:
        return 0
    if not version:
        print("The installed version can't be read (release_info.json).")
        return 1
    entry = listed(version, args.checked)
    if not args.add:
        if entry:
            return 0
        print(f"{version} is not listed: run --add.")
        return 1
    if entry:
        if entry != found:
            print(f"Not added: {version} is already listed with different hashes.")
            return 1
        print(f"{version} is already listed.")
        return 0
    if written is not None and any((core / name).stat().st_mtime < written for name in FILES):
        print(f"Not added: the decompile is older than the installed {version}. Recover it first.")
        return 1
    add(version, found, args.checked)
    print(f"Added {version}. Now bump PARSER_VERSION with a rebuild scope line_contains "
          '"POWER.CONCOCT_POWER" (tools/rebuild_scope.py), so published runs are read again.')
    return 0


if __name__ == "__main__":
    sys.exit(main())
