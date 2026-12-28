"""Check that the published numbers match what the game's run file, or the mod's event log, says.

    python tools/check_published.py --data DIR [--out FILE] [--rule NAME] [--since YYYY-MM-DD]
    python tools/check_published.py --diff OLD NEW [--out FILE]

DIR is read only and holds raw/<account>/*.gz (uploaded run files, one JSON per line),
ids/<account>.json.gz ({"slug": ...}) and users/ (the published month files and _stats.json.gz).
The account folder names are private: nothing here prints them or writes them to the output.

Each rule below works a figure out from the source on its own and compares it with the published
one. No page or ingest code is imported (no run.py, handler.py, records.py): a shared definition
would agree with itself. A failure with no written exception makes the exit code 1; there is no
percentage threshold.

A log can be missing events, and a count from such a log proves nothing. A solo run whose energy
does not add up on a turn without auto-plays is reported as "unproven", and a co-op log with no
seat numbers as "no seats": neither passes nor fails its turn records.

Known gaps: retried fights are removed from a log with derive_telemetry.public_events, the one
piece shared with the site, so a mistake there is invisible here. Where one run was uploaded more
than once, the copy whose result, floor count and minutes match the page is the one compared. A
figure the check reads wrong in the same way the site does is not caught either.

--diff compares two published folders (each a users/ folder or a folder holding one) and lists
every changed value as run, field, old, new. Exit 1 when anything changed.
"""
import argparse
import datetime
import gzip
import json
import os
import re
import sys
from collections import Counter, defaultdict
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(Path(__file__).resolve().parent), str(ROOT / "tools" / "power_curve")]
from cpu_affinity import avoid_cpu0  # noqa: E402
from derive_telemetry import public_events  # noqa: E402
from game_builds import build_key  # noqa: E402
from game_data_resolver import Resolver  # noqa: E402

MONTHS = "????-??.json.gz"
ASSISTED_MODS = {"spireadvisor", "speedx"}  # auto-play mods: left out of every site-wide figure
UNCOUNTED_MODES = ("daily", "blitz", "custom")  # site totals count these in allRuns only
# Relics and events whose own screen offers cards (game source: Models/Relics/LeadPaperweight.cs,
# HeftyTablet.cs, MassiveScroll.cs; Models/Events/RoomFullOfCheese.cs, BrainLeech.cs).
CHOICE_RELICS = {"RELIC.LEAD_PAPERWEIGHT", "RELIC.HEFTY_TABLET", "RELIC.MASSIVE_SCROLL"}
CHOICE_EVENTS = {"EVENT.ROOM_FULL_OF_CHEESE", "EVENT.BRAIN_LEECH"}
NOT_CHOSEN_TYPES = ("Curse", "Status", "Quest")  # handed over, never picked from a screen
# Any text after the dot: mod content uses hyphens and other characters the game's own IDs do not.
GAME_ID = re.compile(r'"((?:CARD|RELIC|CHARACTER)\.[^"\\]+)"')
EVENT_ID = re.compile(r'"(EVENT\.[^"\\]+)"')


# -- Reading ------------------------------------------------------------------

def read_gz(path):
    with gzip.open(path, "rt", encoding="utf-8") as f:
        return json.load(f)


def number(v):
    return v if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def ids(items, key="id"):
    return [x.get(key) for x in items or [] if isinstance(x, dict) and x.get(key)]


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
            known |= set(read(events))
        return cls({k: v.get("type") for k, v in cards.items()}, frozenset(known))

    def unknown_in(self, doc):
        """Content IDs of a run that the game data does not have."""
        found = set(GAME_ID.findall(json.dumps(doc.get("players") or [])))
        if any(k.startswith("EVENT.") for k in self.known):
            found |= set(EVENT_ID.findall(json.dumps(doc.get("map_point_history") or [])))
        return found - self.known


def log_facts(log, seat, solo):
    """Most cards played by hand in one turn and most energy in one turn (the energy the turn
    opened with plus what was gained after that), for one seat. None where the log cannot say.
    "unjudged" names why the log cannot prove a count at all."""
    plays, opened, gained, spent, left = Counter(), {}, Counter(), Counter(), {}
    indexed = False  # only logs with playIndex tell a replayed card from a second play
    auto, seats = set(), False
    for e in public_events(log):
        a, k = e.get("a") or {}, e.get("k")
        turn = (e.get("f"), e.get("t"))
        seats = seats or a.get("sourceSlot") is not None or a.get("targetSlot") is not None
        if k == "play1" and (a.get("sourceSlot") or 0) == seat:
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
    return {"cards": max(plays.values(), default=0) if indexed else None,
            "energy": max((v + gained[t] for t, v in opened.items()), default=0) if opened else None,
            "unjudged": unjudged}


# -- One run ------------------------------------------------------------------

class NotJudged(Exception):
    """The source cannot prove this figure either way."""


class Run:
    """One published run beside its source copy."""

    def __init__(self, pub, doc, seat, log, game):
        self.pub, self.doc, self.log, self.game = pub, doc, log, game
        players = doc.get("players") or [{}]
        self.player = players[seat] if seat < len(players) else {}
        self.nodes = nodes_of(doc)
        self.stats = []
        for n in self.nodes:
            s = n.get("player_stats") or []
            self.stats.append(s[seat] if seat < len(s) and isinstance(s[seat], dict) else {})
        self.timeline = pub.get("timeline") or []
        self.fight_nodes = [i for i, n in enumerate(self.nodes) if n.get("map_point_type") in ("elite", "boss")]

    def fights(self):
        """(node index, fight number, published fight) for each elite and boss."""
        return [(n, k, f) for k, (n, f) in enumerate(zip(self.fight_nodes, self.pub.get("fights") or []))]


def differs(field, published, expected):
    return [] if published == expected else [(field, published, expected)]


def fight_count(run):
    return differs("fights (count)", len(run.pub.get("fights") or []), len(run.fight_nodes))


# Each rule returns (items checked, [(field, published, expected)]).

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


def rule_choice_pick(run):
    """A card taken from a choose-a-card screen shows on its floor as taken."""
    checked, bad = 0, []
    for n, (node, s) in enumerate(zip(run.nodes, run.stats)):
        if n >= len(run.timeline) or run.timeline[n].get("type") == "shop":
            continue
        room = (node.get("rooms") or [{}])[0].get("model_id")
        if not (CHOICE_RELICS & set(ids(_picked(s, "relic_choices"), "choice")) or room in CHOICE_EVENTS):
            continue
        if len(_picked(s, "card_choices")) == len(s.get("card_choices") or []):
            continue  # no turned-down card listed: the file records no screen, the card may be a hand-out
        flagged = Counter((c.get("card") or {}).get("id") for c in _picked(s, "card_choices"))
        floor = run.timeline[n]
        shown = Counter((floor.get("cardsRewarded") or []) + (floor.get("cardsBought") or []))
        taken = Counter(c for c in ids(s.get("cards_gained"))
                        if run.game.card_types.get(c) not in NOT_CHOSEN_TYPES)
        for card, count in (taken - flagged).items():
            checked += 1
            if shown[card] < count + flagged[card]:
                where = "skipped" if card in (floor.get("cardsSkipped") or []) else "missing"
                bad.append((f"timeline[{n}].cardsRewarded", where, card))
    return checked, bad


def _held_before(run, gained, lost, start):
    held, out = start, []
    for s in run.stats:
        out.append(held)
        held += gained(s) - lost(s)
    return out


def rule_potions(run):
    """Potions held going into an elite or boss: picked up, less used and thrown away."""
    before = _held_before(run, lambda s: len(_picked(s, "potion_choices")),
                          lambda s: len(s.get("potion_used") or []) + len(s.get("potion_discarded") or []), 0)
    bad = fight_count(run)
    for n, k, fight in run.fights():
        bad += differs(f"fights[{k}].potions", fight.get("potions"), before[n])
    return len(run.fight_nodes), bad


def rule_fight_relics(run):
    """Relics held going into an elite or boss. Relics with no recorded pick count from the start."""
    picked = lambda s: len([x for x in _picked(s, "relic_choices") if x.get("choice")])
    removed = lambda s: len(s.get("relics_removed") or [])
    start = len(ids(run.player.get("relics"))) + sum(removed(s) - picked(s) for s in run.stats)
    before = _held_before(run, picked, removed, start)
    bad = fight_count(run)
    for n, k, fight in run.fights():
        bad += differs(f"fights[{k}].relics", fight.get("relics"), before[n])
    return len(run.fight_nodes), bad


def rule_fight_result(run):
    """An elite or boss is lost only where the run ended with this player at 0 HP."""
    bad = fight_count(run)
    for n, k, fight in run.fights():
        ended_here = n == len(run.nodes) - 1 and not run.pub.get("won")
        hp = number(run.stats[n].get("current_hp"))
        bad += differs(f"fights[{k}].won", fight.get("won"), not (ended_here and not (hp or 0) > 0))
    return len(run.fight_nodes), bad


def _turn_record(run, key, fact):
    records = run.pub.get("records")
    if not records or run.log is None:
        return 0, []
    if run.log["unjudged"]:
        raise NotJudged(run.log["unjudged"])
    want = run.log[fact]
    if want is None:
        return 0, []
    shown = (records.get(key) or {}).get("n")
    if shown is None and (fact == "energy" or not want):
        return 0, []  # the page says "not recorded", or there is nothing to show
    return 1, differs(f"records.{key}.n", shown, want)


def rule_cards_turn(run):
    return _turn_record(run, "cardsInTurn", "cards")


def rule_energy_turn(run):
    return _turn_record(run, "energyInTurn", "energy")


def abandoned_in_fight(run, field, published, expected):
    """Abandoned runs are losses: the elite or boss the player quit in is stored as lost."""
    m = re.match(r"fights\[(\d+)\]\.won", field)
    return bool(m and run.doc.get("was_abandoned") and published is False
                and run.fight_nodes[int(m.group(1))] == len(run.nodes) - 1)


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
    Rule("potions_held", "fights[].potions", "potion_choices, potion_used, potion_discarded", rule_potions),
    Rule("relics_held", "fights[].relics", "players[].relics, relic_choices, relics_removed", rule_fight_relics),
    Rule("fight_result", "fights[].won", "current_hp on the run's last node", rule_fight_result,
         (("abandoned run, the fight it was quit in", abandoned_in_fight),)),
    Rule("cards_in_turn", "records.cardsInTurn", "log play1 events", rule_cards_turn),
    Rule("energy_in_turn", "records.energyInTurn", "log turn0 and energy+ events", rule_energy_turn),
    Rule("site_totals", "users/_stats.json.gz", "a count of the published runs"),
]
BY_NAME = {r.name: r for r in RULES}


# -- Site totals --------------------------------------------------------------

def add_to_totals(t, pub):
    """One published run into a flat {path: number} count of what the site-wide stats hold."""
    mods = pub.get("mods") or []
    if pub.get("floor") in (0, 1, 2) or any(str(m.get("id") or "").strip().lower() in ASSISTED_MODS for m in mods):
        return
    t["allRuns"] += 1
    if pub.get("mode") in UNCOUNTED_MODES:
        return
    mode, won, char = "multi" if pub.get("mp") else "solo", bool(pub.get("won")), pub.get("char") or "UNKNOWN"
    t[f"{mode}.runs"] += 1
    t[f"{mode}.wins"] += won
    t[f"{mode}.minutes"] += pub.get("mins") or 0
    pairs = [("chars", char)]
    pairs += [("cards", i) for i in {c.get("id") for c in pub.get("finalDeck") or []} if i]
    pairs += [("relics", i) for i in {c.get("id") for c in pub.get("finalRelics") or []} if i]
    for kind, key in pairs:
        t[f"{mode}.{kind}.{key}.runs"] += 1
        t[f"{mode}.{kind}.{key}.wins"] += won
    for card, offers in (pub.get("cardsOffered") or {}).items():
        t[f"{mode}.picks.{char}.{card}.offers"] += len(offers)
        t[f"{mode}.picks.{char}.{card}.picked"] += sum(bool(o.get("picked")) for o in offers)
    fights = pub.get("fights") or []
    if not won and fights and fights[-1].get("won") is False and fights[-1].get("enc"):
        t[f"{mode}.killers.{fights[-1]['enc']}"] += 1


def published_totals(stats):
    """The same flat count, read from _stats.json.gz."""
    t = Counter(allRuns=stats.get("allRuns", 0))
    for mode in ("solo", "multi"):
        m = stats.get(mode) or {}
        for k in ("runs", "wins", "minutes"):
            t[f"{mode}.{k}"] = m.get(k, 0)
        for kind in ("chars", "cards", "relics"):
            for key, (runs, wins) in (m.get(kind) or {}).items():
                t[f"{mode}.{kind}.{key}.runs"], t[f"{mode}.{kind}.{key}.wins"] = runs, wins
        for enc, n in (m.get("killers") or {}).items():
            t[f"{mode}.killers.{enc}"] = n
        for char, kinds in (m.get("picks") or {}).items():
            for card, q in (kinds.get("cards") or {}).items():
                t[f"{mode}.picks.{char}.{card}.picked"] = q[0]
                t[f"{mode}.picks.{char}.{card}.offers"] = q[4] if len(q) > 4 else 0
    return t


# -- Running ------------------------------------------------------------------

def published_runs(data, slug):
    """[(ts, run)] of one profile, every copy, so a run published twice is seen."""
    return [(r.get("ts"), r) for path in sorted((data / "users" / slug).glob(MONTHS)) for r in read_gz(path)["runs"]]


def raw_runs(data, account, wanted):
    """{ts: [copies]} of one account's uploads, and {ts: log} of the newest upload that holds
    a log for a run in `wanted`."""
    copies, logs = defaultdict(list), {}
    for path in sorted((data / "raw" / account).glob("*.gz"), reverse=True):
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
                if log and ts in wanted and ts not in logs:
                    logs[ts] = log
                if doc not in copies[ts]:
                    copies[ts].append(doc)
    return copies, logs


def check_player(data, account, slug, game, rule_names, since):
    """Every rule over one player. account is None for a profile with no uploads, slug None for
    uploads with no profile."""
    checked, passed, found, totals = Counter(), Counter(), [], Counter()
    pubs = published_runs(data, slug) if slug else []
    for _, pub in pubs:
        add_to_totals(totals, pub)
    by_ts = dict(pubs)
    name = slug or "no-profile"
    copies, logs = raw_runs(data, account, by_ts.keys()) if account else ({}, {})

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
            if any(game.unknown_in(d) for d in docs):
                reason = "held: content the game data does not have"
            elif all(type(d.get("ascension")) is not int for d in docs):
                reason = "refused: no ascension"
            else:
                reason = None
            note("completeness", ts, docs[0].get("build_id"), "runs", "not published", "published", reason)

    for ts, pub in by_ts.items():
        if ts not in copies or not wanted_time(ts):
            continue
        mins = lambda d: round((d.get("run_time") or 0) / 60, 1)
        doc = max(copies[ts], key=lambda d: (bool(d.get("win")) == pub.get("won"),
                                             len(nodes_of(d)) == pub.get("floor"), mins(d) == pub.get("mins")))
        seat = seat_of(doc, account)
        run = None
        if seat is not None:
            need_log = ts in logs and pub.get("records") and {"cards_in_turn", "energy_in_turn"} & rule_names
            facts = log_facts(logs[ts], seat, len(doc.get("players") or []) <= 1) if need_log else None
            run = Run(pub, doc, seat, facts, game)
        for rule in (BY_NAME[r] for r in rule_names):
            if not rule.fn:
                continue
            if run is None:
                checked[rule.name] += 1
                note(rule.name, ts, pub.get("build"), "players", "published", "uploader not in the run")
                continue
            try:
                n, bad = rule.fn(run)
            except NotJudged as why:
                note(rule.name, ts, pub.get("build"), rule.field, None, None, unjudged=str(why))
                continue
            if not n and not bad:
                continue  # nothing in this run for the rule
            checked[rule.name] += 1
            if not bad:
                passed[rule.name] += 1
            for field, published, expected in bad:
                reason = next((why for why, test in rule.exceptions if test(run, field, published, expected)), None)
                note(rule.name, ts, pub.get("build"), field, published, expected, reason)
    return checked, passed, found, totals


def _job(job):
    try:
        return check_player(*job)
    except Exception as e:  # the message may hold a path with a private folder name: report the type only
        tb = e.__traceback__
        while tb.tb_next:
            tb = tb.tb_next
        raise RuntimeError(f"a player's check failed: {type(e).__name__} at line {tb.tb_lineno}") from None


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


def check(data, game, rule_names=None, since=None, workers=0):
    """(checked, passed, found) by rule. An entry of found is a failure unless it carries an
    "exception" that explains it or an "unjudged" reason why nothing could be proven."""
    data = Path(data)
    names = set(rule_names or BY_NAME)
    jobs = [(data, account, slug, game, names, since) for account, slug in players(data)]
    if workers > 1:
        with ProcessPoolExecutor(workers, initializer=avoid_cpu0) as pool:
            results = list(pool.map(_job, jobs))
    else:
        results = [_job(j) for j in jobs]
    checked, passed, found, totals = Counter(), Counter(), [], Counter()
    for c, p, f, t in results:
        checked += c
        passed += p
        found += f
        totals.update(t)
    if "site_totals" in names and since is None:  # totals are all-time: not checkable for part of it
        site = published_totals(read_gz(data / "users" / "_stats.json.gz"))
        for key in sorted(set(site) | set(totals)):
            checked["site_totals"] += 1
            got, want = site[key], totals[key]
            if abs(got - want) <= (0.5 if key.endswith("minutes") else 0):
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
    return "\n".join(lines), any(unexplained.values())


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
    ap.add_argument("--since", help="only runs started on or after this date (YYYY-MM-DD, UTC); skips site_totals")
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
    if since is not None:
        names.discard("site_totals")
    avoid_cpu0()
    checked, passed, found = check(args.data, Game.load(), names, since, max(1, min((os.cpu_count() or 2) - 1, 11)))
    out.write_text(json.dumps([{**f, "run": f["run"] if f["ts"] is None else f"{f['run']} {f['ts']}"}
                               for f in found]), encoding="utf-8")
    text, failed = report(names, checked, passed, found)
    print(text)
    print(f"\nevery failure: {out}")
    if not checked:
        print("nothing was checked")
        return 1
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
