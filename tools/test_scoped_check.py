"""The scoped daily check: only new, changed or listed runs, on made-up data and a made-up S3 client."""
import copy
import gzip
import json
import sys
from dataclasses import replace
from pathlib import Path

import pytest

import check_published as cp
import daily_data_check as ddc
import patch_runs
import scoped_check
import test_check_published as made
from test_check_published import made_up_key  # noqa: F401  (autouse)
from test_daily_data_check import Clock, FakeDB, FakeS3, install_ledger

RULES = ("completeness", "identity", "deck", "hp_entering", "site_totals")
OLD_RAW = f"raw/{made.ACCOUNT}/20200101T000000Z-a.ndjson.gz"
NEW_RAW = f"raw/{made.ACCOUNT}/20200102T000000Z-b.ndjson.gz"
OLD_MONTH, NEW_MONTH = f"users/{made.SLUG}/2026-09.json.gz", f"users/{made.SLUG}/2026-08.json.gz"
UNTOUCHED = ("20200101T000000Z-a.ndjson.gz", "2026-09.json.gz")  # the old run's files
OPENED: list = []


def _audit(event, args):
    if event == "open" and isinstance(args[0], str):
        OPENED.append(args[0])


sys.addaudithook(_audit)


def packed(doc):
    return gzip.compress(json.dumps(doc).encode(), mtime=0)  # the same bytes, so the same ETag, every time


def totals(runs):
    doc = {"shopVersion": 1, **made.totals()}
    doc["allRuns"] = runs
    solo = doc["solo"]
    solo.update(runs=runs, wins=runs, minutes=10.0 * runs)
    for table in (solo["chars"], solo["cards"], solo["relics"], solo["ascPicks"]["3"]["chars"]):
        for key in table:
            table[key] = [runs, runs]
    for picks in (solo["picks"], solo["ascPicks"]["3"]["picks"]):
        for key, slots in picks["TESTER"]["relics"].items():
            picks["TESTER"]["relics"][key] = [n * runs for n in slots]
    return doc


def bucket(new=None, counted=None, old=None):
    """The old run alone, or with a second one published as `new`."""
    out = {OLD_RAW: packed(made.run_file()), OLD_MONTH: packed({"runs": [old or made.page()]}),
           f"ids/{made.ACCOUNT}.json.gz": packed({"slug": made.SLUG}),
           f"users/{made.SLUG}.json.gz": packed({"parser": 99}),
           "users/_stats.json.gz": packed(totals(counted or (2 if new else 1))),
           "users/_stats_acts.json.gz": packed({"v": 1, "actPickVersion": 1, "shopVersion": 1,
                                                "solo": {"actPicks": {}}, "multi": {"actPicks": {}}})}
    if new:
        out[NEW_RAW] = packed({**made.run_file(), "start_time": made.TS + 1})
        out[NEW_MONTH] = packed({"runs": [new]})
    return out


def second(wrong=False, **changes):
    pub = {**made.page(), "ts": made.TS + 1, **changes}
    if wrong:
        pub["timeline"][2]["hpBefore"] = 61
    return pub


@pytest.fixture(autouse=True)
def quiet(monkeypatch, tmp_path, made_up_key):
    rules = [r for r in cp.RULES if r.name in RULES]
    monkeypatch.setattr(cp, "RULES", rules)
    monkeypatch.setattr(cp, "BY_NAME", {r.name: r for r in rules})
    monkeypatch.setattr(cp.Game, "load", classmethod(lambda cls, root=None: made.GAME))
    monkeypatch.setattr(cp, "_GAME", None)
    accepted = tmp_path / "accepted.json"
    accepted.write_text('{"accepted": []}', encoding="utf-8")
    monkeypatch.setattr(ddc, "ACCEPTED", accepted)
    monkeypatch.setattr(ddc, "free_commit_gb", lambda: 100.0)  # not this machine's
    install_ledger(tmp_path)


def folder(tmp_path):
    return tmp_path / "home" / "local_data" / "daily_data_check"


def run(tmp_path, objects, *argv, popups=None, bare=False):
    """(exit code, that check's result, the fake S3, its log lines, the run files it opened)."""
    s3 = FakeS3(objects)
    clock = Clock()
    log_dir = folder(tmp_path)
    before = sum(len(p.read_text(encoding="utf-8")) for p in log_dir.glob("*.log"))
    OPENED.clear()
    if not bare and not {"--all", "--runs"} & set(argv):  # these tests are of the scoped check
        argv = ("--changed", *argv)
    rc = ddc.main(list(argv), client=s3, popup=lambda *a: None if popups is None else popups.append(a), workers=0, home=tmp_path / "home",
                  cache_root=tmp_path / "cache", sleep=clock.sleep, clock=clock,
                  deploy_lock=tmp_path / "deploy.lock", db=FakeDB())
    opened = [p for p in OPENED if Path(p).name.startswith(UNTOUCHED)]
    name = "last_runs.json" if "--runs" in argv else "last.json"
    result = json.loads((log_dir / name).read_text(encoding="utf-8"))
    text = "".join(p.read_text(encoding="utf-8") for p in sorted(log_dir.glob("*.log")))[before:]
    return rc, result, s3, text, opened


def baseline(tmp_path, objects):
    rc, result, *_ = run(tmp_path, objects, "--all")
    assert (rc, result["verdict"]) == (0, "passed"), result


def test_the_read_detector_sees_the_old_runs_files_when_they_are_read(tmp_path):
    """The control for every `opened == []` below."""
    opened = run(tmp_path, bucket(second()), "--all")[4]
    assert {name for name in UNTOUCHED if any(Path(p).name == name for p in opened)} == set(UNTOUCHED)


def test_without_a_baseline_the_first_run_checks_everything_and_records_what_passed(tmp_path):
    rc, result, _, text, _ = run(tmp_path, bucket(second(wrong=True)))
    assert (rc, result["mode"], result["failures_by_rule"]) == (1, "all", {"hp_entering": 1}), text
    assert ddc.FIRST_RUN in text and "baseline stored" in text
    rc, result, _, text, _ = run(tmp_path, bucket(second(wrong=True)))
    assert (rc, result["mode"], result["failures_by_rule"]) == (1, "scoped", {"hp_entering": 1}), text
    assert "judged 1 runs" in text  # the failing run only: the passing one was recorded


def third(wrong=False):
    pub = second(wrong, ts=made.TS + 2)
    raw = packed({**made.run_file(), "start_time": made.TS + 2})
    return {f"raw/{made.ACCOUNT}/20200103T000000Z-c.ndjson.gz": raw,
            f"users/{made.SLUG}/2026-07.json.gz": packed({"runs": [pub]})}


def test_a_failing_run_does_not_stop_passing_ones_and_a_new_failure_alerts(tmp_path):
    baseline(tmp_path, bucket())
    popups: list = []
    old_bad = bucket(second(wrong=True))
    assert run(tmp_path, old_bad, popups=popups)[0] == 1 and len(popups) == 1
    assert run(tmp_path, old_bad, popups=popups)[0] == 1 and len(popups) == 1  # the same failure: said once
    both = {**bucket(second(wrong=True), counted=3), **third()}
    rc, result, _, text, _ = run(tmp_path, both, popups=popups)
    assert result["failures_by_rule"] == {"hp_entering": 1} and "judged 2 runs" in text, text
    assert "judged 1 runs" in run(tmp_path, both)[3]  # the third run passed and was recorded
    worse = {**both, **third(wrong=True)}
    rc, result, *_ = run(tmp_path, worse, popups=popups)
    assert result["failures_by_rule"] == {"hp_entering": 2} and len(popups) == 2
    assert run(tmp_path, bucket(second(), counted=3) | third())[0] == 0  # both put right


def test_a_failing_total_is_compared_again_until_it_is_right(tmp_path):
    baseline(tmp_path, bucket())
    for _ in range(2):
        rc, result, _, text, _ = run(tmp_path, bucket(second(), counted=1))
        assert rc == 1 and set(result["failures_by_rule"]) == {"site_totals"}, text
    assert run(tmp_path, bucket(second()))[0] == 0


@pytest.mark.parametrize("now, expected", [
    (lambda: bucket(second()), {}),
    (lambda: bucket(second(wrong=True)), {"hp_entering"}),
    (lambda: bucket(second(), counted=1), {"site_totals"}),
], ids=["passing", "failing run", "failing total"])
def test_a_scoped_check_gives_what_a_full_one_gives(tmp_path, now, expected):
    baseline(tmp_path, bucket())
    scoped = run(tmp_path, now())[1]
    install_ledger(tmp_path / "full")
    full = run(tmp_path / "full", now(), "--all")[1]
    assert set(full["failures_by_rule"]) == set(expected)
    assert (scoped["mode"], full["mode"]) == ("scoped", "all")
    assert (scoped["verdict"], scoped["failures_by_rule"]) == (full["verdict"], full["failures_by_rule"])


def test_an_upload_with_no_published_run_is_judged_until_it_is_published(tmp_path):
    baseline(tmp_path, bucket())
    unpublished = {k: v for k, v in bucket(second(), counted=1).items() if k != NEW_MONTH}
    for _ in range(2):
        rc, result, _, text, _ = run(tmp_path, unpublished)
        assert rc == 1 and result["failures_by_rule"] == {"completeness": 1}, text
    assert run(tmp_path, bucket(second()))[0] == 0


def wrong_hp_rule(run):
    return 1, cp.differs("timeline[1].hpBefore", run.timeline[1].get("hpBefore"), -1)


def test_a_rule_made_wrong_is_named_and_the_named_command_fails(tmp_path, monkeypatch):
    baseline(tmp_path, bucket())
    wrong = replace(cp.BY_NAME["hp_entering"], fn=wrong_hp_rule)
    monkeypatch.setattr(cp, "RULES", [wrong if r.name == wrong.name else r for r in cp.RULES])
    monkeypatch.setitem(cp.BY_NAME, wrong.name, wrong)
    rc, _, _, text, opened = run(tmp_path, bucket())
    assert rc == 0 and opened == [] and "--all --rules hp_entering" in text, text
    rc, result, *_ = run(tmp_path, bucket(), "--all", "--rules", "hp_entering")
    assert rc == 1 and set(json.loads((folder(tmp_path) / "last_runs.json").read_text())["failures_by_rule"]) == {
        "hp_entering"}
    assert "--all --rules hp_entering" in run(tmp_path, bucket())[3]  # a failure leaves it said


def test_nothing_changed_opens_no_run_file(tmp_path):
    baseline(tmp_path, bucket())
    rc, result, _, text, opened = run(tmp_path, bucket())
    assert (rc, result["verdict"], opened) == (0, "passed", []) and "judged 0 runs" in text


def test_a_mistake_in_a_new_run_fails_without_reading_the_old_one(tmp_path):
    baseline(tmp_path, bucket())
    rc, result, _, text, opened = run(tmp_path, bucket(second(wrong=True)))
    assert (rc, result["failures_by_rule"], opened) == (1, {"hp_entering": 1}, [])
    assert "judged 1 runs" in text
    # a failing run is not recorded: it is judged again, the same way
    again = run(tmp_path, bucket(second(wrong=True)))
    assert again[1]["failures_by_rule"] == {"hp_entering": 1} and "judged 1 runs" in again[3]


def test_a_right_new_run_passes_and_is_not_judged_twice(tmp_path):
    baseline(tmp_path, bucket())
    rc, result, _, text, opened = run(tmp_path, bucket(second()))
    assert (rc, result["verdict"], opened) == (0, "passed", []), text
    assert "judged 0 runs" in run(tmp_path, bucket(second()))[3]


def test_a_mistake_in_a_changed_run_fails_without_reading_the_old_one(tmp_path):
    baseline(tmp_path, bucket(second()))
    rc, result, _, text, opened = run(tmp_path, bucket(second(wrong=True)))
    assert (rc, result["failures_by_rule"], opened) == (1, {"hp_entering": 1}, []), text


def test_a_mistake_in_a_listed_run_fails_and_leaves_the_daily_result_alone(tmp_path):
    baseline(tmp_path, bucket(second()))
    daily = (folder(tmp_path) / "last.json").read_text(encoding="utf-8")
    rc, result, _, text, opened = run(tmp_path, bucket(second(wrong=True)),
                                      "--runs", f"{made.SLUG}:{made.TS + 1}")
    assert (rc, result["failures_by_rule"], opened) == (1, {"hp_entering": 1}, []), text
    assert (folder(tmp_path) / "last.json").read_text(encoding="utf-8") == daily
    assert "as listed" in text
    assert (folder(tmp_path) / "check.holder").read_text(encoding="utf-8") == "listed"


def test_the_totals_are_checked_by_difference(tmp_path):
    baseline(tmp_path, bucket())
    rc, result, _, text, opened = run(tmp_path, bucket(second(), counted=1))  # the totals missed the new run
    assert rc == 1 and set(result["failures_by_rule"]) == {"site_totals"} and opened == [], text
    assert run(tmp_path, bucket(second()))[1]["verdict"] == "passed"
    # and after the baseline moved: a removed run leaves the totals too
    rc, result, _, text, _ = run(tmp_path, bucket(counted=2))
    assert "site_totals" in result["failures_by_rule"], text


def test_a_changed_rule_is_named_with_the_command_and_not_run_over_everything(tmp_path):
    baseline(tmp_path, bucket())
    index = scoped_check.load_baseline(folder(tmp_path))
    index["hashes"]["hp_entering"] = "old"
    scoped_check.save_baseline(folder(tmp_path), index, {})
    for _ in range(2):  # until it is run, it stays said
        rc, _, _, text, opened = run(tmp_path, bucket())
        assert rc == 0 and opened == [] and "--all --rules hp_entering" in text
    assert run(tmp_path, bucket(), "--all", "--rules", "hp_entering")[0] == 0
    assert "--all --rules" not in run(tmp_path, bucket())[3]


def test_a_rule_with_no_scoped_form_is_named_with_its_time(tmp_path, monkeypatch):
    extra = cp.Rule("whole_thing", "x", "y", partial=lambda player: 1, finish=lambda data, parts: (1, [], []))
    monkeypatch.setattr(cp, "RULES", [*cp.RULES, extra])
    monkeypatch.setitem(cp.BY_NAME, extra.name, extra)
    baseline(tmp_path, bucket())
    text = run(tmp_path, bucket(second()))[3]
    assert "not run in scoped mode: whole_thing (0.0 s in the last full check)" in text


def test_a_rule_hash_moves_with_what_the_rule_uses(tmp_path):
    path = tmp_path / "rules.py"
    source = "LIMIT = 1\nOTHER = 1\n\ndef helper():\n    return LIMIT\n\ndef rule(run):\n    return helper()\n"

    def hashed(text):
        path.write_text(text, encoding="utf-8")
        scoped_check._module.cache_clear()
        return scoped_check.closure(path, ["rule"])

    first = hashed(source)
    assert hashed(source.replace("OTHER = 1", "OTHER = 2")) == first
    assert hashed(source.replace("LIMIT = 1", "LIMIT = 2")) != first


def test_under_pytest_the_real_check_cannot_start(tmp_path):
    with pytest.raises(RuntimeError, match="under pytest"):
        ddc.main([])
    with pytest.raises(RuntimeError, match="under pytest"):
        ddc.main([], client=FakeS3({}), home=ddc.ROOT, cache_root=tmp_path)
    for connect in (ddc.connect, ddc.connect_votes):
        with pytest.raises(ddc.Failure, match="may not reach AWS"):
            connect()
    started = []
    assert ddc.start_for_runs([("a", 1)], popen=lambda *a, **k: started.append(a), home=tmp_path) is False
    assert started == [] and not (tmp_path / "local_data").exists()


def test_the_launcher_passes_the_runs_and_never_raises(tmp_path, monkeypatch):
    monkeypatch.delenv("PYTEST_CURRENT_TEST")
    started = []
    assert ddc.start_for_runs([("a", 2), ("a", 1), ("a", 2)], "gamma",
                              popen=lambda cmd, **k: started.append(cmd), home=tmp_path)
    (cmd,) = started
    assert cmd[-2:] == ["--stage", "gamma"] and cmd[1].endswith("daily_data_check.py") and "--runs-file" in cmd
    assert Path(cmd[cmd.index("--runs-file") + 1]).read_text(encoding="utf-8").split() == ["a:1", "a:2"]

    def boom(*a, **k):
        raise OSError("no")

    assert ddc.start_for_runs([("a", 1)], popen=boom, home=tmp_path) is False
    monkeypatch.setenv("PYTEST_CURRENT_TEST", "x")  # pytest takes it down again itself


def test_a_patch_checks_exactly_the_runs_it_touched(monkeypatch):
    seen = []
    monkeypatch.setattr(ddc, "start_for_runs", lambda runs, stage: seen.append((runs, stage)))
    manifest = {"ops": [{"slug": "a", "ts": 1}, {"slug": "b", "ts": 2}]}
    args = type("Args", (), {"bucket": None, "stage": "prod"})
    patch_runs._check_changed(args, manifest)
    assert seen == []  # a folder copy is nobody's page
    args.bucket = "x"
    patch_runs._check_changed(args, manifest)
    assert seen == [([("a", 1), ("b", 2)], "prod")]
    source = Path(patch_runs.__file__).read_text(encoding="utf-8")
    assert source.count("_check_changed(args, manifest)") == 4  # the definition, apply, stamp and undo


def test_a_wrong_total_of_an_item_no_new_run_feeds_fails(tmp_path):
    baseline(tmp_path, bucket())
    wrong = totals(2)
    wrong["solo"]["killers"] = {**wrong["solo"].get("killers", {}), "ENCOUNTER.NOBODY": 3}
    rc, result, _, text, _ = run(tmp_path, {**bucket(second()), "users/_stats.json.gz": packed(wrong)})
    assert rc == 1 and result["failures_by_rule"] == {"site_totals": 1}, text


def test_rerunning_one_tallied_rule_keeps_the_others_stored_tallies(tmp_path, monkeypatch):
    def tally_of(name):
        def rule(run):
            run.tally["made up", name] += 1
            return 1, []
        return cp.Rule(name, "x", "y", rule)

    extra = [tally_of("shop_replay"), tally_of("card_replay")]
    monkeypatch.setattr(cp, "RULES", [*cp.RULES, *extra])
    for r in extra:
        monkeypatch.setitem(cp.BY_NAME, r.name, r)
    baseline(tmp_path, bucket())
    before = scoped_check.load_baseline(folder(tmp_path))["agg"]["tally"]
    assert len(before) == 2
    assert run(tmp_path, bucket(), "--all", "--rules", "shop_replay")[0] == 0
    assert scoped_check.load_baseline(folder(tmp_path))["agg"]["tally"] == before


def test_a_rule_hash_moves_with_the_content_of_an_input_file(tmp_path, monkeypatch):
    monkeypatch.setattr(scoped_check, "ROOT", tmp_path)
    (tmp_path / "js").mkdir()
    rule = cp.Rule("made_up", "x", "y", None, needs=("data.json", "js/*.js", "run.py"))
    seen = set()
    for name in ("data.json", "js/a.js", "run.py"):
        (tmp_path / name).write_text("1", encoding="utf-8")
    seen.add(scoped_check.rule_hash(rule))
    for n, name in enumerate(("data.json", "js/a.js", "run.py"), 2):
        (tmp_path / name).write_text("2" * n, encoding="utf-8")
        seen.add(scoped_check.rule_hash(rule))
    assert len(seen) == 4


def test_a_record_listed_twice_counts_as_a_change(tmp_path):
    baseline(tmp_path, bucket())
    twice = {**bucket(), OLD_MONTH: packed({"runs": [made.page(), made.page()]})}
    assert "judged 1 runs" in run(tmp_path, twice)[3]


def test_a_failing_run_whose_files_are_deleted_still_fails_until_resolved(tmp_path):
    baseline(tmp_path, bucket())
    assert run(tmp_path, bucket(second(wrong=True)))[1]["failures_by_rule"] == {"hp_entering": 1}
    for _ in range(2):
        rc, result, _, text, _ = run(tmp_path, bucket())  # its month and upload are gone
        assert rc == 1 and result["failures_by_rule"] == {"hp_entering": 1}, text
    assert run(tmp_path, bucket(second()))[0] == 0  # back and right
    assert run(tmp_path, bucket())[1]["failures_by_rule"] == {}


def test_a_check_that_cannot_be_imported_does_not_fail_the_patch(monkeypatch, capsys):
    monkeypatch.setitem(sys.modules, "daily_data_check", None)
    patch_runs._check_changed(type("Args", (), {"bucket": "x", "stage": "prod"}), {"ops": []})
    assert "NOT started" in capsys.readouterr().err


def whole_rule(monkeypatch, state):
    """A rule scoped mode does not run: state is "ok", "bad" or "crash"."""
    def finish(data, parts):
        if state[0] == "crash":
            raise ValueError("made up")
        return 1, [("x", 1, 2)] if state[0] == "bad" else [], []

    extra = cp.Rule("whole_thing", "x", "y", partial=lambda player: 1, finish=finish)
    monkeypatch.setattr(cp, "RULES", [*cp.RULES, extra])
    monkeypatch.setitem(cp.BY_NAME, extra.name, extra)


@pytest.mark.parametrize("argv", [("--all",), ("--all", "--rules", "whole_thing")], ids=["full", "one rule"])
def test_a_failed_whole_site_rule_fails_every_check_until_it_passes(tmp_path, monkeypatch, argv):
    state = ["ok"]
    whole_rule(monkeypatch, state)
    baseline(tmp_path, bucket())
    state[0] = "bad"
    assert run(tmp_path, bucket(), *argv)[0] == 1
    for n, now in enumerate(("bad", "crash")):
        state[0] = now
        rc, result, _, text, _ = run(tmp_path, site_file(n))
        assert (rc, result["verdict"], list(result["failures_by_rule"])) == (1, "failed", ["whole_thing"]), text
    assert run(tmp_path, bucket(), "--all")[1]["verdict"] == "failed"  # a full run that crashed keeps it
    assert run(tmp_path, bucket())[0] == 1
    state[0] = "ok"
    assert run(tmp_path, site_file(2))[1]["verdict"] == "passed"
    assert "running again" not in run(tmp_path, site_file(2))[3]


def site_file(n):
    """The old run's files, and a site-wide one that holds `n`."""
    return {**bucket(), "users/_index.json.gz": packed({"n": n})}


def test_a_failed_whole_site_rule_is_judged_again_only_when_something_it_could_read_changed(tmp_path, monkeypatch):
    state = ["bad"]
    whole_rule(monkeypatch, state)
    assert run(tmp_path, site_file(0), "--all")[1]["verdict"] == "failed"
    state[0] = "ok"  # unseen until the rule runs
    popups: list = []
    rc, result, _, text, opened = run(tmp_path, site_file(0), popups=popups)
    assert (rc, result["verdict"], result["failures_by_rule"], opened) == (1, "failed", {"whole_thing": 1}, []), text
    assert "still failing, not judged again: whole_thing: 1 findings, last judged " in text
    assert "last judged unknown" not in text and "read 0 runs from" in text, text
    assert "running again" not in text
    rc, result, _, text, _ = run(tmp_path, site_file(1))  # only a site-wide file changed
    assert (rc, result["verdict"]) == (0, "passed") and "running again" in text, text


@pytest.mark.parametrize("wrong, rule", [(lambda: bucket(second()), "site_totals"),
                                         (lambda: bucket(second()), "hp_entering")])
def test_a_failed_named_rule_is_not_forgotten_by_the_next_scoped_check(tmp_path, monkeypatch, wrong, rule):
    baseline(tmp_path, wrong())
    broken = [True]
    if rule == "site_totals":
        real = cp.compare_totals
        monkeypatch.setattr(cp, "compare_totals", lambda *a: (
            [("made up", 1, 2)] if broken[0] else real(*a)[0], []))
    else:
        real = cp.BY_NAME[rule]
        bad = replace(real, fn=lambda run: (1, cp.differs("x", 1, 2)) if broken[0] else real.fn(run))
        monkeypatch.setattr(cp, "RULES", [bad if r.name == rule else r for r in cp.RULES])
        monkeypatch.setitem(cp.BY_NAME, rule, bad)
    assert run(tmp_path, wrong(), "--all", "--rules", rule)[0] == 1
    rc, result, _, text, _ = run(tmp_path, wrong())
    assert rc == 1 and set(result["failures_by_rule"]) == {rule}, text
    broken[0] = False
    assert run(tmp_path, wrong())[0] == 0


def test_a_right_listed_gamma_run_passes(tmp_path, monkeypatch):
    import deploy
    monkeypatch.setitem(deploy.DATA_BUCKETS, "gamma", "made-up")
    rc, result, _, text, _ = run(tmp_path, bucket(second()), "--runs", f"{made.SLUG}:{made.TS + 1}",
                                 "--stage", "gamma")
    assert (rc, result["verdict"], result["not_checked"]) == (0, "passed", []), text
    assert "out of scope on gamma: site_totals" in text


def test_a_full_check_keeps_the_failure_of_a_run_whose_files_are_gone(tmp_path):
    baseline(tmp_path, bucket())
    assert run(tmp_path, bucket(second(wrong=True)))[0] == 1
    for argv in (("--all",), ()):
        rc, result, _, text, _ = run(tmp_path, bucket(), *argv)
        assert rc == 1 and result["failures_by_rule"] == {"hp_entering": 1}, text
    assert run(tmp_path, bucket(second()), "--all")[0] == 0
    assert run(tmp_path, bucket())[0] == 0


def test_totals_skipped_after_an_input_file_changed_are_not_checked_not_passed(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "made_up.json").write_text("1", encoding="utf-8")
    monkeypatch.setattr(scoped_check, "ROOT", repo)
    totals_rule = replace(cp.BY_NAME["site_totals"], needs=("made_up.json",))
    monkeypatch.setattr(cp, "RULES", [totals_rule if r.name == "site_totals" else r for r in cp.RULES])
    monkeypatch.setitem(cp.BY_NAME, "site_totals", totals_rule)
    baseline(tmp_path, bucket())
    (repo / "made_up.json").write_text("22", encoding="utf-8")
    popups: list = []
    rc, result, _, text, _ = run(tmp_path, bucket(), popups=popups)
    assert (rc, result["verdict"]) == (1, "not checked") and text.rstrip().endswith("--- not checked"), text
    assert "input file changed: made_up.json" in text and "its code changed" not in text, text
    assert "--all --rules site_totals" in popups[0][1]
    assert run(tmp_path, bucket(), "--all", "--rules", "site_totals")[0] == 0
    assert run(tmp_path, bucket())[1]["verdict"] == "passed"


def test_a_failure_naming_no_run_holds_no_run_and_stays_until_a_full_check_passes(tmp_path, monkeypatch):
    state = ["bad"]
    extra = cp.Rule("field_coverage", "x", "y", partial=lambda player: 1,
                    finish=lambda data, parts: (1, [("x", 1, 2)] if state[0] == "bad" else [], []))
    monkeypatch.setattr(cp, "RULES", [*cp.RULES, extra])
    monkeypatch.setitem(cp.BY_NAME, extra.name, extra)
    assert run(tmp_path, bucket(), "--all")[1]["verdict"] == "failed"
    for now in ("bad", "ok"):  # put right, but not run over every run: still failing
        state[0] = now
        rc, result, _, text, opened = run(tmp_path, bucket())
        assert (rc, result["verdict"], result["failures_by_rule"], opened) == (1, "failed", {"field_coverage": 1}, [])
        assert "read 0 runs from" in text, text
        assert "still failing, not judged again: field_coverage: 1 findings, last judged 2" in text, text
    rc, result, _, text, _ = run(tmp_path, bucket(second()))  # a scoped pass over a new run does not clear it
    assert result["verdict"] == "failed" and "judged 1 runs" in text, text
    assert "judged 0 runs" in run(tmp_path, bucket(second()))[3]  # and the new run was recorded
    assert run(tmp_path, bucket(second()), "--all")[1]["verdict"] == "passed"
    rc, result, _, text, _ = run(tmp_path, bucket(second()))
    assert (rc, result["verdict"]) == (0, "passed") and "still failing" not in text, text


def test_the_source_stamp_moves_with_the_wording_files(tmp_path, monkeypatch):
    from number_checks import game_data
    wording = tmp_path / "localization" / "eng"
    wording.mkdir(parents=True)
    monkeypatch.setattr(game_data, "SOURCE", str(tmp_path))
    for name in ("relics.json", "potions.json"):
        before = scoped_check.source_stamp()
        (wording / name).write_text("{}", encoding="utf-8")
        assert scoped_check.source_stamp() != before, name


def test_a_changed_game_source_file_reruns_a_failed_source_rule(tmp_path, monkeypatch):
    from number_checks import game_data
    source = tmp_path / "pck" / "src" / "Core" / "Models" / "Cards"
    source.mkdir(parents=True)
    (source / "A.cs").write_text("1", encoding="utf-8")
    monkeypatch.setattr(game_data, "SOURCE", str(tmp_path / "pck"))
    state = ["bad"]
    extra = cp.Rule("game_values", "x", "y", partial=lambda player: 1,
                    finish=lambda data, parts: (1, [("x", 1, 2)] if state[0] == "bad" else [], []))
    monkeypatch.setattr(cp, "RULES", [*cp.RULES, extra])
    monkeypatch.setitem(cp.BY_NAME, extra.name, extra)
    assert run(tmp_path, bucket(), "--all")[1]["verdict"] == "failed"
    state[0] = "ok"
    assert "running again" not in run(tmp_path, bucket())[3]
    (source / "A.cs").write_text("22", encoding="utf-8")
    rc, result, _, text, _ = run(tmp_path, bucket())
    assert (rc, result["verdict"]) == (0, "passed") and "running again" in text, text


def test_a_failed_total_with_a_stale_hash_stays_failing_until_compared_and_passing(tmp_path, monkeypatch):
    baseline(tmp_path, bucket())
    index = scoped_check.load_baseline(folder(tmp_path))
    index["hashes"]["site_totals"] = "old"
    scoped_check.save_baseline(folder(tmp_path), index, {})
    broken = [True]
    real = cp.compare_totals
    monkeypatch.setattr(cp, "compare_totals", lambda *a: (
        [("made up", 1, 2)] if broken[0] else real(*a)[0], []))
    argv = ("--all", "--rules", "site_totals")
    assert run(tmp_path, bucket(), *argv)[0] == 1
    for now in (True, False):  # put right but not compared yet: still failing
        broken[0] = now
        rc, result, _, text, _ = run(tmp_path, bucket())
        assert (rc, result["verdict"], result["failures_by_rule"]) == (1, "failed", {"site_totals": 1}), text
        assert "still failing, not judged again: site_totals: 1 findings, last judged 2" in text, text
    assert run(tmp_path, bucket(), *argv)[0] == 0
    rc, result, _, text, _ = run(tmp_path, bucket())
    assert (rc, result["verdict"]) == (0, "passed") and "still failing" not in text, text


def test_the_daily_check_runs_every_site_wide_rule_and_total_without_reading_old_runs(tmp_path, monkeypatch):
    state = ["ok"]
    whole_rule(monkeypatch, state)
    compared = []
    real = cp.compare_totals
    monkeypatch.setattr(cp, "compare_totals", lambda *a: (compared.append(1), real(*a))[1])
    baseline(tmp_path, bucket())
    for _ in range(2):  # nothing changed, and still every site-wide rule and total
        compared.clear()
        rc, result, _, text, _ = run(tmp_path, bucket(), bare=True)
        assert (rc, result["mode"], result["verdict"]) == (0, "daily", "passed"), text
        assert "running site-wide rules, over every run: whole_thing" in text and compared, text
        assert "judged 0 runs" in text and "baseline stored" in text, text
        assert "not checked" not in text and "not run in scoped mode" not in text, text
        assert result["not_checked"] == [] and result["site_wide"] == [], result
    state[0] = "bad"  # nothing changed at all
    rc, result, _, text, _ = run(tmp_path, bucket(), bare=True)
    assert (rc, result["failures_by_rule"]) == (1, {"whole_thing": 1}), text
    state[0] = "ok"
    assert run(tmp_path, bucket(second()), bare=True)[1]["verdict"] == "passed"
    rc, result, _, text, _ = run(tmp_path, bucket(second(wrong=True)), bare=True)
    assert (result["mode"], result["failures_by_rule"]) == ("daily", {"hp_entering": 1}), text
    assert "judged 1 runs" in run(tmp_path, bucket(second(wrong=True)), bare=True)[3]  # still failing


def test_the_daily_check_without_a_baseline_checks_every_run(tmp_path):
    rc, result, _, text, _ = run(tmp_path, bucket(), bare=True)
    assert (rc, result["mode"]) == (0, "all") and ddc.FIRST_RUN in text and "baseline stored" in text, text


def test_the_daily_check_runs_a_moved_rule_over_every_run(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "made_up.json").write_text("1", encoding="utf-8")
    monkeypatch.setattr(scoped_check, "ROOT", repo)
    rule = replace(cp.BY_NAME["hp_entering"], needs=("made_up.json",))
    monkeypatch.setattr(cp, "RULES", [rule if r.name == rule.name else r for r in cp.RULES])
    monkeypatch.setitem(cp.BY_NAME, rule.name, rule)
    baseline(tmp_path, bucket())
    (repo / "made_up.json").write_text("22", encoding="utf-8")
    rc, result, _, text, opened = run(tmp_path, bucket(), bare=True)
    assert (rc, result["mode"]) == (0, "daily") and opened, text
    assert "checking these rules over every run, as they changed: hp_entering (input file changed: made_up.json)" \
        in text, text
    assert "checking these rules" not in run(tmp_path, bucket(), bare=True)[3]  # its new hash was stored


@pytest.mark.parametrize("free, says", [(4.6, "3 of 6 workers"), (3.6, "1 of 6 workers"), (64.0, "6 of 6 workers")])
def test_fewer_workers_when_memory_is_short(tmp_path, monkeypatch, free, says):
    baseline(tmp_path, bucket())
    used = []
    real = scoped_check.judge
    monkeypatch.setattr(scoped_check, "judge", lambda *a: (used.append(a[6]), real(*a[:6], 0, *a[7:]))[1])
    monkeypatch.setattr(ddc, "free_commit_gb", lambda: free)
    monkeypatch.setattr(ddc, "WORKERS", 6)
    s3 = FakeS3(bucket())
    clock = Clock()
    assert ddc.main([], client=s3, popup=lambda *a: None, workers=6, home=tmp_path / "home",
                    cache_root=tmp_path / "cache", sleep=clock.sleep, clock=clock,
                    deploy_lock=tmp_path / "deploy.lock", db=FakeDB()) == 0
    log = "".join(p.read_text(encoding="utf-8") for p in folder(tmp_path).glob("*.log"))
    assert says in log and used == [int(says[0])], log


@pytest.mark.parametrize("argv, needed", [((), "3.5"), (("--all",), "8.0")])
def test_too_little_memory_for_one_worker_fails_clearly(tmp_path, monkeypatch, argv, needed):
    baseline(tmp_path, bucket())
    monkeypatch.setattr(ddc, "free_commit_gb", lambda: 2.0)
    popups: list = []
    rc, result, s3, text, _ = run(tmp_path, bucket(), *argv, popups=popups, bare=True)
    said = f"not enough memory: 2.0 GB free, about {needed} GB needed"
    assert (rc, result["verdict"]) == (1, "error") and said in result["reason"], result
    assert said in text and said in popups[0][1] and s3.got == [], text


def test_the_free_memory_of_this_machine_can_be_read(monkeypatch):
    monkeypatch.undo()
    free = ddc.free_commit_gb()
    assert free is None if sys.platform != "win32" else 0 < free < 100_000


def allocate_too_much(*_):
    raise MemoryError("made up secret account")


def test_a_memory_error_logs_its_frames_and_no_message(tmp_path, monkeypatch):
    baseline(tmp_path, bucket())
    monkeypatch.setattr(scoped_check, "judge", allocate_too_much)
    rc, result, _, text, _ = run(tmp_path, bucket(), bare=True)
    assert (rc, result["verdict"]) == (1, "error") and "out of memory (MemoryError)" in result["reason"], result
    assert "in allocate_too_much" in text and "test_scoped_check.py:" in text, text
    assert "secret account" not in text + json.dumps(result), text


def test_a_rule_that_runs_out_of_memory_logs_its_frames(tmp_path, monkeypatch):
    rule = replace(cp.BY_NAME["hp_entering"], fn=allocate_too_much)
    monkeypatch.setattr(cp, "RULES", [rule if r.name == rule.name else r for r in cp.RULES])
    monkeypatch.setitem(cp.BY_NAME, rule.name, rule)
    rc, result, _, text, _ = run(tmp_path, bucket(), "--all")
    assert rc == 1 and "out of memory (MemoryError)" in result["reason"], result
    assert "traceback: " in text and "in allocate_too_much" in text and "secret account" not in text, text


def test_a_workers_traceback_is_kept_without_its_message():
    error = ValueError("made up secret")
    error.__cause__ = Exception()
    error.__cause__.tb = ('\n"""\nTraceback (most recent call last):\n  File "C:\\x\\deep.py", line 7, in work\n'
                          '    raise ValueError("made up secret")\nValueError: made up secret\n"""')
    assert ddc.frames(error) == ["worker: deep.py:7 in work"]


def test_a_passing_scoped_check_says_which_site_wide_rules_it_did_not_check(tmp_path, monkeypatch):
    whole_rule(monkeypatch, ["ok"])
    baseline(tmp_path, bucket())
    rc, result, _, text, _ = run(tmp_path, bucket(second()))
    assert (rc, result["verdict"]) == (0, "passed"), text
    line = "site-wide rules not checked: whole_thing"
    assert line in text and result["site_wide"] == [line], text
    assert line in ddc.warning_line(folder(tmp_path))


def test_writing_to_a_checks_index_leaves_the_loaded_baseline_as_it_was(tmp_path):
    before = {**scoped_check.empty_index(), "keys": {"m": "1", "r": "2"}, "pending": {}, "players": {"p": {
        "slug": "p", "parser": 1, "months": {"m": {1: "a", 2: "b", 3: "c"}}, "raw": {"r": [1, 2]},
        "accounts": ["9"]}}, "agg": {"site_totals": {"allRuns": 3, "t": {"x": [1, 1]}}, "player_list": {"p": {1: 1}},
                                     "party_copies": {"g": {("p", 1): 1}}}}
    stored = copy.deepcopy(before)
    index, _ = scoped_check.update(before, tmp_path, before["keys"])
    scoped_check.settle(index, {"p": {1, 2}}, [{"rule": "hp_entering", "run": "p", "ts": 1}], set())
    scoped_check.forget(index, "p", 2)
    agg, owned = dict(before["agg"]), {}
    values = {"site_totals": {"allRuns": 1, "t": {"x": [1, 0]}}, "player_list": 2,
              "party_copies": [("g", 2)]}
    scoped_check.move(agg, "p", 2, values, 1, owned)
    scoped_check.move(agg, "p", 2, values, 1, owned)
    assert before == stored
    assert index["players"]["p"]["months"]["m"] == {1: "", 3: "c"} and index["keys"]["m"] == ""
    assert index["pending"] and agg["site_totals"] == {"allRuns": 5, "t": {"x": [3, 1]}}
    assert agg["party_copies"]["g"] == {("p", 1): 1, ("p", 2): ("g", 2)}


def test_a_scoped_check_copies_no_baseline_whole_and_writes_into_none(tmp_path, monkeypatch):
    baseline(tmp_path, bucket())
    loaded, copies, real_load, real_copy = [], [], scoped_check.load_baseline, copy.deepcopy

    def load(where):
        index = real_load(where)
        loaded.append((index, real_copy(index)))
        return index

    def deepcopy(value, *a):
        if Path(sys._getframe(1).f_code.co_filename).name in ("scoped_check.py", "daily_data_check.py"):
            copies.append(value)
        return real_copy(value, *a)

    monkeypatch.setattr(scoped_check, "load_baseline", load)
    monkeypatch.setattr(copy, "deepcopy", deepcopy)
    assert run(tmp_path, bucket(second(wrong=True)))[0] == 1
    ((index, stored),) = loaded
    assert index == stored and copies == []


def test_saving_the_baseline_writes_only_the_players_whose_counts_changed(tmp_path, monkeypatch):
    index = {**scoped_check.empty_index(), "players": {"a": {}, "b": {}, "c": {}}}
    counts = {p: {1: {"tally": {p: 1}}} for p in "abc"}
    scoped_check.save_baseline(tmp_path, index, counts, fresh=True)
    live = tmp_path / "baseline"
    of = lambda p: live / scoped_check._player_file(p)
    before = {p: (of(p).stat().st_ino, of(p).read_bytes()) for p in "abc"}
    written, real = [], scoped_check._dump
    monkeypatch.setattr(scoped_check, "_dump", lambda path, doc: (written.append(path.name), real(path, doc))[1])
    changed = {1: {"tally": {"b": 2}}}
    for fresh in (False, True):  # a scoped check's, then a full one's
        written.clear()
        given = {"a": counts["a"], "b": changed, **({"c": counts["c"]} if fresh else {})}
        scoped_check.save_baseline(tmp_path, index, given, fresh=fresh)
        assert written == ([scoped_check._player_file("b")] if not fresh else []) + ["index.pkl.gz"]
        for p in "ac":
            assert (of(p).stat().st_ino, of(p).read_bytes()) == before[p]
        assert scoped_check.load_contrib(tmp_path, "b") == changed
    scoped_check.save_baseline(tmp_path, index, {"a": counts["a"]}, fresh=True)
    assert not of("b").exists()


def test_a_save_that_dies_leaves_the_stored_baseline(tmp_path, monkeypatch):
    index = {**scoped_check.empty_index(), "players": {"a": {}, "b": {}}}
    scoped_check.save_baseline(tmp_path, index, {"a": {1: 1}, "b": {1: 1}}, fresh=True)
    live = tmp_path / "baseline"
    before = {p.name: p.read_bytes() for p in live.iterdir()}
    real = scoped_check._dump

    def dies(path, doc):
        if path.name == "index.pkl.gz":
            raise KeyboardInterrupt
        real(path, doc)

    monkeypatch.setattr(scoped_check, "_dump", dies)
    with pytest.raises(KeyboardInterrupt):
        scoped_check.save_baseline(tmp_path, index, {"b": {1: 2}})
    assert {p.name: p.read_bytes() for p in live.iterdir()} == before


def test_a_kept_rule_hash_saves_the_code_walk_and_moves_with_the_code(tmp_path, monkeypatch):
    import importlib.util
    monkeypatch.setattr(scoped_check, "ROOT", tmp_path)
    (tmp_path / "data.json").write_text("1", encoding="utf-8")
    code = tmp_path / "made_rules.py"
    helper = tmp_path / "made_helper.py"
    helper.write_text("LIMIT = 1\n", encoding="utf-8")
    code.write_text("from made_helper import LIMIT\n\ndef check(run):\n    return LIMIT\n", encoding="utf-8")
    spec = importlib.util.spec_from_file_location("made_rules", code)
    module = importlib.util.module_from_spec(spec)
    monkeypatch.syspath_prepend(str(tmp_path))
    spec.loader.exec_module(module)
    rule = cp.Rule("made_up", "x", "y", module.check, needs=("data.json",))
    walks, real = [], scoped_check.closure
    monkeypatch.setattr(scoped_check, "closure", lambda *a: (walks.append(a), real(*a))[1])

    def check(read=True):  # as one run of the check does it
        walks.clear()
        scoped_check.open_rule_cache(tmp_path, read)
        found = scoped_check.rule_hash(rule)
        assert scoped_check.rule_hash(rule) == found
        scoped_check.save_rule_cache()
        return found, len(walks)

    try:
        first, walked = check()
        assert walked == 2  # the rule's own code and the shared harness
        assert check() == (first, 0)
        assert check(read=False) == (first, 2)  # a full check works it out again
        helper.write_text("LIMIT = 22\n", encoding="utf-8")  # code the rule uses, in another file
        second_hash, walked = check()
        assert second_hash != first and walked == 2
        (tmp_path / "data.json").write_text("22", encoding="utf-8")
        third_hash, walked = check()
        assert third_hash != second_hash and walked == 2
    finally:
        scoped_check._parts_file = None


def test_only_a_full_check_works_every_rule_hash_out_again(tmp_path, monkeypatch):
    reads, real = [], scoped_check.open_rule_cache
    monkeypatch.setattr(scoped_check, "open_rule_cache", lambda where, read: (reads.append(read), real(where, read)))
    baseline(tmp_path, bucket())
    run(tmp_path, bucket())
    assert reads == [False, True] and (folder(tmp_path) / "rule_parts.json").is_file()


@pytest.mark.parametrize("bare", [True, False], ids=["daily", "changed"])
def test_page_run_sees_every_run_of_a_touched_player(tmp_path, monkeypatch, bare):
    seen: list = []
    rule = cp.Rule("page_run", "x", "y", partial=lambda player: sorted(player.pubs),
                   finish=lambda data, parts: (seen.extend(parts.values()), (1, [], []))[1])
    monkeypatch.setattr(cp, "RULES", [*cp.RULES, rule])
    monkeypatch.setitem(cp.BY_NAME, rule.name, rule)
    baseline(tmp_path, bucket())
    seen.clear()
    rc, result, _, text, _ = run(tmp_path, bucket(second()), bare=bare)
    assert (rc, seen) == (0, [[made.TS, made.TS + 1]]), text


def test_a_rule_that_checked_too_little_in_a_full_check_stays_failing(tmp_path, monkeypatch):
    def least(n):
        rule = replace(cp.BY_NAME["hp_entering"], least=n)
        monkeypatch.setattr(cp, "RULES", [rule if r.name == rule.name else r for r in cp.RULES])
        monkeypatch.setitem(cp.BY_NAME, rule.name, rule)

    least(100)
    rc, result, _, text, _ = run(tmp_path, bucket(), "--all")
    assert rc == 1 and "nothing checked: hp_entering" in result["reason"], text
    for _ in range(2):
        rc, result, _, text, _ = run(tmp_path, bucket(), bare=True)
        assert (rc, result["mode"], result["verdict"]) == (1, "daily", "failed"), text
        assert "nothing checked: hp_entering" in result["reason"], text
    least(0)
    assert run(tmp_path, bucket(), "--all")[0] == 0
    assert run(tmp_path, bucket(), bare=True)[0] == 0


# -- a change rechecks only what it affects -----------------------------------

REAL_RULES = list(cp.RULES)  # before the fixture narrows them


def lax_rule(run):
    """hp_entering before a fix: it finds nothing."""
    return 1, []


def broken_rule(run):
    raise RuntimeError("made up")


def with_fn(monkeypatch, name, fn):
    rule = replace(cp.BY_NAME[name], fn=fn)
    monkeypatch.setattr(cp, "RULES", [rule if r.name == name else r for r in cp.RULES])
    monkeypatch.setitem(cp.BY_NAME, name, rule)


def stored(tmp_path):
    return scoped_check.load_baseline(folder(tmp_path))


def test_a_changed_rule_catches_an_old_wrong_number_as_a_full_check_does(tmp_path, monkeypatch):
    objects = bucket(second(), old={**made.page(), "timeline": second(wrong=True)["timeline"]})
    real = cp.BY_NAME["hp_entering"].fn
    with_fn(monkeypatch, "hp_entering", lax_rule)
    baseline(tmp_path, objects)
    old_hash = stored(tmp_path)["hashes"]["hp_entering"]
    with_fn(monkeypatch, "hp_entering", real)
    rc, result, _, text, opened = run(tmp_path, objects, bare=True)
    assert (rc, result["mode"], result["failures_by_rule"]) == (1, "daily", {"hp_entering": 1}), text
    assert opened and "checking these rules over every run, as they changed: hp_entering (" in text, text
    (again,) = [x for x in text.splitlines() if x.startswith("running ")]
    assert "hp_entering" in again and "deck" not in again and "identity" not in again, again
    assert stored(tmp_path)["hashes"]["hp_entering"] != old_hash
    rc, result, _, text, _ = run(tmp_path, objects, bare=True)  # the failing run is remembered
    assert (rc, result["failures_by_rule"]) == (1, {"hp_entering": 1}) and "judged 1 runs" in text, text
    assert run(tmp_path, objects, "--all")[1]["failures_by_rule"] == result["failures_by_rule"]


def test_a_changed_rule_that_crashes_stays_moved(tmp_path, monkeypatch):
    real = cp.BY_NAME["hp_entering"].fn
    baseline(tmp_path, bucket())
    with_fn(monkeypatch, "hp_entering", broken_rule)
    for _ in range(2):  # rerun each time until it answers
        rc, _, _, text, _ = run(tmp_path, bucket(), bare=True)
        assert rc == 1 and "checking these rules over every run" in text, text
        assert stored(tmp_path)["hashes"]["hp_entering"] == "rejected"
    with_fn(monkeypatch, "hp_entering", real)
    assert run(tmp_path, bucket(), bare=True)[0] == 0


def test_a_moved_stored_rule_has_its_figures_rebuilt_over_every_run(tmp_path):
    baseline(tmp_path, bucket(second()))
    good = stored(tmp_path)
    bad = {**good, "hashes": {**good["hashes"], "site_totals": "old"}, "agg": {**good["agg"], "site_totals": {}}}
    scoped_check.save_baseline(folder(tmp_path), bad, {})
    rc, _, _, text, _ = run(tmp_path, bucket(second()), bare=True)
    assert rc == 0 and "checking these rules over every run, as they changed: site_totals" in text, text
    assert stored(tmp_path)["agg"]["site_totals"] == good["agg"]["site_totals"]
    assert stored(tmp_path)["hashes"]["site_totals"] == good["hashes"]["site_totals"]


def made_repo(tmp_path, monkeypatch, files):
    """A made-up repo whose rules are the functions of rules.py, listing every file of parser/."""
    import importlib.util
    monkeypatch.setattr(scoped_check, "ROOT", tmp_path)
    (tmp_path / "parser").mkdir()
    for name, text in files.items():
        (tmp_path / name).write_text(text, encoding="utf-8")
    spec = importlib.util.spec_from_file_location("made_up_rules", tmp_path / "rules.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    def hashes():
        scoped_check._module.cache_clear()
        scoped_check._refs.cache_clear()
        scoped_check._parts.clear()
        return {n: scoped_check.rule_hash(cp.Rule(n, "x", "y", getattr(module, n), needs=("parser/*.py",)))
                for n in ("first", "second")}

    def moved(name, text):
        before = hashes()
        (tmp_path / name).write_text(text, encoding="utf-8")
        return {n for n, h in hashes().items() if before[n] != h}

    return moved


PARSED = {"rules.py": "def first(run):\n    from parser.one import helper\n    return helper()\n\n"
                      "def second(run):\n    return 'parser/script.py'\n",
          "parser/one.py": "def helper():\n    return 1\n\ndef unused():\n    return 1\n",
          "parser/script.py": "print(1)\n",
          "parser/wording.py": "TEXT = 'a'\n"}


def test_a_helper_of_one_rule_moves_that_rule_only(tmp_path, monkeypatch):
    moved = made_repo(tmp_path, monkeypatch, PARSED)
    # the helper is imported inside the function, the script is used by its path
    assert moved("parser/one.py", PARSED["parser/one.py"].replace("return 1", "return 2", 1)) == {"first"}
    assert moved("parser/script.py", "print(2)\n") == {"second"}


def test_wording_no_rule_runs_moves_nothing(tmp_path, monkeypatch):
    moved = made_repo(tmp_path, monkeypatch, PARSED)
    assert moved("parser/wording.py", "TEXT = 'b'\n") == set()


def test_what_the_real_rules_count(monkeypatch):
    from number_checks import registry
    monkeypatch.setattr(cp, "RULES", REAL_RULES)
    monkeypatch.setattr(cp, "BY_NAME", {r.name: r for r in REAL_RULES})
    stamp, counted = scoped_check._code_stamp(), {}
    for rule in REAL_RULES:
        _, inputs, _, code, _ = scoped_check._rule_parts(rule, stamp)
        counted[rule.name] = set(inputs) | {Path(f).relative_to(scoped_check.ROOT).as_posix() for f in code
                                            if Path(f).is_relative_to(scoped_check.ROOT)}
    ingest = "infra/lambda/ingest/"
    for name in ("digest_html", "rejects", "known_mods"):
        assert not [r for r, files in counted.items() if f"{ingest}{name}.py" in files], name
    assert registry.needs_of(REAL_RULES[0])  # what check_published --changed goes by is not narrowed
    for rule, file in (("debuff_list", ingest + "measured.py"), ("page_partners", "build_site.py"),
                       ("gold_balance", "tools/number_checks/balance_exceptions.json"),
                       ("hp_balance", "tools/number_checks/balance_exceptions.json"),
                       ("page_run", "run.py"), ("deck", "run.py")):
        assert file in counted[rule], (rule, file)


def moved_tally(tmp_path, monkeypatch):
    """A baseline holding a made-up tally under an old hash of shop_replay."""
    monkeypatch.setattr(scoped_check, "TALLIED", ("hp_entering",))
    monkeypatch.setattr(scoped_check, "tallies", lambda keep: {})
    baseline(tmp_path, bucket())
    good = stored(tmp_path)
    runs = scoped_check.load_contrib(folder(tmp_path), made.SLUG)
    runs = {ts: {**v, "tally": {("made", "up"): 1}} for ts, v in runs.items()}
    good.update(hashes={**good["hashes"], "hp_entering": "old"}, agg={**good["agg"], "tally": {("made", "up"): 1}})
    scoped_check.save_baseline(folder(tmp_path), good, {made.SLUG: runs})
    return runs


def few(run):
    return 0, []


@pytest.mark.parametrize("how", ["crash", "under_least", "timeout"])
def test_a_rejected_rerun_keeps_the_stored_figures_and_hash(tmp_path, monkeypatch, how):
    runs = moved_tally(tmp_path, monkeypatch)
    if how == "timeout":
        monkeypatch.setattr(ddc, "BUDGET_S", 0)
    else:
        with_fn(monkeypatch, "hp_entering", broken_rule if how == "crash" else few)
    assert run(tmp_path, bucket(), bare=True)[0] == 1
    after = stored(tmp_path)
    assert after["hashes"]["hp_entering"] == "rejected" and after["agg"]["tally"] == {("made", "up"): 1}
    assert scoped_check.load_contrib(folder(tmp_path), made.SLUG) == runs


def test_a_run_added_while_a_rerun_was_rejected_is_counted_after_a_revert(tmp_path, monkeypatch):
    def tallying(run):
        run.tally["made up"] += 1
        return 1, []

    monkeypatch.setattr(scoped_check, "TALLIED", ("hp_entering",))
    with_fn(monkeypatch, "hp_entering", tallying)
    baseline(tmp_path, bucket())
    with_fn(monkeypatch, "hp_entering", few)
    assert run(tmp_path, bucket(second()), bare=True)[0] == 1
    with_fn(monkeypatch, "hp_entering", tallying)
    assert run(tmp_path, bucket(second()), bare=True)[0] == 0
    install_ledger(tmp_path / "full")
    assert run(tmp_path / "full", bucket(second()), "--all")[0] == 0
    daily, full = stored(tmp_path), stored(tmp_path / "full")
    assert daily["agg"]["tally"] == full["agg"]["tally"]
    assert (scoped_check.load_contrib(folder(tmp_path), made.SLUG)
            == scoped_check.load_contrib(folder(tmp_path / "full"), made.SLUG))


def test_every_binding_of_a_name_and_every_setting_moves_the_hash(tmp_path, monkeypatch):
    source = ("FAST = True\nif FAST:\n    def helper():\n        return 1\n"
              "else:\n    def helper():\n        return 2\n\ndef rule(run):\n    return helper()\n")

    def code(text):
        (tmp_path / "branches.py").write_text(text, encoding="utf-8")
        scoped_check._module.cache_clear()
        scoped_check._refs.cache_clear()
        return sorted(scoped_check.closure(tmp_path / "branches.py", ["rule"]).values())

    first = code(source)
    assert code(source.replace("return 1", "return 3")) != first
    assert code(source.replace("if FAST:", "if not FAST:")) != first
    rule = cp.BY_NAME["hp_entering"]
    changes = ({"least": 5}, {"log": True}, {"relies": ("deck",)}, {"compared": (("a", "b", 1),)})
    assert len({scoped_check._settings(replace(rule, **c)) for c in ({}, *changes)}) == 5
    assert scoped_check.rule_hash(rule) != scoped_check.rule_hash(replace(rule, least=5))


def test_a_child_python_counts_what_it_imports(tmp_path, monkeypatch):
    moved = made_repo(tmp_path, monkeypatch, {
        **PARSED, "parser/child.py": "X = 1\n", "rules.py":
        "import subprocess\nimport sys\n\ndef first(run):\n    code = 'import parser.child'\n"
        "    return subprocess.run([sys.executable, '-c', code])\n\ndef second(run):\n    return 1\n"})
    assert moved("parser/child.py", "X = 2\n") == {"first"}
