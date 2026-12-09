"""
Reads the decompiled encounter classes (pck_recover_full/src/Core/Models/Encounters) and writes
encounter_slots.json: which monster stands in each slot of each encounter, and the game's own
English monster names.

The game's combat log names an enemy by its slot id inside the encounter ("first", "segment2",
"egg3"), not by monster id. js/run-records.js turns that into a monster name with this table.

  {"slots": {"KNIGHTS_ELITE": {"first": ["MONSTER.FLAIL_KNIGHT"], ...}},
   "names": {"MONSTER.FLAIL_KNIGHT": "Flail Knight", ...}}

A slot lists every monster that can stand there. One entry is a name; several (a Bowlbug that is
rolled at random, a Fabricator bot) mean the slot has no single monster and the page names only
the fight. How a slot gets its monsters, in order:
  1. GenerateMonsters() pairs a monster with a slot: (ModelDb.Monster<X>()..., "slot"), or a
     variable assigned from ModelDb.Monster<X>(), or Slots[n]. Slots set from a random pick or a
     loop over a list are not read here.
  2. A slot in Slots that GenerateMonsters() never fills is filled mid-fight (eggs, bombs, wrigglers,
     "illusion"): it gets the monsters of AllPossibleMonsters that no generated slot uses, or all
     of AllPossibleMonsters when that leaves none (a loop over Slots, five rats).
  3. Anything left stays an empty list, which tools/check_run_data.py reports if a run uses it.
Regex over decompiled C#, like tools/extract_power_data.py: read the output after a game update.

    python tools/derive_encounter_slots.py
"""
import json
import re
from pathlib import Path

from pck_root import find_pck_root

ROOT = Path(__file__).resolve().parent.parent
PCK = find_pck_root()
ENCOUNTERS = PCK / "src" / "Core" / "Models" / "Encounters"
LOCALIZATION = PCK / "localization" / "eng" / "monsters.json"
OUT = ROOT / "encounter_slots.json"


def game_id(class_name):
    """KnightsElite -> KNIGHTS_ELITE, the way the game turns a class name into its id."""
    s = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "_", class_name)
    s = re.sub(r"(?<=[A-Z])(?=[A-Z][a-z])", "_", s)
    return s.upper()


def _block(src, start_pat):
    """Text of one member: from the first match of start_pat to its ';' (expression body) or to the
    closing brace at member depth (the decompiler indents members with one tab)."""
    m = re.search(start_pat, src)
    if not m:
        return ""
    rest = src[m.start():]
    brace, arrow = rest.find("{"), rest.find("=>")
    semi = rest.find(";")
    if arrow != -1 and (brace == -1 or arrow < brace) and semi != -1:
        return rest[:semi]
    end = rest.find("\n\t}")
    return rest[:end] if end != -1 else rest


def parse_encounter(src):
    """(slot list, {slot: [monster ids]}) for one encounter class, as described in the module docstring."""
    slots = []
    m = re.search(r"Slots\s*=>\s*([^;]*);", src)
    if m:
        slots = re.findall(r'"([A-Za-z0-9_]+)"', m.group(1))
    names_m = re.search(r"_slotNames\s*=\s*new string\[\d+\]\s*\{([^}]*)\}", src)
    slot_names = re.findall(r'"(\w+)"', names_m.group(1)) if names_m else []
    slots += [n for n in slot_names if n not in slots]
    gen = _block(src, r"GenerateMonsters\s*\(\)")
    var_type = dict((v, t) for v, t in re.findall(
        r"\b(\w+)\s*=\s*(?:\(\w+\))?ModelDb\.Monster<(\w+)>\(\)\.ToMutable\(\)", gen))
    result = {}

    def add(slot, cls):
        mid = "MONSTER." + game_id(cls)
        if mid not in result.setdefault(slot, []):
            result[slot].append(mid)

    tuple_re = re.compile(r'\(\s*(?:ModelDb\.Monster<(\w+)>\(\)\.ToMutable\(\)|(\w+))\s*,\s*(?:"(\w+)"|(?:Slots|_slotNames)\[(\d+)\])\s*\)')
    for inline, var, lit, idx in tuple_re.findall(gen):
        cls = inline or var_type.get(var)
        table = slot_names if "_slotNames[" in gen else slots
        slot = lit or (table[int(idx)] if idx and int(idx) < len(table) else None)
        if cls and slot:
            add(slot, cls)
    # span[i] = (variable, "slot") in TheKinBoss
    for var, slot in re.findall(r'=\s*\((\w+),\s*"(\w+)"\)', gen):
        if var in var_type:
            add(slot, var_type[var])
    possible_block = _block(src, r"AllPossibleMonsters")
    possible = []
    if "ModelDb.Monster<" in possible_block and "foreach" not in possible_block and "Keys" not in possible_block \
            and "Spawns" not in possible_block:
        possible = ["MONSTER." + game_id(c) for c in dict.fromkeys(re.findall(r"ModelDb\.Monster<(\w+)>", possible_block))]
    used = {m for v in result.values() for m in v}
    spare = [m for m in possible if m not in used] or possible
    for slot in slots:
        if slot not in result and spare:
            result[slot] = list(spare)
    # A slot filled from a random pick (Bowlbugs' workers) or a list stays in the table with no monster.
    for lit in re.findall(r',\s*"(\w+)"\)', gen):
        if lit not in slots:
            slots.append(lit)
    for slot in slots:
        result.setdefault(slot, [])
    return slots, result


def monster_names():
    """{MONSTER.ID: name} from the game's English localization; a model with no name of its own
    (DECIMILLIPEDE_SEGMENT_FRONT) takes the name of the longest shorter id that has one."""
    loc = json.loads(LOCALIZATION.read_text(encoding="utf-8"))
    names = {k[: -len(".name")]: v for k, v in loc.items() if k.endswith(".name") and k.count(".") == 1}
    return names


def name_for(mid, names):
    key = mid.replace("MONSTER.", "")
    while key:
        if key in names:
            return names[key]
        if "_" not in key:
            return None
        key = key.rsplit("_", 1)[0]
    return None


def main():
    slots = {}
    for path in sorted(ENCOUNTERS.glob("*.cs")):
        src = path.read_text(encoding="utf-8-sig")
        if ": EncounterModel" not in src:
            continue
        _, table = parse_encounter(src)
        if table:
            slots[game_id(path.stem)] = table
    names = monster_names()
    used = sorted({m for t in slots.values() for v in t.values() for m in v})
    out_names = {}
    for mid in used:
        n = name_for(mid, names)
        if n:
            out_names[mid] = n
    OUT.write_text(json.dumps({"slots": slots, "names": out_names}, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    open_slots = sum(1 for t in slots.values() for v in t.values() if not v)
    print(f"{OUT.name}: {len(slots)} encounters, {sum(len(t) for t in slots.values())} slots "
          f"({open_slots} with no single monster known), {len(out_names)} names")


if __name__ == "__main__":
    main()
