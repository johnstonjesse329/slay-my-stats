r"""Tests for the scoped profile rebuild (tools/rebuild_scope.py, rebuild_profiles.py --scoped).

    infra\.venv\Scripts\python.exe -m unittest infra/tests/test_rebuild_scope.py

Everything runs on an in-memory store; nothing touches AWS.
"""
import contextlib
import io
import json
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(REPO), str(REPO / "infra" / "lambda" / "ingest"), str(REPO / "tools"),
                str(REPO / "infra" / "tests")]

import handler  # noqa: E402
import rebuild_profiles  # noqa: E402
import rebuild_scope  # noqa: E402
import run  # noqa: E402
from test_ingest import NOW, Uploads, body_of, minimal_run  # noqa: E402

A, B, C = "76561198000000001", "76561198000000002", "76561198000000003"
BASE = frozenset({"CHARACTER.IRONCLAD"})
SCOPES = {21: {"label": "mod uploads", "raw_suffix": ".mod.ndjson.gz", "line_contains": "installed_game_version",
                "handler_unchanged": True}}


def with_card(start, card):
    r = minimal_run(start)
    r["players"][0]["deck"] = [{"id": card}]
    return r


class ScopedBase(Uploads, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.saved = handler._known
        handler._known = BASE
        self.addCleanup(lambda: setattr(handler, "_known", self.saved))
        self.n = 0

    def ingest_as(self, steam_id, name, body, mod=False):
        self.n += 1
        now = NOW + 200 * self.n
        auth = self.authorize(now=now, steam_id=steam_id)
        key = auth["fields"]["key"]
        if mod:
            key = key.replace(".ndjson.gz", ".mod.ndjson.gz")
        self.store.put(key, body, {}, None)
        return self.process(key, now=now, name=name)

    def players(self):
        return {sid: handler._unpack(self.store.get(handler.id_key(sid))[0])["slug"]
                for sid in (A, B, C) if self.store.get(handler.id_key(sid))}

    def doc(self, steam_id):
        return self.store.profile(steam_id)

    def set_doc(self, steam_id, **changes):
        key = handler.blob_key(self.store.slug(steam_id))
        got = self.store.get(key)
        doc = handler._unpack(got[0])
        for k, v in changes.items():
            if v is None:
                doc.pop(k, None)
            else:
                doc[k] = v
        self.store.put(key, handler._pack(doc), {}, got[2])

    def ctx(self, **kw):
        base = dict(target_parser=run.PARSER_VERSION, new_hash=handler.known_ids_digest(), new_ids=handler.known_ids(),
                    scopes=SCOPES)
        base.update(kw)
        return rebuild_scope.Context(**base)

    def rebuild_all(self):
        for sid in self.players():
            handler.rebuild_profile(self.store, sid, now=NOW + 99999)

    def plan(self, ctx, dry_run=False):
        with contextlib.redirect_stdout(io.StringIO()) as out:
            todo = rebuild_profiles.plan_scoped(self.store, self.players(), sorted(self.players()), 2, dry_run, True)
        return todo, out.getvalue()


class StampTests(ScopedBase):
    def test_a_rebuild_writes_the_stamp_with_the_held_ids(self):
        self.ingest_as(A, "Aa", body_of(minimal_run(1700000001), with_card(1700000002, "CARD.NEW_ONE")))
        self.rebuild_all()
        doc = self.doc(A)
        self.assertEqual(doc["parser"], run.PARSER_VERSION)
        self.assertEqual(doc["built"], {"known": handler.known_ids_digest(), "held": ["CARD.NEW_ONE"], "capped": False})

    def test_an_upload_keeps_the_stamp_and_adds_what_it_held(self):
        self.ingest_as(A, "Aa", body_of(minimal_run(1700000001)))
        self.rebuild_all()
        self.ingest_as(A, "Aa", body_of(minimal_run(1700000003), with_card(1700000004, "CARD.LATER")))
        self.assertEqual(self.doc(A)["built"]["held"], ["CARD.LATER"])

    def test_the_stamp_is_written_last(self):
        self.ingest_as(A, "Aa", body_of(minimal_run(1700000001)))
        self.rebuild_all()
        self.set_doc(A, parser=20)
        before = self.doc(A)
        with patch.object(handler, "_update_coop", side_effect=RuntimeError("stopped mid-profile")):
            with self.assertRaises(RuntimeError):
                handler.rebuild_profile(self.store, A, now=NOW + 5)
        self.assertEqual(self.doc(A), before)  # no stamp advance
        self.assertEqual(self.doc(A)["parser"], 20)


class ScopeTableTests(unittest.TestCase):
    def test_union_of_every_skipped_step(self):
        x, y = {"label": "x", "handler_unchanged": True}, {"label": "y", "handler_unchanged": True}
        self.assertEqual(rebuild_scope.scopes_between(20, 22, {21: x, 22: y}), [x, y])

    def test_a_scope_without_the_handler_declaration_means_all(self):
        ok = {"label": "x", "handler_unchanged": True}
        for bad in ({"label": "y"}, {"label": "y", "handler_unchanged": False}):
            self.assertIsNone(rebuild_scope.scopes_between(20, 22, {21: ok, 22: bad}))

    def test_a_step_without_an_entry_means_all(self):
        self.assertIsNone(rebuild_scope.scopes_between(19, 21, {21: {"label": "x"}}))
        self.assertIsNone(rebuild_scope.scopes_between(20, 22, {21: {"label": "x"}}))

    def test_nothing_to_do_at_the_target(self):
        self.assertEqual(rebuild_scope.scopes_between(21, 21, {}), [])

    def test_the_declared_table_covers_21(self):
        self.assertIn(21, rebuild_scope.PARSER_SCOPES)
        self.assertIsNone(rebuild_scope.scopes_between(19, 21))  # 20 is undeclared: everyone

    def test_every_parser_step_is_declared(self):
        problems = rebuild_scope.undeclared_steps(run.PARSER_VERSION)
        self.assertEqual(problems, [], "declare a scope or an {'all': reason} for the new parser step in "
                                      "tools/rebuild_scope.py PARSER_SCOPES: " + "; ".join(problems))

    def test_the_declaration_check_catches_gaps(self):
        ok = {"label": "x", "handler_unchanged": True}
        self.assertEqual(rebuild_scope.undeclared_steps(22, {21: ok, 22: {"all": "why"}}), [])
        self.assertEqual(len(rebuild_scope.undeclared_steps(22, {21: ok})), 1)  # missing
        self.assertEqual(len(rebuild_scope.undeclared_steps(22, {21: ok, 22: {"all": " "}})), 1)  # empty reason
        self.assertEqual(len(rebuild_scope.undeclared_steps(22, {21: ok, 22: {"label": "y"}})), 1)  # no handler flag

    def test_an_all_entry_rebuilds_everyone(self):
        table = {21: {"label": "x", "handler_unchanged": True}, 22: {"all": "why"}}
        self.assertIsNone(rebuild_scope.scopes_between(21, 22, table))
        self.assertEqual(rebuild_scope.step_all_reason(22, table), "why")
        self.assertIsNone(rebuild_scope.step_all_reason(21, table))

    def test_additive_catalog_rules(self):
        add = rebuild_scope.catalog_added
        self.assertEqual(add({"A"}, {"A", "B"}), {"B"})
        self.assertIsNone(add({"A", "B"}, {"A"}))
        self.assertIsNone(add(None, {"A"}))
        self.assertEqual(add({"BUILD.v0.2.0"}, {"BUILD.v0.2.0", "BUILD.v0.3.0"}), {"BUILD.v0.3.0"})
        self.assertIsNone(add({"BUILD.v0.2.0"}, {"BUILD.v0.2.0", "BUILD.v0.1.0"}))  # a new oldest build holds more
        self.assertIsNone(add({"CARD.X"}, {"CARD.X", "BUILD.v0.1.0"}))  # a first build starts checking builds
        self.assertIsNone(add({"CARD.X"}, {"CARD.X", "EVENT.Y"}))  # a first event starts checking events


class ParserScopeTests(ScopedBase):
    def setUp(self):
        super().setUp()
        # The mechanism is tested at a fixed step (21), whatever the live PARSER_VERSION/PARSER_SCOPES are.
        for p in (patch.object(run, "PARSER_VERSION", 21),
                  patch.dict(rebuild_scope.PARSER_SCOPES, SCOPES, clear=True)):
            p.start()
            self.addCleanup(p.stop)
        self.ingest_as(A, "Aa", body_of(minimal_run(1700000001)))  # manual upload
        self.ingest_as(B, "Bb", body_of(minimal_run(1700000002)), mod=True)  # mod upload without the key
        self.ingest_as(C, "Cc", body_of(minimal_run(1700000003, installed_game_version="v0.9")), mod=True)
        self.rebuild_all()
        for sid in (A, B, C):
            self.set_doc(sid, parser=20)

    def test_only_profiles_matching_the_scope_are_rebuilt(self):
        todo, out = self.plan(self.ctx())
        self.assertEqual(todo, [C])
        self.assertEqual(self.doc(A)["parser"], run.PARSER_VERSION)  # advanced without re-parsing
        self.assertEqual(self.doc(B)["parser"], run.PARSER_VERSION)
        self.assertEqual(self.doc(C)["parser"], 20)
        self.assertIn("rebuild: 1 of 3 profiles (parser 20->21 scope mod uploads: 1; new IDs: 0; stale/missing stamp: 0)", out)

    def test_a_missing_scope_rebuilds_everyone(self):
        self.set_doc(A, parser=19)
        with patch.dict(rebuild_scope.PARSER_SCOPES, {}, clear=True):
            todo, _ = self.plan(None)
        self.assertEqual(sorted(todo), sorted((A, B, C)))

    def test_a_second_run_rebuilds_nothing_and_writes_nothing(self):
        self.plan(None)
        for sid in (C,):
            handler.rebuild_profile(self.store, sid, now=NOW + 7)
        puts = self.store.puts
        todo, out = self.plan(None)
        self.assertEqual(todo, [])
        self.assertEqual(self.store.puts, puts)
        self.assertIn("rebuild: 0 of 3 profiles", out)

    def test_a_profile_with_no_stamp_is_rebuilt(self):
        self.set_doc(A, built=None)
        todo, out = self.plan(None)
        self.assertIn(A, todo)
        self.assertIn("stale/missing stamp: 1", out)

    def test_a_partial_stamp_is_rebuilt(self):
        self.set_doc(B, built={"known": "x"})
        todo, _ = self.plan(None)
        self.assertIn(B, todo)

    def test_an_upload_during_the_scan_is_never_stamped_over(self):
        real = rebuild_scope.raw_matches

        def scan_then_upload(store, steam_id, found):
            result = real(store, steam_id, found)
            if steam_id == A:  # lands after the summary was read, before the skip is written
                self.ingest_as(A, "Aa", body_of(minimal_run(1700000009)))
            return result

        with patch.object(rebuild_scope, "raw_matches", scan_then_upload):
            todo, _ = self.plan(None)
        self.assertIn(A, todo)
        self.assertEqual(self.doc(A)["parser"], 20)

    def test_a_dry_run_writes_nothing(self):
        puts = self.store.puts
        self.plan(None, dry_run=True)
        self.assertEqual(self.store.puts, puts)


class CatalogTests(ScopedBase):
    def setUp(self):
        super().setUp()
        self.ingest_as(A, "Aa", body_of(minimal_run(1700000001), with_card(1700000002, "CARD.NEW_ONE")))
        self.ingest_as(B, "Bb", body_of(minimal_run(1700000003)))
        self.ingest_as(C, "Cc", body_of(minimal_run(1700000005), with_card(1700000004, "CARD.OTHER")))
        self.rebuild_all()
        self.old_hash, self.old_ids = handler.known_ids_digest(), handler.known_ids()
        rebuild_scope.write_sidecar(self.store, self.old_hash, self.old_ids)

    def test_an_added_id_rebuilds_only_the_profiles_held_for_it(self):
        handler._known = BASE | {"CARD.NEW_ONE"}
        todo, out = self.plan(None)
        self.assertEqual(todo, [A])
        self.assertIn("new IDs: 1", out)
        self.assertEqual(self.doc(B)["built"]["known"], handler.known_ids_digest())  # stamp moved, not re-parsed
        self.assertEqual(self.doc(C)["built"]["known"], handler.known_ids_digest())

    def test_a_removed_id_rebuilds_everyone(self):
        rebuild_scope.write_sidecar(self.store, "older", BASE | {"CARD.GONE"})
        for sid in (A, B, C):
            self.set_doc(sid, built={**self.doc(sid)["built"], "known": "older"})
        todo, out = self.plan(None)
        self.assertEqual(sorted(todo), sorted((A, B, C)))
        self.assertIn("catalog changed: 3", out)

    def test_an_unknown_old_table_rebuilds_everyone(self):
        handler._known = BASE | {"CARD.NEW_ONE"}
        self.store.delete(rebuild_scope.SIDECAR_KEY)
        todo, _ = self.plan(None)
        self.assertEqual(sorted(todo), sorted((A, B, C)))

    def test_a_capped_held_list_counts_as_meeting_any_added_id(self):
        self.set_doc(B, built={**self.doc(B)["built"], "capped": True})
        handler._known = BASE | {"CARD.NEW_ONE"}
        todo, _ = self.plan(None)
        self.assertEqual(sorted(todo), sorted((A, B)))

    def test_the_sidecar_follows_a_clean_scoped_run(self):
        handler._known = BASE | {"CARD.NEW_ONE"}
        with patch.object(handler, "DirStore", lambda root: self.store), \
                patch.object(sys, "argv", ["rebuild_profiles.py", "--scoped", "--strict"]), \
                contextlib.redirect_stdout(io.StringIO()) as out:
            rebuild_profiles.main()
        self.assertIn("rebuild: 1 of 3 profiles", out.getvalue())
        self.assertEqual(rebuild_scope.read_sidecar(self.store), (handler.known_ids_digest(), handler.known_ids()))
        with patch.object(handler, "DirStore", lambda root: self.store), \
                patch.object(sys, "argv", ["rebuild_profiles.py", "--scoped", "--strict"]), \
                contextlib.redirect_stdout(io.StringIO()) as out:
            rebuild_profiles.main()
        self.assertIn("rebuild: 0 of 3 profiles", out.getvalue())

    def test_all_forces_every_profile(self):
        with patch.object(handler, "DirStore", lambda root: self.store), \
                patch.object(sys, "argv", ["rebuild_profiles.py", "--all", "--strict", "--workers", "1"]), \
                contextlib.redirect_stdout(io.StringIO()) as out:
            rebuild_profiles.main()
        self.assertNotIn("rebuild: ", out.getvalue())
        self.assertIn("3 profile(s) rebuilt", out.getvalue())


class ShopScope(unittest.TestCase):
    def test_step_29_matches_a_compact_shop_entry_and_not_a_maps_shop_key(self):
        needle = rebuild_scope.PARSER_SCOPES[29]["line_contains"]
        compact = lambda help: json.dumps({"slay_my_stats_mod": {"help": help}}, separators=(",", ":"))
        self.assertIn(needle, compact([{"kind": "shop", "floor": 3}]))
        self.assertNotIn(needle, compact([{"kind": "map", "shop": [1, 2]}]))


if __name__ == "__main__":
    unittest.main()
