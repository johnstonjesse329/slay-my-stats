"""Tests for tools/art_manifest.py: python -m unittest tools.test_art_manifest"""
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import art_manifest  # noqa: E402


class ArtManifestTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.manifest = self.root / "art_manifest.json"
        (self.root / "ui_icons" / "map").mkdir(parents=True)
        (self.root / "ui_icons" / "map" / "marked_x.png").write_bytes(b"x")
        (self.root / "card_final").mkdir()
        (self.root / "card_final" / "CARD.BASH.webp").write_bytes(b"bash")

    def tearDown(self):
        self._tmp.cleanup()

    def test_match_after_full_write(self):
        art_manifest.save(art_manifest.scan(self.root), self.manifest)
        self.assertEqual(art_manifest.problems(self.root, self.manifest), [])
        art_manifest.require_match(self.root, self.manifest)

    def test_missing_changed_and_extra_are_reported(self):
        art_manifest.save(art_manifest.scan(self.root), self.manifest)
        (self.root / "ui_icons" / "map" / "marked_x.png").unlink()
        (self.root / "card_final" / "CARD.BASH.webp").write_bytes(b"other bake")
        (self.root / "card_final" / "NEW.webp").write_bytes(b"n")
        found = art_manifest.problems(self.root, self.manifest)
        self.assertIn("missing: ui_icons/map/marked_x.png", found)
        self.assertIn("different: card_final/CARD.BASH.webp", found)
        self.assertIn("not in manifest: card_final/NEW.webp", found)
        with self.assertRaises(SystemExit):
            art_manifest.require_match(self.root, self.manifest)

    def test_no_manifest_refuses(self):
        with self.assertRaises(SystemExit):
            art_manifest.require_match(self.root, self.manifest)

    def test_update_replaces_only_its_prefix(self):
        art_manifest.save(art_manifest.scan(self.root), self.manifest)
        (self.root / "ui_icons" / "map" / "marked_x.png").unlink()
        (self.root / "ui_icons" / "map" / "circle.png").write_bytes(b"c")
        art_manifest.update(["ui_icons/map"], self.root, self.manifest)
        files = art_manifest.load(self.manifest)
        self.assertNotIn("ui_icons/map/marked_x.png", files)
        self.assertIn("ui_icons/map/circle.png", files)
        self.assertIn("card_final/CARD.BASH.webp", files)

    def test_scan_matches_old_algorithm_and_timings_present(self):
        import hashlib
        (self.root / "thumbs").mkdir()
        (self.root / "thumbs" / "a.webp").write_bytes(b"aa")
        (self.root / "ui_icons" / "map_scroll.webp").write_bytes(b"scroll")
        old = {}
        for prefix in art_manifest.ART_DIRS:
            base = self.root / prefix
            if base.is_file():
                old[prefix] = hashlib.sha256(base.read_bytes()).hexdigest()
            elif base.is_dir():
                for p in sorted(base.rglob("*")):
                    if p.is_file():
                        old[p.relative_to(self.root).as_posix()] = hashlib.sha256(p.read_bytes()).hexdigest()
        self.assertEqual(art_manifest.scan(self.root), old)
        self.assertEqual(list(art_manifest.scan(self.root)), list(old))
        art_manifest.save(old, self.manifest)
        t = {}
        self.assertEqual(art_manifest.problems(self.root, self.manifest, t), [])
        self.assertEqual(sorted(t), ["bytes", "compare", "files", "read_hash", "walk"])
        self.assertEqual(t["files"], len(old))
        self.assertEqual(t["bytes"], 1 + 4 + 2 + 6)


class BakeNeedsCurrentMain(unittest.TestCase):
    def test_refuses_a_checkout_behind_origin_main_and_allows_a_current_one(self):
        with tempfile.TemporaryDirectory() as tmp:
            origin, work = Path(tmp) / "origin.git", Path(tmp) / "work"

            def git(*args):
                subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *args], check=True,
                               capture_output=True, stdin=subprocess.DEVNULL)

            git("init", "-q", "--bare", "-b", "main", str(origin))
            git("init", "-q", "-b", "main", str(work))
            git("-C", str(work), "commit", "-q", "--allow-empty", "-m", "a")
            git("-C", str(work), "commit", "-q", "--allow-empty", "-m", "b")
            git("-C", str(work), "remote", "add", "origin", str(origin))
            git("-C", str(work), "push", "-q", "origin", "main")
            art_manifest.require_up_to_date(work)
            git("-C", str(work), "reset", "-q", "--hard", "HEAD~1")
            with self.assertRaisesRegex(SystemExit, "behind origin/main"):
                art_manifest.require_up_to_date(work)


if __name__ == "__main__":
    unittest.main()
