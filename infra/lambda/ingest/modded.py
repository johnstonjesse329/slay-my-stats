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
import run

KINDS = ("CHARACTER", "CARD", "RELIC", "EVENT", "ENCOUNTER", "MONSTER", "POTION", "ENCHANTMENT",
         "MODIFIER", "ACT", "AFFLICTION")
_ID_RE = re.compile(r"(?:%s)\..*" % "|".join(KINDS), re.S)
_SAFE_RE = re.compile(r"[A-Za-z0-9_.\-]{1,80}")  # what a stored record may hold (handler.SAFE_STRING_RE)
MAX_STORED_IDS = 50
KNOWN, UNKNOWN, NO_COVERAGE = "known", "unknown", "no coverage"
_RUN_IDS = Path(__file__).with_name("run_ids.json")
_run_ids = None


def run_ids() -> frozenset | None:
    """The second table, from the bundle; in the repo, cut on the spot. None without game data: then
    nothing is checked. In Lambda a missing table raises rather than letting modded runs count."""
    global _run_ids
    if _run_ids is None:
        try:
            _run_ids = frozenset(json.loads(_RUN_IDS.read_text(encoding="utf-8")))
        except (OSError, ValueError) as e:
            if os.environ.get("AWS_LAMBDA_FUNCTION_NAME"):
                raise RuntimeError(f"run_ids.json is missing or unreadable in the Lambda bundle: {e}") from e
            try:
                sys.path.append(str(Path(__file__).resolve().parents[3] / "tools"))
                import build_run_ids
                _run_ids = frozenset(build_run_ids.load())
            except (OSError, ValueError, ImportError, IndexError):
                _run_ids = frozenset()
    return _run_ids or None


def gameplay_mod(data: dict) -> bool:
    """Whether the run lists a mod that says it changes gameplay (the slay-my-stats mod's own
    report; a hand-uploaded .run file lists none)."""
    reported = data.get("slay_my_stats_mod")
    mods = reported.get("mods") if isinstance(reported, dict) else None
    return isinstance(mods, list) and any(isinstance(m, dict) and m.get("affects_gameplay") is True
                                          for m in mods)


def ids_of(data: dict) -> set:
    """Every ID the run file names, as a key or a value, placeholders (NONE, DEPRECATED...) aside."""
    found = set()
    todo = [v for k, v in data.items() if not str(k).startswith("slay_my_stats_") and k != "telemetry"]
    while todo:
        x = todo.pop()
        if type(x) is str:
            if _ID_RE.fullmatch(x):
                found.add(x)
        elif type(x) is dict:
            for k, v in x.items():
                if k == "ancient_choice" and type(v) is list:  # an offered relic is named without its "RELIC."
                    found.update(filter(None, (run._ancient_relic_id(a) for a in v if type(a) is dict)))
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
    extra = run_ids() if extra is None else extra
    if not known or not extra:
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
