"""compare_daily.py on the made-up data of test_daily_data_check."""
import gzip
import json

import pytest

import check_published as cp
import compare_daily
import scoped_check
from number_checks.registry import all_rules
import test_daily_data_check as base
from test_check_published import made_up_key  # noqa: F401  (autouse)
from test_daily_data_check import quiet  # noqa: F401  (autouse)


@pytest.fixture
def snapshot(tmp_path, monkeypatch):
    shop = tmp_path / "card_shop.json"
    shop.write_text(json.dumps({"bases": cp.CARD_BASES, "colourless": cp.COLOURLESS, "cards": {}}), encoding="utf-8")
    monkeypatch.setattr(cp, "CARD_SHOP", shop)
    data = tmp_path / "snap" / "data"
    for key, body in base.bucket().items():
        path = data.joinpath(*key.split("/"))
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(body)
    (data / "votes.json").write_text(json.dumps(base.ddc.count_votes(base.FakeDB())), encoding="utf-8")
    (data / "listing.json").write_text(json.dumps({k: 1788220800.0 for k in base.bucket()}), encoding="utf-8")
    return tmp_path / "snap"


def test_same_findings_pass(snapshot, capsys):
    code = compare_daily.compare(snapshot, workers=0)
    out = capsys.readouterr().out
    assert code == 0, out
    assert "SAME" in out


def test_a_player_with_uploads_and_no_published_month_is_counted_by_both(snapshot, capsys, monkeypatch):
    rule = next(r for r in all_rules() if r.name == "player_list")
    monkeypatch.setattr(cp, "RULES", [*cp.RULES, rule])
    monkeypatch.setitem(cp.BY_NAME, rule.name, rule)
    data = snapshot / "data"
    account = "9009"
    doc = base.made.run_file()
    doc["map_point_history"] = [doc["map_point_history"][0][:2]]  # under 3 floors: never published
    for key, body in ((f"ids/{account}.json.gz", json.dumps({"slug": "nomonth"})),
                      (f"raw/{account}/20200101T000000Z-a.ndjson.gz", json.dumps(doc)),
                      ("users/_index.json.gz", json.dumps({"players": []}))):
        path = data.joinpath(*key.split("/"))
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(gzip.compress(body.encode(), mtime=0))
    code = compare_daily.compare(snapshot, workers=0)
    out = capsys.readouterr().out
    assert code == 0, out


def test_a_skipped_site_rule_fails(snapshot, capsys, monkeypatch):
    real = scoped_check.unscoped_rules
    monkeypatch.setattr(scoped_check, "unscoped_rules", lambda: [n for n in real() if n != "votes"])
    code = compare_daily.compare(snapshot, workers=0)
    out = capsys.readouterr().out
    assert code == 1, out
    assert "DIFFERS: votes: no new failure in daily" in out


def test_freeze_writes_nested_keys(tmp_path, monkeypatch):
    objects = base.bucket()
    monkeypatch.setattr(base.ddc, "connect", lambda: base.FakeS3(objects))
    monkeypatch.setattr(base.ddc, "connect_votes", base.FakeDB)
    monkeypatch.setattr(base.ddc, "wait_for_others", lambda *a: None)
    monkeypatch.setenv("SMST_S3_CACHE", str(tmp_path / "cache"))
    folder = tmp_path / "frozen"
    assert compare_daily.freeze(folder) == 0
    for key, body in objects.items():
        assert (folder / "data").joinpath(*key.split("/")).read_bytes() == body, key
    assert (folder / "data" / "votes.json").is_file()
    assert not (folder / "download").exists()
