"""Runs naming content the game does not have (infra/lambda/ingest/modded.py): planted made-up IDs of
every kind, wherever a run file names one, held on both upload paths, released when its ID is added,
and through the daily data check's rule. The tables are made up, so no game data is needed.

    infra\\.venv\\Scripts\\python.exe -m unittest infra/tests/test_modded.py
"""
import contextlib
import copy
import hashlib
import io
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(REPO), str(REPO / "infra" / "lambda" / "ingest"), str(REPO / "tools"), str(REPO / "tools" / "power_curve")]

import deploy  # noqa: E402
import handler  # noqa: E402
import health  # noqa: E402
import modded  # noqa: E402
import rebuild_profiles  # noqa: E402
from number_checks import base, site_files  # noqa: E402
from test_ingest import NOW, PAL_ID, STEAM_ID, Uploads, body_of, minimal_run, named  # noqa: E402

RUN_IDS = modded.run_ids  # the real loader, before Tables replaces it
KNOWN_IDS = handler.known_ids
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

    def test_a_misshapen_run_id_table_is_treated_as_missing(self):
        d, _, _ = planted("potion")
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        table = Path(folder.name) / "run_ids.json"
        many = [f"CARD.N{i}" for i in range(2000)]
        for name, doc in (("null", None), ("a dict", {"ids": {"CARD": many}}), ("a number", 7),
                          ("non-strings", many + [1]), ("unhashable", many + [{}]), ("too small", ["CARD.REAL"])):
            table.write_text(json.dumps(doc), encoding="utf-8")
            said = io.StringIO()
            with self.subTest(name), mock.patch.object(modded, "_run_ids", None), \
                    mock.patch.object(modded, "_RUN_IDS", table), \
                    mock.patch.dict("os.environ", {"AWS_LAMBDA_FUNCTION_NAME": "x"}), \
                    mock.patch.object(modded, "run_ids", RUN_IDS), contextlib.redirect_stdout(said):
                self.assertEqual(modded.offgame_ids(d), [])
                self.assertEqual(health.failure_keys(said.getvalue()), ["run_ids_failed"])
        table.write_text(json.dumps(many), encoding="utf-8")
        with mock.patch.object(modded, "_run_ids", None), mock.patch.object(modded, "_RUN_IDS", table):
            self.assertEqual(RUN_IDS(), frozenset(many))

    def test_a_typed_seed_that_looks_like_an_id_is_not_read(self):
        for seed in ("ACT.3", "CARD.MY_SEED"):
            self.assertEqual(modded.offgame_ids(clean_run() | {"seed": seed}), [], seed)

    def test_the_in_repo_table_knows_the_builds_and_the_digest_leaves_them_out(self):
        """What the rebuild and patch tools decide holds with, without a bundled known_ids.json."""
        import build_known_ids
        d, _, _ = planted("potion", build_id="v9.9.9")
        deck, _, _ = planted("deck", build_id="v9.9.9")
        load = lambda with_builds=False: sorted(KNOWN if with_builds else EXTRA)
        with mock.patch.object(build_known_ids, "load", load), mock.patch.object(handler, "_known", None), \
                mock.patch.object(handler, "_KNOWN_IDS", Path("no/such")), \
                mock.patch.object(handler, "known_ids", KNOWN_IDS):
            self.assertEqual(modded.offgame_ids(d), [])
            self.assertEqual(handler.unknown_ids(deck), set())
            self.assertEqual(handler.table_ids(), EXTRA)
            form = json.dumps(sorted(EXTRA), separators=(",", ":")).encode()
            self.assertEqual(handler.known_ids_digest(), hashlib.sha256(form).hexdigest())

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

    def times(self):
        return sorted(r["ts"] for r in self.stored())

    def counted(self):
        return self.stats()["allRuns"] if handler.STATS_KEY in self.store.objects else 0

    def plan(self, extra):
        with mock.patch.object(modded, "run_ids", return_value=extra):
            return rebuild_profiles.plan_scoped(self.store, {STEAM_ID: "mrbean"}, [STEAM_ID], 1, True, False)

    def release(self, made, now):
        with mock.patch.object(modded, "run_ids", return_value=EXTRA | {made}), \
                mock.patch.object(handler, "known_ids", return_value=KNOWN | {made}):
            handler.rebuild_profile(self.store, STEAM_ID, now=now, lookup_name=named("Mr. Bean!"))

    def test_every_planted_id_is_held_on_both_paths_and_released_when_added(self):
        for mod in (False, True):
            for name in PLANTS:
                with self.subTest(mod=mod, place=name):
                    Uploads.setUp(self)
                    bad, made, old = planted(name, T + 1)
                    result = self.send(clean_run(T), bad, mod=mod)
                    self.assertEqual((self.times(), result.get("held"), self.counted()), ([T], 1, 1))
                    self.assertIn(made, result["heldIds"])
                    self.assertEqual(self.store.index()[0]["runs"], 1)
                    self.assertEqual([s["t"] for s in self.store.json(handler.seeds_key("mrbean"))["runs"]], [T])
                    handler.rebuild_profile(self.store, STEAM_ID, now=NOW + 60)
                    self.assertEqual(self.times(), [T])
                    built = self.store.profile()["built"]
                    self.assertEqual(built.get("offgame"), None if old else [made])
                    self.release(made, NOW + 900)
                    self.assertEqual(self.times(), [T, T + 1])
                    self.assertNotIn("offgame", self.store.profile()["built"])

    def test_an_upload_that_adds_nothing_still_records_what_it_held(self):
        for name in ("potion", "deck"):  # held by the wider check, and by the known-ID one
            for sent in ("alone", "with a duplicate"):
                with self.subTest(place=name, sent=sent):
                    Uploads.setUp(self)
                    bad, made, old = planted(name, T + 1)
                    self.send(clean_run(T))
                    handler.rebuild_profile(self.store, STEAM_ID, now=NOW + 60)  # gives the stamp
                    result = self.send(*([bad] if sent == "alone" else [clean_run(T), bad]), now=NOW + 600)
                    self.assertEqual((result["added"], result["held"]), (0, 1))
                    built = self.store.profile()["built"]
                    self.assertEqual((built["held"], built.get("offgame")), ([made], None if old else [made]))
                    if not old:  # the known-ID check's release by a changed catalog is rebuild_scope's own test
                        self.assertEqual((self.plan(EXTRA), self.plan(EXTRA | {made})), ([], [STEAM_ID]))

    def test_a_player_whose_runs_were_all_held_gets_a_profile_once_the_id_is_added(self):
        bad, made, _ = planted("potion")
        self.send(bad)
        self.assertEqual(self.stored(), [])
        self.release(made, NOW + 900)
        self.assertEqual(self.times(), [T])

    def test_a_published_run_is_kept_until_removed_then_stays_held(self):
        bad, made, _ = planted("potion")
        with mock.patch.object(modded, "run_ids", return_value=EXTRA | {made}):
            self.send(bad, clean_run(T + 1))
        self.assertEqual(self.send(bad, now=NOW + 600)["held"], 1)
        summary = handler.rebuild_profile(self.store, STEAM_ID, now=NOW + 900)
        self.assertEqual((summary["held"], summary["heldKept"], summary["dropped"]), (1, 1, 0))
        self.assertEqual((self.times(), self.counted()), ([T, T + 1], 2))
        # what the one-time patch removes: the month entry and summary, never the raw upload
        doc = self.store.profile()
        month = next(iter(doc["months"]))
        left = [r for r in self.stored() if r["ts"] != T]
        self.store.put(handler.month_key("mrbean", month), handler._pack({"v": 2, "runs": left}), {},
                       self.store.etag(handler.month_key("mrbean", month)))
        self.store.put(handler.blob_key("mrbean"), handler._pack({**doc, "months": {month: [T + 1]},
                       "tally": {month: handler.month_tally(left)}}), {}, self.store.etag(handler.blob_key("mrbean")))
        handler.rebuild_profile(self.store, STEAM_ID, now=NOW + 1200)
        self.send(bad, now=NOW + 1500)
        self.assertEqual(self.times(), [T + 1])
        self.assertEqual(self.store.profile()["built"]["offgame"], [made])
        self.assertEqual(handler.recount_stats(self.store, 1)["allRuns"], 1)

    def test_a_held_run_stays_held_however_it_is_sent_again(self):
        bad, _, _ = planted("potion")
        log = lambda n: {"v": 3, "log": [{"q": q, "f": 0, "t": 1, "k": "turn0", "a": {}} for q in range(1, n + 1)]}
        copies = (("with its log", True, bad | {"telemetry": log(3)}), ("without a log", True, bad),
                  ("a shorter log", True, bad | {"telemetry": log(1)}),
                  ("a longer log", True, bad | {"telemetry": log(6)}), ("the run file", False, bad))
        for at, (name, mod, run_) in enumerate(copies):
            with self.subTest(name):
                self.assertEqual(self.send(run_, mod=mod, now=NOW + 600 * at)["held"], 1)
                self.assertEqual((self.stored(), self.counted()), ([], 0))
                handler.rebuild_profile(self.store, STEAM_ID, now=NOW + 600 * at + 300,
                                        lookup_name=named("Mr. Bean!"))
                self.assertEqual((self.stored(), self.counted()), ([], 0))
        # a run published before the check knew better is left exactly as it was by a held copy
        fight = (("fight0", {"enc": "ENCOUNTER.REAL", "hp": 80}), ("turn0", {}),
                 ("hp", {"c": "enemy", "enemy": True, "d": -30}),
                 ("hit", {"by": "P", "t": "enemy", "enemy": True, "unb": 30}), ("fight1", {}))
        fought = {"v": 3, "log": [{"q": q, "f": 0, "t": 1, "k": k, "a": a} for q, (k, a) in enumerate(fight, 1)]}
        with mock.patch.object(modded, "run_ids", return_value=EXTRA | {"POTION.MADE_UP"}):
            self.send(bad | {"telemetry": fought}, mod=True, now=NOW + 7000)
        before = self.stored()
        self.assertEqual(len(before), 1)
        self.assertTrue(before[0].get("measured") and before[0].get("records"))
        self.assertEqual(self.send(bad, now=NOW + 7600)["held"], 1)
        self.assertEqual(self.stored(), before)
        handler.rebuild_profile(self.store, STEAM_ID, now=NOW + 9000, lookup_name=named("Mr. Bean!"))
        self.assertEqual(self.stored(), before)

    def test_a_player_left_with_no_runs_leaves_the_list(self):
        none = handler.run_totals([])
        for drop in (lambda: handler._update_index(self.store, "mrbean", "Mr Bean", 0, NOW, none),
                     lambda: handler._refresh_index(self.store, {"mrbean": (0, none)})):
            handler._update_index(self.store, "mrbean", "Mr Bean", 1, NOW)
            self.assertEqual([p["slug"] for p in handler._read_index(self.store)[0]], ["mrbean"])
            drop()
            self.assertEqual(handler._read_index(self.store)[0], [])

    def test_a_partners_copy_of_the_same_game_is_held_too_and_nothing_links_them(self):
        bad, _, _ = planted("offered only")  # offered to one seat, named in every copy of the game
        self.assertEqual(self.send(bad)["held"], 1)
        key = handler.raw_key(PAL_ID, "p" * 16, NOW)
        self.store.put(key, body_of(bad), {}, None)
        self.assertEqual(handler.process_upload(key, self.store, now=NOW, lookup_name=named("Pal"))["held"], 1)
        self.assertEqual([k for k in self.store.objects if k.startswith(("coop/", "users/")) and
                          ("coop" in k or "2023-11" in k)], [])


class Deploy(unittest.TestCase):
    def folder(self):
        folder = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(folder.cleanup)
        return Path(folder.name)

    def write(self, root, files):
        for name, text in files.items():
            (root / name).parent.mkdir(parents=True, exist_ok=True)
            (root / name).write_text(text, encoding="utf-8")

    def test_a_change_to_the_run_id_table_leaves_the_rebuild_inputs_alone(self):
        root = self.folder()
        constants = "".join(f"{n} = 1\n" for n in ("PICK_SLOTS", "ASC_PICK_VERSION", "ACT_PICK_VERSION", "EVENTS_VERSION",
                            "OFFERS_VERSION", "SINCE_VERSION", "SHOP_VERSION", "DERIVATION_VERSION"))
        self.write(root, {"run.py": "PARSER_VERSION = 1\n", "infra/lambda/ingest/handler.py": constants,
                          "game_ids.json": '["CARD.A"]', "tools/unsettled_ids.json": "[]",
                          "tools/build_run_ids.py": "import json\nfrom pathlib import Path\ndef load():\n"
                          "    root = Path(__file__).parents[1]\n"
                          "    return [json.loads((root / f).read_text()) for f in ('game_ids.json', 'tools/unsettled_ids.json')]\n"})
        with mock.patch.object(deploy, "SRC", root):
            before = deploy.profile_rebuild_inputs()
            (root / "game_ids.json").write_text('["CARD.A", "CARD.B"]', encoding="utf-8")
            game = deploy.profile_rebuild_inputs()
            (root / "tools" / "unsettled_ids.json").write_text('["CARD.C"]', encoding="utf-8")
            unsettled = deploy.profile_rebuild_inputs()
        self.assertEqual(game, before)
        self.assertEqual(unsettled, before)
        # the keys the stored rebuild marker has: one more would read as a change on the next deploy
        self.assertEqual(set(before), {"parser_version", "stats_layout", "derivation", "known_ids_sha256"})

    def test_the_export_borrows_game_ids_the_main_checkout_does_not_ignore(self):
        main = self.folder()
        self.write(main, {"tools/build_run_ids.py": ""})
        for args in (["init", "-q"], ["add", "-A"], ["-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "x"]):
            subprocess.run(["git", *args], cwd=main, check=True, capture_output=True)
        self.write(main, {"game_ids.json": "{}"})
        with mock.patch.object(deploy, "LOCAL", main), mock.patch.object(deploy, "_HERE", main), \
                mock.patch.object(deploy, "check_export_inputs"), mock.patch.object(deploy, "check_top_level"), \
                contextlib.redirect_stdout(io.StringIO()):
            out = deploy.export_commit("HEAD")
        self.assertTrue((out / "game_ids.json").is_file())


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
        self.assertEqual(self.judge({"ts": T, "floor": 9, "build": SHOP_BUILD, "assisted": True}, [bad]),
                         (0, [], []))
        n, found, unjudged = self.judge({"ts": T, "floor": 9, "build": "v9.9.9"}, [{**bad, "build_id": "v9.9.9"}])
        self.assertEqual((n, found, [u.rows for u in unjudged]), (0, [], [1]))


if __name__ == "__main__":
    unittest.main()
