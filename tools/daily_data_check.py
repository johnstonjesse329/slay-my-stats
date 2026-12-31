"""Once a day, check the live published data against the raw uploads. Silent unless something fails.

    python tools/daily_data_check.py [--no-popup]

Read only on AWS (list, get and a DynamoDB scan, profile AWS_PROFILE, default sms-claude). Only what
check_published reads is fetched (users/<slug>/<month> files, the users/<slug> summaries, the users/_ site
files (users/_stats_acts.json.gz among them), each player's _seeds and _coop files, the mod pack under mod/v1/, ids/, raw/), through tools/s3_cache.py
under the S3 cache root, outside git, so unchanged files are not fetched again. users/ and mod/ are listed again
after the download until nothing changed in between. The data folder also gets listing.json (when each users/,
raw/ and mod/ key last changed; it names private folders, so it is never logged) and votes.json (the feedback
table's counters and row counts, with no player, name or text; left out if the table can't be read). Runs uploaded after the start (and in the 15 minutes before it,
which may still be processing) are set aside. site_totals is always judged, and judged again after a wait
if it fails while a run was set aside. The check waits for the daily test run and for a deploy to end.
This is its own result, not part of the test suite.

Results go to the repo folder's local_data/daily_data_check/: a log per day (the last 14), last.json and
input_hashes.json (the ignored files the rules read, so check_published --changed can tell they changed).
The rules share a time budget; one that takes long is named as slow without an alert.
warning_line() reads it for release.py run. An alert is shown when a rule fails for a run that
is not one of the rule's known mistakes and that tools/daily_data_check_accepted.json does not account for, when a rule checked nothing, was
skipped, raised or ran out of time, or when the check
could not finish. It also fails when the upload check's test account (TEST_SLUG), which belongs on gamma only, is
in the live data; nothing of that account is excepted here. It also fails when rows a rule could not judge are over
their ceiling, or have none, in tools/release_data_check_accepted.json ("unjudged"; see release_data_check.py). The
same set of failures is shown once. Only the tool's own messages are logged: any
other exception may name an account, so its type and place only.

The accepted list holds conditions, never runs or players: {"rule", "version", "field", "reason"}.
tools/install_daily_data_check.ps1 registers the task.
"""
from __future__ import annotations

import argparse
import datetime as dt
import gzip
import hashlib
import io
import json
import os
import re
import shutil
import sys
import threading
import time
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(Path(__file__).resolve().parent))

import run_lock  # noqa: E402
from daily_tests import default_popup, previous_result, write_json  # noqa: E402
from upload_check import TEST_SLUG  # noqa: E402
from number_checks.conditions import STORED_LOGS  # noqa: E402

cp = None  # check_published, imported only once the daily tests and any deploy are done with the worktree

BUCKET, REGION = "slay-my-stats-data", "us-west-2"
STAGE_FILE = "stage.txt"  # in a downloaded data folder: the stage it came from
ACCEPTED = ROOT / "tools" / "daily_data_check_accepted.json"
KEEP_LOGS = 14
FETCHERS = 8
FEEDBACK_TABLE = "slay-my-stats-feedback"  # feedback_stack.TABLE_NAME
FEEDBACK_ENV = "prod"  # the partition of the live site's notes and reactions
WORKERS = 6
BUDGET_S = 600  # for all the rules of one check, the retries of site_totals included
SLOW_S = 30  # a rule over this much wall time (worker seconds / workers) is named as slow
MARGIN = dt.timedelta(minutes=15)  # an upload this close to the start may not be on the page yet
STALE_AFTER = dt.timedelta(days=2)
RUN_LIMIT = dt.timedelta(hours=2)  # the scheduled task's execution limit
INSTALL_HINT = "install it with tools/install_daily_data_check.ps1"
UPLOADED = re.compile(r"(\d{8}T\d{6})Z-")  # the start of a raw file's name


class Failure(Exception):
    """A reason the check could not finish. Its text is logged: it must never hold a key or a path."""


ROUNDS = 5  # downloads of a published folder that keeps changing
TOTALS_RETRIES, TOTALS_WAIT_S = 3, 60
POLL_S, WAIT_S = 30, 90 * 60  # for the daily tests and a deploy
START_DELAY_S = 120  # missed tasks start together: let daily_tests take its lock first
DEPLOY_REFETCHES = 3
DEPLOY_LOCK = "slay-my-stats-deploy.lock"  # deploy.LOCK_NAME
MONTH_KEY = re.compile(r"users/[^/]+/\d{4}-\d{2}\.json\.gz")
SUMMARY_KEY = re.compile(r"users/[^/_][^/]*\.json\.gz")  # says which parser read a profile
SITE_KEY = re.compile(r"users/(_[^/]*|[^/]+/_(seeds|coop))\.json\.gz")
PACK_KEYS = ("mod/v1/pack.json.gz", "mod/v1/pack.meta.json.gz")
LISTED = ("users/", "raw/", "mod/")  # whose change times go in listing.json
TITLE = "Slay My Stats data check"
EXPIRED_TYPES = {"UnauthorizedSSOTokenError", "SSOTokenLoadError", "TokenRetrievalError"}
EXPIRED_CODES = {"ExpiredToken", "ExpiredTokenException", "RequestExpired"}


def error_code(e: BaseException) -> str:
    response = getattr(e, "response", None)
    return response.get("Error", {}).get("Code", "") if isinstance(response, dict) else ""


def describe(e: BaseException) -> str:
    """What may be said about an exception. Another tool's message can hold an account id."""
    if isinstance(e, Failure):
        return str(e)
    if type(e).__name__ in EXPIRED_TYPES or error_code(e) in EXPIRED_CODES:
        return "AWS sign-in expired"
    tb = e.__traceback__
    if tb is None:
        return type(e).__name__
    while tb.tb_next:
        tb = tb.tb_next
    return f"{type(e).__name__} at {Path(tb.tb_frame.f_code.co_filename).name}:{tb.tb_lineno}"


def now() -> dt.datetime:
    return dt.datetime.now().astimezone()


def results_dir(main: Path) -> Path:
    return main / "local_data" / "daily_data_check"


class Counted:
    """An S3 client that only lists and gets, counting what it fetched and noting when each listed key changed."""

    def __init__(self, client):
        self._client, self._lock = client, threading.Lock()
        self.objects, self.bytes = 0, 0
        self.modified = {}  # {key: epoch seconds}, from the listings

    def get_paginator(self, name):
        pages, modified = self._client.get_paginator(name), self.modified

        class Noting:
            def paginate(self, **kw):
                for page in pages.paginate(**kw):
                    for o in page.get("Contents", []):
                        modified[o["Key"]] = o["LastModified"].timestamp()
                    yield page
        return Noting()

    def get_object(self, **kw):
        data = self._client.get_object(**kw)["Body"].read()
        with self._lock:
            self.objects += 1
            self.bytes += len(data)
        return {"Body": io.BytesIO(data)}


def connect():
    import boto3
    from botocore.config import Config

    import ship
    ship.default_aws_profile(os.environ)
    return boto3.Session().client("s3", region_name=REGION,
                                  config=Config(retries={"mode": "adaptive", "total_max_attempts": 8},
                                                max_pool_connections=FETCHERS * 2))


def connect_votes():
    """The DynamoDB client; connect() has set the profile."""
    import boto3
    import ship
    ship.default_aws_profile(os.environ)
    return boto3.Session().client("dynamodb", region_name=REGION)


def count_votes(db) -> dict:
    """votes.json: each feedback note's and each post reaction's stored counter beside the rows stored for it.
    A sort key can hold a player id, so only note ids, post ids, reaction kinds and counts leave here."""
    notes, votes, replies = {}, Counter(), Counter()
    counters, reactions = {}, Counter()
    request = {"TableName": FEEDBACK_TABLE, "ConsistentRead": True}
    while True:
        page = db.scan(**request)
        for row in page.get("Items", []):
            if row["env"]["S"] != FEEDBACK_ENV:
                continue
            sk = row["sk"]["S"]
            parts = sk.split("#")
            if sk.startswith("feedback/"):
                notes[sk] = tuple(int(row.get(k, {}).get("N", "0")) for k in ("plus_count", "reply_count"))
            elif parts[0] == "vote":
                votes[parts[1]] += 1
            elif parts[0] == "reply":
                replies[parts[1]] += 1
            elif parts[0] == "rcount":
                counters.update({(parts[1], k[2:]): int(v["N"]) for k, v in row.items() if k.startswith("n_")})
            elif parts[0] == "react":
                reactions[parts[2], parts[3]] += 1
        if "LastEvaluatedKey" not in page:
            break
        request["ExclusiveStartKey"] = page["LastEvaluatedKey"]
    return {"feedback": [{"note": n, "plus_count": notes.get(n, (0, 0))[0], "votes": votes[n],
                          "reply_count": notes.get(n, (0, 0))[1], "replies": replies[n]}
                         for n in sorted({*notes, *votes, *replies})],
            "reactions": [{"post": post, "kind": kind, "count": counters.get((post, kind), 0),
                           "rows": reactions[post, kind]}
                          for post, kind in sorted({*counters, *reactions})]}


def write_votes(db, data: Path, say) -> None:
    """A table that can't be read leaves no votes.json, which skips that rule only."""
    try:
        doc = count_votes(db or connect_votes())
    except Exception as e:  # noqa: BLE001 - the message can hold an account id
        say(f"votes not counted: {type(e).__name__}")
        return
    (data / "votes.json").write_text(json.dumps(doc), encoding="utf-8")


def link(source: Path, target: Path) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.link(source, target)
    except OSError:
        shutil.copyfile(source, target)


def late_runs(path: Path) -> set:
    """start_time of every run in one raw file."""
    out = set()
    with gzip.open(path, "rt", encoding="utf-8") as f:
        for line in f:
            try:
                out.add(json.loads(line).get("start_time"))
            except (ValueError, AttributeError):
                continue
    return out


TOTALS_KEYS = ("users/_stats.json.gz", "users/_stats_acts.json.gz")


def published(key: str) -> bool:
    """The users/ and mod/ files check_published reads."""
    return key in PACK_KEYS or any(p.fullmatch(key) for p in (MONTH_KEY, SUMMARY_KEY, SITE_KEY))


def etags(s3, prefix: str, want, bucket: str = BUCKET) -> dict:
    return {o["Key"]: o["ETag"] for page in s3.get_paginator("list_objects_v2").paginate(Bucket=bucket, Prefix=prefix)
            for o in page.get("Contents", []) if want(o["Key"])}


def settled(s3, cache, prefix: str, want=lambda key: True) -> dict:
    """{key: path} of `prefix`, listed again after the download until nothing changed in between."""
    for _ in range(ROUNDS):
        try:
            paths = cache.sync(prefix, want)
        except Exception as e:  # noqa: BLE001
            if error_code(e) != "NoSuchKey":  # deleted between the listing and the get
                raise
            continue
        if etags(s3, prefix, want, cache.bucket) == cache.last_etags:
            return paths
    raise Failure("published data kept changing")


def synced(cache, prefix: str) -> dict:
    """cache.sync, tried again when a key is deleted between the listing and the get."""
    for _ in range(ROUNDS):
        try:
            return cache.sync(prefix)
        except Exception as e:  # noqa: BLE001
            if error_code(e) != "NoSuchKey":
                raise
    raise Failure("published data kept changing")


def download(s3, cache_root: Path, data: Path, started: dt.datetime, bucket: str = BUCKET,
             stage: str = "prod") -> set:
    """users/, mod/, ids/ and then raw/ into `data`, with listing.json. Returns {(slug, start_time)} of the
    runs set aside."""
    import s3_cache
    cache = s3_cache.ObjectCache(bucket, stage, prefixes=("raw/", "users/", "mod/", "ids/"), root=cache_root,
                                 s3=s3, workers=FETCHERS)
    s3.modified.clear()
    # users/ and mod/ before raw/, so the page is never newer than the uploads
    for key, path in {**settled(s3, cache, "users/", published), **settled(s3, cache, "mod/", published),
                      **synced(cache, "ids/")}.items():
        link(path, data.joinpath(*key.split("/")))
    cutoff = started.astimezone(dt.timezone.utc) - MARGIN
    aside, held = set(), {}
    for key, path in synced(cache, "raw/").items():
        _, account, name = key.split("/", 2)
        stamp = UPLOADED.match(name)
        if stamp and dt.datetime.strptime(stamp[1], "%Y%m%dT%H%M%S").replace(tzinfo=dt.timezone.utc) > cutoff:
            idf = data / "ids" / f"{account}.json.gz"
            slug = cp.read_gz(idf).get("slug") if idf.is_file() else None
            runs = late_runs(path)
            aside |= {(slug or "no-profile", ts) for ts in runs}
            held[key] = [ts for ts in runs if ts is not None]
        else:
            link(path, data / "raw" / account / name)
    data.mkdir(parents=True, exist_ok=True)
    (data / "listing.json").write_text(
        json.dumps({k: at for k, at in s3.modified.items() if k.startswith(LISTED)}), encoding="utf-8")
    (data / "aside.json").write_text(json.dumps(held), encoding="utf-8")
    (data / STAGE_FILE).write_text(stage, encoding="utf-8")
    (data / STORED_LOGS).write_text(json.dumps(stored_logs(s3, bucket)), encoding="utf-8")
    return aside


def stored_logs(s3, bucket: str) -> dict:
    """{account: [start times]} of the logs stored under telemetry/. A listing only: none is fetched."""
    out = {}
    for page in s3.get_paginator("list_objects_v2").paginate(Bucket=bucket, Prefix="telemetry/"):
        for o in page.get("Contents", []):
            _, account, name = o["Key"].split("/", 2)
            out.setdefault(account, []).append(int(name.removesuffix(".json.gz")))
    return out


# -- What counts --------------------------------------------------------------

def load_accepted(path: Path) -> list:
    entries = json.loads(path.read_text(encoding="utf-8"))["accepted"]
    for e in entries:
        if (set(e) != {"rule", "version", "field", "reason"} or e["rule"] not in cp.BY_NAME
                or not all(e.values())):
            raise Failure("an accepted-list entry needs a known rule, a version, a field and a reason only")
    return entries


def accepted(finding: dict, entries: list) -> bool:
    return any(all(e[k] == finding[k] for k in ("rule", "version", "field")) for e in entries)


def gone(checked: dict, found: list) -> list:
    """(rule, reason) of each known mistake no row matched, for the rules that looked at all they should."""
    seen = cp.known_mistakes(found)
    partly = {k[1] for k in checked if isinstance(k, tuple) and k[0] in (cp.SKIPPED, cp.CRASHED, cp.UNFINISHED)}
    return [(rule.name, reason) for rule in cp.RULES
            if rule.name not in partly and checked[rule.name] >= max(rule.least, 1)
            for reason, _ in rule.faults if (rule.name, reason) not in seen]


def not_run(checked: dict) -> tuple:
    """({rule: reasons it skipped}, {rule: where it raised}, [rules out of time])."""
    skipped, crashed = {}, {}
    for key in sorted(k for k in checked if isinstance(k, tuple)):
        if key[0] == cp.SKIPPED:
            skipped.setdefault(key[1], []).append(key[2])
        elif key[0] == cp.CRASHED:
            crashed.setdefault(key[1], []).append(key[2])
    return skipped, crashed, sorted(k[1] for k in checked if isinstance(k, tuple) and k[0] == cp.UNFINISHED)


def slow(checked: dict, workers: int) -> dict:
    """{rule: wall seconds} of the rules over SLOW_S."""
    wall = {k[1]: v / max(workers, 1) for k, v in checked.items() if isinstance(k, tuple) and k[0] == cp.SECONDS}
    return {name: round(seconds, 1) for name, seconds in sorted(wall.items()) if seconds > SLOW_S}


def item(finding: dict) -> tuple:
    """What one failure is about: a run, or for the site totals one figure."""
    return (finding["rule"], finding["run"], finding["ts"] if finding["ts"] is not None else finding["field"])


# -- Waiting ------------------------------------------------------------------

def held(path: Path) -> bool:
    """Whether a run_lock file is held, taking it only for the look."""
    if not path.is_file():
        return False
    lock = run_lock._Lock(path)
    if not lock.try_take():
        return True
    lock.drop()
    return False


def wait_for_others(home: Path, deploy_lock: Path, say, sleep, clock) -> None:
    began = clock()
    said = ""
    while True:
        busy = ("the daily test run" if held(home / "local_data" / "daily_tests" / "daily.lock")
                else "a deploy" if deploy_lock.exists() else "")
        if not busy:
            return
        if clock() - began >= WAIT_S:
            raise Failure(f"gave up after {WAIT_S // 60} minutes waiting for {busy}")
        if busy != said:
            said = busy
            say(f"waiting for {busy} to finish")
        sleep(POLL_S)


# -- Running ------------------------------------------------------------------

class Watched(Counted):
    """Also notes a deploy lock seen at any request: that deploy may have rewritten what was fetched."""

    def __init__(self, client, deploy_lock: Path):
        super().__init__(client)
        self.deploy_lock, self.deploy_seen = deploy_lock, False

    def look(self):
        self.deploy_seen = self.deploy_seen or self.deploy_lock.exists()

    def get_paginator(self, name):
        self.look()
        return super().get_paginator(name)

    def get_object(self, **kw):
        self.look()
        return super().get_object(**kw)


def check(s3, db, work: Path, cache_root: Path, started: dt.datetime, say, workers: int, wait, sleep, *,
          rules: set | None = None, votes: bool = True, budget: float | None = None,
          timings: Counter | None = None, **source):
    """(checked, passed, found, rules that checked nothing). `wait` returns once nothing else is in the way.
    The defaults are the nightly's: every rule, the votes counted, BUDGET_S, and prod's data (`source` is
    download's bucket and stage). `timings` gets the seconds spent downloading added to "download"."""
    def fetch(name):
        for n in range(DEPLOY_REFETCHES + 1):
            data = work / f"{name}-{n}"
            s3.deploy_seen = False
            began = time.monotonic()
            aside = download(s3, cache_root, data, started, **source)
            if timings is not None:
                timings["download"] += time.monotonic() - began
            s3.look()
            if not s3.deploy_seen:
                break
            if n == DEPLOY_REFETCHES:
                raise Failure("deploys kept interrupting the download")
            say("a deploy started during the download; fetching again")
            wait()
        if not all((data / key).is_file() for key in TOTALS_KEYS):
            raise Failure("no published data was fetched")
        return data, aside

    left = BUDGET_S if budget is None else budget

    def judge(data, names):
        nonlocal left
        began = time.monotonic()
        result = cp.check(data, None, names, None, workers, max(left, 0))
        left -= time.monotonic() - began
        return result

    try:
        data, aside = fetch("first")
        if votes:
            write_votes(db, data, say)
        checked, passed, found = judge(data, set(cp.BY_NAME) if rules is None else set(rules))
        for n in range(1, TOTALS_RETRIES + 1):
            if not aside or not any(f["rule"] == "site_totals" for f in cp.failures(found)):
                break
            say(f"site_totals failed with runs set aside; judging again in {TOTALS_WAIT_S} s")
            sleep(TOTALS_WAIT_S)
            data, more = fetch(f"totals-{n}")
            aside |= more
            again = judge(data, {"site_totals"})
            checked["site_totals"], passed["site_totals"] = again[0]["site_totals"], again[1]["site_totals"]
            checked.update({k: v for k, v in again[0].items()
                            if isinstance(k, tuple) and k[0] in (cp.SKIPPED, cp.CRASHED, cp.UNFINISHED)})
            found = [f for f in found if f["rule"] != "site_totals"] + again[2]
    finally:
        say(f"fetched {s3.objects} objects, {s3.bytes:,} bytes")
    if aside:
        found = [f for f in found if (f["run"], f["ts"]) not in aside]
        say(f"set aside {len(aside)} runs uploaded during the check")
    return checked, passed, found, cp.unchecked([r.name for r in cp.RULES], checked, check_least=True)


def prune(folder: Path) -> None:
    for old in sorted(folder.glob("????-??-??.log"))[:-KEEP_LOGS]:
        old.unlink(missing_ok=True)


def show_once(folder: Path, key: list, text: str, popup) -> None:
    """One popup per distinct set of failures, as daily_tests does."""
    seen = folder / "shown.json"
    digest = hashlib.sha256(json.dumps(key, default=str).encode()).hexdigest()
    try:
        if json.loads(seen.read_text(encoding="utf-8"))["key"] == digest:
            return
    except (OSError, ValueError, KeyError, TypeError):
        pass
    popup(TITLE, text)
    write_json(seen, {"key": digest})


def main(argv: list | None = None, root: Path = ROOT, client=None, popup=default_popup, workers: int = WORKERS,
         home: Path | None = None, cache_root: Path | None = None, sleep=time.sleep, clock=time.monotonic,
         deploy_lock: Path | None = None, db=None) -> int:
    try:
        ap = argparse.ArgumentParser(description="Check the live published data against the raw uploads")
        ap.add_argument("--no-popup", action="store_true")
        if ap.parse_args(argv).no_popup:
            popup = lambda title, text: print(text)  # noqa: E731
        import worktree_setup
        home = home or worktree_setup.main_checkout(root)
        folder = results_dir(home)
        folder.mkdir(parents=True, exist_ok=True)
        lock = run_lock._Lock(folder / "check.lock")
        if not lock.try_take():
            print("A daily data check is already running; nothing done.")
            return 1
        try:
            return run(folder, root, client, popup, workers, home,
                       Path(cache_root or os.environ.get("SMST_S3_CACHE") or ROOT.parent / "smst-s3-cache"),
                       sleep, clock, deploy_lock or run_lock.lock_dir(root).parent / DEPLOY_LOCK, db)
        finally:
            lock.drop()
    except BaseException as e:  # noqa: BLE001 - anything unseen would be silent under pythonw
        if isinstance(e, SystemExit) and e.code == 0:  # --help
            raise
        popup(TITLE, f"Daily data check: error\ncould not finish: {describe(e)}")
        return 1


def run(folder, root, client, popup, workers, home, cache_root, sleep, clock, deploy_lock, db) -> int:
    global cp
    started = now()
    log_path = folder / f"{started:%Y-%m-%d}.log"
    last = folder / "last.json"
    result = {"status": "running", "started": started.isoformat(), "log": str(log_path)}
    try:
        unfinished = json.loads(last.read_text(encoding="utf-8"))["status"] == "running"
    except (OSError, ValueError, KeyError, TypeError):
        unfinished = False
    if previous := previous_result(last):
        result["previous"] = previous
    if unfinished:  # we hold the lock, so whatever wrote that died
        popup(TITLE, f"The previous daily data check did not finish.\nLog: {(previous or {}).get('log', 'none')}")
    scratch = cache_root / "data-check"
    failing, empty, problem, by_rule, note = [], [], "", {}, ""
    known, test_here = {}, False
    skipped, crashed, unfinished_rules, slow_rules = {}, {}, [], {}
    over = Counter()
    write_json(last, result)
    with open(log_path, "a", encoding="utf-8") as log:
        def say(line):
            print(line)
            log.write(line + "\n")
            log.flush()

        say(f"--- daily data check, {started.isoformat(timespec='seconds')}")
        try:
            def wait():
                wait_for_others(home, deploy_lock, say, sleep, clock)

            sleep(START_DELAY_S)
            wait()
            import check_published
            cp = check_published
            entries = load_accepted(ACCEPTED)
            # run as a script this module is __main__: the import below must get it, with cp set, not a second copy
            sys.modules.setdefault("daily_data_check", sys.modules[__name__])
            import release_data_check as ceilings
            allowed = ceilings.load_unjudged(ceilings.ACCEPTED)
            from number_checks import registry
            # read before the rules run, so a file changed while they do still counts as changed
            hashes = registry.ignored_hashes(root, cp.RULES)
            shutil.rmtree(scratch, ignore_errors=True)  # a run that died left its folder
            s3 = Watched(client or connect(), deploy_lock)
            checked, passed, found, empty = check(s3, db,
                                                  scratch / f"{started:%Y%m%d-%H%M%S}", cache_root, started, say,
                                                  workers, wait, sleep)
            say(cp.report(set(cp.BY_NAME), checked, passed, found, check_least=True)[0])
            over = ceilings.judge_unjudged(found, checked, allowed, say=say)
            unproven = [f for f in cp.stale(found) if not accepted(f, entries)]
            if unproven:
                say(f"could not judge {len(unproven)} rows, {cp.STALE_WHY}: counted as failures")
            bad = [f for f in cp.failures(found) if not accepted(f, entries)] + unproven
            note = cp.NO_KEY_PROFILE if any(f["field"] == cp.NO_KEY_PROFILE for f in bad) else ""
            failing = sorted({item(f) for f in bad}, key=str)
            by_rule = dict(Counter(x[0] for x in failing))
            say(f"failures: {len(failing)} {by_rule if failing else ''}".rstrip())
            known = {f"{rule}: {reason}": runs for (rule, reason), runs in cp.known_mistakes(found).items()}
            say(f"known mistakes on the site, not alerted: {known or 'none'}")
            for rule, reason in gone(checked, found):
                say(f"{rule}: known mistake no longer seen: {reason}: remove it from the rule")
            skipped, crashed, unfinished_rules = not_run(checked)
            slow_rules = slow(checked, workers)
            if slow_rules:
                say(f"slow rules, over {SLOW_S} s: {', '.join(f'{r} {s} s' for r, s in slow_rules.items())}")
            parts = []
            test_here = any(k == f"users/{TEST_SLUG}.json.gz" or k.startswith(f"users/{TEST_SLUG}/")
                            for k in s3.modified)
            if test_here:
                parts.append(f"the upload check's test account {TEST_SLUG} is in the live data")
            if crashed:
                parts.append("could not run: " + "; ".join(f"{r} ({', '.join(w)})" for r, w in crashed.items()))
            if unfinished_rules:
                parts.append(f"ran out of time ({BUDGET_S} s), unfinished: {', '.join(unfinished_rules)}")
            if empty:
                parts.append(f"nothing checked: {', '.join(empty)}")
            if skipped:
                parts.append("skipped: " + "; ".join(f"{r} ({', '.join(w)})" for r, w in skipped.items()))
            if over:
                parts.append("not judged, over the written ceiling or with none: "
                             + ", ".join(f"{r} {n} rows" for r, n in sorted(over.items())))
            problem = ". ".join(parts)
            if problem:
                say(problem)
            if not crashed and not unfinished_rules:
                write_json(folder / Path(registry.HASHES).name, hashes)
        except BaseException as e:  # noqa: BLE001 - SystemExit too: check_published raises it
            problem = f"could not finish: {describe(e)}"
            say(problem)
        finally:
            shutil.rmtree(scratch, ignore_errors=True)
        verdict = ("error" if problem.startswith("could not finish")
                   else "failed" if failing or empty or skipped or unfinished_rules or test_here or over
                   else "error" if crashed else "passed")
        say(f"--- {verdict}")
    result.pop("previous", None)
    write_json(last, {**result, "status": "finished", "finished": now().isoformat(), "verdict": verdict,
                      "reason": problem, "failures_by_rule": by_rule,
                      "known_mistakes": known, "skipped": skipped, "crashed": crashed,
                      "unfinished": unfinished_rules, "slow": slow_rules})
    prune(folder)
    if verdict == "passed":
        (folder / "shown.json").unlink(missing_ok=True)
        return 0
    body = [f"Daily data check: {verdict}"]
    body += [x for x in (problem, note) if x]
    if by_rule:
        body.append("Failing runs: " + ", ".join(f"{r} {n}" for r, n in by_rule.items()))
    body.append(f"Log: {log_path}")
    show_once(folder, [verdict, failing, re.sub(r"\d+", "N", problem), skipped, crashed], "\n".join(body), popup)
    return 1


def warning_line(folder: Path, at: dt.datetime | None = None) -> str:
    """One line about the daily data check that needs attention, or "". Never raises."""
    try:
        at = at or now()
        path = Path(folder) / "last.json"
        if not path.is_file():
            return f"no daily data check result yet; {INSTALL_HINT}."
        d = json.loads(path.read_text(encoding="utf-8"))
        where = f"log {d.get('log', 'none')}"
        if d["status"] == "running":
            if at - dt.datetime.fromisoformat(d["started"]) > RUN_LIMIT:
                return f"the daily data check started {d['started'][:16]} did not finish ({where})."
            d = d.get("previous")
            if not d:
                return ""
            where = f"log {d.get('log', 'none')}"
        if d.get("verdict") != "passed":
            rules = ", ".join(sorted(d.get("failures_by_rule") or {}))
            return (f"the last daily data check did not pass: {d.get('verdict') or 'no verdict'}"
                    f"{f', failing: {rules}' if rules else ''} ({where}).")
        if at - dt.datetime.fromisoformat(d["finished"]) > STALE_AFTER:
            return f"the last finished daily data check is from {d['finished'][:16]}, over 2 days old ({where})."
        return ""
    except Exception as e:  # noqa: BLE001 - a warning must never break its caller
        return f"the daily data check result could not be read ({type(e).__name__})."


if __name__ == "__main__":
    from cpu_affinity import avoid_cpu0
    avoid_cpu0()
    sys.exit(main())
