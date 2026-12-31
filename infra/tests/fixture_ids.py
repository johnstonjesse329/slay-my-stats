"""A test table for made-up fixture IDs: without it modded.py leaves their runs out as off-game.

Each test module names exactly the IDs its fixtures invent; nothing else is let through.

    _IDS = fixture_ids.table("CARD.A", "MONSTER.X")
    def setUpModule(): _IDS.start()
    def tearDownModule(): _IDS.stop()
"""
import sys
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parents[2]
for _p in (REPO, REPO / "infra" / "lambda" / "ingest"):
    if str(_p) not in sys.path:
        sys.path.append(str(_p))

import handler  # noqa: E402
import modded  # noqa: E402


class table:
    """Patches adding `ids` to the run-ID table and the known-ID table (handler.unknown_ids). Without game
    data there is no table and nothing is checked."""

    def __init__(self, *ids):
        run, known = modded.run_ids(), handler.known_ids()
        self._patches = [mock.patch.object(modded, "run_ids", return_value=run and run | frozenset(ids)),
                         mock.patch.object(handler, "known_ids", return_value=known and known | frozenset(ids))]

    def start(self):
        for p in self._patches:
            p.start()

    def stop(self):
        for p in reversed(self._patches):
            p.stop()
