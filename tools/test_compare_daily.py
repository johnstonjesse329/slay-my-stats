"""compare_daily.py on the made-up data of test_daily_data_check."""
import json

import pytest

import check_published as cp
import compare_daily
import scoped_check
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


def test_a_skipped_site_rule_fails(snapshot, capsys, monkeypatch):
    real = scoped_check.unscoped_rules
    monkeypatch.setattr(scoped_check, "unscoped_rules", lambda: [n for n in real() if n != "votes"])
    code = compare_daily.compare(snapshot, workers=0)
    out = capsys.readouterr().out
    assert code == 1, out
    assert "DIFFERS: votes: no new failure in daily" in out
