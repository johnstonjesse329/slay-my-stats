"""Runs that name content the game does not have: a mod changed the game, so they stay out of the
site-wide figures.

Every ID a run file names, wherever it is, is looked up in the known IDs (handler.known_ids) and the
run IDs (run_ids.json, tools/build_run_ids.py). The mod's own report (slay_my_stats_* keys, telemetry)
is never read. A run from a build with no game data and no mod that changes gameplay has no coverage:
its new IDs may be the game's own, so it counts.
"""
import json
import os
import re
import sys
from pathlib import Path

import builds as game_builds

KINDS = ("CHARACTER", "CARD", "RELIC", "EVENT", "ENCOUNTER", "MONSTER", "POTION", "ENCHANTMENT",
         "MODIFIER", "ACT", "AFFLICTION")
_ID_RE = re.compile(r"(?:%s)\..*" % "|".join(KINDS), re.S)
_SAFE_RE = re.compile(r"[A-Za-z0-9_.\-]{1,80}")  # what a stored record may hold (handler.SAFE_STRING_RE)
MAX_STORED_IDS = 50
KNOWN, UNKNOWN, NO_COVERAGE = "known", "unknown", "no coverage"
_RUN_IDS = Path(__file__).with_name("run_ids.json")
_run_ids = None
MIN_RUN_IDS = 1000  # the real table holds over 2000; far fewer means a wrong or cut-off file
# An ancient_choice entry records every option offered, not only relics. The game's own others: Neow's
# modifier options and Blitz (by title table) and Orobas's locked third option (by key).
_NOT_RELIC_TABLES = ("modifiers", "ascension")
_NOT_RELIC_KEYS = ("OPTION_POOL_3_LOCKED",)


def offered_relic(choice: dict) -> str | None:
    """The RELIC. ID an ancient_choice entry offers, or None when it offers no relic. The relic is the
    TextKey, except where the title is a relic's own with another TextKey (Sea Glass). Any shape is
    taken: a partner's entries are read by nothing else."""
    title = choice.get("title")
    title = title if isinstance(title, dict) else {}
    key, text = title.get("key"), choice.get("TextKey")
    key = key if isinstance(key, str) else ""
    text = text if isinstance(text, str) else ""
    if title.get("table") in _NOT_RELIC_TABLES or text in _NOT_RELIC_KEYS:
        return None
    name = key.split(".")[0] if "." in key and ".options." not in key else text
    if not name:
        return None
    return name if name.startswith("RELIC.") else f"RELIC.{name}"


def _table(doc) -> frozenset:
    """A parsed run_ids.json as the table; ValueError unless it is a plausibly sized list of strings."""
    if not isinstance(doc, list) or len(doc) < MIN_RUN_IDS or not all(isinstance(i, str) for i in doc):
        raise ValueError("run_ids.json is not the run-ID table")
    return frozenset(doc)


def run_ids() -> frozenset | None:
    """The second table, from the bundle; in the repo, cut on the spot. None when missing, unreadable or misshapen:
    then nothing is flagged, uploads and the nightly go on, and a "run_ids_failed" line says so (the
    health digest counts those)."""
    global _run_ids
    if _run_ids is None:
        try:
            _run_ids = _table(json.loads(_RUN_IDS.read_text(encoding="utf-8")))
        except (OSError, ValueError) as e:
            error = e
            try:
                if os.environ.get("AWS_LAMBDA_FUNCTION_NAME"):
                    raise error  # the bundle has no tools/ to cut it from
                sys.path.append(str(Path(__file__).resolve().parents[3] / "tools"))
                import build_run_ids
                _run_ids = _table(build_run_ids.load())
            except (OSError, ValueError, ImportError, IndexError) as e2:
                _run_ids = frozenset()
                print(json.dumps({"run_ids_failed": type(e2).__name__, "detail": str(e2)[:200]}))
    return _run_ids or None


def gameplay_mod(data: dict) -> bool:
    """Whether the run lists a mod that says it changes gameplay (the slay-my-stats mod's own
    report; a hand-uploaded .run file lists none)."""
    reported = data.get("slay_my_stats_mod")
    mods = reported.get("mods") if isinstance(reported, dict) else None
    return isinstance(mods, list) and any(isinstance(m, dict) and m.get("affects_gameplay") is True
                                          for m in mods)


def ids_of(data: dict) -> set:
    """Every ID the run file names, as a key or a value, placeholders (NONE, DEPRECATED...) aside. The
    seed is the player's own text, so it is not read."""
    found = set()
    todo = [v for k, v in data.items() if not str(k).startswith("slay_my_stats_") and k not in ("telemetry", "seed")]
    while todo:
        x = todo.pop()
        if type(x) is str:
            if _ID_RE.fullmatch(x):
                found.add(x)
        elif type(x) is dict:
            for k, v in x.items():
                if k == "ancient_choice" and type(v) is list:  # an offered relic is named without its "RELIC."
                    found.update(filter(None, (offered_relic(a) for a in v if type(a) is dict)))
                if not k.startswith("slay_my_stats_"):
                    todo.append(k)
                    todo.append(v)
        elif type(x) is list:
            todo.extend(x)
    return {i for i in found if (entry := i.split(".", 1)[1]) != "NONE" and not entry.startswith("DEPRECATED")}


def classify(data: dict, known: frozenset | None = None, extra: frozenset | None = None) -> tuple[str, set]:
    """(KNOWN, UNKNOWN or NO_COVERAGE, the IDs in neither table)."""
    if known is None:
        import handler  # late: handler imports this module
        known = handler.known_ids()
    if not known:
        return KNOWN, set()
    extra = run_ids() if extra is None else extra
    if not extra:
        return KNOWN, set()
    unknown = {i for i in ids_of(data) if i not in known and i not in extra}
    if not unknown:
        return KNOWN, set()
    if game_builds.has_no_snapshot(data.get("build_id"), known) and not gameplay_mod(data):
        return NO_COVERAGE, unknown
    return UNKNOWN, unknown


def offgame_ids(data: dict) -> list[str]:
    """The IDs that keep this run out of site-wide figures, as a stored record may hold them."""
    outcome, ids = classify(data)
    if outcome != UNKNOWN:
        return []
    return sorted({i if _SAFE_RE.fullmatch(i) else i.split(".", 1)[0] + ".UNSAFE" for i in ids})[:MAX_STORED_IDS]
