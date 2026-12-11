"""Tests for per-build game data:  python -m unittest tools/test_game_builds.py"""
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import game_builds as gb


def write_snapshot(root: Path, build: str, urls=(), **extra):
    (root / gb.BUILDS_DIR).mkdir(parents=True, exist_ok=True)
    body = {"build": build, "catalog": {"cardFinal": {f"CARD.X{i}": u for i, u in enumerate(urls)}}, **extra}
    (root / gb.BUILDS_DIR / f"{build}.json").write_text(json.dumps(body), encoding="utf-8")


def write_blob(root: Path, data: bytes, suffix=".webp") -> str:
    (root / gb.ART_DIR).mkdir(parents=True, exist_ok=True)
    name = gb.blob_name(data, suffix)
    (root / gb.ART_DIR / name).write_bytes(data)
    return gb.ART_URL_PREFIX + name


POLICY = {"beta": [], "mappings": {}}


class BuildKey(unittest.TestCase):
    def test_sorts_versions(self):
        self.assertEqual(gb.build_key("v0.113.1"), 113001)
        self.assertLess(gb.build_key("v0.99.1"), gb.build_key("v0.100.0"))
        self.assertIsNone(gb.build_key("UNKNOWN"))

    def test_matches_run_db(self):
        try:
            import run_db
        except ImportError:
            self.skipTest("duckdb not installed")
        for b in ("v0.113.1", "v0.99.1", "v0.115.0", "UNKNOWN", None):
            self.assertEqual(gb.build_key(b), run_db.build_key(b))


class SinceRuleParity(unittest.TestCase):
    """The Cards page counts a player's own runs in JS (js/cards-page.js runCountsSince), the all-players totals
    in the ingest Lambda (handler.counts_since): one rule, pinned here."""
    CASES = [(b, s) for b in ("v0.99.1", "v0.112.9", "v0.113.0", "v0.113.1", "v0.114.0", "v0.115.0",
                              "v0.200.0", "UNKNOWN", "", None) for s in ("v0.113.0", "v0.100.0", None)]

    def test_lambda_build_key_matches(self):
        sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "infra" / "lambda" / "ingest"))
        import handler
        for b in ("v0.113.1", "v0.99.1", "v0.115.0", "UNKNOWN", None, ""):
            self.assertEqual(handler._build_key(b), gb.build_key(b))

    def test_js_and_lambda_agree(self):
        import shutil
        import subprocess
        node = shutil.which("node")
        if not node:
            self.skipTest("node not installed")
        sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "infra" / "lambda" / "ingest"))
        import handler
        src = (Path(__file__).resolve().parent.parent / "js" / "cards-page.js").read_text(encoding="utf-8")
        start = src.index("const buildNums")
        end = src.index("// \"v0.113.0")
        beta = ["v0.115.0"]
        script = ("const betaBuilds = new Set(%s);\n%s\nconst cases = %s;\n"
                  "console.log(JSON.stringify(cases.map(([b, s]) => runCountsSince(b, s))));"
                  % (json.dumps(beta), src[start:end], json.dumps(self.CASES)))
        out = subprocess.run([node, "-e", script], capture_output=True, text=True, check=True).stdout
        want = [True if s is None else handler.counts_since(b, s, frozenset(beta)) for b, s in self.CASES]
        self.assertEqual(json.loads(out), want)


class Blobs(unittest.TestCase):
    def test_same_bytes_stored_once_different_bytes_apart(self):
        with tempfile.TemporaryDirectory() as t:
            t = Path(t)
            (t / "a.webp").write_bytes(b"one")
            (t / "b.webp").write_bytes(b"one")
            (t / "c.webp").write_bytes(b"two")
            blobs = gb.Blobs(t)
            ua, ub, uc = (blobs.url(t / n) for n in ("a.webp", "b.webp", "c.webp"))
            self.assertEqual(ua, ub)
            self.assertNotEqual(ua, uc)
            self.assertEqual(blobs.added, 2)
            self.assertEqual(len(list((t / gb.ART_DIR).iterdir())), 2)
            # A later snapshot of unchanged art adds nothing.
            self.assertEqual(gb.Blobs(t).url(t / "a.webp"), ua)

    def test_thumb_map_pairs_art_with_its_thumbnail(self):
        with tempfile.TemporaryDirectory() as t:
            t = Path(t)
            (t / "card_final").mkdir()
            (t / "thumbs" / "card_final").mkdir(parents=True)
            (t / "thumbs" / "lg" / "card_final").mkdir(parents=True)
            (t / "card_final" / "CARD.A.webp").write_bytes(b"face")
            (t / "thumbs" / "card_final" / "CARD.A.webp").write_bytes(b"small")
            (t / "thumbs" / "lg" / "card_final" / "CARD.A.webp").write_bytes(b"large")
            blobs = gb.Blobs(t)
            face = blobs.url(t / "card_final" / "CARD.A.webp")
            m = gb._thumb_map(blobs, t)["map"]
            self.assertEqual(set(m["sm"]), {face})
            self.assertNotEqual(m["sm"][face], m["lg"][face])
            self.assertTrue(m["sm"][face].startswith(gb.ART_URL_PREFIX))


class Resolve(unittest.TestCase):
    index = gb.make_index(["v0.111.0", "v0.114.0", "v0.115.0"],
                          {"beta": ["v0.115.0"], "mappings": {"v0.114.1": "v0.114.0", "v0.9.9": "v0.404.0"}})

    def test_exact_wins(self):
        self.assertEqual(gb.resolve(self.index, "v0.114.0"), ("v0.114.0", False))
        self.assertEqual(gb.resolve(self.index, "v0.115.0"), ("v0.115.0", False))

    def test_approved_mapping_is_approximate(self):
        self.assertEqual(gb.resolve(self.index, "v0.114.1"), ("v0.114.0", True))

    def test_mapping_to_a_missing_snapshot_is_ignored(self):
        self.assertNotIn("v0.9.9", self.index["mappings"])

    def test_older_than_first_uses_latest_approximately(self):
        self.assertEqual(gb.resolve(self.index, "v0.98.2"), ("v0.114.0", True))

    def test_latest_skips_beta(self):
        self.assertEqual(self.index["latest"], "v0.114.0")
        self.assertTrue(self.index["builds"]["v0.115.0"]["beta"])
        self.assertFalse(self.index["builds"]["v0.114.0"]["beta"])

    def test_catalog_files_come_through(self):
        idx = gb.make_index(["v0.114.0"], POLICY, {"v0.114.0": "catalog-v0.114.0.abc.json"})
        self.assertEqual(idx["builds"]["v0.114.0"]["catalog"], "catalog-v0.114.0.abc.json")

    def test_no_snapshots(self):
        idx = gb.make_index([], POLICY)
        self.assertEqual(gb.resolve(idx, "v0.114.0"), (None, True))


class JsMatchesPython(unittest.TestCase):
    """js/game-builds.js picks a run's catalog with the same rule as resolve()."""

    def test_same_choice_for_every_case(self):
        import shutil
        import subprocess
        node = shutil.which("node")
        if not node:
            self.skipTest("node not installed")
        index = gb.make_index(["v0.111.0", "v0.114.0", "v0.115.0"],
                              {"beta": ["v0.115.0"], "mappings": {"v0.114.1": "v0.114.0"}},
                              {b: f"catalog-{b}.json" for b in ("v0.111.0", "v0.114.0", "v0.115.0")})
        cases = ["v0.111.0", "v0.114.0", "v0.115.0", "v0.114.1", "v0.98.2", "v0.200.0", "UNKNOWN"]
        src = (Path(__file__).resolve().parent.parent / "js" / "game-builds.js").read_text(encoding="utf-8")
        script = "\n".join([f"const DATA = {{gameBuilds: {json.dumps(index)}, builds: []}};", src,
                            f"console.log(JSON.stringify({json.dumps(cases)}.map(b => gameDataFor(b))));"])
        out = subprocess.run([node, "-e", script], capture_output=True, text=True, check=True).stdout
        got = json.loads(out)
        for build, g in zip(cases, got):
            want, approximate = gb.resolve(index, build)
            self.assertEqual((g["build"], g["approximate"]), (want, approximate), build)
            self.assertEqual(g["file"], index["builds"][want]["catalog"], build)


class Guard(unittest.TestCase):
    def setUp(self):
        self._t = tempfile.TemporaryDirectory()
        self.root = Path(self._t.name)
        self.addCleanup(self._t.cleanup)

    def provenance(self, version):
        (self.root / "data_provenance.json").write_text(json.dumps({"gameVersion": version}), encoding="utf-8")

    def test_clean(self):
        url = write_blob(self.root, b"face")
        write_snapshot(self.root, "v0.114.0", [url])
        self.provenance("v0.114.0")
        self.assertEqual(gb.problems({"v0.114.0", "v0.111.1", "v0.98.2"}, self.root, POLICY), [])

    def test_ingested_build_without_catalog_or_mapping_fails(self):
        write_snapshot(self.root, "v0.114.0")
        self.provenance("v0.114.0")
        found = gb.problems({"v0.114.1", "v0.115.0"}, self.root, POLICY)
        self.assertEqual(len(found), 2)
        self.assertIn("v0.114.1", found[0])

    def test_approved_mapping_satisfies_it(self):
        write_snapshot(self.root, "v0.114.0")
        self.provenance("v0.114.0")
        policy = {"beta": [], "mappings": {"v0.114.1": "v0.114.0"}}
        self.assertEqual(gb.problems({"v0.114.1"}, self.root, policy), [])

    def test_mapping_to_a_missing_snapshot_fails(self):
        write_snapshot(self.root, "v0.114.0")
        self.provenance("v0.114.0")
        policy = {"beta": [], "mappings": {"v0.114.1": "v0.200.0"}}
        self.assertTrue(any("v0.200.0" in p for p in gb.problems({"v0.114.1"}, self.root, policy)))

    def test_missing_art_file_fails(self):
        write_snapshot(self.root, "v0.114.0", [gb.ART_URL_PREFIX + "0123456789abcdef0123.webp"])
        self.provenance("v0.114.0")
        found = gb.problems(set(), self.root, POLICY)
        self.assertTrue(any("is missing" in p for p in found), found)

    def test_changed_art_file_fails(self):
        url = write_blob(self.root, b"face")
        (self.root / gb.ART_DIR / url.rsplit("/", 1)[1]).write_bytes(b"different")
        write_snapshot(self.root, "v0.114.0", [url])
        self.provenance("v0.114.0")
        self.assertTrue(any("does not match" in p for p in gb.problems(set(), self.root, POLICY)))

    def test_current_data_without_snapshot_fails(self):
        write_snapshot(self.root, "v0.114.0")
        self.provenance("v0.115.0")
        found = gb.problems(set(), self.root, POLICY)
        self.assertTrue(any("v0.115.0" in p and "snapshot" in p for p in found), found)

    def test_unknown_ingested_builds_fails(self):
        write_snapshot(self.root, "v0.114.0")
        self.provenance("v0.114.0")
        self.assertTrue(any("cannot list" in p for p in gb.problems(None, self.root, POLICY)))

    def test_unversioned_build_fails(self):
        write_snapshot(self.root, "v0.114.0")
        self.provenance("v0.114.0")
        self.assertTrue(any("UNKNOWN" in p for p in gb.problems({"UNKNOWN"}, self.root, POLICY)))

    def test_art_urls_found_anywhere(self):
        self.assertEqual(gb.art_urls({"a": ["/game_art/x.webp", {"/game_art/y.webp": "/node_icons/z.png"}]}),
                         {"/game_art/x.webp", "/game_art/y.webp"})


class Snapshot(unittest.TestCase):
    def test_refuses_data_from_another_build(self):
        with tempfile.TemporaryDirectory() as t:
            t = Path(t)
            (t / "data_provenance.json").write_text(json.dumps({"gameVersion": "v0.114.0"}), encoding="utf-8")
            with mock.patch.object(gb, "snapshot_catalog", return_value={}), self.assertRaises(SystemExit):
                gb.snapshot_build("v0.115.0", root=t, out=t)

    def test_will_not_overwrite_a_different_snapshot_without_force(self):
        with tempfile.TemporaryDirectory() as t:
            t = Path(t)
            with mock.patch.object(gb, "snapshot_catalog", return_value={"a": 1}):
                gb.snapshot_build("v0.114.0", root=t, out=t)
            with mock.patch.object(gb, "snapshot_catalog", return_value={"a": 1}):
                gb.snapshot_build("v0.114.0", root=t, out=t)    # same content: fine
            with mock.patch.object(gb, "snapshot_catalog", return_value={"a": 2}):
                with self.assertRaises(SystemExit):
                    gb.snapshot_build("v0.114.0", root=t, out=t)
                gb.snapshot_build("v0.114.0", root=t, out=t, force=True)
            self.assertEqual(json.loads((t / gb.BUILDS_DIR / "v0.114.0.json").read_text())["catalog"], {"a": 2})


class SiteCatalogs(unittest.TestCase):
    def test_one_catalog_per_snapshot_and_an_index_naming_them(self):
        import build_site
        with tempfile.TemporaryDirectory() as t:
            t = Path(t)
            write_snapshot(t, "v0.114.0")
            write_snapshot(t, "v0.115.0")
            written, hashed = {}, {}

            def write_hashed(rel, content):
                hashed[rel] = rel.replace(".json", ".1234567890.json")
                written[hashed[rel]] = content
            with mock.patch.object(build_site, "_HERE", t), mock.patch.object(build_site, "HASHED", hashed), \
                    mock.patch("tools.game_builds.load_policy", return_value={"beta": ["v0.115.0"], "mappings": {}}):
                index = build_site.write_build_catalogs(write_hashed)
            self.assertEqual(index["builds"]["v0.114.0"]["catalog"], "catalog-v0.114.0.1234567890.json")
            self.assertTrue(index["builds"]["v0.115.0"]["beta"])
            self.assertEqual(index["latest"], "v0.114.0")
            self.assertIn("builds.1234567890.json", written)
            self.assertEqual(set(json.loads(written["catalog-v0.114.0.1234567890.json"])), {"cardFinal"})


if __name__ == "__main__":
    unittest.main()
