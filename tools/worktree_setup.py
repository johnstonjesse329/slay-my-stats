"""
Sets up a new worktree for a local preview: copies the gitignored data files from the main
checkout and junctions its art folders, so `python build_site.py` shows real data.

    python tools/worktree_setup.py            # copy missing data files, link missing art folders
    python tools/worktree_setup.py --check    # only list what is missing (exit 1 if any)
    python build_site.py --fetch-data         # the same setup, then the build

A fresh worktree has none of the gitignored game data. run.py then treats fight_demand.json,
card_variants.json and the rest as optional and the preview silently shows "Not recorded".
build_site.py calls missing_data() first and stops, naming the files, instead.

REQUIRED is what run.py / build_site.py read for the preview. COPY_ONLY is copied by the setup
but not demanded by the build (the build never opens them: deck_strength.json is written by
tools/power_curve/export_strength.py, card_game_data.json and data_provenance.json feed the
data import and the infra bundle).
"""
import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

REQUIRED = ("card_data.json", "relic_data.json", "potion_data.json", "power_data.json",
            "card_variants.json", "enchantments_data.json", "fight_demand.json")
COPY_ONLY = ("deck_strength.json", "card_game_data.json", "data_provenance.json")
# Steering files and the internal review packets (docs/review) are local-only (gitignored, never public): copied from the main checkout, files only.
STEERING_FILES = ("CLAUDE.md", "AGENTS.md")
STEERING_DIRS = (".claude/agents", "docs/review")
# Art folders linked rather than copied; the same list the deploy export borrows
# (tools/deploy.py BAKED_ART_DIRS), repeated here so this script needs no deploy imports.
ART_DIRS = ("card_final", "card_portraits", "node_icons", "relic_images", "potion_images",
            "event_images", "enchantment_images", "ui_icons", "thumbs", "game_art")


def main_checkout(root: Path = ROOT) -> Path:
    """The checkout the git directory belongs to, or root itself when there is none (an export)."""
    try:
        out = subprocess.run(["git", "rev-parse", "--path-format=absolute", "--git-common-dir"], cwd=root,
                             stdin=subprocess.DEVNULL, capture_output=True, text=True).stdout.strip()
    except OSError:
        return root
    common = Path(out) if out else None
    return common.parent if common and common.name == ".git" and common.parent.is_dir() else root


def missing_data(root: Path = ROOT) -> list[str]:
    """The REQUIRED data files that are not in root."""
    return [n for n in REQUIRED if not (root / n).is_file()]


def missing_message(missing: list[str], root: Path = ROOT) -> str:
    src = main_checkout(root)
    where = f"the main checkout, {src}" if src != root else "the main checkout (a checkout that has them)"
    return (f"{len(missing)} gitignored data file(s) missing from {root}: {', '.join(missing)}.\n"
            f"Without them the preview shows \"Not recorded\" in places. Copy them from {where}, or run\n"
            f"    python tools/worktree_setup.py\n"
            f"(or python build_site.py --fetch-data) from this folder.")


def _is_link(p: Path) -> bool:
    return p.is_symlink() or bool(getattr(os.lstat(p), "st_file_attributes", 0) & 0x400)


def _link_dir(target: Path, link: Path) -> None:
    if os.name == "nt":
        r = subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)],
                           stdin=subprocess.DEVNULL, capture_output=True, text=True)
        if r.returncode:
            raise RuntimeError(f"could not link {link} to {target}: {r.stdout}{r.stderr}".strip())
    else:
        link.symlink_to(target, target_is_directory=True)


def setup(root: Path = ROOT, src: Path | None = None) -> list[str]:
    """Copy missing data files and link missing art folders from src. Returns what it did."""
    src = src or main_checkout(root)
    if src.resolve() == root.resolve():
        raise SystemExit(f"{root} is the main checkout (or has no git directory): nothing to copy from.")
    done = []
    for name in (*REQUIRED, *COPY_ONLY, "measured_runs.json"):
        a, b = src / name, root / name
        if b.exists() or not a.is_file():
            continue
        shutil.copy2(a, b)
        done.append(f"copied {name}")
    for name in STEERING_FILES:
        a, b = src / name, root / name
        if not b.exists() and a.is_file():
            shutil.copy2(a, b)
            done.append(f"copied {name}")
    for d in STEERING_DIRS:
        for a in sorted((src / d).glob("*")) if (src / d).is_dir() else ():
            b = root / d / a.name
            if a.is_file() and not b.exists():
                b.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(a, b)
                done.append(f"copied {d}/{a.name}")
    for name in ART_DIRS:
        a, b = src / name, root / name
        if b.exists() or b.is_symlink() or not a.is_dir():
            continue
        _link_dir(a, b)
        done.append(f"linked {name}/")
    return done


def main(argv: list[str]) -> int:
    missing = missing_data()
    if "--check" in argv:
        print(missing_message(missing) if missing else "all required data files present")
        return 1 if missing else 0
    for line in setup():
        print(line)
    missing = missing_data()
    if missing:
        print(f"still missing, not in {main_checkout()} either: {', '.join(missing)}", file=sys.stderr)
        return 1
    print("data files and art folders are in place")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
