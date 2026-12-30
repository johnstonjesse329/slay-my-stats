r"""page_partners: three made-up players pass, and each planted change to a figure on the page fails.

    infra\.venv\Scripts\python.exe -m unittest tools.test_number_checks_page_partners
"""
import copy
import gzip
import json
import shutil
import sys
import tempfile
import unittest
from collections import Counter
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from number_checks import page, page_partners as partners  # noqa: E402
from number_checks.base import Player  # noqa: E402

CARDS = json.loads((page.ROOT / "card_data.json").read_text(encoding="utf-8"))
MULTI = next(k for k, c in sorted(CARDS.items()) if c.get("multiplayerOnly") and c.get("pool") == "ironclad"
             or c.get("multiplayerOnly"))
SEATS = {"a": 0, "b": 1, "c": 2}
# ts: who played, won
GAMES = {1_700_000_000: ("ab", True), 1_700_100_000: ("ab", False), 1_700_200_000: ("abc", True)}
FLOORS = (("elite", "elite", "ENCOUNTER.E"), ("unknown", "monster", "ENCOUNTER.Q"),
          ("boss", "boss", "ENCOUNTER.B"))


def synergy_deck():
    """Cards of one synergy of the site's table: two that make it and one that uses it."""
    table = partners.synergy_table() or {"cards": {}}
    plain = {k: v for k, v in table["cards"].items() if CARDS.get(k, {}).get("rarity") not in (None, "Basic")}
    for key in sorted({k for made, _ in plain.values() for k in made}):
        makers = sorted(c for c, (made, need) in plain.items() if key in made and key not in need)
        users = sorted(c for c, (made, need) in plain.items() if key in need and key not in made)
        if len(makers) > 1 and users:
            return [*makers[:2], users[0]]
    return []


DECK = ["CARD.STRIKE_IRONCLAD", MULTI, *synergy_deck()]


def made(ts, slug):
    who, won = GAMES[ts]
    nodes, timeline, fights = [], [], []
    for floor, (kind, room, enc) in enumerate(FLOORS):
        hp = 0 if floor == 2 and not won else 50
        stat = {"current_hp": hp, "max_hp": 80, "damage_taken": 0 if floor == 2 and won else 5, "gold_gained": 10}
        if floor == 0:
            stat["card_choices"] = [{"card": {"id": MULTI}, "was_picked": True}]
        nodes.append({"map_point_type": kind, "rooms": [{"room_type": room, "model_id": enc, "monster_ids": ["M"],
                                                        "turns_taken": 3}],
                      "player_stats": [dict(stat) for _ in who]})
        timeline.append({"act": 3, "floor": floor, "type": kind, "enc": enc, "hpBefore": 50, "hpAfter": hp,
                         "hpKnown": True, "maxHp": 80, "dmg": stat["damage_taken"], "healed": 0, "gold": 10,
                         "turns": 3, **({"fight": enc} if kind != "unknown" else {})})
        if kind != "unknown":
            fights.append({"enc": enc, "type": kind, "act": 3, "won": hp > 0, "dmg": stat["damage_taken"]})
    players = [{"character": f"CHARACTER.{c}", "relics": [{"id": "RELIC.R"}],
                "deck": [{"id": i, "floor_added_to_deck": 1} for i in DECK]}
               for c in ("IRONCLAD", "SILENT", "DEFECT")[:len(who)]]
    doc = {"start_time": ts, "win": won, "ascension": 4, "game_mode": "standard", "run_time": 600 + ts % 7 * 60,
           "seed": str(ts), "players": players, "map_point_history": [[], [], nodes],
           "killed_by_encounter": "" if won else "ENCOUNTER.B"}
    seat = SEATS[slug]
    pub = {"ts": ts, "char": ("IRONCLAD", "SILENT", "DEFECT")[seat], "asc": 4, "won": won, "mode": "standard",
           "mins": round(doc["run_time"] / 60, 1), "party": ["IRONCLAD", "SILENT", "DEFECT"][:len(who)], "mp": True,
           "timeline": timeline, "fights": fights, "finalDeck": [{"id": c, "upgrade": 0} for c in DECK],
           "finalRelics": [{"id": "RELIC.R"}], "cardsOffered": {MULTI: [{"floor": 1, "picked": True}]},
           "records": {"damageInTurn": {"n": 20 + seat}, "blockInTurn": {"n": 30 + seat}},
           "measured": [{"floor": 1, "debuffsBySlot": [3, 2, 1], "cardsGivenBySlot": [2, 1, 0],
                         "turnPeakBySlot": [{"from": s, "to": o, "damage": 4 + s, "block": 6 + s}
                                            for s in range(len(who)) for o in range(len(who)) if s != o]}],
           "relicRolls": [{"floor": 2, "rolls": [{"relic": "RELIC.R", "who": [0, 1]}], "got": {"RELIC.R": 0}}],
           "end": {"abandoned": False, "room_type": "monster" if won else "boss",
                   "room_id": "ENCOUNTER.B", "killed_by_encounter": None if won else "ENCOUNTER.B"}}
    return doc, pub


def team():
    return page_players(("a", "b", "c"))


def page_players(slugs):
    out = {}
    for slug in slugs:
        mine = {ts: made(ts, slug) for ts, (who, _) in GAMES.items() if slug in who}
        links = {str(ts): {"i": SEATS[slug], "with": [{"slug": s, "ts": ts, "i": SEATS[s]}
                                                      for s in GAMES[ts][0] if s != slug]} for ts in mine}
        out[slug] = mine, links
    return out


@unittest.skipUnless(shutil.which("node"), "node is not installed")
class PagePartners(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.data = Path(cls.tmp.name)
        cls.partials = {}
        for slug, (mine, links) in team().items():
            path = cls.data / "users" / slug / "_coop.json.gz"
            path.parent.mkdir(parents=True)
            path.write_bytes(gzip.compress(json.dumps({"runs": links}).encode()))
            player = Player(slug, None, slug, cls.data, pubs={ts: p for ts, (_, p) in mine.items()},
                            docs={ts: d for ts, (d, _) in mine.items()},
                            seats={ts: SEATS[slug] for ts in mine})
            cls.partials[slug] = partners.partial(player)
        ask, cls.replies = page.node_ask, {}

        def keep(request):
            cls.replies[request["owner"]] = ask(request)
            return cls.replies[request["owner"]]

        with mock.patch.object(page, "node_ask", keep):
            cls.clean = partners.finish(cls.data, cls.partials)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def failures(self, change):
        replies = copy.deepcopy(self.replies)
        change(replies["a"])
        with mock.patch.object(page, "node_ask", lambda request: replies[request["owner"]]):
            return [field for field, _, _ in partners.finish(self.data, self.partials)[1]]

    def test_only_the_unknown_room_fight_differs(self):
        """The page leaves out a fight in a ? room; everything else agrees."""
        self.assertTrue(self.clean[1])
        self.assertEqual([f for f, _, _ in self.clean[1] if "ENCOUNTER.Q" not in f], [])

    def test_the_unknown_room_fight_is_a_known_mistake(self):
        why, test = partners.RULES[0].faults[0]
        self.assertTrue(all(test(None, f, a, b) for f, a, b in self.clean[1]), self.clean[1])

        def more(r):
            next(x for x in r["teams"]["b"]["lethal"] if x["enc"] == "ENCOUNTER.E").update(fought=9)

        new = [f for f in self.failures(more) if "ENCOUNTER.E fought" in f]
        self.assertTrue(new and not any(test(None, f, 9, 2) for f in new), new)

        def also(r):
            r["teams"]["b"]["lethal"].append({"enc": "ENCOUNTER.Q", "fought": 9, "ended": 0, "unknown": 0})

        new = [f for f in self.failures(also) if "with b: fight ENCOUNTER.Q fought" in f]
        self.assertTrue(new and not any(test(None, f, 9, 2) for f in new), new)

    def test_a_shop_buy_is_not_an_offered_and_picked_card(self):
        doc, pub = made(next(iter(GAMES)), "a")
        node = doc["map_point_history"][2][0]
        node["map_point_type"] = "shop"
        split = {"bought": Counter({MULTI: 1}), "shelf": Counter(), "rewards": Counter(), "screen": Counter()}
        run = mock.Mock(shop_splits=lambda: {0: split})
        self.assertNotIn(MULTI, partners.run_facts(doc, 0, pub, run)["offers"])
        split.update(bought=Counter(), rewards=Counter({MULTI: 1}))
        self.assertEqual(partners.run_facts(doc, 0, pub, run)["offers"][MULTI], (1, 1))

    def test_a_third_player_makes_another_team(self):
        self.assertEqual(self.replies["a"]["tiles"], {"b": [2, 1, 1], "b+c": [1, 1, 0]})

    def test_planted(self):
        def ab(r):
            return r["teams"]["b"]

        def record(key):
            return lambda r: next(x for x in ab(r)["records"] if x["key"] == key)["cells"][0].update(n=999)

        plants = {
            "team list tile": lambda r: r["tiles"].update(b=[3, 2, 1]),
            "runs counted": lambda r: ab(r)["runs"].append(1_700_200_000),
            "games, wins": lambda r: ab(r)["summary"].update(wins=2),
            "fastest win": lambda r: ab(r)["fastest"].update(n=1.0),
            "fastest win links": lambda r: ab(r)["fastest"].update(ts=1_700_100_000),
            "ascensions": lambda r: ab(r)["asc"].update(max=10),
            "elites killed": lambda r: ab(r).update(elites=7),
            "final boss ENCOUNTER.B fought": lambda r: ab(r)["bosses"]["rows"][0].update(fought=9),
            "final boss ENCOUNTER.B won": lambda r: ab(r)["bosses"]["rows"][0].update(won=2),
            "fight ENCOUNTER.E fought": lambda r: ab(r)["lethal"][0].update(fought=9),
            "fight ENCOUNTER.E ended": lambda r: ab(r)["lethal"][0].update(ended=1),
            "wins and losses": lambda r: ab(r)["lineups"][0].update(wins=4),
            "ascensions ": lambda r: ab(r)["lineups"][0]["asc"].update(min=0),
            "multiplayer cards shown": lambda r: ab(r)["favorites"][0].clear(),
            "runs and wins": lambda r: ab(r)["favorites"][0][0].update(wins=2),
            "offered and picked": lambda r: ab(r)["favorites"][0][0].update(offered=9),
            "rock paper": lambda r: ab(r)["rolls"][0].update(won=5),
            "record flawless": record("flawless"),
            "links a run": lambda r: next(x for x in ab(r)["records"] if x["key"] == "relics")["cells"][0].update(ts=1),
            "names that card": lambda r: next(x for x in ab(r)["records"]
                                              if x["key"] == "copies")["cells"][0].update(id="CARD.NONE"),
        }
        for key in ("relics", "deck", "copies", "damageTurn", "blockTurn", "enabledDamage", "enabledBlock",
                    "debuffs", "cardsGiven"):
            plants[f"record {key}"] = record(key)
        if partners.synergy_table():
            self.assertTrue(ab(self.replies["a"])["synergies"][0], "the made-up deck has no synergy to check")
            plants["synergies"] = lambda r: ab(r)["synergies"][0][0].update(wins=9)
        for figure, change in plants.items():
            with self.subTest(figure=figure):
                new = [f for f in self.failures(change) if "ENCOUNTER.Q" not in f]
                self.assertTrue(any(figure.strip() in f for f in new), new)


if __name__ == "__main__":
    unittest.main()
