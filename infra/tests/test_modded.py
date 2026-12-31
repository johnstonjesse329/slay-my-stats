"""Runs naming content the game does not have (infra/lambda/ingest/modded.py): planted made-up IDs of
every kind, wherever a run file names one, through both upload paths, under both MODDED_POLICY values,
and through the daily data check's rule. The tables are made up, so no game data is needed.

    infra\\.venv\\Scripts\\python.exe -m unittest infra/tests/test_modded.py
"""
import ast
import contextlib
import copy
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(REPO), str(REPO / "infra" / "lambda" / "ingest"), str(REPO / "tools"), str(REPO / "tools" / "power_curve")]

import benchmark  # noqa: E402
import handler  # noqa: E402
import health  # noqa: E402
import modded  # noqa: E402
import run  # noqa: E402
from number_checks import base, site_files  # noqa: E402
from test_ingest import NOW, PAL_ID, STEAM_ID, Uploads, body_of, minimal_run, named  # noqa: E402

RUN_IDS = modded.run_ids  # the real loader, before Tables replaces it
T = 1700000001
SHOP_BUILD = "v0.99.1"


def card(i):
    return {"id": i}


def node(seat_stats, encounter="ENCOUNTER.REAL", monster="MONSTER.REAL", kind="monster"):
    return {"map_point_type": kind, "rooms": [{"model_id": encounter, "monster_ids": [monster], "turns_taken": 3,
                                               "room_type": kind}],
            "player_stats": seat_stats}


def stats(player_id, **extra):
    out = {"player_id": player_id, "current_hp": 70, "max_hp": 80, "damage_taken": 1, "hp_healed": 0,
           "gold_gained": 0, "gold_spent": 0, "current_gold": 99,
           "card_choices": [{"card": card("CARD.REAL"), "was_picked": True}],
           "cards_gained": [card("CARD.REAL")], "cards_removed": [card("CARD.REAL")],
           "relic_choices": [{"choice": "RELIC.REAL", "was_picked": False}],
           "ancient_choice": [{"TextKey": "REAL", "was_chosen": False}],
           "potion_choices": [{"choice": "POTION.REAL", "was_picked": True}], "potion_used": ["POTION.REAL"]}
    out.update(extra)
    return out


def clean_run(start=T):
    """A two-player run naming only real content, in every place a mistake is planted."""
    def player(pid, char):
        return {"id": pid, "character": char, "relics": [{"id": "RELIC.REAL"}], "potions": [{"id": "POTION.REAL"}],
                "deck": [{"id": "CARD.REAL", "enchantment": {"id": "ENCHANTMENT.REAL"},
                          "affliction": "AFFLICTION.REAL"}]}
    return minimal_run(start, players=[player(STEAM_ID, "CHARACTER.IRONCLAD"), player(PAL_ID, "CHARACTER.SILENT")],
                       modifiers=[{"id": "MODIFIER.REAL"}], acts=["ACT.REAL"],
                       map_point_history=[[node([stats(STEAM_ID), stats(PAL_ID)]),
                                           node([stats(STEAM_ID), stats(PAL_ID)], kind="monster"),
                                           node([stats(STEAM_ID), stats(PAL_ID)], kind="monster")]])


EXTRA = frozenset(modded.ids_of(clean_run())) | {"EVENT.REAL"}
KNOWN = EXTRA | {"BUILD." + SHOP_BUILD}

# name -> (where to plant, the made-up ID, whether unknown_ids (the existing check) already holds it)
MADE = "_MADE_UP"
PLANTS = {
    "character": (lambda d, i: d["players"][0].__setitem__("character", i), "CHARACTER", True),
    "partner character": (lambda d, i: d["players"][1].__setitem__("character", i), "CHARACTER", True),
    "deck": (lambda d, i: d["players"][0]["deck"].append(card(i)), "CARD", True),
    "partner deck": (lambda d, i: d["players"][1]["deck"].append(card(i)), "CARD", True),
    "relic": (lambda d, i: d["players"][0]["relics"].append({"id": i}), "RELIC", True),
    "event": (lambda d, i: d["map_point_history"][0][1]["rooms"].append({"model_id": i}), "EVENT", True),
    "offered only": (lambda d, i: d["map_point_history"][0][0]["player_stats"][0]["card_choices"].append(
        {"card": card(i), "was_picked": False}), "CARD", False),
    "partner offered": (lambda d, i: d["map_point_history"][0][0]["player_stats"][1]["card_choices"].append(
        {"card": card(i), "was_picked": False}), "CARD", False),
    "removed": (lambda d, i: d["map_point_history"][0][1]["player_stats"][0]["cards_removed"].append(card(i)),
                "CARD", False),
    "relic offered": (lambda d, i: d["map_point_history"][0][0]["player_stats"][0]["relic_choices"].append(
        {"choice": i, "was_picked": False}), "RELIC", False),
    "ancient offer": (lambda d, i: d["map_point_history"][0][0]["player_stats"][0]["ancient_choice"].append(
        {"TextKey": i.split(".", 1)[1], "was_chosen": False}), "RELIC", False),
    "modifier": (lambda d, i: d["modifiers"].append({"id": i}), "MODIFIER", False),
    "act": (lambda d, i: d["acts"].append(i), "ACT", False),
    "potion": (lambda d, i: d["map_point_history"][0][0]["player_stats"][0]["potion_choices"].append(
        {"choice": i, "was_picked": False}), "POTION", False),
    "partner potion": (lambda d, i: d["players"][1]["potions"].append({"id": i}), "POTION", False),
    "enchantment": (lambda d, i: d["players"][0]["deck"][0]["enchantment"].__setitem__("id", i), "ENCHANTMENT", False),
    "affliction": (lambda d, i: d["players"][0]["deck"][0].__setitem__("affliction", i), "AFFLICTION", False),
    "encounter": (lambda d, i: d["map_point_history"][0][0]["rooms"][0].__setitem__("model_id", i),
                  "ENCOUNTER", False),
    "killed by": (lambda d, i: d.__setitem__("killed_by_encounter", i), "ENCOUNTER", False),
    "monster": (lambda d, i: d["map_point_history"][0][0]["rooms"][0]["monster_ids"].append(i), "MONSTER", False),
}


def planted(name, start=T, **extra):
    plant, kind, old = PLANTS[name]
    d = copy.deepcopy(clean_run(start))
    plant(d, kind + "." + MADE.strip("_"))
    d.update(extra)
    return d, kind + "." + MADE.strip("_"), old


class Tables:
    """Both tables made up."""
    def setUp(self):
        super().setUp()
        for target, attr, value in ((handler, "known_ids", KNOWN), (modded, "run_ids", EXTRA)):
            patch = mock.patch.object(target, attr, return_value=value)
            patch.start()
            self.addCleanup(patch.stop)
        quiet = contextlib.redirect_stdout(io.StringIO())
        quiet.__enter__()
        self.addCleanup(quiet.__exit__, None, None, None)


class Reader(Tables, unittest.TestCase):
    def test_every_kind_and_place_is_read(self):
        self.assertEqual(modded.offgame_ids(clean_run()), [])
        self.assertEqual({i.split(".")[0] for _, i, _ in (planted(n) for n in PLANTS)}, set(modded.KINDS))
        for name in PLANTS:
            d, made, _ = planted(name)
            self.assertEqual(modded.offgame_ids(d), [made], name)

    def test_placeholders_unrelated_strings_and_the_mods_own_report_are_not_caught(self):
        d = clean_run()
        d["acts"] += ["ACT.DEPRECATED_ACT", "NONE.NONE"]
        d["killed_by_event"] = "EVENT.NONE"
        d["players"][0]["deck"].append(card("CARD.DEPRECATED_CARD"))
        d["seed"] = "XACT.MADE_UP"
        d["note"] = "picked CARD.MADE_UP today"
        d["other"] = "POWER.MADE_UP"
        d["slay_my_stats_mod"] = {"mods": [{"id": "CARD.MADE_UP"}]}
        d["slay_my_stats_log"] = ["CARD.MADE_UP"]
        d["players"][0]["slay_my_stats_extra"] = "RELIC.MADE_UP"
        self.assertEqual(modded.offgame_ids(d), [])

    def test_a_mod_id_in_its_own_spelling_is_caught_and_stored_safely(self):
        d = clean_run()
        d["acts"] += ["ACT.SOME-MOD_ACT", "ACT.有"]
        self.assertEqual(modded.offgame_ids(d), ["ACT.SOME-MOD_ACT", "ACT.UNSAFE"])
        self.assertTrue(all(handler.check_safe(i) for i in modded.offgame_ids(d)))

    def test_the_games_own_non_relic_ancient_options_are_not_relics(self):
        options = [("ascension", "BLITZ.NEOW.title", "BLITZ"),
                   ("modifiers", "DRAFT.title", "DRAFT"),
                   ("modifiers", "SEALED_DECK.neow_title", "SEALED_DECK"),
                   ("ancients", "OROBAS.pages.INITIAL.options.OPTION_POOL_3_LOCKED.title", "OPTION_POOL_3_LOCKED"),
                   ("ancients", "PAEL.pages.INITIAL.options.REAL.title", "REAL"),
                   ("relics", "REAL.title", "REAL"),
                   ("relics", "REAL.IRONCLAD.title", "IRONCLAD")]
        for seat in (0, 1):
            d = clean_run()
            d["map_point_history"][0][0]["player_stats"][seat]["ancient_choice"] = [
                {"title": {"table": t, "key": k}, "TextKey": x, "was_chosen": False} for t, k, x in options]
            self.assertEqual(modded.offgame_ids(d), [], seat)
            named = set()
            site_files._named(d, named)
            self.assertEqual({i for i in named if i not in KNOWN}, set(), seat)

    def test_odd_ancient_shapes_on_either_seat_do_not_raise(self):
        for seat in (0, 1):
            d = clean_run()
            d["map_point_history"][0][0]["player_stats"][seat]["ancient_choice"] = [
                {"title": "REAL.title"}, {"title": ["x"], "TextKey": 5}, {"title": {"key": 7}, "TextKey": None},
                {"title": {"table": [], "key": None}, "TextKey": ["x"]}, "REAL", None]
            self.assertEqual(modded.offgame_ids(d), [], seat)
            site_files._named(d, set())

    def test_a_missing_run_id_table_flags_nothing_and_says_so(self):
        d, _, _ = planted("potion")
        said = io.StringIO()
        with mock.patch.object(modded, "_run_ids", None), mock.patch.object(modded, "_RUN_IDS", Path("no/such")), \
                mock.patch.dict("os.environ", {"AWS_LAMBDA_FUNCTION_NAME": "x"}), \
                mock.patch.object(modded, "run_ids", RUN_IDS), contextlib.redirect_stdout(said):
            self.assertEqual(modded.offgame_ids(d), [])
        self.assertEqual(health.failure_keys(said.getvalue()), ["run_ids_failed"])

    def test_without_known_ids_the_second_table_is_not_read(self):
        with mock.patch.object(handler, "known_ids", return_value=None), \
                mock.patch.object(modded, "run_ids", side_effect=AssertionError("read")):
            self.assertEqual(modded.classify(clean_run()), (modded.KNOWN, set()))

    def test_no_coverage_is_its_own_outcome(self):
        d, made, _ = planted("potion", build_id="v9.9.9")
        self.assertEqual(modded.classify(d), (modded.NO_COVERAGE, {made}))
        self.assertEqual(modded.offgame_ids(d), [])
        d["slay_my_stats_mod"] = {"mods": [{"id": "x", "affects_gameplay": True}]}
        self.assertEqual(modded.classify(d), (modded.UNKNOWN, {made}))


class Upload(Tables, Uploads, unittest.TestCase):
    def send(self, *runs, mod=False, now=NOW):
        """One upload through process_upload, by the site's key or the mod's."""
        key = handler.raw_key(STEAM_ID, f"u{len(self.store.objects):015d}", now, mod=mod)
        self.store.put(key, body_of(*runs), {}, None)
        return handler.process_upload(key, self.store, now=now, lookup_name=named("Mr. Bean!"))

    def stored(self):
        return self.store.runs() if handler.id_key(STEAM_ID) in self.store.objects else []

    def counted(self):
        return self.stats()["allRuns"] if handler.STATS_KEY in self.store.objects else 0

    def test_every_planted_id_on_both_paths_under_both_settings(self):
        for policy in ("accept", "hold"):
            for mod in (False, True):
                for name in PLANTS:
                    with self.subTest(policy=policy, mod=mod, place=name), \
                            mock.patch.object(handler, "MODDED_POLICY", policy):
                        Uploads.setUp(self)
                        self.check_planted(policy, mod, name)

    def check_planted(self, policy, mod, name):
        bad, made, old = planted(name, T + 1)
        result = self.send(clean_run(T), bad, mod=mod)
        stored = {r["ts"]: r for r in self.stored()}
        if old or policy == "hold":
            self.assertEqual((sorted(stored), result.get("held")), ([T], 1))
            self.assertIn(made, result["heldIds"])
        else:
            self.assertEqual(sorted(stored), [T, T + 1])
            self.assertEqual(stored[T + 1]["offgame"], [made])
            self.assertNotIn("offgame", stored[T])
            self.assertNotIn("held", result)
        self.assertEqual(self.counted(), 1)
        self.assertEqual(self.store.index()[0]["runs"], 1)
        self.assertEqual([s["t"] for s in self.store.json(handler.seeds_key("mrbean"))["runs"]], [T])

    def test_the_flag_is_recomputed_at_every_replay(self):
        bad, made, _ = planted("potion")
        self.send(bad)
        self.assertEqual(self.stored()[0]["offgame"], [made])
        with mock.patch.object(modded, "run_ids", return_value=EXTRA | {made}):  # the game data caught up
            handler.rebuild_profile(self.store, STEAM_ID, now=NOW + 900)
            self.assertNotIn("offgame", self.stored()[0])
        handler.rebuild_profile(self.store, STEAM_ID, now=NOW + 1800)
        self.assertEqual(self.stored()[0]["offgame"], [made])
        self.assertEqual(handler.recount_stats(self.store, 1)["allRuns"], 0)

    def publish_then(self, policy):
        """A run published while the tables allowed it, its ID no longer allowed."""
        bad, made, _ = planted("potion")
        with mock.patch.object(modded, "run_ids", return_value=EXTRA | {made}):
            self.send(bad, clean_run(T + 1))
        self.assertEqual((self.counted(), self.store.index()[0]["runs"]), (2, 2))
        return bad, made

    def test_hold_flags_an_already_published_run_sent_again(self):
        bad, made = self.publish_then("hold")
        with mock.patch.object(handler, "MODDED_POLICY", "hold"):
            result = self.send(bad, now=NOW + 600)
        self.assertEqual(result["held"], 1)
        stored = {r["ts"]: r for r in self.stored()}
        self.assertEqual((stored[T]["offgame"], "offgame" in stored[T + 1]), ([made], False))
        self.assertEqual(self.store.index()[0]["runs"], 1)
        self.assertEqual(self.store.profile()["tally"]["2023-11"]["n"], 1)
        self.assertEqual(handler.recount_stats(self.store, 1)["allRuns"], 1)

    def test_a_hold_rebuild_keeps_and_flags_a_published_run(self):
        _, made = self.publish_then("hold")
        with mock.patch.object(handler, "MODDED_POLICY", "hold"):
            summary = handler.rebuild_profile(self.store, STEAM_ID, now=NOW + 900)
        self.assertEqual((summary["held"], summary["heldKept"], summary["dropped"]), (1, 1, 0))
        stored = {r["ts"]: r for r in self.stored()}
        self.assertEqual((sorted(stored), stored[T]["offgame"]), ([T, T + 1], [made]))
        self.assertEqual(self.store.index()[0]["runs"], 1)


class NightlyFiles(Tables, unittest.TestCase):
    def parse(self, *runs):
        with mock.patch.object(benchmark, "pick_cards", return_value=None):
            return benchmark._parse_upload(f"raw/{STEAM_ID}/20231101T000000Z-xxxxxxxxxxxxxxxx.ndjson.gz", body_of(*runs), 0, {})

    def test_an_offgame_run_has_no_fights_facts_or_streak(self):
        bad, _, _ = planted("potion", T + 1, players=[clean_run()["players"][0]])
        got = self.parse(bad)
        self.assertEqual(got[T + 1], {"fights": [], "streak": None})


class DailyCheck(Tables, unittest.TestCase):
    def setUp(self):
        super().setUp()
        patch = mock.patch.object(site_files, "_real_content", return_value=(KNOWN, EXTRA))
        patch.start()
        self.addCleanup(patch.stop)
        self.rule = next(r for r in site_files.RULES if r.name == "modded_content")

    def judge(self, pub, copies, docs=None):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        player = base.Player("ann", STEAM_ID, "ann", Path(folder.name), pubs={pub["ts"]: pub},
                             copies={pub["ts"]: copies}, docs=docs or ({pub["ts"]: copies[-1]} if copies else {}),
                             seats={pub["ts"]: 0})
        return self.rule.finish(player.data, {"ann": self.rule.partial(player)})

    def test_every_planted_id_fails_from_the_raw_copy_and_from_the_record(self):
        pub = {"ts": T, "floor": 9, "build": SHOP_BUILD}
        self.assertEqual(self.judge(pub, [clean_run()]), (1, [], []))
        for name in PLANTS:
            bad, made, _ = planted(name)
            for record, copies in ((pub, [clean_run(), bad]), ({**pub, "x": [made]}, [])):
                n, found, _ = self.judge(record, copies)
                self.assertEqual((n, [f[1] for f in found]), (1, [made]), name)

    def test_a_later_held_duplicate_did_not_make_the_record(self):
        pub = {"ts": T, "floor": 9, "build": SHOP_BUILD}
        bad, _, _ = planted("deck")
        player_docs = {pub["ts"]: clean_run()}
        self.assertEqual(self.judge(pub, [clean_run(), bad], docs=player_docs), (1, [], []))

    def test_a_record_of_blitz_or_a_locked_option_passes(self):
        pub = {"ts": T, "floor": 9, "build": SHOP_BUILD, "modifiers": [{"id": "MODIFIER.REAL"}],
               "relicsOffered": {"RELIC.BLITZ": [], "RELIC.OROBAS": [], "RELIC.REAL": []}}
        self.assertEqual(self.judge(pub, []), (1, [], []))

    def test_excluded_runs_pass_and_no_coverage_is_counted_apart(self):
        bad, made, _ = planted("potion")
        self.assertEqual(self.judge({"ts": T, "floor": 9, "build": SHOP_BUILD, "offgame": [made]}, [bad]),
                         (0, [], []))
        n, found, unjudged = self.judge({"ts": T, "floor": 9, "build": "v9.9.9"}, [{**bad, "build_id": "v9.9.9"}])
        self.assertEqual((n, found, [u.rows for u in unjudged]), (0, [], [1]))


def calls(name):
    """{(file, function)} of every call of `name` in the code that ships or checks figures."""
    out = set()
    for path in (REPO / "run.py", *(REPO / "infra" / "lambda").rglob("*.py"), *(REPO / "tools").rglob("*.py")):
        if path.name.startswith("test_") or name.encode() not in path.read_bytes():
            continue
        tree = ast.parse(path.read_text(encoding="utf-8-sig"))
        for fn in [n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef)]:
            for n in ast.walk(fn):
                if isinstance(n, ast.Call) and getattr(n.func, "attr", getattr(n.func, "id", None)) == name:
                    out.add((path.relative_to(REPO).as_posix(), fn.name))
    return out


class OneReader(unittest.TestCase):
    """A site figure reads run.run_excluded (a stored run) or checks both reasons (an upload)."""

    def test_only_the_merge_reads_the_assisted_flag_alone(self):
        self.assertEqual(calls("run_is_assisted"), {("run.py", "run_excluded"),
                                                    ("infra/lambda/ingest/handler.py", "merge_runs")})

    def test_every_upload_reader_checks_offgame_content_too(self):
        offgame = {f for f, _ in calls("offgame_ids")}
        self.assertEqual({f for f, _ in calls("is_assisted_upload")} - offgame, set())


if __name__ == "__main__":
    unittest.main()
