"""page_overview: the Overview and run list figures, and what the other page rules share.

page_harness.js runs the site's own JavaScript under node on one player's published runs, and this
file counts the same figures again from that player's run files. One node process per worker; one
player at a time goes over its stdin, and the node process keeps that player's page, so the page
rules send the runs once between them. What a browser prints after rounding is not read back, and a
ratings scale or a grouping of our own is a site rule that no run file proves: only its inputs and
counts are recounted.
"""
import atexit
import datetime
import functools
import gzip
import itertools
import json
import re
import shutil
import subprocess
import threading
from collections import Counter, defaultdict
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

from number_checks.base import Rule, Skipped

ROOT = Path(__file__).resolve().parents[2]
HARNESS = Path(__file__).with_name("page_harness.js")
# A player takes seconds; past this the page code is looping and the node process is killed.
NODE_SECONDS = 120
# The six largest players peak under 400 MB of node heap, and several workers run at once.
NODE_HEAP_MB = 1024
# The check also runs without a console (pythonw), where each child would open a window.
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
OWN_MODES = ["standard", "daily", "blitz", "dread", "custom"]
OVERVIEW_FILTERS = {"all runs shown": {}, "solo": {"players": "solo"}, "multiplayer": {"players": "multi"},
                    "A8+": {"minAsc": 8}, "every mode": {"modes": OWN_MODES}}
TOUCH = {"RELIC.TOUCH_OF_OROBAS", "RELIC.BLACK_BLOOD", "RELIC.RING_OF_THE_DRAKE", "RELIC.INFUSED_CORE",
         "RELIC.DIVINE_DESTINY", "RELIC.PHYLACTERY_UNBOUND", "RELIC.STORYTELLER"}
ASSISTED = {"spireadvisor", "speedx"}
PAGE_FILES = ("tools/number_checks/*.py", "tools/number_checks/page_harness.js", "run.py", "js/*.js",
              "site/boot.js", "card_data.json", "relic_data.json",
              "card_variants.json", "card_versions.json", "game_builds/*.json", "tools/game_builds_policy.json",
              "tools/pck_root.py",
              # The harness reads the site's build script for its file list, and the Partners page's synergy
              # table is built by it, so it and all it imports are listed.
              "build_site.py", *(f"tools/{n}.py" for n in (
                  "areas", "check_domains", "cpu_affinity", "deploy", "detach", "power_curve/archetypes", "progress",
                  "rebuild_scope", "refresh_fight_demand", "run_lock", "run_tests",
                  "select_tests", "ship", "synergy_precision", "ui_checks", "ui_closure",
                  "whats_at", "auto_queue", "auto_snapshot", "build_watch", "check_published", "daily_data_check",
                  "daily_tests", "diff_game_data", "relic_rolls_replay", "s3_cache", "scoped_check",
                  "blob_cache", "cache_home", "fast_json", "step_meter", "install_s3_ledger", "not_judged")))


# -- node ----------------------------------------------------------------------

_node = None
_catalog = None
_held = None  # (node process, key) of the player page node keeps
_keys = itertools.count()


def node_ask(request):
    global _node
    if _node is None or _node.poll() is not None:
        exe = shutil.which("node")
        if not exe:
            raise Skipped("node is not installed, so the page's own code cannot run")
        # The harness ends itself a little after this side would, in case this side is gone by then.
        _node = subprocess.Popen([exe, f"--max-old-space-size={NODE_HEAP_MB}", str(HARNESS), str(ROOT), str(NODE_SECONDS + 5)],
                                 stdin=subprocess.PIPE, stdout=subprocess.PIPE, encoding="utf-8",
                                 creationflags=NO_WINDOW)
        atexit.register(_node.kill)
    proc, late = _node, threading.Event()

    def stop():
        late.set()
        proc.kill()

    limit = threading.Timer(NODE_SECONDS, stop)
    limit.start()
    try:
        proc.stdin.write(json.dumps(request, separators=(",", ":"), check_circular=False) + "\n")
        proc.stdin.flush()
        line = proc.stdout.readline()
    except OSError:
        line = ""
    finally:
        limit.cancel()
    if late.is_set() or not line:
        proc.wait()
        _node = None
        raise RuntimeError(f"the node harness ran past {NODE_SECONDS} s and was stopped" if late.is_set()
                           else "the node harness stopped")
    reply = json.loads(line)
    if "error" in reply:
        raise RuntimeError("page harness: " + reply["error"])
    return reply["ok"]


def page_ask(player, op, runs, ask=None, **more):
    """One op on the player's page. The runs and the game data go over the first time only: every rule
    must pass the same runs (filed_runs)."""
    global _held
    key = getattr(player, "_key", None)
    if key is None:
        key = player._key = next(_keys)
    request = {"op": op, "key": key, **more}
    if _held is None or _held[0] is not _node or _node.poll() is not None or _held[1] != key:
        request |= {"runs": runs, "catalog": full_catalog(player.data)}
    _held = None  # an op that fails may leave the page half changed
    reply = (ask or node_ask)(request)
    _held = _node, key
    return reply


def filed_runs(player):
    """The published runs that have a run file and a known seat, in start order."""
    return [player.pubs[ts] for ts in sorted(player.pubs)
            if ts in player.docs and player.seats.get(ts) is not None]


def read_gz(path):
    with gzip.open(path, "rt", encoding="utf-8") as f:
        return json.load(f)


def catalog(data):
    """What boot.js builds the page's DATA from: the repo's game data and the players' fight file."""
    global _catalog
    if _catalog is None or _catalog[0] != data:
        cards = json.loads((ROOT / "card_data.json").read_text(encoding="utf-8"))
        relics = json.loads((ROOT / "relic_data.json").read_text(encoding="utf-8"))
        demand = data / "users" / "_fight-demand.json.gz"
        chars = sorted({c["pool"] for c in cards.values() if c["pool"].isupper()})
        _catalog = data, {
            "cardData": cards, "relicData": relics, "charColorMap": {c: "#fff" for c in chars},
            "encGroups": [], "cardImages": {}, "cardImageOverrides": {}, "cardVariants": {},
            "cardChar": {k: v["pool"] for k, v in cards.items()},
            "cardCoop": [k for k, v in cards.items() if v.get("multiplayerOnly")],
            "fightDemand": read_gz(demand) if demand.is_file() else None, "nodeIcons": {},
            "encounterArt": {}, "cardFinal": {}, "charIcons": {}, "synergy": {"cards": {}, "relics": {}},
            "archetypes": {}, "potionData": {}, "enchantmentData": {}, "mapArt": {}, "thumbRoots": []}
    return _catalog[1]


@functools.lru_cache(maxsize=None)
def repo_json(name):
    return json.loads((ROOT / name).read_text(encoding="utf-8"))


def game_versions():
    """({card: build of its last change}, the builds with game data as the page's index of them)."""
    have = sorted((p.stem for p in (ROOT / "game_builds").glob("v*.json")),
                  key=lambda b: [int(x) for x in re.findall(r"\d+", b)])
    index = {"builds": dict.fromkeys(have, 1), "mappings": repo_json("tools/game_builds_policy.json")["mappings"],
             "first": have[0], "latest": have[-1]}
    return repo_json("card_versions.json"), index


def full_catalog(data):
    """catalog() with what the run page and the card table read besides."""
    last, index = game_versions()
    return {**catalog(data), "cardVariants": repo_json("card_variants.json"), "cardLastChange": last,
            "gameBuilds": index}


# -- the run file, read once per run --------------------------------------------

def num(v):
    return v if isinstance(v, (int, float)) and not isinstance(v, bool) else 0


def listed(stats, key):
    return [x for x in stats.get(key) or [] if x]


def relic_of(choice):
    title = (choice.get("title") or {}).get("key", "")
    key = choice.get("TextKey", "")
    if "." in title and title.split(".")[0] != key:
        key = title.split(".")[0]  # Sea Glass: the text key names a character
    return key if key.startswith("RELIC.") else f"RELIC.{key}"


def facts(doc, seat, pub=None):
    """What one seat's run file says, in one walk over its floors."""
    players = doc.get("players") or [{}]
    player = players[seat] if seat < len(players) else players[0]
    deck = [c for c in player.get("deck") or [] if c.get("id")]
    relics = [r for r in player.get("relics") or [] if r.get("id")]
    mode = doc.get("game_mode") or "standard"
    asc = doc.get("ascension")
    mods = (doc.get("slay_my_stats_mod") or {}).get("mods") or []
    f = {
        "ts": doc.get("start_time"), "asc": asc, "mode": mode, "rasc": 11 if mode == "dread" else asc,
        "char": str(player.get("character") or "").replace("CHARACTER.", "") or "UNKNOWN",
        "won": bool(doc.get("win")), "abandoned": bool(doc.get("was_abandoned")),
        "mp": len(players) > 1, "seed": doc.get("seed") or "", "mins": round((doc.get("run_time") or 0) / 60, 1),
        "cards": len(deck), "relics": len(relics),
        "strikes": sum(c["id"].startswith("CARD.STRIKE_") for c in deck),
        "defends": sum(c["id"].startswith("CARD.DEFEND_") for c in deck),
        "deck": [c["id"] for c in deck], "relic_ids": [r["id"] for r in relics],
        "party": [str(p.get("character") or "").replace("CHARACTER.", "") for p in players], "seat": seat,
        "killed": doc.get("killed_by_encounter") or "",
        "assisted": bool((pub or {}).get("assisted")) or any(
            str(m.get("id", "") if isinstance(m, dict) else m).strip().lower() in ASSISTED for m in mods),
    }
    nodes, prev, picked_at, cards_lost, relics_lost = [], None, {}, [], []
    cards_at, rest = defaultdict(dict), Counter()
    ambiguous, potions = set(), {}
    for act_no, act in enumerate(doc.get("map_point_history") or [], 1):
        for node in act if isinstance(act, list) else ():
            i = len(nodes)
            stats = node.get("player_stats") or [{}]
            s = stats[seat] if seat < len(stats) else stats[0]
            rooms = node.get("rooms") or []
            kind = node.get("map_point_type", "unknown")
            if any(r.get("room_type") == "shop" for r in rooms):
                kind = "shop"
            enc = rooms[0].get("model_id", "") if rooms else ""
            fought = next((r for r in rooms if r.get("monster_ids")), rooms[0] if rooms else {})
            turns = fought.get("turns_taken") or 0
            before = prev[seat] if prev and seat < len(prev) else None
            if before and num(before.get("max_hp")) > 0 and "current_hp" in before:
                hp_in = num(before["current_hp"])
            else:
                hp_in = num(s.get("current_hp")) + num(s.get("damage_taken")) - num(s.get("hp_healed"))
            prev = stats
            # Plain dicts: a Counter for each of these on every floor is most of the walk.
            choices, offered, flagged, gained = [], {}, {}, {}
            for c in s.get("card_choices") or []:
                card = (c.get("card") or {}).get("id")
                choices.append(card)
                if card:
                    offered[card] = offered.get(card, 0) + 1
                if c.get("was_picked"):
                    flagged[card] = flagged.get(card, 0) + 1
            for c in s.get("cards_gained") or []:
                card = c.get("id")
                if card:
                    gained[card] = gained.get(card, 0) + 1
            picks = flagged
            if kind == "shop":
                picks = dict(flagged)
                for card, count in gained.items():
                    picks[card] = max(flagged.get(card, 0), count)
                    offered[card] = max(offered.get(card, 0), count)
            else:
                for card, count in gained.items():
                    if count > flagged.get(card, 0):
                        ambiguous.add(card)
            for card, count in offered.items():
                took = picks.get(card, 0)
                cards_at[card][i] = (took, count - took)
            rows = [(r.get("choice"), bool(r.get("was_picked"))) for r in s.get("relic_choices") or []
                    if r.get("choice")]
            for rid, took in rows:
                if took:
                    picked_at[rid] = i + 1
            for card in listed(s, "cards_removed") + [t.get("original_card") or {}
                                                      for t in listed(s, "cards_transformed")]:
                if card.get("id"):
                    cards_lost.append((card["id"], card.get("floor_added_to_deck", 1), i + 1))
            for rid in listed(s, "relics_removed"):
                relics_lost.append((rid, picked_at.pop(rid, 1), i + 1))
            potion_picked = [p.get("choice") for p in s.get("potion_choices") or []
                             if p.get("was_picked") and p.get("choice")]
            for potion in potion_picked:
                potions[potion] = potions.get(potion, 0) + 1
            for key in ("potion_used", "potion_discarded"):
                for potion in s.get(key) or ():
                    if potions.get(potion):
                        potions[potion] -= 1
            if kind == "rest_site":
                for choice in listed(s, "rest_site_choices"):
                    rest[act_no, choice] += 1
            nodes.append({
                "act": act_no, "i": i, "type": kind, "map": node.get("map_point_type"), "enc": enc,
                "fight": fought.get("model_id", enc), "turns": turns,
                "first_turns": rooms[0].get("turns_taken", 0) if rooms else 0,
                "hp": num(s.get("current_hp")), "hp_in": hp_in, "max_hp": num(s.get("max_hp")),
                "dmg": num(s.get("damage_taken")), "healed": num(s.get("hp_healed")),
                "gold": num(s.get("gold_gained")),
                "potions_held": sum(potions.values()),
                "rewarded": bool(choices) or num(s.get("gold_gained")) > 0, "card_rows": bool(choices),
                "came_through": num(s.get("current_hp")) > 0 or any(choices) or bool(rows),
                "alive_any": any(num(x.get("current_hp")) > 0 for x in stats if isinstance(x, dict)),
            })
    f.update(nodes=nodes, floor=len(nodes), rest=rest, ambiguous=ambiguous, cards_at=cards_at,
             gold=sum(n["gold"] for n in nodes))
    f["held_cards"] = [(c["id"], c.get("floor_added_to_deck", 1), None) for c in deck] + cards_lost
    f["held_relics"] = [(r["id"], r.get("floor_added_to_deck", 1), None) for r in relics] + relics_lost
    deck_floors = [c.get("floor_added_to_deck", 9999) for c in deck]
    relic_floors = [r.get("floor_added_to_deck", 9999) for r in relics]
    f["fights"] = []
    for n in nodes:
        if n["map"] not in ("elite", "boss"):
            continue
        i = n["i"]
        f["fights"].append({
            "enc": n["enc"], "type": n["map"], "act": n["act"], "won": n["hp"] > 0, "hp": n["hp_in"],
            "maxHp": n["max_hp"], "dmg": n["dmg"], "turns": n["first_turns"],
            "cards": sum(a <= i for a in deck_floors) + sum(a <= i < lost for _, a, lost in cards_lost),
            "relics": sum(a <= i for a in relic_floors) + sum(a <= i < lost for _, a, lost in relics_lost),
            "potions": nodes[i - 1]["potions_held"] if i else 0})
    return f


def shop_views(f, doc, pub, splits):
    """(rewards {card: {floor: (picked, left)}}, shops the same, cards left out) of one run's facts, split as
    the Cards page splits them. splits is Run.shop_splits(); a shop it does not settle leaves its cards out.
    Which shelf cards were within reach is read off the published "void" rows. card_verdict proves them except
    where its own price range does not settle it (counted there as "unsure"): those rows are taken on trust."""
    if doc.get("game_mode") == "blitz":
        return f["cards_at"], {}, f["ambiguous"]
    rewards = {card: dict(floors) for card, floors in f["cards_at"].items()}
    shops, out = {}, set(f["ambiguous"])
    void = Counter((r.get("floor"), card) for card, rows in (pub.get("cardsOffered") or {}).items()
                   for r in rows if r.get("void") and not r.get("reward"))
    for n in f["nodes"]:
        if n["type"] != "shop":
            continue
        i = n["i"]
        here = [card for card, floors in rewards.items() if i in floors]
        for card in here:
            del rewards[card][i]
        visit = (splits or {}).get(i)
        if visit is None:
            out.update(here)
            continue
        for card in visit["rewards"] | visit["screen"]:
            rewards.setdefault(card, {})[i] = (visit["rewards"][card], visit["screen"][card])
        for card in visit["bought"] | visit["shelf"]:
            left = max(visit["shelf"][card] - void[i, card], 0)
            if visit["bought"][card] or left:
                shops.setdefault(card, {})[i] = (visit["bought"][card], left)
    return {card: floors for card, floors in rewards.items() if floors}, shops, out


# -- comparing ------------------------------------------------------------------

def fixed(x):
    """JavaScript's +x.toFixed(1)."""
    return float(Decimal(x).quantize(Decimal("0.1"), ROUND_HALF_UP))


def mean(values):
    return fixed(sum(values) / len(values)) if values else None


def median(values):
    if not values:
        return None
    s = sorted(values)
    m = len(s) // 2
    return s[m] if len(s) % 2 else fixed((s[m - 1] + s[m]) / 2)


def same(a, b):
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        return abs(a - b) <= 1e-6
    if isinstance(a, dict) and isinstance(b, dict):
        return a.keys() == b.keys() and all(same(a[k], b[k]) for k in a)
    if isinstance(a, (list, tuple)) and isinstance(b, (list, tuple)):
        return len(a) == len(b) and all(map(same, a, b))
    return a == b


class Tally:
    """What one rule found for one player."""

    def __init__(self, where):
        self.where, self.n, self.bad, self.unjudged = where, 0, [], Counter()

    def check(self, what, page, want):
        self.n += 1
        if page != want and not same(page, want):
            self.bad.append((f"{self.where}: {what}", page, want))

    def value(self):
        return self.n, self.bad, dict(self.unjudged)


def finish(data, partials):
    n, bad, unjudged = 0, [], Counter()
    for slug in sorted(partials):
        got_n, got_bad, got_unjudged = partials[slug]
        n, bad = n + got_n, bad + got_bad
        unjudged.update(got_unjudged)
    return n, bad, [f"{why}: {count}" for why, count in sorted(unjudged.items()) if count]


# -- one player -----------------------------------------------------------------

def shared(player):
    """The page's reply and the run files' facts for one player."""
    if getattr(player, "_page", None) is None:
        runs = filed_runs(player)
        known = {r["ts"]: facts(player.docs[r["ts"]], player.seats[r["ts"]], r) for r in runs}
        reply = page_ask(player, "overview", runs, filters=OVERVIEW_FILTERS) if runs else None
        player._page = (reply, known, len(player.pubs) - len(runs))
    return player._page


def begin(player, tally):
    page, known, lost = shared(player)
    if lost:
        tally.unjudged["published run with no run file for its player, left out"] += lost
    return page, known


def shown(known, f):
    modes = f.get("modes") or ["standard", "dread"]
    return [r for r in known.values() if r["mode"] in modes
            and (f.get("players") != "solo" or not r["mp"]) and (f.get("players") != "multi" or r["mp"])
            and (f.get("char") or r["char"]) == r["char"] and r["rasc"] >= f.get("minAsc", 0)]


def col(run):
    return "A8+" if run["rasc"] >= 8 else "A0-7"


def won_count(fights, kind):
    return sum(f["type"] == kind and f["won"] for f in fights)


# -- Overview -------------------------------------------------------------------

def bucket(runs):
    wins, losses = [r for r in runs if r["won"]], [r for r in runs if not r["won"]]
    out = {"runs": len(runs), "wins": len(wins), "losses": len(losses),
           "total_min": sum(r["mins"] for r in runs), "median_min": median([r["mins"] for r in runs]),
           "total_gold": sum(r["gold"] for r in runs), "median_gold": median([r["gold"] for r in runs]),
           "total_elites_defeated": sum(won_count(r["fights"], "elite") for r in runs),
           "total_bosses_defeated": sum(won_count(r["fights"], "boss") for r in runs),
           "median_win_min": median([r["mins"] for r in wins]), "median_loss_min": median([r["mins"] for r in losses])}
    for side, group in (("win", wins), ("loss", losses)):
        elites = [won_count(r["fights"], "elite") for r in group]
        out[f"avg_{side}_elites"] = mean(elites)
        for key in ("cards", "relics", "strikes", "defends"):
            values = [r[key] for r in group]
            out[f"avg_{side}_{key}"] = mean(values)
            if key in ("cards", "relics"):
                out[f"median_{side}_{key}"] = median(values)
        if side == "win":
            for key, values in (("elites", elites), ("cards", [r["cards"] for r in group]),
                                ("relics", [r["relics"] for r in group])):
                out[f"min_win_{key}"] = min(values, default=None)
                out[f"max_win_{key}"] = max(values, default=None)
    return out


BOSS_GOLD = 75  # the smallest gold a won boss gives (EncounterModel.MinGoldReward: 100, 75 with Poverty)
UNSETTLED = ("lost run abandoned on a boss floor with no gold and no card reward: its run file cannot say "
             "whether the boss fell")


def boss_defeated(run, act):
    """Whether the act's boss fell: True, False, or None where the run file cannot settle it."""
    last = run["nodes"][-1]
    if run["won"] or act < last["act"]:
        return True
    if last["type"] != "boss":
        return False
    rewarded = last["card_rows"] or last["gold"] >= BOSS_GOLD
    if rewarded and (last["hp"] > 0 or run["abandoned"]):
        return True
    if not run["abandoned"]:
        return False
    if not last["max_hp"]:
        # Abandoned from the main menu: the save was made on entering the room (no turns) or after the
        # win (turns). HP is only written when the room is left or the run ends in game.
        return last["first_turns"] > 0
    # Abandoned in game: mid fight, or on the reward screen with nothing taken. Gold below the boss gold
    # was taken during the fight or on entry and counts as no sign of a win.
    return None if not last["gold"] else False


def check_overview_filter(t, name, view, runs):
    by_char = defaultdict(list)
    for r in runs:
        by_char[r["char"]].append(r)
    by_char["ALL"] = runs
    for char, cells in view["pivot"].items():
        for column, got in cells.items():
            want = [r for r in by_char.get(char, []) if column == "ALL" or col(r) == column]
            if not want:
                if got:
                    t.check(f"{name}: {char} {column} runs", got["runs"], 0)
                continue
            for key, value in bucket(want).items():
                t.check(f"{name}: {char} {column} {key}", (got or {}).get(key), value)
    months, ascs = defaultdict(lambda: [0, 0]), defaultdict(lambda: [0, 0])
    for r in runs:
        month = datetime.datetime.fromtimestamp(r["ts"]).strftime("%Y-%m")
        for store, key in ((months, (month, r["char"])), (ascs, (r["char"], r["rasc"]))):
            store[key][0] += 1
            store[key][1] += r["won"]
    page_months = {(m, c): [b["total"], b["wins"]] for m, chars in view["monthly"].items() for c, b in chars.items()}
    for key in sorted(set(months) | set(page_months)):
        t.check(f"{name}: month {key[0]} {key[1]} runs and wins", page_months.get(key), months.get(key))
    for char, bars in view["ascBars"].items():
        for asc, n, w in zip(bars["ascs"], bars["runs"], bars["wins"]):
            t.check(f"{name}: {char} ascension {asc} runs and wins", [n, w], ascs.get((char, asc), [0, 0]))
    check_boss(t, name, view["boss"], runs)
    check_rest(t, name, view, runs)
    check_bests(t, name, view["bests"], runs)
    check_fights(t, name, view["fights"], runs)


def check_boss(t, name, boss, runs):
    for act in (1, 2, 3):
        want = defaultdict(lambda: [0, 0])

        def mark(char, column, won):
            for c in (char, "ALL"):
                want[c, column][0] += 1
                want[c, column][1] += won

        for r in runs:
            fights = [f for f in r["fights"] if f["type"] == "boss" and f["act"] == act]
            if not fights:
                continue
            a10 = act == 3 and r["asc"] == 10
            mark(r["char"], col(r), fights[0]["won"] if a10 else fights[-1]["won"])
            mark(r["char"], "ALL", fights[-1]["won"])
            if a10:
                for column, fight in zip(("10-1", "10-2"), fights):
                    mark(r["char"], column, fight["won"])
        got = {(c, column): [b["reached"], b["won"]] for c, cells in boss[str(act)].items()
               for column, b in cells.items() if b["reached"]}
        for key in sorted(set(want) | set(got)):
            t.check(f"{name}: Act {act} boss, {key[0]} {key[1]} reached and won", got.get(key), want.get(key))


def check_rest(t, name, view, runs):
    rest, elites = defaultdict(lambda: [0, 0]), defaultdict(lambda: [0, 0])
    unsettled = Counter()
    for r in runs:
        for act in sorted({n["act"] for n in r["nodes"] if n["type"] == "boss" and n["act"] <= 3}):
            for choice in view["rest"]:
                cell = rest[choice, str(act), str(r["rest"][act, choice])]
                cell[0] += 1
                fell = boss_defeated(r, act)
                cell[1] += fell is True
                unsettled[choice, str(act), str(r["rest"][act, choice])] += fell is None
        beaten, seen = 0, set()
        for n in r["nodes"]:
            if n["type"] == "elite":
                beaten += n["hp"] > 0
            elif n["type"] == "boss" and n["act"] <= 3 and n["act"] not in seen:
                seen.add(n["act"])
                elites[str(n["act"]), str(beaten)][0] += 1
                elites[str(n["act"]), str(beaten)][1] += r["won"]
    got = {(c, a, k): [b["runs"], b["beat"]] for c, acts in view["rest"].items()
           for a, counts in acts.items() for k, b in counts.items()}
    for key in sorted(set(rest) | set(got)):
        shown, want = got.get(key), rest.get(key)
        if shown and want and shown[0] == want[0] and want[1] <= shown[1] <= want[1] + unsettled[key]:
            want = shown  # a run the file cannot settle may be counted either way
        t.check(f"{name}: rest {key[0]} x{key[2]} Act {key[1]} runs and boss beaten", shown, want)
    got = {(a, k): [b["runs"], b["wins"]] for a, counts in view["elites"].items() for k, b in counts.items()}
    for key in sorted(set(elites) | set(got)):
        t.check(f"{name}: Act {key[0]} boss after {key[1]} elites, runs and wins", got.get(key), elites.get(key))


def check_bests(t, name, bests, runs):
    runs = sorted(runs, key=lambda r: r["ts"])
    for char, got in bests.items():
        mine = [r for r in runs if char == "ALL" or r["char"] == char]
        t.check(f"{name}: {char} games played", got["gamesPlayed"], len(mine))
        for key, act in (("act1BossDeaths", 1), ("act2BossDeaths", 2), ("finalBossDeaths", 3)):
            fights = [[f for f in r["fights"] if f["type"] == "boss" and f["act"] == act] for r in mine]
            t.check(f"{name}: {char} {key}", got[key], sum(bool(x) and not x[-1]["won"] for x in fights))
        t.check(f"{name}: {char} elite deaths", got["eliteDeaths"],
                sum(bool(r["fights"]) and r["fights"][-1]["type"] == "elite" and not r["fights"][-1]["won"]
                    for r in mine))
        for tier, cell in got["tiers"].items():
            group = [r for r in mine if tier == "all" or tier == ("dread" if r["mode"] == "dread" else col(r))]
            t.check(f"{name}: {char} tier {tier} runs and wins", [cell["runs"], cell["wins"]],
                    [len(group), sum(r["won"] for r in group)])
            for side, mp in (("solo", False), ("multi", True)):
                part = [r for r in group if r["mp"] == mp]
                t.check(f"{name}: {char} tier {tier} {side}", [cell[side]["runs"], cell[side]["wins"]],
                        [len(part), sum(r["won"] for r in part)])
        counted = [r for r in mine if not r["assisted"]]
        wins = [r for r in counted if r["won"]]
        best = streak = 0
        for r in counted:
            streak = streak + 1 if r["won"] else 0
            best = max(best, streak)
        t.check(f"{name}: {char} longest and current streak", [got["longestStreak"], got["currentStreak"]],
                [best, streak])
        finals = [[f for f in r["fights"] if f["type"] == "boss" and f["act"] == 3] for r in wins]
        turns = [x[-1]["turns"] for x in finals if x and x[-1]["won"]]
        elites = [won_count(r["fights"], "elite") for r in wins]
        max_hp = [r["nodes"][-1]["max_hp"] for r in wins if r["nodes"]]
        for key, pick, values in (
                ("fastestWin", min, [r["mins"] for r in wins]), ("fewestElites", min, elites),
                ("mostElitesWin", max, elites), ("mostCards", max, [r["cards"] for r in wins]),
                ("fewestCards", min, [r["cards"] for r in wins]), ("mostRelics", max, [r["relics"] for r in wins]),
                ("fewestRelics", min, [r["relics"] for r in wins]), ("mostMaxHp", max, max_hp),
                ("fewestMaxHp", min, max_hp), ("mostFinalBossTurns", max, turns),
                ("fewestFinalBossTurns", min, turns)):
            t.check(f"{name}: {char} {key}", (got[key] or {}).get("value"), pick(values) if values else None)


def check_fights(t, name, table, runs):
    fights = defaultdict(list)
    for r in runs:
        for f in r["fights"]:
            fights[f["enc"], "ALL"].append(f)
            fights[f["enc"], col(r)].append(f)
    got = {(enc, column): s for enc, cells in table.items() for column, s in cells.items() if s}
    for key in sorted(set(fights) | set(got)):
        s, group = got.get(key), fights.get(key, [])
        if not s or not group:
            t.check(f"{name}: {key[0]} {key[1]} fights", (s or {}).get("runs", 0), len(group))
            continue
        wins, losses = [f for f in group if f["won"]], [f for f in group if not f["won"]]
        hp = sorted(f["hp"] for f in wins)
        want = {"runs": len(group), "wins": len(wins)}
        for side, part in (("", wins), ("loss_", losses)):
            for field, source in (("avg_hp", "hp"), ("avg_dmg", "dmg"), ("avg_cards", "cards"),
                                  ("avg_relics", "relics"), ("avg_potions", "potions")):
                want[side + field] = median([f[source] for f in part])
            want[side + "avg_turns"] = median([f["turns"] for f in part if f["turns"] > 0])
        want["low_wins_hp"] = median(hp[:max(1, int(len(wins) * 0.1 + 0.5))]) if wins else None
        for field, value in want.items():
            t.check(f"{name}: {key[0]} {key[1]} {field}", s.get(field), value)


def streaks_of(runs):
    best = current = wins = 0
    for r in runs:
        current = current + 1 if r["won"] else 0
        wins, best = wins + r["won"], max(best, current)
    return {"best": best, "current": current, "wins": wins, "runs": len(runs)}


def check_tracker(t, view, known):
    seen = set()
    for call in view["tracker"]:
        runs = [known[ts] for ts in call["ts"]]
        key = (runs[0]["char"], runs[0]["mp"])
        seen.add(key)
        what = f"ascension tracker {key[0]} {'multiplayer' if key[1] else 'solo'}"
        whole = sorted(r["ts"] for r in known.values() if r["mode"] == "standard" and (r["char"], r["mp"]) == key)
        t.check(f"{what}: runs counted", sorted(call["ts"]), whole)
        top = max(r["asc"] for r in runs)
        at_top = [r for r in runs if r["asc"] == top]
        won = [r for r in sorted(runs, key=lambda r: r["ts"]) if r["won"]]
        high = max(won, key=lambda r: r["asc"], default=None)
        t.check(what, call["got"], {
            "highestWin": high and {"value": high["asc"], "ts": high["ts"]}, "top": top,
            "topFirstTs": min(r["ts"] for r in at_top), "topWins": sum(r["won"] for r in at_top),
            "topLosses": sum(not r["won"] for r in at_top)})
    expected = {(r["char"], r["mp"]) for r in known.values() if r["mode"] == "standard"}
    t.check("ascension tracker: characters and modes shown", sorted(seen), sorted(expected))
    for k, call in enumerate(view["streaks"]):
        t.check(f"win streak {k}", call["got"], streaks_of([known[ts] for ts in sorted(call["ts"])]))


def overview_partial(player):
    t = Tally(player.slug)
    page, known = begin(player, t)
    if page is None:
        return t.value()
    unsettled = sum(boss_defeated(r, r["nodes"][-1]["act"]) is None for r in known.values() if r["nodes"])
    if unsettled:
        t.unjudged[UNSETTLED] += unsettled
    overview = page["overview"]
    for name, f in OVERVIEW_FILTERS.items():
        check_overview_filter(t, name, overview["filters"][name], shown(known, f))
    history = overview["filters"]["all runs shown"]["history"]
    total = re.match(r"([\d,]+) runs uploaded", history)
    t.check("runs uploaded", total and int(total[1].replace(",", "")), len(known))
    modes = {m.lower(): int(n.replace(",", "")) for n, m in re.findall(r"([\d,]+) ([A-Z]\w+)", history)}
    t.check("runs uploaded by mode", modes, dict(Counter(r["mode"] for r in known.values())))
    check_tracker(t, overview, known)
    by_seed = defaultdict(list)
    for r in sorted(known.values(), key=lambda r: r["ts"]):
        by_seed[r["seed"]].append(r["ts"])
    for ts, got in page["runs"]["runs"].items():
        seed = known[int(ts)]["seed"]
        seeds = by_seed[seed]
        want = [seeds.index(int(ts)) + 1, len(seeds)] if seed and len(seeds) > 1 else None
        t.check(f"{ts} attempt on the seed", got["attempt"], want)
    return t.value()


RULES = [
    Rule("page_overview", "Overview and run list figures",
         "run files, added again; node runs the page's own functions", partial=overview_partial, finish=finish,
         needs=PAGE_FILES, least=540_000),
]
