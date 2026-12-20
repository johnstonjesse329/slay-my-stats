import contextlib
import gzip
import io
import json
import random
import sys
import tempfile
import unittest

import numpy as np
from pathlib import Path
from unittest import mock

import test_benchmark  # noqa: F401 -- sets up the import path

HERE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE / "lambda" / "pick_model"))
sys.path.insert(0, str(HERE))
import train  # noqa: E402
from threadpoolctl import threadpool_limits  # noqa: E402

_LIMIT = None


def setUpModule():
    # These fits are tiny: OpenMP's thread start-up costs more than the work, so one thread is about twice as
    # fast. Every fit in this file (and the determinism check) runs under the same limit; it is lifted after.
    global _LIMIT
    _LIMIT = threadpool_limits(limits=1)


def tearDownModule():
    _LIMIT.unregister()

# [type, rarity, cost, kind, makes, uses]
CARDS = {"cards": {
    "CARD.STRIKE": [1, 1, 1, 3, [], []], "CARD.DEFEND": [2, 1, 1, 1, [], []],
    "CARD.A": [1, 2, 1, 3, ["x"], []], "CARD.B": [2, 2, 1, 1, [], ["x"]], "CARD.C": [3, 4, 2, 0, ["y"], ["x"]],
    "CARD.D": [2, 3, 0, 2, [], ["y"]], "CARD.E": [1, 3, 2, 3, ["x"], ["y"]]},
    "generic": ["power:Strength"]}
IDS = [c for c in CARDS["cards"] if c not in ("CARD.STRIKE", "CARD.DEFEND")]


def screens(n_runs, seed=1):
    rnd = random.Random(seed)
    runs = []
    for i in range(n_runs):
        deck = [["CARD.STRIKE", 0]] * 4 + [["CARD.DEFEND", 0]] * 4
        shown = []
        for floor in range(2, 12, 2):
            offer = rnd.sample(IDS, 3)
            took = rnd.choice(offer + [None])
            shown.append({"act": 1 + floor // 8, "floor": floor, "deck": list(deck),
                          "offered": [[c, 0, c == took] for c in offer]})
            if took:
                deck = deck + [[took, 0]]
        runs.append({"run": f"r{i}", "character": rnd.choice(["FOOL", "SILENT"]), "ascension": rnd.randint(0, 8),
                     "build": "v0.113.1", "wt": rnd.choice([1, 2]), "screens": shown})
    return {"v": 1, "built": 1796256000, "runs": runs}


class FakeS3:
    def __init__(self, objects):
        self.objects = objects
        self.puts = []
        self.exceptions = mock.Mock(NoSuchKey=KeyError)

    def get_object(self, Bucket, Key):
        if Key not in self.objects:
            raise KeyError(Key)
        return {"Body": io.BytesIO(self.objects[Key])}

    def put_object(self, **kw):
        self.puts.append(kw)


class Trainer(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.model, cls.held = train.train(screens(16), CARDS)

    def test_file_shape(self):
        m = self.model
        for key in ("v", "built", "runs", "features", "skipFeatures", "chars", "generic", "rare", "basic", "cards", "prior",
                    "card", "skip", "sure", "gate", "bar", "minScreens"):
            self.assertIn(key, m)
        self.assertEqual((m["v"], m["built"], m["runs"], m["bar"], m["minScreens"]), (1, 1796256000, 16, 0.66, 10))
        self.assertEqual(m["cards"], CARDS["cards"])
        self.assertEqual(set(m["prior"]["tables"]), {"p_card", "p_card_act", "p_card_fit"})

    def test_trees_walk_in_bounds(self):
        for part, n_features in (("card", len(train.FEAT)), ("skip", len(train.SFEAT))):
            trees = self.model[part]["trees"]
            self.assertEqual(len(trees), 250 if part == "card" else 200)
            for tree in trees:
                for feature, value, left, right in tree:
                    self.assertTrue(feature == -1 or 0 <= feature < n_features)
                    if feature != -1:
                        self.assertTrue(0 <= left < len(tree) and 0 <= right < len(tree))

    def test_gate_for_every_character(self):
        self.assertEqual(set(self.model["gate"]), set(train.CHARS))
        for g in self.model["gate"].values():
            self.assertEqual(len(g["pick"]), 2)
            self.assertEqual(len(g["skip"]), 2)

    def test_only_top_runs_are_scored(self):
        doc = screens(24)
        for r in doc["runs"][16:]:
            r["top"] = False  # Mid wins: trained on, never checked against
        cards = train.Cards(CARDS)
        df, names = train.build_rows(doc["runs"], cards, cards.g)
        top = np.array([r.get("top", True) for r in doc["runs"]])
        pc, ps = train.held_out(df, names, top)
        scored = df.c["top"].astype(bool)
        self.assertTrue((pc[~scored] == 0).all())
        self.assertTrue((pc[scored] > 0).all())
        self.assertEqual(set(ps), set(df.c["screen"][scored].tolist()))

    def test_same_input_same_file(self):
        again, _ = train.train(screens(16), CARDS)
        self.assertEqual(train.encode(again), train.encode(self.model))


class Handler(unittest.TestCase):
    def run_handler(self, objects, cards=True):
        s3 = FakeS3(objects)
        boto3 = mock.Mock()
        boto3.client.return_value = s3
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "pick_cards.json"
            if cards:
                path.write_text(json.dumps(CARDS), encoding="utf-8")
            with mock.patch.dict(sys.modules, {"boto3": boto3}), mock.patch.dict("os.environ", {"DATA_BUCKET": "b"}),                     mock.patch.object(train, "CARDS_FILE", path), contextlib.redirect_stdout(io.StringIO()) as out:
                train.handler({}, None)
        return s3, out.getvalue()

    @staticmethod
    def packed(doc):
        return gzip.compress(json.dumps(doc).encode())

    def test_publishes_the_picks_file(self):
        s3, out = self.run_handler({train.SCREENS_KEY: self.packed(screens(31))})
        built = json.loads(gzip.decompress(s3.puts[0]["Body"]))["built"]
        self.assertEqual([p["Key"] for p in s3.puts], [f"cache/pick-models/{built}.json.gz", "mod/v1/picks.json.gz"])
        self.assertEqual(s3.puts[0]["Body"], s3.puts[1]["Body"])  # the archive is the same bytes
        put = s3.puts[1]
        self.assertEqual((put["ContentType"], put["ContentEncoding"], put["CacheControl"]),
                         ("application/json", "gzip", "public, max-age=3600"))
        self.assertEqual(json.loads(gzip.decompress(put["Body"]))["runs"], 31)
        log = json.loads(out.strip().splitlines()[-1])
        self.assertEqual((log["pick_model"], log["runs"]), ("published", 31))
        self.assertIn("gate", log)
        model = json.loads(gzip.decompress(put["Body"]))
        self.assertIn("likely", model["tiers"])
        self.assertEqual(set(model["tierRight"]), {"ALL", *train.CHARS})
        self.assertEqual(set(model["tierRight"]["ALL"]), {"3", "2", "1"})

    def test_too_few_runs_publishes_nothing(self):
        s3, out = self.run_handler({train.SCREENS_KEY: self.packed(screens(5))})
        self.assertEqual(s3.puts, [])
        self.assertIn("too few runs", out)

    def test_no_screens_file_publishes_nothing(self):
        s3, out = self.run_handler({})
        self.assertEqual(s3.puts, [])
        self.assertIn("no pick screens", out)

    def test_no_card_table_publishes_nothing(self):
        s3, out = self.run_handler({train.SCREENS_KEY: self.packed(screens(31))}, cards=False)
        self.assertEqual(s3.puts, [])
        self.assertIn("pick_cards.json", out)


class Stack(unittest.TestCase):
    """The suite doesn't synth the stack (it needs the account's context); this reads its source."""
    source = (HERE / "slay_my_stats" / "slay_my_stats_stack.py").read_text(encoding="utf-8")

    def test_function_layer_and_grants_are_declared(self):
        for text in ('"PickModelFunction"', '"PickModelLayer"', 'handler="train.handler"', "memory_size=2048",
                     'grant_read(pick_fn, "cache/pick-screens.json.gz")', 'grant_write(pick_fn, "mod/v1/picks.json.gz")',
                     "pick_fn.grant_invoke(benchmark_fn)", '"PICK_MODEL_FUNCTION"',
                     'grant_read_write(benchmark_fn, "cache/pick-screens.json.gz")'):
            self.assertIn(text, self.source)

    def test_both_bundles_carry_the_card_table(self):
        """The benchmark (ingest bundle) cuts the reward screens with it and the trainer reads it; the
        benchmark's bundle once had none, so no screens were saved and no model was published."""
        from slay_my_stats import slay_my_stats_stack as stack
        if not (stack.POWER_DATA.exists() and stack.CARD_DATA.exists()):
            self.skipTest("needs the local game data")
        for bundler in (stack._CopyIngestSources, stack._CopyPickSources):
            with tempfile.TemporaryDirectory() as tmp:
                self.assertTrue(bundler().try_bundle(tmp))
                cards = json.loads((Path(tmp) / "pick_cards.json").read_text(encoding="utf-8"))["cards"]
                self.assertGreater(len(cards), 100, bundler.__name__)

    def test_ingest_hash_covers_every_copied_source(self):
        """A file the ingest bundle copies but the hash skips would not redeploy the Lambda when only
        it changes (card_versions.json once did exactly that)."""
        from slay_my_stats import slay_my_stats_stack as stack
        copied = []
        real_copy = stack.shutil.copy
        def record(src, dst, *a, **k):
            copied.append(Path(src).resolve())
            return real_copy(src, dst, *a, **k)
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(stack.shutil, "copy", record):
            stack._CopyIngestSources().try_bundle(tmp)
        read = []
        real_read = Path.read_bytes
        def spy(self):
            read.append(self.resolve())
            return real_read(self)
        with mock.patch.object(Path, "read_bytes", spy):
            stack._ingest_asset_hash()
        self.assertTrue(copied)
        self.assertIn(stack.CARD_VERSIONS.resolve(), copied if stack.CARD_VERSIONS.exists() else [stack.CARD_VERSIONS.resolve()])
        missing = [str(c) for c in copied if c not in read]
        self.assertEqual(missing, [])
        # and the declared lists themselves, whether or not the optional files exist locally
        for src in (*stack.INGEST_COPIED_REQUIRED, *stack.INGEST_COPIED_OPTIONAL, *stack.INGEST_COPIED_TOOLS):
            if src.exists():
                self.assertIn(src.resolve(), read)

    def test_layer_requirements_are_pinned(self):
        from slay_my_stats import slay_my_stats_stack as stack
        self.assertTrue(all("==" in r for r in stack.PICK_LAYER_REQUIREMENTS))


if __name__ == "__main__":
    unittest.main()
