"""
tools/derive_card_shop.py -- what each card a shop sells is (card_shop.json).

A shop's price comes from the card's rarity (Entities/Merchant/MerchantCardEntry.cs) and its slot from the
card's type, or for a colourless card from its rarity (MerchantInventory.cs). run.py reads the table to tell
whether a shelf card was within the player's gold (parser v35), so it has to say what a card was on the
run's own build:

  "cards"    every card a shop can sell, as [rarity, type]; a colourless card has "Colourless" for its type.
             Today's cards come from the game-build snapshots in game_builds/ (the newest build's word on
             each card wins), the rarity prices from shop_prices.json.
  "unsold"   the other cards the game has or had (tools/retired_ids.json), so that a card in neither list is
             known to be another mod's.
  "potions"  every potion's rarity, which sets its shop price (MerchantPotionEntry.cs).
  "earlier"  what a card was before a game build: the rarity changes of shop_prices.json "earlier" and the
             changes below. Oldest boundary first; the first one above a run's version that names a field
             wins, and without one the field is today's.

    python tools/derive_card_shop.py           # fail if the file and its sources disagree
    python tools/derive_card_shop.py --write   # regenerate the file

Without the snapshots on the machine the check is skipped with a message.

    {"bases": {"Common": 50}, "colourless": 1.15, "cards": {"CARD.X": ["Common", "Attack"]},
     "unsold": ["CARD.Y"], "earlier": {"CARD.X": [{"before": "v0.114.0", "rarity": "Rare"}]}}
"""
import argparse
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(Path(__file__).resolve().parent))
from game_data_resolver import Resolver  # noqa: E402

OUT = ROOT / "card_shop.json"
SHOP_PRICES = ROOT / "shop_prices.json"
RETIRED_IDS = ROOT / "tools" / "retired_ids.json"
COLOURLESS = "Colourless"
CLASS_POOLS = ("IRONCLAD", "SILENT", "DEFECT", "REGENT", "NECROBINDER", "FOOL")
RARITIES = ("Common", "Uncommon", "Rare")
TYPES = ("Attack", "Skill", "Power")
# Changes shop_prices.json does not list: (card, before this build, field, value).
CHANGES = (
    # The v0.113.0 game-data snapshot, and the gold paid for them on builds before v0.114.0.
    ("CARD.ARCHERY", "v0.114.0", "rarity", "Uncommon"),
    ("CARD.HEAVY_SHOT", "v0.114.0", "rarity", "Common"),
    ("CARD.QUIVER", "v0.114.0", "rarity", "Rare"),
    # The slot a bought or unsold card of this id can fill before the build; FEAR and STEADY_CADENCE
    # are also in the v0.113.0 and v0.114.0 snapshots.
    ("CARD.BEGONE", "v0.100.0", "type", "Attack"),
    ("CARD.DRUM_OF_BATTLE", "v0.104.0", "type", "Power"),
    ("CARD.OUTBREAK", "v0.110.0", "type", "Power"),
    ("CARD.FEAR", "v0.115.0", "type", "Attack"),
    ("CARD.STEADY_CADENCE", "v0.115.0", "type", "Attack"),
)
# Cards the game no longer has, which old runs' shops sold (same evidence: price paid and shelf slot).
RETIRED = {"CARD.FOLLOW_THROUGH": ["Common", "Attack"], "CARD.GRAPPLE": ["Uncommon", "Attack"],
           "CARD.PREPARE": ["Common", "Skill"], "CARD.SCARE": ["Uncommon", "Skill"]}


def _build_key(build: str) -> tuple:
    return tuple(int(n) for n in re.findall(r"\d+", build))


def sold_cards(card_data: dict) -> dict:
    """{card: [rarity, type or "Colourless"]} for the cards a shop can sell."""
    out = {}
    for card, info in card_data.items():
        rarity, kind, pool = info.get("rarity"), info.get("type"), info.get("pool")
        if rarity not in RARITIES or kind not in TYPES:
            continue
        if pool in CLASS_POOLS:
            out[card] = [rarity, kind]
        elif pool == "colorless" and rarity != "Common":
            out[card] = [rarity, COLOURLESS]
    return out


def earlier_values(shop_prices: dict) -> dict:
    merged: dict = {}
    for card, entries in shop_prices["earlier"].items():
        for entry in entries:
            merged.setdefault(card, {}).setdefault(entry["before"], {})["rarity"] = entry["rarity"]
    for card, before, field, value in CHANGES:
        merged.setdefault(card, {}).setdefault(before, {})[field] = value
    return {card: [{"before": before, **by[before]} for before in sorted(by, key=_build_key)]
            for card, by in merged.items()}


def snapshot_cards(root: Path = ROOT) -> dict:
    """Every card of every snapshot, the newest build winning; {} without snapshots."""
    snapshots = Resolver(root)
    out: dict = {}
    for build in sorted(snapshots.builds, key=_build_key):
        out.update(snapshots.card_data(build))
    return out


def snapshot_potions(root: Path = ROOT) -> dict:
    """{potion: rarity} of every snapshot, the newest build winning."""
    snapshots = Resolver(root)
    out: dict = {}
    for build in sorted(snapshots.builds, key=_build_key):
        for potion in snapshots.ids(build, "potion"):
            out[potion] = snapshots.payload(build, "potion", potion)["rarity"]
    return out


def table_from_sources(card_data: dict, shop_prices: dict, retired_ids: dict, potions: dict) -> dict:
    sold = {**sold_cards(card_data), **RETIRED}
    known = set(card_data) | {k for k in retired_ids if k.startswith("CARD.")}
    bases = {r: shop_prices["base"].get(r, shop_prices["default"]) for r in RARITIES}
    return {"bases": bases, "colourless": shop_prices["colorlessMultiplier"],
            "potions": potions, "cards": sold, "unsold": sorted(known - set(sold)), "earlier": earlier_values(shop_prices)}


def read(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[1])
    ap.add_argument("--write", action="store_true", help="write card_shop.json (else check it)")
    args = ap.parse_args()

    card_data = snapshot_cards()
    if not card_data:
        print("skipped: no game-build snapshots in game_builds/")
        return 0
    want = table_from_sources(card_data, read(SHOP_PRICES), read(RETIRED_IDS), snapshot_potions())
    if args.write:
        OUT.write_text(json.dumps(want, separators=(",", ":"), sort_keys=True) + "\n", encoding="utf-8")
        print(f"wrote {OUT.name} ({len(want['cards'])} cards)")
        return 0
    have = read(OUT)
    if have != want:
        wrong = [k for k in ("bases", "colourless", "unsold", "potions") if have.get(k) != want[k]]
        for key in ("cards", "earlier"):
            old = have.get(key, {})
            wrong += sorted(c for c in set(old) | set(want[key]) if old.get(c) != want[key].get(c))
        print(f"{OUT.name} disagrees with its sources on: {', '.join(wrong)} (rerun with --write)")
        return 1
    print(f"{OUT.name} matches its sources")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
