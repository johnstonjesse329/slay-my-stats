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

import modded  # noqa: E402


def table(*ids):
    """A patch adding `ids` to the run-ID table. Without game data there is no table and nothing is checked."""
    real = modded.run_ids()
    return mock.patch.object(modded, "run_ids", return_value=real and real | frozenset(ids))
