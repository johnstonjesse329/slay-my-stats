"""Check that the published numbers match what the game's run file, or the mod's event log, says.

    python tools/check_published.py --data DIR [--out FILE] [--rule NAME] [--since YYYY-MM-DD]
    python tools/check_published.py --diff OLD NEW [--out FILE]

DIR is read only and holds raw/<account>/*.gz (uploaded run files, one JSON per line),
ids/<account>.json.gz ({"slug": ...}) and users/ (the published month files and _stats.json.gz).
The answer_key rule also compares the published folder with tools/answer_key.json.
The account folder names are private: nothing here prints them or writes them to the output.

Each rule below works a figure out from the source on its own and compares it with the published
one. No page or ingest code is imported (no run.py, handler.py, records.py): a shared definition
would agree with itself. A failure with no written exception makes the exit code 1; there is no
percentage threshold. So does a rule that was run and checked nothing.

A run missing from the page is excused only when no uploaded copy of it could be published: each
copy is judged alone (under 3 floors, no integer ascension, or content the site holds a run for).
Where one run was uploaded more than once, the copy compared is the last publishable one in upload
order (files by name, which starts with the upload time, then line order), since a later upload
replaces an earlier parse and a held or refused copy replaces nothing. The log compared is the one
the site keeps: of the publishable copies' logs the one with the most events, the later on a tie.

A log can be missing events, and a count from such a log proves nothing. A solo run whose energy
does not add up on a turn without auto-plays is reported as "unproven", and a co-op log with no
seat numbers as "no seats": neither passes nor fails its turn records.

The relic rules (relics_obtained, relics_afford, relics_vote) judge only profiles whose summary
(users/<slug>.json.gz) says parser 31 or later: an older record has no "void" rows, so it is "not
judged", never passed.

Known gaps:
- Relic rules: whether a row is "granted" is judged only in shops and multiplayer chests. A choice
  invented or lost at an elite, solo chest, event, Ancient or the Fake Merchant passes them, and so
  do the skipped and void rows there.
- A shop's shelf is not in the run file beyond relic_choices: it is all that is compared. Between the lowest and highest possible price, neither "skipped" nor void "gold" can be disproven.
- Retried fights are removed from a log with derive_telemetry.public_events, the one piece shared
  with the site, so a mistake there is invisible here.
- A copy the site refuses for unsafe text is recognised only in the seed and in the props of the
  uploader's final deck. Refused for any other parsed value, its run is reported as missing.
- Site totals not compared: potion and other picks than cards and relics, events, cardsSince (its
  wins-under-counts identities only), the per-act picks (users/_stats_acts.json.gz) and the player
  list figures (users/_index.json.gz).
- A figure the check reads wrong in the same way the site does is not caught.

--diff compares two published folders (each a users/ folder or a folder holding one) and lists
every changed value as run, field, old, new. Exit 1 when anything changed.
"""
import argparse
import datetime
import functools
import gzip
import json
import math
import os
import re
import sys
from collections import Counter, defaultdict
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(Path(__file__).resolve().parent), str(ROOT / "tools" / "power_curve")]
from cpu_affinity import avoid_cpu0  # noqa: E402
from derive_telemetry import public_events  # noqa: E402
from game_builds import build_key  # noqa: E402
from game_data_resolver import Resolver  # noqa: E402

MONTHS = "????-??.json.gz"
KEY = ROOT / "tools" / "answer_key.json"  # runs of one public profile, read by hand from their run files
ASSISTED_MODS = {"spireadvisor", "speedx"}  # auto-play mods: left out of every site-wide figure
UNCOUNTED_MODES = ("daily", "blitz", "custom")  # site totals count these in allRuns only
# Relics and events whose own screen offers cards (game source: Models/Relics/LeadPaperweight.cs,
# HeftyTablet.cs, MassiveScroll.cs; Models/Events/RoomFullOfCheese.cs, BrainLeech.cs).
CHOICE_RELICS = {"RELIC.LEAD_PAPERWEIGHT", "RELIC.HEFTY_TABLET", "RELIC.MASSIVE_SCROLL"}
# Each event's card screen, by the option that opens it.
CHOICE_EVENTS = {"EVENT.ROOM_FULL_OF_CHEESE": "GORGE", "EVENT.BRAIN_LEECH": "SHARE_KNOWLEDGE"}
# Game events event_catalog.json leaves out: the Ancients and the Fake Merchant.
EVENTS_OUTSIDE_CATALOG = ("EVENT.DARV", "EVENT.NEOW", "EVENT.NONUPEIPE", "EVENT.OROBAS", "EVENT.PAEL",
                          "EVENT.TANX", "EVENT.TEZCATARA", "EVENT.THE_ARCHITECT", "EVENT.VAKUU",
                          "EVENT.FAKE_MERCHANT")
NOT_CHOSEN_TYPES = ("Curse", "Status", "Quest")  # handed over, never picked from a screen
# Relics that put a fixed card in the deck as they are obtained, with no choice (game source:
# AfterObtained in Models/Relics/NeowsTorment.cs, JewelryBox.cs, Storybook.cs, SereTalon.cs,
# TanxsWhistle.cs, DowsingRod.cs, PaelsHorn.cs, DistinguishedCape.cs, LargeCapsule.cs).
HANDED_BY_RELIC = {
    "RELIC.NEOWS_TORMENT": ("CARD.NEOWS_FURY",), "RELIC.JEWELRY_BOX": ("CARD.APOTHEOSIS",),
    "RELIC.STORYBOOK": ("CARD.BRIGHTEST_FLAME",), "RELIC.SERE_TALON": ("CARD.WISH",),
    "RELIC.TANXS_WHISTLE": ("CARD.WHISTLE",), "RELIC.DOWSING_ROD": ("CARD.DOWSING",),
    "RELIC.PAELS_HORN": ("CARD.RELAX",), "RELIC.DISTINGUISHED_CAPE": ("CARD.APPARITION",),
    "RELIC.LARGE_CAPSULE": ("CARD.STRIKE_", "CARD.DEFEND_"),  # the character's basic Strike and Defend
}
# Relics that hand over cards the character's pool draws at random: (rarities, how many).
# ArcaneScroll.cs gives one Rare; ScrollBoxes.cs a bundle of three Commons and Uncommons, chosen
# against a bundle the save does not list. DustyTome.cs gives one Ancient card.
HANDED_AT_RANDOM = {"RELIC.ARCANE_SCROLL": (("Rare",), 1), "RELIC.SCROLL_BOXES": (("Common", "Uncommon"), 3),
                    "RELIC.DUSTY_TOME": (("Ancient",), 1)}
# Any text after the dot: mod content uses hyphens and other characters the game's own IDs do not.
GAME_ID = re.compile(r'"((?:CARD|RELIC|CHARACTER)\.[^"\\]+)"')
EVENT_ID = re.compile(r'"(EVENT\.[A-Z0-9_]+)"')  # as the site reads them


# The upload check refuses a run holding a string outside this (mirrors handler.SAFE_STRING_RE; a
# custom run's typed seed can have spaces), so such a run is rightly not published.
SAFE_SEED = re.compile(r"^[A-Za-z0-9_.\-]{0,80}$")
UNSAFE_SEED = "refused: seed has characters the upload check refuses"
# Some mods save free text on an enchanted card, and the upload check holds card props to the same
# rule (and ints to handler.MAX_ABS_INT).
UNSAFE_CARD = "refused: a card holds text the upload check refuses"
MAX_ABS_INT = 2 ** 53
NO_KEY_PROFILE = "answer key profile not published"
VOID_PARSER = 31  # the first parser that writes "granted" and "void" relic rows as the relic rules read them
# Shop list prices by rarity (game source: Models/RelicModel.cs MerchantCost); each was 25 more before
# v0.100.0 (patch notes). The shop rolls 0.85 to 1.15 of it (Entities/Merchant/MerchantRelicEntry.cs),
# then the discount relics apply (Models/Relics/MembershipCard.cs, TheCourier.cs).
RELIC_PRICES = {"Common": 175, "Uncommon": 225, "Rare": 275, "Shop": 200}
DISCOUNTS = {"RELIC.MEMBERSHIP_CARD": 0.5, "RELIC.THE_COURIER": 0.8}
PARASOL = "RELIC.LORDS_PARASOL"  # takes the whole shop for nothing
# The pick slots of a total: [picked rows (granted included), their wins, bought, their wins, offers,
# wins when skipped, granted, their wins].
SLOTS = ("picked", "pickedWins", "bought", "boughtWins", "offers", "skipWins", "granted", "grantedWins")
FIGHT_ROOMS = ("monster", "elite", "boss")  # an event's fight is a room of one of these too
LACKS_FIGHT = "lacks a fight"  # key of the informational count, by mod version

# -- Reading ------------------------------------------------------------------

def read_gz(path):
    with gzip.open(path, "rt", encoding="utf-8") as f:
        return json.load(f)


def number(v):
    return v if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def ids(items, key="id"):
    return [x.get(key) for x in items or [] if isinstance(x, dict) and x.get(key)]


def version_tuple(v):
    return tuple(int(n) for n in re.findall(r"\d+", v if isinstance(v, str) else ""))


def gameplay_mod(doc):
    """Whether the run lists a mod that says it changes gameplay (only the mod's uploads list any)."""
    reported = doc.get("slay_my_stats_mod")
    mods = reported.get("mods") if isinstance(reported, dict) else None
    return isinstance(mods, list) and any(isinstance(m, dict) and m.get("affects_gameplay") is True for m in mods)


def nodes_of(doc):
    return [n for act in doc.get("map_point_history") or [] if isinstance(act, list) for n in act]


def seat_of(doc, account):
    """The uploader's index in players: exact id, then numeric (some builds store the id as a
    float), then the only seat of a solo run. None when a co-op run does not name them."""
    players = doc.get("players") or []
    for i, p in enumerate(players):
        if str(p.get("id")) == account:
            return i
    for i, p in enumerate(players):
        try:
            if float(p.get("id")) == float(account):
                return i
        except (TypeError, ValueError):
            pass
    return 0 if len(players) <= 1 else None


@dataclass
class Game:
    """Game data the rules read: card types and every known content ID, over all the game-build snapshots."""
    card_types: dict
    known: frozenset
    builds: frozenset = frozenset()  # versions with a snapshot or an approved mapping to one
    card_info: dict = field(default_factory=dict)  # card: (rarity, pool)
    relic_rarity: dict = field(default_factory=dict)  # relic: rarity, from relic_data.json

    @classmethod
    def load(cls, root=ROOT):
        read = lambda p: json.loads(p.read_text(encoding="utf-8"))
        cards, relics = {}, {}
        snapshots = Resolver(root)
        if not snapshots.builds:
            raise SystemExit("no game-build snapshots in game_builds/: cannot tell known content from unknown")
        for build in sorted(snapshots.builds, key=build_key):  # the newest build's card type wins
            cards.update(snapshots.card_data(build))
            relics.update(snapshots.relic_data(build))
        known = set(cards) | set(relics)
        known |= {f"CHARACTER.{c['pool']}" for c in cards.values() if str(c.get("pool", "")).isupper()}
        known |= {k for k in read(root / "tools" / "retired_ids.json") if not k.startswith("_")}
        events = root / "event_catalog.json"
        if events.is_file():
            known |= set(read(events)) | set(EVENTS_OUTSIDE_CATALOG)
        builds = set(snapshots.builds)
        builds |= {b for b, target in snapshots.policy["mappings"].items() if target in snapshots.builds}
        prices = root / "relic_data.json"  # without it every shop price is "not judged", never a pass
        rarity = {k: v.get("rarity") for k, v in read(prices).items()} if prices.is_file() else {}
        return cls({k: v.get("type") for k, v in cards.items()}, frozenset(known), frozenset(builds),
                   {k: (v.get("rarity"), v.get("pool")) for k, v in cards.items()}, rarity)

    def unknown_in(self, doc):
        """Content IDs of a run that the game data does not have."""
        found = set(GAME_ID.findall(json.dumps(doc.get("players") or [])))
        if any(k.startswith("EVENT.") for k in self.known):
            found |= set(EVENT_ID.findall(json.dumps(doc.get("map_point_history") or [])))
        return found - self.known

    def holds(self, doc):
        """Whether the site keeps this copy off the page for content it does not know. It does not
        on a version newer than the first snapshot that has none of its own, unless the run lists
        a gameplay mod: the unknown IDs are then taken to be the new game's."""
        if not self.unknown_in(doc):
            return False
        build = doc.get("build_id")
        no_snapshot = (bool(self.builds) and bool(version_tuple(build)) and build not in self.builds
                       and version_tuple(build) >= min(map(version_tuple, self.builds)))
        return not no_snapshot or gameplay_mod(doc)


_GAME = None  # loaded once per process, and only if a rule asks for it


def use_game(game):
    global _GAME
    _GAME = game


def the_game():
    if _GAME is None:
        use_game(Game.load())
    return _GAME


def why_unpublishable(doc):
    """Why the site would not publish this copy of a run, or None if it would."""
    if len(nodes_of(doc)) < 3:
        return "under 3 floors"
    if type(doc.get("ascension")) is not int:
        return "refused: no ascension"
    if the_game().holds(doc):
        return "held: content the game data does not have"
    return None


def safe_value(v, depth):
    """Mirrors handler.check_safe on one value of a parsed run, depth levels down in it."""
    if depth > 12:
        return False
    if v is None or isinstance(v, bool):
        return True
    if isinstance(v, int):
        return abs(v) <= MAX_ABS_INT
    if isinstance(v, float):
        return math.isfinite(v)
    if isinstance(v, str):
        return SAFE_SEED.match(v) is not None
    if isinstance(v, list):
        return all(safe_value(x, depth + 1) for x in v)
    return all(safe_value(k, depth) and safe_value(x, depth + 1) for k, x in v.items())


def stored_props(card):
    """A saved card's typed prop lists as the site stores them: {name: value}, the last one winning."""
    groups = card.get("props")
    return {p["name"]: p.get("value") for g in (groups.values() if isinstance(groups, dict) else ())
            if isinstance(g, list) for p in g if isinstance(p, dict) and "name" in p}


def upload_refusal(doc, account):
    """Why the upload check would refuse this copy's values, or None. A teammate's deck is not stored."""
    if isinstance(doc.get("seed"), str) and not SAFE_SEED.match(doc["seed"]):
        return UNSAFE_SEED
    seat, players = seat_of(doc, account), doc.get("players") or []
    deck = players[seat].get("deck") if seat is not None and seat < len(players) else None
    # A stored props dict sits three levels down: run, finalDeck, card.
    if any(c.get("id") and not safe_value(stored_props(c), 3) for c in deck or []):
        return UNSAFE_CARD
    return None


def published_copy(docs):
    """Of one run's copies in upload order, the one the page is built from."""
    if len(docs) > 1:
        for doc in reversed(docs):
            if not why_unpublishable(doc):
                return doc
    return docs[-1]


def flagged_fights(doc):
    """The fights the mod's logHealth on this upload lists as incomplete: 0-based over every fight0 of
    the raw log."""
    reported = doc.get("slay_my_stats_mod")
    health = reported.get("logHealth") if isinstance(reported, dict) else None
    listed = health.get("incompleteFights") if isinstance(health, dict) and health.get("v") == 1 else None
    return {max(0, n) for n in listed[:50] if type(n) is int} if isinstance(listed, list) else set()


def cut_fight(log, events, flagged):
    """Whether a public fight was cut off: flagged by the mod, holding an `err` event, or left without
    `fight1` with a later fight in the log. An open last fight is the run's own end unless the log
    lacks a later fight, which makes the run partial anyway."""
    starts = [e.get("q") for e in sorted((e for e in log if isinstance(e, dict)), key=lambda e: e.get("q", 0))
              if e.get("k") == "fight0"]
    listed = {starts[n] for n in flagged if n < len(starts)}
    fights = []
    for e in events:
        if e.get("k") == "fight0":
            fights.append([e])
        elif fights and fights[-1][-1].get("k") != "fight1":
            fights[-1].append(e)
    return any(f[0].get("q") in listed or any(e.get("k") == "err" for e in f)
               or (f[-1].get("k") != "fight1" and i < len(fights) - 1) for i, f in enumerate(fights))


def log_facts(log, seat, solo, flagged=()):
    """Most cards played by hand in one turn and most energy in one turn (the energy the turn
    opened with plus what was gained after that), for one seat. None where the log cannot say,
    with the reason in "why". "unjudged" names why the log cannot prove either count. "fights"
    counts the log's fights by encounter, "events" its public events. "has" says whether the log holds
    anything to publish for each count, "cut" whether a fight was cut off."""
    plays, opened, gained, spent, left = Counter(), {}, Counter(), Counter(), {}
    indexed = False  # only logs with playIndex tell a replayed card from a second play
    attributed = False  # logs from before action0 did not record gained energy
    auto, seats = set(), False
    fights = Counter()
    played = False  # a play by hand, whether or not the log can count it
    events = public_events(log)
    for e in events:
        a, k = e.get("a") or {}, e.get("k")
        if k == "fight0":
            fights[a.get("enc")] += 1
        turn = (e.get("f"), e.get("t"))
        seats = seats or a.get("sourceSlot") is not None or a.get("targetSlot") is not None
        attributed = attributed or k == "action0"
        if k == "play1" and (a.get("sourceSlot") or 0) == seat:
            played = played or (a.get("auto") is not True and a.get("playIndex", 0) == 0)
            if a.get("auto") is not False:
                auto.add(turn)
            elif a.get("playIndex", 0) == 0:
                spent[turn] += a.get("energySpent") or 0
            if "playIndex" in a:
                indexed = True
                if a["playIndex"] == 0 and a.get("auto") is False:
                    plays[turn] += 1
        elif k == "turn0" and (a.get("targetSlot") or 0) == seat:
            opened[turn] = a.get("energy") or 0
        elif k == "energy+" and (a.get("targetSlot") or 0) == seat and turn in opened:
            gained[turn] += a.get("n") or 0
        elif k == "side1" and a.get("side") == "Player":
            left.setdefault(turn, a.get("energy"))
    unjudged = None
    if not solo and not seats:
        unjudged = "no seats"
    elif solo and indexed and any(opened[t] + gained[t] - spent[t] - left[t] != 0
                                  for t in opened if t not in auto and left.get(t) is not None):
        unjudged = "unproven"
    why = {}
    if not indexed:
        why["cards"] = "no play in the log carries a play index"
    if not opened:
        why["energy"] = "the log records no turn's opening energy"
    elif not attributed:
        why["energy"] = "the log is from before gained energy was recorded"
    return {"cards": None if "cards" in why else max(plays.values(), default=0),
            "energy": None if "energy" in why else max(v + gained[t] for t, v in opened.items()),
            "why": why, "unjudged": unjudged, "fights": fights,
            "events": len(events), "has": {"cards": played, "energy": attributed and bool(opened)},
            "cut": cut_fight(log, events, flagged)}


# -- One run ------------------------------------------------------------------

class NotJudged(Exception):
    """The source cannot prove this figure either way."""


class PlayerCheckFailed(RuntimeError):
    """A player's check raised. The text names only the type and line, so it is safe to log."""


class Run:
    """One published run beside its source copy."""

    def __init__(self, pub, doc, seat, log, game, other_logs=(), parser=None):
        self.pub, self.doc, self.log, self.game = pub, doc, log, game
        self.parser = parser  # of the profile the run is published in
        self.seat, self.other_logs = seat, other_logs
        players = doc.get("players") or [{}]
        self.player = players[seat] if seat < len(players) else {}
        self.nodes = nodes_of(doc)
        self.stats = []
        for n in self.nodes:
            s = n.get("player_stats") or []
            self.stats.append(s[seat] if seat < len(s) and isinstance(s[seat], dict) else {})
        self.timeline = pub.get("timeline") or []
        self.fight_nodes = [i for i, n in enumerate(self.nodes) if n.get("map_point_type") in ("elite", "boss")]

    @functools.cached_property
    def other_facts(self):
        """The facts of the other publishable copies' logs, read only once a rule has failed."""
        solo = len(self.doc.get("players") or []) <= 1
        return [log_facts(log, self.seat, solo, flagged_fights(doc)) for doc, log in self.other_logs]

    @functools.cached_property
    def from_shorter_copy(self):
        """Whether one other copy explains everything published: the one the records were read from
        (records.events is its number of public events, fewer than the kept log's), giving both turn
        records and the page's note."""
        records = self.pub.get("records") or {}

        def agrees(facts, key, fact):
            shown = (records.get(key) or {}).get("n")
            return not facts["has"][fact] if shown is None else shown == facts[fact]

        return any(f["events"] == records.get("events") and f["events"] < self.log["events"]
                   and agrees(f, "cardsInTurn", "cards") and agrees(f, "energyInTurn", "energy")
                   and not _coverage(self, f) for f in self.other_facts)

    def fights(self):
        """(node index, fight number, published fight) for each elite and boss."""
        return [(n, k, f) for k, (n, f) in enumerate(zip(self.fight_nodes, self.pub.get("fights") or []))]


def differs(field, published, expected):
    return [] if published == expected else [(field, published, expected)]


def fight_count(run):
    return differs("fights (count)", len(run.pub.get("fights") or []), len(run.fight_nodes))


# Each rule returns (items checked, [(field, published, expected)]), and may add a third list:
# one reason for each figure it could not judge.

def rule_identity(run):
    d, r = run.doc, run.pub
    pairs = [("won", r.get("won"), bool(d.get("win")) and not d.get("was_abandoned")),
             ("asc", r.get("asc"), d.get("ascension")),
             ("char", r.get("char"), str(run.player.get("character")).replace("CHARACTER.", "")),
             ("seed", r.get("seed"), d.get("seed")),
             ("build", r.get("build"), d.get("build_id")),
             ("mode", r.get("mode"), d.get("game_mode")),
             ("mp", bool(r.get("mp")), len(d.get("players") or []) > 1),
             ("floor", r.get("floor"), len(run.nodes)),
             ("timeline (count)", len(run.timeline), len(run.nodes))]
    return len(pairs), [x for pair in pairs for x in differs(*pair)]


def rule_deck(run):
    got = Counter((c.get("id"), c.get("upgrade") or 0) for c in run.pub.get("finalDeck") or [])
    want = Counter((c.get("id"), c.get("current_upgrade_level") or 0)
                   for c in run.player.get("deck") or [] if c.get("id"))
    return 1, differs("finalDeck", sorted((got - want).elements()), sorted((want - got).elements()))


def rule_relics(run):
    got = Counter(ids(run.pub.get("finalRelics")))
    want = Counter(ids(run.player.get("relics")))
    return 1, differs("finalRelics", sorted((got - want).elements()), sorted((want - got).elements()))


def rule_minutes(run):
    return 1, differs("mins", run.pub.get("mins"), round((run.doc.get("run_time") or 0) / 60, 1))


def rule_gold(run):
    return 1, differs("goldGained", run.pub.get("goldGained"),
                      sum(number(s.get("gold_gained")) or 0 for s in run.stats))


def rule_hp(run):
    """HP entering a floor is the HP the game recorded leaving the floor before."""
    entering = {}
    for n in range(1, len(run.nodes)):
        prev = run.stats[n - 1]
        if (number(prev.get("max_hp")) or 0) > 0 and number(prev.get("current_hp")) is not None:
            entering[n] = prev["current_hp"]
    bad, checked = [], 0
    for n, hp in entering.items():
        if n < len(run.timeline):
            checked += 1
            bad += differs(f"timeline[{n}].hpBefore", run.timeline[n].get("hpBefore"), hp)
    for n, k, fight in run.fights():
        if n in entering:
            checked += 1
            bad += differs(f"fights[{k}].hp", fight.get("hp"), entering[n])
    return checked, bad


def _picked(s, key):
    return [x for x in s.get(key) or [] if x.get("was_picked")]


def _screens(run):
    """(floor, player stats, source, cards gained, proven) of each floor that offers a card screen.
    "proven": the save lists no card at all, but the option taken opens the event's screen."""
    for n, (node, s) in enumerate(zip(run.nodes, run.stats)):
        if n >= len(run.timeline) or run.timeline[n].get("type") == "shop":
            continue
        room = (node.get("rooms") or [{}])[0].get("model_id")
        relics = CHOICE_RELICS & set(ids(_picked(s, "relic_choices"), "choice"))
        if not (relics or room in CHOICE_EVENTS):
            continue
        taken = Counter(c for c in ids(s.get("cards_gained"))
                        if run.game.card_types.get(c) not in NOT_CHOSEN_TYPES)
        option = f".options.{CHOICE_EVENTS.get(room)}."
        proven = (room in CHOICE_EVENTS and not s.get("card_choices")
                  and any(option in str((c.get("title") or {}).get("key")) for c in s.get("event_choices") or []))
        yield n, s, room if room in CHOICE_EVENTS else " + ".join(sorted(relics)), taken, proven


def _copies_per_card(run, floor):
    """Deck entries each added card makes: the Hoarder modifier adds two more copies
    (Models/Modifiers/Hoarder.cs), Bing Bong one more (Models/Relics/BingBong.cs)."""
    hoarder = any(m.get("id") == "MODIFIER.HOARDER" for m in run.doc.get("modifiers") or [] if isinstance(m, dict))
    bing = any(r.get("id") == "RELIC.BING_BONG" and (number(r.get("floor_added_to_deck")) or 0) <= floor + 1
               for r in run.player.get("relics") or [])
    return 1 + 2 * hoarder + bing


def _picks_from(run, stats, rest):
    """Of the cards gained and not flagged as picked, take out those a relic obtained on this floor
    hands over. Returns (rest, [(cards, picks among them)]) where a random hand-out leaves it
    unknown which of several cards was picked."""
    relics = set(ids(_picked(stats, "relic_choices"), "choice"))
    fixed = [c for relic in relics for c in HANDED_BY_RELIC.get(relic, ())]
    rest = Counter({c: n for c, n in rest.items()
                    if not any(c.startswith(f) if f.endswith("_") else c == f for f in fixed)})
    groups = []
    pool = str(run.player.get("character")).replace("CHARACTER.", "")
    for relic, (rarities, count) in HANDED_AT_RANDOM.items():
        if relic not in relics:
            continue
        cards = [c for c in rest
                 if run.game.card_info.get(c, (None, None))[0] in rarities
                 and run.game.card_info[c][1] == pool]
        total = sum(rest[c] for c in cards)
        if total <= count:
            for c in cards:
                del rest[c]
        elif len(cards) == 1:
            rest[cards[0]] -= count
        else:
            groups.append((cards, total - count))
    return rest, groups


def rule_choice_pick(run):
    """At a choose-a-card screen the picks are the cards flagged as picked, plus the cards gained
    that nothing handed over: each shows as taken, and nothing else does."""
    checked, bad, unjudged = 0, [], []
    for n, s, source, taken, proven in _screens(run):
        if proven:
            continue  # choice_gain's
        flagged = Counter((c.get("card") or {}).get("id") for c in _picked(s, "card_choices"))
        per = _copies_per_card(run, n)
        originals = Counter({c: -(-count // per) for c, count in taken.items()})
        rest, groups = _picks_from(run, s, originals - flagged)
        floor = run.timeline[n]
        shown = Counter((floor.get("cardsRewarded") or []) + (floor.get("cardsBought") or []))
        offered = Counter({card: sum(o.get("floor") == n and bool(o.get("picked")) for o in offers)
                           for card, offers in (run.pub.get("cardsOffered") or {}).items()})
        for card in sorted(set(originals) | set(shown) | set(+offered)):
            checked += 1
            if max(shown[card], offered[card]) > flagged[card] + rest[card]:
                bad.append((f"timeline[{n}].cardsRewarded", "not a pick in the run file", card))
        if len(_picked(s, "card_choices")) == len(s.get("card_choices") or []):
            # no turned-down card listed: the file records no screen, a missing card may be a hand-out
            unjudged += [f"gained card, no turned-down card listed and no option proving a screen, {source}"] \
                * sum(rest.values())
            continue
        grouped = {c for cards, _ in groups for c in cards}
        for card, count in rest.items():
            if card not in grouped and count and shown[card] < count + flagged[card]:
                where = "skipped" if card in (floor.get("cardsSkipped") or []) else "missing"
                bad.append((f"timeline[{n}].cardsRewarded", where, card))
        for cards, picks in groups:
            got = sum(max(0, shown[c] - flagged[c]) for c in cards)
            if got != picks:
                bad.append((f"timeline[{n}].cardsRewarded", f"{got} of these", f"{picks} of {sorted(cards)}"))
    return checked, bad, unjudged


def rule_choice_gain(run):
    """A card chosen on a screen whose turned-down cards were not recorded is an event gain, and no
    offer: in pick rates it would be a pick with nothing rejected."""
    checked, bad = 0, []

    def at(field, card, n):
        return sum(o.get("floor") == n for o in (run.pub.get(field) or {}).get(card) or [])

    for n, _, source, taken, proven in _screens(run):
        for card, count in taken.items() if proven else ():
            checked += 1
            got = (at("eventCardsGained", card, n), at("cardsOffered", card, n))
            if got != (count, 0):
                bad.append((f"floor {n} {source} {card} (eventCardsGained, cardsOffered)", got, (count, 0)))
    return checked, bad


def _held_before(run, gained, lost, start):
    held, out = start, []
    for s in run.stats:
        out.append(held)
        held += gained(s) - lost(s)
    return out


def rule_potions(run):
    """Potions held going into an elite or boss: picked up, less used and thrown away."""
    gained = lambda s: [c.get("choice") for c in _picked(s, "potion_choices")]
    lost = lambda s: (s.get("potion_used") or []) + (s.get("potion_discarded") or [])
    held = Counter()
    for s in run.stats:
        held.update(gained(s))
        held.subtract(lost(s))
        if run.fight_nodes and any(n < 0 for n in held.values()):
            raise NotJudged("a potion was used or thrown away with no recorded gain")
    before = _held_before(run, lambda s: len(gained(s)), lambda s: len(lost(s)), 0)
    bad = fight_count(run)
    for n, k, fight in run.fights():
        bad += differs(f"fights[{k}].potions", fight.get("potions"), before[n])
    return len(run.fight_nodes), bad


def _held_picks(run):
    """For each floor, the picked relics this player really held: each is in the final relic list or
    among relics_removed from that floor on. A pick in neither went to someone else (a co-op chest
    hands it to a teammate). The latest picks are matched first."""
    removed = [Counter(s.get("relics_removed") or []) for s in run.stats]
    final = Counter(ids(run.player.get("relics")))
    held = [[] for _ in run.stats]
    for n in reversed(range(len(run.stats))):
        for relic in ids(_picked(run.stats[n], "relic_choices"), "choice"):
            gone = next((r for r in removed[n:] if r[relic] > 0), None)
            source = final if gone is None else gone
            if source[relic] > 0:
                source[relic] -= 1
                held[n].append(relic)
    return held


def rule_fight_relics(run):
    """Relics held going into an elite or boss. A relic with no recorded pick counts from the floor
    written on the relic itself, or from the start when it has none."""
    picks = _held_picks(run)
    removed = [len(s.get("relics_removed") or []) for s in run.stats]
    start = len(ids(run.player.get("relics"))) + sum(removed) - sum(map(len, picks))
    unrecorded = Counter(ids(run.player.get("relics")))
    unrecorded -= Counter(c for floor in picks for c in floor)
    late = []  # floors (from 1) of the unrecorded relics
    for relic in run.player.get("relics") or []:
        if unrecorded[relic.get("id")] > 0 and (number(relic.get("floor_added_to_deck")) or 0) > 1:
            unrecorded[relic.get("id")] -= 1
            late.append(relic["floor_added_to_deck"])
    before, held = [], start - len(late)
    for n, (got, gone) in enumerate(zip(picks, removed)):
        before.append(held + sum(floor <= n for floor in late))
        held += len(got) - gone
    bad = fight_count(run)
    for n, k, fight in run.fights():
        bad += differs(f"fights[{k}].relics", fight.get("relics"), before[n])
    return len(run.fight_nodes), bad


def rule_fight_result(run):
    """An elite or boss is lost only where an unwon run ended with this player at 0 HP."""
    bad, unjudged = fight_count(run), []
    won = bool(run.doc.get("win")) and not run.doc.get("was_abandoned")
    for n, k, fight in run.fights():
        if not (number(run.stats[n].get("max_hp")) or 0) > 0:
            unjudged.append("the fight's node has a blank record for this player")
            continue
        ended_here = n == len(run.nodes) - 1 and not won
        hp = number(run.stats[n].get("current_hp"))
        bad += differs(f"fights[{k}].won", fight.get("won"), not (ended_here and not (hp or 0) > 0))
    return len(run.fight_nodes), bad, unjudged


def rule_boss_deaths(run):
    """The bosses a run reached, by act, and the act whose boss ended it. The page's side pairs the
    boss fights in order with the timeline's boss nodes and takes the act from the node; the run
    file's side reads the acts of the map and killed_by_encounter, never a player's HP."""
    nodes = [n for n in run.timeline if n.get("type") == "boss"]
    fights = [f for f in run.pub.get("fights") or [] if f.get("type") == "boss"]
    acts = [n.get("act") for n in nodes[:len(fights)]]
    history = run.doc.get("map_point_history") or []
    reached = [a for a, floors in enumerate(history, 1) for n in floors or [] if n.get("map_point_type") == "boss"]
    died = []
    if run.nodes and not (run.doc.get("win") and not run.doc.get("was_abandoned")):
        last = run.nodes[-1]
        if (last.get("map_point_type") == "boss"
                and run.doc.get("killed_by_encounter") in ids(last.get("rooms"), "model_id")):
            died = [max(a for a, floors in enumerate(history, 1) if floors)]
    return 1, (differs("boss fights (count)", len(fights), len(nodes))
               + differs("boss reached", acts, reached)
               + differs("boss deaths", [a for a, f in zip(acts, fights) if not f.get("won")], died))


def _turn_record(run, key, fact):
    if run.log is None:
        return 0, []  # no log to compare with
    if run.log["unjudged"]:
        raise NotJudged(run.log["unjudged"])
    want = run.log[fact]
    if want is None:
        raise NotJudged(run.log["why"][fact])
    shown = ((run.pub.get("records") or {}).get(key) or {}).get("n")
    if shown is None and not want:
        return 0, []  # nothing to show
    if shown is None and run.log.get("unpublishable"):
        raise NotJudged("the only log is on a copy the site holds or refuses")
    return 1, differs(f"records.{key}.n", shown, want)


def rule_cards_turn(run):
    return _turn_record(run, "cardsInTurn", "cards")


def rule_energy_turn(run):
    return _turn_record(run, "energyInTurn", "energy")


def _compare_fights(run, facts):
    """Whether the run file holds a fight the log does not. A fight room with no model_id is taken
    as any log fight the named ones leave over."""
    held = Counter(room.get("model_id") or None for n in run.nodes for room in n.get("rooms") or []
                   if room.get("room_type") in FIGHT_ROOMS)
    unnamed = held.pop(None, 0)
    return bool(held - facts["fights"]) or unnamed > sum((facts["fights"] - held).values())


def _lacks_fight(run, facts):
    """_compare_fights, once for each log of a run."""
    if "lacks" not in facts:
        facts["lacks"] = _compare_fights(run, facts)
    return facts["lacks"]


def _page_partial(run):
    """Whether the run page takes the run's fight numbers as partial: a fight floor with no measured row."""
    measured = {row.get("floor") for row in run.pub.get("measured") or []}
    return any(e.get("turns") and (e.get("fight") or e.get("enc"))
               and (e.get("floor") is None or e["floor"] + 1 not in measured)
               for e in run.timeline)


def _coverage(run, facts):
    partial = _page_partial(run)
    if _lacks_fight(run, facts) or facts["cut"]:
        return [] if partial else [("measured", "whole", "partial")]
    return [("measured", "partial", "whole")] if partial else []


def rule_log_coverage(run):
    """The page's note about missing fights is right: it is there when the log lacks a fight or one
    was cut off."""
    if not run.pub.get("records"):
        return 0, []
    if run.log is None:
        raise NotJudged("no event log to compare with")
    return 1, _coverage(run, run.log)


def _relic_rows(run):
    """{floor: [(relic, row)]} of the page's relicsOffered."""
    if type(run.parser) is not int:
        raise NotJudged("no profile summary says which parser read the run")
    if run.parser < VOID_PARSER:
        raise NotJudged(f"parsed before v{VOID_PARSER}: the record has no void rows")
    out = defaultdict(list)
    for relic, rows in (run.pub.get("relicsOffered") or {}).items():
        for row in rows:
            out[row.get("floor")].append((relic, row))
    return out


def _row_state(row):
    """picked, granted, skipped or "void <why>"; a combination the page may not hold is spelled out."""
    picked, granted, void = row.get("picked"), row.get("granted"), row.get("void")
    if void:
        return f"void {void}" if not picked and not granted and void in ("gold", "roll") else f"bad: {row}"
    if granted:
        return "granted" if picked else "bad: granted and not picked"
    return "picked" if picked else "skipped"


def _obtained(run, n):
    return Counter(ids(_picked(run.stats[n], "relic_choices"), "choice"))


def rule_relics_obtained(run):
    """Each relic the run file says was obtained on a floor is one picked row (bought, chosen or
    granted), and there is no picked row for any other."""
    rows = _relic_rows(run)
    got, bad = Counter(), []
    for floor, found in rows.items():
        for relic, row in found:
            state = _row_state(row)
            if state.startswith("bad") or type(floor) is not int or not 0 <= floor < len(run.nodes):
                bad.append((f"floor {floor} {relic} row", state, "a floor of the run and one known kind of row"))
            elif row.get("picked"):
                got[floor, relic] += 1
    want = Counter({(n, relic): count for n in range(len(run.nodes)) for relic, count in _obtained(run, n).items()})
    for floor, relic in sorted(set(got) | set(want)):
        bad += differs(f"floor {floor} {relic} picked rows", got[floor, relic], want[floor, relic])
    return int(bool(rows or want or bad)), bad


def _is_room(node, kind):
    return any(r.get("room_type") == kind for r in node.get("rooms") or [] if isinstance(r, dict))


def _price(run, relic, roll, held):
    """The shop's price at one end of its roll, or None for a relic with no known list price."""
    base = RELIC_PRICES.get(run.game.relic_rarity.get(relic))
    version = version_tuple(run.doc.get("build_id"))
    if base is None or not version:
        return None
    cost = round((base + (25 if version < (0, 100, 0) else 0)) * roll)
    for discount, factor in DISCOUNTS.items():
        if discount in held:
            cost *= factor
    return int(cost + 1e-9)


def rule_relics_afford(run):
    """Shops, on raw facts only: each relic left unpicked on the shelf is one unpicked row and there are
    no others, what counts as bought was paid for, a relic the player could not have paid for is not
    offered, one they certainly could is not void "gold", and every game relic on a shelf has a price."""
    rows = _relic_rows(run)
    checked, bad, unjudged = 0, [], []
    held, before = Counter(), None  # relics held and gold on entering the floor
    for n, (node, s) in enumerate(zip(run.nodes, run.stats)):
        entering, gold_before = +held, before
        held.update(_obtained(run, n))
        held.subtract(s.get("relics_removed") or [])
        before = number(s.get("current_gold"))
        if not _is_room(node, "shop"):
            continue
        left = Counter(c["choice"] for c in s.get("relic_choices") or [] if c.get("choice") and not c.get("was_picked"))
        if not (left or rows.get(n)):
            continue
        checked += 1
        unpicked = Counter(relic for relic, row in rows.get(n, []) if not row.get("picked"))
        for relic in sorted(set(left) | set(unpicked)):
            bad += differs(f"floor {n} shop {relic} unpicked rows", unpicked[relic], left[relic])
        gained, spent, after = number(s.get("gold_gained")) or 0, number(s.get("gold_spent")) or 0, \
            number(s.get("current_gold"))
        free = run.doc.get("game_mode") == "blitz" or PARASOL in entering
        if n:
            gold = None if gold_before is None else gold_before + gained
        else:
            gold = None if after is None else after + spent + (number(s.get("gold_lost")) or 0)
        bought = s.get("bought_relics")  # not written by every build
        paid, said = spent, "gold_spent"
        if gold is not None and after is not None and gold - after > spent:
            # some co-op saves book a purchase as gold_lost, not gold_spent: the gold still fell
            paid, said = gold - after, "gold fell by"
        discounted = entering | Counter(x for x in _obtained(run, n) if x in DISCOUNTS)
        def unpriced(at, state, relic, what):
            # only another mod's relic may lack a price: a game relic on a shelf must have one
            game = run.game.relic_rarity
            if version_tuple(run.doc.get("build_id")) and game and (relic in game or relic in run.game.known):
                bad.append((f"{at} game relic with no price", state, "a price for every game relic on a shelf"))
            else:
                unjudged.append(f"{what} with no known price")

        for relic, row in rows[n]:
            state, at = _row_state(row), f"floor {n} shop {relic}"
            low, high = _price(run, relic, 0.85, discounted), _price(run, relic, 1.15, entering)
            if state == "void roll":
                bad.append((at, state, "no roll in a shop"))
            elif free:
                if state in ("picked", "skipped"):
                    bad.append((f"{at} (Blitz or Lord's Parasol shop)", state, "granted or void gold"))
            elif state == "granted":
                if bought is not None and relic in bought:
                    bad.append((f"{at} (in bought_relics)", state, "picked"))
            elif state == "picked":
                if bought and relic not in bought:
                    bad.append((f"{at} (not in bought_relics)", state, "a relic the node says was bought"))
                if not paid > 0:
                    bad.append((f"{at} bought with no gold paid", spent, "gold_spent over 0, or gold that fell"))
                elif low is not None and paid < low:
                    bad.append((f"{at} bought below the lowest price", f"{said} {paid}", f"at least {low}"))
                elif low is None:
                    unpriced(at, state, relic, "bought relic")
            elif low is None:
                unpriced(at, state, relic, "shelf relic")
            elif state == "skipped":
                if gold is None:
                    unjudged.append("no record of the gold on entering the shop")
                elif gold < low:
                    bad.append((f"{at} offered under the lowest price", f"offered with {gold} gold",
                                f"void gold, lowest price {low}"))
            elif state == "void gold":
                if after is None:
                    unjudged.append("no record of the gold on leaving the shop")
                elif after >= high:
                    bad.append((f"{at} void with the highest price covered", f"void with {after} gold left",
                                f"offered, highest price {high}"))
    return checked, bad, unjudged


def _votes(run):
    """{floor: (options, taken)} of the mod's "treasure" help entries, the last one of a floor."""
    mod = run.doc.get("slay_my_stats_mod")
    entries = mod.get("help") if isinstance(mod, dict) else None
    full = lambda x: f"RELIC.{x}"
    out = {}
    for e in entries if isinstance(entries, list) else []:
        if not (isinstance(e, dict) and e.get("kind") == "treasure" and type(e.get("floor")) is int):
            continue
        taken, options = e.get("taken"), e.get("options")
        if isinstance(taken, str) and isinstance(options, list):
            out[e["floor"] - 1] = ([full(x) for x in options], None if taken == "SKIP" else full(taken))
    return out


def rule_relics_vote(run):
    """Multiplayer chests: a logged vote with two or more options is the only source of an offer. The
    voted relic is picked if obtained and void "roll" if a different option was obtained."""
    if len(run.doc.get("players") or []) <= 1:
        return 0, []
    rows = _relic_rows(run)
    blitz, votes = run.doc.get("game_mode") == "blitz", _votes(run)
    checked, bad = 0, []
    for n, node in enumerate(run.nodes):
        if not (_is_room(node, "treasure") or n in votes):
            continue
        obtained = _obtained(run, n)
        options, taken = votes.get(n, ([], None))
        want = Counter({(relic, "granted"): count for relic, count in obtained.items()})
        usable = not blitz and len(options) > 1 and (taken is None or taken in options)
        mine = [x for x in obtained if x in options]
        if usable and taken is None and not obtained:
            want = Counter((x, "skipped") for x in options)
        elif usable and taken is not None and len(mine) == 1 and sum(obtained.values()) == 1:
            won = mine[0]
            want = Counter((x, "skipped") for x in options if x not in (won, taken))
            want[won, "picked" if won == taken else "granted"] += 1
            if won != taken:
                want[taken, "void roll"] += 1
        got = Counter((relic, _row_state(row)) for relic, row in rows.get(n, []))
        if not (got or want):
            continue
        checked += 1
        if got != want:
            name = "voted chest" if n in votes else "chest with no logged vote"
            bad.append((f"floor {n} {name} rows", sorted(map(list, got.elements())),
                        sorted(map(list, want.elements()))))
    return checked, bad


def cheaper_before_v0_100(run, field, published, expected):
    """A purchase under the lowest price on a build before v0.100.0: the price is worked out from the
    relic's rarity today, and the relics seen there were presumably cheaper then."""
    version = version_tuple(run.doc.get("build_id"))
    return field.endswith(" bought below the lowest price") and bool(version) and version < (0, 100, 0)


def from_shorter_copy(run, field, published, expected):
    return run.from_shorter_copy


SHORTER_COPY = (("published from a shorter copy of the log", from_shorter_copy),)


def abandoned_in_fight(run, field, published, expected):
    """Abandoned runs are losses: the elite or boss the player quit in is stored as lost."""
    m = re.match(r"fights\[(\d+)\]\.won", field)
    return bool(m and run.doc.get("was_abandoned") and published is False
                and run.fight_nodes[int(m.group(1))] == len(run.nodes) - 1)


def abandoned_death(run, field, published, expected):
    """Abandoned runs are losses, and a quit run's file and page need not agree on whether the boss
    it was quit at killed it. Every earlier boss's death, and the bosses reached, must still match."""
    if not (field == "boss deaths" and run.doc.get("was_abandoned")
            and run.nodes and run.nodes[-1].get("map_point_type") == "boss"):
        return False
    quit_act = max(a for a, floors in enumerate(run.doc.get("map_point_history") or [], 1) if floors)
    earlier = lambda acts: acts[:-1] if acts[-1:] == [quit_act] else acts
    return earlier(published) == earlier(expected)


@dataclass(frozen=True)
class Rule:
    name: str
    field: str   # the published field it ends at
    truth: str   # where the expected value comes from
    fn: object = None  # per run; None for completeness and site_totals, which span runs
    exceptions: tuple = ()  # (reason, predicate(run, field, published, expected))


RULES = [
    Rule("completeness", "users/<slug>/<month>.runs", "raw run files; known IDs from the game data"),
    Rule("identity", "won, asc, char, seed, build, mode, mp, floor", "run file fields", rule_identity),
    Rule("deck", "finalDeck", "players[].deck", rule_deck),
    Rule("relics", "finalRelics", "players[].relics", rule_relics),
    Rule("minutes", "mins", "run_time", rule_minutes),
    Rule("gold_gained", "goldGained", "sum of player_stats.gold_gained", rule_gold),
    Rule("hp_entering", "timeline[].hpBefore, fights[].hp", "previous node's current_hp", rule_hp),
    Rule("choice_pick", "timeline[].cardsRewarded", "cards_gained at a choose-a-card screen", rule_choice_pick),
    Rule("choice_gain", "eventCardsGained, not cardsOffered", "cards_gained and event_choices", rule_choice_gain),
    Rule("potions_held", "fights[].potions", "potion_choices, potion_used, potion_discarded", rule_potions),
    Rule("relics_held", "fights[].relics", "players[].relics, relic_choices, relics_removed", rule_fight_relics),
    Rule("fight_result", "fights[].won", "win, was_abandoned, current_hp on the last node", rule_fight_result,
         (("abandoned run, the fight it was quit in", abandoned_in_fight),)),
    Rule("boss_deaths", "fights[] and timeline[] boss rooms", "killed_by_encounter and the act the map ends in",
         rule_boss_deaths, (("abandoned run, boss death", abandoned_death),)),
    Rule("cards_in_turn", "records.cardsInTurn", "log play1 events", rule_cards_turn, SHORTER_COPY),
    Rule("energy_in_turn", "records.energyInTurn", "log turn0 and energy+ events", rule_energy_turn, SHORTER_COPY),
    Rule("log_coverage", "measured", "fights in the log vs fights in the run file", rule_log_coverage, SHORTER_COPY),
    Rule("relics_obtained", "relicsOffered picked rows", "relic_choices was_picked", rule_relics_obtained),
    Rule("relics_afford", "relicsOffered shop rows", "bought_relics, gold and relic prices", rule_relics_afford,
         (("bought under today's lowest price on a build before v0.100.0", cheaper_before_v0_100),)),
    Rule("relics_vote", "relicsOffered multiplayer chest rows", "the mod's treasure votes", rule_relics_vote),
    Rule("site_totals", "users/_stats.json.gz", "a count of the published runs"),
    Rule("answer_key", "the published run", "tools/answer_key.json, read by hand"),
]
BY_NAME = {r.name: r for r in RULES}


# -- Site totals --------------------------------------------------------------

def add_to_totals(t, pub, slug=None):
    """One published run into a flat {path: number} count of what the site-wide stats hold. A won
    run is also noted as a tuple key, a candidate for the fastest win."""
    mods = pub.get("mods") or []
    if pub.get("floor") in (0, 1, 2) or pub.get("assisted") is True \
            or any(str(m.get("id") or "").strip().lower() in ASSISTED_MODS for m in mods):
        return
    t["allRuns"] += 1
    if pub.get("mode") in UNCOUNTED_MODES:
        return
    mode, won, char = "multi" if pub.get("mp") else "solo", bool(pub.get("won")), pub.get("char") or "UNKNOWN"
    mins, asc = pub.get("mins") or 0, pub.get("asc")
    cohort = "dread" if pub.get("mode") == "dread" else str(asc) if type(asc) is int and asc >= 0 else "unknown"
    t[f"{mode}.runs"] += 1
    t[f"{mode}.wins"] += won
    t[f"{mode}.minutes"] += mins
    if won and mins > 0:
        t[("fastestWin", mode, mins, slug, char, pub.get("ts"))] += 1
    pairs = [(f"chars.{char}", won), (f"ascPicks.{cohort}.chars.{char}", won)]
    pairs += [(f"cards.{i}", won) for i in {c.get("id") for c in pub.get("finalDeck") or []} if i]
    pairs += [(f"relics.{i}", won) for i in {c.get("id") for c in pub.get("finalRelics") or []} if i]
    for key, win in pairs:
        t[f"{mode}.{key}.runs"] += 1
        t[f"{mode}.{key}.wins"] += win
    for kind in ("cards", "relics"):
        offered = pub.get(f"{kind[:-1]}sOffered") or {}
        # An Ancient offers at least three relics: a node listing one that was not handed over is an old
        # record that kept only the relic taken. The site counts that relic as granted (obtained, no offer)
        # and leaves out a row that was not picked.
        alone = Counter((o.get("floor"), o.get("enc")) for rows in offered.values() for o in rows
                        if kind == "relics" and o.get("type") == "ancient" and not o.get("granted"))
        for item, rows in offered.items():
            q = dict.fromkeys(SLOTS, 0)
            for o in rows:
                partial = o.get("type") == "ancient" and alone[o.get("floor"), o.get("enc")] == 1
                granted, picked = bool(o.get("granted")) or partial, bool(o.get("picked"))
                if o.get("void") or (partial and not picked):
                    continue
                q["offers"] += not granted
                q["skipWins"] += won and not picked
                q["picked"] += picked
                q["pickedWins"] += picked and won
                q["granted"] += granted
                q["grantedWins"] += granted and won
                bought = picked and not granted and o.get("type") == "shop"
                q["bought"] += bought
                q["boughtWins"] += bought and won
            for at in (f"{mode}.picks.{char}.{kind}.{item}", f"{mode}.ascPicks.{cohort}.picks.{char}.{kind}.{item}"):
                for slot, n in q.items():
                    t[f"{at}.{slot}"] += n
    fights = pub.get("fights") or []
    if not won and fights and fights[-1].get("won") is False and fights[-1].get("enc"):
        t[f"{mode}.killers.{fights[-1]['enc']}"] += 1


def published_totals(stats):
    """The same flat count, read from _stats.json.gz."""
    t = Counter(allRuns=stats.get("allRuns", 0))

    def pairs(prefix, table):
        for key, (runs, wins) in (table or {}).items():
            t[f"{prefix}.{key}.runs"], t[f"{prefix}.{key}.wins"] = runs, wins

    def picks(prefix, by_char):
        for char, kinds in (by_char or {}).items():
            for kind in ("cards", "relics"):
                for item, q in (kinds.get(kind) or {}).items():
                    for slot, n in zip(SLOTS, q):
                        t[f"{prefix}.{char}.{kind}.{item}.{slot}"] = n

    for mode in ("solo", "multi"):
        m = stats.get(mode) or {}
        for k in ("runs", "wins", "minutes"):
            t[f"{mode}.{k}"] = m.get(k, 0)
        for kind in ("chars", "cards", "relics"):
            pairs(f"{mode}.{kind}", m.get(kind))
        for enc, n in (m.get("killers") or {}).items():
            t[f"{mode}.killers.{enc}"] = n
        picks(f"{mode}.picks", m.get("picks"))
        for cohort, grouped in (m.get("ascPicks") or {}).items():
            pairs(f"{mode}.ascPicks.{cohort}.chars", grouped.get("chars"))
            picks(f"{mode}.ascPicks.{cohort}.picks", grouped.get("picks"))
    return t


def slot_identities(stats):
    """(field, published, expected) of every pick table entry: obtained = picks + granted, offers =
    picks + skips, and wins never above their counts."""
    for mode in ("solo", "multi"):
        m = stats.get(mode) or {}
        tables = [(f"{mode}.picks", m.get("picks"))]
        tables += [(f"{mode}.ascPicks.{c}.picks", g.get("picks")) for c, g in (m.get("ascPicks") or {}).items()]
        for prefix, by_char in tables:
            for char, kinds in (by_char or {}).items():
                for kind in ("cards", "cardsSince", "relics"):
                    for item, q in (kinds.get(kind) or {}).items():
                        v = dict(zip(SLOTS, list(q) + [0] * len(SLOTS)))
                        picks = v["picked"] - v["granted"]
                        skips = v["offers"] - picks
                        limits = [("granted", "picked"), ("pickedWins", "picked"), ("boughtWins", "bought"),
                                  ("grantedWins", "granted"), ("grantedWins", "pickedWins")]
                        broken = [f"{a} {v[a]} over {b} {v[b]}" for a, b in limits if v[a] > v[b]]
                        broken += [f"bought {v['bought']} over picks {picks}"] if v["bought"] > picks else []
                        broken += [f"picks {picks} over offers {v['offers']}"] if skips < 0 else []
                        broken += [f"skipWins {v['skipWins']} over skips {skips}"] if v["skipWins"] > skips else []
                        if stats.get("givenVersion"):  # slot 7 is complete only then
                            wins = v["pickedWins"] - v["grantedWins"]
                            broken += [f"wins of picks {wins} over picks {picks}"] if wins > picks else []
                        yield f"{prefix}.{char}.{kind}.{item} identities", broken, []


def fastest_wins(stats, candidates):
    """(field, published, expected) of each mode's fastest win record. Any run tied for the
    fastest may hold it."""
    for mode in ("solo", "multi"):
        rec = ((stats.get(mode) or {}).get("records") or {}).get("fastestWin")
        mine = [c[2:] for c in candidates if c[1] == mode]
        if not rec and not mine:
            continue
        best = min((c[0] for c in mine), default=None)
        got = tuple(rec.get(k) for k in ("mins", "slug", "char", "ts")) if rec else None
        tied = [c for c in mine if c[0] == best]
        yield f"{mode}.records.fastestWin", got, got if got in tied else (tied[0] if tied else None)


# -- Answer key ---------------------------------------------------------------

def card_name(card):
    """A card as the key names it: no CARD. prefix and no upgrade mark."""
    return str(card).replace("CARD.", "").split("+")[0]


def key_differences(pub, expected):
    """(field, published, key) wherever a published run differs from the hand-read one. A null in the
    key is not compared."""
    fights, want = pub.get("fights") or [], expected["fights"]
    pairs = [("won", pub.get("won"), expected["won"]),
             ("asc", pub.get("asc"), expected["ascension"]),
             ("floor", pub.get("floor"), expected["floors"]),
             ("finalDeck (count)", len(pub.get("finalDeck") or []), expected["final_deck_size"]),
             ("finalRelics (count)", len(pub.get("finalRelics") or []), expected["final_relic_count"]),
             ("goldGained", pub.get("goldGained"), expected["gold_gained_total"]),
             ("fights (count)", len(fights), len(want))]
    for k, (fight, key) in enumerate(zip(fights, want)):
        potions, relics = key["potions_held"], key["relics_held"]
        pairs += [(f"fights[{k}].won", fight.get("won"), key["result"] == "won"),
                  (f"fights[{k}].hp", fight.get("hp"), key["hp_entering"])]
        if potions is not None:
            pairs.append((f"fights[{k}].potions", fight.get("potions"), len(potions)))
        if relics is not None:
            pairs.append((f"fights[{k}].relics", fight.get("relics"), len(relics)))
    bad = [x for pair in pairs if pair[2] is not None for x in differs(*pair)]
    timeline = pub.get("timeline") or []
    for pick in expected.get("choose_a_card_picks") or []:
        if pick["screen"] == "SEA_GLASS":
            continue  # the file lists no turned-down cards, and no list on the page holds these picks
        n = pick["floor"] - 1  # the key counts floors from 1
        picked = Counter(map(card_name, pick["picked"]))
        if pick.get("turned_down"):
            shown = Counter(map(card_name, (timeline[n].get("cardsRewarded") or []) if n < len(timeline) else []))
            if picked - shown:  # one finding per pick screen
                bad.append((f"timeline[{n}].cardsRewarded", "missing", sorted((picked - shown).elements())))
            continue

        def on_floor(field):
            return Counter(card_name(card) for card, at in (pub.get(field) or {}).items()
                           for o in at if o.get("floor") == n)

        gained, offered = on_floor("eventCardsGained"), on_floor("cardsOffered")
        bad += [(f"floor {n} eventCardsGained", "missing", card) for card in sorted(picked - gained)]
        bad += [(f"floor {n} cardsOffered", card, "not an offer") for card in sorted(picked) if offered[card]]
    return bad


def check_key(data, since):
    """(checked, passed, found) of the answer_key rule. A key run that is not published fails."""
    key = json.loads(Path(KEY).read_text(encoding="utf-8"))
    slug, checked, passed, found = key["player"], Counter(), Counter(), []
    pubs = dict(published_runs(data, slug))
    if not pubs:  # one line, not one for every run of the key
        return Counter(answer_key=1), passed, [{"rule": "answer_key", "run": slug, "ts": None, "version": "all",
                                                "field": NO_KEY_PROFILE, "published": "nothing",
                                                "expected": "published", "exception": None, "unjudged": None}]
    for entry in key["runs"]:
        ts = entry["start_time"]
        if since is not None and ts < since:
            continue
        pub = pubs.get(ts)
        bad = [("runs", "not published", "published")] if pub is None else key_differences(pub, entry["expected"])
        checked["answer_key"] += 1
        if not bad:
            passed["answer_key"] += 1
        found += [{"rule": "answer_key", "run": slug, "ts": ts, "version": entry.get("version") or "?",
                   "field": name, "published": published, "expected": expected, "exception": None,
                   "unjudged": None} for name, published, expected in bad]
    return checked, passed, found


# -- Running ------------------------------------------------------------------

def published_runs(data, slug):
    """[(ts, run)] of one profile, every copy, so a run published twice is seen."""
    return [(r.get("ts"), r) for path in sorted((data / "users" / slug).glob(MONTHS)) for r in read_gz(path)["runs"]]


def raw_runs(data, account, wanted):
    """{ts: [copies]} of one account's uploads in upload order, and {ts: [(copy, log)]} of the
    logs of the runs in `wanted`."""
    copies, logs = defaultdict(list), defaultdict(list)
    for path in sorted((data / "raw" / account).glob("*.gz"), key=lambda p: p.name):
        with gzip.open(path, "rt", encoding="utf-8") as f:
            for line in f:
                try:
                    doc = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(doc, dict):
                    continue
                ts = doc.get("start_time")
                log = (doc.pop("telemetry", None) or {}).get("log")
                if isinstance(log, list) and log and ts in wanted:
                    logs[ts].append((doc, log))
                if doc in copies[ts]:
                    copies[ts].remove(doc)  # keeps its latest place
                copies[ts].append(doc)
    return copies, logs


def check_player(data, account, slug, rule_names, since):
    """Every rule over one player. account is None for a profile with no uploads, slug None for
    uploads with no profile."""
    checked, passed, found, totals = Counter(), Counter(), [], Counter()
    per_run = [r.name for r in RULES if r.fn and r.name in rule_names]
    pubs = published_runs(data, slug) if slug else []
    if "site_totals" in rule_names:
        for _, pub in pubs:
            add_to_totals(totals, pub, slug)
    if not per_run and "completeness" not in rule_names:
        return checked, passed, found, totals
    by_ts = dict(pubs)
    summary = data / "users" / f"{slug}.json.gz"
    parser = read_gz(summary).get("parser") if slug and summary.is_file() else None
    name = slug or "no-profile"
    wants_log = bool({"cards_in_turn", "energy_in_turn", "log_coverage"} & rule_names)
    copies, logs = raw_runs(data, account, by_ts.keys() if wants_log else ()) if account else ({}, {})

    def note(rule, ts, build, field, published, expected, exception=None, unjudged=None):
        found.append({"rule": rule, "run": name, "ts": ts, "version": build or "?", "field": field,
                      "published": published, "expected": expected, "exception": exception,
                      "unjudged": unjudged})

    def wanted_time(ts):
        return since is None or (ts or 0) >= since

    if "completeness" in rule_names:
        for ts, n in Counter(ts for ts, _ in pubs).items():
            if not wanted_time(ts):
                continue
            checked["completeness"] += 1
            if n > 1:
                note("completeness", ts, by_ts[ts].get("build"), "runs", f"{n} times", "once")
            elif ts not in copies:
                note("completeness", ts, by_ts[ts].get("build"), "runs", "published", "no run file")
            else:
                passed["completeness"] += 1
        for ts, docs in copies.items():
            if ts in by_ts or not wanted_time(ts):
                continue
            if max(len(nodes_of(d)) for d in docs) < 3:
                continue  # under 3 floors: never published
            checked["completeness"] += 1
            whys = [why_unpublishable(d) or upload_refusal(d, account) for d in docs]
            if all(whys) and {UNSAFE_SEED, UNSAFE_CARD} & set(whys):
                passed["completeness"] += 1
            reason = "; ".join(sorted(set(whys))) if all(whys) else None
            note("completeness", ts, docs[-1].get("build_id"), "runs", "not published", "published", reason)

    for ts, pub in by_ts.items() if per_run else ():
        if ts not in copies or not wanted_time(ts):
            continue
        whys = [why_unpublishable(d) for d in copies[ts]]
        if all(whys):
            for rule in per_run:
                note(rule, ts, pub.get("build"), BY_NAME[rule].field, None, None,
                     unjudged="every copy is now " + "; ".join(sorted(set(whys))))
            continue
        doc = published_copy(copies[ts])
        seat = seat_of(doc, account)
        run = None
        if seat is not None:
            facts, others = None, []
            if logs.get(ts):
                good = [(d, log) for d, log in logs[ts] if not why_unpublishable(d)]
                # the log the site keeps (handler._keep_telemetry): most events, the later on a tie
                kept = max(range(len(good)), key=lambda i: (len(good[i][1]), i)) if good else None
                others = [pair for i, pair in enumerate(good) if i != kept]
                upload, log = logs[ts][-1] if kept is None else good[kept]
                facts = log_facts(log, seat, len(doc.get("players") or []) <= 1, flagged_fights(upload))
                facts["unpublishable"] = not good
            needs_game = {"choice_pick", "choice_gain", "relics_afford"} & set(per_run)
            run = Run(pub, doc, seat, facts, the_game() if needs_game else None, others, parser)
        for rule in (BY_NAME[r] for r in per_run):
            if run is None:
                checked[rule.name] += 1
                note(rule.name, ts, pub.get("build"), "players", "published", "uploader not in the run")
                continue
            try:
                n, bad, *unjudged = rule.fn(run)
            except NotJudged as why:
                note(rule.name, ts, pub.get("build"), rule.field, None, None, unjudged=str(why))
                continue
            unjudged = unjudged[0] if unjudged else []
            if rule.name == "log_coverage" and n and _lacks_fight(run, run.log):
                mod = run.doc.get("slay_my_stats_mod")
                checked[LACKS_FIGHT, str((mod.get("version") if isinstance(mod, dict) else None) or "unknown")] += 1
            for why in unjudged:
                note(rule.name, ts, pub.get("build"), rule.field, None, None, unjudged=why)
            if not bad and (unjudged or not n):
                continue  # nothing for the rule, or only part of it could be judged: never a pass
            checked[rule.name] += 1
            if not bad:
                passed[rule.name] += 1
            for field, published, expected in bad:
                reason = next((why for why, test in rule.exceptions if test(run, field, published, expected)), None)
                note(rule.name, ts, pub.get("build"), field, published, expected, reason)
    return checked, passed, found, totals


def _start_worker(game):
    avoid_cpu0()
    use_game(game)


def _job(job):
    try:
        return check_player(*job)
    except Exception as e:  # the message may hold a path with a private folder name: report the type only
        tb = e.__traceback__
        while tb.tb_next:
            tb = tb.tb_next
        raise PlayerCheckFailed(f"a player's check failed: {type(e).__name__} at line {tb.tb_lineno}") from None


def players(data):
    """[(account or None, slug or None)] for every upload folder and every profile."""
    out, seen = [], set()
    raw = data / "raw"
    for folder in sorted(raw.iterdir()) if raw.is_dir() else []:
        idf = data / "ids" / f"{folder.name}.json.gz"
        slug = read_gz(idf).get("slug") if idf.is_file() else None
        seen.add(slug)
        out.append((folder.name, slug))
    out += [(None, p.name) for p in sorted((data / "users").iterdir())
            if p.is_dir() and not p.name.startswith("_") and p.name not in seen]
    return out


def check(data, game=None, rule_names=None, since=None, workers=0):
    """(checked, passed, found) by rule. An entry of found is a failure unless it carries an
    "exception" that explains it or an "unjudged" reason why nothing could be proven."""
    data = Path(data)
    names = set(rule_names or BY_NAME)
    jobs = [(data, account, slug, names, since) for account, slug in players(data)]
    if workers > 1:
        with ProcessPoolExecutor(workers, initializer=_start_worker, initargs=(game,)) as pool:
            results = list(pool.map(_job, jobs))
    else:
        use_game(game)
        results = [_job(j) for j in jobs]
    checked, passed, found, totals = Counter(), Counter(), [], Counter()
    for c, p, f, t in results:
        checked += c
        passed += p
        found += f
        totals.update(t)
    if "answer_key" in names:
        c, p, f = check_key(data, since)
        checked += c
        passed += p
        found += f
    if "site_totals" in names and since is None:  # totals are all-time: not checkable for part of it
        stats = read_gz(data / "users" / "_stats.json.gz")
        candidates = [k for k in totals if isinstance(k, tuple)]
        for key in candidates:
            del totals[key]
        site = published_totals(stats)
        compared = [(k, site[k], totals[k]) for k in sorted(set(site) | set(totals))]
        if not stats.get("givenVersion"):
            compared = [c for c in compared if not c[0].endswith(".grantedWins")]
            found.append({"rule": "site_totals", "run": "_stats", "ts": None, "version": "all", "field": "slot 7",
                          "published": None, "expected": None, "exception": None,
                          "unjudged": "no givenVersion: the granted wins are not complete"})
        for key, got, want in compared + list(slot_identities(stats)) + list(fastest_wins(stats, candidates)):
            checked["site_totals"] += 1
            if got == want or (key.endswith("minutes") and abs(got - want) <= 0.5):
                passed["site_totals"] += 1
            else:
                found.append({"rule": "site_totals", "run": "_stats", "ts": None, "version": "all", "field": key,
                              "published": got, "expected": want, "exception": None, "unjudged": None})
    return checked, passed, found


def _item(f):
    """What one finding counts as: a run, or for the site totals one figure."""
    return f["run"], f["ts"] if f["ts"] is not None else f["field"]


def failures(found):
    return [f for f in found if not f["exception"] and not f["unjudged"]]


def report(rule_names, checked, passed, found):
    lines = [f"{'rule':<15} {'checked':>8} {'passed':>8} {'excepted':>8} {'unjudged':>8} {'bad runs':>8} {'players':>7}"]
    unexplained = defaultdict(list)
    for f in failures(found):
        unexplained[f["rule"]].append(f)
    for rule in RULES:
        if rule.name not in rule_names:
            continue
        mine = [f for f in found if f["rule"] == rule.name]
        excepted = {_item(f) for f in mine if f["exception"]}
        unjudged = {_item(f) for f in mine if f["unjudged"]}
        runs = {_item(f) for f in unexplained[rule.name]}
        lines.append(f"{rule.name:<15} {checked[rule.name]:>8} {passed[rule.name]:>8} {len(excepted):>8} "
                     f"{len(unjudged):>8} {len(runs):>8} {len({r[0] for r in runs}):>7}")
    for kind, label in (("exception", "known exception"), ("unjudged", "not judged")):
        for (rule, why), n in sorted(Counter((f["rule"], f[kind]) for f in found if f[kind]).items()):
            lines.append(f"{label}, {rule}: {why}: {n}")
    if "log_coverage" in rule_names:
        lines += [f"runs with records whose log lacks a fight, mod {key[1]}: {n}"
                  for key, n in sorted((k, v) for k, v in checked.items() if isinstance(k, tuple))]
    empty = [r.name for r in RULES if r.name in rule_names and not checked[r.name]]
    lines += [f"FAILED, nothing checked: {name}" for name in empty]
    for rule in RULES:
        by_version = defaultdict(dict)
        for f in unexplained.get(rule.name, []):
            by_version[f["version"]].setdefault(_item(f), f)
        if not by_version:
            continue
        lines.append(f"\n{rule.name}: {rule.field} vs {rule.truth}")
        for version, runs in sorted(by_version.items(), key=lambda kv: -len(kv[1])):
            examples = "; ".join(f"{f['run']} {f['ts'] or f['field']}" for f in list(runs.values())[:3])
            lines.append(f"  {version}: {len(runs)} (e.g. {examples})")
    return "\n".join(lines), bool(empty) or any(unexplained.values())


# -- Diff ---------------------------------------------------------------------

def flatten(value, prefix=""):
    if isinstance(value, dict) and value:
        for k, v in value.items():
            yield from flatten(v, f"{prefix}.{k}" if prefix else str(k))
    elif isinstance(value, list) and value:
        for i, v in enumerate(value):
            yield from flatten(v, f"{prefix}[{i}]")
    else:
        yield prefix, value


def snapshot(folder):
    """{run: published record} of a folder of published files, plus the site totals."""
    users = Path(folder) / "users" if (Path(folder) / "users").is_dir() else Path(folder)
    out = {}
    for path in users.glob("*/" + MONTHS):
        for r in read_gz(path)["runs"]:
            out[f"{path.parent.name} {r.get('ts')}"] = r
    if (users / "_stats.json.gz").is_file():
        out["_stats"] = read_gz(users / "_stats.json.gz")
    if not out:
        raise SystemExit(f"nothing published found under {folder}")
    return out


def diff(old, new):
    a, b = snapshot(old), snapshot(new)
    changes = []
    for run in sorted(set(a) | set(b)):
        if run not in a or run not in b:
            changes.append({"run": run, "field": "(run)", "old": "present" if run in a else None,
                            "new": "present" if run in b else None})
        elif a[run] != b[run]:
            x, y = dict(flatten(a[run])), dict(flatten(b[run]))
            changes += [{"run": run, "field": k, "old": x.get(k), "new": y.get(k)}
                        for k in sorted(set(x) | set(y)) if x.get(k) != y.get(k) or (k in x) != (k in y)]
    return changes


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    what = ap.add_mutually_exclusive_group(required=True)
    what.add_argument("--data", type=Path, help="pinned data folder (raw/, ids/, users/), read only")
    what.add_argument("--diff", nargs=2, metavar=("OLD", "NEW"), help="list what changed between two published folders")
    ap.add_argument("--rule", action="append", choices=sorted(BY_NAME), help="run only this rule (repeatable)")
    ap.add_argument("--since", help="only runs started on or after this date (YYYY-MM-DD, UTC); skips site_totals "
                                    "and answer_key")
    ap.add_argument("--out", type=Path, default=ROOT / "local_data" / "check_published.json")
    args = ap.parse_args(argv)
    out = args.out.resolve()
    for folder in [args.data] if args.data else args.diff:
        if Path(folder).resolve() in out.parents:
            ap.error("--out must be outside the folders being read")
    out.parent.mkdir(parents=True, exist_ok=True)
    if args.diff:
        changes = diff(*args.diff)
        out.write_text(json.dumps(changes), encoding="utf-8")
        for c in changes[:40]:
            print(f"{c['run']}  {c['field']}  {json.dumps(c['old'])[:60]} -> {json.dumps(c['new'])[:60]}")
        print(f"{len(changes)} changed values in {len({c['run'] for c in changes})} runs; all in {out}")
        return 1 if changes else 0
    since = None
    if args.since:
        since = datetime.datetime.fromisoformat(args.since).replace(tzinfo=datetime.timezone.utc).timestamp()
    names = set(args.rule or BY_NAME)
    if since is not None and not args.rule:
        names -= {"site_totals", "answer_key"}
    avoid_cpu0()
    checked, passed, found = check(args.data, None, names, since, max(1, min((os.cpu_count() or 2) - 1, 11)))
    out.write_text(json.dumps([{**f, "run": f["run"] if f["ts"] is None else f"{f['run']} {f['ts']}"}
                               for f in found]), encoding="utf-8")
    text, failed = report(names, checked, passed, found)
    print(text)
    print(f"\nevery failure: {out}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
