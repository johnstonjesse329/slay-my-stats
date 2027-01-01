"""
tools/build_known_ids.py — Which characters, cards, relics and events are core game content, for the ingest Lambda.

A run that names anything else came from a mod, or from a patch newer than our game data. The
process Lambda holds such a run back: it stays in raw/ and joins the profile when a rebuild
(tools/rebuild_profiles.py) runs after the game data catches up. The game data is Mega Crit's and
stays out of the repo, so this table is cut from the local card_data.json and relic_data.json (the newest stable
build) plus every game-data snapshot, beta builds included, when the Lambda bundle is made (infra/slay_my_stats/slay_my_stats_stack.py) and lands beside the
handler as known_ids.json, never committed. Events come from event_catalog.json (checked in; the
Events page's catalog, tools/build_event_catalog.py) plus the events it leaves out, listed below.
Content the game has since removed is listed by hand in tools/retired_ids.json.

    python tools/build_known_ids.py
"""
import json
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(Path(__file__).resolve().parent))
CARDS = _ROOT / "card_data.json"
RELICS = _ROOT / "relic_data.json"
EVENTS = _ROOT / "event_catalog.json"
RETIRED = Path(__file__).resolve().with_name("retired_ids.json")
# Game events event_catalog.json leaves out, since the Events page doesn't list them: the Ancients
# (localization ancients.json) and the Fake Merchant (events.json). Runs name them as "EVENT.X".
EVENTS_OUTSIDE_CATALOG = ("EVENT.DARV", "EVENT.NEOW", "EVENT.NONUPEIPE", "EVENT.OROBAS", "EVENT.PAEL",
                          "EVENT.TANX", "EVENT.TEZCATARA", "EVENT.THE_ARCHITECT", "EVENT.VAKUU",
                          "EVENT.FAKE_MERCHANT")
OUT = _ROOT / "infra" / "lambda" / "ingest" / "known_ids.json"


def build(cards: dict, relics: dict, retired: dict, events: dict | None = None,
          builds: list[str] | None = None) -> list[str]:
    """Every known ID, sorted: cards, relics and events as the game names them ("CARD.X",
    "RELIC.X", "EVENT.X"), characters as "CHARACTER.X" (a character is a card pool written in
    capitals: IRONCLAD, not colorless), and the retired IDs. Without events, none are listed
    and the ingest Lambda checks none."""
    chars = {f"CHARACTER.{c['pool']}" for c in cards.values()
             if isinstance(c, dict) and isinstance(c.get("pool"), str) and c["pool"].isupper()}
    known_events = set(events) | set(EVENTS_OUTSIDE_CATALOG) if events else set()
    return sorted(set(cards) | set(relics) | chars | known_events
                  | {k for k in retired if not k.startswith("_")}
                  | {f"BUILD.{b}" for b in builds or ()})


def known_builds() -> list[str]:
    """The builds whose runs are not held for their build: those with a game-data snapshot
    (tools/game_builds.py) and the ones the owner approved a mapping for. A run from a build newer
    than all of them waits, as do runs naming IDs not listed here."""
    import game_builds
    snaps = game_builds.snapshots(_ROOT)
    policy = game_builds.load_policy()
    return sorted(set(snaps) | {b for b, target in policy["mappings"].items() if target in snaps})


def snapshot_content() -> tuple[dict, dict]:
    """(cards, relics) merged over every game-data snapshot, beta builds included, oldest first (a later
    build's entry wins). The top-level files are the newest stable build only, so a beta build's new
    IDs must come from here: a beta run names them and must not be held as unknown. An ID is only ever
    added, never given up. Meaning that differs between builds is not decided here: each run is read
    with its own build's snapshot (tools/game_builds.py)."""
    import game_builds
    cards, relics = {}, {}
    for path in game_builds.snapshots(_ROOT).values():
        cat = json.loads(path.read_text(encoding="utf-8")).get("catalog") or {}
        cards.update(cat.get("cardData") or {})
        relics.update(cat.get("relicData") or {})
    return cards, relics


def load(with_builds: bool = False) -> list[str]:
    """The known IDs. The builds (BUILD.<build>) are added for what decides holds: the Lambda bundle
    (write()) and the ingest handler's in-repo fallback, which the rebuild and patch tools use. The
    deploy's table digest leaves them out."""
    read = lambda p: json.loads(p.read_text(encoding="utf-8"))
    cards, relics = snapshot_content()
    cards = {**cards, **read(CARDS)}
    relics = {**relics, **read(RELICS)}
    return build(cards, relics, read(RETIRED), read(EVENTS) if EVENTS.is_file() else None,
                 known_builds() if with_builds else None)


def write(path: Path = OUT) -> Path:
    path.write_text(json.dumps(load(with_builds=True), separators=(",", ":")), encoding="utf-8")
    return path


if __name__ == "__main__":
    out = write()
    print(f"{out.name}: {len(json.loads(out.read_text(encoding='utf-8')))} IDs")
