"""The card table the pick model trains and runs on: {"cards": {id: [type, rarity, cost, kind, makes, uses]},
"generic": [keys]}. Built exactly like the prototype's train.py: the card data (rarity, type, cost, text), the
mod's synergy table (what each card makes and uses) and the mod's solves lists (damage/block/draw/energy).

`synergy_cards` is the `cards` map of the mod synergy file, `{CARD.X: [makes[], uses[]]}`: in
mod_synergy.json (build_site.write_mod_synergy) it is `["synergy"]["cards"]`. `solves` is the mod's
data/solves.json, copied beside this file (the mod owns it; nothing on the site generates it)."""
import collections
import json
import re
import sys
from pathlib import Path

TYPES = ["?", "Attack", "Skill", "Power", "Status", "Curse", "Quest"]
RARITIES = ["?", "Basic", "Common", "Uncommon", "Rare", "Ancient", "Event", "Token", "Status", "Curse", "Quest"]
KINDS = ["other", "defensive", "utility", "damage"]
POWER_KEYS = ["power:Vigor", "power:Strength", "power:Dexterity", "power:Weak", "power:Vulnerable", "power:Focus"]
SOLVES_FILE = Path(__file__).with_name("solves.json")


def _code(options, value):
    return options.index(value) if value in options else 0


def _walk(node, found):
    if isinstance(node, dict):
        for key, value in node.items():
            if isinstance(key, str) and key.startswith("CARD.") and isinstance(value, dict) and "desc" in value:
                found[key] = value
            else:
                _walk(value, found)


def _kind(cid, raw, solves):
    v = raw.get(cid, {})
    desc = v.get("desc") or ""
    names = " ".join((v.get("vars") or {}).keys())
    if (re.search(r"\bBlock\b", desc) or "Block" in names or cid in solves["block"]
            or (re.search(r"Weak|Intangible|Buffer|Dexterity|Plating|loses? \d+ Strength|Strength this turn|[Hh]eal|Artifact"
                          r"|damage (you )?(take|receive)", desc)
                and not re.search(r"gain \d+ Strength", desc))):
        return "defensive"
    if (cid in solves["draw"] or cid in solves["energy"] or re.search(r"[Dd]raw", desc)
            or ("\u26a1" in desc and re.search(r"[Gg]ain", desc))):
        return "utility"
    if v.get("type") == "Attack" or cid in solves["damage"]:
        return "damage"
    return "other"


def table(card_data_path, synergy_cards: dict, solves: dict) -> dict:
    raw = {}
    _walk(json.loads(Path(card_data_path).read_text(encoding="utf-8")), raw)
    return table_from_raw(raw, synergy_cards, solves)


def table_from_raw(raw: dict, synergy_cards: dict, solves: dict) -> dict:
    freq = collections.Counter(k for makes, uses in synergy_cards.values() for k in set(makes) | set(uses))
    generic = sorted({k for k, n in freq.items() if n > 0.12 * len(synergy_cards)} | set(POWER_KEYS))
    cards = {}
    for cid in sorted(set(raw) | set(synergy_cards)):
        v = raw.get(cid, {})
        makes, uses = synergy_cards.get(cid, ([], []))
        energy = v.get("energy")
        cost = int(energy) if isinstance(energy, (int, float)) and not v.get("costsX") else -1
        cards[cid] = [_code(TYPES, v.get("type")), _code(RARITIES, v.get("rarity")), cost,
                      _code(KINDS, _kind(cid, raw, solves)), sorted(set(makes)), sorted(set(uses))]
    return {"cards": cards, "generic": generic}


def per_build(synergy_cards: dict, solves: dict, root=None) -> dict:
    """{"builds": {build: key}, "tables": {key: {id: row}}}: each game build's own card table (its
    game_builds/ snapshot, tools/game_data_resolver.py), deduped. The benchmark cuts a run's reward
    screens with the table of the run's build; a build in neither map has no screens."""
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    import game_data_resolver as gdr
    rs = gdr.Resolver(root) if root else gdr.default_resolver()
    if not rs.builds:
        raise RuntimeError("no game_builds/ snapshots: the per-build pick card table cannot be made")
    builds, tables = rs.per_build_tables(
        lambda b: table_from_raw(rs.card_data(b), synergy_cards, solves)["cards"])
    return {"builds": builds, "tables": tables}


def write(out_path, card_data_path, synergy_json_path, solves_path=SOLVES_FILE, root=None, with_builds=False):
    synergy = json.loads(Path(synergy_json_path).read_text(encoding="utf-8"))["synergy"]["cards"]
    solves = json.loads(Path(solves_path).read_text(encoding="utf-8"))
    out = table(card_data_path, synergy, solves)
    if with_builds:
        out.update(per_build(synergy, solves, root))
    Path(out_path).write_text(json.dumps(out, separators=(",", ":")), encoding="utf-8")


if __name__ == "__main__":
    write(*sys.argv[1:])
