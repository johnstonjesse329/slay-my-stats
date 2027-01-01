"""Why an upload's runs were rejected, for the owner's digest. The upload check decides; this only
records what it saw.

process_upload keeps one small object per upload that rejected something,
analytics/snapshots/rejects/<upload id>.json.gz: expired after 7 days (the stack), never served, and apart from the upload result,
which the uploader's browser reads. An entry is {"ts": start time or None, "why": a code from
REASONS, "where": path into the parsed run or None, "value": the rejected value or None,
"mod": or None, "symbols": the disallowed characters by name or None, "n": copies of that run in
the upload}. Every string is at most MAX_CHARS. The email names places and IDs; it never shows a path.
"""
import re
import unicodedata

import snapshots

PREFIX = f"{snapshots.NOTE_PREFIX}rejects/"  # the snapshot digest skips these: they have no "versions"
MAX_ENTRIES = 10  # distinct runs kept per upload
MAX_CHARS = 80
MAX_SYMBOLS = 5  # distinct disallowed characters named per value

# What a place "had", or (ONE, MANY) sentences for the reasons that are about the whole run.
REASONS = {
    "bad_chars": "a symbol we don't allow",
    "too_long": "text over 80 characters",
    "bad_key": "a field name we don't allow",
    "big_number": "a number too big to store",
    "not_finite": "a number that isn't finite",
    "too_deep": "data nested too deeply",
    "bad_type": "a kind of value we don't allow",
    "bad_start_time": ("It has no usable start time.", "They have no usable start time."),
    "ascension_missing": ("It has no ascension level.", "They have no ascension level."),
    "ascension_not_int": ("Its ascension level isn't a whole number.",
                          "Their ascension levels aren't whole numbers."),
    "unreadable": ("The line isn't a readable run.", "The lines aren't readable runs."),
    "crash": ("The parser crashed on it.", "The parser crashed on them."),
}
# Every top-level field of a parsed run (run.parse_run_data); test_ingest.py fails on a missing one.
PLACES = {
    "char": "the character", "asc": "the ascension level", "won": "the result", "end": "the run's ending",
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
_UNSAFE_CHAR_RE = re.compile(r"[^A-Za-z0-9_.\-]")  # what handler.SAFE_STRING_RE doesn't take
# An ID or an event's option key at the start of a value; group "name" is it without the mod.
_ID_RE = re.compile(r"(?P<kind>EVENT|CARD|RELIC|POTION|ENCHANTMENT|CHARACTER|ENCOUNTER|MODIFIER|MONSTER)\."
                    r"(?:[A-Z0-9_]+-)?(?P<name>[A-Z0-9_]+)(?![A-Za-z0-9_])")
_EVENT_KEY_RE = re.compile(r"(?:[A-Z0-9_]+-)?(?P<name>[A-Z0-9_]+)\.pages\.")
_PROP_RE = re.compile(r"\.props\.([A-Za-z0-9_\-]+)")


def key(upload_id: str) -> str:
    return f"{PREFIX}{upload_id}.json.gz"


def clean(value) -> str:
    """One printable line of at most MAX_CHARS characters, ending in "..." when it was cut."""
    text = str(value)
    if len(text) > MAX_CHARS:
        text = text[:MAX_CHARS - 3] + "..."
    return "".join(c if c.isprintable() else "?" for c in text)


def _symbols(value) -> str | None:
    """The characters in `value` that aren't allowed, each once, invisible ones by code point."""
    found = list(dict.fromkeys(_UNSAFE_CHAR_RE.findall(value))) if isinstance(value, str) else []
    if not found:
        return None
    # Separators, controls, unassigned and combining marks don't show on their own.
    names = [f"U+{ord(c):04X}" if unicodedata.category(c)[0] in "CMZ" else c for c in found[:MAX_SYMBOLS]]
    return ", ".join(names) + (", and more" if len(found) > MAX_SYMBOLS else "")


def count(n: int) -> str:
    return f"{n:,} {'run' if n == 1 else 'runs'}"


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
    """One rejected run onto `entries`. Copies of a run (same start time) share an entry."""
    if ts is not None:
        for e in entries:
            if e["ts"] == ts:
                e["n"] += 1
                return
    if len(entries) >= MAX_ENTRIES:
        return
    shown = clean(value) if isinstance(value, (str, int, float)) else None
    symbols = _symbols(value) if why in ("bad_chars", "bad_key") else None
    entries.append({"ts": ts, "why": clean(why), "where": None if where is None else clean(where), "value": shown,
                    "mod": _mod(value, data), "symbols": symbols, "n": 1})


def valid(e) -> bool:
    """Whether a stored entry has the shape add() writes, so lines() can read it."""
    return (isinstance(e, dict) and isinstance(e.get("why"), str) and isinstance(e.get("n"), int)
            and all(k in e and isinstance(e[k], (kind, type(None)))
                    for k, kind in (("ts", int), ("where", str), ("value", str), ("mod", str)))
            and isinstance(e.get("symbols"), (str, type(None))))


def _title(name: str) -> str:
    return name.replace("_", " ").title()


def place(where: str | None) -> str:
    """A path into a parsed run in words, never the path itself."""
    if not where or where == "run":
        return "the run"
    top = PLACES.get(re.split(r"[.\[]", where, maxsplit=1)[0], "another part of the run")
    prop = _PROP_RE.search(where)
    return f"the {prop[1]} setting in {top}" if prop else top


def _mod_sentence(mod: str, many: bool) -> str:
    start = "They're from" if many else "It's from"
    names = mod.split(", ")
    if len(names) == 1 and not mod.endswith("..."):
        if re.fullmatch(r"[A-Z0-9_]+", mod):
            mod = _title(mod)
        return f"{start} the {mod} mod."
    if names[-1] == "...":
        names[-1] = "and more"
    return f"{start} {'runs' if many else 'a run'} with the mods {', '.join(names).removesuffix('...')}."


def _what_sentence(why: str, where: str | None, value: str | None, symbols: str | None, many: bool) -> str:
    had = REASONS.get(why, "something we don't allow")
    named = None
    if isinstance(had, tuple):
        text = had[many]
        if why == "crash" and value is not None:
            return f"{text[:-1]} ({value})."
    else:
        if symbols:
            if why == "bad_chars" and ", " in symbols:
                had = "symbols we don't allow"
            had += f" ({symbols})"
        found = _EVENT_KEY_RE.match(value or "")
        kind = "EVENT" if found else None
        if not found:
            found = _ID_RE.match(value or "")
            kind = found["kind"] if found else None
        named = _title(found["name"]) if found else None
        if kind == "EVENT":
            choice = "a choice with " if ".pages." in value else ""
            return f"The {named} event had {choice}{had}."
        subject = place(where)
        text = f"{subject[0].upper()}{subject[1:]} had {had}" + (f" in {named}" if named else "") + "."
        if _PROP_RE.search(where or ""):
            named = subject
    if value is not None and not named:
        text += f" Value: {value}" + ("" if value.endswith("...") else ".")
    return text


def lines(who: str, entries: list, total: int) -> list[str]:
    """The digest lines for one player's rejected runs: `entries` from all their uploads of the
    day, `total` the rejected copies those uploads counted. Runs are told apart by start time
    (entries without one count each); runs rejected for the same thing share a line."""
    runs = {}  # start time (or a stand-in) -> [what, copies]
    for i, e in enumerate(entries):
        k = e["ts"] if e["ts"] is not None else ("no start time", i)
        what = (e["why"], e["where"], e["value"], e["mod"], e.get("symbols"))
        runs.setdefault(k, [what, 0])[1] += e["n"]
    grouped = {}  # what -> [runs, copies]
    for what, copies in runs.values():
        g = grouped.setdefault(what, [0, 0])
        g[0] += 1
        g[1] += copies
    out = []
    for (why, where, value, mod, symbols), (n, sent) in grouped.items():
        line = f"{who}: {count(n)} rejected"
        if sent > n:
            line += ", sent twice" if sent == 2 else f", sent {sent} times"
        line += ". " + (f"{_mod_sentence(mod, n > 1)} " if mod else "")
        out.append(line + _what_sentence(why, where, value, symbols, n > 1))
    shown = sum(copies for _, copies in runs.values())
    if out and shown < total:
        out.append(f"{who}: details for {shown} of {total} shown.")
    return out
