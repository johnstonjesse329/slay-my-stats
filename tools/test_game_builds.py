"""Tests for per-build game data:  python -m unittest tools/test_game_builds.py"""
import json
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import game_builds as gb


def ignored(rel: str, cwd: Path) -> bool:
    """git's answer for a path that may not exist: a `folder/` pattern only matches a missing folder when the
    path is asked for with its slash (a worktree without game_art)."""
    if rel in (gb.BUILDS_DIR, gb.ART_DIR):
        rel += "/"
    return subprocess.run(["git", "check-ignore", "-q", rel], cwd=cwd).returncode == 0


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
        gb_src = (Path(__file__).resolve().parent.parent / "js" / "game-builds.js").read_text(encoding="utf-8")
        has = gb_src[gb_src.index("function buildHasGameData"):gb_src.index("function loadGameData")]
        script = ("const DATA = {};\n%s\n%s\nconst cases = %s;\n"
                  "console.log(JSON.stringify(cases.map(([b, s]) => runCountsSince(b, s))));"
                  % (src[start:end], has, json.dumps(self.CASES)))
        out = subprocess.run([node, "-e", script], capture_output=True, text=True, check=True).stdout
        # no known-ID table, as the script has no build index: the version rule only, whatever
        # snapshots this checkout holds (the next test covers builds without game data)
        with mock.patch.object(handler, "_known", frozenset()):
            want = [True if s is None else handler.counts_since(b, s) for b, s in self.CASES]
        self.assertEqual(json.loads(out), want)


    def test_js_and_lambda_skip_builds_without_game_data(self):
        """A build with no snapshot or mapping, newer than the first snapshot, is not placed against a
        card's change history: the same in both."""
        import shutil
        import subprocess
        node = shutil.which("node")
        if not node:
            self.skipTest("node not installed")
        sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "infra" / "lambda" / "ingest"))
        import handler
        root = Path(__file__).resolve().parent.parent
        src = (root / "js" / "cards-page.js").read_text(encoding="utf-8")
        gb_src = (root / "js" / "game-builds.js").read_text(encoding="utf-8")
        has = gb_src[gb_src.index("function buildHasGameData"):gb_src.index("function loadGameData")]
        index = {"latest": "v0.114.0", "first": "v0.113.0", "builds": {"v0.113.0": {}, "v0.114.0": {}},
                 "mappings": {"v0.113.1": "v0.113.0"}}
        known = frozenset({"BUILD.v0.113.0", "BUILD.v0.114.0", "BUILD.v0.113.1"})
        builds = ["v0.112.0", "v0.113.0", "v0.113.1", "v0.114.0", "v0.115.0", "UNKNOWN"]
        script = ("const DATA = {gameBuilds: %s};\n%s\n%s\nconsole.log(JSON.stringify(%s.map(b => runCountsSince(b, 'v0.100.0'))));"
                  % (json.dumps(index), src[src.index("const buildNums"):src.index("// \"v0.113.0")], has,
                     json.dumps(builds)))
        out = json.loads(subprocess.run([node, "-e", script], capture_output=True, text=True, check=True).stdout)
        handler._known = known
        try:
            want = [handler.counts_since(b, "v0.100.0") for b in builds]
        finally:
            handler._known = None
        self.assertEqual(out, want)
        self.assertEqual(want, [True, True, True, True, False, False])

    def test_js_shows_all_players_for_the_lambdas_since_version(self):
        """The All players columns show, with the since-last-change box ticked, for totals the current Lambda
        writes (handler.SINCE_VERSION) and later ones, not for older ones."""
        import shutil
        import subprocess
        node = shutil.which("node")
        if not node:
            self.skipTest("node not installed")
        sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "infra" / "lambda" / "ingest"))
        import handler
        src = (Path(__file__).resolve().parent.parent / "js" / "cards-page.js").read_text(encoding="utf-8")
        const = re.search(r"^const CARDS_SINCE_MIN_VERSION = (\d+);", src, re.M)
        self.assertIsNotNone(const)
        self.assertLessEqual(int(const[1]), handler.SINCE_VERSION)
        start = src.index("function globalCardTallies")
        func = src[start:src.index("function renderCardsPage")]
        versions = [handler.SINCE_VERSION, handler.SINCE_VERSION + 1, None, 1]
        # A: never changed. B: changed, with runs since the change. C: changed, with none since.
        a, b, b_since, c = [1, 1, 0, 0, 2, 0], [9, 4, 0, 0, 20, 5], [3, 2, 0, 0, 8, 2], [6, 3, 0, 0, 7, 1]
        picks = {"X": {"cards": {"CARD.A": a, "CARD.B": b, "CARD.C": c}, "cardsSince": {"CARD.B": b_since}}}
        script = ("""const DATA = {cardLastChange: {"CARD.B": "v0.113.0", "CARD.C": "v0.113.0"}}, sharedActiveChar = "ALL";
const actPending = () => false, activeAct = () => 0;
const favTalliesAll = () => ({picks: %s});
let siteStatsForFavs, cardsSinceChange, cardsView = "rewards";
%s
%s
console.log(JSON.stringify([true, false].map(ticked => %s.map(v => {
  cardsSinceChange = ticked;
  siteStatsForFavs = v === null ? {pickSlots: 7, shopVersion: 1} : {pickSlots: 7, shopVersion: 1, sinceVersion: v};
  return globalCardTallies();
}))));""" % (json.dumps(picks), const[0], func, json.dumps(versions)))
        out = json.loads(subprocess.run([node, "-e", script], capture_output=True, text=True, check=True).stdout)
        def rewards(q):   # [offers, picks, wins picked, wins skipped]: no shop rows in these six-long lists
            return [q[4], q[0], q[1], q[5]]
        since = {"CARD.A": rewards(a), "CARD.B": rewards(b_since)}
        every = {"CARD.A": rewards(a), "CARD.B": rewards(b), "CARD.C": rewards(c)}
        self.assertEqual(out, [[since, since, None, None], [every] * 4])


class StatsVersionChecks(unittest.TestCase):
    """Class guard: a page that compares a stats version with a value the server no longer writes silently
    hides what it guards. Every such check in the site's JS has to pass for what handler.py writes now.
    When handler.SINCE_VERSION's counting rule changes, raise CARDS_SINCE_MIN_VERSION (js/cards-page.js) too."""
    FIELDS = "pickSlots|ascPickVersion|actPickVersion|eventsVersion|sinceVersion|offersVersion|givenVersion|shopVersion"
    CHECK = re.compile(r"\b(%s)\s*(===|!==|>=)\s*(\d+|[A-Za-z_]\w*)" % FIELDS)

    @classmethod
    def checks(cls, sources, server):
        """([(file, line, field)] found, ["file:line: why"] that the server's value does not pass)."""
        consts = {name: int(n) for text in sources.values()
                  for name, n in re.findall(r"^\s*const (\w+)\s*=\s*(\d+)\s*;", text, re.M)}
        found, bad = [], []
        for path, text in sources.items():
            for line, row in enumerate(text.splitlines(), 1):
                for field, op, raw in cls.CHECK.findall(row):
                    found.append((path, line, field))
                    want = int(raw) if raw.isdigit() else consts.get(raw)
                    have = server.get(field)
                    if want is None or have is None or not (have >= want if op == ">=" else have == want):
                        bad.append(f"{path}:{line}: {field} {op} {raw}, the server writes {have}")
        return found, bad

    @staticmethod
    def server():
        sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "infra" / "lambda" / "ingest"))
        import handler
        return {**handler.empty_acts(), **handler.empty_stats()}

    def test_every_check_passes_for_what_the_server_writes(self):
        root = Path(__file__).resolve().parent.parent
        sources = {p.relative_to(root).as_posix(): p.read_text(encoding="utf-8")
                   for folder in ("js", "site") for p in sorted((root / folder).glob("*.js"))}
        found, bad = self.checks(sources, self.server())
        self.assertEqual(bad, [])
        # The known ones, so a scan that stops matching fails.
        self.assertLessEqual({("js/cards-page.js", "pickSlots"), ("js/cards-page.js", "sinceVersion"),
                              ("js/cards-page.js", "ascPickVersion"), ("js/relics-page.js", "pickSlots"),
                              ("js/cards-page.js", "givenVersion"), ("js/cards-page.js", "shopVersion"), ("js/events-page.js", "eventsVersion"), ("js/render-helpers.js", "actPickVersion")},
                             {(path, field) for path, _, field in found})

    def test_a_stale_check_is_named(self):
        sample = {"js/x.js": "const MIN = 99;\n"
                             "if (s.sinceVersion !== 1) return null;\n"
                             "if (!(s.sinceVersion >= MIN)) return null;\n"
                             "const ok = s.offersVersion === 3;\n"
                             "if (s.pickSlots >= UNDEFINED) return;\n"}
        _, bad = self.checks(sample, self.server())
        self.assertEqual([b.split(": ")[0] for b in bad], ["js/x.js:2", "js/x.js:3", "js/x.js:4", "js/x.js:5"])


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


def choice_js():
    """site/boot.js catalogChoice, the rule js/game-builds.js calls, with a window to hang it on."""
    boot = (Path(__file__).resolve().parent.parent / "site" / "boot.js").read_text(encoding="utf-8")
    return "const window = {};\n" + boot[boot.index("window.catalogChoice = function"):boot.index("// end catalogChoice")]


class JsMatchesPython(unittest.TestCase):
    """js/game-builds.js picks a run's catalog with the same rule as resolve()."""

    def test_same_choice_for_every_case(self):
        import shutil
        import subprocess
        node = shutil.which("node")
        if not node:
            self.skipTest("node not installed")
        index = gb.make_index(["v0.111.0", "v0.113.0", "v0.114.0", "v0.115.0"],
                              {"beta": ["v0.115.0"], "mappings": {"v0.114.1": "v0.114.0"}},
                              {b: f"catalog-{b}.json" for b in ("v0.111.0", "v0.113.0", "v0.114.0", "v0.115.0")},
                              None, {"v0.111.0": {"artFrom": "v0.114.0", "artApprox": True},
                                     "v0.113.0": {"artFrom": "v0.114.0", "artApprox": False}})
        cases = ["v0.113.0", "v0.111.0", "v0.114.0", "v0.115.0", "v0.114.1", "v0.98.2", "v0.200.0", "UNKNOWN"]
        src = (Path(__file__).resolve().parent.parent / "js" / "game-builds.js").read_text(encoding="utf-8")
        script = "\n".join([f"const DATA = {{gameBuilds: {json.dumps(index)}, builds: []}};", choice_js(), src,
                            f"console.log(JSON.stringify({json.dumps(cases)}.map(b => gameDataFor(b))));"])
        out = subprocess.run([node, "-e", script], capture_output=True, text=True, check=True).stdout
        got = json.loads(out)
        for build, g in zip(cases, got):
            want, approximate = gb.resolve(index, build)
            self.assertEqual((g["build"], g["approximate"]), (want, approximate), build)
            self.assertEqual(g["file"], index["builds"][want]["catalog"], build)


class DefaultCatalog(unittest.TestCase):
    """build_site.py fails when catalog.json's game data is not that of the build it is stamped with."""

    def test_stamped_catalog_must_match(self):
        sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
        import build_site
        versioned = {k: {k: 1} for k in gb.FIELDS}
        build_site.check_default_catalog({**versioned, "gameBuild": "v1", "other": 2}, versioned)
        for field in gb.FIELDS:
            with self.assertRaises(SystemExit, msg=field):
                build_site.check_default_catalog({**versioned, "gameBuild": "v1", field: {}}, versioned)


class Guard(unittest.TestCase):
    def setUp(self):
        self._t = tempfile.TemporaryDirectory()
        self.root = Path(self._t.name)
        self.addCleanup(self._t.cleanup)
        # the top-level manifest has its own tests (TopLevel)
        patcher = mock.patch.object(gb, "manifest_problems", return_value=[])
        patcher.start()
        self.addCleanup(patcher.stop)

    def provenance(self, version):
        (self.root / "data_provenance.json").write_text(json.dumps({"gameVersion": version}), encoding="utf-8")

    def test_clean(self):
        url = write_blob(self.root, b"face")
        write_snapshot(self.root, "v0.114.0", [url])
        self.provenance("v0.114.0")
        self.assertEqual(gb.problems({"v0.114.0", "v0.111.1", "v0.98.2"}, self.root, POLICY, tracked=self.root), [])

    def test_ingested_build_without_catalog_or_mapping_only_warns(self):
        write_snapshot(self.root, "v0.114.0")
        self.provenance("v0.114.0")
        found = gb.problems({"v0.114.1", "v0.115.0"}, self.root, POLICY, tracked=self.root)
        self.assertEqual(found, [])
        warned = []
        gb.problems({"v0.114.1": 7, "v0.115.0": 2}, self.root, POLICY, tracked=self.root, warnings=warned)
        self.assertEqual(len(warned), 1)
        self.assertIn("v0.114.1 (7 runs)", warned[0])
        self.assertIn("v0.115.0 (2 runs)", warned[0])

    def test_approved_mapping_satisfies_it(self):
        write_snapshot(self.root, "v0.114.0")
        self.provenance("v0.114.0")
        policy = {"beta": [], "mappings": {"v0.114.1": "v0.114.0"}}
        self.assertEqual(gb.problems({"v0.114.1"}, self.root, policy, tracked=self.root), [])

    def test_mapping_to_a_missing_snapshot_fails(self):
        write_snapshot(self.root, "v0.114.0")
        self.provenance("v0.114.0")
        policy = {"beta": [], "mappings": {"v0.114.1": "v0.200.0"}}
        self.assertTrue(any("v0.200.0" in p for p in gb.problems({"v0.114.1"}, self.root, policy, tracked=self.root)))

    def test_missing_art_file_fails(self):
        write_snapshot(self.root, "v0.114.0", [gb.ART_URL_PREFIX + "0123456789abcdef0123.webp"])
        self.provenance("v0.114.0")
        found = gb.problems(set(), self.root, POLICY, tracked=self.root)
        self.assertTrue(any("is missing" in p for p in found), found)

    def test_changed_art_file_fails(self):
        url = write_blob(self.root, b"face")
        (self.root / gb.ART_DIR / url.rsplit("/", 1)[1]).write_bytes(b"different")
        write_snapshot(self.root, "v0.114.0", [url])
        self.provenance("v0.114.0")
        self.assertTrue(any("does not match" in p for p in gb.problems(set(), self.root, POLICY, tracked=self.root)))

    def test_current_data_without_snapshot_fails(self):
        write_snapshot(self.root, "v0.114.0")
        self.provenance("v0.115.0")
        found = gb.problems(set(), self.root, POLICY, tracked=self.root)
        self.assertTrue(any("v0.115.0" in p and "snapshot" in p for p in found), found)

    def test_unknown_ingested_builds_fails(self):
        write_snapshot(self.root, "v0.114.0")
        self.provenance("v0.114.0")
        self.assertTrue(any("cannot list" in p for p in gb.problems(None, self.root, POLICY, tracked=self.root)))

    def test_unversioned_build_warns(self):
        write_snapshot(self.root, "v0.114.0")
        self.provenance("v0.114.0")
        warned = []
        self.assertEqual(gb.problems({"UNKNOWN"}, self.root, POLICY, tracked=self.root, warnings=warned), [])
        self.assertIn("UNKNOWN", warned[0])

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


class TopLevel(unittest.TestCase):
    """The top-level game data is always the newest stable snapshot."""

    def setUp(self):
        self._t = tempfile.TemporaryDirectory()
        self.root = Path(self._t.name)
        self.addCleanup(self._t.cleanup)

    def make(self, build, card="a", face=b"face"):
        """A complete snapshot of `build` (data files + one art file), as snapshot_toplevel stores it."""
        prov = json.dumps({"gameVersion": build})
        text = {"card_data.json": json.dumps({"CARD.X": card}), "relic_data.json": "{}",
                "potion_data.json": "{}", "data_provenance.json": prov}
        url = write_blob(self.root, face)
        write_snapshot(self.root, build, toplevel={"text": text, "art": {"card_final/CARD.X.webp": url}})

    def put_top(self, build):
        """Lay the top level out by hand as `build` would have it, bypassing materialise."""
        snap = json.loads((self.root / gb.BUILDS_DIR / f"{build}.json").read_text())
        for n, t in snap["toplevel"]["text"].items():
            (self.root / n).write_text(t, encoding="utf-8")
        for rel, url in snap["toplevel"]["art"].items():
            (self.root / rel).parent.mkdir(parents=True, exist_ok=True)
            (self.root / rel).write_bytes((self.root / gb.ART_DIR / url.split("/")[-1]).read_bytes())

    def test_newest_stable_skips_beta_and_orders_by_version(self):
        for b in ("v0.9.0", "v0.114.0", "v0.115.0"):
            self.make(b)
        self.assertEqual(gb.newest_stable(self.root, {"beta": ["v0.115.0"], "mappings": {}}), "v0.114.0")
        self.assertEqual(gb.newest_stable(self.root, POLICY), "v0.115.0")

    def test_materialise_restores_stable_files_and_removes_extras(self):
        self.make("v0.114.0", card="old", face=b"old face")
        self.make("v0.115.0", card="new", face=b"new face")
        policy = {"beta": ["v0.115.0"], "mappings": {}}
        self.put_top("v0.115.0")                      # a beta refresh left its files on top
        (self.root / "card_final" / "CARD.NEW.webp").write_bytes(b"beta only")
        self.assertTrue(gb.manifest_problems(self.root, policy))
        build, written, removed = gb.materialise(self.root, policy)
        self.assertEqual((build, removed), ("v0.114.0", 1))
        self.assertEqual(json.loads((self.root / "card_data.json").read_text()), {"CARD.X": "old"})
        self.assertEqual((self.root / "card_final" / "CARD.X.webp").read_bytes(), b"old face")
        self.assertFalse((self.root / "card_final" / "CARD.NEW.webp").exists())
        self.assertEqual(gb.manifest_problems(self.root, policy), [])

    def test_guard_names_an_extra_and_a_changed_file(self):
        self.make("v0.114.0")
        self.put_top("v0.114.0")
        policy = POLICY
        self.assertEqual(gb.manifest_problems(self.root, policy), [])
        (self.root / "thumbs").mkdir()
        (self.root / "thumbs" / "stray.webp").write_bytes(b"x")
        (self.root / "card_data.json").write_text("{}", encoding="utf-8")
        found = " ".join(gb.manifest_problems(self.root, policy))
        self.assertIn("thumbs/stray.webp", found)
        self.assertIn("different: card_data.json", found)

    def test_removing_the_beta_flag_promotes_the_build(self):
        self.make("v0.114.0", card="old", face=b"old face")
        self.make("v0.115.0", card="new", face=b"new face")
        self.put_top("v0.114.0")
        beta = {"beta": ["v0.115.0"], "mappings": {}}
        self.assertEqual(gb.manifest_problems(self.root, beta), [])
        self.assertTrue(gb.manifest_problems(self.root, POLICY))   # un-flagged: the top level is stale
        self.assertEqual(gb.materialise(self.root, POLICY)[0], "v0.115.0")
        self.assertEqual(json.loads((self.root / "card_data.json").read_text()), {"CARD.X": "new"})
        self.assertEqual(gb.manifest_problems(self.root, POLICY), [])

    def test_promoting_an_incomplete_snapshot_fails_and_touches_nothing(self):
        self.make("v0.114.0")
        self.put_top("v0.114.0")
        write_snapshot(self.root, "v0.115.0")                        # no toplevel section
        before = gb.disk_manifest(self.root)
        with self.assertRaises(gb.IncompleteSnapshot):
            gb.materialise(self.root, POLICY)
        self.assertEqual(gb.disk_manifest(self.root), before)
        self.assertIn("v0.115.0", gb.manifest_problems(self.root, POLICY)[0])

    def test_missing_blob_is_incomplete(self):
        self.make("v0.114.0")
        for f in (self.root / gb.ART_DIR).iterdir():
            f.unlink()
        with self.assertRaises(gb.IncompleteSnapshot):
            gb.expected_manifest("v0.114.0", self.root)

    def test_known_ids_cover_a_beta_snapshot(self):
        write_snapshot(self.root, "v0.114.0")
        write_snapshot(self.root, "v0.115.0")
        for b, cid in (("v0.114.0", "CARD.OLD"), ("v0.115.0", "CARD.BETA_ONLY")):
            p = self.root / gb.BUILDS_DIR / f"{b}.json"
            d = json.loads(p.read_text())
            d["catalog"].update({"cardData": {cid: {}}, "relicData": {}})
            p.write_text(json.dumps(d))
        cards, _ = _snapshot_content_at(self.root)
        self.assertEqual(set(cards), {"CARD.OLD", "CARD.BETA_ONLY"})


def _snapshot_content_at(root):
    import build_known_ids
    with mock.patch.object(build_known_ids, "_ROOT", root):
        return build_known_ids.snapshot_content()


def write_cards(root: Path, build: str, cards: dict, relics: dict | None = None):
    (root / gb.BUILDS_DIR).mkdir(parents=True, exist_ok=True)
    body = {"build": build, "catalog": {"cardData": cards, "relicData": relics or {}}}
    (root / gb.BUILDS_DIR / f"{build}.json").write_text(json.dumps(body), encoding="utf-8")


class IdChanges(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        card = {"type": "Attack", "rarity": "Common", "energy": 1, "desc": "Deal 6."}
        write_cards(self.root, "v0.114.0", {"CARD.A": card, "CARD.B": card}, {"RELIC.R": {"title": "R", "rarity": "Rare", "desc": "x"}})
        write_cards(self.root, "v0.115.0", {"CARD.A": card, "CARD.B": {**card, "energy": 2}},
                    {"RELIC.R": {"title": "R", "rarity": "Rare", "desc": "y"}})

    def test_only_changed_ids_with_ranges(self):
        ch = gb.id_changes(self.root)
        self.assertEqual(sorted(ch), ["CARD.B", "RELIC.R"])
        self.assertEqual(ch["CARD.B"][1]["changed"], ["energy"])
        self.assertEqual((ch["CARD.B"][0]["from"], ch["CARD.B"][1]["from"]), ("v0.114.0", "v0.115.0"))

    def test_same_meaning_over_many_builds_is_one_range(self):
        card = {"type": "Attack", "energy": 1}
        for b in ("v0.114.0", "v0.115.0", "v0.116.0"):
            write_cards(self.root, b, {"CARD.A": card})
        write_cards(self.root, "v0.117.0", {"CARD.A": {**card, "energy": 0}})
        rs = gb.id_changes(self.root)["CARD.A"]
        self.assertEqual([(r["from"], r["to"]) for r in rs], [("v0.114.0", "v0.116.0"), ("v0.117.0", "v0.117.0")])

    def test_uncovered_change_is_listed_and_fails_the_guard(self):
        u = gb.uncovered_id_changes(self.root, tracked=self.root)
        self.assertEqual(sorted(u), ["CARD.B", "RELIC.R"])
        with mock.patch.object(gb, "manifest_problems", return_value=[]):
            found = gb.problems(set(), self.root, POLICY, tracked=self.root)
        self.assertTrue(any("CARD.B changed meaning" in p for p in found))

    def test_uncovered_change_into_a_beta_build_only_warns(self):
        beta = {"beta": ["v0.115.0"], "mappings": {}}
        warned = []
        with mock.patch.object(gb, "manifest_problems", return_value=[]):
            found = gb.problems(set(), self.root, beta, tracked=self.root, warnings=warned)
        self.assertFalse(any("changed meaning" in p for p in found))
        self.assertTrue(any("CARD.B changed meaning" in w for w in warned))
        self.assertTrue(any("RELIC.R changed meaning" in w for w in warned))

    def test_card_versions_entry_covers_it(self):
        (self.root / "card_versions.json").write_text(json.dumps({"CARD.B": "v0.115.0"}), encoding="utf-8")
        self.assertEqual(sorted(gb.uncovered_id_changes(self.root, tracked=self.root)), ["RELIC.R"])
        (self.root / "card_versions.json").write_text(json.dumps({"CARD.B": "v0.114.0"}), encoding="utf-8")
        self.assertIn("CARD.B", gb.uncovered_id_changes(self.root, tracked=self.root))   # an older rework is not this change

    def test_run_db_change_row_covers_it(self):
        notes = [(gb.build_key("v0.115.0"), "CARD.B", ""), (gb.build_key("v0.115.0"), None, "r")]
        self.assertEqual(gb.uncovered_id_changes(self.root, tracked=self.root, notes=notes), {})   # the relic matches by name


class IndexCarriesChanges(unittest.TestCase):
    def test_make_index_has_id_changes(self):
        self.assertEqual(gb.make_index(["v0.114.0"], POLICY, None, {"CARD.B": []})["id_changes"], {"CARD.B": []})
        self.assertEqual(gb.make_index([], POLICY)["id_changes"], {})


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


class DataOnly(unittest.TestCase):
    """Snapshots of builds whose art was never saved ("art": false)."""

    def setUp(self):
        self._t = tempfile.TemporaryDirectory()
        self.root = Path(self._t.name)
        self.addCleanup(self._t.cleanup)
        TopLevel.make(self, "v0.114.0")
        (self.root / "data").mkdir()
        card = {"CARD.X": {"type": "Attack", "pool": "SILENT", "rarity": "Common", "energy": 1, "desc": "d", "title": "X"}}
        for n, d in (("card_data.json", card), ("relic_data.json", {"RELIC.R": {"desc": "r", "imagePath": "relic_images/r.webp"}}),
                     ("potion_data.json", {"POTION.P": {"desc": "p", "imagePath": "potion_images/p.webp", "title": "P", "rarity": "Common"}})):
            (self.root / "data" / n).write_text(json.dumps(d), encoding="utf-8")
        gb.snapshot_data_only("v0.113.0", self.root / "data", self.root)

    def snap(self):
        return json.loads((self.root / gb.BUILDS_DIR / "v0.113.0.json").read_text(encoding="utf-8"))

    def test_snapshot_is_marked_and_has_no_images_or_toplevel(self):
        s = self.snap()
        self.assertIs(s["art"], False)
        self.assertNotIn("toplevel", s)
        self.assertNotIn("imagePath", s["catalog"]["relicData"]["RELIC.R"])
        self.assertEqual(s["catalog"]["cardChar"], {"CARD.X": "SILENT"})

    def test_incomplete_data_is_refused(self):
        (self.root / "data" / "potion_data.json").write_text("{}", encoding="utf-8")
        with self.assertRaises(SystemExit):
            gb.snapshot_data_only("v0.112.0", self.root / "data", self.root)

    def test_never_the_top_level(self):
        self.assertEqual(gb.newest_stable(self.root, POLICY), "v0.114.0")
        gb.snapshot_data_only("v0.116.0", self.root / "data", self.root)   # newer than every art build
        self.assertEqual(gb.newest_stable(self.root, POLICY), "v0.114.0")
        with self.assertRaises(gb.IncompleteSnapshot):
            gb.expected_manifest("v0.116.0", self.root)
        with self.assertRaises(gb.IncompleteSnapshot):
            gb.materialise(self.root, POLICY, build="v0.116.0")

    def test_guard_accepts_complete_data_only_and_names_incomplete(self):
        (self.root / "data_provenance.json").write_text(json.dumps({"gameVersion": "v0.114.0"}), encoding="utf-8")
        with mock.patch.object(gb, "manifest_problems", return_value=[]):
            self.assertEqual(gb.problems({"v0.113.0", "v0.114.0"}, self.root, POLICY, tracked=self.root, notes=[]), [])
            s = self.snap()
            s["catalog"]["potionData"] = {}
            (self.root / gb.BUILDS_DIR / "v0.113.0.json").write_text(json.dumps(s), encoding="utf-8")
            self.assertTrue(any("lacks potionData" in p for p in gb.problems({"v0.113.0"}, self.root, POLICY, tracked=self.root, notes=[])))

    def test_art_comes_from_the_nearest_art_build_and_is_never_tagged(self):
        self.assertEqual(gb.nearest_art("v0.113.0", self.root), "v0.114.0")
        self.assertEqual(gb.data_only_info(self.root)["v0.113.0"]["artFrom"], "v0.114.0")
        idx = gb.make_index(["v0.113.0", "v0.114.0"], POLICY, None, None, gb.data_only_info(self.root))
        self.assertEqual(idx["latest"], "v0.114.0")
        self.assertEqual(gb.resolve(idx, "v0.113.0"), ("v0.113.0", False))

    def test_compose_borrows_art_by_id(self):
        art = {"catalog": {"cardFinal": {"CARD.X": "/game_art/a.webp"}, "cardCoop": ["CARD.X"],
                           "relicData": {"RELIC.R": {"imagePath": "/game_art/r.webp"}}, "potionData": {}}}
        cat = gb.compose_catalog(self.snap(), art)
        self.assertEqual(cat["cardFinal"], {"CARD.X": "/game_art/a.webp"})
        self.assertEqual(cat["relicData"]["RELIC.R"]["imagePath"], "/game_art/r.webp")
        self.assertNotIn("imagePath", cat["potionData"]["POTION.P"])
        self.assertEqual(cat["cardCoop"], ["CARD.X"])

    def test_resolver_reads_it_exactly_and_lends_target_so_unchanged_cards_keep_their_version(self):
        import game_data_resolver as gdr
        card = {"type": "Attack", "pool": "SILENT", "rarity": "Common", "energy": 1, "desc": "d", "title": "X"}
        top = json.loads((self.root / gb.BUILDS_DIR / "v0.114.0.json").read_text(encoding="utf-8"))
        top["catalog"]["cardData"] = {"CARD.X": dict(card)}
        top["toplevel"]["text"]["card_game_data.json"] = json.dumps({"Cards": [{"Entry": "X", "Target": "AnyEnemy"}]})
        (self.root / gb.BUILDS_DIR / "v0.114.0.json").write_text(json.dumps(top), encoding="utf-8")
        rs = gdr.Resolver(self.root, POLICY)
        a, b = rs.resolve("v0.113.0", "card", "CARD.X"), rs.resolve("v0.114.0", "card", "CARD.X")
        self.assertEqual((a.outcome, a.resolved_build), ("exact", "v0.113.0"))
        self.assertEqual(a.version, b.version)
        self.assertEqual(rs.resolve("v0.113.0", "card", "CARD.NOPE").outcome, "missing_id")


class RootClassification(unittest.TestCase):
    def test_tracked_and_ignored_inputs_match_git(self):
        """gb.TRACKED_INPUTS are tracked, gb.IGNORED_INPUTS are ignored: a deploy reads the first from the
        commit's export and the second from the main checkout, so a mix-up here is the bug."""
        self.assertEqual([r for r in gb.TRACKED_INPUTS if ignored(r, gb.ROOT)], [])
        self.assertEqual([r for r in gb.IGNORED_INPUTS if not ignored(r, gb.ROOT)], [])

    def test_a_folder_that_is_not_there_is_still_classified(self):
        with tempfile.TemporaryDirectory() as d:
            subprocess.run(["git", "init", "-q", d], check=True, capture_output=True)
            (Path(d) / ".gitignore").write_text(f"{gb.ART_DIR}/\n", encoding="utf-8")
            self.assertTrue(ignored(gb.ART_DIR, Path(d)))
            self.assertFalse(ignored(gb.BUILDS_DIR, Path(d)))

    def test_a_data_root_without_the_tracked_files_passes_with_the_commits_copy(self):
        """The deploy bug: root (ignored data, the main checkout on an old branch) has no card_versions.json."""
        import build_card_versions as bcv
        with tempfile.TemporaryDirectory() as d, tempfile.TemporaryDirectory() as t:
            root, tracked = Path(d), Path(t)
            (root / gb.BUILDS_DIR).mkdir()
            for build, energy in (("v0.1.0", 1), ("v0.2.0", 2)):   # CARD.A changes: card_versions.json is not empty
                snap = {"build": build, "catalog": {"cardData": {"CARD.A": {"title": "A", "energy": energy}}, "relicData": {}}}
                (root / gb.BUILDS_DIR / f"{build}.json").write_text(json.dumps(snap), encoding="utf-8")
            policy = {"beta": [], "mappings": {}}
            want = bcv.compute(root, None, {}, policy=policy)
            (tracked / "card_versions.json").write_text(json.dumps(bcv.flat(want)))
            (tracked / bcv.CHANGES_FILE).write_text(json.dumps(want))
            self.assertFalse((root / "card_versions.json").exists())
            found = gb.problems(set(), root, policy, tracked=tracked, top_level=False)
            self.assertEqual([f for f in found if "card_versions" in f or "patch-change" in f], [])
            found = gb.problems(set(), root, policy, tracked=root, top_level=False)   # the old mix-up
            self.assertTrue([f for f in found if "card_versions" in f], found)


if __name__ == "__main__":
    unittest.main()
