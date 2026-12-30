"""concoct_fingerprint.py: a copy of the sources matches, a one-line change to one is named and nothing added."""
import json
import os

import pytest

import concoct_fingerprint as cf


def sources(tmp_path):
    core = tmp_path / "Core"
    tmp_path.mkdir(exist_ok=True)
    for n, name in enumerate(cf.FILES):
        (core / name).parent.mkdir(parents=True, exist_ok=True)
        (core / name).write_bytes(f"class C{n}\n{{\n    int amount = 1;\n}}\n".encode())
    checked = tmp_path / "checked.json"
    checked.write_text(json.dumps({"versions": {"v1.0.0": cf.fingerprint(core)}}), encoding="utf-8")
    return core, checked


def install(tmp_path, version):
    game = tmp_path / "game"
    game.mkdir()
    (game / "release_info.json").write_text(json.dumps({"version": version}), encoding="utf-8")
    (game / "SlayTheSpire2.pck").write_bytes(b"")
    os.utime(game / "SlayTheSpire2.pck", (0, 0))
    return game


@pytest.fixture(autouse=True)
def recovered(tmp_path, monkeypatch):
    monkeypatch.setattr(cf.pck_root, "find_pck_root", lambda: tmp_path)


def sources_at_default(tmp_path):
    return sources(tmp_path / "src")


def run(core, checked, *more):
    return cf.main(["--checked", str(checked), *more])


def test_line_endings_indents_and_comments_do_not_matter_and_add_lists_the_installed_version(tmp_path):
    core, checked = sources_at_default(tmp_path)
    one = core / cf.FILES[0]
    one.write_bytes(b"/// <summary>doc</summary>\n" + one.read_bytes().replace(b"    ", b"\t").replace(b"\n", b"\r\n"))
    assert run(core, checked, "--add", "--game", str(install(tmp_path, "v1.1.0"))) == 0
    assert list(json.loads(checked.read_text(encoding="utf-8"))["versions"]) == ["v1.0.0", "v1.1.0"]


def test_a_one_line_change_fails_names_the_file_and_adds_nothing(tmp_path, capsys):
    core, checked = sources_at_default(tmp_path)
    before = checked.read_bytes()
    changed = core / "Models/Powers/ConcoctPower.cs"
    changed.write_bytes(changed.read_bytes().replace(b"amount = 1", b"amount = 2"))
    assert run(core, checked, "--add", "--game", str(install(tmp_path, "v1.1.0"))) == 1
    assert "Models/Powers/ConcoctPower.cs differs" in capsys.readouterr().out
    assert checked.read_bytes() == before


def test_a_decompile_older_than_the_installed_game_is_not_added(tmp_path):
    core, checked = sources_at_default(tmp_path)
    game = install(tmp_path, "v1.1.0")
    os.utime(core / cf.FILES[1], (0, 0))
    os.utime(game / "SlayTheSpire2.pck")
    assert run(core, checked, "--add", "--game", str(game)) == 1
    assert "v1.1.0" not in checked.read_text(encoding="utf-8")


def test_a_matching_decompile_with_the_installed_version_unlisted_asks_for_add(tmp_path, capsys):
    core, checked = sources_at_default(tmp_path)
    game = str(install(tmp_path, "v1.1.0"))
    assert run(core, checked, "--game", game) == 1
    assert "v1.1.0 is not listed: run --add." in capsys.readouterr().out
    assert run(core, checked, "--add", "--game", game) == 0
    assert "PARSER_VERSION" in capsys.readouterr().out
    assert run(core, checked, "--game", game) == 0


def test_a_listed_version_whose_code_changed_must_be_unlisted(tmp_path, capsys):
    core, checked = sources_at_default(tmp_path)
    changed = core / cf.FILES[0]
    changed.write_bytes(changed.read_bytes().replace(b"amount = 1", b"amount = 2"))
    assert run(core, checked, "--game", str(install(tmp_path, "v1.0.0"))) == 1
    out = capsys.readouterr().out
    assert "remove its entry" in out and "PARSER_VERSION" in out
    assert "stays with the attacker" not in out


def test_add_does_not_overwrite_a_listed_version(tmp_path, capsys):
    core, checked = sources_at_default(tmp_path)
    data = json.loads(checked.read_text(encoding="utf-8"))
    data["versions"]["v1.1.0"] = {**data["versions"]["v1.0.0"], cf.FILES[0]: "other"}
    checked.write_text(json.dumps(data), encoding="utf-8")
    before = checked.read_bytes()
    assert run(core, checked, "--add", "--game", str(install(tmp_path, "v1.1.0"))) == 1
    assert "already listed with different hashes" in capsys.readouterr().out
    assert checked.read_bytes() == before


def test_add_from_another_source_needs_the_version_named(tmp_path):
    core, checked = sources(tmp_path)
    before = checked.read_bytes()
    with pytest.raises(SystemExit) as stop:
        run(core, checked, "--source", str(core), "--add")
    assert stop.value.code == 2 and checked.read_bytes() == before
    assert run(core, checked, "--source", str(core), "--add", "--version", "v0.9.0") == 0
    assert "v0.9.0" in json.loads(checked.read_text(encoding="utf-8"))["versions"]
