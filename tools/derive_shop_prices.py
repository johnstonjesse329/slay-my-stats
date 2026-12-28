"""
tools/derive_shop_prices.py -- what the shop asks for a card (shop_prices.json).

The price is the game's own rule, read from its decompiled source
(Entities/Merchant/MerchantCardEntry.cs, GetCost): a base price by rarity, a
colorless card that base times a multiplier (rounded as Godot's
Mathf.RoundToInt, halves to even), then a roll within 5% that a save does not
keep. So the table holds the rule, and the site applies it to the card's rarity
and pool in the game version the run was played on. Membership Card and The
Courier discount it; their percentages come from relic_data.json.

"earlier" holds the rarity a card had before a version, for runs older than the
game data kept for them: from the rarity changes in the patch notes
(tools/patch_notes_card_changes.json), and for the few the notes leave out,
from what players paid (FROM_PURCHASES), which also corrects the version of one
they state late. card_data.json gives today's rarity.

    python tools/derive_shop_prices.py           # fail if the file and the source disagree
    python tools/derive_shop_prices.py --write   # regenerate the file

Without the decompile on the machine the check is skipped with a message. The
decompile is looked for beside the repo (STS2_RECOVERY overrides).

    { "base": {"Rare": 150, "Uncommon": 75}, "default": 50, "colorlessMultiplier": 1.15,
      "discountRelics": {"RELIC.MEMBERSHIP_CARD": 50, "RELIC.THE_COURIER": 20},
      "earlier": {"CARD.X": [{"before": "v0.103.0", "rarity": "Common", "source": "patch notes"}]} }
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
CARD_DATA = ROOT / "card_data.json"
PATCH_NOTES = ROOT / "tools" / "patch_notes_card_changes.json"
# Changes the patch notes do not state: {card: (version, rarity before it)}. Only
# with at least 5 single-card purchases at that price and none against.
# Well-Laid Plans sold at 75 (21 purchases, v0.98.2 to v0.107.1) and never at
# 150; the version is that of the rework the notes announce without details.
# Taunt sold at 75 up to v0.108.0 and at 50 from v0.109.1. The notes state the
# drop at v0.111.1, but v0.109.0 lists "Changed Taunt card:" without details
# among the other rarity changes, so this moves the stated change to v0.109.0.
FROM_PURCHASES = {"CARD.WELL_LAID_PLANS": ("v0.109.0", "Uncommon"), "CARD.TAUNT": ("v0.109.0", "Uncommon")}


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


_RARITY = r"(Common|Uncommon|Rare)"
_ARROW = r"(?:->|\u2192)"


def _note_lines(contents: str) -> list:
    return [re.sub(r"\[/?[\w*][^\]]*\]", "", line).strip()
            for line in re.split(r"\n|\[/p\]|\[p\]|\[\*\]|\[/\*\]", contents)]


def rarity_changes(line: str):
    """The card rarity changes a patch note line states: [(name, before, after)],
    or [("swap", name, name)], or []. Raises ValueError on a card line about
    rarity that reads in no known way."""
    swap = re.match(r"Changed (.+?) and (.+?) cards: swapped rarit", line)
    if swap:
        return [("swap", swap[1], swap[2])]
    head = re.match(rf"(?:Changed|Reworked)(?: and renamed)? (.+?) card(?: (?:into(?! an? )|{_ARROW}) ([^:(]+?))?"
                    r"(?: into a [^:]+)?\s*[:(]", line)
    if not head:
        if re.search(r"\bcards?\b.*rarit|rarit.*\bcards?\b", line, re.I) and not line.startswith("Fixed"):
            raise ValueError(f"unread rarity note: {line}")
        return []
    name = (head[2] or head[1]).strip()
    stated = re.search(rf"rarity (?:increased|decreased) from {_RARITY} {_ARROW} {_RARITY}", line, re.I)
    if stated:
        return [(name, stated[1].title(), stated[2].title())]
    if re.search("rarit", line, re.I):
        raise ValueError(f"unread rarity note: {line}")
    # a rework written as "old card -> new card", each side naming its rarity
    sides = re.split(_ARROW, re.sub(r'"[^"]*"', "", line[head.end():]))
    if len(sides) == 2:
        old, new = (re.search(rf"\b{_RARITY}\b", s) for s in sides)
        if old and new and old[1] != new[1]:
            return [(name, old[1], new[1])]
    return []


def _version(v: str) -> tuple:
    return tuple(int(n) for n in v.lstrip("v").split("."))


def earlier_rarities(notes: list, cards: dict) -> dict:
    """{card: [{"before", "rarity", "source"}, oldest first]}. A change noted in a
    beta and again in the stable release counts from the first. Names no card
    carries today are left out."""
    ids = {c.get("title"): cid for cid, c in cards.items() if c.get("rarity") in ("Common", "Uncommon", "Rare")}
    seen, changes = set(), []
    for item in sorted(notes, key=lambda i: i["date"]):
        version = re.findall(r"v\d+\.\d+\.\d+", item["title"])
        for line in _note_lines(item["contents"]):
            for change in rarity_changes(line):
                if change not in seen:
                    seen.add(change)
                    changes.append((version[-1], change))
    now = {cid: cards[cid]["rarity"] for cid in ids.values()}
    out = {}

    def add(cid, version, rarity, source):
        out.setdefault(cid, []).insert(0, {"before": version, "rarity": rarity, "source": source})
        now[cid] = rarity

    for version, change in reversed(changes):   # newest first: a swap is undone from what came after it
        if change[0] == "swap":
            a, b = ids.get(change[1]), ids.get(change[2])
            if a and b:
                was_a, was_b = now[b], now[a]
                add(a, version, was_a, "patch notes")
                add(b, version, was_b, "patch notes")
        elif change[0] in ids:
            add(ids[change[0]], version, change[1], "patch notes")
    for cid, (version, rarity) in FROM_PURCHASES.items():
        if cid not in now:
            continue
        if cid not in out:
            add(cid, version, rarity, "purchases")
            continue
        # the notes state the same change, but at a later version than players paid it from
        later = [e for e in out[cid] if e["rarity"] == rarity and _version(e["before"]) > _version(version)]
        if later:
            later[0].update(before=version, source="purchases")
    return dict(sorted(out.items()))


def earlier_from_files() -> dict:
    """The "earlier" section from the patch notes and today's card data; {} without the card data."""
    if not CARD_DATA.exists():
        return {}
    return earlier_rarities(json.loads(PATCH_NOTES.read_text(encoding="utf-8"))["items"],
                            json.loads(CARD_DATA.read_text(encoding="utf-8")))


def mismatches(table: dict, rule: dict, discounts: dict, earlier: dict = None) -> list:
    """The keys where the file differs from its sources. Discounts and earlier
    rarities are compared only when the game data to read them from was there."""
    want = dict(rule, **({"discountRelics": discounts} if discounts else {}),
                **({"earlier": earlier} if earlier else {}))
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
    earlier = earlier_from_files()
    if args.write:
        if len(discounts) != len(DISCOUNT_RELICS):
            print(f"not written: {RELIC_DATA.name} lacks the discount relics")
            return 1
        if not earlier:
            print(f"not written: {CARD_DATA.name} is missing")
            return 1
        table = dict(rule, discountRelics=dict(sorted(discounts.items())), earlier=earlier)
        OUT.write_text(json.dumps(table, separators=(",", ":")) + "\n", encoding="utf-8")
        print(f"wrote {OUT.name}")
        return 0
    wrong = mismatches(json.loads(OUT.read_text(encoding="utf-8")), rule, discounts, earlier)
    if wrong:
        print(f"{OUT.name} disagrees with its sources on: {', '.join(wrong)} (rerun with --write)")
        return 1
    print(f"{OUT.name} matches its sources")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
