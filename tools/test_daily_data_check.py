"""daily_data_check.py on made-up data and a made-up S3 client."""
import datetime as dt
import gzip
import io
import json

import pytest

import check_published as cp
import daily_data_check as ddc
import test_check_published as made
from test_check_published import made_up_key  # noqa: F401  (autouse)

RAW = f"raw/{made.ACCOUNT}/20200101T000000Z-a.ndjson.gz"


class FakeS3:
    """Lists and gets only: any other call is an AttributeError."""

    def __init__(self, objects):
        self.objects, self.listed = objects, []

    def get_paginator(self, name):
        assert name == "list_objects_v2"
        fake = self

        class Pages:
            def paginate(self, Bucket, Prefix):
                fake.listed.append(Prefix)
                return [{"Contents": [{"Key": k, "ETag": str(len(v)), "Size": len(v)}
                                      for k, v in fake.objects.items() if k.startswith(Prefix)]}]
        return Pages()

    def get_object(self, Bucket, Key):
        return {"Body": io.BytesIO(self.objects[Key])}


def packed(doc):
    return gzip.compress(json.dumps(doc).encode())


def bucket(pub=None):
    return {RAW: packed({**made.run_file(), "telemetry": {"log": made.log()}}),
            f"ids/{made.ACCOUNT}.json.gz": packed({"slug": made.SLUG}),
            f"users/{made.SLUG}/2026-09.json.gz": packed({"runs": [pub or made.page()]}),
            "users/_stats.json.gz": packed(made.totals())}


@pytest.fixture(autouse=True)
def quiet(monkeypatch, tmp_path):
    monkeypatch.setattr(cp.Game, "load", classmethod(lambda cls, root=None: made.GAME))
    monkeypatch.setattr(cp, "_GAME", None)
    accepted = tmp_path / "accepted.json"
    accepted.write_text(json.dumps({"accepted": [
        {"rule": "choice_gain", "reason": "the made-up page has no such screen"}]}), encoding="utf-8")
    monkeypatch.setattr(ddc, "ACCEPTED", accepted)
    return accepted


def run(tmp_path, objects, *argv):
    shown = []
    s3 = FakeS3(objects)
    rc = ddc.main(list(argv), client=s3, popup=lambda *a: shown.append(a[1]), workers=0,
                  home=tmp_path / "home", cache_root=tmp_path / "cache")
    folder = tmp_path / "home" / "local_data" / "daily_data_check"
    return rc, shown, json.loads((folder / "last.json").read_text(encoding="utf-8")), s3


def wrong_page():
    pub = made.page()
    pub["timeline"][2]["hpBefore"] = 61
    return pub


def test_a_clean_check_passes_silently_and_keeps_nothing_fetched_fresh(tmp_path, capsys):
    rc, shown, last, s3 = run(tmp_path, bucket())
    assert (rc, shown, last["verdict"]) == (0, [], "passed")
    assert s3.listed == ["users/", "ids/", "raw/"]
    assert not (tmp_path / "cache" / "data-check").exists()
    out = capsys.readouterr().out
    assert "fetched 4 objects" in out and made.ACCOUNT not in out


def test_a_new_failure_alerts(tmp_path):
    rc, shown, last, _ = run(tmp_path, bucket(wrong_page()))
    assert (rc, last["verdict"], last["new"]) == (1, "failed", {"hp_entering": 1})
    assert len(shown) == 1 and "hp_entering 1" in shown[0]


def test_the_accepted_list_covers_a_rule_and_version_only(tmp_path, quiet):
    entries = json.loads(quiet.read_text(encoding="utf-8"))["accepted"]
    for version, rc in (("v2", 1), ("v1", 0)):
        quiet.write_text(json.dumps({"accepted": entries + [
            {"rule": "hp_entering", "version": version, "reason": "known"}]}), encoding="utf-8")
        assert run(tmp_path, bucket(wrong_page()))[0] == rc
    quiet.write_text(json.dumps({"accepted": [{"rule": "minutes", "reason": "x", "run": "a"}]}), encoding="utf-8")
    assert run(tmp_path, bucket())[2]["verdict"] == "error"


def test_the_committed_accepted_list_is_empty():
    from pathlib import Path
    path = Path(ddc.__file__).with_name("daily_data_check_accepted.json")
    assert json.loads(path.read_text(encoding="utf-8")) == {"accepted": []}


def test_a_baseline_silences_its_failures_and_counts_what_remains(tmp_path, capsys):
    base = str(tmp_path / "baseline.json")
    rc, shown, last, _ = run(tmp_path, bucket(wrong_page()), "--baseline", base, "--write-baseline")
    assert (rc, shown, last["baseline_remaining"]) == (0, [], 1)
    rc, shown, last, _ = run(tmp_path, bucket(wrong_page()), "--baseline", base)
    assert (rc, shown) == (0, []) and "1 baseline failures remain" in capsys.readouterr().out
    assert run(tmp_path, bucket(), "--baseline", base)[2]["baseline_remaining"] == 0
    pub = wrong_page()
    pub["seed"] = "OTHER"
    rc, shown, last, _ = run(tmp_path, bucket(pub), "--baseline", base)
    assert (rc, last["new"]) == (1, {"identity": 1})


def test_a_missing_baseline_or_no_data_is_not_a_pass(tmp_path):
    rc, shown, last, _ = run(tmp_path, bucket(), "--baseline", str(tmp_path / "none.json"))
    assert (rc, last["verdict"], len(shown)) == (1, "error", 1)
    rc, shown, last, _ = run(tmp_path, {})
    assert (rc, last["verdict"]) == (1, "error") and "no published data" in last["reason"]


def test_a_rule_that_checked_nothing_alerts(tmp_path, quiet):
    quiet.write_text('{"accepted": []}', encoding="utf-8")
    rc, shown, last, _ = run(tmp_path, bucket())
    assert (rc, last["reason"]) == (1, "nothing checked: choice_gain")


def test_a_run_uploaded_after_the_start_is_set_aside(tmp_path, capsys):
    objects = bucket()
    later = {**made.run_file(), "start_time": made.TS + 1}
    stamp = (dt.datetime.now(dt.timezone.utc) + dt.timedelta(minutes=1)).strftime("%Y%m%dT%H%M%SZ")
    objects[f"raw/{made.ACCOUNT}/{stamp}-b.ndjson.gz"] = packed(later)
    rc, shown, last, _ = run(tmp_path, objects)
    assert (rc, shown) == (0, []) and "set aside 1 runs" in capsys.readouterr().out


def test_only_the_last_14_days_of_logs_are_kept(tmp_path):
    folder = tmp_path / "home" / "local_data" / "daily_data_check"
    folder.mkdir(parents=True)
    for day in range(1, 21):
        (folder / f"2020-01-{day:02}.log").write_text("x", encoding="utf-8")
    run(tmp_path, bucket())
    assert len(list(folder.glob("*.log"))) == ddc.KEEP_LOGS


@pytest.mark.parametrize("last, says", [
    (None, "no daily data check result yet"),
    ({"status": "finished", "verdict": "failed"}, "did not pass: failed"),
    ({"status": "finished", "verdict": "passed", "finished": "2026-01-01T00:00:00+00:00"}, "over 2 days old"),
    ({"status": "finished", "verdict": "passed", "finished": "2026-01-03T12:00:00+00:00"}, ""),
    ({"status": "running", "started": "2026-01-01T00:00:00+00:00"}, "did not finish"),
])
def test_the_warning_line(tmp_path, last, says):
    if last:
        (tmp_path / "last.json").write_text(json.dumps(last), encoding="utf-8")
    line = ddc.warning_line(tmp_path, dt.datetime.fromisoformat("2026-01-04T00:00:00+00:00"))
    assert says in line if says else line == ""
