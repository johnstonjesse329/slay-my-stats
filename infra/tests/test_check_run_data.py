"""tools/check_run_data.py: runs with an empty or missing character are listed, the rest pass."""
import gzip
import importlib.util
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
# Loaded by path, as test_check_styles does, so tools/ stays off sys.path.
_spec = importlib.util.spec_from_file_location("check_run_data", REPO / "tools" / "check_run_data.py")
crd = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(crd)


def write(path, doc):
    path.parent.mkdir(parents=True, exist_ok=True)
    with gzip.open(path, "wt", encoding="utf-8") as f:
        json.dump(doc, f)


class T(unittest.TestCase):
    def profile(self, root, runs):
        write(root / "bob.json.gz", {"name": "Bob", "months": {"2026-11": [r["ts"] for r in runs]}})
        write(root / "bob" / "2026-11.json.gz", {"runs": runs})

    def test_has_character(self):
        self.assertTrue(crd.has_character({"char": "IRONCLAD"}))
        for run in ({"char": ""}, {"char": "  "}, {}, {"char": None}, {"char": 3}, None):
            self.assertFalse(crd.has_character(run))

    def test_reports_empty_and_missing(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            self.profile(root, [{"ts": 1, "char": "FOOL"}, {"ts": 2, "char": ""}, {"ts": 3}])
            scanned, bad, _ = crd.scan([root])
        self.assertEqual(scanned, 3)
        self.assertEqual([(b[0], b[2], b[3]) for b in bad], [("bob", 2, ""), ("bob", 3, "<missing>")])

    def test_exit_codes(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            self.profile(root, [{"ts": 1, "char": "FOOL"}])
            self.assertEqual(crd.main([str(root)]), 0)
            self.profile(root, [{"ts": 1, "char": "FOOL"}, {"ts": 2, "char": ""}])
            self.assertEqual(crd.main([str(root / "bob.json.gz")]), 1)   # a profile file finds its month folder
            self.assertEqual(crd.main([str(root / "bob" / "2026-11.json.gz")]), 1)   # a month file alone
            self.assertEqual(crd.main([str(root / "nothing.json.gz")]), 2)

    def test_index_files_are_not_profiles(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            write(root / "_index.json.gz", {"players": []})
            self.assertEqual(crd.scan([root]), (0, [], {}))


KNIGHTS = """
	public override IReadOnlyList<string> Slots => new global::_003C_003Ez__ReadOnlyArray<string>(new string[3] { "first", "second", "third" });

	protected override IReadOnlyList<(MonsterModel, string?)> GenerateMonsters()
	{
		return new global::_003C_003Ez__ReadOnlyArray<(MonsterModel, string)>(new(MonsterModel, string)[3]
		{
			(ModelDb.Monster<FlailKnight>().ToMutable(), "first"),
			(ModelDb.Monster<SpectralKnight>().ToMutable(), "second"),
			(ModelDb.Monster<MagiKnight>().ToMutable(), "third")
		});
	}
}
"""


class SlotTable(unittest.TestCase):
    """encounter_slots.json (tools/derive_encounter_slots.py): which monster stands in each slot."""

    def test_extractor_reads_knights_elite(self):
        sys.path.insert(0, str(REPO / "tools"))
        try:
            import derive_encounter_slots as des
        except Exception as exc:   # no decompile on this machine: the committed table is still tested below
            self.skipTest(f"extractor needs the decompile: {exc}")
        finally:
            sys.path.remove(str(REPO / "tools"))
        _, table = des.parse_encounter(KNIGHTS)
        self.assertEqual(table, {"first": ["MONSTER.FLAIL_KNIGHT"], "second": ["MONSTER.SPECTRAL_KNIGHT"],
                                 "third": ["MONSTER.MAGI_KNIGHT"]})

    def test_committed_table_has_knights_elite(self):
        doc = json.loads((REPO / "encounter_slots.json").read_text(encoding="utf-8"))
        self.assertEqual(doc["slots"]["KNIGHTS_ELITE"],
                         {"first": ["MONSTER.FLAIL_KNIGHT"], "second": ["MONSTER.SPECTRAL_KNIGHT"],
                          "third": ["MONSTER.MAGI_KNIGHT"]})
        self.assertEqual(doc["names"]["MONSTER.FLAIL_KNIGHT"], "Flail Knight")

    def test_every_slot_in_local_data_maps(self):
        root = Path(os.environ.get("SMS_LOCAL_USERS") or REPO / "local_data" / "users")
        if not root.is_dir():
            self.skipTest("no local profiles")
        _, _, unmapped = crd.scan([root])
        self.assertEqual(unmapped, {}, "slot ids missing from encounter_slots.json; run tools/derive_encounter_slots.py")


if __name__ == "__main__":
    unittest.main()
