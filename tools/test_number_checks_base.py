"""The shared base of the rules in tools/number_checks, with made-up rules."""
import ast
import subprocess
import sys
import time
from collections import Counter
from dataclasses import replace
from pathlib import Path

import pytest

import check_published as cp
import test_check_published as made
from number_checks import base, registry
from test_check_published import made_up_key  # noqa: F401  (autouse)

TOOLS = Path(__file__).resolve().parent
BANNED = {"run", "handler", "measured", "records", "benchmark", "hall", "showcase", "mod_pack"}


def per_run(run):
    return 1, base.differs("goldGained", run.pub.get("goldGained"), sum(s.get("gold_gained", 0) for s in run.stats))


def partial(player):
    return sum(pub.get("floor", 0) for pub in player.pubs.values()), sum(
        len(cp.nodes_of(doc)) for doc in player.docs.values())


def finish(data, partials):
    bad = [x for slug, (shown, floors) in partials.items() for x in base.differs(f"{slug} floors", shown, floors)]
    return len(partials), bad, []


FAKE_RUN = base.Rule("fake_run", "goldGained", "run file", per_run)
FAKE_SITE = base.Rule("fake_site", "floor", "run files", partial=partial, finish=finish)


def register(monkeypatch, *rules):
    monkeypatch.setattr(cp, "RULES", cp.RULES + list(rules))
    monkeypatch.setattr(cp, "BY_NAME", {r.name: r for r in cp.RULES})
    return [r.name for r in rules]


@pytest.mark.parametrize("change, failing", [({}, set()), ({"goldGained": 31}, {"fake_run"}),
                                             ({"floor": 4}, {"fake_site"})])
def test_fake_rules_judge_the_published_value(tmp_path, monkeypatch, change, failing):
    names = register(monkeypatch, FAKE_RUN, FAKE_SITE)
    checked, passed, found = cp.check(made.folder(tmp_path, pub={**made.page(), **change}), made.GAME, names)
    assert {f["rule"] for f in cp.failures(found)} == failing
    assert all(checked[n] == 1 and passed[n] == (n not in failing) for n in names)
    assert all(checked[cp.SECONDS, n] > 0 for n in names)
    assert "fake_site" in cp.timing_lines(checked)
    for f in cp.failures(found):
        assert (f["run"], f["ts"], f["version"]) == (("site", None, "all") if f["rule"] == "fake_site"
                                                     else (made.SLUG, made.TS, "v1"))


def test_whole_site_rules_get_the_run_and_its_events(tmp_path, monkeypatch):
    seen = []

    def look(player):
        run = player.runs[made.TS]
        seen.append((run.slug, player.seats[made.TS], len(player.copies[made.TS]), len(run.events), run.events is run.events))

    names = register(monkeypatch, base.Rule("fake_log", "x", "log", log=True, partial=look,
                                            finish=lambda data, partials: (len(partials), [], [])))
    cp.check(made.folder(tmp_path), made.GAME, names)
    assert seen == [(made.SLUG, 0, 1, len(made.log()), True)]


def skip(*_):
    raise base.Skipped("no source")


@pytest.mark.parametrize("rule", [
    base.Rule("fake_skip", "x", "y", skip),
    base.Rule("fake_skip", "x", "y", lambda run: base.Skipped("no source")),
    base.Rule("fake_skip", "x", "y", partial=skip, finish=lambda data, partials: base.Skipped("no source")),
    base.Rule("fake_skip", "x", "y", finish=skip, least=5),
])
def test_a_skipped_rule_is_reported_and_is_no_failure(tmp_path, monkeypatch, rule):
    names = register(monkeypatch, rule)
    checked, passed, found = cp.check(made.folder(tmp_path), made.GAME, names)
    text, failed = cp.report(set(names), checked, passed, found, check_least=True)
    assert not failed and not cp.failures(found) and not passed["fake_skip"]
    assert "skipped, fake_skip: no source: " in text and "nothing checked" not in text


def test_least_is_enforced_only_when_asked(monkeypatch):
    names = register(monkeypatch, base.Rule("fake_least", "x", "y", least=3))
    assert cp.unchecked(names, Counter(fake_least=2)) == []
    assert cp.unchecked(names, Counter(fake_least=3), check_least=True) == []
    assert cp.unchecked(names, Counter(fake_least=2), check_least=True) == names
    text, failed = cp.report(set(names), Counter(fake_least=2), Counter(), [], check_least=True)
    assert failed and "too few checked: fake_least: 2 of at least 3" in text


# Run as a script, so check_published is __main__; two CPUs keep it in one process, where the patches hold.
AS_MAIN = """
import os, runpy, sys
sys.path[:0] = [{tools!r}, {tools!r} + "/power_curve", {tools!r} + "/.."]
import derive_telemetry  # reads the real game data on import, so before it is faked
import game_data_resolver
from number_checks import base, run_file

class Snapshots:
    builds, policy = ["v0.111.0"], {{"mappings": {{}}}}
    def __init__(self, root): pass
    def card_data(self, build): return {{}}
    relic_data = card_data

def unprovable(run):
    raise base.NotJudged("made-up reason")

game_data_resolver.Resolver = Snapshots
run_file.RULES = [base.Rule("fake_unjudged", "x", "y", unprovable)]
os.cpu_count = lambda: 2
sys.argv = ["check_published.py", "--data", sys.argv[1], "--out", sys.argv[2], "--rule", "fake_unjudged"]
runpy.run_path({script!r}, run_name="__main__")
"""


def cli(tmp_path, *args):
    return subprocess.run([sys.executable, *map(str, args)], capture_output=True, text=True, timeout=120, cwd=tmp_path)


def test_not_judged_from_the_package_is_caught_when_run_as_a_script(tmp_path):
    data = made.folder(tmp_path / "data", raw={**made.run_file(), "build_id": "v999.0.0"})
    (tmp_path / "as_main.py").write_text(AS_MAIN.format(tools=str(TOOLS), script=str(TOOLS / "check_published.py")),
                                         encoding="utf-8")
    done = cli(tmp_path, "as_main.py", data, tmp_path / "out.json")
    assert "not judged, fake_unjudged: made-up reason: 1" in done.stdout, done.stderr
    assert "slowest rules" in done.stdout


def test_spawned_workers_load_the_script_and_the_module(tmp_path):
    data = made.folder(tmp_path / "data")
    write = made.write
    write(data / "users" / "another-player" / "2026-09.json.gz", {"runs": []})  # two jobs, so a pool has work
    done = cli(tmp_path, TOOLS / "check_published.py", "--data", data, "--rule", "site_totals", "--out",
               tmp_path / "out.json")
    assert "site_totals" in done.stdout and "Error" not in done.stderr, done.stderr
    assert cp.check(data, made.GAME, ["deck"], workers=2)[0]["deck"] == 1


def test_no_raw_file_is_opened_twice(tmp_path, monkeypatch):
    register(monkeypatch, FAKE_RUN, FAKE_SITE)
    data = made.folder(tmp_path)
    opened, real = Counter(), cp.gzip.open

    def counting(path, *args, **kwargs):
        opened[Path(path)] += 1
        return real(path, *args, **kwargs)

    monkeypatch.setattr(cp.gzip, "open", counting)
    cp.check(data, made.GAME)
    raw = {p: n for p, n in opened.items() if data / "raw" in p.parents}
    assert raw and set(raw.values()) == {1}


def test_package_rule_names_are_unique():
    assert len(cp.BY_NAME) == len(cp.RULES)


@pytest.mark.parametrize("path", sorted((TOOLS / "number_checks").glob("*.py")), ids=lambda p: p.name)
def test_the_package_imports_no_site_code(path):
    imported = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            imported.update(part for a in node.names for part in a.name.split("."))
        elif isinstance(node, ast.ImportFrom):
            imported.update((node.module or "").split("."))
            imported.update(a.name for a in node.names)
    assert not imported & BANNED


def test_needs_covers_what_the_listed_files_import():
    for rule in registry.all_rules():
        assert registry.missing_imports(rule, cp.ROOT) == [], rule.name


def test_missing_imports_follows_imports(tmp_path):
    for name, text in {"tools/maker.py": "import os\nfrom helper import f\n", "tools/helper.py": "from pkg import leaf\n",
                       "tools/pkg/__init__.py": "", "tools/pkg/leaf.py": "from . import other\n",
                       "tools/pkg/other.py": "", "js/page.js": ""}.items():
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    missing = lambda *needs: registry.missing_imports(base.Rule("x", "x", "x", needs=needs), tmp_path)
    assert missing("tools/maker.py", "js/*.js") == ["tools/helper.py", "tools/pkg/__init__.py", "tools/pkg/leaf.py",
                                                    "tools/pkg/other.py"]
    assert missing("tools/maker.py", "tools/helper.py", "tools/pkg/*.py") == []


def fault(reason, published):
    """A rule whose known mistake is goldGained published as `published`."""
    return base.Rule("fake_run", "goldGained", "run file", per_run,
                     faults=((reason, lambda run, field, shown, expected: shown == published),))


@pytest.mark.parametrize("shown, known, rc", [(31, "gold doubled", 0), (32, None, 1)])
def test_a_known_mistake_is_listed_and_only_a_new_failure_fails(tmp_path, monkeypatch, shown, known, rc):
    names = set(register(monkeypatch, fault("gold doubled", 31)))
    checked, passed, found = cp.check(made.folder(tmp_path, pub={**made.page(), "goldGained": shown}), made.GAME, names)
    assert [f["known"] for f in found] == [known]
    assert (len(cp.failures(found)), passed["fake_run"], checked["fake_run"]) == (rc, 0, 1)
    text, failed = cp.report(names, checked, passed, found)
    assert failed == bool(rc)
    assert ("known mistake on the site, not passed, fake_run: gold doubled: 1 runs" in text) == bool(known)


def test_an_exception_wins_over_a_known_mistake(tmp_path, monkeypatch):
    rule = replace(fault("gold doubled", 31), exceptions=(("fine", lambda *_: True),))
    names = register(monkeypatch, rule)
    found = cp.check(made.folder(tmp_path, pub={**made.page(), "goldGained": 31}), made.GAME, names)[2]
    assert [(f["exception"], f["known"]) for f in found] == [("fine", None)]


def boom(*_):
    raise KeyError("a private folder name")


def crashed(checked):
    return {key[1]: key[2] for key in checked if isinstance(key, tuple) and key[0] == cp.CRASHED}


@pytest.mark.parametrize("rule", [
    base.Rule("fake_boom", "x", "y", boom),
    base.Rule("fake_boom", "x", "y", partial=boom, finish=lambda data, partials: (1, [("x", 1, 2)], [])),
    base.Rule("fake_boom", "x", "y", finish=boom),
    base.Rule("fake_boom", "goldGained", "y", lambda run: (1, [("x", 1, 2)]), exceptions=(("why", boom),)),
])
def test_a_rule_that_raises_is_named_and_the_others_are_still_judged(tmp_path, monkeypatch, rule):
    names = register(monkeypatch, rule, FAKE_RUN, FAKE_SITE)
    pub = {**made.page(), "goldGained": 31}
    checked, passed, found = cp.check(made.folder(tmp_path, pub=pub), made.GAME, names)
    where = crashed(checked)["fake_boom"]
    assert where.startswith("KeyError at test_number_checks_base.py:")
    assert [f["rule"] for f in cp.failures(found)] == ["fake_run"] and passed["fake_site"] == 1
    text, failed = cp.report(set(names), checked, passed, found, check_least=True)
    assert failed and f"FAILED, could not run: fake_boom: {where}: 1" in text
    assert "private folder" not in text and "nothing checked: fake_boom" not in text


def test_a_crash_outside_any_rule_keeps_the_other_players(tmp_path, monkeypatch):
    names = register(monkeypatch, FAKE_RUN)
    data = made.folder(tmp_path)
    made.write(data / "users" / "another-player" / "2026-09.json.gz", {"runs": []})
    real = cp.published_runs
    monkeypatch.setattr(cp, "published_runs", lambda d, slug: boom() if slug == "another-player" else real(d, slug))
    checked, passed, found = cp.check(data, made.GAME, [*names, "site_totals"])
    assert set(crashed(checked)) == {"fake_run", "site_totals"} and passed["fake_run"] == 1
    assert not checked["site_totals"] and not found  # totals short of a player are not compared


def wrong_gold(run):
    return 1, [("goldGained", 30, 31)]


@pytest.mark.parametrize("first, did_not", [
    (base.Rule("fake_first", "x", "y", lambda run: (1, [])), False),
    (base.Rule("fake_first", "x", "y", lambda run: (1, []), faults=(("known", lambda *_: True),)), False),
    (base.Rule("fake_first", "x", "y", wrong_gold), True),
    (base.Rule("fake_first", "x", "y", skip), True),
    (base.Rule("fake_first", "x", "y", boom), True),
])
def test_passes_count_only_when_what_they_rely_on_passed(tmp_path, monkeypatch, first, did_not):
    second = base.Rule("fake_second", "x", "y", lambda run: (1, []), relies=("fake_first",))
    third = base.Rule("fake_third", "x", "y", wrong_gold, relies=("fake_second",))
    register(monkeypatch, first, second, third)
    checked, passed, found = cp.check(made.folder(tmp_path), made.GAME, ["fake_third"])  # pulls in both
    assert checked["fake_second"] == 1
    assert passed["fake_second"] == (0 if did_not else 1)
    assert "fake_third" in {f["rule"] for f in cp.failures(found)}  # a failure stays one
    text = cp.report({"fake_first", "fake_second", "fake_third"}, checked, passed, found)[0]
    assert ("not judged, fake_second: fake_first did not pass: 1" in text) == did_not


@pytest.mark.parametrize("args", [[], ["--rule", "fake_run", "--rule", "fake_site", "--rule", "site_totals"]])
def test_since_leaves_out_whole_site_rules_and_says_so(tmp_path, monkeypatch, capsys, args):
    register(monkeypatch, FAKE_RUN, FAKE_SITE)
    monkeypatch.setattr(cp, "RULES", [r for r in cp.RULES if r.name in ("fake_run", "fake_site", "site_totals")])
    monkeypatch.setattr(cp.os, "cpu_count", lambda: 2)
    monkeypatch.setattr(cp, "avoid_cpu0", lambda: None)
    monkeypatch.setattr(cp, "use_game", lambda game: None)
    data = made.folder(tmp_path / "data")
    args = args or ["--rule", "fake_run", "--rule", "fake_site", "--rule", "site_totals"]
    assert cp.main(["--data", str(data), "--since", "2020-01-01", "--out", str(tmp_path / "out.json"), *args]) == 0
    said = capsys.readouterr().out
    assert "left out with --since, their figures are all-time: fake_site, site_totals" in said
    assert "nothing checked" not in said


def busy(*_):
    end = time.monotonic() + 30
    while time.monotonic() < end:
        pass
    return 1, [], []


def unfinished(checked):
    return {key[1] for key in checked if isinstance(key, tuple) and key[0] == cp.UNFINISHED}


@pytest.mark.parametrize("rule", [base.Rule("fake_slow", "x", "y", busy),
                                  base.Rule("fake_slow", "x", "y", finish=busy)])
def test_running_out_of_time_fails_and_names_what_was_not_finished(tmp_path, monkeypatch, rule):
    names = register(monkeypatch, FAKE_RUN, rule)
    data = made.folder(tmp_path)
    start = time.monotonic()
    checked, passed, found = cp.check(data, made.GAME, names, budget=1)
    assert time.monotonic() - start < 10
    assert unfinished(checked) == (set(names) if rule.fn else {"fake_slow"})
    text, failed = cp.report(set(names), checked, passed, found)
    assert failed and "FAILED, ran out of time, unfinished: " in text


def test_workers_out_of_time_are_stopped(tmp_path):
    data = made.folder(tmp_path)
    made.write(data / "users" / "another-player" / "2026-09.json.gz", {"runs": []})
    checked = cp.check(data, made.GAME, ["deck", "site_totals"], workers=2, budget=0)[0]
    assert unfinished(checked) == {"deck", "site_totals"}


def test_every_relied_on_rule_exists():
    assert not {name for rule in cp.RULES for name in rule.relies} - set(cp.BY_NAME)
