"""The Partners page's figures, per team, against every member's run file.

page_harness.js opens the page the way a visitor does (renderPartnersPage: the list of teams, then
each team's view) and records what the panels were drawn from. Here the same figures are counted
again. A team's runs are the owner's runs whose published links name exactly that team, each link
answered by the member's own (the coop_links rule checks the links against the run files), so a run
with one more uploader belongs to the bigger team only.

Who played what, decks, relics, floors, fights and results come from each player's run file. The
turn peaks, teammate, debuff and chest roll figures come from the mod's log, which the run file does
not hold: the best (or the sum) is picked again from the published per-run values, which other rules
check run by run. Which synergies a deck has is the site's own grouping, so the page's function names
them for the run file's deck and only the counting is checked.
"""
import json
import subprocess
import sys
import zlib
from collections import Counter

from number_checks import page
from number_checks.base import Rule, Skipped

# Marks a failing row as a traced site mistake: the page shows exactly what that mistake gives.
ROOM_FIGHT = " [fights in ? rooms left out]"
ROOM_FIGHT_WHY = "the Partners page's Most lethal fights leaves out fights met in ? rooms"

_synergy = None


def synergy_table():
    """The deck synergy table the built site gives the page, built in a process of its own."""
    global _synergy
    if _synergy is None:
        code = "import json, build_site; print(json.dumps(build_site.build_synergy()))"
        done = subprocess.run([sys.executable, "-c", code], cwd=page.ROOT, capture_output=True, encoding="utf-8",
                              timeout=page.NODE_SECONDS, creationflags=page.NO_WINDOW)
        _synergy = json.loads(done.stdout.splitlines()[-1]) if done.returncode == 0 and done.stdout else {}
    return _synergy or None


def card_props(card):
    """A run file's saved card values, as {name: value}."""
    return {p["name"]: p["value"] for group in (card.get("props") or {}).values()
            if isinstance(group, list) for p in group if isinstance(p, dict) and "name" in p}


def run_facts(doc, seat, pub, run):
    f = page.facts(doc, seat)
    # the page's "offered and picked" counts reward screens only, never a shop's shelf
    f["cards_at"], _, f["ambiguous"] = page.shop_views(f, doc, pub, run and run.shop_splits())
    players = doc["players"]
    player = players[seat] if seat < len(players) else players[0]
    fought = []  # (encounter, map point type, act, passed or None, ended)
    history = [n for act in doc.get("map_point_history") or [] for n in (act if isinstance(act, list) else ())]
    rewarded = set()
    for i, (node, n) in enumerate(zip(history, f["nodes"])):
        stats = node.get("player_stats") or []
        if any(s.get("card_choices") or s.get("gold_gained") or s.get("relic_choices") for s in stats):
            rewarded.add(i)
    hidden = {i for i, n in enumerate(f["nodes"])
              if n["map"] not in ("monster", "elite", "boss") and n["fight"] == n["enc"]}
    for i, n in enumerate(f["nodes"]):
        if n["map"] in ("monster", "elite", "boss") or n["turns"]:
            fought.append((i, n["fight"] or n["enc"], n["map"], n["act"], n["alive_any"]))
    return {
        "won": f["won"], "abandoned": f["abandoned"], "mins": f["mins"], "mode": f["mode"], "asc": f["asc"],
        "char": f["char"], "party": f["party"], "seat": f["seat"], "killed": f["killed"],
        "deck": f["deck"], "relics": f["relic_ids"], "floors": f["floor"], "rewarded": rewarded,
        "fought": fought, "hidden": hidden, "ambiguous": f["ambiguous"],
        "offers": {c: (sum(p + s for p, s in v.values()), sum(p for p, _ in v.values()))
                   for c, v in f["cards_at"].items()},
        "flawless": sum(x["type"] == "boss" and x["won"] and x["dmg"] == 0 for x in f["fights"]),
        "built": [[c["id"], c.get("current_upgrade_level", 0), card_props(c)]
                  for c in player.get("deck") or [] if c.get("id")],
    }


def partial(player):
    path = player.data / "users" / player.slug / "_coop.json.gz"
    if not path.is_file():
        return None
    links = page.read_gz(path).get("runs") or {}
    runs, facts = [], {}
    for ts in sorted(player.pubs):
        if str(ts) not in links:
            continue
        runs.append(player.pubs[ts])
        if ts in player.docs and player.seats.get(ts) is not None:
            facts[ts] = run_facts(player.docs[ts], player.seats[ts], player.pubs[ts], player.runs.get(ts))
    if not runs:
        return None
    # The published runs are large and go to the page as they are: kept packed until then.
    return {"links": links, "facts": facts, "runs": zlib.compress(json.dumps(runs).encode(), 1)}


def linked(link):
    return tuple(sorted(w["slug"] for w in link.get("with") or []))


def team_runs(owner, team, players, t):
    """[(owner ts, [each column's (slug, ts, facts)])] of the runs exactly this team played."""
    out = []
    for text, link in sorted(players[owner]["links"].items(), key=lambda kv: int(kv[0])):
        ts = int(text)
        if linked(link) != team:
            continue
        columns = [(owner, ts)]
        for slug in team:
            other = next(w for w in link["with"] if w["slug"] == slug)
            back = (players.get(slug, {}).get("links") or {}).get(str(other["ts"])) or {}
            if not any(w["slug"] == owner and w["ts"] == ts for w in back.get("with") or []):
                break
            columns.append((slug, other["ts"]))
        else:
            if all(c in players[s]["facts"] for s, c in columns):
                out.append((ts, [(s, c, players[s]["facts"][c]) for s, c in columns]))
            else:
                t.unjudged["a linked run has no run file for one of its players (team, run)"] += 1
    return out


def check_records(t, what, got, matched, columns, players, cards):
    rows = {r["key"]: r["cells"] for r in got}
    for i, slug in enumerate(columns):
        mine = [m[1][i] for m in matched]
        pubs = players[slug]["pubs"]
        values = {"relics": [], "deck": [], "copies": [], "damageTurn": [], "blockTurn": [], "enabledDamage": [],
                  "enabledBlock": [], "debuffs": [], "cardsGiven": []}
        holds = {key: {} for key in values}  # key: {ts: that run's value}
        flawless = 0
        for _, ts, f in mine:
            pub = pubs[ts]
            copies = Counter(c for c in f["deck"] if cards.get(c, {}).get("rarity") != "Basic")
            found = {"relics": len(f["relics"]), "deck": len(f["deck"]), "copies": max(copies.values(), default=0)}
            flawless += f["flawless"]
            for key, field in (("damageTurn", "damageInTurn"), ("blockTurn", "blockInTurn")):
                record = (pub.get("records") or {}).get(field)
                if record:
                    found[key] = record["n"]
            link = players[slug]["links"][str(ts)]
            seat = link.get("i")
            others = {w.get("i") for w in link.get("with") or [] if w["slug"] in columns} - {None}
            measured = pub.get("measured") or []
            peaks = [row["turnPeakBySlot"] for row in measured if isinstance(row.get("turnPeakBySlot"), list)]
            if peaks and seat is not None and others:
                for key, field in (("enabledDamage", "damage"), ("enabledBlock", "block")):
                    found[key] = max((p[field] for row in peaks for p in row
                                      if p["from"] == seat and p["to"] in others and isinstance(p.get(field), int)),
                                     default=0)
            for key, field in (("debuffs", "debuffsBySlot"), ("cardsGiven", "cardsGivenBySlot")):
                counts = [row[field][seat] for row in measured if isinstance(row.get(field), list)
                          and seat is not None and seat < len(row[field]) and isinstance(row[field][seat], int)]
                if counts:
                    found[key] = max(counts)
            for key, value in found.items():
                values[key].append(value)
                holds[key][ts] = value
        for key, have in values.items():
            cell = rows[key][i]
            want = max(have, default=None)
            t.check(f"{what}: {slug} record {key}", cell and cell["n"], want)
            if cell and cell["n"] == want:
                t.check(f"{what}: {slug} record {key} links a run that holds it", holds[key].get(cell["ts"]), want)
                if key == "copies" and cell.get("id"):
                    deck = next((f["deck"] for _, ts, f in mine if ts == cell["ts"]), [])
                    t.check(f"{what}: {slug} record copies names that card", deck.count(cell["id"]), want)
        cell = rows["flawless"][i]
        t.check(f"{what}: {slug} record flawless", cell and cell["n"], flawless if mine else None)


def check_cards(t, what, shown, matched, columns, cards):
    at_least = 1 if len(matched) < 10 else 2
    for i, slug in enumerate(columns):
        held = {}
        for _, mine in matched:
            for card in {c for c in mine[i][2]["deck"] if cards.get(c, {}).get("multiplayerOnly")}:
                row = held.setdefault(card, [0, 0])
                row[0] += 1
                row[1] += mine[0][2]["won"]
        want = sorted((tuple(v) for v in held.values() if v[0] >= at_least), reverse=True)[:5]
        t.check(f"{what}: {slug} multiplayer cards shown (runs, wins)",
                sorted(((c["n"], c["wins"]) for c in shown[i]), reverse=True), want)
        for c in shown[i]:
            card = c["id"]
            t.check(f"{what}: {slug} multiplayer card {card} runs and wins", [c["n"], c["wins"]], held.get(card))
            if any(card in m[1][i][2]["ambiguous"] for m in matched):
                t.unjudged["favorite card offers: the card entered a deck with no reward row picking it (card)"] += 1
                continue
            offers = [sum(m[1][i][2]["offers"].get(card, (0, 0))[k] for m in matched) for k in (0, 1)]
            t.check(f"{what}: {slug} multiplayer card {card} offered and picked", [c["offered"], c["picked"]], offers)


def check_synergies(t, what, shown, matched, columns, names):
    for i, slug in enumerate(columns):
        rows = {}
        for _, mine in matched:
            for name in names[slug][str(mine[i][1])]:
                row = rows.setdefault(name, {"name": name, "wins": 0, "losses": 0})
                row["wins" if mine[0][2]["won"] else "losses"] += 1
        want = sorted(rows.values(), key=lambda r: (-r["wins"] - r["losses"], r["name"].lower()))[:5]
        t.check(f"{what}: {slug} synergies, wins and losses", shown[i], want)


def check_fights(t, what, got, matched):
    elites, bosses, lethal = 0, {}, {}
    seen = {}  # lethal as the page counts it, without the fights in ? rooms
    for _, mine in matched:
        f = mine[0][2]
        for i, enc, kind, act, alive in f["fought"]:
            last = i == f["floors"] - 1
            if kind == "elite":
                # A fight the run ended on was won only if its reward was then handed out.
                elites += bool(f["won"] or not last or alive and any(i in m[2]["rewarded"] for m in mine))
            passed = f["won"] or not last
            if not passed and f["abandoned"]:
                continue
            if kind == "boss" and act == 3:
                row = bosses.setdefault(enc, [0, 0])
                row[0] += 1
                row[1] += passed
            else:
                row = lethal.setdefault(enc, [0, 0])
                row[0] += 1
                row[1] += not passed and not alive
                if i not in f["hidden"]:
                    row = seen.setdefault(enc, [0, 0])
                    row[0] += 1
                    row[1] += not passed and not alive
    t.check(f"{what}: elites killed", got["elites"], elites)
    for label, rows, want, won_key in (("final boss", got["bosses"]["rows"], bosses, "won"),
                                       ("fight", got["lethal"], lethal, "ended")):
        shown = {r["enc"]: r for r in rows}
        for enc in sorted(set(shown) | set(want)):
            r = shown.get(enc) or {"fought": 0, won_key: 0, "unknown": 0}
            fought, hit = want.get(enc, (0, 0))
            part = list(seen.get(enc, (0, 0))) if label == "fight" else [fought, hit]
            left_out = part != [fought, hit]
            mark = ROOM_FIGHT if left_out and r["fought"] == part[0] else ""
            t.check(f"{what}: {label} {enc} fought{mark}", r["fought"], fought)
            if not r["unknown"]:
                mark = ROOM_FIGHT if left_out and r[won_key] == part[1] else ""
                t.check(f"{what}: {label} {enc} {won_key}{mark}", r[won_key], hit)
            else:
                t.unjudged["fights the published record cannot settle, shown as not known (fight)"] += r["unknown"]
                mark = ROOM_FIGHT if left_out and r[won_key] <= part[1] <= r[won_key] + r["unknown"] else ""
                t.check(f"{what}: {label} {enc} {won_key}, not known counted either way{mark}",
                        r[won_key] <= hit <= r[won_key] + r["unknown"], True)


def check_lineups(t, what, got, matched):
    want = {}
    for _, mine in matched:
        f = mine[0][2]
        chars = tuple(m[2]["char"] for m in mine)
        rest = Counter(f["party"]) - Counter(chars)
        row = want.setdefault((chars, tuple(sorted(rest.elements()))), [0, 0, []])
        row[0 if f["won"] else 1] += 1
        row[2].append(11 if f["mode"] == "dread" else f["asc"])
    shown = {}
    for row in got:
        cell = shown.setdefault((tuple(row["chars"]), tuple(sorted(c for c in row["extras"] if c))), [0, 0, None])
        cell[0] += row["wins"]
        cell[1] += row["losses"]
        cell[2] = row["asc"]
    for key in sorted(set(shown) | set(want), key=str):
        w = want.get(key)
        t.check(f"{what}: lineup {key} wins and losses", shown.get(key, [None])[:2], w[:2] if w else [None])
        if w and key in shown:
            t.check(f"{what}: lineup {key} ascensions", shown[key][2], asc_range(w[2]))


def asc_range(ascs):
    """The page's {min, max, dread}; rung 11 is Dread."""
    plain = [a for a in ascs if a != 11]
    return {"min": min(plain, default=None), "max": max(plain, default=None), "dread": 11 in ascs}


def check_rolls(t, what, got, matched, columns, players):
    """The sum of the published chest rolls (the relic_rolls rule checks each), judged where the
    owner's copy holds them: a chest seen only by a teammate is numbered by that copy's seats."""
    want = [None] * len(columns)
    for ts, mine in matched:
        chests = players[columns[0]]["pubs"][ts].get("relicRolls")
        if chests is None:
            if any(players[s]["pubs"][c].get("relicRolls") for s, c, _ in mine[1:]):
                t.unjudged["rock paper scissors: only a teammate's copy has the chest rolls (team)"] += 1
                return
            continue
        seats = [m[2]["seat"] for m in mine]
        want = [w or {"won": 0, "lost": 0} for w in want]
        seen = set()
        for chest in chests:
            key = (chest["floor"], chest.get("round") or 0)
            if key in seen:
                continue
            seen.add(key)
            for roll in chest["rolls"]:
                for i, seat in enumerate(seats):
                    if seat in roll["who"]:
                        want[i]["won" if chest["got"][roll["relic"]] == seat else "lost"] += 1
    t.check(f"{what}: rock paper scissors won and lost", got, want)


def check_team(t, what, got, matched, columns, players, cards, names):
    t.check(f"{what}: runs counted", got["runs"], [ts for ts, _ in matched])
    wins = sum(mine[0][2]["won"] for _, mine in matched)
    t.check(f"{what}: games, wins, losses", got["summary"],
            {"runs": len(matched), "wins": wins, "losses": len(matched) - wins})
    won = {ts: mine[0][2]["mins"] for ts, mine in matched if mine[0][2]["won"]}
    fastest = got["fastest"]
    t.check(f"{what}: fastest win", fastest and fastest["n"], min(won.values(), default=None))
    if fastest:
        t.check(f"{what}: fastest win links a run that took that long", won.get(fastest["ts"]), fastest["n"])
    t.check(f"{what}: ascensions", got["asc"],
            asc_range([11 if m[0][2]["mode"] == "dread" else m[0][2]["asc"] for _, m in matched]))
    check_fights(t, what, got, matched)
    check_lineups(t, what, got["lineups"], matched)
    check_records(t, what, got["records"], matched, columns, players, cards)
    check_cards(t, what, got["favorites"], matched, columns, cards)
    if names:
        check_synergies(t, what, got["synergies"], matched, columns, names)
    else:
        t.unjudged["synergies: no power_data.json to build the site's synergy table from (team)"] += 1
    check_rolls(t, what, got["rolls"], matched, columns, players)


def finish(data, partials):
    players = {slug: v for slug, v in partials.items() if v}
    shown = {}  # slug: its published co-op runs, unpacked
    for slug, part in players.items():
        shown[slug] = json.loads(zlib.decompress(part["runs"]))
        players[slug] = {**part, "pubs": {r["ts"]: r for r in shown[slug]}}
    t = page.Tally("partners")
    if not players:
        return page.finish(data, {"partners": t.value()})
    table = synergy_table()
    catalog = {**page.catalog(data), "synergy": table or {"cards": {}, "relics": {}}}
    cards = catalog["cardData"]
    for owner in sorted(players):
        # The list has a tile for each player linked and each set of two or three seen together.
        teams = {linked(k) for k in players[owner]["links"].values()}
        teams |= {(w["slug"],) for k in players[owner]["links"].values() for w in k.get("with") or []}
        teams = {team for team in teams if 0 < len(team) <= 3 and all(s in players for s in team)}
        matched = {team: team_runs(owner, team, players, t) for team in sorted(teams)}
        matched = {team: runs for team, runs in matched.items() if runs}
        need = {owner, *(s for team in teams for s in team)}
        try:
            got = page.node_ask({
                "op": "partners", "catalog": catalog, "owner": owner, "teams": ["+".join(k) for k in matched],
                "players": {s: {"runs": shown[s], "coop": players[s]["links"]} for s in sorted(need)},
                "decks": {s: [[ts, f["char"], f["built"], f["relics"]] for ts, f in players[s]["facts"].items()]
                          for s in sorted(need)}})
        except Skipped as why:
            return why
        tiles = {}
        for team, runs in matched.items():
            wins = sum(mine[0][2]["won"] for _, mine in runs)
            tiles["+".join(team)] = [len(runs), wins, len(runs) - wins]
        for key in sorted(set(tiles) | set(got["tiles"])):
            t.check(f"{owner}: team list tile {key} (games, wins, losses)", got["tiles"].get(key), tiles.get(key))
        for team, runs in matched.items():
            key = "+".join(team)
            check_team(t, f"{owner} with {key}", got["teams"][key], runs, (owner, *team), players, cards,
                       table and got["synergies"])
    return page.finish(data, {"partners": t.value()})


RULES = [Rule("page_partners", "Partners page figures",
              "run files of every member; which runs belong together comes from the published links",
              partial=partial, finish=finish, least=7100, relies=("game_values", "card_rows", "card_verdict"),
              faults=((ROOM_FIGHT_WHY, lambda run, field, published, expected: ROOM_FIGHT in field),),
              needs=(*page.PAGE_FILES, "tools/synergy_precision.py", "power_data.json"))]
