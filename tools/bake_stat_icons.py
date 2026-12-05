"""
tools/bake_stat_icons.py -- the game's own icons for the OP board's turn records and deck size.

    ui_icons/stat_damage.png  intent_attack_5 (the biggest attack intent): peak damage in a turn
    ui_icons/stat_block.png   ui/combat/block.png (the health bar's Block shield): peak Block in a turn
    ui_icons/stat_deck.png    top_bar_deck (the top bar's deck button): cards in the final deck

Each is cropped to its drawn pixels and scaled to 48 px on its long side. Energy needs no bake:
it uses the character's energy icon, already in ui_icons/.

Run after a full PCK extraction (see README "Refreshing game data"):
    python tools/bake_stat_icons.py [--pck PATH]
"""
import argparse
from pathlib import Path

from PIL import Image

import art_manifest

ROOT = Path(__file__).resolve().parent.parent
PCK_CANDIDATES = [ROOT / "pck_recover_full", ROOT.parent / "sts2-history-dashboard" / "pck_recover_full"]
OUT = ROOT / "ui_icons"
SIZE = 48
ICONS = {
    "stat_damage.png": "images/packed/intents/attack/intent_attack_5.png",
    "stat_block.png": "images/ui/combat/block.png",
    "stat_deck.png": "images/packed/common_ui/top_bar/top_bar_deck.png",
}


def bake(pck: Path) -> None:
    OUT.mkdir(exist_ok=True)
    for name, src in ICONS.items():
        im = Image.open(pck / src).convert("RGBA")
        im = im.crop(im.getbbox())
        scale = SIZE / max(im.size)
        im = im.resize((max(1, round(im.width * scale)), max(1, round(im.height * scale))), Image.LANCZOS)
        im.save(OUT / name, optimize=True)
        print(f"{name}: {im.size[0]}x{im.size[1]} from {src}")
    art_manifest.update([f"ui_icons/{name}" for name in ICONS])


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.strip().splitlines()[0])
    ap.add_argument("--pck", type=Path, default=next((p for p in PCK_CANDIDATES if p.exists()), None))
    args = ap.parse_args()
    if not args.pck or not args.pck.exists():
        raise SystemExit("No PCK extraction found; pass --pck PATH.")
    art_manifest.require_up_to_date(ROOT)
    bake(args.pck)


if __name__ == "__main__":
    main()
