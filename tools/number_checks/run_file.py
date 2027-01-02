"""Per-run rules on the game's run file: each published figure is worked out again from the file.

Not judged here, because another rule does it or the file cannot say:
- the uploader's hpBefore (hp_entering), and a teammate's where no earlier floor recorded it (the file
  has no HP there, the page's figure is an estimate);
- which cards a choose-a-card screen's picks were (choice_pick): on such a floor the picks are only
  bounded by the cards flagged as picked and the cards gained;
- what joined the deck on a floor against cards_gained (floor_cards);
- fights[].hp, potions, relics and won (their own rules).
"""
import re
import zlib
from collections import Counter
from pathlib import Path

from game_data_resolver import Resolver

from number_checks.base import Rule

ROOT = Path(__file__).resolve().parents[2]

# Relics and events whose own screen offers cards, so the taken one is only in cards_gained (game
# source: LeadPaperweight.cs, HeftyTablet.cs, MassiveScroll.cs, EventModel.SelectCardsToAddToDeckFromGrid
# as BrainLeech.cs and RoomFullOfCheese.cs call it, and BlitzRunModel.cs on the first floor).
SCREEN_RELICS = {"RELIC.LEAD_PAPERWEIGHT", "RELIC.HEFTY_TABLET", "RELIC.MASSIVE_SCROLL"}
SCREEN_EVENTS = {"EVENT.BRAIN_LEECH", "EVENT.ROOM_FULL_OF_CHEESE"}
# Relics that put fixed cards in the deck as they are obtained (game source: AfterObtained in
# Models/Relics/NeowsTorment.cs, JewelryBox.cs, Storybook.cs, SereTalon.cs, TanxsWhistle.cs,
# DowsingRod.cs, PaelsHorn.cs, DistinguishedCape.cs, LargeCapsule.cs). A trailing _ is a prefix.
HANDED = {
    "RELIC.NEOWS_TORMENT": ("CARD.NEOWS_FURY",), "RELIC.JEWELRY_BOX": ("CARD.APOTHEOSIS",),
    "RELIC.STORYBOOK": ("CARD.BRIGHTEST_FLAME",), "RELIC.SERE_TALON": ("CARD.WISH",),
    "RELIC.TANXS_WHISTLE": ("CARD.WHISTLE",), "RELIC.DOWSING_ROD": ("CARD.DOWSING",),
    "RELIC.PAELS_HORN": ("CARD.RELAX",), "RELIC.DISTINGUISHED_CAPE": ("CARD.APPARITION",),
    "RELIC.LARGE_CAPSULE": ("CARD.STRIKE_", "CARD.DEFEND_"),
}
MAP_TYPES = {"Unknown": "unknown", "Shop": "shop", "Treasure": "treasure", "RestSite": "rest_site",
             "Monster": "monster", "Elite": "elite", "Boss": "boss", "Ancient": "ancient"}
NO_STATS = "the run file has no record of this player on a floor"

_colorless = None


def colorless_cards():
    """The colorless card pool, over every game-build snapshot."""
    global _colorless
    if _colorless is None:
        snapshots = Resolver(ROOT)
        _colorless = frozenset(card for build in snapshots.builds
                               for card, data in snapshots.card_data(build).items() if data.get("pool") == "colorless")
    return _colorless


def ids(items, key="id"):
    return [x.get(key) for x in items or [] if isinstance(x, dict) and x.get(key)]


def bare(model):
    return str(model or "").split(".", 1)[-1]


class Check:
    """What one rule has compared on one run."""

    def __init__(self):
        self.n, self.bad, self.unjudged = 0, [], []

    def eq(self, field, published, expected):
        self.n += 1
        if published != expected:
            self.bad.append((field, published, expected))

    def bag(self, field, published, expected):
        """Two lists whose order says nothing: each entry as often as it should be."""
        published = published or []
        if type(expected) is not list:
            expected = list(expected)
        if published == expected:  # nearly always: no need to sort
            self.n += 1
        else:
            self.eq(field, sorted(published, key=repr), sorted(expected, key=repr))

    def lists(self, at, row, expected):
        """bag() for several fields of one row. The field's name is only put together on a mismatch."""
        for key, want in expected:
            shown = row.get(key) or []
            if shown == want:
                self.n += 1
            else:
                self.bag(at + key, shown, want)

    def cannot(self, reason):
        if reason not in self.unjudged:
            self.unjudged.append(reason)

    def result(self):
        return self.n, self.bad, self.unjudged


class Floor:
    """One node of the run file."""
    __slots__ = ("index", "act", "type", "enc", "room", "rooms", "fight", "stats_list", "node")

    def __init__(self, index, act, node):
        rooms = [r for r in node.get("rooms") or [] if isinstance(r, dict)]
        first = rooms[0] if rooms else {}
        self.index, self.act, self.node, self.rooms = index, act, node, rooms
        # A "?" node that turned out to be a shop is shown as a shop.
        self.type = "shop" if any(r.get("room_type") == "shop" for r in rooms) else node.get("map_point_type")
        self.enc = first.get("model_id") or ""
        self.room = first.get("room_type")
        self.fight = next((r for r in rooms if r.get("monster_ids")), first)
        self.stats_list = node.get("player_stats") or []


def floors(run):
    """The run's floors, walked once for all the rules."""
    cached = run.__dict__.get("_floors")
    if cached is None:
        cached = run._floors = []
        for act, nodes in enumerate(run.doc.get("map_point_history") or [], 1):
            for node in nodes if isinstance(nodes, list) else ():
                cached.append(Floor(len(cached), act, node))
    return cached


def seat_stats(run, seat):
    """The seat's record on each floor, None where the file has none."""
    cache = run.__dict__.setdefault("_seats", {})
    if seat not in cache:
        cache[seat] = [f.stats_list[seat] if seat < len(f.stats_list) and isinstance(f.stats_list[seat], dict)
                       else None for f in floors(run)]
    return cache[seat]


def solo(run):
    return len(run.doc.get("players") or []) < 2


def own_shop_records(run):
    """Whether a shop's records are the player's purchases alone: solo, and not Blitz's merchant."""
    return solo(run) and run.doc.get("game_mode") != "blitz"


def picks(s, key, picked):
    return [x["choice"] for x in s.get(key) or [] if bool(x.get("was_picked")) is picked and x.get("choice")]


def card_picks(s, picked):
    return [x["card"]["id"] for x in s.get("card_choices") or []
            if bool(x.get("was_picked")) is picked and (x.get("card") or {}).get("id")]


def split_picks(s, key):
    """picks() taken and passed over, from one walk of the list."""
    took, left = [], []
    for x in s.get(key) or ():
        choice = x.get("choice")
        if choice:
            (took if x.get("was_picked") else left).append(choice)
    return took, left


def split_cards(s):
    """card_picks() taken and passed over, from one walk of the list."""
    took, left = [], []
    for x in s.get("card_choices") or ():
        card = (x.get("card") or {}).get("id")
        if card:
            (took if x.get("was_picked") else left).append(card)
    return took, left


def is_screen(run, floor, s):
    """Whether this floor opened a choose-a-card screen, whose pick card_choices does not list."""
    for x in s.get("relic_choices") or ():
        if x.get("was_picked") and x.get("choice") in SCREEN_RELICS:
            return True
    for r in floor.rooms:
        if r.get("model_id") in SCREEN_EVENTS:
            return True
    return floor.index == 0 and run.doc.get("game_mode") == "blitz"


# -- known mistakes on the site ---------------------------------------------------
# Each predicate works out what the site's own logic makes of the run file (read off run.py, repeated here) or
# checks the exact condition, so any other wrong value still fails as new.

FIELD_AT = re.compile(r"(?:partySeats\[(\d+)\]\.)?timeline\[(\d+)\]\.")
OFFER_AT = re.compile(r"floor (\d+) ")
MAP_AT = re.compile(r"maps\[act (\d+)\]\.")


def floor_at(run, field):
    """The seat's record on the floor a timeline field names."""
    seat, floor = FIELD_AT.match(field).groups()
    return seat_stats(run, run.seat if seat is None else int(seat))[int(floor)]


def same(published, expected):
    return published == sorted(expected, key=repr)


UNPAID_UNTIL = 39  # the first parser that shows a potion or relic given at a shop as rewarded


def unpaid_shown_bought(kind):
    """Everything picked up at a shop is shown as bought, the purchases among it, and nothing as rewarded: records
    parsed before UNPAID_UNTIL only."""
    def proven(run, field, published, expected):
        if type(run.parser) is not int or run.parser >= UNPAID_UNTIL:
            return False
        picked = picks(floor_at(run, field), f"{kind}_choices", True)
        right_side = same(published, picked) if field.endswith("Bought") else published == []
        return right_side and not Counter(expected) - Counter(picked)
    return proven


def compass_swapped(run, field, published, expected):
    """The act is the Golden Compass's, and the map shown is the one it replaced: the route leaves its points,
    and it has rows with more than one node, which the golden path never has."""
    act = int(MAP_AT.match(field)[1])
    compass = next((r for r in run.player.get("relics") or [] if r.get("id") == "RELIC.GOLDEN_COMPASS"), None)
    if not compass or saved_props(compass).get("GoldenPathAct") != act or "off the map" not in published:
        return False
    rows = Counter(p[0] for m in run.pub["maps"] if m.get("act") == act for p in m.get("nodes") or [])
    return any(n > 1 for n in rows.values())


def mod_changed_map(run, field, published, expected):
    """A mod that changes play ran, and the boss fought in the act is not the one the captured map names. A
    boss row must show the captured name."""
    mod = run.doc.get("slay_my_stats_mod")
    if not any(isinstance(m, dict) and m.get("affects_gameplay") is True for m in mod.get("mods") or []):
        return False
    act = int(MAP_AT.match(field)[1])
    source = next(iter(run.carried("maps", ("act",)).get((act,), [])), {})
    second = field.endswith(".boss2Enc fought")
    captured = source.get("second_boss_encounter" if second else "boss_encounter")
    fought = [n["rooms"][0].get("model_id") for n in run.doc["map_point_history"][act]
              if n.get("map_point_type") == "boss" and n.get("rooms")][int(second):]
    if field.endswith(" fought") and published != captured:
        return False
    return bool(captured and fought) and captured != fought[0]


def only(part, proven):
    """A fault of the fields ending in `part`."""
    return lambda run, field, published, expected: (field.endswith(part)
                                                    and proven(run, field, published, expected))


UNPAID_POTION = "a potion picked up without paying (Cauldron) is shown as bought"
UNPAID_RELIC = "a relic obtained without paying (a relic bag or Orrery) is shown as bought"
COMPASS_MAP = "the Golden Compass replaced the act map after the mod captured it"
MODDED_MAP = "another mod changed the act map after ours captured it"

def unpaid_fields(kind):
    """The unpaid_shown_bought fault in both lists it spoils."""
    parts = [only(f".{kind}s{side}", unpaid_shown_bought(kind)) for side in ("Bought", "Rewarded")]
    return lambda *row: any(part(*row) for part in parts)


RELIC_FAULT = (UNPAID_RELIC, unpaid_fields("relic"))
ITEM_FAULTS = (
    (UNPAID_POTION, unpaid_fields("potion")),
    RELIC_FAULT,
)
MAP_FAULTS = ((COMPASS_MAP, only(".route", compass_swapped)),
              (MODDED_MAP, lambda run, field, published, expected:
               field.endswith((".route", " fought")) and mod_changed_map(run, field, published, expected)))


# -- per floor ------------------------------------------------------------------

def figures(run, seat, timeline, prefix, c, teammate=False):
    stats = seat_stats(run, seat)
    c.eq(f"{prefix}timeline (count)", len(timeline), len(stats))
    previous = None
    for floor, s, row in zip(floors(run), stats, timeline):
        at = f"{prefix}timeline[{floor.index}]."
        c.eq(at + "floor", row.get("floor"), floor.index)
        c.eq(at + "act", row.get("act"), floor.act)
        c.eq(at + "type", row.get("type"), floor.type or "unknown")
        c.eq(at + "enc", row.get("enc"), floor.enc)
        other = floor.fight.get("model_id", floor.enc)
        c.eq(at + "fight", row.get("fight"), other if other != floor.enc else None)
        if len({r.get("turns_taken") or 0 for r in floor.rooms if r.get("monster_ids")}) > 1:
            c.cannot("two fights with different turns on one floor")
        else:
            c.eq(at + "turns", row.get("turns"), floor.fight.get("turns_taken", 0))
        previous, last = s, previous
        if s is None:
            if teammate:
                c.eq(at + "hpKnown", row.get("hpKnown"), False)
                for key in ("hpAfter", "maxHp", "dmg", "healed", "gold", "goldGained", "hpBefore"):
                    c.eq(at + key, row.get(key), None)
            else:
                c.cannot(NO_STATS)
            continue
        c.eq(at + "hpKnown", row.get("hpKnown"), "current_hp" in s)
        for key, source in (("hpAfter", "current_hp"), ("maxHp", "max_hp"), ("dmg", "damage_taken"),
                            ("healed", "hp_healed"), ("goldGained", "gold_gained")):
            c.eq(at + key, row.get(key), s.get(source, 0))
        c.eq(at + "gold", row.get("gold"), s.get("current_gold"))
        if teammate and last and (last.get("max_hp") or 0) > 0 and "current_hp" in last:
            c.eq(at + "hpBefore", row.get("hpBefore"), last["current_hp"])


def handed_out(s, gained):
    """The gained cards a relic obtained on this floor hands over by name."""
    fixed = [name for relic in set(picks(s, "relic_choices", True)) for name in HANDED.get(relic, ())]
    return Counter({card: n for card, n in gained.items()
                    if any(card.startswith(f) if f.endswith("_") else card == f for f in fixed)})


BING_BONG, DOLLY = "RELIC.BING_BONG", "RELIC.DOLLYS_MIRROR"
COPY_UNTOLD = "a relic or modifier that copies cards acted at this shop, and the file cannot tell which gain was paid for"
UNPARSED = "parsed before the current card counting: the shop's card figures are not judged"
SPLIT_UNTOLD = "the run file does not say which of this shop's cards were paid for"


def gained_originals(run, seat, index, s, gained):
    """The gains at a shop that are not copies, or None where the file cannot tell which are. Bing Bong adds
    one copy of each card that joins the deck and Hoarder two, never of a copy; Dolly's Mirror copies one
    card of the deck as it is obtained (game source: BingBong.cs, Hoarder.cs, DollysMirror.cs)."""
    if not gained:
        return gained
    number = index + 1
    relics = run.doc["players"][seat].get("relics") or []
    stats = seat_stats(run, seat)
    taken = set(picks(s, "relic_choices", True)) | set(s.get("bought_relics") or [])
    here = taken | {r.get("id") for r in relics if r.get("floor_added_to_deck", 1) == number}
    held = {r.get("id") for r in relics if r.get("floor_added_to_deck", 1) < number}
    if BING_BONG not in here | held and any(BING_BONG in (x.get("relics_removed") or []) for x in stats if x):
        return None
    hoarder = any("HOARDER" in str(m.get("id") if isinstance(m, dict) else m)
                  for m in run.doc.get("modifiers") or [])
    each = 1 + (BING_BONG in held) + 2 * hoarder
    if BING_BONG in here - held and max(gained.values()) > 1:
        return None
    if any(n % each for n in gained.values()):
        return None
    out = Counter({card: n // each for card, n in gained.items()})
    if DOLLY in here - held:
        cards = list(run.doc["players"][seat].get("deck") or [])
        cards += [x for record in stats if record for x in lost_cards(record)]
        before = {x.get("id") for x in cards if x.get("floor_added_to_deck", 1) < number}
        copied = [card for card, n in out.items() if n > 1 or card in before]
        if len(copied) != 1:
            return None
        out[copied[0]] -= 1
    return +out


def shop_cards(run, seat, index, c, at, row, s):
    """A shop's card lists on the timeline: bought is one per purchase, rewarded the reward screens' picks and
    the cards handed over (copies among them), skipped every card left. Run.shop_splits says which is which.
    A Blitz shop sells reward screens and no shelf, so what entered the deck there is what was taken."""
    skipped = card_picks(s, False)
    if run.doc.get("game_mode") != "blitz":
        splits = run.shop_splits(seat)
        if splits is None:
            c.cannot(UNPARSED)
            return
        # a proven purchase's shelf copy is still listed in the file, and was not skipped
        sold = run.shelf_sold(seat).get(index, Counter())
        c.bag(at + "cardsSkipped", row.get("cardsSkipped"), (Counter(skipped) - sold).elements())
        visit = splits.get(index)
        if visit is None:
            c.cannot(SPLIT_UNTOLD)
            return
        c.bag(at + "cardsBought", row.get("cardsBought"), visit["bought"].elements())
        c.bag(at + "cardsRewarded", row.get("cardsRewarded"), (visit["gained"] - visit["bought"]).elements())
        if solo(run):
            sold = s.get("bought_colorless") or []
            if any(r.get("id") == "RELIC.LORDS_PARASOL" and r.get("floor_added_to_deck", 1) <= index
                   for r in run.doc["players"][seat].get("relics") or []):
                # The Parasol takes the whole shop unpaid and the game still writes it down as bought.
                c.bag(at + "cardsRewarded (Parasol colorless)",
                      list((Counter(sold) & Counter(row.get("cardsRewarded") or [])).elements()), sold)
                sold = []
            c.bag(at + "cardsBought (colorless)",
                  [card for card in row.get("cardsBought") or [] if card in colorless_cards()], sold)
        return
    c.lists(at, row, (("cardsRewarded", []),))
    gained = Counter(ids(s.get("cards_gained")))
    flagged = Counter(card_picks(s, True))
    originals = gained_originals(run, seat, index, s, gained)
    if originals is None:
        c.cannot(COPY_UNTOLD)
    if flagged or handed_out(s, gained if originals is None else originals):
        c.cannot("a multiplayer or Blitz shop lists cards as picked: the file cannot tell them from purchases")
    elif originals is not None:
        c.bag(at + "cardsBought", row.get("cardsBought"), originals.elements())
    if gained & Counter(skipped):
        c.cannot("a multiplayer or Blitz shop lists a card as both gained and unsold")
    else:
        c.bag(at + "cardsSkipped", row.get("cardsSkipped"), skipped)


def cauldron_unlisted(run, s):
    """(bought, rewarded) potions a multiplayer shop that got a Cauldron and lists no bought_potions can show, or
    None for any other shop. Five of the potions picked up there may be its free rewards, so only a copy past five
    of one potion was surely paid for; all were surely free when less gold went out than the cheapest potion (19: a
    Common at its lowest roll under Membership Card and The Courier)."""
    if (solo(run) or run.doc.get("game_mode") == "blitz" or any(s.get("bought_potions") or [])
            or "RELIC.CAULDRON" not in picks(s, "relic_choices", True)):
        return None
    taken = Counter(picks(s, "potion_choices", True))
    if sum(s.get(k) or 0 for k in ("gold_spent", "gold_lost", "gold_stolen")) < 19:
        return Counter(), taken
    return Counter({potion: n - 5 for potion, n in taken.items() if n > 5}), Counter()


def shop_items(run, c, at, row, s, kind, listed):
    """Relics or potions bought at a shop: the game's own list of purchases."""
    bought = [x for x in s.get(listed) or [] if x]
    name = f"{kind}sBought"
    if own_shop_records(run) or bought:
        c.bag(at + name, row.get(name), bought)
    elif picks(s, f"{kind}_choices", True):
        c.cannot(f"a multiplayer or Blitz shop records no {kind} purchases")
    else:
        c.bag(at + name, row.get(name), [])


def shop_shelf(run, seat, index, s):
    """(potions, relics) still on the shelf when the player left the shop on floor `index`, or None for potions
    when the file cannot say. A solo, non-Blitz shop only; Blitz records its own shelf apart, so it has neither.

    The game writes a declined reward as soon as its screen closes and the shelf only on leaving the room, so the
    shelf is the tail of the unpicked list. Its length is three potions less those bought, or three with The
    Courier, which restocks. Cauldron, the one relic sold that raises a reward screen there, offers five potions:
    those not taken were declined. A run's last floor may never have been left."""
    if run.doc.get("game_mode") == "blitz":
        return [], []
    potions, relics = picks(s, "potion_choices", False), picks(s, "relic_choices", False)
    taken = picks(s, "potion_choices", True)
    if "RELIC.CAULDRON" not in picks(s, "relic_choices", True):
        return potions, relics
    stats = seat_stats(run, seat)
    held = set()
    for earlier in stats[:index]:
        if earlier is not None:
            held |= set(picks(earlier, "relic_choices", True))
            held -= set(earlier.get("relics_removed") or [])
    bought = len(s.get("bought_potions") or [])
    on_shelf = 3 if "RELIC.THE_COURIER" in held else 3 - bought
    last = index == len(stats) - 1
    if "RELIC.SOZU" in held:       # an offer "taken" under Sozu is written nowhere
        told = not last and 0 <= len(potions) - on_shelf <= 5
    else:
        declined = 5 - (len(taken) - bought)
        if last and len(potions) == declined:
            on_shelf = 0
        told = 0 <= declined and len(potions) == declined + on_shelf
    return (potions[len(potions) - on_shelf:] if told else None), relics


def items(run, seat, timeline, prefix, c, teammate=False):
    logged = run.logged_buys(seat)
    for floor, s, row in zip(floors(run), seat_stats(run, seat), timeline):
        if s is None:
            if not teammate:
                c.cannot(NO_STATS)
            continue
        at = f"{prefix}timeline[{floor.index}]."
        shop = floor.type == "shop"
        rewarded = row.get("cardsRewarded") or []
        relics, relics_left = split_picks(s, "relic_choices")
        potions, potions_left = split_picks(s, "potion_choices")
        if shop:
            shop_cards(run, seat, floor.index, c, at, row, s)
            # What was picked up and not bought is a reward (Cauldron's potions, a relic's gift). The game's
            # purchase lists say which in a solo run, the mod's shop log on a multiplayer visit it covers and
            # otherwise a list the node has; with none of those a multiplayer shop shows no reward.
            for kind in ("relic", "potion"):
                buys = logged.get(floor.index)
                if solo(run) or buys is None:
                    shop_items(run, c, at, row, s, kind, f"bought_{kind}s")
                    bought = s.get(f"bought_{kind}s") or []
                else:
                    bought = [x for x in buys.elements() if x.startswith(kind.upper() + ".")]
                    c.bag(f"{at}{kind}sBought", row.get(f"{kind}sBought"), bought)
                got = Counter(picks(s, f"{kind}_choices", True)) - Counter(x for x in bought if x)
                given = got if solo(run) or buys is not None or any(bought) else Counter()
                unlisted = cauldron_unlisted(run, s) if kind == "potion" and buys is None else None
                if unlisted:
                    c.bag(at + "potionsBought (Cauldron)", row.get("potionsBought"), unlisted[0].elements())
                    given = unlisted[1]
                c.bag(f"{at}{kind}sRewarded", row.get(f"{kind}sRewarded"), given.elements())
                if kind == "potion":
                    taken = Counter(picks(s, "potion_choices", True))
                    c.bag(at + "potionsUntold", row.get("potionsUntold"),
                          (taken - unlisted[0] - unlisted[1]).elements() if unlisted else [])
        else:
            flagged, skipped = split_cards(s)
            if is_screen(run, floor, s):
                # which of the gained cards a screen gave is choice_pick's to say
                flagged = Counter(flagged)
                shown = Counter(rewarded)
                extra = shown - flagged - Counter(ids(s.get("cards_gained")))
                c.eq(at + "cardsRewarded (screen floor)",
                     sorted((flagged - shown).elements()) + sorted(extra.elements()), [])
            else:
                c.lists(at, row, (("cardsRewarded", flagged),))
            c.lists(at, row, (("cardsBought", []), ("cardsSkipped", skipped), ("relicsRewarded", relics),
                              ("potionsRewarded", potions), ("relicsBought", []), ("potionsBought", []),
                              ("potionsUntold", [])))
        rest = s.get("rest_site_choices")
        c.eq(at + "restChoice", row.get("restChoice"), rest[0] if rest else None)
        if not shop:
            potions_left = []
        elif solo(run):
            potions_left, relics_left = shop_shelf(run, seat, floor.index, s)
            if potions_left is None:
                c.cannot("a Cauldron shop whose potion counts do not add up: the shelf cannot be told")
                potions_left = row.get("potionsForSale") or []
        c.lists(at, row, (("relicsForSale", relics_left), ("potionsForSale", potions_left),
                          ("upgradedCards", s.get("upgraded_cards") or []),
                          ("cardsRemoved", ids(s["cards_removed"]) if "cards_removed" in s else [])))
        # The headline pick is the first of the lists checked above.
        for key, first, second in (("cardPicked", "cardsRewarded", "cardsBought"),
                                   ("relicPicked", "relicsRewarded", "relicsBought")):
            shown = (row.get(first) or []) + (row.get(second) or [])
            c.eq(at + key, row.get(key), shown[0] if shown else None)


def rule_floor_figures(run):
    c = Check()
    figures(run, run.seat, run.timeline, "", c)
    return c.result()


def rule_floor_items(run):
    c = Check()
    items(run, run.seat, run.timeline, "", c)
    rest = {}
    for floor, s in zip(floors(run), seat_stats(run, run.seat)):
        if floor.type == "rest_site" and s:
            rest.setdefault(str(floor.act), Counter()).update(x for x in s.get("rest_site_choices") or [] if x)
    c.eq("restChoices", run.pub.get("restChoices") or {}, {act: dict(n) for act, n in rest.items()})
    return c.result()


# -- fights ---------------------------------------------------------------------

def lost_cards(s):
    return (s.get("cards_removed") or []) + [t.get("original_card") or {} for t in s.get("cards_transformed") or []]


def rule_fight_rows(run):
    c = Check()
    fights = run.pub.get("fights") or []
    stats = seat_stats(run, run.seat)
    fought = [f for f in floors(run) if f.node.get("map_point_type") in ("elite", "boss")]
    c.eq("fights (count)", len(fights), len(fought))
    # (card, floor it was added on, node index it left at; None while still held)
    cards = [(x.get("id"), x.get("floor_added_to_deck"), None) for x in run.player.get("deck") or [] if x.get("id")]
    cards += [(x["id"], x.get("floor_added_to_deck"), n) for n, s in enumerate(stats) if s
              for x in lost_cards(s) if x.get("id")]
    unplaced = any(added is None for _, added, _ in cards)
    char = bare(run.player.get("character"))
    for k, (floor, row) in enumerate(zip(fought, fights)):
        at = f"fights[{k}]."
        c.eq(at + "enc", row.get("enc"), floor.enc)
        c.eq(at + "type", row.get("type"), floor.node.get("map_point_type"))
        c.eq(at + "char", row.get("char"), char)
        c.eq(at + "asc", row.get("asc"), run.doc.get("ascension"))
        first = floor.rooms[0] if floor.rooms else {}
        c.eq(at + "turns", row.get("turns"), first.get("turns_taken", 0))
        s = stats[floor.index]
        if s is None or not (s.get("max_hp") or 0) > 0:
            c.cannot("the fight's node has a blank record for this player")
        else:
            c.eq(at + "maxHp", row.get("maxHp"), s["max_hp"])
            c.eq(at + "dmg", row.get("dmg"), s.get("damage_taken", 0))
        if unplaced:
            c.cannot("a card has no floor it was added on")
            continue
        held = [card for card, added, left in cards
                if added <= floor.index and (left is None or left >= floor.index)]
        c.eq(at + "cards", row.get("cards"), len(held))
        c.eq(at + "strikes", row.get("strikes"), sum(x.startswith("CARD.STRIKE_") for x in held))
        c.eq(at + "defends", row.get("defends"), sum(x.startswith("CARD.DEFEND_") for x in held))
    return c.result()


# -- deck history ---------------------------------------------------------------

def saved_props(card):
    return {p["name"]: p.get("value") for group in (card.get("props") or {}).values() if isinstance(group, list)
            for p in group if isinstance(p, dict) and "name" in p}


def saved_roll(card):
    return {k: v for k, v in saved_props(card).items() if k in ("TinkerTimeType", "TinkerTimeRider")}


def history(run, seat, pub, prefix, c):
    player = (run.doc.get("players") or [])[seat]
    for field, source, final, what in (("deckAdded", "deck", "finalDeck", "card"),
                                       ("relicsAdded", "relics", "finalRelics", "relic")):
        saved = [x for x in player.get(source) or [] if x.get("id")]
        shown = pub.get(field) or []
        c.eq(f"{prefix}{field} (count)", len(shown), len(saved))
        c.eq(f"{prefix}{final} (order)", ids(pub.get(final)), ids(saved))
        for i, (floor, x) in enumerate(zip(shown, saved)):
            if "floor_added_to_deck" not in x:
                c.cannot(f"a {what} has no floor it was added on")
            else:
                c.eq(f"{prefix}{field}[{i}]", floor, x["floor_added_to_deck"])
    cards, relics, picked = [], [], {}
    for n, s in enumerate(seat_stats(run, seat), 1):
        if s is None:
            continue
        for relic in picks(s, "relic_choices", True):
            picked[relic] = n
        cards += [[x["id"], x.get("floor_added_to_deck", 1), n] + ([roll] if (roll := saved_roll(x)) else [])
                  for x in lost_cards(s) if x.get("id")]
        # The file names a removed relic only: it dates from its last pick, a starting one from floor 1.
        relics += [[relic, picked.pop(relic, 1), n] for relic in s.get("relics_removed") or [] if relic]
    c.bag(prefix + "cardsLost", pub.get("cardsLost"), cards)
    c.bag(prefix + "relicsLost", pub.get("relicsLost"), relics)


def rule_deck_history(run):
    c = Check()
    history(run, run.seat, run.pub, "", c)
    saved = [x for x in run.player.get("deck") or [] if x.get("id")]
    for i, (shown, x) in enumerate(zip(run.pub.get("finalDeck") or [], saved)):
        at = f"finalDeck[{i}]."
        enchantment = x.get("enchantment") or {}
        expected = {"id": enchantment["id"]} if enchantment.get("id") else {}
        if expected and (enchantment.get("amount") or 0) > 0:
            expected["amount"] = enchantment["amount"]
        c.eq(at + "enchantment", shown.get("enchantment") or {}, expected)
        c.eq(at + "props", shown.get("props") or {}, saved_props(x))
    return c.result()


# -- counts and the end of the run ----------------------------------------------

def model(value):
    return None if value in (None, "", "NONE.NONE") else value


def rule_run_counts(run):
    c, r = Check(), run.pub
    deck = ids(run.player.get("deck"))
    c.eq("cards", r.get("cards"), len(deck))
    c.eq("relics", r.get("relics"), len(ids(run.player.get("relics"))))
    c.eq("strikes", r.get("strikes"), sum(x.startswith("CARD.STRIKE_") for x in deck))
    c.eq("defends", r.get("defends"), sum(x.startswith("CARD.DEFEND_") for x in deck))
    saved = run.player.get("badges")
    if saved is None:
        c.eq("badges", r.get("badges") or [], [])
    else:
        c.bag("badges", [(b.get("id"), b.get("rarity")) for b in r.get("badges") or []],
              [(b.get("id"), b.get("rarity")) for b in saved])
    end = r.get("end") or {}
    acts = run.doc.get("map_point_history") or [[]]
    rooms = (acts[-1][-1].get("rooms") or []) if acts[-1] else []
    room = rooms[-1] if rooms else {}
    c.eq("end.abandoned", end.get("abandoned"), run.doc.get("was_abandoned"))
    c.eq("end.room_type", end.get("room_type"), room.get("room_type"))
    c.eq("end.room_id", end.get("room_id"), model(room.get("model_id")))
    for key in ("killed_by_encounter", "killed_by_event"):
        c.eq("end." + key, end.get(key), model(run.doc.get(key)))
    return c.result()


# -- offers ---------------------------------------------------------------------

def rows_by_floor(published):
    """{floor: (items picked, items not picked, {(type, enc)})} of a cardsOffered-shaped table."""
    out = {}
    for item, rows in (published or {}).items():
        for r in rows or []:
            floor = r.get("floor")
            found = out.get(floor)
            if found is None:
                found = out[floor] = ([], [], set())
            found[0 if r.get("picked") else 1].append(item)
            found[2].add((r.get("type"), r.get("enc")))
    return out


NO_ROWS = ((), (), frozenset())


def places(c, at, floor, kinds):
    """The offer rows of a floor name its room."""
    here = (floor.type or "", floor.enc)
    c.eq(at, sorted(kinds - {here}) if kinds else [], [])


def relic_of(choice):
    """The relic an Ancient's option offers: TextKey, except Sea Glass, whose TextKey is a character."""
    title = (choice.get("title") or {}).get("key") or ""
    key = choice.get("TextKey") or ""
    if "." in title and title.split(".")[0] != key:
        key = title.split(".")[0]
    return key if not key or key.startswith("RELIC.") else f"RELIC.{key}"


def card_offers(run, c, floor, s, shown, extra):
    if shown is NO_ROWS and extra is NO_ROWS and not s.get("card_choices") and not s.get("cards_gained"):
        c.n += 5  # nothing offered and nothing shown: the five comparisons below are of empty lists
        return
    at = f"floor {floor.index} cardsOffered"
    flagged, unpicked = split_cards(s)
    gained = ids(s.get("cards_gained"))
    took, left, kinds = shown
    gains, passed_over, more = extra  # a card an event handed over is never one passed over
    places(c, at + " type, enc", floor, kinds | more)
    shop = floor.type == "shop"
    if shop and run.doc.get("game_mode") != "blitz":
        shop_offers(run, c, floor, s, took, left, gains, passed_over)
        return
    if shop and not set(gained).isdisjoint(unpicked):
        c.cannot("a multiplayer or Blitz shop lists a card as both gained and unsold")
    else:
        c.bag(at + " skipped", list(left), unpicked)
    if shop:
        c.bag(at + " picked", list(took), (Counter(flagged) | Counter(gained)).elements())
    elif is_screen(run, floor, s):
        screen, offered = Counter(took), Counter(flagged)
        c.eq(at + " picked (screen floor)",
             sorted((offered - screen).elements()) + sorted((screen - offered - Counter(gained)).elements()), [])
    else:
        c.bag(at + " picked", list(took), flagged)
    event = floor.room == "event"  # an Ancient's room too: what its relic puts in the deck is listed here
    c.bag(f"floor {floor.index} eventCardsGained", list(gains),
          (Counter(gained) - Counter(took)).elements() if event and gained else [])
    c.bag(f"floor {floor.index} eventCardsGained not picked", list(passed_over), [])


def shop_offers(run, c, floor, s, took, left, gains, passed_over):
    """A shop's rows: picked is each purchase and reward pick, "reward" marks the reward screens' rows, and
    the cards handed over (copies among them) are event gains, never offers."""
    n = floor.index
    at = f"floor {n} cardsOffered"
    splits = run.shop_splits()
    if splits is None:
        c.cannot(UNPARSED)
        return
    # A proven purchase's shelf copy is still listed unsold in the file. shelf_sold proves each one from the
    # file itself: the card gained on the floor and the gold lost that pays for it.
    sold = run.shelf_sold(run.seat).get(n, Counter())
    c.bag(at + " skipped", list(left), (Counter(split_cards(s)[1]) - sold).elements())
    c.bag(f"floor {n} eventCardsGained not picked", list(passed_over), [])
    visit = splits.get(n)
    if visit is None:
        c.cannot(SPLIT_UNTOLD)
        return
    c.bag(at + " picked", list(took), (visit["rewards"] + visit["bought"]).elements())
    c.bag(f"floor {n} eventCardsGained", list(gains), (visit["gained"] - visit["rewards"] - visit["bought"]).elements())
    marked = ([], [])  # reward rows picked, not picked
    for card, rows in (run.pub.get("cardsOffered") or {}).items():
        for r in rows or []:
            if r.get("floor") == n and r.get("reward"):
                marked[0 if r.get("picked") else 1].append(card)
    c.bag(at + " reward picked", marked[0], visit["rewards"].elements())
    c.bag(at + " reward skipped", marked[1], visit["screen"].elements())


# Events that hand out a fixed relic for an option (game source: GenerateInitialOptions and the pages
# after it in Models/Events/), so a visit that passed one over offered a relic the run file does not name.
FIXED_RELIC_EVENTS = {"EVENT." + name for name in (
    "SUNKEN_STATUE", "DROWNING_BEACON", "GRAVE_OF_THE_FORGOTTEN", "LOST_WISP", "ROOM_FULL_OF_CHEESE",
    "HUNGRY_FOR_MUSHROOMS", "TEA_MASTER", "ROUND_TEA_PARTY", "COLOSSAL_FLOWER", "WELCOME_TO_WONGOS",
    "WUPPY_IN_TROUBLE", "SHRINE_OF_THE_WARLORD", "THERMAE_NONUPEIPE", "WAR_HISTORIAN_REPY", "DOLL_ROOM")}


def chest_votes(run):
    """{floor index: (options, taken)} from the mod's "treasure" help entries of a multiplayer game, the
    last of a floor. The log counts floors from 1 and names relics without "RELIC.". Blitz has no vote."""
    mod = run.doc.get("slay_my_stats_mod")
    if solo(run) or run.doc.get("game_mode") == "blitz" or not isinstance(mod, dict):
        return {}
    out = {}
    for e in mod.get("help") or []:
        if not (isinstance(e, dict) and e.get("kind") == "treasure" and isinstance(e.get("floor"), int)):
            continue
        options = [o.get("id") if isinstance(o, dict) else o for o in e.get("options") or []]
        options = list(dict.fromkeys(o if "." in o else "RELIC." + o for o in options if o))
        taken = e.get("taken") or ""
        taken = taken if taken == "SKIP" or "." in taken else "RELIC." + taken
        if len(options) >= 2 and (taken == "SKIP" or taken in options):
            out[e["floor"] - 1] = (options, taken)
    return out


def left_in_chest(vote, obtained):
    """The relics of a voted chest shown as not picked: the options the player did not get. A vote says
    nothing where more than one relic was obtained, or none was though one was voted for."""
    if not vote or sum(obtained.values()) > 1:
        return []
    options, taken = vote
    won = taken if obtained[taken] else next((r for r in options if obtained[r]), None)
    if won:
        return [r for r in options if r != won]  # a vote that lost is a row too, marked void
    return options if taken == "SKIP" and not obtained else []


def relic_offers(run, c, floor, s, shown, votes):
    ancient = s.get("ancient_choice")
    if (shown is NO_ROWS and not ancient and not s.get("relic_choices") and floor.index not in votes
            and floor.enc not in FIXED_RELIC_EVENTS):
        c.n += 3  # nothing offered and nothing shown, as in card_offers
        return
    at = f"floor {floor.index} relicsOffered"
    took, left, kinds = shown
    took, left = list(took), list(left)
    places(c, at + " type, enc", floor, kinds)
    obtained, unpicked = split_picks(s, "relic_choices")
    ancient = s.get("ancient_choice")
    if ancient:
        offered = {}
        for choice in ancient:
            relic = relic_of(choice)
            if relic:
                offered.setdefault(relic, bool(choice.get("was_chosen")))
        chosen = Counter(relic for relic, was in offered.items() if was)
        c.bag(at + " picked", took, (Counter(obtained) | chosen).elements())
        c.bag(at + " not picked", left,
              [r for r, was in offered.items() if not was] + [r for r in unpicked if r not in offered])
        return
    c.bag(at + " picked", took, obtained)
    # A relic turned down is shown only where there was a choice on record: a shop shelf, the Fake
    # Merchant's, a voted chest or an event's fixed offer. An elite's or solo chest's reward is not one.
    if floor.type == "shop":
        c.bag(at + " not picked", left, unpicked)
    elif floor.enc == "EVENT.FAKE_MERCHANT":
        shelf = len(unpicked) + len(obtained)
        if unpicked and (shelf != 6 or "RELIC.FAKE_MERCHANTS_RUG" in unpicked + obtained):
            c.cannot("the Fake Merchant's shelf is not saved whole")
        else:
            c.bag(at + " not picked", left, unpicked)
    elif floor.type == "treasure" or any(r.get("room_type") == "treasure" for r in floor.rooms):
        vote = votes.get(floor.index)
        c.bag(at + " not picked", left, left_in_chest(vote, Counter(obtained)) if vote else [])
    elif floor.room == "event" and floor.enc in FIXED_RELIC_EVENTS:
        c.cannot("an event's fixed relic offer is not in the run file")
    else:
        c.bag(at + " not picked", left, [])


def rule_offers(run):
    c, r = Check(), run.pub
    offered, extra = rows_by_floor(r.get("cardsOffered")), rows_by_floor(r.get("eventCardsGained"))
    relics = rows_by_floor(r.get("relicsOffered"))
    nodes = floors(run)
    c.eq("offer rows on floors the run does not have",
         sorted((set(offered) | set(extra) | set(relics)) - set(range(len(nodes))), key=repr), [])
    votes = chest_votes(run)
    screens = []
    for floor, s in zip(nodes, seat_stats(run, run.seat)):
        if s is None:
            c.cannot(NO_STATS)
            continue
        card_offers(run, c, floor, s, offered.get(floor.index, NO_ROWS), extra.get(floor.index, NO_ROWS))
        relic_offers(run, c, floor, s, relics.get(floor.index, NO_ROWS), votes)
        if s.get("ancient_choice"):
            screens.append({"floor": floor.index, "act": floor.act, "enc": floor.enc, "offers": [
                [relic_of(x), bool(x.get("was_chosen"))] for x in s["ancient_choice"]]})
    c.eq("ancientScreens", r.get("ancientScreens") or [], screens)
    return c.result()


# -- events ---------------------------------------------------------------------

# Events whose stage is not the page named in the option's key (a key shared by several prompts).
SHARED_PROMPTS = {"ENDLESS_CONVEYOR", "SLIPPERY_BRIDGE", "TABLET_OF_TRUTH", "DOLL_ROOM"}


def gave(s):
    """What a floor's record says an event handed over."""
    out = {f"card-{x}" for x in ids(s.get("cards_gained"))}
    out |= {f"relic-{x}" for x in picks(s, "relic_choices", True)}
    out |= {f"relic-{x}" for x in s.get("bought_relics") or [] if x}
    out |= {f"potion-{x}" for x in picks(s, "potion_choices", True)}
    hp = (s.get("max_hp_gained") or 0) - (s.get("max_hp_lost") or 0)
    if hp:
        out.add(f"maxhp-{hp}")
    for name, keys in (("gold_up", ("gold_gained",)), ("gold_down", ("gold_lost", "gold_spent")),
                       ("hurt", ("damage_taken",)), ("upgrade", ("upgraded_cards",)), ("remove", ("cards_removed",)),
                       ("transform", ("cards_transformed",)), ("enchant", ("cards_enchanted",))):
        if any(s.get(k) for k in keys):
            out.add(name)
    return sorted(out)


def rule_event_visits(run):
    c = Check()
    visits = []
    for floor, s in zip(floors(run), seat_stats(run, run.seat)):
        if floor.room != "event" or floor.type == "ancient" or not s or s.get("ancient_choice"):
            continue
        keys = [(x.get("title") or {}).get("key") for x in s.get("event_choices") or []]
        keys = [k for k in keys if isinstance(k, str) and k]
        if keys and floor.enc:
            visits.append((floor, s, keys))
    shown = run.pub.get("events") or []
    c.eq("events", [v[0] for v in shown], [floor.enc for floor, _, _ in visits])
    for i, ((floor, s, keys), row) in enumerate(zip(visits, shown)):
        at = f"events[{i}]."
        name = bare(floor.enc)
        first, tokens, steps = row[1], row[2], row[3]
        c.eq(at + "options", [x[0] for x in steps], keys)
        c.eq(at + "gave", tokens, gave(s))
        c.eq(at + "first option", first, steps[0][2] if steps else None)
        seen = Counter()
        for j, (raw, stage, option) in enumerate(steps):
            parts = raw.split(".")
            if len(parts) == 6 and parts[0] == name and (parts[1], parts[3], parts[5]) == ("pages", "options", "title"):
                page, taken = parts[2], parts[4]
                c.eq(f"{at}step[{j}].option", option, taken if page == "INITIAL" else f"{page}.{taken}")
                # An empty stage marks a lone button, left out of the decision counts.
                if stage and name not in SHARED_PROMPTS:
                    seen[page] += 1
                    c.eq(f"{at}step[{j}].stage", stage, page if seen[page] == 1 else f"{page}.{seen[page]}")
    return c.result()


# -- act maps -------------------------------------------------------------------

def rule_act_maps(run):
    """The page's maps against the mod's map in the run file, and the recorded route against the floors."""
    maps = run.pub.get("maps")
    if not maps:
        return 0, []
    c = Check()
    saved = {act: entries[-1] for (act,), entries in run.carried("maps", ("act",)).items()}
    acts = run.doc.get("map_point_history") or []
    c.eq("maps (acts)", [m.get("act") for m in maps], sorted(saved))
    for m in maps:
        act = m.get("act")
        source = saved.get(act)
        if source is None:
            continue
        at = f"maps[act {act}]."
        c.eq(at + "size", (m.get("w"), m.get("h")), (source.get("width"), source.get("height")))
        c.eq(at + "nodes", m.get("nodes"), [list(p) for p in source.get("points") or []])
        c.eq(at + "path", m.get("path"), source.get("path") or [])
        for key, theirs in (("boss", "boss"), ("boss2", "second_boss"), ("bossEnc", "boss_encounter"),
                            ("boss2Enc", "second_boss_encounter")):
            c.eq(at + key, m.get(key), source.get(theirs))
        if type(act) is not int or not 0 <= act < len(acts):
            c.eq(at + "act", act, "an act the run reached")
            continue
        went = [n.get("map_point_type") for n in acts[act]]
        kinds = {(p[0], p[1]): MAP_TYPES.get(p[2]) for p in m.get("nodes") or []}
        bosses = [tuple(m[k]) for k in ("boss", "boss2") if m.get(k)]
        route = []
        for n, where in enumerate(m.get("path") or []):
            where = tuple(where)
            # The start node is not among the saved points: it is whatever the act began on (a Neow or
            # other ancient, or a monster where the act has none).
            route.append("boss" if where in bosses else kinds.get(where)
                         or (went[0] if n == 0 and went else "off the map"))
        rest = iter(went)
        if len(route) < len(went) and all(kind in rest for kind in route):
            c.cannot("the mod's recorded route is shorter than the act's floors")
        elif (run.doc.get("was_abandoned") and act == len(acts) - 1 and len(route) == len(went) + 1
                and route[:-1] == went):
            c.cannot("the run was abandoned on a node the run file has no floor for")
        else:
            c.eq(at + "route", route, went)
        fought = [r.get("model_id") for n in acts[act] if n.get("map_point_type") == "boss"
                  for r in (n.get("rooms") or [])[:1]]
        for enc, key in zip(fought, ("bossEnc", "boss2Enc")):
            if m.get(key):
                c.eq(at + key + " fought", m.get(key), enc)
    return c.result()


# -- the party ------------------------------------------------------------------

def rule_party_seats(run):
    players = run.doc.get("players") or []
    shown = run.pub.get("partySeats")
    if len(players) < 2:
        return (0, []) if shown is None else (1, [("partySeats", "published", "a solo run")])
    c = Check()
    c.eq("party", run.pub.get("party"), [bare(p.get("character")) for p in players])
    c.eq("partySlot", run.pub.get("partySlot"), run.seat)
    shown = shown or []
    c.eq("partySeats (count)", len(shown), len(players))
    for slot, (player, seat) in enumerate(zip(players, shown)):
        prefix = f"partySeats[{slot}]."
        if slot == run.seat or len(players) > 8:
            c.eq(prefix + "seat", seat, None)
            continue
        if not isinstance(seat, dict):
            c.eq(prefix + "seat", seat, "a teammate's record")
            continue
        figures(run, slot, seat.get("timeline") or [], prefix, c, teammate=True)
        items(run, slot, seat.get("timeline") or [], prefix, c, teammate=True)
        if any(s is None for s in seat_stats(run, slot)):
            c.eq(prefix + "finalDeck", seat.get("finalDeck"), None)
            continue
        deck = [{"id": x["id"], "upgrade": x.get("current_upgrade_level", 0),
                 **({"props": roll} if (roll := saved_roll(x)) else {})}
                for x in player.get("deck") or [] if x.get("id")]
        c.eq(prefix + "finalDeck", seat.get("finalDeck"), deck)
        c.eq(prefix + "finalRelics", seat.get("finalRelics"), [{"id": x} for x in ids(player.get("relics"))])
        history(run, slot, seat, prefix, c)
    return c.result()


# -- two players' copies of one game ----------------------------------------------

SEAT_PARTS = ("finalDeck", "finalRelics", "deckAdded", "relicsAdded", "cardsLost", "relicsLost")
RUN_PARTS = ("won", "asc", "floor", "build", "mode", "seed", "party")
SAME_GAME = 600  # seconds between two players' start times of one game
SAME_CLOCK = 5  # seconds between two copies' run_time of one finished game


def mark(value):
    """A small stand-in for a value that is the same in every process."""
    return zlib.crc32(repr(value).encode())


# The published fields of one floor, in groups that come from the same part of the run file.
GROUPS = (("hp", ("hpAfter", "maxHp", "dmg", "healed", "hpKnown", "hpBefore")), ("gold", ("gold", "goldGained")),
          ("cards", ("cardsRewarded", "cardsBought", "cardPicked")), ("skipped cards", ("cardsSkipped",)),
          ("relics", ("relicsRewarded", "relicsBought", "relicPicked", "relicsForSale")),
          ("potions", ("potionsRewarded", "potionsBought", "potionsUntold", "potionsForSale")), ("rest", ("restChoice",)),
          ("upgrades", ("upgradedCards",)), ("removals", ("cardsRemoved",)),
          ("room", ("floor", "act", "type", "enc", "fight", "turns")))


def unordered(value):
    return sorted(value, key=repr) or None if isinstance(value, list) else value


def choices(s, key):
    return sorted((str(x.get("choice")), bool(x.get("was_picked"))) for x in s.get(key) or [])


def floor_source(floor, s, last):
    """What one copy of the run file says of a floor, in the order of GROUPS."""
    room = (floor.type, [(r.get("room_type"), r.get("model_id"), r.get("turns_taken")) for r in floor.rooms])
    if s is None:
        return (None,) * (len(GROUPS) - 1) + (room,)
    cards = s.get("card_choices") or []
    return (tuple(s.get(k) for k in ("current_hp", "max_hp", "damage_taken", "hp_healed"))
            + ((last or {}).get("current_hp"),),
            (s.get("current_gold"), s.get("gold_gained")),
            (sorted(card_picks(s, True)), sorted(ids(s.get("cards_gained"))), sorted(s.get("bought_colorless") or [])),
            sorted((x.get("card") or {}).get("id") or "" for x in cards if not x.get("was_picked")),
            (choices(s, "relic_choices"), sorted(s.get("bought_relics") or [])),
            (choices(s, "potion_choices"), sorted(s.get("bought_potions") or [])),
            s.get("rest_site_choices") or None, sorted(s.get("upgraded_cards") or []) or None,
            sorted(ids(s.get("cards_removed"))) or None, room)


def part_sources(run, seat):
    """What one copy of the run file says of a seat's deck and relics, by published field."""
    player = run.doc["players"][seat]
    deck = [x for x in player.get("deck") or [] if x.get("id")]
    relics = [x for x in player.get("relics") or [] if x.get("id")]
    stats = [(n, s) for n, s in enumerate(seat_stats(run, seat)) if s]
    return {"finalDeck": sorted((x["id"], x.get("current_upgrade_level") or 0) for x in deck),
            "finalRelics": sorted(x["id"] for x in relics),
            "deckAdded": sorted((x["id"], x.get("floor_added_to_deck") or 0) for x in deck),
            "relicsAdded": sorted((x["id"], x.get("floor_added_to_deck") or 0) for x in relics),
            "cardsLost": [(n, sorted((x.get("id") or "", x.get("floor_added_to_deck") or 0) for x in lost_cards(s)))
                          for n, s in stats if lost_cards(s)],
            "relicsLost": [(n, s.get("relics_removed"), choices(s, "relic_choices")) for n, s in stats
                           if s.get("relics_removed") or s.get("relic_choices")]}


def seat_marks(run, seat, view):
    """One seat as published and as its file records it: {where: (published mark, source mark)}."""
    out, stats = {}, seat_stats(run, seat)
    for n, (floor, s, row) in enumerate(zip(floors(run), stats, view.get("timeline") or [])):
        source = floor_source(floor, s, stats[n - 1] if n else None)
        for (group, keys), said in zip(GROUPS, source):
            out[f"timeline[{n}] {group}"] = (mark([unordered(row.get(k)) for k in keys]), mark(said))
    sources = part_sources(run, seat)
    for part in SEAT_PARTS:
        value = view.get(part)
        if value is not None:
            if part in ("finalDeck", "finalRelics"):
                value = [(x.get("id"), x.get("upgrade") or 0) for x in value]
            out[part] = (mark(sorted(value, key=repr)), mark(sources[part]))
    return out


def party_partial(player):
    out = []
    for ts, pub in player.pubs.items():
        doc, seat = player.docs.get(ts), player.seats.get(ts)
        if not pub.get("mp") or doc is None or seat is None:
            continue
        run = Copy(doc)
        who = mark(sorted(str(int(float(p.get("id") or 0))) for p in doc.get("players") or []))
        seats = {slot: seat_marks(run, slot, view) for slot, view in enumerate(pub.get("partySeats") or []) if view}
        seats[seat] = seat_marks(run, seat, pub)
        said = {"won": doc.get("win"), "asc": doc.get("ascension"), "floor": len(floors(run)),
                "build": doc.get("build_id"), "mode": doc.get("game_mode"), "seed": doc.get("seed"),
                "party": [p.get("character") for p in doc.get("players") or []]}
        shared = {part: (mark(pub.get(part)), mark(said[part])) for part in RUN_PARTS}
        # How the game this copy was saved from ended: two copies of one finished game agree on it.
        end = (len(floors(run)), doc.get("win"), doc.get("was_abandoned"), doc.get("killed_by_encounter"),
               doc.get("killed_by_event"))
        out.append(((pub.get("seed"), who), ts, (end, doc.get("run_time") or 0), shared, seats))
    return out


class Copy:
    """A run file, as floors() and seat_stats() read one."""

    def __init__(self, doc):
        self.doc = doc


SAVED_APART = "the copies were saved at different moments: not two of one finished game"
FILES_DIFFER = "the two run files record part of the game differently"


def party_finish(data, partials):
    games = {}
    for slug, runs in partials.items():
        for key, ts, end, shared, seats in runs:
            games.setdefault(key, []).append((ts, slug, end, shared, seats))
    n, bad, unjudged = 0, [], []
    for copies in games.values():
        copies.sort(key=lambda copy: copy[:2])
        first = None
        for copy in copies:
            if first is None or copy[0] - first[0] > SAME_GAME:
                first = copy
                continue
            ts, slug, (end, clock), shared, seats = copy
            if end != first[2][0] or abs(clock - first[2][1]) > SAME_CLOCK:
                unjudged.append(SAVED_APART)
                continue
            pairs = [(part, shared[part], first[3][part]) for part in RUN_PARTS]
            for slot in sorted(set(seats) & set(first[4])):
                theirs, ours = seats[slot], first[4][slot]
                pairs += [(f"seat {slot} {part}", theirs.get(part), ours.get(part))
                          for part in sorted(set(theirs) | set(ours))]
            wrong, apart = [], False
            for where, theirs, ours in pairs:
                if theirs is None or ours is None:
                    wrong.append(where)
                elif theirs[1] != ours[1]:  # the files disagree, so the page's two copies may
                    apart = True
                elif theirs[0] != ours[0]:
                    wrong.append(where)
            n += 1
            if apart:
                unjudged.append(FILES_DIFFER)
            if wrong:
                bad.append((f"{first[1]} {first[0]} and {slug} {ts}",
                            "differs on " + ", ".join(wrong[:8]),
                            "the same"))
    return n, bad, unjudged


_NEEDS = ("run.py", "shop_prices_seed.py", "shop_balance.py", "infra/lambda/ingest/handler.py", "tools/game_data_resolver.py",
          "game_builds/*.json", "tools/game_builds_policy.json")

RULES = [
    Rule("floor_figures", "timeline[] HP, gold, damage, turns, room", "player_stats and rooms per floor",
         rule_floor_figures, needs=_NEEDS, least=17800),
    Rule("floor_items", "timeline[] cards, relics, potions, rest choice; restChoices", "the floor's choice lists",
         rule_floor_items, needs=_NEEDS, least=17200, faults=ITEM_FAULTS),
    Rule("fight_rows", "fights[] enc, type, char, asc, maxHp, dmg, turns, cards, strikes, defends",
         "the fight's node and the deck by floor_added_to_deck", rule_fight_rows, needs=_NEEDS, least=17800),
    Rule("deck_history", "deckAdded, relicsAdded, cardsLost, relicsLost, enchantment, props",
         "players[].deck and relics, cards_removed, cards_transformed, relics_removed", rule_deck_history,
         needs=_NEEDS, least=17800),
    Rule("run_counts", "cards, relics, strikes, defends, badges, end", "players[] and the last room",
         rule_run_counts, needs=_NEEDS, least=17800),
    Rule("offers", "cardsOffered, eventCardsGained, relicsOffered, ancientScreens",
         "card_choices, cards_gained, relic_choices, ancient_choice", rule_offers, needs=_NEEDS, least=7700),
    Rule("event_visits", "events[]", "event_choices and the floor's record", rule_event_visits, needs=_NEEDS, least=17800),
    Rule("act_maps", "maps[]", "slay_my_stats_mod.maps and map_point_history", rule_act_maps, needs=_NEEDS, least=1500, faults=MAP_FAULTS),
    Rule("party_seats", "party, partySlot, partySeats[]", "each seat's records in the run file",
         rule_party_seats, needs=_NEEDS, least=1000, faults=(RELIC_FAULT,)),
    Rule("party_copies", "partySeats[] across players' copies", "the other player's published copy",
         partial=party_partial, finish=party_finish, needs=_NEEDS, least=50),
]
