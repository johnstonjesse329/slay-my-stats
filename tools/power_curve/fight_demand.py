"""fight_demand.json for the site: what winning took on each encounter.

A run file says how long each fight took and how much damage got through. This is the
rest of what the Runs page needs to read that fight: how much HP stood in front of the
deck, and what runs that won did on it, whoever played them: the average turns to kill
and the average damage taken. Each floor reads against its own fight, never an average of
different monsters.

The best and worst quarter of those wins (quickest and lightest, slowest and heaviest) ride
along for the min/max bars on every fight, so the average win has a range to read against.

An act reads the same way: each fight against its own winners, then summed, so an act of
hard monsters isn't behind for being hard. Where it lands is among winning acts: behind
is more damage taken than 3 in 4 of them, ahead less than 3 in 4, or faster than 3 in 4
without taking more than the average win. Damage taken decides alone otherwise, since a
poison deck wins slowly and is fine so long as damage taken holds: speed can lift an act
and never sinks one. The quarters are of winning acts in every tier at once, since each
is already held to its own tier's winners; a tier with few wins couldn't have its own.
A behind act says what was lacking from the same two numbers: damage taken is turns
times damage a turn, so it's damage if the fights ran long and block if too much came in
each turn. A run reads the same way again, its acts summed, against the quarters of
winning runs, so it follows from them, and OP is reading ahead in both of the last two
acts.

Ascension changes the fight itself from 8: Tough Enemies at 8 raises enemy HP, Deadly
Enemies at 9 raises their damage, and Double Boss at 10 adds a second boss fight. So an
encounter has one set of lines for under 8 and one for 8 and up, and a fight reads against
its own tier's wins or not at all. Ascension 0 goes with 1 to 7, none of which touch a
monster. 8, 9 and 10 go together: each alone has too few wins to read against.

Three findings shape the reading, and all are in power_curve_decisions.md:

  * A won fight takes all of the enemies' HP, so HP against damage always keeps up and
    only the turns vary. The pace is winners' average turns.
  * Damage a turn is HP over turns, whole turns on both sides, so the numbers on the page
    divide as they read. The last turn stops at the kill, which makes every fight's rate
    a little low in the same way; that matters to an average of rates, and a fight here
    is read alone.
  * Block a turn is capped by need: players block what is coming, and killing first and
    Weak stop damage too. So block over damage in means nothing, and the page draws
    damage taken against what winners took. All of it counts, whatever its source: a run
    file can't split it. What the floor healed comes off it, since that's block after the
    fact, and it lets one line hold a deck that heals after every fight beside one that
    doesn't.

An estimated number of turns or HP lost scored worse than simply quoting the encounter's
usual, so the page shows a ratio and never a predicted result. Run with --check for the
evidence: what the readings said against who lost, and the acts read on runs held out of
the averages they're read against.

Pool comes from the game data, weighed by what the rooms actually held, which is how
encounters with random line-ups and spawns get a fair figure. Game data and aggregated
from runs: gitignored, built locally, deployed with the site.

Co-op reads the same way, per player. An enemy has HP x players x hp_share, so a player
faces their share of the HP. Its averages come from co-op wins. A run file has no damage
per player, so those take the party to split it evenly.

    python fight_demand.py
    python fight_demand.py --check
"""
import json
import math
import re
import statistics
import sys
from collections import Counter, defaultdict
from functools import lru_cache, reduce
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "fight_demand.json"

# The ascension the enemies start to change at (Tough Enemies); every level from it on does.
TOUGH = 8
# Ways the monsters are tuned, one line per tier (see tier).
TIERS = 2
# Winning fights a tier takes on an encounter before it has a line to read against.
WON_MIN = 3
# The player's own pets, listed in a room's monster_ids beside the enemies. Two of them
# carry a placeholder 9999 HP, which would otherwise read as a wall of HP to get through.
PETS = {"MONSTER.OSTY", "MONSTER.PAELS_LEGION", "MONSTER.BYRDPIP"}
# No HP in the game data: it revives through forms of 100, 200 and 300 (111, 212, 313 on
# Tough Enemies).
PHASES = {"MONSTER.TEST_SUBJECT": (600, 636)}
# A logged fight overrides the game's pool when more than this came off the enemies,
# which is what respawns (Axebots) and spawns look like from outside.
OVER_POOL = 1.25
# Winning co-op fights a tier takes before its line is theirs and not solo's.
COOP_MIN = 5
# Fights an act takes before it gets a reading. One fight against its line isn't an act.
ACT_MIN = 3
# How close to the end of a lost run a fight has to be for --check to count it as part
# of the loss.
SOON = 3
# The acts a run has to read ahead in to be OP, counted from 0: the second and third, the
# ones that sort runs best. Every held-out run under 8 ahead in both won, at the time of
# writing, as did 5 of the 6 at 9 and up.
OP_ACTS = {1, 2}
# The game version a room's monster_ids starts listing enemies that join mid-fight, not just
# the opening line-up. The last run without them is v0.103.3, the first with them v0.106.1.
SPAWNS_LISTED = (0, 106)
TIER_NAMES = ("under 8", "8 and up")
# What the game data gives a pet (see PETS). On anything else, a patch has added one.
PLACEHOLDER_HP = 9999
FUR_COAT = "RELIC.FUR_COAT"


@lru_cache
def monster_data():
    return json.loads((ROOT / "power_data.json").read_text(encoding="utf-8"))["monsters"]


def body_pool(monster):
    """(base, Tough Enemies) HP of one enemy, mid-range. Zero when the game data has
    none: Doormaker, gone from the game after v0.103.2, and anything a patch adds until
    the data is refreshed. Those fights get no reading rather than a guess."""
    if monster in PHASES:
        return PHASES[monster]
    record = monster_data().get(monster) or {}
    lo, hi = record.get("hpMin") or (0, 0), record.get("hpMax") or (0, 0)
    return (lo[0] + hi[0]) / 2, (lo[1] + hi[1]) / 2


def hp_share(act, kind):
    """One player's share of a co-op enemy's HP, over its solo HP. The game gives it
    HP x players x this (MultiplayerScalingModel.GetMultiplayerScaling), so the player
    count cancels. The page's keepShare is this function."""
    if act == 0:
        return 1.1
    return 1.3 if act == 2 and kind == "boss" else 1.2


def net_taken(stats):
    """A floor's damage taken with what it healed off it, down to 0: spare healing doesn't
    carry to the next fight. The game counts HP that came back, so overhealing isn't in it,
    and gaining max HP is, because that heals you too. The page's keepTaken is this
    function."""
    return max(0, (stats.get("damage_taken") or 0) - (stats.get("hp_healed") or 0))


_MAP_OK = {"Monster": {"monster"}, "Elite": {"elite"}, "Shop": {"shop"}, "Treasure": {"treasure"},
           "RestSite": {"rest_site"},
           "Unknown": {"unknown", "monster", "elite", "shop", "treasure"}}


def _off_map_rooms(raw):
    """True when the history has a room inserted off the path the mod recorded for its map.
    Malformed maps are ignored."""
    try:
        maps = (raw.get("slay_my_stats_mod") or {}).get("maps")
        history = raw.get("map_point_history") or []
        if not isinstance(maps, list):
            return False
        for m in maps:
            try:
                act = m["act"]
                if type(act) is not int or not 0 <= act < len(history):
                    continue
                types = {(p[0], p[1]): p[2] for p in m["points"]}
                path = [types[(c[0], c[1])] for c in m["path"] if (c[0], c[1]) in types]
                path = [t for t in path if isinstance(t, str)]
                i = 0
                for point in history[act]:
                    kind = point.get("map_point_type")
                    if kind in ("ancient", "boss"):
                        continue
                    if i >= len(path):
                        break
                    if kind in _MAP_OK.get(path[i], ()):
                        i += 1
                    else:
                        return True
            except (TypeError, KeyError, IndexError, AttributeError):
                continue
    except (TypeError, AttributeError):
        return False
    return False


def _assisted(raw) -> bool:
    """A game with an auto-play mod loaded (run.ASSISTED_MOD_IDS), whose play says nothing about a person's."""
    try:
        import run as run_module
    except ImportError:  # a tool run from another folder: run.py sits at the repo root
        sys.path.insert(0, str(ROOT))
        import run as run_module
    return run_module.is_assisted_upload(raw)


# What a fight's reward pays in gold, (least, most), by the kind of fight: EncounterModel.MinGoldReward and
# MaxGoldReward, three quarters of it from Poverty (ascension 3) on.
REWARD_GOLD = ({"boss": (100, 100), "elite": (35, 45), "other": (10, 20)},
               {"boss": (75, 75), "elite": (26, 33), "other": (7, 15)})
# Gold that can arrive on a fight's floor before its reward does: Maw Bank pays 12 on entering the room, Hand of
# Greed 20 (25 upgraded) for each kill. Amethyst Aubergine adds 15 to a reward.
MAW_GOLD, HAND_GOLD, AUBERGINE_GOLD = 12, (20, 25, 40, 45, 50), 15
OFFERS = ("cardsRewarded", "cardsSkipped", "relicsRewarded", "relicsForSale")


def reward_taken(node, asc, held):
    """Whether an abandoned run's final floor shows the fight's gold was taken off its reward screen:
    abandoning there sets HP to 0 and leaves no card offer. held is the ids of the relics and cards the run
    had, or None for a run that was not abandoned. False whenever the gold can't be told from what a fight in
    progress hands out (and for an event's fight, where the event may have paid it). `keepRewardTaken` on the
    page."""
    gold = node.get("goldGained") or 0
    enc = node.get("enc") or ""
    if held is None or gold <= 0 or node.get("fight") or enc.startswith("EVENT."):
        return False
    maw = "RELIC.MAW_BANK" in held
    if maw and gold == MAW_GOLD:
        return False
    amounts = [gold, gold - MAW_GOLD] if maw else [gold]
    if "CARD.HAND_OF_GREED" in held and any(a in HAND_GOLD for a in amounts):
        return False
    if "RELIC.AMETHYST_AUBERGINE" in held:
        amounts += [a - AUBERGINE_GOLD for a in amounts]
    kind = "boss" if enc.endswith("_BOSS") else "elite" if enc.endswith("_ELITE") else "other"
    least, most = REWARD_GOLD[asc >= 3][kind]
    return any(least <= a <= most for a in amounts)


def held_if_abandoned(run):
    """reward_taken's held, from a stored site run."""
    if not (run.get("end") or {}).get("abandoned"):
        return None
    ids = {x.get("id") if isinstance(x, dict) else x
           for x in [*(run.get("finalRelics") or []), *(run.get("finalDeck") or [])]}
    return ids | {x[0] for x in [*(run.get("relicsLost") or []), *(run.get("cardsLost") or [])]}


def stats_survived(stats):
    """Whether a player came through a fight floor, from their `player_stats` entry of a run file: HP left, or a
    card or relic offer. The reward screen's gold (reward_taken) is for abandoned runs, which run_fights never
    reads."""
    hp = stats.get("current_hp")
    return bool(hp and hp > 0 or stats.get("card_choices") or stats.get("relic_choices"))


def node_survived(node, asc=0, held=None):
    """The same from a site timeline node, `keepSurvived` on the page."""
    hp = node.get("hpAfter")
    return bool(hp and hp > 0 or any(node.get(k) for k in OFFERS) or reward_taken(node, asc, held))


def ended(f, seat=None):
    """Whether this is the ending fight for a seat (None: for every seat): the run was lost, the fight is on
    its final floor and the player did not survive it. `died` is something else: it marks the last fight of
    a lost run, survived or not, and is how a run's loss is known."""
    marks = f.get("ending")
    if not marks:
        return False
    return all(marks) if seat is None else seat < len(marks) and bool(marks[seat])


def run_fights(runs, any_mode=False):
    """One list of fights per run. A co-op fight's damage taken is the party's mean,
    which is what its averages are built from; the page reads the local player's, and each
    keeps them all so --check can too. An abandoned run stays out of the history; the
    page still reads one, because its fights happened. A run in any mode but standard
    stays out too: it plays by other rules. A run that used a debug console command is left
    out whole: one the mod reports (`slay_my_stats_mod.used_debug_command`), or one with a fight
    that has no encounter ID or rooms entered off its map path, which is what the console's
    room, fight and event commands leave. `any_mode` keeps the runs of other modes too (the OP runs
    page rates them as a profile does); the benchmark never passes it."""
    out = []
    for raw in runs.values():
        party = len(raw.get("players") or [])
        if not party or raw.get("was_abandoned"):
            continue
        # A daily, custom, Blitz or Dread run plays by other rules, so what its winners
        # took says nothing about a normal fight.
        if raw.get("game_mode", "standard") != "standard" and not any_mode:
            continue
        build = tuple(int(n) for n in re.findall(r"\d+", raw.get("build_id") or ""))
        coat_floor = min(
            (relic["floor_added_to_deck"] for player in raw["players"] for relic in (player.get("relics") or ())
             if relic.get("id") == FUR_COAT and type(relic.get("floor_added_to_deck")) is int),
            default=math.inf,
        )
        # The game marks a run once a debug console command runs in it (or a run file is
        # dropped in); the mod passes that on. Older mods can't, so rooms off the map path
        # and a fight with no encounter ID (what the room/fight/event commands leave) count too.
        if (raw.get("slay_my_stats_mod") or {}).get("used_debug_command") is True:
            continue
        if _assisted(raw):  # same as a debug run: left out whole
            continue
        if any(room.get("monster_ids") and room.get("turns_taken") and not room.get("model_id")
               for points in raw.get("map_point_history") or [] for point in points
               for room in point.get("rooms") or []) or _off_map_rooms(raw):
            continue
        fights = []
        floor = 0
        for act, points in enumerate(raw.get("map_point_history") or []):
            for point in points:
                floor += 1
                stats = point.get("player_stats") or [{}]
                kind = point.get("map_point_type")
                if any(choice.get("choice") == FUR_COAT and choice.get("was_picked")
                       for player in stats for choice in (player.get("relic_choices") or ())):
                    coat_floor = min(coat_floor, floor)
                for room in point.get("rooms") or []:
                    if room.get("monster_ids") and room.get("turns_taken"):
                        fights.append({
                            "enc": room["model_id"],
                            "floor": floor,
                            "ids": [m for m in room["monster_ids"] if m not in PETS],
                            "t": room["turns_taken"],
                            "taken": statistics.mean(net_taken(s) for s in stats),
                            "gross_taken": statistics.mean(s.get("damage_taken") or 0 for s in stats),
                            "each": [net_taken(s) for s in stats],
                            "asc": raw.get("ascension") or 0,
                            "char": (raw["players"][0] or {}).get("character"),
                            "build": build,
                            "kind": kind,
                            "act": act,
                            "coop": party > 1,
                            "share": hp_share(act, kind) if party > 1 else 1,
                            # Older run files don't identify marked rooms. After
                            # this pickup, one-turn wins can be 1 HP fights.
                            "possible_fur_coat": floor > coat_floor and room["turns_taken"] == 1,
                            "died": False,
                            "ending": None,
                        })
        if fights:
            fights[-1]["died"] = not raw.get("win")
            # `stats` and `floor` are still the final floor's.
            if fights[-1]["died"] and fights[-1]["floor"] == floor:
                marks = [not stats_survived(s) for s in stats]
                if any(marks):
                    fights[-1]["ending"] = marks
            out.append(fights)
    return out


def timeline_fights(nodes, demand, won, asc, mp, pickup=math.inf, removed_by_floor=None, held=None):
    """One run's fights as the run page reads them: from its stored timeline (act counted from 1, floor
    from 0), for the player whose timeline it is. Unlike run_fights it keeps only fights demand knows, and
    marks Fur Coat fights the page's way, from the log's removed HP by floor number. held: reward_taken's."""
    removed_by_floor = removed_by_floor or {}
    fights = []
    for i, n in enumerate(nodes):
        enc = (n.get("fight") or n.get("enc")) if n.get("turns") else ""
        d = demand.get(enc)
        if not d:
            continue
        ending = not won and i == len(nodes) - 1 and not node_survived(n, asc, held)
        rem = removed_by_floor.get(n["floor"] + 1) if math.isfinite(pickup) else None
        fights.append({"enc": enc, "act": n["act"] - 1, "t": n["turns"], "asc": asc, "coop": mp,
                       "taken": max(0, (n.get("dmg") or 0) - (n.get("healed") or 0)),
                       "ending": [ending] if ending else None,
                       "possible_fur_coat": bool(n["floor"] + 1 > pickup and n.get("turns") == 1
                                                 and (d.get("count") or 0) > 0
                                                 and rem is not None and 0 < rem <= d["count"])})
    return fights


def logged_pools(logs):
    """{encounter: median HP that came off the enemies} across the fights the mod saw.
    Gross, so what healed back or respawned still counts. A fight the player quit and replayed
    is private study data and never counts: this feeds fight_demand.json, which is public."""
    import derive_telemetry as dt  # beside this file; imported here so the Lambda's import of this module needs nothing
    chewed = defaultdict(list)
    for derived in logs.values():
        for fight in dt.eligible_fights(derived["fights"]):
            if fight["enemy_lost"]:
                chewed[fight["enc"]].append(fight["enemy_lost"])
    return {enc: statistics.median(v) for enc, v in chewed.items()}


def swung(f):
    """Turns the enemies got. They act after you, so a fight you won gave them one less."""
    return f["t"] - (not f["died"])


def winners(fights):
    """What runs that won did on a fight: average turns, average damage taken, and that
    damage for each turn the enemies got, a sum over a sum since a one-turn kill has no
    turn to divide by. A run file's damage taken has everything in it, whatever its
    source, so a logged fight has to be held to this with the run file's number, not the
    log's."""
    turns = sum(swung(f) for f in fights)
    out = {"turns": round(statistics.mean(f["t"] for f in fights), 2),
           "taken": round(statistics.mean(f["taken"] for f in fights), 2),
           "rate": round(sum(f["taken"] for f in fights) / turns, 2) if turns else 0,
           "n": len(fights)}
    # The best quarter, for the green cap of the page's min/max bars: turns of the quickest
    # wins, and damage taken a turn of the lightest. The worst quarter (red cap) follows.
    out["fast"] = round(best_quarter(f["t"] for f in fights), 2)
    light = [f["taken"] / swung(f) for f in fights if swung(f)]
    if light:
        out["light"] = round(best_quarter(light), 2)
    # And the worst quarter, the far end of the page's bars: the slowest wins' turns, and the
    # heaviest wins' damage taken a turn. How bad a win can get and still be one.
    out["slow"] = round(worst_quarter(f["t"] for f in fights), 2)
    gross = [f["gross_taken"] / f["t"] for f in fights]
    out["gross"] = {
        "total": round(statistics.mean(f["gross_taken"] for f in fights), 2),
        "rate": round(statistics.mean(gross), 2),
        "light": round(best_quarter(gross), 2),
        "heavy": round(worst_quarter(gross), 2),
    }
    if light:
        out["heavy"] = round(worst_quarter(light), 2)
    return out


def best_quarter(values):
    """The median of the lowest quarter of values, at least one of them: how the best wins
    did."""
    low = sorted(values)
    return statistics.median(low[:max(1, math.ceil(len(low) / 4))])


def worst_quarter(values):
    """The median of the highest quarter of values, at least one of them: best_quarter's other end."""
    high = sorted(values)
    return statistics.median(high[-max(1, math.ceil(len(high) / 4)):])


def tier(asc):
    """How an ascension's monsters are tuned: 0 as the game made them, 1 from Tough
    Enemies on. The page's keepTier is this function."""
    return int(asc >= TOUGH)


def winners_of(f, d):
    """Which of an encounter's lines a fight reads against, or None if too few have won it
    with the monsters tuned the same. It never borrows from another tier."""
    line = d["tiers"][tier(f["asc"])]
    how = line.get("coop", line) if f["coop"] else line
    return how if "turns" in how else None


def lines(fights):
    """What winning fights did, and for a party. Fights too few have won leave a tier
    with an empty line."""
    solo = [f for f in fights if not f["coop"]]
    coop = [f for f in fights if f["coop"]]
    out = {}
    if len(solo or coop) >= WON_MIN:
        out.update(winners(solo or coop))
    if len(coop) >= COOP_MIN:
        out["coop"] = winners(coop)
    return out


def enemy_count(fights):
    """How many enemies an encounter puts on the screen at once, from what the run files list:
    the opening line-up slot by slot with repeats, then (on versions that list spawns) an enemy
    that joined, once each. The most common length is the line-up: a run that saw a summon is
    longer and one that killed the summoner first is shorter, and both are the exception. Ties
    go to the longer list, so a fight that can have two on the screen never reads as one."""
    listed = [f for f in fights if f["build"] >= SPAWNS_LISTED]
    lengths = Counter(len(f["ids"]) for f in listed or fights)
    return max(lengths, key=lambda n: (lengths[n], n))


def many_targets(fights):
    """Whether an encounter can have more than one target alive at a time. The game lists
    the opening line-up, repeats and all, then each kind of enemy that joins, once. So an
    Axebot that comes back when one dies stays one, and a Fabricator killed before it built
    anything still counts, because another run saw the bots. Older game versions only speak
    for an encounter nothing newer has fought: their Axebots came in twos."""
    listed = [f for f in fights if f["build"] >= SPAWNS_LISTED]
    return max(len(f["ids"]) for f in listed or fights) > 1


def table(runs, logged=None):
    """{encounter: {pool, many, count, tiers}}. pool is [base, Tough Enemies]: the solo HP to
    chew through, from every fight there, won or lost. many is many_targets, count is
    enemy_count. tiers holds what wins did on it, one entry per tier: turns, taken, rate and n
    from solo wins, and coop for a party, once enough parties have won it."""
    logged = logged or {}
    rooms, wins = defaultdict(list), defaultdict(list)
    for fights in runs:
        won = not fights[-1]["died"]
        for f in fights:
            rooms[f["enc"]].append(f)
            if won and not f.get("possible_fur_coat"):
                wins[f["enc"]].append(f)

    out = {}
    for enc, fights in rooms.items():
        pool = [statistics.mean(sum(body_pool(m)[i] for m in f["ids"]) for f in fights)
                for i in (0, 1)]
        got = logged.get(enc)
        if got and not pool[0]:
            pool = [got, got]
        elif got and got > pool[0] * OVER_POOL:
            pool = [p * got / pool[0] for p in pool]
        out[enc] = {"pool": [round(p) for p in pool], "many": many_targets(fights),
                    "count": enemy_count(fights),
                    "tiers": [lines([f for f in wins[enc] if tier(f["asc"]) == t]) for t in range(TIERS)]}
    return out


def readings(fights, demand):
    """One row per fight, read on its own: the HP it took a turn, over what clearing the
    same HP in winners' turns asks. The page's fightReadings is this function; keep them
    together. In co-op each of those is one player's.

    A lost fight's damage is a ceiling: the run file does not say how much HP came off,
    so this reads as if it all did. The page leaves it out unless a log says. A logged
    fight's HP on the page is what came off, not this table's middle, which only moves
    the two sides of the ratio together.
    """
    out = []
    for f in fights:
        if f.get("possible_fur_coat"):
            continue
        d = demand.get(f["enc"])
        pool = d and d["pool"][f["asc"] >= TOUGH] * f["share"]
        how = pool and winners_of(f, d)
        if not how:
            continue
        ask = pool / how["turns"]
        doing = pool / f["t"]
        out.append({**f, "ask": ask, "doing": doing, "damage": doing / ask})
    return out


SUMS = ("turns", "winTurns", "taken", "winTaken")
RANK = {"behind": 0, "meeting": 1, "ahead": 2}


class Acts(list):
    """A run's act rows. `ending` is what the ending fight adds, or None: {act, turns, winTurns, taken,
    winTaken}, its turns 0 on both sides."""
    ending = None


def plus(a, b):
    return {key: a[key] + b[key] for key in SUMS}


def total(rows):
    """SUMS added one row at a time, as the page adds them: sum() rounds floats differently, which can turn a
    reading that sits on a cut point."""
    return reduce(plus, rows, dict.fromkeys(SUMS, 0))


def guard_of(sums):
    return (sums["winTaken"] + 1) / (sums["taken"] + 1)


def split_acts(fights, demand, taken, seat=None):
    """({act: sums with its fight count}, what the ending fight adds) of one run. The ending fight is in no
    act's sums."""
    acts, ending = {}, None
    for f in fights:
        if f["enc"] not in demand or not (how := winners_of(f, demand[f["enc"]])):
            continue
        if ended(f, seat):
            ending = {"act": f["act"], "turns": 0, "winTurns": 0, "taken": taken(f),
                      "winTaken": how["taken"]}
        elif not f.get("possible_fur_coat"):
            a = acts.setdefault(f["act"], {"fights": 0, "turns": 0, "winTurns": 0, "taken": 0, "winTaken": 0})
            a["fights"] += 1
            a["turns"] += f["t"]
            a["winTurns"] += how["turns"]
            a["taken"] += taken(f)
            a["winTaken"] += how["taken"]
    return dict(sorted(acts.items())), ending


def act_row(act, fights, sums):
    pace, guard = sums["winTurns"] / sums["turns"], guard_of(sums)
    return {"act": act, "fights": fights, **{key: sums[key] for key in SUMS}, "pace": pace, "guard": guard,
            "each": guard / pace}


def act_totals(fights, demand, taken=lambda f: f["taken"], seat=None):
    """One row per act of a run, each fight held to its own winners and the act summed.
    Over 1 is better than winners on all three: pace is their turns over yours, guard is
    their damage taken over yours, with 1 added to both so an act with none still divides,
    and each is what's left of guard once pace is out of it, their damage a turn over
    yours. The ending fight is left out here; act_readings decides whether it counts."""
    return [act_row(act, a["fights"], a) for act, a in split_acts(fights, demand, taken, seat)[0].items()
            if a["fights"] >= ACT_MIN]


def act_readings(fights, demand, cuts, taken=lambda f: f["taken"], seat=None):
    """act_totals, each act read against its own act's quarters of winning acts. pace and
    guard make the verdict and each has its own mark, speed and held; each says why.
    The ending fight adds its damage taken, and winners', to its act only if that lowers the act's guard, and
    never to make an act of ACT_MIN read ahead. Its turns count on neither side. Each row keeps `base`, its totals
    without that fight, and `ending`: whether it counted, None in other acts. The page's
    actReadings is this function; keep them together."""
    acts, ending = split_acts(fights, demand, taken, seat)
    out = Acts()
    out.ending = ending

    def read(act, fights_in, sums):
        row, cut = act_row(act, fights_in, sums), act_cut(cuts, act)
        place = verdict(row["pace"], row["guard"], cut)
        return {**row, "speed": mark(row["pace"], cut["pace"]), "held": mark(row["guard"], cut["guard"]),
                "verdict": place, "lacking": lacking(row["pace"], row["each"]) if place == "behind" else None}

    for act, a in acts.items():
        ends = ending is not None and ending["act"] == act
        row = read(act, a["fights"], a) if a["fights"] >= ACT_MIN else None
        counted = False
        if ends and a["fights"] + 1 >= ACT_MIN:
            both = plus(a, ending)
            if guard_of(both) < guard_of(a):
                wider = read(act, a["fights"] + 1, both)
                if row or wider["verdict"] != "ahead":
                    row, counted = wider, True
        if row:
            out.append({**row, "base": {key: a[key] for key in SUMS}, "baseFights": a["fights"],
                        "ending": counted if ends else None})
    return out


def run_totals(acts):
    """A run's acts added up, with pace and guard on the totals. None with no act."""
    if not acts:
        return None
    turns, win_turns = (sum(a[key] for a in acts) for key in ("turns", "winTurns"))
    got, win_got = (sum(a[key] for a in acts) for key in ("taken", "winTaken"))
    return {"turns": turns, "winTurns": win_turns, "taken": got, "winTaken": win_got,
            "pace": win_turns / turns, "guard": (win_got + 1) / (got + 1)}


def marks(row, cut):
    """A reading's verdict, speed mark and damage mark."""
    return row["verdict"], mark(row["pace"], cut["pace"]), mark(row["guard"], cut["guard"])


def run_reading(acts, cuts):
    """A run as a whole, from its act_readings: their totals through the same verdict,
    against the quarters of winning runs, so it follows from the acts it sits above. None
    with no act to read. op is both OP_ACTS reading ahead, whichever way they got there,
    and takes no win. The ending fight is added only if it lowers the run's guard. Neither the verdict nor the
    speed or damage mark is ever better than without it (with no act rated without it, never ahead). The page's
    runReading is this function; keep them together."""
    if not acts:
        return None

    def read(sums):
        pace, guard = sums["winTurns"] / sums["turns"], guard_of(sums)
        return {**sums, "pace": pace, "guard": guard, "verdict": verdict(pace, guard, cuts["run"])}

    pool = total([a.get("base", a) for a in acts])
    end = getattr(acts, "ending", None)
    both = plus(pool, end) if end else pool
    counted = bool(end) and guard_of(both) < guard_of(pool)
    whole = read(both if counted else pool)
    without = [a.get("base", a) for a in acts if a.get("baseFights", ACT_MIN) >= ACT_MIN]
    if not without:
        if whole["verdict"] == "ahead":
            return None
    else:
        # An act rated only with the ending fight brings its other fights along. They can't lift the run
        # either: then, or if they keep a death from counting, the run is the acts rated without it, plus the
        # ending fight where that lowers their guard.
        base = read(total(without))
        lowers = bool(end) and guard_of(plus(base, end)) < base["guard"]
        lifted = any(RANK[now] > RANK[was] for now, was in zip(marks(whole, cuts["run"]), marks(base, cuts["run"])))
        if lifted or (lowers and not counted):
            whole, counted = read(plus(base, end)) if lowers else base, lowers
    ahead = {a["act"] for a in acts if a["verdict"] == "ahead"}
    return {**whole, "op": OP_ACTS <= ahead, "ending": ("counted" if counted else "left") if end else None}


RATINGS = ("behind", "meeting", "ahead", "op")


def rating_mix(runs, demand, cuts):
    """{character: {tier: [Rough, Mid, Hype, OP]}}, the character without its CHARACTER. prefix
    as the page names it: how many solo runs of each character
    got each run rating, by the tier its monsters were tuned in. The page puts a player's
    share of each rating beside it. A party's rating is the local player's, which a run
    file can't say, so only solo runs are counted. A run with nothing to read is left
    out."""
    out = {}
    for fights in runs:
        if fights[0]["coop"] or not fights[0].get("char"):
            continue
        reading = run_reading(act_readings(fights, demand, cuts), cuts)
        if reading:
            row = out.setdefault(fights[0]["char"].removeprefix("CHARACTER."), {}).setdefault(str(tier(fights[0]["asc"])), [0] * len(RATINGS))
            row[RATINGS.index("op" if reading["op"] else reading["verdict"])] += 1
    return out


def players(runs, demand, read):
    """(solo or coop, tier, won the run, read(fights, demand, taken, seat)) for every player of
    every run. The page reads the local player of a party, and any of them could be."""
    for fights in runs:
        mode = "coop" if fights[0]["coop"] else "solo"
        for who in range(len(fights[0]["each"])):
            yield mode, tier(fights[0]["asc"]), not fights[-1]["died"], read(fights, demand, lambda f: f["each"][who], who)


def player_acts(runs, demand, cuts):
    """(solo or coop, tier, won the run, act readings) for every player of every run."""
    return players(runs, demand, lambda fights, d, taken, seat: act_readings(fights, d, cuts, taken, seat))


def act_rows(runs, demand, cuts):
    """player_acts, one act to a row."""
    for mode, level, won, acts in player_acts(runs, demand, cuts):
        for row in acts:
            yield mode, level, won, row


def quarters(rows):
    """{guard, pace}: where the worst and best quarter of these rows start on each,
    rounded so the page reads the same numbers."""
    return {key: [round(q, 3) for q in statistics.quantiles([r[key] for r in rows], n=4)[::2]]
            for key in ("guard", "pace")}


def cuts_of(runs, demand):
    """{acts: [one per act], run}: the quarters of winning players' acts, act by act, and
    of winning runs as a whole. Every tier and both modes go in together: each act is
    already held to its own tier's winners, and a tier with few wins couldn't have its
    own quarters. Goes in fight_demand.json for the page."""
    won = [acts for _, _, w, acts in players(runs, demand, act_totals) if w and acts]
    acts = sorted({a["act"] for each in won for a in each})
    return {"acts": [quarters([a for each in won for a in each if a["act"] == act]) for act in acts],
            "run": quarters([run_totals(each) for each in won])}


def act_cut(cuts, act):
    """An act's quarters. An act past the last one winners reached has the run's."""
    return cuts["acts"][act] if act < len(cuts["acts"]) else cuts["run"]


def mark(value, edges):
    """Where a number over 1 is better sits between two edges. `keepMark` on the page."""
    return "behind" if value < edges[0] else "ahead" if value > edges[1] else "meeting"


def verdict(pace, guard, cut):
    """Where an act reads among winners: by damage taken, unless it killed faster than 3
    in 4 of them without taking more than the average win. Speed only ever lifts a
    reading. `keepVerdict` on the page."""
    held = mark(guard, cut["guard"])
    return "ahead" if held == "meeting" and pace > cut["pace"][1] and guard >= 1 else held


def lacking(pace, each):
    """What held a behind act back, the worse of the two parts of its damage taken: damage
    if the fights ran long, block if too much came in each turn. `short` in the page's
    actReadings is this function."""
    return "damage" if pace < each else "block"


def band(rows, value, edges, label, outcome=lambda r: r["died"], tag="died here"):
    """How often something went wrong, by band of a reading."""
    print(f"  {label}")
    low = -1e9
    for high in [*edges, 1e9]:
        hit = [r for r in rows if low <= value(r) < high]
        if hit:
            bad = sum(bool(outcome(r)) for r in hit) / len(hit)
            print(f"    {low:>7.2f} to {high:<7.2f} {len(hit):>6} fights  {bad:6.1%} {tag}")
        low = high


def check(runs, demand):
    rows = []
    for fights in runs:
        for i, f in enumerate(fights):
            f["soon"] = fights[-1]["died"] and len(fights) - 1 - i <= SOON
        rows += readings(fights, demand)
    check_rows("Solo", [r for r in rows if not r["coop"]])
    check_rows("\nCo-op, where a death is the party wiping", [r for r in rows if r["coop"]])
    check_acts(runs)


def check_rows(label, rows):
    print(f"{label}: {len(rows)} fights read, {sum(r['died'] for r in rows)} deaths\n")
    damage = lambda r: r["damage"]
    soon = dict(outcome=lambda r: r["soon"], tag=f"lost the run within {SOON} fights")
    won = [r for r in rows if not r["died"]]
    band(rows, damage, (0.5, 0.7, 0.85, 1, 1.2, 1.5, 2), "Damage: this fight / what winners' turns ask")
    band(won, damage, (0.5, 0.7, 0.85, 1, 1.2, 1.5, 2), "Fights won, and what came after", **soon)
    for kind in ("monster", "elite", "boss"):
        part = [r for r in won if r["kind"] == kind]
        print(f"\n{kind}: {len(part)} fights won")
        band(part, damage, (0.7, 1, 1.3), "Damage", **soon)


def held_out(runs, cuts=None):
    """{(mode, tier, act, verdict): [(run won, pace, much slower), ...]}, and the same under
    (mode, tier, "run", verdict) for whole runs and (mode, tier, "run", "op") for OP ones.
    The averages and the quarters come from half the runs and the reading is of the other
    half, both ways round, so every run is read and none against a line it helped make.
    cuts, if given, stands in for the quarters. Tiers stay apart because how often a run
    wins depends on the tier as much as on the reading: at the time of writing, 35% under 8
    and 5% at 9 and up."""
    halves = runs[::2], runs[1::2]
    cells = defaultdict(list)
    for train, test in (halves, halves[::-1]):
        demand = table(train)
        cut = cuts or cuts_of(train, demand)
        for mode, level, won, acts in player_acts(test, demand, cut):
            for row in acts:
                cells[mode, level, row["act"], row["verdict"]].append((won, row["pace"], row["speed"] == "behind"))
            whole = run_reading(acts, cut)
            if whole:
                slow = mark(whole["pace"], cut["run"]["pace"]) == "behind"
                cells[mode, level, "run", whole["verdict"]].append((won, whole["pace"], slow))
                if whole["op"]:
                    cells[mode, level, "run", "op"].append((won, whole["pace"], slow))
    return cells


def check_acts(runs):
    """Run won, by how each act read, and on the acts slower than 3 in 4 winners alone,
    which is whether slow is safe. Then the same by how the whole run read, with OP runs
    among them."""
    cells = held_out(runs)
    rate = lambda c: f"{sum(won for won, *_ in c) / len(c):4.0%} ({len(c):3})" if c else "   -  "
    for mode, level, act in sorted({k[:3] for k in cells if k[2] != "run"}):
        print(f"\n{mode}, {TIER_NAMES[level]}, act {act + 1}, held out: run won, by reading")
        for place in ("behind", "meeting", "ahead"):
            c = cells[mode, level, act, place]
            print(f"  {place:8}{rate(c)}   much slower {rate([x for x in c if x[2]])}")
    for mode, level in sorted({k[:2] for k in cells}):
        print(f"\n{mode}, {TIER_NAMES[level]}, whole run, held out: run won, by reading")
        for place in ("behind", "meeting", "ahead", "op"):
            print(f"  {place:8}{rate(cells[mode, level, 'run', place])}")


def main():
    import telemetry_report as tr

    raw = tr.load_runs()
    runs = run_fights(raw)
    logs, _ = tr.load_logs(raw)
    # A co-op log's HP has the party in it, and the pools here are solo.
    solo_logs = {k: v for k, v in logs.items() if len(raw.get(k, {}).get("players") or ()) <= 1}
    demand = table(runs, logged_pools(solo_logs))
    if "--check" in sys.argv:
        check(runs, demand)
        return
    cuts = cuts_of(runs, demand)
    OUT.write_text(json.dumps({"encounters": demand, "cuts": cuts, "ratings": rating_mix(runs, demand, cuts)}, separators=(",", ":")), encoding="utf-8")
    print(f"quarters of winning acts, guard then pace: "
          f"{[(c['guard'], c['pace']) for c in cuts['acts']]}; runs {cuts['run']['guard']}, {cuts['run']['pace']}")
    seen = {m for fights in runs for f in fights for m in f["ids"]}
    missing = sorted(m for m in seen if not body_pool(m)[0])
    print(f"{OUT.name}: {len(demand)} encounters from {len(runs)} runs, "
          f"{OUT.stat().st_size // 1024} KB; no HP known for {missing or 'none'}")
    walls = sorted(m for m in seen if body_pool(m)[0] >= PLACEHOLDER_HP)
    if walls:
        print(f"placeholder HP, probably a new pet for PETS: {walls}")


if __name__ == "__main__":
    main()
