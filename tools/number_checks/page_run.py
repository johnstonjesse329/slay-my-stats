"""page_run: the run page's header counts and sums, floor chart lines and drag panel sums.

The page's own functions (page_harness.js, op "runpage") work out one player's run pages; this file
counts the same figures from the run files, with rarity, type and pool from the game data of the run's
own version, which the run page draws it with. Where
they differ, the same count is made from the published record: a page that does not match that is
adding wrong. A page that does match it shows a published figure that is wrong, which is counted
here only when no rule on that published field reports it for the run.

The HP, max HP and gold lines are read from the data the page hands its own charts. Not covered: damage done, block, card cost, draw and the act card's per-turn numbers (they
come from the mod's log, not the run file) and the synergy counts (our own grouping).
"""
from collections import Counter
from functools import lru_cache

from game_builds import load_policy, make_index, nearest_art
from game_data_resolver import Resolver
from number_checks import page, run_file
from number_checks.base import Rule

APART_MODES = ("blitz", "custom")  # left out of the average damage
DECK_RARITIES = ("Basic", "Common", "Uncommon", "Rare")
DECK_TYPES = ("Attack", "Skill", "Power")
RELIC_RARITIES = ("Starter", "Common", "Uncommon", "Rare", "Shop", "Event", "Ancient")

# figure -> parts of the published field names whose own rules compare it with the run file
FIELDS = {
    "elites": ("fights",), "cards": ("cards", "finalDeck"), "relics": ("relics", "finalRelics"),
    "gold": ("goldGained",), "colorlessBought": ("cardsBought",), "otherCardsBought": ("cardsBought",),
    "relicsBought": ("relicsBought",), "removes": ("cardsRemoved",), "shopRemoves": ("cardsRemoved",),
    "fights": (".type", ".turns"), "dmg": (".dmg",), "healed": (".healed",),
    "potions": ("potionsBought", "potionsRewarded"), "potionsBought": ("potionsBought",),
    "skipped": ("cardsSkipped", "cardsRewarded"), "events": (".type", ".turns", ".enc"),
    "rests": (".type",), "shops": (".type",), "cardRarity": ("finalDeck",), "relicRarity": ("finalRelics",),
    "HP line": ("hpAfter",), "max HP line": ("maxHp",), "gold line": (".gold",),
    "damage per turn": (".dmg", ".turns"), "average damage": (".dmg", ".enc"),
    "deck history": ("deckAdded", "cardsLost", "finalDeck"),
    "relic history": ("relicsAdded", "relicsLost", "finalRelics"),
    "drag panel": ("deckAdded", "cardsLost", "relicsAdded", "relicsLost", ".dmg", ".turns", "goldGained",
                   "hpAfter", "upgradedCards"),
}
RULES_BEHIND = ("rule_floor_figures", "rule_floor_items", "rule_fight_rows", "rule_run_counts",
                "rule_deck_history", "rule_party_seats")

# Marks a failing row as a traced site mistake: the page shows exactly what that mistake gives.
TYPE_LOST = " [Mad Science's rolled type not published]"
NO_EVENT_ID = " [event room with no id not counted]"
NO_FIGHT_ID = " [fight with no encounter id not drawn]"
MARKED = {
    TYPE_LOST: "deck by type shows Mad Science as Other: its rolled type is not published for teammates' decks "
               "or for cards that left a deck",
    NO_EVENT_ID: "the run page's Events count leaves out an event room the run file gives no event id",
    NO_FIGHT_ID: "no damage per turn point for a fight the run file gives no encounter id",
}

@lru_cache(maxsize=1)
def snapshots():
    """(resolver, the version whose data a run of an unmatched version is drawn with)."""
    resolver = Resolver(page.ROOT)
    policy = load_policy(page.ROOT / "tools" / "game_builds_policy.json")
    return resolver, make_index(dict.fromkeys(resolver.builds), policy)["latest"]


@lru_cache(maxsize=None)
def snapshot_of(build):
    """The snapshot the run page draws a run of this version with: its own, the mapped one, else the latest."""
    resolver, latest = snapshots()
    return resolver.build_data(build)[1] or latest


@lru_cache(maxsize=None)
def game(snapshot):
    """(cards, relics, variants) of one snapshot; one without art takes the nearest art snapshot's variants."""
    resolver = snapshots()[0]
    variants = resolver._load(snapshot)["catalog"].get("cardVariants")
    if variants is None:
        variants = resolver._load(nearest_art(snapshot, page.ROOT))["catalog"].get("cardVariants") or {}
    return resolver.card_data(snapshot), resolver.relic_data(snapshot), variants


def num(v):
    return v if isinstance(v, (int, float)) and not isinstance(v, bool) else 0


# -- one seat of one run, from the run file or from the published record ---------

def held_items(finals, lost):
    """[(id, props, floor added, floor it left)]"""
    return [(x.get("id"), x.get("props"), x.get("floor_added_to_deck", 1), 10 ** 6) for x in finals] + lost


def file_view(doc, seat, pub_timeline, splits=None):
    players = doc.get("players") or [{}]
    player = players[seat] if seat < len(players) else {}
    solo = len(players) < 2
    own_shop = solo and doc.get("game_mode") != "blitz"
    floors, lost_cards, lost_relics, picked_at, cannot = [], [], [], {}, {}
    nodes = [(act, node) for act, listed in enumerate(doc.get("map_point_history") or [], 1)
             for node in (listed if isinstance(listed, list) else ())]
    for i, (act, node) in enumerate(nodes):
        stats = node.get("player_stats") or []
        s = stats[seat] if seat < len(stats) and isinstance(stats[seat], dict) else {}
        rooms = [r for r in node.get("rooms") or [] if isinstance(r, dict)]
        first = rooms[0] if rooms else {}
        fought = next((r for r in rooms if r.get("monster_ids")), first)
        kind = "shop" if any(r.get("room_type") == "shop" for r in rooms) else node.get("map_point_type") or "unknown"
        offered, flagged, gained, got_potions, got_relics = [], [], [], [], []
        for x in s.get("card_choices") or []:
            card = (x.get("card") or {}).get("id")
            if card:
                offered.append(card)
                if x.get("was_picked"):
                    flagged.append(card)
        for x in s.get("cards_gained") or []:
            if x.get("id"):
                gained.append(x["id"])
        for x in s.get("potion_choices") or []:
            if x.get("was_picked") and x.get("choice"):
                got_potions.append(x["choice"])
        for x in s.get("relic_choices") or []:
            if x.get("was_picked") and x.get("choice"):
                got_relics.append(x["choice"])
                picked_at[x["choice"]] = i + 1
        removed = [x for x in s.get("cards_removed") or [] if x.get("id")]
        for x in (s.get("cards_removed") or []) + [t.get("original_card") or {} for t in s.get("cards_transformed") or []]:
            if x.get("id"):
                lost_cards.append((x["id"], x.get("props"), x.get("floor_added_to_deck", 1), i + 1))
        for relic in s.get("relics_removed") or []:
            if relic:
                lost_relics.append((relic, None, picked_at.pop(relic, 1), i + 1))
        bought, relics_bought, potions_bought, skip = [], 0, [], False
        if kind == "shop":
            bought_potions = [x for x in s.get("bought_potions") or [] if x]
            bought_relics = [x for x in s.get("bought_relics") or [] if x]
            potions_bought, relics_bought = bought_potions, len(bought_relics)
            if not own_shop and got_potions and not bought_potions:
                cannot["potions"] = cannot["potionsBought"] = "a multiplayer or Blitz shop records no potion purchases"
            if not own_shop and got_relics and not bought_relics:
                cannot["relicsBought"] = "a multiplayer or Blitz shop records no relic purchases"
            visit = (splits or {}).get(i)
            if doc.get("game_mode") != "blitz":
                if visit is None:
                    cannot["colorlessBought"] = cannot["otherCardsBought"] = \
                        run_file.UNPARSED if splits is None else run_file.SPLIT_UNTOLD
                else:
                    bought = list(visit["bought"].elements())
            elif flagged or run_file.handed_out(s, Counter(gained)):
                cannot["colorlessBought"] = cannot["otherCardsBought"] = \
                    "a multiplayer or Blitz shop lists cards as picked: the file cannot tell them from purchases"
            else:
                bought = gained
        elif offered and not flagged:
            if gained:
                cannot["skipped"] = "a card entered the deck unflagged on a floor with a card reward"
            skip = True
        floors.append({
            "act": act, "type": kind, "enc": first.get("model_id") or "",
            "fight": fought.get("model_id") or "",
            "map": node.get("map_point_type"), "turns": fought.get("turns_taken") or 0,
            "room": first.get("room_type"), "monsters": any(r.get("monster_ids") for r in rooms),
            "dmg": num(s.get("damage_taken")), "healed": num(s.get("hp_healed")),
            "goldGained": num(s.get("gold_gained")), "gold": s.get("current_gold"),
            "hp": num(s.get("current_hp")), "maxHp": num(s.get("max_hp")),
            "hp_in": pub_timeline[i].get("hpBefore") if i < len(pub_timeline) else None,
            "removed": len(removed), "bought": bought, "relicsBought": relics_bought,
            "potionsBought": len(potions_bought),
            "potions": len(potions_bought if kind == "shop" else got_potions), "skip": skip,
            "upgraded": s.get("upgraded_cards") or [],
        })
    def written_twice(i):
        """A fight the file holds as two floors: one with every stat zeroed, then its rewards with no monsters."""
        if floors[i]["maxHp"] or i + 1 >= len(floors):
            return False
        after = floors[i + 1]
        return bool(floors[i]["enc"]) and after["enc"] == floors[i]["enc"] and not after["monsters"]

    elites = sum(f["map"] == "elite" and (bool(doc.get("win")) or i < len(floors) - 1 or f["hp"] > 0)
                 and not written_twice(i) for i, f in enumerate(floors))
    return {
        "game": game(snapshot_of(doc.get("build_id"))),
        "floors": floors, "elites": elites, "cannot": cannot,
        "deck": held_items([x for x in player.get("deck") or [] if x.get("id")], lost_cards),
        "relics": held_items([x for x in player.get("relics") or [] if x.get("id")], lost_relics),
        "finals": [[x["id"] for x in player.get(k) or [] if x.get("id")] for k in ("deck", "relics")],
    }


def pub_view(pub, build=None):
    """The same from the published record, the floors added up as the game data classes them."""
    floors = []
    for n in pub.get("timeline") or []:
        kind = n.get("type")
        floors.append({
            "act": n.get("act"), "type": kind, "enc": n.get("enc") or "", "map": kind,
            "turns": n.get("turns") or 0, "monsters": bool(n.get("turns")),
            "room": "event" if str(n.get("enc") or "").startswith("EVENT.") else None,
            "dmg": n.get("dmg") or 0, "healed": n.get("healed") or 0, "goldGained": n.get("goldGained") or 0,
            "gold": n.get("gold"), "hp": n.get("hpAfter"), "maxHp": n.get("maxHp"), "hp_in": n.get("hpBefore"),
            "removed": len(n.get("cardsRemoved") or []), "bought": n.get("cardsBought") or [],
            "relicsBought": len(n.get("relicsBought") or []), "potionsBought": len(n.get("potionsBought") or []),
            "potions": len(n.get("potionsBought") or []) + len(n.get("potionsRewarded") or []),
            "skip": kind != "shop" and bool(n.get("cardsSkipped")) and not n.get("cardsRewarded"),
            "upgraded": n.get("upgradedCards") or [],
        })
    finals = [pub.get("finalDeck") or [], pub.get("finalRelics") or []]
    items = []
    for final, added, lost in zip(finals, (pub.get("deckAdded"), pub.get("relicsAdded")),
                                  (pub.get("cardsLost"), pub.get("relicsLost"))):
        items.append([(x.get("id"), x.get("props"), a, 10 ** 6) for x, a in zip(final, added or [])]
                     + [(i, None, a, r) for i, a, r in lost or []])
    return {"floors": floors, "cannot": {}, "game": game(snapshot_of(build or pub.get("build"))),
            "elites": sum(f.get("type") == "elite" and bool(f.get("won")) for f in pub.get("fights") or []),
            "deck": items[0], "relics": items[1], "finals": [[x.get("id") for x in f] for f in finals]}


# -- the figures ----------------------------------------------------------------

def rarity_counts(ids, table):
    out = {}
    for i in ids:
        rarity = (table.get(i) or {}).get("rarity")
        rarity = "Unknown" if not rarity or rarity == "None" else "Starter" if rarity == "Basic" else rarity
        out[rarity] = out.get(rarity, 0) + 1
    return out


def header(view):
    cards, relics = view["game"][0], view["game"][1]
    floors = view["floors"]
    bought = [c for f in floors for c in f["bought"]]
    colorless = sum((cards.get(c) or {}).get("pool") == "colorless" for c in bought)
    out = dict.fromkeys(("removes", "shopRemoves", "potions", "potionsBought", "relicsBought", "dmg", "healed",
                         "gold", "skipped", "fights", "events", "rests", "shops"), 0)
    for f in floors:
        kind = f["type"]
        out["removes"] += f["removed"]
        out["potions"] += f["potions"]
        out["potionsBought"] += f["potionsBought"]
        out["relicsBought"] += f["relicsBought"]
        out["dmg"] += f["dmg"]
        out["healed"] += f["healed"]
        out["gold"] += f["goldGained"]
        out["skipped"] += f["skip"]
        if kind == "shop":
            out["shops"] += 1
            out["shopRemoves"] += f["removed"]
        elif kind == "rest_site":
            out["rests"] += 1
        elif kind == "monster" or kind == "unknown" and f["monsters"]:
            out["fights"] += 1
        elif kind == "unknown" and f["room"] == "event":
            out["events"] += 1
    deck, held = view["finals"]
    out.update(elites=view["elites"], colorlessBought=colorless, otherCardsBought=len(bought) - colorless,
               cards=len(deck), relics=len(held), cardRarity=rarity_counts(deck, cards),
               relicRarity=rarity_counts(held, relics))
    return out


def deck_rarity(item, data):
    info = data[0].get(item[0]) or {}
    if info.get("rarity") == "Curse" or info.get("type") == "Curse":
        return "Curse"
    if info.get("pool") == "colorless":
        return "Colorless"
    return info["rarity"] if info.get("rarity") in DECK_RARITIES else "Other"


def deck_type(item, data):
    cards, _, variants = data
    info = cards.get(item[0]) or {}
    if info.get("rarity") == "Curse" or info.get("type") == "Curse":
        return "Curse"
    props = item[1] or {}
    if "ints" in props:  # as the run file saves them
        props = run_file.saved_props({"props": props})
    rolled = variants.get(f"{item[0]}.{props.get('TinkerTimeType')}.{props.get('TinkerTimeRider')}") or {}
    kind = rolled.get("type") or info.get("type")
    return kind if kind in DECK_TYPES else "Other"


def relic_rarity(item, data):
    rarity = (data[1].get(item[0]) or {}).get("rarity")
    return rarity if rarity in RELIC_RARITIES else "Event"


def by_floor(items, of, floors, data):
    """{group: [held after each floor]}, only groups ever held."""
    steps = {}
    for item in items:
        added, lost = item[2], item[3]
        start, end = max(added, 1) - 1, min(lost - 1, floors)
        if start < end:
            row = steps.setdefault(of(item, data), [0] * (floors + 1))
            row[start] += 1
            row[end] -= 1
    for row in steps.values():
        total = 0
        for i in range(floors):
            total += row[i]
            row[i] = total
        del row[floors]
    return steps


def changes(items, floors, unique):
    """[{id: change in the number held}] per floor."""
    moves = [{} for _ in range(floors)]
    for item, _, added, lost in items:
        start = max(added, 1) - 1
        end = lost - 1
        if start >= min(end, floors):
            continue
        moves[start][item] = moves[start].get(item, 0) + 1
        if end < floors:
            moves[end][item] = moves[end].get(item, 0) - 1
    if unique:  # relics are shown as held or not
        held, shown = Counter(), []
        for move in moves:
            row = {}
            for item, d in move.items():
                was = held[item] > 0
                held[item] += d
                if was != (held[item] > 0):
                    row[item] = -1 if was else 1
            shown.append(row)
        return shown
    return [{k: v for k, v in m.items() if v} for m in moves]


def spans(floors):
    """[(first floor, last floor)] as the axis numbers them: the whole run, then each act."""
    if not floors:
        return []
    acts = {}
    for i, f in enumerate(floors, 1):
        acts.setdefault(f["act"], [i, i])[1] = i
    return [(1, len(floors))] + [tuple(v) for _, v in sorted(acts.items())]


def drag(view, first, last, moves):
    part = view["floors"][first - 1:last]
    cards, relics = Counter(), Counter()
    for side, total in zip(moves, (cards, relics)):
        for move in side[first - 1:last]:
            total.update(move)  # adds, negatives kept
    start, end = part[0]["hp_in"], part[-1]["hp"]
    return {
        "floors": len(part), "fights": sum(bool(f["turns"]) for f in part),
        "dmg": sum(f["dmg"] for f in part), "gold": sum(f["goldGained"] for f in part),
        "hp": None if start is None or end is None else [start, end],
        "cards": {k: v for k, v in cards.items() if v}, "relics": {k: v for k, v in relics.items() if v},
    }


def history(view):
    """The deck and relics by floor and the drag panel's sums."""
    n, data = len(view["floors"]), view["game"]
    moves = [changes(view["deck"], n, False), changes(view["relics"], n, True)]
    return {
        "rarity": by_floor(view["deck"], deck_rarity, n, data),
        "type": by_floor(view["deck"], deck_type, n, data),
        "relic": by_floor(view["relics"], relic_rarity, n, data), "moves": moves,
        "drag": [drag(view, a, b, moves) for a, b in spans(view["floors"])],
    }


def types_as_published(view, teammate):
    """Cards by type per floor as they come out when Mad Science's roll is missing where the site drops it:
    a teammate's whole deck, and anyone's cards that left the deck."""
    deck = [(i, None if i == "CARD.MAD_SCIENCE" and (teammate or lost < 10 ** 6) else props, added, lost)
            for i, props, added, lost in view["deck"]]
    return by_floor(deck, deck_type, len(view["floors"]), view["game"])


def events_with_id(view):
    """The Events count when only rooms that name their event are counted."""
    return sum(f["type"] == "unknown" and not f["monsters"] and f["room"] == "event"
               and f["enc"].startswith("EVENT.") for f in view["floors"])


def rates(view, named_only=False):
    return [f["dmg"] / f["turns"] if f["turns"] and (not named_only or f.get("fight") or f["enc"]) else None
            for f in view["floors"]]


def page_drag(got, view):
    """The page's panel in the recount's form, and its upgrade chips the floors cannot account for."""
    out, extra = [], []
    for (first, last), panel in zip(spans(view["floors"]), got):
        groups = panel.pop("groups")
        for name, one, other in (("cards", "Cards in", "Cards out"), ("relics", "Relics in", "Relics out")):
            net = Counter(groups.get(one, {}))
            net.subtract(groups.get(other, {}))
            panel[name] = {k: v for k, v in net.items() if v}
        chips = groups.get("Upgraded")
        if chips:
            upgraded = Counter(c for f in view["floors"][first - 1:last] for c in f["upgraded"])
            over = {k: v for k, v in chips.items() if v > upgraded[k]}
            if over:
                extra.append((f"floors {first}-{last}", over))
        out.append(panel)
    return out, extra


# -- one player -----------------------------------------------------------------

class Player:
    def __init__(self, player):
        self.player, self.t, self._reported = player, page.Tally(player.slug), {}

    def reported(self, ts, figure):
        """Whether a rule on the published field already reports this run."""
        fields = self._reported.get(ts)
        if fields is None:
            run = self.player.runs.get(ts)
            fields = self._reported[ts] = [] if run is None else \
                [str(bad[0]) for name in RULES_BEHIND for bad in getattr(run_file, name)(run)[1]]
        return any(part in field for part in FIELDS[figure] for field in fields)

    def judge(self, ts, what, figure, got, want, published, fault=None):
        """`published` is a callable: the same count made from the published record. `fault` is (mark,
        callable giving what a traced site mistake would show)."""
        self.t.n += 1
        if got == want:
            return
        same = published()
        if got == same and self.reported(ts, figure):
            self.t.unjudged["the published figure differs from the run file, which the rule on that field "
                            "reports (run, figure)"] += 1
        else:
            mark = fault[0] if fault and got == fault[1]() else ""
            self.t.bad.append((f"{self.player.slug}: {ts} {what}{mark}", got, want))

    def history(self, ts, who, view, published, got, teammate=False):
        want = history(view)
        cache = []

        def pub():
            if not cache:
                cache.append(history(published()))
            return cache[0]

        for key, figure in (("rarity", "deck history"), ("type", "deck history"), ("relic", "relic history")):
            fault = (TYPE_LOST, lambda: types_as_published(view, teammate)) if key == "type" else None
            self.judge(ts, f"{who}held by floor, {key}", figure, got[key], want[key], lambda: pub()[key], fault)
        for side, figure in ((0, "deck history"), (1, "relic history")):
            self.judge(ts, f"{who}floor changes, {('cards', 'relics')[side]}", figure, got["moves"][side],
                       want["moves"][side], lambda: pub()["moves"][side])
        panels, extra = page_drag(got["drag"], view)
        self.judge(ts, f"{who}drag panel", "drag panel", panels, want["drag"], lambda: pub()["drag"])
        for what, over in extra:
            self.judge(ts, f"{who}drag panel upgrades, {what}", "drag panel", over, {}, lambda: None)


def lines(p, ts, pub, view, drawn):
    timeline = pub.get("timeline") or []
    for what, key, field in (("HP line", "hp", "hpAfter"), ("max HP line", "maxHp", "maxHp"),
                             ("gold line", "gold", "gold")):
        published = [n.get(field) for n in timeline]
        shown = drawn[key]
        want = [f[key] for f in view["floors"]]
        if what == "gold line":  # the page leaves out floors with no gold recorded
            published, want = [x for x in published if x is not None], [x for x in want if x is not None]
        p.judge(ts, what, what, shown, want, lambda: published)


def run_partial(player):
    p = Player(player)
    views, runs = {}, []
    for ts in sorted(player.pubs):
        seat = player.seats.get(ts)
        if ts not in player.docs or seat is None:
            p.t.unjudged["published run with no run file for its player, left out"] += 1
            continue
        runs.append(player.pubs[ts])
        run = player.runs.get(ts)
        views[ts] = file_view(player.docs[ts], seat, player.pubs[ts].get("timeline") or [], run and run.shop_splits())
    if not runs:
        return p.t.value()
    reply = page.page_ask(player, "runpage", runs,
                          gameOf={pub["ts"]: snapshot_of(pub.get("build")) for pub in runs})
    for pub in runs:
        ts = pub["ts"]
        view, got = views[ts], reply["runs"][str(ts)]
        want = header(view)
        cache = []

        def published():
            if not cache:
                cache.append(pub_view(pub))
            return cache[0]

        shown = None
        for figure, value in want.items():
            if figure in view["cannot"]:
                p.t.unjudged[view["cannot"][figure] + " (run, figure)"] += 1
                continue

            def from_published(figure=figure):
                nonlocal shown
                shown = shown or header(published())
                return shown[figure]

            fault = (NO_EVENT_ID, lambda: events_with_id(view)) if figure == "events" else None
            p.judge(ts, f"header {figure}", figure, got["header"][figure], value, from_published, fault)
        lines(p, ts, pub, view, got["lines"])
        if got["rate"] is None:
            p.t.unjudged["no fight file, so the page draws no damage per turn (run)"] += 1
        else:
            p.judge(ts, "damage taken per turn line", "damage per turn", got["rate"], rates(view),
                    lambda: rates(published()), (NO_FIGHT_ID, lambda: rates(view, named_only=True)))
        if got["history"] is None:
            p.t.unjudged["no deck history in the published run, so the page draws none (run)"] += 1
        else:
            p.history(ts, "", view, published, got["history"])
        for slot, seat_got in got["seats"].items():
            slot = int(slot)
            seat_pub = pub["partySeats"][slot]
            floors = seat_pub.get("timeline") or []
            run = player.runs.get(ts)
            p.history(ts, f"seat {slot} ",
                      file_view(player.docs[ts], slot, floors, run and run.shop_splits(slot)),
                      lambda: pub_view(seat_pub, pub.get("build")), seat_got, teammate=True)
    averages(p, views, runs, reply["average"])
    return p.t.value()


def averages(p, views, runs, got):
    def add(of):
        sums, counts, who = Counter(), Counter(), {}
        for pub in runs:
            if pub.get("mode") in APART_MODES:
                continue
            for f in of(pub)["floors"]:
                enc = f["enc"]
                if enc and (f["map"] in ("elite", "boss") or f["type"] not in ("elite", "boss")):
                    sums[enc] += f["dmg"]
                    counts[enc] += 1
                    who.setdefault(enc, []).append((pub["ts"], f["dmg"]))
        return {e: sums[e] / counts[e] for e in sums}, who

    want, mine = add(lambda pub: views[pub["ts"]])
    if got == want:
        p.t.n += len(want)
        return
    published, theirs = add(pub_view)
    for enc in sorted(set(want) | set(got)):
        p.t.n += 1
        if got.get(enc) == want.get(enc):
            continue
        differing = {ts for ts, _ in set(mine.get(enc, [])) ^ set(theirs.get(enc, []))}
        if got.get(enc) == published.get(enc) and differing and all(p.reported(ts, "average damage")
                                                                    for ts in differing):
            p.t.unjudged["average damage over a run whose published damage another rule reports (encounter)"] += 1
        else:
            p.t.bad.append((f"{p.player.slug}: average damage in {enc}", got.get(enc), want.get(enc)))


RULES = [Rule("page_run", "Run page header, floor chart lines and drag panel sums",
              "run files, floor by floor, with rarity and type from the game data", partial=run_partial,
              finish=page.finish,
              faults=tuple((why, lambda run, field, published, expected, mark=mark: mark in field)
                           for mark, why in MARKED.items()),
              needs=(*page.PAGE_FILES, "tools/game_data_resolver.py", "tools/game_builds.py"), least=567_000, relies=("game_values",))]
