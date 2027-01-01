"""Which mod a held ID comes from, so the digest can name mods in one line and list only the IDs
nobody can account for. It reads nothing about whether a run is held.

A game ID is StringHelper.Slugify(type name), which keeps only A-Z, 0-9 and "_", so a game ID (from
today's game or a later patch) never holds "-". Mods built on BaseLib name theirs
"CARD.<MOD>-<NAME>", so the part before the "-" is the mod.

Other mods name content without a prefix. On a build with a game-data snapshot the game's content is
fully known, so an unknown ID in a run that is shown to be modded is the mod's. A build newer than our
data is always listed, since its unknown IDs may be the game's own.
"""
import builds as game_builds
import modded

HEXTECH_MOD = "HextechRunes"
HEXTECH_MODIFIER = "MODIFIER.HEXTECH_MAYHEM_MODIFIER"
OTHER_MODS = "other mods"


def prefix(held_id: str) -> str | None:
    """The mod named in the ID itself ("CARD.ACME-ZAP" is ACME's), or None."""
    mod, dash, _ = held_id.split(".", 1)[-1].partition("-")
    return mod if dash and mod else None


def _has_hextech(data: dict) -> bool:
    reported = data.get("slay_my_stats_mod")
    mods = reported.get("mods") if isinstance(reported, dict) else None
    modifiers = data.get("modifiers")
    return (any(isinstance(m, dict) and m.get("id") == HEXTECH_MOD for m in (mods if isinstance(mods, list) else ()))
            or any(isinstance(m, dict) and m.get("id") == HEXTECH_MODIFIER
                   for m in (modifiers if isinstance(modifiers, list) else ())))


def _shows_a_mod(data: dict) -> bool:
    """A gameplay mod in the run's mod list, an ID with "-", or a modifier the game does not have."""
    return (modded.gameplay_mod(data) or any("-" in i for i in modded.ids_of(data))
            or any(i.startswith("MODIFIER.") for i in modded.offgame_ids(data)))


def source(held_id: str, data, known: frozenset) -> str | None:
    """The mod an ID held from this run comes from, or None when we can't say. `known` is the known
    IDs (handler.known_ids), which list the builds that have a game-data snapshot."""
    named = prefix(held_id)
    if named:
        return named
    if (not isinstance(data, dict)
            # Events are only known from event_catalog.json, which can lag a new build's snapshot.
            or (held_id.startswith("EVENT.") and held_id in (modded.run_ids() or ()))
            or not game_builds._key(data.get("build_id"))
            or game_builds.has_no_snapshot(data.get("build_id"), known)
            or not _shows_a_mod(data)):
        return None
    return HEXTECH_MOD if _has_hextech(data) else OTHER_MODS


def digest_line(mods: list[str], runs: int | None, more: bool = False) -> str | None:
    """The digest's one line for held content from mods; None without any. `runs` is the number of
    runs held for mod content only, None (or 0) when that number isn't known."""
    if not mods:
        return None
    count = f"{runs:,} {'run' if runs == 1 else 'runs'} held" if runs else "runs held"
    names = sorted(mods, key=lambda m: (m == OTHER_MODS, m))
    return f"From modded runs: {count} ({', '.join(names)}{', and more' if more else ''})."
