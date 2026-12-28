"""
tools/derive_shop_prices.py -- what the shop asks for a card (shop_prices.json).

The price is the game's own rule, read from its decompiled source
(Entities/Merchant/MerchantCardEntry.cs, GetCost): a base price by rarity, a
colorless card that base times a multiplier (rounded as Godot's
Mathf.RoundToInt, halves to even), then a roll within 5% that a save does not
keep. So the table holds the rule, and the site applies it to the card's rarity
and pool in the game version the run was played on. Membership Card and The
Courier discount it; their percentages come from relic_data.json.

    python tools/derive_shop_prices.py           # fail if the file and the source disagree
    python tools/derive_shop_prices.py --write   # regenerate the file

Without the decompile on the machine the check is skipped with a message. The
decompile is looked for beside the repo (STS2_RECOVERY overrides).

    { "base": {"Rare": 150, "Uncommon": 75}, "default": 50, "colorlessMultiplier": 1.15,
      "discountRelics": {"RELIC.MEMBERSHIP_CARD": 50, "RELIC.THE_COURIER": 20} }
"""
import argparse
import json
import os
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "shop_prices.json"
RELIC_DATA = ROOT / "relic_data.json"
RECOVERY = Path(os.environ.get("STS2_RECOVERY", ROOT.parent / "sts2-history-dashboard" / "pck_recover_full"))
SOURCE = RECOVERY / "src" / "Core" / "Entities" / "Merchant" / "MerchantCardEntry.cs"


# Relics that cut what the shop charges. The percentage is the relic's own
# `Discount` var in relic_data.json, so a patch that changes it changes the table.
DISCOUNT_RELICS = ["RELIC.MEMBERSHIP_CARD", "RELIC.THE_COURIER"]


def card_rule(source: str) -> dict:
    """The base prices and colorless multiplier from MerchantCardEntry.cs. Raises
    ValueError when GetCost no longer reads as this expects."""
    body = re.search(r"int GetCost\(CardModel card\)(.*?)return num;", source, re.S)
    if not body:
        raise ValueError("GetCost(CardModel card) not found")
    body = body.group(1)
    base = {r: int(v) for r, v in re.findall(r"CardRarity\.(\w+)\s*=>\s*(\d+)", body)}
    default = re.search(r"\b_\s*=>\s*(\d+)", body)
    colorless = re.search(r"card\.Pool is ColorlessCardPool.*?\*\s*([\d.]+)f", body, re.S)
    if not (base and default and colorless):
        raise ValueError("GetCost no longer matches: rarity prices, default or colorless multiplier missing")
    return {"base": dict(sorted(base.items())), "default": int(default.group(1)),
            "colorlessMultiplier": float(colorless.group(1))}


def discount_relics(path: Path = RELIC_DATA) -> dict:
    """{ "RELIC.X": 50 } for the relics that discount the shop, as a percentage."""
    if not path.exists():
        return {}
    relics = json.loads(path.read_text(encoding="utf-8"))
    out = {}
    for rid in DISCOUNT_RELICS:
        pct = ((relics.get(rid) or {}).get("vars") or {}).get("Discount")
        if pct:
            out[rid] = int(round(float(pct)))
    return out


def mismatches(table: dict, rule: dict, discounts: dict) -> list:
    """The keys where the file differs from the source. Discounts are compared
    only when relic_data.json was there to read them from."""
    want = dict(rule, **({"discountRelics": discounts} if discounts else {}))
    return [k for k, v in want.items() if table.get(k) != v]


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[1])
    ap.add_argument("--write", action="store_true", help="write shop_prices.json (else check it)")
    args = ap.parse_args()

    if not SOURCE.exists():
        print(f"skipped: game source not found ({SOURCE})")
        return 0
    rule = card_rule(SOURCE.read_text(encoding="utf-8-sig"))
    discounts = discount_relics()
    if args.write:
        if len(discounts) != len(DISCOUNT_RELICS):
            print(f"not written: {RELIC_DATA.name} lacks the discount relics")
            return 1
        table = dict(rule, discountRelics=dict(sorted(discounts.items())))
        OUT.write_text(json.dumps(table, separators=(",", ":")) + "\n", encoding="utf-8")
        print(f"wrote {OUT.name}")
        return 0
    wrong = mismatches(json.loads(OUT.read_text(encoding="utf-8")), rule, discounts)
    if wrong:
        print(f"{OUT.name} disagrees with the game source on: {', '.join(wrong)} (rerun with --write)")
        return 1
    print(f"{OUT.name} matches the game source")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
