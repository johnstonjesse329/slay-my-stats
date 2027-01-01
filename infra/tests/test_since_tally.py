"""The all-players card tallies "since each card's last change" (handler.py cardsSince):
python -m unittest infra/tests/test_since_tally.py"""
import importlib.util
import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(REPO), str(REPO / "infra" / "lambda" / "ingest")]
import handler  # noqa: E402

RULES = {"CARD.CHANGED": "v0.113.0"}


def run(build, won=True, picked=True, card="CARD.CHANGED", mode_mp=False):
    loc = {"floor": 3, "type": "combat", "enc": "E", "picked": picked}
    return {"char": "IRONCLAD", "build": build, "won": won, "floor": 40, "mode": "standard", "mp": mode_mp,
            "cardsOffered": {card: [loc], "CARD.OLD": [dict(loc)]},
            "timeline": [{}, {}, {}, {"act": 1, "type": "monster"}], "asc": 5}


class SinceTally(unittest.TestCase):
    def setUp(self):
        # the version rule only: counts_since also drops builds with no game-data snapshot, and which
        # snapshots exist depends on the checkout (tools/test_game_builds.py covers that rule)
        no_table = patch.object(handler, "_known", frozenset())
        no_table.start()
        self.addCleanup(no_table.stop)

    def tally(self, *runs):
        with patch.object(handler, "_since_rules", [RULES]):
            return handler.tally(list(runs), "slug")

    def test_counts_builds_at_or_after_the_change_beta_included(self):
        s = self.tally(run("v0.112.0"), run("v0.113.0"), run("v0.114.0", won=False, picked=False),
                       run("v0.115.0"), run("UNKNOWN"), run(None))
        p = s["solo"]["picks"]["IRONCLAD"]
        # all history: every run; since: v0.113.0, v0.114.0 and the beta v0.115.0 (it counts like any build)
        self.assertEqual(p["cards"]["CARD.CHANGED"], [5, 5, 0, 0, 6, 0, 0, 0, 0, 0])
        self.assertEqual(p["cardsSince"]["CARD.CHANGED"], [2, 2, 0, 0, 3, 0, 0, 0, 0, 0])

    def test_card_without_a_recorded_change_has_no_since_tally(self):
        s = self.tally(run("v0.113.0"))
        self.assertNotIn("CARD.OLD", s["solo"]["picks"]["IRONCLAD"]["cardsSince"])

    def test_no_run_in_range_leaves_no_entry(self):
        s = self.tally(run("v0.100.0"))
        self.assertNotIn("cardsSince", s["solo"]["picks"]["IRONCLAD"])

    def test_cohorts_acts_and_merges_carry_it(self):
        a, b = self.tally(run("v0.113.0")), self.tally(run("v0.114.0"))
        total = handler.empty_stats()
        handler.merge_stats(total, a)
        handler.merge_stats(total, b)
        self.assertEqual(total["sinceVersion"], handler.SINCE_VERSION)
        m = total["solo"]
        self.assertEqual(m["picks"]["IRONCLAD"]["cardsSince"]["CARD.CHANGED"][0], 2)
        self.assertEqual(m["ascPicks"]["5"]["picks"]["IRONCLAD"]["cardsSince"]["CARD.CHANGED"][0], 2)
        acts = handler.split_acts(total)
        self.assertEqual(acts["solo"]["actPicks"]["1"]["picks"]["IRONCLAD"]["cardsSince"]["CARD.CHANGED"][0], 2)

    def test_since_is_a_subset_of_all_history(self):
        s = self.tally(run("v0.112.0"), run("v0.114.0"))
        p = s["solo"]["picks"]["IRONCLAD"]
        for i, n in enumerate(p["cardsSince"]["CARD.CHANGED"]):
            self.assertLessEqual(n, p["cards"]["CARD.CHANGED"][i])

    def test_an_assisted_run_adds_nothing_to_any_card_tally(self):
        auto = {**run("v0.114.0"), "mods": [{"id": "SpeedX", "version": "1"}]}
        other = {**run("v0.114.0"), "mods": [{"id": "Rewind", "version": "1"}, {"id": "BaseLib", "version": "1"}]}
        self.assertEqual(self.tally(auto)["allRuns"], 0)
        self.assertEqual(self.tally(auto, other), self.tally(other))
        self.assertEqual(self.tally({**run("v0.114.0"), "assisted": True})["allRuns"], 0)

    def test_rule(self):
        for build, want in (("v0.112.9", False), ("v0.113.0", True), ("v0.113.1", True), ("v0.115.0", True),
                            ("UNKNOWN", False), (None, False), ("v0.200.0", True)):
            self.assertEqual(handler.counts_since(build, "v0.113.0"), want, build)


class LambdaLayout(unittest.TestCase):
    """since_rules() from a shallow module path like Lambda's /var/task/handler.py (no third parent), where
    it once raised IndexError: 3 on every upload (2026-12-12)."""
    CARDS = {"CARD.CHANGED": "v0.113.0"}
    POLICY = {"beta": ["v0.115.0"]}

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.task = Path(tmp.name) / "task"
        self.task.mkdir()
        self.module = self.task / "handler.py"
        shutil.copy(REPO / "infra" / "lambda" / "ingest" / "handler.py", self.module)

    def load(self):
        """A fresh copy of handler.py imported from the shallow folder (its __file__ is there)."""
        spec = importlib.util.spec_from_file_location("handler_in_task", self.module)
        mod = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = mod
        self.addCleanup(sys.modules.pop, spec.name, None)
        spec.loader.exec_module(mod)
        return mod

    def bundle(self, cards=True):
        if cards:
            (self.task / "card_versions.json").write_text(json.dumps(self.CARDS), encoding="utf-8")

    def lam(self):
        return patch.dict(os.environ, {"AWS_LAMBDA_FUNCTION_NAME": "ProcessFunction"})

    def test_the_file_bundled_in_lambda(self):
        self.bundle()
        with self.lam():
            mod = self.load()
            self.assertEqual(mod.since_rules(), self.CARDS)

    def test_the_file_bundled_outside_lambda_never_walks_up(self):
        self.bundle()
        with patch.dict(os.environ):
            os.environ.pop("AWS_LAMBDA_FUNCTION_NAME", None)
            self.assertEqual(self.load().since_rules(), self.CARDS)

    def test_a_missing_file_in_lambda_names_it(self):
        for cards, name in ((False, "card_versions.json"),):
            for f in self.task.glob("*.json"):
                f.unlink()
            self.bundle(cards)
            with self.lam():
                mod = self.load()
                with self.assertRaisesRegex(RuntimeError, name):
                    mod.since_rules()
                self.assertEqual(mod._since_rules, [])  # not cached: the next call fails the same way

    def test_an_unparsable_file_in_lambda_names_it(self):
        self.bundle()
        (self.task / "card_versions.json").write_text("{nope", encoding="utf-8")
        with self.lam():
            with self.assertRaisesRegex(RuntimeError, "card_versions.json"):
                self.load().since_rules()

    def test_local_falls_back_to_the_repo_copies(self):
        with patch.dict(os.environ):
            os.environ.pop("AWS_LAMBDA_FUNCTION_NAME", None)
            with patch.object(handler, "_since_rules", []):  # the repo's handler.py has no bundled copies beside it
                versions = handler.since_rules()
        self.assertEqual(versions, json.loads((REPO / "card_versions.json").read_text(encoding="utf-8")))

    def test_a_shallow_module_without_files_locally_gives_nothing_not_an_error(self):
        with patch.dict(os.environ):
            os.environ.pop("AWS_LAMBDA_FUNCTION_NAME", None)
            self.assertEqual(self.load().since_rules(), {})

    def test_tally_picks_in_lambda_layout_makes_cards_since(self):
        self.bundle()
        with self.lam():
            mod = self.load()
            picks = {}
            mod._tally_picks(picks, run("v0.114.0"), True)
        self.assertEqual(picks["IRONCLAD"]["cardsSince"]["CARD.CHANGED"][0], 1)
        self.assertNotIn("CARD.OLD", picks["IRONCLAD"]["cardsSince"])


if __name__ == "__main__":
    unittest.main()
