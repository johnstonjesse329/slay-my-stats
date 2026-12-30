"""tools/compare_data.py over two tiny copies of the data store."""
import gzip
import json

import pytest

import compare_data as cd
import measured_diff

MONTH = "users/ann/2023-11.json.gz"
TIME = {"m": "2026-12-30T10:00:00+00:00"}
KEYS = (MONTH, "users/ann.json.gz", "users/_stats.json.gz", "telemetry/111/a.json.gz")


def docs():
    return {MONTH: {"runs": [{"ts": 1, "records": {"hit": {"n": 5}}, "measured": [{"floor": 2, "gained": 3}]},
                             {"ts": 2, "records": {"hit": {"n": 7}}}]},
            "users/ann.json.gz": {"runs": [{"ts": 1, "won": True}]},
            "users/_stats.json.gz": {"picks": {"CARD.X": [1, 0]}},
            "telemetry/111/a.json.gz": {"events": [1, 2]}}


def write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    data = json.dumps(value).encode()
    path.write_bytes(gzip.compress(data) if path.name.endswith(".gz") else data)


def copy(folder, content):
    for key, doc in content.items():
        write(folder / key, doc)
    write(folder / "listing.json", {key: 1 for key in content})
    return folder


@pytest.fixture
def sides(tmp_path):
    return copy(tmp_path / "old", docs()), copy(tmp_path / "new", docs())


def compare(sides, capsys, *extra, workers=1):
    code = cd.main([str(sides[0]), str(sides[1]), "--workers", str(workers), *extra])
    return code, capsys.readouterr().out


def change(sides, key, edit, side=1):
    doc = docs()[key]
    edit(doc)
    write(sides[side] / key, doc)


def test_identical_copies_pass(sides, capsys):
    code, out = compare(sides, capsys, workers=2)
    assert code == 0 and "4 file(s) compared" in out and "RESULT: PASS" in out


def test_raw_and_the_lists_are_not_compared(sides, capsys):
    write(sides[1] / "raw" / "111" / "x.ndjson", {"a": 1})
    write(sides[1] / "listing.json", {key: 2 for key in KEYS})
    assert compare(sides, capsys)[0] == 0


@pytest.mark.parametrize("edit, named", [
    (lambda d: d["runs"][1]["records"]["hit"].update(n=8), "month:runs[].records.hit.n  changed 1"),
    (lambda d: d["runs"].pop(), "month:runs[]  removed 1"),
    (lambda d: d["runs"][0].update(extra=None), "month:runs[].extra  added 1"),
    (lambda d: d["runs"][0]["records"]["hit"].update(n=5.0), "month:runs[].records.hit.n  changed 1"),
    (lambda d: d["runs"][0]["measured"][0].pop("gained"), "month:runs[].measured[].gained  removed 1"),
    (lambda d: d["runs"].reverse(), "month:runs.(order)  changed 1"),
], ids=["value", "run removed", "null field added", "int to float", "floor row", "order"])
def test_a_planted_difference_fails(sides, capsys, edit, named):
    change(sides, MONTH, edit)
    code, out = compare(sides, capsys)
    assert code == 1 and named in out and "RESULT: DIFFERENT" in out


def test_a_removed_and_an_added_file_fail(sides, capsys):
    (sides[1] / "users" / "_stats.json.gz").unlink()
    write(sides[1] / "listing.json", {k: 1 for k in KEYS if k != "users/_stats.json.gz"})
    write(sides[1] / "users" / "bob.json.gz", {"runs": []})
    write(sides[1] / "listing.json", {k: 1 for k in (*KEYS, "users/bob.json.gz") if k != "users/_stats.json.gz"})
    code, out = compare(sides, capsys)
    assert code == 1 and "users/_stats:(file)  removed 1" in out and "profile:(file)  added 1" in out


def test_a_file_kind_holds_no_name():
    assert [cd.kind(k) for k in (MONTH, "users/ann.json.gz", "users/ann/_seeds.json.gz", "users/_uploads/x_1.json.gz",
                                 "mod/v1/advice.0d8a51fb5d.json", "telemetry/111/a.json.gz")] == \
        ["month", "profile", "users/*/_seeds", "users/_uploads", "mod/advice", "telemetry"]


def test_rows_sharing_a_floor_are_all_compared(tmp_path, capsys):
    rows = [{"floor": 1, "picked": True}, {"floor": 1, "picked": False}]
    old = copy(tmp_path / "old", {MONTH: {"runs": [{"ts": 1, "offers": rows}]}})
    new = copy(tmp_path / "new", {MONTH: {"runs": [{"ts": 1, "offers": [{"floor": 1, "picked": False}, rows[1]]}]}})
    code, out = compare((old, new), capsys)
    assert code == 1 and "runs[].offers[].picked" in out
    a, b = ([{"floor": 1, "n": n}, {"floor": 1, "n": 2}] for n in (1, 9))
    assert list(measured_diff._diff(a, b, "measured")) == [("measured", a, b)]


def test_expected_differences_are_counted_apart(sides, capsys, tmp_path):
    change(sides, MONTH, lambda d: d["runs"][1]["records"]["hit"].update(n=8))
    change(sides, "users/_stats.json.gz", lambda d: d["picks"]["CARD.X"].__setitem__(0, 2))
    rows = tmp_path / "rows.jsonl"
    code, out = compare(sides, capsys, "--expect", r"month:runs\[\]\.records\..*", "--expect", "nothing:.*",
                        "--out", str(rows))
    assert code == 1 and "Expected differences: 1" in out and "Unexpected differences: 1" in out
    assert "--expect matched nothing: nothing:.*" in out and "users/_stats:picks.*[]" in out
    got = [json.loads(line) for line in rows.read_text().splitlines()]
    assert sorted((r["path"], r["expected"]) for r in got) == [("picks.CARD.X[0]", False),
                                                              ("runs[ts=2].records.hit.n", True)]
    code, out = compare(sides, capsys, "--expect", "month:.*", "--expect", "users/_stats:.*")
    assert code == 0 and "Expected differences: 2" in out


def test_part_of_a_name_does_not_expect_it(sides, capsys):
    change(sides, MONTH, lambda d: d["runs"].pop())
    assert compare(sides, capsys, "--expect", "month")[0] == 1


@pytest.mark.parametrize("listed", [None, b"not json", b"{}"], ids=["missing", "unreadable", "empty"])
def test_a_side_without_a_file_time_list_errors(sides, capsys, listed):
    path = sides[1] / "listing.json"
    path.unlink() if listed is None else path.write_bytes(listed)
    code, out = compare(sides, capsys)
    assert code == 2 and str(sides[1]) in out and "PASS" not in out


def test_a_snapshot_folder_with_a_manifest_is_read_from_data(tmp_path, capsys):
    for name in ("old", "new"):
        for key, doc in docs().items():
            write(tmp_path / name / "data" / key, doc)
        write(tmp_path / name / "manifest.json", {"objects": {k: TIME for k in (*KEYS, "raw/111/x.ndjson.gz")}})
    both = tmp_path / "old", tmp_path / "new"
    assert compare(both, capsys)[0] == 0
    for name in ("old", "new"):
        (tmp_path / name / "data" / MONTH).unlink()
    code, out = compare(both, capsys)
    assert code == 2 and f"NEW {MONTH}: listed in its file-time list" in out


def test_a_listed_file_missing_from_one_side_is_not_a_removal(sides, capsys):
    (sides[1] / MONTH).unlink()
    code, out = compare(sides, capsys)
    assert code == 2 and f"NEW {MONTH}" in out and "removed" not in out


@pytest.mark.parametrize("name, data", [(MONTH, b"\x1f\x8b broken"), (MONTH, gzip.compress(b"{not json")),
                                        ("users/notes.txt", b"hello")], ids=["gzip", "json", "type"])
def test_what_cannot_be_compared_exits_2_and_is_listed(sides, capsys, name, data):
    (sides[1] / name).write_bytes(data)
    code, out = compare(sides, capsys)
    assert code == 2 and name in out and "RESULT: INCOMPLETE" in out and "PASS" not in out


def test_the_same_broken_file_on_both_sides_is_not_a_pass(sides, capsys):
    for folder in sides:
        (folder / MONTH).write_bytes(b"\x1f\x8b broken")
    assert compare(sides, capsys)[0] == 2


def test_nothing_compared_is_not_a_pass(tmp_path, capsys):
    for name in ("old", "new"):
        write(tmp_path / name / "listing.json", {"raw/1/x.gz": 1})
    assert compare((tmp_path / "old", tmp_path / "new"), capsys)[0] == 2


def test_out_inside_a_side_is_refused(sides, capsys):
    code, out = compare(sides, capsys, "--out", str(sides[0] / "rows.jsonl"))
    assert code == 2 and not (sides[0] / "rows.jsonl").exists()


def listed(folder, *extra, without=()):
    write(folder / "listing.json", {k: 1 for k in (*KEYS, *extra) if k not in without})


@pytest.mark.parametrize("key, on", [("users/bob.json.gz", (0, 1)), ("users/bob.json.gz", (1,)),
                                     ("telemetry/222/b.json.gz", (0,))], ids=["both", "new", "old telemetry"])
def test_a_listed_file_in_neither_folder_is_not_compared(sides, capsys, key, on):
    for i in on:
        listed(sides[i], key)
    code, out = compare(sides, capsys)
    assert code == 2 and f"{key}: listed in its file-time list" in out and "PASS" not in out


def test_what_the_daily_check_never_downloads_is_counted_and_said(sides, capsys):
    for folder in sides:
        listed(folder, "users/_uploads/x1.json.gz", "mod/v1/advice.0d8a51fb5d.json")
    code, out = compare(sides, capsys)
    assert code == 0 and "never downloaded, not compared: 2 " in out
    assert "RESULT: PASS (no unexpected difference; 2 file(s) never downloaded were not compared)" in out


def test_a_manifest_copy_holds_every_kind(tmp_path, capsys):
    for name in ("old", "new"):
        for key, doc in docs().items():
            write(tmp_path / name / "data" / key, doc)
        write(tmp_path / name / "manifest.json", {"objects": {k: TIME for k in (*KEYS, "users/_uploads/x1.json.gz")}})
    assert compare((tmp_path / "old", tmp_path / "new"), capsys)[0] == 2


def test_the_same_invalid_json_on_both_sides_is_not_compared(sides, capsys):
    for folder in sides:
        (folder / MONTH).write_bytes(gzip.compress(b"{not json"))
    code, out = compare(sides, capsys)
    assert code == 2 and MONTH in out and "3 file(s) compared" in out


@pytest.mark.parametrize("name, doc", [
    ("listing.json", {MONTH: None}), ("listing.json", {MONTH: "today"}), ("listing.json", {MONTH: True}),
    ("manifest.json", {"objects": {MONTH: {"m": None}}}), ("manifest.json", {"objects": {MONTH: {"m": "today"}}}),
    ("manifest.json", {"objects": {MONTH: None}}),
], ids=["null", "string", "bool", "manifest null", "manifest string", "manifest no entry"])
def test_a_file_time_list_must_hold_times(sides, capsys, name, doc):
    (sides[1] / "listing.json").unlink()
    write(sides[1] / name, doc)
    code, out = compare(sides, capsys)
    assert code == 2 and "not a time" in out and str(sides[1]) in out


def test_a_row_key_that_changes_type_is_a_difference(sides, capsys):
    change(sides, MONTH, lambda d: d["runs"][0].update(ts="1"))
    code, out = compare(sides, capsys)
    assert code == 1 and "month:runs[]  added 1" in out and "month:runs[]  removed 1" in out


def test_files_that_share_no_path_are_differences(tmp_path, capsys):
    old = copy(tmp_path / "old", {"users/ann.json.gz": {}})
    new = copy(tmp_path / "new", {"users/bob.json.gz": {}})
    code, out = compare((old, new), capsys)
    assert code == 1 and "RESULT: DIFFERENT" in out


@pytest.mark.parametrize("pattern, code", [("profile:.*", 1), (r"profile:\(file\)", 0), ("profile:(file)", 0)])
def test_only_a_pattern_naming_file_expects_a_whole_file(sides, capsys, pattern, code):
    write(sides[1] / "users" / "bob.json.gz", {"runs": []})
    listed(sides[1], "users/bob.json.gz")
    assert compare(sides, capsys, "--expect", pattern)[0] == code


@pytest.mark.parametrize("key", ["users/bob.json.gz", "mod/v1/pack.json.gz"])
def test_a_file_its_list_does_not_name_is_not_compared(sides, capsys, key):
    for folder in sides:
        write(folder / key, {})
    code, out = compare(sides, capsys)
    assert code == 2 and f"{key}: not in its file-time list" in out


def test_ids_and_votes_need_no_listing(sides, capsys):
    for folder in sides:
        write(folder / "ids" / "111.json.gz", {})
        write(folder / "votes.json", {})
    assert compare(sides, capsys)[0] == 0


@pytest.mark.parametrize("key, pack", [
    ("cache/uploads.json.gz", lambda n: gzip.compress(f'{{"v": 1}}\n{{"v": {n}}}\n'.encode())),
    ("mod/v1/synergy.0d8a51fb5d.json", lambda n: gzip.compress(json.dumps({"v": n}).encode())),
], ids=["json lines", "gzipped .json"])
def test_the_store_s_other_json_files_are_compared(sides, capsys, key, pack):
    for folder, n in zip(sides, (2, 3)):
        (folder / key).parent.mkdir(parents=True, exist_ok=True)
        (folder / key).write_bytes(pack(2))
        listed(folder, key)
    assert compare(sides, capsys)[0] == 0
    (sides[1] / key).write_bytes(pack(3))
    code, out = compare(sides, capsys)
    assert code == 1 and "0 not compared" in out
