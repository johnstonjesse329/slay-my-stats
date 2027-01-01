"""release_data_check.py on made-up gamma data: a planted mistake fails it, and only what should."""
import copy
import json
import shutil
import subprocess
from collections import Counter
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest

import build_showcase
import build_site
import check_published as cp
import daily_data_check as ddc
import release_check_unjudged as listing
import release_data_check as t
import test_check_published as made
import test_daily_data_check as daily
import test_number_checks_page as overview
from number_checks import page
from number_checks.base import Rows, Skipped
from test_check_published import made_up_key  # noqa: F401  (autouse)

SHA = "a" * 40


REAL_ACCEPTED = t.ACCEPTED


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


def upload_tester(slug):
    """Made-up data for the profile `slug` whose published gold total is one off its run file."""
    pub = daily.page()
    pub["goldGained"] += 1
    objects = {k.replace(made.SLUG, slug): v for k, v in daily.bucket(pub).items()}
    objects[f"ids/{made.ACCOUNT}.json.gz"] = daily.packed({"slug": slug})
    return objects


def test_the_upload_testers_account_is_left_out_and_counted(tmp_path, capsys):
    rc, out = run(tmp_path, capsys, upload_tester("uploadchecktest"), "gold_gained")
    assert rc == t.PASSED and "account uploadchecktest: " in out and ": 1 runs left out" in out, out
    rc, out = run(tmp_path, capsys, gold(), "gold_gained")   # said with nothing of it there too
    assert rc == t.PASSED and ": 0 runs left out" in out, out


@pytest.mark.parametrize("slug", ["someone-else", "uploadchecktest2", "uploadchecktest-2"])
def test_the_same_fault_in_another_profile_still_fails(tmp_path, capsys, slug):
    rc, out = run(tmp_path, capsys, upload_tester(slug), "gold_gained")
    assert (rc, t.failed_rules(out)) == (t.FAILED, ["gold_gained"]), out


def test_the_testers_findings_are_left_out_of_every_rule_by_exact_slug():
    found = {"rule": "any", "run": "uploadchecktest", "ts": 1, "field": "x", "expected": 0}
    assert t.of_upload_tester(found)
    for field in ("players[uploadchecktest].chars", "runs[uploadchecktest 1]", "seeds uploadchecktest 1 x",
                  "_op-runs uploadchecktest 1 rec", "uploadchecktest.1.with[realplayer 2]"):
        assert t.of_upload_tester({**found, "run": "site", "field": field}), field
    for change in ({"run": "someone-else"}, {"run": "uploadchecktest2"}, {"run": "site"},
                   {"run": "site", "field": "players[uploadchecktest2].chars"},
                   {"run": "site", "field": "players[uploadchecktest-2].chars"},
                   {"run": "site", "field": "realplayer.123.with[uploadchecktest 456]"}):
        assert not t.of_upload_tester({**found, **change}), change


def test_a_rule_that_judged_only_the_testers_rows_has_checked_too_little(tmp_path, capsys, monkeypatch):
    found = {"rule": "gold_gained", "run": "uploadchecktest", "ts": 1, "version": "all", "field": "n",
             "published": None, "expected": None, "exception": None, "unjudged": "no record", "known": None}
    monkeypatch.setattr(cp, "check", lambda *a, **k: (Counter(), Counter(), [dict(found)]))
    rc, out = run(tmp_path, capsys, gold(), "gold_gained")
    assert (rc, t.failed_rules(out)) == (t.FAILED, ["gold_gained"]) and "checked too little" in out, out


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


def unjudging(monkeypatch, *reasons):
    """gold_gained judging one row and leaving `reasons` not judged."""
    rule = replace(cp.BY_NAME["gold_gained"], fn=None, least=0,
                   finish=lambda data, partials: (1, [], list(reasons)))
    monkeypatch.setattr(cp, "RULES", [rule if r.name == rule.name else r for r in cp.RULES])
    monkeypatch.setattr(cp, "BY_NAME", {**cp.BY_NAME, rule.name: rule})


def allow(quiet, **limit):
    entry = {"rule": "gold_gained", "unjudged": "no record", "reason": "test data", **limit}
    quiet.write_text(json.dumps({"accepted": [], "unjudged": [entry]}), encoding="utf-8")


@pytest.fixture
def enforced(monkeypatch):
    monkeypatch.setattr(t, "ENFORCE_CEILINGS", True)


def test_with_ceilings_off_an_unlisted_reason_passes_but_is_counted(tmp_path, capsys, monkeypatch, quiet):
    assert t.ENFORCE_CEILINGS is False
    unjudging(monkeypatch, Rows("no record (2)", 2), "something new")
    allow(quiet, rows=1)
    rc, out = run(tmp_path, capsys, gold(), "gold_gained")
    assert (rc, t.failed_rules(out)) == (t.PASSED, []), out
    assert ("These would fail once ceilings are enforced:\n"
            "not judged, over the written ceiling of 1 rows, gold_gained: no record: 2 of 4 rows (50.00%)\n"
            "not judged, no written exception, gold_gained: something new: 1 of 4 rows (25.00%)\n") in out, out
    assert "Not proven: 3 rows" in out and "release data check: passed, 3 rows not proven: " in out, out
    assert [x[1:3] for x in listing.read_log(out)] == [("no record", 2), ("something new", 1)]
    rule = replace(cp.BY_NAME["gold_gained"],   # a compared mismatch still fails
                   finish=lambda data, partials: (2, [("n", 7, 8)], [Rows("no record (2)", 2), "something new"]))
    monkeypatch.setattr(cp, "RULES", [rule if r.name == rule.name else r for r in cp.RULES])
    monkeypatch.setattr(cp, "BY_NAME", {**cp.BY_NAME, rule.name: rule})
    rc, out = run(tmp_path, capsys, gold(), "gold_gained")
    assert (rc, t.failed_rules(out)) == (t.FAILED, ["gold_gained"]), out
    assert "release data check: failed, 3 rows not proven: " in out, out


def test_with_ceilings_off_a_row_built_before_the_rebuild_still_fails(tmp_path, capsys, monkeypatch):
    rule = replace(cp.BY_NAME["gold_gained"], fn=None, least=0,
                   finish=lambda data, partials: (1, [], ["something new"], [("held[0].n", 7, 8)]))
    monkeypatch.setattr(cp, "RULES", [rule if r.name == rule.name else r for r in cp.RULES])
    monkeypatch.setattr(cp, "BY_NAME", {**cp.BY_NAME, rule.name: rule})
    rc, out = run(tmp_path, capsys, gold(), "gold_gained")
    assert (rc, t.failed_rules(out)) == (t.FAILED, ["gold_gained"]), out
    assert "Not proven: 1 rows" in out, out


@pytest.mark.usefixtures("enforced")
def test_a_row_not_judged_fails_until_an_entry_covers_its_rule_and_reason(tmp_path, capsys, monkeypatch, quiet):
    unjudging(monkeypatch, Rows("no record (2)", 2))
    rc, out = run(tmp_path, capsys, gold(), "gold_gained")
    assert (rc, t.failed_rules(out)) == (t.FAILED, ["gold_gained"]), out
    assert "FAILED, not judged, no written exception, gold_gained: no record: 2 of 3 rows (66.67%)" in out
    for limit in ({"rows": 2}, {"share": 0.7}):
        allow(quiet, **limit)
        rc, out = run(tmp_path, capsys, gold(), "gold_gained")
        assert rc == t.PASSED and "excepted in writing, gold_gained: no record: 2 of 3" in out, out
    for limit in ({"rows": 1}, {"share": 0.5}):
        allow(quiet, **limit)
        rc, out = run(tmp_path, capsys, gold(), "gold_gained")
        assert rc == t.FAILED and "over the written ceiling" in out, out
    unjudging(monkeypatch, "no record", "something new")   # a planted reason no entry lists
    allow(quiet, rows=5)
    rc, out = run(tmp_path, capsys, gold(), "gold_gained")
    assert rc == t.FAILED and "no written exception, gold_gained: something new: 1 of 3" in out, out


@pytest.mark.parametrize("bad", [{}, {"rows": 1, "share": 0.5}, {"share": 2}, {"rows": 0}, {"rows": 1, "run": "x"}])
def test_an_unjudged_entry_needs_exactly_one_sound_ceiling(tmp_path, capsys, quiet, bad):
    allow(quiet, **bad)
    assert run(tmp_path, capsys, gold(), "gold_gained")[0] == t.UNJUDGED


def test_a_reason_is_matched_without_its_counts():
    assert t.reason_of(Rows("figures left out (4)", 4)) == ("figures left out", 4)
    assert t.reason_of("no record of a run (run, figure): 7") == ("no record of a run (run, figure)", 7)
    assert t.reason_of("unreadable list: 3 (a, b (c))") == ("unreadable list", 3)
    assert t.reason_of("no seats") == ("no seats", 1)


def test_a_data_folder_is_judged_without_aws(tmp_path, capsys):
    folder = tmp_path / "data"
    for key, body in gold(1).items():
        path = folder.joinpath(*key.split("/"))
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(body)
    rc = t.main(["--rules", "gold_gained", "--data", str(folder), "--workers", "0", "--budget", "600"],
                served=None, client=None)
    out = capsys.readouterr().out
    assert (rc, t.failed_rules(out)) == (t.FAILED, ["gold_gained"]), out


def test_live_data_is_judged_with_the_live_rules(tmp_path, capsys, monkeypatch):
    folder = tmp_path / "data"
    for key, body in stranger("jessejustfixit").items():
        path = folder.joinpath(*key.split("/"))
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(body)
    accepted = tmp_path / "live.json"
    accepted.write_text('{"accepted": []}', encoding="utf-8")
    monkeypatch.setattr(ddc, "ACCEPTED", accepted)
    args = ["--rules", "gold_gained", "--data", str(folder), "--workers", "0", "--budget", "600"]
    assert t.main(args) == t.PASSED     # gamma's written exception covers this profile
    assert "gamma only" in capsys.readouterr().out
    rc = t.main([*args, "--live"])
    out = capsys.readouterr().out
    assert (rc, t.failed_rules(out)) == (t.FAILED, ["gold_gained"]) and "gamma only" not in out, out
    with pytest.raises(SystemExit):
        t.main(["--rules", "gold_gained", "--live", "--expect-commit", SHA, "--workers", "0", "--budget", "1"])


def write_data(tmp_path, objects):
    folder = tmp_path / "data"
    for key, body in objects.items():
        path = folder.joinpath(*key.split("/"))
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(body)
    return folder


def live(folder, monkeypatch, tmp_path, rules, *more):
    accepted = tmp_path / "live.json"
    accepted.write_text('{"accepted": []}', encoding="utf-8")
    monkeypatch.setattr(ddc, "ACCEPTED", accepted)
    return t.main(["--rules", rules, "--live", *more, "--data", str(folder), "--workers", "0", "--budget", "600"])


def test_an_old_pack_that_disagrees_after_a_rebuild_does_not_fail(tmp_path, capsys, monkeypatch):
    rule = replace(cp.BY_NAME["mod_pack"], fn=None, partial=None, least=0, log=False,
                   finish=lambda data, partials: (1, [("lanes.solo.chars", 7, 8)], []))
    monkeypatch.setattr(cp, "RULES", [rule if r.name == rule.name else r for r in cp.RULES])
    monkeypatch.setattr(cp, "BY_NAME", {**cp.BY_NAME, rule.name: rule})
    folder = write_data(tmp_path, gold())
    rc = live(folder, monkeypatch, tmp_path, "gold_gained,mod_pack")
    assert (rc, t.failed_rules(capsys.readouterr().out)) == (t.FAILED, ["mod_pack"])
    rc = live(folder, monkeypatch, tmp_path, "gold_gained,mod_pack", "--rebuilt")
    out = capsys.readouterr().out
    assert rc == t.PASSED and "not run, mod_pack: " in out and "daily check" in out, out


def test_a_run_uploaded_during_the_download_is_left_out_of_the_findings(tmp_path, capsys, monkeypatch):
    found = {"rule": "gold_gained", "run": made.SLUG, "ts": 7, "version": "all", "field": "goldGained",
             "published": 1, "expected": 2, "exception": None, "unjudged": None, "known": None}
    monkeypatch.setattr(cp, "check", lambda *a, **k: (Counter(gold_gained=9), Counter(), [dict(found)]))
    folder = write_data(tmp_path, gold())
    assert live(folder, monkeypatch, tmp_path, "gold_gained") == t.FAILED
    (folder / "aside.json").write_text(json.dumps({f"raw/{made.ACCOUNT}/late.ndjson.gz": [7]}), encoding="utf-8")
    (folder / "ids").mkdir(exist_ok=True)
    (folder / "ids" / f"{made.ACCOUNT}.json.gz").write_bytes(daily.packed({"slug": made.SLUG}))
    capsys.readouterr()
    assert live(folder, monkeypatch, tmp_path, "gold_gained") == t.PASSED, capsys.readouterr().out


class Bucket:
    def __init__(self, refuse=""):
        self.refuse, self.keys = refuse, []

    def put(self, key, data, metadata, if_match):
        if key == self.refuse:
            raise RuntimeError("refused")
        self.keys.append(key)


@pytest.mark.parametrize("refuse", ["", "users/_hall.json.gz", "mod/v1/pack.json.gz"])
def test_the_nightly_files_write_fails_when_one_of_them_was_not_written(monkeypatch, refuse):
    built = []
    monkeypatch.setattr(build_site, "write_showcase_synergy", lambda path: built.append(Path(path).name) or True)
    monkeypatch.setattr(build_site, "write_mod_synergy", lambda path: built.append(Path(path).name) or True)
    keys = ["users/_fight-demand.json.gz", "users/_showcase.json.gz", "users/_op-runs.json.gz", "users/_hall.json.gz",
            "mod/v1/pack.json.gz"]
    handler = SimpleNamespace(_store=None)

    def refresh(event, context):
        for key in keys:
            try:
                handler._store.put(key, b"", {}, None)
            except RuntimeError:
                pass   # the refresh only logs most failures

    benchmark = SimpleNamespace(refresh=refresh, mod_pack=SimpleNamespace(PACK_KEY=keys[4]), BENCHMARK_KEY=keys[0],
                                SHOWCASE_KEY=keys[1], OP_RUNS_KEY=keys[2], HALL_KEY=keys[3])
    bucket = Bucket(refuse)
    if refuse:
        with pytest.raises(SystemExit, match=refuse):
            build_showcase._write_bucket(bucket, benchmark, handler)
    else:
        build_showcase._write_bucket(bucket, benchmark, handler)
        assert bucket.keys == keys
    assert built == ["showcase_synergy.json", "mod_synergy.json"]
    assert benchmark.mod_pack._ADVICE_FILE.is_file()


@pytest.mark.usefixtures("enforced")
def test_the_real_file_loads_and_holds_ceilings_only_for_rows_with_nothing_to_compare(capsys):
    entries = t.load_unjudged(REAL_ACCEPTED)
    assert entries and all(bool(e.get("open")) == (listing.classify(e["unjudged"])[0] != listing.CANNOT)
                           for e in entries)
    e = next(e for e in entries if "rows" in e and not e.get("open"))
    found = [{"rule": e["rule"], "unjudged": Rows(e["unjudged"], e["rows"])}]
    checked = Counter({e["rule"]: 1000})
    assert not t.judge_unjudged(found, checked, entries)
    found[0]["unjudged"] = Rows(e["unjudged"], e["rows"] + 1)
    assert t.judge_unjudged(found, checked, entries) == {e["rule"]: e["rows"] + 1}
    found[0]["unjudged"] = "planted reason nobody listed"
    assert t.judge_unjudged(found, checked, entries) == {e["rule"]: 1}
    found[0]["unjudged"] = "the two run files record part of the game differently"
    assert t.judge_unjudged(found, checked, entries) == {e["rule"]: 1}


@pytest.mark.usefixtures("enforced")
def test_an_open_reason_passes_at_its_level_as_not_proven_and_fails_above_it(tmp_path, capsys, monkeypatch, quiet):
    def go(n, *more, **limit):
        unjudging(monkeypatch, Rows(f"no record ({n})", n), *more)
        allow(quiet, open=True, **limit)
        return run(tmp_path, capsys, gold(), "gold_gained")

    rc, out = go(3, share=0.75)
    assert rc == t.PASSED, out
    assert "Not proven: 3 rows\n  3  gold_gained: no record: test data\n" in out
    assert "release data check: passed, 3 rows not proven: " in out
    rc, out = go(4, share=0.75)
    assert (rc, t.failed_rules(out)) == (t.FAILED, ["gold_gained"]), out
    assert "over the written ceiling" in out and "Not proven: 4 rows" in out
    assert "release data check: failed, 4 rows not proven: " in out
    assert go(3, rows=3, share=0.1)[0] == t.PASSED      # within the count
    assert go(3, rows=1, share=0.75)[0] == t.PASSED     # within the share
    assert go(4, rows=3, share=0.75)[0] == t.FAILED     # over both
    rc, out = go(1, "something new", share=1)
    assert rc == t.FAILED and "no written exception, gold_gained: something new" in out, out
    assert "Not proven: 2 rows" in out


def test_not_proven_counts_every_row_and_lists_the_open_ones_biggest_first(capsys):
    found = [{"rule": "r", "unjudged": Rows(why, n)} for why, n in (("a", 2), ("b", 9), ("c", 50))]
    entries = [{"rule": "r", "unjudged": why, "reason": "x", **extra}
               for why, extra in (("a", {"open": True}), ("b", {"open": True}), ("c", {}))]
    assert t.print_not_proven(found, entries) == 61
    assert capsys.readouterr().out == "Not proven: 61 rows\n  9  r: b: x\n  2  r: a: x\n"


def test_a_differing_row_fails_although_a_ceiling_covers_its_rule(tmp_path, capsys, quiet):
    allow(quiet, rows=100)
    rc, out = run(tmp_path, capsys, gold(1), "gold_gained")
    assert (rc, t.failed_rules(out)) == (t.FAILED, ["gold_gained"])


def test_no_ceiling_is_above_the_one_on_origin_main_without_a_written_why():
    shown = subprocess.run(["git", "show", "origin/main:tools/release_data_check_accepted.json"],
                           cwd=t.ROOT, capture_output=True, text=True, encoding="utf-8")
    assert shown.returncode == 0, shown.stderr
    old = json.loads(shown.stdout).get("unjudged", [])
    assert not listing.raised(old, t.load_unjudged(REAL_ACCEPTED))


def test_raising_a_ceiling_needs_a_new_why_and_lowering_does_not():
    old = [{"rule": "r", "unjudged": "u", "rows": 5}]
    new = lambda **e: [{"rule": "r", "unjudged": "u", **e}]
    assert not listing.raised(old, new(rows=4))
    assert listing.raised(old, new(rows=6)) == listing.raised(old, new(share=0.1)) == [("r", "u")]
    assert not listing.raised(old, new(rows=6, **{"raised because": "more old logs"}))
    assert listing.raised(old, [{"rule": "r", "unjudged": "other", "rows": 1}])
    both = [{"rule": "r", "unjudged": "u", "open": True, "rows": 5, "share": 0.1}]
    assert not listing.raised(both, new(open=True, rows=5, share=0.1))
    assert listing.raised(both, new(open=True, rows=5, share=0.2)) == [("r", "u")]
    assert listing.raised(both, new(open=True, rows=6, share=0.1)) == [("r", "u")]
