"""Per-run rules on the mod's event log.

Each figure is added up again from the raw events (retried fights removed, by the shared
derive_telemetry.public_events that run.events already uses) and compared with the published one.
A fight is judged only when its log can prove the figure:
- it ends with `fight1`, or it is the log's last fight (the run ended in it);
- it holds no `err` event and the mod's logHealth does not list it;
- no turn of it was taken back (the facts in run.log), since the site publishes a rebuilt version;
- its encounter can be told apart from the run file's other fights of the same name.

Events after a fight's `fight1` belong to the floor, not the fight. A turn is a seat's own `turn0`.

Not covered here: the per-player damage split of a multiplayer fight (damageBySlot), which is being
fixed separately. Card list prices and junk come from the run's own build's game data.
"""
import copy
import re
from collections import Counter, defaultdict
from functools import lru_cache
from pathlib import Path

import fight_hp
from derive_telemetry import public_events
from number_checks.base import COMPARED, NotJudged, Rule, differs

ROOT = Path(__file__).resolve().parents[2]
SENTINEL = 1_000_000  # the game's "infinite" HP (Waterfall Giant logs a billion)
PET_NAMES = ("Osty", "Byrdpip", "Paels Legion")
# Powers the game types as Debuff (Models/Powers/*Power.cs, `PowerType Type => PowerType.Debuff`).
DEBUFFS = frozenset(f"POWER.{n}_POWER" for n in """
    AEONGLASS_DOMINION AMNESIA BIASED_COGNITION BORROWED_TIME CHAINS_OF_BINDING CONFUSED CONQUEROR
    CONSTRICT DAMPEN DEBILITATE DEMISE DISINTEGRATION DISLIKE_YOU DOOM ENCORE FLANKING FRAIL HANG HEX
    IMBALANCED INSATIABLE_DOMINION KNOCKDOWN LAGAVULIN_MATRIARCH_DOMINION MAGIC_BOMB MIND_ROT
    NEUROSURGE NO_BLOCK NO_DRAW NO_ENERGY_GAIN OBLIVION PLOW POISON RINGING SHRIEK SHRINK SIC_EM SLOTH
    SLOW SMOGGY STRANGLE SURROUNDED TAG_TEAM TAINTED TANGLED TENDER THE_GAMBIT VULNERABLE WASTE_AWAY
    WEAK WRAITH_FORM YOU_ARE_MINE""".split())
# Counter powers that may go negative, and are a debuff when they do (PowerModel.GetTypeForAmount).
SIGNED_DEBUFFS = frozenset(f"POWER.{n}_POWER" for n in ("DEXTERITY", "FOCUS", "SHRIEK", "SHRINK", "STRENGTH"))
_NEEDS = ("tools/number_checks/*.py", "tools/power_curve/derive_telemetry.py", "tools/power_curve/fight_hp.py",
          "tools/power_curve/concoct_checked.json", "tools/game_data_resolver.py", "tools/game_builds.py", "tools/pck_root.py")
_MEASURED = ("infra/lambda/ingest/measured.py", "infra/lambda/ingest/records.py", "infra/lambda/ingest/handler.py")


def enemy_hit(a, pets):
    """Whether a hit on a creature other than the player landed on an enemy: the game's own flag,
    or for logs from before it was written, any creature that is not a pet."""
    return a.get("enemy", a.get("t") not in pets) is True


def pets_of(fight):
    """The fight's pet names: the game's own, and any a player renamed or the game translated, seen
    as a creature that enemies hit and no player or known pet did. A snapshot names Osty in any
    language by his Die For You power; without it, what only he attacked would read as a pet."""
    own, hits = set(PET_NAMES), []
    for e in fight.events:
        k, a = e.get("k"), e.get("a") or {}
        if k == "snap":
            own.update(c.get("c") for c in a.get("creatures") or []
                       if "POWER.DIE_FOR_YOU_POWER" in (c.get("pow") or {}))
        elif k == "hit" and a.get("t") != "P":
            hits.append((a.get("by"), a.get("t")))
    by_player = {t for by, t in hits if by == "P" or by in own}  # a pet's attacks are the player's side too
    by_others = {t for by, t in hits if by != "P" and by not in own and by not in ("", t)}
    return own | (by_others - by_player)


def whole(v):
    return v if type(v) is int else 0


def seat_value(v, size):
    return v if type(v) is int and 0 <= v < size else None


# -- game data ----------------------------------------------------------------

@lru_cache(maxsize=1)
def _resolver():
    from game_data_resolver import Resolver
    return Resolver(ROOT)


@lru_cache(maxsize=64)
def card_table(build):
    """(costs, junk ids) of the run's build, or None for a build with no game data."""
    resolver = _resolver()
    _, snapshot, _ = resolver.build_data(build)
    if snapshot is None:
        return None
    cards = resolver.card_data(snapshot)
    junk = frozenset(cid for cid, c in cards.items() if c.get("type") in ("Status", "Curse")
                     or c.get("rarity") in ("Status", "Curse"))
    # The page's list price: junk and Unplayable cards are worth nothing to the deck, an X card 3.
    costs = {cid: 0 if cid in junk or "Unplayable" in (c.get("keywords") or []) else
             3 if c.get("costsX") else max(c.get("energy") or 0, 0) for cid, c in cards.items()}
    return costs, junk


# Why a fight's log cannot prove a figure (why_not). The recorder missing something (LISTED, ERRED) is
# what stops the site's parser rewriting a fight's undone turns.
LISTED = "the mod's log health lists the fight as incomplete"
ERRED = "the fight holds a recorder error"
CUT_OFF = "the fight was cut off in the log"


# -- one walk of the log ------------------------------------------------------

class Fight:
    def __init__(self, events, after, before=()):
        self.before = before  # since the last fight1: the floor's events ahead of its fight0 are here
        self.events, self.after = events, after  # after: up to the next fight0, past this fight1
        self.f = events[0].get("f")
        self.enc = (events[0].get("a") or {}).get("enc")
        self.closed = events[-1].get("k") == "fight1"


def fights_of(run):
    """The log's public fights in order, walked once per run and kept on it."""
    cached = run.__dict__.get("_nc_fights")
    if cached is None:
        groups, before = [], []
        for e in run.events:
            if e.get("k") == "fight0":
                groups.append(([e], [], before))
                before = []
            elif groups and groups[-1][0][-1].get("k") != "fight1":
                groups[-1][0].append(e)
                if e.get("k") == "fight1":
                    before = []
            else:
                before.append(e)
                if groups:
                    groups[-1][1].append(e)
        cached = run.__dict__["_nc_fights"] = [Fight(*g) for g in groups]
    return cached


def page_run(run):
    """The run with the log the page was read from. Each upload is parsed from its own log, so a
    later, shorter one (a reload starts the log afresh and replays the fight) replaces what the
    fuller one showed; records.events, its number of public events, says which it was."""
    cached = run.__dict__.get("_nc_page")
    if cached is None:
        cached = run
        want = (run.pub.get("records") or {}).get("events")
        if run.log is not None and want is not None and want != len(run.events):
            for i in reversed(range(len(run.other_logs))):
                events = public_events(run.other_logs[i][1])
                if len(events) == want:
                    cached = copy.copy(run)
                    for key in [k for k in cached.__dict__ if k.startswith("_nc_")]:
                        del cached.__dict__[key]
                    cached.__dict__.update(raw_log=run.other_logs[i][1], events=events, log=run.other_facts[i])
                    break
        run.__dict__["_nc_page"] = cached
    return cached


def rows_lost(run, page):
    """Floors whose fight only the fuller log holds, so the page has no row for it."""
    if page is run:
        return []
    shown = {row.get("floor") for row in run.pub.get("measured") or []}
    lost = {f.enc for f in fights_of(run)} - {f.enc for f in fights_of(page)} - {None}
    return [n for n in range(1, len(run.nodes) + 1) if n not in shown and floor_encounter(run, n) in lost]


def why_not(run, fight):
    """Why a fight's log cannot prove a figure, or None."""
    state = run.__dict__.get("_nc_state")
    if state is None:
        facts = run.log or {}
        undone = {f for (_, _, _, taken), f in zip(facts.get("gained") or [], facts.get("numbers") or []) if taken}
        mod = run.doc.get("slay_my_stats_mod")
        health = mod.get("logHealth") if isinstance(mod, dict) else None
        listed = health.get("incompleteFights") if isinstance(health, dict) else None
        starts = [e.get("q") for e in sorted((e for e in run.raw_log if isinstance(e, dict)),
                                             key=lambda e: e.get("q", 0)) if e.get("k") == "fight0"]
        flagged = {starts[n] for n in listed or [] if type(n) is int and 0 <= n < len(starts)}
        state = run.__dict__["_nc_state"] = undone, flagged
    undone, flagged = state
    if fight.events[0].get("q") in flagged:
        return LISTED
    if any(e.get("k") == "err" for e in fight.events):
        return ERRED
    if not fight.closed and fight is not fights_of(run)[-1]:
        return CUT_OFF
    if fight.f in undone or replayed_card(fight):
        return "a turn of the fight was taken back"
    return None


def replayed_card(fight):
    """Whether a card played out of the fight (a Power: from Play to no pile) is played by hand again
    with nothing of that name having moved back into a pile, which only an undone play explains."""
    found = fight.__dict__.get("replayed")
    if found is None:
        found, played, gone = False, None, {}  # gone: (seat, instance): card
        for e in fight.events:
            k, a = e.get("k"), e.get("a") or {}
            if k == "play1" and a.get("instance") is not None:
                played = a.get("sourceSlot"), a["instance"]
                found = found or a.get("auto") is False and a.get("playIndex") == 0 and played in gone
                card = a.get("card")
            elif k == "pile" and a.get("from") == "Play" and a.get("to") == "":
                if played and a.get("card") == card:
                    gone[played] = card
            elif k == "pile" and a.get("to") and a.get("to") != "Play":
                gone = {key: name for key, name in gone.items() if name != a.get("card")}
        fight.__dict__["replayed"] = found
    return found


def stops_short(run, fight, floor):
    """Whether the log ends before the fight did: it has no fight1, and a seat's HP as last logged
    is not what the run file says the floor ended on (no HP logged at all, though the run file has
    damage on the floor, counts too)."""
    if fight.closed:
        return False
    stats = run.nodes[floor - 1].get("player_stats") or []
    solo = party_of(run) <= 1
    for seat, entry in enumerate([stats[run.seat]] if solo and run.seat < len(stats) else stats):
        hp = None
        for e in fight.events:
            a = e.get("a") or {}
            if e.get("k") == "hp" and a.get("c") == "P" and (solo or a.get("targetSlot") == seat):
                hp = a.get("hp")
        end = entry.get("current_hp")
        if (hp is not None and end is not None and hp != end) or (hp is None and entry.get("damage_taken")):
            return True
    return False


def floor_encounter(run, floor):
    node = run.nodes[floor - 1] if type(floor) is int and 0 < floor <= len(run.nodes) else {}
    found = [r.get("model_id") for r in node.get("rooms") or []
             if str(r.get("model_id")).startswith("ENCOUNTER.")]
    return found[0] if len(found) == 1 else None


def rows_of(run):
    """[(row, fight or None, why)] of the published rows, each with its fight in the log."""
    cached = run.__dict__.get("_nc_rows")
    if cached is None:
        by_enc, floors = defaultdict(list), defaultdict(list)
        for fight in fights_of(run):
            by_enc[fight.enc].append(fight)
        for n in range(1, len(run.nodes) + 1):
            floors[floor_encounter(run, n)].append(n)
        cached = []
        for row in run.pub.get("measured") or []:
            enc = floor_encounter(run, row.get("floor"))
            logged = by_enc.get(enc) or []
            if enc is None or not logged:
                cached.append((row, None, "the row's fight cannot be found in the log"))
            elif len(logged) != len(floors[enc]):
                cached.append((row, None, "the run file and the log disagree on how often the fight was met"))
            else:
                fight = logged[floors[enc].index(row["floor"])]
                why = why_not(run, fight)
                if not why and stops_short(run, fight, row["floor"]):
                    why = "the log stops before the fight ended"
                cached.append((row, fight, why))
        run.__dict__["_nc_rows"] = cached
    return cached


def judged(run):
    """The rows a log can prove, and the reasons for the others."""
    if run.log is None or not run.pub.get("measured"):
        return [], []
    rows = rows_of(run)
    return [(row, fight) for row, fight, why in rows if not why], [why for _, _, why in rows if why]


def party_of(run):
    return len(run.doc.get("players") or [])


def seated(fight):
    """Whether the fight's turns name their seats; older multiplayer logs name none."""
    return any("targetSlot" in (e.get("a") or {}) for e in fight.events if e.get("k") == "turn0")


# -- sums of one fight ---------------------------------------------------------

def sums(run, fight):
    """Everything the log adds up for one fight, walked once."""
    out = fight.__dict__.get("sums")
    if out is not None:
        return out
    size = max(party_of(run), 1)
    solo = size == 1
    turns = [set() for _ in range(size)]
    opened = 0  # turn0 events, solo turns
    sides = extras = 0  # the game's own starts of a player turn, and extra turns (they have no side0)
    draws, plays, spent, drawn = [0] * size, [[] for _ in range(size)], [0] * size, [[] for _ in range(size)]
    entered, stars, enemy_sides = [], 0, 0
    taken = [0] * size      # HP enemy hits took plus a killing blow's overkill, per seat hit
    blocked = [0] * size    # block enemy hits used up
    any_taken = [0] * size  # HP any hit took
    any_blocked = [0] * size
    lost = [0] * size       # HP the hp events say a seat lost
    final = {}              # seat: the HP loss that left it at 0
    hit_damage, over = 0, []
    unanswered = Counter()  # enemy hits on a seat that no recv has repeated yet
    pets = pets_of(fight)
    hp_drop, friends = [], set()
    gone = set()  # enemies the game keeps standing as dead bodies, at an "infinite" HP
    for e in fight.events:
        k, a = e.get("k"), e.get("a") or {}
        s = 0 if solo else seat_value(a.get("targetSlot"), size)
        if k == "side0" and a.get("side") == "Player":
            sides += 1
        elif k == "extra":
            extras += 1
        if k == "turn0":
            opened += 1
            if s is not None and whole(a.get("turn")):
                turns[s].add(a["turn"])
        elif k == "draw1" and s is not None:
            draws[s] += 1
            drawn[s].append(a.get("card"))
        elif k == "enter":
            entered.append(a.get("card"))
        elif k in ("play1", "eps"):
            p = 0 if solo else seat_value(a.get("sourceSlot"), size)
            if p is None:
                continue
            if k == "play1":
                plays[p].append(a.get("card"))
            else:
                spent[p] += whole(a.get("n"))
        elif k == "star":
            stars += max(whole(a.get("n")), 0)
        elif k == "side0" and a.get("side") == "Enemy" and (opened or sides):
            enemy_sides += 1
        elif k == "hit" and a.get("t") == "P":
            if s is None:
                continue
            unb, blk = whole(a.get("unb")), whole(a.get("blk"))
            if not (0 <= unb < SENTINEL and 0 <= blk < SENTINEL):
                continue
            any_taken[s] += unb
            any_blocked[s] += blk
            if a.get("by") != "P":
                taken[s] += unb + whole(a.get("ovk"))  # only a killing blow has overkill
                blocked[s] += blk
                unanswered[_result(a, s)] += 1
        elif k == "recv" and a.get("t") == "P" and a.get("by") != "P" and s is not None:
            # A damage result is logged as a hit, a recv or both (a killing blow has no recv): count it once.
            if unanswered[_result(a, s)]:
                unanswered[_result(a, s)] -= 1
            else:
                taken[s] += whole(a.get("unb")) + whole(a.get("ovk"))
                blocked[s] += whole(a.get("blk"))
        elif k == "hit":
            if a.get("targetId", a.get("t")) in gone:
                continue
            if enemy_hit(a, pets):
                hit_damage += whole(a.get("unb"))
                if a.get("by") == "P":
                    over.append(whole(a.get("ovk")))
            else:
                friends.add(a.get("targetId", a.get("t")))
        elif k == "hp":
            d = whole(a.get("d"))
            if a.get("c") != "P" and (abs(d) >= SENTINEL or whole(a.get("hp")) >= SENTINEL):
                gone.add(a.get("targetId", a.get("c")))
                continue
            if a.get("targetId", a.get("c")) in gone and a.get("c") != "P":
                continue
            if a.get("c") == "P":
                if s is not None and d < 0:
                    lost[s] -= d
                    if a.get("hp") == 0:
                        final[s] = -d
            elif d < 0 and -d < SENTINEL:
                hp_drop.append((a.get("targetId", a.get("c")), a.get("c"), -d))
    out = fight.__dict__["sums"] = {
        "size": size, "turns": turns, "opened": opened, "missed": solo and sides > opened - extras, "draws": draws, "plays": plays, "spent": spent,
        "drawn": drawn, "entered": entered, "stars": stars, "enemy_sides": enemy_sides,
        "taken": taken, "blocked": blocked, "any_taken": any_taken, "any_blocked": any_blocked, "lost": lost, "final": final,
        "hit_damage": hit_damage, "over": over,
        "hp_damage": sum(d for who, name, d in hp_drop if who not in friends and name not in pets),
    }
    return out


def _result(a, seat):
    """What a hit and the recv that repeats it share."""
    return (seat, a["damageId"]) if a.get("damageId") else (seat, a.get("by"), a.get("blk"), a.get("unb"))


# -- what a row must hold --------------------------------------------------------

def support_recorded(run, fight):
    """Whether the fight's log records support for every seat: the recorder says so as the fight
    opens, and the fight ran to its end."""
    a = fight.events[0].get("a") or {}
    return party_of(run) > 1 and a.get("support") == 1 and a.get("damageSlots") == party_of(run) \
        and fight.events[-1].get("k") == "fight1" and seated(fight)


def provable_incoming(run, fight):
    """Whether the log's hits on each seat account for all the HP that seat lost, so the split is known."""
    s = sums(run, fight)
    return (fight.events[0].get("a") or {}).get("damageSlots") == s["size"] and fight.events[-1].get("k") == "fight1" \
        and s["any_taken"] == s["lost"] and any(s["lost"])


# -- log_taken -----------------------------------------------------------------

def entry_trim(run, fight, floor, seat, at):
    """HP the Terminal modifier cut before the fight opened: each room entered takes 1 max HP, and a
    player at full HP loses that HP too, counted as the floor's damage (Terminal.cs, CreatureCmd
    LoseMaxHp). The log does not always record it, so it is the HP the run file ended the floor
    before on, less the HP the fight opened on; None unless that fits the max HP the floor took."""
    if floor < 2 or all(m.get("id") != "MODIFIER.TERMINAL" for m in run.doc.get("modifiers") or []):
        return None
    ended, stats = (run.nodes[n].get("player_stats") or [] for n in (floor - 2, floor - 1))
    if at >= len(ended):
        return None
    mine = lambda e: e.get("k") == "hp" and e["a"].get("c") == "P" \
        and (party_of(run) <= 1 or e["a"].get("targetSlot") == seat)
    snap = next((e for e in fight.events if e.get("k") == "snap"), None)
    opened = next((c.get("hp") for c in ((snap or {}).get("a") or {}).get("creatures") or []
                   if c.get("slot") == seat), None)
    if opened is None and party_of(run) <= 1:
        opened = (fight.events[0].get("a") or {}).get("hp")
    elif opened is None and (last := next(filter(mine, reversed(fight.before)), None)):
        opened = last["a"].get("hp")
    end, cut = ended[at].get("current_hp"), stats[at].get("max_hp_lost")
    if type(end) is int and type(opened) is int and type(cut) is int and 0 < end - opened <= cut:
        return end - opened
    return None


def breakdown_short(run, fight, floor, taken, cut=0):
    """Whether a solo row's arrived-and-blocked breakdown, built on `taken`, misses damage the run file counts
    for the floor: the game adds self-inflicted HP loss to damage_taken and leaves overkill out. Damage every
    receipt of the log adds up to is not a miss; nor is the HP a self-inflicted killing blow removed, HP lost
    before the fight or HP drops logged after it, but anything left over is.
    `cut` is the HP taken as the room opened; it and the HP the fight opened short of are the same loss, counted once."""
    stats = run.nodes[floor - 1].get("player_stats") or []
    want = stats[run.seat].get("damage_taken") if run.seat < len(stats) else None
    if type(want) is not int or type(taken) is not int:
        return False
    own = sum(whole(e["a"].get("unb")) for e in fight.events
              if e.get("k") == "recv" and e["a"].get("t") == "P" and e["a"].get("by") == "P")
    received = overkill = held = 0
    last = None  # the last hit on the player not yet followed by a death
    unanswered = False  # no receipt since that last hit
    for e in (*fight.events, *fight.after):
        k, a = e.get("k"), e.get("a") or {}
        if k == "recv" and a.get("t") == "P":
            received += whole(a.get("unb"))
            unanswered = False
        elif k == "hit" and a.get("t") == "P":
            last, unanswered = a, True
        elif k == "die" and a.get("c") == "P" and last is not None:  # a revived player can die again
            if last.get("by") != "P":
                overkill += whole(a.get("ovk") if "ovk" in a else last.get("ovk"))
            elif unanswered:
                held += whole(last.get("unb"))
            last = None
    base = want - (taken - overkill + own)
    if base <= 0 or want in (received, received - overkill):
        return False
    entering, opened = _file_hp_entering(run, floor), _fight_hp_entering(fight, run.seat)
    # HP lost on the floor before the fight began
    base -= max(cut, entering - opened if entering is not None and type(opened) is int else 0)
    # HP drops logged after the fight closed
    base += sum(min(whole(e["a"].get("d")), 0) for e in fight.after
                if e.get("k") == "hp" and e["a"].get("c") == "P")
    # A self-inflicted killing blow with no receipt is in neither sum: the HP it removed is held.
    return base - held > 0


def rule_taken(run):
    whole_log, run = run, page_run(run)
    good, unjudged = judged(run)
    bad, n = [], 0
    lost = rows_lost(whole_log, run)
    if lost:
        n += 1
        shown = len(run.pub.get("measured") or [])
        bad.append(("measured rows (a later, shorter log replaced the fuller one)", shown, shown + len(lost)))
    for row, fight in good:
        s, floor = sums(run, fight), row["floor"]
        size = s["size"]
        if size > 1 and not seated(fight):
            unjudged.append("the log names no seats")
            continue
        stats = run.nodes[floor - 1].get("player_stats") or []
        seen, opening = None, 0
        for seat in range(size):
            at = seat if size > 1 else run.seat
            want = stats[at].get("damage_taken") if at < len(stats) else None
            if type(want) is not int:
                continue
            # HP lost in the log against the run file's figure for the floor
            # The game leaves a killing loss out of the floor's damage_taken.
            # A floor that takes max HP takes the HP above the new cap as its room opens, ahead of
            # fight0, and counts it as damage: the seat's last HP change there, of that exact size.
            before, cut = 0, stats[at].get("max_hp_lost")
            for e in reversed(fight.before):
                a = e.get("a") or {}
                if e.get("k") == "hp" and a.get("c") == "P" and (size == 1 or a.get("targetSlot") == seat):
                    before = cut if cut and a.get("d") == -cut else 0
                    break
            before = entry_trim(run, fight, floor, seat, at) or before
            lost = s["lost"][seat] + before
            opening = before
            after, seen = 0, {s["lost"][seat], lost, lost - s["final"].get(seat, 0),
                              s["lost"][seat] - s["final"].get(seat, 0)}
            for e in fight.after:
                a = e.get("a") or {}
                if e.get("k") == "hp" and a.get("c") == "P" and (size == 1 or a.get("targetSlot") == seat):
                    after -= min(whole(a.get("d")), 0)
                    seen.update((s["lost"][seat] + after, lost + after))
            if want and not any(e.get("k") == "hp" for e in fight.events):
                unjudged.append("the fight's log holds no HP events")
                continue
            # Some logs hold no HP change of the player at all, yet open and close on the HP.
            if size == 1 and fight.closed and not any(
                    e.get("k") == "hp" and e["a"].get("c") == "P" for e in fight.events):
                opened, closed = ((e.get("a") or {}).get("hp") for e in (fight.events[0], fight.events[-1]))
                if type(opened) is int and type(closed) is int:
                    seen.add(opened - closed)
            n += 1
            if want not in seen:
                bad.append((f"measured floor {floor} seat {seat} HP lost in log", s["lost"][seat], want))
        if size > 1 and "incomingBySlot" not in row and provable_incoming(run, fight):
            n += 1
            bad.append((f"measured floor {floor} incomingBySlot", None, s["any_taken"]))
        elif size > 1 and "incomingBySlot" in row and len(row["incomingBySlot"] or []) != s["size"]:
            n += 1
            bad.append((f"measured floor {floor} incomingBySlot (seats)",
                        len(row["incomingBySlot"] or []), s["size"]))
        turns = s["enemy_sides"]
        arrived = round((sum(s["blocked"]) + sum(s["taken"])) / turns, 2) if turns else 0.0
        n += 3
        partial = "draw" not in row  # an unsettled fight's row holds only the figures its versions agree on
        if not partial or "taken" in row:
            bad += differs(f"measured floor {floor} taken", row.get("taken"), sum(s["taken"]))
        if not partial or "enemyTurns" in row:
            bad += differs(f"measured floor {floor} enemyTurns", row.get("enemyTurns"), turns)
        # Only the HP lost outside the fight comes off the gap: a floor total the HP changes add up to says nothing
        # about the hits the breakdown is built from.
        short = size == 1 and breakdown_short(run, fight, floor, row.get("taken"), opening)
        if short and "arrived" not in row:
            pass
        elif short and row.get("taken") == sum(s["taken"]):  # a wrong `taken` is reported as that instead
            bad.append((f"measured floor {floor} arrived over a log that misses damage", row["arrived"], None))
        elif not partial or "arrived" in row:
            bad += differs(f"measured floor {floor} arrived", row.get("arrived"), arrived)
        for seat, entry in enumerate(row.get("incomingBySlot") or []):
            n += 2
            bad += differs(f"measured floor {floor} incomingBySlot[{seat}].taken",
                           entry.get("taken"), s["any_taken"][seat] if seat < size else None)
            bad += differs(f"measured floor {floor} incomingBySlot[{seat}].blocked",
                           entry.get("blocked"), s["any_blocked"][seat] if seat < size else None)
    return n, bad, unjudged


# -- log_taken's known mistakes -------------------------------------------------

def parser_count(fight):
    """(taken, blocked, hits left out) as the site's parser counts enemy hits on players: from each
    recv, or from the hit a death follows. It holds one unanswered hit for all seats, so a later
    hit, or anyone's recv, pushes a killing blow (which has no recv) out before its death."""
    cached = fight.__dict__.get("parser_count")
    if cached is not None:
        return cached
    taken = blocked = 0
    held, waiting = None, defaultdict(list)  # waiting: result: [index of a hit no recv repeats]
    by_death = set()
    for i, e in enumerate(fight.events):
        k, a = e.get("k"), e.get("a") or {}
        if k == "hit" and a.get("t") == "P" and a.get("by") != "P":
            held = i
            waiting[_result(a, a.get("targetSlot") or 0)].append(i)
        elif k == "die" and a.get("c") == "P" and held is not None:
            blow = fight.events[held]["a"]
            by_death.add(held)
            held = None
            taken += whole(blow.get("unb")) + whole(blow.get("ovk"))
            blocked += whole(blow.get("blk"))
        elif k == "recv" and a.get("t") == "P":
            held = None
            if a.get("by") != "P":
                taken += whole(a.get("unb"))
                blocked += whole(a.get("blk"))
                found = waiting[_result(a, a.get("targetSlot") or 0)]
                if found:
                    found.pop()
    left = sorted(i for found in waiting.values() for i in found if i not in by_death)
    left = [i for i in left if any(whole(fight.events[i]["a"].get(k)) for k in ("unb", "blk", "ovk"))]
    cached = fight.__dict__["parser_count"] = taken, blocked, left
    return cached


def _killing(fight, i):
    """Whether the hit at i took its seat's last HP: the HP change logged ahead of it says so."""
    a = fight.events[i]["a"]
    for e in reversed(fight.events[:i]):
        b = e.get("a") or {}
        if e.get("k") == "hp" and b.get("c") == "P" and b.get("targetSlot") == a.get("targetSlot"):
            return b.get("hp") == 0 and whole(a.get("unb")) > 0 and b.get("d") == -a["unb"]
    return False


def _left_out(run, field, published, expected):
    """(fight, hits the parser left out) when the published figure is exactly the parser's count and
    the expected one is that plus those hits; else None."""
    found = re.fullmatch(r"measured floor (\d+) (taken|arrived)", field)
    if not found:
        return None
    run = page_run(run)
    floor = int(found[1])
    fight = next((fight for row, fight, why in rows_of(run) if row.get("floor") == floor and not why), None)
    if fight is None:
        return None
    s = sums(run, fight)
    taken, blocked, left = parser_count(fight)
    ours = sum(s["taken"]), sum(s["blocked"])
    hits = [fight.events[i]["a"] for i in left]
    if not left or ours != (taken + sum(whole(a.get("unb")) + whole(a.get("ovk")) for a in hits),
                            blocked + sum(whole(a.get("blk")) for a in hits)):
        return None
    if found[2] == "taken":
        same = published == taken and expected == ours[0]
    else:
        turns = s["enemy_sides"]
        same = bool(turns) and published == round((taken + blocked) / turns, 2) \
            and expected == round(sum(ours) / turns, 2)
    return (fight, left) if same else None


def killing_blow_lost(run, field, published, expected):
    found = _left_out(run, field, published, expected)
    return bool(found) and all(_killing(found[0], i) for i in found[1])


def recv_missing(run, field, published, expected):
    """Mod v0.0.19 logged some hits that left the player alive with no recv."""
    mod = run.doc.get("slay_my_stats_mod")
    if not isinstance(mod, dict) or mod.get("version") != "v0.0.19":
        return False
    found = _left_out(run, field, published, expected)
    return bool(found) and not all(_killing(found[0], i) for i in found[1])


def log_replaced(run, field, published, expected):
    page = page_run(run)
    lost = rows_lost(run, page)
    shown = len(run.pub.get("measured") or [])
    return field.startswith("measured rows ") and bool(lost) and len(page.events) < len(run.events) \
        and published == shown and expected == shown + len(lost)


# -- log_fight_turns ------------------------------------------------------------

def _turns_of_floor(run, floor):
    """turns_taken of the one fight the run file holds on this floor, else None."""
    node = run.nodes[floor - 1] if type(floor) is int and 0 < floor <= len(run.nodes) else {}
    found = [r["turns_taken"] for r in node.get("rooms") or [] if type(r.get("turns_taken")) is int
             and r["turns_taken"] > 0]
    return found[0] if len(found) == 1 else None


def _file_hp_entering(run, floor):
    """The HP the file gives the uploader on entering the floor: the previous floor's, else (the first floor, or
    none recorded there) this floor's current_hp + damage_taken - hp_healed. None where it has no such floor."""
    if type(floor) is not int or not 0 < floor <= len(run.nodes):
        return None

    def stats(n):
        held = run.nodes[n - 1].get("player_stats") or [] if n else []
        return held[run.seat] if run.seat < len(held) else {}
    before = stats(floor - 1)
    if before.get("max_hp") and "current_hp" in before:
        return before["current_hp"]
    s = stats(floor)
    return s.get("current_hp", 0) + s.get("damage_taken", 0) - s.get("hp_healed", 0) if s else None


def _fight_hp_entering(fight, seat):
    """The HP of the player at `seat` in the fight's first snapshot; None where the log does not say,
    False where the snapshot has no such player."""
    for e in fight.events:
        if e.get("k") == "snap":
            players = [c for c in (e.get("a") or {}).get("creatures") or [] if c.get("you")]
            if len(players) == 1:
                return players[0].get("hp")
            if any(c.get("slot") is not None for c in players):
                return next((c.get("hp") for c in players if c.get("slot") == seat), None)
            if not players:
                return None
            return players[seat].get("hp") if seat < len(players) else False
    return None


def _told_apart(events):
    """A fight's events with the numbers that only tell one object or action from another renumbered in
    order of appearance."""
    ranks = defaultdict(dict)

    def plain(v, key=None):
        if isinstance(v, dict):
            return {k: plain(x, k) for k, x in v.items()}
        if isinstance(v, list):
            return [plain(x) for x in v]
        if key in ("instance", "damageId", "action", "id", "parent") and type(v) is int:
            seen = ranks["action" if key in ("id", "parent") else key]  # three names of one action count
            return seen.setdefault(v, len(seen))
        return v
    return [(e.get("k"), plain(e.get("a"))) for e in events]


def _turns_in(fight, seat):
    """The turns the player at `seat` (None in a solo run) had in the fight."""
    return len({(e.get("a") or {}).get("turn") for e in fight.events if e.get("k") == "turn0"
                and (seat is None or (e.get("a") or {}).get("targetSlot", seat) == seat)})


def _same_telling(fights):
    return all(_told_apart(f.events) == _told_apart(fights[0].events) for f in fights)


def fights_the_file_lacks(run):
    """The `f` of the log's fights that no floor of the run file took (a reload replays them), for the
    encounters the log holds more of than the run has floors; None where the file cannot say which."""
    fights, seat = fights_of(run), run.seat if party_of(run) > 1 else None
    floors = defaultdict(list)
    for n in range(1, len(run.nodes) + 1):
        floors[floor_encounter(run, n)].append(n)
    lacks = set()
    for enc, numbers in floors.items():
        held = [f for f in fights if f.enc == enc and (f.closed or f is fights[-1])]
        if enc is None or len(held) <= len(numbers):
            continue
        if any(why_not(run, f) for f in held):
            return None  # a turn taken back or a recorder error leaves the turn counts unreliable
        left = list(held)
        for n in numbers:
            found = [f for f in left if _turns_in(f, seat) == _turns_of_floor(run, n)]
            if len(found) > 1:
                if any(_fight_hp_entering(f, run.seat) is None for f in found):
                    return None
                found = [f for f in found if _fight_hp_entering(f, run.seat) == _file_hp_entering(run, n)] or found
            if len(found) > 1 and _same_telling(found):
                found = found[:1]
            if len(found) != 1:
                return None
            left.remove(found[0])
        lacks |= {f.f for f in left}
    return lacks


def rule_fight_turns(run):
    """A floor the log holds more finished fights for than the run file: a row there must come from the one
    fight with the file's turns_taken, or of those from the one that started at the file's HP, unless they
    are the same event for event."""
    if run.log is None:
        return 0, [], ["the run has no log"]
    run = page_run(run)
    encs = Counter(floor_encounter(run, n) for n in range(1, len(run.nodes) + 1))
    fights, seat = fights_of(run), run.seat if party_of(run) > 1 else None
    bad, unjudged, checked = [], [], 0
    for row in run.pub.get("measured") or []:
        floor = row.get("floor")
        enc = floor_encounter(run, floor)
        finished = [f for f in fights if f.enc == enc and (f.closed or f is fights[-1])]
        if enc is None or len(finished) <= encs[enc]:
            checked += 1  # one finished fight a floor at most: nothing to mix up
            continue
        turns = _turns_of_floor(run, floor)
        if turns is None or any(why_not(run, f) for f in finished):
            unjudged.append("the floor's fights cannot be compared by turns")
            continue
        matching = [f for f in finished if _turns_in(f, seat) == turns]
        same = sum(floor_encounter(run, n) == enc and _turns_of_floor(run, n) == turns
                   for n in range(1, len(run.nodes) + 1))
        twins = [n for n in range(1, len(run.nodes) + 1)
                 if floor_encounter(run, n) == enc and _turns_of_floor(run, n) == turns]
        hp = _file_hp_entering(run, floor)
        if len(matching) > same and hp:
            held = [(f, _fight_hp_entering(f, run.seat)) for f in matching]
            if all(h is not None for _, h in held) and any(h == hp for _, h in held):
                matching = [f for f, h in held if h == hp]
                same = sum(_file_hp_entering(run, n) == hp for n in twins)
        if len(matching) > same and _same_telling(matching):
            same = len(matching)
        checked += 1
        if not 0 < len(matching) <= same:
            bad.append((f"measured floor {floor} fight", "a row",
                        "no row: neither the turns nor the HP single out a fight"))
        elif not any(_row_reads_as(run, row, f) for f in matching):
            bad.append((f"measured floor {floor} fight", "another attempt's figures",
                        f"the fight of {turns} turns"))
    return checked, bad, unjudged


def _row_reads_as(run, row, fight):
    """Whether a row's enemy turns and removed HP are this fight's."""
    s = sums(run, fight)
    low, high = sorted((s["hit_damage"], s["hp_damage"]))
    sides = sum(e.get("k") == "side0" and (e.get("a") or {}).get("side") == "Enemy" for e in fight.events)
    return (row.get("enemyTurns") == sides
            and (type(row.get("removed")) is not int or low <= row["removed"] <= high))


TAKEN_FAULTS = (
    ("killing blow lost: the parser holds one unanswered hit for all seats", killing_blow_lost),
    ("missing recv events (mod v0.0.19): the parser counts nothing for a hit with none", recv_missing),
    ("a later, shorter log replaced the fuller one", log_replaced),
)


# -- log_damage ----------------------------------------------------------------

def rule_damage(run):
    run = page_run(run)
    good, unjudged = judged(run)
    bad, n = [], 0
    for row, fight in good:
        s, floor = sums(run, fight), row["floor"]
        shown, (low, high) = row.get("removed"), sorted((s["hit_damage"], s["hp_damage"]))
        if "draw" not in row and "removed" not in row:
            unjudged.append("the fight's versions disagree on the figure")
            continue
        if low == high:
            n += 1
            bad += differs(f"measured floor {floor} removed", shown, low)
        elif type(shown) is int and low <= shown <= high:
            unjudged.append("HP left an enemy with no hit behind it, so only bounds hold")
        else:
            n += 1
            bad.append((f"measured floor {floor} removed", shown, f"from {low} to {high}"))
        n += 2
        bad += differs(f"measured floor {floor} overkillDealt", row.get("overkillDealt", 0), sum(s["over"]))
        bad += differs(f"measured floor {floor} overkillBest", row.get("overkillBest", 0), max(s["over"], default=0))
    return n, bad, unjudged


# -- log_plays -----------------------------------------------------------------

def rule_plays(run):
    run = page_run(run)
    good, unjudged = judged(run)
    bad, n = [], 0
    table = card_table(run.pub.get("build") or run.doc.get("build_id")) if good else None
    costs, junk = table or ({}, frozenset())

    def check(floor, name, shown, want):
        nonlocal n
        n += 1
        bad.extend(differs(f"measured floor {floor} {name}", shown, want))

    for row, fight in good:
        s, floor = sums(run, fight), row["floor"]
        if not table and "listPrice" in row:
            unjudged.append("no game data for the run's build")
        if s["size"] == 1:
            turns = s["opened"]
            if s["missed"]:
                unjudged.append("the log lacks the start of one of the fight's turns")
                continue
            if not turns:
                unjudged.append("the log opens no turn in the fight")
                continue
            per = lambda v: round(v / turns, 2)
            check(floor, "draw", row.get("draw"), per(s["draws"][0]))
            check(floor, "played", row.get("played"), per(len(s["plays"][0])))
            check(floor, "spent", row.get("spent"), per(s["spent"][0]))
            if table:
                check(floor, "listPrice", row.get("listPrice"), per(sum(costs.get(c, 0) for c in s["plays"][0])))
                check(floor, "junk", row.get("junk"), sum(c in junk for c in s["entered"]))
            regent = run.pub.get("char") == "REGENT" and fight.events[-1].get("k") == "fight1"
            if "stars" in row or regent:
                check(floor, "stars", row.get("stars"), s["stars"])
            continue
        if not seated(fight):
            unjudged.append("the log names no seats")
            continue
        if support_recorded(run, fight):
            check(floor, "playBySlot (seats)", len(row.get("playBySlot") or []), s["size"])
        if "resourcesBySlot" in row:
            check(floor, "resourcesBySlot (seats)", len(row["resourcesBySlot"] or []), s["size"])
        elif fight.events[-1].get("k") == "fight1" and any(s["turns"]) and all(
                seat_value((e.get("a") or {}).get("targetSlot"), s["size"]) is not None
                and type((e.get("a") or {}).get("n")) is int and e["a"]["n"] >= 0
                for e in fight.events if e.get("k") == "energy+") \
                and any(e.get("k") in ("action0", "energy+") for e in run.events):
            check(floor, "resourcesBySlot (seats)", None, s["size"])
        for seat, entry in enumerate(row.get("playBySlot") or []):
            turns = len(s["turns"][seat]) if seat < s["size"] else 0
            at = f"playBySlot[{seat}]"
            if entry is None or not turns:
                check(floor, at, entry is None, not turns)
                continue
            per = lambda v: round(v / turns, 2)
            check(floor, f"{at}.draw", entry.get("draw"), per(s["draws"][seat]))
            check(floor, f"{at}.played", entry.get("played"), per(len(s["plays"][seat])))
            check(floor, f"{at}.spent", entry.get("spent"), per(s["spent"][seat]))
            if table:
                check(floor, f"{at}.listPrice", entry.get("listPrice"),
                      per(sum(costs.get(c, 0) for c in s["plays"][seat])))
                check(floor, f"{at}.junk", entry.get("junk"), per(sum(c in junk for c in s["drawn"][seat])))
        for seat, entry in enumerate(row.get("resourcesBySlot") or []):
            if entry and seat < s["size"]:
                opens = sum(1 for e in fight.events if e.get("k") == "turn0"
                            and (e.get("a") or {}).get("targetSlot") == seat)
                check(floor, f"resourcesBySlot[{seat}].resourceTurns", entry.get("resourceTurns"), opens)
    return n, bad, unjudged


# -- log_plays' known mistake ----------------------------------------------------

# What makes the parser start a fight's first turn (derive_telemetry.py OPENERS and TURN_SCOPED).
_OPENS = ("draw0", "erese", "turn0")
_TURN_SCOPED = ("hit", "recv", "blk", "eps", "play1", "draw1", "pow", "orb", "evoke", "star", "atk",
                "potion", "blkc", "pile")


def early_junk_dropped(run, field, published, expected):
    """Junk a fight added before its first turn opened, which the parser has no turn to count in."""
    found = re.fullmatch(r"measured floor (\d+) junk", field)
    if not found:
        return False
    run = page_run(run)
    table = card_table(run.pub.get("build") or run.doc.get("build_id"))
    fight = next((fight for row, fight, why in rows_of(run) if row.get("floor") == int(found[1]) and not why), None)
    if fight is None or not table or party_of(run) > 1:
        return False
    opened, early, late = False, 0, 0
    for e in fight.events[1:]:
        k, a = e.get("k"), e.get("a") or {}
        opened = opened or k in _OPENS or k in _TURN_SCOPED or k == "side0" and a.get("side") in (None, "Player")
        if k == "enter" and a.get("card") in table[1]:
            early, late = early + (not opened), late + opened
    return bool(early) and published == late and expected == late + early


PLAY_FAULTS = (("cards added before the first turn opens are not counted as junk", early_junk_dropped),)


# -- log_support ---------------------------------------------------------------

class Support:
    """What each seat gave each other seat in one fight."""

    def __init__(self, size):
        self.size = size
        self.total = defaultdict(Counter)       # (from, to): {kind: amount}
        self.turns = defaultdict(Counter)       # (from, to, turn): {"damage", "block"}
        self.cards = [0] * size
        self.debuffs = [0] * size
        self.turn = 0

    def add(self, source, target, kind, amount):
        if source is not None and target is not None and source != target and amount > 0:
            self.total[source, target][kind] += amount
            if kind in ("damage", "block"):
                self.turns[source, target, self.turn][kind] += amount


def _number_pair(a):
    before, after = a.get("before"), a.get("after")
    return (int(before), int(after)) if type(before) in (int, float) and type(after) in (int, float) else None


def support_of(run, fight):
    """The support a fight's events show, by the meaning of each published kind."""
    size = party_of(run)
    out = Support(size)
    junk = (card_table(run.pub.get("build") or run.doc.get("build_id")) or ({}, frozenset()))[1]
    seat = lambda v: seat_value(v, size)
    allies, enemies = set(), set()
    for e in fight.events:
        a = e.get("a") or {}
        if e.get("k") == "snap":
            enemies.update(c.get("combatId") for c in a.get("creatures") or []
                           if not c.get("you") and "move" in c and c.get("c") not in PET_NAMES)
        elif e.get("k") == "hit":
            (enemies if a.get("enemy") is True else allies).add(a.get("targetId"))
    enemies -= allies
    enemies.discard(None)
    actor, parent = {}, {}  # action id: the seat that started it, the action it came from
    plot, hand = {}, {}  # seat: (giver, amount) of a next-turn draw; (giver, plain draws left, draws left)
    calc = None          # the damageCalc logged just before
    pending = {}         # damageId: (helper, dealer, extra HP)
    discounts, extra = {}, {}
    given = set()
    attackers, debilitate, reduced, redirected = [], {}, set(), set()
    gone = set()  # enemies that died but stay standing at an "infinite" HP (Waterfall Giant)
    for e in fight.events:
        k, a = e.get("k"), e.get("a") or {}
        source, target = seat(a.get("sourceSlot")), seat(a.get("targetSlot"))
        by = actor.get(a.get("action"))
        if k == "hp" and a.get("c") != "P" and whole(a.get("hp")) >= SENTINEL:
            gone.add(a.get("targetId"))
        elif k == "turn0":
            if whole(a.get("turn")) > 0:
                out.turn = a["turn"]
                hand.pop(target, None)
        elif k == "action0" and whole(a.get("id")):
            actor[a["id"]] = source
            parent[a["id"]] = a.get("parent")
        elif k == "atk" and a.get("side") == "Player":
            if a.get("done") is False:
                attackers.append(a.get("by"))
            elif attackers and attackers[-1] == a.get("by"):
                attackers.pop()
        elif k == "pow" and target is not None and a.get("p") == "POWER.DRAW_CARDS_NEXT_TURN_POWER":
            amount, added = whole(a.get("n")), whole(a.get("d"))
            prior = plot.pop(target, None)
            if amount and a.get("card") == "CARD.PLOT" and source is not None and added > 0:
                if (prior is None and amount == added) or (prior and prior == (source, amount - added)):
                    plot[target] = source, amount
        elif k == "pow" and target is None and a.get("targetId") in enemies:
            power, amount = a.get("p"), whole(a.get("d"))
            if source is not None and (amount > 0 and power in DEBUFFS or amount < 0 and power in SIGNED_DEBUFFS):
                out.debuffs[source] += 1
            if power == "POWER.DEBILITATE_POWER":
                if not a.get("n"):
                    debilitate.pop(a.get("c"), None)
                elif amount > 0:
                    debilitate[a.get("c")] = source if debilitate.get(a.get("c"), source) == source else None
        elif k == "handDraw" and target is not None:
            hand.pop(target, None)
            if a.get("nextTurnDraw") is True:
                grant = plot.pop(target, None)
                before, after = a.get("before"), a.get("after")
                if grant and a.get("nextTurnOnly") is True and type(before) is int and type(after) is int \
                        and before >= 0 and after - before == grant[1]:
                    hand[target] = grant[0], before, after
        elif k == "draw1" and target is not None:
            if a.get("hand") is False:
                out.add(by, target, "draw", 1)
            elif a.get("hand") is True and target in hand:
                helper, before, after = hand[target]
                out.add(helper, target, "draw", int(before <= 0))
                if after > 1:
                    hand[target] = helper, before - 1, after - 1
                else:
                    del hand[target]
        elif k == "play1" and source is not None:
            if a.get("instance") and a.get("playIndex") == 0 and a.get("auto") is False:
                off = discounts.pop((source, a["instance"]), None)
                pair = off and _number_pair(off)
                if pair and a.get("energySpent") == off.get("after"):
                    helper = seat(off.get("sourceSlot"))
                    out.add(helper, source, "energySaved", pair[0] - pair[1])
                    if off["after"] == 0 and not a.get("starsSpent"):
                        out.add(helper, source, "freePlays", 1)
            if a.get("auto") is True and a.get("playIndex") == 0 and a.get("energySpent") == 0 \
                    and not a.get("starsSpent") and a.get("card") not in junk:
                out.add(actor.get(parent.get(a.get("action"))), source, "freePlays", 1)
            more = extra.get(a.get("action"))
            if more and more.get("targetSlot") == source and more.get("card") == a.get("card") \
                    and more["before"] <= whole(a.get("playIndex")) < more["after"]:
                out.add(_only_source(more, size), source, "extraPlays", 1)
        elif k == "costReduction" and target is not None and a.get("instance"):
            pair = _number_pair(a)
            if pair and pair[1] < pair[0]:
                discounts[target, a["instance"]] = a
        elif k == "playCount" and a.get("action") and type(a.get("before")) is int \
                and type(a.get("after")) is int and a["after"] > a["before"]:
            extra[a["action"]] = a
        elif k == "energy+":
            out.add(by, target, "energy", max(whole(a.get("n")), 0))
        elif k == "blk":
            out.add(source if source is not None else by, target, "block", max(whole(a.get("n")), 0))
        elif k in ("gen", "cardTransfer") and (k == "cardTransfer" or a.get("card") not in junk):
            out.add(source, target, "generated" if k == "gen" else "transferred", 1)
            if source is not None and target is not None and source != target:
                once = (source, a["instance"]) if type(a.get("instance")) is int else None
                if once is None or once not in given:
                    given.add(once)
                    out.cards[source] += 1
        elif k == "damageResolved" and source is None and seat(a.get("petOwnerSlot")) is None and target is not None:
            did = a.get("damageId")
            original = seat(a.get("originalTargetSlot"))
            if attackers and did and did not in redirected and original is not None and original != target \
                    and a.get("targetId") != a.get("originalTargetId"):
                out.add(target, original, "damageRedirected", whole(a.get("blocked")) + whole(a.get("intendedHpLoss")))
                redirected.add(did)
            if calc and did and did not in reduced and _same_hit(calc, a) and calc.get("targetSlot") == target \
                    and a.get("targetId") == a.get("originalTargetId"):
                pair = _number_pair(calc)
                if pair and 0 <= pair[1] < pair[0] \
                        and pair[1] == whole(a.get("blocked")) + whole(a.get("intendedHpLoss")):
                    reduced.add(did)
                    who = attackers[-1] if attackers else None
                    if who is not None or not debilitate:
                        for helper, amount in _reduction(calc, who in debilitate, debilitate.get(who)):
                            out.add(seat(helper), target, "damageReduced", amount)
        elif k == "damageResolved" and calc and a.get("action") \
                and (source is not None or seat(a.get("petOwnerSlot")) is not None):
            intended = whole(a.get("intendedHpLoss"))
            pair = _number_pair(calc)
            if a.get("damageId") and _same_hit(calc, a) and a.get("targetId") == a.get("originalTargetId") \
                    and pair and pair[1] > pair[0] and pair[1] == whole(a.get("blocked")) + intended:
                dealer = source if source is not None else seat(a.get("petOwnerSlot"))
                pending[a["damageId"]] = (_only_source(calc, size), dealer,
                                          max(0, whole(a.get("hpLost")) - max(0, intended - (pair[1] - pair[0]))))
        elif k == "hit" and a.get("enemy") is True:
            found = pending.pop(a.get("damageId"), None)
            if found and a.get("targetId") in enemies - gone:
                out.add(found[0], found[1], "damage", found[2])
        calc = a if k == "damageCalc" else None
    return out


def _only_source(a, size):
    found = {seat_value(m.get("sourceSlot"), size) for m in a.get("modifiers") or [] if isinstance(m, dict)}
    return next(iter(found)) if len(found) == 1 else None


def _same_hit(calc, a):
    return all(calc.get(k) == a.get(k) for k in ("action", "sourceSlot", "targetId", "card"))


def _reduction(calc, debilitated, debilitator):
    """(seat that reduced it, HP kept off) for a hit changed by one known modifier. Weak is 0.75
    (0.6 with a Paper Krane), and Debilitate doubles its cut (WeakPower.cs, DebilitatePower.cs)."""
    mods = calc.get("modifiers")
    if not isinstance(mods, list) or len(mods) != 1:
        return
    model, source = mods[0].get("model"), mods[0].get("sourceSlot")
    before, after = calc["before"], calc["after"]
    if model in ("POWER.COVERED_POWER", "POWER.SHRINK_POWER", "POWER.STRENGTH_POWER"):
        yield source, int(before) - int(after)
    elif model == "POWER.WEAK_POWER":
        for factor in (0.75, 0.60):
            if abs(after - before * (2 * factor - 1 if debilitated else factor)) <= 1e-8:
                yield source, int(before) - int(before * 0.75)
                if debilitated:
                    yield debilitator, int(before * factor) - int(after)
                return


SUPPORT_KEYS = ("block", "damage", "damageReduced", "damageRedirected", "draw", "energy", "energySaved",
                "extraPlays", "freePlays", "generated", "transferred")


def rule_support(run):
    if party_of(run) < 2:
        return 0, []
    run = page_run(run)
    good, unjudged = judged(run)
    bad, n = [], 0
    for row, fight in good:
        if "supportBySlot" not in row and not support_recorded(run, fight):
            continue
        if not seated(fight):
            unjudged.append("the log names no seats")
            continue
        got, floor = support_of(run, fight), row["floor"]
        size = got.size
        for name in ("supportBySlot", "turnPeakBySlot", "cardsGivenBySlot", "debuffsBySlot"):
            if name not in row and support_recorded(run, fight):
                n += 1
                bad.append((f"measured floor {floor} {name}", None, "recorded in the log"))
        shown = {(x.get("from"), x.get("to")): x for x in row.get("supportBySlot") or []}
        for pair in sorted(set(shown) | set(got.total), key=str):
            for key in SUPPORT_KEYS:
                want, have = got.total.get(pair, {}).get(key, 0), shown.get(pair, {}).get(key, 0)
                if want or have:
                    n += 1
                    bad += differs(f"measured floor {floor} supportBySlot {pair[0]}>{pair[1]} {key}", have, want)
        if "turnPeakBySlot" in row:
            peaks = {(x.get("from"), x.get("to")): x for x in row["turnPeakBySlot"]}
            for pair in sorted(set(peaks) | set(got.total), key=str):
                for key in ("damage", "block"):
                    values = [(v[key], t) for (a, b, t), v in got.turns.items() if (a, b) == pair and v[key]]
                    best = max((v for v, _ in values), default=0)
                    turn = min((t for v, t in values if v == best), default=0)
                    n += 2
                    bad += differs(f"measured floor {floor} turnPeakBySlot {pair[0]}>{pair[1]} {key}",
                                   peaks.get(pair, {}).get(key), best)
                    bad += differs(f"measured floor {floor} turnPeakBySlot {pair[0]}>{pair[1]} {key}Turn",
                                   peaks.get(pair, {}).get(key + "Turn"), turn)
        for name, want in (("cardsGivenBySlot", got.cards), ("debuffsBySlot", got.debuffs)):
            if name in row:
                for seat in range(max(size, len(row[name]))):
                    n += 1
                    bad += differs(f"measured floor {floor} {name}[{seat}]",
                                   row[name][seat] if seat < len(row[name]) else None,
                                   want[seat] if seat < size else None)
    return n, bad, unjudged


# -- log_records ---------------------------------------------------------------

def record_table(run, causes):
    """Per (fight, turn) of the uploader: energy, own hits as [dealt, overkill], pet overkill, each card's
    hit, and per-fight block. Own hits are read without `causes` (fight_hp.read's); pet overkill needs them."""
    seat = run.seat if party_of(run) > 1 else 0
    pets = {f.f: pets_of(f) for f in fights_of(run)}
    start, gains = {}, Counter()
    hits, block_total = [], Counter()
    own, pet_over = defaultdict(lambda: [0, 0]), Counter()
    turn, over, waiting = 1, False, 0
    fight, open_, gone = None, False, set()
    for e in run.events:
        k, a = e.get("k"), e.get("a") or {}
        mine = (a.get("targetSlot") or 0) == seat
        by = a.get("sourceSlot") if a.get("sourceSlot") is not None else a.get("targetSlot") or 0
        if k == "fight0":
            fight, turn, over, open_ = e.get("f"), 1, False, False
            gone.clear()
            block_total[fight] += waiting  # block given as the next fight starts
            waiting = 0
        elif k == "fight1":
            over, open_ = True, False
        if fight is None:
            continue
        if k in ("erese", "turn0", "extra") and mine and whole(a.get("turn")) > 0 and not over:
            turn = a["turn"]
        # What the start of a turn hits comes before the seat's own events for it: a solo log names
        # the turn as the side begins, a multiplayer one only shows the enemies' side ending.
        if party_of(run) < 2 and k == "side0" and a.get("side") == "Player" and whole(a.get("turn")) > 0 and not over:
            turn = a["turn"]
        elif party_of(run) > 1 and k == "side1" and a.get("side") == "Enemy":
            turn += 1
        key = fight, turn
        if k == "turn0" and mine:
            start[key], open_ = whole(a.get("energy")), True
            gains.pop(key, None)
        elif k == "side1" and a.get("side") == "Player" or k == "side0" and a.get("side") == "Enemy":
            open_ = False
        elif k == "energy+" and mine and open_:
            gains[key] += whole(a.get("n"))
        elif k == "blk" and a.get("c") == "P" and by == seat:
            block_total[fight] += whole(a.get("n"))
        elif k == "hp" and a.get("c") != "P" and whole(a.get("hp")) >= SENTINEL:
            gone.add(a.get("targetId", a.get("c")))
        elif k == "hit" and a.get("by") == "P" and a.get("t") != "P" and by == seat and enemy_hit(a, pets[fight]) \
                and a.get("targetId", a.get("t")) not in gone:
            dealt, extra = whole(a.get("total")), whole(a.get("ovk"))
            own[key][0] += dealt
            own[key][1] += extra
            if a.get("card"):
                hits.append((dealt + extra, dealt, extra, a.get("card"), a.get("t"), fight, turn))
        elif k == "hit" and a.get("by") not in (None, "", "P") and a.get("t") != "P" \
                and causes.get(fight_hp.ref(e), "hit") in fight_hp.COUNTED:
            dealer = a.get("sourceSlot")
            dealer = a.get("petOwnerSlot") if dealer is None else dealer
            if party_of(run) < 2 or dealer == seat:
                pet_over[key] += whole(a.get("ovk"))
    encs = {f.f: (f.enc or "").replace("ENCOUNTER.", "") for f in fights_of(run)}
    return start, gains, own, pet_over, hits, block_total, encs


def crowded(run):
    """Whether the log holds more fights of an encounter (finished, or open and last) than the run file has
    floors of it: the site then leaves attempts out, which these walks of the log do not tell apart."""
    floors = Counter(floor_encounter(run, n) for n in range(1, len(run.nodes) + 1))
    fights = fights_of(run)
    held = Counter(f.enc for f in fights if f.closed or f is fights[-1])
    return any(enc and floors[enc] and held[enc] > floors[enc] for enc in held)


def rule_records(run):
    """The run's records against the log. Own hits in damageInTurn and overkillTotal are also counted here
    (record_table) without fight_hp.read's causes, so a wrong cause that drops one is found. Pet hits and
    losses with no dealer still use the parser's cause reading: there is no independent record of them,
    except the log's `doom` events for Doom."""
    run = page_run(run)
    records = run.pub.get("records")
    if run.log is None or not records:
        return 0, []
    if run.log["unjudged"]:
        raise NotJudged(run.log["unjudged"])
    if records.get("events") != len(run.events):
        return 1, differs("records.events", records.get("events"), len(run.events))
    if crowded(run):
        # the records leave out the attempts no floor took, which this walk of the log does not tell apart
        raise NotJudged("the log holds more fights of an encounter than the run file has floors")
    solo = party_of(run) < 2
    readings = {f: fight_hp.read(events) for f, _, events, *_ in run.peaks()}
    causes = {ref: why for reading in readings.values() for ref, why in reading.causes.items()}
    start, gains, own, pet_over, hits, block_total, encs = record_table(run, causes)
    bad, unjudged, n = [], [], 1  # events matched above
    unsure = {f.f for f in fights_of(run) if why_not(run, f)}
    reason = "a fight that could hold the record was cut off or had a turn taken back"

    def best(name, values, shown, unsure=unsure):
        """values: {(fight, turn): (amount, extras)}. The published record is the largest amount
        of a provable fight."""
        nonlocal n
        sure = {k: v for k, v in values.items() if k[0] not in unsure}
        top = max((v[0] for v in sure.values()), default=None)
        most = max((v[0] for v in values.values()), default=None)
        if shown is None:
            if top is None or most > top:
                if values:
                    unjudged.append(reason)
                return None
            n += 1
            bad.append((f"records.{name}", None, top))
            return None
        where = shown.get("fight"), shown.get("turn")
        if where[0] in unsure:
            if shown.get("n", 0) <= (most or 0):
                unjudged.append(reason)
            else:
                n += 1
                bad.append((f"records.{name}.n", shown.get("n"), f"at most {most}"))
            return None
        n += 1
        if shown.get("n") != top:
            bad.append((f"records.{name}.n", shown.get("n"), top))
            return None
        found = sure.get(where)
        if not found or found[0] != top:
            bad.append((f"records.{name}.turn", list(where),
                        [list(k) for k, v in sorted(sure.items()) if v[0] == top]))
            return None
        n += 1
        bad.extend(differs(f"records.{name}.enc", shown.get("enc"), encs.get(where[0])))
        return found

    # damageInTurn and overkillTotal (own and pet hits, and since parser 36 the damage no dealer is named for)
    # come from the check's own walk of the log, which peak_damage reads too
    why = run.peak_unjudged()
    if why:
        unjudged += [f"damageInTurn: {why}", f"overkillTotal: {why}"]
    else:
        peak_unsure, peaks, over_total, unclear = set(unsure), {}, Counter(), {}
        unowned_over = False
        # stands: cut-off or incomplete fights whose logged turns the parser cannot have rewritten, so no
        # lower peak may be published. refused: solo ones it is sure to leave unsettled (an HP take-back).
        stands, refused_over = set(), False
        logged = {f.f: f for f in fights_of(run)}
        has_ovk = any(e.get("k") == "hit" and "ovk" in (e.get("a") or {}) for fight in run.peaks() for e in fight[2])
        for f, _, events, undone, turns, doubt, _, _, over, unowned in run.peaks():
            why = why_not(run, logged[f])
            gap, signed = why in (LISTED, ERRED), bool(undone or replayed_card(logged[f]))
            if solo and gap or (gap or why == CUT_OFF) and not signed:
                stands.add(f)
            if solo and gap and readings[f].touched:
                refused_over = refused_over or any(over.values()) or any(
                    e.get("k") == "hit" and e["a"].get("by") == "P" and e["a"].get("t") != "P" and e["a"].get("ovk")
                    for e in events)
            if undone:
                peak_unsure.add(f)
            unowned_over = unowned_over or unowned
            over_total[f] += sum(over.values())
            for turn, parts in turns.items():
                amount, shares = run.peak_value(parts)
                split = (amount - over[turn], over[turn]) if has_ovk else (None, None)
                if "own" in parts or any(parts.values()):  # a share under half a point is a peak of 0
                    peaks[f, turn] = amount, shares, split
            for turn, hp in doubt.items():
                if hp > 0:
                    unclear[f, turn] = run.peak_value({"other": sum(turns.get(turn, {}).values()) + hp})[0]
        shown = records.get("damageInTurn")
        top = max((v[0] for k, v in peaks.items() if k[0] not in peak_unsure), default=0)
        doubtful = max((hp for k, hp in unclear.items() if k[0] not in peak_unsure), default=0)
        if shown is not None:
            n += 1
            parts = shown.get("parts")
            if type(parts) is not dict or sum(parts.values()) != shown.get("n"):
                bad.append(("records.damageInTurn.parts add up", parts, shown.get("n")))
        ceiling = max((v[0] for k, v in peaks.items() if k[0] in stands), default=0)
        own_best = max((sum(v) for k, v in own.items() if k[0] not in peak_unsure), default=0)
        # what the walk itself could suppress the peak with
        hidden = max([v[0] for v in peaks.values()] + list(unclear.values()), default=0)
        if shown is None and own_best > hidden:
            n += 1
            bad.append(("records.damageInTurn.n (own hits)", None, f"at least {own_best}"))
        elif shown is not None and own_best > shown.get("n", 0):
            n += 1
            bad.append(("records.damageInTurn.n (own hits)", shown.get("n"), f"at least {own_best}"))
        if shown is not None and shown.get("n", 0) < ceiling:
            n += 1
            bad.append(("records.damageInTurn.n", shown.get("n"),
                        f"not recorded: a cut-off or incomplete fight holds a turn of {ceiling}"))
        elif doubtful > (shown.get("n", 0) if shown is not None else top):
            n += 1  # damage nobody can be named for could make another turn the peak: not recorded
            if shown is not None:
                bad.append(("records.damageInTurn.n", shown.get("n"),
                            f"not recorded: unowned damage reaches {doubtful}"))
        elif shown is None and max(unclear.values(), default=0) > top:
            unjudged.append(reason)  # unowned damage in a fight with an undone turn, past every clean turn
        else:
            found = best("damageInTurn", peaks, shown, peak_unsure)
            if found:
                n += 2
                bad += differs("records.damageInTurn.parts", shown.get("parts"), found[1])
                bad += differs("records.damageInTurn.dealt, overkill",
                               [shown.get("dealt"), shown.get("overkill")], list(found[2]))
                at = shown.get("fight"), shown.get("turn")
                dealt, extra = own.get(at, (0, 0))
                n += 1
                bad += differs("records.damageInTurn.parts.own (own hits)",
                               (shown.get("parts") or {}).get("own", 0), dealt + extra)
                if has_ovk:
                    n += 1
                    bad += differs("records.damageInTurn.overkill (own hits)", shown.get("overkill"),
                                   extra + pet_over[at])
        value, total = records.get("overkillTotal"), sum(over_total.values())
        sure = sum(v for f, v in over_total.items() if f not in peak_unsure)
        if not has_ovk or unowned_over:  # not recorded: no overkill in the log, or a pet's overkill with no owner
            n += 1
            bad += differs("records.overkillTotal", value, None)
        elif refused_over:  # overkill in a fight the parser cannot settle: no total
            n += 1
            bad += differs("records.overkillTotal", value, None)
        elif peak_unsure and (value is None or sure <= value <= total):
            unjudged.append(reason)
        else:
            n += 1
            bad += differs("records.overkillTotal", value, total)
        if value is not None and has_ovk and not unowned_over and not refused_over:
            counted = Counter()
            for (f, _), (_, extra) in own.items():
                counted[f] += extra
            for (f, _), extra in pet_over.items():
                counted[f] += extra
            low, high = sum(v for f, v in counted.items() if f not in peak_unsure), sum(counted.values())
            n += 1
            if not low <= value <= high:
                bad.append(("records.overkillTotal (own hits)", value, low if low == high else f"{low} to {high}"))
    for name, amount, floor in (("largestHit", 0, -1), ("mostOverkill", 2, 0)):
        shown = records.get(name)
        if not records.get("attributed") and shown is None:
            continue
        table = {}
        for hit in hits:
            if hit[amount] > floor and hit[amount] > table.get(hit[5:], (floor,))[0]:
                table[hit[5:]] = (hit[amount], hit)
        found = best(name, table, shown)
        if found:
            hit = found[1]
            ties = [h for h in hits if h[5:] == hit[5:] and h[amount] == hit[amount]]
            n += 3
            got = shown.get("dealt"), shown.get("card"), shown.get("enemy")
            if got not in [(h[1], h[3], h[4]) for h in ties]:
                bad.append((f"records.{name}.dealt/card/enemy", list(got), [hit[1], hit[3], hit[4]]))
            if name == "largestHit":
                n += 1
                bad += differs("records.largestHit.overkill", shown.get("overkill"),
                               shown.get("n") - shown.get("dealt"))
    value, total = records.get("blockTotal"), sum(block_total.values())
    if value is None:
        if total and not unsure and solo:
            n += 1
            bad.append(("records.blockTotal", None, total))
    elif unsure and sum(v for f, v in block_total.items() if f not in unsure) <= value <= total:
        unjudged.append(reason)
    else:
        n += 1
        bad += differs("records.blockTotal", value, total)
    energy = records.get("energyInTurn")
    if energy:
        table = {k: (start.get(k, 0) + gains[k], start.get(k, 0), gains[k]) for k in set(start) | set(gains)}
        found = best("energyInTurn", table, energy)
        if found:
            n += 2
            bad += differs("records.energyInTurn.start", energy.get("start"), found[1])
            bad += differs("records.energyInTurn.fromCards", energy.get("fromCards"), found[2])
        if energy.get("mostFromCards"):
            best("energyInTurn.mostFromCards", {k: (v[2],) for k, v in table.items()}, energy["mostFromCards"])
    return n, bad, unjudged


# -- help_taken ----------------------------------------------------------------

SITE_CARD = re.compile(r"CARD\.[A-Z0-9_]{1,60}")  # the ids the site keeps as help options
HYPHEN_CARD = re.compile(r"CARD\.[A-Z0-9_]*-[A-Z0-9_\-]*")  # other mods prefix theirs with their name

# Worked out by the site from the mod's entry and the run file, or cut and rewritten by it; every
# other key is the mod's own and must read as the mod sent it.
DERIVED = ("options", "taken", "takenFrom", "tookMarks", "tookRed", "followed", "followedCall", "apart", "repeats",
           "asked", "modTaken", "callRaw", "askedDiffers", "rules", "build", "commit", "warned", "error")


def _ids(options):
    return [o.get("id") if isinstance(o, dict) else o for o in options or []]


def _kept(shown, raw):
    """Whether a published value is the mod's own, whole or cut to what the site keeps."""
    if isinstance(shown, dict):
        return isinstance(raw, dict) and all(k in raw and _kept(v, raw[k]) for k, v in shown.items())
    if isinstance(shown, list):
        return isinstance(raw, list) and len(shown) <= len(raw) and all(map(_kept, shown, raw))
    if isinstance(shown, str):
        return isinstance(raw, str) and raw.startswith(shown)
    return shown == raw and isinstance(shown, bool) == isinstance(raw, bool)


def _option(o):
    """An option as the site keeps it: the id with what is set."""
    if isinstance(o, dict):
        return {k: v for k, v in o.items() if k == "id" or k in ("upgrade", "mark") and v}
    return {"id": o}


def _same_screen(row, entry):
    """Whether a raw help entry shows the published row's options."""
    options, raw = row.get("options"), entry.get("options")
    if options is None:
        return True
    if row.get("kind") == "map":
        return entry.get("act") == row.get("act") and _kept(options, raw)
    if row.get("kind") in ("card", "shop", "grid"):
        return [_option(o) for o in options] == [
            _option(o) for o in raw or [] if str(_option(o).get("id")).startswith("CARD.")]
    return _kept(options, raw)


def _new_cards(stats, floor):
    """cards_gained without the cards given back: a stolen card (SwipePower.cs) is listed as removed and,
    once the thief dies and it is taken again, as gained on the same floor with its earlier
    floor_added_to_deck. That is the old card returning, not a pick."""
    removed = Counter((c.get("id"), c.get("floor_added_to_deck")) for c in stats.get("cards_removed") or [])
    out = []
    for c in stats.get("cards_gained") or []:
        added = c.get("floor_added_to_deck") if isinstance(c, dict) else None
        if type(added) is int and added < floor and removed[c.get("id"), added] > 0:
            removed[c.get("id"), added] -= 1
        else:
            out.append(c)
    return out


def run_picks(run, floor):
    """Card ids the run file says were gained on a floor."""
    stats = run.stats[floor - 1] if type(floor) is int and 0 < floor <= len(run.stats) else {}
    got = [(c.get("card") or {}).get("id") for c in stats.get("card_choices") or [] if c.get("was_picked")]
    got += [c.get("id") if isinstance(c, dict) else c
            for c in [*_new_cards(stats, floor), *(stats.get("bought_colorless") or [])]]
    return {x for x in got if x}


def _bare(v):
    """An id without its CARD. / RELIC. / POTION. prefix."""
    return str(v).split(".", 1)[-1]


def _relic_names(keys):
    """The option names at the end of run file event keys; an option offering a relic is the relic's id."""
    return {k[:-len(".title")].rpartition(".options.")[2] for k in keys if ".options." in k and k.endswith(".title")}


def room_agrees(run, kind, floor, taken, options=()):
    """Whether the run file shows what was taken on an ancient, rest, event, treasure, reward or
    card-choosing screen; None where its lists cannot say."""
    stats = run.stats[floor - 1] if type(floor) is int and 0 < floor <= len(run.stats) else {}

    def picked(key):
        return {_bare(c.get("choice")) for c in stats.get(key) or [] if c.get("was_picked")}

    party = party_of(run) > 1
    if kind == "rest":
        listed = stats.get("rest_site_choices")
        if not listed or "PROCEED" in taken:
            return None
        # A floor can hold two rest screens (Miniature Tent): the choice must also be one this screen offered.
        return set(taken) <= set(listed) and (not options or set(taken) <= set(options))
    if kind == "ancient":
        chosen = set()
        for c in stats.get("ancient_choice") or []:
            if c.get("was_chosen"):
                # a Sea Glass's TextKey is a character, its title names the relic
                title = str((c.get("title") or {}).get("key") or "")
                chosen.add(title.split(".")[0] if title.startswith("SEA_GLASS.") else _bare(c.get("TextKey")))
        return None if not chosen else set(map(_bare, taken)) <= chosen
    if kind == "event":
        keys = {str((c.get("title") or {}).get("key")) for c in stats.get("event_choices") or []}
        pages = [t.rsplit(".", 1)[0] + "." for t in taken if ".options." in t]
        names = _relic_names(keys)
        if not party and not pages and names & set(map(_bare, options)):
            return set(map(_bare, taken)) <= names
        # In multiplayer an event's result can be the party's vote, not this player's choice.
        if party or len(pages) != len(taken) or not all(any(k.startswith(p) for k in keys) for p in pages):
            return None
        return {f"{t}.title" for t in taken} <= keys
    if kind == "treasure":
        got = picked("relic_choices")
        # In multiplayer the chest's relics go by vote, so the one asked for need not be the one received.
        return None if party or not got or "SKIP" in taken else set(map(_bare, taken)) <= got
    if kind == "reward":
        got = picked("relic_choices") | picked("potion_choices") | ({"CARD"} if run_picks(run, floor) else set())
        return True if set(map(_bare, taken)) <= got else None
    if kind == "card_select":
        cards = run_picks(run, floor) | set(stats.get("upgraded_cards") or [])
        cards |= {c.get("id") for c in stats.get("cards_removed") or []}
        return True if set(taken) <= cards else None
    return None


# -- help_taken's known mistakes -------------------------------------------------

def _help_screen(run, field, ending):
    """(kind, floor, published rows, logged entries) of a finding's screen, or None."""
    found = re.fullmatch(r"help floor (\d+) (\w+) " + ending, field)
    if not found:
        return None
    floor, kind = int(found[1]), found[2]
    logged = run.carried("help", ("kind", "floor")).get((kind, floor), [])
    return kind, floor, [r for r in run.pub.get("help") or [] if (r.get("kind"), r.get("floor")) == (kind, floor)], logged


def first_click_kept(run, field, published, expected):
    """A rest or event screen where the mod logged the option shown, and the run file says other
    options of that same screen are what happened, so the site cannot tell which to show. With exactly
    one, the site takes it from the run file, and a row still showing the click is not excused."""
    screen = _help_screen(run, field, "taken")
    if not screen or screen[0] not in ("rest", "event") or expected is not None or len(published or []) != 1:
        return False
    kind, floor, rows, logged = screen
    stats = run.stats[floor - 1] if 0 < floor <= len(run.stats) else {}
    if kind == "rest":
        happened = set(stats.get("rest_site_choices") or [])
    else:
        keys = {str((c.get("title") or {}).get("key")) for c in stats.get("event_choices") or []}
        happened = {k[:-len(".title")] for k in keys if k.endswith(".title")} | _relic_names(keys)
    for row in rows:
        taken = row.get("taken")
        if (taken if isinstance(taken, list) else [taken]) != published:
            continue
        offered = set(map(str, _ids(row.get("options"))))
        other = {o for o in offered if o in happened or _bare(o) in happened}
        # one other option and a single clicked id is what the site overrides
        if len(other) > (1 if isinstance(taken, str) else 0) and published[0] not in happened and any(
                e.get("taken") in (published[0], published) and _same_screen(row, e) for e in logged):
            return True
    return False


def nothing_bought_logged(run, field, published, expected):
    """A shop where the run file shows the suggested card bought and the mod's log lists no buy."""
    screen = _help_screen(run, field, "followed")
    if not screen or screen[0] != "shop" or (published, expected) != (False, True):
        return False
    _, floor, rows, logged = screen
    if len(rows) != 1 or len(logged) != 1 or logged[0].get("taken") != []:
        return False
    marked = {o["id"] for o in map(_option, rows[0].get("options") or []) if o.get("mark") in ("green", "yellow")}
    return rows[0].get("takenFrom") == "run" and bool(marked & set(rows[0].get("taken") or []) & run_picks(run, floor))


def hyphen_ids_dropped(run, field, published, expected):
    if not field.endswith(" options (cards left off)") or not isinstance(expected, list):
        return False
    dropped = [i for i in expected if not SITE_CARD.fullmatch(i)]
    return bool(dropped) and all(map(HYPHEN_CARD.fullmatch, dropped)) \
        and published == [i for i in expected if i not in dropped]


HELP_FAULTS = (
    ("the mod keeps the first option clicked, before it succeeds", first_click_kept),
    ("the mod's log lists nothing bought", nothing_bought_logged),
    ("the site drops card ids with a hyphen (other mods' cards)", hyphen_ids_dropped),
)


def rule_help(run):
    rows = run.pub.get("help") or []
    health = run.pub.get("botHealth")
    mod = run.doc.get("slay_my_stats_mod")
    mod = mod if isinstance(mod, dict) else {}
    bad, unjudged, n = [], [], 0
    values = 0  # rows whose values were compared
    picks = Counter()  # verdicts the run file gave on what was picked, by kind of screen
    if health is not None:
        n += 1
        if health != mod.get("bot_health"):
            bad.append(("botHealth", health, mod.get("bot_health")))
    if not rows:
        return n, bad, unjudged
    raw = run.carried("help", ("kind", "floor"))  # an earlier upload of the same floors can hold a screen
    for row in rows:
        kind, floor = row.get("kind"), row.get("floor")
        at = f"help floor {floor} {kind}"
        options = row.get("options")
        logged = raw.get((kind, floor), [])
        same = [e for e in logged if _same_screen(row, e)]
        n += 1
        if not same:
            # A screen the site cut: it drops the ids it cannot read, such as a modded card's.
            full = next((ids for ids in ([str(i) for i in _ids(e.get("options"))] for e in logged)
                         if kind in ("card", "shop", "grid")
                         and [i for i in ids if SITE_CARD.fullmatch(i)] == _ids(options) != ids), None)
            if full:
                bad.append((f"{at} options (cards left off)", _ids(options), full))
            else:
                bad.append((f"{at} (in the mod's log)", options, None))
            continue
        values += 1
        own = {k: v for k, v in row.items() if k not in DERIVED}
        entry = min(same, key=lambda e: sum(not _kept(v, e.get(k)) for k, v in own.items()))
        # A room screen whose "taken" the run file overrode keeps the mod's own, which must be as sent.
        if kind in ("ancient", "rest", "event") and "modTaken" in row:
            n += 1
            if row["modTaken"] not in [e.get("taken") for e in same]:
                bad.append((f"{at} modTaken", row["modTaken"], entry.get("taken")))
        for k, v in own.items():
            n += 1
            if not _kept(v, entry.get(k)):
                bad.append((f"{at} {k}", v, entry.get(k)))
        if "asked" in row:
            n += 1
            shop = logged if kind == "shop" else same
            if row["asked"] not in ({e.get("asked") is not False for e in shop} if kind == "shop"
                                    else {e.get("asked") is not False for e in same}):
                bad.append((f"{at} asked", row["asked"], not row["asked"]))
        for i, repeat in enumerate(row.get("repeats") or []):
            n += 1
            if not any(_kept({k: v for k, v in repeat.items() if k != "options"}, e) for e in logged):
                bad.append((f"{at} repeats[{i}]", repeat, None))
        taken, ids = row.get("taken"), _ids(options)
        marked = any(_option(o).get("mark") in ("green", "yellow") for o in options or [])
        # "followed" is the site's verdict against a suggestion: only these screens carry one.
        if "followed" in row and kind not in ("card", "shop", "grid", "map"):
            n += 1
            bad.append((f"{at} followed with no suggestion to follow", row["followed"], None))
        if taken is None:
            if "followed" in row or "followedCall" in row:
                bad.append((f"{at} followed with nothing taken", row.get("followed"), None))
            continue
        call = row.get("call")
        pick = call.get("pick") if isinstance(call, dict) else None
        if kind == "map":
            marked = [row[k] for k in ("elites", "safe", "shop") if k in row]
            if "followed" in row:
                n += 1
                bad += differs(f"{at} followed", row["followed"], taken in marked)
            if "followedCall" in row and type(pick) is int and 0 <= pick < len(options):
                n += 1
                bad += differs(f"{at} followedCall", row["followedCall"], taken == options[pick])
            unjudged.append("the run file holds no map coordinates, so the way taken is not compared")
            continue
        if kind not in ("card", "shop", "grid"):
            listed = taken if isinstance(taken, list) else [taken]
            if "followedCall" in row and type(pick) is int and pick < len(ids):
                n += 1
                want = bool({"SKIP", "PROCEED"} & set(listed)) if pick < 0 else str(ids[pick]) in listed
                bad += differs(f"{at} followedCall", row["followedCall"], want)
            agrees = room_agrees(run, kind, floor, [str(t) for t in listed], [str(i) for i in ids])
            if agrees is None:
                unjudged.append(f"the run file does not list what was taken on the {kind} screen")
            else:
                n += 1
                picks["rooms"] += bool(listed)  # nothing listed, nothing compared
                if not agrees:
                    bad.append((f"{at} taken", listed, None))
            continue
        got = run_picks(run, floor)
        if row.get("takenFrom") == "run":
            n += 1
            picks["run_cards"] += kind == "card" or any(str(t).startswith("CARD.") for t in taken)
            wrong = [t for t in taken if str(t).startswith("CARD.") and t not in got]
            if wrong:
                bad.append((f"{at} taken", wrong, sorted(got)))
            if kind == "card" and got & set(ids) - set(taken):
                bad.append((f"{at} taken (missing)", taken, sorted(got & set(ids))))
        else:
            cards = [t for t in taken if str(t).startswith("CARD.")]
            if cards:
                n += 1
                if set(cards) - got:
                    unjudged.append("the mod's choice is not among the run file's cards of the floor")
                else:
                    picks["mod_cards"] += 1
        marks = {o["id"]: o.get("mark") for o in map(_option, options or [])}
        took = bool(row.get("skip") and "SKIP" in taken) or any(marks.get(t) in ("green", "yellow") for t in taken)
        if kind in ("card", "grid") and ("followed" in row or taken and (marked or row.get("skip"))):
            n += 1
            bad += differs(f"{at} followed", row.get("followed"), took)
        elif kind == "shop" and "followed" in row:
            # A shop's buys can be spread over several entries: only a single one that was not followed is certain.
            if len(logged) == 1 and took and not row["followed"]:
                n += 1
                bad.append((f"{at} followed", False, True))
            else:
                unjudged.append("a shop's verdict can rest on buys the row does not list")
        if "followedCall" in row and type(pick) is int and kind == "card" and pick < len(ids):
            n += 1
            want = taken == ["SKIP"] if pick < 0 else ids[pick] in taken
            bad += differs(f"{at} followedCall", row["followedCall"], want)
    run.counts[COMPARED, "help_taken", "runs"] += bool(values)
    for what, count in picks.items():
        run.counts[COMPARED, "help_taken", what] += count
    return n, bad, unjudged


# -- log_unsettled ---------------------------------------------------------------

def rule_unsettled(run):
    """Every floor listed in logUnsettled is a fight floor with no measured row whose log leaves a doubt: the
    encounter was logged more or less often than the run file met it, or one of its logged fights has an undone
    turn or a recorder fault, was cut off, or ran another number of rounds than the run file's turns_taken."""
    listed = run.pub.get("logUnsettled") or []
    if not listed:
        return 0, []
    if run.log is None:
        return 0, [], ["the run has no log here"]
    run = page_run(run)
    shown = {row.get("floor") for row in run.pub.get("measured") or []}
    bad = []
    for floor in listed:
        enc = floor_encounter(run, floor)
        if enc is None or floor in shown:
            bad.append((f"logUnsettled floor {floor}", "listed",
                        "has a measured row" if floor in shown else "not a fight floor"))
            continue
        logged = [f for f in fights_of(run) if f.enc == enc]
        rounds = {room.get("turns_taken") for n in range(1, len(run.nodes) + 1) if floor_encounter(run, n) == enc
                  for room in run.nodes[n - 1].get("rooms") or [] if room.get("model_id") == enc}
        met = sum(floor_encounter(run, n) == enc for n in range(1, len(run.nodes) + 1))
        if len(logged) == met and not any(
                why_not(run, f) or not f.closed or (f.events[-1].get("a") or {}).get("round") not in rounds
                for f in logged):
            bad.append((f"logUnsettled floor {floor}", "listed", "the log settles this fight"))
    return len(listed), bad


RULES = [
    Rule("log_unsettled", "logUnsettled[]", "log fight, turn and error events; the run file's fights",
         rule_unsettled, log=True, needs=_NEEDS + _MEASURED),
    Rule("log_taken", "measured[].taken, arrived, enemyTurns, incomingBySlot",
         "log hit and hp events; the run file's damage_taken", rule_taken, log=True, least=1600, needs=_NEEDS + _MEASURED,
         faults=TAKEN_FAULTS),
    Rule("log_fight_turns", "measured[].floor (which fight the row is read from)",
         "the run file's turns_taken and the log's turn0 events", rule_fight_turns, log=True,
         needs=_NEEDS + _MEASURED),
    Rule("log_damage", "measured[].removed, overkillDealt, overkillBest", "log hit and hp events", rule_damage,
         # 103 items belonged to modded runs no longer published (1,140 to 1,037, same check
         # judging the copy before and after their removal).
         log=True, least=957, needs=_NEEDS + _MEASURED),
    Rule("log_plays", "measured[].draw, played, spent, listPrice, junk, stars, playBySlot, resourceTurns",
         "log draw, play, payment and turn events; card data", rule_plays, log=True,
         least=1540, needs=_NEEDS + _MEASURED + ("game_builds/**",), faults=PLAY_FAULTS),
    Rule("log_support", "measured[].supportBySlot, turnPeakBySlot, cardsGivenBySlot, debuffsBySlot",
         "log events that name a giver and a receiver", rule_support, log=True, least=220, needs=_NEEDS + _MEASURED),
    Rule("log_records", "records.damageInTurn, largestHit, mostOverkill, overkillTotal, blockTotal, energyInTurn",
         "log hit, blk, turn0 and energy+ events", rule_records, log=True, least=1610, needs=_NEEDS + _MEASURED),
    Rule("help_taken", "help[], botHealth", "the mod's help log and the run file's picks", rule_help, log=True,
         needs=_NEEDS + ("run.py", "infra/lambda/ingest/handler.py"), faults=HELP_FAULTS,
         # No `least`: one screen the run file cannot judge keeps a whole run out of `checked`. Full data compared
         # 766 runs, 10,237 room screens, 10,614 card screens taken from the run file and 306 of the mod's own
         # card choices when these were set (about 90% of each). Only verdicts the run file gave count.
         compared=(("runs", "runs with help values compared", 700), ("rooms", "room screens compared", 9200),
                   ("run_cards", "run file card screens compared", 9500),
                   ("mod_cards", "mod card choices compared", 275))),
]
