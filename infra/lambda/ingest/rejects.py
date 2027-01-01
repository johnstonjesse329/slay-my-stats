"""Why an upload's runs were refused, for the owner's digest. The upload check decides; this only
records what it saw.

process_upload keeps one small object per upload that refused something,
analytics/snapshots/rejects/<upload id>.json.gz: never served, and apart from the upload result,
which the uploader's browser reads. An entry is {"ts": start time or None, "why": a code from
REASONS, "where": path into the parsed run or None, "value": the refused value or None,
"mod": or None, "n": copies of that run in the upload}.
"""
import re

import snapshots

PREFIX = f"{snapshots.NOTE_PREFIX}rejects/"  # the snapshot digest skips these: they have no "versions"
MAX_ENTRIES = 10  # distinct runs kept per upload
MAX_CHARS = 80

REASONS = {
    "bad_chars": "A symbol that isn't allowed",
    "too_long": "Text over 80 characters",
    "bad_key": "A field name that isn't allowed",
    "big_number": "A number too big to store",
    "not_finite": "A number that isn't finite",
    "too_deep": "Data nested too deeply",
    "bad_type": "A kind of value that isn't allowed",
    "bad_start_time": "No usable start time",
    "ascension_missing": "No ascension level",
    "ascension_not_int": "An ascension level that isn't a whole number",
    "unreadable": "A line that isn't a readable run",
    "crash": "The parser crashed on it",
}
# Every top-level field of a parsed run (run.parse_run_data); test_ingest.py fails on a missing one.
PLACES = {
    "char": "the character", "asc": "the ascension level", "won": "the result", "end": "how the run ended",
    "floor": "the floor count", "mins": "the run time", "cards": "the card count", "relics": "the relic count",
    "strikes": "the Strike count", "defends": "the Defend count", "ts": "the start time",
    "mp": "the multiplayer flag", "party": "a party member's character", "partySlot": "the party slot",
    "partySeats": "a party seat", "mode": "the game mode", "build": "the game version", "seed": "the seed",
    "goldGained": "the gold total", "cardsOffered": "a card offer", "eventCardsGained": "an event card",
    "relicsOffered": "a relic offer", "ancientScreens": "an ancient screen", "restChoices": "a rest site choice",
    "events": "an event choice", "finalDeck": "the final deck", "finalRelics": "the final relics",
    "fights": "a fight record", "timeline": "the floor history", "deckAdded": "the deck history",
    "relicsAdded": "the relic history", "cardsLost": "a removed card", "relicsLost": "a lost relic",
    "mods": "the mod list", "installedGameVersion": "the installed game version", "modifiers": "a modifier",
    "maps": "a map", "help": "a help entry", "helpEvery": "the help setting",
    "botHealth": "the bot health report", "logHealth": "the log health report", "relicRolls": "a relic roll",
    "shopLog": "the shop log summary", "multiplayerIdsShared": "the ID sharing setting",
}
# "<MOD>-<NAME>" as mods name IDs, wherever it sits in the text. Both sides are whole words of capitals,
# digits and "_" with at least one capital, so hyphenated prose and dates don't count.
_MOD_ID_RE = re.compile(r"(?<![A-Za-z0-9_])([0-9_]*[A-Z][A-Z0-9_]*)-(?=[0-9_]*[A-Z][A-Z0-9_]*(?![A-Za-z0-9_]))")


def key(upload_id: str) -> str:
    return f"{PREFIX}{upload_id}.json.gz"


def clean(value) -> str:
    """One printable line of at most MAX_CHARS characters, ending in "..." when it was cut."""
    text = str(value)
    if len(text) > MAX_CHARS:
        text = text[:MAX_CHARS - 3] + "..."
    return "".join(c if c.isprintable() else "?" for c in text)


def _mod(value, data) -> str | None:
    """The mod named in the value, else the run's mods that say they change gameplay."""
    if isinstance(value, str):
        found = _MOD_ID_RE.search(value)
        if found:
            return clean(found[1])
    reported = data.get("slay_my_stats_mod") if isinstance(data, dict) else None
    mods = reported.get("mods") if isinstance(reported, dict) else None
    names = [m["id"] for m in (mods if isinstance(mods, list) else ())
             if isinstance(m, dict) and m.get("affects_gameplay") is True and isinstance(m.get("id"), str)]
    return _joined([clean(n) for n in names]) if names else None


def _joined(names: list[str]) -> str:
    """Whole names up to MAX_CHARS, then "..." for the ones that don't fit."""
    text = ", ".join(names)
    if len(text) <= MAX_CHARS:
        return text
    kept = text[:MAX_CHARS - 3].rpartition(", ")[0]
    return f"{kept}, ..." if kept else f"{text[:MAX_CHARS - 3]}..."


def add(entries: list, ts: int | None, why: str, where: str | None, value, data) -> None:
    """One refused run onto `entries`. Copies of a run (same start time) share an entry."""
    if ts is not None:
        for e in entries:
            if e["ts"] == ts:
                e["n"] += 1
                return
    if len(entries) >= MAX_ENTRIES:
        return
    shown = clean(value) if isinstance(value, (str, int, float)) else None
    entries.append({"ts": ts, "why": why, "where": where, "value": shown, "mod": _mod(value, data), "n": 1})


def valid(e) -> bool:
    """Whether a stored entry has the shape add() writes, so lines() can read it."""
    return (isinstance(e, dict) and isinstance(e.get("why"), str) and isinstance(e.get("n"), int)
            and all(k in e and isinstance(e[k], (kind, type(None)))
                    for k, kind in (("ts", int), ("where", str), ("value", str), ("mod", str))))


def _sentence(e: tuple) -> str:
    why, where, value, mod = e
    text = REASONS.get(why, why)
    if why == "crash" and value is not None:
        text, value = f"{text} ({value})", None
    if where and where != "run":
        place = PLACES.get(re.split(r"[.\[]", where, maxsplit=1)[0])
        text += f" in {place} ({where})" if place else f" in {where}"
    text += "."
    if value is not None:
        text += f" Refused value: {value}" + ("" if value.endswith("...") else ".")
    if mod:
        text += f" Mod: {mod}" + ("" if mod.endswith("...") else ".")
    return text


def lines(who: str, entries: list, total: int) -> list[str]:
    """The digest lines for one player's refused runs: `entries` from all their uploads of the
    day, `total` the refused copies those uploads counted. Runs are told apart by start time
    (entries without one count each); runs refused for the same thing share a line."""
    runs = {}  # start time (or a stand-in) -> [what, copies]
    for i, e in enumerate(entries):
        k = e["ts"] if e["ts"] is not None else ("no start time", i)
        what = (e["why"], e["where"], e["value"], e["mod"])
        runs.setdefault(k, [what, 0])[1] += e["n"]
    grouped = {}  # what -> [runs, copies]
    for what, copies in runs.values():
        g = grouped.setdefault(what, [0, 0])
        g[0] += 1
        g[1] += copies
    out = [f"{who}: {n} {'run' if n == 1 else 'runs'} refused" + (f" (sent {sent} times)" if sent > n else "")
           + f". {_sentence(what)}" for what, (n, sent) in grouped.items()]
    shown = sum(copies for _, copies in runs.values())
    if out and shown < total:
        out.append(f"{who}: details for {shown} of {total} shown.")
    return out
