"""Whether each card and relic left on a shop shelf could be afforded, from the whole visit. Stdlib only;
run.py and the ingest Lambda import it, for visits the bounds in run.py leave unsettled.

The run file gives the gold a visit ended on, gained and spent, and what was bought, with no order across
cards, relics, potions and the card removal. The prices follow from the replayed shop stream (shop_prices_seed.py),
The Courier's restocks included, so this tries every order, and every slot a purchase could have come from,
and keeps the histories in which each purchase was affordable and the gold comes out as recorded
(Entities/Merchant/MerchantEntry.cs). An item is affordable when the player held its price at some moment
between purchases while it was on the shelf in every such history, not affordable when in none, else undecided. A visit that
cannot be told gives a reason and no verdicts.

A run from a mod that logged its shops needs none of that: logged_visits reads the shelf, the shown prices and
the gold from "slay_my_stats_mod"."shops", keeps a visit only where the log agrees with itself and with the run
file, and the replay is the fallback for the rest.

The gold rules: Membership Card halves what follows its purchase, Maw Bank pays on walking in, Lucky Fysh
pays per card added to the deck, a Foul Potion thrown at the merchant pays at any moment, and Bowler Hat and
Ectoplasm change every gain (Commands/PlayerCmd.cs, Models/Relics, Models/Potions/FoulPotion.cs). The card
removal costs 75 plus 25 per removal bought, 100 plus 50 from the Inflation ascension level
(Entities/Merchant/MerchantCardRemovalEntry.cs; before v0.102.0 the level did not raise it, fitted to gold paid).
"""
import re
from collections import Counter, namedtuple
from itertools import accumulate

import shop_prices_seed as sps

MAX_WORK = 200_000         # sets of affordable items the search of one visit may follow, over every order it tries
MAX_RUN_WORK = 600_000     # and of all the visits of one run together, so no run can outlast the Lambda
# The same limit with The Courier, where what is left may be a restock that came after a purchase: a walk past
# it gives no verdict.
MAX_RESTOCK_WORK = 100_000
MAX_PURCHASES = 100        # far past what a visit can buy
INFLATION_ASCENSION = 6    # AscensionLevel.Inflation
INFLATION_FROM = (0, 102, 0)
BOWLER = "RELIC.BOWLER_HAT"
ECTOPLASM = "RELIC.ECTOPLASM"
LUCKY_FYSH = "RELIC.LUCKY_FYSH"
ORRERY = "RELIC.ORRERY"
MAW_GOLD, FYSH_GOLD, FOUL_GOLD = 12, 15, 100
POTION_BASES = {"Rare": 100, "Uncommon": 75, "Common": 50}
# Where each potion slot's rarity and price are drawn in the shop's own draws: (before, from the newest era).
POTION_DRAWS = (((19, 25), (21, 26), (23, 27)), ((5, 11), (7, 12), (9, 13)))
# The price draw of a restocked card, counted from the restock's first: (class, colourless).
CARD_RESTOCK_PRICE = ((1, 1), (3, 2))
ORIGINAL, EMPTY = -1, -2   # a slot's content: what the shop opened with, or nothing; else its restock's first draw


class Refused(Exception):
    """This visit cannot be told; the message says why."""


def _count(ps, key) -> list:
    v = ps.get(key)
    return v if isinstance(v, list) else []


def _number(ps, key) -> int:
    v = ps.get(key)
    return v if type(v) is int else 0


def _potion_rarity(u: float) -> str:
    u = sps._f32(u)
    return "Rare" if u <= sps._f32(0.1) else "Uncommon" if u <= sps._f32(0.35) else "Common"


def _scaled(base: int, roll: float) -> int:
    """A card or potion list price times its 0.95 to 1.05 roll."""
    return int(round(sps._f32(base * sps._f32(roll * sps._CARD_SPAN + sps._CARD_LOW))))


def _gain(amount: int, held) -> int:
    """What the game adds for a gain (ModifyGoldGained, then truncated)."""
    if ECTOPLASM in held:
        return 0
    return amount * 5 // 4 if BOWLER in held else amount


class _Visit:
    def __init__(self, ps, held, got, split, version, ascension, rolls, removals, card_info, relic_rarity,
                 maw, hoarder, gold_before):
        self.ps, self.version, self.rolls = ps, version, rolls
        era = sps.era_of(version)
        if not rolls or not era:
            raise Refused("no replay of the shop's prices")
        self.new = version >= sps.ROLLED_RARITIES_FROM
        self.draws, self.first = era[3], era[4]
        self.courier = sps.COURIER in held
        self.held_half = sps.MEMBERSHIP in held
        if sps.PARASOL in held:
            raise Refused("Lord's Parasol")
        if sps.COURIER in got:
            raise Refused("The Courier obtained in the shop")
        if self.courier and hoarder:
            raise Refused("Hoarder with The Courier")

        # ---- gold
        have = ps.get("current_gold")
        if type(have) is not int:
            raise Refused("no gold on record")
        gained, spent = _number(ps, "gold_gained"), _number(ps, "gold_spent")
        if _number(ps, "gold_lost") or _number(ps, "gold_stolen"):
            raise Refused("gold was lost in the shop")
        self.end = have
        self.start = have + spent - gained
        self.spent = spent
        if gold_before is not None and gold_before != self.start:
            raise Refused("the gold on record does not add up")

        # ---- purchases, each kind in the file's order
        if any(v.void == "price_unknown" for v in split["left"]):
            raise Refused("which cards were bought is not settled")
        self.left = [v.card for v in split["left"]]
        self.cards = list(split["bought"])
        self.card_info = {}
        for c in self.left + self.cards:
            info = card_info(c)
            if not sps.card_slots(info):
                raise Refused("a card with no known shop rarity")
            self.card_info[c] = info
        self.relics = [r for r in _count(ps, "bought_relics") if isinstance(r, str)]
        self.rows = sps.relic_rows(ps)
        if any(r not in self.relics for r in got):
            raise Refused("a relic obtained in the shop is not listed as bought")
        self.shelf = [i for i, r in enumerate(self.rows) if not r.get("was_picked")]
        self.rarity = {}
        for r in self.relics + [self.rows[i]["choice"] for i in self.shelf]:
            self.rarity[r] = relic_rarity(r)
        if any(self.rarity[r] is None for r in self.relics):
            raise Refused("a bought relic with no known rarity")
        if self.courier and len(self.shelf) != 3:
            raise Refused("the relic shelf is not three relics")
        self.potions = len(_count(ps, "bought_potions"))
        self.removal = len(_count(ps, "cards_removed"))
        if self.removal > 1:
            raise Refused("more than one card removed")
        if self.courier and self.left and len(self.left) != sps.SHELF:
            raise Refused("the card shelf is not seven cards")
        dear = ascension >= INFLATION_ASCENSION and version >= INFLATION_FROM
        self.removal_cost = (100 if dear else 75) + (50 if dear else 25) * removals

        # ---- gains
        self.entry = _gain(MAW_GOLD, held) if maw else 0
        each = 1 + (sps.BING_BONG in held) + (2 if hoarder else 0)
        self.fysh_card, self.fysh_relic = 0, {}
        fysh = 0
        if LUCKY_FYSH in held:
            added = len(sps._card_ids(ps.get("cards_gained")))
            extra = added - each * len(self.cards)
            givers = [r for r in self.relics if r in (sps.DOLLY, ORRERY)]
            if sps.BING_BONG in got or extra < 0 or (extra and len(givers) != 1):
                raise Refused("which purchase added a card Lucky Fysh paid for is not on record")
            pay = _gain(FYSH_GOLD, held)
            self.fysh_card = pay * each
            if extra:
                self.fysh_relic = {givers[0]: pay * extra}
            fysh = pay * added
        free = gained - self.entry - fysh
        self.foul = _gain(FOUL_GOLD, held)
        if free < 0 or (free and (not self.foul or free % self.foul)):
            raise Refused("a gold gain nothing explains")
        self.chunks = free // self.foul if free else 0

        if len(self.cards) + len(self.relics) + self.potions + self.removal + self.chunks > MAX_PURCHASES:
            raise Refused("too many histories to try")
        self.work, self.allowed = 0, MAX_WORK
        need = self.draws
        if self.courier:
            new = self.new
            need += (len(self.relics) * sps.RESTOCK_RELIC[new] + self.potions * sps.RESTOCK_POTION[new]
                     + sum(self.card_draws(c) for c in self.cards))
        if need > len(rolls):
            raise Refused("the restock draws were not replayed")

    def card_draws(self, card) -> int:
        colourless = self.card_info[card][1] == sps.COLOURLESS
        return (sps.RESTOCK_COLOURLESS if colourless else sps.RESTOCK_CARD)[self.new]

    # ---- prices before discounts

    def card_cost(self, card, slot, content) -> int:
        rarity, kind = self.card_info[card]
        base = sps.card_base(rarity, kind)
        if content == ORIGINAL:
            return sps.card_price(base, self.rolls, slot, self.version)
        return _scaled(base, self.rolls[content + CARD_RESTOCK_PRICE[self.new][kind == sps.COLOURLESS]])

    def relic_cost(self, relic, slot, content) -> int:
        bases = sps.OLD_BASES if self.version < sps.CHEAPER_FROM else sps.BASES
        at = self.first + slot if content == ORIGINAL else content + self.new
        return sps.price(bases[self.rarity[relic]], self.rolls[at])

    def relic_holds(self, relic, slot, content, fallen) -> bool:
        """Whether that slot, holding that draw, can have held this relic."""
        rarity = self.rarity[relic]
        if content == ORIGINAL and slot == 2:
            want = "Shop"
        elif not self.new:
            return rarity != "Shop"
        else:
            want = sps.rarity_roll(self.rolls[slot if content == ORIGINAL else content])
        return rarity == want or (fallen and sps.FALL_THROUGH.index(rarity) > sps.FALL_THROUGH.index(want))

    def potion(self, slot, content) -> int:
        rarity_at, price_at = (POTION_DRAWS[self.new][slot] if content == ORIGINAL
                               else (content, content + 2))
        return _scaled(POTION_BASES[_potion_rarity(self.rolls[rarity_at])], self.rolls[price_at])

    # ---- the search

    def arrangements(self, fallen):
        """(slot of each card left, slot of each bought card, slot of each relic row). None where The
        Courier leaves a purchase's slot open: a restocked shelf keeps all its slots."""
        if self.courier:
            yield tuple(range(len(self.left))), None, {row: s for s, row in enumerate(self.shelf)}
            return
        if self.left:
            if len(self.left) + len(self.cards) != sps.SHELF:
                raise Refused("the cards bought and left are not seven")
            cards = sps._arrangements(self.left, self.cards, self.card_info.get)
        elif self.cards:
            raise Refused("no card shelf on record")
        else:
            cards = [((), ())]
        if len(self.rows) != 3:
            raise Refused("the relic shelf is not three relics")
        picked = [bool(r.get("was_picked")) for r in self.rows]
        if sorted(r["choice"] for r, p in zip(self.rows, picked) if p) != sorted(self.relics):
            raise Refused("the relics bought are not the ones picked")
        rarities = [self.rarity[r["choice"]] for r in self.rows]
        if not all(rarities):
            raise Refused("a relic with no known rarity")
        rolled = [sps.rarity_roll(u) for u in self.rolls[:2]] if self.new else None
        relics = sps.arrangements(rarities, picked, rolled)
        for left, bought in cards:
            for slots in relics:
                yield left, bought, dict(enumerate(slots))

    def histories(self, left_slots, bought_slots, relic_slots, fallen):
        """The sets of items that could be afforded, one per consistent history. Items are the cards left,
        then the relic rows left, as bits."""
        n_cards, shelf = len(self.left), self.shelf
        relic_item = {relic_slots[row]: (n_cards + k, self.rows[row]["choice"]) for k, row in enumerate(shelf)
                      if self.rarity[self.rows[row]["choice"]] is not None}
        card_item = {slot: (j, self.left[j]) for j, slot in enumerate(left_slots)}
        where = {}    # without The Courier, the slot each bought relic came from
        if not self.courier:
            picked = [i for i, r in enumerate(self.rows) if r.get("was_picked")]
            for k, relic in enumerate(self.relics):
                row = next(i for i in picked if self.rows[i]["choice"] == relic and i not in where.values())
                where[k] = row
            where = {k: relic_slots[row] for k, row in where.items()}
        membership = next((k + 1 for k, r in enumerate(self.relics) if r == sps.MEMBERSHIP), None)

        def discount(ir):
            half = self.held_half or (membership is not None and ir >= membership)
            return (0.5 if half else 1.0) * (0.8 if self.courier else 1.0)

        def affordable(cards, relics, gold, off, mask):
            for slot, (bit, card) in card_item.items():
                if gold >= int(self.card_cost(card, slot, cards[slot]) * off + 1e-9):
                    mask |= 1 << bit
            for slot, (bit, relic) in relic_item.items():
                if gold >= int(self.relic_cost(relic, slot, relics[slot]) * off + 1e-9):
                    mask |= 1 << bit
            return mask

        cards0 = tuple(ORIGINAL for _ in range(sps.SHELF))
        three = (ORIGINAL,) * 3
        gold0 = self.start + self.entry
        state = (0, 0, 0, 0, 0, cards0, three, three, gold0)
        card_at = list(accumulate((self.card_draws(c) for c in self.cards), initial=0)) if self.courier else []
        level = {state: {affordable(cards0, three, gold0, discount(0), 0)}}
        total = len(self.cards) + len(self.relics) + self.potions + self.removal + self.chunks
        for _ in range(total):
            after: dict = {}

            def step(ic, ir, ip, rm, g, cards, relics, potions, gold, masks, cleared):
                paid = (self.start + self.entry + self.foul * g + self.fysh_card * ic
                        + sum(self.fysh_relic.get(r, 0) for r in self.relics[:ir]) - gold)
                if paid > self.spent:
                    return
                off = discount(ir)
                key = (ic, ir, ip, rm, g, cards, relics, potions, gold)
                found = after.setdefault(key, set())
                self.work += len(masks)
                if self.work > self.allowed:
                    raise Refused("too many histories to try")
                for mask in masks:
                    found.add(affordable(cards, relics, gold, off, mask & ~cleared))

            for (ic, ir, ip, rm, g, cards, relics, potions, gold), masks in level.items():
                off = discount(ir)
                at = self.draws    # where the next restock starts
                if self.courier:
                    at += ir * sps.RESTOCK_RELIC[self.new] + ip * sps.RESTOCK_POTION[self.new] + card_at[ic]
                content = at if self.courier else EMPTY
                if g < self.chunks:
                    step(ic, ir, ip, rm, g + 1, cards, relics, potions, gold + self.foul, masks, 0)
                if rm < self.removal:
                    cost = int(self.removal_cost * off + 1e-9)
                    if gold >= cost:
                        step(ic, ir, ip, 1, g, cards, relics, potions, gold - cost, masks, 0)
                if ic < len(self.cards):
                    card = self.cards[ic]
                    open_slots = sps.card_slots(self.card_info[card]) if bought_slots is None else (bought_slots[ic],)
                    for s in open_slots:
                        cost = int(self.card_cost(card, s, cards[s]) * off + 1e-9)
                        if gold >= cost:
                            cleared = 1 << card_item[s][0] if s in card_item else 0
                            step(ic + 1, ir, ip, rm, g, cards[:s] + (content,) + cards[s + 1:], relics, potions,
                                 gold - cost + self.fysh_card, masks, cleared)
                if ir < len(self.relics):
                    relic = self.relics[ir]
                    for s in range(3) if self.courier else (where[ir],):
                        if self.courier and not self.relic_holds(relic, s, relics[s], fallen):
                            continue
                        cost = int(self.relic_cost(relic, s, relics[s]) * off + 1e-9)
                        if gold >= cost:
                            cleared = 1 << relic_item[s][0] if s in relic_item else 0
                            gain = self.fysh_relic.get(relic, 0)
                            step(ic, ir + 1, ip, rm, g, cards, relics[:s] + (content,) + relics[s + 1:], potions,
                                 gold - cost + gain, masks, cleared)
                if ip < self.potions:
                    for s in range(3):
                        if potions[s] == EMPTY:
                            continue
                        cost = int(self.potion(s, potions[s]) * off + 1e-9)
                        if gold >= cost:
                            step(ic, ir, ip + 1, rm, g, cards, relics, potions[:s] + (content,) + potions[s + 1:],
                                 gold - cost, masks, 0)
            level = after
            if not level:
                return
        for (ic, ir, ip, rm, g, cards, relics, potions, gold), masks in level.items():
            if gold != self.end:
                continue
            if self.courier and not all(self.relic_holds(relic, s, relics[s], fallen)
                                        for s, (_, relic) in relic_item.items()):
                continue
            yield from masks

    def solve(self):
        # A relic from a rarity past the rolled one only when nothing else fits: that pool ran out.
        for fallen in (False, True) if self.courier else (False,):
            masks = set()
            for arrangement in self.arrangements(fallen):
                masks.update(self.histories(*arrangement, fallen))
            if masks:
                return masks
        raise Refused("no order of the purchases gives the gold on record")


def solve(ps, *, held, got, split, version, ascension, rolls, removals, card_info, relic_rarity, maw, hoarder,
          gold_before=None, budget=None):
    """(cards, relics, why) of one shop visit. cards has one entry per split["left"], relics one per unbought
    relic row by its index among shop_prices_seed.relic_rows(ps). An entry is None (affordable), "gold" (not)
    or "price_unknown". why is None, or the reason nothing could be told (cards and relics are then empty).

    ps is the player's stats at the shop, held the relics held on entering, got those obtained there, split
    shop_prices_seed.card_shelf's result, rolls the visit's draws from walk_shops, removals the card removals
    bought at earlier shops, maw whether Maw Bank paid on walking in. budget is a one-item list holding the
    work left for the run's visits, which this one takes its own from."""
    try:
        visit = _Visit(ps, held, got, split, version, ascension, rolls, removals, card_info, relic_rarity, maw,
                       hoarder, gold_before)
        if budget is not None:
            visit.allowed = min(MAX_WORK, budget[0])
        if visit.courier:
            visit.allowed = min(visit.allowed, MAX_RESTOCK_WORK)
        try:
            masks = visit.solve()
        finally:
            if budget is not None:
                budget[0] = max(budget[0] - visit.work, 0)
    except Refused as e:
        return [], {}, str(e)

    def verdict(bit):
        seen = {bool(m >> bit & 1) for m in masks}
        return None if seen == {True} else "gold" if seen == {False} else "price_unknown"

    n = len(visit.left)
    relics = {row: verdict(n + k) for k, row in enumerate(visit.shelf)
              if visit.rarity[visit.rows[row]["choice"]] is not None}
    return [verdict(j) for j in range(n)], relics, None


# ---- the mod's shop log

# Far past the mod's own limits (100 entries a run, 40 buys and 40 moves an entry) and a shelf of 14 places.
LOG_ENTRIES, LOG_ROWS, LOG_GOLD = 100, 40, 10 ** 9
_LOG_ID = re.compile(r'(?:CARD|RELIC|POTION|BLITZ)\.[^"\\]{1,80}|CARD_REMOVAL')
# One visit as the log tells it: the cards, relics and potions bought (in order), those still on the shelf at the
# end, and how many of each id still there the player held the price of at some moment it was on the shelf.
Logged = namedtuple("Logged", "cards relics potions cards_left relics_left potions_left affordable")


def _amount(value) -> int:
    if type(value) is not int or not 0 <= value <= LOG_GOLD:
        raise Refused("not an amount")
    return value


def _rows(value) -> list:
    if not isinstance(value, list) or len(value) > LOG_ROWS:
        raise Refused("not a list of a shop's size")
    return value


def _offer(row) -> tuple:
    """(slot, (id, price)) of one shelf row [slot, id, price, on sale]."""
    if not isinstance(row, list) or len(row) not in (3, 4):
        raise Refused("not a shelf row")
    slot, item, price = row[:3]
    if not isinstance(item, str) or not _LOG_ID.fullmatch(item):
        raise Refused("not an item")
    return _amount(slot), (item, _amount(price))


def _drops(path) -> int:
    return sum(max(a - b, 0) for a, b in zip(path, path[1:]))


def _follow(entry) -> tuple:
    """(arrival gold, final gold, [(id, price)] bought, final shelf {slot: (id, price)}, gold that went down other
    than by paying a price, Counter of the ids on the final shelf the player held the price of) of one entry,
    followed purchase by purchase. Refused where the gold or the shelf chain does not add up.

    Affordability belongs to what a slot holds: a slot bought from, emptied or given another item starts over,
    a new price on the same unsold item does not. A price counts as held only between purchases: no second
    one can start while one is processing (MerchantInventory.TryBeginPurchase), so gold held part way through
    one (MerchantCardEntry.cs adds the card before it takes the price) buys nothing."""
    if entry.get("gap"):
        raise Refused("the log has a gap")
    shelf = dict(_offer(row) for row in _rows(entry.get("shelf")))
    moves = []
    for move in _rows(entry.get("moves", [])):
        if not isinstance(move, list) or len(move) != 2:
            raise Refused("not a gold move")
        moves.append((_amount(move[0]), _amount(move[1])))
    buys = _rows(entry.get("buys"))
    if any(k > len(buys) for k, _ in moves) or [k for k, _ in moves] != sorted(k for k, _ in moves):
        raise Refused("gold moves out of order")
    arrival = gold = _amount(entry.get("gold"))
    bought, can, fell = [], set(), 0    # can: the slots whose item the player has held the price of

    def holding(most):
        can.update(slot for slot, (_, price) in shelf.items() if most >= price)

    for done in range(len(buys) + 1):
        path = [gold] + [held for k, held in moves if k == done]
        fell += _drops(path)
        holding(max(path))
        gold = path[-1]
        if done == len(buys):
            break
        buy = buys[done]
        if not isinstance(buy, dict):
            raise Refused("not a purchase")
        slot, item, price = _amount(buy.get("slot")), buy.get("id"), _amount(buy.get("price"))
        offered = shelf.get(slot)
        if offered is None or offered[0] != item or price not in (0, offered[1]):
            raise Refused("a purchase the shelf does not hold")
        during = [_amount(x) for x in _rows(buy.get("during", []))]
        if _amount(buy.get("gold")) != gold or _amount(buy.get("after")) != (during[-1] if during else gold) - price:
            raise Refused("the gold does not add up")
        fell += _drops([gold] + during)
        gold = buy["after"]
        bought.append((item, price))
        can.discard(slot)
        for row in _rows(buy.get("set", [])):
            place, offer = _offer(row)
            if place not in shelf or shelf[place][0] != offer[0]:
                can.discard(place)
            shelf[place] = offer
        for place in _rows(buy.get("gone", [])):
            shelf.pop(_amount(place), None)
            can.discard(place)
    return arrival, gold, bought, shelf, fell, Counter(shelf[slot][0] for slot in can if slot in shelf)


def _strings(value) -> Counter:
    return Counter(x for x in value if isinstance(x, str)) if isinstance(value, list) else Counter()


def _kind(ids, prefix) -> list:
    return [x for x in ids if x.startswith(prefix)]


def _agreed(entry, ps, solo: bool) -> Logged:
    """The entry as a Logged visit, checked against ps, the player's stats on that floor of the run file."""
    arrival, final, bought, shelf, fell, affordable = _follow(entry)

    def number(key):
        value = ps.get(key, 0)
        if type(value) is not int:
            raise Refused("no gold on record")
        return value

    have, gained = number("current_gold"), number("gold_gained")
    spent = number("gold_spent")
    out = spent + number("gold_lost") + number("gold_stolen")    # some co-op saves book a purchase as lost
    start = have + out - gained
    if "current_gold" not in ps or final != have or not start <= arrival <= start + gained:
        raise Refused("the gold differs from the run file")
    paid = sum(price for _, price in bought)
    if not spent <= paid <= out:
        raise Refused("the prices paid differ from the run file")
    # With the final gold and the arrival bounded above, this also keeps every rise within the run file's gains.
    if fell > out - paid:
        raise Refused("gold moved in a way the run file does not show")

    ids = [item for item, _ in bought]
    cards, relics, potions = _kind(ids, "CARD."), _kind(ids, "RELIC."), _kind(ids, "POTION.")
    removals = ids.count("CARD_REMOVAL")
    if removals > 1 or (removals and not ps.get("cards_removed")):
        raise Refused("a card removal the run file does not have")
    rows = sps.relic_rows(ps)
    choices = [c for c in sps._dicts(ps.get("potion_choices")) if isinstance(c.get("choice"), str) and c["choice"]]
    if (Counter(cards) - Counter(sps._card_ids(ps.get("cards_gained")))
            or Counter(relics) - Counter(r["choice"] for r in rows if r.get("was_picked"))
            or Counter(potions) - Counter(c["choice"] for c in choices if c.get("was_picked"))):
        raise Refused("a purchase the run file does not show")
    listed_relics, listed_potions = _strings(ps.get("bought_relics")), _strings(ps.get("bought_potions"))
    if (listed_relics - Counter(relics) or listed_potions - Counter(potions)
            or _strings(ps.get("bought_colorless")) - Counter(cards)
            or (solo and (Counter(relics) - listed_relics or Counter(potions) - listed_potions))):
        raise Refused("the purchase lists differ")

    left = [item for item, _ in shelf.values()]
    cards_left, relics_left, potions_left = _kind(left, "CARD."), _kind(left, "RELIC."), _kind(left, "POTION.")
    offered = [(c["card"]["id"], bool(c.get("was_picked"))) for c in sps._dicts(ps.get("card_choices"))
               if isinstance(c.get("card"), dict) and isinstance(c["card"].get("id"), str) and c["card"]["id"]]
    unpicked_relics = Counter(r["choice"] for r in rows if not r.get("was_picked"))
    unpicked_potions = Counter(c["choice"] for c in choices if not c.get("was_picked"))
    tail = offered[len(offered) - len(cards_left):] if len(cards_left) <= len(offered) else []
    # The run file records the shelf on leaving the room, after any reward screen's rows.
    if (len(tail) != len(cards_left) or any(picked for _, picked in tail)
            or Counter(card for card, _ in tail) != Counter(cards_left)
            or unpicked_relics != Counter(relics_left) or Counter(potions_left) - unpicked_potions):
        raise Refused("the shelf left differs from the run file")
    return Logged(cards, relics, potions, [card for card, _ in tail], relics_left, potions_left, affordable)


def logged_visits(data: dict, seat: int) -> tuple:
    """({node index: Logged}, refused) for the player at seat: the shop visits the mod's log settles, and why
    each of the others it holds an entry for is not used (a list of reasons; the replay covers those). Both are
    empty for a run without the log or a Blitz run, whose shop sells no shelf. A Fake Merchant entry and a
    Lord's Parasol shop are left out without a reason: the run file alone decides them."""
    mod = data.get("slay_my_stats_mod")
    entries = mod.get("shops") if isinstance(mod, dict) else None
    players = data.get("players")
    if (not isinstance(entries, list) or data.get("game_mode") == "blitz"
            or not isinstance(players, list) or not 0 <= seat < len(players)):
        return {}, []
    nodes = sps._nodes(data)
    mine = [e for e in entries[:LOG_ENTRIES]
            if isinstance(e, dict) and type(e.get("seat")) is int and e["seat"] == seat
            and type(e.get("floor")) is int]
    floors = Counter(e["floor"] for e in mine)
    held_at, held = [], set()
    for node in nodes:
        held_at.append(set(held))
        stats = node.get("player_stats") if isinstance(node, dict) else None
        ps = stats[seat] if isinstance(stats, list) and seat < len(stats) and isinstance(stats[seat], dict) else {}
        held.update(r["choice"] for r in sps.relic_rows(ps) if r.get("was_picked"))
        removed = ps.get("relics_removed")
        if isinstance(removed, list):
            held.difference_update(r for r in removed if isinstance(r, str))
    visits, refused, seen = {}, [], set()
    for entry in mine:
        index = entry["floor"] - 1
        if index in seen:
            continue
        seen.add(index)
        node = nodes[index] if 0 <= index < len(nodes) and isinstance(nodes[index], dict) else {}
        if "EVENT.FAKE_MERCHANT" in sps._room_values(node, "model_id"):
            continue
        stats = node.get("player_stats")
        try:
            if floors[entry["floor"]] > 1:
                raise Refused("two entries for one floor")
            if node.get("map_point_type") != "shop" and "shop" not in sps._room_values(node, "room_type"):
                raise Refused("the floor is not a shop")
            if not (isinstance(stats, list) and seat < len(stats) and isinstance(stats[seat], dict)):
                raise Refused("the run file has no record of the player there")
            if sps.PARASOL in held_at[index]:
                continue
            visits[index] = _agreed(entry, stats[seat], len(players) == 1)
        except Refused as e:
            refused.append(str(e))
        except (TypeError, ValueError, KeyError, AttributeError):    # a run file of another shape
            refused.append("the floor cannot be read")
    return visits, refused


def logged_split(visit, ps, screen=()) -> dict:
    """shop_prices_seed.card_shelf's result for a logged visit: the log says what was bought and what was left,
    so each card left carries its verdict (void None, or "gold")."""
    rows = [(c["card"]["id"], bool(c.get("was_picked"))) for c in sps._dicts(ps.get("card_choices"))
            if isinstance(c.get("card"), dict) and isinstance(c["card"].get("id"), str) and c["card"]["id"]]
    gained = sps._card_ids(ps.get("cards_gained"))
    # A purchase booked as gold_lost is also written as a picked row, its shelf copy still listed
    # (shop_prices_seed.lost_gold_buys): the log proves it was bought, so neither is a reward offer.
    buys, listed, lost = [], [], ps.get("gold_lost")
    if type(lost) is int and lost > 0:
        for card in visit.cards:
            if (card, True) not in rows:
                continue
            rows.remove((card, True))
            buys.append(card)
            if (card, False) in rows[:len(rows) - len(visit.cards_left)]:
                rows.remove((card, False))
                listed.append(card)
    can, left = Counter(visit.affordable), []
    for card in visit.cards_left:    # two of one card are alike in the run file: one verdict each
        left.append(sps.Left(card, void=None if can[card] > 0 else "gold"))
        can[card] -= 1
    wanted, kept = Counter(visit.cards), []
    for i, card in enumerate(gained):
        if wanted[card]:
            wanted[card] -= 1
            kept.append(i)
    taken = sps._taken(gained, kept, [c for c, picked in rows if picked] + list(screen))
    return {"listed": listed, "buys": buys,
            "rewards": rows[:len(rows) - len(visit.cards_left)] + [(c, True) for c in screen],
            "left": left,
            "bought": [gained[i] for i in kept],
            "granted": [c for i, c in enumerate(gained) if i not in taken]}
