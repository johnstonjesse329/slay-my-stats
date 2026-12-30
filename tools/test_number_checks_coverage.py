"""field_coverage, and picking the rules a change touches, each with a planted mistake."""
import gzip
import json
import subprocess
from dataclasses import replace

import pytest

import check_published as cp
from number_checks import base, coverage, registry

RUN = {"ts": 1, "floor": 3, "goldGained": 30, "restChoices": {"1": {"HEAL": 1}},
       "finalDeck": [{"id": "CARD.X", "upgrade": 0, "props": {"CurrentDamage": 4}}],
       "cardsOffered": {"CARD.X": [{"floor": 0, "picked": True}]}}


def write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    with gzip.open(path, "wt", encoding="utf-8") as f:
        json.dump(value, f)


def covered(tmp_path, run):
    """field_coverage's two halves over one made-up player."""
    write(tmp_path / "users" / "someone.json.gz", {"parser": 1, "v": 2})
    write(tmp_path / "users" / "_index.json.gz", {"players": [{"slug": "someone", "runs": 1}], "v": 1})
    player = base.Player("someone", "account", "someone", tmp_path, pubs={run["ts"]: run})
    return coverage.finish(tmp_path, {"someone": coverage.partial(player)})


def test_listed_fields_pass(tmp_path):
    n, bad, notes = covered(tmp_path, RUN)
    assert n > 100 and bad == []
    assert not [x for x in notes if "matches nothing" in x]  # a made-up folder is not full data


@pytest.mark.parametrize("run, pattern", [
    ({**RUN, "newStat": 3}, "run:newStat"),
    ({**RUN, "finalDeck": [{"id": "CARD.X", "glows": True}]}, "run:finalDeck[].glows"),
    ({**RUN, "cardsOffered": {"CARD.Y": [{"floor": 0, "odds": 0.5}]}}, "run:cardsOffered.*[].odds"),
])
def test_an_unlisted_number_fails(tmp_path, run, pattern):
    assert [field for field, _, _ in covered(tmp_path, run)[1]] == [pattern]


def test_an_entry_naming_a_missing_rule_fails():
    registry_of = {"fields": {"run:{floor,ts}": {"rules": ["identity", "no_such_rule"]}}, "open": {},
                   "figures": [{"page": "P", "figure": "F", "rules": ["gone"]}, {"page": "P", "figure": "G"}]}
    _, bad, _ = coverage.judge({"run:floor": "x"}, registry_of, {"identity"}, False)
    assert [(label, what) for label, what, _ in bad] == [
        ("run:{floor,ts}", "names no_such_rule"), ("P | F", "names gone"), ("P | G", "no rules and no reason")]


def test_on_full_data_an_entry_that_matches_nothing_is_a_note_not_a_failure():
    registry_of = {"fields": {"run:{floor,ts}": {"reason": "r"}, "run:gone": {"reason": "r"}},
                   "open": {"run:part": {"open": "half"}}, "figures": []}
    _, bad, notes = coverage.judge({"run:floor": "x", "run:part": "x"}, registry_of, set(), True)
    assert bad == []
    assert notes == ["registry entry matches nothing published: run:gone",
                     "1 published fields are not wholly compared (registry.json, open)"]


def test_the_registry_names_only_rules_that_exist():
    listed = coverage.load_registry()
    _, bad, _ = coverage.judge({}, listed, set(cp.BY_NAME), False)
    assert bad == []
    both = [p for key in listed["open"] for p in coverage.expand(key)]
    assert not set(both) & {p for key in listed["fields"] for p in coverage.expand(key)}


def test_every_rule_lists_what_it_needs():
    for rule in cp.RULES:
        rule = replace(rule, needs=registry.needs_of(rule))
        assert rule.needs, rule.name
        assert registry.missing_imports(rule, cp.ROOT) == [], rule.name


def chosen(*changed):
    return registry.select(changed, cp.RULES)


def test_a_changed_parser_picks_the_rules_that_list_it():
    names, why = chosen("run.py")
    assert {"identity", "deck", "page_run", "field_coverage"} <= names
    assert why == [f"run.py: {len(names)} rules list it"]


def test_a_changed_page_script_picks_the_page_rules_only():
    names, _ = chosen("js/partners.js")
    assert "page_partners" in names and "identity" not in names


def test_a_new_script_picks_the_whole_site_rules():
    names, _ = chosen("brand_new_maker.py")
    assert {"hall", "player_list"} <= names


@pytest.mark.parametrize("path", ["brand_new/table.sql", "tools/check_published.py",
                                  "tools/number_checks/mod_log.py"])
def test_an_unknown_file_or_a_changed_check_picks_every_rule(path):
    assert chosen(path)[0] == set(cp.BY_NAME)


def test_docs_tests_and_images_pick_nothing():
    assert chosen("docs/development.md", "README.md", "tools/test_partners.py", "infra/tests/test_ingest.py",
                  "images/site.png", "intent-checks/x.json")[0] == set()


@pytest.mark.parametrize("parser, code", [(None, 1), (-1, 1), ("current", 0)])
def test_data_from_another_parser_is_not_exercised(tmp_path, monkeypatch, capsys, parser, code):
    if parser == "current":
        parser = registry.parser_version(cp.ROOT)
    write(tmp_path / "users" / "someone.json.gz", {"parser": parser})
    monkeypatch.setattr(registry, "changed_files", lambda root, base_: ["tools/answer_key.json"])
    run, skipped = registry.select_changed(tmp_path, cp.ROOT, "main", cp.RULES)
    said = capsys.readouterr().out
    assert (bool(skipped), run | skipped) == (bool(code), {"answer_key"})
    assert ("not exercised: rebuild first: 1 of 1" in said) == bool(code)
    if code:  # nothing left to run: the command itself fails
        out = tmp_path.parent / f"{tmp_path.name}.json"
        assert cp.main(["--data", str(tmp_path), "--changed", "main", "--out", str(out)]) == 1


def test_page_rules_count_whatever_parser_built_the_data(tmp_path, monkeypatch):
    write(tmp_path / "users" / "someone.json.gz", {"parser": -1})
    monkeypatch.setattr(registry, "changed_files", lambda root, base_: ["js/partners.js"])
    run, skipped = registry.select_changed(tmp_path, cp.ROOT, "main", cp.RULES)
    assert "page_partners" in run and not run - registry.BRANCH_CODE and not skipped & registry.BRANCH_CODE


def test_a_change_that_touches_nothing_exits_0(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(registry, "changed_files", lambda root, base_: ["README.md"])
    monkeypatch.setattr(registry, "changed_ignored", lambda *a: set())
    out = tmp_path.parent / f"{tmp_path.name}.json"
    assert cp.main(["--data", str(tmp_path), "--changed", "main", "--budget", "0", "--out", str(out)]) == 0
    assert "rules to run (0): none" in capsys.readouterr().out


def test_list_prints_the_choice_and_runs_nothing(tmp_path, monkeypatch, capsys):
    write(tmp_path / "users" / "someone.json.gz", {"parser": -1})
    monkeypatch.setattr(registry, "changed_files", lambda root, base_: ["js/partners.js"])
    out = tmp_path.parent / f"{tmp_path.name}.json"
    assert cp.main(["--data", str(tmp_path), "--changed", "main", "--list", "--out", str(out)]) == 0
    said = capsys.readouterr().out
    assert "js/partners.js:" in said and "page_partners" in said and not out.exists()


def test_changed_files_are_those_since_the_merge_base_and_the_uncommitted(tmp_path):
    def git(*args):
        subprocess.run(["git", "-C", str(tmp_path), "-c", "user.name=t", "-c", "user.email=t@example.invalid",
                        "-c", "core.hooksPath=none", *args], check=True, capture_output=True)

    def save(name, text):
        (tmp_path / name).write_text(text, encoding="utf-8")

    git("init", "-b", "main")
    for name in ("kept", "branch", "edited"):
        save(name, "1")
    git("add", ".")
    git("commit", "-m", "base")
    git("checkout", "-b", "work")
    save("branch", "2")
    git("commit", "-am", "work")
    git("checkout", "main")
    save("kept", "2")  # main moving on is not this branch's change
    git("commit", "-am", "other")
    git("checkout", "work")
    save("edited", "2")
    save("new", "1")
    assert registry.changed_files(tmp_path, "main") == ["branch", "edited", "new"]


def test_running_out_of_time_fails(capsys):
    assert registry.run_within(0.5, ["-c", "import time; time.sleep(60)", "--budget", "0.5"]) == 1
    assert "ran out of time" in capsys.readouterr().out
    assert registry.run_within(60, ["-c", "raise SystemExit(3)"]) == 3


def test_the_budget_is_not_passed_on():
    assert registry.without_budget(["x.py", "--budget", "5", "--data", "d", "--budget=7"]) == ["x.py", "--data", "d"]


def test_an_ignored_input_counts_as_changed_without_a_record_or_with_another_hash(tmp_path, monkeypatch):
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    (tmp_path / ".gitignore").write_text("card_data.json\ngame_builds/\n", encoding="utf-8")
    (tmp_path / "game_builds").mkdir()
    for name in ("card_data.json", "game_builds/v1.json", "badge_catalog.json"):
        (tmp_path / name).write_text("{}", encoding="utf-8")
    rules = [base.Rule("cards", "x", "y", needs=("card_data.json", "badge_catalog.json")),
             base.Rule("builds", "x", "y", needs=("game_builds/*.json",)),
             base.Rule("other", "x", "y", needs=("js/a.js",))]
    ignored = {"card_data.json", "game_builds/v1.json"}
    record = tmp_path / "hashes.txt"
    assert registry.changed_ignored(tmp_path, rules, record) == ignored
    record.write_text(json.dumps(registry.ignored_hashes(tmp_path, rules)), encoding="utf-8")
    assert registry.changed_ignored(tmp_path, rules, record) == set()
    (tmp_path / "card_data.json").write_text("[]", encoding="utf-8")
    (tmp_path / "game_builds" / "v1.json").unlink()
    assert registry.changed_ignored(tmp_path, rules, record) == ignored
    monkeypatch.setattr(registry, "changed_files", lambda root, base_: [])
    monkeypatch.setattr(registry, "BRANCH_CODE", frozenset(("cards", "builds")))
    assert registry.select_changed(tmp_path, tmp_path, "main", rules, record) == ({"cards", "builds"}, set())
    assert registry.select_changed(tmp_path, tmp_path, "main", rules) == (set(), set())


def test_choosing_a_rule_also_chooses_what_it_relies_on():
    rules = [base.Rule("a", "x", "y", needs=("js/a.js",), relies=("b",)),
             base.Rule("b", "x", "y", needs=("js/b.js",), relies=("c",)),
             base.Rule("c", "x", "y", needs=("js/c.js",))]
    assert registry.with_relied({"a"}, rules) == {"a", "b", "c"}
    assert registry.select(["js/a.js"], rules)[0] == {"a", "b", "c"}
    assert registry.select(["js/c.js"], rules)[0] == {"c"}


def test_changed_has_a_budget_unless_given_one(tmp_path, monkeypatch):
    budgets = []
    monkeypatch.setattr(cp, "run_within", lambda seconds, argv: budgets.append(seconds) or 0)
    for extra in ([], ["--budget", "7"]):
        cp.main(["--data", str(tmp_path), "--changed", "main", *extra])
    assert budgets == [120, 7]


def test_the_budgeted_child_is_told_not_to_budget_again(monkeypatch):
    seen = []

    class Child:
        def __init__(self, args, **kw):
            seen.append(args[1:])

        def wait(self, seconds=None):
            return 0

    monkeypatch.setattr(registry.subprocess, "Popen", Child)
    assert registry.run_within(5, ["x.py", "--budget", "5", "--changed", "main"]) == 0
    assert seen == [["x.py", "--changed", "main", "--budget=0"]]
