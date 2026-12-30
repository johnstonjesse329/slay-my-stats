"""Whether each card and relic left on a shop shelf could be afforded, from the whole visit. Stdlib only;
run.py and the ingest Lambda import it, for visits the bounds in run.py leave unsettled.

The run file gives the gold a visit ended on, gained and spent, and what was bought, with no order across
cards, relics, potions and the card removal. The prices follow from the replayed shop stream (shop_prices_seed.py),
The Courier's restocks included, so this tries every order, and every slot a purchase could have come from,
and keeps the histories in which each purchase was affordable and the gold comes out as recorded
(Entities/Merchant/MerchantEntry.cs). An item is affordable when the player held its price at some moment
while it was on the shelf in every such history, not affordable when in none, else undecided. A visit that
cannot be told gives a reason and no verdicts.

The gold rules: Membership Card halves what follows its purchase, Maw Bank pays on walking in, Lucky Fysh
pays per card added to the deck, a Foul Potion thrown at the merchant pays at any moment, and Bowler Hat and
Ectoplasm change every gain (Commands/PlayerCmd.cs, Models/Relics, Models/Potions/FoulPotion.cs). The card
removal costs 75 plus 25 per removal bought, 100 plus 50 from the Inflation ascension level
(Entities/Merchant/MerchantCardRemovalEntry.cs; before v0.102.0 the level did not raise it, fitted to gold paid).
"""
import shop_prices_seed as sps

MAX_STATES = 100_000       # far past a real visit; a longer search is given up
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
        level = {state: {affordable(cards0, three, gold0, discount(0), 0)}}
        total = len(self.cards) + len(self.relics) + self.potions + self.removal + self.chunks
        seen = 1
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
                for mask in masks:
                    found.add(affordable(cards, relics, gold, off, mask & ~cleared))

            for (ic, ir, ip, rm, g, cards, relics, potions, gold), masks in level.items():
                off = discount(ir)
                at = self.draws    # where the next restock starts
                if self.courier:
                    at += (ir * sps.RESTOCK_RELIC[self.new] + ip * sps.RESTOCK_POTION[self.new]
                           + sum(self.card_draws(c) for c in self.cards[:ic]))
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
                            step(ic, ir + 1, ip, rm, g, cards, relics[:s] + (content,) + relics[s + 1:], potions,
                                 gold - cost + self.fysh_relic.get(relic, 0), masks, cleared)
                if ip < self.potions:
                    for s in range(3):
                        if potions[s] == EMPTY:
                            continue
                        cost = int(self.potion(s, potions[s]) * off + 1e-9)
                        if gold >= cost:
                            step(ic, ir, ip + 1, rm, g, cards, relics, potions[:s] + (content,) + potions[s + 1:],
                                 gold - cost, masks, 0)
            level = after
            seen += len(level)
            if seen > MAX_STATES:
                raise Refused("too many histories to try")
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
          gold_before=None):
    """(cards, relics, why) of one shop visit. cards has one entry per split["left"], relics one per unbought
    relic row by its index among shop_prices_seed.relic_rows(ps). An entry is None (affordable), "gold" (not)
    or "price_unknown". why is None, or the reason nothing could be told (cards and relics are then empty).

    ps is the player's stats at the shop, held the relics held on entering, got those obtained there, split
    shop_prices_seed.card_shelf's result, rolls the visit's draws from walk_shops, removals the card removals
    bought at earlier shops, maw whether Maw Bank paid on walking in."""
    try:
        visit = _Visit(ps, held, got, split, version, ascension, rolls, removals, card_info, relic_rarity, maw,
                       hoarder, gold_before)
        masks = visit.solve()
    except Refused as e:
        return [], {}, str(e)

    def verdict(bit):
        seen = {bool(m >> bit & 1) for m in masks}
        return None if seen == {True} else "gold" if seen == {False} else "price_unknown"

    n = len(visit.left)
    relics = {row: verdict(n + k) for k, row in enumerate(visit.shelf)
              if visit.rarity[visit.rows[row]["choice"]] is not None}
    return [verdict(j) for j in range(n)], relics, None
