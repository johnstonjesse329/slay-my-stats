"""
tools/derive_relic_prices.py -- what the shop lists a relic for (relic_prices.json).

The list price is the game's own rule, read from its decompiled source:
Models/RelicModel.cs MerchantCost gives a price by rarity, and a relic class may
override the rarity's price (the Fake Merchant's fakes). The game then rolls the
price within 15% (Entities/Merchant/MerchantRelicEntry.cs), which a save does not
keep, so the table holds the list price. run.py reads it to tell whether a shelf
relic was within the player's gold (parser v33).

"surchargeBefore" / "surcharge": builds older than this asked that much more for
every relic (patch notes v0.100.0: relics in the shop cost 25 Gold less since).

"rarityBefore" / "rarityBeforeBuild": the other rarity five relics had on builds
older than this, which sets their price and the shop slot they can fill (patch
notes v0.101.0: Permafrost moved from Common, Bag of Marbles, Red Mask and Bellows
from Uncommon, Lasting Candy from Rare).

    python tools/derive_relic_prices.py           # fail if the file and the source disagree
    python tools/derive_relic_prices.py --write   # regenerate the file

Without the decompile on the machine the check is skipped with a message. The
decompile is looked for beside the repo (STS2_RECOVERY overrides).

    { "prices": {"RELIC.ANCHOR": 175}, "surchargeBefore": "v0.100.0", "surcharge": 25,
      "rarityBeforeBuild": "v0.101.0", "rarityBefore": {"RELIC.BELLOWS": "Uncommon"} }
"""
import argparse
import json
import os
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "relic_prices.json"
RECOVERY = Path(os.environ.get("STS2_RECOVERY", ROOT.parent / "sts2-history-dashboard" / "pck_recover_full"))
MODELS = RECOVERY / "src" / "Core" / "Models"
SURCHARGE_BEFORE, SURCHARGE = "v0.100.0", 25
RARITY_BEFORE_BUILD = "v0.101.0"
RARITY_BEFORE = {"RELIC.BAG_OF_MARBLES": "Uncommon", "RELIC.BELLOWS": "Uncommon", "RELIC.LASTING_CANDY": "Rare",
                 "RELIC.PERMAFROST": "Common", "RELIC.RED_MASK": "Uncommon"}
# A price this high is the game's way of saying the rarity is never sold.
NOT_SOLD = 999999999


def rarity_prices(source: str) -> dict:
    """{rarity: price} from RelicModel.cs. Raises ValueError when MerchantCost no longer reads as this expects."""
    body = re.search(r"virtual int MerchantCost => Rarity switch\s*\{(.*?)\};", source, re.S)
    if not body:
        raise ValueError("RelicModel.MerchantCost not found")
    prices = {r: int(v) for r, v in re.findall(r"RelicRarity\.(\w+)\s*=>\s*(\d+)", body[1])}
    missing = {"Common", "Uncommon", "Rare", "Shop"} - set(prices)
    if missing:
        raise ValueError(f"MerchantCost no longer prices {', '.join(sorted(missing))}")
    return prices


def relic_id(class_name: str) -> str:
    return "RELIC." + re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "_", class_name).upper()


def relic_price(source: str, by_rarity: dict):
    """A relic class's list price, or None when it is never sold. Raises ValueError on a rarity or
    price this cannot read."""
    override = re.search(r"override int MerchantCost\b(.*)", source)
    if override:
        value = re.match(r"\s*=>\s*(\d+);", override[1])
        if not value:
            raise ValueError("unread MerchantCost override")
        return int(value[1])
    rarity = re.search(r"override RelicRarity Rarity\s*=>\s*RelicRarity\.(\w+);", source)
    if not rarity or rarity[1] not in by_rarity:
        raise ValueError("unread Rarity")
    price = by_rarity[rarity[1]]
    return None if price >= NOT_SOLD or rarity[1] == "None" else price


def prices_from_source(models: Path) -> dict:
    by_rarity = rarity_prices((models / "RelicModel.cs").read_text(encoding="utf-8-sig"))
    out = {}
    for path in sorted((models / "Relics").glob("*.cs")):
        source = path.read_text(encoding="utf-8-sig")
        if not re.search(rf"class {path.stem}\b[^\n{{]*:\s*RelicModel\b", source):
            continue
        try:
            price = relic_price(source, by_rarity)
        except ValueError as err:
            raise ValueError(f"{path.name}: {err}") from None
        if price is not None:
            out[relic_id(path.stem)] = price
    if not out:
        raise ValueError("no relic with a price found")
    return out


def table_from_source(models: Path) -> dict:
    return {"prices": prices_from_source(models), "surchargeBefore": SURCHARGE_BEFORE, "surcharge": SURCHARGE,
            "rarityBeforeBuild": RARITY_BEFORE_BUILD, "rarityBefore": RARITY_BEFORE}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[1])
    ap.add_argument("--write", action="store_true", help="write relic_prices.json (else check it)")
    args = ap.parse_args()

    if not (MODELS / "RelicModel.cs").exists():
        print(f"skipped: game source not found ({MODELS})")
        return 0
    want = table_from_source(MODELS)
    if args.write:
        OUT.write_text(json.dumps(want, separators=(",", ":"), sort_keys=True) + "\n", encoding="utf-8")
        print(f"wrote {OUT.name} ({len(want['prices'])} relics)")
        return 0
    have = json.loads(OUT.read_text(encoding="utf-8"))
    if have != want:
        ids = set(have.get("prices", {})) | set(want["prices"])
        wrong = sorted(i for i in ids if have.get("prices", {}).get(i) != want["prices"].get(i))
        wrong += [k for k in ("surchargeBefore", "surcharge", "rarityBeforeBuild", "rarityBefore") if have.get(k) != want[k]]
        print(f"{OUT.name} disagrees with its sources on: {', '.join(wrong)} (rerun with --write)")
        return 1
    print(f"{OUT.name} matches its sources")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
