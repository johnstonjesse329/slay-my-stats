"""
run.py — Slay the Spire 2 Run History Dashboard Generator

Reads your STS2 save files, extracts run statistics, and produces a
self-contained HTML file you can open in any browser to explore your history.

Usage:
    python run.py
        Auto-detects your save folder and writes sts2_viz.html to your home
        directory, then opens it in your default browser.

    python run.py --history "C:\\path\\to\\history"
        Skip auto-detection and use the folder you specify. Useful if the
        auto-detect fails or you have saves in a non-standard location.

    python run.py --out my_stats.html
        Write the output to a custom file name/path instead of sts2_viz.html.

    python run.py --help
        Show this message and exit.

How it works (high level):
    1. Find the history folder containing .run files (one file per run).
    2. Parse each .run file — they are JSON — and extract the fields we care
       about (character, ascension, win/loss, floor reached, etc.).
    3. Build a single self-contained HTML file that has all the run data
       embedded directly inside it as a JavaScript variable.
    4. Open that HTML file in the browser. The page uses Chart.js (loaded from
       the internet via CDN) to draw charts, and plain JavaScript to let you
       filter and explore the data interactively.

No external Python libraries are needed — only the standard library.
"""

import json        # for reading .run files (they are JSON) and for embedding data in HTML
import logging
import math
import platform    # for detecting Windows / Mac / Linux so we know where to look for saves
import re          # for cleaning up the text a mod reports about itself
import sys         # for reading command-line arguments and exiting with an error code
import webbrowser  # for opening the finished HTML file in the default browser
from collections import Counter
from itertools import groupby
from pathlib import Path             # a modern, cross-platform way to work with file paths

import relic_rolls  # multiplayer chest awards the mod logged (beside this file, also in the Lambda bundle)
import shop_balance                # what a whole shop visit's gold says could be afforded
import shop_prices_seed            # what each shop asked for its relics, replayed from the seed


# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------

# Where to write the HTML output by default.
# Path.home() gives the user's home directory (e.g. C:\Users\<you> on Windows),
# so the file lands there instead of inside the package repo.
DEFAULT_OUT = Path.home() / "sts2_viz.html"

# Hex colour codes for each character, used in charts and pivot tables.
# These match the character colour palettes in the game.
CHAR_COLORS = {
    "IRONCLAD":    "#e05c5c",  # red
    "SILENT":      "#5cba7d",  # green
    "DEFECT":      "#5b9bd5",  # blue
    "NECROBINDER": "#b07dd4",  # purple
    "REGENT":      "#e8a930",  # gold
    "FOOL":        "#d8d34a",  # yellow, kept off Regent's orange-gold
}

# Boss encounter IDs grouped by act (0-indexed internally, displayed as Act 1/2/3).
# Encounter groupings for the character detail tables.
# Act 1 has two map variants (Overgrowth / Underdocks) with distinct encounter pools,
# so it is split into two labelled sub-groups. Acts 2 and 3 have a single variant each.
# Each entry is {"label": str, "ids": [encounter_id, ...]}.
ENCOUNTER_GROUPS = [
    # --- Act 1 ---
    {"label": "Act 1: Overgrowth — Elites", "ids": [
        "ENCOUNTER.BYGONE_EFFIGY_ELITE",
        "ENCOUNTER.BYRDONIS_ELITE",
        "ENCOUNTER.PHROG_PARASITE_ELITE",
    ]},
    {"label": "Act 1: Overgrowth — Bosses", "ids": [
        "ENCOUNTER.CEREMONIAL_BEAST_BOSS",
        "ENCOUNTER.THE_KIN_BOSS",
        "ENCOUNTER.VANTOM_BOSS",
    ]},
    {"label": "Act 1: Underdocks — Elites", "ids": [
        "ENCOUNTER.PHANTASMAL_GARDENERS_ELITE",
        "ENCOUNTER.SKULKING_COLONY_ELITE",
        "ENCOUNTER.TERROR_EEL_ELITE",
    ]},
    {"label": "Act 1: Underdocks — Bosses", "ids": [
        "ENCOUNTER.LAGAVULIN_MATRIARCH_BOSS",
        "ENCOUNTER.SOUL_FYSH_BOSS",
        "ENCOUNTER.WATERFALL_GIANT_BOSS",
    ]},
    # --- Act 2 ---
    {"label": "Act 2 — Elites", "ids": [
        "ENCOUNTER.DECIMILLIPEDE_ELITE",
        "ENCOUNTER.ENTOMANCER_ELITE",
        "ENCOUNTER.INFESTED_PRISMS_ELITE",
    ]},
    {"label": "Act 2 — Bosses", "ids": [
        "ENCOUNTER.KAISER_CRAB_BOSS",
        "ENCOUNTER.KNOWLEDGE_DEMON_BOSS",
        "ENCOUNTER.THE_INSATIABLE_BOSS",
    ]},
    # --- Act 3 ---
    {"label": "Act 3 — Elites", "ids": [
        "ENCOUNTER.KNIGHTS_ELITE",
        "ENCOUNTER.MECHA_KNIGHT_ELITE",
        "ENCOUNTER.SOUL_NEXUS_ELITE",
    ]},
    {"label": "Act 3 — Bosses", "ids": [
        "ENCOUNTER.AEONGLASS_BOSS",
        "ENCOUNTER.DOORMAKER_BOSS",
        "ENCOUNTER.QUEEN_BOSS",
        "ENCOUNTER.TEST_SUBJECT_BOSS",
    ]},
]


# ---------------------------------------------------------------------------
# Save file detection
# ---------------------------------------------------------------------------

def find_history_dirs() -> list[Path]:
    """
    Look for STS2 history folders on this machine and return all that exist.

    STS2 stores one folder per Steam account, named by Steam ID (a long number).
    The folder structure is:
        <AppData>/SlayTheSpire2/steam/<steamID>/profile1/saves/history/

    AppData lives in different places depending on the OS:
        Windows : C:\\Users\\<you>\\AppData\\Roaming\\
        Mac     : /Users/<you>/Library/Application Support/
        Linux   : /home/<you>/.local/share/

    Path.home() gives us the user's home directory regardless of OS, so we
    build the path from there.

    Returns a sorted list of Path objects — one per Steam account that has a
    history folder. Returns an empty list if nothing is found.
    """
    system = platform.system()  # "Windows", "Darwin" (Mac), or "Linux"
    home   = Path.home()        # e.g. C:\Users\<you> on Windows

    if system == "Windows":
        base = home / "AppData" / "Roaming" / "SlayTheSpire2" / "steam"
    elif system == "Darwin":  # macOS is called "Darwin" internally
        base = home / "Library" / "Application Support" / "SlayTheSpire2" / "steam"
    else:
        base = home / ".local" / "share" / "SlayTheSpire2" / "steam"

    # If the base folder doesn't exist at all, STS2 probably isn't installed.
    if not base.exists():
        return []

    # Iterate over every subfolder of base (each one is a Steam ID).
    # Only include those that actually have a history folder inside them.
    candidates = sorted(
        p / "profile1" / "saves" / "history"
        for p in base.iterdir()
        if p.is_dir() and (p / "profile1" / "saves" / "history").exists()
    )

    return candidates


def resolve_history_dir() -> Path:
    """
    Find the history folder to use, prompting the user if multiple accounts exist.

    Calls find_history_dirs() and handles the three possible outcomes:
      - Nothing found  → print a helpful error and exit.
      - Exactly one    → use it silently.
      - More than one  → list them and ask the user to pick one.
    """
    candidates = find_history_dirs()

    if not candidates:
        print("Could not find STS2 save data.")
        print("Use --history to specify the path manually. Example:")
        print('  python run.py --history "C:\\Users\\you\\AppData\\Roaming\\SlayTheSpire2\\steam\\<steamID>\\profile1\\saves\\history"')
        sys.exit(1)  # exit with a non-zero code to signal failure

    if len(candidates) == 1:
        # Only one account — no need to ask.
        return candidates[0]

    # Multiple Steam accounts found. Show each one with its Steam ID and run count
    # so the user can identify which account they want.
    print("Multiple Steam accounts found. Which one would you like to use?\n")
    for i, path in enumerate(candidates, start=1):
        steam_id  = path.parts[-4]              # the Steam ID is 4 levels up from history/
        run_count = len(list(path.glob("*.run")))
        print(f"  [{i}] Steam ID {steam_id}  ({run_count} runs)")

    print()
    # Keep asking until the user gives a valid number.
    while True:
        choice = input(f"Enter a number (1–{len(candidates)}): ").strip()
        if choice.isdigit() and 1 <= int(choice) <= len(candidates):
            return candidates[int(choice) - 1]
        print("Please enter a number from the list above.")


# ---------------------------------------------------------------------------
# Argument parsing
# ---------------------------------------------------------------------------

def parse_args():
    """
    Read command-line arguments passed to the script.

    sys.argv is a list of strings. sys.argv[0] is always the script name.
    Everything after it is what the user typed, e.g.:
        python run.py --history "C:\\foo" --out bar.html
    gives sys.argv = ['run.py', '--history', 'C:\\foo', '--out', 'bar.html']

    Returns (history_dir, out_path) where history_dir may be None if the user
    didn't pass --history (we'll auto-detect it later).
    """
    args = sys.argv[1:]  # drop the script name itself

    if "--help" in args or "-h" in args:
        print(__doc__)  # __doc__ is the triple-quoted string at the top of this file
        sys.exit(0)

    # Look for --history followed by a path.
    # list.index() gives the position of the item, so +1 gives the value after it.
    if "--history" in args:
        history_dir = Path(args[args.index("--history") + 1])
    else:
        history_dir = None  # signal to main() that it should auto-detect

    if "--out" in args:
        out_path = Path(args[args.index("--out") + 1])
    else:
        out_path = DEFAULT_OUT

    no_open = "--no-open" in args

    return history_dir, out_path, no_open


# ---------------------------------------------------------------------------
# Parsing .run files
# ---------------------------------------------------------------------------

def strip_prefix(value: str, prefix: str) -> str:
    """
    Remove a leading prefix from a string if it's present.

    STS2 stores identifiers like "CHARACTER.IRONCLAD", "CARD.STRIKE", etc.
    We want just the part after the dot.
    str.removeprefix() is a Python 3.9+ built-in that does exactly this.
    """
    return value.removeprefix(prefix) if value else ""


def fmt_card(card_id: str) -> str:
    """Turn "CARD.TWIN_STRIKE" into "Twin Strike" (human-readable)."""
    return strip_prefix(card_id, "CARD.").replace("_", " ").title()


def fmt_relic(relic_id: str) -> str:
    """Turn "RELIC.BURNING_BLOOD" into "Burning Blood"."""
    return strip_prefix(relic_id, "RELIC.").replace("_", " ").title()


def fmt_encounter(enc_id: str) -> str:
    """Turn "ENCOUNTER.BYRDONIS_ELITE" into "Byrdonis Elite"."""
    return strip_prefix(enc_id, "ENCOUNTER.").replace("_", " ").title()


def local_player_index(data: dict, steam_id: str | None) -> int:
    """
    Index of the uploading player within a run's `players` list.

    A multiplayer run lists every participant in `players`, and every map node
    carries a parallel `player_stats` list whose entries sit at those same
    indexes. The local player is not necessarily index 0 -- the game orders the
    players as it likes (the uploader can be any slot) -- so anything that
    reads per-player state (player_stats, or the local player's deck/relics)
    must find the entry whose `id` matches the uploader's verified Steam ID.

    IDs are compared exactly first, then numerically: some game builds
    serialize the Steam ID as a float64, which rounds the last digit or two
    (76561198012345678 -> 76561198012345680), so a string compare alone would
    miss the uploader in their own multiplayer runs.

    Falls back to 0 for solo runs, runs with no Steam IDs, or an uploader who
    isn't in the run (which keeps single-player output unchanged).
    """
    players = data.get("players") or []
    if not steam_id:
        return 0
    want = str(steam_id)

    # Exact match first: most saves store the Steam ID as an exact integer.
    for i, p in enumerate(players):
        if str(p.get("id", "")) == want:
            return i

    # Some game builds serialize the ID as a float64, which rounds off the last
    # digit or two (76561198012345678 -> 76561198012345680). Match numerically
    # so the uploader is still found in those runs instead of falling back to
    # index 0 and reading a different player's stats.
    try:
        want_num = float(want)
    except (TypeError, ValueError):
        return 0
    for i, p in enumerate(players):
        pid = p.get("id")
        if pid is None or pid == "":
            continue
        try:
            if float(pid) == want_num:
                return i
        except (TypeError, ValueError):
            continue
    return 0


def _card_choice_rows(ps: dict) -> list:
    """[[card id, was picked]] of a node's card_choices rows that name a card."""
    return [[cid, bool(cc.get("was_picked"))] for cc in ps.get("card_choices") or []
            if isinstance(cc, dict) and isinstance(cc.get("card"), dict)
            for cid in [cc["card"].get("id")] if isinstance(cid, str) and cid]


def player_stats_at(node: dict, idx: int) -> dict:
    """The local player's entry in a map node's `player_stats`, by index.

    Falls back to the first entry when the list is shorter than the players
    list (older saves without per-player IDs), so a run always yields stats.
    """
    stats = node.get("player_stats") or [{}]
    ps = stats[idx] if 0 <= idx < len(stats) else stats[0]
    # The site writes these straight into page HTML, and a run file is whatever
    # its uploader sent: anything that isn't a plain number becomes 0 (None for gold).
    clean = dict(ps)
    for key in ("current_hp", "damage_taken", "hp_healed", "max_hp", "gold_gained"):
        if key in clean:
            clean[key] = _plain_number(clean[key])
    if clean.get("current_gold") is not None:
        clean["current_gold"] = _plain_number(clean["current_gold"])
    return clean


def _hp_known(node: dict, idx: int) -> bool:
    """True when the save records this seat's current HP at a node as a real number (False when the seat has no stats there)."""
    stats = node.get("player_stats") or [{}]
    if not 0 <= idx < len(stats):
        return False  # the seat has no stats here: _player_stats falls back to seat 0's, which are not this seat's HP
    ps = stats[idx]
    hp = ps.get("current_hp") if isinstance(ps, dict) else None
    return isinstance(hp, (int, float)) and not isinstance(hp, bool) and hp == hp and abs(hp) != float("inf")


def _plain_number(value):
    """value if it is a real int or float (not bool, nan or inf), else 0."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return 0
    return value if value == value and value not in (float("inf"), float("-inf")) else 0


def _node_type(node: dict, default: str = "") -> str:
    """
    The node's type, with a "?" node whose room turned out to be a shop read as a
    shop: the file keeps map_point_type "unknown" there and puts the real room in
    rooms[].room_type == "shop", with the buys in the same cards_gained /
    relic_choices / potion_choices a shop node has.
    """
    ntype = node.get("map_point_type", default)
    if ntype != "shop" and any(isinstance(r, dict) and r.get("room_type") == "shop" for r in node.get("rooms") or []):
        return "shop"
    return ntype


def _hp_entering(prev_node: dict | None, ps: dict, idx: int):
    """
    The seat's HP on entering a node: its current_hp on the previous node, when
    that node recorded one (max_hp above 0). Otherwise (the first node, or a
    previous node with no record for this seat) it is backed out of this node's
    own stats, current_hp + damage_taken - hp_healed. That sum goes wrong where
    a death or an abandon zeroed the HP, so it is only the fallback.
    """
    stats = (prev_node or {}).get("player_stats") or []
    prev = stats[idx] if 0 <= idx < len(stats) else None
    if isinstance(prev, dict) and _plain_number(prev.get("max_hp")) > 0 and "current_hp" in prev:
        return _plain_number(prev["current_hp"])
    return ps.get("current_hp", 0) + ps.get("damage_taken", 0) - ps.get("hp_healed", 0)


# Choose-a-card screens that write only the cards NOT taken to card_choices; the
# taken one is only in cards_gained (the game's LeadPaperweight, HeftyTablet,
# MassiveScroll, EventModel.SelectCardsToAddToDeckFromGrid and BlitzRunModel).
SCREEN_RELICS = ("RELIC.LEAD_PAPERWEIGHT", "RELIC.HEFTY_TABLET", "RELIC.MASSIVE_SCROLL")
# event -> (the option that opens the screen, how many cards it takes)
SCREEN_EVENTS = {"EVENT.BRAIN_LEECH": ("SHARE_KNOWLEDGE", 1),
                 "EVENT.ROOM_FULL_OF_CHEESE": ("GORGE", 2)}
BLITZ_START_PICKS = 3
# Relics that hand over unnamed cards at the same node: how many.
RANDOM_CARD_RELICS = {"RELIC.ARCANE_SCROLL": 1, "RELIC.SCROLL_BOXES": 3}
CURSE_CARDS = frozenset("CARD." + name for name in (
    "ASCENDERS_BANE", "BAD_LUCK", "CLUMSY", "CURSE_OF_THE_BELL", "DEBT", "DECAY", "DOUBT",
    "ENTHRALLED", "FOLLY", "GREED", "GUILTY", "INJURY", "NORMALITY", "POOR_SLEEP", "REGRET",
    "SHAME", "SPORE_MIND", "WRITHE"))
# Cards relics hand over by name, never offered on the screens above.
HANDED_CARDS = frozenset("CARD." + name for name in (
    "APOTHEOSIS", "APPARITION", "BRIGHTEST_FLAME", "DOWSING", "NEOWS_FURY", "RELAX", "WHISTLE", "WISH"))


def screen_picks(node: dict, ps: dict, *, blitz_start: bool = False, hoarder: bool = False) -> list[str]:
    """
    The cards taken on this node's choose-a-card screens, which card_choices
    leaves out. The screen is identified by its source (the relic or event taken
    here, or Blitz's opening draft) and needs its unpicked cards on record, so a
    card that was merely handed over is never read as a pick. Empty when the
    screen was skipped.
    """
    choices = ps.get("card_choices") or []
    if not any(not c.get("was_picked") for c in choices):
        return []
    relics = [r["choice"] for r in shop_prices_seed.relic_rows(ps) if r.get("was_picked")]
    relics += [rid for rid in (_ancient_relic_id(a) for a in ps.get("ancient_choice") or []
                               if a.get("was_chosen")) if rid not in relics]
    screens = sum(1 for rid in relics if rid in SCREEN_RELICS)
    event_picks = 0
    for room in node.get("rooms") or []:
        option, count = SCREEN_EVENTS.get(room.get("model_id"), ("", 0))
        if option and any(f".options.{option}." in ((e.get("title") or {}).get("key") or "")
                          for e in ps.get("event_choices") or []):
            event_picks = count
    if blitz_start:
        event_picks = BLITZ_START_PICKS
    if not screens and not event_picks:
        return []

    # One entry per card taken: the Hoarder modifier adds every card three times in a row.
    # Without it three equal cards in a row are three cards (Scroll Boxes can hand those over).
    gained = []
    for cid, run_of in groupby(shop_prices_seed._card_ids(ps.get("cards_gained"))):
        size = len(list(run_of))
        gained += [cid] * (size // 3 if hoarder and size % 3 == 0 else size)
    for choice in choices:      # a card reward on the same node records its own pick
        cid = (choice.get("card") or {}).get("id")
        if choice.get("was_picked") and cid in gained:
            gained.remove(cid)
    gained = [cid for cid in gained if cid and cid not in CURSE_CARDS | HANDED_CARDS
              and not cid.startswith(("CARD.STRIKE_", "CARD.DEFEND_"))]
    if event_picks:
        return list(dict.fromkeys(gained))[:event_picks]

    # Relic screens: cards arrive in the order the relics were obtained.
    spare = len(gained) - sum(RANDOM_CARD_RELICS.get(rid, 0) for rid in relics)
    # A copying effect (Bing Bong) puts a second handed-over card into cards_gained, where it
    # looks like a spare one. The record can't say which it is, so a card equal to a handed-over
    # one is never read as the pick, even if that means reporting no pick.
    taken, handed, pos = [], set(), 0
    for rid in relics:
        count = RANDOM_CARD_RELICS.get(rid, 0)
        handed.update(gained[pos:pos + count])
        pos += count
        if rid in SCREEN_RELICS and len(taken) < spare:
            while pos < len(gained) and gained[pos] in handed:
                pos += 1
            if pos < len(gained):
                taken.append(gained[pos])
                pos += 1
    return [cid for cid in taken if cid not in handed]


def extract_fights(data: dict, char: str, asc: int, won: bool, local_idx: int = 0) -> list[dict]:
    """
    Walk map_point_history and emit one record per elite or boss node.

    Pre-fight state is recovered from the node's own player_stats:
        hp_before   = current_hp on the previous node, else (first node, or no
                      record there) current_hp + damage_taken - hp_healed
                      (see _hp_entering)
        cards_before = cards in the final deck whose floor_added_to_deck
                      is at most the fight's 0-based node index (the added
                      floor is 1-based, so that is every earlier node;
                      counted sequentially across all acts), plus cards lost
                      later (removed or transformed, from extract_deck_history's
                      cardsLost) that were added by then and lost at or after
                      this node
        strikes_before / defends_before = the same, for Strike / Defend cards
        relics_before = relics in the final list added on an earlier node, plus
                        relics removed later (extract_deck_history's relicsLost)
                        that were added by then; one with no recorded gain
                        (a starter relic) counts from the start
        potions_before = potions picked up minus those used or discarded (matched
                         by id), counting only events before this fight's floor

    A fight is won iff hp_after > 0 — the player survived this specific
    node. killed_by_encounter is NOT used: the player may die to a later
    encounter in the same run.
    """
    mph      = data.get("map_point_history", [])
    players  = data.get("players") or [{}]
    player   = players[local_idx] if 0 <= local_idx < len(players) else players[0]
    deck     = player.get("deck",   [])
    relics   = player.get("relics", [])
    killed   = data.get("killed_by_encounter", "")
    # Cards and relics held at a fight but gone by the end. Lost floors are the
    # timeline floor + 1, so one lost at node index i has lost == i + 1 and was
    # still held entering node index f when lost > f.
    history = extract_deck_history(data, player, local_idx)

    # Potions held after each floor, by id: +1 per potion_choices picked, -1 per
    # potion_used or potion_discarded entry. A few saves use a potion they never
    # recorded gaining; that use takes nothing from the potions on record.
    timeline_potions: list[int] = []  # one entry per floor
    held_potions: Counter = Counter()
    for act in mph:
        if not isinstance(act, list):
            continue
        for node in act:
            ps = player_stats_at(node, local_idx)
            held_potions.update(str(pc.get("choice")) for pc in ps.get("potion_choices", []) if pc.get("was_picked"))
            held_potions -= Counter(map(str, (ps.get("potion_used") or []) + (ps.get("potion_discarded") or [])))
            timeline_potions.append(sum(held_potions.values()))

    fights = []
    floor_idx = 0
    prev = None     # the node before this one, across acts
    for act in mph:
        if not isinstance(act, list):
            continue
        for node in act:
            ntype = node.get("map_point_type")
            before, prev = prev, node
            if ntype not in ("elite", "boss"):
                floor_idx += 1
                continue

            rooms = node.get("rooms", [])
            enc_id = rooms[0].get("model_id", "") if rooms else ""
            ps     = player_stats_at(node, local_idx)

            hp_after  = ps.get("current_hp",    0)
            dmg       = ps.get("damage_taken",  0)
            max_hp    = ps.get("max_hp",         0)
            hp_before = _hp_entering(before, ps, local_idx)

            # Cards and relics owned entering this fight.
            # Cards held entering this fight: final-deck cards added on an earlier node
            # (added floors are 1-based, so added <= floor_idx), plus cards lost later
            # (removed or transformed) that were added by then and lost at or after this
            # node (lost floor is also 1-based, so lost > floor_idx).
            held = [(c.get("id"), c.get("floor_added_to_deck", 9999)) for c in deck if c.get("id")]
            held += [(cid, added) for cid, added, lost, *_ in history["cardsLost"] if lost > floor_idx]
            held_ids = [cid for cid, added in held if added <= floor_idx]
            cards_before   = len(held_ids)
            strikes_before = sum(1 for cid in held_ids if cid.startswith("CARD.STRIKE_"))
            defends_before = sum(1 for cid in held_ids if cid.startswith("CARD.DEFEND_"))
            relic_floors   = [r.get("floor_added_to_deck", 9999) for r in relics if r.get("id")]
            relic_floors  += [added for _, added, lost in history["relicsLost"] if lost > floor_idx]
            relics_before  = sum(1 for added in relic_floors if added <= floor_idx)

            # Potions held entering this floor = cumulative after the *previous* floor.
            potions_before = timeline_potions[floor_idx - 1] if floor_idx > 0 else 0

            # A fight is won if the player survived it (hp_after > 0).
            # Using hp_after directly is more reliable than cross-referencing
            # killed_by_encounter, which can be a later encounter in the same run.
            fight_won = hp_after > 0

            fights.append({
                "enc":     enc_id,           # e.g. "ENCOUNTER.BYRDONIS_ELITE"
                "type":    ntype,            # "elite" or "boss"
                "char":    char,
                "asc":     asc,
                "won":     fight_won,
                "hp":      hp_before,        # HP entering the fight
                "maxHp":   max_hp,           # max HP at the time
                "cards":   cards_before,
                "relics":  relics_before,
                "potions": potions_before,
                "strikes": strikes_before,
                "defends": defends_before,
                "dmg":     dmg,              # damage taken during the fight
                "turns":   rooms[0].get("turns_taken", 0) if rooms else 0,
            })

            floor_idx += 1

    return fights


def extract_timeline(data: dict, local_idx: int = 0, *, strict_seat: bool = False,
                     splits: dict | None = None, shop_cards: bool = True,
                     logged: dict | None = None) -> list[dict]:
    """
    Walk map_point_history and emit one record per node visited.
    Used by the Run Detail page to show a per-floor event timeline.
    `local_idx` selects the uploading player's stats in a multiplayer run.
    hpBefore is the HP the previous floor ended on (_hp_entering), and
    cardsRewarded includes cards taken on choose-a-card screens (screen_picks).
    At a shop, cardsBought holds one card per purchase and cardsRewarded the reward
    screens' picks and the cards handed over (splits, _shop_splits' result).
    A caller that reads no shop card field passes shop_cards=False, which skips the split (and its
    shop replay); cardsBought, cardsRewarded and cardsSkipped at shops then mean nothing.
    Where the mod logged a shop visit (logged, shop_balance.logged_visits' visits, read here when not
    given), the log says what was bought and what was left.
    """
    mph = data.get("map_point_history", [])
    nodes = []
    floor_idx = 0
    prev = None     # the node before this one, across acts
    blitz = data.get("game_mode") == "blitz"
    hoarder = "MODIFIER.HOARDER" in _run_modifiers(data)
    if logged is None:
        logged = shop_balance.logged_visits(data, local_idx)[0] if shop_cards else {}
    if splits is None:
        splits = _shop_splits(data, local_idx, logged=logged) if shop_cards else {}
    held: set = set()     # relics obtained at an earlier node and not removed since
    last_floor = sum(len(act) for act in mph if isinstance(act, list)) - 1
    for act_idx, act in enumerate(mph):
        if not isinstance(act, list):
            continue
        act_num = act_idx + 1
        for node in act:
            before, prev = prev, node
            ntype = _node_type(node, "unknown")
            rooms = node.get("rooms", [])
            enc_id = rooms[0].get("model_id", "") if rooms else ""
            # An event's fight is a second room behind the event's own. `enc` stays the
            # event, which is what the map shows; `fight` is added only for these.
            fight  = next((r for r in rooms if r.get("monster_ids")), rooms[0] if rooms else {})
            turns  = fight.get("turns_taken", 0)
            stats = node.get("player_stats") or []
            if strict_seat and (len(stats) <= local_idx or not isinstance(stats[local_idx], dict)):
                nodes.append({"act": act_num, "floor": floor_idx, "type": ntype,
                              "enc": enc_id, "turns": turns, "hpKnown": False,
                              **({"fight": fight["model_id"]}
                              if fight.get("model_id", enc_id) != enc_id else {})})
                floor_idx += 1
                continue
            ps = player_stats_at(node, local_idx)
            hp_known = _hp_known(node, local_idx)

            hp_after = ps.get("current_hp",   0)
            dmg      = ps.get("damage_taken", 0)
            healed   = ps.get("hp_healed",    0)
            max_hp   = ps.get("max_hp",       0)
            hp_before = _hp_entering(before, ps, local_idx)

            gold = ps.get("current_gold", None)

            # At a shop the split says what was bought (the shelf in card_choices is listed
            # unpicked) and what was handed over. Elsewhere, and at a Blitz shop, rewards come from
            # card_choices.was_picked and keep every pick -- a shop visit or a reward can yield
            # more than one card.
            cards_bought   = []
            cards_rewarded = []
            cards_skipped  = []
            split = splits.get(floor_idx) if ntype == "shop" else None
            bought = {}
            if ntype == "shop" and split is None and shop_cards:
                for cid in shop_prices_seed._card_ids(ps.get("cards_gained")):
                    cards_bought.append(cid)
                    bought[cid] = bought.get(cid, 0) + 1
            entries = _card_choice_rows(ps)
            if split is not None:
                cards_bought = list(split["bought"])
                cards_rewarded = [c for c, p in split["rewards"] if p] + split["granted"]
                sold = Counter(split.get("listed") or ())    # a proven purchase's shelf copy was not skipped
                cards_skipped = []
                for cid, p in entries:
                    if p:
                        continue
                    if sold[cid]:
                        sold[cid] -= 1
                    else:
                        cards_skipped.append(cid)
            else:
                claimed = [False] * len(entries)
                for k, e in enumerate(entries):         # flagged picks claim first
                    if e[1] and bought.get(e[0]):
                        bought[e[0]] -= 1
                        claimed[k] = True
                for k, e in enumerate(entries):
                    if e[1]:
                        if ntype == "shop":
                            if not claimed[k]:          # flagged but not in cards_gained
                                cards_bought.append(e[0])
                        else:
                            cards_rewarded.append(e[0])
                    elif ntype == "shop" and bought.get(e[0]):
                        bought[e[0]] -= 1               # unmarked shelf entry that was bought
                    else:
                        cards_skipped.append(e[0])
                cards_rewarded += screen_picks(node, ps, blitz_start=blitz and floor_idx == 0, hoarder=hoarder)
            card_picked = cards_rewarded[0] if cards_rewarded else (cards_bought[0] if cards_bought else None)

            visit = logged.get(floor_idx) if ntype == "shop" else None
            listed_potions = _listed_buys(data, ps, "bought_potions") if ntype == "shop" else None
            listed_relics = _listed_buys(data, ps, "bought_relics") if ntype == "shop" else None
            cauldron = None
            if visit is not None:
                listed_potions, listed_relics = Counter(visit.potions), Counter(visit.relics)
            elif ntype == "shop" and (cauldron := _cauldron_potions(data, ps)) is not None:
                listed_potions = Counter(cauldron[0])

            def paid_for(listed, item):
                """Whether a picked item of a shop node is one of its purchases (each listed one counts once)."""
                if listed is None:
                    return True
                if not isinstance(item, str):
                    return False
                listed[item] -= 1
                return listed[item] >= 0

            relics_bought   = []
            relics_rewarded = []
            relics_for_sale = []
            for rc in shop_prices_seed.relic_rows(ps):
                rid = rc["choice"]
                if rc.get("was_picked"):
                    (relics_bought if ntype == "shop" and paid_for(listed_relics, rid) else relics_rewarded).append(rid)
                else:
                    relics_for_sale.append(rid)
            relic_picked = relics_rewarded[0] if relics_rewarded else (relics_bought[0] if relics_bought else None)

            # potion_choices.was_picked fires for every potion obtained: a purchase, one a relic hands over in
            # the shop (Cauldron), and at
            # fight/treasure/event nodes (a reward pickup) — keep these separate so
            # run-level totals don't mislabel reward potions as "bought".
            potions_bought    = []
            potions_for_sale  = []
            potions_rewarded  = []
            potions_untold    = []
            for pc in ps.get("potion_choices", []):
                pid = pc.get("choice")
                if not isinstance(pid, str) or not pid:
                    continue
                if pc.get("was_picked"):
                    if ntype == "shop" and paid_for(listed_potions, pid):
                        potions_bought.append(pid)
                    elif cauldron is None or cauldron[1]:
                        potions_rewarded.append(pid)
                    else:                                     # bought or given, which is not told
                        potions_untold.append(pid)
                elif ntype == "shop":
                    potions_for_sale.append(pid)
            if visit is not None:
                # The shelf is the end of the unpicked list; a declined reward offer comes before it.
                on_shelf, kept = Counter(visit.potions_left), []
                for pid in reversed(potions_for_sale):
                    if on_shelf[pid]:
                        on_shelf[pid] -= 1
                        kept.append(pid)
                potions_for_sale = kept[::-1]
            elif ntype == "shop":
                declined_potions, declined_relics = _shop_declined(data, ps, held, last=floor_idx == last_floor)
                del potions_for_sale[:declined_potions]
                if declined_relics:
                    relics_for_sale = []
            held.update(rc["choice"] for rc in shop_prices_seed.relic_rows(ps) if rc.get("was_picked"))
            held.difference_update(_ids(ps.get("relics_removed")))

            rest_choices = ps.get("rest_site_choices", [])
            rest_choice = rest_choices[0] if rest_choices else None

            upgraded_cards = ps.get("upgraded_cards", [])
            cards_removed  = [c.get("id", "") for c in ps.get("cards_removed", []) if c.get("id")]
            gold_gained    = ps.get("gold_gained", 0)

            nodes.append({
                "act":            act_num,
                "floor":          floor_idx,
                "type":           ntype,
                "enc":            enc_id,
                "hpBefore":       hp_before,
                "hpAfter":        hp_after,
                # False when the save has no HP for this seat here: hpAfter above is then
                # a 0 filled in by the parser, not a recorded 0 (records before v17 lack this key).
                "hpKnown":        hp_known,
                "maxHp":          max_hp,
                "dmg":            dmg,
                "healed":         healed,
                "gold":           gold,
                "cardPicked":     card_picked,
                "cardsSkipped":   cards_skipped,
                "cardsBought":    cards_bought,
                "cardsRewarded":  cards_rewarded,
                "relicPicked":    relic_picked,
                "relicsForSale":  relics_for_sale,
                "relicsBought":   relics_bought,
                "relicsRewarded": relics_rewarded,
                "potionsBought":   potions_bought,
                "potionsForSale":  potions_for_sale,
                "potionsRewarded": potions_rewarded,
                "restChoice":     rest_choice,
                "upgradedCards":  upgraded_cards,
                "cardsRemoved":   cards_removed,
                "goldGained":     gold_gained,
                "turns":          turns,
            })
            if potions_untold:
                nodes[-1]["potionsUntold"] = potions_untold
            if fight.get("model_id", enc_id) != enc_id:
                nodes[-1]["fight"] = fight["model_id"]
            if strict_seat:
                for key, field in (("hpAfter", "current_hp"), ("maxHp", "max_hp"),
                                   ("dmg", "damage_taken"), ("healed", "hp_healed")):
                    if field not in ps:
                        nodes[-1].pop(key)
                if not all(key in ps for key in ("current_hp", "damage_taken", "hp_healed")):
                    nodes[-1].pop("hpBefore")
            floor_idx += 1
    return nodes


def extract_deck_history(data: dict, player: dict, local_idx: int = 0) -> dict:
    """
    When each card and relic entered and left the deck, so the Run Detail page
    can show what the deck held at every floor.

    Every saved card records `floor_added_to_deck` -- the final deck's cards,
    and also the copies listed in a node's `cards_removed` and the originals in
    `cards_transformed`. So the deck after floor F is every one of those whose
    added floor is <= F and that was not removed by F. Floors are 1-based, the
    same numbering as the timeline's "F{floor + 1}" labels.

    Relics: the final ones carry `floor_added_to_deck` too, but `relics_removed`
    lists bare ids. A removed relic dates from the last node that picked it
    (relic_choices.was_picked), else floor 1 -- a starter relic swapped away at
    an ancient, the only kind seen without a pick.

    The add floors are lists parallel to finalDeck / finalRelics rather than a
    field on each entry, so those keep their shape. A lost entry is
    [id, added, removed], with the Tinker Time roll as a fourth item on a card
    that has one (_card_roll).
    """
    cards_lost:  list[list] = []
    relics_lost: list[list] = []
    picked_at: dict[str, int] = {}
    floor = 0
    for act in data.get("map_point_history", []):
        if not isinstance(act, list):
            continue
        for node in act:
            floor += 1
            ps = player_stats_at(node, local_idx)
            for rc in shop_prices_seed.relic_rows(ps):
                if rc.get("was_picked"):
                    picked_at[rc["choice"]] = floor
            lost = list(ps.get("cards_removed", []))
            lost += [t.get("original_card") or {} for t in ps.get("cards_transformed", [])]
            for c in lost:
                if c.get("id"):
                    roll = _card_roll(c)
                    cards_lost.append([c["id"], c.get("floor_added_to_deck", 1), floor] + ([roll] if roll else []))
            for rid in ps.get("relics_removed", []):
                if isinstance(rid, str) and rid:
                    relics_lost.append([rid, picked_at.pop(rid, 1), floor])
    return {
        "deckAdded":   [c.get("floor_added_to_deck", 1) for c in player.get("deck", []) if c.get("id")],
        "relicsAdded": [r.get("floor_added_to_deck", 1) for r in player.get("relics", []) if r.get("id")],
        "cardsLost":   cards_lost,
        "relicsLost":  relics_lost,
    }


def parse_run(path: Path) -> dict:
    """
    Parse a single .run file and return a flat dictionary of stats we care about.

    Each .run file is a JSON object saved by the game after a run ends.
    The filename is the Unix timestamp (seconds since 1970-01-01) of when the
    run started, which we use as a sortable unique ID.

    Key fields in the JSON:
        players         — list of players; length > 1 means a multiplayer run
        start_time      — Unix timestamp (also encoded in the filename)
        ascension       — ascension level (0 = no ascension); required, an int
        win             — true/false
        game_mode       — "standard", "daily", "blitz", "dread" or "custom" (a custom run lists
                          its rule changes under "modifiers")
        run_time        — total run duration in seconds
        map_point_history — list of acts, each containing the nodes visited;
                            counting nodes gives a proxy for floors reached
        killed_by_encounter — what killed the player (empty string if they won)
    """
    with path.open(encoding="utf-8") as f:
        data = json.load(f)  # parse the JSON text into a Python dict

    # The Steam ID is embedded in the save path
    # (.../steam/<steamID>/profile1/saves/history/<file>.run, or .../<steamID>/modded/profile1/...
    # when the mod is on), so take the part after "steam" rather than counting from the file.
    parts = path.parts
    steam_id = parts[parts.index("steam") + 1] if "steam" in parts[:-1] else (parts[-5] if len(parts) >= 5 else None)
    return parse_run_data(data, steam_id=steam_id, fallback_ts=int(path.stem))


# Bump when a change here alters what parse_run_data returns for runs already
# uploaded. Profiles record the version that built them, so the ones built by
# an older parser can be found and rebuilt from their raw uploads
# (tools/rebuild_profiles.py).
#
# v2: multiplayer runs read the uploading player's own player_stats (matched by
# Steam ID) instead of always index 0, which misattributed another player's
# card/relic picks, shop purchases, HP, gold, rest choices and fight stats.
# v3: shop card purchases come from cards_gained (cards the deck actually
# gained at that node); card_choices.was_picked stays false for the shop shelf,
# so buys were nearly all missing from cardsOffered and the Run Detail timeline.
# v4: deck entries carry what the save records about the individual card --
# `props` (the Tinker Time roll Mad Science displays as its type, portrait and
# whole description, plus the accumulated values TheScythe, GeneticAlgorithm,
# Guilty, Dowsing and SpoilsMap show) and `enchantment` ({id, amount}, the tab
# the game draws on an enchanted card). Without these a deck cannot say what its
# Mad Science is, so it fell back to the canonical model: type None and "??????".
# v5: deckAdded / relicsAdded / cardsLost / relicsLost (extract_deck_history),
# when each card and relic entered and left, for Run Detail's deck-by-floor charts.
# v6: timeline nodes name the `fight` behind an event, and `turns` is that fight's,
# so a fight an event started reads against the winners of the same fight.
# v8: an ancient's whole offer (ancient_choice) is tallied, not just the pick, so the
# turned-down relics count as offered and skipped (Relics page: Win % skipped).
# v9: relics a node only handed over carry "granted" (a pick with no recorded offer).
# v10: choices are read from how the game records them: an ancient's whole offer plus
# the starter upgrade of a Touch of Orobas pick (Black Blood...), the relic an event
# option hands over (Sword of Stone, the Byrdonis egg that hatches into Byrdpip) is
# offered on every visit and picked when that option was taken, and the Sea Glass
# variants read as Sea Glass rather than as a relic named for a character.
# v11: each event visit the player chose in is kept as "events" (the option taken and
# what the node recorded it handing over). The Byrdonis Nest no longer offers Byrdpip:
# its options are the egg card and +7 max HP, and the relic only exists once the egg
# hatches at a rest site, so it is counted there, as a pick.
# v14: keep the ordered event choice history, including follow-up decisions.
# v15: retain cards handed out directly by events for seed searches.
# v16: a fight's `measured` row gains turnPeakBySlot and cardsGivenBySlot
# (infra/lambda/ingest/measured.py), so older profiles are rebuilt to carry them.
# v17: each run carries `end` ({abandoned, room_type, room_id, killed_by_encounter,
# killed_by_event}, null where the save lacks a value) and each timeline node `hpKnown`
# (false when the seat's HP is missing, not a recorded 0). A history without an integer
# `ascension` is rejected (RunRejected) instead of read as ascension 0.
# v18: a "?" node whose room is a shop (rooms[].room_type "shop", map_point_type "unknown")
# is read as a shop: its type is "shop" and its buys count (cardsBought, relicsBought,
# potionsBought, the cardsOffered tally) like any shop's.
# v19: Touch of Orobas' starter upgrade (Black Blood...) is a relic the pick hands over, as a
# Capsule's contents are: "granted" when Touch is picked, no row at all when it is not. Before,
# it was tallied as an offered relic of its own, picked or skipped with Touch. `ancientScreens`
# (an ancient's own offer list) is kept on each run for the run database.
# v20: the mod's help log is kept whole (run.help): every entry kind (ancient screens too), the grid and
# shop "values", each call's path/model_pick/model_bars/barred/rule/trigger, a map's hp/band/eliteChecks and
# every other field the mod writes (HelpLog.cs); see _help_used. Stored runs are re-read from the raw uploads.
# v21: the installed game version is read from the run's top-level "installed_game_version", where the mod
# writes it (the nested slay_my_stats_mod copy stays as a fallback); stored runs are re-read from the raw uploads.
# v22: a run is never held for its game build and carries "versionStatus" (confirmed or unverified, set at
# ingest); runs once held only for their build are re-read from the raw uploads and published.
# v22 affects only: profiles whose raw uploads hold runs once held just for their build (a build with no snapshot);
# every other run parses the same, apart from the new versionStatus label.
# v23: the bot-pick log. A call may be {src: "bot" | "ours", pick, ours, bot, ...} with no bars: it is kept as "call" on a
# card / shop / grid entry (it used to land in callRaw for want of bars); every call with a src gets "followedCall" (the
# taken item is the shown pick; Skip counts) on every kind, and the new kinds (event, map_pick, rest, reward, treasure) are
# kept whole like "ancient". "slay_my_stats_mod"."bot_health" is kept as the run's "botHealth".
# v23 affects only: mod uploads whose help log holds a "src"; every other run parses the same.
# v24: a shop entry with a shown call (src) keeps every purchase as "modTaken" (cards, relics, potions, "CARD_REMOVAL") and its
# "followedCall" is judged against them (a call of -1 is the removal / relic / potion the bot's id names, else leaving);
# the new kind "card_select" is kept whole and judged (-1 there is "nothing marked": no verdict).
# v24 affects only: mod uploads whose help log holds a "src"; every other run parses the same.
# v25: a merged shop visit's "taken" is the mod's own lists when the run file lists that shop's cards (no guess from the stock
# shrinking), and a card or grid screen whose "taken" is empty has no "followed" / "followedCall"; the invariant log line names the run.
# v25 affects only: mod uploads with a help log; every other run parses the same.
# v26: a run whose mod logged every draft screen when it opened (an explicit "asked" true/false on its card / shop / grid entries)
# carries "helpEvery": true; an older mod's run, which logged only the screens the player clicked and sent no "asked", does not,
# since there the stored asked: true is a default, not a click. The Overview's drafting-help chart counts flagged runs only.
# v26 affects only: mod uploads with a help log; every other run parses the same.
# v27: a help entry's "clicks" (the mod's count of suggestion-button clicks on that screen) is kept when it is a whole number
# from 0 to MAX_HELP_CLICKS, and dropped otherwise (it was copied as sent before). Old runs carry no "clicks": they parse the same.
# v27 affects only: mod uploads whose help log holds "clicks"; every other run parses the same.
# v28: "slay_my_stats_mod"."logHealth" (the mod's account of its own event log: hook failures, fights left open) is kept,
# sanitized, as the run's "logHealth"; the handler withholds the measured rows of fights whose log was cut off and records
# why in "logCut" (the run page notes where the turn stats stop). An older stored run is re-read from its raw upload.
# v28 affects only: mod uploads whose run line holds "logHealth" (mod v0.0.19 on); every other run parses the same. A cut-off log
# of an older mod is reached by the log-reading bump (handler.DERIVATION_VERSION 4), not by this one.
# v29: a shop visit is every shop entry of a floor: each one asked on is its own row, the others are folded into the
# nearest asked row, and a visit never asked on is one row (_merge_shop_repeats).
# v29 affects only: mod uploads whose help log holds a "shop"; every other run parses the same.
# v30: HP entering a floor is what the previous floor ended on, cards taken on choose-a-card screens count as picked, and a
# fight's potions_before and relics_before drop discarded potions and count relics removed later.
# v30 affects: any run, from any upload type.
# v31 was never shipped; tools/rebuild_scope.py lists it only so the range from 30 has no hole. The next parser
# change takes 33 with its own entry.
# v32: turn records name the player's own turn and count only usable energy, and the energy gained per fight
# leaves out gains outside a turn (infra/lambda/ingest/records.py, measured.py).
# v32 affects: any run with a mod log.
# v33: turns a player took back are left out of a solo run's per-fight figures and records (tools/power_curve/kept.py).
# v33 affects: a run whose mod log holds an undo.
# v34: relicsOffered says which relics were chosen. A shelf relic the player could not afford is "void": "gold", one
# they may or may not have been able to afford is "void": "price_unknown" (shop_prices_seed.py replays the price), a
# multiplayer chest vote for a relic the player did not get is "void": "vote" (from the mod's help log, which keeps the
# first click only, so a lost roll and a changed vote cannot be told apart), a relic obtained with no recorded
# choice is "granted", and more events' fixed relics are offered (EVENT_RELIC_OPTIONS). See _node_relics.
# v34 affects: any run, from any upload type (shop, event and chest rows).
# v35: cardsOffered counts only real choices at a shop. A shelf card the player could not afford is "void": "gold",
# one they may or may not have been able to afford is "void": "price_unknown" (card_shop.json, shop_prices_seed.py),
# a reward screen's row there is "reward" (offered, never bought), and a copy or a card handed over for nothing is
# in eventCardsGained, not cardsOffered or the timeline's cardsBought. See shop_prices_seed.card_shelf.
# v35 affects: any run with a shop, from any upload type.
# v36: records.damageInTurn counts pet hits and damage with no dealer (Poison, Doom, Demise, Haunt, Strangle,
# Judgement) and carries "parts", and records.overkillTotal counts pet overkill (infra/lambda/ingest/records.py).
# v36 affects: a run with a mod log.
# v37: in multiplayer the Poison that Concoct adds is credited to who played Concoct, not to the attacking ally,
# where the log proves it was Concoct's (tools/power_curve/fight_hp.py owners()).
# v37 affects: a multiplayer run whose mod log holds Concoct's power.
# v38: a floor the log holds more finished fights for than the run file does is read from the fight
# whose turn count is the file's turns_taken; where that cannot decide, the floor gets no row.
# v38 affects: a run whose mod log holds two finished fights of one encounter for one floor.
# Also v38: an unproven floor sets no logCut (later floors still have rows), and a multiplayer shop purchase a run file
# books as a pick with gold_lost is bought when the gold covers it (shop_prices_seed.lost_gold_buys).
# Affects: any multiplayer run with a shop, from any upload type.
# Also v38: that gold must cover potions taken too, a floor's turns are the file writer's seat's, an open last
# fight and a recorder error count against a two-fight floor, and run records leave out attempts no floor took.
# v39: a shop in a multiplayer run before v0.107.1 is replayed with the uploader's account ID (a website upload rounds
# the ID in the file), and what is left on a shelf counts the gold left as held.
# A shelf card or relic the bounds leave "price_unknown" is also judged from the whole visit, every order its
# purchases could have been made in (shop_balance.py).
# A potion or relic obtained at a shop in a solo run counts as bought only when bought_potions / bought_relics lists
# it; otherwise it was given. A multiplayer node is read the same way for each of the two lists it has; with a list
# absent there, everything obtained of that kind reads as bought (_listed_buys).
# A multiplayer shop that got a Cauldron and lists no bought_potions counts no potion as bought that the run file
# does not prove (_cauldron_potions); a potion proven neither bought nor given is in the floor's potionsUntold.
# A potion a solo shop's Cauldron offered and the player declined, or a Blitz shop's declined reward potion or
# relic, is not listed as for sale there (_shop_declined).
# A shop visit the mod logged ("slay_my_stats_mod"."shops") is read from the log where it agrees with the run
# file (shop_balance.logged_visits), and "shopLog" counts the visits used and not used.
# Also v39: two finished fights for one floor with the file's turns_taken are told apart by the HP the player
# went in with, and ones that agree in every figure are no doubt (derive_telemetry.unproven_fights).
# v39 affects: a run with a shop, or a log with two finished fights for one floor.
# v40: a fight whose undone turns can't be settled publishes only the figures every version of it agrees on, or no
# row (its floor listed in "logUnsettled"), and a row whose log misses damage the run file counts has no "arrived"
# (infra/lambda/ingest/measured.py). v40 affects: a run with a mod log.
# v41: the Tinker Time roll (Mad Science's type and rider) is also kept on cardsLost entries, as a fourth
# item, and on teammates' finalDeck cards, so the deck-by-type chart can read it there.
PARSER_VERSION = 41

# What the ancient's pick upgrades the starter relic into (Touch of Orobas).
TOUCH_UPGRADES = {
    "IRONCLAD": "RELIC.BLACK_BLOOD", "SILENT": "RELIC.RING_OF_THE_DRAKE",
    "DEFECT": "RELIC.INFUSED_CORE", "REGENT": "RELIC.DIVINE_DESTINY",
    "NECROBINDER": "RELIC.PHYLACTERY_UNBOUND", "FOOL": "RELIC.STORYTELLER",
}

# Events whose options hand out a fixed relic, read from each event's code
# (Models/Events). event_choices records only the options taken, so the ones a
# visit passed over have to come from here. { event: { option: relic } }; two
# options may hand out one relic. Gold gates are in EVENT_OPTION_GOLD, the options
# only some visits reach in _event_relics. Left out: random relics (Trash Heap,
# Ranwid, Relic Trader, Wongo's Bargain Bin and Featured Item...), which are
# granted, because what was turned down is not on record.
EVENT_RELIC_OPTIONS = {
    "EVENT.SUNKEN_STATUE": {"GRAB_SWORD": "RELIC.SWORD_OF_STONE"},
    "EVENT.DROWNING_BEACON": {"CLIMB": "RELIC.FRESNEL_LENS"},
    "EVENT.GRAVE_OF_THE_FORGOTTEN": {"ACCEPT": "RELIC.FORGOTTEN_SOUL"},
    "EVENT.LOST_WISP": {"CLAIM": "RELIC.LOST_WISP"},
    "EVENT.ROOM_FULL_OF_CHEESE": {"SEARCH": "RELIC.CHOSEN_CHEESE"},
    "EVENT.HUNGRY_FOR_MUSHROOMS": {"BIG_MUSHROOM": "RELIC.BIG_MUSHROOM",
                                   "FRAGRANT_MUSHROOM": "RELIC.FRAGRANT_MUSHROOM"},
    "EVENT.TEA_MASTER": {"BONE_TEA": "RELIC.BONE_TEA", "EMBER_TEA": "RELIC.EMBER_TEA",
                         "TEA_OF_DISCOURTESY": "RELIC.TEA_OF_DISCOURTESY"},
    "EVENT.ROUND_TEA_PARTY": {"ENJOY_TEA": "RELIC.ROYAL_POISON"},
    "EVENT.COLOSSAL_FLOWER": {"POLLINOUS_CORE": "RELIC.POLLINOUS_CORE"},
    "EVENT.WELCOME_TO_WONGOS": {"MYSTERY_BOX": "RELIC.WONGOS_MYSTERY_TICKET"},
    "EVENT.WUPPY_IN_TROUBLE": {"HELP_IMMEDIATELY": "RELIC.WUPPY", "BE_CAUTIOUS": "RELIC.WUPPY"},
    "EVENT.SHRINE_OF_THE_WARLORD": {"TAKE_WINGS": "RELIC.MIGHTY_WINGS"},
    "EVENT.THERMAE_NONUPEIPE": {"THERMAL_BATHS": "RELIC.BATH_TOWEL", "PRIVATE_OASIS": "RELIC.BATH_ROBES"},
    "EVENT.WAR_HISTORIAN_REPY": {"UNLOCK_CAGE": "RELIC.HISTORY_COURSE"},
    # Examine lays out all three dolls (their options are named by the doll, see _event_relics).
    "EVENT.DOLL_ROOM": {d: f"RELIC.{d}" for d in ("DAUGHTER_OF_THE_WIND", "MR_STRUGGLES", "BING_BONG")},
    # Not the Byrdonis Nest: TAKE hands over the Byrdonis Egg card and EAT +7 max HP.
    # Byrdpip only exists after the egg hatches at a rest site, so it is not an offer here.
}
# The gold an option needs; with less the game shows it locked, so nothing was offered.
EVENT_OPTION_GOLD = {("EVENT.TEA_MASTER", "BONE_TEA"): 50, ("EVENT.TEA_MASTER", "EMBER_TEA"): 150,
                     ("EVENT.WELCOME_TO_WONGOS", "MYSTERY_BOX"): 300}

# The relic list prices (tools/derive_relic_prices.py), shipped beside run.py in the ingest Lambda.
_RELIC_PRICES_FILE = Path(__file__).parent / "relic_prices.json"
_relic_prices_cache: dict = {}


def _relic_prices() -> dict:
    """relic_prices.json, read once. A missing or broken file raises: a guessed price would
    quietly turn affordable relics into unaffordable ones."""
    if not _relic_prices_cache:
        _relic_prices_cache.update(json.loads(_RELIC_PRICES_FILE.read_text(encoding="utf-8")))
    return _relic_prices_cache


# What each card a shop sells is (tools/derive_card_shop.py), shipped beside run.py in the ingest Lambda.
_CARD_SHOP_FILE = Path(__file__).parent / "card_shop.json"
_card_shop_cache: dict = {}


def _card_shop() -> dict:
    """card_shop.json, read once. A missing or broken file raises, as for the relic prices."""
    if not _card_shop_cache:
        _card_shop_cache.update(json.loads(_CARD_SHOP_FILE.read_text(encoding="utf-8")))
    return _card_shop_cache


def _card_info(build):
    """card -> (rarity, type or "Colourless") as a game build had it, () for a game card a shop does not sell,
    None for one the game data lacks (another mod's)."""
    version = shop_prices_seed.version_of(build)

    def info(card):
        table = _card_shop()
        now = table["cards"].get(card)
        if now is None:
            return () if card in table["unsold"] else None
        out = list(now)
        if version:    # oldest boundary first: the first one above the run's version that names the field wins
            for at, key in enumerate(("rarity", "type")):
                if at == 1 and out[1] == shop_prices_seed.COLOURLESS:
                    continue
                for old in table["earlier"].get(card, ()):
                    if key in old and version < shop_prices_seed.version_of(old["before"]):
                        out[at] = old[key]
                        break
        return tuple(out)

    return info


def _walk_shops(data: dict, local_idx: int, steam_id: str | None = None) -> tuple:
    build = data.get("build_id")
    return shop_prices_seed.walk_shops(data, local_idx, lambda rid: relic_shop_rarity(rid, build), steam_id)


_MOD_ID = re.compile(r'"(?:CARD|RELIC|POTION)\.[A-Z0-9_]+-')


def _shop_splits(data: dict, local_idx: int, walk: tuple | None = None, logged: dict | None = None) -> dict:
    """{node index: shop_prices_seed.card_shelf} for the player's shop visits, {} for a Blitz run (its shop
    sells no card shelf). walk is _walk_shops' result when the caller has it. A seat with no stats at a node
    has none there, as walk_shops reads it: never another seat's. logged holds the visits the mod's shop log
    settles (shop_balance.logged_visits), which need no arrangement."""
    if data.get("game_mode") == "blitz":
        return {}
    quotes, rolls = walk if walk is not None else _walk_shops(data, local_idx)
    build = data.get("build_id")
    version = shop_prices_seed.version_of(build)
    info = _card_info(build)
    hoarder = "MODIFIER.HOARDER" in _run_modifiers(data)
    nodes = [n for act in data.get("map_point_history", []) if isinstance(act, list) for n in act]
    # a modded run can hand out cards in ways nothing here knows, so none of its purchases is proven
    # (a mod names its content "CARD.MODNAME-THING"; a .run file from another player's PC lists no mods)
    modded = bool(_run_modifiers(data)) or shop_prices_seed._gameplay_mod(data) or bool(_MOD_ID.search(
        json.dumps([data.get("players"), data.get("map_point_history")]))) or any(
        isinstance(c, dict) and info(c.get("id")) is None
        for p in data.get("players") or [] if isinstance(p, dict) for c in p.get("deck") or [])
    out, held = {}, set()
    for index, node in enumerate(nodes):
        stats = node.get("player_stats")
        own = (isinstance(stats, list) and 0 <= local_idx < len(stats) and isinstance(stats[local_idx], dict))
        ps = player_stats_at(node, local_idx) if own else {}
        relics = shop_prices_seed.relic_rows(ps)
        got = {r["choice"] for r in relics if r.get("was_picked")}
        if _node_type(node, "") == "shop" and logged and index in logged:
            out[index] = shop_balance.logged_split(logged[index], ps, screen_picks(node, ps, hoarder=hoarder))
        elif _node_type(node, "") == "shop":
            dolly = next((quotes[index][i] for i, r in enumerate(relics)
                          if index in quotes and r["choice"] == shop_prices_seed.DOLLY and r.get("was_picked")), None)
            screen = screen_picks(node, ps, hoarder=hoarder)
            buys = [] if modded else shop_prices_seed.lost_gold_buys(
                ps, held, got, version, info, lambda rid: relic_shop_rarity(rid, build),
                _card_shop()["potions"].get, screen)
            out[index] = shop_prices_seed.card_shelf(
                ps, held, got, hoarder, version, info, rolls=rolls.get(index),
                relic_paid=next(iter(dolly)) if dolly and len(dolly) == 1 else None,
                screen=screen, buys=buys)
        held = held | got
        held.difference_update(_ids(ps.get("relics_removed")))
    return out


def _gold_range(ps: dict, gold_before, entry_gold: int, held=(), hoarder: bool = False, off: float = 1):
    """(least, most) gold the player could have had for a shelf; None when the save lacks it. Gold gained in the
    room may have come before or after the choice: only what a relic pays on walking in is certainly first.
    What a purchase pays out (Lucky Fysh, held on entering) is only there to buy with once the price is taken,
    so each purchase raises the most only by what its payout exceeds the cheapest price."""
    start = gold_before
    if start is None:
        if ps.get("current_gold") is None:
            return None
        start = (ps["current_gold"] + _plain_number(ps.get("gold_spent")) + _plain_number(ps.get("gold_lost"))
                 - _plain_number(ps.get("gold_gained")))
    gain = _plain_number(ps.get("gold_gained"))
    entry = min(entry_gold, gain)
    later = 0
    if "RELIC.LUCKY_FYSH" in held:
        got = {r["choice"] for r in shop_prices_seed.relic_rows(ps) if r.get("was_picked")}
        relics = set(held) | got
        discount = ((0.5 if "RELIC.MEMBERSHIP_CARD" in relics else 1)
                    * (0.8 if "RELIC.THE_COURIER" in relics else 1))
        # How many copies one card purchase added. A relic obtained here that adds or copies cards leaves that
        # untold, and then nothing is cancelled.
        copies = 1 + (shop_prices_seed.BING_BONG in held) + (2 if hoarder else 0)
        added = len(shop_prices_seed._card_ids(ps.get("cards_gained")))
        if not got & {shop_prices_seed.BING_BONG, shop_prices_seed.DOLLY, shop_balance.ORRERY} and not added % copies:
            # 23 is the cheapest card a shop sells, a Common on sale
            later = added // copies * min(shop_balance._gain(15, held) * copies, int(23 * discount * off))
    return start + entry, start + gain - min(later, gain - entry)


def _gold_told(ps: dict, gold_before, entry_gold: int, held) -> bool:
    """Whether a visit's recorded gold can carry a verdict at all: it adds up from the floor before, and no less
    was gained than the relics held pay. gold_before is None on the first floor, which has nothing to add up."""
    have = ps.get("current_gold")
    if have is None:
        return False
    gained = _plain_number(ps.get("gold_gained"))
    out = sum(_plain_number(ps.get(key)) for key in ("gold_spent", "gold_lost", "gold_stolen"))
    if gold_before is not None and gold_before + gained - out != have:
        return False
    pays = shop_balance._gain(12, held) if entry_gold else 0
    if "RELIC.LUCKY_FYSH" in held:
        pays += shop_balance._gain(15, held) * len(ps.get("cards_gained") or [])
    return gained >= pays


def _sure_of_end(gold, ps: dict):
    """_gold_range with the gold the player left with counted as held: what is left was still on the shelf."""
    have = ps.get("current_gold")
    if gold is None or have is None:
        return gold
    return max(gold[0], have), max(gold[1], have)


def _judged(gold, low, high, reach=None):
    """The void flag of a relic or card left on a shelf where it cost between low and high. reach is
    _gold_reach's: without a replay of the visit, "gold" also has to hold against it."""
    if gold is not None and gold[0] >= high:
        return None
    if gold is None or gold[1] >= low or reach and reach[0] >= int(low * reach[1]):
        return "price_unknown"
    return "gold"


def _gold_reach(ps: dict, gold_before, entry_gold: int, held=(), hoarder: bool = False):
    """(most gold, price cut) to hold a bounds-only "gold" verdict against: _gold_range with each purchase
    that paid out taken to be half the cheapest price, and prices halved when the Membership Card was paid
    for there. None without the gold on record."""
    gold = _sure_of_end(_gold_range(ps, gold_before, entry_gold, held, hoarder, off=0.5), ps)
    if gold is None:
        return None
    got = {r["choice"] for r in shop_prices_seed.relic_rows(ps) if r.get("was_picked")}
    # The least the card itself costs: a visit that spent less did not buy it.
    least = shop_prices_seed.bounds(shop_prices_seed.BASES["Shop"], 0.8 if "RELIC.THE_COURIER" in held else 1)[0]
    paid = shop_prices_seed.MEMBERSHIP in got and _plain_number(ps.get("gold_spent")) >= least
    return gold[1], 0.5 if paid else 1


def _card_void(left, ps: dict, gold, reach=None) -> str | None:
    """The void flag of a card left on a shelf (shop_prices_seed.Left); gold is _gold_range's and reach
    _gold_reach's."""
    if left.void:
        return left.void
    asked = left.prices or left.bounds
    if left.restock and gold is not None:
        # It may have arrived after the purchases, so only the gold left shows it could be bought.
        have = ps.get("current_gold")
        gold = (-1 if have is None else have, gold[1])
    return _judged(gold, min(asked), max(asked), reach)


def _balance_voids(data: dict, ps: dict, split: dict, card_voids: list, node_relics: list, *, held, rolls,
                   removals: int, maw: bool, hoarder: bool, gold_before, budget: list | None = None) -> tuple:
    """(card_voids, node_relics) with each "price_unknown" replaced by what the whole visit's gold shows
    (shop_balance.py). A row the bounds settled stays as it was, and so does every row of a visit that
    cannot be told. node_relics is _node_relics' result, whose unpicked rows are the shelf's in order."""
    build = data.get("build_id")
    ascension = data.get("ascension")
    relic_rows = shop_prices_seed.relic_rows(ps)
    cards, relics, _why = shop_balance.solve(
        ps, held=held, got={r["choice"] for r in relic_rows if r.get("was_picked")}, split=split,
        version=shop_prices_seed.version_of(build), ascension=ascension if type(ascension) is int else 0,
        rolls=rolls, removals=removals, card_info=_card_info(build),
        relic_rarity=lambda rid: relic_shop_rarity(rid, build), maw=maw, hoarder=hoarder, gold_before=gold_before,
        budget=budget)
    if cards:
        card_voids = [found if old == "price_unknown" else old for old, found in zip(card_voids, cards)]
    shelf = iter(i for i, r in enumerate(relic_rows) if not r.get("was_picked"))
    out = []
    for rid, flags in node_relics:
        if not flags.get("picked"):
            row = next(shelf, None)
            if flags.get("void") == "price_unknown" and row in relics:
                flags = {"picked": False, **({"void": relics[row]} if relics[row] else {})}
        out.append((rid, flags))
    return card_voids, out


def _older_than(build, boundary: str) -> bool:
    version = shop_prices_seed.version_of(build)
    return version is not None and version < shop_prices_seed.version_of(boundary)


def _rarity_before(rid: str, build) -> str | None:
    """The other rarity a relic had on this build, or None."""
    table = _relic_prices()
    # Patch notes v0.101.0 moved these relics' rarities; the surcharge ended a version earlier.
    return table["rarityBefore"].get(rid) if _older_than(build, table["rarityBeforeBuild"]) else None


def relic_list_price(rid: str, build) -> int | None:
    """What a shop listed this relic for on this game build, before discounts and the +-15% roll;
    None for a relic the game data does not price (another mod's)."""
    table = _relic_prices()
    price = table["prices"].get(rid)
    if price is None:
        return None
    before = _rarity_before(rid, build)
    if before:
        price = shop_prices_seed.BASES[before]
    return price + table["surcharge"] if _older_than(build, table["surchargeBefore"]) else price


_RARITY_BY_PRICE = {price: rarity for rarity, price in shop_prices_seed.BASES.items()}


def relic_shop_rarity(rid: str, build=None) -> str | None:
    """The shop rarity of a relic on a game build (today's when not given), read back from its list price; None
    for one a shop never prices that way."""
    return _rarity_before(rid, build) or _RARITY_BY_PRICE.get(_relic_prices()["prices"].get(rid))


def _chest_votes(data: dict) -> dict:
    """{node index: (option ids, taken)} from the mod's "treasure" help entries of a multiplayer
    chest. The log counts floors from 1; its relic ids lack the "RELIC." prefix."""
    mod = data.get("slay_my_stats_mod")
    entries = mod.get("help") if isinstance(mod, dict) else None
    votes = {}
    for e in entries if isinstance(entries, list) else []:
        if not (isinstance(e, dict) and e.get("kind") == "treasure"):
            continue
        floor, taken = e.get("floor"), e.get("taken")
        raw = e.get("options")
        if not (isinstance(floor, int) and isinstance(taken, str) and taken and isinstance(raw, list)):
            continue

        def full(i):
            return i if i == "SKIP" or "." in i else f"RELIC.{i}"
        ids = [o.get("id") if isinstance(o, dict) else o for o in raw]
        options = list(dict.fromkeys(full(i) for i in ids if isinstance(i, str) and i))
        if len(options) >= 2 and (taken == "SKIP" or full(taken) in options):
            votes[floor - 1] = (options, full(taken))
    return votes


def _event_relics(event_id: str, ps: dict, gold, obtained: Counter) -> list:
    """[(relic, picked)] for the fixed relics one event visit offered. A relic taken but never
    obtained gives no row, and so does an option the player had too little gold for."""
    keys = [(c.get("title") or {}).get("key") for c in ps.get("event_choices") or []]
    keys = [key for key in keys if isinstance(key, str) and key]
    name = event_id[len("EVENT."):]
    if not keys or f"{name}.pages.INITIAL.options." not in keys[0]:
        return []
    chosen = {k.split(".options.")[1].split(".")[0] for k in keys if ".options." in k}
    if event_id == "EVENT.DOLL_ROOM":
        dolls = EVENT_RELIC_OPTIONS[event_id].values()
        # Only Examine shows all three; its dolls are recorded by their own title keys.
        if "EXAMINE" not in chosen or not any(obtained[r] for r in dolls):
            return []
        return [(rid, bool(obtained[rid])) for rid in dolls]
    by_relic: dict[str, list] = {}
    for opt, rid in EVENT_RELIC_OPTIONS[event_id].items():
        by_relic.setdefault(rid, []).append(opt)
    rows = []
    for rid, opts in by_relic.items():
        taken = [o for o in opts if o in chosen]
        if taken:
            if obtained[rid]:
                rows.append((rid, True))
            continue
        # The Core is on the Flower's last page only.
        if event_id == "EVENT.COLOSSAL_FLOWER" and "REACH_DEEPER_2" not in chosen:
            continue
        needs = [EVENT_OPTION_GOLD.get((event_id, o), 0) for o in opts]
        if min(needs) and (gold is None or gold < min(needs)):
            continue
        rows.append((rid, False))
    return rows


_EVENT_OPTION_KEY = re.compile(r"^([A-Z0-9_]+)\.pages\.([A-Z0-9_]+)\.options\.([A-Z0-9_]+)\.title$")

# Verified single-button transitions. Preserve these clicks in the history but
# exclude them from decision counts.
_EVENT_CONTINUATIONS = {
    "WATERFALL_OF_OBVIOUS_SECRETS": {"ENTER"},
    "MUSEUM_OF_TORTURE": {"CONTINUE", "LOCKED.CONTINUE"},
    "TINKER_TIME": {"CHOOSE_CARD_TYPE"},
    "DENSE_VEGETATION": {"REST.FIGHT"},
    "PUNCH_OFF": {"I_CAN_TAKE_THEM.FIGHT"},
    "THE_LANTERN_KEY": {"KEEP_THE_KEY.FIGHT"},
    "ROUND_TEA_PARTY": {"PICK_FIGHT.CONTINUE_FIGHT"},
}


def _event_choice_history(keys: list[str], event: str) -> list:
    """[raw title key, decision stage, option key] in the game's recorded order."""
    history = []
    occurrences: dict[str, int] = {}
    previous_page = previous_opt = ""
    for raw in keys:
        match = _EVENT_OPTION_KEY.fullmatch(raw)
        if match and match[1] == event:
            _, page, opt = match.groups()
            key = opt if page == "INITIAL" else f"{page}.{opt}"
            stage = page
            if key in _EVENT_CONTINUATIONS.get(event, ()):
                history.append([raw, "", key])
                continue
            if event == "ENDLESS_CONVEYOR":
                # Dishes and leaving can occur on the same prompt. The first
                # dish and the alternative Observe Chef use different key pages.
                if key == "OBSERVE_CHEF" or key == "GRAB_SOMETHING_OFF_THE_BELT.LEAVE":
                    stage = "ALL"
            elif event == "SLIPPERY_BRIDGE" and key == "OVERCOME" and previous_opt.startswith("HOLD_ON_"):
                # The exit reuses its initial title key throughout the bridge.
                stage = previous_opt
            elif event == "TABLET_OF_TRUTH" and key == "DECIPHER.GIVE_UP":
                # Give Up reuses one key at each deciphering prompt.
                if previous_opt == "DECIPHER_1":
                    stage = previous_opt
                else:
                    depth = previous_page.removeprefix("DECIPHER_")
                    if previous_page.startswith("DECIPHER_") and depth.isdigit():
                        stage = f"DECIPHER_{int(depth) + 1}"
            previous_page, previous_opt = page, opt
        elif event == "DOLL_ROOM" and raw in {"BING_BONG.title", "MR_STRUGGLES.title", "DAUGHTER_OF_THE_WIND.title"}:
            stage, key = "DOLL", raw.removesuffix(".title")
        else:
            # A mod or a later game version can introduce another key shape.
            stage, key = "RECORDED", raw
        occurrence = occurrences[stage] = occurrences.get(stage, 0) + 1
        history.append([raw, stage if occurrence == 1 else f"{stage}.{occurrence}", key])
    return history


def event_visit(ps: dict, event_id: str = ""):
    """
    One visit to a mystery event, from the local player's node stats, as
    [first option, [what the node recorded it handing over], choice history], or None when
    there is no usable choice (an ancient, whose offer ancient_choice holds
    and the relic tables already count; the Fake Merchant, which records none).

    event_choices holds only the options taken, in order, including revisited
    pages. The first option and grants remain available to older readers.
    A standard key reads "<EVENT>.pages.<PAGE>.options.<OPTION>.title";
    the option is bare on the first page ("TAKE") and "<PAGE>.<OPTION>" on later ones.
    Grants are tokens: card-/relic-/potion- ids (a "-" because stored strings allow no ":"), maxhp-7, and the kinds gold_up,
    gold_down, hurt, upgrade, remove, transform, enchant (their amounts are noisy).
    """
    if ps.get("ancient_choice"):
        return None
    keys = [(choice.get("title") or {}).get("key") for choice in ps.get("event_choices") or []]
    keys = [key for key in keys if isinstance(key, str) and key]
    if not keys:
        return None
    first = _EVENT_OPTION_KEY.fullmatch(keys[0])
    if not event_id and not first:
        return None
    event = event_id.removeprefix("EVENT.") if event_id else first[1]
    history = _event_choice_history(keys, event)
    tokens = {f"card-{c['id']}" for c in ps.get("cards_gained", []) if c.get("id")}
    tokens |= {f"relic-{r['choice']}" for r in shop_prices_seed.relic_rows(ps) if r.get("was_picked")}
    tokens |= {f"relic-{r}" for r in ps.get("bought_relics", []) if r}
    tokens |= {f"potion-{r['choice']}" for r in ps.get("potion_choices", []) if r.get("was_picked") and r.get("choice")}
    maxhp = (ps.get("max_hp_gained") or 0) - (ps.get("max_hp_lost") or 0)
    if maxhp:
        tokens.add(f"maxhp-{maxhp}")
    for flag, name in ((ps.get("gold_gained"), "gold_up"), (ps.get("gold_lost") or ps.get("gold_spent"), "gold_down"),
                       (ps.get("damage_taken"), "hurt"), (ps.get("upgraded_cards"), "upgrade"),
                       (ps.get("cards_removed"), "remove"), (ps.get("cards_transformed"), "transform"),
                       (ps.get("cards_enchanted"), "enchant")):
        if flag:
            tokens.add(name)
    return [history[0][2], sorted(tokens), history]


def _ancient_relic_id(choice: dict) -> str:
    """The relic an ancient_choice entry offers. TextKey is the relic, except the
    Sea Glass variants, whose TextKey is a character (title SEA_GLASS.IRONCLAD.title)."""
    title = (choice.get("title") or {}).get("key", "")
    key = choice.get("TextKey", "")
    if title and "." in title and title.split(".")[0] != key:
        key = title.split(".")[0]
    if not key:
        return ""
    return key if key.startswith("RELIC.") else f"RELIC.{key}"


def ancient_handed_over(relics_offered: dict, char: str | None) -> dict:
    """relicsOffered with Touch of Orobas' starter upgrade read as handed over, not offered.

    The one place this rule lives (the ingest Lambda's tallies, the run database and the seed files
    call it; js/data.js ancientHandedOver() is its twin for the page and must say the same). A pick
    at an ancient can hand relics over: Capsule contents and, with Touch of Orobas, the character's
    upgraded starter relic (TOUCH_UPGRADES). The parser marks a handed-over row "granted" (v19 does
    so for Touch's upgrade as well). Runs parsed before v19 tallied the upgrade as an offered relic
    of its own, picked when Touch was and skipped when it was not: here, at a node where Touch was
    picked the upgrade row becomes granted, and where it was not the row goes. A record already
    in the v19 shape comes back unchanged. Returns a new dict; the argument is not touched."""
    upgrade = TOUCH_UPGRADES.get(char or "")
    rows = (relics_offered or {}).get(upgrade) if upgrade else None
    if not rows or not any(l.get("type") == "ancient" and not l.get("granted") for l in rows):
        return relics_offered or {}
    touch = {(l.get("floor"), l.get("enc")) for l in relics_offered.get("RELIC.TOUCH_OF_OROBAS", [])
             if l.get("type") == "ancient" and l.get("picked")}
    fixed = []
    for l in rows:
        if l.get("type") != "ancient" or l.get("granted"):
            fixed.append(l)
        elif (l.get("floor"), l.get("enc")) in touch:
            fixed.append({**l, "picked": True, "granted": True})
    out = {**relics_offered}
    if fixed:
        out[upgrade] = fixed
    else:
        del out[upgrade]
    return out


def _node_relics(*, ps: dict, ntype: str, rtype: str, enc: str, held: set, gold_before, build, blitz: bool,
                 multiplayer: bool, chest: bool, vote, quotes, entry_gold: int, logged=None,
                 hoarder: bool = False) -> list:
    """[(relic, row flags)] for one map node: the relicsOffered rows without their place.

    A row is picked or not, plus at most one of "granted" (obtained with no recorded choice, so
    picked) or "void" (no choice to be had, or no telling, so not picked): "gold" for a shelf relic the
    player could not afford, "price_unknown" for one they may or may not have been able to afford,
    "vote" for the chest relic they clicked first and did not get (a lost roll or a changed vote, the log
    cannot say which). Every relic obtained
    (relic_choices was_picked) gives one picked row. held is what the player had on entering,
    gold_before the previous node's gold (None on the first), chest whether any of the node's rooms is a
    treasure room, vote the chest vote of this floor. quotes is shop_prices_seed's possible prices per
    relic row of this shop (None without a replay) and entry_gold the gold relics pay on walking in. logged is the shop visit as the mod's log tells
    it (shop_balance.Logged), which then decides what was bought and what could be afforded."""
    relic_rows = shop_prices_seed.relic_rows(ps)      # the replay's quotes are indexed by these
    obtained = Counter(rc["choice"] for rc in relic_rows if rc.get("was_picked"))
    unpicked = [rc["choice"] for rc in relic_rows if not rc.get("was_picked")]
    rows: list = []
    done: Counter = Counter()    # obtained relics that already have their picked row

    def picked(rid, granted=False):
        done[rid] += 1
        rows.append((rid, {"picked": True, **({"granted": True} if granted else {})}))

    def passed(rid, void=None):
        rows.append((rid, {"picked": False, **({"void": void} if void else {})}))

    def granted_rest():
        left = obtained - done
        for rid in left.elements():
            picked(rid, granted=True)
        return rows

    ancient = ps.get("ancient_choice")
    if ancient:
        offered = set()
        for ac in ancient:
            rid = _ancient_relic_id(ac)
            if rid and rid not in offered:
                offered.add(rid)
                if ac.get("was_chosen"):
                    picked(rid)
                else:
                    passed(rid)
        # What the chosen relic handed over, which can be an option passed over on this same screen (Neow's
        # Bones draws from Neow's own): that keeps its unpicked row and gets a granted one beside it.
        for rid in unpicked:
            if rid not in offered:
                passed(rid)
        return granted_rest()

    if rtype == "shop" or ntype == "shop":
        if blitz or "RELIC.LORDS_PARASOL" in held:
            for rid in obtained.elements():
                picked(rid, granted=True)
            for rid in unpicked:
                passed(rid, "gold")
            return rows
        if logged is not None:
            bought = Counter(logged.relics)
            for rid in obtained.elements():
                picked(rid, granted=done[rid] >= bought[rid])
            can = Counter(logged.affordable)
            for rid in unpicked:
                passed(rid, None if can[rid] > 0 else "gold")
                can[rid] -= 1
            return rows
        courier = "RELIC.THE_COURIER" in held
        gold = _sure_of_end(_gold_range(ps, gold_before, entry_gold, held, hoarder), ps)
        # The Courier restocks a bought relic, so what is left may have arrived after the purchases: only the
        # gold left shows it could be bought.
        if courier and obtained:
            left_with = ps.get("current_gold")
            gold = None if left_with is None or gold is None else (left_with, gold[1])
        discount = (0.5 if "RELIC.MEMBERSHIP_CARD" in held else 1) * (0.8 if courier else 1)
        reach = _gold_reach(ps, gold_before, entry_gold, held, hoarder)     # the visit's, not a row's
        # bought_relics names what was paid for; a relic obtained beyond it (Orrery bought here hands some
        # over) is granted. The game leaves the list out when nothing was bought, so alone that means every obtained
        # relic was given. A multiplayer save can lack the list after a purchase, so there a shop that lists nothing
        # keeps every obtained relic as bought, and one that lists some counts only those.
        listed = ps.get("bought_relics")
        bought = Counter(r for r in listed if isinstance(r, str)) if isinstance(listed, list) else Counter()
        for rid in obtained.elements():
            picked(rid, granted=(not multiplayer or bool(bought)) and done[rid] >= bought[rid])
        for i, rc in enumerate(relic_rows):
            if rc.get("was_picked"):
                continue
            listed_at = relic_list_price(rc["choice"], build)
            if listed_at is None:      # another mod's relic: no price to judge it by
                passed(rc["choice"], "price_unknown")
                continue
            prices = (quotes and quotes[i]) or shop_prices_seed.bounds(listed_at, discount)
            if courier and obtained:    # it may be a restock, which the shelf's replayed price is not for
                prices = {*prices, *shop_prices_seed.bounds(listed_at, discount)}
            passed(rc["choice"], _judged(gold, min(prices), max(prices), reach))
        return rows

    if enc == "EVENT.FAKE_MERCHANT":
        shelf = [rc for rc in relic_rows if rc["choice"] != "RELIC.FAKE_MERCHANTS_RUG"]
        # The unsold shelf is saved from v0.108 on; a fought merchant drops the rug and everything left.
        if len(shelf) != 6 or len(shelf) != len(relic_rows):
            return granted_rest()
        for rid in obtained.elements():
            picked(rid)
        gold = _gold_range(ps, gold_before, entry_gold)
        fake = shop_prices_seed.bounds(shop_prices_seed.FAKE_BASE)     # no discount applies here
        for rid in unpicked:
            passed(rid, _judged(gold, *fake))
        return rows

    # A vote is one chest relic: with more obtained at the node there is no telling which it was.
    if multiplayer and not blitz and vote and chest and sum(obtained.values()) <= 1:
        options, taken = vote
        won = taken if obtained[taken] else next((rid for rid in options if obtained[rid]), None)
        if won:
            if taken == won:
                picked(won)
            elif taken != "SKIP":
                picked(won, granted=True)
                passed(taken, "vote")
            if done[won]:
                for rid in options:
                    if rid not in (won, taken):
                        passed(rid)
        elif taken == "SKIP" and not obtained:
            for rid in options:
                passed(rid)
        return granted_rest()

    if rtype == "event" and enc in EVENT_RELIC_OPTIONS:
        for rid, got in _event_relics(enc, ps, gold_before, obtained):
            if got:
                picked(rid)
            else:
                passed(rid)
    return granted_rest()


def _card_props(card: dict) -> dict:
    """
    Flatten a saved card's per-instance props into {name: value}.

    The run save records them as typed lists ({"ints": [{"name": X, "value": 3}],
    "bools": [...], ...}) because some cards carry state that decides what they
    display at all: Mad Science's type and rider are set by the Tinker Time event
    and nothing else ever assigns them, so without these the frontend cannot tell
    which of its nine forms a given run rolled. TheScythe and GeneticAlgorithm
    likewise display a saved running value rather than their canonical one.
    """
    out = {}
    props = card.get("props")
    if not isinstance(props, dict):
        return out
    for group in props.values():
        if not isinstance(group, list):
            continue
        for item in group:
            if isinstance(item, dict) and "name" in item:
                out[item["name"]] = item.get("value")
    return out


def _card_roll(card: dict) -> dict:
    """The Tinker Time roll a saved card carries (only Mad Science has one), which decides its type."""
    return {k: v for k, v in _card_props(card).items() if k in ("TinkerTimeType", "TinkerTimeRider")}


def _card_enchantment(card: dict) -> dict:
    """
    A saved card's enchantment, as {"id": ..., "amount": n}, or {} if it has none.

    The game draws an enchantment on the card itself (a tab plus extra text), so a
    deck entry that carries one is showing something the card's own data cannot
    describe: "Nimble 2" is a different card from a plain Strike. ~5% of deck
    entries in a sample of real saves had one.
    """
    ench = card.get("enchantment")
    if not isinstance(ench, dict) or not ench.get("id"):
        return {}
    out = {"id": ench["id"]}
    amount = ench.get("amount")
    if isinstance(amount, int) and amount > 0:
        out["amount"] = amount
    return out


# What a mod says about itself is shown on the site, so only plain characters
# are kept: the same ones the ingest Lambda allows anywhere in a parsed run.
_MOD_TEXT_UNSAFE = re.compile(r"[^A-Za-z0-9_.\-]")
MAX_MODS_PER_RUN = 100


def _mod_text(value) -> str:
    return _MOD_TEXT_UNSAFE.sub("_", value)[:80] if isinstance(value, str) else ""


def _installed_game_version(data: dict) -> str:
    """
    The game version the player has installed now, as the slay-my-stats mod reports it, or "". The
    mod writes it at the top level of each uploaded run ("installed_game_version"); the same key
    inside "slay_my_stats_mod" is read as a fallback. Kept apart from `build`, which is the
    run's own build_id from the save and decides which game data draws the run: a run finished on an
    older patch and uploaded after an update has an installed version newer than its build. It never
    replaces `build`.
    """
    found = _mod_text(data.get("installed_game_version"))
    if found:
        return found
    reported = data.get("slay_my_stats_mod")
    return _mod_text(reported.get("installed_game_version")) if isinstance(reported, dict) else ""


def _run_modifiers(data: dict) -> list[str]:
    """
    The rule changes a custom run was set up with, as ids ("MODIFIER.SEALED_DECK").

    Only the game's own "modifiers" list: a custom run can have none, and every other
    run has no such key. Cut down to plain characters like a mod id, since the run
    header puts them in a data-tip.
    """
    listed = data.get("modifiers")
    if not isinstance(listed, list):
        return []
    ids = (_mod_text(m.get("id")) for m in listed if isinstance(m, dict))
    return [i for i in ids if i][:MAX_MODS_PER_RUN]


def _loaded_mods(data: dict) -> list[dict]:
    """
    The mods that were loaded when the run ended, as [{"id", "version", "gameplay"}].

    The game's own .run file says nothing about mods: a run played modded has
    exactly the keys of one that wasn't. The slay-my-stats mod adds the list
    itself, under "slay_my_stats_mod", from the game's loaded-mod list, with
    each mod's manifest id, version and its own "affects_gameplay" claim. So
    only runs that mod sent have any, and a run without the key is not known
    to be unmodded.
    """
    reported = data.get("slay_my_stats_mod")
    mods = reported.get("mods") if isinstance(reported, dict) else None
    if not isinstance(mods, list):
        return []
    out = []
    for mod in mods[:MAX_MODS_PER_RUN]:
        mod_id = _mod_text(mod.get("id")) if isinstance(mod, dict) else ""
        if not mod_id:
            continue
        entry = {"id": mod_id}
        version = _mod_text(mod.get("version"))
        if version:
            entry["version"] = version
        if mod.get("affects_gameplay") is True:
            entry["gameplay"] = True
        out.append(entry)
    return out


# Mods that play or decide for the player (auto-play / auto-decision). A run from a game
# where one was loaded says nothing about how a person plays, so it stays on the player's
# own profile and feeds no site-wide number, seed, benchmark, showcase or study. Ids are
# matched case-insensitively. Add only verified ones; this list is the only place to edit.
# Applied at recount time (no parser bump, no PARSER_SCOPES entry), so it covers past runs.
ASSISTED_MOD_IDS = frozenset({"SpireAdvisor", "SpeedX"})
_ASSISTED_LOWER = frozenset(i.lower() for i in ASSISTED_MOD_IDS)


def is_assisted(mods) -> bool:
    """True when a mod list (as parsed: [{"id", "version"}], bare id strings tolerated; None or
    anything malformed is not assisted) names an auto-play mod."""
    if not isinstance(mods, (list, tuple)):
        return False
    for mod in mods:
        mod_id = mod.get("id") if isinstance(mod, dict) else mod
        if isinstance(mod_id, str) and mod_id.strip().lower() in _ASSISTED_LOWER:
            return True
    return False


def is_assisted_upload(raw) -> bool:
    """is_assisted for a raw upload dict (the mod's list is under "slay_my_stats_mod"."mods")."""
    reported = raw.get("slay_my_stats_mod") if isinstance(raw, dict) else None
    return is_assisted(reported.get("mods") if isinstance(reported, dict) else None)


def run_is_assisted(parsed) -> bool:
    """Whether a parsed run counts as assisted: it carries an auto-play mod in "mods", or was
    flagged "assisted" when a later copy without the mod list replaced it (see merge_runs)."""
    return isinstance(parsed, dict) and (parsed.get("assisted") is True or is_assisted(parsed.get("mods")))


_MAP_TYPES = {"Unknown", "Shop", "Treasure", "RestSite", "Monster", "Elite", "Boss", "Ancient"}
MAX_MAP_ACTS = 4
MAX_MAP_NODES = 120
_MAP_ENCOUNTER = re.compile(r"ENCOUNTER\.[A-Z0-9_]{1,60}")


def _map_coord(value, width: int, height: int):
    """[row, col] inside the grid as a pair of ints, or None."""
    if (isinstance(value, list) and len(value) == 2
            and all(isinstance(v, int) and not isinstance(v, bool) for v in value)
            and 0 <= value[0] <= height + 2 and 0 <= value[1] <= width):
        return [value[0], value[1]]
    return None


def _act_maps(data: dict) -> list[dict]:
    """
    The map of each act and the path taken, from the slay-my-stats mod
    ("slay_my_stats_mod"."maps"). The .run file has only the node types in
    the order visited; the map itself (which nodes existed, which joined which)
    is only known to the mod. Each act comes back as
    {"act", "w", "h", "nodes": [[row, col, type, [[row, col], ...]]], "path":
    [[row, col], ...], "boss": [row, col], "bossEnc": "ENCOUNTER.X"}, plus
    "boss2" and "boss2Enc" for the second boss of an Ascension 10 final act.
    The bosses come from the mod because the .run file only names the ones
    fought. Anything that isn't that shape is dropped, so a run with a bad map
    still parses.
    """
    reported = data.get("slay_my_stats_mod")
    maps = reported.get("maps") if isinstance(reported, dict) else None
    if not isinstance(maps, list):
        return []
    out = []
    for m in maps[:MAX_MAP_ACTS]:
        if not isinstance(m, dict):
            continue
        act, w, h = m.get("act"), m.get("width"), m.get("height")
        if not all(isinstance(v, int) and not isinstance(v, bool) and 0 <= v <= 40 for v in (act, w, h)):
            continue
        nodes = []
        for p in (m.get("points") or [])[:MAX_MAP_NODES]:
            if not (isinstance(p, list) and len(p) == 4 and p[2] in _MAP_TYPES and isinstance(p[3], list)):
                continue
            at = _map_coord([p[0], p[1]], w, h)
            kids = [k for k in (_map_coord(c, w, h) for c in p[3][:6]) if k]
            if at:
                nodes.append([at[0], at[1], p[2], kids])
        if not nodes:
            continue
        path = [c for c in (_map_coord(c, w, h) for c in (m.get("path") or [])[:40]) if c]
        entry = {"act": act, "w": w, "h": h, "nodes": nodes, "path": path}
        for key, out_key in (("boss", "boss"), ("second_boss", "boss2")):
            at = _map_coord(m.get(key), w, h)
            if at:
                entry[out_key] = at
        for key, out_key in (("boss_encounter", "bossEnc"), ("second_boss_encounter", "boss2Enc")):
            enc = m.get(key)
            if isinstance(enc, str) and _MAP_ENCOUNTER.fullmatch(enc):
                entry[out_key] = enc
        out.append(entry)
    return out


_HELP_CARD = re.compile(r"CARD\.[A-Z0-9_]{1,60}")
HELP_SKIP = "SKIP"
MAX_HELP = 400  # the mod keeps up to 400 (HelpLog.MaxEntries), every card screen included
MAX_HELP_RULES = 40  # longest "rules" kept: "advice.<10 hex>.json" is 21, "built-in.<rev>" is shorter
_HELP_RULES_UNSAFE = re.compile(r"[^A-Za-z0-9_.\-]")  # the upload check refuses any other character
MAX_HELP_OPTIONS = 12
MAX_HELP_CLICKS = 1000  # largest "clicks" kept on a help entry
MAX_HELP_TEXT = 200  # longest "error" / "askedDiffers" text kept
_HELP_KEY = re.compile(r"[A-Za-z0-9_]{1,40}")
_HELP_KEY_ID = re.compile(r"[A-Za-z0-9_.\-]{1,80}")  # an item id the mod sends: card, relic, potion or "CARD_REMOVAL"


def _help_coord(value):
    """[row, col] as a pair of small ints, or None."""
    if (isinstance(value, list) and len(value) == 2
            and all(isinstance(v, int) and not isinstance(v, bool) and 0 <= v <= 60 for v in value)):
        return [value[0], value[1]]
    return None


_HELP_MARKS = ("green", "yellow", "red")


def _help_int(value, low, high):
    return isinstance(value, int) and not isinstance(value, bool) and low <= value <= high


def _help_card_options(raw):
    """Card-like options: a bare id, or {"id", "upgrade", "mark"}. Malformed ones are dropped."""
    options = []
    for o in raw[:MAX_HELP_OPTIONS]:
        cid, up, mark = (o.get("id"), o.get("upgrade"), o.get("mark")) if isinstance(o, dict) else (o, 0, None)
        if not (isinstance(cid, str) and _HELP_CARD.fullmatch(cid)):
            continue
        option = {"id": cid}
        if _help_int(up, 1, 99):
            option["upgrade"] = up
        if mark in _HELP_MARKS:
            option["mark"] = mark
        options.append(option)
    return options


_HELP_JSON_DEPTH = 5
_HELP_JSON_LIST = 64
_HELP_JSON_KEYS = 32


def _help_json(value, depth=0):
    """(True, copy) of a help value kept as the mod wrote it: bool, int, finite float, null, a string (cut to
    MAX_HELP_TEXT), a list or an object with plain keys, nested to a few levels. (False, None) for anything else.
    False, 0 and empty lists are kept; nothing is added or defaulted."""
    if value is None or isinstance(value, (bool, int)):
        return True, value
    if isinstance(value, float):
        return (True, value) if math.isfinite(value) else (False, None)
    if isinstance(value, str):
        return True, value[:MAX_HELP_TEXT]
    if depth >= _HELP_JSON_DEPTH:
        return False, None
    if isinstance(value, list):
        out = []
        for v in value[:_HELP_JSON_LIST]:
            ok, kept = _help_json(v, depth + 1)
            if ok:
                out.append(kept)
        return True, out
    if isinstance(value, dict):
        out = {}
        for k, v in list(value.items())[:_HELP_JSON_KEYS]:
            if isinstance(k, str) and _HELP_KEY.fullmatch(k):
                ok, kept = _help_json(v, depth + 1)
                if ok:
                    out[k] = kept
        return True, out
    return False, None


def _help_extras(e, entry, handled):
    """Copy every field of the raw help entry `e` that the reading above does not handle itself into `entry`,
    as sent. This is what keeps a field the mod adds later (tests/test_ingest.py checks HelpLog.cs against it).
    A key the entry already has (the reading's own, like "taken") is never overwritten.
    "clicks" is the one field read here: a whole number from 0 to MAX_HELP_CLICKS, else dropped."""
    for k, v in e.items():
        if k in handled or k in entry or not (isinstance(k, str) and _HELP_KEY.fullmatch(k)):
            continue
        if k == "clicks":
            if _help_int(v, 0, MAX_HELP_CLICKS):
                entry[k] = v
            continue
        ok, kept = _help_json(v)
        if ok:
            entry[k] = kept


# Every field name HelpLog.cs (the mod, SlayMyStatsCode/HelpLog.cs) writes into a help entry, its call, its values,
# an option and askedDiffers. _help_used copies any field it does not know, so a new one is kept anyway; tests (infra/
# tests/test_ingest.py, tools/test_run_db.py) fail when the mod writes a name that is not listed here, so that the run
# database gets a column for it. Add the name here and to the ADVICE_*_FIELDS sets in tools/run_db.py.
HELP_LOG_FIELDS = frozenset({
    "kind", "floor", "options", "rules", "build", "commit", "party", "asked", "pick1", "error", "skip", "call", "values",
    "taken", "askedDiffers", "act", "elites", "safe", "shop", "warned", "hp", "maxHp", "band", "eliteChecks",
    "encounter", "suggestion", "weight", "bars", "source", "reason", "belowCut", "missing", "weights",
    "model", "pick", "conf", "take", "margin", "path", "model_pick", "model_bars", "barred", "rule", "trigger", "need",
    "id", "upgrade", "mark", "marks", "src", "ours", "bot", "slot", "net", "ms", "select", "clicks", "asks"})

# Fields _help_used reads itself, by kind; any other field of an entry is copied by _help_extras.
_HELP_HANDLED_MAP = {"kind", "floor", "options", "taken", "rules", "build", "commit", "act", "elites", "safe", "shop",
                     "warned"}
_HELP_HANDLED = {"kind", "floor", "options", "asked", "askedDiffers", "error", "skip", "call", "taken", "rules",
                 "build", "commit"}


def _help_call(raw, n_options):
    """The model's recorded suggestion, as sent, when every part of it is well formed; else None."""
    if not isinstance(raw, dict):
        return None
    def num(v):
        return isinstance(v, (int, float)) and not isinstance(v, bool) and 0 <= v <= 1
    pick, take = raw.get("pick"), raw.get("take")
    if raw.get("src") in ("bot", "ours"):
        # The bot-pick log (no bars): the shown pick and who made it; "ours" and "bot" and the rest are kept as sent.
        if not _help_int(pick, -1, n_options - 1):
            return None
        call = {"src": raw["src"], "pick": pick}
        _help_extras(raw, call, ())
        return call
    if not (_help_int(raw.get("model"), 0, 2**53) and _help_int(pick, -1, n_options - 1) and _help_int(raw.get("bars"), 1, 3)
            and num(raw.get("conf")) and num(raw.get("skip"))
            and isinstance(take, list) and len(take) == n_options and all(num(t) for t in take)):
        return None
    call = {k: raw[k] for k in ("model", "pick", "bars", "conf", "take", "skip")}
    if num(raw.get("margin")):  # the mod records it when the Skip margin applied (HelpLog.cs)
        call["margin"] = raw["margin"]
    # path, model_pick, model_bars, barred, rule, trigger and whatever the mod adds: kept as sent
    _help_extras(raw, call, ())
    return call


def _help_item_key(o):
    """What one option or taken item is, as a plain string: a bare id, an object's id / key / text key, or a map node
    ([x, y] or "x,y"; the upload check refuses a comma in a string, so "x_y" and "x.y" are read the same way)."""
    if isinstance(o, str):
        m = re.fullmatch(r"(\d{1,3})[,_.](\d{1,3})", o)
        return f"{m.group(1)},{m.group(2)}" if m else o
    if isinstance(o, (list, tuple)) and len(o) == 2 and all(_help_int(v, 0, 999) for v in o):
        return f"{o[0]},{o[1]}"
    if isinstance(o, dict):
        for k in ("id", "key", "textKey", "text_key", "option"):
            if isinstance(o.get(k), (str, int)) and not isinstance(o.get(k), bool):
                return _help_item_key(o[k]) if isinstance(o[k], str) else str(o[k])
    return None


def _help_taken_keys(taken):
    """The items an entry's "taken" names, as strings; None when it is missing or unreadable."""
    if taken is None:
        return None
    if isinstance(taken, list) and not (len(taken) == 2 and all(_help_int(v, 0, 999) for v in taken)):
        keys = [_help_item_key(t) for t in taken]
        return [k for k in keys if k is not None]
    key = _help_item_key(taken)
    return None if key is None else [key]


def _help_call_judged(entry) -> bool:
    """A shown call with a src is judged (followedCall kept) only when it was a real choice: more than one
    option on the screen (a pick of -1, Skip, is a real choice there). js/run-help.js (helpJudged) applies the same rule."""
    call = entry.get("call")
    options = entry.get("options")
    if not isinstance(call, dict) or not call.get("src"):
        return True  # an older call without a src is judged as it always was
    return isinstance(options, list) and len(options) > 1


def _help_followed_call(entry):
    """Whether the taken item is the shown call's pick (Skip counts), or None when there is no call with a src, no
    "taken", or the pick names no option."""
    call, options = entry.get("call"), entry.get("options")
    if not (isinstance(call, dict) and call.get("src") in ("bot", "ours") and _help_int(call.get("pick"), -1, 999)
            and isinstance(options, list)):
        return None
    taken = _help_taken_keys(entry.get("taken"))
    if taken is None:
        return None
    if call["pick"] < 0:
        if entry.get("kind") == "card_select":
            return None  # -1 there is "nothing marked" (skip or cancel were no advice), so no verdict
        return HELP_SKIP in taken or "PROCEED" in taken  # the room screens' button: "SKIP" or "PROCEED"
    if call["pick"] >= len(options):
        return None
    want = _help_item_key(options[call["pick"]])
    return None if want is None else want in taken


def _shop_followed_call(call, bot, ids, purchases):
    """Whether a shop's shown call was followed, from every purchase made there (card, relic and potion ids, and
    "CARD_REMOVAL"; None when they are unknown). The call's pick is an index into the card options; -1 names no card:
    the bot's own id then says what it picked (the card removal, a relic or a potion), and without one it advised leaving
    (followed when nothing was bought)."""
    if purchases is None:
        return None
    pick = call["pick"]
    if pick >= 0:
        return ids[pick] in purchases if pick < len(ids) else None
    bot_id = bot.get("id") if isinstance(bot, dict) else None
    if call.get("src") == "bot" and isinstance(bot_id, str) and (
            bot_id == "CARD_REMOVAL" or bot_id.startswith(("RELIC.", "POTION."))):
        return bot_id in purchases
    return not purchases


def _bot_health(data):
    """The run's bot counts ("slay_my_stats_mod"."bot_health"), kept as sent; None when absent."""
    reported = data.get("slay_my_stats_mod")
    raw = reported.get("bot_health") if isinstance(reported, dict) else None
    ok, kept = _help_json(raw) if isinstance(raw, dict) else (False, None)
    return kept if ok and kept else None


_LOG_HEALTH_INTS = ("events", "fightsStarted", "fightsEnded", "lastFloor", "skippedWhilePaused")
_LOG_HEALTH_HOOK_INTS = ("n", "firstSeq", "lastSeq", "firstFloor")
_LOG_HEALTH_MAX_HOOKS = 32
_LOG_HEALTH_MAX_FIGHTS = 50
_LOG_HEALTH_MAX_INT = 10 ** 9
_LOG_HEALTH_MAX_TEXT = 80  # the longest string check_safe lets a run hold
_LOG_HEALTH_UNSAFE = re.compile(r"[^A-Za-z0-9_.\-]")


def _log_int(value):
    """A whole number from 0 to 10**9 (a bool and anything else is None; a larger one is clamped)."""
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return max(0, min(value, _LOG_HEALTH_MAX_INT))


def _log_text(value):
    """A string as a run may hold it: every character outside A-Za-z0-9_.- becomes "_", cut to 80. None for
    anything but a non-empty string (the site's upload check refuses other characters, and a longer string)."""
    if not isinstance(value, str) or not value:
        return None
    return _LOG_HEALTH_UNSAFE.sub("_", value)[:_LOG_HEALTH_MAX_TEXT]


def _relic_rolls(data: dict) -> dict:
    """{"relicRolls": kept chests} from "slay_my_stats_mod"."chests" of a multiplayer run (relic_rolls.py), else {}.
    The mod sends no "chests" when it has none, so a list with nothing kept was unreadable: no relicRolls then."""
    reported = data.get("slay_my_stats_mod")
    raw = reported.get("chests") if isinstance(reported, dict) else None
    players = data.get("players") or []
    if len(players) < 2 or not isinstance(raw, list):
        return {}
    kept, dropped = relic_rolls.clean(raw, len(players))
    if dropped:
        logging.getLogger("run").warning("run.relicRolls dropped: %s", dict(Counter(dropped)))
    return {"relicRolls": kept} if kept else {}


def _log_health(data):
    """The mod's account of its own event log ("slay_my_stats_mod"."logHealth", v 1), reduced to the known keys:
    the counts as whole numbers (0 to 10**9), "incompleteFights" (0-based fight indexes in log order, 50 at most),
    "hookFailures" ({hook: {n, firstSeq, lastSeq, firstFloor, first}}, 32 hooks at most), "ignoredPreview"
    ({kind: count}, 32 at most), "recorderFatal" and "truncated". Text is made safe and cut to 80 characters.
    Anything malformed is left out, and the whole thing is None when it is not an object of version 1 or holds
    nothing readable: this never fails a run."""
    reported = data.get("slay_my_stats_mod")
    raw = reported.get("logHealth") if isinstance(reported, dict) else None
    if not isinstance(raw, dict) or raw.get("v") != 1:
        return None
    out = {"v": 1}
    for key in _LOG_HEALTH_INTS:
        n = _log_int(raw.get(key))
        if n is not None:
            out[key] = n
    if isinstance(raw.get("truncated"), bool):
        out["truncated"] = raw["truncated"]
    fatal = _log_text(raw.get("recorderFatal"))
    if fatal:
        out["recorderFatal"] = fatal
    fights = raw.get("incompleteFights")
    if isinstance(fights, list):
        out["incompleteFights"] = [n for n in map(_log_int, fights[:_LOG_HEALTH_MAX_FIGHTS]) if n is not None]
    hooks = raw.get("hookFailures")
    if isinstance(hooks, dict):
        kept = {}
        for name, entry in list(hooks.items())[:_LOG_HEALTH_MAX_HOOKS]:
            name = _log_text(name)
            if not name or not isinstance(entry, dict):
                continue
            row = {k: n for k in _LOG_HEALTH_HOOK_INTS if (n := _log_int(entry.get(k))) is not None}
            text = _log_text(entry.get("first"))
            if text:
                row["first"] = text
            if row:
                kept[name] = row
        out["hookFailures"] = kept
    ignored = raw.get("ignoredPreview")
    if isinstance(ignored, dict):
        out["ignoredPreview"] = {name: n for name, n in
                                 ((_log_text(k), _log_int(v)) for k, v in list(ignored.items())[:_LOG_HEALTH_MAX_HOOKS])
                                 if name and n is not None}
    return out if len(out) > 1 else None


def _help_run_picks(cards_offered: dict) -> tuple[dict, dict, dict]:
    """
    What the run file itself says about card screens, by the mod's floor
    numbering (1-based: the node's index + 1). Returns ({floor: ids on offer},
    {floor: ids picked or bought}, {floor: ids taken on a shop's reward screens,
    which were not bought}) from the tally parse_run_data already built.
    """
    offered, picked, rewarded = {}, {}, {}
    for cid, rows in cards_offered.items():
        for r in rows:
            floor = r["floor"] + 1
            offered.setdefault(floor, set()).add(cid)
            if r.get("picked"):
                (rewarded if r.get("reward") else picked).setdefault(floor, []).append(cid)
    return offered, picked, rewarded


def _help_raw_ids(e):
    """Option ids of a raw help entry, in order (bare ids or {"id": ...}); non-ids are skipped."""
    raw = e.get("options") if isinstance(e.get("options"), list) else []
    ids = [(o.get("id") if isinstance(o, dict) else o) for o in raw[:MAX_HELP_OPTIONS]]
    return [i for i in ids if isinstance(i, str)]


def _help_shop_ids(e):
    """The option ids of a raw shop entry as run.help keeps them (_help_card_options drops the rest)."""
    raw = e.get("options") if isinstance(e.get("options"), list) else []
    return {o["id"] for o in _help_card_options(raw)}


def _merge_shop_repeats(entries, run_picks=None, visits=None):
    """
    The mod logs a new "shop" entry each time the stock changes after a purchase. One shop visit is all the shop
    entries of one floor, with or without other entries between them.
      * Every entry the player asked on ("asked" not false; missing counts) stays a row of its own.
      * An entry not asked on is folded into the nearest asked row of the visit: the one before it, else the one after.
      * A visit never asked on is one row, its first entry, holding every purchase.
    A row keeps its own fields (options, marks, call) at its own place. The entries folded into it are kept whole, as
    sent, in "repeats", and its "taken" then lists its own and their purchases.
    A mod whose calls have a "src" lists every purchase, so an entry's purchases are its own "taken" and nothing else.
    An older mod often sends "taken": [] after a buy, so its purchases also count the ids that left the stock before the
    next log entry, when that is a shop entry of the floor showing only ids this one showed. The stock also shrinks
    when such a mod hides what the player can no longer afford, so on a floor in `run_picks` ({floor: ids the run file
    shows bought}) a stock difference counts only when the run file confirms the buy. A buy the run file shows that no
    entry claims is placed on the last row that offered it.
    An entry that folding leaves next to a different one gets "apart": true: the run page (js/run-help.js) must not
    take it for a repeat of the one before it. Everything else is passed on untouched.

    `visits` (a dict) gets, by id() of a row that has folded entries or shares its visit with another row, what
    _help_used needs: "src" (some entry of the visit had a call with a "src", so the mod lists every purchase), "ids"
    (every option id of the visit), "split" (the visit has several rows, so the run file's buys, which are for the
    whole visit, are not all read into one), "own" (the logged "taken" of the row's own entry, None when it lists none;
    all an asked row of a "src" visit is judged on) and, for an older mod: "judge" (the purchases the row is judged on:
    those of its own entry and the ones folded after it, or of every entry for a row not asked on, as far as the run
    file confirms them, else as logged; None when neither can say), "placed" (run file buys put on this row) and
    "unsure" (a buy may be missing from "judge", so the row can be followed but never "not followed").
    """
    run_picks = run_picks or {}
    floors = {}  # floor: indexes of its shop entries, in log order
    for i, e in enumerate(entries):
        if isinstance(e, dict) and e.get("kind") == "shop" and _help_int(e.get("floor"), 0, 200):
            floors.setdefault(e["floor"], []).append(i)
    holder = {}  # index of a folded entry: index of its row
    built = {}   # index of a row that has folded entries or shares its visit: (row dict, what goes into `visits`)
    for floor, members in floors.items():
        offered = [i for i in members if _help_shop_ids(entries[i])]
        rows = [i for i in offered if entries[i].get("asked") is not False] or (offered or members)[:1]
        groups = {r: [r] for r in rows}
        for i in members:
            if i not in groups:
                row = max((r for r in rows if r < i), default=rows[0])
                groups[row].append(i)
                holder[i] = row
        split = len(rows) > 1
        picks = run_picks.get(floor)
        src = any(isinstance(entries[i].get("call"), dict) and "src" in entries[i]["call"] for i in members)

        def logged(i):
            """The "taken" list of entry `i` as sent; None when it has none."""
            listed = entries[i].get("taken")
            return [t for t in listed if isinstance(t, str)] if isinstance(listed, list) else None

        def gone(i):
            """The ids that left the stock after entry `i` of an older mod."""
            if src or i + 1 not in members:
                return []
            before, after = _help_shop_ids(entries[i]), _help_shop_ids(entries[i + 1])
            if not (after and after <= before):
                return []
            return [x for x in _help_raw_ids(entries[i]) if x in before - after]

        def bought(i):
            """The purchases of entry `i`; None when it has no "taken" list."""
            listed = logged(i)
            if listed is None:
                return None
            return list(dict.fromkeys([x for x in gone(i) if picks is None or x in picks] + listed))

        ids = set().union(*(_help_shop_ids(entries[i]) for i in members))
        placed, unplaced = {r: [] for r in rows}, False
        if not src and picks is not None:
            claimed = {x for i in members for x in gone(i) + (logged(i) or [])}
            for x in sorted(picks - claimed):
                at = [r for r in rows if any(x in _help_shop_ids(entries[i]) for i in groups[r])]
                if at:
                    placed[at[-1]].append(x)
                else:
                    unplaced = True
        for r, group in groups.items():
            if not split and len(group) == 1:
                continue
            lists = [x for x in (bought(i) for i in sorted(group)) if x is not None]
            row = dict(entries[r])
            if len(group) > 1:
                row["repeats"] = [entries[i] for i in group[1:]]  # whole: their values etc.
            row.pop("taken", None)
            if lists:
                row["taken"] = list(dict.fromkeys(t for x in lists for t in x))
            asked = any(entries[i].get("asked") is not False for i in group)
            if asked:
                row["asked"] = True
            after = [i for i in sorted(group) if i >= r or not asked]
            judge, unsure = None, False
            if picks is not None:
                judge = [x for i in after for x in gone(i) + (logged(i) or []) if x in picks] + placed[r]
                unsure = unplaced and r == rows[-1]
            elif logged(r) is not None:
                judge = [x for i in after for x in logged(i) or []]
                unsure = any(gone(i) for i in after)
            built[r] = row, {"src": src, "ids": ids, "split": split, "own": bought(r) if src else None,
                             "judge": judge, "placed": placed[r], "unsure": unsure}
    out, position = [], {}
    for i, e in enumerate(entries):
        if i in holder:
            continue
        position[i] = len(out)
        if i in built:
            e, info = built[i]
            if visits is not None:
                visits[id(e)] = info
        out.append(e)
    for i, n in position.items():
        before = holder.get(i - 1, i - 1)  # the row that now holds what was logged just before this one
        if n and position.get(before) != n - 1 and isinstance(out[n], dict) and out[n].get("kind") != "shop":
            out[n] = dict(out[n], apart=True)
    return out


def help_run_name(data, steam_id=None):
    """Which run a log line is about: the Steam id when known, the run's seed and start time."""
    return f"steam_id={steam_id or 'unknown'} seed={data.get('seed')!r} start_time={data.get('start_time')!r}"


# Relics whose AfterObtained (the game's Models/Relics) hands over, removes or transforms something, so the run file
# shows items on that floor that were not bought: cards added (curses included) or transformed, cards removed from
# the deck, potions, relics. Read by _shop_bought; tests/test_ingest.py checks the list against the decompile.
PICKUP_RELICS = {kind: frozenset(f"RELIC.{r}" for r in names.split()) for kind, names in {
    "card": "ARCANE_SCROLL ARCHAIC_TOOTH ASTROLABE BLOOD_SOAKED_ROSE BYRDINE BYRDPIP CALLING_BELL CLAWS CURSED_PEARL "
            "DISTINGUISHED_CAPE DOLLYS_MIRROR DOWSING_ROD DUSTY_TOME GLASS_EYE HEFTY_TABLET JEWELRY_BOX KALEIDOSCOPE "
            "LARGE_CAPSULE LEAD_PAPERWEIGHT LEAFY_POULTICE LOST_COFFER MASSIVE_SCROLL NEOWS_BONES NEOWS_SACRIFICE "
            "NEOWS_TORMENT NEW_LEAF ORRERY PAELS_HORN PANDORAS_BOX PRESERVED_FOG SCROLL_BOXES SEA_GLASS "
            "SERE_TALON STORYBOOK TANXS_WHISTLE",
    "removal": "BIIIG_HUG EMPTY_CAGE PAELS_TOOTH PRECARIOUS_SHEARS PRECISE_SCISSORS PRESERVED_FOG",
    "potion": "ALCHEMICAL_COFFER CAULDRON LOST_COFFER NEOWS_SACRIFICE PHIAL_HOLSTER",
    "relic": "CALLING_BELL LARGE_CAPSULE NEOWS_BONES SMALL_CAPSULE TOUCH_OF_OROBAS TOY_BOX",
}.items()}


def _list(value):
    return value if isinstance(value, list) else []


def _ids(value):
    """The non-empty strings of a list; a run file can hold anything."""
    return [v for v in _list(value) if isinstance(v, str) and v]


def _listed_buys(data, ps, key):
    """The purchases a shop node lists under `key` (bought_potions or bought_relics), as a Counter: the game adds to
    it at each purchase and leaves it out when empty, so a potion or relic obtained there and not listed was given.
    None for a multiplayer node with nothing listed: multiplayer saves can lack the list after a purchase, so what was
    bought is unknown and every obtained item is read as bought."""
    listed = Counter(_ids(ps.get(key)))
    if not listed and len(_list(data.get("players"))) > 1:
        return None
    return listed


# The least a shop can ask for a potion: a Common at 0.95, under Membership Card and The Courier together.
CHEAPEST_POTION = 19


def _cauldron_potions(data, ps):
    """For a multiplayer shop node that got a Cauldron and lists no bought_potions: (bought, given), what is proven
    of the potions obtained there; None for any other node. The Cauldron's five are free rewards (Cauldron.cs) that
    the run file does not tell from purchases, so only a copy past five of one potion is proven bought (bought, a
    Counter), and all are proven given (given) when less gold went out than any potion costs."""
    if len(_list(data.get("players"))) <= 1 or data.get("game_mode") == "blitz" or _ids(ps.get("bought_potions")):
        return None
    if not any(r["choice"] == "RELIC.CAULDRON" and r.get("was_picked") for r in shop_prices_seed.relic_rows(ps)):
        return None
    taken = Counter(_ids([c.get("choice") for c in _list(ps.get("potion_choices"))
                          if isinstance(c, dict) and c.get("was_picked")]))
    out = sum(_plain_number(ps.get(key)) for key in ("gold_spent", "gold_lost", "gold_stolen"))
    given = out < CHEAPEST_POTION
    return (Counter() if given else taken - Counter(dict.fromkeys(taken, 5))), given


def _shop_declined(data, ps, held, *, last):
    """(potions, relics): how many of a solo shop node's first unpicked rows are reward screen offers the player
    declined, not items left on the shelf; relics is True when no unpicked relic was on a shelf.

    The game records a declined reward when its screen closes and what is left on the shelf only on leaving the
    room (MerchantSynchronizer.OnMerchantExited), so declines come first. The only reward screen a standard shop
    can raise is Cauldron's: five potions (Cauldron.cs). The shelf has three, restocked after each purchase with
    The Courier. A count that does not come out exactly is left alone, as with another mod's larger shelf. The
    run's last node may never have been left, so it may list no shelf at all. Blitz shelf items are recorded
    apart (BlitzMerchantChoices), so every unpicked potion or relic there was a reward offer. Multiplayer saves
    lack the purchase lists, so nothing is taken out of them."""
    if len(_list(data.get("players"))) > 1:
        return 0, False
    potions = [c for c in _list(ps.get("potion_choices")) if isinstance(c, dict) and c.get("choice")]
    left = sum(not c.get("was_picked") for c in potions)
    if data.get("game_mode") == "blitz":
        return left, True
    if not any(r["choice"] == "RELIC.CAULDRON" and r.get("was_picked") for r in shop_prices_seed.relic_rows(ps)):
        return 0, False
    bought = len(_list(ps.get("bought_potions")))
    shelf = 3 if "RELIC.THE_COURIER" in held else 3 - bought
    if "RELIC.SOZU" in held:       # a potion "taken" under Sozu is recorded nowhere, so only the shelf tells
        declined = left - shelf
        return (declined if not last and 0 <= declined <= 5 else 0), False
    declined = 5 - (len(potions) - left - bought)
    exact = 0 <= declined <= left and (left - declined == shelf or (last and left == declined))
    return (declined if exact else 0), False


def _shop_buys(data, local_idx, picked_at):
    """{floor: {"ids": [...], "potionsSure": bool}} of what the local player's run node shows bought at each shop, by the
    mod's floor numbering (the node's index + 1): the cards in `picked_at` (_help_run_picks), bought_relics,
    bought_potions and "CARD_REMOVAL" when a card was removed. A multiplayer node that lists no relics or no potions
    gives the relic_choices or potion_choices picked instead (_listed_buys).
    "potionsSure" is True when the potions are purchases only, so none can be a pickup relic's."""
    buys, floor = {}, 0
    for act in data.get("map_point_history", []):
        if not isinstance(act, list):
            continue
        for node in act:
            floor += 1
            if _node_type(node, "") != "shop":
                continue
            ps = player_stats_at(node, local_idx)

            def picked(key):
                return _ids([c.get("choice") for c in _list(ps.get(key)) if isinstance(c, dict) and c.get("was_picked")])
            def bought(key, choices):
                listed = _listed_buys(data, ps, key)
                return picked(choices) if listed is None else _ids(ps.get(key))
            relics = bought("bought_relics", "relic_choices")
            cauldron = _cauldron_potions(data, ps)
            potions = bought("bought_potions", "potion_choices") if cauldron is None else list(cauldron[0])
            removal = ["CARD_REMOVAL"] if ps.get("cards_removed") else []
            ids = _ids(picked_at.get(floor)) + relics + potions + removal
            buys[floor] = {"ids": list(dict.fromkeys(ids)),
                           "potionsSure": cauldron is not None or _listed_buys(data, ps, "bought_potions") is not None}
    return buys


def _buy_kind(item):
    if item == "CARD_REMOVAL":
        return "removal"
    return "relic" if item.startswith("RELIC.") else "potion" if item.startswith("POTION.") else "card"


def _shop_bought(bought, stock, potions_sure):
    """The part of a floor's run-file buys (_shop_buys) that the mod's purchase list should hold: cards only when in the
    shop's `stock`, and nothing of a kind a bought pickup relic also hands over (the pickup relic itself stays, and so
    do potions when `potions_sure`)."""
    extra = {kind for kind, relics in PICKUP_RELICS.items() if relics & set(bought)}
    if potions_sure:
        extra.discard("potion")
    pickups = frozenset().union(*PICKUP_RELICS.values())
    return [i for i in bought if i in pickups or (_buy_kind(i) not in extra and (_buy_kind(i) != "card" or i in stock))]


def help_disagreements(help_used, buys):
    """
    Where the mod's own "taken" and the run file (`buys`, from _shop_buys) differ; returns a list of problems. These are
    about what was recorded, not parser invariants: (a) a card screen where the mod saw something taken and the run file
    shows nothing; per shop floor, (b) an item the mod lists that the run file lacks, where the run file lists that
    shop's cards, and (c) a purchase the run file shows that the mod does not list, where every shop entry with a
    "modTaken" has a call with a "src" (the mod then lists every purchase).
    """
    bad, shops = [], {}
    for n, e in enumerate(help_used):
        if e["kind"] == "shop":
            shops.setdefault(e["floor"], []).append(e)
        elif e.get("takenFrom") == "run" and e.get("modTaken") and not e.get("taken"):
            bad.append(f"help[{n}] {e['kind']} floor {e['floor']}: the mod saw {e['modTaken']} taken, the run file shows nothing")
    if not shops:
        return bad
    for floor, entries in shops.items():
        folded = [r for e in entries for r in _list(e.get("repeats")) if isinstance(r, dict)]
        mod = list(dict.fromkeys([i for e in entries for i in e.get("modTaken", [])]
                                 + [i for r in folded for i in _ids(r.get("taken"))]))
        floor_buys = buys.get(floor) or {"ids": [], "potionsSure": False}
        bought = floor_buys["ids"]
        if any(e.get("takenFrom") == "run" for e in entries) or len(entries) > 1 and bought:
            extra = [i for i in mod if i != HELP_SKIP and i not in bought]
            if extra:
                bad.append(f"shop floor {floor}: the mod lists {extra} bought, the run file does not")
        calls = [e.get("call") or e.get("callRaw") for e in entries if "modTaken" in e]
        if calls and all(isinstance(c, dict) and "src" in c for c in calls):
            stock = {o["id"] for e in entries for o in e["options"]}.union(*(_help_shop_ids(r) for r in folded))
            missing = [i for i in _shop_bought(bought, stock, floor_buys["potionsSure"]) if i not in mod]
            if missing:
                bad.append(f"shop floor {floor}: the run file shows {missing} bought, the mod does not list it")
    return bad


def help_violations(help_used):
    """
    Invariants run.help must hold; returns a list of problems (empty when fine):
    (a) an unmerged repeat: a shop entry not asked on beside another shop entry of its floor (see _merge_shop_repeats),
    or adjacent card or grid entries of one floor, the second's ids a subset of the first's (unless it is "apart"),
    (b) a "followed" verdict on an entry
    with no recorded pick ("taken" missing or empty; a shop's empty list means nothing was bought, which is fine).
    """
    bad, shops = [], Counter(e["floor"] for e in help_used if e["kind"] == "shop")
    for n, e in enumerate(help_used):
        # a shop visit that bought nothing records taken [] on purpose; anything else needs a pick
        if "followed" in e and not e.get("taken") and not (e["kind"] == "shop" and e.get("taken") == []):
            bad.append(f"help[{n}] {e['kind']} floor {e['floor']}: followed={e['followed']} but nothing taken")
        if e["kind"] == "shop":
            if e.get("asked") is False and shops[e["floor"]] > 1:
                bad.append(f"help[{n}] shop floor {e['floor']}: repeat of the shop visit, not asked on")
        elif n and e["kind"] in ("card", "grid") and not e.get("apart"):
            p = help_used[n - 1]
            if (p["kind"], p["floor"]) == (e["kind"], e["floor"]):
                ids = {o["id"] for o in e["options"]}
                if ids <= {o["id"] for o in p["options"]}:
                    bad.append(f"help[{n}] {e['kind']} floor {e['floor']}: repeat of the previous entry's options")
    return bad


def _help_every(data: dict) -> bool:
    """True when the mod logged every draft screen when it opened: a card, shop or grid entry of the raw help log has an
    explicit asked true/false. An older mod logged only clicked screens and sent no "asked", so those runs read as all asked."""
    reported = data.get("slay_my_stats_mod")
    entries = reported.get("help") if isinstance(reported, dict) else None
    return isinstance(entries, list) and any(
        isinstance(e, dict) and e.get("kind") in ("card", "shop", "grid") and isinstance(e.get("asked"), bool)
        for e in entries[:MAX_HELP])


def _help_run_choices(data: dict, local_idx: int) -> dict:
    """{(floor, kind): what the run file shows the local player chose} for the "ancient", "rest" and "event" screens,
    as bare ids by the mod's floor numbering. The game writes these for each player from what ran: the ancient
    option chosen when the event ends (AncientEventModel.UpdateRunHistory), a rest site option only when it succeeded
    (RestSiteSynchronizer), an event option as it runs (EventSynchronizer); a reload restores the history of the save.
    A multiplayer event gets no key: a shared one records the party's vote, and the run file does not say which are
    shared."""
    out, floor = {}, 0
    solo = len(_list(data.get("players"))) <= 1
    for act in data.get("map_point_history", []):
        for node in act if isinstance(act, list) else []:
            floor += 1
            ps = player_stats_at(node, local_idx)

            def rows(key):
                return [c for c in _list(ps.get(key)) if isinstance(c, dict)]
            titles = _ids([(c.get("title") or {}).get("key") for c in rows("event_choices")
                           if isinstance(c.get("title"), dict)])
            # the relic, which for a Sea Glass is in the title: its TextKey is a character
            out[floor, "ancient"] = {_ancient_relic_id(c).removeprefix("RELIC.") for c in rows("ancient_choice")
                                     if c.get("was_chosen") and isinstance(c.get("TextKey"), str)
                                     and isinstance(c.get("title") or {}, dict)} - {""}
            out[floor, "rest"] = set(_ids(ps.get("rest_site_choices")))
            if solo:
                keys = {k.removesuffix(".title") for k in titles}
                # an option that offers a relic is logged by the mod as the relic id, the end of the key
                out[floor, "event"] = keys | {k.rpartition(".options.")[2] for k in keys if ".options." in k}
    return out


def _help_run_taken(entry: dict, chosen: dict) -> None:
    """The mod keeps the first option clicked on a room screen, even one that then did not happen (a follow-up screen
    cancelled, or the game left and reloaded). Where the run file lacks that option and shows exactly one other option
    of the same screen, that one is "taken" ("takenFrom" "run") and the mod's stays as "modTaken"."""
    taken, options = entry.get("taken"), entry.get("options")
    ran = chosen.get((entry["floor"], entry["kind"]))
    if not ran or not isinstance(taken, str) or not isinstance(options, list):
        return
    ids = [i for i in (o.get("id") if isinstance(o, dict) else o for o in options) if isinstance(i, str)]

    def happened(i):
        return i in ran or i.removeprefix("RELIC.") in ran
    other = {i for i in ids if happened(i)}  # a rest screen lists MEND once for each player it can mend
    if taken in ids and not happened(taken) and len(other) == 1:
        entry["modTaken"], entry["taken"], entry["takenFrom"] = taken, other.pop(), "run"


def _help_used(data: dict, cards_offered: dict | None = None, maps: list | None = None,
               local_idx: int = 0) -> list[dict]:
    """
    Each card, shop, grid and map screen the mod logged a suggestion call for,
    from "slay_my_stats_mod"."help" (max MAX_HELP entries), as the mod sends it.
    The shop entries of one visit (the mod logs one per stock change after a
    purchase) are sorted into rows first, see _merge_shop_repeats.
    A card, shop or grid entry has "asked": true when the player clicked the
    yellow question-mark button on that screen, false when the mod only logged
    what it would have said; a missing "asked" (older mods) means true and comes
    back as true (the run then lacks "helpEvery", see _help_every). Only asked entries count as help asked for. Entries may also
    carry "askedDiffers" (object) and "error" (string), kept (trimmed) and not
    shown. Map entries have no "asked".

        {"kind": "card" | "shop" | "grid", "floor": 12, "asked": true,
         "options": ["CARD.A", {"id": "CARD.B", "upgrade": 1, "mark": "green"}],
         "skip": true, "taken": ["CARD.B"],
         "call": {"model": 1764800000, "pick": 1, "bars": 2, "conf": 0.52,
                  "take": [0.18, 0.52], "skip": 0.31}}
        {"kind": "map", "floor": 12, "act": 0, "options": [[5, 2], [5, 4]],
         "elites": [5, 4], "safe": [5, 2], "shop": [5, 2],
         "warned": [[7, 3, "red"]], "taken": [5, 2]}

    An option is a bare id when it has no upgrade and no mark; "mark" is
    green (recommended), yellow (soft recommendation) or red (said not to).
    "skip" is true only on a card screen where skipping was the suggestion.
    "taken" is optional: ids gained, ["SKIP"] for a skipped reward, [] where
    nothing was gained; a map's is the [row, col] chosen. "elites"/"safe" are
    the next node of each shown route, "shop" the first step of the way to the
    nearest shop (a soft, yellow, recommendation), "warned" the elites the hint
    warned about further on. A card entry's optional "call" is the pick model's
    one suggestion on that screen: "model" its `built`, "pick" -1 for Skip or the
    index into "options", "bars" 1-3, "conf" its confidence, "take" the chance of
    taking each option and "skip" the chance of skipping. An entry's optional
    "rules" (string, at most MAX_HELP_RULES characters) names the advice file the
    mod's marks came from ("advice.<hash>.json", or "built-in:<rev>"); kept as
    "rules" with every character outside A-Z a-z 0-9 _ . - turned into "." (the
    upload check refuses the rest, so "built-in:<rev>" is kept as "built-in.<rev>"),
    dropped when it is not a string. An entry's optional "build" (string) is the
    fingerprint of the mod's advice code and its optional "commit" (string) the git
    commit the mod was built from, both kept the same way. None is shown on the site.

    Every field of an entry the above does not read is kept as the mod sent it (_help_extras: party, pick1,
    the grid and shop "values" {model, need, take, bars}, a map's hp / maxHp / band / eliteChecks, an "ancient"
    entry's encounter / suggestion / weight / weights / bars / source / belowCut / reason / missing / taken ...),
    and so is every field of a "call" (path, model_pick, model_bars, barred, rule, trigger ...); a call that
    fails the checks is kept apart as "callRaw". Any entry kind is kept: "ancient" (the Neow / Ancient relic
    screen) is copied whole with no reading added. Absent stays absent; false, 0 and empty lists stay. Which fields
    the mod writes is checked against HelpLog.cs by a test (infra/tests/test_ingest.py). The site's own page
    (js/run-help.js) shows card, shop, grid and map entries only; the rest is for the owner's study (run database).

    Anything that isn't this shape is dropped; this never raises. Each entry
    comes back with the marks and picks as sent (so "followed" can be recounted
    with another rule) plus the reading of it:

      "taken"      what was taken, as a list of ids (["SKIP"] when a reward was
                   skipped), or [row, col] on the map; left off when unknown.
                   The run file is trusted where it can be joined: card rewards
                   and shop buys come from the run's own card choices at that
                   floor, the map move from the path walked. The mod's own
                   "taken" is used where the run file cannot say (a grid: a
                   removal, upgrade or transform; a map whose path is missing)
                   and kept as "modTaken" whenever it was sent.
      "takenFrom"  "run" or "mod". An "ancient", "rest" or "event" entry has
                   it only where the run file overrode the mod's "taken" (_help_run_taken)
      "tookMarks"  the mark of each thing taken ("green", "yellow", "red",
                   "none" for an unmarked one, "skip" for a skip), no repeats
      "tookRed"    something we said not to was taken (map: a red-warned elite
                   is on the path walked)
      "followed"   took what we recommended; left off when nothing was
                   recommended or what was taken isn't known
      "call"       the pick model's recorded suggestion, as sent; a "call" that
                   is malformed in any part is dropped, the entry stays
      "followedCall"  took the call's pick (["SKIP"] taken for a call of Skip);
                   only where "call" is kept and "taken" is known

    DRAFT READINGS, for the owner to approve:
      * "skip": true counts as a recommendation to skip: skipping follows it.
      * map: recommended = the next node of either shown route (elites, safe)
        or the way to the shop (yellow); said not to = a red "warned" elite on
        the path walked.
      * an entry with nothing marked and no skip has no recommendation, so no
        "followed"; an entry with only red marks has none either (it can still
        have "tookRed").
      * "followedCall": taking the suggested card counts, as does skipping when
        Skip was suggested; taking another card or any other reward does not.
    Also a reading, not from the owner: taking a yellow counts as followed even
    with a green on offer (rule to be tuned).
    """
    reported = data.get("slay_my_stats_mod")
    entries = reported.get("help") if isinstance(reported, dict) else None
    if not isinstance(entries, list):
        return []
    offered_at, picked_at, rewarded_at = _help_run_picks(cards_offered or {})
    paths = {m["act"]: m["path"] for m in (maps or []) if isinstance(m, dict) and m.get("path")}
    chosen = _help_run_choices(data, local_idx)
    out = []
    visits = {}  # shop rows of a visit with several entries: how to read and judge them (_merge_shop_repeats)
    run_picks = {floor: set(picked_at.get(floor, [])) for floor in offered_at}
    for e in _merge_shop_repeats(entries, run_picks, visits)[:MAX_HELP]:
        if not isinstance(e, dict) or not (isinstance(e.get("kind"), str) and _HELP_KEY.fullmatch(e["kind"])):
            continue
        floor = e.get("floor")
        if not _help_int(floor, 0, 200):
            continue
        raw = e.get("options") if isinstance(e.get("options"), list) else []
        kind = e["kind"]
        entry = {"kind": kind, "floor": floor}
        rules = e.get("rules")  # which advice file the mod used: its name, or "built-in:<rev>" (kept as "built-in.<rev>")
        if isinstance(rules, str) and rules:
            entry["rules"] = _HELP_RULES_UNSAFE.sub(".", rules)[:MAX_HELP_RULES]
        build = e.get("build")  # fingerprint of the mod's advice code (AdviceIdentity.Build), so a replay compares like with like
        if isinstance(build, str) and build:
            entry["build"] = _HELP_RULES_UNSAFE.sub(".", build)[:MAX_HELP_RULES]
        commit = e.get("commit")  # git commit the mod was built from: says what the code was, never used to match
        if isinstance(commit, str) and commit:
            entry["commit"] = _HELP_RULES_UNSAFE.sub(".", commit)[:MAX_HELP_RULES]
        if kind == "map":
            act = e.get("act")
            if not _help_int(act, 0, 40):
                continue
            options = [c for c in (_help_coord(o) for o in raw[:MAX_HELP_OPTIONS]) if c]
            if not options:
                continue
            entry["act"] = act
            entry["options"] = options
            for key in ("elites", "safe", "shop"):
                at = _help_coord(e.get(key))
                if at and at in options:
                    entry[key] = at
            warned = []
            for w in (e.get("warned") if isinstance(e.get("warned"), list) else [])[:MAX_HELP_OPTIONS]:
                at = _help_coord(w[:2]) if isinstance(w, list) and len(w) == 3 else None
                if at and w[2] in _HELP_MARKS:
                    warned.append([at[0], at[1], w[2]])
            if warned or isinstance(e.get("warned"), list):  # [] stays [] (the mod always writes it)
                entry["warned"] = warned
            mod_taken = _help_coord(e.get("taken"))
            if mod_taken in options:
                entry["modTaken"] = mod_taken
            path = [c for c in (paths.get(act) or []) if isinstance(c, list)]
            walked = next((c for c in path if c in options), None)
            taken, source = (walked, "run") if walked else (entry.get("modTaken"), "mod")
            green = [entry[k] for k in ("elites", "safe") if k in entry]
            yellow = [entry["shop"]] if "shop" in entry else []
            if taken:
                entry["taken"], entry["takenFrom"] = taken, source
                mark = "green" if taken in green else "yellow" if taken in yellow else "none"
                entry["tookMarks"] = [mark]
                if green or yellow:
                    entry["followed"] = mark != "none"
            # said not to: only the path walked can say; the mod's own path is
            # all the run file has for the map, so this is from "maps".
            if taken and path:
                entry["tookRed"] = any(w[2] == "red" and [w[0], w[1]] in path for w in warned)
                entry["tookMarks"] += ["red"] if entry["tookRed"] else []
            _help_extras(e, entry, _HELP_HANDLED_MAP)  # hp, maxHp, band, eliteChecks, ...
            if "call" in entry and "taken" in entry:
                done = _help_followed_call(entry)
                if done is not None:
                    entry["followedCall"] = done
            out.append(entry)
            continue
        if kind not in ("card", "shop", "grid"):
            # any other kind ("ancient" is the Neow / Ancient relic screen): kept whole, nothing read into it
            _help_extras(e, entry, {"kind", "floor", "rules", "build", "commit"})
            _help_run_taken(entry, chosen)
            done = _help_followed_call(entry)
            if done is not None:
                entry["followedCall"] = done
            out.append(entry)
            continue
        options = _help_card_options(raw)
        if not options:
            continue
        entry["options"] = options
        entry["asked"] = e.get("asked") is not False  # missing (older mods) means the player clicked ?
        differs = e.get("askedDiffers")
        if isinstance(differs, dict):
            # "marks" is a list (a mark or null per option); the others are scalars
            entry["askedDiffers"] = {k: (v if isinstance(v, (bool, int, float)) else _help_json(v)[1])
                                     for k, v in list(differs.items())[:MAX_HELP_OPTIONS]
                                     if isinstance(k, str) and _HELP_KEY.fullmatch(k)
                                     and (isinstance(v, (bool, int, float, str)) or isinstance(v, list))}
        if isinstance(e.get("error"), str) and e["error"]:
            entry["error"] = e["error"][:MAX_HELP_TEXT]
        skip =kind == "card" and e.get("skip") is True
        if skip:
            entry["skip"] = True
        ids = [o["id"] for o in options]
        call = _help_call(e.get("call"), len(options)) if (kind == "card" or (kind in ("shop", "grid") and isinstance(e.get("call"), dict) and "src" in e["call"])) and len(options) == len(raw[:MAX_HELP_OPTIONS]) else None
        if call:
            entry["call"] = call
        elif "call" in e:  # a call that fails the checks (or on a shop/grid): kept as sent, apart, never read
            ok, kept = _help_json(e["call"])
            if ok:
                entry["callRaw"] = kept
        mod_taken = None
        visit = visits.get(id(e), {})
        shown = visit.get("ids", set()) | set(ids)  # a row also shows what was bought from the entries folded into it
        all_purchases = kind == "shop" and bool(visit.get("src") or isinstance(e.get("call"), dict) and "src" in e["call"])

        def listed(items):
            return list(dict.fromkeys(t for t in items[:MAX_HELP_OPTIONS] if isinstance(t, str)
                                      and (all_purchases and _HELP_KEY_ID.fullmatch(t) or t in shown or t == HELP_SKIP)))
        if isinstance(e.get("taken"), list):
            # A shop with a shown call lists every purchase (cards, relics, potions, "CARD_REMOVAL"), kept whole; elsewhere only the offered ids
            mod_taken = listed(e["taken"])
            entry["modTaken"] = mod_taken
        taken = source = None
        if kind in ("card", "shop") and set(ids) & offered_at.get(floor, set()) and not visit.get("split"):
            screens = rewarded_at.get(floor, []) if kind == "card" else []  # a card screen's picks, never buys
            got = [i for i in dict.fromkeys(picked_at.get(floor, []) + screens) if i in shown]
            taken, source = (got if got or kind == "shop" else [HELP_SKIP]), "run"
        elif mod_taken is not None:
            taken, source = mod_taken, "mod"
        if visit.get("split") and visit["placed"]:  # run file buys put on this row
            taken, source = list(dict.fromkeys((taken or []) + listed(visit["placed"]))), "run"
        if taken is not None:
            entry["taken"], entry["takenFrom"] = taken, source
            marks = {o["id"]: o.get("mark", "none") for o in options}
            took = ["skip" if t == HELP_SKIP else marks.get(t, "none") for t in taken]
            entry["tookMarks"] = list(dict.fromkeys(took))
            entry["tookRed"] = "red" in took
            # an empty list on a card or grid screen is no choice to judge; only a shop's empty list means "bought nothing"
            judged = bool(taken) or kind == "shop"
            purchases = mod_taken if mod_taken is not None else taken
            unsure = False
            if all_purchases:
                # a mod that lists every purchase is judged on what it logged; an asked row of a visit with several
                # entries on its own entry's, never on folded ones
                if visit and entry["asked"]:
                    purchases = listed(visit["own"]) if visit["own"] is not None else None
                else:
                    purchases = mod_taken
                judged = purchases is not None
                took = [marks.get(t, "none") for t in purchases or []]
            elif kind == "shop" and visit:
                judged, unsure = visit["judge"] is not None, visit["unsure"]
                took = [marks.get(t, "none") for t in visit["judge"] or []]
            if judged and (skip or any(o.get("mark") in ("green", "yellow") for o in options)):
                followed = (skip and HELP_SKIP in taken) or any(m in ("green", "yellow") for m in took)
                if followed or not unsure:
                    entry["followed"] = followed
            if call and kind == "shop" and "src" in call:
                done = _shop_followed_call(call, e.get("bot"), ids, purchases)
                if done is not None:
                    entry["followedCall"] = done
            elif call and judged:
                entry["followedCall"] = taken == [HELP_SKIP] if call["pick"] < 0 else ids[call["pick"]] in taken
        _help_extras(e, entry, _HELP_HANDLED)  # party, pick1, values, ...
        out.append(entry)
    for entry in out:
        if "followedCall" in entry and not _help_call_judged(entry):
            del entry["followedCall"]
    return out


def party_seats(data: dict, players: list, local_idx: int) -> list:
    """Gameplay history by roster position. Missing seats never reuse another player's stats."""
    seats = [None] * len(players)
    if not 2 <= len(players) <= 8:
        return seats
    history = [node for act in data.get("map_point_history", []) if isinstance(act, list) for node in act]
    for slot, player in enumerate(players):
        if slot == local_idx:
            continue
        try:
            timeline = extract_timeline(data, slot, strict_seat=True)
            seat = {"timeline": timeline}
            if history and all(len(node.get("player_stats") or []) > slot and
                               isinstance(node["player_stats"][slot], dict) for node in history):
                deck = [{"id": c["id"], "upgrade": c.get("current_upgrade_level", 0),
                         **({"props": roll} if (roll := _card_roll(c)) else {})}
                        for c in player.get("deck", []) if c.get("id")]
                relics = [{"id": r["id"]} for r in player.get("relics", []) if r.get("id")]
                seat.update(finalDeck=deck, finalRelics=relics, **extract_deck_history(data, player, slot))
                if "deck" not in player:
                    seat.pop("deckAdded")
                if "relics" not in player:
                    seat.pop("relicsAdded")
            seats[slot] = seat
        except (ValueError, TypeError, KeyError, AttributeError, IndexError):
            continue
    return seats


class RunRejected(ValueError):
    """A history the parser refuses to publish; `reason` is a short code safe to log."""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


_NO_MODEL = ("", "NONE.NONE", "NONE.none")


def _model_or_none(value):
    """A model id from the save, or None when it is missing, not a string or the game's "none"."""
    return value if isinstance(value, str) and value not in _NO_MODEL else None


def run_end(data: dict) -> dict:
    """How the run ended, from the raw history (RunHistoryUtilities.CreateRunHistoryEntry).

    room_type / room_id are the last room of the last map point; killed_by_* are what the
    game recorded (a combat room or an event). A value the save lacks stays None: never
    False or "".
    """
    abandoned = data.get("was_abandoned")
    acts = data.get("map_point_history")
    last_act = acts[-1] if isinstance(acts, list) and acts else None
    last_node = last_act[-1] if isinstance(last_act, list) and last_act else None
    rooms = last_node.get("rooms") if isinstance(last_node, dict) else None
    room = rooms[-1] if isinstance(rooms, list) and rooms and isinstance(rooms[-1], dict) else {}
    return {
        "abandoned":           abandoned if isinstance(abandoned, bool) else None,
        "room_type":           room.get("room_type") if isinstance(room.get("room_type"), str) else None,
        "room_id":             _model_or_none(room.get("model_id")),
        "killed_by_encounter": _model_or_none(data.get("killed_by_encounter")),
        "killed_by_event":     _model_or_none(data.get("killed_by_event")),
    }


def parse_run_data(data: dict, steam_id: str | None = None, fallback_ts: int | None = None) -> dict:
    """
    parse_run() minus the file: takes an already-loaded .run JSON object, the
    local player's Steam ID (to pick them out of a multiplayer run) and the
    timestamp to fall back on if the file lacks start_time. The ingest Lambda
    calls this directly with the Steam ID it verified, since uploads arrive
    as JSON, not files at a save-folder path.
    """
    # In multiplayer, every player has their own entry and their own
    # player_stats at the matching index in each map node. Find the local
    # player by their Steam ID -- they are not necessarily index 0 -- and use
    # that same index for every per-player read below. Fall back to index 0 for
    # solo runs or when no Steam ID is available.
    players   = data.get("players") or [{}]
    local_idx = local_player_index(data, steam_id)
    player    = players[local_idx] if 0 <= local_idx < len(players) else players[0]

    # Use start_time if present; fall back to the filename (they should match).
    ts = data.get("start_time", fallback_ts)

    # Strip the "CHARACTER." prefix so we store just "IRONCLAD", "SILENT", etc.
    character = strip_prefix(player.get("character", ""), "CHARACTER.")

    # map_point_history is a list of acts. Each act is a list of nodes visited.
    # Summing the node counts across all acts gives total floors reached.
    map_history   = data.get("map_point_history", [])
    floor_reached = sum(len(act) for act in map_history if isinstance(act, list))

    # run_time is in seconds; convert to minutes rounded to 1 decimal place.
    run_time_min = round(data.get("run_time", 0) / 60, 1)

    # Count cards and relics by counting list entries that have a non-empty "id".
    cards  = len([c for c in player.get("deck",   []) if c.get("id")])
    relics = len([r for r in player.get("relics", []) if r.get("id")])

    # Count generic starter cards. The starter variants are named CARD.STRIKE_<CHAR>
    # and CARD.DEFEND_<CHAR>, so we match the prefix exactly to exclude cards like
    # Pommel Strike, Meteor Strike, Ultimate Defend, etc.
    strikes = len([c for c in player.get("deck", []) if c.get("id", "").startswith("CARD.STRIKE_")])
    defends = len([c for c in player.get("deck", []) if c.get("id", "").startswith("CARD.DEFEND_")])

    char = character or "UNKNOWN"
    asc  = data.get("ascension")
    if not isinstance(asc, int) or isinstance(asc, bool):
        # The game always writes an int (RunHistory.Ascension); a silent 0 would put the run
        # in the wrong ascension, so a history without one is refused.
        raise RunRejected("ascension_missing" if asc is None else "ascension_not_int")
    run_won = bool(data.get("win", False))

    # Tally every card and relic offered to the local player, recording where each appeared.
    # cardsOffered / relicsOffered: { id: [{floor, type, enc}] }
    # A card taken on a choose-a-card screen is added as an offered and picked
    # entry from cards_gained (screen_picks): card_choices lists only the others.
    # A shop's card rows may carry "void" (no choice to be had, or no telling) or
    # "reward" (a reward screen's row, not for sale); see card_shelf.
    # restChoices: { HEAL: n, SMITH: n, ... } — count of each choice made at rest sites.
    cards_offered: dict[str, list] = {}
    event_cards_gained: dict[str, list] = {}
    relics_offered: dict[str, list] = {}
    # restChoices: { act (1-indexed): { choice: count } }
    rest_choices: dict[int, dict[str, int]] = {}
    floor_idx = 0
    hoarder = "MODIFIER.HOARDER" in _run_modifiers(data)
    events: list = []        # [event id, first option, grant tokens, choice history] per visit
    ancient_screens: list = []   # what each ancient's screen showed: {floor, act, enc, offers: [[relic, chosen]]}
    held_relics: set = set()     # obtained at an earlier node and not removed since
    gold_before = None           # what the previous node ended on
    multiplayer = len(players) > 1
    blitz = data.get("game_mode") == "blitz"
    chest_votes = _chest_votes(data) if multiplayer else {}
    walk = _walk_shops(data, local_idx, steam_id)
    shop_quotes = walk[0]
    logged, unused = shop_balance.logged_visits(data, local_idx)
    for why in unused:
        logging.getLogger("run").warning("shop log not used (start_time=%r): %s", ts, why)
    splits = _shop_splits(data, local_idx, walk, logged)
    maw_spent = False            # Maw Bank stops paying on the first purchase made while it is held
    shop_removals = 0            # card removals bought so far; each raises the next one's price
    shop_work = [shop_balance.MAX_RUN_WORK]    # what the whole-visit searches of this run may still do
    for act_idx, act in enumerate(map_history):
        if not isinstance(act, list):
            continue
        act_num = act_idx + 1
        for node in act:
            ntype = _node_type(node, "")
            rooms = node.get("rooms", [])
            enc   = rooms[0].get("model_id", "") if rooms else ""
            loc   = {"floor": floor_idx, "type": ntype, "enc": enc}
            ps    = player_stats_at(node, local_idx)  # local player only
            rtype = rooms[0].get("room_type", "") if rooms else ""
            entry_gold = 12 if "RELIC.MAW_BANK" in held_relics and not maw_spent else 0   # MawBank.cs
            split = splits.get(floor_idx) if ntype == "shop" else None
            # Which of this node's relics were chosen, handed over or out of reach (_node_relics).
            node_relics = _node_relics(
                ps=ps, ntype=ntype, rtype=rtype, enc=enc, held=held_relics, gold_before=gold_before,
                build=data.get("build_id"), blitz=blitz, multiplayer=multiplayer,
                chest=ntype == "treasure" or any(
                    isinstance(r, dict) and r.get("room_type") == "treasure" for r in rooms),
                vote=chest_votes.get(floor_idx), quotes=shop_quotes.get(floor_idx),
                entry_gold=entry_gold,
                logged=logged.get(floor_idx) if ntype == "shop" else None, hoarder=hoarder)
            if split is not None:
                # The shelf, the purchases, the reward screens and the free cards (card_shelf).
                for cid, picked in split["rewards"]:
                    cards_offered.setdefault(cid, []).append({**loc, "picked": picked, "reward": True})
                gold = _sure_of_end(_gold_range(ps, gold_before, entry_gold, held_relics, hoarder), ps)
                reach = _gold_reach(ps, gold_before, entry_gold, held_relics, hoarder)
                voids = ([left.void for left in split["left"]] if floor_idx in logged
                         else [_card_void(left, ps, gold, reach) for left in split["left"]])
                if "price_unknown" in voids or any(f.get("void") == "price_unknown" for _, f in node_relics):
                    voids, node_relics = _balance_voids(
                        data, ps, split, voids, node_relics, held=held_relics, rolls=walk[1].get(floor_idx),
                        removals=shop_removals, maw=entry_gold > 0, hoarder=hoarder, gold_before=gold_before,
                        budget=shop_work)
                # Lord's Parasol leaves nothing for sale, and gold that does not add up proves nothing: no
                # verdict either way. What the mod's shop log saw stands.
                if floor_idx not in logged and ("RELIC.LORDS_PARASOL" in held_relics
                                                or not _gold_told(ps, gold_before, entry_gold, held_relics)):
                    voids = ["price_unknown"] * len(voids)
                    node_relics = [
                        (rid, flags if flags.get("picked") else {"picked": False, "void": "price_unknown"})
                        for rid, flags in node_relics]
                for left, void in zip(split["left"], voids):
                    cards_offered.setdefault(left.card, []).append(
                        {**loc, "picked": False, **({"void": void} if void else {})})
                for cid in split["bought"]:
                    cards_offered.setdefault(cid, []).append({**loc, "picked": True})
                for cid in split["granted"]:
                    event_cards_gained.setdefault(cid, []).append({**loc, "picked": True})
                entries = [[cid, True] for cid in split["bought"] + split["granted"]
                           + [c for c, p in split["rewards"] if p]]
            else:
                # A Blitz shop: the cards in cards_gained are folded into the same tally as picks. An
                # entry the game already flagged as picked claims its copy of the buy first, then a
                # leftover unmarked entry is flipped to picked, and any buy that never appeared on a
                # screen becomes its own picked entry. Elsewhere, card_choices and the screen picks.
                bought = {}
                if ntype == "shop":
                    for cid in shop_prices_seed._card_ids(ps.get("cards_gained")):
                        bought[cid] = bought.get(cid, 0) + 1
                entries = _card_choice_rows(ps)
                entries += [[cid, True] for cid in screen_picks(
                    node, ps, blitz_start=data.get("game_mode") == "blitz" and floor_idx == 0, hoarder=hoarder)]
                for e in entries:                       # flagged picks claim first
                    if e[1] and bought.get(e[0]):
                        bought[e[0]] -= 1
                for e in entries:                       # then leftover unmarked shelf entries
                    if not e[1] and bought.get(e[0]):
                        bought[e[0]] -= 1
                        e[1] = True
                for cid, picked in entries:
                    cards_offered.setdefault(cid, []).append({**loc, "picked": picked})
                for cid, count in bought.items():       # buys with no shelf entry
                    for _ in range(count):
                        cards_offered.setdefault(cid, []).append({**loc, "picked": True})
            if ps.get("ancient_choice"):
                # The screen as the game saved it, for the run database: relicsOffered also holds what
                # the pick handed over (Large Capsule's relics, Touch of Orobas' starter upgrade).
                # An entry with no readable relic is kept with id "" so the database can name the run.
                ancient_screens.append({"floor": floor_idx, "act": act_num, "enc": enc, "offers": [
                    [_ancient_relic_id(ac), bool(ac.get("was_chosen"))] for ac in ps["ancient_choice"]]})
            for rid, flags in node_relics:
                relics_offered.setdefault(rid, []).append({**loc, **flags})
            held_relics.update(rc["choice"] for rc in shop_prices_seed.relic_rows(ps) if rc.get("was_picked"))
            held_relics.difference_update(_ids(ps.get("relics_removed")))
            if "RELIC.MAW_BANK" in held_relics and (
                    _plain_number(ps.get("gold_spent")) > 0 or (split or {}).get("buys")) and (
                    "shop" in (ntype, rtype) or enc == "EVENT.FAKE_MERCHANT"):
                maw_spent = True
            if "shop" in (ntype, rtype):
                shop_removals += len(ps.get("cards_removed") or [])
            gold_before = ps.get("current_gold")
            event_id = enc if rtype == "event" else ""
            if event_id:
                visit = event_visit(ps, event_id) if ntype != "ancient" else None
                if visit:
                    events.append([event_id, *visit])
                # Dialogue rewards and Ancient relics (Sea Glass, Arcane Scroll) can put
                # cards in the deck without a card_choices row. Where both logs show a
                # pickup, keep its reward row once.
                gained = Counter(shop_prices_seed._card_ids(ps.get("cards_gained")))
                gained.subtract(cid for cid, picked in entries if picked)
                for cid in gained.elements():
                    event_cards_gained.setdefault(cid, []).append({**loc, "picked": True})
            if ntype == "rest_site":
                act_choices = rest_choices.setdefault(act_num, {})
                for choice in ps.get("rest_site_choices", []):
                    if choice:
                        act_choices[choice] = act_choices.get(choice, 0) + 1
            floor_idx += 1

    final_deck = []
    for c in player.get("deck", []):
        if not c.get("id"):
            continue
        entry = {
            "id":      c["id"],
            "upgrade": c.get("current_upgrade_level", 0),
        }
        props = _card_props(c)
        if props:
            entry["props"] = props
        enchantment = _card_enchantment(c)
        if enchantment:
            entry["enchantment"] = enchantment
        final_deck.append(entry)
    final_relics = [
        {"id": r["id"]}
        for r in player.get("relics", []) if r.get("id")
    ]

    # Total gold earned over the run (shop/event/reward pickups), not the final
    # gold balance — summed from the same per-floor goldGained the timeline
    # already carries, so this doesn't walk map_point_history a second time.
    timeline = extract_timeline(data, local_idx, splits=splits, logged=logged)
    gold_gained_total = sum(t["goldGained"] for t in timeline)
    mods = _loaded_mods(data)
    installed_version = _installed_game_version(data)
    modifiers = _run_modifiers(data)
    maps = _act_maps(data)
    help_used = _help_used(data, cards_offered, maps, local_idx)
    bot_health = _bot_health(data)
    log_health = _log_health(data)
    for problem in help_violations(help_used):
        logging.getLogger("run").error("run.help invariant broken (%s): %s", help_run_name(data, steam_id), problem)
    # Diagnostics only: whatever a run file holds, a fault here must not stop the parse.
    try:
        # The run file's shop buys are only worked out when there is a shop entry to compare them with.
        buys = (_shop_buys(data, local_idx, _help_run_picks(cards_offered)[1])
                if any(e["kind"] == "shop" for e in help_used) else {})
        for problem in help_disagreements(help_used, buys):
            logging.getLogger("run").warning("run.help mod and run file differ (%s): %s", help_run_name(data, steam_id), problem)
    except Exception as err:
        logging.getLogger("run").warning("run.help comparison failed (%s): %s", help_run_name(data, steam_id), type(err).__name__)

    return {
        "char":          char,
        "asc":           asc,
        "won":           run_won,
        "end":           run_end(data),
        "floor":         floor_reached,
        "mins":          run_time_min,
        "cards":         cards,
        "relics":        relics,
        "strikes":       strikes,
        "defends":       defends,
        "ts":            ts,
        "mp":            len(players) > 1,
        # Who played, in the save's slot order, so the run list can show their
        # character heads instead of just "Multi". Characters only: never Steam IDs.
        **({"party": [strip_prefix(p.get("character") or "", "CHARACTER.") for p in players],
            "partySlot": local_idx, "partySeats": party_seats(data, players, local_idx)}
           if len(players) > 1 else {}),
        "mode":          data.get("game_mode", "standard"),
        "build":         data.get("build_id", "UNKNOWN"),
        "seed":          data.get("seed", ""),
        "goldGained":    gold_gained_total,
        "cardsOffered":  cards_offered,
        **({"eventCardsGained": event_cards_gained} if event_cards_gained else {}),
        "relicsOffered": relics_offered,
        **({"ancientScreens": ancient_screens} if ancient_screens else {}),
        "restChoices":   rest_choices,
        **({"events": events} if events else {}),
        "finalDeck":     final_deck,
        "finalRelics":   final_relics,
        "fights":        extract_fights(data, char, asc, run_won, local_idx),
        "timeline":      timeline,
        **extract_deck_history(data, player, local_idx),
        # Only on runs the mod reported mods for, so every other run parses as before.
        **({"mods": mods} if mods else {}),
        **({"installedGameVersion": installed_version} if installed_version else {}),
        **({"modifiers": modifiers} if modifiers else {}),
        **({"maps": maps} if maps else {}),
        **({"help": help_used} if help_used else {}),
        **({"helpEvery": True} if help_used and _help_every(data) else {}),
        **({"botHealth": bot_health} if bot_health else {}),
        **({"logHealth": log_health} if log_health else {}),
        **_relic_rolls(data),
        # How many of the player's logged shops were used, and how many the replay had to cover instead.
        **({"shopLog": {"used": len(logged), "fallback": len(unused)}} if logged or unused else {}),
    }


# ---------------------------------------------------------------------------
# HTML generation
# ---------------------------------------------------------------------------

# Resolve paths relative to this script file so run.py works from any cwd.
_HERE = Path(__file__).parent

# The dashboard JS used to be one 5,300-line dashboard.js. It now lives as
# js/*.js, concatenated in exactly this order to produce the same single
# <script>. The order is load-bearing: the emitted script is one global scope
# with ~100 top-level const/let bindings and no module wrapper, so anything
# read at load time must come after its declaration. Listing the files
# explicitly rather than globbing is what makes that order reviewable in one
# place: the filenames deliberately carry no ordering hint, because two
# representations of the same order are one more than can stay in sync.
_JS_DIR = _HERE / "js"
_JS_MODULES = [
    "data.js",
    "game-builds.js",
    "popup-place.js",
    "tooltip.js",
    "item-tips.js",
    "charts.js",
    "chart-expand.js",
    "aggregation.js",
    "render-helpers.js",
    "fight-tables.js",
    "op-board.js",
    "update.js",
    "page-nav.js",
    "sticky-offsets.js",
    "jump-setup.js",
    "jump-bar.js",
    "cards-page.js",
    "relics-page.js",
    "events-page.js",
    "partners.js",
    "seeds.js",
    "run-detail.js",
    "run-records.js",
    "run-help.js",
    "card-face.js",
    "whatif.js",
]


def read_dashboard_js(skip=()) -> str:
    """
    Concatenate js/*.js in _JS_MODULES order into one script, leaving out
    `skip` (files the caller serves on their own).
    """
    unlisted = sorted(
        f.name for f in _JS_DIR.glob("*.js") if f.name not in _JS_MODULES
    )
    if unlisted:
        raise SystemExit(
            f"js/ has files missing from _JS_MODULES (add them in load order): {unlisted}"
        )
    missing = [n for n in _JS_MODULES if not (_JS_DIR / n).exists()]
    if missing:
        raise SystemExit(f"_JS_MODULES lists files that do not exist: {missing}")
    return "".join((_JS_DIR / n).read_text(encoding="utf-8") for n in _JS_MODULES if n not in skip)

_PORTRAIT_ROOT  = _HERE / "card_portraits"  # downscaled 144px-wide PNGs; falls back to full-res if absent
_PORTRAIT_ROOT_FULL = _HERE / "pck_recover_full" / "images" / "packed" / "card_portraits"
# Committed copies (tools/downscale_relics.py); falls back to the gitignored
# extraction so a machine that has only run the recovery still works.
_NODE_ICON_DIR      = _HERE / "node_icons"
_NODE_ICON_DIR_FULL = _HERE / "pck_recover_full" / "images" / "ui" / "run_history"

_NODE_ICON_FILES = {
    "monster":       "monster.png",
    "elite":         "elite.png",
    "rest_site":     "rest_site.png",
    "shop":          "shop.png",
    "treasure":      "treasure.png",
    "unknown":       "unknown_monster.png",
    "unknown_elite": "unknown_elite.png",
    "unknown_shop":  "unknown_shop.png",
    "unknown_treasure": "unknown_treasure.png",
    "ancient":      "ancient.png",
    "event":         "event.png",
    # Per-Ancient portraits, keyed the same way boss encounters are (the
    # node's own "enc" field, e.g. "EVENT.NEOW"). Unlike bosses these source
    # files don't share a distinguishing suffix to glob on, so they're listed
    # explicitly here rather than derived from a directory scan.
    "EVENT.DARV":       "darv.png",
    "EVENT.NEOW":       "neow.png",
    "EVENT.NONUPEIPE":  "nonupeipe.png",
    "EVENT.OROBAS":     "orobas.png",
    "EVENT.PAEL":       "pael.png",
    "EVENT.TANX":       "tanx.png",
    "EVENT.TEZCATARA":  "tezcatara.png",
    "EVENT.VAKUU":      "vakuu.png",
}

_CARD_FINAL_DIR = _HERE / "card_final"


_CARD_VARIANTS_FILE = _HERE / "card_variants.json"


def _read_json_or(path, default):
    """The JSON in `path`, or `default` when the file is absent."""
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else default


# What runs with an event log actually did, floor by floor (tools/power_curve/export_measured.py).
_MEASURED_FILE = _HERE / "measured_runs.json"
# What winning runs did on each encounter (tools/power_curve/fight_demand.py).
_FIGHT_DEMAND_FILE = _HERE / "fight_demand.json"


def _encounter_slots():
    """encounter_slots.json (tools/derive_encounter_slots.py), committed: {} when it is missing."""
    path = _HERE / "encounter_slots.json"
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}


def build_monster_names():
    """(monster id -> name, encounter id -> its monster ids), from power_data.json and the game's own
    monster names in encounter_slots.json. Run records name an enemy by whatever the game's log called
    it; js/run-records.js turns a raw slot id ("wriggler3", "first") into a monster name with these
    tables and build_encounter_slots()."""
    path = _HERE / "power_data.json"
    power = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    labels = {m: m.replace("MONSTER.", "").replace("_", " ").title() for m in power.get("monsters", {})}
    labels.update(_encounter_slots().get("names", {}))
    return labels, {e: v.get("monsters", []) for e, v in power.get("encounters", {}).items()}


def build_encounter_slots():
    """encounter id (ENCOUNTER.X) -> {slot id -> [monster ids that can stand there]}."""
    return {f"ENCOUNTER.{e}": t for e, t in _encounter_slots().get("slots", {}).items()}


_POWER_DATA_FILE = _HERE / "power_data.json"


def build_card_final_images(url_for=Path.as_uri) -> dict[str, str]:
    """Fully baked card faces (art + text), keyed by CARD.ID / CARD.ID_UP.

    Produced by tools/bake_finished_cards.py. Empty if the bake hasn't been
    run — card-face.js falls back to the older hand-built CSS tooltip.

    url_for turns a resolved Path into the string embedded in the output;
    it defaults to Path.as_uri (file:// URIs for the local HTML generator)
    but build_site.py passes a root-absolute-URL maker instead.
    """
    if not _CARD_FINAL_DIR.exists():
        return {}
    return {p.stem: url_for(p) for p in sorted(_CARD_FINAL_DIR.glob("*.webp"))}


_THUMBS_DIR = _HERE / "thumbs"


def build_thumb_roots(url_for=Path.as_uri) -> dict:
    """
    Where tools/bake_thumbs.py's small copies of the art live, for
    js/item-tips.js's thumbSrc(): "art" is the URL prefix every art folder
    sits under, "thumbs" the thumbs/ folder's URL, and "dirs" the art folders
    that have thumbnails, "large" those that also have the larger copy under
    thumbs/lg/ (the Cards table's faces). Empty if the bake hasn't been run, in
    which case icon-size art falls back to the full-size files.
    """
    if not _THUMBS_DIR.exists():
        return {}
    probe = url_for(_HERE / "x")
    large = _THUMBS_DIR / "lg"
    return {
        "art": probe[:-len("/x")],
        "thumbs": url_for(_THUMBS_DIR),
        "dirs": sorted(p.name for p in _THUMBS_DIR.iterdir() if p.is_dir() and p.name != "lg"),
        "large": sorted(p.name for p in large.iterdir() if p.is_dir()) if large.is_dir() else [],
    }


_UI_ICONS_DIR = _HERE / "ui_icons"


def build_energy_icons(url_for=Path.as_uri) -> dict[str, str]:
    """
    Character pool ("ironclad", "colorless", ...) -> energy orb icon URL, for
    the inline "Gain N Energy" glyph in relic/potion descriptions and the
    non-baked card tooltip fallback (js/item-tips.js's substituteDescVars).
    ui_icons/energy_<pool>.png are copies of the same card_chrome/ sprites
    tools/bake_finished_cards.py pastes onto a baked card's cost badge, so
    which pools have their own colored orb (vs. falling back to "colorless")
    is derived from whichever files actually exist here, not hardcoded --
    stays in sync automatically if a pool's icon is added or removed.
    """
    if not _UI_ICONS_DIR.exists():
        return {}
    return {
        p.stem.removeprefix("energy_"): url_for(p)
        for p in sorted(_UI_ICONS_DIR.glob("energy_*.png"))
    }


def build_stat_icons(url_for=Path.as_uri) -> dict[str, str]:
    """
    Record name ("damage", "block") -> the game icon tools/bake_stat_icons.py
    writes to ui_icons/stat_<name>.png, for the OP board's turn records. Missing files
    are left out; the board then draws its fallback.
    """
    if not _UI_ICONS_DIR.exists():
        return {}
    return {
        p.stem.removeprefix("stat_"): url_for(p)
        for p in sorted(_UI_ICONS_DIR.glob("stat_*.png"))
    }


def build_char_icons(url_for=Path.as_uri) -> dict[str, dict[str, str]]:
    """
    Character ("IRONCLAD", ...) -> {"icon": the game's 88px top-panel head, "select":
    its character-select portrait}, from ui_icons/char/ (tools/bake_char_icons.py).
    The icon sits before the character's name across the site (js/tooltip.js's
    charIconHtml); the portrait heads its Ascension Tracker card. Keyed like a run's
    "char", and derived from the files, so a new character needs no code here.
    """
    d = _UI_ICONS_DIR / "char"
    if not d.exists():
        return {}
    out: dict[str, dict[str, str]] = {}
    for p in sorted(d.glob("*.png")):
        kind, _, char = p.stem.partition("_")
        if kind in ("icon", "select") and char:
            out.setdefault(char.upper(), {})[kind] = url_for(p)
    return out


def build_map_art(url_for=Path.as_uri) -> dict[str, str]:
    """
    stem -> URL for each file of ui_icons/map/ (tools/bake_act_map_art.py): the
    per-act scroll, path dots and node icons, and the visited-node circle that
    js/run-detail.js's actMapSvg draws the Act maps with. The page no longer draws the
    dot_* files: its traced outline is tested against them, and pages already open still
    use them.
    """
    d = _UI_ICONS_DIR / "map"
    if not d.exists():
        return {}
    return {p.stem: url_for(p) for p in sorted(d.iterdir()) if p.suffix in (".png", ".webp")}


def build_node_icons(url_for=Path.as_uri) -> dict[str, str]:
    """
    type -> icon URL for each generic node type, plus one entry per boss
    encounter id (e.g. "ENCOUNTER.QUEEN_BOSS" -> queen_boss.png's URL) and one
    per Ancient event id (e.g. "EVENT.NEOW" -> neow.png's URL) so the Run
    Detail timeline can show the specific boss/Ancient instead of a generic
    node icon. Boss entries are derived from the <name>_boss.png files
    themselves rather than hardcoded, so they stay in sync with whatever's in
    node_icons/; Ancients are listed explicitly in _NODE_ICON_FILES since
    their source files don't share a boss-style suffix to glob on. All three
    (generic types, bosses, Ancients) live in the same flat dict — the keys
    look nothing alike, so there's no collision risk.
    """
    root = _NODE_ICON_DIR if _NODE_ICON_DIR.exists() else _NODE_ICON_DIR_FULL
    if not root.exists():
        return {}
    result = {}
    for key, fname in _NODE_ICON_FILES.items():
        p = root / fname
        if p.exists():
            result[key] = url_for(p)
    for p in sorted(root.glob("*_boss.png")):
        result["ENCOUNTER." + p.stem.upper()] = url_for(p)
    return result


def build_encounter_art(url_for=Path.as_uri) -> dict[str, str]:
    return {
        "ENCOUNTER." + image.stem.removeprefix("encounter_").upper(): url_for(image)
        for image in sorted((_HERE / "encounter_art").glob("encounter_*.webp"))
    }


_CARD_DATA_FILE   = _HERE / "card_data.json"
_RELIC_DATA_FILE  = _HERE / "relic_data.json"
_POTION_DATA_FILE = _HERE / "potion_data.json"
_ENCHANT_DATA_FILE = _HERE / "enchantments_data.json"
_EVENT_CATALOG_FILE = _HERE / "event_catalog.json"   # tools/build_event_catalog.py


def build_card_char(card_data: dict) -> dict[str, str]:
    """
    cid -> owning character pool ("IRONCLAD", "SILENT", ...), derived from
    card_data["pool"] (set by extract_card_data.py, which reads portrait
    directory structure — authoritative game data). Shared by build_html()
    and build_site.py so the derivation lives in exactly one place.
    """
    return {cid: meta["pool"] for cid, meta in card_data.items() if "pool" in meta}

def build_card_coop(card_data: dict) -> list[str]:
    """
    Ids of the cards that only appear in multiplayer runs (the game's
    CardMultiplayerConstraint.MultiplayerOnly). The Cards page gives them a Co-op
    bucket of their own beside the rarities.

    card_data's multiplayerOnly, from the game's own exporter (tools/ExportCards.cs
    via tools/import_game_data.py), is the source. Until card_data.json has been
    refreshed with it, fall back to power_data.json (tools/extract_power_data.py's
    read of the decompiled code), which only knows the cards that existed when it
    was last run -- it has none of the Fool's. Empty when neither has any, which
    hides the bucket.
    """
    ids = sorted(cid for cid, meta in card_data.items() if meta.get("multiplayerOnly"))
    if ids or not _POWER_DATA_FILE.exists():
        return ids
    cards = json.loads(_POWER_DATA_FILE.read_text(encoding="utf-8")).get("cards", {})
    return sorted(cid for cid, e in cards.items() if e.get("multiplayerOnly"))

def resolve_image_paths(data: dict, url_for=Path.as_uri) -> dict:
    """
    relic_data.json and potion_data.json store imagePath as a path relative to
    this script (e.g. "relic_images/akabeko.webp") so the repo isn't tied to one
    machine's absolute layout. Resolve to a URL here, same as
    build_card_images()/build_node_icons() — file:// URIs by default, or
    root-absolute site paths when build_site.py passes its own url_for.
    """
    for meta in data.values():
        rel = meta.get("imagePath")
        if rel:
            p = _HERE / rel
            meta["imagePath"] = url_for(p) if p.exists() else ""
    return data

# Special-case overrides: card ID stem → portrait filename stem (without .png)
_PORTRAIT_OVERRIDES: dict[str, str] = {
    "stack": "smokestack",
    "mad_science": "mad_science_attack",
}

def build_card_images(url_for=Path.as_uri) -> dict[str, str]:
    """
    Scan the extracted portrait folder and return a dict mapping CARD.ID → URL.
    Prefers non-beta portraits; falls back to beta subfolder if that's all there is.
    Returns an empty dict if the portrait folder doesn't exist.
    """
    root = _PORTRAIT_ROOT if _PORTRAIT_ROOT.exists() else _PORTRAIT_ROOT_FULL
    if not root.exists():
        return {}

    # Index all PNGs: stem → list of paths, non-beta first
    index: dict[str, list[Path]] = {}
    for p in sorted(root.rglob("*.png")):
        stem = p.stem
        index.setdefault(stem, []).append(p)

    def resolve(stem: str) -> str | None:
        candidates = index.get(stem, [])
        if not candidates:
            return None
        # Prefer non-beta path
        non_beta = [c for c in candidates if "beta" not in c.parts]
        chosen = non_beta[0] if non_beta else candidates[0]
        return url_for(chosen)

    result: dict[str, str] = {}

    # Walk all known card stems from the portrait folder itself
    all_stems: set[str] = set(index.keys()) - {"beta", "ancient_beta"}
    # We emit for every stem we find; JS will look up by CARD.X → stem.
    # Iterate sorted, NOT over the raw set: Python set iteration order depends
    # on string hash randomization, so an unsorted walk made the resulting dict
    # (and ~62KB of the embedded JSON) come out in a different key order on
    # every build, which made two builds of identical code undiffable.
    for stem in sorted(all_stems):
        uri = resolve(stem)
        if uri:
            result[stem] = uri
    return result


# The site bar's GitHub link (live site only; see dashboard_body_html).
REPO_URL = "https://github.com/johnstonjesse329/slay-my-stats"
# GitHub's mark (Octicons mark-github, 16x16).
_GITHUB_MARK = ("M8 0c4.42 0 8 3.58 8 8a8.013 8.013 0 0 1-5.45 7.59c-.4.08-.55-.17-.55-.38 0-.27.01-1.13.01-2.2 "
                "0-.75-.25-1.23-.54-1.48 1.78-.2 3.65-.88 3.65-3.95 0-.88-.31-1.59-.82-2.15.08-.2.36-1.02-.08-2.12 "
                "0 0-.67-.22-2.2.82-.64-.18-1.32-.27-2-.27-.68 0-1.36.09-2 .27-1.53-1.03-2.2-.82-2.2-.82-.44 1.1-.16 "
                "1.92-.08 2.12-.51.56-.82 1.28-.82 2.15 0 3.06 1.86 3.75 3.64 3.95-.23.2-.44.55-.51 1.07-.46.21-1.61"
                ".55-2.33-.66-.15-.24-.6-.83-1.23-.82-.67.01-.27.38.01.53.34.19.73.9.82 1.13.16.45.68 1.31 2.69.94 "
                "0 .67.01 1.3.01 1.49 0 .21-.15.45-.55.38A7.995 7.995 0 0 1 0 8c0-4.42 3.58-8 8-8Z")


def dashboard_body_html(subtitle: str = "", site_links: list[tuple[str, str, str]] | None = None) -> str:
    """
    The markup between <body> and the <script> tag: skip link, header, the
    shared filter bar, and all four pages (Overview / Run Detail / Card Stats /
    Seed Data). Shared by build_html() (the local HTML
    generator) and build_site.py (the static site).

    The site bar (with the player finder), the page tabs and the filter bar sit in
    `display: contents` divs marked data-nosnippet (Google honours it on div, span and
    section only, so not on the navs): without it a search result's abstract was that chrome,
    "Skip to content ... Search players ... Overview Runs Cards Seeds Filters", rather than the
    meta description or the page's own text. The wrappers have no box of their own.

    site_links (live site only): (href, label, group) triples for a site bar in place
    of the header, after the site's name (a link home); label is HTML. Group "browse"
    links sit at the left (boot.js puts the player search between the name and them);
    "more" links sit at the right and fold into a Menu button on narrow screens; a
    "primary" link (Upload) stays on the bar. A GitHub icon link ends .site-links; on phones it is
    hidden and the menu's last link, "GitHub", stands in for it.
    The local file passes
    None: it has no site to link to, so it keeps the plain title header.
    """
    def _links(group):
        return "".join(f'\n    <a class="site-link" href="{href}">{label}</a>'
                       for href, label, g in site_links or [] if g == group)
    browse = _links("browse")
    more = _links("more")
    # A phone's bar has no row for the browse links: copies in the menu stand in for them (players.css).
    in_menu = browse.replace('class="site-link"', 'class="site-link site-link-browse"')
    links = f"""
    <div class="site-more">
      <button class="site-more-btn" type="button" aria-expanded="false" aria-controls="site-more-menu"><span class="more-icon"><svg viewBox="0 0 18 18" width="18" height="18" aria-hidden="true"><path stroke="currentColor" stroke-width="2" stroke-linecap="round" d="M2 4h14M2 9h14M2 14h14"/></svg><span class="more-dot" aria-hidden="true"></span></span>Menu</button>
      <div class="site-more-menu" id="site-more-menu">{in_menu}{more}
        <a class="site-link site-link-github" href="{REPO_URL}" target="_blank" rel="noopener">GitHub</a>
      </div>
    </div>{_links("primary")}"""
    links += f"""
    <a class="site-github" href="{REPO_URL}" target="_blank" rel="noopener" aria-label="Source code on GitHub" title="Source code on GitHub">
      <svg viewBox="0 0 16 16" width="20" height="20" aria-hidden="true"><path fill="currentColor" d="{_GITHUB_MARK}"/></svg>
    </a>"""
    skip = '<a class="skip-link" href="#main-content">Skip to content</a>'
    top = (f"""
<div data-nosnippet style="display:contents">
{skip}
<nav class="site-nav" aria-label="Site">
  <a class="site-brand" href="/">Slay My Stats</a>
  <div class="site-browse">{browse}
  </div>
  <div class="site-links">{links}
  </div>
</nav>
</div>
<header class="player-head" id="player-head" hidden>
  <h1 id="player-name"></h1>
  <p id="player-meta"></p>
</header>
""" if site_links is not None else f"""
{skip}
<header>
<h1>Slay the Spire 2</h1>
<p class="subtitle">{subtitle}</p>
</header>
""")
    return f"""{top}
<div data-nosnippet style="display:contents">
<nav class="page-tabs" aria-label="Pages">
  <button class="page-tab active" id="tab-overview" onclick="showPage('overview')">Overview</button>
  <button class="page-tab" id="tab-detail" onclick="showPage('detail')">Runs</button>
  <button class="page-tab" id="tab-partners" onclick="partnersOpen()" style="display:none">Partners</button>
  <button class="page-tab" id="tab-cards" onclick="showPage('cards')">Cards</button>
  <button class="page-tab" id="tab-relics" onclick="showPage('relics')">Relics</button>
  <button class="page-tab" id="tab-events" onclick="showPage('events')">Events</button>
  <button class="page-tab" id="tab-seeds" onclick="showPage('seeds')">Seeds</button>
</nav>

<nav class="filter-bar filter-bar-2row" id="shared-filter-bar" aria-label="Filters">
  <div class="filter-head">
    <div class="filters-ctl">
      <button type="button" class="filter-summary filters-btn" id="shared-filter-summary" aria-expanded="false">
        <span class="filter-label">Filters</span>
        <span class="filters-count"></span>
        <span class="filter-summary-text"></span>
        <span class="filter-summary-caret" aria-hidden="true">▾</span>
      </button>
      <button type="button" class="filters-x" id="shared-filter-clear-phone" aria-label="Clear filters" hidden>✕</button>
    </div>
    <span class="filters-text"></span>
  </div>
  <div class="filter-pills" id="shared-filter-pills" hidden></div>
  <p class="filter-lock-note">Greyed-out filters are locked on this page.</p>
  <div id="filter-page-slot"></div>

  <div class="filter-row">
    <span class="filter-section">Runs</span>
    <div class="filter-group">
      <span class="filter-label">Character</span>
      <div id="shared-char-selector"></div>
    </div>
    <div class="filter-group">
      <span class="filter-label">Players</span>
      <button class="toggle-btn" id="shared-players-all">All</button>
      <button class="toggle-btn" id="shared-players-solo">Solo</button>
      <button class="toggle-btn" id="shared-players-multi">Multi</button>
    </div>
    <div class="filter-group" data-overview="unlocked">
      <span class="filter-label">Modes</span>
      <div id="shared-modes-checkboxes" style="display:flex;gap:0.4rem;flex-wrap:wrap"></div>
    </div>
    <div class="filter-ascension-row">
      <div class="filter-group filter-ascensions">
        <span class="filter-label">Ascension</span>
        <div id="shared-asc-checkboxes" role="group" aria-label="Ascension levels"></div>
        <button class="toggle-btn" id="shared-asc-all">All</button>
        <button class="toggle-btn" id="shared-asc-none">None</button>
        <button class="toggle-btn" id="shared-asc-granular" aria-pressed="false" title="Show one table column per selected ascension level">Split columns</button>
      </div>
    </div>
  </div>
  <div class="filter-row">
    <span class="filter-section">Game</span>
    <div class="filter-group" id="shared-mods-group" style="display:none">
      <span class="filter-label">Mods</span>
      <button class="toggle-btn" id="shared-mods-all">All</button>
      <button class="toggle-btn" id="shared-mods-vanilla">Unmodded</button>
      <button class="toggle-btn" id="shared-mods-modded">Modded</button>
    </div>
    <div class="filter-group filter-dropdown-wrap" data-overview="unlocked">
      <span class="filter-label">Build</span>
      <button class="toggle-btn" id="shared-build-toggle" aria-expanded="false" aria-controls="shared-build-panel" aria-haspopup="true">All builds ▾</button>
      <div class="filter-dropdown-panel" id="shared-build-panel" style="display:none">
        <div class="filter-dropdown-actions">
          <button class="toggle-btn" id="shared-build-all">All</button>
          <button class="toggle-btn" id="shared-build-none">None</button>
        </div>
        <div class="sep"></div>
        <div id="shared-build-checkboxes" class="filter-dropdown-scroll"></div>
      </div>
    </div>
  </div>
  <div class="filter-row">
    <span class="filter-section">Dates</span>
    <div class="filter-group" data-overview="unlocked">
      <span class="filter-label">Date</span>
      <input type="date" id="shared-date-from" aria-label="Start date">
      <span style="color:var(--text-dim);font-size:var(--fs-sm)" aria-hidden="true">→</span>
      <input type="date" id="shared-date-to" aria-label="End date">
      <div class="sep"></div>
      <button class="toggle-btn" id="shared-date-7d">7d</button>
      <button class="toggle-btn" id="shared-date-30d">30d</button>
      <button class="toggle-btn" id="shared-date-90d">90d</button>
      <button class="toggle-btn" id="shared-date-today">Today</button>
      <button class="toggle-btn" id="shared-date-alltime">All time</button>
    </div>

  </div>
  <div class="filter-row filter-preset-toolbar">
    <span class="filter-section">Presets</span>
    <div class="filter-group filter-presets">
      <label for="shared-filter-presets">Filter set</label>
      <select id="shared-filter-presets" aria-label="Current filter set"></select>
      <button type="button" class="toggle-btn" id="shared-filter-preset-delete" disabled>Delete preset</button>
      <input type="text" id="shared-filter-preset-name" maxlength="60" aria-label="Filter preset name" placeholder="Name this filter set">
      <button type="button" class="toggle-btn" id="shared-filter-preset-save">Save preset</button>
    </div>
    <div class="filter-group filter-actions">
      <button class="toggle-btn" id="shared-filters-save" title="Remember the current filters as your default in this browser">Save as default</button>
      <button type="button" class="toggle-btn" id="shared-filter-copy-link">Copy filter link</button>
      <button class="toggle-btn" id="shared-filters-reset" data-overview="unlocked" title="Restore built-in filters and clear your saved default in this browser">Reset filters</button>
      <span id="shared-filters-unsaved" title="You've changed filters since your last save — click Save as default to keep them" hidden>!</span>
      <span id="shared-filters-status" role="status"></span>
    </div>
  </div>
</nav>
</div>

<main id="main-content">
<div id="page-overview">
<!-- One button per section below, in page order: infra/tests/test_jump_bar.py fails when they drift. -->
<nav class="detail-section-nav" id="overview-section-nav" aria-label="Overview sections">
  <span class="detail-section-nav-label">Jump to</span>
  <button type="button" class="toggle-btn" data-section="overview-ascensions">Ascensions</button>
  <button type="button" class="toggle-btn" data-section="overview-run-stats">Run statistics</button>
  <button type="button" class="toggle-btn" data-section="overview-drafting-help">Drafting help</button>
  <button type="button" class="toggle-btn" data-section="overview-run-readings">Run readings</button>
  <button type="button" class="toggle-btn" data-section="overview-synergies-head">Synergies</button>
  <button type="button" class="toggle-btn" data-section="overview-time">Time played</button>
  <button type="button" class="toggle-btn" data-section="overview-by-month">By month</button>
  <button type="button" class="toggle-btn" data-section="overview-by-ascension">By ascension</button>
  <button type="button" class="toggle-btn" data-section="op-board">OP runs</button>
  <button type="button" class="toggle-btn" data-section="overview-choices">Choices</button>
  <button type="button" class="toggle-btn" data-section="overview-fights">Fights</button>
</nav>
<p id="overview-history-summary"></p>
<div class="empty-action" id="overview-empty-action" hidden></div>
<div class="cards" id="summary-cards"></div>
<h2 class="group-head" id="overview-ascensions" tabindex="-1">Ascensions</h2>
<div class="grid-1">
  <div class="chart-box" id="asc-tracker-box" tabindex="-1">
    <div class="asc-head">
      <div>
        <h2>Ascension tracker</h2>
        <p class="chart-caption">Where each character stands on the climb to A10 across their full Standard history.</p>
      </div>
      <div class="asc-stats" id="asc-tracker-stats"></div>
    </div>
    <div id="asc-tracker-cards"></div>
  </div>
</div>

<h2 class="group-head" id="overview-run-stats" tabindex="-1">Run statistics</h2>
<div class="chart-box" id="personal-bests-cards"></div>

<h2 class="group-head" id="overview-drafting-help" tabindex="-1" data-follows="helpWinBox">Drafting help</h2>
<div class="chart-box" id="helpWinBox">
  <h3>Wins and drafting help</h3>
  <div class="multiples multiples-help" id="helpWinGrid"></div>
</div>

<!-- Filled in by js/render-helpers.js. -->
<h2 class="group-head" id="overview-run-readings" tabindex="-1" data-follows="asc-readings-chart" hidden>Run readings</h2>
<section class="chart-box" id="asc-readings-chart" hidden></section>

<h2 class="group-head" id="overview-synergies-head" tabindex="-1">Synergies</h2>
<div class="chart-box" id="overview-synergies">
  <h3>Win % by synergy</h3>
  <p class="chart-caption">Wins and losses when the final deck had these connections. A run can count toward several synergies.</p>
  <div class="overview-synergy-grid"></div>
</div>

<div class="grid-1">
  <div class="chart-box" id="overview-time" tabindex="-1">
    <h3>Time played</h3>
    <p class="chart-caption">Hours on each character and its share of your total, and median run length in runs you lost and runs you won.</p>
    <div id="time-lanes"></div>
  </div>
</div>

<!-- A row to itself: it gains a month every month. -->
<h2 class="group-head" id="overview-by-month" tabindex="-1">By month</h2>
<div class="grid-1">
  <div class="chart-box" id="overview-month">
    <h3>Win % by month</h3>
    <p class="chart-caption">Dotted lines mark when each game build was first played.</p>
    <div class="multiples multiples-month" id="monthlyWinGrid"></div>
  </div>
</div>

<h2 class="group-head" id="overview-by-ascension" tabindex="-1">By ascension</h2>
<div class="grid-2 grid-stretch">
  <div class="chart-box" id="overview-asc-win">
    <h3>Win % by ascension</h3>
    <p class="chart-caption">Share of runs won at each ascension, by character.</p>
    <div class="multiples multiples-asc" id="ascWinGrid"></div>
  </div>
  <div class="chart-box" id="overview-final-boss">
    <div class="boss-win-head"><h3>Boss win %</h3><div class="roster-seg" id="boss-win-act" role="group" aria-label="Boss"><button type="button" class="roster-seg-btn" data-act="1">Act 1</button><button type="button" class="roster-seg-btn" data-act="2">Act 2</button><button type="button" class="roster-seg-btn" data-act="3">Final</button></div></div>
    <p class="chart-caption">Of the runs that reached this boss, the share that beat it.<span id="final-boss-a10-note"> Ascension 10's two Act 3 bosses are shown separately.</span></p>
    <div class="pivot-wrap"><table class="pivot" id="final-boss-win-table"></table></div>
  </div>
</div>

<div class="chart-box" id="op-board" tabindex="-1" hidden></div>

<h2 class="group-head" id="overview-choices" tabindex="-1">Choices</h2>
<div class="grid-2">
  <div class="chart-box">
    <h3>Win % by elites defeated</h3>
    <p class="chart-caption">Win % by elites defeated before each act boss. This can signal the rewards scaling into a win, or greed getting you killed. <span id="elite-checkpoint-missing"></span></p>
    <div class="chart-wrap chart-wrap-lg"><canvas id="eliteCheckpointChart"></canvas></div>
  </div>
  <div class="chart-box">
    <h3>Act boss defeated, by rest site choices</h3>
    <p class="chart-caption">Runs that reached each act boss: the share that defeated it, by how many times you picked Heal or Smith in that act.</p>
    <div class="rest-act-pair">
      <div><h3>Heal</h3><div class="chart-wrap chart-wrap-lg"><canvas id="restHealChart"></canvas></div></div>
      <div><h3>Smith</h3><div class="chart-wrap chart-wrap-lg"><canvas id="restSmithChart"></canvas></div></div>
    </div>
  </div>
</div>

<div class="grid-1">
  <div class="chart-box">
    <h3>Cards &amp; relics</h3>
    <p class="chart-caption">Median cards and relics when the run ended, in runs you lost and runs you won.</p>
    <div id="run-end-lanes"></div>
  </div>
</div>

<h2 class="group-head" id="overview-fights" tabindex="-1">Fights</h2>
<div class="grid-1">
  <div class="chart-box">
    <h3>Fight win %</h3>
    <p class="chart-caption">Share of times you won each elite and boss fight.</p>
    <div id="win-lanes"></div>
  </div>
</div>

<div class="grid-1">
  <div class="chart-box">
    <h3>HP entering fight</h3>
    <p class="chart-caption">How healthy should you be before taking the fight? Your HP at the lowest 10% of your wins on each fight, and your median HP when you win.</p>
    <div id="hp-lanes"></div>
  </div>
</div>

<div class="grid-1">
  <div class="chart-box">
    <h3>Damage taken</h3>
    <p class="chart-caption">Median damage taken per elite and boss fight.</p>
    <div id="dmg-lanes"></div>
  </div>
</div>
</div><!-- end #page-overview -->

<!-- ================================================================
     Cards page
     ================================================================ -->
<div id="page-cards" style="display:none">

<div class="filter-bar" id="cards-filter-bar">
  <div class="filter-group" id="cards-act-group" hidden></div>
  <div class="filter-group">
    <label id="cards-include-colorless-label">
      <input type="checkbox" id="cards-include-colorless" checked>
      Include colorless cards
    </label>
  </div>
  <div class="filter-group">
    <label id="cards-since-change-label">
      <input type="checkbox" id="cards-since-change" checked>
      Only runs since each card's last change
    </label>
  </div>
  <div class="filter-group" id="cards-other-char-group" style="display:none">
    <label id="cards-include-other-chars-label">
      <input type="checkbox" id="cards-include-other-chars">
      Include other characters' cards
    </label>
  </div>
  <div class="filter-group">
    <span class="filter-label">Type</span>
    <button class="toggle-btn active" id="cards-type-all">All</button>
    <button class="toggle-btn" id="cards-type-attack">Attack</button>
    <button class="toggle-btn" id="cards-type-skill">Skill</button>
    <button class="toggle-btn" id="cards-type-power">Power</button>
  </div>
  <div class="filter-group">
    <span class="filter-label">Rarity</span>
    <button class="toggle-btn active" id="cards-rarity-all">All</button>
    <button class="toggle-btn" id="cards-rarity-common">Common</button>
    <button class="toggle-btn" id="cards-rarity-uncommon">Uncommon</button>
    <button class="toggle-btn" id="cards-rarity-rare">Rare</button>
  </div>
</div>

<div class="chart-box">
  <h2>Favorites</h2>
  <p class="chart-caption" id="cards-fav-caption">Your most-picked, best win rate and most-bought card of each rarity, beside the same for all players. Every card shows its win rate, with the count behind it underneath.</p>
  <div id="cards-favorites"></div>
</div>

<div class="chart-box">
  <h2 id="cards-title">Card offer &amp; pick rates</h2>
  <div class="roster-seg" id="cards-view" role="group" aria-label="Card source"><button type="button" class="roster-seg-btn" id="cards-view-rewards" aria-pressed="true">Rewards</button><button type="button" class="roster-seg-btn" id="cards-view-shops" aria-pressed="false">Shops</button></div>
  <p class="chart-caption" id="cards-caption">Every card offered under the current filters.</p>
  <p class="chart-caption" id="cards-explainer" aria-live="polite">Card rewards from fights, events and Ancients. Shop cards are under Shops.</p>
  <div class="empty-action" id="cards-empty-action" hidden></div>
  <input type="text" class="seeds-input" id="cards-name-filter" placeholder="Filter by card name…" aria-label="Filter cards by name" style="max-width:260px;margin-bottom:0.75rem">
  <div class="roster-seg" id="cards-who" role="group" aria-label="Table population" hidden><button type="button" class="roster-seg-btn" id="cards-who-you" aria-pressed="true">You</button><button type="button" class="roster-seg-btn" id="cards-who-all" aria-pressed="false">All players</button></div>
  <div class="pivot-wrap cards-list">
    <table class="pivot" id="cards-table-main">
      <thead id="cards-thead"></thead>
      <tbody id="cards-tbody"></tbody>
    </table>
  </div>
</div>

</div><!-- end #page-cards -->

<div id="page-relics" style="display:none">

<div class="filter-bar" id="relics-filter-bar">
  <div class="filter-group" id="relics-act-group" hidden></div>
  <div class="filter-group">
    <span class="filter-label">Rarity</span>
    <button class="toggle-btn active" id="relics-rarity-all">All</button>
    <button class="toggle-btn" id="relics-rarity-common">Common</button>
    <button class="toggle-btn" id="relics-rarity-uncommon">Uncommon</button>
    <button class="toggle-btn" id="relics-rarity-rare">Rare</button>
    <button class="toggle-btn" id="relics-rarity-shop">Shop</button>
    <button class="toggle-btn" id="relics-rarity-event">Event</button>
    <button class="toggle-btn" id="relics-rarity-ancient">Ancient</button>
    <button class="toggle-btn" id="relics-rarity-starter">Starter</button>
  </div>
</div>

<div class="chart-box">
  <h2>Favorites</h2>
  <p class="chart-caption" id="relics-fav-caption">Each character's most-picked, best win rate and most-bought relic.</p>
  <div id="relics-favorites"></div>
</div>

<div class="chart-box">
  <h2>Relic offer &amp; pick rates</h2>
  <p class="chart-caption" id="relics-caption">Every relic offered under the current filters.</p>
  <p class="chart-caption" id="relics-explainer">Obtained is every time you got a relic during a run. Picked and skipped only count real choices: shop relics you could afford, event and Ancient offers, and multiplayer chest votes our mod recorded.</p>
  <div class="empty-action" id="relics-empty-action" hidden></div>
  <input type="text" class="seeds-input" id="relics-name-filter" placeholder="Filter by relic name…" aria-label="Filter relics by name" style="max-width:260px;margin-bottom:0.75rem">
  <div class="roster-seg" id="relics-table-who" role="group" aria-label="Table population" hidden><button type="button" class="roster-seg-btn" id="relics-table-who-you" aria-pressed="true">You</button><button type="button" class="roster-seg-btn" id="relics-table-who-all" aria-pressed="false">All players</button></div>
  <div class="edge-fade">
    <div class="pivot-wrap relics-list">
      <table class="pivot" id="relics-table">
        <thead id="relics-thead"></thead>
        <tbody id="relics-tbody"></tbody>
      </table>
    </div>
  </div>
</div>

</div><!-- end #page-relics -->

<div id="page-events" style="display:none">

<div class="chart-box">
  <h2>Event choices</h2>
  <p class="chart-caption" id="events-caption">Every option taken at an event under the current filters.</p>
  <div class="events-filter" id="events-filter">
    <input type="search" id="events-search" placeholder="Find an event or option" aria-label="Find an event or option" autocomplete="off">
    <div class="events-act-chips" id="events-act-chips"></div>
    <button type="button" class="run-tag run-tag-btn fold-all" id="events-fold-all" aria-expanded="false" hidden>Expand all</button>
  </div>
  <div id="events-list"></div>
</div>

</div><!-- end #page-events -->

<div id="page-partners" style="display:none">
<div id="partners-box"></div>
</div><!-- end #page-partners -->

<!-- ================================================================
     Seeds page
     ================================================================ -->
<div id="page-seeds" style="display:none">

<div class="chart-box">
  <div class="fav-head"><h2 id="seeds-title">Matching seeds</h2><div class="fav-selects" id="seeds-scope-select"></div></div>
  <div class="seeds-search-area">
    <div class="seeds-search-col">
      <div class="seeds-typeahead-wrap">
        <input type="text" id="seeds-card-input" class="seeds-input" placeholder="Search cards offered or obtained…" aria-label="Search seeds by card" autocomplete="off">
        <div id="seeds-card-dropdown" class="seeds-dropdown" style="display:none"></div>
      </div>
      <div id="seeds-card-filters" class="seeds-chips"></div>
    </div>
    <div class="seeds-search-col">
      <div class="seeds-typeahead-wrap">
        <input type="text" id="seeds-relic-input" class="seeds-input" placeholder="Search relics offered…" aria-label="Search seeds by relic" autocomplete="off">
        <div id="seeds-relic-dropdown" class="seeds-dropdown" style="display:none"></div>
      </div>
      <div id="seeds-relic-filters" class="seeds-chips"></div>
    </div>
    <div class="seeds-search-actions">
      <div class="filter-group" id="seeds-scope" hidden>
        <button class="toggle-btn active" id="seeds-scope-you">You</button>
        <button class="toggle-btn" id="seeds-scope-all">All players</button>
      </div>
      <button class="toggle-btn" id="seeds-clear-btn">Clear all</button>
    </div>
  </div>
  <p class="chart-caption" id="seeds-caption">Search offers and recorded event card pickups.</p>
  <div class="cards-split">
  <div class="pivot-wrap seeds-list">
    <table class="pivot" id="seeds-table">
      <thead><tr id="seeds-thead-row">
        <th style="text-align:left">Seed</th>
        <th style="text-align:left">Character</th>
        <th>Win</th>
        <th style="text-align:left">Date</th>
        <th style="text-align:left">Matched Cards / Relics Offered</th>
      </tr></thead>
      <tbody id="seeds-tbody"></tbody>
    </table>
  </div>
  <div class="seeds-preview" id="seeds-preview"></div>
  </div>
</div>

</div><!-- end #page-seeds -->

<!-- ================================================================
     Run Detail page
     ================================================================ -->
<div id="page-detail" style="display:none">

<div id="detail-layout">
  <div id="detail-side">
    <div id="detail-tag-filter" style="display:none">
      <div class="tag-filter-head">
        <button type="button" class="tag-filter-summary" aria-expanded="false">
          <span class="filter-label">Filter by archetypes</span>
          <span class="tag-filter-text"></span>
          <span class="tag-filter-caret" aria-hidden="true">▾</span>
        </button>
        <button type="button" class="toggle-btn tag-filter-clear" hidden>Clear</button>
      </div>
      <div class="tag-filter-chips"></div>
    </div>
    <div id="detail-partner-filter" style="display:none">
      <div class="tag-filter-head">
        <button type="button" class="tag-filter-summary" aria-expanded="false">
          <span class="filter-label">Played with</span>
          <span class="tag-filter-text"></span>
          <span class="tag-filter-caret" aria-hidden="true">▾</span>
        </button>
        <button type="button" class="toggle-btn tag-filter-clear" hidden>Clear</button>
      </div>
      <div class="tag-filter-chips"></div>
    </div>
    <div id="detail-act-filter">
      <div class="tag-filter-head">
        <button type="button" class="tag-filter-summary" aria-expanded="false">
          <span class="filter-label">Act reached</span>
          <span class="tag-filter-text"></span>
          <span class="tag-filter-caret" aria-hidden="true">▾</span>
        </button>
        <button type="button" class="toggle-btn tag-filter-clear" hidden>Clear</button>
      </div>
      <div class="tag-filter-chips"></div>
    </div>
    <div id="detail-jump-notice" role="status" hidden></div>
    <div id="detail-run-list"></div>
    <nav class="detail-run-pagination" id="detail-run-pagination" aria-label="Run list pages" hidden>
      <button type="button" class="toggle-btn" id="detail-runs-previous">Previous</button>
      <span id="detail-runs-page" role="status"></span>
      <button type="button" class="toggle-btn" id="detail-runs-next">Next</button>
    </nav>
  </div>
  <div id="detail-main">
    <div id="detail-placeholder" class="detail-placeholder">Select a run from the list to view its timeline.</div>
    <div id="detail-content" style="display:none">
      <!-- Phones: names the open run, joined to the top of the Jump to bar (js/run-detail.js fills it). -->
      <p class="detail-run-line" id="detail-run-line"></p>
      <!-- One button per section below, in page order: infra/tests/test_jump_bar.py fails when they drift. -->
      <nav class="detail-section-nav" aria-label="Run sections">
        <span class="detail-section-nav-label">Jump to</span>
        <button type="button" class="toggle-btn" data-section="detail-run-header">Run summary</button>
        <button type="button" class="toggle-btn" data-section="detail-deck-relics">Final deck</button>
        <button type="button" class="toggle-btn" data-section="detail-synergies">Synergies</button>
        <button type="button" class="toggle-btn" data-section="detail-whatif">What if</button>
        <button type="button" class="toggle-btn" data-section="detail-timeline">Timeline</button>
        <button type="button" class="toggle-btn" data-section="detail-maps">Act maps</button>
        <button type="button" class="toggle-btn" data-section="detail-records">Run records</button>
        <button type="button" class="toggle-btn" data-section="detail-help">Suggestions</button>
        <button type="button" class="toggle-btn" data-section="detail-floor-charts">Floor charts</button>
      </nav>
      <div id="detail-run-header" tabindex="-1"></div>
      <div id="detail-deck-relics" tabindex="-1"></div>
      <div id="detail-synergies" tabindex="-1"></div>
      <div id="detail-whatif" tabindex="-1"></div>
      <div id="detail-timeline" tabindex="-1"></div>
      <div id="detail-maps" tabindex="-1"></div>
      <div id="detail-records" tabindex="-1"></div>
      <div id="detail-help" tabindex="-1"></div>
      <section id="detail-floor-charts" tabindex="-1" aria-label="Floor charts">
      <h2 id="detail-keep-heading">Floor charts</h2>
      <div class="detail-floor-controls">
        <div id="detail-party-toggle" class="party-toggle" role="group" aria-label="Charts show"></div>
        <div class="keep-actpick" id="detail-keep-actpick"></div>
      </div>
      <div class="chart-box" id="detail-keep-box">
        <p class="chart-caption">This data highlights how your deck is performing per act against broad buckets of effectiveness: how much damage you put out and how much you mitigate. Slower decks with more turns per fight aren't penalized if damage taken is low.</p>
        <dl class="chart-caption keep-key">
          <dt>Graded on</dt><dd>Damage taken after healing, against wins on the same fights at <span id="detail-keep-tier"></span>. Energy and draw aren't graded</dd>
          <dt><span class="keep-bars ahead" aria-hidden="true"><i style="--rung:0.3333" class="lit"></i><i style="--rung:0.6667" class="lit"></i><i style="--rung:1" class="lit"></i></span> Hype</dt><dd>Less damage taken than 3 in 4 wins, or faster than 3 in 4 with no more damage than the average</dd>
          <dt><span class="keep-bars meeting" aria-hidden="true"><i style="--rung:0.3333" class="lit"></i><i style="--rung:0.6667" class="lit"></i><i style="--rung:1"></i></span> Mid</dt><dd>The middle half</dd>
          <dt><span class="keep-bars behind" aria-hidden="true"><i style="--rung:0.3333" class="lit"></i><i style="--rung:0.6667"></i><i style="--rung:1"></i></span> Rough</dt><dd>More damage taken than 3 in 4 wins</dd>
        </dl>
        <p class="keep-party-coverage" id="detail-keep-party-coverage" role="status" hidden></p>
        <div class="keep-acts" id="detail-keep-acts"></div>
        <section id="detail-party-support" hidden></section>
        <div id="detail-keep-share">
        <h3 class="strength-label">Keeping up, fight by fight</h3>
        <p class="chart-caption">Damage taken and fight turns compared with an average win. Higher is better. <span id="detail-keep-share-picks">Hover a floor to see card and relic changes.</span></p>
        <p class="keep-data-notice" id="detail-keep-share-note" role="status" hidden><strong>Run data</strong> <span></span></p>
        <div class="floor-legend" id="detail-keep-share-legend"></div>
        <div class="chart-wrap chart-wrap-short"><canvas id="detail-keep-share-chart"></canvas></div>
        </div>
        <div id="detail-hp-box">
          <h3 class="strength-label">HP by floor</h3>
          <p class="chart-caption">Your HP after each floor, against your max HP.</p>
          <div class="floor-legend" id="detail-hp-legend"></div>
          <div class="chart-wrap chart-wrap-floor"><canvas id="detail-hp-chart"></canvas></div>
        </div>
        <h3 class="strength-label">Damage taken per turn</h3>
        <p class="chart-caption">HP lost per turn relative to an average win (1×). Less damage appears higher. Hover or tap a fight for the HP per turn.</p>
        <p class="keep-data-notice" id="detail-keep-in-note" role="status" hidden><strong>Run data</strong> <span></span></p>
        <div class="floor-legend" id="detail-keep-in-legend"></div>
        <div class="chart-wrap chart-wrap-short"><canvas id="detail-keep-in-chart"></canvas></div>
        <h3 class="strength-label">Damage done per turn</h3>
        <p class="chart-caption" id="detail-keep-damage-caption">Enemy HP lost per fight turn. The white line shows the average win.</p>
        <p class="keep-data-notice" id="detail-keep-damage-note" role="status" hidden><strong>Damage data</strong> <span></span> <span class="keep-mod-link" hidden><a href="https://steamcommunity.com/sharedfiles/filedetails/?id=3838251909" target="_blank" rel="noopener">Slay My Stats mod</a>.</span></p>
        <div class="floor-legend" id="detail-keep-damage-legend"></div>
        <div class="chart-wrap chart-wrap-short"><canvas id="detail-keep-damage-chart"></canvas></div>
        <div id="detail-keep-deck">
          <h3 class="strength-label">Deck Composition by floor</h3>
          <p class="chart-caption">Cards in your deck after each floor, by type.</p>
          <div class="floor-legend" id="detail-keep-deck-legend"></div>
          <div class="chart-wrap chart-wrap-short"><canvas id="detail-keep-deck-chart"></canvas></div>
        </div>
        <h3 class="strength-label">Energy and cards per turn</h3>
        <div id="detail-keep-play">
          <div id="detail-keep-play-solo">
            <p class="chart-caption">Each point is a fight average per turn.</p>
            <div class="floor-legend" id="detail-keep-play-legend"></div>
            <div class="chart-wrap chart-wrap-short"><canvas id="detail-keep-play-chart"></canvas></div>
          </div>
          <div id="detail-keep-play-party" hidden></div>
        </div>
        <p class="chart-caption" id="detail-keep-play-none">No per-turn log for this run. Runs played with the mod and uploaded through it have one.</p>
      </div>
      <div class="chart-box" id="detail-gold-box">
        <h2>Gold by Floor</h2>
        <p class="chart-caption">Your gold after each floor.</p>
        <div class="floor-legend" id="detail-gold-legend"></div>
        <div class="chart-wrap chart-wrap-floor"><canvas id="detail-gold-chart"></canvas></div>
      </div>
      <div class="chart-box" id="detail-deck-box">
        <h2>Deck by Floor</h2>
        <div id="detail-deck-act-counts"></div>
        <p class="chart-caption">Both halves add up to the deck size on every floor. Rarity uses the game's colours (grey, blue, gold).</p>
        <div class="floor-legend" id="detail-deck-legend"></div>
        <div class="chart-wrap chart-wrap-tall"><canvas id="detail-deck-chart"></canvas></div>
      </div>
      <div class="chart-box" id="detail-relic-box">
        <h2>Relics by Floor</h2>
        <div id="detail-relic-act-counts"></div>
        <p class="chart-caption">Same rarity colours as the deck chart; Shop, Event and Ancient relics get their own.</p>
        <div class="floor-legend" id="detail-relic-legend"></div>
        <div class="chart-wrap chart-wrap-floor"><canvas id="detail-relic-chart"></canvas></div>
      </div>
      </section>
    </div>
  </div>
</div>

</div><!-- end #page-detail -->

</main>"""


def build_html(runs: list[dict]) -> str:
    """
    Build and return the full HTML dashboard as a string.

    CSS and JS are read from dashboard.css / dashboard.js (sibling files),
    then inlined into the output so it remains self-contained.
    The JS template contains a {chart_data} placeholder that Python replaces
    with the actual JSON before embedding.
    """
    characters  = sorted({run["char"] for run in runs})
    ascensions  = sorted({run["asc"]  for run in runs})
    # Sort builds newest-first by numeric version parts (e.g. "v0.107.1" > "v0.99.1"),
    # not lexicographically — a plain string sort puts "v0.99.1" after "v0.107.1".
    # Non-numeric builds (e.g. "UNKNOWN") always sort last, oldest-to-newest order.
    def build_sort_key(build: str) -> tuple:
        parts = build.lstrip("v").split(".")
        nums = [int(p) for p in parts if p.isdigit()]
        return (1, nums) if nums else (0,)
    builds = sorted({run["build"] for run in runs}, key=build_sort_key, reverse=True)
    char_colors = [CHAR_COLORS.get(c, "#888") for c in characters]

    card_images  = build_card_images()
    node_icons   = build_node_icons()
    card_final   = build_card_final_images()
    energy_icons = build_energy_icons()
    stat_icons   = build_stat_icons()
    char_icons = build_char_icons()
    map_art      = build_map_art()
    card_data   = json.loads(_CARD_DATA_FILE.read_text(encoding="utf-8"))  if _CARD_DATA_FILE.exists()  else {}
    relic_data  = json.loads(_RELIC_DATA_FILE.read_text(encoding="utf-8")) if _RELIC_DATA_FILE.exists() else {}
    relic_data  = resolve_image_paths(relic_data)
    potion_data = json.loads(_POTION_DATA_FILE.read_text(encoding="utf-8")) if _POTION_DATA_FILE.exists() else {}
    potion_data = resolve_image_paths(potion_data)

    # Build a map of encounter ID → human-readable label for use in the UI.
    #
    # Cards and relics prefer the game's own localized title and fall back to
    # prettifying the id. The fallback alone is wrong for 64 cards and 53
    # relics, because an id has already lost the real name's punctuation and
    # casing: ASCENDERS_BANE -> "Ascenders Bane" (Ascender's Bane), BEGONE ->
    # "Begone" (BEGONE!), BLOOD_SOAKED_ROSE -> "Blood Soaked Rose"
    # (Blood-Soaked Rose), ART_OF_WAR -> "Art Of War" (Art of War).
    enc_labels: dict[str, str] = {}
    card_labels: dict[str, str] = {}
    relic_labels: dict[str, str] = {}
    for run in runs:
        for fight in run.get("fights", []):
            enc = fight["enc"]
            if enc and enc not in enc_labels:
                enc_labels[enc] = fmt_encounter(enc)
        for cid in run.get("cardsOffered", {}):
            if cid and cid not in card_labels:
                card_labels[cid] = card_data.get(cid, {}).get("title") or fmt_card(cid)
        for rid in run.get("relicsOffered", {}):
            if rid and rid not in relic_labels:
                relic_labels[rid] = relic_data.get(rid, {}).get("title") or fmt_relic(rid)

    # Every card/relic the game knows about, not just the ones this player has
    # been offered — node tooltips name cards that were skipped or removed, and
    # those never appear in cardsOffered.
    for cid, meta in card_data.items():
        if meta.get("title"):
            card_labels.setdefault(cid, meta["title"])
    for rid, meta in relic_data.items():
        if meta.get("title"):
            relic_labels.setdefault(rid, meta["title"])

    card_char = build_card_char(card_data)
    card_variants = (
        json.loads(_CARD_VARIANTS_FILE.read_text(encoding="utf-8"))
        if _CARD_VARIANTS_FILE.exists() else {}
    )
    enchantment_data = (
        json.loads(_ENCHANT_DATA_FILE.read_text(encoding="utf-8"))
        if _ENCHANT_DATA_FILE.exists() else {}
    )
    measured_runs = (
        json.loads(_MEASURED_FILE.read_text(encoding="utf-8"))
        if _MEASURED_FILE.exists() else None
    )
    fight_demand = (
        json.loads(_FIGHT_DEMAND_FILE.read_text(encoding="utf-8"))
        if _FIGHT_DEMAND_FILE.exists() else None
    )

    monster_labels, enc_monsters = build_monster_names()

    chart_data = json.dumps({
        "monsterLabels":   monster_labels,
        "encMonsters":     enc_monsters,
        "encSlots":        build_encounter_slots(),
        "characters":      characters,
        "charColors":      char_colors,
        "ascensions":      ascensions,
        "builds":          builds,
        "encLabels":       enc_labels,
        "encGroups":       ENCOUNTER_GROUPS,
        "cardLabels":      card_labels,
        "relicLabels":     relic_labels,
        "cardImages":         card_images,
        "cardImageOverrides": _PORTRAIT_OVERRIDES,
        "cardData":           card_data,
        "cardChar":           card_char,
        "cardCoop":           build_card_coop(card_data),
        "cardVariants":       card_variants,
        "cardLastChange":     _read_json_or(_HERE / "card_versions.json", {}),
    "enchantmentData":    enchantment_data,
    "eventCatalog":       resolve_image_paths(json.loads(_EVENT_CATALOG_FILE.read_text(encoding="utf-8"))) if _EVENT_CATALOG_FILE.exists() else {},
        "measuredRuns":       measured_runs,
        "fightDemand":        fight_demand,
        "relicData":          relic_data,
        "shopPrices":         (json.loads(_SHOP_PRICES_FILE.read_text(encoding="utf-8"))
                               if _SHOP_PRICES_FILE.exists() else None),
        "potionData":         potion_data,
        "nodeIcons":          node_icons,
        "encounterArt":       build_encounter_art(),
        "cardFinal":          card_final,
        "energyIcons":        energy_icons,
        "statIcons":          stat_icons,
        "charIcons":          char_icons,
        "mapArt":            map_art,
        "thumbRoots":         build_thumb_roots(),
        "runsData":           runs,
    })

    css = (_HERE / "dashboard.css").read_text(encoding="utf-8")
    # dashboard.css references ui_icons/ by its root-absolute site URL (e.g.
    # the map scroll background); point that at the repo folder instead, the
    # same way every other image in this build resolves to a file:// URI.
    css = css.replace("url(/ui_icons/", f"url({_UI_ICONS_DIR.as_uri()}/")
    css = css.replace("url(/kreon-", f"url({(_HERE / 'site' / 'fonts').as_uri()}/kreon-")
    # data.js no longer declares DATA itself (it's a global provided before the
    # bundle runs — see js/data.js's header comment), so emit the declaration
    # here, ahead of the concatenated js/*.js.
    js = f"const DATA = {chart_data};\n" + read_dashboard_js()

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>Slay the Spire 2 — Run History</title>
  <script src="https://cdn.jsdelivr.net/npm/chart.js@4.4.0"></script>
  <style>
{css}
  </style>
</head>
<body>
{dashboard_body_html("Run history dashboard. Generated from local save data.")}

<script>
{js}
</script>
</body>
</html>"""


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

def main():
    history_dir, out_path, no_open = parse_args()

    # If the user didn't pass --history, auto-detect (may prompt for Steam ID).
    if history_dir is None:
        history_dir = resolve_history_dir()

    if not history_dir.exists():
        print(f"History directory not found:\n  {history_dir}")
        print('\nTry: python run.py --history "C:\\path\\to\\history"')
        sys.exit(1)

    # Sort by filename (which is a Unix timestamp) so runs are in chronological order.
    run_files = sorted(history_dir.glob("*.run"), key=lambda p: int(p.stem))

    if not run_files:
        print(f"No .run files found in:\n  {history_dir}")
        sys.exit(1)

    # Parse every run file. Collect errors separately so one bad file doesn't
    # crash the whole thing.
    runs   = []
    errors = []
    for path in run_files:
        try:
            runs.append(parse_run(path))
        except Exception as e:
            errors.append((path.name, str(e)))

    skipped = f" ({len(errors)} skipped)" if errors else ""
    print(f"Parsed {len(runs)} runs{skipped}.")

    if errors:
        print("Skipped files:")
        for name, err in errors:
            print(f"  {name}: {err}")

    # Generate the HTML and write it to disk.
    html = build_html(runs)
    out_path.write_text(html, encoding="utf-8")
    print(f"Wrote {out_path}")

    if not no_open:
        webbrowser.open(out_path.as_uri())


# This block only runs when you execute the script directly with `python run.py`.
# It does NOT run if someone imports this file as a module from another script.
if __name__ == "__main__":
    main()
