"""The game-version registry (builds.py) and the rule it serves: a run is never hidden for its
version; one whose version is not confirmed is published, counted and tagged Unverified.

    infra\\.venv\\Scripts\\python.exe -m unittest tests.test_builds     (from infra/)
"""
import gzip
import json
import random
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path[:0] = [str(Path(__file__).resolve().parent)]
import test_ingest as ti  # noqa: E402
from test_ingest import NOW, STEAM_ID, MemStore, body_of, minimal_run  # noqa: E402

handler = ti.handler
builds = handler.game_builds
REGISTRY = builds.REGISTRY_KEY
KNOWN = frozenset({"CHARACTER.IRONCLAD", "CARD.STRIKE_IRONCLAD", "BUILD.v0.114.0", "BUILD.v0.113.0"})
FIXTURE = Path(__file__).resolve().parent / "fixtures" / "mod_upload" / "line-steam-build.json"


def claim(version, build_id, branch="public-beta"):
    return {"version": version, "build_id": build_id, "branch": branch}


def run_of(ts, build, steam_build=None, **extra):
    if steam_build is not None:
        extra["steam_build"] = steam_build
    return minimal_run(ts, build_id=build, **extra)


class Steam:
    """A stand-in for the Steam lookup: counts the questions."""
    def __init__(self, branches=None, fail=False):
        self.branches, self.fail, self.calls = branches or {}, fail, 0

    def __call__(self):
        self.calls += 1
        if self.fail:
            return None
        return dict(self.branches)


class Base(ti.Uploads, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.saved = handler._known, handler.steam_branches
        self.store.clock = NOW
        handler._known = KNOWN
        self.steam = Steam({"public": "100", "public-beta": "27301894"})
        handler.steam_branches = self.steam

    def tearDown(self):
        handler._known, handler.steam_branches = self.saved

    def registry(self):
        return builds._unpack(self.store.get(REGISTRY)[0])

    def status(self):
        return {r["ts"]: r.get("versionStatus") for r in self.store.runs()}


class Lookup(Base):
    def test_matching_public_beta_build_confirms_the_version(self):
        res = self.ingest(body_of(run_of(1700000001, "v0.115.0", claim("v0.115.0", 27301894))))
        self.assertEqual(res["added"], 1)
        self.assertEqual(self.status(), {1700000001: "confirmed"})
        entry = self.registry()["versions"]["v0.115.0"]
        self.assertEqual((entry["build_ids"], entry["branch"], entry["source"], entry["sealed"]),
                         (["27301894"], "public-beta", "steam", False))
        self.assertNotIn("unverified", res)

    def test_an_unknown_build_id_confirms_nothing_but_the_run_is_published(self):
        res = self.ingest(body_of(run_of(1700000001, "v0.115.0", claim("v0.115.0", 555))))
        self.assertEqual((res["added"], res.get("held")), (1, None))
        self.assertEqual(self.status(), {1700000001: "unverified"})
        self.assertEqual(res["unverified"], {"v0.115.0": 1})
        self.assertEqual(self.registry()["lookups"]["555"]["ok"], False)
        self.assertNotIn("v0.115.0", self.registry()["versions"])

    def test_a_failed_lookup_still_publishes_and_is_not_asked_again_within_the_hour(self):
        self.steam.fail = True
        for i in range(3):
            self.ingest(body_of(run_of(1700000001 + i, "v0.115.0", claim("v0.115.0", 27301894))), now=NOW + i * 60)
        self.assertEqual(set(self.status().values()), {"unverified"})
        self.assertEqual(self.steam.calls, 1)
        self.steam.fail = False
        self.ingest(body_of(run_of(1700000010, "v0.115.0", claim("v0.115.0", 27301894))), now=NOW + 3700)
        self.assertEqual(self.steam.calls, 2)
        self.assertEqual(self.status()[1700000010], "confirmed")

    def test_garbage_from_steam_never_breaks_ingest(self):
        for text in ("not json", "[]", '{"data": {"2868840": {"depots": {"branches": {"public": 7}}}}}'):
            self.assertIn(builds.steam_branches(lambda url, t=text: t), (None, {}))

        def boom(url):
            raise TimeoutError()
        self.assertIsNone(builds.steam_branches(boom))
        ok = '{"data": {"2868840": {"depots": {"branches": {"public": {"buildid": "9"}, "public-beta": {"buildid": "10"}, "x": {"buildid": "1"}}}}}}'
        self.assertEqual(builds.steam_branches(lambda url: ok), {"public": "9", "public-beta": "10"})

    def test_one_lookup_per_build_id_across_many_uploads_and_runs(self):
        for i in range(4):
            self.ingest(body_of(run_of(1700000001 + 2 * i, "v0.115.0", claim("v0.115.0", 27301894)),
                                run_of(1700000002 + 2 * i, "v0.115.0", claim("v0.115.0", 27301894))), now=NOW + i * 60)
        self.assertEqual(self.steam.calls, 1)
        self.assertEqual(set(self.status().values()), {"confirmed"})

    def test_mixed_upload_each_run_is_judged_on_its_own(self):
        res = self.ingest(body_of(
            run_of(1700000001, "v0.115.0", claim("v0.115.0", 27301894)),
            run_of(1700000002, "v0.116.0", claim("v0.116.0", 100, "public")),
            run_of(1700000003, "v0.117.0")))
        self.assertEqual(res["added"], 3)
        self.assertEqual(self.status(), {1700000001: "confirmed", 1700000002: "confirmed", 1700000003: "unverified"})
        self.assertEqual(self.registry()["versions"]["v0.116.0"]["branch"], "public")

    def test_a_snapshot_or_older_build_needs_no_lookup(self):
        self.ingest(body_of(run_of(1700000001, "v0.114.0"), run_of(1700000002, "v0.99.1"), run_of(1700000003, "UNKNOWN")))
        self.assertEqual(set(self.status().values()), {"confirmed"})
        self.assertEqual(self.steam.calls, 0)

    def test_after_confirmation_a_rebuild_marks_the_same_run_confirmed(self):
        self.ingest(body_of(run_of(1700000001, "v0.115.0", claim("v0.115.0", 555))))
        self.assertEqual(self.status(), {1700000001: "unverified"})
        # Steam now lists the build, and the failed lookup is old enough to ask again.
        self.steam.branches = {"public-beta": "555"}
        doc = self.registry()
        doc["lookups"]["555"]["at"] = 0
        self.store.put(REGISTRY, builds._pack(doc), {}, self.store.etag(REGISTRY))
        handler.rebuild_profile(self.store, STEAM_ID, now=NOW)
        self.assertEqual(self.status(), {1700000001: "confirmed"})

    def test_a_version_confirmed_once_covers_its_runs_with_no_claim(self):
        self.ingest(body_of(run_of(1700000001, "v0.115.0", claim("v0.115.0", 27301894)), run_of(1700000002, "v0.115.0")))
        self.assertEqual(set(self.status().values()), {"confirmed"})


class Passes(Base):
    def test_a_history_run_before_the_confirming_run_is_confirmed_too(self):
        self.ingest(body_of(run_of(1700000001, "v0.115.0"),
                            run_of(1700000002, "v0.115.0", claim("v0.115.0", 27301894))))
        self.assertEqual(self.status(), {1700000001: "confirmed", 1700000002: "confirmed"})

    def test_the_published_list_grows_with_the_registry(self):
        self.ingest(body_of(run_of(1700000001, "v0.115.0", claim("v0.115.0", 27301894))))
        listed = lambda: json.loads(gzip.decompress(self.store.get(builds.PUBLIC_KEY)[0]))["confirmed"]
        self.assertEqual(listed(), ["v0.115.0"])
        self.ingest(body_of(run_of(1700000002, "v0.116.0", claim("v0.116.0", 100, "public"))), now=NOW + 60)
        self.assertEqual(listed(), ["v0.115.0", "v0.116.0"])
        builds.seal(self.store, {"v0.114.0": "7"}, conflict=handler.StoreConflict)
        self.assertEqual(listed(), ["v0.114.0", "v0.115.0", "v0.116.0"])

    def test_one_registry_asks_steam_once_even_for_several_build_ids(self):
        self.steam.branches = {"public": "1", "public-beta": "2"}
        self.ingest(body_of(run_of(1700000001, "v0.115.0", claim("v0.115.0", 2)),
                            run_of(1700000002, "v0.116.0", claim("v0.116.0", 1, "public")),
                            run_of(1700000003, "v0.117.0", claim("v0.117.0", 3))))
        self.assertEqual(self.steam.calls, 1)
        self.assertEqual(self.status(), {1700000001: "confirmed", 1700000002: "confirmed", 1700000003: "unverified"})

    def test_a_registry_that_cannot_save_says_so(self):
        class Broken(MemStore):
            def put(self, *a):
                raise OSError("down")
        reg = builds.Registry(Broken(), frozenset({"BUILD.v0.114.0"}), fetch=lambda: {"public": "5"}, conflict=handler.StoreConflict)
        reg.confirmed("v0.115.0", claim("v0.115.0", 5, "public"))
        with patch("builtins.print") as out:
            reg.save()
        self.assertIn({"registry_save_failed": "OSError"}, [json.loads(c.args[0]) for c in out.call_args_list])

    def test_the_snapshot_set_is_worked_out_once_per_known_set(self):
        known = frozenset({"CARD.A", "BUILD.v0.113.0", "BUILD.v0.114.0"})
        builds.snapshot_info.cache_clear()
        handler._known = known
        for b in ("v0.112.0", "v0.113.0", "v0.115.0") * 50:
            handler.counts_since(b, "v0.100.0")
            builds.has_no_snapshot(b, known)
        info = builds.snapshot_info.cache_info()
        self.assertEqual((info.misses, info.currsize), (1, 1))


class Pairing(Base):
    def test_a_fake_version_on_a_paired_build_id_is_a_conflict_and_stays_unverified(self):
        self.ingest(body_of(run_of(1700000001, "v0.115.0", claim("v0.115.0", 27301894))))
        before = self.registry()["versions"]["v0.115.0"]
        with patch("builtins.print") as out:
            res = self.ingest(body_of(run_of(1700000002, "v9.9.9", claim("v9.9.9", 27301894))), now=NOW + 60)
        self.assertEqual(self.status()[1700000002], "unverified")
        self.assertEqual(self.registry()["versions"]["v0.115.0"], before)
        self.assertNotIn("v9.9.9", self.registry()["versions"])
        self.assertEqual(res["versionConflicts"], [{"version": "v9.9.9", "buildId": "27301894", "pairedWith": "v0.115.0"}])
        logged = [c.args[0] for c in out.call_args_list if c.args and "version_conflict" in str(c.args[0])]
        self.assertEqual(len(logged), 1)
        self.assertEqual(self.steam.calls, 1)

    def test_a_second_build_id_for_a_confirmed_version_needs_steam_to_agree(self):
        self.ingest(body_of(run_of(1700000001, "v0.115.0", claim("v0.115.0", 27301894))))
        self.ingest(body_of(run_of(1700000002, "v0.115.0", claim("v0.115.0", 777))), now=NOW + 60)
        self.assertEqual(self.registry()["versions"]["v0.115.0"]["build_ids"], ["27301894"])
        self.steam.branches = {"public": "888", "public-beta": "27301894"}
        self.ingest(body_of(run_of(1700000003, "v0.115.0", claim("v0.115.0", 888, "public"))), now=NOW + 120)
        self.assertEqual(self.registry()["versions"]["v0.115.0"]["build_ids"], ["27301894", "888"])

    def test_the_digest_lists_unverified_versions_and_conflicts(self):
        self.ingest(body_of(run_of(1700000001, "v0.115.0", claim("v0.115.0", 27301894))))
        self.ingest(body_of(run_of(1700000002, "v9.9.9", claim("v9.9.9", 27301894)), run_of(1700000003, "v8.8.8")), now=NOW + 60)
        data = {}
        subject, text = handler.build_digest(self.store, NOW + 3600, None, data)
        self.assertIn("Unverified", text)
        self.assertIn("v9.9.9 ×1", text)
        self.assertIn("v8.8.8 ×1", text)
        self.assertIn("claimed build 27301894 (paired with v0.115.0)", text)
        self.assertEqual(data["version_conflicts"][0]["version"], "v9.9.9")


class Registry(unittest.TestCase):
    def test_merges_never_shrink(self):
        rnd = random.Random(7)

        def make():
            d = builds.empty()
            for _ in range(rnd.randint(0, 5)):
                v = f"v0.{rnd.randint(100, 104)}.0"
                e = d["versions"].setdefault(v, {"build_ids": [], "branch": "public", "first_seen": rnd.randint(1, 9),
                                                 "source": "steam", "sealed": False})
                e["build_ids"].append(str(rnd.randint(1, 6)))
                e["sealed"] = rnd.random() < 0.3
            for _ in range(rnd.randint(0, 4)):
                d["lookups"][str(rnd.randint(1, 6))] = {"ok": rnd.random() < 0.5, "at": rnd.randint(1, 99)}
            for _ in range(rnd.randint(0, 2)):
                d["conflicts"][f"v{rnd.randint(1, 3)}|{rnd.randint(1, 3)}"] = {"paired": "x", "at": 1}
            return d

        acc = builds.empty()
        for _ in range(60):
            nxt = builds.merge(acc, make())
            for v, e in acc["versions"].items():
                self.assertTrue(set(e["build_ids"]) <= set(nxt["versions"][v]["build_ids"]))
                self.assertTrue(nxt["versions"][v].get("sealed") or not e.get("sealed"))
            for bid, e in acc["lookups"].items():
                self.assertTrue(nxt["lookups"][bid]["ok"] or not e["ok"])
            self.assertTrue(set(acc["conflicts"]) <= set(nxt["conflicts"]))
            acc = nxt

    def test_concurrent_writers_retry_on_conflict_and_lose_nothing(self):
        class Racy(MemStore):
            raced = False

            def put(self, key, data, metadata, if_match):
                if key == REGISTRY and not Racy.raced:
                    Racy.raced = True  # another writer gets in between our read and write
                    other = builds._pack({"versions": {"v0.200.0": {"build_ids": ["9"]}}, "lookups": {}, "conflicts": {}})
                    MemStore.put(self, key, other, {}, if_match)
                return super().put(key, data, metadata, if_match)

        store = Racy()
        reg = builds.Registry(store, frozenset({"BUILD.v0.114.0"}), fetch=lambda: {"public": "5"}, conflict=handler.StoreConflict)
        self.assertTrue(reg.confirmed("v0.115.0", claim("v0.115.0", 5, "public")))
        reg.save()
        saved = builds._unpack(store.get(REGISTRY)[0])
        self.assertEqual(sorted(saved["versions"]), ["v0.115.0", "v0.200.0"])

    def test_seal_adds_the_files_build_id_and_warns_when_it_differs(self):
        store = MemStore()
        store.put(REGISTRY, builds._pack({"versions": {"v0.115.0": {"build_ids": ["1"], "source": "steam"}},
                                          "lookups": {}, "conflicts": {}}), {}, None)
        warnings = builds.seal(store, {"v0.115.0": "2", "v0.114.0": "7", "v0.113.0": None}, conflict=handler.StoreConflict)
        self.assertEqual(len(warnings), 1)
        self.assertIn("v0.115.0", warnings[0])
        doc = builds._unpack(store.get(REGISTRY)[0])
        self.assertEqual(doc["versions"]["v0.115.0"]["build_ids"], ["1", "2"])
        self.assertTrue(doc["versions"]["v0.115.0"]["sealed"])
        self.assertEqual(doc["versions"]["v0.114.0"]["source"], "files")
        self.assertEqual(builds.seal(store, {"v0.115.0": "2"}, conflict=handler.StoreConflict), [])

    def test_claims_are_validated(self):
        for bad in (None, "x", {}, {"version": "v1.0.0"}, {"version": "../x", "build_id": 1},
                    {"version": "v0.1.0", "build_id": True}, {"version": "v0.1.0", "build_id": "12a"}):
            self.assertIsNone(builds.clean_claim(bad))
        self.assertEqual(builds.clean_claim({"version": "v0.115.0", "build_id": 5}), ("v0.115.0", "5"))


class Holds(Base):
    def run_with(self, ts, build, card, **extra):
        players = [{"character": "CHARACTER.IRONCLAD", "deck": [{"id": card}], "relics": []}]
        return minimal_run(ts, build_id=build, players=players, **extra)

    def test_a_hand_upload_with_a_new_card_on_a_build_without_a_snapshot_is_published(self):
        res = self.ingest(body_of(self.run_with(1700000001, "v0.115.0", "CARD.NEW_THING")))
        self.assertEqual((res["added"], res.get("held")), (1, None))
        stored = self.store.runs()[0]
        self.assertIn("CARD.NEW_THING", json.dumps(stored))
        self.assertEqual(stored["versionStatus"], "unverified")

    def test_a_hand_upload_with_an_unknown_id_on_a_snapshot_build_is_still_held(self):
        res = self.ingest(body_of(self.run_with(1700000001, "v0.114.0", "CARD.MODDED")))
        self.assertEqual((res["added"], res["held"]), (0, 1))

    def test_a_gameplay_mod_on_a_build_without_a_snapshot_still_holds(self):
        mod = {"mods": [{"id": "Big", "version": "1", "affects_gameplay": True}]}
        res = self.ingest(body_of(self.run_with(1700000001, "v0.115.0", "CARD.NEW_THING", slay_my_stats_mod=mod)))
        self.assertEqual((res["added"], res["held"]), (0, 1))
        quiet = {"mods": [{"id": "SlayMyStats", "version": "1", "affects_gameplay": False}]}
        res = self.ingest(body_of(self.run_with(1700000002, "v0.115.0", "CARD.NEW_THING", slay_my_stats_mod=quiet)), now=NOW + 60)
        self.assertEqual(res["added"], 1)


class Contract(Base):
    def test_the_mods_steam_build_line_is_read_by_the_server(self):
        line = FIXTURE.read_text(encoding="utf-8")
        sent = json.loads(line)
        self.assertEqual(sorted(sent["steam_build"]), ["branch", "build_id", "version"])
        self.assertEqual(builds.clean_claim(sent["steam_build"]), (sent["steam_build"]["version"], str(sent["steam_build"]["build_id"])))
        self.steam.branches = {"public": str(sent["steam_build"]["build_id"])}
        sent.setdefault("ascension", 3)  # the fixture is the mod's shape, trimmed; the parser needs these
        sent.setdefault("players", [{"character": "CHARACTER.IRONCLAD", "deck": [], "relics": []}])
        sent.setdefault("map_point_history", [[{}, {}, {}]])
        sent["build_id"] = sent["steam_build"]["version"]  # the run's own build is the version it was played on
        res = self.ingest(gzip.compress(json.dumps(sent).encode()))
        self.assertEqual(res["added"], 1)
        self.assertEqual(self.steam.calls, 1)
        self.assertEqual(self.store.runs()[0]["versionStatus"], "confirmed")
        self.assertIn(sent["steam_build"]["version"], self.registry()["versions"])


if __name__ == "__main__":
    unittest.main()
