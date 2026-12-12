"""python tools/test_build_card_versions.py"""
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import build_card_versions as bcv  # noqa: E402
import game_builds as gb  # noqa: E402


def item(title, day, *lines):
    return {"title": title, "date": day * 86400, "contents": "\n".join(f"[*]{l}" for l in lines)}


class CardVersions(unittest.TestCase):
    NEWS = [
        item("Patch v0.110.0", 1, "Nerfed [b]Havoc[/b] card cost."),
        item("Patch v0.112.0", 2, "Reworked [b]Havoc[/b] card.", "Fixed [b]Iron Wave[/b] card text."),
        item("Patch v0.115.0 beta", 3, "Buffed [b]Havoc[/b] card."),
        item("Patch v0.111.0", 4, "Buffed [b]Iron Wave[/b] card."),
    ]
    NAMES = {"CARD.HAVOC": "Havoc", "CARD.IRON_WAVE": "Iron Wave", "CARD.OTHER": "Other"}

    def test_newest_non_fixed_change_wins_and_beta_is_skipped(self):
        got = bcv.card_versions(self.NEWS, self.NAMES, beta=("v0.115.0",))
        self.assertEqual(got, {"CARD.HAVOC": "v0.112.0", "CARD.IRON_WAVE": "v0.111.0"})

    def test_without_the_beta_list_the_beta_change_counts(self):
        self.assertEqual(bcv.card_versions(self.NEWS, self.NAMES)["CARD.HAVOC"], "v0.115.0")


CARD = {"type": "Attack", "rarity": "Common", "energy": 1, "desc": "Deal 6."}


def write_snap(root, build, cards):
    (root / gb.BUILDS_DIR).mkdir(parents=True, exist_ok=True)
    (root / gb.BUILDS_DIR / f"{build}.json").write_text(
        json.dumps({"build": build, "catalog": {"cardData": cards, "relicData": {}}}), encoding="utf-8")


class FromSnapshots(unittest.TestCase):
    """Snapshots v0.111.0, v0.113.0, v0.114.0 and a beta v0.115.0; there is no snapshot for v0.112.0."""
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.policy = {"beta": ["v0.115.0"], "mappings": {}}
        a, b, c = CARD, {**CARD, "energy": 2}, {**CARD, "energy": 3}
        names = {"CARD.D": "Dee", "CARD.N": "Noted", "CARD.B": "Bee", "CARD.S": "Same", "CARD.G": "Gee"}
        write_snap = lambda root, build, cards: globals()["write_snap"](   # noqa: E731
            root, build, {i: {**c, "title": names[i]} for i, c in cards.items()})
        write_snap(self.root, "v0.111.0", {"CARD.D": a, "CARD.N": a, "CARD.B": a, "CARD.S": a, "CARD.G": a})
        write_snap(self.root, "v0.113.0", {"CARD.D": b, "CARD.N": a, "CARD.B": b, "CARD.S": a, "CARD.G": a})
        write_snap(self.root, "v0.114.0", {"CARD.D": b, "CARD.N": a, "CARD.B": b, "CARD.S": a, "CARD.G": a})
        write_snap(self.root, "v0.115.0", {"CARD.D": b, "CARD.N": a, "CARD.B": c, "CARD.S": a, "CARD.G": a})
        self.names = {"CARD.D": "Dee", "CARD.N": "Noted", "CARD.B": "Bee", "CARD.S": "Same", "CARD.G": "Gee"}
        self.news = [item("Patch v0.112.0", 1, "Reworked [b]Noted[/b] card.", "Reworked [b]Bee[/b] card."),
                     item("Patch v0.113.0", 2, "Reworked [b]Gee[/b] card.")]

    def stable(self, news=None):
        return bcv.compute(self.root, news, self.names, policy=self.policy)["stable"]

    def test_diff_derived_change_is_dated_at_the_snapshot_that_shows_it(self):
        self.assertEqual(self.stable()["CARD.D"], [{"build": "v0.113.0", "source": "diff"}])
        self.assertNotIn("CARD.S", self.stable(self.news))

    def test_notes_only_change_for_a_build_without_a_snapshot(self):
        self.assertEqual(self.stable(self.news)["CARD.N"], [{"build": "v0.112.0", "source": "notes"}])

    def test_notes_pinning_a_diff_window_make_it_both(self):
        self.assertEqual(self.stable(self.news)["CARD.B"], [{"build": "v0.112.0", "source": "both"}])
        self.assertEqual(self.stable(self.news)["CARD.D"], [{"build": "v0.113.0", "source": "diff"}])

    def test_notes_for_a_build_with_a_snapshot_are_not_used(self):
        self.assertNotIn("CARD.G", self.stable(self.news))

    def test_beta_diffs_stay_out_of_the_stable_last_change(self):
        got = bcv.compute(self.root, self.news, self.names, policy=self.policy)
        self.assertEqual(got["beta"]["CARD.B"], [{"build": "v0.115.0", "source": "diff"}])
        self.assertEqual(bcv.flat(got)["CARD.B"], "v0.112.0")
        self.assertNotIn("v0.115.0", bcv.flat(got).values())

    def test_stale_guard(self):
        got = bcv.compute(self.root, self.news, self.names, policy=self.policy)
        write = lambda flat, ch: [(self.root / "card_versions.json").write_text(json.dumps(flat)),
                                  (self.root / bcv.CHANGES_FILE).write_text(json.dumps(ch))]
        stale = lambda news=None: bcv.stale_problems(self.root, news, tracked=self.root, policy=self.policy)  # noqa: E731
        self.assertTrue(stale())   # nothing written yet
        write(bcv.flat(got), got)
        self.assertEqual(stale(), [])
        self.assertEqual(stale(self.news), [])
        old = dict(bcv.flat(got), **{"CARD.D": "v0.111.0"})
        write(old, got)
        self.assertTrue(any("CARD.D" in p for p in stale()))
        write(bcv.flat(got), got)
        self.assertTrue(stale(self.news[1:]))   # the notes half changed

    def test_tracked_files_come_from_the_tracked_root_only(self):
        """A deploy's data root (the main checkout, maybe on an old branch) has no card_versions.json:
        the guard must read the commit's copy from `tracked`, and never the data root's."""
        got = bcv.compute(self.root, self.news, self.names, policy=self.policy)
        with tempfile.TemporaryDirectory() as t:
            tracked = Path(t)
            (tracked / "card_versions.json").write_text(json.dumps(bcv.flat(got)))
            (tracked / bcv.CHANGES_FILE).write_text(json.dumps(got))
            self.assertFalse((self.root / "card_versions.json").exists())   # the data root lacks it
            self.assertEqual(bcv.stale_problems(self.root, self.news, tracked=tracked, policy=self.policy), [])
            # and the other way round: a stale copy in the data root is ignored
            (self.root / "card_versions.json").write_text("{}")
            self.assertEqual(bcv.stale_problems(self.root, self.news, tracked=tracked, policy=self.policy), [])
            # while a tracked root without the files is stale, as before
            self.assertTrue(bcv.stale_problems(self.root, self.news, tracked=self.root / "nowhere", policy=self.policy))


class StalenessUsesTrackedInputsOnly(unittest.TestCase):
    def test_check_passes_with_local_data_patch_notes_absent(self):
        """The guard reads game_builds/ and tools/patch_notes_card_changes.json, never local_data/ (ignored)."""
        self.assertNotIn("local_data", Path(bcv.DEFAULT_NOTES).parts)
        real = bcv.LOCAL_NEWS
        bcv.LOCAL_NEWS = Path(tempfile.gettempdir()) / "no-such-dir" / "steam_news.json"
        try:
            news = bcv.load_news(bcv.DEFAULT_NOTES)
            self.assertTrue(news)
            policy = gb.load_policy(bcv.ROOT / "tools" / "game_builds_policy.json")
            self.assertEqual(bcv.stale_problems(bcv.ROOT, news, tracked=bcv.ROOT, policy=policy), [])
        finally:
            bcv.LOCAL_NEWS = real

    def test_card_names_come_from_the_snapshot_not_card_data(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            write_snap(root, "v0.1.0", {"CARD.A": {**CARD, "title": "Alpha"}})
            self.assertEqual(bcv.card_names(root, {"beta": [], "mappings": {}}), {"CARD.A": "Alpha"})


if __name__ == "__main__":
    unittest.main()
