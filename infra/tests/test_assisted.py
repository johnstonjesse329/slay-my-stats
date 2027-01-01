"""Runs from a game where an auto-play mod was loaded (run.ASSISTED_MOD_IDS): they stay on the
player's own profile and feed nothing site-wide.

    infra\\.venv\\Scripts\\python.exe -m unittest infra/tests/test_assisted.py
"""
import contextlib
import io
import json
import shutil
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(REPO), str(REPO / "infra" / "lambda" / "ingest"), str(REPO / "tools"), str(REPO / "tools" / "power_curve")]

import benchmark  # noqa: E402
import handler  # noqa: E402
import run  # noqa: E402
import test_benchmark as tb  # noqa: E402
import fixture_ids  # noqa: E402

_IDS = fixture_ids.table("CARD.A", "ENCOUNTER.A", "MONSTER.X", unknown_too=True)  # made-up IDs of these fixtures


def setUpModule():
    _IDS.start()


def tearDownModule():
    _IDS.stop()

from test_ingest import (ATK_ID, NOW, PAL_ID, STEAM_ID, Uploads, body_of, coop_copy, fake_presign,  # noqa: E402
                         minimal_run)

SPEEDX = {"mods": [{"id": "SpeedX", "version": "1.0"}]}
ADVISOR = {"mods": [{"id": "spireadvisor", "version": "2"}]}
REWIND = {"mods": [{"id": "Rewind", "version": "1.0", "affects_gameplay": False}]}
T = 1700000001


def assisted_run(start, mod=SPEEDX, **extra):
    return minimal_run(start, slay_my_stats_mod=mod, **extra)


class IsAssisted(unittest.TestCase):
    def test_id_match_is_case_insensitive_and_covers_the_listed_mods(self):
        for mods in ([{"id": "SpeedX", "version": "1"}], [{"id": "speedx"}], [{"id": "SPIREADVISOR"}],
                     [{"id": "Rewind"}, {"id": "SpireAdvisor", "version": "3"}], ["SpeedX"]):
            self.assertTrue(run.is_assisted(mods), mods)

    def test_other_mods_and_missing_or_malformed_lists_are_not_assisted(self):
        for mods in ([{"id": "Rewind", "version": "1"}], [], None, "SpeedX", 7, {"id": "SpeedX"}, [None, 3, {}],
                     [{"id": None}], [{"id": ["SpeedX"]}], [{"identifier": "SpeedX"}]):
            self.assertFalse(run.is_assisted(mods), mods)

    def test_raw_upload_dict_and_parsed_run(self):
        self.assertTrue(run.is_assisted_upload({"slay_my_stats_mod": SPEEDX}))
        self.assertFalse(run.is_assisted_upload({"slay_my_stats_mod": REWIND}))
        self.assertFalse(run.is_assisted_upload({"slay_my_stats_mod": "x"}))
        self.assertFalse(run.is_assisted_upload(None))
        parsed = run.parse_run_data(assisted_run(T), steam_id=STEAM_ID)
        self.assertTrue(run.run_is_assisted(parsed))
        self.assertTrue(run.run_is_assisted({"assisted": True}))
        self.assertFalse(run.run_is_assisted(run.parse_run_data(assisted_run(T, REWIND), steam_id=STEAM_ID)))
        self.assertFalse(run.run_is_assisted(None))


def parsed(raw):
    return run.parse_run_data(raw, steam_id=STEAM_ID)


class MergeStickiness(unittest.TestCase):
    def test_a_copy_without_the_mod_list_cannot_clear_the_flag_either_way(self):
        mod, site = parsed(assisted_run(T)), parsed(minimal_run(T))
        self.assertFalse(run.run_is_assisted(site))
        # stored mod copy, then a hand-uploaded copy
        merged, _, already = handler.merge_runs([mod], [site])
        self.assertEqual(already, 1)
        self.assertTrue(run.run_is_assisted(merged[0]))
        # stored hand copy, then the mod copy
        merged, _, _ = handler.merge_runs([site], [mod])
        self.assertTrue(run.run_is_assisted(merged[0]))
        # both copies in one upload, either order
        for pair in ([mod, site], [site, mod]):
            self.assertTrue(run.run_is_assisted(handler.merge_runs([], pair)[0][0]), pair)

    def test_a_clean_run_stays_clean(self):
        merged, _, _ = handler.merge_runs([parsed(minimal_run(T))], [parsed(minimal_run(T))])
        self.assertFalse(run.run_is_assisted(merged[0]))
        self.assertNotIn("assisted", merged[0])


class Figures(unittest.TestCase):
    def setUp(self):
        self.clean = parsed(minimal_run(T, ascension=10, seed="CLEAN"))
        self.bad = parsed(assisted_run(T + 1, ascension=10, seed="AUTO"))

    def test_tally_and_seeds_skip_assisted_runs(self):
        both = handler.tally([self.clean, self.bad], "s")
        self.assertEqual(both, handler.tally([self.clean], "s"))
        self.assertEqual(both["allRuns"], 1)
        self.assertEqual([e["s"] for e in handler.seed_entries([self.clean, self.bad])], ["CLEAN"])
        self.assertEqual(handler.tally([self.bad], "s"), handler.empty_stats())

    def test_flagged_copy_is_skipped_too(self):
        flagged = {**parsed(minimal_run(T + 2)), "assisted": True}
        self.assertEqual(handler.tally([flagged], "s")["allRuns"], 0)
        self.assertEqual(handler.seed_entries([flagged]), [])

    def test_month_tally_counts_only_the_runs_that_count(self):
        t = handler.month_tally([self.clean, self.bad])
        self.assertEqual((t["n"], t["wins"], t["a10"], t["last"], t["v"]), (1, 1, 1, T, handler.TALLY_VERSION))
        only = handler.month_tally([self.bad])
        self.assertEqual((only["n"], only["wins"], only["last"], only["chars"]), (0, 0, 0, {}))

    def test_no_counted_runs_gives_zero_totals(self):
        totals = handler.run_totals([handler.month_tally([self.bad])])
        self.assertEqual((totals["n"], totals["wins"], totals["last"], totals["chars"]), (0, 0, 0, {}))
        self.assertEqual(handler.run_totals([])["n"], 0)

    def test_abandoned_and_transitions(self):
        abandoned = parsed(assisted_run(T + 3, was_abandoned=True, win=False))
        self.assertEqual(handler.tally([abandoned], "s")["allRuns"], 0)
        normal = parsed(minimal_run(T + 4))
        self.assertEqual(handler.tally([normal], "s")["allRuns"], 1)
        # normal -> assisted: the same run, now carrying the mod list, no longer counts
        became = parsed(assisted_run(T + 4))
        self.assertEqual(handler.tally([became], "s")["allRuns"], 0)
        # assisted -> normal copy: the flag is sticky (merge_runs), so it still does not count
        merged = handler.merge_runs([became], [normal])[0]
        self.assertEqual(handler.tally(merged, "s")["allRuns"], 0)

    def test_stale_cached_tally_is_recomputed(self):
        old = {"wins": 1, "a10": 0, "low": 0, "dread": 0, "last": T, "chars": {}}  # has "low" but no version
        runs = [self.clean, self.bad]

        class Store:
            def get(self, key):
                return handler._pack({"v": 2, "runs": runs}), 0, "e", {}

        got = handler._tallies_for(Store(), "s", ["2023-11"], {"2023-11": old})
        self.assertEqual(got["2023-11"]["n"], 1)
        fresh = handler.month_tally([self.clean])
        self.assertIs(handler._tallies_for(None, "s", ["2023-11"], {"2023-11": fresh})["2023-11"], fresh)

    def test_offers_version_moved_so_the_deploy_recounts(self):
        self.assertGreaterEqual(handler.OFFERS_VERSION, 3)


class Pipeline(Uploads, unittest.TestCase):
    def listed(self):
        return handler._read_index(self.store)[0]

    def month_runs(self, slug="mrbean"):
        return [r for _, runs in handler.stored_months(self.store, slug, self.store.profile()) for r in runs]

    def test_assisted_run_stays_on_the_profile_and_feeds_nothing_else(self):
        self.ingest(body_of(minimal_run(T, seed="CLEAN"), assisted_run(T + 5, seed="AUTO")))
        self.assertEqual(len(self.store.runs()), 2)  # month file untouched: both stored
        self.assertEqual(sorted(r["ts"] for r in self.month_runs()), [T, T + 5])
        self.assertEqual(self.stats()["allRuns"], 1)
        e = self.store.index()[0]
        self.assertEqual((e["runs"], e["wins"], e["last"]), (1, 1, T))
        seeds = self.store.json(handler.seeds_key("mrbean"))["runs"]
        self.assertEqual([s["s"] for s in seeds], ["CLEAN"])

    def test_a_player_with_only_assisted_runs_is_off_the_list_but_keeps_their_pages(self):
        self.ingest(body_of(assisted_run(T), assisted_run(T + 1)))
        self.assertEqual(self.listed(), [])
        self.assertEqual(len(self.store.runs()), 2)
        self.assertEqual(self.store.profile()["months"], {"2023-11": [T, T + 1]})
        self.assertIn(handler.month_key("mrbean", "2023-11"), self.store.objects)
        self.assertNotIn(handler.STATS_KEY, self.store.objects)  # nothing to add, no division anywhere
        # a clean run later brings them onto the list with the counted figure
        self.ingest(body_of(minimal_run(T + 9)), now=NOW + 600)
        self.assertEqual([(p["slug"], p["runs"]) for p in self.store.index()], [("mrbean", 1)])

    def test_mod_copy_then_site_copy_and_back_never_count(self):
        for first, second in ((assisted_run(T), minimal_run(T)), (minimal_run(T), assisted_run(T))):
            self.setUp()
            self.ingest(body_of(first))
            self.ingest(body_of(second), now=NOW + 600)
            self.assertTrue(run.run_is_assisted(self.month_runs()[0]), (first, second))
            handler.rebuild_profile(self.store, STEAM_ID, now=NOW + 900)
            self.assertTrue(run.run_is_assisted(self.month_runs()[0]))
            self.assertEqual(self.listed(), [])
            r = handler.recount_stats(self.store, 1)
            self.assertEqual(r["allRuns"], 0)

    def test_recount_refreshes_the_player_list_and_drops_the_assisted_only_player(self):
        self.ingest(body_of(minimal_run(T), assisted_run(T + 1)))
        players, etag = handler._read_index(self.store)
        players[0]["runs"] = 2  # what the list said before the change
        self.store.put(handler.INDEX_KEY, handler._pack({"v": 1, "players": players}), {}, etag)
        handler.recount_stats(self.store, 1)
        self.assertEqual(self.store.index()[0]["runs"], 1)
        self.assertEqual(self.stats()["allRuns"], 1)
        # every run assisted -> off the list after a recount, files stay
        slug, etag, doc = handler._read_profile(self.store, STEAM_ID)
        runs = [{**r, "assisted": True} for r in self.store.runs()]
        handler.save_profile(self.store, STEAM_ID, slug, etag, doc["name"], runs, {}, NOW, no_raw=doc["noRaw"])
        self.assertEqual(self.listed(), [])
        handler.recount_stats(self.store, 1)
        self.assertEqual(self.listed(), [])
        self.assertEqual(len(self.store.runs()), 2)

    def test_reindex_uses_the_counted_figure(self):
        self.ingest(body_of(minimal_run(T), assisted_run(T + 1)))
        players, etag = handler._read_index(self.store)
        players[0]["runs"] = 2
        self.store.put(handler.INDEX_KEY, handler._pack({"v": 1, "players": players}), {}, etag)
        handler.reindex_players(self.store)
        self.assertEqual(self.store.index()[0]["runs"], 1)


class CoopEntries(Uploads, unittest.TestCase):
    NAMES = {STEAM_ID: "Mr. Bean!", PAL_ID: "Pal", ATK_ID: "Atkins"}

    def upload(self, steam_id, *runs, now=NOW):
        self.ip = getattr(self, "ip", 0) + 1
        auth = handler.authorize(steam_id, f"203.0.113.{self.ip}", self.store, fake_presign, now=now)
        key = auth["fields"]["key"]
        self.store.put(key, body_of(*runs), {}, None)
        return handler.process_upload(key, self.store, now=now, lookup_name=lambda s: self.NAMES[s])

    def links(self, slug):
        key = handler.links_key(slug)
        return self.store.json(key)["runs"] if key in self.store.objects else {}

    def seed_slugs(self):
        return [r["slug"] for r in self.store.json(handler.coop_key("COOPSEED1"))["runs"]]

    def test_the_assisted_players_own_entry_goes_and_the_partners_stays(self):
        self.upload(PAL_ID, coop_copy(T + 3))
        self.upload(STEAM_ID, coop_copy(T, slay_my_stats_mod=SPEEDX))
        self.assertEqual(self.seed_slugs(), ["pal"])
        self.assertEqual(self.links("pal"), {})          # nothing links to the assisted player
        self.assertEqual(self.links("mrbean"), {})
        # the partner's run is still on their own profile and counted
        self.assertEqual(len(self.store.runs(PAL_ID)), 1)
        self.assertEqual(self.stats()["allRuns"], 1)

    def test_it_holds_whichever_copy_comes_last(self):
        self.upload(STEAM_ID, coop_copy(T, slay_my_stats_mod=SPEEDX))
        self.upload(STEAM_ID, coop_copy(T), now=NOW + 300)  # a hand copy of the same game afterwards
        self.upload(PAL_ID, coop_copy(T + 3), now=NOW + 600)
        self.assertEqual(self.seed_slugs(), ["pal"])

    def test_a_recount_removes_entries_listed_before_the_change(self):
        self.upload(PAL_ID, coop_copy(T + 3))
        self.upload(STEAM_ID, coop_copy(T))
        self.assertEqual(sorted(self.seed_slugs()), ["mrbean", "pal"])
        slug, etag, doc = handler._read_profile(self.store, STEAM_ID)
        runs = [{**r, "mods": [{"id": "SpeedX"}]} for r in self.store.runs()]
        handler.save_profile(self.store, STEAM_ID, slug, etag, doc["name"], runs, {}, NOW, no_raw=doc["noRaw"])
        handler._update_index(self.store, slug, doc["name"], 1, NOW)  # the list as it stood before the change
        handler.recount_stats(self.store, 1)
        self.assertEqual(self.seed_slugs(), ["pal"])


class BenchmarkFeeds(unittest.TestCase):
    def raw(self, start, mod=None, win=True):
        doc = tb.run_doc(start, win=win)
        if mod:
            doc["slay_my_stats_mod"] = mod
        return doc

    def fights(self, key, *docs):
        store = tb.MemStore({key: tb.upload(*docs)})
        with mock.patch.object(benchmark.fight_demand, "monster_data", return_value={}):
            return benchmark.upload_fights(store, key, showcase_since=0)

    def test_an_assisted_upload_leaves_an_entry_with_no_fights_tile_facts_or_pick(self):
        key = tb.raw_key(tb.PLAYER_A, 1)
        got = self.fights(key, self.raw(100, SPEEDX), self.raw(200))
        self.assertEqual(got[100], {"fights": [], "assisted": True})
        self.assertTrue(got[200]["fights"])
        clean = self.fights(key, self.raw(100))
        self.assertTrue(clean[100]["fights"])
        self.assertIn("facts", clean[100])

    def test_the_mark_holds_for_a_later_copy_in_the_same_upload(self):
        key = tb.raw_key(tb.PLAYER_A, 1)
        for docs in ((self.raw(100, SPEEDX), self.raw(100)), (self.raw(100), self.raw(100, SPEEDX))):
            got = self.fights(key, *docs)
            self.assertEqual(got[100], {"fights": [], "assisted": True}, docs)

    def test_refresh_drops_an_assisted_run_whatever_upload_it_came_from(self):
        a, b = (tb.PLAYER_A, 100), (tb.PLAYER_A, 200)
        for order in ("assisted-first", "assisted-last"):
            uploads = [{100: {"fights": [{"each": [1]}], "build": "v0.1.0", "facts": {"ts": 100}, "tile": {"fights": []},
                              "hall": {"asc": 1}},
                        200: {"fights": [{"each": [2]}], "build": "v0.1.0"}},
                       {100: {"fights": [], "assisted": True}}]  # a newer copy of run 100 with the mod
            if order == "assisted-first":
                uploads = [{100: {"fights": [], "assisted": True}},
                           {100: {"fights": [{"each": [1]}], "build": "v0.1.0", "facts": {"ts": 100}, "hall": {"asc": 1}},
                            200: {"fights": [{"each": [2]}], "build": "v0.1.0"}}]
            seen = {}
            keys = [tb.raw_key(tb.PLAYER_A, 1), tb.raw_key(tb.PLAYER_A, 2)]
            by_key = dict(zip(keys, uploads))
            with mock.patch.object(benchmark, "_get_store") as gs, \
                    mock.patch.object(benchmark, "published_starts", return_value={100, 200}), \
                    mock.patch.object(benchmark, "upload_fights", side_effect=lambda store, key, **kw: by_key[key]), \
                    mock.patch.object(benchmark, "table", side_effect=lambda runs: seen.setdefault("runs", runs) and {}), \
                    mock.patch.object(benchmark, "cuts_of", return_value={}), \
                    mock.patch.object(benchmark, "rating_mix", return_value={}), \
                    mock.patch.object(benchmark, "publish_showcase") as showcase, \
                    mock.patch.object(benchmark, "publish_op_runs") as op, \
                    mock.patch.object(benchmark, "publish_hall") as fame, \
                    mock.patch.object(benchmark, "publish_mod_pack"), \
                    mock.patch.object(benchmark, "publish_pick_screens") as screens, \
                    contextlib.redirect_stdout(io.StringIO()):
                store = gs.return_value
                store.get.return_value = None
                store.list.return_value = keys
                benchmark.refresh({}, None)
            self.assertEqual(seen["runs"], [[{"each": [2]}]], order)
            for call, idx in ((showcase, 1), (op, 2), (fame, 1), (screens, 2)):
                for run_id in call.call_args.args[idx]:
                    self.assertNotEqual(run_id, a, order)
            self.assertIn(b, showcase.call_args.args[1])

    def test_local_fight_demand_leaves_the_run_out(self):
        raw = self.raw(100, SPEEDX)
        with mock.patch.object(benchmark.fight_demand, "monster_data", return_value={}):
            self.assertEqual(benchmark.run_fights({"x": raw}), [])
            self.assertEqual(len(benchmark.run_fights({"x": self.raw(100)})), 1)


# The page's own tag builder, run in node: cut out of the site files, with escapeHtml from card-face.js.
TAG_HARNESS = """
const fs = require('fs');
const read = f => fs.readFileSync(process.argv[1] + '/js/' + f, 'utf8').replace(/\\r/g, '');
const cut = (s, from, to) => s.slice(s.indexOf(from), s.indexOf(to));
eval(read('card-face.js').match(/^const escapeHtml = .*$/m)[0] + '\\n'
  + cut(read('update.js'), 'const ASSISTED_MOD_IDS', 'function modsShowRun')
  + cut(read('run-detail.js'), 'const ASSISTED_TAG_LABEL', 'const assistedNoteHtml')
  + 'console.log(JSON.stringify(JSON.parse(fs.readFileSync(0, "utf8")).map(([r, o]) => assistedTagHtml(r, o))))');
"""


@unittest.skipUnless(shutil.which("node"), "node is not installed")
class TagPopup(unittest.TestCase):
    def test_popup_names_only_the_assisting_mods(self):
        mods = {"mods": [{"id": "Rewind", "version": "9"}, {"id": "SpeedX", "version": "1.0"}, {"id": "SpireAdvisor"}]}
        flag = {"assisted": True}
        cases = [[mods, {"focusable": True}], [mods, {"compact": True}], [flag, {"focusable": True}],
                 [flag, {"compact": True}], [{}, {}]]
        out = subprocess.run([shutil.which("node"), "-e", TAG_HARNESS, str(REPO)], input=json.dumps(cases),
                             capture_output=True, text=True, encoding="utf-8", check=True)
        header, mark, plain, plain_mark, none = json.loads(out.stdout)
        label = "Play-assisting mod detected"
        self.assertIn('data-tip="SpeedX 1.0\nSpireAdvisor"', header)
        self.assertIn(f'aria-label="{label}\nSpeedX 1.0\nSpireAdvisor"', header)
        self.assertIn('tabindex="0"', header)
        self.assertIn(f'data-tip="{label}\nSpeedX 1.0\nSpireAdvisor"', mark)
        self.assertNotIn("Rewind", header + mark)
        for attr in ("data-tip", "tabindex", "aria-label"):
            self.assertNotIn(attr, plain)
        self.assertIn(label, plain)
        self.assertIn(f'data-tip="{label}"', plain_mark)
        self.assertEqual(none, "")


if __name__ == "__main__":
    unittest.main()
