"""Per-run analysis uses the run's own build's game data:  python -m unittest tools.test_versioned_game_data

Fixture snapshots (no real game data): v0.200.0 and v0.201.0 (same ids, A changes cost, C removed, JUNKY stops
being a Status), v0.202.0 (beta), v0.150.0 mapped to v0.200.0 by the owner, v0.100.0 unknown.
"""
import gzip
import json
import re
import sys
import tempfile
import unittest
import unittest.mock
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE / "power_curve"))
import game_data_resolver as gdr  # noqa: E402
import run_db  # noqa: E402
import derive_telemetry as dt  # noqa: E402
from test_run_db import write_game_root, node  # noqa: E402

A, B, C, J, R = "CARD.A", "CARD.B", "CARD.C", "CARD.JUNKY", "RELIC.R"


def card(energy=1, rarity="Common", pool="IRONCLAD", desc="x", **kw):
    return {"title": "t", "type": "Attack", "rarity": rarity, "pool": pool, "energy": energy, "desc": desc,
            "vars": {"Damage": 6}, **kw}


V200 = {"cardData": {A: card(1), B: card(2, "Rare"), C: card(1), J: card(0, "Status", "status")},
        "relicData": {R: {"rarity": "Shop", "vars": {}}}, "potionData": {}}
V201 = {"cardData": {A: card(2), B: card(2, "Rare", desc="reworded"), J: card(0, "Common", "IRONCLAD")},
        "relicData": {R: {"rarity": "Event", "vars": {}}}, "potionData": {}}
POLICY = {"beta": ["v0.202.0"], "mappings": {"v0.150.0": "v0.200.0"}}


def root(tmp):
    return write_game_root(Path(tmp) / "gr", {"v0.200.0": V200, "v0.201.0": V201, "v0.202.0": V201}, POLICY)


class PayloadVersion(unittest.TestCase):
    def test_int_float_same(self):
        self.assertEqual(gdr.payload_version({"energy": 4, "vars": {"a": 2}}),
                         gdr.payload_version({"vars": {"a": 2.0}, "energy": 4.0}))

    def test_different_value_differs(self):
        self.assertNotEqual(gdr.payload_version({"energy": 4}), gdr.payload_version({"energy": 5}))

    def test_whitespace_same(self):
        self.assertEqual(gdr.payload_version({"t": "Deal  6\n damage "}), gdr.payload_version({"t": "Deal 6 damage"}))


class Resolver(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.rs = gdr.Resolver(Path(root(self._tmp.name)))

    def tearDown(self):
        self._tmp.cleanup()

    def test_outcomes(self):
        self.assertEqual(self.rs.resolve("v0.200.0", "card", A).outcome, "exact")
        m = self.rs.resolve("v0.150.0", "card", A)
        self.assertEqual((m.outcome, m.resolved_build, m.mapping), ("mapped", "v0.200.0", "v0.150.0 -> v0.200.0"))
        self.assertEqual(self.rs.resolve("v0.100.0", "card", A).outcome, "unknown_build")
        self.assertEqual(self.rs.resolve(None, "card", A).outcome, "unknown_build")
        gone = self.rs.resolve("v0.201.0", "card", C)  # removed card
        self.assertEqual((gone.outcome, gone.record), ("missing_id", None))
        self.assertEqual(self.rs.resolve("v0.202.0", "card", A).outcome, "exact")  # a beta build has its own snapshot

    def test_never_falls_back_to_the_latest(self):
        self.assertIsNone(self.rs.resolve("v0.100.0", "card", A).record)

    def test_version_is_the_payload_hash(self):
        a0, a1 = (self.rs.resolve(b, "card", A) for b in ("v0.200.0", "v0.201.0"))
        self.assertNotEqual(a0.version, a1.version)  # attribute change on the same id
        self.assertEqual(a0.record["energy"], 1)
        self.assertEqual(a1.record["energy"], 2)
        b0, b1 = (self.rs.resolve(b, "card", B) for b in ("v0.200.0", "v0.201.0"))
        self.assertEqual(b0.version, b1.version)  # text-only change: same card version
        self.assertNotEqual(self.rs.resolve("v0.200.0", "relic", R).version, self.rs.resolve("v0.201.0", "relic", R).version)


def run(build, ts, cards=(A, B, C), relic=R):
    tl = [node(0, "ancient", "EVENT.NEOW"), node(1, "monster", "ENCOUNTER.X", cardPicked=A),
          node(2, "shop", "", gold=100, cardsSkipped=[B], relicsForSale=[relic]), node(3, "boss", "ENCOUNTER.B_BOSS")]
    r = {"char": "IRONCLAD", "asc": 9, "won": True, "ts": ts, "mp": False, "mode": "standard", "seed": f"S{ts}",
         "floor": 4, "fights": [], "timeline": tl, "finalDeck": [{"id": c, "upgrade": 0} for c in cards],
         "deckAdded": [1] * len(cards), "cardsLost": [], "finalRelics": [{"id": relic}], "relicsAdded": [1]}
    if build:
        r["build"] = build
    return r


class RunDb(unittest.TestCase):
    # the fixture's unknown builds leave shop_card_prices.rarity NULL on purpose; real data must not (column health)
    @unittest.mock.patch.object(run_db, "check_column_health")
    def test_end_to_end_every_outcome(self, _health):
        import duckdb
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            (tmp / "users" / "alice").mkdir(parents=True)
            runs = [run("v0.200.0", 1), run("v0.201.0", 2), run("v0.202.0", 3), run("v0.150.0", 4),
                    run("v0.100.0", 5), run(None, 6)]
            with gzip.open(tmp / "users" / "alice" / "2026-01.json.gz", "wt", encoding="utf-8") as fh:
                json.dump({"runs": runs}, fh)
            (tmp / "cards.json").write_text(json.dumps(V201["cardData"]))
            db = tmp / "out" / "runs.duckdb"
            run_db.build(type("A", (), {"data": str(tmp), "cards": str(tmp / "cards.json"), "telemetry": "none",
                                        "notes": "none", "db": str(db), "game_root": root(tmp)}))
            con = duckdb.connect(str(db), read_only=True)
            q = lambda sql, *a: con.execute(sql, list(a)).fetchall()
            by_build = {b: o for b, o in q("select build, outcome from data_build where build is not null")}
            self.assertEqual(by_build["v0.200.0"], "exact")
            self.assertEqual(by_build["v0.150.0"], "mapped")
            self.assertEqual(by_build["v0.100.0"], "unknown_build")
            self.assertEqual(q("select outcome from data_build where build is null"), [("unknown_build",)])
            # same id, attribute change: two versions of A, none pooled
            vers = {b: v for b, v in q("select run_build, any_value(card_version) from final_deck_v where card = ? "
                                       "and data_outcome in ('exact', 'mapped') group by 1", A)}
            self.assertEqual(vers["v0.200.0"], vers["v0.150.0"])  # mapped build reads the build it maps to
            self.assertNotEqual(vers["v0.200.0"], vers["v0.201.0"])
            self.assertEqual(vers["v0.201.0"], vers["v0.202.0"])
            # removed card: the observation stays, with its outcome
            self.assertEqual(q("select data_outcome, card_version is null from final_deck_v where card = ? and run_build = 'v0.201.0'", C),
                             [("missing_id", True)])
            # unknown build / no build: rows stay, no version
            self.assertEqual(q("select count(*) from final_deck_v where data_outcome = 'unknown_build' and card_version is null"), [(6,)])
            self.assertEqual(q("select count(*) from final_deck_v")[0][0], 18)
            # coverage view
            cov = {r[0]: r for r in q("select build, observations, resolved, resolved_pct, unknown_build, missing_id from data_coverage")}
            self.assertEqual(cov["v0.200.0"][3], 100.0)
            self.assertEqual(cov["v0.100.0"][3], 0.0)
            self.assertGreater(cov["v0.201.0"][5], 0)  # C is gone
            self.assertLess(cov["v0.201.0"][3], 100.0)
            self.assertEqual(q("select item from data_missing_ids where build = 'v0.201.0' and kind = 'card'"), [(C,)])
            # shop rarity comes from the run's own build: relic R is Shop in v0.200 (priced), Event in v0.201 (not)
            got = {b: r for b, r in q("select r.build, s.rarity from shop_items s join runs r using (run_id) where s.item = ?", R)}
            self.assertEqual(got["v0.200.0"], "Shop")
            self.assertEqual(got["v0.150.0"], "Shop")
            self.assertEqual(got["v0.201.0"], "Event")
            self.assertIsNone(got["v0.100.0"])  # no snapshot: no rarity, no guess
            con.close()


def killing_log():
    sys.path.insert(0, str(HERE / "power_curve"))
    import test_derive_telemetry as t
    return t.killing_fight(extra=[("enter", {"card": J}), ("enter", {"card": A})])


class PerBuildTables(unittest.TestCase):
    """The Lambda bundle's per-build tables: deduped by payload, mappings share their target's, unmatched absent."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(root(self._tmp.name))

    def tearDown(self):
        self._tmp.cleanup()

    def test_measured_cards_per_build(self):
        import build_measured_cards as bmc
        t = bmc.build_per_build(self.root)
        b = t["builds"]
        self.assertEqual(b["v0.150.0"], b["v0.200.0"])          # the approved mapping shares its target's table
        self.assertEqual(b["v0.201.0"], b["v0.202.0"])          # same payload, one stored table
        self.assertNotEqual(b["v0.200.0"], b["v0.201.0"])
        self.assertNotIn("v0.100.0", b)                          # unmatched: no table, unknown_build in the Lambda
        self.assertEqual(t["tables"][b["v0.200.0"]]["junk"], [J])
        self.assertEqual(t["tables"][b["v0.201.0"]]["junk"], [])
        self.assertEqual(t["tables"][b["v0.200.0"]]["costs"][A], 1)
        self.assertEqual(t["tables"][b["v0.201.0"]]["costs"][A], 2)

    def test_pick_cards_per_build(self):
        sys.path.insert(0, str(HERE / "pick_model"))
        import cards as pick
        t = pick.per_build({}, {"block": [], "draw": [], "energy": [], "damage": []}, self.root)
        self.assertEqual(t["builds"]["v0.150.0"], t["builds"]["v0.200.0"])
        self.assertIn(C, t["tables"][t["builds"]["v0.200.0"]])
        self.assertNotIn(C, t["tables"][t["builds"]["v0.201.0"]])
        self.assertNotIn("v0.100.0", t["builds"])

    def test_benchmark_pick_cards_by_build(self):
        sys.path.insert(0, str(HERE.parent / "infra" / "lambda" / "ingest"))
        import benchmark
        benchmark._pick_cards[:] = [{"cards": {"CARD.NOW": [1]}, "builds": {"v1": "k"}, "tables": {"k": {"CARD.THEN": [2]}}}]
        try:
            self.assertEqual(benchmark.pick_cards("v1"), {"CARD.THEN": [2]})
            self.assertEqual(benchmark.pick_cards("v0.5.0"), {})      # unknown_build: never the current table
            self.assertEqual(benchmark.pick_cards(), {"CARD.NOW": [1]})
        finally:
            benchmark._pick_cards[:] = []


class Telemetry(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.rs = gdr.Resolver(Path(root(self._tmp.name)))
        self._old = dt._resolver, dt.JUNK
        dt._resolver = lambda: self.rs
        dt.JUNK = self.rs.junk_ids(None)[0]

    def tearDown(self):
        dt._resolver, dt.JUNK = self._old
        self._tmp.cleanup()

    def junk(self, build):
        d = dt.derive({"v": 3, "log": killing_log()}, {}, build=build)
        return d["fights"][0]["junk"], d["data_outcome"]

    def test_junk_follows_the_runs_build(self):
        self.assertEqual(self.junk("v0.200.0"), (1, "exact"))     # JUNKY is a Status there
        self.assertEqual(self.junk("v0.201.0"), (0, "exact"))     # and an ordinary card here
        self.assertEqual(self.junk("v0.150.0"), (1, "mapped"))
        self.assertEqual(self.junk("v0.202.0"), (0, "exact"))     # beta
        self.assertEqual(self.junk("v0.100.0"), (0, "unknown_build"))  # unknown: JUNKY differs by build, so not counted
        self.assertEqual(self.junk(None), (0, "unknown_build"))


# ---------------------------------------------------------------- guard
# Files under tools/ that mention the top-level card_data.json / relic_data.json, and why that is fine. A per-run
# consumer must not be here for reading them per run: it goes through tools/game_data_resolver.py. A new file that
# mentions them fails this test until it is converted or listed with a reason.
ALLOWED = {
    "bake_card_chrome.py": "art bake over the current top level",
    "bake_finished_cards.py": "art bake over the current top level",
    "build_watch.py": "doc line: says it never writes the top-level data; reads only release_info.json and the snapshots",
    "build_card_versions.py": "patch-note table keyed by the current names",
    "check_published.py": "shop price rarity from the current relics: snapshots start at v0.111.0, so per-run "
                          "rarity would leave older shops unjudged",
    "build_known_ids.py": "known-id table cut from the newest stable data",
    "build_run_ids.py": "run-id table: the union of every version's ids, no meanings",
    "extract_game_ids.py": "names the data files in its docs; reads the game source",
    "test_extract_game_ids.py": "compares the data files' ids with the game source",
    "number_checks/site_files.py": "lists them as the modded_content rule's inputs; ids only, from every version",
    "build_measured_cards.py": "Lambda bundle input: the current data, not per run",
    "deploy.py": "checks the top level equals the newest stable snapshot",
    "check_overflow.py": "UI check of relic names over the current site build data, not per run",
    "derive_shop_prices.py": "discount percentages from the current relics",
    "diff_game_data.py": "diff of two game-data versions",
    "downscale_art.py": "art",
    "export_game_data.py": "game-data export",
    "export_check.py": "copies the ignored data into the worktree of ready's tree tests",
    "extract_card_data.py": "writes the top-level data",
    "extract_power_data.py": "writes the power data from the current data",
    "number_checks/game_data.py": "checks the data files themselves (top level and newest snapshot) against the game "
                                  "source of the same version, no run involved",
    "number_checks/page.py": "the data the aggregate pages draw: the newest stable snapshot, which deploy.py holds "
                             "equal to the top level; page_run swaps in each run's own version",
    "number_checks/registry.py": "lists them in the rules' needs; does not read them",
    "test_number_checks_coverage.py": "test: made-up files under these names in a temp folder",
    "test_number_checks_game_data.py": "test: made-up tables under these names",
    "test_number_checks_page_partners.py": "test: picks a current multiplayer card for made-up runs of no version",
    "test_daily_data_check.py": "test: a made-up input hash under that name",
    "test_number_check.py": "test: a made-up ignored data file under that name in a temp repo",
    "test_carry.py": "test: a made-up data file under that name in a temp folder",
    "find_unknown_ids.py": "checks ingested ids against the current data (unknown ids), not meanings",
    "game_data_resolver.py": "the resolver: its docs name the files it replaces",
    "game_builds.py": "the snapshot / materialise tool itself",
    "import_game_data.py": "game-data import",
    "refresh_game_data.py": "game-data refresh",
    "intent_check.py": "lists them as ignored game data that is not a UI path; does not read them",
    "rebuild_profiles.py": "needs the current data to rebuild profiles (docs / guard message)",
    "run_db.py": "the `cards` reference table = current data (patch-note names, never joined per run); per-run joins use card_defs",
    "worktree_setup.py": "copies the ignored files into a worktree",
    "test_build_card_versions.py": "test", "test_deploy_lock.py": "test", "test_game_builds.py": "test", "test_refresh_game_data.py": "test",
    "test_preview.py": "test",
    "test_synergy.py": "test",
    "test_patch_runs.py": "test: made-up game data files in a temp folder",
    "test_derive_shop_prices.py": "test",
    "test_derive_relic_prices.py": "test: checks relic_prices.json against the current relics' rarity",
    "test_release_run.py": "test",
    "test_daily_tests.py": "test",
    "test_release_inputs.py": "test",
    "test_run_lock.py": "test",
    "test_versioned_game_data.py": "this guard",
    "power_curve/export_strength.py": "doc line",
    "power_curve/test_derive_telemetry.py": "test",
}
# These per-run consumers must never read the top-level files at all (run_db keeps only its reference table).
MUST_NOT_READ = ("power_curve/derive_telemetry.py", "build_mod_pack.py", "power_curve/power_curve.py", "power_curve/archetypes.py")


class Guard(unittest.TestCase):
    def files(self):
        return {p.relative_to(HERE).as_posix(): p for p in HERE.rglob("*.py")
                if "card_data.json" in p.read_text(encoding="utf-8", errors="ignore")
                or "relic_data.json" in p.read_text(encoding="utf-8", errors="ignore")}

    def test_no_unlisted_reader_of_the_top_level_files(self):
        unlisted = sorted(set(self.files()) - set(ALLOWED))
        self.assertEqual(unlisted, [], "per-run consumers must use tools/game_data_resolver.py; list aggregates in ALLOWED")

    def test_per_run_consumers_do_not_read_them(self):
        for f in MUST_NOT_READ:
            text = (HERE / f).read_text(encoding="utf-8")
            self.assertNotRegex(text, r"card_data\.json|relic_data\.json", f)

    def test_run_db_joins_go_through_the_defs(self):
        text = (HERE / "run_db.py").read_text(encoding="utf-8")
        # the only reads of the current-data `cards` table are the two patch-note name lookups
        self.assertEqual(len(re.findall(r"(?i)[ (](?:JOIN|FROM)\s+cards(?![_a-z])", text)), 2)
        self.assertNotRegex(text, r"(?i)[ (]JOIN\s+cards(?![_a-z])")


if __name__ == "__main__":
    unittest.main()
