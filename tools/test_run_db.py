"""run_db: the deck going into a fight and the strict `removed` flag, on two built runs.

Run with infra/.venv/Scripts/python tools/test_run_db.py
Reads no profile: the runs are made here (and written into a temp folder beside this file
for the end-to-end build), so the floor convention is what is under test.
"""
import contextlib
import gzip
import io
import json
import sys
import subprocess
import tempfile
import unittest
import unittest.mock
from pathlib import Path

# The build's worker processes import run_db by name, and they inherit sys.path, not sys.modules: under
# `python -m unittest` a module loaded by file path alone is missing there and the pool waits for ever.
sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))  # run.py, the parser the records come from
import run_db  # noqa: E402

S, D = "CARD.STRIKE_IRONCLAD", "CARD.DEFEND_IRONCLAD"

# The inputs here are a few records, so starting a parse pool costs far more than parsing them in this process.
# PoolSize still builds once with a real pool.
_POOL_ENV = unittest.mock.patch.dict("os.environ", {"RUN_DB_PROCESSES": "1"})


# Loading the real card / relic / potion definitions of every game build is the largest fixed cost of a build and
# is the same every time, so it is done once and replayed from parquet. A build with its own game_root (the tests
# of the definitions and the resolver) always loads for real.
_REAL_LOAD_DEFS = run_db.load_defs
_DEF_TABLES = ("card_defs", "relic_defs", "potion_defs")
_DEFS_DIR = None
_DEFS_DDL = {}
_REAL_ROOT = run_db.GAME_ROOT  # taken at import: a test that patches GAME_ROOT must not get the cached real data


def cached_load_defs(con, rs):
    if Path(rs.root) != Path(_REAL_ROOT):
        return _REAL_LOAD_DEFS(con, rs)
    if not _DEFS_DDL:
        import duckdb
        source = duckdb.connect()
        _REAL_LOAD_DEFS(source, rs)
        for t in _DEF_TABLES:
            source.execute(f"COPY {t} TO '{(Path(_DEFS_DIR.name) / t).as_posix()}.parquet' (FORMAT parquet)")
            _DEFS_DDL[t] = source.execute("SELECT sql FROM duckdb_tables() WHERE table_name = ?", [t]).fetchone()[0]
        source.close()
    for t in _DEF_TABLES:
        con.execute(_DEFS_DDL[t])
        con.execute(f"INSERT INTO {t} SELECT * FROM read_parquet('{(Path(_DEFS_DIR.name) / t).as_posix()}.parquet')")


_DEFS_PATCH = unittest.mock.patch.object(run_db, "load_defs", cached_load_defs)


def setUpModule():
    global _DEFS_DIR
    _DEFS_DIR = tempfile.TemporaryDirectory()
    _DEFS_DDL.clear()
    _POOL_ENV.start()
    _DEFS_PATCH.start()


def tearDownModule():
    _DEFS_PATCH.stop()
    _POOL_ENV.stop()
    _DEFS_DIR.cleanup()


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


def write_game_root(root, builds, policy=None):
    """A game-data root with snapshots: {build: {"cardData": {...}, "relicData": {...}, "potionData": {...}}}."""
    (Path(root) / "game_builds").mkdir(parents=True, exist_ok=True)
    (Path(root) / "tools").mkdir(parents=True, exist_ok=True)
    for b, cat in builds.items():
        (Path(root) / "game_builds" / f"{b}.json").write_text(json.dumps({"build": b, "catalog": cat}), encoding="utf-8")
    (Path(root) / "tools" / "game_builds_policy.json").write_text(json.dumps(policy or {"beta": [], "mappings": {}}))
    return str(root)


class DeckAtFight(unittest.TestCase):
    def test_advice_asked_rows(self):
        r = run_one()
        r["mods"] = [{"id": "SlayMyStats", "version": "v0.0.9"}]
        r["help"] = [
            {"kind": "card", "floor": 2, "options": ["CARD.A", {"id": "CARD.B", "upgrade": 1}, "CARD.C"], "skip": True,
             "call": {"model": 1700000000, "pick": 1, "bars": 3, "conf": 0.9, "take": [0.1, 0.8, 0.1], "skip": 0.2},
             "rules": "built-in.1", "taken": ["CARD.B"], "takenFrom": "run", "tookMarks": ["green"],
             "tookRed": False, "followed": True, "followedCall": True, "modTaken": ["CARD.B"]},
            {"kind": "card", "floor": 2, "options": ["CARD.A", "CARD.C"],
             "call": {"pick": -1, "bars": 1, "conf": 0.5, "take": [0.1, 0.1], "skip": 0.3, "margin": 0.05},
             "rules": "built-in.1"},
            {"kind": "map", "floor": 3, "act": 1, "options": [[1, 2]], "elites": [1, 2], "warned": [[1, 2, 0]],
             "taken": [1, 2], "rules": "built-in.1"}]
        a, b, m = run_db.parse_run("p", r)["advice_asked"]
        self.assertEqual((a[1], a[2], a[4], a[6], a[7], a[15], a[17], a[18]),
                         (0, "card", 1, "CARD.B", True, "v0.0.9", "chosen", True))
        self.assertEqual((a[16], a[13]), ('["CARD.B"]', 1700000000))
        self.assertEqual(a[19:24], ("run", '["green"]', False, True, '["CARD.B"]'))
        self.assertEqual((b[18], b[19], b[22]), (None, None, None))
        self.assertEqual((b[6], b[16], b[17], b[18], b[12]), ("SKIP", None, "unknown", None, 0.05))
        self.assertEqual((m[2], m[4], m[6], m[18], m[24], m[27], m[28]),
                         ("map", 1, None, None, "[1,2]", "[[1,2,0]]", "[1,2]"))

    def test_map_pick_asked_comes_from_clicks(self):
        r = run_one()
        base = {"kind": "map_pick", "floor": 3, "options": ["1_1", "2_1"], "asked": True, "taken": "1_1"}
        r["help"] = [dict(base), dict(base, clicks=0), dict(base, clicks=2), dict(base, clicks="2"),
                     {"kind": "card", "floor": 2, "options": ["CARD.A"], "asked": False}]
        cols = [c.split()[0] for c in run_db.SCHEMA["advice_asked"].replace("\n", " ").split(",")]
        rows = [dict(zip(cols, row)) for row in run_db.parse_run("p", r)["advice_asked"]]
        self.assertEqual([x["asked"] for x in rows], [None, False, True, None, False])
        self.assertIsNone(rows[2]["extra"])  # clicks is known: it does not spill into the extra column

    def test_help_log_lands_whole_in_the_database(self):
        """The real raw uploads (infra/tests/fixtures/help_log) parsed like the ingest does: every help entry becomes a
        row (ancient screens in advice_ancient) and every field of it, its call and its values has a column."""
        import gzip
        import run
        fixtures = sorted((Path(__file__).resolve().parents[1] / "infra" / "tests" / "fixtures" / "help_log").glob("*.gz"))
        self.assertTrue(fixtures, "the copied raw uploads are missing")
        cols = {t: [c.split()[0] for c in run_db.SCHEMA[t].replace("\n", " ").split(",") if c.strip()]
                for t in ("advice_asked", "advice_ancient")}
        seen = set()
        for f in fixtures:
            raw = json.loads(gzip.decompress(f.read_bytes()).decode().splitlines()[0])
            parsed = run.parse_run_data(raw, steam_id=None)
            rows = run_db.parse_run("p", parsed)
            asked = [dict(zip(cols["advice_asked"], r)) for r in rows["advice_asked"]]
            ancient = [dict(zip(cols["advice_ancient"], r)) for r in rows["advice_ancient"]]
            help_ = parsed["help"]
            self.assertEqual(len(asked), sum(e["kind"] != "ancient" for e in help_), f.name)
            self.assertEqual(len(ancient), sum(e["kind"] == "ancient" for e in help_), f.name)
            self.assertEqual([a["event_order"] for a in asked + ancient].__len__(), len(help_))
            for r in asked + ancient:
                self.assertIsNone(r["extra"], f"{f.name}: a field without a column: {r['extra']}")
            j = run_db._j
            for e, a in zip([e for e in help_ if e["kind"] != "ancient"], asked):
                seen.add(e["kind"])
                self.assertEqual((a["asked"], a["party"], a["pick1"], a["build"], a["commit_sha"], a["error"]),
                                 (e.get("asked"), e.get("party"), e.get("pick1"), e.get("build"), e.get("commit"), e.get("error")))
                c, v = e.get("call") or {}, e.get("values") or {}
                self.assertEqual((a["call_path"], a["model_pick"], a["model_bars"], a["barred"], a["call_rule"], a["call_trigger"]),
                                 (c.get("path"), c.get("model_pick"), c.get("model_bars"), j(c.get("barred")),
                                  c.get("rule"), c.get("trigger")))
                self.assertEqual((a["values_model"], a["values_need"], a["values_take"], a["values_bars"]),
                                 (v.get("model"), v.get("need"), j(v.get("take")), j(v.get("bars"))))
                self.assertEqual((a["hp"], a["max_hp"], a["band"], a["elite_checks"]),
                                 (e.get("hp"), e.get("maxHp"), e.get("band"), j(e.get("eliteChecks"))))
            for e, a in zip([e for e in help_ if e["kind"] == "ancient"], ancient):
                seen.add("ancient")
                self.assertEqual((a["encounter"], a["options"], a["suggestion"], a["weight"], a["weights"], a["bars"],
                                  a["source"], a["below_cut"], a["asked"], a["build"], a["commit_sha"]),
                                 (e["encounter"], j(e["options"]), e.get("suggestion"), e.get("weight"), j(e.get("weights")),
                                  e.get("bars"), e.get("source"), e.get("belowCut"), e.get("asked"), e.get("build"),
                                  e.get("commit")))
        self.assertEqual(seen, {"card", "shop", "grid", "map", "ancient"})

    def test_a_help_field_without_a_column_is_kept_in_extra(self):
        r = run_one()
        r["help"] = [{"kind": "card", "floor": 2, "options": ["CARD.A"], "newField": False,
                      "call": {"pick": 0, "bars": 1, "newCallField": 0}},
                     {"kind": "ancient", "floor": 0, "encounter": "NEOW", "options": ["RELIC.A"], "newAncient": []}]
        card, = run_db.parse_run("p", r)["advice_asked"]
        anc, = run_db.parse_run("p", r)["advice_ancient"]
        self.assertEqual(json.loads(card[-1]), {"newField": False, "call.newCallField": 0})
        self.assertEqual(json.loads(anc[-1]), {"newAncient": []})

    def test_every_field_helplog_writes_has_a_column(self):
        import re
        import run
        written = set(json.loads((Path(__file__).resolve().parent / "helplog_fields.json").read_text(encoding="utf-8"))["fields"])
        columned = (run_db.ADVICE_ENTRY_FIELDS | run_db.ADVICE_ANCIENT_FIELDS | run_db.ADVICE_CALL_FIELDS
                    | run_db.ADVICE_VALUES_FIELDS | {"id", "upgrade", "mark", "marks"})
        self.assertEqual(sorted(written - columned), [], "give the new help field a column in tools/run_db.py")

    def test_a_pending_help_field_with_a_column_is_allowed_to_be_blank(self):
        pending = json.loads((Path(__file__).resolve().parent / "helplog_fields.json").read_text(encoding="utf-8"))["pending"]
        columns = {c.split()[0] for c in run_db.SCHEMA["advice_asked"].replace("\n", " ").split(",")}
        allowed = json.loads(run_db.COLUMN_ALLOWLIST.read_text(encoding="utf-8"))
        self.assertEqual([n for n in pending if n in columns and f"advice_asked.{n}" not in allowed], [],
                         "no mod release writes these yet, so every full build fails on the blank column: add an "
                         "advice_asked.<name> entry to tools/run_db_column_allowlist.json")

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
        self.assertEqual(run[31:36], (False, "event", "EVENT.Z", None, "EVENT.Z"))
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
        self.assertEqual((run[10], run[11], run[14], run[27], run[28], run[29]), (True, 1, True, True, "Other", 1))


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
        with tempfile.TemporaryDirectory() as tmp:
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
            self.assertEqual(con.execute("select count(*) from builds where title is not null").fetchone()[0], 2)
            self.assertEqual(con.execute("select build_key from runs order by build_key nulls last").fetchall(),
                             [(113001,), (None,)])
            con.close()

    def test_assisted_run_is_flagged_and_left_out_of_solo_standard_and_the_views(self):
        import duckdb
        assisted = dict(run_two(), ts=3000, seed="S3", mods=[{"id": "SpeedX", "version": "1"}])
        clean = dict(run_two(), ts=4000, seed="S4", mods=[{"id": "Rewind", "version": "1"}, {"id": "BaseLib", "version": "1"}])
        self.assertTrue(run_db.parse_run("p", assisted)["runs"][0][-1])
        self.assertFalse(run_db.parse_run("p", assisted)["runs"][0][14])
        self.assertFalse(run_db.parse_run("p", clean)["runs"][0][-1])
        self.assertTrue(run_db.parse_run("p", clean)["runs"][0][14])
        with tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parent) as tmp:
            tmp = Path(tmp)
            (tmp / "users" / "alice").mkdir(parents=True)
            with gzip.open(tmp / "users" / "alice" / "2026-01.json.gz", "wt", encoding="utf-8") as fh:
                json.dump({"runs": [assisted, clean]}, fh)
            (tmp / "cards.json").write_text(json.dumps({S: {"title": "Strike", "type": "Attack", "rarity": "Basic",
                                                            "energy": 1, "vars": {"Damage": 6}}}))
            (tmp / "news.json").write_text(json.dumps({"appnews": {"newsitems": NEWS}}))
            db = tmp / "out" / "runs.duckdb"
            run_db.build(type("A", (), {"data": str(tmp), "cards": str(tmp / "cards.json"),
                                        "telemetry": "none", "notes": str(tmp / "news.json"), "db": str(db)}))
            con = duckdb.connect(str(db), read_only=True)
            self.assertEqual(con.execute("select run_id, assisted, solo_standard from runs order by run_id").fetchall(),
                             [("alice-3000", True, False), ("alice-4000", False, True)])
            self.assertEqual(con.execute("select count(*) from final_deck where run_id = 'alice-3000'").fetchone()[0], 1)  # raw rows stay
            self.assertEqual(con.execute("select count(*) from final_deck_v where run_id = 'alice-3000'").fetchone()[0], 0)
            self.assertEqual(con.execute("select count(*) from final_deck_v where run_id = 'alice-4000'").fetchone()[0], 1)
            con.close()

    def test_builds_gain_steam_dates(self):
        import duckdb
        dates = {"builds": [
            {"buildId": 9, "date": "2026-12-11T00:54Z", "version": None, "public": False},
            {"buildId": 5, "date": "2026-11-20T10:00Z", "version": "v0.113.0", "public": False},
            {"buildId": 4, "date": "2026-11-10T08:30Z", "version": "v0.111.1", "public": True},
            {"buildId": 3, "date": "2026-11-12T08:30Z", "version": "v0.111.1", "public": False},
            {"buildId": 2, "date": "2026-10-01T00:00Z", "version": "v0.110.0", "public": True}]}
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            (tmp / "users" / "alice").mkdir(parents=True)
            with gzip.open(tmp / "users" / "alice" / "2026-01.json.gz", "wt", encoding="utf-8") as fh:
                json.dump({"runs": [dict(run_one(), build="v0.200.0")]}, fh)
            (tmp / "cards.json").write_text(json.dumps({S: {"title": "Strike", "type": "Attack", "rarity": "Basic"},
                                                        "CARD.A": {"title": "A", "type": "Attack", "rarity": "Common"}}))
            (tmp / "news.json").write_text(json.dumps({"appnews": {"newsitems": NEWS}}))
            root = tmp / "root"
            write_game_root(root, {"v0.200.0": {"cardData": {"CARD.A": {"title": "A", "type": "Attack", "rarity": "Common", "pool": "IRONCLAD"}},
                                         "relicData": {"RELIC.R": {"rarity": "Shop"}}, "potionData": {"POTION.P": {"rarity": "Rare"}}}})
            (tmp / "shop.json").write_text(json.dumps({"cards": {"CARD.A": {"price": 50, "n": 3}}}))
            (root / "tools" / "game_build_dates.json").write_text(json.dumps(dates))
            db = tmp / "out" / "runs.duckdb"
            run_db.build(type("A", (), {"data": str(tmp), "cards": str(tmp / "cards.json"), "telemetry": "none",
                                        "notes": str(tmp / "news.json"), "db": str(db), "game_root": str(root),
                                        "shop": str(tmp / "shop.json")}))
            con = duckdb.connect(str(db), read_only=True)
            self.assertEqual(con.execute("select count(*) from steam_builds").fetchone()[0], 5)
            self.assertEqual(con.execute("select count(*) from steam_builds where version is null").fetchone()[0], 1)
            rows = {r[0]: r[1:] for r in con.execute(
                "select build, steam_build_id, strftime(uploaded, '%Y-%m-%d %H:%M'), public_build, channel, title is null, released is null "
                "from builds").fetchall()}
            self.assertEqual(rows["v0.111.1"], (3 + 1, "2026-11-10 08:30", True, "main", False, False))  # earliest upload, any public row
            self.assertEqual(rows["v0.113.0"], (5, "2026-11-20 10:00", False, "beta", False, False))
            self.assertEqual(rows["v0.110.0"], (2, "2026-10-01 00:00", True, "main", True, True))  # no patch notes, still a row
            self.assertEqual(len(rows), 3)
            con.close()

    def test_jobs_tables_and_deck_view(self):
        import duckdb
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            (tmp / "users" / "alice").mkdir(parents=True)
            with gzip.open(tmp / "users" / "alice" / "2026-01.json.gz", "wt", encoding="utf-8") as fh:
                json.dump({"runs": [dict(run_one(), build="v0.200.0")]}, fh)
            (tmp / "cards.json").write_text(json.dumps({S: {"title": "Strike", "type": "Attack", "rarity": "Basic"},
                                                        "CARD.A": {"title": "A", "type": "Attack", "rarity": "Common"}}))
            (tmp / "jobs").mkdir()
            (tmp / "jobs" / "card_jobs.json").write_text(json.dumps({
                S: {"jobs": ["damage"], "evidence": {"damage": "Strike.cs:1"}},
                "CARD.A": {"jobs": ["damage-all", "makes:Strength"], "evidence": {}}}))
            (tmp / "jobs" / "relic_jobs.json").write_text(json.dumps({"RELIC.X": {"jobs": ["energy"]}}))
            (tmp / "shop.json").write_text(json.dumps({"cards": {"CARD.A": {"price": 50, "n": 3}}}))  # a card of this build's data
            db = tmp / "out" / "runs.duckdb"
            run_db.build(type("A", (), {"data": str(tmp), "cards": str(tmp / "cards.json"), "telemetry": "none",
                                        "notes": "none", "jobs": str(tmp / "jobs"), "db": str(db), "shop": str(tmp / "shop.json"),
                                        "game_root": write_game_root(tmp / "gr", {"v0.200.0": {"cardData": json.loads(
                                            (tmp / "cards.json").read_text())}})}))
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


class AncientScreens(unittest.TestCase):
    """What an ancient's screen offered and what was chosen, on real screens (tools/test_data/ancient_screens.json):
    Large Capsule, Small Capsule and Touch of Orobas, through both data paths. relic_choices keeps the rows the pick
    handed over as picked (the reason ancient_choices exists); ancient_choices must not."""
    FIX = json.loads((Path(__file__).resolve().parent / "test_data" / "ancient_screens.json").read_text(encoding="utf-8"))
    WANT = {  # name -> (offered, chosen); offered sorted
        "large_capsule": (["RELIC.BOOMING_CONCH", "RELIC.LARGE_CAPSULE", "RELIC.STONE_HUMIDIFIER"], "RELIC.LARGE_CAPSULE"),
        "small_capsule": (["RELIC.LEAFY_POULTICE", "RELIC.NEOWS_TORMENT", "RELIC.SMALL_CAPSULE"], "RELIC.SMALL_CAPSULE"),
        "touch_of_orobas": (["RELIC.ALCHEMICAL_COFFER", "RELIC.SAND_CASTLE", "RELIC.TOUCH_OF_OROBAS"], "RELIC.TOUCH_OF_OROBAS"),
    }
    # The run files above are another run's screens: their own offers
    WANT_FILE = {
        "large_capsule": (["RELIC.LARGE_CAPSULE", "RELIC.NEW_LEAF", "RELIC.PRECISE_SCISSORS"], "RELIC.LARGE_CAPSULE"),
        "small_capsule": (["RELIC.CURSED_PEARL", "RELIC.NEW_LEAF", "RELIC.SMALL_CAPSULE"], "RELIC.SMALL_CAPSULE"),
        "touch_of_orobas": (["RELIC.GLASS_EYE", "RELIC.RADIANT_PEARL", "RELIC.TOUCH_OF_OROBAS"], "RELIC.TOUCH_OF_OROBAS"),
    }

    @staticmethod
    def screen(rows, floor=None):
        rows = [x for x in rows if floor is None or x[1] == floor]
        return sorted(x[4] for x in rows), [x[4] for x in rows if x[5]], {x[6] for x in rows}

    def record_from_run_file(self, name):
        import run
        fx = self.FIX["run_files"][name]
        hist = [[] for _ in range(fx["act_index"])] + [[fx["node"]]]
        data = {"ascension": 0, "win": False, "start_time": 1000 + sum(map(ord, name)), "build_id": "v0.1", "seed": "S",
                "players": [{"character": fx["character"], "id": 1, "deck": [], "relics": []}],
                "map_point_history": hist}
        return run.parse_run_data(data, None, 1000)

    def test_ancient_choice_path_on_real_run_files(self):
        for name, (offered, chosen) in self.WANT_FILE.items():
            r = self.record_from_run_file(name)
            self.assertIn("ancientScreens", r, name)
            got = self.screen(run_db.parse_run("p", r)["ancient_choices"])
            self.assertEqual(got, (offered, [chosen], {"ancient_choice"}), name)
        # the old table still lists the handed-over relics as picked: that is the bug the new table avoids
        r = self.record_from_run_file("large_capsule")
        picked = [rel for rel, l in r["relicsOffered"].items() if any(o["picked"] for o in l)]
        self.assertGreater(len(picked), 1)

    def test_fallback_path_on_real_records(self):
        for name, (offered, chosen) in self.WANT.items():
            fx = self.FIX["records"][name]
            rec = {"ts": fx["ts"], "char": fx["char"], "relicsOffered": fx["relicsOffered"],
                   "timeline": [{"floor": fx["floor"], "act": fx["act"], "type": "ancient", "enc": "x"}]}
            rows = run_db.parse_run("p", rec)["ancient_choices"]
            self.assertEqual(self.screen(rows), (offered, [chosen], {"relic_choices"}), name)
            self.assertEqual({x[2] for x in rows}, {fx["act"]}, name)
            self.assertGreater(sum(1 for rs in fx["relicsOffered"].values() for o in rs if o["picked"]), 1, name)

    def test_both_paths_agree_when_a_record_has_both(self):
        r = self.record_from_run_file("touch_of_orobas")
        new = run_db.parse_run("p", r)["ancient_choices"]
        old = run_db.parse_run("p", {k: v for k, v in r.items() if k != "ancientScreens"})["ancient_choices"]
        self.assertEqual(self.screen(new)[:2], self.screen(old)[:2])
        self.assertEqual(self.screen(old)[2], {"relic_choices"})

    def guard(self, rows, runs=(("r1", 5),), last=()):
        import duckdb
        con = duckdb.connect()
        con.execute("CREATE TABLE ancient_choices (" + run_db.SCHEMA["ancient_choices"] + ")")
        con.execute("CREATE TABLE runs (run_id VARCHAR, floors INTEGER)")
        con.executemany("INSERT INTO runs VALUES (?, ?)", list(runs))
        con.execute("CREATE TABLE timeline (run_id VARCHAR, floor INTEGER)")
        if last:
            con.executemany("INSERT INTO timeline VALUES (?, ?)", list(last))   # (run_id, floor), every node
        con.executemany("INSERT INTO ancient_choices VALUES (?, ?, ?, ?, ?, ?, ?)", rows)
        return run_db.check_ancient_screens(con)

    def test_guard_fails_loudly_naming_run_ids(self):
        ok = [("r1", 0, 1, "EVENT.NEOW", "RELIC.A", True, "ancient_choice"), ("r1", 0, 1, "EVENT.NEOW", "RELIC.B", False, "ancient_choice")]
        self.assertEqual(self.guard(ok), (1, 0, 0, 0))
        two = [("r2", 0, 1, "EVENT.NEOW", "RELIC.A", True, "relic_choices"), ("r2", 0, 1, "EVENT.NEOW", "RELIC.B", True, "relic_choices")]
        with self.assertRaisesRegex(RuntimeError, "r2 floor 0: 2 chosen"):
            self.guard(ok + two)
        none = [("r3", 0, 1, "EVENT.NEOW", "RELIC.A", False, "relic_choices")]
        with self.assertRaisesRegex(RuntimeError, "run ids: r3"):
            self.guard(none)
        blank = [("r4", 0, 1, "EVENT.NEOW", "", True, "ancient_choice")]
        with self.assertRaisesRegex(RuntimeError, "r4 floor 0: 1 chosen, 1 unreadable"):
            self.guard(blank)

    def test_a_screen_the_run_ended_on_may_have_none_chosen_but_no_other(self):
        ended = [("a1", 0, 1, "EVENT.NEOW", "RELIC.A", False, "ancient_choice"), ("a1", 0, 1, "EVENT.NEOW", "RELIC.B", False, "ancient_choice")]
        self.assertEqual(self.guard(ended, (("a1", 1),), last=(("a1", 0),)), (1, 0, 0, 1))
        # the same screen with the run going on past it (a later node) still fails, as does a Touch screen mid-run
        with self.assertRaisesRegex(RuntimeError, "a1 floor 0: 0 chosen"):
            self.guard(ended, (("a1", 5),), last=(("a1", 0), ("a1", 1), ("a1", 2)))
        mid = [("a2", 16, 2, "EVENT.OROBAS", "RELIC.A", False, "ancient_choice")]
        with self.assertRaisesRegex(RuntimeError, "a2 floor 16: 0 chosen"):
            self.guard(mid, (("a2", 30),), last=(("a2", 16), ("a2", 17)))
        # ending on the screen does not excuse two chosen or an unreadable relic
        two = [("a3", 0, 1, "EVENT.NEOW", "RELIC.A", True, "ancient_choice"), ("a3", 0, 1, "EVENT.NEOW", "RELIC.B", True, "ancient_choice")]
        with self.assertRaisesRegex(RuntimeError, "a3 floor 0: 2 chosen"):
            self.guard(two, (("a3", 1),), last=(("a3", 0),))

    def test_abandoned_on_neow_in_a_real_screen_builds_and_is_counted(self):
        r = self.record_from_run_file("large_capsule")
        for sc in r["ancientScreens"]:
            for o in sc["offers"]:
                o[1] = False
        r["timeline"] = [t for t in r["timeline"] if t["floor"] == 0] or [{"floor": 0, "act": 1, "type": "ancient", "enc": "EVENT.NEOW"}]
        rows = run_db.parse_run("p", r)["ancient_choices"]
        self.assertEqual(self.screen(rows)[1], [])
        rid = rows[0][0]
        self.assertEqual(self.guard(rows, ((rid, 1),), last=((rid, 0),))[3], 1)

    def test_missing_neow_screens_are_counted(self):
        ok = [("r1", 0, 1, "EVENT.NEOW", "RELIC.A", True, "ancient_choice")]
        self.assertEqual(self.guard(ok, (("r1", 5), ("r9", 5), ("r8", 1))), (1, 0, 1, 0))

    def test_malformed_ancient_choice_is_kept_unreadable_not_replaced_by_the_fallback(self):
        r = self.record_from_run_file("large_capsule")
        node = json.loads(json.dumps(self.FIX["run_files"]["large_capsule"]["node"]))
        for c in node["player_stats"][0]["ancient_choice"]:
            if c["TextKey"] == "NEW_LEAF":
                del c["TextKey"]
                del c["title"]
        import run
        data = {"ascension": 0, "win": False, "start_time": 5, "build_id": "v0.1", "seed": "S",
                "players": [{"character": "CHARACTER.IRONCLAD", "id": 1, "deck": [], "relics": []}],
                "map_point_history": [[node]]}
        rows = run_db.parse_run("p", run.parse_run_data(data, None, 5))["ancient_choices"]
        self.assertEqual({x[6] for x in rows}, {"ancient_choice"})
        self.assertIn("", [x[4] for x in rows])
        with self.assertRaisesRegex(RuntimeError, "p-5 floor 0: 1 chosen, 1 unreadable"):
            self.guard(rows)

    def test_build_fails_on_a_bad_screen_and_passes_on_good_ones(self):
        import duckdb
        for bad in (False, True):
            with tempfile.TemporaryDirectory() as tmp:
                tmp = Path(tmp)
                (tmp / "users" / "alice").mkdir(parents=True)
                recs = []
                for name in self.WANT_FILE:
                    r = self.record_from_run_file(name)
                    recs.append(r)
                if bad:
                    recs[0]["ancientScreens"][0]["offers"][0][1] = True
                with gzip.open(tmp / "users" / "alice" / "2026-01.json.gz", "wt", encoding="utf-8") as fh:
                    json.dump({"runs": recs}, fh)
                (tmp / "cards.json").write_text(json.dumps({S: {"title": "Strike", "type": "Attack", "rarity": "Basic", "energy": 1}}))
                db = tmp / "out" / "runs.duckdb"
                args = type("A", (), {"data": str(tmp), "cards": str(tmp / "cards.json"), "telemetry": "none",
                                      "notes": "none", "db": str(db)})
                if bad:
                    with self.assertRaisesRegex(RuntimeError, "ancient screen guard failed"):
                        run_db.build(args)
                else:
                    run_db.build(args)
                    con = duckdb.connect(str(db), read_only=True)
                    self.assertEqual(con.execute("select count(*) from ancient_choices").fetchone()[0], 9)
                    meta = dict(con.execute("select key, value from meta").fetchall())
                    self.assertEqual(meta["ancient_screens"], "from ancient_choice 3, from relic_choices fallback 0")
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


# ---------------------------------------------------------------- shop prices (branch run-db-shop-prices)
def run_shop():
    """Ascension 6 run holding Membership Card from room 1 (obtained_floor 2), two shop visits. Shop 1 (room 2)
    arrives with 300 gold, leaves with 100: two cards seen (one bought), a Shop relic for sale, an Event relic
    bought, a Rare potion for sale, a removal. Shop 2 (room 4) removes again."""
    tl = [node(0, "ancient", "EVENT.NEOW", gold=100), node(1, "monster", "ENCOUNTER.X", gold=300),
          node(2, "shop", "", gold=100, cardsSkipped=["CARD.A"], cardsBought=["CARD.B"], relicsForSale=["RELIC.R"],
               relicsBought=["RELIC.EV"], potionsForSale=["POTION.P"], cardsRemoved=[S]),
          node(3, "monster", "ENCOUNTER.Y", gold=250),
          node(4, "shop", "", gold=100, cardsSkipped=["CARD.COLOR"], cardsRemoved=[D]),
          node(5, "monster", "ENCOUNTER.Z", gold=500),
          # one card and the third removal (200, halved): the card cost 500 - 265 - 100
          node(6, "shop", "", gold=265, cardsBought=["CARD.A"], cardsRemoved=[S]),
          node(7, "monster", "ENCOUNTER.W", gold=265),
          # one card, nothing else: it cost exactly the 75 the gold fell by
          node(8, "shop", "", gold=190, cardsBought=["CARD.B"])]
    return {"char": "IRONCLAD", "asc": 6, "won": True, "ts": 3000, "mp": False, "mode": "standard", "seed": "S3",
            "build": "v0.200.0",
            "floor": 9, "fights": [], "timeline": tl, "finalDeck": [], "deckAdded": [], "cardsLost": [],
            "finalRelics": [{"id": "RELIC.MEMBERSHIP_CARD"}], "relicsAdded": [2]}


SHOP_CARDS = {"CARD.A": {"title": "A", "type": "Attack", "rarity": "Common", "pool": "IRONCLAD"},
              "CARD.B": {"title": "B", "type": "Attack", "rarity": "Rare", "pool": "IRONCLAD"},
              "CARD.COLOR": {"title": "C", "type": "Skill", "rarity": "Uncommon", "pool": "colorless"}}


class ShopCardChoices(unittest.TestCase):
    def test_void_and_reward_rows(self):
        def row(floor, picked=False, **flags):
            return {"floor": floor, "type": "shop", "enc": "", "picked": picked, **flags}
        rec = run_shop()
        rec["cardsOffered"] = {
            "CARD.TAKEN": [row(2, True, reward=True)], "CARD.PASSED": [row(2, reward=True)],
            "CARD.SHELF": [row(2)], "CARD.POOR": [row(2, void="gold")], "CARD.UNSURE": [row(2, void="price_unknown")],
            "CARD.BUY": [row(4, True)], "CARD.LEFT": [row(4)], "CARD.OLD": [row(4, void="gold")]}
        got = {r[4]: r[5:] for r in run_db.parse_run("alice", rec)["card_choices"]}
        # (picked, reward_skipped, void, reward)
        self.assertEqual(got["CARD.TAKEN"], (True, False, None, True))
        self.assertEqual(got["CARD.PASSED"], (False, False, None, True))
        # a reward pick is not a buy: nothing was bought from that shelf
        self.assertEqual(got["CARD.SHELF"], (False, True, None, False))
        self.assertEqual(got["CARD.POOR"], (False, False, "gold", False))
        self.assertEqual(got["CARD.UNSURE"], (False, False, "price_unknown", False))
        self.assertEqual(got["CARD.LEFT"], (False, False, None, False))
        self.assertEqual(got["CARD.OLD"], (False, False, "gold", False))
        self.assertEqual(run_db.SCHEMA["card_choices"].split(",")[-2:], [" void VARCHAR", " reward BOOLEAN"])


class ShopItemsMerchandise(unittest.TestCase):
    def test_a_declined_reward_card_is_not_an_item(self):
        shelf = [f"CARD.S{i}" for i in range(7)]
        declined = ["CARD.R1", "CARD.R2"]

        def row(**flags):
            return {"floor": 1, "type": "shop", "enc": "", "picked": False, **flags}
        rec = dict(run_shop(), relicsAdded=[], finalRelics=[],
                   timeline=[node(0, "ancient", "EVENT.NEOW", gold=10),
                             node(1, "shop", "", gold=10, cardsSkipped=shelf + declined)],
                   cardsOffered={**{c: [row()] for c in shelf}, **{c: [row(reward=True)] for c in declined}})
        # a card on the shelf that a reward screen also showed stays
        rec["cardsOffered"]["CARD.S0"].append(row(reward=True))
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            (tmp / "users" / "alice").mkdir(parents=True)
            with gzip.open(tmp / "users" / "alice" / "2026-01.json.gz", "wt", encoding="utf-8") as fh:
                json.dump({"runs": [rec]}, fh)
            db = tmp / "out" / "runs.duckdb"
            none = str(tmp / "none-such")
            (tmp / "cards.json").write_text(json.dumps(SHOP_CARDS))
            run_db.build(type("A", (), {"data": str(tmp), "cards": str(tmp / "cards.json"), "telemetry": "none", "notes": "none",
                                        "db": str(db), "relics": none, "potions": none, "shop": none}))
            import duckdb
            con = duckdb.connect(str(db), read_only=True)
            got = [r[0] for r in con.execute("select item from shop_items order by 1").fetchall()]
            con.close()
        self.assertEqual(got, shelf)


class Shop(unittest.TestCase):
    def build_shop(self, tmp):
        tmp = Path(tmp)
        (tmp / "users" / "alice").mkdir(parents=True)
        with gzip.open(tmp / "users" / "alice" / "2026-01.json.gz", "wt", encoding="utf-8") as fh:
            json.dump({"runs": [run_shop()]}, fh)
        (tmp / "cards.json").write_text(json.dumps(SHOP_CARDS))
        (tmp / "relics.json").write_text(json.dumps({"RELIC.R": {"rarity": "Shop"}, "RELIC.EV": {"rarity": "Event"},
                                                     "RELIC.FAKE_X": {"rarity": "Event"}}))
        (tmp / "potions.json").write_text(json.dumps({"POTION.P": {"rarity": "Rare"}}))
        (tmp / "shop.json").write_text(json.dumps({"cards": {"CARD.A": {"price": 52, "n": 3}},
                                                   "discountRelics": {"RELIC.MEMBERSHIP_CARD": 50, "RELIC.THE_COURIER": 20}}))
        db = tmp / "out" / "runs.duckdb"
        run_db.build(type("A", (), {"data": str(tmp), "cards": str(tmp / "cards.json"), "telemetry": "none",
                                    "notes": "none", "db": str(db), "relics": str(tmp / "relics.json"),
                                    "potions": str(tmp / "potions.json"), "shop": str(tmp / "shop.json"),
                                    "game_root": write_game_root(tmp / "gr", {"v0.200.0": {
                                        "cardData": SHOP_CARDS, "relicData": json.loads((tmp / "relics.json").read_text()),
                                        "potionData": json.loads((tmp / "potions.json").read_text())}})}))
        import duckdb
        return duckdb.connect(str(db), read_only=True)

    def test_rules_and_helpers(self):
        self.assertEqual(run_db.shop_base("card", "Rare"), 150)
        self.assertEqual(run_db.shop_base("card", "Basic"), 50)
        self.assertEqual(run_db.shop_base("card", "Uncommon", colorless=True), 86)
        self.assertEqual(run_db.shop_base("potion", "Event"), 50)
        self.assertEqual(run_db.shop_base("relic", "Event"), None)
        self.assertEqual(run_db.shop_base("relic", "Event", "RELIC.FAKE_MANGO"), 50)
        self.assertEqual([run_db.removal_price(5, 0), run_db.removal_price(5, 2), run_db.removal_price(6, 0),
                          run_db.removal_price(10, 2)], [75, 125, 100, 200])

    def test_tables(self):
        with tempfile.TemporaryDirectory() as tmp:
            con = self.build_shop(tmp)
            self.assertEqual(con.execute("select count(*) from shop_price_rules").fetchone()[0], len(run_db.SHOP_RULES))
            self.assertEqual(con.execute("select relic, percent from shop_discounts order by 1").fetchall(),
                             [("RELIC.MEMBERSHIP_CARD", 50), ("RELIC.THE_COURIER", 20)])
            # every purchase here was discounted, so no list price was seen
            self.assertEqual(con.execute("select count(*) from shop_card_prices").fetchone()[0], 0)
            items = {(f, i): rest for f, i, *rest in con.execute(
                "select floor, item, kind, base_price, discount_percent, est_price, max_price, paid_price, entry_gold, "
                "affordable, bought from shop_items").fetchall()}
            # 50 % off from Membership Card, obtained in room 1, arrives with 300 gold; max = top of the roll, rounded up
            self.assertEqual(items[(2, "CARD.A")], ["card", 50, 50.0, 25, 27, None, 300, True, False])
            self.assertEqual(items[(2, "CARD.B")], ["card", 150, 50.0, 75, 79, None, 300, True, True])
            self.assertEqual(items[(2, "RELIC.R")], ["relic", 200, 50.0, 100, 115, None, 300, True, False])
            self.assertEqual(items[(2, "POTION.P")], ["potion", 100, 50.0, 50, 53, None, 300, True, False])
            # no merchant price for an Event relic: price unknown, not guessed (two things bought: no paid price)
            self.assertEqual(items[(2, "RELIC.EV")], ["relic", None, 50.0, None, None, None, 300, None, True])
            # previous room's gold is the entry gold; colorless Uncommon is 86
            self.assertEqual(items[(4, "CARD.COLOR")], ["card", 86, 50.0, 43, 46, None, 250, True, False])
            # exact prices: one card plus a removal, and one card alone
            self.assertEqual(items[(6, "CARD.A")], ["card", 50, 50.0, 25, 27, 135, 500, True, True])
            self.assertEqual(items[(8, "CARD.B")], ["card", 150, 50.0, 75, 79, 75, 265, True, True])
            v = con.execute("select floor, act, entry_gold, gold_after, spent, gold_gained, relics_seen, relics_bought, "
                            "potions_seen, potions_bought, cards_bought, removed, removal_price from shop_visits "
                            "order by floor").fetchall()
            # asc 6: removals 100, 150, 200, all halved
            self.assertEqual([x[:5] + x[11:] for x in v], [(2, 1, 300, 100, 200, True, 50), (4, 1, 250, 100, 150, True, 75),
                                                         (6, 1, 500, 265, 235, True, 100), (8, 1, 265, 190, 75, False, None)])
            self.assertEqual(v[0][5:11], (0, 2, 1, 1, 0, 1))
            con.close()

    def test_observed_card_prices(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            r = run_shop()
            r["relicsAdded"] = [99]  # never held at a shop: full price everywhere
            # plausible spends on the two exact visits: 51 for CARD.A (base 50, plus the 200 removal), 152 for CARD.B
            r["timeline"][6]["gold"] = r["timeline"][7]["gold"] = 249
            r["timeline"][8]["gold"] = 97
            (tmp / "users" / "alice").mkdir(parents=True)
            with gzip.open(tmp / "users" / "alice" / "2026-01.json.gz", "wt", encoding="utf-8") as fh:
                json.dump({"runs": [r]}, fh)
            (tmp / "cards.json").write_text(json.dumps(SHOP_CARDS))
            db = tmp / "out" / "runs.duckdb"
            run_db.build(type("A", (), {"data": str(tmp), "cards": str(tmp / "cards.json"), "telemetry": "none",
                                        "notes": "none", "db": str(db), "relics": str(tmp / "none-such"),
                                        "potions": str(tmp / "none-such"), "shop": str(tmp / "none-such"),
                                        "game_root": write_game_root(tmp / "gr", {"v0.200.0": {"cardData": SHOP_CARDS}})}))
            import duckdb
            con = duckdb.connect(str(db), read_only=True)
            want = con.execute("select item, paid_price, 1, rarity from shop_items where kind = 'card' and bought "
                               "and paid_price is not null order by 1").fetchall()
            self.assertTrue(want)
            self.assertEqual(con.execute("select card, price, n, rarity from shop_card_prices order by 1").fetchall(), want)
            con.close()

    def test_sale_cards_are_not_a_price(self):
        # FELL was Rare and ROSE was Common before v0.150.0: the old build has no data of its own.
        cards = {c: {"title": c, "type": "Attack", "rarity": r, "pool": "IRONCLAD"}
                 for c, r in (("CARD.FELL", "Uncommon"), ("CARD.ROSE", "Rare"), ("CARD.SALE", "Common"))}
        earlier = {"CARD.FELL": [{"before": "v0.150.0", "rarity": "Rare"}],
                   "CARD.ROSE": [{"before": "v0.150.0", "rarity": "Common"}]}

        def run(build, ts, buys):
            tl, gold = [node(0, "ancient", "EVENT.NEOW", gold=2000)], 2000
            for card, paid in buys:
                gold -= paid
                tl.append(node(len(tl), "shop", "", gold=gold, cardsBought=[card]))
            return dict(run_shop(), build=build, ts=ts, timeline=tl, relicsAdded=[99], finalRelics=[])

        old = run("v0.100.0", 1000, [("CARD.FELL", 154), ("CARD.ROSE", 49), ("CARD.SALE", 25)])
        new = run("v0.200.0", 2000, [("CARD.FELL", 73), ("CARD.FELL", 76), ("CARD.ROSE", 152), ("CARD.ROSE", 75)])
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            (tmp / "users" / "alice").mkdir(parents=True)
            with gzip.open(tmp / "users" / "alice" / "2026-01.json.gz", "wt", encoding="utf-8") as fh:
                json.dump({"runs": [old, new]}, fh)
            (tmp / "cards.json").write_text(json.dumps(cards))
            (tmp / "shop.json").write_text(json.dumps({"earlier": earlier}))
            db = tmp / "out" / "runs.duckdb"
            run_db.build(type("A", (), {"data": str(tmp), "cards": str(tmp / "cards.json"), "telemetry": "none",
                                        "notes": "none", "db": str(db), "relics": str(tmp / "none-such"),
                                        "potions": str(tmp / "none-such"), "shop": str(tmp / "shop.json"),
                                        "game_root": write_game_root(tmp / "gr", {"v0.200.0": {"cardData": cards}})}))
            import duckdb
            con = duckdb.connect(str(db), read_only=True)
            # both full prices of a changed card count (median of the two); the sale buys do not
            self.assertEqual(con.execute("select card, price, n from shop_card_prices order by 1").fetchall(),
                             [("CARD.FELL", 76, 3), ("CARD.ROSE", 101, 2)])
            con.close()

    def test_unaffordable_at_the_top_of_the_roll(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            r = run_shop()
            r["timeline"][1]["gold"] = 78  # 79 at the top of the roll, 75 at the middle: not affordable
            r["timeline"][2]["gold"] = 0
            (tmp / "users" / "alice").mkdir(parents=True)
            with gzip.open(tmp / "users" / "alice" / "2026-01.json.gz", "wt", encoding="utf-8") as fh:
                json.dump({"runs": [r]}, fh)
            (tmp / "cards.json").write_text(json.dumps(SHOP_CARDS))
            (tmp / "shop.json").write_text(json.dumps({"discountRelics": {"RELIC.MEMBERSHIP_CARD": 50}}))
            db = tmp / "out" / "runs.duckdb"
            run_db.build(type("A", (), {"data": str(tmp), "cards": str(tmp / "cards.json"), "telemetry": "none",
                                        "notes": "none", "db": str(db), "relics": str(tmp / "none-such"),
                                        "potions": str(tmp / "none-such"), "shop": str(tmp / "shop.json"),
                                        "game_root": write_game_root(tmp / "gr", {"v0.200.0": {"cardData": SHOP_CARDS}})}))
            import duckdb
            con = duckdb.connect(str(db), read_only=True)
            self.assertEqual(con.execute("select est_price, max_price, affordable from shop_items where floor = 2 "
                                         "and item = 'CARD.B'").fetchone(), (75, 79, False))
            con.close()

    def test_no_discount_before_the_relic(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            r = run_shop()
            r["relicsAdded"] = [3]  # obtained in room 2, the shop's own room: not held on arrival
            (tmp / "users" / "alice").mkdir(parents=True)
            with gzip.open(tmp / "users" / "alice" / "2026-01.json.gz", "wt", encoding="utf-8") as fh:
                json.dump({"runs": [r]}, fh)
            (tmp / "cards.json").write_text(json.dumps(SHOP_CARDS))
            (tmp / "shop.json").write_text(json.dumps({"discountRelics": {"RELIC.MEMBERSHIP_CARD": 50}}))
            db = tmp / "out" / "runs.duckdb"
            run_db.build(type("A", (), {"data": str(tmp), "cards": str(tmp / "cards.json"), "telemetry": "none",
                                        "notes": "none", "db": str(db), "relics": str(tmp / "none-such"),
                                        "potions": str(tmp / "none-such"), "shop": str(tmp / "shop.json"),
                                        "game_root": write_game_root(tmp / "gr", {"v0.200.0": {"cardData": SHOP_CARDS}})}))
            import duckdb
            con = duckdb.connect(str(db), read_only=True)
            self.assertEqual(con.execute("select discount_percent, est_price from shop_items where floor = 2 and "
                                         "item = 'CARD.B'").fetchone(), (0.0, 150))
            # shop 4 comes after room 3: the relic is held by then
            self.assertEqual(con.execute("select discount_percent from shop_items where floor = 4").fetchone()[0], 50.0)
            # only undiscounted exact purchases make a card's observed price
            self.assertEqual(con.execute("select count(*) from shop_card_prices").fetchone()[0], 0)
            self.assertEqual(con.execute("select count(*) from shop_items where kind <> 'card' and est_price is not null").fetchone()[0], 0)
            con.close()


# ---------------------------------------------------------------- incremental builds
import os  # noqa: E402
import shutil  # noqa: E402


def write_month(folder, profile, month, runs):
    path = Path(folder) / "users" / profile / f"{month}.json.gz"
    path.parent.mkdir(parents=True, exist_ok=True)
    with gzip.open(path, "wt", encoding="utf-8") as fh:
        json.dump({"v": 17, "runs": runs}, fh)
    return path


def touch_later(path, seconds=5):
    st = os.stat(path)
    os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns + seconds * 10**9))


def args_for(tmp, db, **extra):
    base = {"data": str(tmp), "cards": str(tmp / "cards.json"), "telemetry": "none", "notes": "none", "db": str(db)}
    return type("A", (), {**base, **extra})


def dump(db):
    """Every table of a built database, rows sorted, without the bookkeeping that differs between builds."""
    import duckdb
    con = duckdb.connect(str(db), read_only=True)
    out = {}
    columns = {}
    for t, c in con.execute("SELECT table_name, c.column_name FROM information_schema.tables t "
                            "JOIN information_schema.columns c USING (table_catalog, table_schema, table_name) "
                            "WHERE table_schema = 'main' AND t.table_type = 'BASE TABLE' AND table_name <> 'meta' "
                            "ORDER BY table_name, c.ordinal_position").fetchall():
        cols = columns.setdefault(t, [])
        if c != "built_at":
            cols.append(c)
    for t, cols in columns.items():
        out[t] = sorted(con.execute(f"SELECT {', '.join(cols)} FROM {t}").fetchall(), key=repr)
    con.close()
    return out


def meta_of(db):
    import duckdb
    con = duckdb.connect(str(db), read_only=True)
    out = dict(con.execute("SELECT key, value FROM meta").fetchall())
    con.close()
    return out


def make_telemetry(path, keys):
    """A minimal telemetry.duckdb: one fight, one turn per run key, n_fights / n_turns as given."""
    import duckdb
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        path.unlink()
    con = duckdb.connect(str(path))
    con.execute("CREATE TABLE runs (run_key VARCHAR, player VARCHAR, ts BIGINT, matched BOOLEAN, match_method VARCHAR, "
                "character VARCHAR, tier VARCHAR, solo_multi VARCHAR, n_fights INTEGER, n_turns INTEGER)")
    con.execute("CREATE TABLE fights (run_key VARCHAR, fight_idx INTEGER)")
    con.execute("CREATE TABLE turns (run_key VARCHAR, fight_idx INTEGER, turn_idx INTEGER)")
    con.execute("CREATE TABLE plays (run_key VARCHAR, fight_idx INTEGER, card VARCHAR)")
    con.execute("CREATE TABLE draws (run_key VARCHAR, fight_idx INTEGER, card VARCHAR, generated BOOLEAN, "
                "played BOOLEAN, played_in_fight BOOLEAN)")
    con.execute("CREATE TABLE deck_at_fight (run_key VARCHAR, fight_idx INTEGER, card VARCHAR)")
    con.execute("CREATE TABLE card_play_rate (card VARCHAR)")
    for key, ts, n in keys:
        con.execute("INSERT INTO runs VALUES (?, 'someone', ?, true, 'ts_unique', 'IRONCLAD', 'A0-7', 'solo', ?, ?)",
                    [key, ts, n, n])
        for i in range(n):
            con.execute("INSERT INTO fights VALUES (?, ?)", [key, i])
            con.execute("INSERT INTO turns VALUES (?, ?, 0)", [key, i])
            con.execute("INSERT INTO draws VALUES (?, ?, 'CARD.A', false, true, true)", [key, i])
    con.close()


def ev(q, kind, **a):
    return {"q": q, "k": kind, "a": a}


class CardFlow(unittest.TestCase):
    """tel_draws / tel_plays rules, on hand-made turns (the rules are in run_db_tel's docstring)."""

    def test_fates_and_play_columns(self):
        import run_db_tel
        turn1 = {"flow": [
            ev(1, "pile", card="A", **{"from": "Draw", "to": "Hand"}), ev(2, "draw1", card="A", hand=True),
            ev(3, "pile", card="B", **{"from": "Draw", "to": "Hand"}), ev(4, "draw1", card="B", hand=True),
            ev(5, "pile", card="C", **{"from": "Draw", "to": "Hand"}), ev(6, "draw1", card="C", hand=True),
            ev(7, "eps", n=1, card="A"), ev(8, "pile", card="A", **{"from": "Hand", "to": "Play"}),
            ev(9, "atk", by="P", src="A", side="Enemy", done=False, hits=0),
            ev(10, "hit", by="P", t="E0", total=9, blk=0, unb=9, ovk=2), ev(11, "play1", card="A", up=1, auto=False),
            ev(12, "pile", card="A", **{"from": "Play", "to": "Discard"}),
            ev(13, "pile", card="C", **{"from": "Hand", "to": "Exhaust"}),
            ev(14, "pile", card="Z", **{"from": "Hand", "to": "Discard"}),  # never drawn: unmatched, no draw row
            ev(15, "side1", side="Player", energy=0, round=1)]}
        turn2 = {"flow": [
            ev(20, "pile", card="D", **{"from": "None", "to": "Hand"}),
            ev(21, "blk", c="P", n=5, action=7), ev(22, "pile", card="B", **{"from": "Hand", "to": "Play"}),
            ev(23, "play1", card="B", up=0, auto=True, action=7, energySpent=0)]}
        draws, plays = run_db_tel.card_flow("k", 0, [turn1, turn2])
        by = {d[4]: d for d in draws}
        # (run_key, fight, turn, order, card, opening, generated, fate, played, played_in_fight)
        self.assertEqual(by["A"][5:], (True, False, "played_same_turn", True, True))
        self.assertEqual(by["B"][7:], ("played_later_turn", False, True))  # kept in hand over the turn
        self.assertEqual(by["C"][7], "exhausted")
        self.assertEqual((by["D"][5], by["D"][6], by["D"][7]), (False, True, "fight_ended"))
        self.assertEqual(len(draws), 4)
        # (run_key, fight, turn, order, card, upgrade, energy_paid, source, auto, dmg, block, ovk, dmg_blocked, attrib)
        a, b = plays
        self.assertEqual(a[2:], (1, 1, "A", 1, None, "drawn", False, 9, 0, 2, 0, "window"))
        self.assertEqual(b[2:], (2, 1, "B", 0, 0, "carried", True, 0, 5, 0, 0, "action_id"))


class Incremental(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.tmp = Path(self.tmpdir.name)
        (self.tmp / "cards.json").write_text(json.dumps({S: {"title": "Strike", "type": "Attack", "rarity": "Basic"}}))
        self.addCleanup(self.tmpdir.cleanup)

    def three_files(self):
        write_month(self.tmp, "alice", "2026-01", [run_one()])
        self.b = write_month(self.tmp, "bob", "2026-01", [run_two()])

    def test_incremental_equals_full_after_add_and_change(self):
        self.three_files()
        inc = self.tmp / "out" / "inc.duckdb"
        run_db.build(args_for(self.tmp, inc))
        # a new file, and a changed one (a run added; the old run's record edited too)
        write_month(self.tmp, "alice", "2026-02", [dict(run_one(), ts=3000)])
        changed = dict(run_two(), won=True)
        write_month(self.tmp, "bob", "2026-01", [changed, dict(run_one(), ts=4000, seed="S4")])
        touch_later(self.b)
        run_db.build(args_for(self.tmp, inc))
        self.assertEqual(meta_of(inc)["files"], "unchanged 1, added 1, changed 1, removed 0")
        full = self.tmp / "out" / "full.duckdb"
        run_db.build(args_for(self.tmp, full, full=True))
        self.assertEqual(dump(inc), dump(full))
        self.assertEqual(len(dump(inc)["runs"]), 4)

    def test_an_empty_card_file_stops_a_fresh_build(self):
        self.three_files()
        (self.tmp / "cards.json").write_text("{}")
        with self.assertRaisesRegex(SystemExit, "run_db: no cards in .*cards.json"):
            run_db.build(args_for(self.tmp, self.tmp / "out" / "runs.duckdb"))

    def test_unchanged_rerun_loads_nothing(self):
        self.three_files()
        db = self.tmp / "out" / "runs.duckdb"
        run_db.build(args_for(self.tmp, db))
        before = dump(db)
        run_db.build(args_for(self.tmp, db))
        self.assertEqual(meta_of(db)["files"], "unchanged 2, added 0, changed 0, removed 0")
        self.assertEqual(meta_of(db)["build_mode"], "incremental")
        self.assertEqual(dump(db), before)

    def test_removed_file_drops_its_rows(self):
        self.three_files()
        db = self.tmp / "out" / "runs.duckdb"
        run_db.build(args_for(self.tmp, db))
        self.b.unlink()
        run_db.build(args_for(self.tmp, db))
        self.assertEqual(meta_of(db)["files"], "unchanged 1, added 0, changed 0, removed 1")
        full = self.tmp / "out" / "full.duckdb"
        run_db.build(args_for(self.tmp, full, full=True))
        self.assertEqual(dump(db), dump(full))
        self.assertEqual([r[0] for r in dump(db)["runs"]], ["alice-1000"])

    def test_schema_or_tool_change_rebuilds_in_full_and_says_why(self):
        self.three_files()
        db = self.tmp / "out" / "runs.duckdb"
        run_db.build(args_for(self.tmp, db))
        old = run_db.TOOL_VERSION
        run_db.TOOL_VERSION = old + 1
        self.addCleanup(setattr, run_db, "TOOL_VERSION", old)
        run_db.build(args_for(self.tmp, db))
        self.assertIn("schema or tool version changed", meta_of(db)["build_mode"])
        self.assertTrue(meta_of(db)["build_mode"].startswith("full"))

    def test_row_count_guard_fails_loudly(self):
        import duckdb
        self.three_files()
        db = self.tmp / "out" / "runs.duckdb"
        run_db.build(args_for(self.tmp, db))
        con = duckdb.connect(str(db))
        con.execute("DELETE FROM timeline WHERE idx = 0")  # a table now disagrees with its files
        con.close()
        with self.assertRaisesRegex(RuntimeError, "timeline: table has"):
            run_db.build(args_for(self.tmp, db))

    def test_a_build_that_would_lose_a_table_or_rows_fails_and_writes_nothing(self):
        import duckdb
        self.three_files()
        db = self.tmp / "out" / "runs.duckdb"
        run_db.build(args_for(self.tmp, db))
        con = duckdb.connect(str(db))
        con.execute("CREATE TABLE extra_study AS SELECT 1 AS x")
        con.execute("CREATE TABLE card_jobs_hold AS SELECT 1 AS x")
        con.execute("INSERT INTO card_jobs VALUES ('CARD.A', 'damage', 'damage', NULL, NULL)")
        con.close()
        touch_later(self.tmp / "cards.json")  # an input changed, so the reference tables rebuild (and card_jobs empties)
        before = dump(db)
        with self.assertRaises(RuntimeError) as cm:
            run_db.build(args_for(self.tmp, db))
        self.assertIn("table card_jobs has 0 rows, was 1", str(cm.exception))
        self.assertEqual(dump(db), before)  # rolled back whole
        run_db.build(args_for(self.tmp, db, full=True))  # --full accepts the loss
        self.assertNotIn("extra_study", dump(db))

    def test_telemetry_is_incremental_and_kept_when_the_file_goes(self):
        write_month(self.tmp, "alice", "2026-01", [run_one()])
        tel = self.tmp / "telemetry" / "telemetry.duckdb"
        make_telemetry(tel, [("k1", 1000, 2), ("k2", 2000, 1)])
        db = self.tmp / "out" / "runs.duckdb"
        run_db.build(args_for(self.tmp, db, telemetry=str(tel)))
        self.assertEqual(len(dump(db)["tel_runs"]), 2)
        make_telemetry(tel, [("k1", 1000, 2), ("k2", 2000, 3), ("k3", 3000, 1)])  # k2 changed, k3 new
        run_db.build(args_for(self.tmp, db, telemetry=str(tel)))
        self.assertIn("2 runs new or changed", meta_of(db)["telemetry"])
        full = self.tmp / "out" / "full.duckdb"
        run_db.build(args_for(self.tmp, full, telemetry=str(tel), full=True))
        got, want = dump(db), dump(full)
        self.assertEqual({k: v for k, v in got.items() if k.startswith("tel_")},
                         {k: v for k, v in want.items() if k.startswith("tel_")})
        self.assertEqual(len(got["tel_fights"]), 2 + 3 + 1)
        # the file goes away: the tables stay, and say so
        tel.unlink()
        run_db.build(args_for(self.tmp, db, telemetry=str(tel)))
        self.assertEqual(len(dump(db)["tel_runs"]), 3)
        self.assertIn("kept the tel_* tables", meta_of(db)["telemetry"])
        # a telemetry file with a run missing does not shrink the database either
        make_telemetry(tel, [("k1", 1000, 2)])
        run_db.build(args_for(self.tmp, db, telemetry=str(tel)))
        self.assertEqual(len(dump(db)["tel_runs"]), 3)

    def test_raw_telemetry_logs_are_loaded_incrementally(self):
        import duckdb
        sys.path.insert(0, str(Path(__file__).resolve().parent / "power_curve"))
        import test_derive_telemetry as tdt
        write_month(self.tmp, "alice", "2026-01", [run_one()])
        logs = self.tmp / "tel"
        path = logs / "76561198000000001" / "1000.json.gz"
        path.parent.mkdir(parents=True)

        def write(hp1):
            log = tdt.fight(hp1=hp1)
            # a fight against a boss whose move is in the move table, so the intent guard sees a real turn
            log[0]["a"]["enc"] = "ENCOUNTER.AEONGLASS_BOSS"
            state = tdt.snap("turn0", [], enemies=(("first", 10, 10),))
            state["creatures"][1]["move"] = "EBB_MOVE"
            log.insert(next(i for i, e in enumerate(log) if e["k"] == "turn0") + 1, tdt.ev(9.5, "snap", **state))
            with gzip.open(path, "wt", encoding="utf-8") as fh:
                json.dump({"v": 3, "log": log, "truncated": False}, fh)

        write(71)
        snap = logs / "76561198000000002" / "5000.json.gz"
        snap.parent.mkdir()
        snap.write_bytes(path.read_bytes())  # a log with no run at its start time
        db = self.tmp / "out" / "runs.duckdb"
        run_db.build(args_for(self.tmp, db, telemetry_logs=str(logs)))
        got = dump(db)
        self.assertEqual(len(got["tel_runs"]), 2)
        self.assertEqual(len(got["tel_fights"]), 2)
        self.assertIn("2 logs loaded", meta_of(db)["telemetry_logs"])
        import duckdb
        con = duckdb.connect(str(db), read_only=True)
        self.assertEqual(con.execute("SELECT hp_start, hp_end, hp_lost FROM tel_fights LIMIT 1").fetchone(), (80, 71, 9))
        self.assertEqual(con.execute("SELECT count(*) FROM tel_draws").fetchone()[0], 4)  # two cards drawn in each log
        self.assertEqual(con.execute("SELECT count(*) FROM tel_plays").fetchone()[0], 2)
        self.assertEqual(json.loads(meta_of(db)["telemetry_matches"]), {"ts_unique": 1, "unmatched": 1})
        self.assertEqual(con.execute("SELECT count(*) FROM tel_runs WHERE matched").fetchone()[0], 1)
        self.assertEqual(con.execute("SELECT count(*) FROM runs WHERE tel_run_key IS NOT NULL").fetchone()[0], 1)
        con.close()
        run_db.build(args_for(self.tmp, db, telemetry_logs=str(logs)))
        self.assertIn("0 logs loaded, 2 unchanged", meta_of(db)["telemetry_logs"])
        write(60)
        touch_later(path)
        run_db.build(args_for(self.tmp, db, telemetry_logs=str(logs)))
        self.assertIn("1 logs loaded, 1 unchanged", meta_of(db)["telemetry_logs"])
        con = duckdb.connect(str(db), read_only=True)
        self.assertEqual(con.execute("SELECT count(*), min(hp_end) FROM tel_fights").fetchone(), (2, 60))
        con.close()
        full = self.tmp / "out" / "full.duckdb"
        run_db.build(args_for(self.tmp, full, telemetry_logs=str(logs), full=True))
        self.assertEqual({k: v for k, v in dump(db).items() if k.startswith("tel_") and k != "tel_files"},
                         {k: v for k, v in dump(full).items() if k.startswith("tel_") and k != "tel_files"})

    def test_a_solo_fight_is_read_as_it_ended(self):
        def event(q, k, **a):
            return {"q": q, "f": 0, "t": 1, "k": k, "a": a}

        # turn 1 pays 2, takes that back and pays 1 instead
        log = [event(0, "fight0", enc="ENCOUNTER.MADE_UP"), event(1, "action0"), event(2, "turn0", turn=1, energy=3),
               event(3, "eps", n=2, energy=1, card="CARD.BONK"), event(4, "side1", side="Player", energy=1),
               event(5, "fight1", won=True)]
        log[4:5] = [event(4, "eps", n=1, energy=2, card="CARD.ZAP"), event(5, "side1", side="Player", energy=2)]
        log[-1]["q"] = 6
        path = self.tmp / "76561198000000001" / "1000.json.gz"
        path.parent.mkdir(parents=True)
        with gzip.open(path, "wt", encoding="utf-8") as fh:
            json.dump({"v": 3, "log": log}, fh)
        rows = run_db.tel_log_rows((str(path), None, [{"enc": "ENCOUNTER.MADE_UP", "turns": 1}]))[1]
        self.assertEqual([(t[2], t[6]) for t in rows["turns"]], [(1, 1)])  # one turn, the 1 that stood

    def test_a_fight_listed_as_incomplete_is_not_rewritten(self):
        import duckdb

        def event(q, k, **a):
            return {"q": q, "f": 0, "t": 1, "k": k, "a": a}

        # turn 1 pays 2, takes that back and pays 1 instead
        log = [event(0, "fight0", enc="ENCOUNTER.MADE_UP"), event(1, "action0"), event(2, "turn0", turn=1, energy=3),
               event(3, "eps", n=2, energy=1, card="CARD.BONK"), event(4, "eps", n=1, energy=2, card="CARD.ZAP"),
               event(5, "side1", side="Player", energy=2), event(6, "fight1", won=True)]
        logs = self.tmp / "telemetry"
        path = logs / "76561198000000001" / "1000.json.gz"
        path.parent.mkdir(parents=True)
        with gzip.open(path, "wt", encoding="utf-8") as fh:
            json.dump({"v": 3, "log": log}, fh)
        db = self.tmp / "out" / "runs.duckdb"

        def spent(health):
            month = write_month(self.tmp, "alice", "2026-01", [dict(run_one(), ts=1000, **health)])
            touch_later(month, 5 if health else 10)
            with unittest.mock.patch.object(run_db, "check_intent"):  # the made-up fight has no enemy moves
                run_db.build(args_for(self.tmp, db, telemetry_logs=str(logs)))
            con = duckdb.connect(str(db), read_only=True)
            try:
                return con.execute("SELECT energy_spent FROM tel_turns").fetchall()
            finally:
                con.close()

        self.assertEqual(spent({"logHealth": {"v": 1, "incompleteFights": [0]}}), [(3,)])  # as logged
        self.assertEqual(spent({}), [(1,)])  # the list gone: the log is read again, as it ended

    def test_save_telemetry_round_trips(self):
        write_month(self.tmp, "alice", "2026-01", [run_one()])
        tel = self.tmp / "telemetry" / "telemetry.duckdb"
        make_telemetry(tel, [("k1", 1000, 2)])
        db = self.tmp / "out" / "runs.duckdb"
        run_db.build(args_for(self.tmp, db, telemetry=str(tel)))
        saved = self.tmp / "saved" / "telemetry.duckdb"
        run_db.save_telemetry(db, saved)
        db2 = self.tmp / "out" / "runs2.duckdb"
        run_db.build(args_for(self.tmp, db2, telemetry=str(saved)))
        self.assertEqual(dump(db)["tel_runs"], dump(db2)["tel_runs"])


class OneTransaction(unittest.TestCase):
    setUp = Incremental.setUp
    three_files = Incremental.three_files

    def test_a_failed_fresh_build_writes_no_rows_and_a_plain_rerun_equals_a_full_build(self):
        import duckdb
        self.three_files()
        db = self.tmp / "out" / "runs.duckdb"
        # load_shop is one of the last steps: rows, reference tables and ratings are all in by then
        with unittest.mock.patch.object(run_db, "load_shop", side_effect=RuntimeError("injected")):
            with self.assertRaisesRegex(RuntimeError, "injected"):
                run_db.build(args_for(self.tmp, db))
        con = duckdb.connect(str(db), read_only=True)
        counts = run_db.table_counts(con)
        con.close()
        self.assertIn("runs", counts)
        self.assertEqual({t: n for t, n in counts.items() if n}, {})
        run_db.build(args_for(self.tmp, db))
        full = self.tmp / "out" / "full.duckdb"
        run_db.build(args_for(self.tmp, full, full=True))
        got, want = dump(db), dump(full)
        self.assertEqual(sorted(got), sorted(want))
        for table in want:
            self.assertEqual(got[table], want[table], table)
        differs = {"built_utc", "build_seconds", "step_seconds", "build_mode"}
        self.assertEqual({k: v for k, v in meta_of(db).items() if k not in differs},
                         {k: v for k, v in meta_of(full).items() if k not in differs})

    def test_a_rerun_after_a_failed_fresh_build_uses_the_current_schema(self):
        import duckdb
        self.three_files()
        db = self.tmp / "out" / "runs.duckdb"
        with unittest.mock.patch.object(run_db, "load_shop", side_effect=RuntimeError("injected")):
            with self.assertRaisesRegex(RuntimeError, "injected"):
                run_db.build(args_for(self.tmp, db))
        con = duckdb.connect(str(db))
        con.execute("ALTER TABLE timeline DROP COLUMN hp_known")  # as left by a SCHEMA that did not have it yet
        con.close()
        run_db.build(args_for(self.tmp, db))
        self.assertIn("no data file was ever recorded", meta_of(db)["build_mode"])
        con = duckdb.connect(str(db), read_only=True)
        columns = [r[0] for r in con.execute("DESCRIBE timeline").fetchall()]
        con.close()
        self.assertIn("hp_known", columns)
        full = self.tmp / "out" / "full.duckdb"
        run_db.build(args_for(self.tmp, full, full=True))
        self.assertEqual(dump(db), dump(full))


class InsertRows(unittest.TestCase):
    def test_matches_executemany_around_the_chunk_size(self):
        import duckdb
        con = duckdb.connect()
        self.addCleanup(con.close)
        for n in (0, 1, 499, 500, 501, 1001):
            rows = [(None if i == 0 else i, f"name {i}", '{"a": [1, null]}') for i in range(n)]
            for t in ("got", "want"):
                con.execute(f"CREATE OR REPLACE TABLE {t} (n INTEGER, name VARCHAR, vars VARCHAR)")
            run_db.insert_rows(con, "got", rows)
            if rows:
                con.executemany("INSERT INTO want VALUES (?, ?, ?)", rows)
            got, want = (con.execute(f"SELECT * FROM {t} ORDER BY ALL").fetchall() for t in ("got", "want"))
            self.assertEqual(got, want, n)
            self.assertEqual(len(got), n)

    def test_column_binding_stores_what_executemany_stores(self):
        import datetime
        import duckdb
        from decimal import Decimal
        con = duckdb.connect()
        self.addCleanup(con.close)
        day, at = datetime.date(2026, 1, 2), datetime.datetime(2026, 1, 2, 3, 4, 5, 6)
        cases = [("VARCHAR", [None, None]), ("INTEGER", [None, None]), ("TIMESTAMP", [None, None]),
                 ("INTEGER", [1, 2.5, None, 1.5]), ("DOUBLE", [1, 1.05, None]), ("VARCHAR", [1, 1.5]),
                 ("VARCHAR", [1, "a", True]), ("VARCHAR", ['{"a": [1, null]}', "", None, "\u00e9"]),
                 ("DATE", [None, day]), ("DATE", ["2026-03-04", day]), ("TIMESTAMP", [at, None, day]),
                 ("BOOLEAN", [True, False, None]), ("BIGINT", [1, 2 ** 40]),
                 ("DECIMAL(10,3)", [Decimal("1.5"), Decimal("22.125"), None, Decimal("0")]),
                 ("DOUBLE", [float("nan"), float("inf"), -0.0]), ("INTEGER", [])]
        for kind, values in cases:
            rows = [(i, v) for i, v in enumerate(values)]
            for t in ("got", "want"):
                con.execute(f"CREATE OR REPLACE TABLE {t} (n INTEGER, v {kind})")
            run_db.insert_rows(con, "got", rows)
            if rows:
                con.executemany("INSERT INTO want VALUES (?, ?)", rows)
            got, want = (con.execute(f"SELECT * FROM {t} ORDER BY n").fetchall() for t in ("got", "want"))
            self.assertEqual(repr(got), repr(want), (kind, values))  # repr: NaN and -0.0

    def test_types_a_bound_list_could_change_land_as_with_executemany(self):
        import datetime
        import duckdb
        from decimal import Decimal
        con = duckdb.connect()
        self.addCleanup(con.close)
        naive = datetime.datetime(2026, 1, 2, 3, 4, 5)
        aware = datetime.datetime(2026, 1, 2, 3, 4, 5, tzinfo=datetime.timezone(datetime.timedelta(hours=5)))
        cases = [("TIMESTAMP", [naive, aware]), ("TIMESTAMP", [aware, naive]), ("VARCHAR", [naive, aware]),
                 ("VARCHAR", [Decimal("1.5"), Decimal("22.125")]), ("DECIMAL(10,3)", [Decimal("1"), Decimal("0.125")]),
                 ("VARCHAR", [{"a": 1}, {"b": 2}]), ("VARCHAR", [{"a": 1}, {"a": 2, "b": "x"}])]
        for kind, values in cases:
            rows = [(i, v) for i, v in enumerate(values)]
            for t in ("got", "want"):
                con.execute(f"CREATE OR REPLACE TABLE {t} (n INTEGER, v {kind})")
            run_db.insert_rows(con, "got", rows)
            con.executemany("INSERT INTO want VALUES (?, ?)", rows)
            got, want = (con.execute(f"SELECT * FROM {t} ORDER BY n").fetchall() for t in ("got", "want"))
            self.assertEqual(repr(got), repr(want), (kind, values))

    def test_named_columns_leave_the_rest_null_and_a_short_row_fails(self):
        import duckdb
        con = duckdb.connect()
        self.addCleanup(con.close)
        con.execute("CREATE TABLE t (a VARCHAR, b INTEGER, c VARCHAR)")
        run_db.insert_rows(con, "t", [("x", 1)], columns="(a, b)")
        self.assertEqual(con.execute("SELECT * FROM t").fetchall(), [("x", 1, None)])
        with self.assertRaises(ValueError):
            run_db.insert_rows(con, "t", [("x", 1, "y"), ("x", 1)])


class NoRowByRowWrites(unittest.TestCase):
    # statements allowed to run once per row: few rows, and not an insert
    ALLOWED = ['con.executemany("UPDATE runs SET build_key = ? WHERE build = ? AND build_key IS DISTINCT FROM ?",']

    def test_executemany_only_at_allowed_statements(self):
        source = Path(run_db.__file__).read_text(encoding="utf-8")
        found = [line.strip() for line in source.splitlines() if "executemany(" in line]
        self.assertEqual(found, self.ALLOWED,
                         "executemany writes row by row and is very slow in DuckDB: use insert_rows() (for an "
                         "update, insert_rows into a temp table and one UPDATE ... FROM).")


class IntentFromLogs(unittest.TestCase):
    """tel_turns.intent comes from the enemy move tables, picked by the matched run's ascension with the
    threshold telemetry_report uses, through run_db's own raw-log path (not derive alone)."""

    ENC = "ENCOUNTER.AEONGLASS_BOSS"  # EBB_MOVE hits for 22 at ascension 0-8 and 26 from 9 (Deadly Enemies)
    PLAYER = "76561198000000001"

    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.tmp = Path(self.tmpdir.name)
        (self.tmp / "cards.json").write_text(json.dumps({S: {"title": "Strike", "type": "Attack", "rarity": "Basic"}}))
        self.addCleanup(self.tmpdir.cleanup)
        sys.path.insert(0, str(Path(__file__).resolve().parent / "power_curve"))
        import test_derive_telemetry as tdt
        self.tdt = tdt
        self.logs = self.tmp / "tel"

    def log(self, ts, move, runs=True):
        state = self.tdt.snap("turn0", [], enemies=(("first", 10, 10),))
        state["creatures"][1]["move"] = move
        events = [self.tdt.ev(1, "fight0", enc=self.ENC, hp=70, round=1, deck=10),
                  self.tdt.ev(2, "side0", side="Player", round=1, turn=1),
                  self.tdt.ev(3, "snap", **state),
                  self.tdt.ev(4, "fight1", hp=70, round=1)]
        path = self.logs / self.PLAYER / f"{ts}.json.gz"
        path.parent.mkdir(parents=True, exist_ok=True)
        with gzip.open(path, "wt", encoding="utf-8") as fh:
            json.dump({"v": 3, "log": events, "truncated": False}, fh)

    def build(self, runs):
        write_month(self.tmp, "alice", "2026-01", runs)
        db = self.tmp / "out" / "runs.duckdb"
        run_db.build(args_for(self.tmp, db, telemetry_logs=str(self.logs)))
        return db

    def intents(self, db):
        import duckdb
        con = duckdb.connect(str(db), read_only=True)
        out = dict(con.execute("SELECT r.ts, t.intent FROM tel_turns t JOIN tel_runs r USING (run_key)").fetchall())
        con.close()
        return out

    def test_intent_follows_the_deadly_threshold_of_the_runs_ascension(self):
        import telemetry_report as tr
        for ts, asc in ((1000, tr.DEADLY - 1), (2000, tr.DEADLY), (3000, 0)):
            self.log(ts, "EBB_MOVE")
        db = self.build([dict(run_one(), ts=1000, asc=tr.DEADLY - 1), dict(run_two(), ts=2000, asc=tr.DEADLY),
                         dict(run_two(), ts=3000, asc=0, seed="S3")])
        self.assertEqual(self.intents(db), {1000: 22, 2000: 26, 3000: 22})

    def test_a_log_with_no_run_has_no_ascension_so_no_intent_and_is_reported(self):
        self.log(1000, "EBB_MOVE")
        self.log(5000, "EBB_MOVE")  # no run starts then
        db = self.build([dict(run_one(), ts=1000, asc=0)])
        self.assertEqual(self.intents(db), {1000: 22, 5000: 0})

    def test_a_dread_run_reads_the_dread_tier(self):
        self.assertEqual(run_db.intent_tier("dread", 10), "dread")
        self.assertEqual(run_db.intent_tier("standard", 10), "deadly")
        self.assertIsNone(run_db.intent_tier(None, None))

    def test_stored_rows_are_rebuilt_when_the_move_tables_change(self):
        before = run_db.tel_derivation()
        self.assertEqual(run_db.tel_derivation(), before)
        changed = {**run_db.intent_tables(), "dread": {"X": ([(1, 1)], 1.0)}}
        with unittest.mock.patch.object(run_db, "_INTENT", changed):
            self.assertNotEqual(run_db.tel_derivation(), before)

    def stamps(self, db):
        import duckdb
        con = duckdb.connect(str(db), read_only=True)
        out = dict(con.execute("SELECT r.ts, f.built_at FROM tel_files f JOIN tel_runs r USING (run_key)").fetchall())
        con.close()
        return out

    def two_logs(self):
        """Logs at 1000 and 2000 with only the first run uploaded."""
        self.log(1000, "EBB_MOVE")
        self.log(2000, "EBB_MOVE")
        return self.build([dict(run_one(), ts=1000, asc=0)])

    def test_an_unchanged_second_build_reads_no_log_again(self):
        db = self.two_logs()
        before = self.stamps(db)
        self.build([dict(run_one(), ts=1000, asc=0)])
        self.assertEqual(self.stamps(db), before)

    def test_a_log_loaded_before_its_run_is_priced_once_the_run_arrives(self):
        db = self.two_logs()
        self.assertEqual(self.intents(db), {1000: 22, 2000: 0})
        before = self.stamps(db)
        self.build([dict(run_one(), ts=1000, asc=0), dict(run_two(), ts=2000, asc=9)])
        self.assertEqual(self.intents(db), {1000: 22, 2000: 26})
        after = self.stamps(db)
        self.assertEqual(after[1000], before[1000])  # only the log whose run changed
        self.assertNotEqual(after[2000], before[2000])

    def test_changed_move_tables_rebuild_the_stored_rows(self):
        import duckdb
        db = self.two_logs()
        con = duckdb.connect(str(db))
        con.execute("UPDATE tel_turns SET intent = 999")
        con.close()
        before = self.stamps(db)
        changed = {**run_db.intent_tables(), "dread": {"X": ([(1, 1)], 1.0)}}
        with unittest.mock.patch.object(run_db, "_INTENT", changed):
            self.build([dict(run_one(), ts=1000, asc=0)])
        self.assertEqual(self.intents(db), {1000: 22, 2000: 0})
        self.assertTrue(all(self.stamps(db)[ts] != before[ts] for ts in before))

    def test_the_build_fails_when_every_intent_is_zero(self):
        self.log(1000, "INCREASING_INTENSITY_MOVE")  # in the table, deals no damage: coverage is fine, intent all 0
        with self.assertRaises(SystemExit) as caught:
            self.build([dict(run_one(), ts=1000, asc=0)])
        self.assertIn("every tel_turns.intent", str(caught.exception))

    def test_the_build_fails_when_the_table_knows_too_few_moves(self):
        self.log(1000, "EBB_MOVE")
        self.log(2000, "NO_SUCH_MOVE")
        self.log(3000, "NO_SUCH_MOVE")
        with unittest.mock.patch.object(run_db, "MIN_TURNS_FOR_COVERAGE", 2):
            with self.assertRaises(SystemExit) as caught:
                self.build([dict(run_one(), ts=1000, asc=0), dict(run_two(), ts=2000, asc=0),
                            dict(run_two(), ts=3000, asc=0, seed="S3")])
        self.assertIn("move table", str(caught.exception))

    def test_unknown_moves_and_known_zero_damage_moves_are_counted_apart(self):
        moves = run_db.CountingMoves({("E", "HIT"): ([(5, 1)], 1), ("E", "BUFF"): ([], 1)})
        for key in (("E", "HIT"), ("E", "BUFF"), ("E", "NOPE"), "NOPE", ""):
            moves.get(key, ((), 0))
        self.assertEqual(dict(moves.counts), {"known": 1, "known_zero": 1, "unknown": 1, "no_move": 1})


class ColumnHealth(unittest.TestCase):
    """A column that is 100% zero / NULL / empty in a table of 100+ rows fails the build unless listed with a reason."""

    def con(self, rows=150):
        import duckdb
        con = duckdb.connect()
        con.execute("CREATE TABLE t (id INTEGER, dead INTEGER, blank VARCHAR, alive INTEGER, flag BOOLEAN)")
        con.execute(f"INSERT INTO t SELECT i, 0, '', i % 3, false FROM range({rows}) r(i)")
        return con

    def allow(self, entries):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        path = Path(d.name) / "allow.json"
        path.write_text(json.dumps(entries))
        return path

    def test_an_all_zero_column_fails(self):
        with self.assertRaises(SystemExit) as caught:
            run_db.check_column_health(self.con(), self.allow({}))
        self.assertIn("t.dead", str(caught.exception))
        self.assertIn("t.blank", str(caught.exception))
        self.assertNotIn("t.alive", str(caught.exception))

    def test_an_allowlisted_column_passes(self):
        got = run_db.check_column_health(self.con(), self.allow({"t.dead": "always 0 by design", "t.blank": "unused"}))
        self.assertEqual(sorted(got), ["t.blank", "t.dead"])

    def test_the_dead_list_matches_a_column_by_column_count(self):
        con = self.con()
        con.execute("CREATE TABLE empty (a INTEGER, b VARCHAR)")
        con.execute("CREATE TABLE flags (f BOOLEAN)")
        con.execute("CREATE TABLE meta (key VARCHAR, value VARCHAR)")
        con.execute("CREATE TABLE u (d DECIMAL(6,2), x DOUBLE, big BIGINT, s VARCHAR, ts TIMESTAMP)")
        con.execute("INSERT INTO u VALUES (0, 0, NULL, '0', NULL), (NULL, 1.5, 0, '', NULL)")
        con.execute("CREATE VIEW v AS SELECT dead FROM t")
        want = []
        for t in ("empty", "t", "u"):  # every base table but meta that has a numeric or text column
            for c, ty, *_ in con.execute(f"DESCRIBE {t}").fetchall():
                if ty in ("BOOLEAN", "TIMESTAMP"):
                    continue
                blank = "''" if ty == "VARCHAR" else "0"
                if not con.execute(f"SELECT count(*) FROM {t} WHERE {c} IS NOT NULL AND {c} <> {blank}").fetchone()[0]:
                    want.append(f"{t}.{c}")
        self.assertEqual(run_db.dead_columns(con, 0), want)
        self.assertIn("u.big", want)

    def test_an_entry_for_a_view_or_a_gone_column_is_reported_stale(self):
        con = self.con()
        con.execute("CREATE VIEW v AS SELECT * FROM t")
        allow = self.allow({"t.dead": "x", "t.blank": "x", "t.alive": "x", "v.alive": "x", "nope.col": "x"})
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            run_db.check_column_health(con, allow)
        self.assertTrue(err.getvalue().strip().endswith("(remove them): t.alive, v.alive"), err.getvalue())

    def test_a_small_table_is_not_checked(self):
        self.assertEqual(run_db.check_column_health(self.con(rows=99), self.allow({})), [])

    def test_an_entry_needs_a_reason(self):
        with self.assertRaises(SystemExit):
            run_db.check_column_health(self.con(), self.allow({"t.dead": ""}))

    def dated(self, with_runs, day="2026-12-12"):
        con = self.con()
        con.execute("CREATE TABLE runs (run_id VARCHAR, started TIMESTAMP)")
        con.execute("INSERT INTO runs VALUES ('old', '2026-12-10 08:00:00'), ('same day', '2026-12-12 23:00:00')")
        if with_runs:
            con.execute("INSERT INTO runs VALUES ('new', '2026-12-13 00:30:00')")
        entry = {"reason": "filled from the ingest on", "until_ingested_after": day}
        return con, self.allow({"t.dead": entry, "t.blank": "unused"})

    def test_a_dated_entry_exempts_the_column_while_no_run_is_newer(self):
        con, allow = self.dated(with_runs=False)
        self.assertIn("t.dead", run_db.check_column_health(con, allow))

    def test_a_dated_entry_fails_once_a_newer_run_is_still_blank(self):
        con, allow = self.dated(with_runs=True)
        with self.assertRaises(SystemExit) as caught:
            run_db.check_column_health(con, allow)
        self.assertIn("t.dead", str(caught.exception))
        self.assertNotIn("t.blank", str(caught.exception))

    def test_a_dated_entry_needs_a_reason_and_a_real_date(self):
        for bad in ({"reason": "", "until_ingested_after": "2026-12-12"}, {"reason": "x", "until_ingested_after": "soon"}):
            with self.assertRaises(SystemExit):
                run_db.check_column_health(self.con(), self.allow({"t.dead": bad}))

    def test_the_shipped_allowlist_has_a_reason_for_every_entry(self):
        for k, why in json.loads(run_db.COLUMN_ALLOWLIST.read_text(encoding="utf-8")).items():
            why = why.get("reason") if isinstance(why, dict) else why
            self.assertTrue(isinstance(why, str) and why.strip(), k)
        self.assertNotIn("tel_turns.intent", json.loads(run_db.COLUMN_ALLOWLIST.read_text(encoding="utf-8")))

    def test_rest_choices_keep_their_act(self):
        rows = run_db.parse_run("p", dict(run_one(), restChoices={"1": {"SMITH": 2}, "2": {"HEAL": 1}}))["rest_choices"]
        self.assertEqual(sorted((r[1], r[2], r[3]) for r in rows), [(1, "SMITH", 2), (2, "HEAL", 1)])


# ---------------------------------------------------------------- run ratings against the site
JS = Path(__file__).resolve().parent.parent / "js" / "run-detail.js"
HARNESS = r"""
const fs = require("fs");
const src = fs.readFileSync(process.argv[2], "utf8").split("\n").filter(l => !/^\s*\/\//.test(l)).join("\n");
function grab(name) {
  let i = src.search(new RegExp(`^(async )?function ${name}\\(|^const ${name} =`, "m"));
  if (i < 0) throw new Error("missing " + name);
  let depth = 0, j = i, seenBody = false, isFn = src.startsWith("function", i);
  for (; j < src.length; j++) {
    const c = src[j];
    if ("({[".includes(c)) { depth++; if (c === "{") seenBody = true; }
    else if (")}]".includes(c)) { depth--; if (isFn && seenBody && depth === 0) { j++; break; } }
    else if (c === ";" && !isFn && depth === 0) { j++; break; }
  }
  return src.slice(i, j);
}
const names = ["KEEP_ACT_MIN", "KEEP_OP_ACTS", "KEEP_WORDS", "keepTier", "keepTaken", "keepWinners", "keepFight",
  "furCoatPickupFloor", "furCoatFight", "CUT_SCALE", "atCut", "keepMark", "keepVerdict", "keepActCut", "measuredStrengthByNode",
  "keepEndingFight", "actReadings", "runReading"];
const input = JSON.parse(fs.readFileSync(0, "utf8"));
const code = `
const DATA = { fightDemand: input.demand, measuredRuns: input.measuredRuns };
const keepIconKey = () => "x", KEEP_RESOURCE_LINES = {}, resourceRate = () => null;
${names.map(grab).join("\n")}
return input.runs.map(run => {
  if (run.mode === "dread") return null;
  const r = runReading(actReadings(run, run.timeline || [], null));
  return !r ? null : r.op ? "OP" : KEEP_WORDS[r.verdict];
});`;
console.log(JSON.stringify(new Function("input", code)(input)));
"""


def rating_demand():
    line = {"turns": 4.0, "taken": 5.0}
    enc = {f"ENCOUNTER.F{k}": {"count": 2, "tiers": [dict(line, coop={"turns": 5.0, "taken": 6.0}), dict(line)]}
           for k in range(9)}
    cut = {"guard": [0.8, 1.3], "pace": [0.9, 1.1]}
    return {"encounters": enc, "cuts": {"acts": [cut, cut, dict(cut, guard=[0.7, 1.5])], "run": cut}}


def rating_run(ts, turns, dmg, **extra):
    """Three acts of three fights; `turns` / `dmg` give each act's fight (turns, damage) as lists of 3."""
    tl, floor = [node(0, "ancient", "EVENT.NEOW")], 1
    for act in (1, 2, 3):
        for k in range(3):
            t, d = turns[act - 1], dmg[act - 1]
            tl.append(node(floor, "monster", f"ENCOUNTER.F{(act - 1) * 3 + k}", act=act, turns=t, dmg=d, healed=0))
            floor += 1
    return dict(run_one(), ts=ts, timeline=tl, fights=[], won=extra.pop("won", True), **extra)


class ExactlyOnACut(unittest.TestCase):
    """Floats leave a guard or pace one step off the cut it sits exactly on; neither side of it counts."""

    CUT = {"guard": [0.764, 3.4], "pace": [0.874, 1.196]}
    OVER = (0.1 + 0.2 + 2.1) + 1        # 3.4000000000000004
    UNDER = 147.98          # (this + 1) / 195 is a step under 0.764
    PACE = 23.92 / 20                   # a step over 1.196

    def test_guard_on_either_cut_is_mid(self):
        for guard in (self.OVER, (self.UNDER + 1) / 195):
            self.assertNotIn(guard, self.CUT["guard"])
            self.assertEqual(run_db.keep_mark(guard, self.CUT["guard"]), "meeting")
            self.assertEqual(run_db.keep_verdict(1.0, guard, self.CUT), "meeting")

    def test_pace_on_the_fast_cut_does_not_lift_a_mid(self):
        self.assertGreater(self.PACE, 1.196)
        self.assertEqual(run_db.keep_verdict(self.PACE, 1.5, self.CUT), "meeting")


class RatingsMatchTheSite(unittest.TestCase):
    @unittest.skipUnless(shutil.which("node"), "node is needed to run the site's own rating code")
    def test_every_rating_matches_the_sites_functions(self):
        import duckdb
        demand = rating_demand()
        runs, ts = [], 1
        for turns in ([4, 4, 4], [2, 2, 2], [8, 8, 8], [3, 4, 2]):
            for dmg in ([5, 5, 5], [0, 0, 0], [30, 30, 30], [0, 2, 3], [0, 40, 1], [5, 30, 0]):
                runs.append(rating_run(ts, turns, dmg, asc=ts % 12))
                ts += 1
        runs.append(rating_run(ts, [4, 4, 4], [30, 30, 30], won=False))  # a loss with HP left on its last floor
        runs.append(rating_run(ts + 1, [4, 4, 4], [0, 0, 0], mp=True))  # party line
        runs.append(rating_run(ts + 2, [4, 4, 4], [0, 0, 0], mode="dread"))
        coat = rating_run(ts + 3, [1, 1, 1], [0, 0, 0])
        coat["timeline"][1]["relicPicked"] = "RELIC.FUR_COAT"
        coat["measured"] = [{"floor": f + 1, "removed": 1} for f in range(1, 10)]  # one-turn fights Fur Coat marked
        runs.append(coat)
        runs.append(rating_run(ts + 4, [1, 1, 1], [0, 0, 0]))  # the same fights with no Fur Coat: rated
        # Lost runs with fast fights and one 40-turn last fight: Mid if it was won, OP if the player died in it
        # (its turns are waived).
        ends = [({}, {}, "OP"), ({"cardsSkipped": [S]}, {}, "Mid"), ({"relicsForSale": ["RELIC.X"]}, {}, "Mid"),
                ({"goldGained": 15}, {"end": {"abandoned": True}}, "Mid"),
                ({"goldGained": 15}, {"end": {"abandoned": False}}, "OP"),
                ({"goldGained": 12}, {"end": {"abandoned": True}, "finalRelics": [{"id": "RELIC.MAW_BANK"}]}, "OP"),
                ({"goldGained": 12}, {"end": {"abandoned": True}}, "Mid")]
        lost_from = ts + 5
        for k, (floor, extra, _) in enumerate(ends):
            r = rating_run(lost_from + k, [2, 2, 2], [5, 5, 5], won=False, asc=0, **extra)
            r["timeline"].append(node(10, "monster", "ENCOUNTER.F6", act=3, turns=40, dmg=5, healed=0,
                                      **{"hpAfter": 0, **floor}))
            runs.append(r)
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            (tmp / "cards.json").write_text(json.dumps({S: {"title": "Strike"}}))
            write_month(tmp, "alice", "2026-01", [dict(r) for r in runs])
            (tmp / "demand.json").write_text(json.dumps(demand))
            db = tmp / "out" / "runs.duckdb"
            # synthetic runs fill only the timeline columns the rating reads: the real-data column check is not under test
            with unittest.mock.patch.object(run_db, "check_column_health"):
                run_db.build(args_for(tmp, db, demand=str(tmp / "demand.json"), measured="none"))
            con = duckdb.connect(str(db), read_only=True)
            got = dict(con.execute("SELECT ts, rating FROM runs").fetchall())
            con.close()
            site_runs = [{"asc": r.get("asc"), "mp": r.get("mp", False), "won": r["won"], "ts": r["ts"],
                          "mode": r.get("mode"), "timeline": r["timeline"], "measured": r.get("measured"),
                          "end": r.get("end"), "finalRelics": r.get("finalRelics")} for r in runs]
            harness = tmp / "harness.js"
            harness.write_text(HARNESS)
            out = subprocess.run(["node", str(harness), str(JS)], input=json.dumps({"demand": demand, "runs": site_runs,
                                 "measuredRuns": {}}), capture_output=True, text=True, timeout=120)
            self.assertEqual(out.returncode, 0, out.stderr)
            site = json.loads(out.stdout)
        want = {r["ts"]: w for r, w in zip(runs, site)}
        self.assertEqual(got, want)
        self.assertEqual([want[lost_from + k] for k in range(len(ends))], [word for _, _, word in ends])
        self.assertEqual({"OP", "Hype", "Mid", "Rough", None} - set(want.values()), set())  # the sample spans every rating

    def test_missing_fight_demand_leaves_ratings_null_and_says_so(self):
        import duckdb
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            (tmp / "cards.json").write_text(json.dumps({S: {"title": "Strike"}}))
            write_month(tmp, "alice", "2026-01", [run_one()])
            db = tmp / "out" / "runs.duckdb"
            run_db.build(args_for(tmp, db, demand=str(tmp / "none-here.json")))
            self.assertIn("ratings skipped", meta_of(db)["ratings"])


class CachedDefs(unittest.TestCase):
    def test_a_cached_load_equals_a_real_one(self):
        import duckdb
        got = []
        for load in (_REAL_LOAD_DEFS, cached_load_defs):
            con = duckdb.connect()
            load(con, run_db.gdr.Resolver(run_db.GAME_ROOT))
            got.append({t: (con.execute(f"DESCRIBE {t}").fetchall(),
                            con.execute(f"SELECT * FROM {t} ORDER BY ALL").fetchall()) for t in _DEF_TABLES})
            con.close()
        self.assertTrue(all(rows for _, rows in got[0].values()))
        self.assertEqual(got[1], got[0])


class PoolSize(unittest.TestCase):
    def test_run_db_processes_sets_the_pool_size_and_unset_or_empty_leaves_the_default(self):
        with unittest.mock.patch.dict("os.environ", {"RUN_DB_PROCESSES": "3"}):
            self.assertEqual(run_db.pool_processes(), 3)
        with unittest.mock.patch.dict("os.environ", {"RUN_DB_PROCESSES": ""}):
            self.assertIsNone(run_db.pool_processes())
            del os.environ["RUN_DB_PROCESSES"]
            self.assertIsNone(run_db.pool_processes())

    def test_a_real_pool_builds_the_same_tables_as_parsing_in_process(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            (tmp / "cards.json").write_text(json.dumps({S: {"title": "Strike", "type": "Attack", "rarity": "Basic"}}))
            write_month(tmp, "alice", "2026-01", [run_one()])
            write_month(tmp, "bob", "2026-01", [run_two()])
            # one raw telemetry log, so the log-parsing pool runs too
            sys.path.insert(0, str(Path(__file__).resolve().parent / "power_curve"))
            import test_derive_telemetry as tdt
            log = tdt.fight(hp1=71)
            log[0]["a"]["enc"] = "ENCOUNTER.AEONGLASS_BOSS"  # a boss in the move table, for the intent guard
            state = tdt.snap("turn0", [], enemies=(("first", 10, 10),))
            state["creatures"][1]["move"] = "EBB_MOVE"
            log.insert(next(i for i, e in enumerate(log) if e["k"] == "turn0") + 1, tdt.ev(9.5, "snap", **state))
            logs = tmp / "tel"
            (logs / "76561198000000001").mkdir(parents=True)
            with gzip.open(logs / "76561198000000001" / "1000.json.gz", "wt", encoding="utf-8") as fh:
                json.dump({"v": 3, "log": log, "truncated": False}, fh)
            alone, pooled = tmp / "out" / "alone.duckdb", tmp / "out" / "pooled.duckdb"
            run_db.build(args_for(tmp, alone, telemetry_logs=str(logs)))
            real = run_db.multiprocessing.Pool
            with unittest.mock.patch.dict("os.environ", {"RUN_DB_PROCESSES": "2"}), \
                    unittest.mock.patch.object(run_db.multiprocessing, "Pool", wraps=real) as pool:
                run_db.build(args_for(tmp, pooled, telemetry_logs=str(logs)))
            self.assertEqual(pool.call_args_list, [unittest.mock.call(2)] * 2)  # run files, then telemetry logs
            self.assertEqual(len(dump(pooled)["tel_runs"]), 1)
            self.assertEqual(dump(pooled), dump(alone))


class BetaBuilds(unittest.TestCase):
    """Runs on a beta build (tools/game_builds_policy.json) are marked (information only) and count as solo_standard like any other."""

    def row(self, **extra):
        out = run_db.parse_run("alice", dict(run_one(), **extra))["runs"][0]
        cols = [c.split()[0] for c in " ".join(run_db.SCHEMA["runs"].split()).split(", ")]
        return dict(zip(cols, out))

    def test_a_beta_build_is_marked_and_still_solo_standard(self):
        with unittest.mock.patch.object(run_db, "_beta_builds", return_value=frozenset({"v0.115.0"})):
            beta, normal = self.row(build="v0.115.0"), self.row(build="v0.114.0")
        self.assertEqual((beta["beta"], beta["solo_standard"]), (True, True))
        self.assertEqual((normal["beta"], normal["solo_standard"]), (False, True))

    def test_the_installed_game_version_is_kept_apart_from_the_build(self):
        row = self.row(build="v0.114.0", installedGameVersion="v0.115.0")
        self.assertEqual((row["build"], row["installed_game_version"]), ("v0.114.0", "v0.115.0"))

    def test_the_installed_game_version_falls_back_to_the_runs_own_build(self):
        row = self.row(build="v0.114.0")
        self.assertEqual(row["installed_game_version"], "v0.114.0")


if __name__ == "__main__":
    unittest.main()
