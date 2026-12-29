"""The rock paper scissors throws of a run's multiplayer chests, replayed from its seed and set beside the
mod's log. Used by tools/check_published.py, which only counts the result. Stdlib only.

The throws come from the run's own "treasure_room_relics" stream (Runs/RunRngSet.cs; a seed typed with an
"old" prefix hashes the rest the earlier way). Per chest, in run order (game v0.113 and later,
Multiplayer/Game/TreasureRoomRelicSynchronizer.cs): one rarity draw per relic; then, relic by relic in shelf
order, one draw per player still in for every round of a contested one; then one draw for the leftover
shuffle. A chest can be checked only when the log has every treasure floor of the run up to its own, and not
in Blitz. The string hashes and the generator are copied from shop_prices_seed.py (the shop price replay).
"""
import re
from collections import Counter

MASK64 = (1 << 64) - 1
MASK32 = 0xFFFFFFFF
STREAM = "treasure_room_relics"
SINCE = (0, 113)  # the oldest version whose draws this replays
THROWS = "RPS"    # Entities/TreasureRelicPicking/RelicPickingFightMove.cs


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


def stream(seed: str):
    """NextDouble() values of the run's chest stream."""
    base = old_hash(seed[3:]) if seed.startswith("old") else xxh64(seed.encode("utf-8", "replace"))
    return xoshiro(base + xxh64(STREAM.encode()))


def treasure_floors(doc) -> list:
    """The 1-based floors of the run's treasure rooms."""
    history = doc.get("map_point_history") if isinstance(doc, dict) else None
    nodes = [n for act in history or [] if isinstance(act, list) for n in act]
    return [i + 1 for i, n in enumerate(nodes) if isinstance(n, dict) and (
        n.get("map_point_type") == "treasure"
        or any(isinstance(r, dict) and r.get("room_type") == "treasure" for r in n.get("rooms") or []))]


def throws_for(draws, who: int) -> list:
    """One contested relic's rounds, as the game draws them for `who` players."""
    alive, rounds = set(range(who)), []
    while len(alive) > 1:
        shown = "".join(THROWS[int(next(draws) * 3)] if i in alive else "-" for i in range(who))
        rounds.append(shown)
        kinds = {shown[i] for i in alive}
        if len(kinds) == 2:
            a, b = (THROWS.index(t) for t in kinds)
            loser = THROWS[a if (a + 1) % 3 == b else b]  # P beats R, S beats P, R beats S
            alive = {i for i in alive if shown[i] != loser}
    return rounds


def replay(doc, chests) -> Counter:
    """{"matched" | "differs" | "not checkable": logged rolls} of one run file and its kept chests."""
    out = Counter()
    version = re.match(r"v?(\d+)\.(\d+)", str(doc.get("build_id") or ""))
    seed = doc.get("seed")
    logged = {c["floor"]: c for c in chests if not c.get("blitz")}
    floors = []
    if (version and tuple(map(int, version.groups())) >= SINCE and isinstance(seed, str) and seed
            and doc.get("game_mode") != "blitz"):
        floors, draws = treasure_floors(doc), stream(seed)
    done = set()
    for floor in floors:
        chest = logged.get(floor)
        if chest is None:
            break  # how far the stream moved is unknown from here on
        for _ in chest["relics"]:
            next(draws)
        for roll in sorted(chest["rolls"], key=lambda r: r["relic"]):
            out["matched" if throws_for(draws, len(roll["who"])) == roll["rounds"] else "differs"] += 1
        next(draws)
        done.add(floor)
    out["not checkable"] += sum(len(c["rolls"]) for c in chests if c.get("blitz") or c["floor"] not in done)
    return +out
