"""tools/rebuild_profiles.py run once: it does the full pass and the multiplayer links pass, and times both."""
import copy
import io
import re
import sys
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

_ROOT = Path(__file__).resolve().parents[2]
for _folder in (_ROOT, _ROOT / "infra" / "lambda" / "ingest", _ROOT / "tools"):
    sys.path.insert(0, str(_folder))

import handler  # noqa: E402
import rebuild_profiles  # noqa: E402
import run  # noqa: E402
import test_ingest  # noqa: E402  (the module, so its tests are not collected twice)


class OneInvocation(unittest.TestCase):
    def setUp(self):
        self.world = test_ingest.CoopLinkTests("test_rebuild_relinks")
        self.world.setUp()
        self.addCleanup(self.world.doCleanups)
        self.world._ambiguous_games()
        self.want = self.world.links("mrbean")
        self.world._wipe_coop()

    def run_once(self):
        out = io.StringIO()
        with patch.object(rebuild_profiles, "_dir_store", lambda d: self.world.store), \
                patch.object(handler, "known_ids", return_value=handler.known_ids() or frozenset()), \
                patch.object(sys, "argv", ["rebuild_profiles.py", "--all", "--strict", "--workers", "1"]), \
                redirect_stdout(out):
            rebuild_profiles.main()
        return out.getvalue()

    def test_one_run_links_what_only_the_links_pass_can(self):
        self.run_once()
        # the two quick abandons pair up only once every profile has been rebuilt
        self.assertEqual(self.want["1700000000"]["with"][0]["ts"], 1700001200)
        self.assertEqual(self.world.links("mrbean"), self.want)

    def test_each_profile_and_the_links_pass_are_timed_without_steam_ids(self):
        out = self.run_once()
        self.assertEqual(len(re.findall(r"runs \(.*\) *.*\[\d+\.\d+s\]$", out, re.M)), 2, out)
        self.assertRegex(out, r"multiplayer links refreshed in \d+\.\d+s\.")
        for steam_id in (test_ingest.STEAM_ID, test_ingest.PAL_ID):
            self.assertNotIn(steam_id, out)


class BiggestFirst(unittest.TestCase):
    """Players are handed to a rebuild biggest first, and the order changes nothing stored."""

    def setUp(self):
        self.world = test_ingest.CoopLinkTests("test_rebuild_relinks")
        self.world.setUp()
        self.addCleanup(self.world.doCleanups)
        self.world._ambiguous_games()
        self.world._wipe_coop()
        # the player later by ID is the bigger one, so the two orders differ
        self.big, self.small = test_ingest.PAL_ID, test_ingest.STEAM_ID
        self.world.store.put(f"telemetry/{self.big}/1.json.gz", bytes(100_000), {}, None)
        self.known = handler.known_ids() or frozenset()

    def rebuild(self, flag="--all", order=None):
        """(player ids in the order rebuilt, every stored object) after a run on a copy of the store."""
        store, seen = copy.deepcopy(self.world.store), []
        real = handler.rebuild_profile

        def spy(s, steam_id, *a, **kw):
            seen.append(steam_id)
            return real(s, steam_id, *a, **kw)

        order = order or handler.biggest_first
        with patch.object(rebuild_profiles, "_dir_store", lambda d: store), \
                patch.object(handler, "known_ids", return_value=self.known), \
                patch.object(handler, "rebuild_profile", spy), \
                patch.object(handler, "biggest_first", order), \
                patch("time.time", return_value=test_ingest.NOW + 1000), \
                patch.object(sys, "argv", ["rebuild_profiles.py", flag, "--strict", "--workers", "1"]), \
                redirect_stdout(io.StringIO()):
            rebuild_profiles.main()
        return seen, {k: (v[0], v[3]) for k, v in store.objects.items()}

    def test_the_biggest_player_is_rebuilt_first(self):
        for flag in ("--all", "--scoped"):
            with self.subTest(flag):
                if flag == "--scoped":  # no sidecar and an old parser: both are rebuilt
                    with patch.object(run, "PARSER_VERSION", run.PARSER_VERSION + 1):
                        seen = self.rebuild(flag)[0]
                else:
                    seen = self.rebuild(flag)[0]
                self.assertEqual(seen, [self.big, self.small])
        with patch.object(run, "PARSER_VERSION", run.PARSER_VERSION + 1):
            self.assertEqual(self.rebuild("--stale")[0], [self.big, self.small])

    def test_the_lambda_coordinator_fans_out_biggest_first(self):
        seen = []
        with patch.object(handler, "_get_store", return_value=self.world.store), \
                patch.object(handler, "known_ids", return_value=self.known), \
                patch.object(handler, "_worker_client", lambda parallel: None), \
                patch.object(handler, "_invoke_worker", lambda sid, *a, **kw: seen.append(sid) or {}), \
                patch.dict("os.environ", {"REBUILD_PARALLEL": "1"}), redirect_stdout(io.StringIO()):
            handler.rebuild_handler({"all": True, "passes": 1, "stats": False}, None)
        self.assertEqual(seen, [self.big, self.small])

    def test_ties_unknown_sizes_and_a_failed_listing_go_by_id(self):
        store = test_ingest.MemStore()
        self.assertEqual(handler.biggest_first(store, ["3", "1", "2"]), ["1", "2", "3"])
        store.put("raw/2/a", b"xx", {}, None)
        store.put("telemetry/3/a", b"xx", {}, None)
        self.assertEqual(handler.biggest_first(store, ["4", "3", "2", "1"]), ["2", "3", "1", "4"])
        with patch.object(store, "list_sizes", side_effect=OSError), redirect_stdout(io.StringIO()):
            self.assertEqual(handler.biggest_first(store, ["3", "1", "2"]), ["1", "2", "3"])

    def test_fewer_than_two_players_list_no_sizes(self):
        store = test_ingest.MemStore()
        with patch.object(store, "list_sizes") as listing:
            self.assertEqual(handler.biggest_first(store, []), [])
            self.assertEqual(handler.biggest_first(store, ["1"]), ["1"])
        listing.assert_not_called()

    def test_both_orders_store_the_same(self):
        by_id_seen, by_id = self.rebuild(order=lambda store, ids: sorted(ids))
        big_seen, big = self.rebuild()
        self.assertEqual(by_id_seen, big_seen[::-1])
        self.assertTrue(any(k.startswith("coop/") for k in big))
        self.assertEqual(big, by_id)


if __name__ == "__main__":
    unittest.main()
