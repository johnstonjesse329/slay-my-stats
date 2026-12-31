"""tools/extract_game_ids.py and tools/build_run_ids.py, on a made-up source tree and data folder.

    infra\\.venv\\Scripts\\python.exe -m pytest tools/test_extract_game_ids.py
"""
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

import build_run_ids  # noqa: E402
import extract_game_ids as e  # noqa: E402


def cs(core, rel, text):
    path = core / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def test_slugify_matches_the_games():
    assert [e.slugify(n) for n in ("StrikeIronclad", "BattlewornDummyEventV1Encounter", "TheABC", "MagicModel")] == [
        "STRIKE_IRONCLAD", "BATTLEWORN_DUMMY_EVENT_V1_ENCOUNTER", "THE_A_B_C", "MAGIC_MODEL"]


def test_ids_follow_the_class_chain_and_a_repeated_name(tmp_path):
    cs(tmp_path, "Models/RelicModel.cs", "public abstract class RelicModel : AbstractModel\n{\n}")
    cs(tmp_path, "Models/EventModel.cs", "public abstract class EventModel : AbstractModel\n{\n}")
    cs(tmp_path, "Models/AncientEventModel.cs", "public abstract class AncientEventModel : EventModel\n{\n}")
    cs(tmp_path, "Models/Relics/LostWisp.cs", "public sealed class LostWisp : RelicModel\n{\n}")
    cs(tmp_path, "Models/Events/LostWisp.cs", "public sealed class LostWisp : EventModel\n{\n}")
    cs(tmp_path, "Models/Events/Neow.cs", "public sealed class Neow : AncientEventModel\n{\n}")
    cs(tmp_path, "Models/Relics/Mocks/MockRelic.cs", "public sealed class MockRelic : RelicModel\n{\n}")
    cs(tmp_path, "Saves/Migrations/Shared/Renames.cs", 'x = { ["CARD.OLD"] = "CARD.NEW" };')
    got = e.declared_ids(tmp_path)
    assert got["RELIC"] == {"RELIC.LOST_WISP"}
    assert got["EVENT"] == {"EVENT.LOST_WISP", "EVENT.NEOW"}
    assert got["CARD"] == {"CARD.OLD", "CARD.NEW"}


def full():
    return {k: {f"{k}.X"} for k in e.KINDS}


def test_an_empty_kind_stops_the_extraction_and_old_ids_are_kept(tmp_path):
    out = tmp_path / "game_ids.json"
    with pytest.raises(SystemExit, match="ACT"):
        e.write({**full(), "ACT": set()}, "v1.0.0", out)
    e.write(full(), "v1.0.0", out)
    got = e.write({**full(), "ACT": {"ACT.Y"}}, "v1.0.1", out)
    assert got["ACT"] == ["ACT.X", "ACT.Y"]


def made_up_root(tmp_path, ids, build="v1.0.0"):
    (tmp_path / "game_ids.json").write_text(json.dumps({"build": build, "ids": ids}), encoding="utf-8")
    for name in build_run_ids.DATA_FILES:
        (tmp_path / name).write_text(json.dumps({"POTION.FROM_DATA": {}} if name == "potion_data.json" else {}),
                                     encoding="utf-8")
    (tmp_path / "game_builds").mkdir()
    (tmp_path / "game_builds" / "v1.0.0.json").write_text(
        json.dumps({"catalog": {"relicData": {"RELIC.FROM_SNAPSHOT": {}}}}), encoding="utf-8")
    return tmp_path


def listed():
    return {k: sorted(v) for k, v in full().items()}


def test_the_table_holds_every_source(tmp_path):
    got = set(build_run_ids.load(made_up_root(tmp_path, listed())))
    assert {"ACT.X", "POTION.FROM_DATA", "RELIC.FROM_SNAPSHOT", "CARD.CARVE_REALITY", "CARD.SCARE"} <= got


@pytest.mark.parametrize("ids, build, why", [
    ({**listed(), "MONSTER": []}, "v1.0.0", "MONSTER"),
    ({k: v for k, v in listed().items() if k != "ACT"}, "v1.0.0", "ACT"),
    (listed(), "v0.9.0", "older than the newest snapshot"),
])
def test_a_bad_extraction_fails_the_build(tmp_path, ids, build, why):
    with pytest.raises(ValueError, match=why):
        build_run_ids.load(made_up_root(tmp_path, ids, build))


def test_the_real_source_reproduces_the_data_files_ids():
    from pck_root import find_pck_root
    core, root = find_pck_root() / "src" / "Core", e.ROOT
    if not (core / "Models").is_dir() or not (root / "card_data.json").is_file():
        pytest.skip("needs the decompiled game and the game data")
    derived = {i for ids in e.declared_ids(core).values() for i in ids}
    data = set()
    for name in build_run_ids.DATA_FILES:
        data |= build_run_ids.ids_in(json.loads((root / name).read_text(encoding="utf-8")))
    assert {i for i in data - derived if ".MOCK_" not in i} == set()
    assert not [i for i in derived | data if "-" in i]   # so a "-" namespace is a mod's
