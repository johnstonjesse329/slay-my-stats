"""tools/rebuild_profiles.py run once: it does the full pass and the multiplayer links pass, and times both."""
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


if __name__ == "__main__":
    unittest.main()
