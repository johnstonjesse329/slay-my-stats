"""What each shop asked for its relics and cards, replayed from the run's seed, and what of a shop visit was
for sale, bought or handed over (card_shelf). Stdlib only; run.py and the ingest Lambda import it.

A shop prices a relic at float32(list price) * float32(roll between 0.85 and 1.15), rounded half to even
(Entities/Merchant/MerchantRelicEntry.cs), then the discount relics apply and the result is truncated
(MerchantEntry.cs, Models/Relics/MembershipCard.cs, TheCourier.cs). The roll comes from the player's own
seeded "shops" stream, and so do the rarities of the first two shelf slots (Factories/RelicFactory.cs; the
third slot is always a Shop relic). Each visited shop takes a fixed number of draws from the stream and the
Fake Merchant event takes 6, so walking a run's shops in order finds every price. While The Courier is held
each purchase is restocked from the same stream (Models/Relics/TheCourier.cs; it is never sold in a shop), so
a visit takes that many more draws, and a relic left on the shelf may be a restock.

A card is priced at its rarity's base (colourless 1.15 times that) times a roll between 0.95 and 1.05, one of
the five class cards at half price (Entities/Merchant/MerchantCardEntry.cs). Its draws are at fixed places in
the shop's own draws, so the same walk finds them. The run file does not say which shop slot a card was in:
card_shelf tries every arrangement that fits the slots' types and rarities.

The generator, the seeding and the draw positions changed between game versions (ERAS). The source shows
the newest one; the older ones were fitted to the gold players paid. tools/check_published.py measures that
match on every build and names this file when a build stops matching or is newer than NEWEST.
"""
import itertools
import re
import struct
from collections import Counter, namedtuple

MASK64 = (1 << 64) - 1
MASK32 = 0xFFFFFFFF

NEWEST = (0, 115)  # the newest game version (major, minor) the eras below are known to cover
# (first version, generator, seeding, draws per shop, position of the three relic price draws), newest first.
ERAS = (
    ((0, 113, 0), "xoshiro", "xxh64", 42, 2),
    ((0, 109, 0), "xoshiro", "xxh64", 28, 16),
    ((0, 107, 1), "xoshiro", "oldhash", 28, 16),
    ((0, 98, 0), "system", "netid", 28, 16),
)
ROLLED_RARITIES_FROM = (0, 113, 0)  # from here draws 0 and 1 are the rarities of slots 1 and 2
BASES = {"Common": 175, "Uncommon": 225, "Rare": 275, "Shop": 200}
OLD_BASES = {"Common": 200, "Uncommon": 250, "Rare": 300, "Shop": 225}  # before v0.100.0
CHEAPER_FROM = (0, 100, 0)
FAKE_BASE = 50          # Models/Events/FakeMerchant.cs relicCost
FAKE_DRAWS = 6
# A relic whose rarity pool is empty comes from the next one (Runs/RelicGrabBag.cs GetAvailableDeque).
FALL_THROUGH = ("Shop", "Common", "Uncommon", "Rare")
MEMBERSHIP = "RELIC.MEMBERSHIP_CARD"
COURIER = "RELIC.THE_COURIER"
PARASOL = "RELIC.LORDS_PARASOL"
BING_BONG = "RELIC.BING_BONG"      # copies every card added to the deck
HOARDER = "MODIFIER.HOARDER"       # adds two copies of every card (Models/Modifiers/Hoarder.cs)
# Shop relics that add cards to the deck when bought; with these the number of cards bought is not on record.
CARD_GIVERS = ("RELIC.DOLLYS_MIRROR", "RELIC.ORRERY")
# Draws to restock one purchase (before and from the newest era): (before, from ROLLED_RARITIES_FROM). A relic
# is a price, plus from then on a rarity; a class card a rarity, a card, an upgrade and a price; a colourless
# card the same without the rarity; a potion a rarity, a potion and a price. Card removal is not restocked.
RESTOCK_RELIC, RESTOCK_CARD, RESTOCK_COLOURLESS, RESTOCK_POTION = (1, 2), (2, 4), (2, 3), (3, 3)
MAX_RESTOCK_DRAWS = 2000   # far past any real visit; a longer purchase list is not replayed
DOLLY = "RELIC.DOLLYS_MIRROR"      # copies one deck card when obtained
# Cards (MerchantInventory.cs): the shelf is seven slots, two Attacks, two Skills, a Power, then an Uncommon and
# a Rare colourless card. MerchantCardEntry.GetCost is the base price.
CARD_BASES = {"Common": 50, "Uncommon": 75, "Rare": 150}
CAULDRON = "RELIC.CAULDRON"        # hands out free potions when obtained
CAULDRON_POTIONS = 5
POTION_BASES = {"Common": 50, "Uncommon": 75, "Rare": 100}    # MerchantPotionEntry.GetCost; any other rarity: 50
COLOURLESS = "Colourless"          # a colourless card's kind, in place of its type
COLOURLESS_FACTOR = 1.15
SHELF = 7
CLASS_SLOTS = {"Attack": (0, 1), "Skill": (2, 3), "Power": (4,)}
COLOURLESS_SLOTS = {"Uncommon": (5,), "Rare": (6,)}
CARD_DRAWS = (17, 21, 25, 29, 33, 36, 39)   # each slot's price draw from the newest era
SALE_DRAW, SALE_PRICE_DRAW = 40, 41         # which class slot is on sale, and that card's price rolled again
# A card left unbought. prices is the set the replay allows, bounds (lowest, highest) without a replay; restock
# means it may have replaced a bought card (The Courier). void is set when no price can judge it.
Left = namedtuple("Left", "card prices bounds restock void", defaults=(None, None, False, None))


def _f32(x: float) -> float:
    return struct.unpack("f", struct.pack("f", x))[0]


_LOW = _f32(0.85)
_HIGH = _f32(1.15)
_SPAN = _f32(_HIGH - _LOW)
_CARD_LOW = _f32(0.95)
_CARD_HIGH = _f32(1.05)
_CARD_SPAN = _f32(_CARD_HIGH - _CARD_LOW)


# ---- hashes (Helpers/StringHelper.cs)

def _rotl(x: int, r: int) -> int:
    return ((x << r) | (x >> (64 - r))) & MASK64


def xxh64(data: bytes, seed: int = 0) -> int:
    p1, p2, p3 = 11400714785074694791, 14029467366897019727, 1609587929392839161
    p4, p5 = 9650029242287828579, 2870177450012600261
    n, i = len(data), 0

    def mix(acc, lane):
        return _rotl((acc + lane * p2) & MASK64, 31) * p1 & MASK64

    def word(at, size):
        return int.from_bytes(data[at:at + size], "little")

    if n >= 32:
        v = [(seed + p1 + p2) & MASK64, (seed + p2) & MASK64, seed, (seed - p1) & MASK64]
        while i + 32 <= n:
            for k in range(4):
                v[k] = mix(v[k], word(i, 8))
                i += 8
        h = (_rotl(v[0], 1) + _rotl(v[1], 7) + _rotl(v[2], 12) + _rotl(v[3], 18)) & MASK64
        for x in v:
            h = ((h ^ mix(0, x)) * p1 + p4) & MASK64
    else:
        h = (seed + p5) & MASK64
    h = (h + n) & MASK64
    while i + 8 <= n:
        h = (_rotl(h ^ mix(0, word(i, 8)), 27) * p1 + p4) & MASK64
        i += 8
    if i + 4 <= n:
        h = (_rotl(h ^ (word(i, 4) * p1 & MASK64), 23) * p2 + p3) & MASK64
        i += 4
    while i < n:
        h = _rotl(h ^ (data[i] * p5 & MASK64), 11) * p1 & MASK64
        i += 1
    h ^= h >> 33
    h = h * p2 & MASK64
    h ^= h >> 29
    h = h * p3 & MASK64
    return h ^ (h >> 32)


def old_hash(text: str) -> int:
    """The game's earlier string hash (GetDeterministicHashCodeOld), as an unsigned 32-bit number."""
    a = b = 352654597
    for i in range(0, len(text), 2):
        a = (((a << 5) + a) & MASK32) ^ ord(text[i])
        if i == len(text) - 1:
            break
        b = (((b << 5) + b) & MASK32) ^ ord(text[i + 1])
    return (a + b * 1566083941) & MASK32


# ---- generators, both yielding NextDouble() values

def xoshiro(seed: int):
    """xoshiro256** seeded through splitmix64 (Random/MegaRandom.cs)."""
    state, x = [], seed & MASK64
    for _ in range(4):
        x = (x + 11400714819323198485) & MASK64
        z = (x ^ (x >> 30)) * 13787848793156543929 & MASK64
        z = (z ^ (z >> 27)) * 10723151780598845931 & MASK64
        state.append(z ^ (z >> 31))
    s0, s1, s2, s3 = state
    while True:
        result = _rotl(s1 * 5 & MASK64, 7) * 9 & MASK64
        t = s1 << 17 & MASK64
        s2 ^= s0
        s3 ^= s1
        s1 ^= s2
        s0 ^= s3
        s2 ^= t
        s3 = _rotl(s3, 45)
        yield (result >> 11) * 1.1102230246251565e-16


def system_random(seed: int):
    """.NET's seeded System.Random(int); seed is taken as a signed 32-bit number."""
    big = 2147483647
    s = seed & MASK32
    s = s - (1 << 32) if s >> 31 else s
    mj = 161803398 - (big if s == -(1 << 31) else abs(s))
    a = [0] * 56
    a[55] = mj
    mk, ii = 1, 0
    for i in range(1, 55):
        ii = (21 * i) % 55
        a[ii] = mk
        mk = mj - mk
        if mk < 0:
            mk += big
        mj = a[ii]
    for _ in range(4):
        for i in range(1, 56):
            v = a[i] - a[1 + (i + 30) % 55]
            v = (v + (1 << 31)) % (1 << 32) - (1 << 31)
            a[i] = v + big if v < 0 else v
    i, j = 0, 21
    while True:
        i = 1 if i + 1 >= 56 else i + 1
        j = 1 if j + 1 >= 56 else j + 1
        v = a[i] - a[j]
        if v == big:
            v -= 1
        if v < 0:
            v += big
        a[i] = v
        yield v * (1 / big)


def version_of(build):
    """(major, minor, patch) of a build id, or None."""
    m = re.match(r"v?(\d+)\.(\d+)(?:\.(\d+))?", build) if isinstance(build, str) else None
    return tuple(int(n or 0) for n in m.groups()) if m else None


def era_of(version):
    """The ERAS row for a version, or None: older than the first, or newer than NEWEST."""
    if not version or version[:2] > NEWEST:
        return None
    return next((e for e in ERAS if version >= e[0]), None)


def shop_stream(era, seed: str, seat: int, net_id):
    """The player's "shops" stream under an era."""
    _, generator, seeding, _, _ = era
    if seeding == "xxh64":
        return xoshiro(xxh64(seed.encode("utf-8", "replace")) + seat + xxh64(b"shops"))
    player = net_id if seeding == "netid" else seat
    value = (old_hash(seed) + player + old_hash("shops")) & MASK32
    return (xoshiro if generator == "xoshiro" else system_random)(value)


# ---- prices

def price(base: int, roll: float, discount: float = 1.0) -> int:
    """What the shop asks: roll is the stream's NextDouble, discount the product of the discount relics."""
    factor = _f32(roll * _SPAN + _LOW)
    return int(round(_f32(base * factor)) * discount + 1e-9)


def bounds(base: int, discount: float = 1.0) -> tuple:
    """(lowest, highest) price a list price can be asked at."""
    return tuple(int(round(_f32(base * edge)) * discount + 1e-9) for edge in (_LOW, _HIGH))


def card_base(rarity: str, kind: str) -> int:
    base = CARD_BASES[rarity]
    return int(round(_f32(base * _f32(COLOURLESS_FACTOR)))) if kind == COLOURLESS else base


def card_price(base: int, rolls, slot: int, version, discount: float = 1.0) -> int:
    """What a shop asked for the card in a slot, from the shop's own rolls."""
    if version >= ROLLED_RARITIES_FROM:
        sale = slot == int(rolls[SALE_DRAW] * 5)
        u = rolls[SALE_PRICE_DRAW] if sale else rolls[CARD_DRAWS[slot]]
    else:    # fitted to gold paid: the sale slot is the first draw and shifts the later slots by one
        on_sale = int(rolls[0] * 5)
        sale, u = slot == on_sale, rolls[2 + 2 * slot + (slot >= on_sale)]
    asked = int(round(_f32(base * _f32(u * _CARD_SPAN + _CARD_LOW))))
    return int((asked // 2 if sale else asked) * discount + 1e-9)


def card_bounds(base: int, discount: float = 1.0, on_sale: bool = False) -> tuple:
    """(lowest, highest) price of a card; on_sale: it could have been the one at half price."""
    low, high = (int(round(_f32(base * edge))) for edge in (_CARD_LOW, _CARD_HIGH))
    return int((low // 2 if on_sale else low) * discount + 1e-9), int(high * discount + 1e-9)


def card_slots(info) -> tuple:
    """The shop slots a card of (rarity, kind) can be in; none for a card a shop does not sell or cannot
    be told about."""
    if not info:
        return ()
    rarity, kind = info
    return COLOURLESS_SLOTS.get(rarity, ()) if kind == COLOURLESS else CLASS_SLOTS.get(kind, ())


def rarity_roll(u: float) -> str:
    u = _f32(u)
    return "Common" if u < 0.5 else "Uncommon" if u < _f32(0.83) else "Rare"


def arrangements(rarities, picked, rolled=None):
    """Every way the three relic rows can sit in the three slots, as a slot per row. The run file lists
    bought relics first, then the unbought ones in shelf order, and the Shop relic is the third slot. With
    rolled (the rarities of slots 1 and 2) each slot must hold its rarity; when nothing fits, the game's
    fall-through from an empty rarity pool is allowed."""
    def fits(fallen):
        def holds(slot, rarity):
            want = "Shop" if slot == 2 else rolled[slot] if rolled else None
            if want is None:
                return rarity != "Shop"
            if rarity == want:
                return True
            return fallen and FALL_THROUGH.index(rarity) > FALL_THROUGH.index(want)

        out = []
        for slots in itertools.permutations(range(3)):
            unbought = [s for s, bought in zip(slots, picked) if not bought]
            if unbought == sorted(unbought) and all(holds(s, r) for s, r in zip(slots, rarities)):
                out.append(slots)
        return out

    return fits(False) or fits(True)


# ---- the walk over a run

def _dicts(value):
    return [v for v in value if isinstance(v, dict)] if isinstance(value, list) else []


def _nodes(data):
    history = data.get("map_point_history")
    return [n for act in history if isinstance(act, list) for n in act] if isinstance(history, list) else []


def _count(ps, key) -> int:
    v = ps.get(key)
    return len(v) if isinstance(v, list) else 0


def restock_draws(ps, version) -> tuple:
    """(relics bought, draws per relic, draws of each other purchase) of a visit with The Courier held."""
    new = version >= ROLLED_RARITIES_FROM
    colourless = _count(ps, "bought_colorless")
    others = ([RESTOCK_CARD[new]] * max(0, _count(ps, "cards_gained") - colourless)
              + [RESTOCK_COLOURLESS[new]] * colourless + [RESTOCK_POTION[new]] * _count(ps, "bought_potions"))
    return _count(ps, "bought_relics"), RESTOCK_RELIC[new], others


def cards_uncounted(ps, held, got) -> bool:
    """Whether cards_gained holds cards a relic added, so the cards bought cannot be counted."""
    return bool(_count(ps, "cards_gained")) and (BING_BONG in held or BING_BONG in got
                                                 or any(r in got for r in CARD_GIVERS))


def courier_draws_unknown(data: dict, ps: dict, held, got):
    """Why a visit with The Courier held took an unknown number of restock draws, or None. data is the run,
    ps the player's stats at the visit, held the relics held on entering and got those obtained there."""
    modifiers = data.get("modifiers")
    if any(m.get("id") == HOARDER for m in _dicts(modifiers)):
        return "the Hoarder modifier adds three cards per purchase"
    listed = ps.get("bought_relics")
    listed = [r for r in listed if isinstance(r, str)] if isinstance(listed, list) else []
    if any(r not in listed for r in got):
        return "a relic obtained in the shop is not listed as bought"
    lost = ps.get("gold_lost")
    if type(lost) in (int, float) and lost > 0:      # how a purchase the lists miss is booked
        return "gold was lost in the shop"
    if _spent(ps) and not any(_count(ps, k) for k in (
            "bought_relics", "bought_potions", "bought_colorless", "cards_gained", "cards_removed")):
        return "gold was spent and nothing says on what"
    return None


def relic_rows(ps) -> list:
    """The relic_choices rows that name a relic. The replay's quotes are indexed by these."""
    return [r for r in _dicts(ps.get("relic_choices")) if isinstance(r.get("choice"), str) and r["choice"]]


def _spent(ps) -> int:
    v = ps.get("gold_spent")
    return v if type(v) is int and v > 0 else 0


def _gameplay_mod(data) -> bool:
    mod = data.get("slay_my_stats_mod")
    mods = mod.get("mods") if isinstance(mod, dict) else None
    return any(m.get("affects_gameplay") is True for m in _dicts(mods))


def _room_values(node, key):
    return [r.get(key) for r in _dicts(node.get("rooms"))] if isinstance(node, dict) else []


def _net_id(player):
    try:
        return int(player["id"])
    except (KeyError, TypeError, ValueError, OverflowError):
        return None


def _exact_id(player, account):
    """The player's Steam ID as the game had it, or None. A multiplayer shop was seeded from it, and an
    upload through the website rounds the 17 digits in the file (it was read as a float64), so only the
    account the run was uploaded by can give it back, and only for that account's own seat."""
    try:
        exact = int(account)
        return exact if float(player["id"]) == float(exact) else None
    except (KeyError, TypeError, ValueError, OverflowError):
        return None


def replay_shops(data: dict, seat: int, rarity_of) -> dict:
    """The relic quotes of walk_shops."""
    return walk_shops(data, seat, rarity_of)[0]


def walk_shops(data: dict, seat: int, rarity_of, account=None) -> tuple:
    """(quotes, rolls) for the player at seat. quotes is {node index: [set of possible prices per relic row]},
    the rows being the node's relic_choices that name a relic. rolls is {node index: the shop's own draws} for
    pricing its cards; a visit with The Courier held keeps them, its first shelf being drawn before any restock,
    followed by its restocks' draws when their number is known.
    A shop that cannot be replayed has no entry. rarity_of(relic) is "Common", "Uncommon", "Rare", "Shop" or None.

    Nothing is replayed for a Blitz run, a run with a gameplay mod, one without a seed, a build outside
    ERAS, a multiplayer run before v0.107.1 without the player's exact Steam ID, or a seed starting with "old":
    the game marks a save it converted in the middle of a run that way (Runs/RunRngSet.cs,
    Saves/Migrations/SerializableRuns/SerializableRunV18ToV19.cs), and which generator drew its shops
    cannot be told."""
    nodes = _nodes(data)
    if not any("shop" in _room_values(n, "room_type") for n in nodes):
        return {}, {}
    version = version_of(data.get("build_id"))
    era = era_of(version)
    seed = data.get("seed")
    players = data.get("players")
    if (not era or not isinstance(seed, str) or not seed or seed.startswith("old") or data.get("game_mode") == "blitz"
            or _gameplay_mod(data) or not isinstance(players, list) or not 0 <= seat < len(players)):
        return {}, {}
    net_id = 0
    if era[2] == "netid":
        net_id = _net_id(players[seat])
        if len(players) > 1:
            net_id = _exact_id(players[seat], account)
        if net_id is None:
            return {}, {}
    stream = shop_stream(era, seed, seat, net_id)
    draws, first = era[3], era[4]
    bases = OLD_BASES if version < CHEAPER_FROM else BASES
    out, own, held = {}, {}, set()
    for index, node in enumerate(nodes):
        stats = node.get("player_stats") if isinstance(node, dict) else None
        ps = stats[seat] if isinstance(stats, list) and seat < len(stats) and isinstance(stats[seat], dict) else {}
        relics = relic_rows(ps)
        got = {r["choice"] for r in relics if r.get("was_picked")}
        if "EVENT.FAKE_MERCHANT" in _room_values(node, "model_id"):
            for _ in range(FAKE_DRAWS):
                next(stream)
        if "shop" in _room_values(node, "room_type"):
            rolls = [next(stream) for _ in range(draws)]
            if COURIER in held:
                own[index] = rolls     # the restocks' draws are added to it below
                if courier_draws_unknown(data, ps, held, got):
                    break   # no quotes here, and how far the stream moved is unknown
                bought, per_relic, others = restock_draws(ps, version)
                extra = bought * per_relic + sum(others)
                if extra > MAX_RESTOCK_DRAWS:
                    break
                rolls += [next(stream) for _ in range(extra)]
                quotes = _courier_quote(relics, rarity_of, rolls, era, bases, version, held, bought, per_relic, others)
                if quotes:
                    out[index] = quotes
                if cards_uncounted(ps, held, got):
                    break   # how far the stream moved is unknown from here on
            elif len(relics) == 3:
                rarities = [rarity_of(r["choice"]) for r in relics]
                if all(rarities):
                    quotes = _quote(ps, relics, rarities, rolls, first, bases, version, held)
                    if quotes == "contradicted":
                        break
                    if quotes:
                        out[index] = quotes
            own.setdefault(index, rolls[:draws])
        held |= got
        removed = ps.get("relics_removed")
        if isinstance(removed, list):
            held.difference_update(r for r in removed if isinstance(r, str))
    return out, own


# ---- what of a shop visit's cards was for sale

def _card_ids(value):
    return [v["id"] for v in _dicts(value) if isinstance(v.get("id"), str) and v["id"]]


def _arrangements(left, bought, card_info):
    """Every way the cards left (which keep their shelf order) and bought can fill the seven slots, as
    (slot per left card, slot per bought card)."""
    wanted = [card_slots(card_info(c)) for c in left]
    options = [card_slots(card_info(c)) for c in bought]
    out = []
    for slots in itertools.combinations(range(SHELF), len(left)):
        if not all(s in w for s, w in zip(slots, wanted)):
            continue
        for rest in itertools.product(*options):
            if len(set(rest)) == len(rest) and not set(rest) & set(slots):
                out.append((slots, rest))
    return out


def lost_gold_buys(ps, held, got, version, card_info, relic_rarity, potion_rarity, screen=()) -> list:
    """The picked card rows of a shop that are proven purchases, or []. A run file written on another
    player's PC books a purchase as a picked row with the gold in gold_lost. Proof: no other card source
    on the floor, and gold_lost covers the lowest price of every card, relic and potion taken (potions are
    free on a floor that got a Cauldron, up to the five it gives and none when potions are listed as bought).
    The caller rules out modded runs and Blitz."""
    picked = [c["card"]["id"] for c in _dicts(ps.get("card_choices"))
              if c.get("was_picked") and isinstance(c.get("card"), dict) and c["card"].get("id")]
    lost = ps.get("gold_lost")
    if not picked or screen or type(lost) not in (int, float) or lost <= 0:
        return []
    all_held = held | got
    if got & set(CARD_GIVERS) or all_held & {PARASOL, BING_BONG}:
        return []
    if Counter(picked) - Counter(_card_ids(ps.get("cards_gained"))):
        return []
    discount = (0.5 if MEMBERSHIP in all_held else 1.0) * (0.8 if COURIER in all_held else 1.0)
    least, saving = 0, 0
    for card in picked:
        info = card_info(card)
        if not card_slots(info):
            return []
        base = card_base(*info)
        full = card_bounds(base, discount)[0]
        least += full
        if info[1] != COLOURLESS:    # one card of a shop is on sale
            saving = max(saving, full - card_bounds(base, discount, True)[0])
    bases = OLD_BASES if version < CHEAPER_FROM else BASES
    for relic in got:
        rarity = relic_rarity(relic)
        if rarity not in bases:
            return []
        least += bounds(bases[rarity], discount)[0]
    potions = [p.get("choice") for p in _dicts(ps.get("potion_choices")) if p.get("was_picked")]
    paid = len(potions)
    if CAULDRON in got:    # Cauldron.cs: it gives five; a potion beyond those, or listed as bought, was paid for
        paid = min(max(paid - CAULDRON_POTIONS, len(ps.get("bought_potions") or [])), paid)
    if paid:
        rarities = [potion_rarity(p) for p in potions]
        if not all(rarities):
            return []
        # MerchantPotionEntry.cs: the price rolls between the same edges as a card's. Which potions were
        # the free ones is not recorded, so the cheapest count as the paid ones
        least += sum(sorted(card_bounds(POTION_BASES.get(r, POTION_BASES["Common"]), discount)[0]
                            for r in rarities)[:paid])
    return picked if lost >= least - saving else []


def card_shelf(ps, held, got, hoarder, version, card_info, rolls=None, relic_paid=None, screen=(),
               buys=()) -> dict:
    """One shop visit's cards, split into
    rewards: [(card, picked)] from reward screens (Orrery and the like), whose picks cost nothing,
    left:    [Left] the cards still on the shelf,
    bought:  [card] one per purchase,
    granted: [card] copies and cards handed over for nothing.
    ps is the player's stats at the node, held the relics held on entering, got those obtained there,
    card_info(card) -> (rarity, kind), () for a game card no shop sells or None for one the game data
    lacks (another mod's), rolls the shop's own draws or None, relic_paid what Dolly's
    Mirror cost here when the replay is sure of it, screen the picks of a choose-a-card screen. A split
    that does not come out one way, or a visit holding a card the data lacks, leaves every unpicked row
    "price_unknown", except those before a pick, which are certainly a reward screen's. When Dolly's Mirror
    was obtained and the split does not come out one way, only the cards bought under every reading (of
    those that fit, or of all of them when none does) are bought; the other originals are granted: gained,
    with nothing claimed about a purchase. The card Dolly's Mirror copied is the one id the gained entries of the
    lowest floor_added_to_deck share (a clone keeps its original's floor), when they share one."""
    rows = [(c["card"]["id"], bool(c.get("was_picked"))) for c in _dicts(ps.get("card_choices"))
            if isinstance(c.get("card"), dict) and isinstance(c["card"].get("id"), str) and c["card"]["id"]]
    gained = _card_ids(ps.get("cards_gained"))
    listed = []      # the shelf copies of proven purchases (buys), which are still listed unpicked
    for card in buys:    # lost_gold_buys: these picked rows are purchases
        rows.remove((card, True))
        if COURIER not in held and (card, False) in rows:
            rows.remove((card, False))
            listed.append(card)
    if PARASOL in held:    # the whole shop was taken for free
        return {"rewards": [], "left": [Left(c, void="gold") for c, p in rows if not p], "bought": [],
                "granted": gained}
    picks = [c for c, p in rows if p] + list(screen)
    tail = next((i for i, (_, p) in enumerate(reversed(rows)) if p), len(rows))
    unpicked = any(not p for _, p in rows)
    courier = COURIER in held
    each = 1 + (BING_BONG in held) + (2 if hoarder else 0)     # cards added per card taken

    def originals(per):
        """The positions in gained of the cards bought, `per` cards having been added for each one taken."""
        total, seen, keep = Counter(gained), Counter(), []
        for i, c in enumerate(gained):
            seen[c] += 1
            if seen[c] <= (total[c] + per - 1) // per:
                keep.append(i)
        for c in picks:
            at = next((i for i in keep if gained[i] == c), None)
            if at is not None:
                keep.remove(at)
        return keep

    readings = []      # (positions in gained of the cards bought, the card Dolly's Mirror copied)
    for per in [each] + ([each + 1] if BING_BONG in got and BING_BONG not in held else []):
        keep = originals(per)
        if DOLLY in got and keep:
            options = [([j for j in keep if j != i], gained[i]) for i in {gained[i]: i for i in keep}.values()]
        else:
            options = [(keep, None)]
        readings += options

    if DOLLY in got:    # a clone keeps its original's floor, which is older than what this visit added
        marks = [(c["floor_added_to_deck"], c["id"]) for c in _dicts(ps.get("cards_gained"))
                 if type(c.get("floor_added_to_deck")) is int and isinstance(c.get("id"), str) and c["id"]]
        lowest = {card for floor, card in marks if floor == min(marks)[0]}
        if len(lowest) == 1:
            readings = [r for r in readings if r[1] in lowest] or readings

    candidates = {}    # one reading for each set of cards bought
    for kept, copy in readings:
        candidates.setdefault(tuple(sorted(gained[i] for i in kept)), (kept, copy))

    lacking = any(card_info(c) is None for c in [c for c, _ in rows] + gained)

    def fit(kept):
        bought = [gained[i] for i in kept]
        if not unpicked:              # no shelf on record: nothing to fit
            return [((), None)]
        if lacking:
            return []
        if courier:                   # restocked after every purchase, so seven cards in slot order
            if tail >= SHELF and all(slot in card_slots(card_info(c))
                                     for slot, (c, _) in enumerate(rows[-SHELF:])):
                return [(tuple(range(SHELF)), None)]
            return []
        length = SHELF - len(bought)
        if not 0 <= length <= tail:
            return []
        return _arrangements([c for c, _ in rows[len(rows) - length:]], bought, card_info)

    discount = (0.5 if MEMBERSHIP in held else 1.0) * (0.8 if courier else 1.0)

    def paid_fits(kept, arranged, paid):
        """The arrangements in which the cards bought cost `paid` together."""
        infos = [card_info(gained[i]) for i in kept]
        return [a for a in arranged if a[1] is not None
                and sum(card_price(card_base(*f), rolls, s, version, discount) for f, s in zip(infos, a[1])) == paid]

    bought_relics = ps.get("bought_relics")
    relics_taken = set(got) | ({r for r in bought_relics if isinstance(r, str)}
                               if isinstance(bought_relics, list) else set())
    lost = ps.get("gold_lost")
    other = bool(_count(ps, "bought_potions") or _count(ps, "cards_removed")
                 or any(p.get("was_picked") for p in _dicts(ps.get("potion_choices")))
                 or (type(lost) in (int, float) and lost > 0))

    fits = [(kept, copy, arranged) for kept, copy in candidates.values() if (arranged := fit(kept))]
    if len(fits) > 1 and rolls and not other and relics_taken == {DOLLY} and relic_paid is not None:
        paid = [(kept, copy, a) for kept, copy, arranged in fits
                if (a := paid_fits(kept, arranged, _spent(ps) - relic_paid))]
        fits = paid or fits
    if len(fits) > 1:      # a card no shop sells cannot have been bought, so it is the likelier copy
        unsold = [f for f in fits if f[1] is not None and not card_info(f[1])]
        fits = unsold if len(unsold) == 1 else fits

    if len(fits) != 1:
        kept = originals(each)
        if DOLLY in got:    # one original is a copy: a purchase is only what every reading says was bought
            possible = [Counter(gained[i] for i in f[0]) for f in fits or candidates.values()]
            sure = possible[0]
            for reading in possible[1:]:
                sure &= reading
            everyone, kept = kept, []
            for i in everyone:
                if sure[gained[i]] > 0:
                    sure[gained[i]] -= 1
                    kept.append(i)
        certain = len(rows) - tail    # the shelf is after the last pick
        return {"listed": listed, "buys": list(buys), "rewards": rows[:certain] + [(c, True) for c in screen],
                "left": [Left(c, void="price_unknown") for c, _ in rows[certain:]],
                "bought": [gained[i] for i in kept],
                "granted": [c for i, c in enumerate(gained) if i not in _taken(gained, kept, picks)]}
    kept, _, arranged = fits[0]
    bought = [gained[i] for i in sorted(kept)]
    length = len(arranged[0][0])
    shelf = [c for c, _ in rows[len(rows) - length:]]
    if rolls and not courier and kept and not other and not relics_taken:
        arranged = paid_fits(kept, arranged, _spent(ps)) or arranged    # the gold paid settles the slots
    left = []
    for j, card in enumerate(shelf):
        info = card_info(card)
        base = card_base(*info)
        on_sale = info[1] != COLOURLESS
        slot = arranged[0][0][j]
        # The Courier: a slot whose kind was bought from may hold the restock. A restock is never on sale,
        # but the card left can also be the original of the other slot of its type, which can be.
        if courier and any(slot in card_slots(card_info(c)) for c in bought):
            left.append(Left(card, bounds=card_bounds(base, discount, on_sale), restock=True))
        elif rolls:
            left.append(Left(card, prices={card_price(base, rolls, a[0][j], version, discount) for a in arranged}))
        else:
            left.append(Left(card, bounds=card_bounds(base, discount, on_sale)))
    taken = _taken(gained, kept, picks)
    return {"listed": listed, "buys": list(buys),
            "rewards": rows[:len(rows) - length] + [(c, True) for c in screen], "left": left, "bought": bought,
            "granted": [c for i, c in enumerate(gained) if i not in taken]}


def _taken(gained, kept, picks) -> set:
    """The positions in gained that a purchase or a pick accounts for."""
    out = set(kept)
    for c in picks:
        at = next((i for i, g in enumerate(gained) if g == c and i not in out), None)
        if at is not None:
            out.add(at)
    return out


def _courier_quote(relics, rarity_of, rolls, era, bases, version, held, bought, per_relic, others):
    """The possible prices per row of a shop visited with The Courier held: each of the three relics left is
    the one its slot started with or a restock of a bought relic, which can start after any number of earlier
    relic restocks and any mix of the visit's other restocks. None for a row nothing fits and for bought
    rows; None for the whole shelf when three priced relics are not left."""
    left = [i for i, r in enumerate(relics) if not r.get("was_picked")]
    rarities = [rarity_of(relics[i]["choice"]) for i in left]
    if len(left) != 3 or not all(rarities):
        return None
    draws, first = era[3], era[4]
    new = version >= ROLLED_RARITIES_FROM
    rolled = [rarity_roll(u) for u in rolls[:2]] if new else None
    discount = (0.5 if MEMBERSHIP in held else 1.0) * 0.8
    mixed = {0}
    for size in others:
        mixed |= {m + size for m in mixed}
    starts = {draws + i * per_relic + m for i in range(bought) for m in mixed}
    out = [None] * len(relics)
    for slot, (row, rarity) in enumerate(zip(left, rarities)):
        found = set()
        if (rarity == "Shop") == (slot == 2) and (not rolled or slot == 2 or rolled[slot] == rarity):
            found.add(price(bases[rarity], rolls[first + slot], discount))
        if rarity != "Shop":     # a restock rolls its rarity the way slots 1 and 2 do
            for s in starts:
                if not new:
                    found.add(price(bases[rarity], rolls[s], discount))
                elif rarity_roll(rolls[s]) == rarity:
                    found.add(price(bases[rarity], rolls[s + 1], discount))
        out[row] = found or None
    return out


def _quote(ps, relics, rarities, rolls, first, bases, version, held):
    """The possible prices per row, None when no arrangement fits the shelf, "contradicted" when the gold
    paid for relics alone fits none of the fitting arrangements."""
    picked = [bool(r.get("was_picked")) for r in relics]
    rolled = [rarity_roll(u) for u in rolls[:2]] if version >= ROLLED_RARITIES_FROM else None
    discount = 0.5 if MEMBERSHIP in held else 1.0
    found = [[price(bases[r], rolls[first + s], discount) for r, s in zip(rarities, slots)]
             for slots in arrangements(rarities, picked, rolled)]
    if not found:
        return None
    bought = ps.get("bought_relics")
    bought = [r for r in bought if isinstance(r, str)] if isinstance(bought, list) else []
    relics_only = (bought and _spent(ps) and MEMBERSHIP not in bought and PARASOL not in held
                   and not any(ps.get(k) for k in ("bought_potions", "bought_colorless", "cards_gained",
                                                   "cards_removed"))
                   and Counter(bought) == Counter(r["choice"] for r, p in zip(relics, picked) if p))
    if relics_only:
        found = [f for f in found if sum(x for x, p in zip(f, picked) if p) == _spent(ps)]
        if not found:
            return "contradicted"
    return [{f[i] for f in found} for i in range(len(relics))]
