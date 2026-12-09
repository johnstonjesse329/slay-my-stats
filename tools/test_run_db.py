"""run_db: the deck going into a fight and the strict `removed` flag, on two built runs.

Run with infra/.venv/Scripts/python tools/test_run_db.py
Reads no profile: the runs are made here (and written into a temp folder beside this file
for the end-to-end build), so the floor convention is what is under test.
"""
import gzip
import json
import sys
import tempfile
import unittest
from pathlib import Path

# The build's worker processes import run_db by name, and they inherit sys.path, not sys.modules: under
# `python -m unittest` a module loaded by file path alone is missing there and the pool waits for ever.
sys.path.insert(0, str(Path(__file__).resolve().parent))
import run_db  # noqa: E402

S, D = "CARD.STRIKE_IRONCLAD", "CARD.DEFEND_IRONCLAD"


def node(floor, typ, enc="", act=1, **extra):
    return {"act": act, "floor": floor, "type": typ, "enc": enc, "hpBefore": 50, "hpAfter": 40, "maxHp": 80,
            "dmg": 10, "healed": 0, **extra}


def run_one():
    """Won solo run. Room 1 fight (Strike, Defend held). Card A taken in room 2 (added at 3).
    Strike removed at the shop in room 3 (lost at 4, strict). Defend lost at 6 with no removal
    entry (transformed). Elite in room 5 holds A, Defend (lost later), no Strike."""
    tl = [node(0, "ancient", "EVENT.NEOW"), node(1, "monster", "ENCOUNTER.X"),
          node(2, "monster", "ENCOUNTER.Y", cardPicked="CARD.A"),
          node(3, "shop", "", cardsRemoved=[S]), node(4, "unknown", "EVENT.Z"),
          node(5, "elite", "ENCOUNTER.E_ELITE"), node(6, "boss", "ENCOUNTER.B_BOSS")]
    return {"char": "IRONCLAD", "asc": 9, "won": True, "ts": 1000, "mp": False, "mode": "standard", "seed": "S1",
            "floor": 7, "fights": [{"enc": "ENCOUNTER.E_ELITE", "type": "elite", "won": True, "cards": 2, "turns": 3},
                                   {"enc": "ENCOUNTER.B_BOSS", "type": "boss", "won": True, "cards": 2, "turns": 5}],
            "timeline": tl,
            "finalDeck": [{"id": S, "upgrade": 0}, {"id": "CARD.A", "upgrade": 1}],
            "deckAdded": [1, 3],
            "cardsLost": [[S, 1, 4], [D, 1, 6]]}


def run_two():
    """Lost multiplayer-free run with a removal entry that does not match (so not strict)."""
    tl = [node(0, "ancient", "EVENT.NEOW"), node(1, "monster", "ENCOUNTER.X"),
          node(2, "elite", "ENCOUNTER.E_ELITE", cardsRemoved=[D]), node(3, "monster", "ENCOUNTER.Y", hpAfter=0)]
    return {"char": "SILENT", "asc": 0, "won": False, "ts": 2000, "mp": False, "mode": "standard", "seed": "S2",
            "floor": 4, "fights": [{"enc": "ENCOUNTER.E_ELITE", "type": "elite", "won": False, "cards": 3}],
            "timeline": tl,
            "finalDeck": [{"id": S, "upgrade": 0}],
            "deckAdded": [1],
            "cardsLost": [[D, 1, 3], [D, 1, 3]]}


class DeckAtFight(unittest.TestCase):
    def test_deck_going_into_each_fight(self):
        r = run_one()
        # Elite in room 5: final deck cards added by 5 (Strike 1, A 3) + cards lost after 5 (Defend lost 6)
        self.assertEqual(sorted(i for i, _ in run_db.deck_at(r["finalDeck"], r["deckAdded"], [tuple(x) for x in r["cardsLost"]], 5)),
                         sorted([S, "CARD.A", D]))
        # Room 3: Strike (lost 4, still held), Defend, final Strike, but A (added 3) counts as held
        got = run_db.deck_at(r["finalDeck"], r["deckAdded"], [tuple(x) for x in r["cardsLost"]], 3)
        self.assertEqual(sorted(i for i, _ in got), sorted([S, "CARD.A", S, D]))
        # A card lost at 4 is gone by room 4
        got = run_db.deck_at(r["finalDeck"], r["deckAdded"], [tuple(x) for x in r["cardsLost"]], 4)
        self.assertEqual(sorted(i for i, _ in got), sorted([S, "CARD.A", D]))

    def test_rows(self):
        rows = run_db.parse_run("p", run_one())
        deck = {(f, c): n for _, f, c, _u, n in rows["deck_at_fight"]}
        self.assertEqual(deck[(5, S)], 1)
        self.assertEqual(deck[(5, D)], 1)
        self.assertEqual(deck[(5, "CARD.A")], 1)
        self.assertEqual(sum(n for (f, _), n in deck.items() if f == 5), 3)
        fights = {f[5]: f for f in rows["fights"]}
        self.assertEqual(fights["ENCOUNTER.E_ELITE"][2], 5)  # floor
        self.assertEqual(fights["ENCOUNTER.E_ELITE"][13], 3)  # deck_rebuilt
        self.assertEqual(fights["ENCOUNTER.B_BOSS"][13], 2)  # Defend lost at 6 is gone at room 6


class Removed(unittest.TestCase):
    def test_strict_removal_matches_floor_plus_one(self):
        r = run_one()
        flags = run_db.mark_removed([tuple(x) for x in r["cardsLost"]], r["timeline"])
        self.assertEqual(flags, [True, False])  # Strike removed in room 3 = lost at 4; Defend left otherwise
        rows = run_db.parse_run("p", r)
        self.assertEqual([x[5] for x in rows["cards_lost"]], [True, False])

    def test_each_removal_entry_used_once(self):
        r = run_two()
        # one cardsRemoved [D] at room 2 (= lost at 3) covers only one of the two lost Defends
        flags = run_db.mark_removed([tuple(x) for x in r["cardsLost"]], r["timeline"])
        self.assertEqual(flags, [True, False])

    def test_killed_by_and_solo_standard(self):
        rows = run_db.parse_run("p", run_two())
        run = rows["runs"][0]
        self.assertEqual(run[0], "p-2000")
        self.assertEqual(run[6], "A0-7")
        self.assertTrue(run[14])  # solo_standard
        self.assertEqual(run[26], "ENCOUNTER.Y")

    def test_end_block_fills_killed_by_and_abandoned(self):
        r = run_two()
        r["end"] = {"abandoned": False, "room_type": "event", "room_id": "EVENT.Z",
                    "killed_by_encounter": None, "killed_by_event": "EVENT.Z"}
        rows = run_db.parse_run("p", r)
        run = rows["runs"][0]
        self.assertEqual(run[26], "EVENT.Z")  # from end, not the timeline guess
        self.assertEqual(run[31:], (False, "event", "EVENT.Z", None, "EVENT.Z"))
        r["end"] = {"abandoned": True, "room_type": "monster", "room_id": "ENCOUNTER.Y",
                    "killed_by_encounter": None, "killed_by_event": None}
        run = run_db.parse_run("p", r)["runs"][0]
        self.assertEqual((run[26], run[31]), (None, True))

    def test_timeline_carries_hp_known(self):
        r = run_two()
        r["timeline"][1]["hpKnown"] = False
        rows = run_db.parse_run("p", r)["timeline"]
        self.assertEqual([x[-1] for x in rows], [None, False, None, None])

    def test_own_mod_keeps_a_run_standard(self):
        r = run_two()
        r["mods"] = [{"id": "SlayMyStats", "version": "v0.0.6"}]
        run = run_db.parse_run("p", r)["runs"][0]
        self.assertEqual((run[10], run[11], run[14], run[27], run[28], run[29]), (True, 0, True, True, None, 0))
        r["mods"].append({"id": "Other", "version": "1", "gameplay": True})
        run = run_db.parse_run("p", r)["runs"][0]
        self.assertEqual((run[10], run[11], run[14], run[27], run[28], run[29]), (True, 1, False, True, "Other", 1))


NEWS = [
    {"title": "Beta Patch Notes - v0.113.0", "date": 1794500000, "url": "u1", "contents":
        "[list]\n[*]Reworked [b]Strike[/b] card: from Cost 1 to Cost 2\n[*]Fixed typo in [b]Strike[/b] card\n"
        "[*]Buffed [b]Anchor[/b] relic: more Block\n[*]Added new card, [b]Optimism[/b]: Rare\n[*]No bold here\n[/list]"},
    {"title": "Major Update #3 - v0.111.1", "date": 1794800000, "url": "u2", "contents":
        "[*]Nerfed [b]Strike[/b] card: 5 damage"},
    {"title": "The Neowsletter", "date": 1794900000, "contents": "[*]Buffed [b]Strike[/b] card"},
]


class Notes(unittest.TestCase):
    def test_build_key_sorts_versions(self):
        self.assertEqual(run_db.build_key("v0.113.1"), 113001)
        self.assertLess(run_db.build_key("v0.99.1"), run_db.build_key("v0.100.0"))
        self.assertIsNone(run_db.build_key(None))

    def test_lines_become_changes(self):
        builds, changes = run_db.note_rows(NEWS, {"strike": S})
        self.assertEqual([(b[0], b[3]) for b in builds], [("v0.113.0", "beta"), ("v0.111.1", "main")])
        self.assertEqual([(c[0], c[4], c[5], c[6], c[7]) for c in changes], [
            ("v0.113.0", "Reworked", "card", "Strike", S), ("v0.113.0", "Fixed", "card", "Strike", S),
            ("v0.113.0", "Buffed", "relic", "Anchor", None), ("v0.113.0", "Added", "card", "Optimism", None),
            ("v0.111.1", "Nerfed", "card", "Strike", S)])
        self.assertEqual(changes[0][8], "Reworked Strike card: from Cost 1 to Cost 2")


class Build(unittest.TestCase):
    def test_end_to_end(self):
        import duckdb
        with tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parent) as tmp:
            tmp = Path(tmp)
            (tmp / "users" / "alice").mkdir(parents=True)
            with gzip.open(tmp / "users" / "alice" / "2026-01.json.gz", "wt", encoding="utf-8") as fh:
                json.dump({"runs": [dict(run_one(), build="v0.113.1"), run_two(), {"ts": "bad"}]}, fh)
            (tmp / "cards.json").write_text(json.dumps({S: {"title": "Strike", "type": "Attack", "rarity": "Basic",
                                                            "energy": 1, "vars": {"Damage": 6}}}))
            db = tmp / "out" / "runs.duckdb"
            (tmp / "news.json").write_text(json.dumps({"appnews": {"newsitems": NEWS}}))
            run_db.build(type("A", (), {"data": str(tmp), "cards": str(tmp / "cards.json"),
                                        "telemetry": "none", "notes": str(tmp / "news.json"), "db": str(db)}))
            con = duckdb.connect(str(db), read_only=True)
            self.assertEqual(con.execute("select count(*) from runs").fetchone()[0], 2)
            self.assertEqual(con.execute("select count(*) from cards_lost where removed").fetchone()[0], 2)
            skipped = dict(con.execute("select key, value from meta where key like 'skipped%'").fetchall())
            self.assertEqual(sum(int(v) for v in skipped.values()), 1)
            self.assertEqual(con.execute("select damage from cards").fetchone()[0], 6)
            # The newest change by version, not by date, and never a Fixed line: v0.113.0 beats the later v0.111.1.
            self.assertEqual(con.execute("select build, verb from card_last_change where card = ?", [S]).fetchone(),
                             ("v0.113.0", "Reworked"))
            self.assertEqual(con.execute("select count(*) from builds").fetchone()[0], 2)
            self.assertEqual(con.execute("select build_key from runs order by build_key nulls last").fetchall(),
                             [(113001,), (None,)])
            con.close()

    def test_jobs_tables_and_deck_view(self):
        import duckdb
        with tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parent) as tmp:
            tmp = Path(tmp)
            (tmp / "users" / "alice").mkdir(parents=True)
            with gzip.open(tmp / "users" / "alice" / "2026-01.json.gz", "wt", encoding="utf-8") as fh:
                json.dump({"runs": [run_one()]}, fh)
            (tmp / "cards.json").write_text(json.dumps({S: {"title": "Strike", "type": "Attack", "rarity": "Basic"},
                                                        "CARD.A": {"title": "A", "type": "Attack", "rarity": "Common"}}))
            (tmp / "jobs").mkdir()
            (tmp / "jobs" / "card_jobs.json").write_text(json.dumps({
                S: {"jobs": ["damage"], "evidence": {"damage": "Strike.cs:1"}},
                "CARD.A": {"jobs": ["damage-all", "makes:Strength"], "evidence": {}}}))
            (tmp / "jobs" / "relic_jobs.json").write_text(json.dumps({"RELIC.X": {"jobs": ["energy"]}}))
            db = tmp / "out" / "runs.duckdb"
            run_db.build(type("A", (), {"data": str(tmp), "cards": str(tmp / "cards.json"), "telemetry": "none",
                                        "notes": "none", "jobs": str(tmp / "jobs"), "db": str(db)}))
            con = duckdb.connect(str(db), read_only=True)
            self.assertEqual(con.execute("select card, kind, target, evidence from card_jobs order by card, job").fetchall(),
                             [("CARD.A", "damage-all", None, None), ("CARD.A", "makes", "Strength", None),
                              (S, "damage", None, "Strike.cs:1")])
            self.assertEqual(con.execute("select count(*) from relic_jobs").fetchone()[0], 1)
            # A Basic damage card is not single-target damage; the all-enemy card counts once per copy.
            deck = con.execute("select size, basics, damage_all, single_target from deck_jobs_at_fight "
                               "order by floor desc limit 1").fetchone()
            want = con.execute("select sum(copies), sum(case when card = ? then copies else 0 end), "
                               "sum(case when card = 'CARD.A' then copies else 0 end) from deck_at_fight "
                               "where floor = (select max(floor) from deck_at_fight)", [S]).fetchone()
            self.assertEqual(deck, (want[0], want[1], want[2], 0))
            con.close()


class AbandonedFights(unittest.TestCase):
    """A fight the player quit and replayed stays in tel_* for study, but no aggregate counts it."""

    def tables(self, with_columns):
        import duckdb
        con = duckdb.connect()
        con.execute("CREATE TABLE tel_runs (run_key VARCHAR, character VARCHAR, tier VARCHAR, solo_multi VARCHAR, matched BOOLEAN)")
        con.execute("INSERT INTO tel_runs VALUES ('r1', 'IRONCLAD', 'A0-7', 'solo', true)")
        con.execute("CREATE TABLE tel_fights (run_key VARCHAR, fight_idx INTEGER"
                    + (", attempt INTEGER, abandoned BOOLEAN)" if with_columns else ")"))
        con.execute("INSERT INTO tel_fights VALUES " + ("('r1', 0, 1, true), ('r1', 1, 2, false)" if with_columns
                                                        else "('r1', 0), ('r1', 1)"))
        con.execute("CREATE TABLE tel_draws (run_key VARCHAR, fight_idx INTEGER, card VARCHAR, generated BOOLEAN, "
                    "played BOOLEAN, played_in_fight BOOLEAN)")
        # fight 0 is the abandoned attempt: drawn twice, never played; fight 1 is the replay: played once.
        con.execute("INSERT INTO tel_draws VALUES ('r1', 0, 'A', false, false, false), ('r1', 0, 'A', false, false, false), "
                    "('r1', 1, 'A', false, true, true)")
        return con

    def test_card_play_rate_counts_only_fights_that_were_not_abandoned(self):
        con = self.tables(True)
        self.assertTrue(run_db.prepare_telemetry(con))
        self.assertEqual(con.execute("SELECT card, draws, share_same_turn, share_in_fight FROM tel_card_play_rate").fetchall(),
                         [("A", 1, 1.0, 1.0)])
        # the abandoned fight and its draws are still there for study
        self.assertEqual(con.execute("SELECT count(*) FROM tel_fights WHERE abandoned").fetchone()[0], 1)
        self.assertEqual(con.execute("SELECT count(*) FROM tel_draws").fetchone()[0], 3)

    def test_a_telemetry_file_without_the_columns_gets_defaults_and_is_reported(self):
        con = self.tables(False)
        self.assertFalse(run_db.prepare_telemetry(con))
        self.assertEqual(con.execute("SELECT attempt, abandoned FROM tel_fights").fetchall(), [(1, False), (1, False)])
        self.assertIn("abandoned", run_db.TEL_ABANDONED_MISSING)


if __name__ == "__main__":
    unittest.main()
