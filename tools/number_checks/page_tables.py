"""Rules on the Cards, Relics, Events and favorites figures, the home page and the run ratings.

page_harness.js runs the site's own JavaScript on the published data and this file counts the same
figures again from the run files. Only the values handed to the page's formatting are read, not what
a browser prints. Acts, the since-last-change cut and the favorites ranking are rules of the site.

A relic counts as offered only where there was a choice: an ancient's screen, a shop, an event's
options, a multiplayer chest vote. A reward with nothing to choose between is obtained, not offered.
The run file settles the ancient screens and the rewards; offers and picks on shop, event and
multiplayer chest floors are left out here. How often a relic was obtained and bought is recounted
for every floor. Card offers leave out a (run, card) where a card entered the deck that no reward
row picked. Not covered: which stage an event choice is listed under, what an option handed over, and
the offers of relics left on a shop shelf.

The all-player tables and the home page are counted again from users/_stats.json.gz and
_stats_acts.json.gz, which site_totals, act_totals, card_since and event_totals prove against the
runs. Not covered: the Players page cards (rosterEntry in site/boot.js is inside its closure), and
the home page's bar widths and axes.
"""
import functools
import json
import math
import re
from collections import Counter

from number_checks import page
from number_checks.base import Rule, Skipped
from number_checks.page import TOUCH, facts, node_ask, shown

ROOT = page.ROOT
# Each filter the page offers once, and one pair of them.
OFFER_FILTERS = {"all runs shown": {}, "solo": {"players": "solo"},
                 "A8+": {"minAsc": 8}, "Ironclad": {"char": "IRONCLAD"},
                 "act 1": {"act": 1}, "since change": {"since": True},
                 "since change, act 2": {"since": True, "act": 2}}
# What Touch of Orobas hands over in place of a starter relic: no choice of its own.
UPGRADES = TOUCH - {"RELIC.TOUCH_OF_OROBAS"}
MIN_SHARE = 0.10  # a favorite's win rate needs the item picked in this share of the runs
OPTION_KEY = re.compile(r"([A-Z0-9_]+)\.pages\.([A-Z0-9_]+)\.options\.([A-Z0-9_]+)\.title")
DOLLS = {"BING_BONG.title", "MR_STRUGGLES.title", "DAUGHTER_OF_THE_WIND.title"}
# Pages with a single button (Models/Events): the click is in the run file and is no decision, so the
# page lists it under no stage.
ONE_BUTTON = {
    "EVENT.WATERFALL_OF_OBVIOUS_SECRETS": {"ENTER"},
    "EVENT.MUSEUM_OF_TORTURE": {"CONTINUE", "LOCKED.CONTINUE"},
    "EVENT.TINKER_TIME": {"CHOOSE_CARD_TYPE"},
    "EVENT.DENSE_VEGETATION": {"REST.FIGHT"},
    "EVENT.PUNCH_OFF": {"I_CAN_TAKE_THEM.FIGHT"},
    "EVENT.THE_LANTERN_KEY": {"KEEP_THE_KEY.FIGHT"},
}


# -- one run --------------------------------------------------------------------

@functools.lru_cache(maxsize=None)
def build_nums(build):
    return tuple(int(x) for x in re.findall(r"\d+", build or ""))


@functools.lru_cache(maxsize=None)
def versions():
    return page.game_versions()


@functools.lru_cache(maxsize=None)
def counts_since(build, since):
    """Whether a run of `build` played the card as it is now."""
    if not since:
        return True
    index, nums = versions()[1], build_nums(build)
    have = build in index["builds"] or index["mappings"].get(build) in index["builds"]
    return bool(nums) and nums >= build_nums(since) and (have or nums < build_nums(index["first"]))


def option_of(key, event):
    m = OPTION_KEY.fullmatch(key)
    if m and f"EVENT.{m[1]}" == event:
        return m[3] if m[2] == "INITIAL" else f"{m[2]}.{m[3]}"
    return key[:-len(".title")] if event == "EVENT.DOLL_ROOM" and key in DOLLS else key


def walk(doc, seat):
    """One seat's relics and event choices, by floor index:
    got {(relic, act): times obtained}, paid [(floor, {relic: bought at the shop})], offers {relic: [(floor, taken)]} of
    the ancient screens, chosen {relic: picks off those screens}, unclean: the floors whose offers the
    run file does not settle, mixed: relics obtained on one, visits: [(event, [options in order])]."""
    got, paid_at, offers, chosen, visits, unclean, mixed, i = Counter(), [], {}, Counter(), [], set(), set(), 0
    multiplayer = len(doc.get("players") or []) > 1
    blitz, held = doc.get("game_mode") == "blitz", set()
    for act_no, act in enumerate(doc.get("map_point_history") or [], 1):
        for node in act if isinstance(act, list) else ():
            stats = node.get("player_stats") or [{}]
            s = stats[seat] if seat < len(stats) else stats[0]
            rooms = node.get("rooms") or []
            types = {r.get("room_type") for r in rooms}
            event = rooms[0].get("model_id", "") if rooms else ""
            where = act_no + (node.get("map_point_type") == "boss")  # a boss's reward counts to the next act
            rows = s.get("relic_choices") or []
            picked = Counter(r.get("choice") for r in rows if r.get("was_picked"))
            screen = [(page.relic_of(a), bool(a.get("was_chosen"))) for a in s.get("ancient_choice") or []]
            paid = Counter(r for r in s.get("bought_relics") or [] if r)
            here = picked | Counter(rid for rid, took in screen if took) | paid
            for rid, n in here.items():
                if rid:
                    got[rid, where if where <= 3 else None] += n
            shop = "shop" in types or node.get("map_point_type") == "shop"
            # Lord's Parasol (and Blitz) hand a shop's stock over, so nothing there is bought.
            if shop and (paid or picked) and not (blitz or "RELIC.LORDS_PARASOL" in held):
                paid_at.append((i, paid or picked))
            event_room = bool(rooms) and rooms[0].get("room_type") == "event" and not screen
            if screen and len(screen) >= 2:
                on = {rid for rid, _ in screen}
                for rid, took in screen:
                    offers.setdefault(rid, []).append((i, took))
                    chosen[rid] += took
                for r in rows:
                    if r.get("choice") and not r.get("was_picked") and r["choice"] not in on:
                        offers.setdefault(r["choice"], []).append((i, False))
            elif (screen or shop or event_room or event == "EVENT.FAKE_MERCHANT"
                  or (multiplayer and ("treasure" in types or node.get("map_point_type") == "treasure"))):
                unclean.add(i)
                mixed.update(here)
            if event_room and node.get("map_point_type") != "ancient":
                keys = [(c.get("title") or {}).get("key") for c in s.get("event_choices") or []]
                keys = [option_of(k, event) for k in keys if k]
                if keys:
                    visits.append((event, keys))
            held |= set(picked)
            held -= set(s.get("relics_removed") or [])
            i += 1
    return {"got": got, "paid": paid_at, "offers": offers, "chosen": chosen, "unclean": unclean,
            "mixed": mixed, "visits": visits}


def known_runs(player):
    """(published runs that have a run file, their facts, how many have none), once for both rules."""
    cached = getattr(player, "_tables", None)
    if cached is None:
        runs, known, lost = [], {}, 0
        for ts in sorted(player.pubs):
            seat = player.seats.get(ts)
            if ts not in player.docs or seat is None:
                lost += 1
                continue
            shared = getattr(player, "_page", None)
            f = dict(shared[1][ts]) if shared else facts(player.docs[ts], seat, player.pubs[ts])
            f["build"] = player.docs[ts].get("build_id") or ""
            f.update(walk(player.docs[ts], seat))
            run = player.runs.get(ts)
            f["blitz"] = player.docs[ts].get("game_mode") == "blitz"
            f["cards_at"], f["shop_at"], f["ambiguous"] = page.shop_views(
                f, player.docs[ts], player.pubs[ts], run and run.shop_splits())
            f["dirty"] = f["mixed"] | {r for r, rows in (player.pubs[ts].get("relicsOffered") or {}).items()
                                       if any(x.get("floor") in f["unclean"] for x in rows)}
            runs.append(player.pubs[ts])
            known[ts] = f
        cached = player._tables = runs, known, lost
    return cached


# -- expected: the pick tables ----------------------------------------------------

def act_of(f, i):
    n = f["nodes"][i]
    act = n["act"] + 1 if n["type"] == "boss" else n["act"]
    return act if 1 <= act <= 3 else None


def card_shares(f, view="cards_at"):
    """{act, 0 for any: [(card, times picked, times left)]} of one run's rewards ("cards_at") or shop offers
    ("shop_at"), worked out once for all filters."""
    out = f.get("shares " + view)
    if out is None:
        sums = {0: {}}
        for card, floors in f[view].items():
            if card in f["ambiguous"]:
                continue
            for i, (picked, left) in floors.items():
                for key in (0, act_of(f, i)):
                    if key is None:
                        continue
                    have = sums.setdefault(key, {}).get(card)
                    if have is None:
                        sums[key][card] = [picked, left]
                    else:
                        have[0] += picked
                        have[1] += left
        out = f["shares " + view] = {key: [(card, p, s) for card, (p, s) in cards.items()] for key, cards in sums.items()}
    return out


def card_table(runs, act, since, view="cards_at"):
    last, out = versions()[0], {}
    for f in runs:
        for card, picked, left in card_shares(f, view).get(act or 0, ()):
            if since and not counts_since(f["build"], last.get(card)):
                continue
            b = out.get(card)
            if b is None:
                b = out[card] = {"offered": 0, "picked": 0, "wonWhenPicked": 0, "wonWhenSkipped": 0, "skippedRuns": 0, "runs": 0,
                                 "first": f["build"], "last": f["build"]}
            b["offered"] += picked + left
            b["picked"] += picked
            b["skippedRuns"] += left  # what "Win % unbought" divides by
            b["runs"] += 1
            if f["won"]:
                b["wonWhenPicked"] += picked
                b["wonWhenSkipped"] += left
            if build_nums(f["build"]) < build_nums(b["first"]):
                b["first"] = f["build"]
            if build_nums(f["build"]) > build_nums(b["last"]):
                b["last"] = f["build"]
    return out


def relic_table(runs, act):
    out = {}
    for f in runs:
        for relic, rows in f["offers"].items():
            if relic in f["dirty"] or relic in UPGRADES:
                continue
            for i, took in rows:
                if act and act_of(f, i) != act:
                    continue
                b = out.setdefault(relic, Counter(offered=0, picked=0, wonWhenPicked=0, skipped=0, wonWhenSkipped=0))
                won = f["won"]
                b.update(offered=1, picked=took, skipped=not took, wonWhenPicked=took and won,
                         wonWhenSkipped=not took and won)
    return out


def obtained_table(runs, act):
    out = {}
    for f in runs:
        for (relic, where), n in f["got"].items():
            if (act and where != act):
                continue
            b = out.setdefault(relic, [0, 0])
            b[0] += n
            b[1] += n * f["won"]
    return out


def compare(t, what, got, want):
    """One check for each item and field."""
    for key in sorted(set(got) | set(want)):
        a, b = got.get(key), want.get(key)
        if a is None or b is None:
            t.check(f"{what} {key} listed", a is not None, b is not None)
            continue
        for field, value in b.items():
            t.check(f"{what} {key} {field}", a.get(field), value)


def check_events(t, name, got, runs):
    want = {}
    for f in runs:
        for event, taken in f["visits"]:
            b = want.setdefault(event, {"v": 0, "o": {}, "s": {}})
            b["v"] += 1
            for store, options in (("o", taken[:1]), ("s", taken)):
                for option in options:
                    cell = b[store].setdefault(option, [0, 0])
                    cell[0] += 1
                    cell[1] += f["won"]
    for event in sorted(set(want) | set(got)):
        g, w = got.get(event), want.get(event)
        t.check(f"{name}: {event} visits", g and g["v"], w and w["v"])
        if not g or not w:
            continue
        t.check(f"{name}: {event} options and wins", {o: c[:2] for o, c in g["o"].items()}, w["o"])
        staged = {}
        for stage in g["s"].values():
            for option, cell in stage.items():
                have = staged.setdefault(option, [0, 0])
                have[0] += cell[0]
                have[1] += cell[1]
        t.check(f"{name}: {event} choices over all stages and wins", staged,
                {o: c for o, c in w["s"].items() if o not in ONE_BUTTON.get(event, ())})


def favorite_tallies(runs, act):
    """{(character, kind, item): [times taken, wins, buys, buy wins, buys that are no reward]}; a relic is
    taken by every way of getting it. A card picked at a Blitz shop is both a buy and a reward."""
    out = {}

    def add(key, n, won, bought, paid=0):
        q = out.get(key)
        if q is None:
            q = out[key] = [0, 0, 0, 0, 0]
        q[0] += n
        q[1] += n * won
        q[2] += bought
        q[3] += bought * won
        q[4] += paid

    for f in runs:
        char, won = f["char"], f["won"]
        for view in ("cards_at", "shop_at"):
            for card, floors in f[view].items():
                if card in f["ambiguous"]:
                    continue
                for i, (picked, _) in floors.items():
                    if picked and (not act or act_of(f, i) == act):
                        paid = picked if view == "shop_at" else 0
                        # A reward screen inside a shop is no buy, except a Blitz shop's, which is paid for.
                        blitz = f["blitz"] and f["nodes"][i]["type"] == "shop"
                        add((char, "cards", card), picked, won, picked if blitz else paid, paid)
        for (relic, where), n in f["got"].items():
            if not act or where == act:
                add((char, "relics", relic), n, won, 0)
    return out


def relic_buys(runs, act):
    """{(character, relic): [buys, buy wins]}."""
    out = {}
    for f in runs:
        for i, paid in f["paid"]:
            if act and act_of(f, i) != act:
                continue
            for relic, n in paid.items():
                q = out.setdefault((f["char"], relic), [0, 0])
                q[0] += n
                q[1] += n * f["won"]
    return out


def check_picks(t, name, picks, tallies, real, per_char, cards):
    """The three favorites of each view are the top of the recounted tallies."""
    for view, choice in picks.items():
        kind = view.split("/")[1]
        items = {}
        for (char, k, item), q in tallies.items():
            if k != kind or char not in choice["list"]:
                continue
            b = items.setdefault(item, [0, 0, 0, 0, 0])  # taken, wins, buys, runs, chosen
            b[4] += real[char, k, item]
            b[0] += q[0]
            b[1] += q[1]
            b[3] += per_char[char, kind]
            if kind == "relics" or cards.get(item, {}).get("pool") in (char, "colorless"):
                b[2] += q[2]
        rated = {i: q[1] / q[0] for i, q in items.items() if q[0] >= max(1, math.ceil(q[3] * MIN_SHARE))}
        for field, scores in (("picked", {i: q[4] for i, q in items.items() if q[4] > 0}), ("win", rated),
                              ("bought", {i: q[2] for i, q in items.items() if q[2]})):
            picked = choice[field]
            t.check(f"{name}: favorite {view} {field} is a top one",
                    None if picked is None else scores.get(picked), max(scores.values(), default=None))


def check_favorites(t, name, fav, runs, act, cards):
    tallies = favorite_tallies(runs, act)
    for (char, relic), (n, won) in relic_buys(runs, act).items():
        if (char, "relics", relic) in tallies:
            tallies[char, "relics", relic][2:] = n, won
    got = {(c, kind, i): q for c, kinds in fav["tallies"].items() for kind, ids in kinds.items()
           for i, q in ids.items()}
    for key in sorted(set(got) | set(tallies)):
        t.check(f"{name}: favorites tally {' '.join(key)}", got[key][:4] if key in got else None,
                tallies[key][:4] if key in tallies else None)
    # Taken with no choice (slot 7) is every relic not picked off an ancient's screen, judged for the
    # relics no run got on an unsettled floor. The ranking of the rest goes by the page's own count.
    chosen, mixed = Counter(), set()
    for f in runs:
        mixed.update((f["char"], r) for r in f["dirty"])
        for relic, rows in f["offers"].items():
            chosen[f["char"], relic] += sum(took and (not act or act_of(f, i) == act) for i, took in rows)
    real = {}
    for key, q in tallies.items():
        char, kind, item = key
        given = got[key][6] if key in got else 0
        if kind == "relics" and (char, item) not in mixed:
            want = q[0] - chosen[char, item]
            t.check(f"{name}: favorites taken with no choice {' '.join(key)}", given, want)
            given = want
        real[key] = q[0] - (given if kind == "relics" else q[4])  # a card's shop buys are no reward pick
    runs_of = Counter(f["char"] for f in runs)
    part, whole = Counter(), Counter()
    for totals, table in ((part, tallies), (whole, favorite_tallies(runs, 0) if act else tallies)):
        for (char, kind, _), q in table.items():
            if True:
                totals[char, kind] += q[0]
    # An act sees part of a run's picking, so its win-rate bar is scaled by that share.
    per_char = {(c, k): n * (part[c, k] / whole[c, k] if act and whole[c, k] else 1)
                for c, n in runs_of.items() for k in ("cards", "relics")}
    check_picks(t, name, fav["picks"], tallies, real, per_char, cards)


def tables_partial(player):
    t = page.Tally(player.slug)
    runs, known, lost = known_runs(player)
    if lost:
        t.unjudged["published run with no run file for its player, left out"] += lost
    if not runs:
        return t.value()
    drop = {"cardsOffered": {}, "relicsOffered": {}}
    for run in runs:
        f = known[run["ts"]]
        drop["cardsOffered"][run["ts"]] = sorted(f["ambiguous"])
        drop["relicsOffered"][run["ts"]] = sorted(f["dirty"] | UPGRADES)
        t.unjudged["card offers left out: the card entered the deck with no reward row picking it (run, card)"] \
            += len(f["ambiguous"])
        t.unjudged["relic offers left out: shop, event and multiplayer chest floors (run, relic)"] \
            += len(f["dirty"] - UPGRADES)
    shown_tables = page.page_ask(player, "tables", runs, ask=node_ask, drop=drop, filters=OFFER_FILTERS)
    cards = page.catalog(player.data)["cardData"]
    for name, flt in OFFER_FILTERS.items():
        view, mine, act = shown_tables[name], shown(known, flt), flt.get("act")
        compare(t, f"{name}: card", view["cards"], card_table(mine, act, flt.get("since")))
        compare(t, f"{name}: shop card", view["cardsShops"], card_table(mine, act, flt.get("since"), "shop_at"))
        if flt.get("since"):
            continue  # relics, events and favorites have no such cut
        compare(t, f"{name}: relic", {r: b for r, b in view["relics"].items() if b["offered"]},
                relic_table(mine, act))
        compare(t, f"{name}: relic",
                {r: {"obtained": b["obtained"], "won obtained": b["wonObtained"]}
                 for r, b in view["relicsAll"].items() if b["obtained"]},
                {r: {"obtained": n, "won obtained": w} for r, (n, w) in obtained_table(mine, act).items()})
        check_favorites(t, name, view["fav"], mine, act, cards)
        if not act:
            check_events(t, name, view["events"], mine)
    return t.value()


# -- the all-player figures -------------------------------------------------------

SITE_FILTERS = {"all": {}, "solo": {"players": "solo"}, "multiplayer": {"players": "multi"},
                "Ironclad": {"char": "IRONCLAD"}, "A8+": {"minAsc": 8}, "act 1": {"act": 1}, "act 2": {"act": 2},
                "act 3": {"act": 3}, "since change": {"since": True},
                "since change, act 2": {"since": True, "act": 2}}


def stored_sum(stats, acts, flt):
    """The stored totals a filter selects: ({(character, kind, item): slots}, {(character, event): tally},
    {character: runs})."""
    picks, events, runs = {}, {}, Counter()
    act, last = str(flt.get("act") or ""), versions()[0]
    for party in [flt["players"]] if flt.get("players") else ["solo", "multi"]:
        by_act = acts[party]["actPicks"].get(act, {}).get("asc", {}) if act else {}
        for key, cohort in (stats[party].get("ascPicks") or {}).items():
            level = 11 if key == "dread" else int(key) if key.isdigit() else None
            if flt.get("minAsc") and (level is None or level < flt["minAsc"]):
                continue
            for char, pair in (cohort.get("chars") or {}).items():
                runs[char] += pair[0]
            for char, kinds in ((by_act.get(key) if act else cohort.get("picks")) or {}).items():
                for kind in ("cards", "cardsSince", "relics"):
                    for item, q in (kinds.get(kind) or {}).items():
                        have = picks.setdefault((char, kind, item), [0] * 10)
                        for i, n in enumerate(q[:10]):
                            have[i] += n
                for event, ev in (kinds.get("events") or {}).items():
                    have = events.setdefault((char, event), {"v": 0, "o": {}, "s": {}})
                    have["v"] += ev["v"]
                    for store, options in [(have["o"], ev.get("o"))] + [
                            (have["s"].setdefault(stage, {}), found) for stage, found in (ev.get("s") or {}).items()]:
                        for option, value in (options or {}).items():
                            cell = store.setdefault(option, [0, 0])
                            cell[0] += value[0]
                            cell[1] += value[1]
    return picks, events, runs


def check_site_view(t, name, view, stats, acts, flt, cards):
    picks, events, runs = stored_sum(stats, acts, flt)
    chars = [flt["char"]] if flt.get("char") else sorted({k[0] for k in picks} | {k[0] for k in events})
    last = versions()[0]
    want = {"cards": {}, "cardsShops": {}, "relics": {}}
    for (char, kind, item), q in picks.items():
        if char not in chars:
            continue
        if kind == "relics":
            shares = [("relics", q[:8])]
        elif kind == ("cardsSince" if flt.get("since") and last.get(item) else "cards"):
            # a reworked card counts from its own tally under "since change", any other from the whole one.
            # [offers, picks, pick wins, wins skipped] of the Rewards view and of the Shops view: rewards are
            # what is left of the total once the shop's share and the granted ones are out.
            shares = [("cards", [q[4] - q[8], q[0] - q[6] - q[2], q[1] - q[7] - q[3], q[5] - q[9]]),
                      ("cardsShops", [q[8], q[2], q[3], q[9]])]
        else:
            continue
        for table, counts in shares:
            have = want[table].setdefault(item, [0] * len(counts))
            for i, n in enumerate(counts):
                have[i] += n
    shop_split = stats.get("shopVersion") and (not flt.get("act") or acts.get("shopVersion"))
    if not shop_split:
        t.unjudged["the totals have no shopVersion, so the page hides the all-player card columns"] += 1
    for kind, table in want.items():
        if kind != "relics" and not shop_split:
            continue
        got = view[kind] or {}
        for item in sorted(set(got) | set(table)):
            have, expected = got.get(item), table.get(item)
            # The page's relic tallies carry two slots past the eight it reads.
            t.check(f"{name}: all players {kind} {item}", have and have[:len(expected)] if expected else have,
                    expected)
    if flt.get("since"):
        return
    if not flt.get("act"):
        merged = {}
        for (char, event), ev in events.items():
            if char not in chars:
                continue
            into = merged.setdefault(event, {"v": 0, "o": {}, "s": {}})
            into["v"] += ev["v"]
            for stage, options in [("", ev["o"])] + list(ev["s"].items()):
                store = into["s"].setdefault(stage, {}) if stage else into["o"]
                for option, cell in options.items():
                    have = store.setdefault(option, [0, 0])
                    have[0] += cell[0]
                    have[1] += cell[1]
        got = view.get("events") or {}
        for event in sorted(set(got) | set(merged)):
            g = got.get(event)
            g = g and {"v": g["v"], "o": {o: c[:2] for o, c in g["o"].items()},
                       "s": {k: {o: c[:2] for o, c in v.items()} for k, v in g["s"].items()}}
            t.check(f"{name}: all players event {event}", g, merged.get(event))
    # The favorites take every character in view, whatever the filter's character.
    tallies = {k: [q[0], q[1], q[2], q[3]] for k, q in picks.items() if k[1] != "cardsSince"}
    real = {k: picks[k][0] - picks[k][6] - (picks[k][2] if k[1] == "cards" else 0) for k in tallies}
    part, whole = Counter(), Counter()
    every = stored_sum(stats, acts, {**flt, "act": 0})[0] if flt.get("act") else picks
    for totals, table in ((part, picks), (whole, every)):
        for (char, kind, _), q in table.items():
            totals[char, kind] += q[0]
    per_char = {(c, k): n * (part[c, k] / whole[c, k] if flt.get("act") and whole[c, k] else 1)
                for c, n in runs.items() for k in ("cards", "relics")}
    fav = view.get("fav")
    t.check(f"{name}: all players favorites shown", bool(fav), bool(runs))
    if fav:
        check_picks(t, f"{name}: all players", fav["picks"], tallies, real, per_char, cards)


def nodes_of_tree(tree):
    yield tree
    for child in tree.get("k") or ():
        yield from nodes_of_tree(child)


def texts(tree):
    return [n["t"] for n in nodes_of_tree(tree) if n.get("t")]


def pct(w, n):
    return f"{page.fixed(100 * w / n):.1f}%" if n else "\u2014"


def check_home(t, home, stats, players, cards):
    solo, multi = stats.get("solo") or {}, stats.get("multi") or {}
    tiles = {texts(n)[0]: texts(n)[1:] for n in nodes_of_tree(home["top"]) if n.get("c") == "card"}
    daily = max(0, stats.get("allRuns", 0) - solo.get("runs", 0) - multi.get("runs", 0))
    hours = int((solo.get("minutes", 0) + multi.get("minutes", 0)) / 60 + 0.5)
    winners = [f"{sum(p.get(k, 0) > 0 for p in players):,}" for k in ("a10", "dread")]
    t.check("home: Players", tiles.get("Players"),
            [f"{len(players):,}", f"{winners[0]} with an A10 win \u00b7 {winners[1]} with a Dread win"])
    sub = f"{solo.get('runs', 0):,} solo \u00b7 {multi.get('runs', 0):,} multiplayer" \
        + (f" \u00b7 {daily:,} daily, Blitz and Custom" if daily else "")
    t.check("home: Runs uploaded", tiles.get("Runs uploaded"), [f"{stats.get('allRuns', 0):,}", sub])
    t.check("home: Hours played", tiles.get("Hours played"), [f"{hours:,}"])
    for label, m in (("Solo win %", solo), ("Multi win %", multi)):
        t.check(f"home: {label}", tiles.get(label),
                [pct(m.get("wins", 0), m.get("runs", 0)), f"{m.get('wins', 0):,} of {m.get('runs', 0):,}"])
    sections = [n for n in nodes_of_tree(home["lists"] or {}) if (n.get("c") or "").split(" ")[0] == "site-list"]
    t.check("home: lists drawn", len(sections), 4)
    if len(sections) != 4:
        return
    rates = [[x for x in texts(n) if " \u00b7 " in x and "%" in x] for n in sections]
    pooled = Counter()
    for m in (solo, multi):
        for c, (n, _) in (m.get("chars") or {}).items():
            pooled[c] += n

    def lane(pairs, key):
        n, w = pairs.get(key, [0, 0])
        return [f"{pct(w, n)} \u00b7 {n:,}"] if n else []

    t.check("home: win rate by character", rates[0],
            [x for c in sorted(pooled, key=lambda c: -pooled[c]) for m in (solo, multi)
             for x in lane(m.get("chars") or {}, c)])
    killers = Counter()
    for m in (solo, multi):
        killers.update(m.get("killers") or {})
    # The list's own texts end with the five marks of its axis.
    t.check("home: deadliest fights", [x for x in texts(sections[1]) if re.fullmatch(r"[\d.]+%|\u2014", x)][:-5],
            [pct((m.get("killers") or {}).get(enc, 0), max(0, m.get("runs", 0) - m.get("wins", 0)))
             for enc, _ in sorted(killers.items(), key=lambda kv: -kv[1])[:10] for m in (solo, multi)])
    for at, kind in ((2, "cards"), (3, "relics")):
        both = {}
        for m in (solo, multi):
            for item, (n, w) in (m.get(kind) or {}).items():
                have = both.setdefault(item, [0, 0])
                have[0] += n
                have[1] += w
        ranked = sorted((i for i, (n, _) in both.items() if n >= 10 and (kind == "relics" or cards.get(i, {}).get(
            "rarity") not in ("Basic", "Common", "Curse", "Status", "Token"))),
            key=lambda i: (-both[i][1] / both[i][0], -both[i][0]))[:10]
        t.check(f"home: {kind} in winning runs", rates[at],
                [x for item in ranked for m in (solo, multi) for x in lane(m.get(kind) or {}, item)])


def site_checks(data, t):
    stats = page.read_gz(data / "users" / "_stats.json.gz")
    acts = page.read_gz(data / "users" / "_stats_acts.json.gz")
    players = page.read_gz(data / "users" / "_index.json.gz").get("players") or []
    reply = node_ask({"op": "site", "catalog": page.full_catalog(data), "stats": stats, "acts": acts, "players": players,
                      "filters": SITE_FILTERS})
    cards = page.catalog(data)["cardData"]
    for name, flt in SITE_FILTERS.items():
        check_site_view(t, name, reply["views"][name], stats, acts, flt, cards)
    check_home(t, reply["home"], stats, players, cards)


def tables_finish(data, partials):
    t = page.Tally("site")
    need = ("_stats", "_stats_acts", "_index")
    if all((data / "users" / f"{name}.json.gz").is_file() for name in need):
        try:
            site_checks(data, t)
        except Skipped as why:
            return why
    else:
        t.unjudged["a site totals file or the player list is missing, so the all-player figures were not read"] += 1
    return page.finish(data, {**partials, "~site": t.value()})


# -- run ratings ------------------------------------------------------------------
# A reading sets a run's fights against winners' averages of the same fights (_fight-demand, which
# fight_lines proves against the runs). The scale that turns them into a word is the site's own rule.

ACT_MIN, OP_ACTS, TOUGH = 3, {2, 3}, 8
FUR_COAT = "RELIC.FUR_COAT"
WORDS = {"behind": "Rough", "meeting": "Mid", "ahead": "Hype"}
LANE_WORDS = ("Rough", "Mid", "Hype", "OP")


def band(value, edges):
    return "behind" if value < edges[0] else "ahead" if value > edges[1] else "meeting"


def verdict(turns, taken, win_turns, win_taken, cut):
    pace, guard = win_turns / turns, (win_taken + 1) / (taken + 1)
    held = band(guard, cut["guard"])
    return "ahead" if held == "meeting" and pace > cut["pace"][1] and guard >= 1 else held


_shown = {}


def thresholds(win_turns, win_taken, cut):
    """[most damage still Hype (-1: none), least that is Rough, most turns still fast, fewest slow]."""
    key = win_turns, win_taken, *cut["guard"], *cut["pace"]
    if key not in _shown:
        def guard(taken):
            return (win_taken + 1) / (taken + 1)

        def edge(start, near, more):
            """The last whole number from `start` on for which `more` holds, looked for from `near`."""
            n = max(start, int(near))
            while n > start and not more(n):
                n -= 1
            while more(n + 1):
                n += 1
            return n

        (low_guard, high_guard), (low_pace, high_pace) = cut["guard"], cut["pace"]
        hype = edge(-1, (win_taken + 1) / high_guard - 1, lambda t: guard(t) > high_guard)
        low = edge(-1, (win_taken + 1) / low_guard - 1, lambda t: not guard(t) < low_guard) + 1
        fast = edge(0, win_turns / high_pace, lambda t: win_turns / t > high_pace)
        slow = edge(0, win_turns / low_pace, lambda t: not win_turns / t < low_pace) + 1
        _shown[key] = [hype, low, fast, slow]
    return _shown[key]


# A fight's reward gold by kind of fight, [below Poverty, from it (ascension 3) on].
REWARD_GOLD = {"BOSS": [(100, 100), (75, 75)], "ELITE": [(35, 45), (26, 33)], "": [(10, 20), (7, 15)]}


def gold_from_reward(f, n):
    """Whether an abandoned run's last floor shows its fight's gold taken off the reward screen. Gold a fight in
    progress hands out (Maw Bank's 12 on entering, Hand of Greed's 20 or 25 a kill) never counts, and an event's
    fight can't be told."""
    gold, enc = n["gold"], n["enc"]
    if not f["abandoned"] or gold <= 0 or enc.startswith("EVENT."):
        return False
    held = {item for item, _, _ in [*f["held_cards"], *f["held_relics"]]}
    amounts = {gold}
    if "RELIC.MAW_BANK" in held:
        if gold == 12:
            return False
        amounts.add(gold - 12)
    if "CARD.HAND_OF_GREED" in held and amounts & {20, 25, 40, 45, 50}:
        return False
    if "RELIC.AMETHYST_AUBERGINE" in held:
        amounts |= {a - 15 for a in amounts}
    low, high = REWARD_GOLD[next((k for k in ("BOSS", "ELITE") if enc.endswith("_" + k)), "")][(f["asc"] or 0) >= 3]
    return any(low <= a <= high for a in amounts)


ORDER = ("behind", "meeting", "ahead")


def marks(sums, cut):
    """[verdict, speed mark, damage mark] of (turns, taken, winners' turns, winners' taken)."""
    turns, taken, win_turns, win_taken = sums
    return [verdict(*sums, cut), band(win_turns / turns, cut["pace"]), band((win_taken + 1) / (taken + 1), cut["guard"])]


def reading(f, demand):
    """([per act: act, turns, taken, winners' turns, winners' taken, verdict, the four thresholds],
    the run's: the same without the act, plus OP, or None). The ending fight (a lost run's, on its final
    floor, not survived) adds its damage taken, and winners', only where that lowers the damage ratio, and
    nothing to either side's turns. It never makes an act Hype by filling it up, nor lifts a mark of the run."""
    cuts, encounters = demand["cuts"], demand["encounters"]
    nodes = f["nodes"]
    last = nodes[-1] if nodes and not f["won"] and nodes[-1]["turns"] and not nodes[-1]["survived"] \
        and not gold_from_reward(f, nodes[-1]) else None
    tier, acts, end = int((f["asc"] or 0) >= TOUGH), {}, None
    for n in nodes:
        if not n["turns"]:
            continue
        d = encounters.get(n["fight"] or n["enc"])
        line = d and d["tiers"][tier]
        how = line and (f["mp"] and line.get("coop") or line)
        if not how or not how.get("turns"):
            continue
        taken = max(0, n["dmg"] - n["healed"])
        if n is last:
            end = n["act"], [0, taken, 0, how["taken"]]
            continue
        a = acts.setdefault(n["act"], [0, 0, 0, 0, 0])
        a[0] += 1
        for k, v in enumerate((n["turns"], taken, how["turns"], how["taken"]), 1):
            a[k] += v

    def add(x, y):
        return [i + j for i, j in zip(x, y)]

    def lowers(x, y):
        both = add(x, y)
        return (both[3] + 1) / (both[1] + 1) < (x[3] + 1) / (x[1] + 1)

    rated, pool, without, ahead = [], [0, 0, 0, 0], [0, 0, 0, 0], set()
    for act, (count, *sums) in sorted(acts.items()):
        cut = cuts["acts"][act - 1] if act - 1 < len(cuts["acts"]) else cuts["run"]
        shown_sums = sums if count >= ACT_MIN else None
        if end and end[0] == act and count + 1 >= ACT_MIN and lowers(sums, end[1]):
            both = add(sums, end[1])
            if shown_sums or verdict(*both, cut) != "ahead":
                shown_sums = both
        if not shown_sums:
            continue
        word = verdict(*shown_sums, cut)
        if word == "ahead":
            ahead.add(act)
        rated.append([act, *shown_sums, word, *thresholds(shown_sums[2], shown_sums[3], cut)])
        pool = add(pool, sums)
        if count >= ACT_MIN:
            without = add(without, sums)
    if not rated:
        return rated, None
    total = add(pool, end[1]) if end and lowers(pool, end[1]) else pool
    if without[0]:
        better = zip(marks(total, cuts["run"]), marks(without, cuts["run"]))
        lowered = bool(end) and lowers(without, end[1])
        if any(ORDER.index(now) > ORDER.index(was) for now, was in better) or lowered and total == pool:
            total = add(without, end[1]) if lowered else without
    elif verdict(*total, cuts["run"]) == "ahead":
        return rated, None
    return rated, [*total, verdict(*total, cuts["run"]), *thresholds(total[2], total[3], cuts["run"]),
                   OP_ACTS <= ahead]


def word_of(f, total):
    return "Unrated" if not total or f["mode"] == "dread" else "OP" if total[-1] else WORDS[total[4]]


def ratings_partial(player):
    t = page.Tally(player.slug)
    runs, known, lost = known_runs(player)
    if lost:
        t.unjudged["published run with no run file for its player, left out"] += lost
    if not runs:
        return t.value()
    demand = page.catalog(player.data)["fightDemand"]
    if not demand or not demand.get("cuts"):
        raise Skipped("users/_fight-demand.json.gz has no cut points to rate against")
    reply = page.page_ask(player, "ratings", runs, ask=node_ask, filters=page.OVERVIEW_FILTERS)
    words = {}
    for ts, got in reply["runs"].items():
        f = known[int(ts)]
        if FUR_COAT in f["relic_ids"] or any(i == FUR_COAT for i, _, _ in f["held_relics"]):
            t.unjudged["run held Fur Coat: which fights it halved comes from the mod's log (run)"] += 1
            total = got["total"]
            words[f["ts"]] = word_of(f, total and [*total[:4], total[4], total[-1]])
            continue
        acts, total = reading(f, demand)
        t.check(f"{ts} rating inputs and cut points per act", got["acts"], acts)
        t.check(f"{ts} rating inputs and cut points for the run", got["total"], total)
        words[f["ts"]] = word_of(f, total)
    for name, flt in page.OVERVIEW_FILTERS.items():
        view, mine = reply["filters"][name], shown(known, flt)
        by_char = {}
        for r in mine:
            by_char.setdefault(r["char"], []).append(r)
        # The chart has a row for every character of the profile, zeros included.
        for char in sorted(set(by_char) | set(view["readings"])):
            count = Counter(words[r["ts"]] for r in by_char.get(char, []))
            t.check(f"{name}: {char} runs per rating", view["readings"].get(char),
                    ", ".join(f"{w}: {count[w]}" for w in (*LANE_WORDS, "Unrated")))
        for char, rs in by_char.items():
            pool = [0, 0, 0, 0]
            for tier in {int(r["asc"] is not None and r["asc"] >= TOUGH) for r in rs if r["mode"] != "dread"}:
                for k, v in enumerate((demand["ratings"].get(char) or {}).get(str(tier), [])):
                    pool[k] += v
            want = ", ".join(f"{w}: {v}" for w, v in zip(LANE_WORDS, pool)) if sum(pool) else None
            t.check(f"{name}: {char} all players per rating", view["pool"].get(char), want)
    return t.value()


def rule(name, field, truth, partial, done, least, relies=()):
    return Rule(name, field, truth, partial=partial, finish=done, needs=(*page.PAGE_FILES, "card_versions.json",
                "game_builds/*.json", "tools/game_builds_policy.json"), least=least, relies=relies)


RULES = [
    rule("page_tables", "Cards, Relics, Events, favorites and home page figures",
         "run files, counted again, and for all players the stored totals; node runs the page's own functions",
         tables_partial, tables_finish, 1_750_000, relies=("game_values", "card_rows", "card_verdict")),
    rule("page_ratings", "run rating inputs, cut points and runs per rating",
         "run files against the winners' averages in _fight-demand; the scale is the site's own rule and stays "
         "unproven", ratings_partial, page.finish, 38_800),
]
