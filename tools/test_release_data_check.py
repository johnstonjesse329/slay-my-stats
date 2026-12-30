"""release_data_check.py on made-up gamma data: a planted mistake fails it, and only what should."""
import copy
import json
import shutil
from dataclasses import replace
from pathlib import Path

import pytest

import check_published as cp
import daily_data_check as ddc
import release_data_check as t
import test_check_published as made
import test_daily_data_check as daily
import test_number_checks_page as overview
from number_checks import page
from number_checks.base import Skipped
from test_check_published import made_up_key  # noqa: F401  (autouse)

SHA = "a" * 40


@pytest.fixture(autouse=True)
def quiet(monkeypatch, tmp_path, made_up_key):
    made_up_key.write_text(json.dumps(daily.key()), encoding="utf-8")
    monkeypatch.setattr(cp.Game, "load", classmethod(lambda cls, root=None: daily.GAME))
    monkeypatch.setattr(cp, "_GAME", None)
    accepted = tmp_path / "accepted.json"
    accepted.write_text('{"accepted": []}', encoding="utf-8")
    monkeypatch.setattr(t, "ACCEPTED", accepted)
    return accepted


def run(tmp_path, capsys, objects, rules, served=SHA, budget=600):
    rc = t.main(["--rules", rules, "--expect-commit", SHA, "--workers", "0", "--budget", str(budget)],
                client=daily.FakeS3(objects), served=lambda root: served, cache_root=tmp_path / "cache",
                sleep=lambda s: None, deploy_lock=tmp_path / "deploy.lock")
    out = capsys.readouterr().out
    assert not (tmp_path / "cache" / "release-data-check").exists() and made.ACCOUNT not in out
    return rc, out


def gold(plus=0, **extra):
    pub = daily.page()
    pub["goldGained"] += plus
    pub.update(extra)
    return daily.bucket(pub)


def test_right_data_passes_and_a_gold_total_off_by_one_fails_and_names_the_rule(tmp_path, capsys):
    assert run(tmp_path, capsys, gold(), "gold_gained")[0] == t.PASSED
    rc, out = run(tmp_path, capsys, gold(1), "gold_gained")
    assert (rc, t.failed_rules(out)) == (t.FAILED, ["gold_gained"])
    assert "FAILED, gold_gained" in out


def test_a_stored_number_the_registry_does_not_list_fails(tmp_path, capsys):
    rc, out = run(tmp_path, capsys, gold(plantedTotal=7), "field_coverage")
    assert (rc, t.failed_rules(out)) == (t.FAILED, ["field_coverage"])
    assert "plantedTotal" in out


def test_an_accepted_finding_passes(tmp_path, capsys, quiet):
    out = run(tmp_path, capsys, gold(1), "gold_gained")[1]
    field = out.split("FAILED, gold_gained [")[1].split(": ")[2]
    quiet.write_text(json.dumps({"accepted": [
        {"rule": "gold_gained", "version": daily.BUILD, "field": field, "reason": "test data"}]}), encoding="utf-8")
    assert run(tmp_path, capsys, gold(1), "gold_gained")[0] == t.PASSED


def test_another_commit_on_gamma_and_an_unknown_rule_are_not_judged(tmp_path, capsys):
    assert run(tmp_path, capsys, gold(), "gold_gained", served="b" * 40)[0] == t.UNJUDGED
    assert run(tmp_path, capsys, gold(), "no_such_rule")[0] == t.UNJUDGED


def test_a_rule_out_of_time_is_its_own_exit(tmp_path, capsys):
    assert run(tmp_path, capsys, gold(), "gold_gained", budget=0)[0] == t.OUT_OF_TIME


def test_a_rule_that_skips_and_checks_nothing_is_not_a_pass(tmp_path, capsys, monkeypatch):
    rule = replace(cp.BY_NAME["gold_gained"], fn=lambda run: Skipped("no data"))
    monkeypatch.setattr(cp, "RULES", [rule if r.name == rule.name else r for r in cp.RULES])
    monkeypatch.setattr(cp, "BY_NAME", {**cp.BY_NAME, rule.name: rule})
    rc, out = run(tmp_path, capsys, gold(), "gold_gained")
    assert rc == t.UNJUDGED, out


def stranger(slug, **changes):
    """Made-up data for the profile `slug` whose uploader is not in its run."""
    doc = daily.run_file()
    doc["players"][0]["id"] = "9999"
    objects = {k.replace(made.SLUG, slug): v for k, v in daily.bucket(dict(daily.page(), **changes)).items()}
    objects[daily.RAW] = daily.packed({**doc, "telemetry": {"log": daily.log()}})
    objects[f"ids/{made.ACCOUNT}.json.gz"] = daily.packed({"slug": slug})
    return objects


def test_the_written_exception_covers_one_profile_and_one_kind_of_failure(tmp_path, capsys, monkeypatch):
    rc, out = run(tmp_path, capsys, stranger("jessejustfixit"), "gold_gained")
    assert rc == t.PASSED and "written exception" in out and "skipped 1 failures" in out, out
    rc, out = run(tmp_path, capsys, stranger("someone-else"), "gold_gained")
    assert rc == t.FAILED and "uploader not in the run" in out, out
    pub = daily.page()
    pub["goldGained"] += 1
    wrong = {k.replace(made.SLUG, "jessejustfixit"): v for k, v in daily.bucket(pub).items()}
    wrong[f"ids/{made.ACCOUNT}.json.gz"] = daily.packed({"slug": "jessejustfixit"})
    rc, out = run(tmp_path, capsys, wrong, "gold_gained")
    assert (rc, t.failed_rules(out)) == (t.FAILED, ["gold_gained"]), out


def test_the_exception_is_not_the_live_sites(tmp_path, monkeypatch, capsys):
    accepted = tmp_path / "live.json"
    accepted.write_text('{"accepted": []}', encoding="utf-8")
    monkeypatch.setattr(ddc, "ACCEPTED", accepted)
    daily.use_rules(monkeypatch, "choice_gain")
    rc, _, last, _ = daily.run(tmp_path, stranger("jessejustfixit"))
    assert rc == 1 and last["failures_by_rule"], capsys.readouterr().out


def test_the_upload_testers_exception_is_one_rule_on_named_runs():
    found = {"player": None, "rule": "relic_rolls", "run": "uploadchecktest", "ts": 1798563291, "expected": 0}
    assert t.excepted(found)
    for change in ({"run": "someone-else"}, {"ts": 1798563292}, {"rule": "gold_gained"}):
        assert not t.excepted({**found, **change}), change


def overview_bucket():
    pubs = [pub for _, pub in copy.deepcopy(overview.RUNS)]
    docs = [doc for doc, _ in copy.deepcopy(overview.RUNS)]
    for doc in docs:
        doc["players"][0]["id"], doc["build_id"] = made.ACCOUNT, "v0.1.0"
    objects = {k: v for k, v in daily.bucket().items() if k.startswith(("ids/", "users/_"))}
    objects[daily.RAW] = daily.gzip.compress("\n".join(json.dumps(d) for d in docs).encode())
    objects[f"users/{made.SLUG}/2023-11.json.gz"] = daily.packed({"runs": pubs})
    objects[f"users/{made.SLUG}.json.gz"] = daily.packed({"parser": cp.CARD_VOID_PARSER})
    return objects


@pytest.mark.skipif(not shutil.which("node"), reason="node is not installed")
def test_a_page_script_with_a_total_off_by_one_fails(tmp_path, capsys, monkeypatch):
    monkeypatch.setattr(cp, "why_unpublishable", lambda doc: None)  # the made-up runs have only two floors
    rc, out = run(tmp_path, capsys, overview_bucket(), "page_overview")
    assert rc == t.PASSED, out
    site = tmp_path / "site_copy"
    for folder in ("js", "site", "game_builds"):
        shutil.copytree(t.ROOT / folder, site / folder)
    for f in (*t.ROOT.glob("*.json"), *t.ROOT.glob("*.py")):
        shutil.copy(f, site / f.name)
    script = site / "js" / "aggregation.js"
    text = script.read_text(encoding="utf-8")
    assert "bucket.goldSum : null" in text
    script.write_text(text.replace("bucket.goldSum : null", "bucket.goldSum + 1 : null"), encoding="utf-8")
    monkeypatch.setattr(page, "ROOT", site)
    monkeypatch.setattr(page, "_node", None)
    rc, out = run(tmp_path, capsys, overview_bucket(), "page_overview")
    assert (rc, t.failed_rules(out)) == (t.FAILED, ["page_overview"]), out
    assert "gold" in out


def test_a_row_the_check_cannot_judge_fails_unless_excepted_in_writing(tmp_path, capsys, monkeypatch, quiet):
    rule = replace(cp.BY_NAME["gold_gained"], fn=None, least=0,
                   finish=lambda data, partials: (1, [], [], [("held[0].n", 7, 8)]))
    monkeypatch.setattr(cp, "RULES", [rule if r.name == rule.name else r for r in cp.RULES])
    monkeypatch.setattr(cp, "BY_NAME", {**cp.BY_NAME, rule.name: rule})
    rc, out = run(tmp_path, capsys, gold(), "gold_gained")
    assert (rc, t.failed_rules(out)) == (t.FAILED, ["gold_gained"])
    assert "FAILED, could not judge (built before the data was rebuilt), gold_gained: held[0].n" in out
    quiet.write_text(json.dumps({"accepted": [
        {"rule": "gold_gained", "version": "all", "field": "held[0].n", "reason": "test data"}]}), encoding="utf-8")
    rc, out = run(tmp_path, capsys, gold(), "gold_gained")
    assert rc == t.PASSED and "excepted in writing, could not judge" in out, out


def test_a_rule_whose_only_row_is_excepted_in_writing_has_not_checked_too_little(tmp_path, capsys, monkeypatch, quiet):
    rule = replace(cp.BY_NAME["gold_gained"], fn=None, least=0,
                   finish=lambda data, partials: (0, [], [], [("held[0].n", 7, 8)]))
    monkeypatch.setattr(cp, "RULES", [rule if r.name == rule.name else r for r in cp.RULES])
    monkeypatch.setattr(cp, "BY_NAME", {**cp.BY_NAME, rule.name: rule})
    rc, out = run(tmp_path, capsys, gold(), "gold_gained")
    assert rc == t.FAILED and "checked too little" in out, out
    quiet.write_text(json.dumps({"accepted": [
        {"rule": "gold_gained", "version": "all", "field": "held[0].n", "reason": "test data"}]}), encoding="utf-8")
    rc, out = run(tmp_path, capsys, gold(), "gold_gained")
    assert rc == t.PASSED and "checked too little" not in out, out
