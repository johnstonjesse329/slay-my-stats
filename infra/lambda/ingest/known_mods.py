"""Which mod a held ID comes from, so the digest can name known mods in one line and list only
the IDs nobody can account for. It reads nothing about whether a run is held.

A game ID is StringHelper.Slugify(type name), which keeps only A-Z, 0-9 and "_", so a game ID (from
today's game or a later patch) never holds "-". Mods built on BaseLib name theirs
"CARD.<MOD>-<NAME>", so the part before the "-" is the mod.

Hextech Runes names its relics without a prefix. Each ID below was held in production, and only in
runs that list the HextechRunes mod and have the MODIFIER.HEXTECH_MAYHEM_MODIFIER modifier. It is
counted as that mod's only when the run itself shows one of those two. There are no suffix patterns: a new *_RUNE relic
from a game patch stays unknown.
"""

HEXTECH_MOD = "HextechRunes"
HEXTECH_MODIFIER = "MODIFIER.HEXTECH_MAYHEM_MODIFIER"
HEXTECH_IDS = frozenset(f"RELIC.{n}" for n in (
    "ANTHONY_BIAS_RUNE", "DRAW_FORGE", "GOLD_PROTECTION_FORGE", "LINGERING_MIGHT_RUNE", "LOOP_RUNE",
    "MASTER_OF_DUALITY_RUNE", "NEAR_DEATH_FEAST_RUNE", "PRISMATIC_LIFE_FORGE", "RANDOM_FORGE",
    "RED_ENVELOPE_RUNE", "SCARED_STIFF_RUNE", "SILVER_ATTACK_FORGE", "SINGULARITY_AI_RUNE",
    "SPIRAL_FORGE", "VENOM_FORGE",
    "ADROIT_FORGE", "ARROW_FORGE", "ASTRAL_BODY_RUNE", "AUTOMATION_UPGRADE_RUNE", "BLOCK_FORGE",
    "BLOODTHIRST_RUNE", "DIVINE_INTERVENTION_RUNE", "DIZZY_SPINNING_RUNE", "DONATION_RUNE",
    "JACKPOT_UPGRADE_RUNE", "NONUPEIPE_GENEROSITY_RUNE", "OVERLORD_BLOOD_ARMOR_RUNE", "POCKET_FORGE",
    "WARMOGS_SPIRIT_RUNE"))


def prefix(held_id: str) -> str | None:
    """The mod named in the ID itself ("CARD.ACME-ZAP" is ACME's), or None."""
    mod, dash, _ = held_id.split(".", 1)[-1].partition("-")
    return mod if dash and mod else None


def _has_hextech(data) -> bool:
    if not isinstance(data, dict):
        return False
    reported = data.get("slay_my_stats_mod")
    mods = reported.get("mods") if isinstance(reported, dict) else None
    modifiers = data.get("modifiers")
    return (any(isinstance(m, dict) and m.get("id") == HEXTECH_MOD for m in (mods if isinstance(mods, list) else ()))
            or any(isinstance(m, dict) and m.get("id") == HEXTECH_MODIFIER
                   for m in (modifiers if isinstance(modifiers, list) else ())))


def source(held_id: str, data=None) -> str | None:
    """The mod an ID held from this run comes from, or None when we can't say."""
    return prefix(held_id) or (HEXTECH_MOD if held_id in HEXTECH_IDS and _has_hextech(data) else None)


def digest_line(mods: list[str], runs: int | None, more: bool = False) -> str | None:
    """The digest's one line for held content from known mods; None without any. `runs` is the
    number of runs held for mod content only, None (or 0) when that number isn't known."""
    if not mods:
        return None
    count = f"{runs:,} run(s) held" if runs else "runs held"
    return f"From mods we know: {count} ({', '.join(mods)}{', and more' if more else ''})."
