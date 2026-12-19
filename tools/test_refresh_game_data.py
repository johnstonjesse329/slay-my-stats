"""The pure parts of tools/refresh_game_data.py: retired-card carry, sync plan with backup,
and the prefix-limited art manifest update.

    python tools/test_refresh_game_data.py
"""
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import art_manifest  # noqa: E402
import refresh_game_data as rgd  # noqa: E402


def put(root, rel, text="x"):
    p = Path(root) / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")
    return p


class RefreshBaseTest(unittest.TestCase):
    def test_default_and_override(self):
        import os
        from unittest import mock
        with mock.patch.dict(os.environ):
            os.environ.pop("SMS_REFRESH_BASE", None)
            self.assertEqual(rgd.refresh_base(), "origin/gamma")
            os.environ["SMS_REFRESH_BASE"] = "my-branch"
            self.assertEqual(rgd.refresh_base(), "my-branch")


class RetiredTest(unittest.TestCase):
    def test_carry_entries_and_art_incl_portrait_and_thumbs(self):
        with tempfile.TemporaryDirectory() as t:
            repo, wt = Path(t) / "repo", Path(t) / "wt"
            for rel in ("card_final/CARD.RAPID_SHOT.webp", "card_final/CARD.RAPID_SHOT_UP.webp",
                        "thumbs/card_final/CARD.RAPID_SHOT.webp",
                        "thumbs/lg/card_final/CARD.RAPID_SHOT.webp",
                        "card_portraits/fool/beta/rapid_shot.png",
                        "thumbs/card_portraits/fool/beta/rapid_shot.webp",
                        "card_final/CARD.OTHER.webp"):
                put(repo, rel)
            wt.mkdir()
            old = {"CARD.RAPID_SHOT": {"title": "Rapid Shot"}, "CARD.KEEP": {"title": "k"}}
            cur = {"CARD.KEEP": {"title": "k2"}, "CARD.NEW": {}}
            ids, copied = rgd.carry_retired(old, cur, wt, repo)
            self.assertEqual(ids, ["CARD.RAPID_SHOT"])
            self.assertEqual(cur["CARD.RAPID_SHOT"], {"title": "Rapid Shot"})
            self.assertEqual(cur["CARD.KEEP"], {"title": "k2"})
            self.assertEqual(len(copied), 6)
            self.assertTrue((wt / "card_portraits/fool/beta/rapid_shot.png").is_file())
            self.assertTrue((wt / "thumbs/card_portraits/fool/beta/rapid_shot.webp").is_file())
            self.assertFalse((wt / "card_final/CARD.OTHER.webp").exists())

    def test_nothing_retired(self):
        self.assertEqual(rgd.retired_cards({"CARD.A": {}}, {"CARD.A": {}, "CARD.B": {}}), [])


class SyncTest(unittest.TestCase):
    def test_plan_and_backup(self):
        with tempfile.TemporaryDirectory() as t:
            repo, wt, bk = Path(t) / "repo", Path(t) / "wt", Path(t) / "bk"
            put(repo, "card_final/same.webp", "a"); put(wt, "card_final/same.webp", "a")
            put(repo, "card_final/changed.webp", "old"); put(wt, "card_final/changed.webp", "new")
            put(repo, "card_final/gone.webp", "g")
            put(wt, "thumbs/new.webp", "n")
            put(repo, "card_data.json", "{}"); put(wt, "card_data.json", '{"a":1}')
            put(repo, "measured_runs.json", "keep"); put(wt, "measured_runs.json", "stale")
            put(repo, "ui_icons/x.png", "u")
            copies, removes = rgd.plan_sync(wt, repo)
            self.assertEqual(sorted(copies),
                             ["card_data.json", "card_final/changed.webp", "thumbs/new.webp"])
            self.assertEqual(removes, ["card_final/gone.webp"])
            rgd.apply_sync(wt, repo, bk, copies, removes)
            self.assertEqual((repo / "card_final/changed.webp").read_text(), "new")
            self.assertEqual((repo / "thumbs/new.webp").read_text(), "n")
            self.assertFalse((repo / "card_final/gone.webp").exists())
            self.assertEqual((bk / "card_final/changed.webp").read_text(), "old")
            self.assertEqual((bk / "card_final/gone.webp").read_text(), "g")
            self.assertEqual((bk / "card_data.json").read_text(), "{}")
            self.assertFalse((bk / "thumbs/new.webp").exists())
            self.assertEqual((repo / "measured_runs.json").read_text(), "keep")
            self.assertEqual((repo / "ui_icons/x.png").read_text(), "u")
            self.assertEqual(rgd.plan_sync(wt, repo), ([], []))


class ManifestTest(unittest.TestCase):
    def test_update_only_given_prefixes(self):
        with tempfile.TemporaryDirectory() as t:
            root = Path(t)
            put(root, "ui_icons/a.png", "1")
            put(root, "card_final/c.webp", "old")
            mf = root / "tools" / "art_manifest.json"
            mf.parent.mkdir()
            art_manifest.save(art_manifest.scan(root), mf)
            put(root, "card_final/c.webp", "new")
            put(root, "card_final/d.webp", "d")
            put(root, "ui_icons/a.png", "changed-but-not-refreshed")
            (root / "ui_icons/a.png").unlink()  # even a lost file under another prefix stays recorded
            art_manifest.update(rgd.REFRESH_PREFIXES, root=root, manifest=mf)
            files = art_manifest.load(mf)
            self.assertIn("ui_icons/a.png", files)
            self.assertEqual(sorted(k for k in files if k.startswith("card_final")),
                             ["card_final/c.webp", "card_final/d.webp"])


class GateTest(unittest.TestCase):
    def test_gate_passes_through_vanished(self):
        orig = getattr(rgd.diff_game_data, "vanished_fields", None)
        orig_load = getattr(rgd.diff_game_data, "load_all", None)
        rgd.diff_game_data.vanished_fields = lambda o, n: [
            {"kind": "cards", "field": "desc", "before": 20, "after": 0}]
        rgd.diff_game_data.load_all = lambda v: {}
        try:
            with self.assertRaises(SystemExit):
                rgd.vanished_gate("v1", "v2", False)
            rgd.vanished_gate("v1", "v2", True)
        finally:
            if orig_load is None:
                del rgd.diff_game_data.load_all
            else:
                rgd.diff_game_data.load_all = orig_load
            if orig is None:
                del rgd.diff_game_data.vanished_fields
            else:
                rgd.diff_game_data.vanished_fields = orig

    def test_gate_skipped_when_function_missing(self):
        orig = getattr(rgd.diff_game_data, "vanished_fields", None)
        if orig is not None:
            del rgd.diff_game_data.vanished_fields
        try:
            rgd.vanished_gate("v1", "v2", False)  # warns, no exit
        finally:
            if orig is not None:
                rgd.diff_game_data.vanished_fields = orig


if __name__ == "__main__":
    unittest.main()
