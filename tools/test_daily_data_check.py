"""daily_data_check.py on made-up data and a made-up S3 client."""
import time
import datetime as dt
import gzip
import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import time
from dataclasses import replace
from pathlib import Path

import pytest

import check_published as cp
import daily_data_check as ddc
import install_s3_ledger
import local_game_data
import run as site_parser
import run_lock
import test_check_published as made
import whats_at
from number_checks.registry import all_rules
from test_check_published import made_up_key  # noqa: F401  (autouse)

RAW = f"raw/{made.ACCOUNT}/20200101T000000Z-a.ndjson.gz"
# The relic and shop rules need what the shared made-up run lacks: a shop with gold, a bought potion, a shelf of
# cards and three priced relics on a build and seed the prices can be replayed from, and a multiplayer chest with a logged vote. Both floors
# follow its boss.
BUILD = "v0.114.0"
SEED = made.rolled_seed()  # rolls a Common then an Uncommon on the first two slots
SHELF = {"RELIC.LEFT": "Common", "RELIC.BOUGHT": "Uncommon", "RELIC.SHELF": "Shop"}  # in slot order
# one card per shop slot, as card_shop.json has them: (type, rarity, pool)
CARDS = {"CARD.ANGER": ("Attack", "Common", "TESTER"), "CARD.ARROW_STAB": ("Attack", "Common", "TESTER"),
         "CARD.ANTICIPATE": ("Skill", "Common", "TESTER"), "CARD.ARMAMENTS": ("Skill", "Common", "TESTER"),
         "CARD.ACCURACY": ("Power", "Uncommon", "TESTER"), "CARD.AUTOMATION": ("Skill", "Uncommon", "colorless"),
         "CARD.ALCHEMIZE": ("Skill", "Rare", "colorless")}
POTION, POTION_PRICE = "POTION.ATTACK_POTION", 50
GAME = cp.Game({**made.GAME.card_types, **{card: kind for card, (kind, _, _) in CARDS.items()}},
               made.GAME.known | {*SHELF, *CARDS, "RELIC.VOTED", "RELIC.PASSED", POTION}, relic_rarity=SHELF,
               card_info={card: (rarity, pool) for card, (_, rarity, pool) in CARDS.items()})
NEW_RELICS = ("RELIC.BOUGHT", "RELIC.VOTED")


def run_file():
    doc = made.run_file()
    doc.update(seed=SEED, build_id=BUILD)
    doc["players"].append({"id": "1002", "character": "CHARACTER.TESTER"})
    doc["players"][0]["relics"] += [{"id": relic} for relic in NEW_RELICS]
    floors = doc["map_point_history"][0]
    floors[-1]["player_stats"][0]["current_gold"] = 300  # held on entering the shop
    spent = made.shelf_prices(SEED)[1] + POTION_PRICE
    # 310 to buy with: the 300 held and the floor's 10. It covers each relic left on the shelf.
    shop = made.node("shop", 50, current_gold=310 - spent, gold_spent=spent, bought_relics=["RELIC.BOUGHT"],
                     potion_choices=[{"choice": POTION, "was_picked": True}], bought_potions=[POTION],
                     relic_choices=[{"choice": relic, "was_picked": relic == "RELIC.BOUGHT"}
                                    for relic in ("RELIC.BOUGHT", "RELIC.LEFT", "RELIC.SHELF")],
                     card_choices=[{"card": {"id": card}, "was_picked": False} for card in CARDS])
    chest = made.node("treasure", 50, relic_choices=[{"choice": "RELIC.VOTED", "was_picked": True}])
    shop["rooms"][0]["room_type"], chest["rooms"][0]["room_type"] = "shop", "treasure"
    floors += [shop, chest]
    doc["slay_my_stats_mod"] = {"help": [{"kind": "treasure", "floor": len(floors), "taken": "VOTED",
                                          "options": ["VOTED", "PASSED"]}]}
    return doc


def log():
    events = made.log()
    for e in events:  # a co-op log names its seats
        e["a"].update(sourceSlot=0, targetSlot=0)
    return events


def parsed_run():
    """The run file as the site's parser reads it, with the made-up relics priced."""
    table = site_parser._relic_prices()
    priced = {relic: cp.shop_prices_seed.BASES[rarity] for relic, rarity in SHELF.items()}
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(site_parser, "_relic_prices",
                      lambda: {**table, "prices": {**table["prices"], **priced}})
        return site_parser.parse_run_data(run_file(), made.ACCOUNT)


def parsed_shop():
    """(relic rows, card rows, timeline entry) of the shop as the site's parser makes them from the run file."""
    parsed = parsed_run()
    relics, cards = ({name: [row for row in parsed[table][name] if row["type"] == "shop"] for name in names}
                     for table, names in [("relicsOffered", SHELF), ("cardsOffered", CARDS)])
    floor = next(f for f in parsed["timeline"] if f["type"] == "shop")
    return relics, cards, {k: v for k, v in floor.items() if k.startswith(("cards", "potions", "relics"))}


def page():
    pub = made.page()
    pub.update(mp=True, floor=5, goldGained=50, seed=SEED, build=BUILD,
               measured=[{"floor": 3, "resourcesBySlot": [{"gained": 4, "resourceTurns": 1}, None]}])
    relics, cards, shop = parsed_shop()
    pub["timeline"] += [{"type": "shop", "hpBefore": 50, **shop}, {"type": "treasure", "hpBefore": 50}]
    pub["finalRelics"] += [{"id": relic} for relic in NEW_RELICS]
    pub["help"] = parsed_run()["help"]
    pub["relicsOffered"].update(relics)
    pub["cardsOffered"] = cards
    for relic, picked in [("RELIC.VOTED", True), ("RELIC.PASSED", False)]:
        pub["relicsOffered"][relic] = [{"floor": 4, "type": "treasure", "picked": picked}]
    return pub


def totals():
    stats = {"shopVersion": 1, **made.totals()}
    stats["multi"], stats["solo"] = stats["solo"], {}
    turned_down, taken = [0, 0, 0, 0, 1, 1, 0, 0], [1, 1, 0, 0, 1, 0, 0, 0]
    offered = [card for card, rows in parsed_shop()[1].items() if any("void" not in row for row in rows)]
    for picks in (stats["multi"]["picks"], stats["multi"]["ascPicks"]["3"]["picks"]):
        picks["TESTER"].setdefault("cards", {}).update({card: list(turned_down) for card in offered})
        picks["TESTER"]["relics"].update({"RELIC.BOUGHT": [1, 1, 1, 1, 1, 0, 0, 0], "RELIC.LEFT": turned_down,
                                          "RELIC.VOTED": taken, "RELIC.PASSED": turned_down,
                                          "RELIC.SHELF": turned_down})
        # slots 8 and 9: every card and relic of the shop was offered there, those left in a won run
        shop_left = turned_down + [1, 1]
        picks["TESTER"]["cards"].update({card: list(shop_left) for card in offered})
        picks["TESTER"]["relics"].update({"RELIC.BOUGHT": [1, 1, 1, 1, 1, 0, 0, 0, 1, 0],
                                          "RELIC.LEFT": shop_left, "RELIC.SHELF": shop_left})
    stats["multi"]["relics"].update({relic: [1, 1] for relic in NEW_RELICS})
    return stats


def key():
    doc = made.key(floors=5, final_relic_count=4, gold_gained_total=50)
    doc["runs"][0]["version"] = BUILD
    return doc


# The tiny run can't feed the number_checks rules, which have their own planted-mistake tests. votes stays:
# it shows that what this tool writes reaches a rule.
# damage_leader needs a multiplayer run and shop_for_sale a solo one (this run is multiplayer); the tests of
# shop_for_sale are in test_check_published.py
ELSEWHERE = {r.name for r in all_rules()} - {"votes"} | {"damage_leader", "shop_for_sale"}
NOTE = "feedback/1700000000-" + "a" * 32 + ".json"


def rows(plus=1):
    def row(sk, env="prod", **numbers):
        return {"env": {"S": env}, "sk": {"S": sk}, **{k: {"N": str(v)} for k, v in numbers.items()}}

    return [row(NOTE, plus_count=plus, reply_count=1), row(f"vote#{NOTE}#{made.ACCOUNT}", at=1),
            row(f"reply#{NOTE}#1700000001-abcdef01"), row("rcount#post-a", n_flame=1),
            row(f"react#{made.ACCOUNT}#post-a#flame", at=1), row(f"follow#{made.ACCOUNT}#{NOTE}"),
            row(NOTE.replace("a", "b"), env="gamma", plus_count=9)]


class FakeDB:
    """Scans only, one row a page."""

    def __init__(self, items=None, error=None):
        self.items, self.error = rows() if items is None else items, error

    def scan(self, TableName, ConsistentRead, ExclusiveStartKey=0):
        assert TableName == ddc.FEEDBACK_TABLE and ConsistentRead
        if self.error:
            raise self.error
        page = {"Items": self.items[ExclusiveStartKey:ExclusiveStartKey + 1]}
        if ExclusiveStartKey + 1 < len(self.items):
            page["LastEvaluatedKey"] = ExclusiveStartKey + 1
        return page


CHANGED = dt.datetime(2026, 9, 1, tzinfo=dt.timezone.utc)


class FakeS3:
    """Lists and gets only: any other call is an AttributeError."""

    def __init__(self, objects):
        self.objects, self.listed, self.got, self.on_get = objects, [], [], None

    def get_paginator(self, name):
        assert name == "list_objects_v2"
        fake = self

        class Pages:
            def paginate(self, Bucket, Prefix):
                fake.listed.append(Prefix)
                return [{"Contents": [{"Key": k, "ETag": hashlib.md5(v).hexdigest(), "Size": len(v),
                                       "LastModified": CHANGED}
                                      for k, v in fake.objects.items() if k.startswith(Prefix)]}]
        return Pages()

    def get_object(self, Bucket, Key):
        self.got.append(Key)
        body = self.objects[Key]
        if self.on_get:
            self.on_get(Key)
        return {"Body": io.BytesIO(body)}


def packed(doc):
    return gzip.compress(json.dumps(doc).encode())


def bucket(pub=None):
    return {RAW: packed({**run_file(), "telemetry": {"log": log()}}),
            f"ids/{made.ACCOUNT}.json.gz": packed({"slug": made.SLUG}),
            f"users/{made.SLUG}/2026-09.json.gz": packed({"runs": [pub or page()]}),
            f"users/{made.SLUG}.json.gz": packed({"parser": max(cp.PEAK_PARSER, cp.CARD_VOID_PARSER, cp.SHOP_BOUGHT_PARSER)}),
            "users/_stats.json.gz": packed(totals()),
            # the made-up run's offers sit on floors with no act, so no act holds any
            "users/_stats_acts.json.gz": packed({"v": 1, "actPickVersion": 1, "shopVersion": 1, "solo": {"actPicks": {}},
                                                 "multi": {"actPicks": {}}})}


def use_rules(monkeypatch, *without):
    rules = [r for r in cp.RULES if r.name not in ELSEWHERE and r.name not in without]
    monkeypatch.setattr(cp, "RULES", rules)
    monkeypatch.setattr(cp, "BY_NAME", {r.name: r for r in rules})


def install_ledger(tmp_path):
    """The download ledger in the made-up home, installed and clean: the check fails without it."""
    site = tmp_path / "home" / install_s3_ledger.SITE_PACKAGES
    site.mkdir(parents=True)
    install_s3_ledger.install(site, tmp_path / "ledger")


@pytest.fixture(autouse=True)
def quiet(monkeypatch, tmp_path, made_up_key):
    made_up_key.write_text(json.dumps(key()), encoding="utf-8")
    monkeypatch.setattr(cp.Game, "load", classmethod(lambda cls, root=None: GAME))
    monkeypatch.setattr(cp, "_GAME", None)
    use_rules(monkeypatch, "choice_gain", "fight_missing")  # the made-up run has no such screen or finished fight
    accepted = tmp_path / "accepted.json"
    accepted.write_text('{"accepted": []}', encoding="utf-8")
    install_ledger(tmp_path)
    monkeypatch.setattr(ddc, "ACCEPTED", accepted)
    monkeypatch.setattr(ddc, "free_commit_gb", lambda: 100.0)  # not this machine's
    return accepted


class Clock:
    def __init__(self, on_sleep=None):
        self.t, self.slept, self.on_sleep = 0, [], on_sleep

    def sleep(self, seconds):
        self.t += seconds
        self.slept.append(seconds)
        if self.on_sleep:
            self.on_sleep()

    def __call__(self):
        return self.t


def run(tmp_path, objects, clock=None, s3=None, db=None):
    shown, clock = [], clock or Clock()
    s3 = s3 or FakeS3(objects)
    rc = ddc.main(["--all"], client=s3, popup=lambda *a: shown.append(a[1]), workers=0, home=tmp_path / "home",
                  cache_root=tmp_path / "cache", sleep=clock.sleep, clock=clock, deploy_lock=tmp_path / "deploy.lock",
                  db=db or FakeDB())
    folder = tmp_path / "home" / "local_data" / "daily_data_check"
    last = folder / "last.json"
    return rc, shown, json.loads(last.read_text(encoding="utf-8")) if last.is_file() else {}, s3


def wrong_page():
    pub = page()
    pub["timeline"][2]["hpBefore"] = 61
    return pub


def test_a_page_that_lost_the_help_of_its_copy_fails(tmp_path):
    pub = page()
    del pub["help"]
    rc, _, last, _ = run(tmp_path, bucket(pub))
    assert (rc, last["verdict"], last["failures_by_rule"]) == (1, "failed", {"copies_kept": 1})


def test_a_clean_check_passes_silently_and_fetches_only_what_is_read_once(tmp_path, capsys):
    objects = bucket()
    objects[f"users/{made.SLUG}/_other.json.gz"] = objects["mod/v1/mod_advice.json.gz"] = packed({})
    rc, shown, last, s3 = run(tmp_path, objects)
    assert (rc, shown, last["verdict"]) == (0, [], "passed")
    assert len(s3.got) == 6 and set(s3.got) == set(bucket())
    assert not (tmp_path / "cache" / "data-check").exists()
    out = capsys.readouterr().out
    assert "fetched 6 objects" in out and made.ACCOUNT not in out
    assert run(tmp_path, objects)[3].got == []


def test_a_locked_fallback_count_does_not_stop_the_check(tmp_path, monkeypatch):
    unlink = Path.unlink

    def locked(path, *args, **kwargs):
        if path.name == "json_fallbacks.count":
            raise PermissionError("locked")
        unlink(path, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", locked)
    rc, _, last, _ = run(tmp_path, bucket())
    assert (rc, last["status"], last["verdict"]) == (0, "finished", "passed")


def test_a_failure_pops_up_once_until_it_changes(tmp_path):
    rc, shown, last, _ = run(tmp_path, bucket(wrong_page()))
    assert (rc, last["verdict"], last["failures_by_rule"]) == (1, "failed", {"hp_entering": 1})
    assert len(shown) == 1 and "hp_entering 1" in shown[0]
    rc, shown, _, _ = run(tmp_path, bucket(wrong_page()))
    assert (rc, shown) == (1, [])
    assert "did not pass" in ddc.warning_line(tmp_path / "home" / "local_data" / "daily_data_check")
    assert run(tmp_path, bucket())[0] == 0
    assert len(run(tmp_path, bucket(wrong_page()))[1]) == 1


def test_the_accepted_list_matches_rule_version_and_field(tmp_path, quiet):
    entry = {"rule": "hp_entering", "version": BUILD, "field": "timeline[2].hpBefore", "reason": "known"}
    for change, rc in (({"version": "v2"}, 1), ({"field": "other"}, 1), ({}, 0)):
        quiet.write_text(json.dumps({"accepted": [{**entry, **change}]}), encoding="utf-8")
        assert run(tmp_path, bucket(wrong_page()))[0] == rc
    quiet.write_text(json.dumps({"accepted": [{"rule": "minutes", "reason": "x"}]}), encoding="utf-8")
    assert run(tmp_path, bucket())[2]["verdict"] == "error"


def test_an_entry_may_not_name_a_run(tmp_path, quiet):
    quiet.write_text(json.dumps({"accepted": [{"rule": "hp_entering", "version": BUILD, "field": "x",
                                               "start_time": made.TS, "reason": "why"}]}), encoding="utf-8")
    assert run(tmp_path, bucket())[2]["verdict"] == "error"


def test_the_committed_accepted_list_loads(monkeypatch):
    monkeypatch.setattr(ddc, "cp", cp)
    entries = ddc.load_accepted(Path(ddc.__file__).with_name("daily_data_check_accepted.json"))
    assert isinstance(entries, list)


def test_a_rule_that_checked_nothing_is_never_excused(tmp_path, monkeypatch, quiet):
    monkeypatch.undo()
    use_rules(monkeypatch, "fight_missing")  # the made-up run has no finished fight
    monkeypatch.setattr(cp.Game, "load", classmethod(lambda cls, root=None: GAME))
    monkeypatch.setattr(cp, "_GAME", None)
    monkeypatch.setattr(ddc, "ACCEPTED", quiet)
    monkeypatch.setattr(cp, "KEY", tmp_path / "key.json")
    (tmp_path / "key.json").write_text(json.dumps(key()), encoding="utf-8")
    quiet.write_text(json.dumps({"accepted": [
        {"rule": "choice_gain", "version": BUILD, "field": "x", "reason": "known"}]}), encoding="utf-8")
    rc, shown, last, _ = run(tmp_path, bucket())
    assert (rc, last["verdict"], last["reason"]) == (1, "failed", "nothing checked: choice_gain")
    assert len(shown) == 1


def test_a_repeated_download_fails_the_check(tmp_path):
    site = tmp_path / "home" / install_s3_ledger.SITE_PACKAGES
    import s3_ledger
    db = s3_ledger._connect(str(tmp_path / "ledger" / s3_ledger.FILE))
    with db:
        db.executemany("INSERT INTO downloads VALUES (?, ?, ?, ?, ?, ?, ?)",
                       [(time.time(), "one.py", ddc.BUCKET, "raw/k", "e", 1, 1.0)] * 2)
    db.close()
    rc, shown, last, _ = run(tmp_path, bucket())
    assert (rc, last["verdict"]) == (1, "failed") and "downloaded more than once, by one.py" in last["reason"]
    assert len(shown) == 1 and "raw/k" not in shown[0]


def test_a_missing_or_different_ledger_is_installed_by_the_check(tmp_path, capsys):
    site = tmp_path / "home" / install_s3_ledger.SITE_PACKAGES
    for spoil, said in (((site / "s3_ledger.py").unlink, "installed the download ledger (it was missing)"),
                        (lambda: (site / "s3_ledger.py").write_text("# old", encoding="utf-8"),
                         "updated the installed download ledger")):
        spoil()
        rc, shown, last, _ = run(tmp_path, bucket())
        assert (rc, shown, last["verdict"]) == (0, [], "passed") and said in capsys.readouterr().out
        assert (site / "s3_ledger.py").read_bytes() == install_s3_ledger.SOURCE.read_bytes()


def test_the_ledger_is_installed_before_the_check_downloads(tmp_path, capsys):
    site = tmp_path / "home" / install_s3_ledger.SITE_PACKAGES
    (site / "s3_ledger.py").unlink()
    s3, there = FakeS3(bucket()), []
    s3.on_get = lambda key: there.append((site / "s3_ledger.py").is_file())
    assert run(tmp_path, None, s3=s3)[0] == 0 and there and all(there)
    assert "were not recorded" in capsys.readouterr().out


def test_a_ledger_that_cannot_be_installed_fails_the_check(tmp_path):
    shutil.rmtree(tmp_path / "home" / install_s3_ledger.SITE_PACKAGES)
    rc, shown, last, _ = run(tmp_path, bucket())
    assert (rc, last["verdict"], last["reason"]) == (
        1, "failed", "the download ledger could not be installed (FileNotFoundError)")
    assert len(shown) == 1


def test_a_change_during_the_download_is_fetched_again(tmp_path):
    s3 = FakeS3(bucket(wrong_page()))
    month = f"users/{made.SLUG}/2026-09.json.gz"

    def publish(key):
        if key == month:
            s3.on_get = None
            s3.objects[month] = packed({"runs": [page()]})

    s3.on_get = publish
    rc, _, last, _ = run(tmp_path, None, s3=s3)
    assert (rc, last["verdict"]) == (0, "passed")
    assert s3.got.count(month) == 2 and s3.got.count("users/_stats.json.gz") == 1


def test_data_that_keeps_changing_fails(tmp_path):
    s3 = FakeS3(bucket())
    s3.on_get = lambda key: s3.objects.__setitem__("users/_stats.json.gz",
                                                   packed({**totals(), "n": len(s3.got)}))
    rc, _, last, _ = run(tmp_path, None, s3=s3)
    assert (rc, last["reason"]) == (1, "could not finish: published data kept changing")
    assert s3.got.count("users/_stats.json.gz") == ddc.ROUNDS


def late(objects):
    stamp = (dt.datetime.now(dt.timezone.utc) + dt.timedelta(minutes=1)).strftime("%Y%m%dT%H%M%SZ")
    objects[f"raw/{made.ACCOUNT}/{stamp}-b.ndjson.gz"] = packed({**run_file(), "start_time": made.TS + 1})
    return objects


@pytest.mark.parametrize("settles", [True, False])
def test_site_totals_are_judged_again_while_a_run_is_set_aside(tmp_path, settles):
    objects = late(bucket())
    objects["users/_stats.json.gz"] = packed({**totals(), "allRuns": 2})
    s3 = FakeS3(objects)

    def catch_up():
        if settles and clock.slept[-1] == ddc.TOTALS_WAIT_S:
            s3.objects["users/_stats.json.gz"] = packed(totals())

    clock = Clock(catch_up)
    rc, _, last, _ = run(tmp_path, None, clock, s3)
    assert clock.slept == [60] * (1 if settles else 3)
    assert (rc, last["failures_by_rule"]) == ((0, {}) if settles else (1, {"site_totals": 1}))


@pytest.mark.parametrize("which", ["daily", "deploy"])
def test_it_waits_for_the_daily_tests_and_a_deploy_then_gives_up(tmp_path, which):
    daily = tmp_path / "home" / "local_data" / "daily_tests" / "daily.lock"
    daily.parent.mkdir(parents=True)
    other = run_lock._Lock(daily)

    def take():
        if which == "daily":
            assert other.try_take()
        else:
            (tmp_path / "deploy.lock").write_text("{}", encoding="utf-8")

    def end():
        other.drop()
        (tmp_path / "deploy.lock").unlink(missing_ok=True)

    take()
    clock = Clock(lambda: end())
    assert run(tmp_path, bucket(), clock)[0] == 0 and clock.slept == [ddc.POLL_S]
    take()
    clock = Clock()
    rc, _, last, s3 = run(tmp_path, bucket(), clock)
    end()
    assert rc == 1 and "gave up after 90 minutes" in last["reason"] and clock.t == ddc.WAIT_S and not s3.got


def test_a_deploy_during_the_download_starts_it_over_once(tmp_path, capsys):
    s3 = FakeS3(bucket())
    s3.on_get = lambda key: (tmp_path / "deploy.lock").write_text("{}", encoding="utf-8")

    def end():
        s3.on_get = None
        (tmp_path / "deploy.lock").unlink()

    clock = Clock(lambda: end())
    assert run(tmp_path, None, clock, s3)[0] == 0
    assert capsys.readouterr().out.count("fetching again") == 1


def test_the_deploy_lock_name_is_deploys():
    text = Path(ddc.__file__).with_name("deploy.py").read_text(encoding="utf-8")
    assert f'LOCK_NAME = "{ddc.DEPLOY_LOCK}"' in text


def test_system_exit_is_reported_and_other_messages_are_not_repeated(tmp_path, monkeypatch, capsys):
    def boom(*a):
        raise SystemExit(f"account {made.ACCOUNT}")

    monkeypatch.setattr(cp, "check", boom)
    rc, shown, last, _ = run(tmp_path, bucket())
    assert rc == 1 and re.fullmatch(r"could not finish: SystemExit at test_daily_data_check.py:\d+", last["reason"])
    assert made.ACCOUNT not in shown[0] + capsys.readouterr().out


def test_an_expired_sign_in_says_so(tmp_path):
    class TokenRetrievalError(Exception):
        pass

    def expired(key):
        raise TokenRetrievalError("detail")

    s3 = FakeS3(bucket())
    s3.on_get = expired
    assert run(tmp_path, None, s3=s3)[2]["reason"] == "could not finish: AWS sign-in expired"


def test_a_result_that_cannot_be_written_still_pops_up(tmp_path, monkeypatch):
    def refuse(*a):
        raise PermissionError(f"raw/{made.ACCOUNT}")

    monkeypatch.setattr(ddc, "write_json", refuse)
    rc, shown, _, _ = run(tmp_path, bucket())
    assert rc == 1 and len(shown) == 1 and "PermissionError" in shown[0] and made.ACCOUNT not in shown[0]


def test_a_check_that_died_is_reported_and_its_previous_verdict_kept(tmp_path, monkeypatch):
    folder = tmp_path / "home" / "local_data" / "daily_data_check"
    folder.mkdir(parents=True)
    (folder / "last.json").write_text(json.dumps({"status": "running", "started": "2026-01-01T00:00:00+00:00"}),
                                      encoding="utf-8")
    seen = []
    monkeypatch.setattr(cp, "check", lambda *a: seen.append(
        json.loads((folder / "last.json").read_text(encoding="utf-8"))) or 1 / 0)
    shown = run(tmp_path, bucket())[1]
    assert "did not finish" in shown[0]
    assert seen[0]["previous"]["verdict"] == "did not finish"


def test_an_unpublished_answer_key_profile_is_one_failure(tmp_path):
    objects = bucket()
    del objects[f"users/{made.SLUG}/2026-09.json.gz"]
    rc, shown, last, _ = run(tmp_path, objects)
    assert last["failures_by_rule"]["answer_key"] == 1 and cp.NO_KEY_PROFILE in shown[0]


def test_no_published_data_is_not_a_pass(tmp_path):
    rc, _, last, _ = run(tmp_path, {})
    assert (rc, last["verdict"]) == (1, "error") and "no published data" in last["reason"]


def test_a_run_uploaded_after_the_start_is_set_aside(tmp_path, capsys):
    objects = bucket()
    later = {**run_file(), "start_time": made.TS + 1}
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


@pytest.mark.parametrize("fetch", ["first", "totals-1"])
@pytest.mark.parametrize("deploys, rc", [(3, 0), (4, 1)])
def test_every_fetch_is_repeated_after_a_deploy_a_few_times(tmp_path, monkeypatch, fetch, deploys, rc):
    objects = late(bucket())
    objects["users/_stats.json.gz"] = packed({**totals(), "allRuns": 2})
    s3, lock, fetched, real = FakeS3(objects), tmp_path / "deploy.lock", [], ddc.download

    def download(client, cache_root, data, started):
        aside = real(client, cache_root, data, started)
        if data.name.startswith(fetch):
            fetched.append(data.name)
            if len(fetched) <= deploys:
                lock.write_text("{}", encoding="utf-8")
        if data.name.startswith("totals-"):
            s3.objects["users/_stats.json.gz"] = packed(totals())
        return aside

    monkeypatch.setattr(ddc, "download", download)
    if fetch == "first":
        s3.objects["users/_stats.json.gz"] = packed(totals())
    got, _, last, _ = run(tmp_path, None, Clock(lambda: lock.unlink(missing_ok=True)), s3)
    assert got == rc and len(fetched) == 4
    if rc:
        assert last["reason"] == "could not finish: deploys kept interrupting the download"


@pytest.mark.parametrize("argv", [[], ["--all"], ["--changed"]], ids=["scheduled", "all", "changed"])
def test_a_check_with_nothing_in_its_way_starts_at_once(tmp_path, argv):
    clock = Clock()
    assert ddc.main(argv, client=FakeS3(bucket()), popup=lambda *a: None, workers=0, home=tmp_path / "home",
                    cache_root=tmp_path / "cache", sleep=clock.sleep, clock=clock,
                    deploy_lock=tmp_path / "deploy.lock", db=FakeDB()) == 0
    assert clock.slept == []


@pytest.mark.parametrize("prefix", ["ids/", "raw/"])
def test_a_key_deleted_during_the_ids_or_raw_download_is_retried(tmp_path, prefix):
    class Gone(Exception):
        response = {"Error": {"Code": "NoSuchKey"}}

    def gone(key):
        if key.startswith(prefix):
            s3.on_get = None
            raise Gone()

    s3 = FakeS3(bucket())
    s3.on_get = gone
    assert run(tmp_path, None, s3=s3)[0] == 0
    assert len([k for k in s3.got if k.startswith(prefix)]) == 2


@pytest.mark.parametrize("key", ddc.TOTALS_KEYS)
def test_a_missing_totals_file_stops_the_check(tmp_path, key):
    objects = bucket()
    del objects[key]
    rc, shown, last, _ = run(tmp_path, objects)
    assert (rc, last["verdict"]) == (1, "error") and shown


def test_the_site_files_and_the_mod_pack_are_fetched():
    seeds, coop = f"users/{made.SLUG}/_seeds.json.gz", f"users/{made.SLUG}/_coop.json.gz"
    for key in ("users/_index.json.gz", "users/_hall.json.gz", "users/_fight-demand.json.gz", seeds, coop,
                "mod/v1/pack.json.gz", "mod/v1/pack.meta.json.gz"):
        assert ddc.published(key), key
    for key in (f"users/{made.SLUG}/_other.json.gz", f"coop/{made.SLUG}.json.gz", "mod/v1/mod_advice.json.gz"):
        assert not ddc.published(key), key


def test_the_data_folder_gets_when_each_key_changed_without_a_second_listing(tmp_path):
    objects = bucket()
    objects["mod/v1/pack.json.gz"] = packed({})
    s3 = ddc.Counted(FakeS3(objects))
    ddc.cp = cp
    ddc.download(s3, tmp_path / "cache", tmp_path / "data", ddc.now())
    listed = json.loads((tmp_path / "data" / "listing.json").read_text(encoding="utf-8"))
    assert listed == {k: CHANGED.timestamp() for k in objects if not k.startswith("ids/")}
    assert (tmp_path / "data" / "mod" / "v1" / "pack.json.gz").is_file()
    # users/ and mod/ are listed for the download and once more to see that nothing changed
    assert s3._client.listed == ["users/", "users/", "mod/", "mod/", "ids/", "raw/"]


def test_the_data_folder_names_the_runs_of_a_set_aside_upload(tmp_path):
    objects = bucket()
    stamp = (dt.datetime.now(dt.timezone.utc) + dt.timedelta(minutes=1)).strftime("%Y%m%dT%H%M%SZ")
    name = f"raw/{made.ACCOUNT}/{stamp}-b.ndjson.gz"
    objects[name] = packed({**run_file(), "start_time": made.TS + 1})
    ddc.cp = cp
    ddc.download(ddc.Counted(FakeS3(objects)), tmp_path / "cache", tmp_path / "data", ddc.now())
    assert json.loads((tmp_path / "data" / "aside.json").read_text(encoding="utf-8")) == {name: [made.TS + 1]}
    assert not (tmp_path / "data" / name).exists()


def test_votes_are_counts_only():
    doc = ddc.count_votes(FakeDB())
    assert doc == {"feedback": [{"note": NOTE, "plus_count": 1, "votes": 1, "reply_count": 1, "replies": 1}],
                   "reactions": [{"post": "post-a", "kind": "flame", "count": 1, "rows": 1}]}
    assert made.ACCOUNT not in json.dumps(doc)


def test_a_counter_that_disagrees_with_its_rows_fails(tmp_path):
    rc, _, last, _ = run(tmp_path, bucket(), db=FakeDB(rows(plus=2)))
    assert (rc, last["failures_by_rule"]) == (1, {"votes": 1})


def test_a_table_that_cannot_be_read_skips_only_the_votes_and_alerts_once(tmp_path, capsys):
    class AccessDenied(Exception):
        pass

    broken = FakeDB(error=AccessDenied(f"account {made.ACCOUNT}"))
    rc, shown, last, _ = run(tmp_path, bucket(), db=broken)
    assert (rc, last["verdict"], last["failures_by_rule"]) == (1, "failed", {})
    assert list(last["skipped"]) == ["votes"] and len(shown) == 1 and "skipped: votes" in shown[0]
    out = capsys.readouterr().out
    assert "votes not counted: AccessDenied" in out and made.ACCOUNT not in out + shown[0]
    assert run(tmp_path, bucket(), db=broken)[1] == []
    assert run(tmp_path, bucket())[2]["skipped"] == {}


def test_the_table_name_is_the_feedback_stacks():
    text = (ddc.ROOT / "infra" / "slay_my_stats" / "feedback_stack.py").read_text(encoding="utf-8")
    assert f'TABLE_NAME = "{ddc.FEEDBACK_TABLE}"' in text


def test_the_task_starts_after_the_nightly_build():
    text = (ddc.ROOT / "tools" / "install_daily_data_check.ps1").read_text(encoding="utf-8")
    assert "AddHours(5).AddMinutes(15)" in text and text.count("05:15") == 4 and "04:00" not in text


def test_known_mistakes_do_not_alert_and_one_no_longer_seen_is_named(tmp_path, monkeypatch, capsys):
    wrong_row = ("an old mistake", lambda run, field, published, expected: published == 61)
    gone_row = ("a fixed mistake", lambda *_: False)
    rules = [replace(r, faults=(wrong_row, gone_row)) if r.name == "hp_entering" else r for r in cp.RULES]
    monkeypatch.setattr(cp, "RULES", [replace(r, least=1) if r.name == "hp_entering" else r for r in rules])
    monkeypatch.setattr(cp, "BY_NAME", {r.name: r for r in cp.RULES})
    rc, shown, last, _ = run(tmp_path, bucket(wrong_page()))
    assert (rc, shown, last["verdict"]) == (0, [], "passed")
    assert last["known_mistakes"] == {"hp_entering: an old mistake": 1}
    out = capsys.readouterr().out
    assert "not alerted: {'hp_entering: an old mistake': 1}" in out
    assert "hp_entering: known mistake no longer seen: a fixed mistake: remove it from the rule" in out
    assert "no longer seen: an old mistake" not in out


def with_rule(monkeypatch, name, fn):
    rules = [replace(r, fn=fn) if r.name == name else r for r in cp.RULES]
    monkeypatch.setattr(cp, "RULES", rules)
    monkeypatch.setattr(cp, "BY_NAME", {r.name: r for r in rules})


@pytest.mark.parametrize("pub, verdict", [(page, "error"), (wrong_page, "failed")])
def test_a_rule_that_raises_is_named_beside_the_real_failures(tmp_path, monkeypatch, capsys, pub, verdict):
    def boom(run_):
        raise KeyError(made.ACCOUNT)

    with_rule(monkeypatch, "minutes", boom)
    rc, shown, last, _ = run(tmp_path, bucket(pub()))
    assert (rc, last["verdict"]) == (1, verdict)
    assert last["failures_by_rule"] == ({} if pub is page else {"hp_entering": 1})
    assert list(last["crashed"]) == ["minutes"] and "could not run: minutes (KeyError at" in shown[0]
    assert made.ACCOUNT not in shown[0] + capsys.readouterr().out
    assert not (tmp_path / "home" / "local_data" / "daily_data_check" / "input_hashes.json").exists()


def test_running_out_of_the_budget_fails_and_names_the_unfinished_rules(tmp_path, monkeypatch):
    monkeypatch.setattr(ddc, "BUDGET_S", 0)
    rc, shown, last, _ = run(tmp_path, bucket())
    assert (rc, last["verdict"]) == (1, "failed")
    assert set(last["unfinished"]) == set(cp.BY_NAME) and "ran out of time" in shown[0]


def test_a_slow_rule_is_named_without_an_alert(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(ddc, "SLOW_S", 0)
    rc, shown, last, _ = run(tmp_path, bucket())
    assert (rc, shown, last["verdict"]) == (0, [], "passed")
    assert "hp_entering" in last["slow"] and "slow rules, over 0 s: " in capsys.readouterr().out


def test_slow_is_wall_time_over_the_workers(monkeypatch):
    monkeypatch.setattr(ddc, "cp", cp)
    checked = {(cp.SECONDS, "a"): 181.0, (cp.SECONDS, "b"): 179.0}
    assert ddc.slow(checked, 6) == {"a": 30.2}


def test_a_finished_check_records_what_the_ignored_inputs_held(tmp_path, monkeypatch):
    from number_checks import registry
    monkeypatch.setattr(registry, "ignored_hashes", lambda root, rules: {"card_data.json": "abc"})
    run(tmp_path, bucket(wrong_page()))  # a failure still finished
    record = tmp_path / "home" / "local_data" / "daily_data_check" / Path(registry.HASHES).name
    assert json.loads(record.read_text(encoding="utf-8")) == {"card_data.json": "abc"}
    assert record.parent.as_posix().endswith(Path(registry.HASHES).parent.as_posix())


def test_a_row_the_check_cannot_judge_fails_the_day(tmp_path, monkeypatch, capsys):
    rules = [replace(r, fn=None, least=0, finish=lambda data, partials: (1, [], [], [("held[0].n", 7, 8)]))
             if r.name == "gold_gained" else r for r in cp.RULES]
    monkeypatch.setattr(cp, "RULES", rules)
    monkeypatch.setattr(cp, "BY_NAME", {r.name: r for r in rules})
    rc, shown, last, _ = run(tmp_path, bucket())
    assert (rc, last["verdict"], last["failures_by_rule"]) == (1, "failed", {"gold_gained": 1})
    assert "could not judge 1 rows" in capsys.readouterr().out and "gold_gained 1" in shown[0]


@pytest.mark.parametrize("key", ["users/uploadchecktest.json.gz", "users/uploadchecktest/2026-09.json.gz",
                                 "users/uploadchecktest/other.txt"])
def test_the_upload_testers_account_in_the_live_data_fails_the_day(tmp_path, key):
    objects = bucket()
    objects[key] = packed({"runs": []} if "/2026" in key else {})
    rc, shown, last, _ = run(tmp_path, objects)
    assert (rc, last["verdict"]) == (1, "failed")
    assert "test account uploadchecktest is in the live data" in shown[0]


def test_a_look_alike_account_in_the_live_data_is_not_the_testers(tmp_path):
    objects = bucket()
    objects["users/uploadchecktest2.json.gz"] = packed({})
    assert run(tmp_path, objects)[0] == 0


def test_the_upload_testers_findings_are_not_excepted_in_the_live_data(tmp_path):
    objects = {k.replace(made.SLUG, "uploadchecktest"): v for k, v in bucket(wrong_page()).items()}
    objects[f"ids/{made.ACCOUNT}.json.gz"] = packed({"slug": "uploadchecktest"})
    rc, _, last, _ = run(tmp_path, objects)
    assert (rc, last["verdict"], last["failures_by_rule"].get("hp_entering")) == (1, "failed", 1)


@pytest.mark.parametrize("holder, rc_wanted", [("listed", 0), ("daily", 1)])
def test_a_scheduled_check_waits_for_a_listed_one_only(tmp_path, holder, rc_wanted):
    folder = tmp_path / "home" / "local_data" / "daily_data_check"
    folder.mkdir(parents=True)
    other = run_lock._Lock(folder / "check.lock")
    assert other.try_take()
    (folder / "check.holder").write_text(holder, encoding="utf-8")
    left = [other]
    clock = Clock(on_sleep=lambda: left and left.pop().drop())
    try:
        assert run(tmp_path, bucket(), clock=clock)[0] == rc_wanted
    finally:
        if left:
            other.drop()
    assert (folder / "check.holder").read_text(encoding="utf-8") == ("daily" if rc_wanted == 0 else holder)


# --- the scheduled check runs the code that is live on prod

def sh(cwd, *args):
    return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false", *args],
                          cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


# what a second start is here: it records how it was started, whether the lock was free, and exits 7
SECOND = f"""import json, os, sys
sys.path.insert(0, {str(Path(ddc.__file__).parent)!r})
import run_lock
from pathlib import Path
home = Path.cwd().parent / "repo"
results = home / "local_data" / "daily_data_check"
free = run_lock._Lock(results / "check.lock").try_take()
last = results / "last.json"
saw = json.loads(last.read_text()) if last.is_file() else None
(Path.cwd().parent / "second.json").write_text(json.dumps(
    {{"argv": sys.argv[1:], "free": free, "saw": saw, "handed": json.loads(os.environ["{ddc.RESTARTED}"])}}))
last.write_text('{{"status": "finished", "verdict": "failed"}}')  # as a real check writes its result
sys.exit(7)
"""


class Repos:
    """An origin, the repo folder and the daily worktree at `first`; `live` is what the faked build stamp says."""

    def __init__(self, base):
        self.base, self.main, self.wt = base, base / "repo", base / "smst-daily-tests"
        sh(base, "init", "-q", "--bare", "-b", "main", "origin.git")
        sh(base, "clone", "-q", "origin.git", "repo")
        (self.main / "tools").mkdir()
        (self.main / "tools" / "worktree_setup.py").write_text("")
        (self.main / "tools" / "daily_data_check.py").write_text(SECOND)
        (self.main / ".gitignore").write_text("local_data/\n" + "".join(
            f"{d}/\n" for d in local_game_data.RUN_LOG_DIRS))
        self.first = self.commit("one")
        sh(self.main, "worktree", "add", "-q", "--detach", str(self.wt))
        self.live, self.reads = self.first, 0
        for folder in local_game_data.RUN_LOG_DIRS:  # ignored data the move copies in
            (self.main / folder / "1").mkdir(parents=True)
            (self.main / folder / "1" / "r.json").write_text("{}")

    def commit(self, text, repo=None):
        repo = repo or self.main
        (repo / "a.txt").write_text(text)
        sh(repo, "add", "-A")
        sh(repo, "commit", "-qm", text)
        sh(repo, "push", "-q", "origin", "HEAD:main")
        return sh(repo, "rev-parse", "HEAD")

    def pushed_elsewhere(self):
        sh(self.base, "clone", "-q", "origin.git", "other")
        return self.commit("from elsewhere", self.base / "other")

    def stamp(self, stage):
        assert stage == "prod"
        self.reads += 1
        if self.live is None:
            raise whats_at.Unverified("the stamp did not answer")
        return {"commit": self.live}

    def head(self):
        return sh(self.wt, "rev-parse", "HEAD")

    def check(self, argv=("--all",), root=None, objects=None):
        shown = []
        rc = ddc.main(list(argv), root=root or self.wt, client=FakeS3(objects or bucket()),
                      popup=lambda *a: shown.append(a[1]), workers=0, home=self.main, cache_root=self.base / "cache",
                      sleep=lambda s: None, deploy_lock=self.base / "deploy.lock", db=FakeDB())
        return rc, shown

    def file(self, name):
        return ddc.results_dir(self.main) / name

    def last(self):
        return json.loads(self.file("last.json").read_text(encoding="utf-8"))

    def log(self):
        return "".join(p.read_text(encoding="utf-8") for p in ddc.results_dir(self.main).glob("*.log"))


@pytest.fixture
def repos(tmp_path, monkeypatch):
    monkeypatch.delenv(ddc.RESTARTED, raising=False)
    made_repos = Repos(tmp_path)
    site = made_repos.main / install_s3_ledger.SITE_PACKAGES
    site.mkdir(parents=True)
    install_s3_ledger.install(site, tmp_path / "ledger")
    monkeypatch.setattr(whats_at, "read_stamp", made_repos.stamp)
    return made_repos


def test_it_moves_to_the_live_commit_fetching_it_not_to_main(repos):
    live = repos.pushed_elsewhere()
    newer = repos.commit("newer than live", repos.base / "other")
    repos.live = live
    assert ddc.follow_live(repos.wt, repos.main) == ddc.Followed(live, "", True)
    assert repos.head() == live != newer


def test_an_unchanged_head_does_not_start_again(repos):
    repos.commit("main is ahead of live")
    rc, shown = repos.check()
    assert (rc, shown, repos.head()) == (0, [], repos.first)
    assert not (repos.base / "second.json").exists()
    assert repos.last()["commit"] == repos.first and f"Commit: {repos.first[:7]}\n" in repos.log()


def test_a_moved_head_starts_the_check_again_once_with_the_lock_free(repos):
    repos.live = repos.commit("two")
    folder = ddc.results_dir(repos.main)
    folder.mkdir(parents=True)
    repos.file("last.json").write_text('{"status": "finished", "verdict": "passed"}', encoding="utf-8")
    rc, shown = repos.check(("--all", "--no-popup"))
    assert (rc, shown, repos.head()) == (7, [], repos.live)
    second = json.loads((repos.base / "second.json").read_text())
    assert second == {"argv": ["--all", "--no-popup"], "free": True, "handed": {"stuck": "", "told": False},
                      "saw": {"status": "finished", "verdict": "passed"}}  # the first start left it as it was


def test_the_second_start_neither_moves_nor_starts_another(repos, monkeypatch):
    repos.live = repos.commit("live moved again")
    monkeypatch.setenv(ddc.RESTARTED, json.dumps({"stuck": "", "told": False}))
    rc, shown = repos.check()
    assert (rc, shown, repos.head(), repos.reads) == (0, [], repos.first, 0)
    assert not (repos.base / "second.json").exists() and ddc.RESTARTED not in os.environ


def test_an_unfinished_previous_check_is_said_once_over_both_starts(repos, monkeypatch):
    repos.live = repos.commit("two")
    ddc.results_dir(repos.main).mkdir(parents=True)
    repos.file("last.json").write_text('{"status": "running", "started": "2026-01-01T00:00:00+00:00"}',
                                       encoding="utf-8")
    rc, shown = repos.check()
    handed = json.loads((repos.base / "second.json").read_text())["handed"]
    assert len(shown) == 1 and "did not finish" in shown[0] and handed["told"] is True
    monkeypatch.setenv(ddc.RESTARTED, json.dumps(handed))
    assert repos.check()[1] == []


def test_a_second_start_that_dies_at_once_pops_up(repos):
    repos.live = repos.commit("two")
    (repos.main / "tools" / "daily_data_check.py").write_text("import no_such_module\n")
    repos.live = repos.commit("broken")
    rc, shown = repos.check()
    assert rc == 1 and len(shown) == 1 and f"Commit: {repos.live[:7]}" in shown[0]


def test_a_start_that_cannot_be_made_checks_here_and_says_so(repos, monkeypatch):
    repos.live = repos.commit("two")

    def broken(*a):
        raise OSError("no")

    monkeypatch.setattr(ddc, "restart", broken)
    rc, shown = repos.check()
    assert rc == 0 and len(shown) == 1 and repos.last()["verdict"] == "passed"
    assert "could not start again" in repos.log()
    assert (f"THE CHECK'S OWN CODE IS FROM COMMIT {repos.first[:7]} WHILE THE FOLDER IS AT {repos.live[:7]}."
            in repos.log())
    assert "RUNNING THE CHECK AT COMMIT" not in repos.log()


def test_an_unreadable_first_head_still_starts_again(repos, monkeypatch):
    real, reads = ddc.head, []
    monkeypatch.setattr(ddc, "head", lambda root: real(root) if reads else reads.append(root) or "")
    assert ddc.follow_live(repos.wt, repos.main).moved is True


def no_stamp(repos):
    repos.live = None


def unknown_commit(repos):
    repos.live = "0" * 40


def dirty(repos):
    repos.live = repos.commit("two")
    (repos.wt / "a.txt").write_text("changed")


def on_a_branch(repos):
    repos.live = repos.commit("two")
    sh(repos.wt, "checkout", "-q", "-b", "mine")


def no_origin(repos):
    repos.live = repos.commit("two")
    (repos.base / "origin.git").rename(repos.base / "gone.git")


def stamp_http_error(repos):
    def answer(stage):
        raise whats_at.Unverified("https://example.invalid/build.json answered HTTP 503")

    whats_at.read_stamp = answer  # the fixture's monkeypatch puts the real one back


NO_STAMP = "the live site's build stamp could not be read"


@pytest.mark.parametrize("break_it, why", [
    (no_stamp, f"{NO_STAMP} (it did not answer)"), (stamp_http_error, f"{NO_STAMP} (it answered HTTP 503)"),
    (unknown_commit, "git checkout failed"), (dirty, "the worktree has uncommitted tracked changes"),
    (on_a_branch, "the worktree has a branch checked out"), (no_origin, "git fetch failed")])
def test_a_check_that_cannot_move_still_runs_and_always_pops_up(repos, break_it, why):
    break_it(repos)
    for _ in range(2):  # shown every time, not once
        rc, shown = repos.check()
        assert (rc, repos.head(), repos.last()["verdict"]) == (0, repos.first, "passed")
        assert [x.splitlines()[:2] for x in shown] == [["Daily data check: passed", f"Commit: {repos.first[:7]}"]]
        assert len(shown[0].splitlines()) == 3
    assert f"WARNING: COULD NOT MOVE TO THE LIVE COMMIT: {why}; the game data was not refreshed either." in repos.log()
    assert "example.invalid" not in repos.log()
    assert f"RUNNING THE CHECK AT COMMIT {repos.first[:7]}" in repos.log()
    assert not (repos.base / "second.json").exists()


def test_a_failed_setup_after_the_move_is_handed_to_the_second_start(repos, monkeypatch):
    (repos.main / "tools" / "worktree_setup.py").write_text("raise SystemExit(1)\n")
    repos.live = repos.commit("setup breaks")
    assert repos.check()[0] == 7
    handed = json.loads((repos.base / "second.json").read_text())["handed"]
    assert handed["stuck"] == "the game data setup or refresh failed"
    monkeypatch.setenv(ddc.RESTARTED, json.dumps(handed))
    rc, shown = repos.check()
    assert rc == 0 and f"Commit: {repos.live[:7]}" in shown[0]
    assert f"RUNNING THE CHECK AT COMMIT {repos.live[:7]}" in repos.log()


@pytest.mark.parametrize("where", ["repo", "another"])
def test_another_folder_is_not_moved_and_that_is_not_a_failure(repos, where):
    root = repos.main
    if where == "another":
        root = repos.base / "another"
        sh(repos.main, "worktree", "add", "-q", "--detach", str(root))
    at = sh(root, "rev-parse", "HEAD")
    repos.live = repos.pushed_elsewhere()
    rc, shown = repos.check(root=root)
    assert (rc, shown, repos.reads, sh(root, "rev-parse", "HEAD")) == (0, [], 0, at)
    assert repos.last()["commit"] == at


@pytest.mark.parametrize("how", ["--runs", "--runs-file"])
def test_a_listed_check_moves_nothing(repos, how):
    repos.live = repos.commit("two")
    named = f"{made.SLUG}:{made.TS}"
    if how == "--runs-file":
        (repos.base / "runs.txt").write_text(named)
        named = str(repos.base / "runs.txt")
    repos.check((how, named))
    assert (repos.head(), repos.reads) == (repos.first, 0) and not (repos.base / "second.json").exists()


def test_a_failure_popup_names_the_commit(repos):
    rc, shown = repos.check(objects=bucket(wrong_page()))
    assert rc == 1 and len(shown) == 1 and f"\nCommit: {repos.first[:7]}\nLog: " in shown[0]
